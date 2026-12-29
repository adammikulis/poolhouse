"""Shared keystore fixture helper for tests."""

import keyring
from onboard_support import FileKeyring


def setup_keystore(tmp_path, monkeypatch):
    """Set up a file-backed keystore for testing.
    
    Returns the path to the keystore file and a restore function.
    Call the returned restore function to restore the previous backend.
    """
    keystore_path = tmp_path / "keystore.json"
    monkeypatch.setenv("POOLHOUSE_TEST_KEYRING", str(keystore_path))
    before = keyring.get_keyring()
    keyring.set_keyring(FileKeyring())
    
    def restore():
        keyring.set_keyring(before)
    
    return keystore_path, restore
