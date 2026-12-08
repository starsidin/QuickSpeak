# QuickSpeak v2.3.0

[中文版](README.md)

A lightweight desktop speech-to-text & media timestamp transcription tool built with **PySide6 + FastAPI**, supporting **Doubao SeedASR 2.0**, **any OpenAI-compatible ASR API** (SiliconFlow, Groq, OpenAI, self-hosted Faster-Whisper/Speaches, etc.), and **local `Qwen3-ASR-0.6B` (BF16)**.

## ✨ Key Features

### 1. Quick Voice Input (Default Mode)
- **Global Mouse Side-Button / Hotkey Trigger**: Bound to Mouse X1 (Back) by default (configurable to X2, Middle button, or programmable F13–F24 keys) with native event suppression so browsers/editors won't accidentally navigate back/forward.
- **Non-Focus-Stealing Floating HUD**: Pressing the trigger opens a compact bottom-center floating capsule (live waveform + timer) without stealing focus from your target input box. Press again (or release in hold mode) to automatically paste text at the cursor and restore your previous clipboard.
- **Personal Glossary / Hotwords**: Manage custom domain terms (injected into `Qwen3-ASR` context, Doubao hotwords, and OpenAI `prompt`), batch import `.txt/.md/.csv`, and define automatic typo replacement rules.

### 2. Speech Workbench
- **Direct Audio/Video Import & Sentence Timestamps**: Import `.mp4/.mkv/.mov/.webm/.wav/.mp3/.m4a/.flac` files and enable sentence timestamps to split clauses by punctuation and export **CSV (UTF-8 BOM) / SRT / JSON**.
- **Creative Mode**: Rich-text editing (Bold / Italic / Underline / Font Size), text import, and TXT / Word (`.docx`) export.

### 3. Personal Speech Corpus & LoRA Export
- Automatically saves microphone recordings and transcriptions locally (`app/data/corpus/` by default, configurable) for reviewing, editing, and exporting **LoRA fine-tuning datasets**.

### 4. Multi-Engine Switching
- **Doubao Speech 2.0 (Cloud)**: Connects to Volcengine `volc.seedasr.auc` with hotword injection and sentence timestamps.
- **Any OpenAI-Compatible Audio API (`/v1/audio/transcriptions`)**: Includes one-click presets for **SiliconFlow (`FunAudioLLM/SenseVoiceSmall`)**, **Groq (`whisper-large-v3-turbo`)**, **OpenAI (`whisper-1` / `gpt-4o-mini-transcribe`)**, and **local/self-hosted Faster-Whisper / Speaches**, plus arbitrary custom Base URLs & model names.
- **Local `Qwen3-ASR-0.6B` (BF16)**: Uses ~2.0 GB resident VRAM on CUDA GPUs, loads `Qwen3-ForcedAligner-0.6B` only on demand and unloads immediately afterwards, and runs silently under frontend Job Object lifecycle management.

---

## 🚀 Quick Start

### Option 1: Lightweight GitHub Releases (~71 MB, No Bundled Models)
Download from [GitHub Releases](https://github.com/starsidin/QuickSpeak/releases), extract, and run `QuickSpeak.exe`:
- **`QuickSpeak-v2.3.0-Cloud-Windows-x64.zip`**: Frontend-only cloud edition (no backend scripts, no models). Ready for Doubao 2.0, any OpenAI-compatible API, or a remote QuickSpeak server.
- **`QuickSpeak-v2.3.0-Lite-WithBackend-Windows-x64.zip`**: Includes `backend/` scripts without bundled PyTorch or model weights. Works immediately in cloud mode, or run `backend/download_model.py` / `backend/start_backend.bat` to download `Qwen3-ASR-0.6B` & `Qwen3-ForcedAligner-0.6B` on demand.

### Option 2: Run from Source
```powershell
# 1. Create virtual environment and install dependencies
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# (Optional: for local Qwen3-ASR-0.6B inference, install CUDA PyTorch and download models)
.\.venv\Scripts\python.exe -m pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu128
.\.venv\Scripts\python.exe backend\download_model.py

# 2. Launch silently on Windows
wscript 启动说记.vbs
```

### Option 3: Build Release Packages
```powershell
# Build both lightweight packages (Cloud + Lite-WithBackend) into release/
.\.venv\Scripts\python.exe build_release.py --target release

# Or include the self-contained Portable-Full package with CUDA runtime & 0.6B models
.\.venv\Scripts\python.exe build_release.py --target all
```

---

## 🔒 Privacy
- Personal settings (API keys), glossary (`vocabulary.json`), speech corpus (`corpus/`), and logs are stored locally under `app/data/` (or `data/` in packaged builds) and excluded via `.gitignore`.

## 📚 Acknowledgements
- [QwenLM/Qwen3-ASR](https://github.com/QwenLM/Qwen3-ASR) (`Qwen3-ASR-0.6B` & `Qwen3-ForcedAligner-0.6B`)
