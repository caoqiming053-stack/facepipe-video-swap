#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把已落盘的换脸帧快速拼成样片 mp4（无声），用于验收自然度。"""
import sys, glob, cv2, os
from pathlib import Path

BASE = Path("D:/facepipe")
frames_dir = BASE / "work/sample/frames"
out = BASE / "output/sample_preview.mp4"
fps = 24.263

start = int(sys.argv[1]) if len(sys.argv) > 1 else 80
end = int(sys.argv[2]) if len(sys.argv) > 2 else 184
frames = sorted(frames_dir.glob("*.jpg"))
frames = [f for f in frames if start <= int(f.stem) < end]
print("frames", len(frames), "range", start, end)
if not frames:
    sys.exit("no frames")

first = cv2.imread(str(frames[0]))
h, w = first.shape[:2]
fourcc = cv2.VideoWriter_fourcc(*"mp4v")
vw = cv2.VideoWriter(str(out), fourcc, fps, (w, h))
for f in frames:
    img = cv2.imread(str(f))
    if img is not None:
        vw.write(img)
vw.release()
print("saved", out, os.path.getsize(out), "bytes", "dur %.1fs" % (len(frames)/fps))
