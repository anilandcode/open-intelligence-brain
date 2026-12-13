#!/usr/bin/env python3
"""Inspect or decrypt an Open Brain .oib backup without Open Brain."""

import argparse
import base64
import getpass
import hashlib
import json
import os
import sys
import warnings
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

MAGIC = b"OIB_ENC_V1:"
SALT_SIZE = 16


def _decode_container(data: bytes) -> bytes:
    if not data.lstrip().startswith(b"{"):
        return data
    try:
        envelope = json.loads(data.decode("utf-8"))
    except (UnicodeError, ValueError) as exc:
        raise ValueError("Invalid .oib JSON envelope") from exc
    if "format" not in envelope:
        raise ValueError("Invalid .oib envelope: missing format marker")
    if envelope["format"] != "encrypted_v4":
        raise ValueError("Unsupported .oib envelope format")
    encoded = envelope.get("encrypted_data")
    if not isinstance(encoded, str) or not encoded:
        raise ValueError(
            "Invalid .oib envelope: expected a nonempty encrypted_data string"
        )
    try:
        return base64.b64decode(encoded, validate=True)
    except ValueError as exc:
        raise ValueError(
            "Invalid .oib envelope: encrypted_data is not valid Base64"
        ) from exc


def decrypt_backup(data: bytes, passphrase: str) -> dict:
    """Return the authenticated JSON payload from an .oib envelope or raw container."""
    container = _decode_container(data)
    if not container.startswith(MAGIC):
        if container.startswith(b"OIB_ENC_"):
            raise ValueError("Unsupported .oib container version")
        raise ValueError("Invalid .oib container: missing magic header")

    token_offset = len(MAGIC) + SALT_SIZE
    if len(container) <= token_offset:
        raise ValueError("Invalid .oib container: truncated salt or Fernet token")
    salt = container[len(MAGIC) : token_offset]
    derived = hashlib.pbkdf2_hmac(
        "sha256", passphrase.encode("utf-8"), salt, 100_000, 32
    )
    key = base64.urlsafe_b64encode(derived)
    try:
        plaintext = Fernet(key).decrypt(container[token_offset:])
    except InvalidToken as exc:
        raise ValueError(
            "Decryption failed: incorrect passphrase or corrupted backup"
        ) from exc
    try:
        payload = json.loads(plaintext.decode("utf-8"))
    except (UnicodeError, ValueError) as exc:
        raise ValueError("Decrypted backup is not valid UTF-8 JSON") from exc
    if not isinstance(payload, dict) or type(payload.get("schema_version")) is not int:
        raise ValueError("Invalid backup payload: expected an integer schema_version")
    if payload["schema_version"] not in (3, 4):
        raise ValueError(
            f"Unsupported backup schema version: {payload['schema_version']}"
        )
    return payload


def inspect_backup(payload: dict) -> dict:
    """Summarize an authenticated payload without printing its records."""
    return {
        "schema_version": payload["schema_version"],
        "workspace": payload.get("workspace"),
        "counts": {
            key: len(value) for key, value in payload.items() if isinstance(value, list)
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("inspect", "decrypt"))
    parser.add_argument("backup", type=Path, help="path to the encrypted .oib backup")
    parser.add_argument(
        "--passphrase",
        help="backup passphrase (prefer the hidden prompt or OIB_PASSPHRASE environment variable)",
    )
    args = parser.parse_args()
    try:
        data = args.backup.read_bytes()
        passphrase = (
            args.passphrase
            if args.passphrase is not None
            else os.getenv("OIB_PASSPHRASE")
        )
        if passphrase is None:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                passphrase = getpass.getpass("Backup passphrase: ")
        payload = decrypt_backup(data, passphrase)
    except (EOFError, KeyboardInterrupt, getpass.GetPassWarning):
        print(
            "oib_reader: no passphrase read; use a terminal or set OIB_PASSPHRASE",
            file=sys.stderr,
        )
        return 1
    except (OSError, ValueError) as exc:
        print(f"oib_reader: {exc}", file=sys.stderr)
        return 1
    result = inspect_backup(payload) if args.command == "inspect" else payload
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
