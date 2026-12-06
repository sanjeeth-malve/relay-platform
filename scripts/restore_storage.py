"""Isolated encrypted Supabase Storage restore CLI for RELAY (Phase 10.4).

Restores encrypted Storage backup objects verified against `manifest.json` into
an explicitly specified target Supabase Storage URL and bucket. Never defaults to
production, never overwrites existing destination objects without explicit
confirmation, preserves exact object paths and content types, and verifies
restored object counts and SHA-256 checksums after upload.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from backend.core.config import Settings, get_settings
from backend.core.logging import redact_secrets
from backend.integrations.supabase_storage import (
    StorageConfigurationError,
    StorageError,
    StoragePathError,
    StorageUploadError,
    SupabaseStorageClient,
    normalize_object_path,
    validate_bucket_name,
)
from scripts.backup_storage import (
    MIN_ENCRYPTION_KEY_CHARS,
    decrypt_bytes,
    verify_storage_backup,
)

OVERWRITE_CONFIRM_TOKEN = "OVERWRITE_EXISTING_OBJECTS"
ALLOWED_ORIGINS_ENV_VAR = "STORAGE_RESTORE_ALLOWED_ORIGINS"
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1"})
_VALID_HOSTNAME_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$"
)


def normalize_storage_target_url(
    raw_url: str,
    *,
    require_https_remote: bool = True,
) -> tuple[str, str, str, int]:
    """Normalize a Storage target URL into (canonical_url, scheme, hostname, port)."""
    cleaned = raw_url.strip() if isinstance(raw_url, str) else ""
    if (
        not cleaned
        or not cleaned.isascii()
        or "\\" in cleaned
        or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned)
    ):
        raise StorageConfigurationError("Explicit valid ASCII target_url is required.")

    try:
        parsed = urlsplit(cleaned)
        port = parsed.port
    except ValueError:
        raise StorageConfigurationError("target_url is not a valid URL.") from None

    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise StorageConfigurationError("target_url must use https:// (or http:// for localhost).")
    if (
        parsed.username
        or parsed.password
        or "@" in parsed.netloc
        or parsed.query
        or parsed.fragment
    ):
        raise StorageConfigurationError(
            "target_url must not contain credentials, query parameters, or fragments."
        )
    if not parsed.netloc or not parsed.hostname:
        raise StorageConfigurationError("target_url must include a valid hostname.")
    if ":" in parsed.netloc and port is None:
        raise StorageConfigurationError("target_url contains a malformed port.")

    hostname = parsed.hostname.lower().rstrip(".")
    if not hostname or not _VALID_HOSTNAME_RE.match(hostname):
        raise StorageConfigurationError("target_url hostname is invalid.")

    if require_https_remote and scheme != "https" and hostname not in _LOOPBACK_HOSTS:
        raise StorageConfigurationError("Remote restore target_url must use https://.")

    effective_port = port if port is not None else (443 if scheme == "https" else 80)
    path = parsed.path.rstrip("/")
    canonical = f"{scheme}://{hostname}:{effective_port}{path}"
    return canonical, scheme, hostname, effective_port


def parse_allowed_restore_origins(
    raw_allowlist: str | Sequence[str] | None,
) -> set[tuple[str, str, int]]:
    """Parse STORAGE_RESTORE_ALLOWED_ORIGINS into normalized (scheme, host, port) tuples."""
    if raw_allowlist is None:
        raise StorageConfigurationError(
            f"{ALLOWED_ORIGINS_ENV_VAR} must be configured with permitted restore origins."
        )

    if isinstance(raw_allowlist, str):
        stripped = raw_allowlist.strip()
        if not stripped:
            raise StorageConfigurationError(f"{ALLOWED_ORIGINS_ENV_VAR} must not be empty.")
        tokens = [part.strip() for part in stripped.split(",")]
    else:
        tokens = [str(part).strip() for part in raw_allowlist]
        if not tokens:
            raise StorageConfigurationError(f"{ALLOWED_ORIGINS_ENV_VAR} must not be empty.")

    allowed: set[tuple[str, str, int]] = set()
    for token in tokens:
        if not token or "*" in token:
            raise StorageConfigurationError(
                f"{ALLOWED_ORIGINS_ENV_VAR} contains a malformed origin entry."
            )
        _, scheme, hostname, port = normalize_storage_target_url(token, require_https_remote=True)
        parsed_token = urlsplit(token)
        if parsed_token.path not in ("", "/"):
            raise StorageConfigurationError(
                f"{ALLOWED_ORIGINS_ENV_VAR} entries must be origins without paths."
            )
        allowed.add((scheme, hostname, port))

    if not allowed:
        raise StorageConfigurationError(f"{ALLOWED_ORIGINS_ENV_VAR} must not be empty.")
    return allowed


def validate_restore_target(
    *,
    target_url: str,
    configured_supabase_url: str | None,
    allowed_origins: str | Sequence[str] | None,
) -> tuple[str, tuple[str, str, int]]:
    """Enforce HTTPS, production-URL rejection, and exact-origin allowlist matching."""
    _, target_scheme, target_host, target_port = normalize_storage_target_url(
        target_url, require_https_remote=True
    )
    target_origin = (target_scheme, target_host, target_port)

    if isinstance(configured_supabase_url, str) and configured_supabase_url.strip():
        _, prod_scheme, prod_host, prod_port = normalize_storage_target_url(
            configured_supabase_url, require_https_remote=False
        )
        if target_origin == (prod_scheme, prod_host, prod_port):
            raise StorageConfigurationError(
                "Refusing to restore Storage into the configured SUPABASE_URL target."
            )

    allowed_set = parse_allowed_restore_origins(allowed_origins)
    if target_origin not in allowed_set:
        raise StorageConfigurationError(
            f"Restore target origin '{target_scheme}://{target_host}:{target_port}' "
            f"is not in {ALLOWED_ORIGINS_ENV_VAR}."
        )

    return target_url.strip().rstrip("/"), target_origin


@dataclass(frozen=True)
class StorageRestoreSummary:
    backup_dir: Path
    target_url: str
    target_bucket: str
    total_manifest_objects: int
    restored: int
    verified_restored: int
    existing_conflicts: list[str] = field(default_factory=list)
    failed_uploads: list[str] = field(default_factory=list)
    checksum_mismatches: list[str] = field(default_factory=list)
    count_mismatch: bool = False
    dry_run: bool = False

    @property
    def ok(self) -> bool:
        return not (
            self.existing_conflicts
            or self.failed_uploads
            or self.checksum_mismatches
            or self.count_mismatch
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "backup_dir": str(self.backup_dir),
            "target_url": self.target_url,
            "target_bucket": self.target_bucket,
            "total_manifest_objects": self.total_manifest_objects,
            "restored": self.restored,
            "verified_restored": self.verified_restored,
            "existing_conflicts": list(self.existing_conflicts),
            "failed_uploads": list(self.failed_uploads),
            "checksum_mismatches": list(self.checksum_mismatches),
            "count_mismatch": self.count_mismatch,
            "dry_run": self.dry_run,
        }

    def format_text(self) -> str:
        status = "PASS" if self.ok else "FAIL"
        prefix = "STORAGE_RESTORE_DRY_RUN" if self.dry_run else f"STORAGE_RESTORE_{status}"
        return (
            f"{prefix}: target_bucket={self.target_bucket} "
            f"manifest_objects={self.total_manifest_objects} restored={self.restored} "
            f"verified={self.verified_restored} conflicts={len(self.existing_conflicts)} "
            f"failed={len(self.failed_uploads)} checksum_err={len(self.checksum_mismatches)} "
            f"count_mismatch={self.count_mismatch}"
        )


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _is_existing_object_error(exc: StorageUploadError) -> bool:
    msg = exc.message.lower()
    return "http 409" in msg or "already exists" in msg or "duplicate" in msg


async def run_storage_restore(
    *,
    backup_dir: Path,
    target_url: str,
    target_bucket: str,
    target_secret_key: str,
    encryption_key: str,
    storage_client: SupabaseStorageClient | Any | None = None,
    overwrite: bool = False,
    confirm_overwrite: bool = False,
    dry_run: bool = False,
    configured_supabase_url: str | None = None,
    allowed_origins: str | Sequence[str] | None = None,
) -> StorageRestoreSummary:
    """Verify an encrypted Storage backup and restore it into an explicit target bucket."""
    resolved_prod_url = (
        configured_supabase_url
        if configured_supabase_url is not None
        else get_settings().SUPABASE_URL
    )
    resolved_allowlist = (
        allowed_origins if allowed_origins is not None else os.environ.get(ALLOWED_ORIGINS_ENV_VAR)
    )
    cleaned_url, _ = validate_restore_target(
        target_url=target_url,
        configured_supabase_url=resolved_prod_url,
        allowed_origins=resolved_allowlist,
    )
    cleaned_bucket = validate_bucket_name(target_bucket)

    enc_key = encryption_key.strip()
    if len(enc_key) < MIN_ENCRYPTION_KEY_CHARS:
        raise StorageConfigurationError(
            f"BACKUP_ENCRYPTION_KEY must be at least {MIN_ENCRYPTION_KEY_CHARS} characters."
        )

    if overwrite and not confirm_overwrite:
        raise StorageConfigurationError(
            "Overwrite requested without explicit confirmation (confirm_overwrite=True)."
        )

    secret = target_secret_key.strip() if isinstance(target_secret_key, str) else ""
    if not dry_run and not secret:
        raise StorageConfigurationError(
            "Target Storage secret key must be provided via environment variable."
        )

    verify_report = verify_storage_backup(backup_dir, encryption_key=enc_key)
    if not verify_report.ok:
        raise StorageConfigurationError(
            f"Backup verification failed prior to restore: {verify_report.format_text()}"
        )

    manifest_path = backup_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    objects_map: dict[str, dict[str, Any]] = manifest["objects"]

    if dry_run:
        return StorageRestoreSummary(
            backup_dir=backup_dir,
            target_url=cleaned_url,
            target_bucket=cleaned_bucket,
            total_manifest_objects=len(objects_map),
            restored=0,
            verified_restored=0,
            dry_run=True,
        )

    owns_client = storage_client is None
    if owns_client:
        target_settings = Settings(
            AUTH_MODE="prod" if cleaned_url.startswith("https://") else "dev",
            SUPABASE_URL=cleaned_url,
            SUPABASE_SECRET_KEY=secret,
            STORAGE_BUCKET=cleaned_bucket,
            _env_file=None,
        )
        client_ctx: Any = SupabaseStorageClient(target_settings)
    else:
        client_ctx = None

    restored_paths: list[tuple[str, str, int]] = []
    existing_conflicts: list[str] = []
    failed_uploads: list[str] = []
    checksum_mismatches: list[str] = []
    verified_restored = 0

    async def _execute(client: SupabaseStorageClient | Any) -> None:
        nonlocal verified_restored
        for raw_path, entry in objects_map.items():
            try:
                clean_path = normalize_object_path(str(entry["storage_path"]))
            except StoragePathError:
                failed_uploads.append(str(raw_path))
                continue

            enc_file = (backup_dir / str(entry["encrypted_relpath"])).resolve()
            plaintext = decrypt_bytes(enc_file.read_bytes(), enc_key)
            content_type = str(entry.get("content_type") or "application/octet-stream")
            expected_sha = str(entry["plaintext_sha256"])
            expected_size = int(entry["downloaded_size_bytes"])

            try:
                await client.upload_object(
                    clean_path,
                    plaintext,
                    content_type,
                    upsert=bool(overwrite and confirm_overwrite),
                )
            except StorageUploadError as exc:
                if not overwrite and _is_existing_object_error(exc):
                    existing_conflicts.append(clean_path)
                else:
                    failed_uploads.append(clean_path)
                continue
            except StorageError:
                failed_uploads.append(clean_path)
                continue

            restored_paths.append((clean_path, expected_sha, expected_size))

        for clean_path, expected_sha, expected_size in restored_paths:
            try:
                downloaded = await client.download_object(clean_path)
            except StorageError:
                checksum_mismatches.append(clean_path)
                continue
            if (
                downloaded.size_bytes != expected_size
                or _sha256_bytes(downloaded.content) != expected_sha
            ):
                checksum_mismatches.append(clean_path)
                continue
            verified_restored += 1

    if owns_client:
        async with client_ctx as managed_client:
            await _execute(managed_client)
    else:
        await _execute(storage_client)

    count_mismatch = verified_restored != len(objects_map)
    return StorageRestoreSummary(
        backup_dir=backup_dir,
        target_url=cleaned_url,
        target_bucket=cleaned_bucket,
        total_manifest_objects=len(objects_map),
        restored=len(restored_paths),
        verified_restored=verified_restored,
        existing_conflicts=existing_conflicts,
        failed_uploads=failed_uploads,
        checksum_mismatches=checksum_mismatches,
        count_mismatch=count_mismatch,
        dry_run=False,
    )


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="RELAY isolated encrypted Supabase Storage restore tool"
    )
    parser.add_argument("--backup-dir", type=Path, required=True)
    parser.add_argument("--target-url", required=True)
    parser.add_argument("--target-bucket", required=True)
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--confirm-overwrite", default="")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true")
    return parser.parse_args(argv)


async def _run_cli(args: argparse.Namespace) -> int:
    enc_key = os.environ.get("BACKUP_ENCRYPTION_KEY", "").strip()
    target_secret = (
        os.environ.get("TARGET_SUPABASE_SECRET_KEY", "").strip()
        or os.environ.get("SUPABASE_SECRET_KEY", "").strip()
    )
    confirm_overwrite = bool(
        args.overwrite and args.confirm_overwrite.strip() == OVERWRITE_CONFIRM_TOKEN
    )
    summary = await run_storage_restore(
        backup_dir=args.backup_dir,
        target_url=args.target_url,
        target_bucket=args.target_bucket,
        target_secret_key=target_secret,
        encryption_key=enc_key,
        overwrite=bool(args.overwrite),
        confirm_overwrite=confirm_overwrite,
        dry_run=bool(args.dry_run),
    )
    if args.json:
        print(json.dumps(summary.to_dict(), indent=2))
    else:
        print(summary.format_text())
    return 0 if summary.ok else 1


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    settings = get_settings()
    secrets = []
    for candidate in (
        os.environ.get("BACKUP_ENCRYPTION_KEY", "").strip(),
        os.environ.get("TARGET_SUPABASE_SECRET_KEY", "").strip(),
        os.environ.get("SUPABASE_SECRET_KEY", "").strip(),
    ):
        if candidate:
            secrets.append(candidate)
    if getattr(settings, "SUPABASE_SECRET_KEY", None):
        raw = settings.SUPABASE_SECRET_KEY.get_secret_value().strip()
        if raw:
            secrets.append(raw)
    try:
        return asyncio.run(_run_cli(args))
    except Exception as exc:
        print(f"FAIL: {redact_secrets(str(exc), secrets)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
