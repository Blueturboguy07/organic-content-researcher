"""Local copies of cover images. Instagram and TikTok refuse hotlinks and their links expire, so the page would show holes.
A YouTube cover is a wide picture with the Short in its middle: the copy keeps the middle, which is small and loads at once."""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor

from .util import http

DIR = "thumbs"
MAX_BYTES = 3_000_000
WIDTH = 480  # twice the widest card, enough for a sharp screen
FIT = f"scale='min({WIDTH},iw)':-2"
MIDDLE = "crop='min(iw,ih*3/4)':ih," + FIT


def local_name(item_id: str) -> str:
    """A file name of its own for each id. The hash keeps ids apart that differ only in capital letters: a Mac or Windows disk does not."""
    iid = str(item_id)
    return re.sub(r"[^A-Za-z0-9_-]", "_", iid)[:80] + "-" + hashlib.sha256(iid.encode("utf-8")).hexdigest()[:8] + ".jpg"


def _is_image(raw: bytes) -> bool:
    return raw.startswith((b"\xff\xd8", b"\x89PNG", b"GIF8")) or (raw[:4] == b"RIFF" and raw[8:12] == b"WEBP")


def _shrink(path: str, how: str = FIT) -> None:
    """Scale one cover to card size with ffmpeg. Without ffmpeg, or when it fails, the original stays."""
    exe = shutil.which("ffmpeg")
    if not exe:
        return
    small = path + ".small.jpg"
    try:
        done = subprocess.run([exe, "-v", "error", "-y", "-i", path, "-vf", how, "-frames:v", "1", "-q:v", "4", small],
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
        size = os.path.getsize(small) if done.returncode == 0 else 0
        if size and (how == MIDDLE or size < os.path.getsize(path)):  # a cut one is kept for its shape, also when it is not smaller
            os.replace(small, path)
    except (OSError, subprocess.SubprocessError):
        pass
    if os.path.exists(small):
        os.remove(small)


def cache(videos: list[dict], out_dir: str) -> int:
    """Copy covers to out_dir/thumbs and point thumbnail_url at the copy. A cover that cannot be copied is set to None, so
    the page draws its own placeholder. A YouTube one keeps its address, which works from the page. Returns the number of
    local covers."""
    folder = os.path.join(out_dir, DIR)
    os.makedirs(folder, exist_ok=True)
    wanted: dict[str, str] = {}
    for v in videos:
        url = v.get("thumbnail_url")
        if isinstance(url, str) and url.startswith("http"):
            wanted.setdefault(str(v["id"]), url)

    def one(pair):
        iid, url = pair
        path = os.path.join(folder, local_name(iid))
        if os.path.isfile(path):
            return iid, True
        st, body = http(url, retries=0, timeout=12)
        if st != 200 or not _is_image(body) or len(body) > MAX_BYTES:
            return iid, False
        with open(path, "wb") as fh:
            fh.write(body)
        _shrink(path, MIDDLE if iid.startswith("yt:") else FIT)
        return iid, True

    with ThreadPoolExecutor(8) as ex:
        ok = dict(ex.map(one, wanted.items()))
    for v in videos:
        iid = str(v.get("id"))
        if ok.get(iid):
            v["thumbnail_url"] = f"{DIR}/{local_name(iid)}"
        elif iid in ok and v.get("platform") != "youtube":
            v["thumbnail_url"] = None
    return sum(ok.values())
