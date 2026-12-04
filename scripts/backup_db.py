"""Encrypted logical PostgreSQL backup & verification CLI for RELAY (Batch 6 / Stage 1).

Security properties:
- Requires PostgreSQL Session Pooler (port 5432) or direct PostgreSQL host;
  rejects PgBouncer transaction pooler (port 6543 / pgbouncer=true).
- Never passes database passwords or encryption keys via CLI arguments; DB
  credentials are injected strictly via PG* subprocess environment variables,
  and encryption runs in-process with `cryptography` AES-256-GCM AEAD.
- Encrypts dumps with streaming chunked AES-256-GCM + PBKDF2-HMAC-SHA256
  (600,000 iterations), binding authenticated header metadata, chunk sequence
  numbers, and a final-chunk EOF marker so wrong keys, ciphertext tampering,
  chunk reordering, metadata tampering, and truncation all fail closed.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import logging
import os
import struct
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from backend.core.config import Settings, get_settings, validate_db_schema
from backend.core.logging import redact_secrets
from backend.db.connection import collect_redaction_secrets, is_local_db_host

logger = logging.getLogger(__name__)

DAILY_RETENTION_COUNT = 7
WEEKLY_RETENTION_COUNT = 4
MIN_ENCRYPTION_KEY_CHARS = 16
_REQUIRED_REMOTE_SSLMODES: frozenset[str] = frozenset({"require", "verify-ca", "verify-full"})
_ALLOWED_SCHEMES: frozenset[str] = frozenset({"postgres", "postgresql", "postgresql+asyncpg"})

_DB_BACKUP_MAGIC = b"RLYDB001"
_SALT_LEN = 16
_NONCE_PREFIX_LEN = 8
_PBKDF2_ITERS = 600_000
_DEFAULT_CHUNK_SIZE = 1024 * 1024  # 1 MiB streaming AEAD chunks
_MAX_HEADER_BYTES = 65_536
_MAX_CHUNK_SIZE = 64 * 1024 * 1024
_GCM_TAG_LEN = 16


class BackupConfigurationError(ValueError):
    """Raised when backup database connection, schema, or key config is invalid."""


class BackupExecutionError(RuntimeError):
    """Raised when pg_dump, pg_restore verification, or encryption fails."""


class BackupAuthenticationError(BackupExecutionError):
    """Raised when AEAD authentication fails (wrong key, tamper, or truncation)."""


@dataclass(frozen=True)
class DbBackupResult:
    schema: str
    cadence: str
    dry_run: bool
    target_host: str
    target_port: int
    encrypted_file: Path | None
    meta_file: Path | None
    transport_sha256: str | None
    encrypted_bytes: int
    toc_entries_count: int
    pruned_files: list[Path]
    stale_temp_cleaned: list[Path]


CommandRunner = Callable[[list[str], dict[str, str]], subprocess.CompletedProcess[str]]


def _default_runner(cmd: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _derive_db_backup_key(
    passphrase: str, salt: bytes, *, iterations: int = _PBKDF2_ITERS
) -> bytes:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=iterations,
    )
    return kdf.derive(passphrase.encode("utf-8"))


def encrypt_db_dump_file(
    plain_path: Path,
    enc_path: Path,
    *,
    passphrase: str,
    schema: str,
    cadence: str,
    timestamp_utc: str,
    toc_entries_count: int,
    chunk_size: int = _DEFAULT_CHUNK_SIZE,
) -> dict[str, Any]:
    """Stream-encrypt a verified pg_dump custom archive with authenticated AES-256-GCM."""
    if len(passphrase) < MIN_ENCRYPTION_KEY_CHARS:
        raise BackupConfigurationError(
            f"BACKUP_ENCRYPTION_KEY must be at least {MIN_ENCRYPTION_KEY_CHARS} characters."
        )
    if chunk_size < 1 or chunk_size > _MAX_CHUNK_SIZE:
        raise BackupConfigurationError("chunk_size out of allowed bounds.")
    if not plain_path.exists() or plain_path.stat().st_size == 0:
        raise BackupExecutionError("Cannot encrypt missing or empty dump file.")

    salt = os.urandom(_SALT_LEN)
    nonce_prefix = os.urandom(_NONCE_PREFIX_LEN)
    key = _derive_db_backup_key(passphrase, salt, iterations=_PBKDF2_ITERS)
    aesgcm = AESGCM(key)

    header_obj: dict[str, Any] = {
        "version": 1,
        "alg": "AES-256-GCM-CHUNKED",
        "kdf": "PBKDF2-HMAC-SHA256",
        "iterations": _PBKDF2_ITERS,
        "schema": schema,
        "cadence": cadence,
        "timestamp_utc": timestamp_utc,
        "toc_entries_count": toc_entries_count,
        "chunk_size": chunk_size,
    }
    header_bytes = json.dumps(header_obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if len(header_bytes) > _MAX_HEADER_BYTES:
        raise BackupExecutionError("Encrypted backup header exceeds size cap.")

    tmp_enc_path = enc_path.with_suffix(".enc.tmp")
    fd = os.open(tmp_enc_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as out_f, plain_path.open("rb") as in_f:
            out_f.write(_DB_BACKUP_MAGIC)
            out_f.write(salt)
            out_f.write(nonce_prefix)
            out_f.write(struct.pack(">I", len(header_bytes)))
            out_f.write(header_bytes)

            chunk_index = 0
            current = in_f.read(chunk_size)
            while current:
                nxt = in_f.read(chunk_size)
                is_final = 1 if not nxt else 0
                nonce = nonce_prefix + struct.pack(">I", chunk_index)
                aad = header_bytes + struct.pack(">IB", chunk_index, is_final)
                ct = aesgcm.encrypt(nonce, current, aad)
                out_f.write(struct.pack(">BI", is_final, len(ct)))
                out_f.write(ct)
                chunk_index += 1
                current = nxt
        os.replace(tmp_enc_path, enc_path)
        with contextlib.suppress(OSError):
            os.chmod(enc_path, 0o600)
    except Exception:
        if tmp_enc_path.exists():
            tmp_enc_path.unlink()
        raise

    return header_obj


def decrypt_db_backup_file(
    enc_path: Path,
    out_plain_path: Path,
    *,
    passphrase: str,
) -> dict[str, Any]:
    """Authenticate and decrypt a chunked AES-256-GCM database backup, failing closed."""
    if not passphrase:
        raise BackupAuthenticationError("BACKUP_ENCRYPTION_KEY must not be empty.")
    if not enc_path.exists():
        raise BackupExecutionError(f"Encrypted backup not found: {enc_path}")

    tmp_out = out_plain_path.with_name(f".{out_plain_path.name}.dec.tmp")
    if tmp_out.exists():
        tmp_out.unlink()

    try:
        with enc_path.open("rb") as in_f:
            magic = in_f.read(len(_DB_BACKUP_MAGIC))
            if magic != _DB_BACKUP_MAGIC:
                raise BackupAuthenticationError("Invalid backup magic header.")
            salt = in_f.read(_SALT_LEN)
            nonce_prefix = in_f.read(_NONCE_PREFIX_LEN)
            raw_hlen = in_f.read(4)
            if (
                len(salt) != _SALT_LEN
                or len(nonce_prefix) != _NONCE_PREFIX_LEN
                or len(raw_hlen) != 4
            ):
                raise BackupAuthenticationError("Truncated encrypted backup header.")

            (header_len,) = struct.unpack(">I", raw_hlen)
            if header_len < 2 or header_len > _MAX_HEADER_BYTES:
                raise BackupAuthenticationError("Invalid encrypted backup header length.")

            header_bytes = in_f.read(header_len)
            if len(header_bytes) != header_len:
                raise BackupAuthenticationError("Truncated encrypted backup metadata header.")
            try:
                header_obj = json.loads(header_bytes.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise BackupAuthenticationError("Malformed encrypted backup JSON header.") from None

            if not isinstance(header_obj, dict):
                raise BackupAuthenticationError("Invalid encrypted backup metadata structure.")
            if header_obj.get("version") != 1 or header_obj.get("alg") != "AES-256-GCM-CHUNKED":
                raise BackupAuthenticationError("Unsupported encrypted backup format/algorithm.")
            if header_obj.get("iterations") != _PBKDF2_ITERS:
                raise BackupAuthenticationError("Invalid key-derivation iteration metadata.")
            chunk_size = header_obj.get("chunk_size")
            if (
                not isinstance(chunk_size, int)
                or isinstance(chunk_size, bool)
                or chunk_size < 1
                or chunk_size > _MAX_CHUNK_SIZE
            ):
                raise BackupAuthenticationError("Invalid chunk_size metadata.")
            try:
                validate_db_schema(str(header_obj.get("schema", "")))
            except ValueError:
                raise BackupAuthenticationError(
                    "Invalid schema metadata in backup header."
                ) from None

            key = _derive_db_backup_key(passphrase, salt, iterations=_PBKDF2_ITERS)
            aesgcm = AESGCM(key)

            fd = os.open(tmp_out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            saw_final = False
            chunk_index = 0
            with os.fdopen(fd, "wb") as out_f:
                while True:
                    frame_hdr = in_f.read(5)
                    if not frame_hdr:
                        break
                    if len(frame_hdr) != 5:
                        raise BackupAuthenticationError("Truncated encrypted chunk frame header.")
                    is_final, ct_len = struct.unpack(">BI", frame_hdr)
                    if is_final not in (0, 1):
                        raise BackupAuthenticationError("Invalid chunk termination flag.")
                    if ct_len <= _GCM_TAG_LEN or ct_len > chunk_size + _GCM_TAG_LEN:
                        raise BackupAuthenticationError("Invalid encrypted chunk length.")
                    ct = in_f.read(ct_len)
                    if len(ct) != ct_len:
                        raise BackupAuthenticationError("Truncated encrypted chunk ciphertext.")

                    nonce = nonce_prefix + struct.pack(">I", chunk_index)
                    aad = header_bytes + struct.pack(">IB", chunk_index, is_final)
                    try:
                        pt = aesgcm.decrypt(nonce, ct, aad)
                    except InvalidTag:
                        raise BackupAuthenticationError(
                            "AES-256-GCM authentication failed (wrong key, tampered data, "
                            "or modified metadata)."
                        ) from None
                    out_f.write(pt)
                    chunk_index += 1
                    if is_final == 1:
                        saw_final = True
                        break

                if not saw_final or chunk_index == 0:
                    raise BackupAuthenticationError(
                        "Encrypted backup is truncated or missing final chunk marker."
                    )
                if in_f.read(1):
                    raise BackupAuthenticationError(
                        "Unexpected trailing bytes after authenticated final chunk."
                    )

        os.replace(tmp_out, out_plain_path)
        with contextlib.suppress(OSError):
            os.chmod(out_plain_path, 0o600)
        return header_obj
    except Exception:
        if tmp_out.exists():
            tmp_out.unlink()
        raise


def resolve_pg_dump_env(
    raw_url: str,
    *,
    require_remote_tls: bool = True,
) -> tuple[str, int, dict[str, str], list[str]]:
    """Parse PostgreSQL DSN and extract PG* env vars without exposing passwords in argv."""
    cleaned = raw_url.strip()
    if not cleaned:
        raise BackupConfigurationError(
            "BACKUP_DATABASE_URL (or DATABASE_URL) must be set via environment."
        )
    try:
        parsed = make_url(cleaned)
    except (ArgumentError, ValueError):
        raise BackupConfigurationError("Backup PostgreSQL DSN is malformed.") from None

    if parsed.drivername not in _ALLOWED_SCHEMES:
        raise BackupConfigurationError(
            "Backup PostgreSQL DSN must use postgresql:// or postgres://."
        )
    if not parsed.host or not parsed.database:
        raise BackupConfigurationError("Backup PostgreSQL DSN must include host and database name.")

    query = dict(parsed.query)
    port = int(parsed.port or 5432)
    pgb_raw = query.get("pgbouncer")
    if isinstance(pgb_raw, (list, tuple)):
        pgb_raw = pgb_raw[0] if pgb_raw else None
    is_pgbouncer = port == 6543 or str(pgb_raw or "").strip().lower() in ("1", "true", "yes")
    if is_pgbouncer:
        raise BackupConfigurationError(
            "PgBouncer transaction pooler (port 6543 / pgbouncer=true) is incompatible with "
            "pg_dump. Use the Supabase Session Pooler (port 5432) or direct host."
        )

    raw_sslmode = query.get("sslmode")
    sslmode = raw_sslmode[0] if isinstance(raw_sslmode, (list, tuple)) else raw_sslmode
    norm_ssl = sslmode.strip().lower() if isinstance(sslmode, str) and sslmode.strip() else ""
    if (
        require_remote_tls
        and not is_local_db_host(parsed.host)
        and norm_ssl not in _REQUIRED_REMOTE_SSLMODES
    ):
        raise BackupConfigurationError(
            "Remote backup PostgreSQL DSN must specify sslmode=require, verify-ca, or verify-full."
        )

    pg_env: dict[str, str] = {
        "PGHOST": parsed.host,
        "PGPORT": str(port),
        "PGDATABASE": parsed.database,
    }
    if parsed.username:
        pg_env["PGUSER"] = parsed.username
    if norm_ssl:
        pg_env["PGSSLMODE"] = norm_ssl

    secrets: list[str] = [cleaned]
    if parsed.password:
        pg_env["PGPASSWORD"] = parsed.password
        secrets.append(parsed.password)
        secrets.append(unquote(parsed.password))

    return parsed.host, port, pg_env, secrets


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def cleanup_stale_temp_dumps(cadence_dir: Path, *, schema: str) -> list[Path]:
    """Remove crashed-run plaintext temp dumps inside cadence_dir (never unrelated files)."""
    if not cadence_dir.exists() or cadence_dir.is_symlink():
        return []
    root = cadence_dir.resolve()
    removed: list[Path] = []
    prefixes = (f".relay_{schema}_", f"relay_{schema}_")
    for candidate in cadence_dir.iterdir():
        if candidate.is_symlink() or not candidate.is_file():
            continue
        name = candidate.name
        if not (name.endswith(".dump.tmp") and name.startswith(prefixes)):
            continue
        if candidate.resolve().parent != root:
            continue
        candidate.unlink()
        removed.append(candidate)
    if removed:
        logger.warning(
            "Cleaned %d stale plaintext backup temp file(s) from %s",
            len(removed),
            root.name,
        )
    return removed


def prune_retention_directory(
    cadence_dir: Path,
    *,
    schema: str,
    keep_count: int,
) -> list[Path]:
    """Keep newest keep_count schema `.dump.enc` backups strictly inside cadence_dir."""
    if keep_count < 1 or not cadence_dir.exists() or cadence_dir.is_symlink():
        return []
    root = cadence_dir.resolve()
    prefix = f"relay_{schema}_"
    dumps = sorted(
        (
            p
            for p in cadence_dir.iterdir()
            if not p.is_symlink()
            and p.is_file()
            and p.name.startswith(prefix)
            and p.name.endswith(".dump.enc")
            and p.resolve().parent == root
        ),
        key=lambda p: p.name,
        reverse=True,
    )
    removed: list[Path] = []
    for old_dump in dumps[keep_count:]:
        stem = old_dump.name.removesuffix(".dump.enc")
        for candidate in (
            old_dump,
            cadence_dir / f"{stem}.dump.enc.meta.json",
            cadence_dir / f"{stem}.dump.enc.sha256",
        ):
            if (
                candidate.exists()
                and not candidate.is_symlink()
                and candidate.is_file()
                and candidate.resolve().parent == root
            ):
                candidate.unlink()
                removed.append(candidate)
    return removed


def _extract_backup_url(settings: Settings | None) -> str:
    env_url = os.environ.get("BACKUP_DATABASE_URL", "").strip()
    if env_url:
        return env_url
    cfg = settings or get_settings()
    if cfg.DATABASE_URL is not None:
        return cfg.DATABASE_URL.get_secret_value().strip()
    return ""


def _extract_encryption_key(explicit_key: str | None = None) -> str:
    raw = explicit_key if explicit_key is not None else os.environ.get("BACKUP_ENCRYPTION_KEY", "")
    return raw.strip()


def run_db_backup(
    *,
    output_dir: Path,
    cadence: str = "daily",
    schema: str | None = None,
    database_url: str | None = None,
    encryption_key: str | None = None,
    dry_run: bool = False,
    settings: Settings | None = None,
    runner: CommandRunner = _default_runner,
) -> DbBackupResult:
    """Create, verify, AEAD-encrypt, and rotate a logical PostgreSQL schema backup."""
    if cadence not in ("daily", "weekly"):
        raise BackupConfigurationError("cadence must be 'daily' or 'weekly'.")

    cfg = settings or get_settings()
    target_schema = validate_db_schema(schema or cfg.DB_SCHEMA)
    raw_url = database_url if database_url is not None else _extract_backup_url(cfg)
    host, port, pg_env, url_secrets = resolve_pg_dump_env(raw_url)
    all_secrets = list(dict.fromkeys([*url_secrets, *collect_redaction_secrets(cfg)]))

    key_val = _extract_encryption_key(encryption_key)
    if key_val:
        all_secrets.append(key_val)
    if not dry_run and len(key_val) < MIN_ENCRYPTION_KEY_CHARS:
        raise BackupConfigurationError(
            f"BACKUP_ENCRYPTION_KEY must be at least {MIN_ENCRYPTION_KEY_CHARS} characters."
        )

    keep_count = DAILY_RETENTION_COUNT if cadence == "daily" else WEEKLY_RETENTION_COUNT
    cadence_dir = output_dir / cadence
    if dry_run:
        return DbBackupResult(
            schema=target_schema,
            cadence=cadence,
            dry_run=True,
            target_host=host,
            target_port=port,
            encrypted_file=None,
            meta_file=None,
            transport_sha256=None,
            encrypted_bytes=0,
            toc_entries_count=0,
            pruned_files=[],
            stale_temp_cleaned=[],
        )

    output_dir.mkdir(parents=True, exist_ok=True)
    cadence_dir.mkdir(parents=True, exist_ok=True)
    for directory in (output_dir, cadence_dir):
        with contextlib.suppress(OSError):
            os.chmod(directory, 0o700)

    stale_cleaned = cleanup_stale_temp_dumps(cadence_dir, schema=target_schema)

    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    base_name = f"relay_{target_schema}_{ts}"
    plain_dump = cadence_dir / f".{base_name}.{os.getpid()}.dump.tmp"
    enc_path = cadence_dir / f"{base_name}.dump.enc"
    meta_path = cadence_dir / f"{base_name}.dump.enc.meta.json"

    # Never pass BACKUP_ENCRYPTION_KEY into child database tooling processes.
    pg_child_env = {**os.environ, **pg_env}
    pg_child_env.pop("BACKUP_ENCRYPTION_KEY", None)

    fd = os.open(plain_dump, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)

    try:
        dump_cmd = [
            "pg_dump",
            f"--schema={target_schema}",
            "--format=custom",
            "--no-owner",
            "--no-acl",
            "--file",
            str(plain_dump),
        ]
        try:
            dump_proc = runner(dump_cmd, pg_child_env)
        except FileNotFoundError as exc:
            raise BackupExecutionError(f"Required binary missing: {exc.filename}") from None
        if dump_proc.returncode != 0:
            err = redact_secrets(dump_proc.stderr.strip(), all_secrets)
            raise BackupExecutionError(f"pg_dump failed (exit {dump_proc.returncode}): {err}")
        if not plain_dump.exists() or plain_dump.stat().st_size == 0:
            raise BackupExecutionError("pg_dump produced an empty dump file.")

        verify_cmd = ["pg_restore", "--list", str(plain_dump)]
        try:
            verify_proc = runner(verify_cmd, pg_child_env)
        except FileNotFoundError as exc:
            raise BackupExecutionError(f"Required binary missing: {exc.filename}") from None
        if verify_proc.returncode != 0:
            err = redact_secrets(verify_proc.stderr.strip(), all_secrets)
            raise BackupExecutionError(
                f"pg_restore --list integrity verification failed "
                f"(exit {verify_proc.returncode}): {err}"
            )
        toc_entries = [
            ln
            for ln in verify_proc.stdout.splitlines()
            if ln.strip() and not ln.lstrip().startswith(";")
        ]
        if not toc_entries:
            raise BackupExecutionError("pg_restore --list returned zero archive entries.")

        encrypt_db_dump_file(
            plain_dump,
            enc_path,
            passphrase=key_val,
            schema=target_schema,
            cadence=cadence,
            timestamp_utc=ts,
            toc_entries_count=len(toc_entries),
        )
    finally:
        if plain_dump.exists():
            plain_dump.unlink()

    enc_digest = _sha256_file(enc_path)
    enc_size = enc_path.stat().st_size
    meta_payload = {
        "schema": target_schema,
        "cadence": cadence,
        "timestamp_utc": ts,
        "target_host": host,
        "target_port": port,
        "format": "pg_dump_custom_aes256_gcm_chunked",
        "authentication": "AES-256-GCM AEAD over header metadata, chunk sequence, and final marker",
        "toc_entries_count": len(toc_entries),
        "verified_pg_restore_list": True,
        "encrypted_file": enc_path.name,
        "transport_sha256_non_auth": enc_digest,
        "checksum_notice": (
            "transport_sha256_non_auth detects accidental transfer corruption only and does NOT "
            "provide cryptographic authenticity; rely on decrypt_db_backup_file AEAD verification."
        ),
        "encrypted_bytes": enc_size,
        "retention_keep": keep_count,
    }
    meta_path.write_text(json.dumps(meta_payload, indent=2) + "\n", encoding="utf-8")

    pruned = prune_retention_directory(cadence_dir, schema=target_schema, keep_count=keep_count)
    return DbBackupResult(
        schema=target_schema,
        cadence=cadence,
        dry_run=False,
        target_host=host,
        target_port=port,
        encrypted_file=enc_path,
        meta_file=meta_path,
        transport_sha256=enc_digest,
        encrypted_bytes=enc_size,
        toc_entries_count=len(toc_entries),
        pruned_files=pruned,
        stale_temp_cleaned=stale_cleaned,
    )


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="RELAY AEAD-encrypted PostgreSQL backup tool")
    parser.add_argument(
        "--schema", default=None, help="PostgreSQL schema name (defaults to DB_SCHEMA)"
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("/var/backups/relay/db"),
        help="Destination directory containing daily/ and weekly/ backup folders",
    )
    parser.add_argument("--cadence", choices=("daily", "weekly"), default="daily")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate configuration without executing pg_dump or writing backups",
    )
    parser.add_argument(
        "--decrypt",
        type=Path,
        default=None,
        help="Authenticate and decrypt a `.dump.enc` archive to `--output`",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Output plaintext path when running with `--decrypt`",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.decrypt is not None:
        if args.output is None:
            print("FAIL: --output is required with --decrypt.", file=sys.stderr)
            return 1
        enc_key = _extract_encryption_key()
        try:
            header = decrypt_db_backup_file(args.decrypt, args.output, passphrase=enc_key)
        except (BackupConfigurationError, BackupExecutionError, ValueError) as exc:
            print(f"FAIL: {exc}", file=sys.stderr)
            return 1
        print(
            f"DECRYPT_OK: schema={header['schema']} timestamp={header['timestamp_utc']} "
            f"out={args.output}"
        )
        return 0

    try:
        result = run_db_backup(
            output_dir=args.output_dir,
            cadence=args.cadence,
            schema=args.schema,
            dry_run=bool(args.dry_run),
        )
    except (BackupConfigurationError, BackupExecutionError, ValueError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1

    if result.dry_run:
        print(
            f"DRY_RUN_OK: schema={result.schema} cadence={result.cadence} "
            f"host={result.target_host}:{result.target_port}"
        )
    else:
        print(
            f"BACKUP_OK: file={result.encrypted_file} bytes={result.encrypted_bytes} "
            f"toc_entries={result.toc_entries_count} transport_sha256={result.transport_sha256} "
            f"pruned={len(result.pruned_files)}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
