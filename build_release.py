"""
QuickSpeak Release Builder
Generates clean, ready-to-distribute Windows x64 packages under release/:
  1. QuickSpeak-v{VERSION}-Cloud (+ .zip):
     Frontend-only lightweight cloud edition (Doubao 2.0 + any OpenAI-compatible API + remote Qwen;
     no backend, no runtime, no models).
  2. QuickSpeak-v{VERSION}-Lite-WithBackend (+ .zip):
     Lightweight package with backend scripts (QuickSpeak.exe + backend/ scripts; no models/runtime,
     downloads Qwen3-ASR-0.6B & ForcedAligner on demand via download_model.py / start_backend.bat).
  3. QuickSpeak-v{VERSION}-Portable-Full (+ .zip):
     Self-contained portable package (QuickSpeak.exe + relocatable Python 3.12 CUDA runtime
     + Qwen3-ASR-0.6B BF16 + Qwen3-ForcedAligner-0.6B). Unzip & double-click QuickSpeak.exe!
     (Strictly excludes backend/models/Qwen3-ASR-1.7B.)
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent
VERSION = "2.3.0"
RELEASE_DIR = ROOT / "release"
BUILD_TMP = ROOT / "_build_tmp"
CLOUD_NAME = f"QuickSpeak-v{VERSION}-Cloud"
LITE_NAME = f"QuickSpeak-v{VERSION}-Lite-WithBackend"
FULL_NAME = f"QuickSpeak-v{VERSION}-Portable-Full"

PYINSTALLER_EXCLUDES = [
    "torch", "torchaudio", "torchvision", "transformers", "accelerate",
    "qwen_asr", "qwen_omni_utils", "modelscope", "huggingface_hub", "datasets",
    "fastapi", "uvicorn", "starlette", "pydantic", "av", "librosa", "numba",
    "llvmlite", "scipy", "sklearn", "pandas", "pyarrow", "nagisa", "soynlp",
    "sox", "soxr", "DyNet38", "pypinyin", "PIL", "matplotlib", "IPython",
    "pytest", "setuptools", "pip", "wheel", "tkinter",
    "PySide6.QtWebEngine", "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebChannel", "PySide6.QtPdf", "PySide6.QtPdfWidgets",
    "PySide6.Qt3DAnimation", "PySide6.Qt3DCore", "PySide6.Qt3DExtras",
    "PySide6.Qt3DInput", "PySide6.Qt3DLogic", "PySide6.Qt3DRender",
    "PySide6.QtCharts", "PySide6.QtDataVisualization", "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets", "PySide6.QtQml", "PySide6.QtQuick",
    "PySide6.QtQuick3D", "PySide6.QtQuickControls2", "PySide6.QtQuickWidgets",
    "PySide6.QtSql", "PySide6.QtSvg", "PySide6.QtSvgWidgets", "PySide6.QtTest",
    "PySide6.QtBluetooth", "PySide6.QtDesigner", "PySide6.QtHelp",
    "PySide6.QtLocation", "PySide6.QtNfc", "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets", "PySide6.QtPositioning", "PySide6.QtPrintSupport",
    "PySide6.QtRemoteObjects", "PySide6.QtSensors", "PySide6.QtSerialPort",
    "PySide6.QtTextToSpeech", "PySide6.QtWebSockets", "PySide6.QtXml",
]

CLEAN_DEFAULT_CONFIG = {
    "asr_provider": "local",
    "local_backend_url": "http://127.0.0.1:8000",
    "auto_start_backend": True,
    "stop_backend_on_cloud": True,
    "doubao_api_key": "",
    "openai_base_url": "https://api.openai.com/v1",
    "openai_api_key": "",
    "openai_model": "whisper-1",
    "openai_language": "",
    "quick_input_enabled": True,
    "trigger_key": "mouse_x1",
    "trigger_mode": "toggle",
    "suppress_side_button": True,
    "auto_paste": True,
    "restore_clipboard": True,
    "save_folder": "",
    "microphone_device": "",
    "corpus_auto_save": True,
    "corpus_dir": "",
}

CLOUD_DEFAULT_CONFIG = {
    **CLEAN_DEFAULT_CONFIG,
    "asr_provider": "doubao",
    "auto_start_backend": False,
    "doubao_api_key": "",
    "openai_api_key": "",
}

README_CLOUD = f"""说记 QuickSpeak v{VERSION} - 轻量云端版（纯前端，无本地模型）

