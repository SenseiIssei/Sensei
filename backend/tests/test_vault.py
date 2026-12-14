from __future__ import annotations

from sensei.config import settings
from sensei.security.vault import KeyVault


def test_set_get_roundtrip_and_encrypted_on_disk(tmp_path):
    path = tmp_path / "vault.json"
    v = KeyVault(path)
    v.set_key("openai", "sk-secret-123")
    assert v.get_key("openai") == "sk-secret-123"
    # Survives a reload (decrypted from disk).
    assert KeyVault(path).get_key("openai") == "sk-secret-123"
    # The key is NOT stored in plaintext.
    assert b"sk-secret-123" not in path.read_bytes()


def test_master_password(tmp_path):
    path = tmp_path / "vault.json"
    KeyVault(path, password="hunter2").set_key("openai", "sk-x")
    # Right password reads it back.
    assert KeyVault(path, password="hunter2").get_key("openai") == "sk-x"
    # Wrong password can't (returns empty, doesn't crash).
    assert KeyVault(path, password="nope").get_key("openai") == ""


def test_apply_to_settings(tmp_path):
    v = KeyVault(tmp_path / "vault.json")
    v.set_key("groq", "sk-groq")
    orig = settings.groq_api_key
    try:
        assert v.apply_to_settings() >= 1
        assert settings.groq_api_key == "sk-groq"
    finally:
        settings.groq_api_key = orig


def test_a_password_vault_uses_a_slow_key_with_its_own_salt(tmp_path):
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    KeyVault(a, password="hunter2").set_key("openai", "sk-x")
    KeyVault(b, password="hunter2").set_key("openai", "sk-x")
    assert a.read_bytes().startswith(b"SENSEI_VAULT2:")
    assert a.read_bytes()[14:30] != b.read_bytes()[14:30]  # a salt per file


def test_an_old_password_vault_still_opens_and_is_upgraded(tmp_path):
    import hashlib
    import json

    from sensei.security.crypto import LocalCrypto

    path = tmp_path / "vault.json"
    old_key = hashlib.sha256(b"sensei-vault:hunter2").digest()
    path.write_bytes(
        b"SENSEI_VAULT:" + LocalCrypto(key=old_key).encrypt(json.dumps({"openai": "sk-old"}))
    )
    assert KeyVault(path, password="hunter2").get_key("openai") == "sk-old"
    assert path.read_bytes().startswith(b"SENSEI_VAULT2:")
    assert KeyVault(path, password="hunter2").get_key("openai") == "sk-old"
    assert KeyVault(path, password="nope").get_key("openai") == ""
