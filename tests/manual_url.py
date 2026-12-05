"""Exercise the Mac sheet's packaged inspection and enqueue commands in isolation."""
import json
import os
import sqlite3
import subprocess
import tempfile
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[1] / "build/Video Harbor.app/Contents/Resources/engine.py"
TYPES = {"/clip.mp4": "video/mp4", "/stream": "application/vnd.apple.mpegurl",
         "/manifest": "application/dash+xml", "/direct": "video/webm",
         "/page.mp4": "text/html", "/unknown": "application/octet-stream"}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", TYPES[self.path])
        self.end_headers()

    def log_message(self, *_):
        pass


with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env = dict(os.environ, VIDEO_HARBOR_DATA=tmp)
    def command(flag, message):
        result = subprocess.run([ENGINE, flag], input=json.dumps(dict(version=1, **message)),
                                capture_output=True, text=True, check=True, env=env, timeout=10)
        return json.loads(result.stdout)

    base = "http://127.0.0.1:%d" % server.server_port
    for path, kind in [("/clip.mp4", "direct"), ("/stream", "hls"), ("/manifest", "dash"), ("/direct", "direct")]:
        assert command("--inspect-url", {"url": base + path})["kind"] == kind
    for bad in [base + "/page.mp4", base + "/unknown", "file:///tmp/video.mp4"]:
        assert "error" in command("--inspect-url", {"url": bad})
    request = dict(url=base + "/stream", id=str(uuid.uuid4()), title="Lecture", destination=tmp,
                   kind="hls", suffix="m3u8", quality=720)
    job = command("--enqueue-url", request)["id"]
    assert command("--enqueue-url", request)["id"] == job
    with sqlite3.connect(Path(tmp) / "queue.sqlite") as db:
        assert db.execute("SELECT id,title,destination,quality FROM jobs").fetchall() == [(job, "Lecture", tmp, 720)]
        assert db.execute("SELECT count(*) FROM preferences WHERE key='destination'").fetchone()[0] == 0
    server.shutdown()
print("Manual URL classification, webpage rejection, destination override, and duplicate submission passed")
