import json
import os
import sys
from pathlib import Path
from typing import Any, Dict

# ---- 路径工具 ----


def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(os.path.dirname(sys.executable))
    return Path(__file__).parent


def get_data_dir() -> Path:
    data_dir = get_base_dir() / "data"
    os.makedirs(data_dir, exist_ok=True)
    return data_dir


def get_config_path() -> Path:
    return get_data_dir() / "config.json"


# ---- 统一本地模型 ----

LOCAL_MODEL_NAME = "Qwen3-ASR-0.6B"

DEFAULT_CONFIG: Dict[str, Any] = {
    "asr_provider": "local",             # "local" (Qwen3-ASR-0.6B BF16) | "doubao" (远程豆包 API) | "openai" (OpenAI 兼容语音 API)
    "local_backend_url": "http://127.0.0.1:8000",
    "auto_start_backend": True,          # 前端启动时自动后台静默拉起本地后端
    "stop_backend_on_cloud": True,       # 切换到云端 API 时自动停本地后端释放显存
    "doubao_api_key": "",
    "openai_base_url": "https://api.openai.com/v1",
    "openai_api_key": "",
    "openai_model": "whisper-1",
    "openai_language": "",
    "quick_input_enabled": True,
    "trigger_key": "mouse_x1",           # 默认鼠标侧键 1 (后退/下侧键)
    "trigger_mode": "toggle",            # "toggle" (按一下开始，再按一下结束) | "hold" (按住说话)
    "suppress_side_button": True,        # 拦截侧键原功能
    "auto_paste": True,                  # 识别后直接输入到当前输入框
    "restore_clipboard": True,           # 粘贴后恢复原有剪贴板文本
    "save_folder": "",
    "microphone_device": "",
    "corpus_auto_save": True,            # 自动保存每次麦克风录音与识别文本，用于 LoRA 微调语料积累
    "corpus_dir": "",                    # 语料库存储目录，留空则默认保存在 data/corpus/
}


def _load_raw_config() -> Dict[str, Any]:
    config_path = get_config_path()
    if config_path.exists():
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {}


def load_config() -> Dict[str, Any]:
    raw = _load_raw_config()
    cfg = dict(DEFAULT_CONFIG)
    cfg.update(raw)

    cfg.pop("local_model", None)
    cfg.pop("local_qwen_model", None)

    if cfg.get("asr_provider") not in ("local", "doubao", "openai"):
        cfg["asr_provider"] = "local"
    if cfg.get("trigger_mode") not in ("toggle", "hold"):
        cfg["trigger_mode"] = "toggle"
    if not cfg.get("trigger_key"):
        cfg["trigger_key"] = "mouse_x1"
    return cfg


def save_settings(settings: Dict[str, Any]) -> Dict[str, Any]:
    config_path = get_config_path()
    cfg = load_config()
    cfg.update(settings)
    for obsolete in ("local_model", "local_qwen_model", "hotkey_enabled", "hotkey_key"):
        cfg.pop(obsolete, None)

    with open(config_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=4)
    return cfg


TEMP_DIR = get_data_dir() / "temp"
os.makedirs(TEMP_DIR, exist_ok=True)
TEMP_WAV_FILE = str(TEMP_DIR / "temp_record.wav")
AUTO_SAVE_FILE = str(TEMP_DIR / "autosave_content.txt")

APP_NAME = "QuickSpeak"
APP_DISPLAY_NAME = "说记"
APP_VERSION = "2.3.0"
APP_AUTHOR = "Ranklee Studio"
