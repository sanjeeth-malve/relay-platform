"""Ephemeral AES-256-GCM encryption for sensitive email outbox delivery context."""

from __future__ import annotations

import base64
import binascii
import json
import os
from typing import Any
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from backend.core.config import Settings
from backend.core.errors import ServiceUnavailableError

_ENVELOPE_VERSION = "v1"
_NONCE_BYTES = 12  # 96-bit random nonce
_KEY_BYTES = 32  # AES-256


class EmailEncryptionError(ServiceUnavailableError):
    """Fail-closed error for missing, malformed, or incompatible email encryption state."""

    code = "EMAIL_ENCRYPTION_ERROR"


def _decode_key_bytes(raw_b64: str, *, key_id: str) -> bytes:
    cleaned = raw_b64.strip()
    if not cleaned:
        raise EmailEncryptionError(f"Encryption key '{key_id}' is empty.")
    try:
        # Accept both standard base64 and urlsafe base64
        decoded = (
            base64.urlsafe_b64decode(cleaned)
            if "-" in cleaned or "_" in cleaned
            else base64.b64decode(cleaned, validate=True)
        )
    except (binascii.Error, ValueError) as exc:
        raise EmailEncryptionError(f"Encryption key '{key_id}' is malformed.") from exc
    if len(decoded) != _KEY_BYTES:
        raise EmailEncryptionError(
            f"Encryption key '{key_id}' must decode to exactly {_KEY_BYTES} bytes."
        )
    return decoded


def parse_encryption_keyring(settings: Settings) -> tuple[str, dict[str, bytes]]:
    """Parse and validate active key ID and versioned 32-byte keys; fail closed on any error."""
    active_key_id = settings.EMAIL_PAYLOAD_ENCRYPTION_KEY_ID.strip()
    if not active_key_id or ":" in active_key_id:
        raise EmailEncryptionError(
            "EMAIL_PAYLOAD_ENCRYPTION_KEY_ID is missing or contains invalid characters."
        )
    raw_keys_secret = settings.EMAIL_PAYLOAD_ENCRYPTION_KEYS
    if raw_keys_secret is None or not raw_keys_secret.get_secret_value().strip():
        raise EmailEncryptionError("EMAIL_PAYLOAD_ENCRYPTION_KEYS is not configured.")

    try:
        parsed = json.loads(raw_keys_secret.get_secret_value())
    except json.JSONDecodeError as exc:
        raise EmailEncryptionError("EMAIL_PAYLOAD_ENCRYPTION_KEYS must be valid JSON.") from exc

    if not isinstance(parsed, dict) or not parsed:
        raise EmailEncryptionError("EMAIL_PAYLOAD_ENCRYPTION_KEYS must be a non-empty JSON object.")

    keyring: dict[str, bytes] = {}
    for raw_kid, raw_val in parsed.items():
        if not isinstance(raw_kid, str) or not isinstance(raw_val, str):
            raise EmailEncryptionError("EMAIL_PAYLOAD_ENCRYPTION_KEYS entries must be strings.")
        kid = raw_kid.strip()
        if not kid or ":" in kid:
            raise EmailEncryptionError("Encryption key IDs must be non-empty and free of ':'.")
        keyring[kid] = _decode_key_bytes(raw_val, key_id=kid)

    if active_key_id not in keyring:
        raise EmailEncryptionError(
            f"Active encryption key ID '{active_key_id}' is not present in keyring."
        )
    return active_key_id, keyring


def _build_aad(
    *,
    key_id: str,
    outbox_id: UUID,
    organization_id: UUID,
    correlation_type: str | None,
    correlation_id: UUID | None,
) -> bytes:
    """Bind ciphertext to outbox row, organization, correlation, and key version."""
    corr_t = correlation_type or ""
    corr_id = str(correlation_id) if correlation_id is not None else ""
    return (
        f"email_outbox:{_ENVELOPE_VERSION}:{key_id}:{outbox_id}:{organization_id}:{corr_t}:{corr_id}"
    ).encode()


