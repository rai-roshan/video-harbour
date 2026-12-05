"""Exercise both FFmpeg callers and crash recovery with observable stand-in tools."""
import fcntl
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

resources = Path(__file__).resolve().parents[1] / "build/Video Harbor.app/Contents/Resources"


def wait(check):
    deadline = time.monotonic() + 15
    while not check():
        assert time.monotonic() < deadline, "Timed out waiting for assembly worker"
        time.sleep(.03)


def gone(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    app = root / "Resources"
    shutil.copytree(resources, app, ignore=shutil.ignore_patterns("bin", "__pycache__"))
    (app / "bin").mkdir()
    fake_ffmpeg = app / "bin/ffmpeg"
    fake_ffmpeg.write_text('''#!/usr/bin/python3
import fcntl, os, sys, time
from pathlib import Path
root = Path(os.environ["VIDEO_HARBOR_DATA"])
if sys.argv[-2] == "-i":
    sys.stderr.write("Duration: 00:00:02.00\\nStream #0:0: Video: h264, 320x180, 10 fps\\n")
    sys.exit(1)
with (root/"observed.lock").open("a") as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        (root/"overlap").touch()
    with (root/"assemblies").open("a") as log:
        print(Path(sys.argv[-1]).name, file=log)
    time.sleep(.4)
    Path(sys.argv[-1]).write_bytes(b"assembled")
''')
    fake_dl = app / "bin/yt-dlp"
    fake_dl.write_text('''#!/usr/bin/python3
import json, os, struct, subprocess, sys, zlib
from pathlib import Path
args = sys.argv
root = Path(os.environ["VIDEO_HARBOR_DATA"])
folder = Path(args[args.index("-o")+1]).parent
tool = Path(args[args.index("--ffmpeg-location")+1])/"ffmpeg"
if args[-1].endswith("/wrapped"):
    def chunk(kind, data):
        return struct.pack(">I",len(data))+kind+data+struct.pack(">I",zlib.crc32(kind+data))
    png = bytes.fromhex("89504e470d0a1a0a")+chunk(b"IHDR",bytes(13))+chunk(b"IEND",b"")
    (folder/"stream.mp4").write_bytes(png+(b"G"+bytes(187))*4)
    (folder/"stream.selection").write_text(json.dumps(dict(duration=2,format_id="0",ext="mp4")))
child = subprocess.Popen([tool,"-i","fixture","-c","copy",folder/"stream.mkv"])
with (root/"waiting").open("a") as log:
    print(folder.name, child.pid, file=log)
sys.exit(child.wait())
''')
    fake_ffmpeg.chmod(0o755)
    fake_dl.chmod(0o755)
    db = sqlite3.connect(root/"queue.sqlite", isolation_level=None)
    db.executescript((app/"schema.sql").read_text())
    ids = [str(uuid.uuid4()) for _ in range(2)]
    for k, name in zip(ids, ("ordinary","wrapped")):
        db.execute("INSERT INTO jobs(id,url,title,kind,suffix,quality,destination,created) "
                   "VALUES(?,?,?,'hls','m3u8',0,?,?)",
                   (k,"https://example.test/"+name,name,temp,time.time()))

    def start():
        return subprocess.Popen(["/usr/bin/python3", app/"engine.py", "--worker"],
                                env=dict(os.environ, VIDEO_HARBOR_DATA=temp))

    def waiters():
        path = root / "waiting"
        return path.read_text().splitlines() if path.exists() else []

    with (root/"assembly.lock").open("a") as gate:
        fcntl.flock(gate, fcntl.LOCK_EX)
        proc = start()
        try:
            wait(lambda: len(waiters()) == 2)
            def stages():
                return [row[0] for row in db.execute("SELECT stage FROM job_progress ORDER BY stage")]
            wait(lambda: stages() == ["Waiting to assemble"] * 2)
            db.execute("UPDATE jobs SET state='Pausing' WHERE id=?", (ids[0],))
            wait(lambda: db.execute("SELECT state FROM jobs WHERE id=?", (ids[0],)).fetchone()[0] == "Paused")
            assert gone(int(next(line.split()[1] for line in waiters() if ids[0] in line)))
            db.execute("UPDATE jobs SET state='Queued' WHERE id=?", (ids[0],))
            wait(lambda: len(waiters()) == 3)
            old_pids = [int(line.split()[1]) for line in waiters()]
            proc.kill()
            proc.wait()
            proc = start()
            wait(lambda: len(waiters()) == 5)
            assert all(gone(pid) for pid in old_pids)
            fcntl.flock(gate, fcntl.LOCK_UN)
            wait(lambda: stages() == ["Assembling", "Waiting to assemble"])
            wait(lambda: db.execute("SELECT count(*) FROM jobs WHERE state='Complete'").fetchone()[0] == 2)
            assert not (root/"overlap").exists()
            assert sorted((root/"assemblies").read_text().splitlines()) == ["stream.mkv","stream.mkv","stream.recovered.mkv"]
        finally:
            proc.terminate()
            proc.wait()
            db.close()
print("Assembly concurrency peaked at one across both callers. Blocked job groups stopped before restart.")
