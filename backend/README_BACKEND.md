# QuickSpeak Backend v2.3.0 (Qwen3-ASR-0.6B BF16)

这是“说记 QuickSpeak”的本地 **Qwen3-ASR-0.6B** 语音识别后端服务，采用 OpenAI 兼容 `/v1/chat/completions` 协议。

## 核心特性 (v2.3.0)

- **原生 BF16 低显存常驻**：在 CUDA 显卡上默认以原生 `bfloat16` 加载 `Qwen3-ASR-0.6B`（不支持 BF16 时自动回退至 `float16`），常驻显存仅约 **~2.0 GB**。
- **按需加载时间戳对齐模型**：仅在请求开启 `return_timestamps=true` 时临时加载 `Qwen3-ForcedAligner-0.6B` 进行逐句对齐，对齐完成后立即卸载并清理 CUDA 缓存。
- **非阻塞启动 + 自动预热**：服务启动后立即响应 `/v1/health` 健康检查，后台线程异步加载模型并执行一次 0.5 秒静音预热。
- **自动按需下载模型**：运行 `download_model.py`（或 `start_backend.bat`）即可通过 ModelScope 无代理直连下载模型至 `backend/models/`。

## 环境变量（可选）

- `QUICKSPEAK_HOST` / `QUICKSPEAK_PORT`：监听地址与端口，默认 `127.0.0.1:8000`。
- `QUICKSPEAK_PRECISION`：精度模式，默认 `bf16`（可选 `bf16` / `fp16`）。
- `QUICKSPEAK_IDLE_UNLOAD_SECONDS`：空闲自动卸载显存秒数，默认 `0`（常驻保持秒级响应）；设为正整数（如 `300`）则在空闲指定秒数后自动释放显存。

## Windows 快速启动

1. 安装 Python 3.10 ~ 3.12 x64，并在安装时勾选 `Add Python to PATH`。
2. 安装 CUDA 版 PyTorch 与 `requirements-backend.txt` 中的后端依赖。
3. 运行 `python download_model.py` 下载 `Qwen3-ASR-0.6B` 与 `Qwen3-ForcedAligner-0.6B`（也可使用 `--source huggingface`）。
4. 运行 `start_backend.bat`（或在根目录运行 `run_backend.bat`），服务默认监听 `http://127.0.0.1:8000`。

## API 接口

- `GET /v1/health`：返回模型加载状态、设备、精度与显存占用。
- `GET /v1/models`：返回模型列表及当前状态信息。
- `POST /v1/chat/completions`（兼容 `/chat/completions`）：语音转文字与可选逐句时间戳接口。
- `POST /v1/unload` / `POST /v1/reload`：手动释放或重新加载模型。
