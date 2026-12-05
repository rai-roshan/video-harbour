"""Checkpoint plain MPEG-TS VOD playlists with independently validated segments."""
import hashlib
import json
import re
import subprocess
import time
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit

import stream_media

# These tags fully describe the subset we can replay from a local media playlist.
TAGS = {"#EXTM3U", "#EXT-X-VERSION", "#EXT-X-TARGETDURATION", "#EXT-X-MEDIA-SEQUENCE",
        "#EXT-X-PLAYLIST-TYPE", "#EXTINF", "#EXT-X-ENDLIST", "#EXT-X-INDEPENDENT-SEGMENTS"}


def parse(data, base):
    try:
        lines = data.decode("utf-8-sig").splitlines()
    except UnicodeDecodeError:
        return None
    if not lines or lines[0].strip() != "#EXTM3U" or "#EXT-X-ENDLIST" not in lines:
        return None
    urls, local, duration = [], [], 0.0
    pending = False
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            tag = line.split(":", 1)[0]
            if tag not in TAGS:
                return None
            if tag == "#EXTINF":
                match = re.fullmatch(r"#EXTINF:(\d+(?:\.\d+)?),.*", line)
                if pending or not match:
                    return None
                duration += float(match[1])
                pending = True
            local.append(line)
        else:
            url = urljoin(base, line)
            parts = urlsplit(url)
            if not pending or parts.scheme not in ("http", "https") or not parts.path.lower().endswith(".ts"):
                return None
            pending = False
            local.append(f"{len(urls)}.ts")
            urls.append(url)
    if pending or not urls or duration <= 0:
        return None
    return urls, "\n".join(local) + "\n", duration


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(512 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def download(source, folder, open_url, ffmpeg, inspect, progress, note):
    with open_url(source) as response:
        data = response.read(2 * 1024 * 1024 + 1)
        base = response.geturl()
    if len(data) > 2 * 1024 * 1024:
        return None
    parsed = parse(data, base)
    if not parsed:
        return None
    urls, playlist, duration = parsed
    cache = folder / "segments"
    cache.mkdir(exist_ok=True)
    identity = hashlib.sha256(base.encode() + b"\0" + data).hexdigest()
    received = reused = transferred = 0
    last_sample = 0.0
    for i, url in enumerate(urls):
        part = cache / f"{i}.ts"
        record = part.with_suffix(".json")
        try:
            old = json.loads(record.read_text())
        except (ValueError, FileNotFoundError):
            old = {}
        headers = {}
        if (isinstance(old, dict) and old.get("manifest") == identity and old.get("etag") and
                part.is_file() and digest(part) == old.get("sha256")):
            headers["If-None-Match"] = old["etag"]
        try:
            response = open_url(url, headers)
        except HTTPError as error:
            if error.code != 304 or not headers:
                raise
            if hashlib.sha256(error.geturl().encode()).hexdigest() != old.get("effective") or error.headers.get("ETag") != old["etag"]:
                error.close()
                response = open_url(url)
            else:
                error.close()
                response = None
        if response is None:
            reused += 1
            note(f"Resumed with {reused} verified " + ("segment." if reused == 1 else "segments."))
        else:
            with response:
                if response.status != 200:
                    return None
                temp = part.with_suffix(".part")
                size = 0
                sha = hashlib.sha256()
                with temp.open("wb") as output:
                    for chunk in iter(lambda: response.read(512 * 1024), b""):
                        if size == 0 and (len(chunk) < 189 or chunk[0] != 0x47 or chunk[188] != 0x47):
                            return None
                        output.write(chunk)
                        sha.update(chunk)
                        size += len(chunk)
                        transferred += len(chunk)
                        now = time.monotonic()
                        if now - last_sample >= .5:
                            progress(received + size, i, len(urls), transferred)
                            last_sample = now
                length = response.headers.get("Content-Length")
                if not size or size % 188 or (length and size != int(length)):
                    raise ConnectionResetError("Incomplete HLS segment")
                etag = response.headers.get("ETag", "")
                temp.replace(part)
                metadata = dict(manifest=identity, effective=hashlib.sha256(response.geturl().encode()).hexdigest(), sha256=sha.hexdigest(),
                                etag=etag if re.fullmatch(r'"[^"\r\n]*"', etag) else "")
                pending = record.with_suffix(".new")
                pending.write_text(json.dumps(metadata))
                pending.replace(record)
            if i == 0 and old:
                note("Restarted from the first segment after checking the source.")
        received += part.stat().st_size
        if i+1 == len(urls) or time.monotonic() - last_sample >= .5:
            progress(received, i+1, len(urls), transferred)
            last_sample = time.monotonic()
    path = cache / "local.m3u8"
    path.write_text(playlist)
    result = folder / "stream.checked.mkv"
    proc = subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-xerror", "-n", "-protocol_whitelist", "file",
                           "-i", path, "-map", "0:v:0", "-map", "0:a?", "-c", "copy", result], stderr=subprocess.PIPE)
    if proc.returncode:
        if b"No space left" in proc.stderr:
            raise OSError(28, "Full download volume")
        raise stream_media.MediaError("Could not assemble the verified HLS segments.")
    actual = inspect(result)
    if abs(actual-duration) > max(2, duration * .02):
        raise stream_media.MediaError("HLS duration differs from the completed playlist.")
    return result, "mkv"