【快速上手】
1. 解压整个文件夹到任意位置后，直接双击 QuickSpeak.exe 即可运行（无需安装 Python、无需独立显卡、无需下载本地模型）。
2. 首次使用点击右上角状态栏或「设置 -> 识别引擎」，任选一种云端引擎即可开始识别：
   - 豆包语音 2.0：填入火山引擎 / 豆包语音 API Key 保存即可。
   - OpenAI 兼容语音 API：内置硅基流动（SiliconFlow / SenseVoiceSmall）、Groq（whisper-large-v3-turbo）、OpenAI 官方（whisper-1 / gpt-4o-mini-transcribe）以及自定义 Base URL（如 One-API、Faster-Whisper 等），填入 Base URL、API Key 与模型名即可。
   - 远程千问后端：如果已在其他服务器部署了 QuickSpeak 后端，也可填入远程地址直连。

【核心功能】
- 快捷语音输入：按一下鼠标侧键（支持自定义按键/长按模式）唤起无焦点悬浮窗说话，再按结束自动输入到当前光标处。
- 个人词库 / 热词：点击顶部「词库」可添加常用专业名词与易错词替换规则，识别时自动注入热词/上下文提示。
- 语音工作台：支持导入音视频文件（MP4/MKV/MOV/WAV/MP3/M4A 等），勾选「按句时间戳」可一键导出 CSV / SRT / JSON。
- 语音语料库：支持自动记录录音与转写结果，方便整理管理与导出训练集。

【安全提示】
- 你的个人配置与 API Key 仅保存在本目录 data/config.json 中；如需将软件分享或发送给他人，请勿携带 data/ 目录。
"""

README_FULL = f"""说记 QuickSpeak v{VERSION} - 绿色免安装整合包（含 Qwen3-ASR-0.6B BF16 与时间戳对齐模型）

【开箱即用】
1. 解压整个文件夹到任意不含中文特殊字符的路径（建议 SSD）。
2. 双击 QuickSpeak.exe 即可无黑框静默启动（前端会自动在后台拉起本地千问 0.6B 服务）。
3. 等待顶部状态栏变为绿色“千问 0.6B 就绪”后，把光标点进任意输入框，按一下鼠标侧键即可弹出悬浮窗说话，再按一下结束自动上屏。

【主要功能】
- 板块一「快捷输入」（默认）：鼠标侧键唤起无焦点抢占悬浮窗 -> 再按结束文字直达输入框；点击顶部“词库”可添加常用专业名词和易错词替换。
- 板块二「语音工作台」：支持导入视频/音频（MP4/MKV/MOV/WAV/MP3/M4A），勾选“按句时间戳”可按标点生成逐句时间轴并一键导出 CSV / SRT / JSON。
- 云端引擎：支持豆包语音 2.0 与任意 OpenAI 兼容语音 API，切至云端时自动释放本地显存。

【运行要求】
- Windows 10 / 11 x64，推荐配备 NVIDIA 显卡（显存占用约 2.0 GB，无需手动安装 Python）。
- 若后端启动遇到异常，点击顶部状态胶囊或托盘右键“查看后端日志”即可排查。
"""

README_LITE = f"""说记 QuickSpeak v{VERSION} - 轻量带后端脚本版（不含模型权重，按需自动下载）

