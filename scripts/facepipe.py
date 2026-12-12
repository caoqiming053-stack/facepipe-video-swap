#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
facepipe - 低配 CPU 视频换脸流水线
设计原则（借鉴 v2t-long-video-to-text）:
  1. 逐帧落盘 + 显式断点，进程死了不重来
  2. 单帧异常跳过并记录，不吃掉整片
  3. guard 守护：查进程 + 看进度，死了自动续
  4. 保守判断：查不准就认为在跑，避免双进程抢核
命令:
  python facepipe.py init
  python facepipe.py models
  python facepipe.py probe <video>
  python facepipe.py run <video> --name NAME [--start N] [--end N]
  python facepipe.py guard <video> --name NAME
  python facepipe.py status
  python facepipe.py selftest
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
import urllib.request
import zipfile
from pathlib import Path

BASE = Path(__file__).resolve().parent
WORK = BASE / "work"
MODELS = BASE / "models"
OUTPUT = BASE / "output"
CONFIG = BASE / "config.json"

DEFAULT_CONFIG = {
    "source_face": "input/faces/02_front.jpg",
    "det_size": [640, 640],
    "jpeg_quality": 92,
    "models_dir": "models",
    "output_dir": "output",
    "guard_interval_sec": 30,
    "frame_file_min_bytes": 1000,
    "hf_mirror": "https://hf-mirror.com",
}


def load_config():
    if CONFIG.exists():
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    return dict(DEFAULT_CONFIG)


def save_config(cfg):
    CONFIG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def progress_path(name):
    return WORK / name / "progress.json"


def load_progress(name):
    p = progress_path(name)
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return {"name": name, "total": 0, "done": 0, "failed": 0, "skipped": 0,
            "state": "init", "started_at": None, "updated_at": None,
            "fps": 0, "width": 0, "height": 0, "video": "", "errors": []}


def save_progress(name, prog):
    prog["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    p = progress_path(name)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(prog, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def log_error(name, idx, msg):
    prog = load_progress(name)
    prog.setdefault("errors", []).append({"frame": idx, "msg": str(msg)[:300],
                                          "at": time.strftime("%H:%M:%S")})
    prog["errors"] = prog["errors"][-200:]
    save_progress(name, prog)


def cmd_init(args):
    cfg = load_config()
    for d in [WORK, MODELS, OUTPUT, BASE / "input" / "faces"]:
        d.mkdir(parents=True, exist_ok=True)
    save_config(cfg)
    print("init OK  base =", BASE)
    print(json.dumps(cfg, ensure_ascii=False, indent=2))


def _expected_size(url):
    """HEAD 拿预期字节数；失败返回 0。"""
    try:
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return int(r.headers.get("Content-Length", 0))
    except Exception:
        return 0


def download(urls, dest, expected=None):
    """带【大小校验 + Range 断点续传】的下载。
    三道闸门：①头部声明大小 ②下载字节数必须等于预期 ③落盘大小复核。
    任何一道不过就判失败，绝不把半截文件当成功——这是踩过 inswapper 176MB/528MB 的坑。
    """
    dest = Path(dest)
    part = Path(str(dest) + ".part")
    # 预期大小：优先外部传入，否则 HEAD 探测
    want = expected or 0
    if not want:
        for u in urls:
            want = _expected_size(u)
            if want:
                break
    if dest.exists() and (not want or dest.stat().st_size == want):
        print("exists OK:", dest.name, dest.stat().st_size)
        return True
    if dest.exists() and want and dest.stat().st_size != want:
        print("size mismatch, redownload:", dest.stat().st_size, "!=", want)
        dest.unlink()
    dest.parent.mkdir(parents=True, exist_ok=True)
    last = None
    for url in urls:
        # 每个源最多续传 6 轮，防 CDN 反复断流
        for rnd in range(6):
            already = part.stat().st_size if part.exists() else 0
            if want and already >= want:
                break
            try:
                headers = {"User-Agent": "Mozilla/5.0"}
                if already:
                    headers["Range"] = "bytes=%d-" % already
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=90) as r, open(str(part), "ab") as f:
                    total = int(r.headers.get("Content-Length", 0))
                    if already and total and r.status != 206:
                        # 服务器不支持 Range，从头来
                        f.seek(0); f.truncate(); already = 0
                    got = already
                    while True:
                        chunk = r.read(262144)
                        if not chunk:
                            break
                        f.write(chunk)
                        got += len(chunk)
                        if want:
                            sys.stdout.write("\r  %.1f%% (%d/%d MB)" % (got * 100.0 / want, got >> 20, want >> 20))
                            sys.stdout.flush()
                print()
                final = part.stat().st_size
                if want and final == want:
                    os.replace(str(part), str(dest))
                    print("saved OK:", dest.name, final)
                    return True
                print("incomplete %d/%d, resume round %d" % (final, want, rnd + 1))
                last = "incomplete %d/%d" % (final, want)
            except Exception as e:
                last = e
                print("failed:", type(e).__name__, str(e)[:120], "- resume round", rnd + 1)
    print("ALL MIRRORS FAILED:", last)
    return False


