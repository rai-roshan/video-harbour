#!/usr/bin/python3
"""Video Harbor queue, native messaging bridge, and transfer worker."""
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
import contextlib
import errno
import fcntl
import hashlib
import http.client
import socket
import ssl
import json
import os
import re
import shlex
import shutil
import sqlite3
import struct
import subprocess
import sys
import time
import uuid
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

RESOURCES = Path(__file__).resolve().parent
sys.path.insert(0, str(RESOURCES))
import stream_media
import dash_periods
import hls_resume
ROOT = Path(os.environ.get("VIDEO_HARBOR_DATA", Path.home() / "Library/Application Support/Video Harbor"))
CHUNK = 512 * 1024


def connect():
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(ROOT / "queue.sqlite", timeout=10)
    db.row_factory = sqlite3.Row
    db.executescript((RESOURCES / "schema.sql").read_text())
    return db


def valid_source(message):
    source = message["url"]
    url = urlsplit(source)
    if (message.get("version") != 1 or url.scheme not in ("http", "https")
            or not url.hostname or url.username or url.password):
        raise ValueError("Expected an HTTP video source.")
    return source


def language_code(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", value)


def track_choices(message):
    source = valid_source(message)
    args = [RESOURCES / "bin/yt-dlp", "--ignore-config", "--no-cache-dir", "--force-generic-extractor",
            "--no-playlist", "--socket-timeout", "8", "--retries", "0", "--dump-single-json", "--", source]
    try:
        result = subprocess.run(args, capture_output=True, timeout=45, check=True)
        info = json.loads(result.stdout)
    except (ValueError, subprocess.SubprocessError):
        return {"error": "Could not read track choices. Retry or use the default tracks."}
    audio = {f["language"] for f in info.get("formats", [])
             if f.get("acodec") != "none" and language_code(f.get("language"))}
    subs = {lang for lang in info.get("subtitles", {}) if language_code(lang)}
    return {"audio": ",".join(sorted(audio)), "subtitle": ",".join(sorted(subs))}


def enqueue(db, message, *, report_insert=False, destination=None):
    source = valid_source(message)
    kind, quality = message["kind"], message["quality"]
    if kind not in ("direct", "hls", "dash") or quality not in (0, 480, 720, 1080, 2160):
        raise ValueError("Unknown source or quality.")
    suffix = message["suffix"]
    registry = json.loads((RESOURCES / "formats.json").read_text())
    allowed = set(registry["extensions"].values()) | set(registry["mime"].values())
    if suffix not in allowed | {"media", "m3u8", "mpd"}:
        raise ValueError("Unknown media container.")
    audio, subtitle = message.get("audio", ""), message.get("subtitle", "")
    container = message.get("container", "mkv")
    if any(code != "" and not language_code(code) for code in (audio, subtitle)) or container not in ("mp4", "mkv"):
        raise ValueError("Unknown language or output container.")
    custom = bool(audio or subtitle or container != "mkv")
    if custom and kind == "direct":
        raise ValueError("Track choices apply to streams.")
    referrers = request_referrers(message) if kind == "direct" else []
    referrer_scope(referrers)
    identity = json.dumps([quality, audio, subtitle, container]) if custom else str(quality)
    job = str(uuid.uuid5(uuid.UUID(message["id"]), identity))
    dest = db.execute("SELECT value FROM preferences WHERE key='destination'").fetchone()
    with db:
        inserted = db.execute("""INSERT OR IGNORE INTO jobs
            (id,url,title,kind,suffix,quality,destination,created) VALUES(?,?,?,?,?,?,?,?)""",
                   (job, source, str(message["title"])[:200], kind, suffix, quality,
                    destination or (dest[0] if dest else str(Path.home() / "Downloads")), time.time())).rowcount == 1
        if inserted and custom:
            db.execute("INSERT INTO stream_choices VALUES(?,?,?,?)", (job, audio, subtitle, container))
        if inserted and referrers:
            db.execute("INSERT INTO direct_request_context VALUES(?,?)", (job, json.dumps(referrers)))
    return (job, inserted) if report_insert else job


def inspect_manual(message):
    source = valid_source(message)
    registry = json.loads((RESOURCES / "formats.json").read_text())
    ext = Path(urlsplit(source).path).suffix.lower()[1:]
    # A GET works on media servers that reject HEAD. Read only the headers.
    with open_direct(source) as response:
        mime = response.headers.get_content_type()
        ext = Path(urlsplit(response.geturl()).path).suffix.lower()[1:] or ext
    if mime in ("text/html", "application/xhtml+xml"):
        raise ValueError("This URL opens a webpage. Paste its media or manifest URL.")
    if ext in ("m4s", "cmfv", "cmfa"):
        raise ValueError("This URL points to a segment. Paste the manifest URL.")
    if ext == "m3u8" or "mpegurl" in mime:
        return {"kind": "hls", "suffix": "m3u8"}
    if ext == "mpd" or mime == "application/dash+xml":
        return {"kind": "dash", "suffix": "mpd"}
    suffix = registry["extensions"].get(ext) or registry["mime"].get(mime)
    if suffix or mime.startswith(("audio/", "video/")):
        return {"kind": "direct", "suffix": suffix or "media"}
    raise ValueError("Enter a direct media URL or an HLS or DASH manifest URL.")


def manual_command(command):
    try:
        message = json.load(sys.stdin)
        if command == "--track-choices":
            result = track_choices(message)
        elif command == "--inspect-url":
            result = inspect_manual(message)
        else:
            destination = message["destination"]
            if not Path(destination).is_absolute():
                raise ValueError("Choose a download folder.")
            with contextlib.closing(connect()) as db:
                result = {"id": enqueue(db, message, destination=destination)}
        print(json.dumps(result))
    except HTTPError as error:
        print(json.dumps({"error": "The source returned HTTP %d. Check the URL." % error.code}))
    except ValueError as error:
        print(json.dumps({"error": str(error)}))
    except (OSError, KeyError, TypeError, sqlite3.Error):
        print(json.dumps({"error": "Could not complete the request. Check the URL and try again."}))


def bridge():
    reply = {"ok": False, "error": "Invalid download request."}
    try:
        size, = struct.unpack("<I", sys.stdin.buffer.read(4))
        if not 0 < size <= 128 * 1024:
            raise ValueError()
        message = json.loads(sys.stdin.buffer.read(size))
        if message.get("action") == "trackChoices":
            reply = track_choices(message)
        elif message.get("action") == "compareDirect":
            reply = compare_direct(valid_source(message), message.get("range") is True,
                                   request_referrers(message))
        else:
            with contextlib.closing(connect()) as db:
                job, inserted = enqueue(db, message, report_insert=True)
                state = db.execute("SELECT state FROM jobs WHERE id=?", (job,)).fetchone()[0]
            app = RESOURCES.parent.parent
            result = subprocess.run(["/usr/bin/open", "-g", str(app)], stdout=subprocess.DEVNULL)
            reply = ({"ok": True, "id": job, "state": state, "inserted": inserted} if result.returncode == 0 else
                     {"ok": False, "error": "Queued on disk. Open Video Harbor to start it."})
    except sqlite3.Error:
        reply = {"ok": False, "error": "Could not save to the Mac queue. Check free disk space and retry."}
    except (OSError, KeyError, TypeError, ValueError, struct.error):
        pass
    body = json.dumps(reply).encode()
    sys.stdout.buffer.write(struct.pack("<I", len(body)) + body)


class TransferError(Exception):
    pass


class TemporaryTransferError(TransferError):
    pass


def temporary_failure(exc):
    if isinstance(exc, HTTPError):
        return exc.code in (408, 429, 500, 502, 503, 504)
    if isinstance(exc, URLError):
        return temporary_failure(exc.reason)
    return isinstance(exc, (TemporaryTransferError, TimeoutError, ConnectionError, http.client.IncompleteRead)) or (
        isinstance(exc, OSError) and exc.errno in (socket.EAI_AGAIN, errno.ENETUNREACH, errno.EHOSTUNREACH,
                                                   errno.ENETDOWN, errno.ETIMEDOUT))


def failure_detail(exc):
    if isinstance(exc, HTTPError):
        if exc.code in (401, 403, 410):
            return f"HTTP {exc.code}. Access was denied or the link expired. Reopen the source page and select the video again."
        if exc.code == 404:
            return "HTTP 404. The source is unavailable. Reopen the page and select a current source."
        if temporary_failure(exc):
            return f"HTTP {exc.code}. The server is temporarily unavailable. Retry later."
        return f"HTTP {exc.code}. Reopen the video for a fresh source or retry."
    if isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, errno.EDQUOT):
        return "Insufficient disk space. Free space on the download volume, then retry."
    if isinstance(exc, PermissionError):
        return "Cannot write to the download folder. Restore folder access, then retry."
    if isinstance(exc, stream_media.MediaError):
        return f"{exc} Select a fresh source and retry."
    if isinstance(exc, (TransferError, dash_periods.PeriodError)):
        return str(exc)
    if isinstance(exc, (URLError, ssl.SSLError)) or temporary_failure(exc):
        return "Connection failed. Check the network and retry."
    return "Transfer failed. Check the destination and retry."


