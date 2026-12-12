---
name: facepipe
description: 在低配无 GPU 的 Windows 机器上做视频换脸——把视频里的人脸替换成指定源脸，保留身体/背景/字幕/音轨。支持逐帧落盘、断点续跑、guard 守护、单帧异常跳过。当用户要求视频换脸、deepfake、face swap，或需要在低配 CPU 机器上做逐帧视频处理时使用本 skill。
agent_created: true
---

# facepipe — 低配 CPU 视频换脸流水线

在一台 Celeron N5100 / 12GB / 无 GPU / 无管理员权限的机器上，把视频里的人脸替换成指定源脸，其余画面与音轨不动。核心设计继承 `v2t-long-video-to-text`：分块落盘、显式断点、单帧跳过、guard 守护。

## 何时使用

- 用户要求把视频中某人换成另一张脸（本人或已授权肖像）
- 用户机器无 NVIDIA GPU、无管理员权限，只能用 CPU
- 需要可复算、可审计、能断点续跑的视频逐帧处理

## 铁律（先读）

1. **不编数**：速度/时间必须实测采样，不空口承诺。
2. **防假成功**：模型必须过 ONNX 实际加载校验；退出码 0 不等于真成功，必须查落盘产物。
3. **先验证再实现**：先跑样片自检，再决定是否跑全片。
4. **合规**：只处理本人肖像或已获明确授权者；成片标注 AI 合成；开源不放真人素材。
5. **素材天花板诚实告知**：目标人脸像素 <100px 时，物理上无法"真假难分"，需主动说明而非承诺。

## 快速流程

### 0. 环境（低配纯净机必踩的坑）

建 venv，用清华源装依赖：

```bash
python -m venv venv
venv/Scripts/python.exe -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple onnxruntime opencv-python-headless numpy av insightface
```

**缺 VC++ 运行库会导致 onnxruntime 报 `DLL load failed`**。无管理员权限解法（详见 `references/troubleshooting.md`）：下载微软 VC_redist.x64.exe → 用 `expand.exe` 解两层 CAB → 从 a12 取 `*_amd64` 的 8 个 DLL → 复制到 `venv/Scripts` 和 `onnxruntime/capi`。位数校验：PE 头 machine 字段在 `0x3c` 指向的 PE 头 +4，x64=0x8664。

### 1. 模型（最小必要集，别下全套 289MB）

insightface FaceAnalysis 用 `allowed_modules=["detection","landmark_2d106","recognition"]` 只需 3 个模型：
- `inswapper_128.onnx`（528MB，hf-mirror countfloyd/deepfake）
- `buffalo_l/`：det_10g(16MB) + 2d106det(4.8MB) + w600k_r50(166MB)，hf-mirror DavidHoa/buffalo_l

**inswapper 必须有 recognition 模型**（normed_embedding），只留检测会报 `NoneType.reshape`。

下载用 `facepipe.py models`，带三道闸门：HEAD 大小校验 / Range 断点续传 / ONNX 实载校验。

### 2. 素材

- 源脸：正脸、光线均匀、无遮挡，放 `input/faces/`
- 目标视频：放 `input/`，用 `probe` 看帧数/fps/尺寸

### 3. 执行

```bash
python facepipe.py verify          # 校验模型可加载
python facepipe.py selftest        # 端到端自检（源脸自换）
python facepipe.py run input/v.mp4 --name demo --start 80 --end 184   # 样片段
python make_sample.py 80 184       # 快速出无声样片供验收
python facepipe.py guard input/v.mp4 --name demo                      # 守护续跑
python facepipe.py status
```

`run` 的关键行为：
- 逐帧落盘到 `work/<name>/frames/`，进度账本 `progress.json` 的 `done` 以落盘帧数为准
- 中断后 state 停在 running，重跑同一命令即断点续跑（不会重复计数）
- 单帧检测失败跳过并记录到 errors，不中断整片

### 4. 性能基准（N5100 实测）

- det_size 640 → 320：检测 49s→19s（2.6x），主脸面积反增，误检减少。**默认用 320**。
- 单帧总成本约 45s（320 检测），104 帧约 1.2 小时。全片前先跑样片验收。

### 5. 合成与音轨

样片验收阶段用 `make_sample.py` 出无声 mp4 即可（OpenCV mp4v，可靠）。全片音轨对齐是已知难点：av 手写 pts 会导致 `Cannot rebase to zero time`，需在样片阶段之后用更稳妥的方式处理。

## 资源

- `scripts/facepipe.py` — 主程序（init/models/verify/probe/run/guard/status/selftest）
- `scripts/make_sample.py` — 快速合成无声样片
- `references/execution_plan.md` — 完整素材打分表、优化清单、SOP
- `references/troubleshooting.md` — 环境坑详解（VC++ DLL、模型假成功、断点 bug 等）

## 已知限制

- 目标人脸像素小（<100px）时五官糊，物理上限，非算法问题
- 只换脸不改嘴型驱动，嘴型沿用原视频，与声音天然同步
- 眼镜等附件通常保留在目标脸上（源脸拍照不必戴眼镜）
- 舞台暖光/强明暗下有色差，可考虑源脸色调预匹配
