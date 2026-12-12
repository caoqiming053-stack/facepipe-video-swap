# facepipe — 低配 CPU 视频换脸流水线

[English](#english) | 中文

在一台 **Celeron N5100 / 12GB 内存 / 无 NVIDIA GPU / 无管理员权限** 的机器上，把视频里某个人的人脸替换成指定源脸，**身体、背景、字幕、音轨全部保留**。

全程本地 CPU，零云端 API，零 token 成本。设计血统继承自 [v2t-long-video-to-text](https://github.com/caoqiming053-stack/v2t-long-video-to-text) 的四条踩坑原则：**分块落盘、显式断点、每帧导出、guard 守护**。

> 这是给"最便宜的机器也能做视频换脸"准备的。实测跑通：11 秒 / 266 帧竖屏视频，单帧约 32 秒，全片约 2.4 小时。

---

## 核心能力

- 逐帧人脸检测 → inswapper 换脸 → 边缘融合，保留身体/背景/字幕
- **逐帧落盘 + 断点续跑**：进程中断后从断点继续，不重头
- **单帧异常跳过**：一张糊帧不吃掉整片
- **音画合并**：用 imageio-ffmpeg 自带 ffmpeg，一条命令出带声音成片
- 模型最小化：只下 3 个必要模型（约 187MB），不下全套 289MB
- 全程本地 CPU，零云端 API，零费用

## 目录结构

```
facepipe-video-swap/
├── scripts/
│   ├── facepipe.py       主程序（init/models/verify/probe/run/guard/status/selftest）
│   ├── make_sample.py    快速合成无声样片
│   └── merge_av.py       音画合并（ffmpeg）
├── references/
│   ├── execution_plan.md 素材打分表、优化清单、SOP
│   └── troubleshooting.md 环境坑详解
├── requirements.txt      实测通过的依赖版本
├── LICENSE               MIT
└── .gitignore            排除所有真实素材与模型
```

## 快速开始

### 0. 环境

```bash
python -m venv venv
venv/Scripts/python.exe -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt
```

> **低配纯净机常见坑**：缺 VC++ 运行库会导致 `import onnxruntime` 报 `DLL load failed`。
> 无管理员权限的解法详见 `references/troubleshooting.md`（解包微软官方 VC_redist 取 64 位 DLL 放进 venv）。

### 1. 初始化 + 下载模型（约 187MB）

```bash
python scripts/facepipe.py init
python scripts/facepipe.py models
```

模型来源（国内可直连）：
- `inswapper_128.onnx`（528MB）：hf-mirror `countfloyd/deepfake`
- `buffalo_l/`（det_10g 16MB + 2d106det 4.8MB + w600k_r50 166MB）：hf-mirror `DavidHoa/buffalo_l`

下载自带三道闸门：HEAD 大小校验 / Range 断点续传 / ONNX 实载校验，杜绝"假成功"。

### 2. 准备素材

- 源脸：正脸、光线均匀、无遮挡，放 `input/faces/`
- 目标视频：放 `input/`
- 修改 `config.json` 的 `source_face` 指向最佳正脸

### 3. 执行

```bash
python scripts/facepipe.py verify         # 校验模型可加载
python scripts/facepipe.py selftest       # 端到端自检（源脸自换）
python scripts/facepipe.py probe input/video.mp4
python scripts/facepipe.py run input/video.mp4 --name demo --start 80 --end 184
python scripts/make_sample.py 80 184      # 出无声样片供验收
```

### 4. 音画合并（带声音成片）

```bash
python scripts/merge_av.py output/demo_swapped.mp4 output/audio.wav output/final.mp4 18
```

等价于：

```bash
ffmpeg -i video.mp4 -i audio.wav -c:v libx264 -crf 18 -c:a aac -b:a 128k -shortest -movflags +faststart out.mp4
```

## 性能基准（Celeron N5100 实测，可复算）

| 指标 | 实测 |
|---|---|
| 检测（det_size 320） | 10.2 秒/帧 |
| 换脸（inswapper） | 22.3 秒/帧 |
| 单帧合计 | 32.5 秒/帧 |
| 全片 266 帧 | 约 144 分钟 |

检测尺寸从 640 降到 320，检测耗时 49s→19s（2.6 倍），且主脸面积反增、误检减少。

## 十二个坑（全部已修，详见 references/troubleshooting.md）

VC++ DLL 缺失、DLL 位数误判、模型假成功、inswapper 缺 recognition 模型、续跑误判退出、账本重复累加、进程被会话回收、PermissionError 抢写、Segmentation fault 偶发、音轨 mux 失败、成片被读坏、ffmpeg 下载太慢——每一个都有"根因→修复"记录。

## 已知限制（去滤镜）

- **目标人脸像素小（<100px）时五官会糊，这是物理上限，不是算法缺陷**。要"真假难分"需要目标脸 ≥200px 的高清正脸视频。
- 只换脸不改嘴型驱动，嘴型沿用原视频，与声音天然同步。
- 眼镜等附件通常保留在目标脸上（源脸拍照不必戴眼镜）。
- 舞台暖光/强明暗下有色差，可考虑源脸色调预匹配。

## 合规声明（必读）

- 本工具仅提供技术方法，不含任何第三方视频、图像、音频内容。
- **只处理你本人肖像，或已获本人明确授权的肖像**。未经授权替换他人人脸，可能侵犯肖像权、名誉权。
- 成片若公开发布，须显著标注为 AI 合成内容，并遵守平台规则与当地法律。
- 本仓库**不含任何真实人脸照片、原视频或成片**，示例一律使用合成测试图。

## 许可

MIT License —— 可自由使用、修改、再分发，需保留版权声明。

---

<a name="english"></a>
## English

**facepipe — CPU-only video face swap for low-end machines.**

Replace a face in a video with a reference face on a machine with **no NVIDIA GPU, no admin rights, 12GB RAM** (tested on Celeron N5100). Body, background, subtitles and audio are preserved. Everything runs locally on CPU — no cloud API, no token cost.

Design inherits four hard-won principles from [v2t-long-video-to-text](https://github.com/caoqiming053-stack/v2t-long-video-to-text): per-frame persistence, explicit checkpoints, per-frame failure isolation, and a guard process.

### Quick start

```bash
python -m venv venv
venv/Scripts/python.exe -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt
python scripts/facepipe.py init
python scripts/facepipe.py models      # ~187MB, 3 minimal models
python scripts/facepipe.py verify
python scripts/facepipe.py selftest
python scripts/facepipe.py run input/video.mp4 --name demo
python scripts/merge_av.py output/demo_swapped.mp4 output/audio.wav output/final.mp4 18
```

### Measured performance (Celeron N5100, no GPU)

| Stage | Time |
|---|---|
| Face detection (det_size 320) | 10.2 s/frame |
| Face swap (inswapper) | 22.3 s/frame |
| Total | ~32.5 s/frame |
| 266-frame clip | ~144 min |

### Known limitation

If the target face is smaller than ~100px, the swapped face will look blurry — this is a physical resolution limit, not an algorithm flaw. Realistic results require source video with a face of at least 200px.

### License & ethics

MIT License. **Only swap your own face, or a face you have explicit permission to use.** Mark AI-generated output when publishing. This repository contains no real faces, videos, or outputs.

---

**Author**: [caoqiming053-stack](https://github.com/caoqiming053-stack)
**Built with**: insightface · onnxruntime · OpenCV · ffmpeg
