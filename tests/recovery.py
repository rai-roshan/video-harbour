"""Verify safe range recovery, source changes, and user-initiated pause and cancel."""
import contextlib
import importlib.util
import io
import json
import os
import shlex
import struct
import sys
import tempfile
import uuid
from pathlib import Path
from unittest.mock import patch

root = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("engine", root / "build/Video Harbor.app/Contents/Resources/engine.py")
engine = importlib.util.module_from_spec(spec)
spec.loader.exec_module(engine)


class Headers(dict):
    def get_content_type(self):
        return "video/mp4"


class Reply(io.BytesIO):
    def __init__(self, data, status, headers):
        super().__init__(data)
        self.status = status
        self.headers = Headers(headers)


with tempfile.TemporaryDirectory() as temp:
    engine.ROOT = Path(temp) / "queue"
    dest = Path(temp) / "saved"
    with contextlib.closing(engine.connect()) as db:
        db.execute("INSERT INTO preferences VALUES('destination',?)", (str(dest),))
        db.commit()
        for change in (False, True):
            msg = dict(id=str(uuid.uuid4()), version=1, kind="direct", suffix="mp4", quality=0,
                       title="Movie", url="https://example.test/token")
            job = engine.enqueue(db, msg)
            db.execute("UPDATE jobs SET state='Downloading' WHERE id=?", (job,))
            db.commit()
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
            folder = dest / (".videoharbor-" + job)
            folder.mkdir(parents=True)
            (folder / "download.part").write_bytes(b"old")
            (folder / "validator.json").write_text(json.dumps({"etag": '"1"'}))
            def serve(request, **_):
                assert request.get_header("Range") == "bytes=3-"
                assert request.get_header("If-range") == '"1"'
                opener.call_args.args[0].http_request(request)
                if change:
                    return Reply(b"newfile", 200, {"Content-Length":"7", "ETag":'"2"'})
                return Reply(b"file", 206, {"Content-Range":"bytes 3-6/7", "ETag":'"1"'})
            with patch.object(engine, "build_opener") as opener:
                opener.return_value.open.side_effect = serve
                engine.run_job(db, row)
            result = db.execute("SELECT state,output FROM jobs WHERE id=?", (job,)).fetchone()
            assert result[0] == "Complete"
            assert Path(result[1]).read_bytes() == (b"newfile" if change else b"oldfile")
            saved_hops = db.execute("SELECT hops FROM direct_attempts WHERE job_id=?", (job,)).fetchone()[0]
            command = shlex.split(json.loads(saved_hops)[0]["curl"])
            assert "Range: bytes=3-" in command
            assert 'If-Range: "1"' in command

        # Simulate process death after filesystem publication but before database commit.
        crash_job = engine.enqueue(db, dict(msg, id=str(uuid.uuid4()), title="Publication"))
        with db:
            db.execute("UPDATE jobs SET state='Downloading' WHERE id=?", (crash_job,))
        interrupted = db.execute("SELECT * FROM jobs WHERE id=?", (crash_job,)).fetchone()
        saved_link = os.link
        def crash_after_link(part, output):
            saved_link(part, output)
            raise SystemExit()
        with patch.object(engine, "build_opener") as opener, patch.object(os, "link", crash_after_link):
            opener.return_value.open.return_value = Reply(b"complete", 200, {})
            try:
                engine.run_job(db, interrupted)
            except SystemExit:
                pass
        with patch.object(engine, "direct", side_effect=AssertionError("Redownload after publication")):
            engine.run_job(db, interrupted)
        assert db.execute("SELECT state FROM jobs WHERE id=?", (crash_job,)).fetchone()[0] == "Complete"
        assert [f.read_bytes() for f in dest.glob("Publication*.mp4")] == [b"complete"]

        db.execute("UPDATE jobs SET state='Pausing' WHERE id=?", (job,))
        db.commit()
        try:
            engine.checkpoint(db, row, 3)
        except engine.Interrupted:
            pass
        else:
            raise AssertionError("The worker ignored pause")
        with patch.object(os, "getppid", return_value=1):
            engine.worker(db)
            assert db.execute("SELECT state FROM jobs WHERE id=?", (job,)).fetchone()[0] == "Paused"
            folder.mkdir()
            (folder/"download.part").write_bytes(b"partial")
            db.execute("UPDATE jobs SET state='Canceling' WHERE id=?", (job,))
            db.commit()
            engine.worker(db)
            assert not folder.exists()
            assert db.execute("SELECT state FROM jobs WHERE id=?", (job,)).fetchone()[0] == "Canceled"

        # Actual framing, storage and response, with Launch Services isolated from the test.
        body = json.dumps(dict(msg, id=str(uuid.uuid4()))).encode()
        stdin, stdout = io.TextIOWrapper(io.BytesIO(struct.pack("<I",len(body))+body)), io.TextIOWrapper(io.BytesIO())
        with patch.object(sys,"stdin",stdin), patch.object(sys,"stdout",stdout), patch.object(engine.subprocess,"run") as launch:
            launch.return_value.returncode = 0
            engine.bridge()
        reply = stdout.buffer.getvalue()
        assert struct.unpack("<I", reply[:4])[0] == len(reply)-4
        job = json.loads(reply[4:])["id"]
        assert db.execute("SELECT state FROM jobs WHERE id=?", (job,)).fetchone()[0] == "Queued"

        # Pending removals survive worker restart and retain bytes for every unfinished state.
        other = engine.connect()
        try:
            for state in ("Queued", "Paused", "Failed", "Pausing", "Canceling", "Downloading"):
                request = dict(msg, id=str(uuid.uuid4()))
                job = engine.enqueue(db, request)
                folder = dest / (".videoharbor-" + job)
                folder.mkdir()
                part = folder / "download.part"
                part.write_bytes(b"partial")
                with db:
                    db.execute("UPDATE jobs SET state=? WHERE id=?", (state, job))
                row = db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()

                def request_removal(*_):
                    with other:
                        other.execute("UPDATE jobs SET state='Removing' WHERE id=?", (job,))
                    return part, "mp4"

                if state == "Downloading":
                    with patch.object(engine, "direct", request_removal):
                        engine.run_job(db, row)
                    assert not db.execute("SELECT output FROM jobs WHERE id=?", (job,)).fetchone()[0]
                    try:
                        engine.checkpoint(db, row, 7)
                    except engine.Interrupted:
                        pass
                    else:
                        raise AssertionError("The worker ignored removal")
                else:
                    request_removal()

                # Isolate this removal from the bridge test's queued job.
                with db:
                    db.execute("UPDATE jobs SET state='Paused' WHERE state='Queued'")
                with patch.object(os, "getppid", return_value=1):
                    engine.worker(db)
                assert db.execute("SELECT 1 FROM jobs WHERE id=?", (job,)).fetchone() is None
                assert part.read_bytes() == b"partial"
                assert engine.enqueue(db, request) == job
                with db:
                    db.execute("UPDATE jobs SET state='Paused' WHERE id=?", (job,))
        finally:
            other.close()
print("Range recovery, changed source, pause, cancel, removal and native framing passed")
