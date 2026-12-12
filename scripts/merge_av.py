#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""音画合并：用 imageio-ffmpeg 自带 ffmpeg，绕开 av/cv2 不兼容的坑。"""
import sys, subprocess, os
import imageio_ffmpeg

def merge(video, audio, out, crf=18):
    exe = imageio_ffmpeg.get_ffmpeg_exe()
    cmd = [exe, "-y", "-i", video, "-i", audio,
           "-c:v", "libx264", "-crf", str(crf), "-preset", "medium",
           "-c:a", "aac", "-b:a", "128k", "-shortest",
           "-movflags", "+faststart", out]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print("MERGE_FAIL", r.stderr[-1000:])
        return False
    print("MERGE_OK", out, os.path.getsize(out), "bytes")
    return True

if __name__ == "__main__":
    if len(sys.argv) < 4:
        print("usage: merge_av.py <video> <audio> <out> [crf]")
        sys.exit(1)
    crf = int(sys.argv[4]) if len(sys.argv) > 4 else 18
    sys.exit(0 if merge(sys.argv[1], sys.argv[2], sys.argv[3], crf) else 1)