def note(db, job, text):
    with db:
        changed = db.execute("UPDATE jobs SET detail=? WHERE id=? AND state='Downloading'", (text, job["id"]))
        if not changed.rowcount:
            raise Interrupted()


class Interrupted(Exception):
    pass


def checkpoint(db, job, size, total=0, *, track="", estimated=False, fragment=0,
               fragments=0, speed=None, eta=None):
    with db:
        changed = db.execute("UPDATE jobs SET bytes=?, total=? WHERE id=? AND state='Downloading'",
                             (size, total, job["id"])).rowcount
        if not changed:
            raise Interrupted()
        # A buffered final yt-dlp event can arrive after FFmpeg acquires its lock.
        stage = db.execute("SELECT stage FROM job_progress WHERE job_id=?", (job["id"],)).fetchone()
        if stage and stage[0] not in ("Preparing", "Downloading"):
            return
        db.execute("""INSERT OR REPLACE INTO job_progress
            (job_id,stage,track,estimated,fragment,fragments,speed,eta,sampled)
            VALUES(?,'Downloading',?,?,?,?,?,?,?)""",
                   (job["id"], track, estimated, fragment, fragments, speed, eta, time.time()))


def phase(db, job, stage):
    with db:
        db.execute("UPDATE job_progress SET stage=?,speed=NULL,eta=NULL WHERE job_id=?",
                   (stage, job["id"]))


