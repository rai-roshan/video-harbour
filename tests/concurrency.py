"""Integration tests and a repeatable comparison of queue limits on loopback."""
import contextlib
import http.server
import os
import sqlite3
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

RES = Path(__file__).resolve().parents[1] / "build/Video Harbor.app/Contents/Resources"
CHUNK = b"0123456789abcdef" * 2048
N = 32


def wait(check, timeout=12):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return
        time.sleep(.02)
    raise AssertionError("Timed out: " + repr(check))


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.path.startswith("/fail"):
            self.send_error(404)
            return
        host = self.headers["Host"].split(":")[0]
        with self.server.lock:
            counts = self.server.counts
            counts[host] = counts.get(host, 0) + 1
            self.server.peak = max(self.server.peak, sum(counts.values()))
            self.server.host_peak = max(self.server.host_peak, counts[host])
        try:
            self.send_response(200)
            self.send_header("Content-Length", str(N * len(CHUNK)))
            self.end_headers()
            for _ in range(N):
                self.wfile.write(CHUNK)
                time.sleep(.14 if self.path.startswith("/slow") else .025)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            with self.server.lock:
                counts[host] -= 1


with tempfile.TemporaryDirectory() as tmp, http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
    server.lock, server.counts = threading.Lock(), {}
    server.peak = server.host_peak = 0
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root = Path(tmp)
    database = root / "queue.sqlite"
    db = sqlite3.connect(database, isolation_level=None)
    db.executescript((RES / "schema.sql").read_text())
    env = dict(os.environ, VIDEO_HARBOR_DATA=tmp)
    dest = root / "saved"

    def start():
        return subprocess.Popen(["/usr/bin/python3", RES / "engine.py", "--worker"], env=env)

    def limit(n):
        db.execute("INSERT OR REPLACE INTO preferences VALUES ('simultaneous_downloads',?)", (str(n),))

    def add(host="127.0.0.1", route="file"):
        key = str(uuid.uuid4())
        url = "http://%s:%d/%s/%s" % (host, server.server_port, route, key)
        db.execute("INSERT INTO jobs(id,url,title,kind,suffix,quality,destination,created) "
                   "VALUES(?,?,'Same title','direct','mp4',0,?,?)", (key,url,str(dest),time.time()))
        return key

    def state(key):
        row = db.execute("SELECT state FROM jobs WHERE id=?", (key,)).fetchone()
        return row[0] if row else None

    def control(key, desired):
        db.execute("UPDATE jobs SET state=? WHERE id=?", (desired,key))

    def stage_size():
        size = 0
        for part in dest.glob(".videoharbor-*/*"):
            try:
                size += part.stat().st_size
            except FileNotFoundError:
                pass
        return size

    proc = start()
    try:
        for mixed in (False, True):
            for cap in (1,2,4):
                wait(lambda: not any(server.counts.values()))
                limit(cap)
                server.peak = server.host_peak = 0
                before = time.monotonic()
                keys = [add("localhost" if mixed and i%2 else "127.0.0.1") for i in range(4)]
                peak_bytes = 0
                while time.monotonic()-before < 12:
                    peak_bytes = max(peak_bytes, stage_size())
                    if all(state(k) == "Complete" for k in keys):
                        break
                    time.sleep(.025)
                assert all(state(k) == "Complete" for k in keys)
                assert server.peak == min(cap, 4 if mixed else 2), (cap, mixed, server.peak)
                assert server.host_peak <= 2
                elapsed = time.monotonic()-before
                victim = add(route="slow")
                wait(lambda: (dest / (".videoharbor-"+victim) / "download.part").exists())
                requested = time.monotonic()
                control(victim, "Canceling")
                wait(lambda: state(victim) == "Canceled")
                print("mixed" if mixed else "same", cap, round(elapsed,2), "seconds, peak staged bytes",
                      peak_bytes, "cancel ms", round(1000*(time.monotonic()-requested)), flush=True)
        limit(1)
        a,b,c = [add(route="slow") for _ in range(3)]
        d = add("localhost","slow")
        wait(lambda: state(a) == "Downloading" and stage_size() > 0)
        assert state(b) == state(c) == state(d) == "Queued"
        limit(4)
        wait(lambda: state(b) == state(d) == "Downloading")
        assert state(c) == "Queued"
        limit(1)
        before = time.monotonic()
        control(b,"Canceling")
        wait(lambda: state(b) == "Canceled")
        print("Cancel latency",round(time.monotonic()-before,3),"seconds",flush=True)
        assert state(a) == state(d) == "Downloading" and state(c) == "Queued"
        control(a,"Pausing")
        wait(lambda: state(a) == "Paused")
        assert state(c) == "Queued"
        control(d,"Removing")
        wait(lambda: state(d) is None and state(c) == "Downloading")
        limit(2)
        control(a,"Queued")
        wait(lambda: state(a) == "Downloading")
        # Abrupt scheduler death while two jobs are active.
        proc.kill()
        proc.wait()
        proc = start()
        wait(lambda: all(state(k) == "Complete" for k in (a,c)))
        bad = add(route="fail")
        good = add()
        wait(lambda: state(bad) == "Failed" and state(good) == "Complete")
        paths = [Path(row[0]) for row in db.execute("SELECT output FROM jobs WHERE state='Complete'")]
        assert len(paths) == len(set(paths)) == len(list(dest.glob("*.mp4")))
        assert all(p.read_bytes() == CHUNK*N for p in paths)
        assert db.execute("SELECT value FROM preferences WHERE key='simultaneous_downloads'").fetchone()[0] == "2"
    finally:
        proc.terminate()
        proc.wait()
        db.close()
        server.shutdown()
