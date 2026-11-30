"""Builds video/warden-demo.mp4 from what tts.py and record.mjs wrote: the captured frames at their real timestamps,
the narration placed where each beat starts, a music bed ducked under it, loudness set for the web, and word-by-word
captions burned in by ffmpeg-skill's caption tool, so the video works with the sound off. Also writes warden-demo.srt.

Beats marked `wait` in script.json (the run waiting on a model or on GitHub Actions) are sped up as a whole to the
length of their narration, by a factor shown on screen ("SPED UP 2.7x") for as long as it applies. Every
other beat plays in real time, except page loads between beats, which are shortened to 0.35 s.

usage: python video/assemble.py <path to a checkout of kajisho5/ffmpeg-skill>     (needs ffmpeg with libass)
"""

import json
import math
import pathlib
import re
import subprocess
import sys
import wave
from array import array

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import music  # noqa: E402

WORK = HERE / "work"
SKILL = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else None
if not SKILL or not (SKILL / "scripts" / "caption.py").exists():
    sys.exit("usage: python video/assemble.py <ffmpeg-skill checkout>")
MAX_S = 179.0
script = json.loads((HERE / "script.json").read_text(encoding="utf-8"))
waits = {b["id"] for b in script["beats"] if b.get("wait")}
quiet = {b["id"] for b in script["beats"] if b.get("captions") is False}
timeline = json.loads((WORK / "timeline.json").read_text(encoding="utf-8"))
frames, beats, finished = timeline["frames"], timeline["beats"], timeline["finished"]
t0 = frames[0]["t"]

# Raw segments [a, b) with a speed factor each: the lead-in, then one per beat.
def speed(x):
    """A speed-up rounded down to one decimal (so the narration always fits); under 1.5x plays in real time."""
    f = math.floor(x * 10) / 10
    return f if f >= 1.5 else 1


live_from = {b["id"]: b["live_from"] for b in script["beats"] if b.get("live_from")}
event_at = {e["name"]: e["t"] for e in timeline.get("events", [])}
LOAD_S = 0.35     # a page load (the browser navigating, before a beat's narration starts) is shortened to this
first = beats[0].get("prep") or beats[0]["start"]
segs = [[t0, first, 1, None]]
for i, beat in enumerate(beats):
    if beat.get("prep"):
        load = beat["start"] - beat["prep"]
        segs.append([beat["prep"], beat["start"], max(1, load / LOAD_S), beat["id"] + " (page load)"])
    nxt = beats[i + 1] if i + 1 < len(beats) else None
    a, b = beat["start"], (nxt.get("prep") or nxt["start"]) if nxt else finished
    target = beat["speech"] + 0.6
    if beat["id"] in live_from and live_from[beat["id"]] in event_at:
        cut = event_at[live_from[beat["id"]]] - 1.5          # sped up until just before the moment, then real time
        f = speed((cut - a) / max(2.0, target - (b - cut)))
        segs.append([a, cut, f, beat["id"]])
        segs.append([cut, b, 1, beat["id"] + " (live)"])
        continue
    f = speed((b - a) / target) if beat["id"] in waits else 1
    segs.append([a, b, f, beat["id"]])


def out_time(t):
    """Raw (wall-clock) time to time in the finished video."""
    acc = 0.0
    for a, b, f, _ in segs:
        if t <= b:
            return acc + max(0.0, t - a) / f
        acc += (b - a) / f
    return acc


TOTAL = out_time(finished)
for a, b, f, bid in segs[1:]:
    print("%-22s raw %6.1f s  x%-5.4g -> %5.1f s" % (bid, b - a, f, (b - a) / f))
print("total %.1f s" % TOTAL)
if TOTAL > MAX_S:
    sys.exit("too long for the 3-minute limit: shorten the narration or the live beats")

# Video: each frame lasts until the next one was painted, in finished-video time.
with open(WORK / "frames.txt", "w", encoding="utf-8", newline="\n") as fh:
    fh.write("ffconcat version 1.0\n")
    for i, frame in enumerate(frames):
        end = frames[i + 1]["t"] if i + 1 < len(frames) else finished
        fh.write("file 'frames/%s'\nduration %.4f\n" % (frame["file"], max(out_time(end) - out_time(frame["t"]), 0.001)))
    fh.write("file 'frames/%s'\n" % frames[-1]["file"])

