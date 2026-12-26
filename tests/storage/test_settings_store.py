"""TomlSettingsStore (CFG-1): defaults, round trip, unknown keys and comments, broken files, validation."""
from __future__ import annotations

import dataclasses

import pytest
import tomlkit

from meetmerge.contracts.settings import GPU_JOB_PRESET_COMMAND, Settings
from meetmerge.storage import SettingsError, open_settings_store
from meetmerge.storage.settings_store import settings_from_dict, settings_to_dict, validate_settings


def test_missing_file_gives_defaults_and_writes_nothing(paths):
    store = open_settings_store(paths)
    assert store.load() == Settings() and store.last_load_problem() is None
    assert not paths.settings_file.exists()
    assert validate_settings(Settings()) == []  # the defaults themselves are valid (CFG-3)


def test_round_trip_of_every_key(paths):
    store = open_settings_store(paths)
    s = Settings()
    s.general.user_name = "Alex"
    s.general.start_with_windows = True
    s.recording.sample_rate = 48000
    s.recording.flush_seconds = 0.5
    s.recording.silence_threshold_db = -55.5
    s.storage.retention_days = 30
    s.transcription.default_engine = "remote"
    s.transcription.fallback_order = ["remote", "local"]
    s.transcription.vocabulary = ["Zanzibar", "Müller GmbH", 'quote " and \\ backslash']
    s.transcription.language = "ur"
    s.engine.local.model = "large-v3-turbo"
    s.engine.remote.command = 'python "C:/my tools/run.py" {inputs} {pips} --out {out} {job}'
    s.engine.remote.no_gpu_exit_codes = [75, 76]
    s.engine.remote.pip_packages = []
    s.mcp.allow_private = True
    s.mcp.http.enabled = True
    s.mcp.http.port = 9001
    s.summary.base_url = "http://localhost:11434/v1"
    store.save(s)
    assert open_settings_store(paths).load() == s  # a fresh store, as another process would have
    data = tomlkit.parse(paths.settings_file.read_text(encoding="utf-8")).unwrap()
    assert data == settings_to_dict(s)  # every key is in the file, nothing else
    assert data["engine"]["remote"]["command"] == s.engine.remote.command
    assert not list(paths.home.glob("*.tmp")) and not list(paths.home.glob(".*.tmp"))  # atomic write leaves nothing behind
    # every leaf key of the schema survives
    def leaves(d, prefix=""):
        for k, v in d.items():
            if isinstance(v, dict):
                yield from leaves(v, prefix + k + ".")
            else:
                yield prefix + k
    assert set(leaves(data)) == set(leaves(dataclasses.asdict(Settings())))


def test_unknown_keys_and_comments_are_kept(paths):
    paths.settings_file.write_text(
        "# my own note at the top\n"
        "version = 1\n"
        "future_top = \"keep me\"\n"
        "\n"
        "[general]\n"
        "user_name = \"Alex\"   # that is me\n"
        "experimental_flag = true\n"
        "\n"
        "# a whole table this version does not know\n"
        "[plugins.sync]\n"
        "url = \"https://example.invalid\"\n"
        "\n"
        "[transcription]\n"
        "# I like German\n"
        "language = \"de\"\n",
        encoding="utf-8",
    )
    store = open_settings_store(paths)
    s = store.load()
    assert store.last_load_problem() is None
    assert s.general.user_name == "Alex" and s.transcription.language == "de" and s.mcp.http.port == 8765  # missing keys: defaults
    s.general.theme = "dark"
    s.transcription.max_attempts = 5
    store.save(s)
    text = paths.settings_file.read_text(encoding="utf-8")
    for kept in ("# my own note at the top", 'future_top = "keep me"', 'user_name = "Alex"   # that is me', "experimental_flag = true",
                 "# a whole table this version does not know", "[plugins.sync]", 'url = "https://example.invalid"', "# I like German"):
        assert kept in text, kept
    doc = tomlkit.parse(text).unwrap()
    assert doc["general"]["theme"] == "dark" and doc["transcription"]["max_attempts"] == 5 and doc["plugins"]["sync"]["url"]
    again = open_settings_store(paths).load()
    assert again == s
    store.save(again)
    assert paths.settings_file.read_text(encoding="utf-8") == text  # saving the same settings changes nothing