class RateWindow:
    def __init__(self, offset):
        self.samples = deque([(time.monotonic(), offset)])

    def sample(self, now, offset):
        while self.samples and self.samples[0][0] < now - 5:
            self.samples.popleft()
        self.samples.append((now, offset))
        elapsed = now - self.samples[0][0]
        if elapsed >= 1:
            return (offset - self.samples[0][1]) / elapsed
        return None


def redacted_url(url):
    source = urlsplit(url)
    return source._replace(netloc=source.netloc.rsplit("@", 1)[-1],
                           query="[redacted]" if source.query else "", fragment="").geturl()


def http_endpoint(url):
    if not isinstance(url, str) or not url or any(ord(char) <= 32 or ord(char) >= 127 for char in url):
        raise ValueError("Invalid HTTP endpoint.")
    parts = urlsplit(url)
    if (parts.scheme not in ("http", "https") or not parts.hostname
            or parts.username is not None or parts.password is not None):
        raise ValueError("Invalid HTTP endpoint.")
    port = parts.port if parts.port is not None else (443 if parts.scheme == "https" else 80)
    return parts, (parts.scheme, parts.hostname, port, parts.path or "/")


def request_referrers(message):
    if "referrers" in message:
        return message["referrers"]
    origin, endpoint = message.get("refererOrigin"), message.get("deliveryEndpoint")
    return [] if origin is None and endpoint is None else [{"referer": origin, "endpoint": endpoint}]


def referrer_scope(referrers):
    if not isinstance(referrers, list) or len(referrers) > 21:
        raise ValueError("Invalid referrer scope.")
    scope = {}
    ambiguous = set()
    for hop in referrers:
        if not isinstance(hop, dict):
            raise ValueError("Invalid referrer scope.")
        referrer, _ = http_endpoint(hop.get("referer"))
        target, endpoint = http_endpoint(hop.get("endpoint"))
        if referrer.query or referrer.fragment or target.query or target.fragment:
            raise ValueError("Invalid referrer scope.")
        value = referrer._replace(path=referrer.path or "/").geturl()
        if endpoint in scope and scope[endpoint] != value:
            ambiguous.add(endpoint)
        scope[endpoint] = value
    return {endpoint: value for endpoint, value in scope.items() if endpoint not in ambiguous}


class DirectRedirectTrace(HTTPRedirectHandler):
    # Capture after urllib adds default request headers.
    handler_order = 600

    def __init__(self, url, save=None, *, referrers=None):
        self.url = url
        self.hops = []
        self.save = save
        self.referrers = referrers or {}
        self.referer_sent = False
        self.current_referer = False
        self.pending = None

    def http_request(self, request):
        self.url = request.full_url
        self.current_referer = False
        if self.referrers:
            request.remove_header("Referer")
            try:
                _, endpoint = http_endpoint(self.url)
            except ValueError:
                endpoint = None
            referer = self.referrers.get(endpoint)
            if referer:
                request.add_unredirected_header("Referer", referer)
                self.current_referer = True
                self.referer_sent = True
        if self.save is None:
            return request
        # urllib adds Connection when it opens the HTTP/1.1 request. Suppress
        # curl's implicit Accept header when it was absent from the request.
        headers = {name.title(): value for name, value in request.header_items()
                   if name.lower() != "proxy-authorization"}
        headers["Connection"] = "close"
        headers.setdefault("Accept", "")
        args = ["curl", "-q", "--globoff", "--http1.1", "--request", request.get_method(),
                "--url", self.url.partition("#")[0]]
        for name, value in headers.items():
            args.extend(("--header", f"{name}: {value}" if value else f"{name}:"))
        self.pending = self.hop()
        self.pending["curl"] = shlex.join(args)
        self.hops.append(self.pending)
        self.save(self.hops)
        return request

    https_request = http_request

    def hop(self):
        return {"url": redacted_url(self.url), "host": urlsplit(self.url).hostname,
                "refererSent": self.current_referer}

    def record(self, status=None, error=None):
        if self.pending is None:
            self.pending = self.hop()
            self.hops.append(self.pending)
        self.pending.update(status=status, error=error)
        self.pending = None
        if self.save is not None:
            self.save(self.hops)

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        redirect = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirect is not None:
            self.record(code)
            self.url = redirect.full_url
            self.current_referer = False
        return redirect


