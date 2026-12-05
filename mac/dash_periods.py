"""Expose each period of a finite DASH presentation with its original media base."""
import contextlib
import copy
import http.server
import re
import threading
import uuid
import xml.etree.ElementTree as ET
from urllib.parse import urljoin

NS = "{urn:mpeg:dash:schema:mpd:2011}"
ET.register_namespace("", NS[1:-1])


class PeriodError(ValueError):
    pass


def seconds(text):
    if not text:
        return None
    match = re.fullmatch(r"PT(?:(\d+(?:\.\d+)?)H)?(?:(\d+(?:\.\d+)?)M)?(?:(\d+(?:\.\d+)?)S)?", text)
    if not match:
        raise PeriodError("Unsupported DASH period duration.")
    h, m, s = (float(value or 0) for value in match.groups())
    return h*3600 + m*60 + s


def split(open_source, url):
    with open_source(url) as response:
        data = response.read(4 * 1024 * 1024 + 1)
        base = response.geturl()
    if len(data) > 4 * 1024 * 1024 or b"<!DOCTYPE" in data.upper():
        raise PeriodError("Unsupported DASH manifest size or document type.")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise PeriodError("The DASH manifest is not readable XML.") from exc
    periods = root.findall(NS + "Period")
    if len(periods) <= 1:
        return []
    if root.get("type", "static") != "static":
        raise PeriodError("Only finished multi-period presentations are supported.")
    total = seconds(root.get("mediaPresentationDuration"))
    for period in periods:
        root.remove(period)
    bases = root.findall(NS + "BaseURL")
    if not bases:
        bases = [ET.SubElement(root, NS + "BaseURL")]
    for element in bases:
        element.text = urljoin(base, (element.text or ".").strip())
    parts = []
    cursor = 0
    for i, period in enumerate(periods):
        start = seconds(period.get("start"))
        if start is not None and abs(start-cursor) > 0.05:
            raise PeriodError("DASH periods contain a gap or overlap.")
        duration = seconds(period.get("duration"))
        if duration is None:
            end = seconds(periods[i+1].get("start")) if i+1 < len(periods) else total
            if end is None:
                raise PeriodError("Missing timing information for DASH periods.")
            duration = end - cursor
        if duration <= 0:
            raise PeriodError("Invalid DASH period duration.")
        doc = copy.deepcopy(root)
        doc.set("mediaPresentationDuration", f"PT{duration}S")
        period.set("start", "PT0S")
        period.set("duration", f"PT{duration}S")
        doc.append(period)
        parts.append((ET.tostring(doc, encoding="utf-8"), duration))
        cursor += duration
    if total is not None and abs(cursor-total) > 0.05:
        raise PeriodError("DASH periods do not cover the full presentation.")
    return parts


@contextlib.contextmanager
def serve(parts):
    prefix = "/" + uuid.uuid4().hex
    manifests = {f"{prefix}/{i}.mpd": data for i, (data, _) in enumerate(parts)}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            data = manifests.get(self.path)
            if data is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/dash+xml")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_):
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield [f"http://127.0.0.1:{server.server_port}{path}" for path in manifests]
        finally:
            server.shutdown()
            thread.join()
