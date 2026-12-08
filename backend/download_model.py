"""Download Qwen3-ASR-0.6B and Qwen3-ForcedAligner-0.6B via ModelScope (direct Chinese channel, no proxy)."""

import argparse
import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
MODELS_DIR = BASE_DIR / "models"

MODEL_REGISTRY = {
    "0.6B": ("Qwen/Qwen3-ASR-0.6B", MODELS_DIR / "Qwen3-ASR-0.6B"),
    "aligner": ("Qwen/Qwen3-ForcedAligner-0.6B", MODELS_DIR / "Qwen3-ForcedAligner-0.6B"),
}


def disable_proxy_env() -> None:
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        os.environ.pop(key, None)
    os.environ["NO_PROXY"] = "*"
    os.environ["no_proxy"] = "*"


def model_is_ready(model_dir: Path) -> bool:
    return (model_dir / "config.json").is_file() and any(model_dir.glob("*.safetensors"))


def download_one(key: str, source: str = "modelscope", force: bool = False) -> bool:
    model_id, model_dir = MODEL_REGISTRY[key]
    if model_is_ready(model_dir) and not force:
        print(f"模型已存在：{model_dir}")
        return True

    model_dir.mkdir(parents=True, exist_ok=True)
    if source == "modelscope":
        disable_proxy_env()
        from modelscope import snapshot_download

        print(f"正在通过 ModelScope（直连无代理）下载 {model_id} -> {model_dir}", flush=True)
        snapshot_download(model_id, local_dir=str(model_dir))
    else:
        from huggingface_hub import snapshot_download

        print(f"正在通过 Hugging Face 下载 {model_id} -> {model_dir}", flush=True)
        snapshot_download(repo_id=model_id, local_dir=str(model_dir))

    if not model_is_ready(model_dir):
        print(f"模型下载不完整：{model_dir}")
        return False
    print(f"模型下载完成：{model_dir}", flush=True)
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="下载 QuickSpeak Qwen3-ASR-0.6B 与时间戳对齐模型")
    parser.add_argument(
        "--model",
        default="all",
        choices=("all", "0.6B", "aligner"),
        help="下载目标：all（默认，含 0.6B 与时间戳模型）/ 0.6B / aligner",
    )
    parser.add_argument("--source", default="modelscope", choices=("modelscope", "huggingface"))
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    keys = ("0.6B", "aligner") if args.model == "all" else (args.model,)
    try:
        for k in keys:
            if not download_one(k, args.source, args.force):
                return 1
        return 0
    except KeyboardInterrupt:
        print("\n下载已取消。")
        return 130
    except Exception as exc:
        print(f"\n下载失败：{exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