def open_direct(url, resume_headers=None, trace=None):
    headers = {"Accept-Encoding": "identity", "User-Agent": "VideoHarbor/0.1"}
    headers.update(resume_headers or {})
    request = Request(url, headers=headers)
    if trace is None:
        return urlopen(request, timeout=20)
    try:
        response = build_opener(trace).open(request, timeout=20)
    except HTTPError as error:
        trace.url = error.geturl()
        trace.record(error.code)
        raise
    except (URLError, OSError):
        trace.record(error="Connection failed")
        raise
    try:
        trace.record(response.status)
    except Exception:
        response.close()
        raise
    return response


def compare_direct(url, with_range, referrers):
    trace = DirectRedirectTrace(url, referrers=referrer_scope(referrers))

    def result(status):
        reply = {"ok": True, "status": status, "hops": trace.hops}
        if trace.referrers:
            reply["refererSent"] = trace.referer_sent
        if len(trace.hops) > 1:
            reply["targetHash"] = hashlib.sha256(trace.url.partition("#")[0].encode()).hexdigest()
        return reply

    try:
        with open_direct(url, {"Range": "bytes=0-"} if with_range else None, trace) as response:
            return {**result(response.status),
                    "mime": response.headers.get_content_type(),
                    "contentRange": response.headers.get("Content-Range", "")}
    except HTTPError as error:
        with error:
            return result(error.code)
    except (URLError, OSError):
        return {"ok": False, "error": "Connection failed", "hops": trace.hops[:-1],
                "refererSent": trace.referer_sent}


def direct(db, job, folder):
    part, metadata = folder / "download.part", folder / "validator.json"
    try:
        saved = json.loads(metadata.read_text())
    except (FileNotFoundError, ValueError):
        saved = {}
    retained = part.stat().st_size if part.exists() else 0
    validator = saved.get("etag") if isinstance(saved, dict) else None
    offset = retained if isinstance(validator, str) and re.fullmatch(r'"[^"\r\n]*"', validator) else 0
    headers = {}
    if offset:
        headers.update({"Range": "bytes=%d-" % offset, "If-Range": saved["etag"]})
    with db:
        attempt = db.execute("INSERT INTO direct_attempts(job_id,started,request_range) VALUES(?,?,?)",
                             (job["id"], time.time(), headers.get("Range", ""))).lastrowid

    def save(hops):
        with db:
            db.execute("UPDATE direct_attempts SET hops=? WHERE id=?", (json.dumps(hops), attempt))

    context = db.execute("SELECT referrers FROM direct_request_context WHERE job_id=?", (job["id"],)).fetchone()
    if context:
        referrers = json.loads(context[0])
    else:
        legacy = db.execute("SELECT origin,endpoint FROM direct_referrers WHERE job_id=?", (job["id"],)).fetchone()
        referrers = [{"referer": legacy[0], "endpoint": legacy[1]}] if legacy else []
    try:
        response = open_direct(job["url"], headers,
                               DirectRedirectTrace(job["url"], save, referrers=referrer_scope(referrers)))
    except HTTPError as exc:
        if offset and exc.code == 416:
            exc.close()
            metadata.unlink()
            return direct(db, job, folder)
        raise
    with response:
        mime = response.headers.get_content_type()
        if mime in ("text/html", "application/json", "application/xhtml+xml"):
            raise TransferError("The link returned a web page or login response. Select the video again.")
        etag = response.headers.get("ETag", "")
        if response.status == 206:
            match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
            if (not match or int(match[1]) != offset or int(match[2]) + 1 != int(match[3])
                    or (offset and etag != saved["etag"])):
                if offset:
                    metadata.unlink()
                    return direct(db, job, folder)
                raise TransferError("The server returned an incomplete range.")
            total = int(match[3])
        elif response.status == 200:
            offset, total = 0, int(response.headers.get("Content-Length", 0))
        else:
            raise TransferError("The server returned no downloadable media.")
        if retained:
            note(db, job, f"Resumed from {offset:,} verified bytes." if offset else
                 "Restarted from the beginning because the partial file could not be validated.")
        checkpoint(db, job, offset, total)
        with part.open("ab" if offset else "wb") as output:
            temp = metadata.with_suffix(".new")
            temp.write_text(json.dumps({"etag": etag if etag.startswith('"') else ""}))
            temp.replace(metadata)
            rate = RateWindow(offset)
            last = time.monotonic()
            while True:
                now = time.monotonic()
                if now - last >= 0.5:
                    speed = rate.sample(now, offset)
                    eta = (total - offset) / speed if speed and total > offset else None
                    checkpoint(db, job, offset, total, speed=speed, eta=eta)
                    last = now
                data = response.read1(CHUNK)
                if not data:
                    break
                output.write(data)
                offset += len(data)
        if not offset or (total and offset != total):
            raise TemporaryTransferError("The connection ended before the file was complete. Check the network and retry.")
        checkpoint(db, job, offset, total)
    return part, job["suffix"]


