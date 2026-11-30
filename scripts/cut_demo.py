"""Cut the raw demo recording to at most 3 minutes: waiting stretches (marked by record_demo.py) are sped up, nothing
is removed or reordered, and the badge in the top-right corner is redrawn with the real factor of each segment.

  python scripts/cut_demo.py demo/marks.json demo/warden-demo.mp4 [--max 178]
"""
from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

FONT = "C\\:/Windows/Fonts/segoeuib.ttf"


def duration(path: str) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                         capture_output=True, text=True).stdout.strip()
    return float(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("marks")
    ap.add_argument("out")
    ap.add_argument("--max", type=float, default=178.0)
    a = ap.parse_args()
    data = json.loads(Path(a.marks).read_text(encoding="utf-8"))
    video, marks = data["video"], data["marks"]
    total = duration(video)
    segs = []
    for i, m in enumerate(marks):
        end = marks[i + 1]["t"] if i + 1 < len(marks) else total
        if end - m["t"] > 0.05:
            segs.append([m["t"], end, m["speed"]])
    if segs and segs[0][0] > 0.05:
        segs.insert(0, [0.0, segs[0][0], 1.0])
    merged = []                       # a sliver shorter than 0.5 s has no frames and breaks concat: join it on
    for seg in segs:
        if merged and seg[1] - seg[0] < 0.5:
            merged[-1][1] = seg[1]
        elif merged and merged[-1][1] - merged[-1][0] < 0.5:
            merged[-1] = [merged[-1][0], seg[1], seg[2]]
        else:
            merged.append(seg)
    segs = merged
    live = sum(e - s for s, e, sp in segs if sp == 1)
    fast = sum(e - s for s, e, sp in segs if sp > 1)
    need = max(1.0, fast / max(1.0, a.max - live)) if fast else 1.0
    factor = max(6.0, need)          # one factor for every sped-up stretch, shown on screen
    if live + fast / factor > a.max:
        raise SystemExit(f"cannot fit: live parts alone are {live:.0f} s")
    tmp = Path(a.out).with_suffix("")
    tmp = tmp.parent / (tmp.name + "-segments")
    tmp.mkdir(parents=True, exist_ok=True)
    files = []
    for i, (s, e, sp) in enumerate(segs):
        f = factor if sp > 1 else 1.0
        badge = f"REAL RUN  sped up {f:.0f}x" if f > 1 else "REAL RUN  live"
        vf = (f"setpts=(PTS-STARTPTS)/{f},fps=30,drawbox=x=(iw-356)/2:y=4:w=356:h=40:color=0xb62324@1:t=fill,"
              f"drawtext=fontfile='{FONT}':text='{badge}':x=(w-356)/2+10:y=12:fontsize=20:fontcolor=white,format=yuv420p")
        seg = tmp / f"seg{i:02d}.mp4"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{s:.3f}", "-to", f"{e:.3f}", "-i", video, "-an",
                        "-vf", vf, "-c:v", "libx264", "-crf", "20", "-preset", "veryfast", str(seg)], check=True)
        files.append(seg)
    lst = tmp / "list.txt"
    lst.write_text("".join(f"file '{x.resolve().as_posix()}'\n" for x in files), encoding="utf-8")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy",
                    "-movflags", "+faststart", a.out], check=True)
    print(f"{a.out}: {duration(a.out):.1f} s (live parts {live:.0f} s, waits {fast:.0f} s at {factor:.0f}x)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
