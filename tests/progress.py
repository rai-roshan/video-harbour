"""Check rate windows, legacy queues, fragment-only progress, and pause/retry."""
import contextlib
import importlib.util
import io
from email.message import Message
import sqlite3
import tempfile
from pathlib import Path
from unittest.mock import patch

resources = Path(__file__).resolve().parents[1] / "build/Video Harbor.app/Contents/Resources"
spec = importlib.util.spec_from_file_location("engine", resources / "engine.py")
engine = importlib.util.module_from_spec(spec)
spec.loader.exec_module(engine)

with patch.object(engine.time, "monotonic", return_value=0):
    rate = engine.RateWindow(9000)
assert rate.sample(0.5, 9050) is None
assert rate.sample(1, 9100) == 100
assert rate.sample(7, 9200) is None
assert rate.sample(8, 9300) == 100

with tempfile.TemporaryDirectory() as temp:
    engine.ROOT = Path(temp)
    with contextlib.closing(sqlite3.connect(engine.ROOT / "queue.sqlite")) as old:
        old.executescript((resources / "schema.sql").read_text().split("-- Additive migration")[0])
        old.execute("""INSERT INTO jobs(id,url,title,kind,suffix,quality,destination,state,bytes,created)
                       VALUES('fixture','https://example.test','Fixture','hls','m3u8',0,'.','Complete',500,0)""")
        old.commit()
    with contextlib.closing(engine.connect()) as db:
        assert tuple(db.execute("SELECT state,bytes FROM jobs").fetchone()) == ("Complete", 500)
        def state(value):
            with db:
                db.execute("UPDATE jobs SET state=?", (value,))
        state("Downloading")
        engine.checkpoint(db, {"id":"fixture"}, 100, fragment=3, fragments=10, speed=25)
        assert tuple(db.execute("SELECT fragment,fragments,speed,eta FROM job_progress").fetchone()) == (3,10,25,None)
        state("Paused")
        assert tuple(db.execute("SELECT fragment,fragments,speed,eta FROM job_progress").fetchone()) == (3,10,None,None)
        state("Queued")
        state("Downloading")
        assert tuple(db.execute("SELECT bytes,total,stage,fragment FROM jobs JOIN job_progress ON id=job_id").fetchone()) == (0,0,"Preparing",0)
        engine.checkpoint(db, {"id":"fixture"}, 200, 500, estimated=True, speed=100, eta=3)
        assert tuple(db.execute("SELECT estimated,speed,eta FROM job_progress").fetchone()) == (1,100,3)
        # Exercise the production HTTP read loop with a deterministic stalled response.
        for resumed, known in ((False, True), (False, False), (True, True)):
            state("Queued")
            state("Downloading")
            folder = Path(temp) / f"partial-{resumed}-{known}"
            folder.mkdir()
            offset = 9000 if resumed else 0
            if resumed:
                (folder / "download.part").write_bytes(bytes(offset))
                (folder / "validator.json").write_text('{"etag":"\\"v1\\""}')
            clock = [0.]
            class Response(io.BytesIO):
                status = 206 if resumed else 200
                headers = Message()
                def read1(self, _):
                    clock[0] += 6 if self.tell() == 200 else .5
                    return self.read(100)
            response = Response(bytes(600))
            response.headers["Content-Type"] = "video/mp4"
            response.headers["ETag"] = '"v1"'
            if known:
                response.headers["Content-Length"] = "600"
            if resumed:
                response.headers["Content-Range"] = "bytes 9000-9599/9600"
            snapshots = []
            checkpoint = engine.checkpoint
            def record(*args, **kwargs):
                checkpoint(*args, **kwargs)
                snapshots.append(tuple(db.execute("SELECT bytes,total,speed,eta FROM jobs JOIN job_progress ON id=job_id").fetchone()))
            with patch.object(engine.time, "monotonic", side_effect=lambda: clock[0]), patch.object(engine, "build_opener") as opener, patch.object(engine, "checkpoint", record):
                opener.return_value.open.return_value = response
                engine.direct(db, {"id":"fixture","url":"https://example.test/video","suffix":"mp4"}, folder)
            amount = offset + 600 if known else 0
            assert (offset+200, amount, 200, 2 if known else None) in snapshots
            assert (offset+300, amount, None, None) in snapshots  # First sample after stall.
print("Progress migration, resume rate, stall, unknown total, fragments, pause and retry passed")