def stream(db, job, folder):
    if job["kind"] == "hls" and not job["quality"] and urlsplit(job["url"]).path.lower().endswith(".m3u8"):
        custom = db.execute("SELECT 1 FROM stream_choices WHERE job_id=?", (job["id"],)).fetchone()
        if not custom:
            def verify(path):
                phase(db, job, "Verifying")
                return stream_media.inspect(RESOURCES / "bin/ffmpeg", path)
            rate = RateWindow(0)
            def segment_progress(size, index, count, transferred):
                checkpoint(db, job, size, fragment=index, fragments=count,
                           speed=rate.sample(time.monotonic(), transferred))
            result = hls_resume.download(job["url"], folder, open_direct, RESOURCES / "gated/ffmpeg", verify,
                segment_progress,
                lambda message: note(db, job, message))
            if result:
                return result
    periods = dash_periods.split(open_direct, job["url"]) if job["kind"] == "dash" else []
    if not periods:
        return stream_single(db, job, folder)
    # These files belong to this job and are regenerated together after interruption.
    work = folder / "periods"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir()
    entries = []
    layout = None
    tools = RESOURCES / "bin"
    with dash_periods.serve(periods) as urls:
        for i, url in enumerate(urls):
            subdir = work / str(i)
            subdir.mkdir()
            phase(db, job, "Preparing")
            path, suffix = stream_single(db, dict(job, url=url), subdir, f"period {i+1} of {len(urls)}")
            length, tracks = stream_media.inspect_layout(tools / "ffmpeg", path)
            if abs(length - periods[i][1]) > max(0.5, periods[i][1] * 0.02):
                raise TransferError("Downloaded period differs from its declared duration.")
            if layout is not None and layout != (suffix, tracks):
                raise TransferError("DASH periods have incompatible tracks for stream copy.")
            layout = suffix, tracks
            entries.append("file '" + path.relative_to(work).as_posix() + "'")
            entries.append("duration " + str(periods[i][1]))
    listing = work / "concat.txt"
    listing.write_text("\n".join(entries) + "\n")
    result = folder / ("stream.presentation." + suffix)
    args = [RESOURCES / "gated/ffmpeg", "-nostdin", "-v", "error", "-n", "-f", "concat",
            "-safe", "1", "-i", listing, "-map", "0", "-c", "copy", result]
    if subprocess.run(args, stderr=subprocess.DEVNULL).returncode:
        raise TransferError("Could not join DASH periods.")
    phase(db, job, "Verifying")
    expected = sum(duration for _, duration in periods)
    if abs(stream_media.inspect(tools / "ffmpeg", result) - expected) > max(0.5, expected * 0.02):
        raise TransferError("Assembled DASH duration differs from the full presentation.")
    return result, suffix