# Narration: one track, every clip at its beat's start.
rate = json.loads((WORK / "durations.json").read_text())["rate"]
track = array("h", bytes(2 * int((TOTAL + 1) * rate)))
starts = {}
for beat in beats:
    starts[beat["id"]] = out_time(beat["start"])
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(WORK / "audio" / (beat["id"] + ".wav")), "-ac", "1",
                    "-ar", str(rate), "-c:a", "pcm_s16le", str(WORK / "clip.wav")], check=True)
    with wave.open(str(WORK / "clip.wav"), "rb") as w:
        clip = array("h", w.readframes(w.getnframes()))
    at = int(starts[beat["id"]] * rate)
    end = min(at + len(clip), len(track))
    track[at:end] = clip[: end - at]
with wave.open(str(WORK / "narration.wav"), "wb") as w:
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(rate)
    w.writeframes(track.tobytes())

hits = [out_time(e["t"]) for e in timeline.get("events", []) if e["name"] == "STOP pressed"]
music.make(TOTAL + 1, hits, WORK / "music.wav")


def stamp(seconds):
    ms = int(round(seconds * 1000))
    return "%02d:%02d:%02d,%03d" % (ms // 3600000, ms % 3600000 // 60000, ms % 60000 // 1000, ms % 1000)


def chunks(text, limit=64):
    """Short phrases: whole sentences or clauses, one caption line or two at most."""
    out = []
    for part in re.split(r"(?<=[.?!:])\s+", text):
        while len(part) > limit:
            cut = part.rfind(", ", 0, limit)
            cut = cut + 1 if cut > 20 else part.rfind(" ", 0, limit)
            out.append(part[:cut].strip())
            part = part[cut:].strip()
        out.append(part)
    return [p for p in out if p]


srt = []
for beat in beats:
    if beat["id"] in quiet:
        continue
    pieces = chunks(beat["text"])
    weight = sum(len(p) for p in pieces)
    at = starts[beat["id"]]
    for piece in pieces:
        length = beat["speech"] * len(piece) / weight
        srt.append("%d\n%s --> %s\n%s\n" % (len(srt) + 1, stamp(at), stamp(at + length), piece))
        at += length
(HERE / "warden-demo.srt").write_text("\n".join(srt), encoding="utf-8", newline="\n")

# The badge on every sped-up stretch, for exactly as long as it is sped up.
badge = []
for a, b, f, name in segs:
    if f > 1 and not (name or "").endswith("(page load)"):
        s, e = out_time(a), out_time(b)
        en = "enable='between(t,%.3f,%.3f)'" % (s, e)
        badge.append("drawbox=x=30:y=30:w=300:h=58:color=0x0b0f14@0.88:t=fill:" + en)
        badge.append("drawtext=fontfile=../fonts/Geist.ttf:text='SPED UP %gx':fontsize=34:fontcolor=0xf2cc60:"
                     "x=30+(300-text_w)/2:y=30+(58-text_h)/2:%s" % (f, en))
vf = ",".join(["scale=1920:1080:flags=lanczos", "fps=30"] + badge + ["format=yuv420p"])

mix = ("[1:a]aformat=sample_rates=48000:channel_layouts=stereo,asplit=2[voice][key];"
       "[2:a]volume=0.32[bed];"
       "[bed][key]sidechaincompress=threshold=0.015:ratio=10:attack=15:release=450[duck];"
       "[voice][duck]amix=inputs=2:duration=first:normalize=0,loudnorm=I=-16:TP=-1.5:LRA=11,"
       "aresample=48000[a]")
subprocess.run([
    "ffmpeg", "-y", "-v", "warning", "-f", "concat", "-safe", "0", "-i", "frames.txt", "-i", "narration.wav",
    "-i", "music.wav", "-filter_complex", mix, "-map", "0:v", "-map", "[a]", "-vf", vf,
    "-c:v", "libx264", "-preset", "medium", "-crf", "16", "-c:a", "aac", "-b:a", "160k", "-shortest", "plain.mp4",
], check=True, cwd=str(WORK))

subprocess.run([
    sys.executable, str(SKILL / "scripts" / "caption.py"), str(WORK / "plain.mp4"),
    "--srt", str(HERE / "warden-demo.srt"), "--font", "Geist", "--fonts-dir", str(HERE / "fonts"), "--bold",
    "--size", "18", "--max-lines", "2", "--box", "--margin", "14",
    "--karaoke", "--karaoke-style", "word", "--karaoke-timing", "energy", "--highlight-color", "7CC4FF",
    "--animate", "pop", "--preset", "slow", "--quality", "22", "--overwrite", "-o", str(WORK / "captioned.mp4"),
], check=True)
subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(WORK / "captioned.mp4"), "-c", "copy",
                "-movflags", "+faststart", str(HERE / "warden-demo.mp4")], check=True)
print("%.1f s, %d frames, %.1f MB" % (TOTAL, len(frames), (HERE / "warden-demo.mp4").stat().st_size / 1e6))
