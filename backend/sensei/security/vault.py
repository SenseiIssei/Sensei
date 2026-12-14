"""Encrypted API-key vault.

Stores provider API keys encrypted at rest with AES (via ``LocalCrypto``) so
keys never sit in plaintext on disk. Encryption key is derived from an optional
master password (``SENSEI_VAULT_PASSWORD``) or, by default, the machine key.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path

from sensei.config import settings
from sensei.security.crypto import LocalCrypto

logger = logging.getLogger(__name__)

_MAGIC = b"SENSEI_VAULT:"  # machine key, or before 0.3.4 a fast hash of the password
_MAGIC_V2 = b"SENSEI_VAULT2:"  # password: PBKDF2 with a random salt, the salt follows
_ROUNDS = 600_000


class KeyVault:
    def __init__(self, path: Path | str | None = None, password: str | None = None):
        self.path = Path(path) if path is not None else settings.vault_path
        self._password = settings.vault_password if password is None else password
        self._salt = b""
        self._crypto = LocalCrypto()  # machine-derived key, unless a password is set
        self._data: dict[str, str] = {}
        self._load()

    def _with_password(self, salt: bytes) -> LocalCrypto:
        # A password is guessed offline once somebody has the file, so the key
        # has to be slow to derive. PBKDF2 needs no memory to speak of, which
        # matters more here than the edge scrypt would have.
        key = hashlib.pbkdf2_hmac("sha256", self._password.encode("utf-8"), salt, _ROUNDS)
        self._salt = salt
        return LocalCrypto(key=key)

    def _load(self) -> None:
        if not self.path.exists():
            if self._password:
                self._crypto = self._with_password(os.urandom(16))
            return
        try:
            blob = self.path.read_bytes()
            if blob.startswith(_MAGIC_V2):
                salt, sealed = (
                    blob[len(_MAGIC_V2) : len(_MAGIC_V2) + 16],
                    blob[len(_MAGIC_V2) + 16 :],
                )
                self._crypto = self._with_password(salt)
                self._data = json.loads(self._crypto.decrypt(sealed))
            elif blob.startswith(_MAGIC):
                if self._password:
                    # Up to 0.3.3 the key was one SHA-256 of the password. Read
                    # that once, then write it again the slow way.
                    legacy = hashlib.sha256(
                        b"sensei-vault:" + self._password.encode("utf-8")
                    ).digest()
                    self._data = json.loads(LocalCrypto(key=legacy).decrypt(blob[len(_MAGIC) :]))
                    self._crypto = self._with_password(os.urandom(16))
                    self._save()
                else:
                    self._data = json.loads(self._crypto.decrypt(blob[len(_MAGIC) :]))
        except Exception as exc:  # wrong password / corrupt / tampered
            logger.warning("Could not read key vault (%s) — ignoring.", exc)
            self._data = {}
            if self._password and not self._salt:
                self._crypto = self._with_password(os.urandom(16))

    def _save(self) -> None:
        head = _MAGIC_V2 + self._salt if self._password else _MAGIC
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_bytes(head + self._crypto.encrypt(json.dumps(self._data)))
        except OSError as exc:
            logger.warning("Could not write key vault: %s", exc)

    def set_key(self, provider: str, key: str) -> None:
        self._data[provider] = key
        self._save()

    def get_key(self, provider: str) -> str:
        return self._data.get(provider, "")

    def providers(self) -> list[str]:
        return list(self._data.keys())

    def apply_to_settings(self) -> int:
        """Populate ``settings.<provider>_api_key`` from the vault. Returns count."""
        applied = 0
        for provider, key in self._data.items():
            attr = f"{provider}_api_key"
            if key and hasattr(settings, attr):
                setattr(settings, attr, key)
                applied += 1
        return applied


_vault: KeyVault | None = None


def get_vault() -> KeyVault:
    global _vault
    if _vault is None:
        _vault = KeyVault()
    return _vault