def stream_single(db, job, folder, period_label=""):
    tools = RESOURCES / "bin"
    ceiling = "[height<=%s]" % job["quality"] if job["quality"] else ""
    selection = "bv%s+ba/b%s/bv%s" % (ceiling, ceiling, ceiling)
    choices = db.execute("SELECT audio,subtitle,container FROM stream_choices WHERE job_id=?", (job["id"],)).fetchone()
    audio, subtitle, container = choices or ("", "", "mkv")
    if audio:
        lang = "[language=" + audio + "]"
        selection = f"bv{ceiling}+ba{lang}/b{ceiling}{lang}"
    args = [str(tools / "yt-dlp"), "--ignore-config", "--no-cache-dir", "--no-playlist",
            "--force-generic-extractor", "--match-filter", "!is_live & !has_drm",
            "--abort-on-unavailable-fragments", "--retries", "3", "--fragment-retries", "3",
            "--retry-sleep", "http:exp=1:4", "--retry-sleep", "fragment:exp=1:4",
            "--socket-timeout", "20", "--no-warnings", "--quiet", "--no-simulate",
            "--ffmpeg-location", str(RESOURCES / "gated"), "-f", selection, "--merge-output-format", "mkv",
            "--remux-video", "mkv", "-o", str(folder / "stream.%(ext)s"), "--", job["url"]]
    # Keep the selected HLS inputs until validation. yt-dlp names split inputs
    # stream.f<format_id>.<ext> in the same order as requested_formats.
    if subtitle:
        args[1:1] = ["--write-subs", "--sub-langs", "^" + re.escape(subtitle) + "$", "--sub-format", "vtt/srt/ass/best"]
    metadata = folder / "stream.selection"
    args[1:1] = ["--print-to-file",
                 "before_dl:%(.{duration,format_id,ext})j", str(metadata)]
    if job["kind"] == "hls":
        args[1:1] = ["--keep-video", "--fixup", "never", "--downloader", "m3u8:native"]
    # An interrupted job restarts its stream so pieces from different renditions cannot mix.
    template = ("download:VH\t%(info.format_id)j\t%(info.vcodec)j\t%(info.acodec)j\t"
                "%(progress.{downloaded_bytes,total_bytes,total_bytes_estimate,fragment_index,fragment_count,speed,eta,status})j")
    args[1:1] = ["--newline", "--progress", "--progress-delta", "0.5", "--progress-template", template]
    error = b""
    previous_format = None
    selection_ids = []
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as child:
        for raw in child.stdout:
            if not raw.startswith(b"VH\t"):
                error = (error + raw.lower())[-32768:]
                continue
            fields = raw.rstrip().split(b"\t")
            if len(fields) != 5:
                continue
            fmt, video, audio = (part.decode().strip('"') for part in fields[1:4])
            event = json.loads(fields[4])
            if fmt != previous_format:
                selected = json.loads(metadata.read_text().splitlines()[-1]) if metadata.exists() else {}
                selection_ids = selected.get("format_id", "").split("+")
                previous_format = fmt
            track = ""
            if len(selection_ids) > 1 and fmt in selection_ids:
                kind = "audio" if video == "none" else "video" if audio == "none" else "media"
                track = f"{kind} · track {selection_ids.index(fmt)+1} of {len(selection_ids)}"
            track = " · ".join(filter(None, (period_label, track)))
            exact = event.get("total_bytes") or 0
            total = exact or event.get("total_bytes_estimate") or 0
            checkpoint(db, job, event.get("downloaded_bytes") or 0, total,
                       estimated=bool(total and not exact), track=track,
                       fragment=event.get("fragment_index") or 0, fragments=event.get("fragment_count") or 0,
                       speed=event.get("speed"), eta=event.get("eta"))
        child.wait()
    result = folder / "stream.mkv"
    selected = json.loads(metadata.read_text().splitlines()[-1]) if metadata.exists() else {}
    recovered = False
    if job["kind"] == "hls":
        ids = selected.get("format_id", "").split("+")
        inputs = []
        for fmt in ids:
            if len(ids) == 1:
                candidates = [folder / ("stream." + selected.get("ext", "mp4"))]
            else:
                candidates = [f for f in folder.glob("stream.*") if f.stem == "stream.f" + fmt]
            if len(candidates) != 1 or not candidates[0].is_file():
                break
            original = candidates[0]
            clean = folder / ("stream.cleaned%d.ts" % len(inputs))
            phase(db, job, "Verifying")
            if stream_media.normalize(original, clean, lambda: None):
                inputs.append(clean)
                recovered = True
            else:
                inputs.append(original)
        if recovered:
            if len(inputs) != len(ids) or len(inputs) > 2:
                raise TransferError("Missing selected tracks for HLS recovery.")
            result = folder / "stream.recovered.mkv"
            stream_media.remux(RESOURCES / "gated/ffmpeg", inputs, result)
    if (child.returncode and not recovered) or not result.exists() or not result.stat().st_size:
        if b"no space left on device" in error or b"disk quota exceeded" in error:
            raise OSError(errno.ENOSPC, "Download volume is full")
        if any(token in error for token in (b"timed out", b"connection reset", b"connection refused",
                                             b"http error 503", b"http error 502", b"http error 504", b"http error 500")):
            raise TemporaryTransferError("The stream connection failed. Check the network and retry.")
        if re.search(rb"http error (401|403|410)\b", error):
            raise TransferError("Access expired or requires a browser session. Select a fresh source.")
        if b"format is not available" in error or b"requested format" in error:
            raise TransferError("No matching rendition. Select Best available and default audio, then add the source again.")
        raise TransferError("Could not assemble this stream. Check for live playback, protection, or an expired link.")
    phase(db, job, "Verifying")
    duration = stream_media.inspect(tools / "ffmpeg", result)
    expected = selected.get("duration")
    if isinstance(expected, (float, int)) and abs(duration - expected) > max(2, expected * 0.02):
        raise TransferError("Verification failed: duration differs from the selected presentation. Select a fresh source.")
    if subtitle:
        files = [f for f in folder.glob("stream." + subtitle + ".*") if f.suffix in (".vtt", ".srt", ".ass", ".ttml")]
        if len(files) != 1:
            raise TransferError("The selected subtitle track is unavailable.")
        tagged = folder / "stream.subtitled.mkv"
        args = [RESOURCES / "gated/ffmpeg", "-nostdin", "-v", "error", "-n", "-i", result, "-i", files[0],
                "-map", "0:v", "-map", "0:a?", "-map", "1:s:0", "-metadata:s:s:0", "language=" + subtitle,
                "-c", "copy", tagged]
        if subprocess.run(args, stderr=subprocess.DEVNULL).returncode:
            raise TransferError("Could not include the selected subtitle track.")
        result = tagged
    if container == "mp4":
        output = folder / "stream.output.mp4"
        args = [RESOURCES / "gated/ffmpeg", "-nostdin", "-v", "error", "-n", "-i", result,
                "-map", "0", "-c", "copy", output]
        mux = subprocess.run(args, stderr=subprocess.PIPE)
        if mux.returncode == 0:
            phase(db, job, "Verifying")
            stream_media.inspect(tools / "ffmpeg", output)
            return output, "mp4"
        if not any(reason in mux.stderr.lower() for reason in (b"not currently supported", b"could not find tag", b"not supported in container")):
            raise TransferError("MP4 assembly failed. Check free disk space or select MKV.")
    phase(db, job, "Verifying")
    if subtitle:
        stream_media.inspect(tools / "ffmpeg", result)
    return result, "mkv"