def test_broken_file_is_set_aside_not_destroyed(paths):
    broken = "[general\nuser_name = \"Alex\"\nthis is not toml ===\n"
    paths.settings_file.write_text(broken, encoding="utf-8")
    store = open_settings_store(paths)
    s = store.load()
    assert s == Settings()
    problem = store.last_load_problem()
    kept = list(paths.home.glob("settings.broken-*.toml"))
    assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == broken  # the user's file is still there, byte for byte
    assert not paths.settings_file.exists()
    assert problem and kept[0].name in problem and "default" in problem and "could not be read" in problem
    assert store.load() == Settings() and store.last_load_problem() == problem  # still reported until something is saved
    store.save(s)
    assert store.last_load_problem() is None and paths.settings_file.exists() and kept[0].exists()


def test_save_never_overwrites_a_file_that_became_unreadable(paths):
    store = open_settings_store(paths)
    store.save(Settings())
    paths.settings_file.write_text("]]] not toml", encoding="utf-8")
    store.save(Settings())  # the broken text is moved aside first, then a good file is written
    kept = list(paths.home.glob("settings.broken-*.toml"))
    assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == "]]] not toml"
    assert open_settings_store(paths).load() == Settings()


def test_wrong_type_or_out_of_range_value_uses_the_default_and_keeps_the_file(paths):
    text = ("[general]\nuser_name = 42\n\n[transcription]\nmax_attempts = 99\nretry_minutes = 10\nvocabulary = \"not a list\"\n\n"
            "[mcp]\nhttp = \"oops\"\n\n[recording]\nwarn_mic_silence = \"yes\"\nsample_rate = 44100\n")
    paths.settings_file.write_text(text, encoding="utf-8")
    store = open_settings_store(paths)
    s = store.load()
    assert s.general.user_name == "Me" and s.transcription.max_attempts == 3 and s.transcription.vocabulary == []
    assert s.recording.warn_mic_silence is False and s.recording.sample_rate == 16000 and s.mcp.http.port == 8765
    assert s.transcription.retry_minutes == 10  # the good values are used
    problem = store.last_load_problem()
    for key in ("general.user_name", "transcription.max_attempts", "transcription.vocabulary", "mcp.http", "recording.warn_mic_silence", "recording.sample_rate"):
        assert key in problem
    assert paths.settings_file.read_text(encoding="utf-8") == text and not list(paths.home.glob("settings.broken-*"))


@pytest.mark.parametrize("change, key", [
    (lambda s: setattr(s.transcription, "max_attempts", 0), "transcription.max_attempts"),
    (lambda s: setattr(s.transcription, "max_attempts", 11), "transcription.max_attempts"),
    (lambda s: setattr(s.transcription, "retry_minutes", 241), "transcription.retry_minutes"),
    (lambda s: setattr(s.transcription, "after_retries", "explode"), "transcription.after_retries"),
    (lambda s: setattr(s.transcription, "default_engine", "cloud9"), "transcription.default_engine"),
    (lambda s: setattr(s.transcription, "fallback_order", ["local", "cloud9"]), "transcription.fallback_order"),
    (lambda s: setattr(s.transcription, "language", " "), "transcription.language"),
    (lambda s: setattr(s.recording, "sample_rate", 44100), "recording.sample_rate"),
    (lambda s: setattr(s.recording, "silence_warn_seconds", 5), "recording.silence_warn_seconds"),
    (lambda s: setattr(s.engine.remote, "command", "wsl gpu-job {inputs} --out {out}"), "engine.remote.command"),
    (lambda s: setattr(s.engine.remote, "max_minutes", 4), "engine.remote.max_minutes"),
    (lambda s: setattr(s.engine.remote, "part_minutes", 601), "engine.remote.part_minutes"),
    (lambda s: setattr(s.engine.remote, "pip_packages", ["two words"]), "engine.remote.pip_packages"),
    (lambda s: setattr(s.engine.local, "device", "tpu"), "engine.local.device"),
    (lambda s: setattr(s.mcp.http, "port", 80), "mcp.http.port"),
    (lambda s: setattr(s.mcp.http, "port", 70000), "mcp.http.port"),
    (lambda s: setattr(s.general, "user_name", ""), "general.user_name"),
    (lambda s: setattr(s.general, "theme", "neon"), "general.theme"),
    (lambda s: setattr(s.storage, "retention_days", -1), "storage.retention_days"),
    (lambda s: setattr(s.storage, "backup_folder", "relative"), "storage.backup_folder"),
    (lambda s: setattr(s.diarization, "embedding_url", "http://plain.example/model.onnx"), "diarization.embedding_url"),
])
def test_invalid_values_are_refused_on_save(paths, change, key):
    store = open_settings_store(paths)
    good = Settings()
    good.general.user_name = "Before"
    store.save(good)
    before = paths.settings_file.read_text(encoding="utf-8")
    s = store.load()
    change(s)
    with pytest.raises(SettingsError) as e:
        store.save(s)
    assert e.value.key == key and key in str(e.value) and e.value.problems
    assert paths.settings_file.read_text(encoding="utf-8") == before  # nothing was written


