"""Ask GitHub for the newest release and download its files, checked by size and SHA-256."""
from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

REPOSITORY = "nisar87/MeetMerge"
RELEASES_PAGE = f"https://github.com/{REPOSITORY}/releases"
ENV_API = "MEETMERGE_UPDATE_API"  # tests only: another address that answers like GitHub's "latest release"
API_URL = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
REQUIREMENTS_NAME = "requirements.txt"
TIMEOUT = 20.0
MAX_BYTES = 200 * 1024 * 1024  # a release file is a few MB; anything this large is not ours


class UpdateError(Exception):
    """`code` picks the text for the user: offline | bad_release | download | install | disk."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code


@dataclass(frozen=True, slots=True)
class Asset:
    name: str
    url: str
    size: int
    sha256: str


@dataclass(frozen=True, slots=True)
class Release:
    version: str
    page: str
    notes: str
    wheel: Asset
    requirements: Asset


def parse_version(text: str) -> tuple[int, ...]:
    if not re.fullmatch(r"v?\d+(\.\d+){1,3}", text.strip()):
        raise UpdateError("bad_release", f"not a version: {text[:40]!r}")
    return tuple(int(x) for x in text.strip().lstrip("v").split("."))


def is_newer(candidate: str, current: str) -> bool:
    a, b = parse_version(candidate), parse_version(current)
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)) > b + (0,) * (n - len(b))


def _open(url: str):
    parts = urlsplit(url)
    local = parts.hostname in ("127.0.0.1", "localhost") and bool(os.environ.get(ENV_API))
    if parts.scheme != "https" and not local:
        raise UpdateError("bad_release", "a release file must have an https address")
    request = urllib.request.Request(url, headers={"User-Agent": "MeetMerge", "Accept": "application/vnd.github+json, */*"})
    return urllib.request.urlopen(request, timeout=TIMEOUT)


def fetch_latest() -> Release | None:
    """The newest full release, or None when nothing has been released yet."""
    try:
        with _open(os.environ.get(ENV_API) or API_URL) as answer:
            data = json.loads(answer.read(4 * 1024 * 1024))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise UpdateError("offline", f"GitHub answered {e.code}") from e
    except (OSError, ValueError) as e:
        raise UpdateError("offline", str(e)) from e
    return parse_release(data)


def parse_release(data: dict) -> Release:
    try:
        version = str(data["tag_name"]).strip().lstrip("v")
        parse_version(version)
        assets = {}
        for a in data["assets"]:
            digest = str(a.get("digest") or "")
            if re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
                assets[a["name"]] = Asset(a["name"], a["browser_download_url"], int(a["size"]), digest[7:])
        return Release(version, str(data.get("html_url") or RELEASES_PAGE), str(data.get("body") or ""),
                       assets[f"meetmerge-{version}-py3-none-any.whl"], assets[REQUIREMENTS_NAME])
    except (KeyError, TypeError, ValueError) as e:
        raise UpdateError("bad_release", f"the release is not complete: {e!r}") from e


def download(asset: Asset, folder: Path, progress: Callable[[int], None] = lambda _n: None) -> Path:
    """Save an asset under its own name. A file that does not match its checksum is never left behind."""
    if asset.size > MAX_BYTES:
        raise UpdateError("bad_release", f"{asset.name} is too large")
    target, part = folder / asset.name, folder / (asset.name + ".part")
    digest, done = hashlib.sha256(), 0
    try:
        with _open(asset.url) as answer, open(part, "wb") as out:
            while chunk := answer.read(256 * 1024):
                done += len(chunk)
                if done > asset.size:
                    break
                out.write(chunk)
                digest.update(chunk)
                progress(done)
    except urllib.error.URLError as e:
        part.unlink(missing_ok=True)
        raise UpdateError("offline", str(e)) from e
    except OSError as e:
        part.unlink(missing_ok=True)
        raise UpdateError("download", str(e)) from e
    if done != asset.size or digest.hexdigest() != asset.sha256:
        part.unlink(missing_ok=True)
        raise UpdateError("download", f"{asset.name} does not match its checksum")
    os.replace(part, target)
    return target