def transfer_with_retries(db, job, folder):
    for attempt in range(4):
        try:
            if job["kind"] == "direct":
                return direct(db, job, folder)
            leftovers = list(folder.glob("stream.*"))
            if leftovers or (folder / "periods").exists():
                note(db, job, "Restarted the stream to verify its playlist and track selection.")
            for old in leftovers:
                old.unlink()
            return stream(db, job, folder)
        except Exception as exc:
            if not temporary_failure(exc) or attempt == 3:
                raise
            delay = 2 ** attempt
            if isinstance(exc, HTTPError):
                retry_after = exc.headers.get("Retry-After", "") if exc.headers else ""
                exc.close()
                if retry_after:
                    if not retry_after.isdigit() or int(retry_after) > 30:
                        raise
                    delay = max(delay, int(retry_after))
            phase(db, job, "Waiting to retry")
            note(db, job, f"Connection interrupted. Retry {attempt+1} of 3 in {delay} seconds.")
            time.sleep(delay)
            note(db, job, f"Retry {attempt+1} of 3.")
            phase(db, job, "Preparing")


def mark_complete(db, job, output):
    row = db.execute("SELECT detail FROM jobs WHERE id=?", (job["id"],)).fetchone()
    detail = row[0] if row and row[0].startswith(("Resumed ", "Restarted ")) else ""
    if job["kind"] != "direct" and output.suffix == ".mkv":
        options = db.execute("SELECT container FROM stream_choices WHERE job_id=?", (job["id"],)).fetchone()
        if options and options[0] == "mp4":
            detail = (detail + " Saved as MKV to preserve the selected tracks.").strip()
    return db.execute("UPDATE jobs SET state='Complete',output=?,bytes=?,detail=? WHERE id=? AND state='Downloading'",
                      (str(output), output.stat().st_size, detail, job["id"])).rowcount


def run_job(db, job):
    dest = Path(job["destination"])
    folder = dest / (".videoharbor-" + job["id"])
    try:
        dest.mkdir(parents=True, exist_ok=True)
        folder.mkdir(mode=0o700, exist_ok=True)
        # If the process died between link() and SQLite commit, finish publication
        # before the transfer handler opens or truncates the staged inode.
        receipt = folder / "publication.json"
        if receipt.is_file():
            staged, published = json.loads(receipt.read_text())
            part, output = folder / staged, dest / published
            if part.exists() and output.exists() and os.path.samefile(part, output):
                with db:
                    done = mark_complete(db, job, output)
                if done:
                    shutil.rmtree(folder, ignore_errors=True)
                return
        part, suffix = transfer_with_retries(db, job, folder)
        phase(db, job, "Publishing")
        name = re.sub(r'[/\\:\x00-\x1f]', "_", job["title"]).strip(" .")[:50] or "Video"
        with db:
            # Serialize publication with pause, cancel, and removal commands.
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT state FROM jobs WHERE id=?", (job["id"],)).fetchone()
            if current is None or current["state"] != "Downloading":
                raise Interrupted()
            for index in range(1, 10000):
                label = name if index == 1 else "%s (%d)" % (name, index)
                output = dest / ("%s.%s" % (label, suffix))
                if output.exists():
                    continue
                pending = receipt.with_suffix(".tmp")
                pending.write_text(json.dumps([part.name, output.name]))
                pending.replace(receipt)
                try:
                    os.link(part, output)
                except FileExistsError:
                    if not os.path.samefile(part, output):
                        continue
                break
            else:
                raise TransferError("Choose another download folder.")
            mark_complete(db, job, output)
        shutil.rmtree(folder, ignore_errors=True)
    except Interrupted:
        pass
    except Exception as exc:
        detail = failure_detail(exc)
        with db:
            db.execute("UPDATE jobs SET state='Failed',detail=? WHERE id=? AND state='Downloading'",
                       (detail, job["id"]))