def test_default_engine_is_forced_first_in_the_fallback_order(paths):
    store = open_settings_store(paths)
    s = Settings()
    s.transcription.default_engine = "remote"
    s.transcription.fallback_order = ["local", "remote", "local"]
    store.save(s)
    assert store.load().transcription.fallback_order == ["remote", "local"]
    s.transcription.fallback_order = []
    store.save(s)
    assert store.load().transcription.fallback_order == ["remote"]
    assert GPU_JOB_PRESET_COMMAND == Settings().engine.remote.command


def test_subscribers_and_changes_made_by_another_process(paths):
    store = open_settings_store(paths)
    seen: list[str] = []
    unsubscribe = store.subscribe(lambda s: seen.append(s.general.user_name))
    s = store.load()
    s.general.user_name = "A"
    store.save(s)
    with pytest.raises(SettingsError):
        bad = store.load()
        bad.mcp.http.port = 1
        store.save(bad)
    assert seen == ["A"]  # only after a successful save
    other = open_settings_store(paths)  # another process edits the file
    o = other.load()
    o.mcp.allow_private = True
    o.general.user_name = "B"
    other.save(o)
    assert store.load().mcp.allow_private is True and store.load().general.user_name == "B"  # no stale cache
    loaded = store.load()
    loaded.general.user_name = "changed in memory"
    assert store.load().general.user_name == "B"  # callers get their own copy
    unsubscribe()
    store.save(store.load())
    assert seen == ["A"]


def test_settings_from_dict_ignores_unknown_and_reports_wrong_types():
    problems: list[str] = []
    s = settings_from_dict({"general": {"user_name": "X", "nope": 1}, "engine": {"local": {"beam_size": "five"}}, "zzz": {}}, problems)
    assert s.general.user_name == "X" and s.engine.local.beam_size == 5 and len(problems) == 1 and "engine.local.beam_size" in problems[0]
    assert settings_from_dict(settings_to_dict(Settings())) == Settings()


@pytest.mark.parametrize(("text", "expected"), [
    ("version = 1\n[diarization]\ncluster_threshold = 0.5\n", "new default"),  # written by 0.3.0, never chosen
    ("[diarization]\ncluster_threshold = 0.5\n", "new default"),
    ("version = 1\n[diarization]\ncluster_threshold = 0.65\n", 0.65),  # the user's own value
    ("version = 2\n[diarization]\ncluster_threshold = 0.5\n", 0.5),  # chosen after the upgrade
    ("version = 1\n", "new default"),
])
def test_the_old_speaker_default_is_upgraded_and_a_chosen_value_stays(paths, text, expected):
    paths.settings_file.parent.mkdir(parents=True, exist_ok=True)
    paths.settings_file.write_text(text + "[general]\nuser_name = 'Alex'\n", encoding="utf-8")
    store = open_settings_store(paths)
    s = store.load()
    want = Settings().diarization.cluster_threshold if expected == "new default" else expected
    assert (s.diarization.cluster_threshold, s.version, s.general.user_name) == (want, Settings().version, "Alex")
    assert store.last_load_problem() is None
    store.save(s)
    again = open_settings_store(paths).load()
    assert again == s and tomlkit.parse(paths.settings_file.read_text(encoding="utf-8"))["version"] == Settings().version


def test_the_old_cancel_command_that_stopped_every_job_is_replaced():
    from meetmerge.contracts.settings import GPU_JOB_PRESET_CANCEL, GPU_JOB_PRESET_CANCEL_V1
    from meetmerge.storage.settings_store import _upgrade

    s = Settings(version=1)
    s.engine.remote.cancel_command = GPU_JOB_PRESET_CANCEL_V1
    _upgrade(s)
    assert s.engine.remote.cancel_command == GPU_JOB_PRESET_CANCEL
    own = Settings(version=1)
    own.engine.remote.cancel_command = "my-stop"
    _upgrade(own)
    assert own.engine.remote.cancel_command == "my-stop"
