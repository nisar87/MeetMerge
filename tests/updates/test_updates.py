"""Updates: reading a release, checked downloads, and switching versions."""
from __future__ import annotations

import hashlib
import http.server
import json
import threading
from pathlib import Path

import pytest

from meetmerge.app.autostart import launch_command
from meetmerge.connector.setup_steps import find_server_command
from meetmerge.updates import install as inst
from meetmerge.updates import release as rel

WHEEL = b"wheel bytes" * 1000
REQS = b"# python: 3.12\nnothing==1 --hash=sha256:00\n"


@pytest.fixture
def server(monkeypatch):
    """A small web server that answers like GitHub. Change `files` to serve something else."""
    files: dict[str, bytes] = {"wheel": WHEEL, "reqs": REQS}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = files.get(self.path.strip("/"))
            self.send_response(200 if body is not None else 404)
            self.end_headers()
            self.wfile.write(body or b"")

        def log_message(self, *a): ...

    web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{web.server_address[1]}"

    def asset(name, path, body):
        return {"name": name, "browser_download_url": f"{base}/{path}", "size": len(body),
                "digest": "sha256:" + hashlib.sha256(body).hexdigest()}

    def publish(version):
        files["latest"] = json.dumps({"tag_name": f"v{version}", "html_url": "x", "body": "", "assets": [
            asset(f"meetmerge-{version}-py3-none-any.whl", "wheel", WHEEL),
            asset("requirements.txt", "reqs", REQS)]}).encode()

    monkeypatch.setenv(rel.ENV_API, f"{base}/latest")
    web.files, web.publish = files, publish
    yield web
    web.shutdown()
    web.server_close()


@pytest.mark.parametrize("new,old,expected", [("0.2.0", "0.1.9", True), ("0.10.0", "0.9.0", True),
                                              ("v1.0", "1.0.0", False), ("0.1.0", "0.2.0", False)])
def test_versions_are_compared_as_numbers(new, old, expected):
    assert rel.is_newer(new, old) is expected


def test_no_release_yet(server):
    assert rel.fetch_latest() is None


def test_offline(monkeypatch):
    monkeypatch.setenv(rel.ENV_API, "http://127.0.0.1:9/latest")
    with pytest.raises(rel.UpdateError) as e:
        rel.fetch_latest()
    assert e.value.code == "offline"


def test_release_without_checksum_is_refused(server):
    server.publish("0.3.0")
    data = json.loads(server.files["latest"])
    del data["assets"][0]["digest"]
    with pytest.raises(rel.UpdateError) as e:
        rel.parse_release(data)
    assert e.value.code == "bad_release"


@pytest.mark.parametrize("tag", ["v1.0.0-beta", "..\\..\\x", "latest"])
def test_strange_versions_are_refused(server, tag):
    server.publish("0.3.0")
    data = json.loads(server.files["latest"]) | {"tag_name": tag}
    with pytest.raises(rel.UpdateError):
        rel.parse_release(data)


def test_file_address_must_be_https(monkeypatch, tmp_path):
    monkeypatch.delenv(rel.ENV_API, raising=False)
    with pytest.raises(rel.UpdateError):
        rel.download(rel.Asset("a", "http://example.com/a", 1, "0" * 64), tmp_path)


def test_changed_download_is_thrown_away(server, tmp_path):
    server.publish("0.3.0")
    release = rel.fetch_latest()
    server.files["wheel"] = b"evil bytes!" * 1000
    with pytest.raises(rel.UpdateError) as e:
        rel.download(release.wheel, tmp_path)
    assert e.value.code == "download"
    assert not list(tmp_path.glob("*.whl*"))


class FakeUv(inst.Install):
    """Makes the folders that uv would make. `bad`: the new version fails its self-test."""

    bad = False

    def _run(self, command):
        if "venv" in command:
            scripts = Path(command[-1]) / "Scripts"
            scripts.mkdir(parents=True)
            for exe in ("python.exe", "meetmerge-gui.exe", "meetmerge-mcp.exe"):
                (scripts / exe).write_text(scripts.parent.name)
        if "self-test" in command:
            return "ImportError" if self.bad else Path(command[0]).parents[1].name
        return ""


@pytest.fixture
def copy(mr_home) -> FakeUv:
    install = FakeUv(mr_home / "app")
    install.root.mkdir()
    install.uv.write_text("uv")
    return install


def update(server, copy, version):
    server.publish(version)
    return copy.install(rel.fetch_latest())


def test_update_switches_and_paths_stay_the_same(server, copy):
    update(server, copy, "0.2.0")
    exe = copy.current / "Scripts" / "meetmerge-gui.exe"
    assert exe.read_text() == "0.2.0"
    update(server, copy, "0.3.0")
    assert exe.read_text() == "0.3.0"
    running = copy.versions / "0.2.0" / "Scripts" / "python.exe"
    assert inst.find_install(str(running.parent.parent)).root.resolve() == copy.root.resolve()
    assert launch_command(str(running)).endswith('\\current\\Scripts\\meetmerge-gui.exe" --tray')
    command = Path(find_server_command(str(running), {}).command)
    assert command.parts[-3:] == ("current", "Scripts", "meetmerge-mcp.exe")


def test_failed_update_changes_nothing(server, copy):
    update(server, copy, "0.2.0")
    copy.bad = True
    with pytest.raises(rel.UpdateError) as e:
        update(server, copy, "0.3.0")
    assert e.value.code == "install"
    assert copy.current_dir().name == "0.2.0" and [p.name for p in copy.versions.iterdir()] == ["0.2.0"]
    copy.bad = False
    assert update(server, copy, "0.3.0").name == "0.3.0"  # the next try works


def test_half_built_version_is_built_again(server, copy):
    (copy.versions / "0.2.0" / "Scripts").mkdir(parents=True)  # no .ready: the PC went off
    update(server, copy, "0.2.0")
    assert copy.is_ready("0.2.0")


def test_clean_up_keeps_the_used_and_one_older_version(server, copy):
    for v in ("0.2.0", "0.9.0", "0.10.0", "0.11.0"):
        update(server, copy, v)
    assert copy.clean_up() == ["0.9.0", "0.2.0"]
    assert sorted(p.name for p in copy.versions.iterdir()) == ["0.10.0", "0.11.0"]


def test_clean_up_never_breaks_a_running_version(server, copy):
    for v in ("0.2.0", "0.3.0", "0.4.0"):
        update(server, copy, v)
    with open(copy.versions / "0.2.0" / "Scripts" / "meetmerge-mcp.exe"):
        assert copy.clean_up() == []
        assert copy.is_ready("0.2.0")
    assert copy.clean_up() == ["0.2.0"]


def test_previous_is_the_newest_older_complete_version(server, copy):
    assert copy.previous("0.2.0") is None
    for v in ("0.2.0", "0.9.0", "0.10.0"):
        update(server, copy, v)
    (copy.versions / "0.9.5").mkdir()  # not complete
    assert copy.previous("0.10.0") == "0.9.0" and copy.previous("0.2.0") is None
    copy.switch_to("0.9.0")
    assert copy.current_dir().name == "0.9.0"
    assert copy.clean_up() == ["0.9.5", "0.2.0"] and copy.is_ready("0.10.0")  # the newer one stays, to update again quickly


def test_source_copy_is_not_an_install(tmp_path):
    assert inst.find_install(str(tmp_path)) is None
    exe = tmp_path / "Scripts" / "x.exe"
    assert inst.stable_path(exe) == exe