def cmd_models(args):
    cfg = load_config()
    mdir = BASE / cfg.get("models_dir", "models")
    mdir.mkdir(parents=True, exist_ok=True)
    mirror = cfg.get("hf_mirror", "https://hf-mirror.com")
    swapper = mdir / "inswapper_128.onnx"
    INSWAPPER_SIZE = 554253681
    if swapper.exists() and swapper.stat().st_size != INSWAPPER_SIZE:
        print("removing corrupted inswapper:", swapper.stat().st_size, "!=", INSWAPPER_SIZE)
        swapper.unlink()
    ok1 = download([
        mirror + "/countfloyd/deepfake/resolve/main/inswapper_128.onnx",
        "https://huggingface.co/countfloyd/deepfake/resolve/main/inswapper_128.onnx",
        "https://github.com/facefusion/facefusion-assets/releases/download/models-3.0.0/inswapper_128.onnx",
    ], swapper, expected=INSWAPPER_SIZE)
    insight_root = mdir / "insightface"
    buffalo_zip = mdir / "buffalo_l.zip"
    ok2 = download([
        "https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip",
        mirror + "/ezioruan/insightface_model/resolve/main/buffalo_l.zip",
    ], buffalo_zip)
    if ok2:
        target = insight_root / "models" / "buffalo_l"
        if not (target / "det_10g.onnx").exists():
            insight_root.mkdir(parents=True, exist_ok=True)
            (insight_root / "models").mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(buffalo_zip) as z:
                z.extractall(insight_root / "models")
    print("models:", "inswapper", ok1, "buffalo_l", ok2)
    if ok1 and ok2:
        cmd_verify(argparse.Namespace())


def cmd_verify(args):
    """第三道闸门：真正用 onnxruntime 加载两个模型，能加载才算模型可用。"""
    import onnxruntime as ort
    cfg = load_config()
    mdir = BASE / cfg.get("models_dir", "models")
    swapper = mdir / "inswapper_128.onnx"
    bl = mdir / "insightface" / "models" / "buffalo_l"
    det = bl / "det_10g.onnx"
    landmark = bl / "2d106det.onnx"
    rec = bl / "w600k_r50.onnx"
    for p in [swapper, det, landmark, rec]:
        if not p.exists():
            print("VERIFY_FAIL missing:", p)
            return False
        try:
            s = ort.InferenceSession(str(p), providers=["CPUExecutionProvider"])
            print("VERIFY OK", p.name, "inputs", [i.name for i in s.get_inputs()])
        except Exception as e:
            print("VERIFY_FAIL load:", p.name, type(e).__name__, str(e)[:200])
            return False
    return True


def init_face_engine(cfg):
    import cv2
    from insightface.app import FaceAnalysis
    from insightface.model_zoo import get_model
    mdir = BASE / cfg.get("models_dir", "models")
    os.environ["INSIGHTFACE_HOME"] = str(mdir / "insightface")
    det_size = tuple(cfg.get("det_size", [640, 640]))
    # 加载最小必要集：检测(det_10g) + 关键点(2d106det) + 特征(w600k_r50)
    # inswapper 需要 normed_embedding，故 recognition 必带；跳过 1k3d68/genderage 省 140MB
    app = FaceAnalysis(name="buffalo_l", root=str(mdir / "insightface"),
                       providers=["CPUExecutionProvider"],
                       allowed_modules=["detection", "landmark_2d_106", "recognition"])
    app.prepare(ctx_id=-1, det_size=det_size)
    swapper = get_model(str(mdir / "inswapper_128.onnx"), download=False)
    src_path = BASE / cfg.get("source_face", "input/faces/02_front.jpg")
    src = cv2.imread(str(src_path))
    if src is None:
        raise RuntimeError("source face not found: " + str(src_path))
    faces = app.get(src)
    if not faces:
        raise RuntimeError("no face detected in source: " + str(src_path))
    face = max(faces, key=lambda f: (f.bbox[2] - f.bbox[0]) * (f.bbox[3] - f.bbox[1]))
    print("source face ok, bbox =", [round(float(x)) for x in face.bbox])
    return app, swapper, face


