"""Secret stores (AI-10). OWNER: B.

KeyringSecretStore keeps secrets in Windows Credential Manager. FileSecretStore is for tests only
(MEETMERGE_SECRET_BACKEND=file -> <home>/.test-secrets.json). The credential name contains a short
hash of the data folder, so a test folder can never read or replace the real token.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path

from ..contracts.paths import ENV_SECRET_BACKEND, AppPaths

SERVICE_NAME = "MeetMerge"
TEST_SECRETS_FILE = ".test-secrets.json"


def home_hash(home: Path) -> str:
    text = os.path.normcase(os.path.abspath(str(home)))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:10]


class SecretStoreError(Exception):
    pass


class KeyringSecretStore:
    def __init__(self, home: Path) -> None:
        self._suffix = home_hash(home)

    def credential_name(self, name: str) -> str:
        return f"{name}@{self._suffix}"

    def get(self, name: str) -> str | None:
        import keyring
        from keyring.errors import KeyringError

        try:
            return keyring.get_password(SERVICE_NAME, self.credential_name(name))
        except KeyringError as e:
            raise SecretStoreError(f"Windows could not read the stored secret: {e}") from e

    def set(self, name: str, value: str) -> None:
        import keyring
        from keyring.errors import KeyringError

        if not value:
            self.delete(name)
            return
        try:
            keyring.set_password(SERVICE_NAME, self.credential_name(name), value)
        except KeyringError as e:
            raise SecretStoreError(f"Windows could not store the secret: {e}") from e

    def delete(self, name: str) -> None:
        import keyring
        from keyring.errors import KeyringError, PasswordDeleteError

        try:
            keyring.delete_password(SERVICE_NAME, self.credential_name(name))
        except PasswordDeleteError:
            pass  # was not there
        except KeyringError as e:
            raise SecretStoreError(f"Windows could not remove the secret: {e}") from e


class FileSecretStore:
    """Plain JSON file. Tests only: it is NOT protected."""

    def __init__(self, file: Path) -> None:
        self._file = Path(file)
        self._lock = threading.Lock()

    def _read(self) -> dict[str, str]:
        try:
            data = json.loads(self._file.read_text(encoding="utf-8"))
            return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write(self, data: dict[str, str]) -> None:
        self._file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._file.with_name(self._file.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        os.replace(tmp, self._file)

    def get(self, name: str) -> str | None:
        with self._lock:
            return self._read().get(name)

    def set(self, name: str, value: str) -> None:
        with self._lock:
            data = self._read()
            if value:
                data[name] = value
            else:
                data.pop(name, None)
            self._write(data)

    def delete(self, name: str) -> None:
        with self._lock:
            data = self._read()
            if name in data:
                del data[name]
                self._write(data)


def open_secret_store(paths: AppPaths) -> KeyringSecretStore | FileSecretStore:
    if os.environ.get(ENV_SECRET_BACKEND, "keyring").strip().lower() == "file":
        return FileSecretStore(paths.home / TEST_SECRETS_FILE)
    return KeyringSecretStore(paths.home)
