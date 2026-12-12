# facepipe — 低配 CPU 视频换脸流水线

在一台 **Celeron N5100 / 12GB / 无 GPU** 的机器上，把一段视频里的人脸替换成指定源脸，**其余画面、字幕、音轨全部不动**。

设计血统：直接继承 `v2t-long-video-to-text` 的四条踩坑原则——分块落盘、显式断点、每帧导出、guard 守护。目标是让最便宜的机器也能做视频换脸，并开源给更多人用。

## 核心能力

- 逐帧检测人脸 → inswapper 换脸 → 边缘融合，保留身体/背景/字幕/音轨
- 逐帧落盘 + 断点续跑：进程中断后从断点继续，不重头
- 单帧异常跳过并记录，一张糊帧不吃掉整片
- guard 守护进程：进程死了自动拉起，保守判断避免双进程抢核
- 全程本地 CPU，零云端 API，零 token 成本

## 目录结构

```
facepipe/
  facepipe.py              统一入口
  config.json              配置（源脸路径、模型目录、检测尺寸等）
  input/faces/             源脸照片（你自己的正脸/侧面）
  input/*.mp4              待处理的原视频
  models/                  本地模型缓存（inswapper_128.onnx + buffalo_l）
  work/<name>/frames/      逐帧落盘（可断点续跑）
  work/<name>/progress.json  进度账本
  output/<name>_swapped.mp4   成片
```

## 环境坑：缺 VC++ 运行库（低配纯净机常见）

症状：`import onnxruntime` 报 `DLL load failed while importing onnxruntime_pybind11_state`。
根因：系统缺 `msvcp140.dll` / `vcruntime140.dll` / `vcruntime140_1.dll`（64 位）。
无管理员权限也能修——**只解包不安装**：

```bash
# 1. 下载微软官方 VC++ x64 运行库（约 25MB）
#    https://aka.ms/vs/17/release/vc_redist.x64.exe
# 2. 解包（WiX burn 安装包支持 /extract）
VC_redist.x64.exe /extract="D:\facepipe\tools\vcredist_extracted" /quiet
# 3. 从解包目录里找到 64 位 CRT DLL，复制到 venv：
#    - venv/Scripts/         （python.exe 旁，DLL 搜索优先）
#    - venv/Lib/site-packages/onnxruntime/capi/  （.pyd 同目录，最优先）
# 4. 验证位数：msvcp140.dll 的 machine 必须是 0x8664（x64）
python -c "import struct;print(hex(struct.unpack('<H',open('msvcp140.dll','rb').read(4)[2:4])[0]))"
python -c "import onnxruntime;print(onnxruntime.__version__)"
```

## 快速开始

```bash
# 0. 环境（存储/隐私敏感型任务一律本地）
python -m venv venv
venv/Scripts/python.exe -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple onnxruntime opencv-python-headless numpy av insightface

# 1. 初始化 + 下载模型（约 800MB，走 hf-mirror / GitHub）
python facepipe.py init
python facepipe.py models

# 2. 放素材：源脸放 input/faces/，原视频放 input/
#    改 config.json 的 source_face 指向最好的那张正脸

# 3. 探测视频参数
python facepipe.py probe input/your_video.mp4

# 4. 换脸（逐帧落盘，可随时中断）
python facepipe.py run input/your_video.mp4 --name demo

# 5. 守护模式：进程死了自动断点续跑
python facepipe.py guard input/your_video.mp4 --name demo

# 6. 看板 / 自检
python facepipe.py status
python facepipe.py selftest
```

## 设计原则（踩坑换来的）

1. **逐帧落盘 + 显式断点**：每帧处理完立即写盘，progress.json 是唯一账本。
2. **单帧异常跳过**：检测不到脸或融合失败，记录到 errors 后跳过，不中断整片。
3. **guard 守护**：扫进度 + 查进程，死了自动续跑；查不准时保守认为在跑，避免双进程抢核。
4. **专业工具优先**：下载走镜像源 + 多源降级，不手工拼 Range。

## 音轨处理（重要：av 19 的坑）

低配机上把音轨 mux 进 OpenCV 生成的 mp4 会连续踩坑：
- `av.add_stream(rate=float)` → `AttributeError: float has no numerator`（音频 rate 必须 int）
- `av.add_stream("aac", rate=Fraction)` → `TypeError: audio stream rate must be int | None`
- 直接 mux → `ValueError: Cannot rebase to zero time`
- av 读取 OpenCV 生成的 mp4 → `InvalidDataError`

**稳妥方案（分离关注点）**：
1. 视频：OpenCV VideoWriter(mp4v) 出无声成片，可靠
2. 音轨：av **容器级** decode（`for frame in container.decode(audio_stream)`），帧是 fltp/float32 `(1,1024)`，转 int16 写 wav：`(np.clip(arr,-1,1)*32767).astype('<i2')`
3. 合并：交给剪映/播放器/真正的 ffmpeg，**不要在 av 里硬凑**

**千万别用 av 去 open 已交付的 mp4**——会损坏它（moov atom 丢失），必须重新生成并锁定。

## 进程保活（工具会话场景）

工具会话结束会回收后台进程，裸跑/guard/bat 循环都无法跨会话存活。解法：在同一回合内用长等待（block=true）持续盯，进程才不会被回收。偶发 Segmentation fault（onnxruntime CPU）时，已落盘帧不丢，从缺失帧续跑即可。

多进程抢写 progress.json 会报 `PermissionError: ...progress.json.tmp`——确保同一时刻只有一个 run 进程，必要时删 .tmp 重置账本。

## 已知限制（去滤镜）

- 源脸质量决定上限：正脸、光线均匀、无遮挡最好；侧脸只作角度补充。
- 目标视频人脸越小、越糊、遮挡越多，边缘接缝越明显。
- 只换脸，不改嘴型驱动——嘴型沿用原视频，与声音天然同步。
- CPU 逐帧推理有速度天花板，样片实测后给出准确 fps，不空口承诺。
- 低配机显存/内存有限，检测尺寸与融合参数需在自然度与速度间权衡。

## 合规声明

- 本工具仅提供技术方法，不含任何第三方视频、图像、音频内容。
- **只处理你本人肖像或已获本人明确授权的肖像**；未经授权替换他人人脸可能侵犯肖像权、名誉权。
- 成片若公开发布，须显著标注为 AI 合成内容，并遵守平台规则与当地法律。
- 开源仓库只放代码 + 测试图演示，**不放任何真实人脸照片、原视频或成片**。

## 许可

MIT License — 可自由使用、修改、再分发，需保留版权声明。
