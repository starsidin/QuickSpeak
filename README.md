# 说记 QuickSpeak v2.3.0

[English](README_EN.md)

基于 **PySide6 + FastAPI** 的轻量级桌面语音输入与音视频时间轴转写工具，支持 **豆包语音模型 2.0**、**任意 OpenAI 兼容语音 API**（硅基流动 / Groq / OpenAI / 自定义）以及 **本地千问 `Qwen3-ASR-0.6B` (BF16)**。

## ✨ 核心特性

### 1. 板块一：快捷语音输入（默认模式）
- **鼠标侧键一键唤起**：默认绑定鼠标侧键 1（后退键，支持切换或录制侧键 2 / 鼠标中键 / 可编程 F13~F24 键），并自动拦截侧键原功能，防止浏览器或编辑器误触后退/前进。
- **无焦点抢占悬浮胶囊**：按下侧键在屏幕底部居中弹出暗色磨砂悬浮识别窗（实时波形 + 计时），绝不抢走目标输入框焦点；再按一下结束识别，文字直接输入到当前光标所在输入框（并自动恢复原有剪贴板）。
- **个人词库 / 知识库**：支持添加常用专业名词、批量导入 `.txt/.md/.csv`（注入 `Qwen3-ASR` 上下文、豆包热词与 OpenAI `prompt`）以及易错词自动替换规则。

### 2. 板块二：语音工作台（按需切换）
- **音视频直导 + 按句时间戳**：支持直接导入 `.mp4/.mkv/.mov/.webm/.wav/.mp3/.m4a/.flac` 等音视频文件，开启「按句时间戳」后自动按逗号/句号等标点精准切分每一句起止时间，一键导出 **CSV（UTF-8 BOM，Excel 直开无乱码）/ SRT / JSON**。
- **创作模式**：保留富文本编辑（加粗 / 斜体 / 下划线 / 字号）、文本导入及 TXT / Word (`.docx`) 导出。

### 3. 个人语音语料库与 LoRA 训练集导出
- 支持自动记录每次麦克风录音与识别结果（默认保存在 `app/data/corpus/`，可自定义目录），支持在语料库弹窗中浏览、试听、修订文本并导出标准 **LoRA 微调训练集**。

### 4. 多引擎自由切换（云端零部署 + 本地低显存）
- **豆包语音模型 2.0（云端 API）**：对接火山引擎 `volc.seedasr.auc`，支持词库热词注入与按句时间戳。
- **任意 OpenAI 兼容语音 API**：支持标准 `/v1/audio/transcriptions` 接口，内置 **硅基流动 SiliconFlow (`FunAudioLLM/SenseVoiceSmall`)**、**Groq (`whisper-large-v3-turbo`)**、**OpenAI (`whisper-1` / `gpt-4o-mini-transcribe`)**、**自建 Faster-Whisper / Speaches** 等预设，也支持自定义 Base URL 与模型名。
- **本地千问 `Qwen3-ASR-0.6B`（原生 BF16）**：RTX 显卡常驻显存约 **~2.0 GB**，按需加载 `Qwen3-ForcedAligner-0.6B` 对齐模型并在对齐完成后立即释放显存；前端无黑框静默托管，切换云端引擎或退出软件时自动停止后端释放全部显存。

---

## 🚀 快速使用

### 方式一：下载 GitHub Releases 轻量化整合包（推荐，不含模型，体积 ~71 MB）
前往 [GitHub Releases](https://github.com/starsidin/QuickSpeak/releases) 按需下载对应压缩包，解压后双击 `QuickSpeak.exe` 即可运行：
- **`QuickSpeak-v2.3.0-Cloud-Windows-x64.zip`**（纯前端云端版）：无本地后端与模型依赖，适合直接使用 **豆包语音 2.0**、**硅基流动 / Groq / OpenAI 兼容 API** 或远程自建服务。
- **`QuickSpeak-v2.3.0-Lite-WithBackend-Windows-x64.zip`**（轻量带后端脚本版）：包含 `backend/` 服务端脚本，不含大型 PyTorch 与模型权重；既可直接用云端引擎，也可按 `使用说明.txt` 运行 `backend/download_model.py` 自动从 ModelScope 下载本地模型。

### 方式二：源码运行
```powershell
# 1. 创建虚拟环境并安装基础依赖
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# （若需本机运行本地 Qwen3-ASR-0.6B，请安装 CUDA 版 PyTorch 并下载模型）
.\.venv\Scripts\python.exe -m pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu128
.\.venv\Scripts\python.exe backend\download_model.py

# 2. 无黑框一键启动（前端自动静默托管）
wscript 启动说记.vbs
```

### 方式三：自行构建发行包
```powershell
# 默认构建两个轻量化发行包（Cloud + Lite-WithBackend）输出到 release/
.\.venv\Scripts\python.exe build_release.py --target release

# 如需同时构建包含便携 Python CUDA 运行时与 0.6B 模型的完整版
.\.venv\Scripts\python.exe build_release.py --target all
```

---

## 🔒 隐私与安全说明
- 个人配置（含 API Key）、个人词库（`vocabulary.json`）、录音语料（`corpus/`）和日志默认仅保存在本地 `app/data/`（打包版为 `data/`）目录下，且已被 `.gitignore` 严格忽略，不会同步到代码仓库。

## 📚 致谢
- [QwenLM/Qwen3-ASR](https://github.com/QwenLM/Qwen3-ASR)（`Qwen3-ASR-0.6B` & `Qwen3-ForcedAligner-0.6B`）