def supervise(job_id, lock_fd):
    with contextlib.closing(connect()) as db:
        args = [sys.executable, RESOURCES / "job_guard.py", __file__, "--job", job_id]
        with subprocess.Popen(args, stdin=subprocess.PIPE, pass_fds=(lock_fd,)) as guard:
            try:
                while guard.poll() is None:
                    row = db.execute("SELECT state FROM jobs WHERE id=?", (job_id,)).fetchone()
                    if row and row["state"] in ("Pausing", "Canceling", "Removing"):
                        break
                    time.sleep(0.1)
            finally:
                guard.stdin.close()
                guard.wait()


def settle_controls(db, active):
    for row in db.execute("SELECT id,state,destination FROM jobs WHERE state IN "
                          "('Pausing','Removing','Canceling')").fetchall():
        job_id, state = row["id"], row["state"]
        if job_id in active:
            continue
        if state == "Canceling":
            shutil.rmtree(Path(row["destination"]) / (".videoharbor-" + job_id), ignore_errors=True)
        with db:
            if state == "Removing":
                db.execute("DELETE FROM jobs WHERE id=? AND state=?", (job_id, state))
            else:
                new_state = "Paused" if state == "Pausing" else "Canceled"
                db.execute("UPDATE jobs SET state=?,bytes=CASE WHEN ?='Canceled' THEN 0 ELSE bytes END,"
                           "total=CASE WHEN ?='Canceled' THEN 0 ELSE total END WHERE id=? AND state=?",
                           (new_state, new_state, new_state, job_id, state))


def claim(db, active):
    hosts = Counter(host for host, _ in active.values())
    claimed = []
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT value FROM preferences WHERE key='simultaneous_downloads'").fetchone()
        limit = int(row[0]) if row and row[0] in ("1", "2", "3", "4") else 2
        for job in db.execute("SELECT id,url FROM jobs WHERE state='Queued' ORDER BY created,id").fetchall():
            if len(active) + len(claimed) >= limit:
                break
            host = urlsplit(job["url"]).hostname
            if job["id"] in active or hosts[host] >= 2:
                continue
            db.execute("UPDATE jobs SET state='Downloading',detail='' WHERE id=?", (job["id"],))
            hosts[host] += 1
            claimed.append((job["id"], host))
    return claimed


def worker(db):
    with (ROOT / "worker.lock").open("a") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if os.getppid() == 1:
                    return
                time.sleep(0.5)
        with db:
            db.execute("UPDATE jobs SET state='Queued' WHERE state='Downloading'")
        active = {}
        with ThreadPoolExecutor(max_workers=4) as pool:
            while True:
                for job_id, (_, task) in list(active.items()):
                    if task.done():
                        # An unexpected helper exit must not strand the claim.
                        with db:
                            db.execute("UPDATE jobs SET state='Failed',detail='Transfer worker stopped. Retry.' "
                                       "WHERE id=? AND state='Downloading'", (job_id,))
                        del active[job_id]
                settle_controls(db, active)
                for job_id, host in claim(db, active):
                    active[job_id] = host, pool.submit(supervise, job_id, lock.fileno())
                if not active and os.getppid() == 1:
                    return
                time.sleep(0.12)


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1:] == ["--worker"]:
        with contextlib.closing(connect()) as connection:
            worker(connection)
    elif sys.argv[1:] in (["--inspect-url"], ["--enqueue-url"], ["--track-choices"]):
        manual_command(sys.argv[1])
    elif len(sys.argv) == 3 and sys.argv[1] == "--job":
        with contextlib.closing(connect()) as connection:
            row = connection.execute("SELECT * FROM jobs WHERE id=? AND state='Downloading'",
                                     (sys.argv[2],)).fetchone()
            if row:
                os.environ["VIDEO_HARBOR_JOB"] = row["id"]
                run_job(connection, row)
    else:
        bridge()
