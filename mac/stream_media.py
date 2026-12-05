"""Validate stream outputs and recover PNG-prefixed MPEG-TS segments."""
import mmap
import os
import re
import subprocess
import tempfile
import zlib
from pathlib import Path

PNG = b"\x89PNG\r\n\x1a\n"


class MediaError(Exception):
    pass


def png_end(data, start):
    pos = start + len(PNG)
    first = True
    while pos + 12 <= len(data):
        length = int.from_bytes(data[pos:pos + 4], "big")
        kind = data[pos + 4:pos + 8]
        end = pos + 12 + length
        if end > len(data) or length > 32 * 1024 * 1024 or (first and kind != b"IHDR"):
            break
        if zlib.crc32(data[pos + 4:end - 4]) != int.from_bytes(data[end - 4:end], "big"):
            break
        if kind == b"IEND" and length == 0:
            return end
        pos, first = end, False
    raise MediaError("Invalid PNG wrapper in the downloaded stream.")


def normalize(source, target, check):
    """Strip complete PNGs only between runs of aligned transport packets."""
    with source.open("rb") as f:
        if f.read(8) != PNG:
            return False
        with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data, target.open("xb") as output:
            pos = 0
            while pos < len(data):
                start = png_end(data, pos)
                end = data.find(PNG, start)
                while end >= 0 and (end - start) % 188:
                    end = data.find(PNG, end + 1)
                if end < 0:
                    end = len(data)
                if end - start < 376 or (end - start) % 188:
                    raise MediaError("Image wrapper has no valid MPEG transport payload.")
                for offset in range(start, end, 188 * 8192):
                    check()
                    block = data[offset:min(end, offset + 188 * 8192)]
                    if block[::188] != b"G" * (len(block) // 188):
                        raise MediaError("Invalid packet alignment in wrapped HLS media.")
                    output.write(block)
                pos = end
    return True


def inspect_layout(ffmpeg, file):
    result = subprocess.run([ffmpeg, "-hide_banner", "-i", file], stderr=subprocess.PIPE)
    report = result.stderr.decode(errors="replace")
    dimensions = re.search(r"Stream #.*?Video:[^\n]*?(?<![\w/])([1-9]\d*)x([1-9]\d*)\b", report)
    duration = re.search(r"Duration: (\d+):(\d+):([\d.]+)", report)
    seconds = (int(duration[1])*3600 + int(duration[2])*60 + float(duration[3])) if duration else 0
    if not dimensions or min(map(int, dimensions.groups())) <= 1 or seconds <= 0:
        raise MediaError("Stream validation failed: missing playable video or duration.")
    tracks = []
    for kind, description in re.findall(r"Stream #.*?(Video|Audio|Subtitle): ([^\n]+)", report):
        codec = description.split(",", 1)[0]
        if kind == "Video":
            size = re.search(r"(?<![\w/])([1-9]\d*)x([1-9]\d*)\b", description)
            tracks.append((kind, codec, size.groups() if size else None))
        elif kind == "Audio":
            audio = re.search(r"(\d+) Hz, ([^,]+)", description)
            tracks.append((kind, codec, audio.groups() if audio else None))
        else:
            tracks.append((kind, codec))
    return seconds, tracks


def inspect(ffmpeg, file):
    return inspect_layout(ffmpeg, file)[0]


def remux(ffmpeg, files, output):
    args = [ffmpeg, "-nostdin", "-v", "error", "-n"]
    for file in files:
        args.extend(["-i", file])
    args.extend(["-map", "0:v:0", "-map", "1:a:0" if len(files) == 2 else "0:a:0?",
                 "-c", "copy", output])
    if subprocess.run(args, stderr=subprocess.DEVNULL).returncode:
        raise MediaError("Could not assemble the recovered audio and video.")


def repair_existing(ffmpeg, source, destination):
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        folder = Path(temp)
        raw = folder / "packets"
        with raw.open("wb") as out:
            subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-i", source, "-map", "0:v:0",
                            "-c", "copy", "-f", "data", "pipe:1"], stdout=out, check=True)
        ts = folder / "payload.ts"
        if not normalize(raw, ts, lambda: None):
            raise MediaError("This file does not contain PNG-wrapped transport packets.")
        result = folder / "repaired.mkv"
        remux(ffmpeg, [ts], result)
        seconds = inspect(ffmpeg, result)
        os.link(result, destination)
        return seconds
