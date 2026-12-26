"""The assistant's own server keeps running when the user changes the data folder: it must follow."""
from __future__ import annotations


import shutil
import time

import pytest
from connector_helpers import make_env
from test_connector_process import StdioChild, stdio_command

from meetmerge.connector import tools
from meetmerge.contracts import paths as cpaths
from meetmerge.contracts.paths import AppPaths
from meetmerge.storage import open_repository
from meetmerge.storage.datafolder import move_home, start_empty


@pytest.fixture
def pointed(mr_home, tmp_path, monkeypatch):
    """Like a normal installation: no MEETMERGE_HOME, the pointer file decides. LOCALAPPDATA is a test folder."""
    make_env("real", mr_home).repo.close()
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "user"))
    monkeypatch.delenv("MEETMERGE_HOME")
    assert tmp_path in cpaths.pointer_file().parents
    cpaths.write_pointer(mr_home)
    return mr_home


class Assistant(StdioChild):
    def __init__(self):
        super().__init__(stdio_command("real"), "")  # an empty MEETMERGE_HOME counts as not set
        self.n = 1
        self.send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                   "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}})
        self.read()
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def call(self, name, **args):
        self.n += 1
        self.send({"jsonrpc": "2.0", "id": self.n, "method": "tools/call", "params": {"name": name, "arguments": args}})
        result = self.read()["result"]
        return result["content"][0]["text"] if result.get("isError") else result["structuredContent"]


def test_a_running_assistant_follows_the_moved_folder(pointed, tmp_path):
    child = Assistant()
    try:
        meeting = child.call("list_meetings")["meetings"][0]["id"]
        new = tmp_path / "new"
        move_home(pointed, new, lambda _d, _t: None)
        refused = child.call("save_summary", meeting_id=meeting, content="Lost?")
        assert tools.MOVED_MESSAGE in refused
        assert "id" in str(child.call("save_summary", meeting_id=meeting, content="Kept"))
        for home, expected in ((new, 1), (pointed, 0)):
            repo = open_repository(AppPaths(home))
            assert sum("Kept" in s.content_md for s in repo.list_summaries(meeting)) == expected
            repo.close()
        assert (new / "logs" / "mcp.log").exists()

        start_empty(tmp_path / "empty")
        assert child.call("list_meetings")["total"] == 0
        shutil.rmtree(tmp_path / "empty", ignore_errors=True)
        cpaths.write_pointer(tmp_path / "unplugged")
        assert tools.NO_DATA_MESSAGE in child.call("list_meetings"), "never the old meetings"
        assert not (tmp_path / "unplugged").exists()
    finally:
        child.finish()


def test_the_old_database_is_closed_so_its_folder_can_be_deleted(pointed, tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "CLOSE_OLD_AFTER_S", 0.0)
    closed = []

    class Repo:
        def __init__(self, paths):
            self.paths = paths

        def list_templates(self):
            return [1]

        def close(self):
            closed.append(self.paths.home)

    home = [pointed]
    state = tools.ConnectorState(AppPaths(pointed), open_repo=Repo, find_home=lambda: home[0])
    assert state.repo() is state.repo() and not state.take_moved()
    home[0] = tmp_path
    assert state.repo().paths.home == tmp_path and state.take_moved() and not state.take_moved()
    for _ in range(100):
        if closed:
            break
        time.sleep(0.02)
    assert closed == [pointed]
