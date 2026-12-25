"""Secret stores (AI-10) and logging (Q-8). The real Windows Credential Manager is never touched."""
from __future__ import annotations

import logging

import pytest

from meetmerge.contracts.paths import AppPaths
from meetmerge.contracts.settings import SECRET_MCP_HTTP_TOKEN, SECRET_SUMMARY_API_KEY
from meetmerge.storage import open_secret_store, register_secret, setup_logging
from meetmerge.storage.logging_setup import MASK, redact
from meetmerge.storage.secrets import FileSecretStore, KeyringSecretStore, home_hash


def test_tests_get_the_file_backend_inside_the_test_folder(paths):
    store = open_secret_store(paths)
    assert isinstance(store, FileSecretStore)
    assert store.get(SECRET_MCP_HTTP_TOKEN) is None
    store.set(SECRET_MCP_HTTP_TOKEN, "tok-123")
    store.set(SECRET_SUMMARY_API_KEY, "key-456")
    assert (paths.home / ".test-secrets.json").exists()
    assert open_secret_store(paths).get(SECRET_MCP_HTTP_TOKEN) == "tok-123"  # another process reads the same value
    store.delete(SECRET_MCP_HTTP_TOKEN)
    store.delete(SECRET_MCP_HTTP_TOKEN)  # deleting twice is fine
    assert store.get(SECRET_MCP_HTTP_TOKEN) is None and store.get(SECRET_SUMMARY_API_KEY) == "key-456"
    store.set(SECRET_SUMMARY_API_KEY, "")  # empty = remove
    assert store.get(SECRET_SUMMARY_API_KEY) is None


def test_keyring_backend_is_the_default_and_names_carry_the_folder_hash(paths, monkeypatch):
    """Runs against a fake keyring module function set, so no real credential is read or written."""
    import keyring
    from keyring.errors import PasswordDeleteError

    vault: dict[tuple[str, str], str] = {}

    def fake_delete(service, name):
        if (service, name) not in vault:
            raise PasswordDeleteError("not found")
        del vault[(service, name)]

    monkeypatch.setattr(keyring, "get_password", lambda service, name: vault.get((service, name)))
    monkeypatch.setattr(keyring, "set_password", lambda service, name, value: vault.__setitem__((service, name), value))
    monkeypatch.setattr(keyring, "delete_password", fake_delete)
    monkeypatch.setenv("MEETMERGE_SECRET_BACKEND", "keyring")

    store = open_secret_store(paths)
    assert isinstance(store, KeyringSecretStore)
    store.set(SECRET_MCP_HTTP_TOKEN, "tok-abc")
    ((service, name),) = vault.keys()
    assert service == "MeetMerge" and name == f"{SECRET_MCP_HTTP_TOKEN}@{home_hash(paths.home)}"
    assert store.get(SECRET_MCP_HTTP_TOKEN) == "tok-abc"
    other = KeyringSecretStore(paths.home / "another-folder")  # a different data folder never sees it
    assert other.get(SECRET_MCP_HTTP_TOKEN) is None
    other.set(SECRET_MCP_HTTP_TOKEN, "other")
    assert store.get(SECRET_MCP_HTTP_TOKEN) == "tok-abc" and len(vault) == 2
    store.delete(SECRET_MCP_HTTP_TOKEN)
    store.delete(SECRET_MCP_HTTP_TOKEN)
    assert store.get(SECRET_MCP_HTTP_TOKEN) is None and other.get(SECRET_MCP_HTTP_TOKEN) == "other"


@pytest.fixture
def clean_logging():
    yield
    root = logging.getLogger()
    for h in list(root.handlers):
        if getattr(h, "_meetmerge_handler", False):
            root.removeHandler(h)
            h.close()


def test_log_file_per_process_and_secrets_are_masked(paths: AppPaths, clean_logging):
    setup_logging(paths, "worker")
    setup_logging(paths, "worker")  # calling again does not double the lines
    log = logging.getLogger("meetmerge.test")
    register_secret("s3cr3t-value-xyz")
    log.info("job %s finished, %d segments", 7, 12)
    log.warning("connecting with Authorization: Bearer abcDEF123456789xyz")
    log.warning("token=abcdef123456 and api_key: 'sk-proj-ABCDEFGHIJKLMNOPQRST' url /t/AbCdEfGhIjKlMnOpQrStUv/mcp")
    log.error("the value is %s here", "s3cr3t-value-xyz")
    try:
        raise RuntimeError("failed with password=hunter2222")
    except RuntimeError:
        log.exception("crash")
    for h in logging.getLogger().handlers:
        h.flush()
    text = (paths.logs_dir / "worker.log").read_text(encoding="utf-8")
    assert text.count("job 7 finished, 12 segments") == 1
    for leaked in ("abcDEF123456789xyz", "abcdef123456", "sk-proj-ABCDEFGHIJKLMNOPQRST", "AbCdEfGhIjKlMnOpQrStUv", "s3cr3t-value-xyz", "hunter2222"):
        assert leaked not in text, leaked
    assert text.count(MASK) >= 6 and "RuntimeError" in text
    assert redact("nothing secret: 12 segments in 3.4 s") == "nothing secret: 12 segments in 3.4 s"
    with pytest.raises(ValueError):
        setup_logging(paths, "nonsense")


def test_logs_rotate_at_2_mb_and_keep_5_files(paths, clean_logging):
    from meetmerge.storage import logging_setup

    setup_logging(paths, "app")
    handler = next(h for h in logging.getLogger().handlers if getattr(h, "_meetmerge_handler", False))
    assert handler.maxBytes == 2 * 1024 * 1024 and handler.backupCount == 5
    assert logging_setup.PROCESS_NAMES == ("app", "recorder", "worker", "mcp")
