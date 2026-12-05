#!/usr/bin/python3
"""Hold the assembly lock across exec, including FFmpeg invoked by yt-dlp."""
import fcntl
import os
import sqlite3
import sys
from pathlib import Path

root = Path(os.environ.get("VIDEO_HARBOR_DATA", Path.home() / "Library/Application Support/Video Harbor"))
binary = Path(__file__).resolve().parents[1] / "bin/ffmpeg"


def report(stage):
    job = os.environ.get("VIDEO_HARBOR_JOB")
    if job:
        with sqlite3.connect(root / "queue.sqlite", timeout=10) as db:
            db.execute("UPDATE job_progress SET stage=?, speed=NULL, eta=NULL WHERE job_id=? "
                       "AND EXISTS (SELECT 1 FROM jobs WHERE id=? AND state='Downloading')",
                       (stage, job, job))


# Version and capability queries do not read or write media files.
if "-i" in sys.argv[1:]:
    lock = (root / "assembly.lock").open("a")
    report("Waiting to assemble")
    fcntl.flock(lock, fcntl.LOCK_EX)
    report("Assembling")
    os.set_inheritable(lock.fileno(), True)
os.execv(binary, [str(binary), *sys.argv[1:]])