【使用方式】
1. 云端模式（零部署）：
   直接双击 QuickSpeak.exe，在顶部切换或进入「设置 -> 识别引擎」，选择「豆包语音 2.0」或「OpenAI 兼容语音 API（硅基流动 / Groq / OpenAI / 自定义）」，填入对应 API Key 即可立即使用，无需配置任何 Python 环境。
2. 本地千问 0.6B 模式（按需自行下载模型）：
   本轻量包不包含大型 PyTorch 与模型权重，如需在本机运行本地模型：
   (1) 安装 Python 3.10~3.12 x64（安装时勾选 Add Python to PATH）；
   (2) 安装 CUDA 版 PyTorch 与 backend/requirements-backend.txt 中的后端依赖；
   (3) 运行 `python backend/download_model.py`（或直接运行 `backend/start_backend.bat`），脚本会自动从 ModelScope 无代理直连下载 Qwen3-ASR-0.6B 与时间戳对齐模型；
   (4) 启动 QuickSpeak.exe 即可自动静默托管本地后端。

【安全提示】
- 你的个人配置与 API Key 仅保存在本目录 data/config.json 中；分享给他人前请勿携带 data/ 目录。
"""


def _ignore_pycache(_dir, names):
    return [n for n in names if n == "__pycache__" or n.endswith(".pyc")]


def build_frontend_exe() -> Path:
    print("[1/5] Building QuickSpeak.exe with PyInstaller...", flush=True)
    if BUILD_TMP.exists():
        shutil.rmtree(BUILD_TMP)
    BUILD_TMP.mkdir(parents=True, exist_ok=True)

    dist_dir = BUILD_TMP / "dist"
    work_dir = BUILD_TMP / "work"
    spec_dir = BUILD_TMP / "spec"

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed",
        "--name", "QuickSpeak",
        "--icon", str(ROOT / "app" / "icon.ico"),
        "--paths", str(ROOT / "app"),
        "--add-data", f"{ROOT / 'app' / 'icon.ico'};.",
        "--add-data", f"{ROOT / 'app' / 'icon.png'};.",
        "--distpath", str(dist_dir),
        "--workpath", str(work_dir),
        "--specpath", str(spec_dir),
    ]
    for mod in PYINSTALLER_EXCLUDES:
        cmd.extend(["--exclude-module", mod])
    cmd.append(str(ROOT / "app" / "main.py"))

    subprocess.run(cmd, cwd=str(ROOT), check=True)
    out_dir = dist_dir / "QuickSpeak"
    assert (out_dir / "QuickSpeak.exe").is_file(), "QuickSpeak.exe build failed!"
    print(f"    Built frontend bundle: {out_dir}", flush=True)
    return out_dir


def copy_clean_data(target_root: Path, config_data: Optional[dict] = None):
    data_dir = target_root / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    payload = config_data if config_data is not None else CLEAN_DEFAULT_CONFIG
    with open(data_dir / "config.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=4)


def build_portable_runtime(runtime_dir: Path):
    """Assemble a 100% self-contained relocatable Python 3.12 + CUDA PyTorch + qwen-asr runtime."""
    print("[3/5] Assembling relocatable portable Python CUDA runtime (excluding frontend PySide6/PyInstaller)...", flush=True)
    base_py = Path(sys.base_prefix)
    venv_site = Path(sys.prefix) / "Lib" / "site-packages"
    assert (base_py / "python.exe").is_file(), f"Base python not found at {base_py}"
    assert venv_site.is_dir(), f"venv site-packages not found at {venv_site}"

    runtime_dir.mkdir(parents=True, exist_ok=True)

    # 1. Copy core interpreter executables & DLLs
    for fname in (
        "python.exe", "pythonw.exe", "python3.dll", "python312.dll",
        "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt",
    ):
        src = base_py / fname
        if src.is_file():
            shutil.copy2(src, runtime_dir / fname)

    # 2. Copy base DLLs/
    shutil.copytree(base_py / "DLLs", runtime_dir / "DLLs", ignore=_ignore_pycache, dirs_exist_ok=True)

    # 3. Copy base stdlib Lib/ (skip heavy unused stdlib folders & base site-packages)
    skip_stdlib = {"site-packages", "test", "idlelib", "tkinter", "turtledemo", "ensurepip", "__pycache__"}

    def _ignore_stdlib(cur_dir, names):
        rel = Path(cur_dir).resolve()
        out = [n for n in names if n == "__pycache__" or n.endswith(".pyc")]
        if rel == (base_py / "Lib").resolve():
            out.extend([n for n in names if n in skip_stdlib])
        return out

    shutil.copytree(base_py / "Lib", runtime_dir / "Lib", ignore=_ignore_stdlib, dirs_exist_ok=True)

    # 4. Copy .venv site-packages excluding frontend-only & build-only packages
    skip_prefixes = (
        "PySide6", "pyside6", "shiboken6",
        "PyInstaller", "pyinstaller", "pefile", "altgraph", "pywin32_ctypes",
        "pip", "_distutils_hack", "python_docx", "docx", "lxml",
        "pynput", "sounddevice", "_sounddevice_data",
    )

    dst_site = runtime_dir / "Lib" / "site-packages"
    dst_site.mkdir(parents=True, exist_ok=True)

    for entry in venv_site.iterdir():
        name = entry.name
        if name == "__pycache__" or name.endswith(".pyc"):
            continue
        if any(name.startswith(p) for p in skip_prefixes):
            continue
        dst = dst_site / name
        if entry.is_dir():
            shutil.copytree(entry, dst, ignore=_ignore_pycache, dirs_exist_ok=True)
        else:
            shutil.copy2(entry, dst)

    # 5. Self-test relocatable runtime with isolated mode (-I) and NO PYTHONHOME
    test_env = os.environ.copy()
    test_env.pop("PYTHONHOME", None)
    test_env.pop("PYTHONPATH", None)
    res = subprocess.run(
        [
            str(runtime_dir / "python.exe"),
            "-I",
            "-c",
            "import sys, torch, transformers, qwen_asr, fastapi, uvicorn, av, soundfile; "
            "print('PORTABLE RUNTIME OK:', sys.prefix, 'torch:', torch.__version__, 'cuda:', torch.cuda.is_available())",
        ],
        env=test_env,
        capture_output=True,
        text=True,
        check=True,
    )
    print("   ", res.stdout.strip(), flush=True)


def zip_directory(src_dir: Path, zip_path: Path, compress_level: int = 1):
    print(f"    Creating archive {zip_path.name}...", flush=True)
    t0 = time.perf_counter()
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(
        zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=compress_level, allowZip64=True
    ) as zf:
        for file_path in src_dir.rglob("*"):
            if file_path.is_file():
                arcname = f"{src_dir.name}/{file_path.relative_to(src_dir).as_posix()}"
                zf.write(file_path, arcname)
    size_gb = zip_path.stat().st_size / (1024 ** 3)
    size_mb = zip_path.stat().st_size / (1024 ** 2)
    label = f"{size_gb:.2f} GB" if size_gb >= 1.0 else f"{size_mb:.1f} MB"
    print(f"    Done: {zip_path} ({label}, {time.perf_counter() - t0:.1f}s)", flush=True)


def dir_size_mb(p: Path) -> float:
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) / (1024 ** 2)


def main():
    parser = argparse.ArgumentParser(description=f"QuickSpeak v{VERSION} Release Builder")
    parser.add_argument(
        "--target",
        choices=["cloud", "lite", "release", "full", "all"],
        default="release",
        help="Release package target to build (default: release = cloud + lite)",
    )
    args = parser.parse_args()
    target = args.target

    RELEASE_DIR.mkdir(parents=True, exist_ok=True)
    exe_bundle = build_frontend_exe()

    # ---- Package 0: Frontend-Only Cloud Edition (Doubao + OpenAI-Compatible API, No Backend, No Models) ----
    if target in ("cloud", "release", "all"):
        print(f"[Target: Cloud] Assembling {CLOUD_NAME} package...", flush=True)
        cloud_dir = RELEASE_DIR / CLOUD_NAME
        if cloud_dir.exists():
            shutil.rmtree(cloud_dir)
        shutil.copytree(exe_bundle, cloud_dir)
        copy_clean_data(cloud_dir, CLOUD_DEFAULT_CONFIG)
        (cloud_dir / "使用说明.txt").write_text(README_CLOUD, encoding="utf-8")
        print(f"    Cloud folder size: {dir_size_mb(cloud_dir):.1f} MB", flush=True)
        zip_directory(cloud_dir, RELEASE_DIR / f"{CLOUD_NAME}-Windows-x64.zip", compress_level=6)

    # ---- Package 1: Lightweight With-Backend Edition (No Models, No Runtime) ----
    if target in ("lite", "release", "all"):
        print(f"[Target: Lite-WithBackend] Assembling {LITE_NAME} package...", flush=True)
        lite_dir = RELEASE_DIR / LITE_NAME
        if lite_dir.exists():
            shutil.rmtree(lite_dir)
        shutil.copytree(exe_bundle, lite_dir)
        copy_clean_data(lite_dir)

        lite_backend = lite_dir / "backend"
        lite_backend.mkdir(parents=True, exist_ok=True)
        for fname in ("main.py", "download_model.py", "requirements-backend.txt", "start_backend.bat", "README_BACKEND.md"):
            src = ROOT / "backend" / fname
            if src.is_file():
                shutil.copy2(src, lite_backend / fname)
        (lite_dir / "使用说明.txt").write_text(README_LITE, encoding="utf-8")
        print(f"    Lite-WithBackend folder size: {dir_size_mb(lite_dir):.1f} MB", flush=True)
        zip_directory(lite_dir, RELEASE_DIR / f"{LITE_NAME}-Windows-x64.zip", compress_level=6)

    # ---- Package 2: Full Portable (With 0.6B + ForcedAligner + Portable CUDA Runtime) ----
    if target in ("full", "all"):
        full_dir = RELEASE_DIR / FULL_NAME
        if full_dir.exists():
            shutil.rmtree(full_dir)
        shutil.copytree(exe_bundle, full_dir)
        copy_clean_data(full_dir)

        build_portable_runtime(full_dir / "runtime")

        print("[4/5] Copying backend scripts & 0.6B + ForcedAligner models (excluding 1.7B)...", flush=True)
        full_backend = full_dir / "backend"
        full_backend.mkdir(parents=True, exist_ok=True)
        for fname in ("main.py", "download_model.py"):
            shutil.copy2(ROOT / "backend" / fname, full_backend / fname)

        models_dst = full_backend / "models"
        models_dst.mkdir(parents=True, exist_ok=True)
        for m_name in ("Qwen3-ASR-0.6B", "Qwen3-ForcedAligner-0.6B"):
            src_m = ROOT / "backend" / "models" / m_name
            assert src_m.is_dir(), f"Model directory missing: {src_m}"
            shutil.copytree(src_m, models_dst / m_name, ignore=_ignore_pycache)

        (full_dir / "使用说明.txt").write_text(README_FULL, encoding="utf-8")
        print(f"    Full Portable folder size: {dir_size_mb(full_dir) / 1024:.2f} GB", flush=True)

        print("[5/5] Compressing Full Portable package...", flush=True)
        zip_directory(full_dir, RELEASE_DIR / f"{FULL_NAME}-Windows-x64.zip", compress_level=1)

    # Clean temp build artifacts
    if BUILD_TMP.exists():
        shutil.rmtree(BUILD_TMP)

    print("\n=== RELEASE PACKAGE(S) BUILT SUCCESSFULLY ===", flush=True)


if __name__ == "__main__":
    main()
