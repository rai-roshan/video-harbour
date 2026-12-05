"""Exercise packaged stream selection, remux, and multi-period playback over loopback."""
import contextlib
import functools
import http.server
import importlib.util
from array import array
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import uuid
import xml.etree.ElementTree as ET

resources = Path(__file__).resolve().parents[1] / "build/Video Harbor.app/Contents/Resources"
ffmpeg = str(resources / "bin/ffmpeg")


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    media = root / "media"
    media.mkdir()
    os.environ["VIDEO_HARBOR_DATA"] = str(root / "queue")
    spec = importlib.util.spec_from_file_location("engine", resources / "engine.py")
    engine = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(engine)

    def ff(*args):
        subprocess.run([ffmpeg, "-v", "error", "-nostdin", *args], cwd=media, check=True)

    ff("-f","lavfi","-i","testsrc2=size=160x90:rate=10","-f","lavfi","-i","sine=frequency=440",
       "-t","4","-c:v","libx264","-g","10","-c:a","aac","clip.mp4")
    ff("-f","lavfi","-i","sine=frequency=880","-t","4","-c:a","aac","tone.m4a")
    for name, mapping in [("video","0:v"),("english","0:a"),("french","0:a")]:
        ff("-i","tone.m4a" if name == "french" else "clip.mp4","-map",mapping,"-c","copy","-f","hls","-hls_time","1",
           "-hls_playlist_type","vod","-hls_segment_type","fmp4","-hls_fmp4_init_filename",name+"-init.mp4",name+".m3u8")
    master = ['#EXTM3U', '#EXT-X-VERSION:7']
    for lang, name in [("en","english"),("fr","french")]:
        master.append(f'#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",LANGUAGE="{lang}",NAME="{name}",DEFAULT={"YES" if lang=="en" else "NO"},AUTOSELECT=YES,URI="{name}.m3u8"')
        (media / (lang+".vtt")).write_text("WEBVTT\n\n00:00:00.000 --> 00:00:03.900\n"+name+" subtitle\n")
        (media/(lang+"-subs.m3u8")).write_text("#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\n"+lang+".vtt\n#EXT-X-ENDLIST\n")
        master.append(f'#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",LANGUAGE="{lang}",NAME="{name}",URI="{lang}-subs.m3u8"')
    master += ['#EXT-X-STREAM-INF:BANDWIDTH=220000,RESOLUTION=160x90,CODECS="avc1.42e01e,mp4a.40.2",AUDIO="audio",SUBTITLES="subs"', "video.m3u8"]
    (media/"master.m3u8").write_text("\n".join(master)+"\n")

    ff("-i","clip.mp4","-map","0","-c","copy","-f","dash","-seg_duration","1","multi.mpd")
    doc = ET.parse(media/"multi.mpd")
    ns = "{urn:mpeg:dash:schema:mpd:2011}"
    ET.register_namespace("", ns[1:-1])
    period = doc.getroot().find(ns+"Period")
    period.set("duration","PT4S")
    (media/"period2").mkdir()
    ff("-f","lavfi","-i","color=red:size=160x90:rate=10","-f","lavfi","-i","sine=frequency=660",
       "-t","4","-c:v","libx264","-g","10","-c:a","aac","-f","dash","-seg_duration","1","period2/second.mpd")
    second = ET.parse(media/"period2/second.mpd").getroot().find(ns+"Period")
    second.insert(0, ET.Element(ns+"BaseURL"))
    second[0].text = "period2/"
    second.attrib.update(id="1",start="PT4S",duration="PT4S")
    doc.getroot().append(second)
    doc.getroot().set("mediaPresentationDuration","PT8S")
    doc.write(media/"multi.mpd")
    handler = functools.partial(Quiet, directory=str(media))
    with http.server.ThreadingHTTPServer(("127.0.0.1",0),handler) as server, contextlib.closing(engine.connect()) as db:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        def message(name, kind, **choices):
            return dict(version=1, id=str(uuid.uuid4()), quality=0, title="Fixture", kind=kind,
                        url=f"http://127.0.0.1:{server.server_port}/{name}",suffix=name.split(".")[-1], **choices)

        def save(msg):
            job = engine.enqueue(db,msg,destination=str(root/"saved"))
            assert engine.enqueue(db,msg,destination=str(root/"saved")) == job
            db.execute("UPDATE jobs SET state='Downloading' WHERE id=?", (job,))
            db.commit()
            engine.run_job(db,db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone())
            state, detail, output = db.execute("SELECT state,detail,output FROM jobs WHERE id=?", (job,)).fetchone()
            assert state == "Complete", detail
            ff("-i",output,"-map","0:v","-map","0:a","-f","null","-")
            return Path(output)

        hls = message("master.m3u8","hls",audio="fr",subtitle="en",container="mp4")
        choices = engine.track_choices(hls)
        print("Track discovery",choices,flush=True)
        assert set(choices["audio"].split(",")) == {"en","fr"}
        assert set(choices["subtitle"].split(",")) == {"en","fr"}
        subtitled = save(hls)
        assert subtitled.suffix == ".mkv"
        assert "preserve" in db.execute("SELECT detail FROM jobs WHERE output=?", (str(subtitled),)).fetchone()[0]
        ff("-i",str(subtitled),"-map","0:s:0","-c:s","webvtt","selected.vtt")
        assert "english subtitle" in (media/"selected.vtt").read_text()
        mp4 = save(dict(hls,subtitle=""))
        assert mp4.suffix == ".mp4"
        samples = array("h")
        samples.frombytes(subprocess.check_output([ffmpeg, "-v","error","-ss","1","-i",str(mp4),
            "-t","1","-map","0:a:0","-ar","8000","-ac","1","-f","s16le","-"]))
        crossings = sum(a <= 0 < b for a,b in zip(samples,samples[1:]))
        assert 870 <= crossings <= 890, f"Incorrect selected audio frequency: {crossings}"
        dash = save(message("multi.mpd","dash"))
        assert abs(engine.stream_media.inspect(ffmpeg,dash)-8) < 0.5
        pixel = subprocess.check_output([ffmpeg, "-v","error","-ss","6","-i",str(dash),"-frames:v","1",
            "-vf","scale=1:1","-pix_fmt","rgb24","-f","rawvideo","-"])
        assert len(pixel) == 3 and pixel[0] > 200 and max(pixel[1:]) < 20, pixel
        print("Verified fMP4 HLS, selected subtitles, MP4 stream copy and eight-second multi-period DASH.")