def encrypt_email_context(
    plaintext_payload: dict[str, Any],
    *,
    outbox_id: UUID,
    organization_id: UUID,
    correlation_type: str | None,
    correlation_id: UUID | None,
    settings: Settings,
) -> tuple[str, str]:
    """Encrypt sensitive delivery context with AES-256-GCM; returns (envelope, key_id)."""
    active_key_id, keyring = parse_encryption_keyring(settings)
    key_bytes = keyring[active_key_id]
    nonce = os.urandom(_NONCE_BYTES)
    aad = _build_aad(
        key_id=active_key_id,
        outbox_id=outbox_id,
        organization_id=organization_id,
        correlation_type=correlation_type,
        correlation_id=correlation_id,
    )
    plaintext_bytes = json.dumps(plaintext_payload, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    ciphertext = AESGCM(key_bytes).encrypt(nonce, plaintext_bytes, aad)
    nonce_b64 = base64.urlsafe_b64encode(nonce).decode("ascii")
    ct_b64 = base64.urlsafe_b64encode(ciphertext).decode("ascii")
    return f"{_ENVELOPE_VERSION}:{active_key_id}:{nonce_b64}:{ct_b64}", active_key_id


def decrypt_email_context(
    envelope: str,
    *,
    outbox_id: UUID,
    organization_id: UUID,
    correlation_type: str | None,
    correlation_id: UUID | None,
    settings: Settings,
    expected_key_id: str | None = None,
) -> dict[str, Any]:
    """Decrypt and authenticate an email_outbox encrypted_context envelope."""
    parts = envelope.split(":")
    if len(parts) != 4 or parts[0] != _ENVELOPE_VERSION:
        raise EmailEncryptionError("Encrypted email context envelope is malformed.")
    _ver, key_id, nonce_b64, ct_b64 = parts
    if expected_key_id is not None and key_id != expected_key_id:
        raise EmailEncryptionError("Envelope key_id does not match outbox encryption_key_id.")

    _active_key_id, keyring = parse_encryption_keyring(settings)
    key_bytes = keyring.get(key_id)
    if key_bytes is None:
        raise EmailEncryptionError(f"Decryption key '{key_id}' is not available in keyring.")

    try:
        nonce = base64.urlsafe_b64decode(nonce_b64)
        ciphertext = base64.urlsafe_b64decode(ct_b64)
    except (binascii.Error, ValueError) as exc:
        raise EmailEncryptionError("Encrypted email context payload is corrupted.") from exc

    if len(nonce) != _NONCE_BYTES:
        raise EmailEncryptionError("Encrypted email context nonce length is invalid.")

    aad = _build_aad(
        key_id=key_id,
        outbox_id=outbox_id,
        organization_id=organization_id,
        correlation_type=correlation_type,
        correlation_id=correlation_id,
    )
    try:
        plaintext_bytes = AESGCM(key_bytes).decrypt(nonce, ciphertext, aad)
    except InvalidTag as exc:
        raise EmailEncryptionError(
            "Encrypted email context authentication failed (AAD or ciphertext mismatch)."
        ) from exc

    try:
        parsed = json.loads(plaintext_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EmailEncryptionError("Decrypted email context is not valid JSON.") from exc
    if not isinstance(parsed, dict):
        raise EmailEncryptionError("Decrypted email context must be a JSON object.")
    return parsed


def reencrypt_email_context(
    envelope: str,
    *,
    outbox_id: UUID,
    organization_id: UUID,
    correlation_type: str | None,
    correlation_id: UUID | None,
    settings: Settings,
) -> tuple[str, str]:
    """Decrypt with existing key_id and re-encrypt with active EMAIL_PAYLOAD_ENCRYPTION_KEY_ID."""
    payload = decrypt_email_context(
        envelope,
        outbox_id=outbox_id,
        organization_id=organization_id,
        correlation_type=correlation_type,
        correlation_id=correlation_id,
        settings=settings,
    )
    return encrypt_email_context(
        payload,
        outbox_id=outbox_id,
        organization_id=organization_id,
        correlation_type=correlation_type,
        correlation_id=correlation_id,
        settings=settings,
    )
