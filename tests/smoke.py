"""Exercise the packaged queue worker with locally generated video over HTTP."""
import contextlib
import functools
import http.server
import importlib.util
import os
import sqlite3
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
resources = ROOT / "build/Video Harbor.app/Contents/Resources"
ffmpeg = str(resources / "bin/ffmpeg")


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.path != "/slow.mp4":
            return super().do_GET()
        self.send_response(200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", str(64 * 65536))
        self.end_headers()
        try:
            for _ in range(64):
                self.wfile.write(b"\0" * 65536)
                time.sleep(0.1)
        except (BrokenPipeError, ConnectionResetError):
            pass


with tempfile.TemporaryDirectory() as temporary:
    area = Path(temporary)
    os.environ["VIDEO_HARBOR_DATA"] = str(area / "queue")
    spec = importlib.util.spec_from_file_location("engine", resources / "engine.py")
    engine = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(engine)
    media, outputs = area / "fixtures", area / "saved"
    media.mkdir()
    def ff(*args):
        subprocess.run([ffmpeg, "-nostdin", "-loglevel", "error", *args], cwd=media, check=True)
    ff("-f","lavfi","-i","testsrc2=size=320x180:rate=10","-f","lavfi","-i","sine=frequency=440",
       "-t","2","-c:v","libx264","-g","10","-c:a","aac","clip.mp4")
    ff("-i","clip.mp4","-map","0:v","-map","0:v","-map","0:a","-c:v","libx264","-s:v:0","960x540","-s:v:1","320x180",
       "-b:v:0","200k","-b:v:1","80k","-g","10","-c:a","aac","-f","hls","-hls_time","1",
       "-hls_playlist_type","vod","-master_pl_name","master.m3u8","-var_stream_map",
       "v:0,agroup:sound v:1,agroup:sound a:0,agroup:sound,default:yes", "rendition%v.m3u8")
    ff("-i","clip.mp4","-map","0","-c","copy","-f","dash","-seg_duration","1","movie.mpd")
    ff("-i","clip.mp4","-c:v","libvpx-vp9","-c:a","libopus","clip.webm")
    containers = ["mp4", "webm", "mov", "mkv", "flv", "ts", "3gp", "avi", "wmv", "mpg"]
    for suffix in ["mov", "mkv", "flv", "ts", "3gp"]:
        ff("-i", "clip.mp4", "-c", "copy", "clip." + suffix)
    ff("-i", "clip.mp4", "-c:v", "mpeg4", "-c:a", "libmp3lame", "clip.avi")
    ff("-i", "clip.mp4", "-c:v", "wmv2", "-c:a", "wmav2", "clip.wmv")
    ff("-i", "clip.mp4", "-c:v", "mpeg2video", "-r", "25", "-c:a", "mp2", "clip.mpg")
    ff("-i","clip.mp4","-map","0","-c","copy","-f","hls","-hls_time","1",
       "-hls_playlist_type","vod","wrapped.m3u8")
    ff("-f","lavfi","-i","color=s=2x2","-vf","scale=1:1","-frames:v","1","prefix.png")
    for segment in media.glob("wrapped*.ts"):
        segment.write_bytes((media/"prefix.png").read_bytes() + segment.read_bytes())
    handler = functools.partial(QuietHandler, directory=str(media))
    with http.server.ThreadingHTTPServer(("127.0.0.1",0), handler) as server, contextlib.closing(engine.connect()) as db:
        threading.Thread(target=server.serve_forever,daemon=True).start()
        db.executescript("""
            CREATE TABLE samples(id TEXT, track TEXT, bytes INTEGER);
            CREATE TRIGGER observe_samples AFTER INSERT ON job_progress WHEN NEW.stage='Downloading' BEGIN
              INSERT INTO samples SELECT NEW.job_id,NEW.track,bytes FROM jobs WHERE id=NEW.job_id;
            END;
        """)
        with db:
            db.execute("INSERT INTO preferences VALUES ('destination',?)",(str(outputs),))
        sources = [("clip." + ext, "direct") for ext in containers] + [("master.m3u8","hls"),("movie.mpd","dash"),("wrapped.m3u8","hls")]
        for filename, kind in sources:
            msg = dict(version=1,url="http://127.0.0.1:%s/%s" % (server.server_port,filename),
                       id=str(uuid.uuid4()),title="Fixture",kind=kind,suffix=filename.split(".")[-1],quality=0)
            job, inserted = engine.enqueue(db, msg, report_insert=True)
            assert inserted
            assert engine.enqueue(db, msg, report_insert=True) == (job, False)
            if filename == "master.m3u8":
                engine.enqueue(db,dict(msg,quality=480))
        proc = subprocess.Popen(["/usr/bin/python3",str(resources/"engine.py"),"--worker"])
        try:
            deadline = time.monotonic()+100
            while time.monotonic()<deadline:
                rows=db.execute("SELECT * FROM jobs ORDER BY created").fetchall()
                if all(r["state"] in ("Complete","Failed") for r in rows): break
                time.sleep(.3)
            for row in rows:
                print(row["kind"],row["suffix"],row["state"],row["detail"],flush=True)
                assert row["state"]=="Complete"
                if row["kind"] != "direct":
                    samples = db.execute("SELECT track,bytes FROM samples WHERE id=?", (row["id"],)).fetchall()
                    assert any(s["bytes"] > 0 for s in samples), "Missing stream byte progress"
                    if "wrapped" not in row["url"]:
                        tracks = {s["track"] for s in samples}
                        assert {"video · track 1 of 2", "audio · track 2 of 2"} <= tracks, tracks
                output=Path(row["output"])
                if row["kind"]=="direct":
                    assert output.read_bytes()==(media/("clip."+row["suffix"])).read_bytes()
                if row["kind"] == "hls":
                    width = 320 if row["quality"] or "wrapped.m3u8" in row["url"] else 960
                    probe = subprocess.run([ffmpeg,"-hide_banner","-i",str(output)],capture_output=True).stderr
                    assert b"Duration: 00:00:02." in probe
                    assert ("%dx" % width).encode() in probe, "Unexpected selected rendition"
                ff("-xerror","-i",str(output),"-map","0:v:0","-map","0:a:0","-f","null","-")
            assert len(set(r["output"] for r in rows)) == len(sources) + 1
            request = dict(msg, id=str(uuid.uuid4()), title="Active removal", kind="direct",
                           suffix="mp4", url="http://127.0.0.1:%s/slow.mp4" % server.server_port)
            removed = engine.enqueue(db, request)
            part = outputs / (".videoharbor-" + removed) / "download.part"
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and (not part.exists() or not part.stat().st_size):
                time.sleep(.05)
            assert part.stat().st_size > 0
            with db:
                assert db.execute("UPDATE jobs SET state='Removing' WHERE id=? AND state='Downloading'",
                                  (removed,)).rowcount == 1
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and db.execute("SELECT 1 FROM jobs WHERE id=?", (removed,)).fetchone():
                time.sleep(.05)
            assert db.execute("SELECT 1 FROM jobs WHERE id=?", (removed,)).fetchone() is None
            assert 0 < part.stat().st_size < 64 * 65536
            assert not (outputs / "Active removal.mp4").exists()
            print("Active HTTP removal stopped the transfer and retained partial bytes", flush=True)
        finally:
            proc.terminate()
            proc.wait()
            server.shutdown()
