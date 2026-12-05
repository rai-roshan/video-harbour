"""Verify bounded retries and HLS checkpoint identity without touching the user's queue."""
import contextlib
import errno
import io
import json
from pathlib import Path
import sys
import tempfile
from email.message import Message
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "build/Video Harbor.app/Contents/Resources"))
import engine
import hls_resume

source = "https://fixture.test/movie.m3u8"
manifest = b"#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2,\na.ts\n#EXTINF:2,\nb.ts\n#EXT-X-ENDLIST\n"
payload = (b"G" + bytes(187)) * 2


class Reply(io.BytesIO):
    status = 200
    def __init__(self, url, data, etag):
        super().__init__(data)
        self.url = url
        self.headers = Message()
        self.headers["ETag"] = etag
        self.headers["Content-Length"] = str(len(data))

    def geturl(self):
        return self.url


for scenario in ("same", "changed manifest", "changed segment", "damaged local bytes", "weak validator", "unconfirmed validator"):
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        requested = []
        restart = False
        def open_url(url, headers=None):
            headers = headers or {}
            if url == source:
                body = manifest.replace(b"a.ts", b"new.ts") if restart and scenario == "changed manifest" else manifest
                return Reply(url, body, '"playlist"')
            if url.endswith("/b.ts") and not restart:
                raise TimeoutError()
            tag = 'W/"weak"' if scenario == "weak validator" else '"strong"'
            if restart and scenario == "changed segment":
                tag = '"changed"'
            requested.append((url, headers.get("If-None-Match")))
            if headers.get("If-None-Match") == tag:
                confirmed = {} if scenario == "unconfirmed validator" else {"ETag":tag}
                raise HTTPError(url, 304, "", confirmed, io.BytesIO())
            body = payload + (payload if tag == '"changed"' else b"")
            return Reply(url, body, tag)
        def download():
            return hls_resume.download(source, folder, open_url, "ffmpeg", lambda path: 4,
                                       lambda *args: None, lambda text: None)
        try:
            download()
        except TimeoutError:
            pass
        else:
            raise AssertionError("Expected interruption")
        restart = True
        requested.clear()
        if scenario == "damaged local bytes":
            (folder/"segments/0.ts").write_bytes(b"corrupt")
        with patch.object(hls_resume.subprocess, "run") as ffmpeg:
            ffmpeg.return_value.returncode = 0
            download()
        assert bool(requested[0][1]) == (scenario in ("same", "changed segment", "unconfirmed validator")), requested
        if scenario == "unconfirmed validator":
            assert requested[:2] == [(source.replace("movie.m3u8","a.ts"), '"strong"'),
                                     (source.replace("movie.m3u8","a.ts"), None)]
        expected = payload * (2 if scenario == "changed segment" else 1)
        assert (folder/"segments/0.ts").read_bytes() == expected

with tempfile.TemporaryDirectory() as tmp:
    engine.ROOT = Path(tmp)
    with contextlib.closing(engine.connect()) as db:
        db.execute("INSERT INTO jobs(id,url,title,kind,suffix,quality,destination,state,created) VALUES('a',?,'a','direct','mp4',0,?,'Downloading',0)",(source,tmp))
        db.commit()
        job = db.execute("SELECT * FROM jobs").fetchone()
        for code, attempts in [(503,4),(403,1),(404,1),(429,4)]:
            with patch.object(engine,"direct",side_effect=HTTPError(source,code,"",{},io.BytesIO())) as transfer, patch.object(engine.time,"sleep") as wait:
                engine.run_job(db,job)
                assert transfer.call_count == attempts
                assert [c.args[0] for c in wait.call_args_list] == [1,2,4][:attempts-1]
                assert str(code) in db.execute("SELECT detail FROM jobs").fetchone()[0]
                db.execute("UPDATE jobs SET state='Downloading'")
                db.commit()
        with patch.object(engine,"direct",side_effect=OSError(errno.ENOSPC,"full")):
            engine.run_job(db,job)
        assert "Free space" in db.execute("SELECT detail FROM jobs").fetchone()[0]

        delivery = "https://media.fixture.test/file.mp4?token=private"

        def failed_delivery(req, **_):
            trace = opener.call_args.args[0]
            trace.redirect_request(req, None, 302, "", {}, delivery)
            raise HTTPError(delivery, 404, "", {}, io.BytesIO())

        for retry in (False, True):
            with db:
                db.execute("UPDATE jobs SET state='Downloading' WHERE id='a'")
            with patch.object(engine, "build_opener") as opener:
                if retry:
                    opener.return_value.open.side_effect = HTTPError(source, 410, "", {}, io.BytesIO())
                else:
                    opener.return_value.open.side_effect = failed_delivery
                engine.run_job(db, job)
        stored = [json.loads(r[0]) for r in db.execute("SELECT hops FROM direct_attempts ORDER BY id")]
        assert [[hop["status"] for hop in attempt] for attempt in stored] == [[302, 404], [410]]
        assert stored[0][1]["url"] == "https://media.fixture.test/file.mp4?[redacted]"
        with db:
            db.execute("DELETE FROM jobs WHERE id='a'")
        assert db.execute("SELECT count(*) FROM direct_attempts").fetchone()[0] == 0
print("Retry limits, permanent failures, disk errors, and valid/changed/damaged HLS checkpoints passed.")

entry = "https://fixture.test/entry"
delivery = "https://media.fixture.test/clip"
scope = engine.referrer_scope([
    {"endpoint": entry, "referer": "https://fixture.test/watch"},
    {"endpoint": delivery, "referer": "https://fixture.test/"},
])
trace = engine.DirectRedirectTrace(entry, referrers=scope)
initial = trace.https_request(Request(entry))
assert initial.get_header("Referer") == "https://fixture.test/watch"
first = trace.https_request(trace.redirect_request(initial, None, 302, "", {}, delivery + "?fresh=1"))
assert first.get_header("Referer") == "https://fixture.test/"
for onward in ("https://media.fixture.test/other", "https://media.fixture.test:444/clip",
               "https://elsewhere.test/clip", "http://media.fixture.test/clip"):
    following = trace.http_request(trace.redirect_request(first, None, 302, "", {}, onward))
    assert following.get_header("Referer") is None
print("Referrer stays scoped to the observed delivery endpoint.")