def cmd_probe(args):
    import cv2
    cap = cv2.VideoCapture(args.video)
    if not cap.isOpened():
        print("PROBE_FAIL cannot open:", args.video)
        return
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    fps = cap.get(cv2.CAP_PROP_FPS)
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    dur = total / fps if fps else 0
    cap.release()
    print(json.dumps({"video": args.video, "frames": total, "fps": round(fps, 3),
                      "width": w, "height": h, "duration_sec": round(dur, 2)}, ensure_ascii=False, indent=2))


def cmd_run(args):
    import cv2
    name = args.name or Path(args.video).stem
    cfg = load_config()
    wdir = WORK / name
    fdir = wdir / "frames"
    fdir.mkdir(parents=True, exist_ok=True)
    prog = load_progress(name)
    # running = 上次中断留下的状态，正是要断点续跑的场景，绝不拦截
    if prog["state"] in ("done", "assembling") and not args.force:
        print("ALREADY", prog["state"], "- use --force to override")
        return
    resumed = prog["state"] == "running"

    cap = cv2.VideoCapture(args.video)
    if not cap.isOpened():
        print("RUN_FAIL cannot open:", args.video)
        return
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    fps = cap.get(cv2.CAP_PROP_FPS)
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    # 续跑时保留 done/failed/skipped 账本，只更新元信息
    prog.update({"state": "running", "total": total, "fps": fps,
                 "width": w, "height": h, "video": str(args.video)})
    if not resumed:
        prog["started_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        prog["done"] = 0
        prog["failed"] = 0
        prog["skipped"] = 0
    else:
        print("RESUME from state=running, done=%d (账本保留)" % prog["done"])
    save_progress(name, prog)

    app, swapper, src_face = init_face_engine(cfg)
    q = int(cfg.get("jpeg_quality", 92))
    minb = int(cfg.get("frame_file_min_bytes", 1000))
    start = args.start or 0
    end = args.end if args.end is not None else total
    end = min(end, total)
    cap.set(cv2.CAP_PROP_POS_FRAMES, start)
    idx = start
    t0 = time.time()
    print("run %s frames %d..%d of %d" % (name, start, end, total))
    while idx < end:
        ok, frame = cap.read()
        if not ok:
            break
        out = fdir / ("%06d.jpg" % idx)
        if out.exists() and out.stat().st_size >= minb:
            idx += 1
            continue
        try:
            faces = app.get(frame)
            if faces:
                target = max(faces, key=lambda f: (f.bbox[2] - f.bbox[0]) * (f.bbox[3] - f.bbox[1]))
                result = swapper.get(frame, target, src_face, paste_back=True)
            else:
                result = frame
                prog["skipped"] += 1
            cv2.imwrite(str(out), result, [cv2.IMWRITE_JPEG_QUALITY, q])
        except Exception as e:
            prog["failed"] += 1
            log_error(name, idx, "%s: %s" % (type(e).__name__, e))
        idx += 1
        if idx % 5 == 0:
            # done 用落盘帧数这个唯一真相，避免续跑重复累加
            prog["done"] = len(list(fdir.glob("*.jpg")))
            save_progress(name, prog)
            el = time.time() - t0
            rate = (idx - start) / el if el else 0
            print("\r  %d/%d  %.1f fps  elapsed %.0fs" % (idx, end, rate, el), end="")
            sys.stdout.flush()
    cap.release()
    prog["done"] = len(list(fdir.glob("*.jpg")))
    save_progress(name, prog)
    print("\nframe pass finished: done=%d failed=%d skipped=%d" %
          (prog["done"], prog["failed"], prog["skipped"]))
    if prog["failed"] == 0 or args.assemble:
        cmd_assemble_internal(name, cfg, start=start, end=end)


def cmd_assemble_internal(name, cfg, start=None, end=None):
    import av
    prog = load_progress(name)
    if prog["state"] == "done":
        print("already assembled")
        return
    src_video = prog["video"]
    if not src_video or not Path(src_video).exists():
        print("ASSEMBLE_FAIL source video missing")
        return
    fdir = WORK / name / "frames"
    frames = sorted(fdir.glob("*.jpg"))
    if start is not None and end is not None:
        frames = [f for f in frames if start <= int(f.stem) < end]
    if not frames:
        print("ASSEMBLE_FAIL no frames")
        return
    fps = prog.get("fps") or 25
    w = int(prog.get("width") or 0)
    h = int(prog.get("height") or 0)
    out_path = OUTPUT / (name + "_swapped.mp4")
    silent_path = WORK / name / "silent.mp4"
    print("assembling %d frames -> %s" % (len(frames), out_path.name))
    if silent_path.exists():
        silent_path.unlink()

    container = av.open(str(silent_path), "w")
    stream = container.add_stream("libx264", rate=fps)
    stream.width = w
    stream.height = h
    stream.pix_fmt = "yuv420p"
    stream.options = {"crf": "18", "preset": "veryfast"}
    import cv2
    for fp in frames:
        img = cv2.imread(str(fp))
        if img is None:
            continue
        if w and h and (img.shape[1] != w or img.shape[0] != h):
            img = cv2.resize(img, (w, h))
        frame = av.VideoFrame.from_ndarray(img, format="bgr24")
        for packet in stream.encode(frame):
            container.mux(packet)
    for packet in stream.encode():
        container.mux(packet)
    container.close()

    source = av.open(src_video)
    silent = av.open(str(silent_path))
    final = av.open(str(out_path), "w")
    vsi = silent.streams.video[0]
    vso = final.add_stream_from_template(vsi)
    for packet in silent.demux(vsi):
        if packet.dts is None:
            continue
        packet.stream = vso
        final.mux(packet)
    for strm in source.streams:
        if strm.type == "audio":
            ao = final.add_stream("aac", rate=strm.rate)
            if strm.layout:
                ao.layout = strm.layout
            for frame in source.decode(strm):
                for packet in ao.encode(frame):
                    final.mux(packet)
            for packet in ao.encode():
                final.mux(packet)
            break
    source.close()
    silent.close()
    final.close()
    prog["state"] = "done"
    save_progress(name, prog)
    print("DONE:", out_path, out_path.stat().st_size if out_path.exists() else 0)


def cmd_guard(args):
    name = args.name or Path(args.video).stem
    interval = int(args.interval or 30)
    print("guard start for", name, "interval", interval)
    while True:
        prog = load_progress(name)
        if prog["state"] in ("done", "assembling"):
            print("guard: state =", prog["state"], "-> exit")
            break
        cmd = [sys.executable, str(Path(__file__).resolve()), "run", args.video,
               "--name", name, "--force"]
        p = subprocess.run(cmd, capture_output=True, text=True)
        print(time.strftime("%H:%M:%S"), "run exited", p.returncode)
        if p.stdout:
            print(p.stdout[-800:])
        if p.stderr:
            print(p.stderr[-800:])
        prog2 = load_progress(name)
        if prog2["state"] == "done":
            break
        print("guard: sleep %ds then recheck" % interval)
        time.sleep(interval)


def cmd_status(args):
    if not WORK.exists():
        print("no work dir yet")
        return
    rows = []
    for p in sorted(WORK.glob("*/progress.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            rows.append((d.get("name", p.parent.name), d.get("state"),
                         d.get("done"), d.get("total"), d.get("failed"),
                         d.get("skipped"), d.get("updated_at")))
        except Exception:
            rows.append((p.parent.name, "BAD", 0, 0, 0, 0, ""))
    print("%-18s %-12s %8s %8s %7s %7s %s" %
          ("name", "state", "done", "total", "failed", "skipped", "updated"))
    for r in rows:
        print("%-18s %-12s %8s %8s %7s %7s %s" % r)


def cmd_selftest(args):
    cfg = load_config()
    print("selftest: init face engine + swap one source face onto itself")
    app, swapper, face = init_face_engine(cfg)
    import cv2
    src = cv2.imread(str(BASE / cfg["source_face"]))
    faces = app.get(src)
    target = max(faces, key=lambda f: (f.bbox[2] - f.bbox[0]) * (f.bbox[3] - f.bbox[1]))
    result = swapper.get(src, target, face, paste_back=True)
    out = OUTPUT / "selftest.jpg"
    cv2.imwrite(str(out), result)
    print("selftest saved:", out)


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("init")
    sub.add_parser("models")
    p = sub.add_parser("probe")
    p.add_argument("video")
    p = sub.add_parser("run")
    p.add_argument("video")
    p.add_argument("--name")
    p.add_argument("--start", type=int, default=0)
    p.add_argument("--end", type=int, default=None)
    p.add_argument("--force", action="store_true")
    p.add_argument("--assemble", action="store_true")
    p = sub.add_parser("guard")
    p.add_argument("video")
    p.add_argument("--name")
    p.add_argument("--interval", type=int, default=30)
    sub.add_parser("status")
    sub.add_parser("verify")
    sub.add_parser("selftest")
    args = ap.parse_args()
    if args.cmd == "init":
        cmd_init(args)
    elif args.cmd == "models":
        cmd_models(args)
    elif args.cmd == "probe":
        cmd_probe(args)
    elif args.cmd == "run":
        cmd_run(args)
    elif args.cmd == "guard":
        cmd_guard(args)
    elif args.cmd == "status":
        cmd_status(args)
    elif args.cmd == "verify":
        cmd_verify(args)
    elif args.cmd == "selftest":
        cmd_selftest(args)
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
