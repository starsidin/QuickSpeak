import asyncio
import base64
import gc
import io
import os
import re
import tempfile
import threading
import time
import traceback
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional

os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")

import numpy as np
import torch
import uvicorn
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MODELS_ROOT = os.path.join(BASE_DIR, "models")

MODEL_ID = "Qwen3-ASR-0.6B"
ASR_MODEL_DIR = os.path.join(MODELS_ROOT, MODEL_ID)
ALIGNER_MODEL_DIR = os.path.join(MODELS_ROOT, "Qwen3-ForcedAligner-0.6B")

PRECISION_MODE = os.environ.get("QUICKSPEAK_PRECISION", "bf16").strip().lower()
IDLE_UNLOAD_SECONDS = int(os.environ.get("QUICKSPEAK_IDLE_UNLOAD_SECONDS", "0") or "0")


class BackendState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.infer_lock = threading.Lock()
        self.model: Any = None
        self.status: str = "loading"  # loading | warming_up | ready | unloaded | error
        self.error: str = ""
        self.device: str = "cpu"
        self.dtype: str = "unknown"
        self.load_time_sec: float = 0.0
        self.last_used_ts: float = time.time()
        self._stop_event = threading.Event()


state = BackendState()


def _aligner_is_available() -> bool:
    return os.path.isfile(os.path.join(ALIGNER_MODEL_DIR, "config.json"))


def _get_vram_stats() -> Dict[str, float]:
    if not torch.cuda.is_available():
        return {"vram_allocated_mb": 0.0, "vram_reserved_mb": 0.0}
    try:
        return {
            "vram_allocated_mb": round(torch.cuda.memory_allocated(0) / (1024 * 1024), 1),
            "vram_reserved_mb": round(torch.cuda.memory_reserved(0) / (1024 * 1024), 1),
        }
    except Exception:
        return {"vram_allocated_mb": 0.0, "vram_reserved_mb": 0.0}


def _cleanup_gpu_memory() -> None:
    gc.collect()
    if torch.cuda.is_available():
        try:
            torch.cuda.empty_cache()
        except Exception:
            pass


def _resolve_device_and_dtype():
    use_cuda = torch.cuda.is_available()
    device = "cuda:0" if use_cuda else "cpu"
    if use_cuda:
        if PRECISION_MODE == "fp16":
            dtype = torch.float16
        elif torch.cuda.is_bf16_supported():
            dtype = torch.bfloat16
        else:
            dtype = torch.float16
    else:
        dtype = torch.float32
    return use_cuda, device, dtype


def _warmup_model(model: Any) -> None:
    try:
        t0 = time.perf_counter()
        silent_wav = np.zeros(8000, dtype=np.float32)  # 0.5s @ 16kHz
        with torch.inference_mode():
            model.transcribe(audio=(silent_wav, 16000), language="Chinese")
        _cleanup_gpu_memory()
        print(f"[QuickSpeak] 模型预热完成 ({time.perf_counter() - t0:.2f}s)", flush=True)
    except Exception as exc:
        print(f"[QuickSpeak] 预热跳过（不影响正常识别）: {exc}", flush=True)


def load_qwen_model() -> Any:
    """Thread-safe unquantized BF16 loader for Qwen3-ASR-0.6B with SDPA warmup."""
    with state.lock:
        if state.model is not None and state.status == "ready":
            state.last_used_ts = time.time()
            return state.model

        if not os.path.isfile(os.path.join(ASR_MODEL_DIR, "config.json")):
            msg = f"未找到本地模型目录 {ASR_MODEL_DIR}，请先运行 backend/download_model.py 下载 Qwen3-ASR-0.6B。"
            state.status = "error"
            state.error = msg
            raise RuntimeError(msg)

        state.status = "loading"
        state.error = ""
        t_start = time.perf_counter()

        from qwen_asr import Qwen3ASRModel

        use_cuda, device, dtype = _resolve_device_and_dtype()
        kwargs: Dict[str, Any] = {
            "device_map": device,
            "low_cpu_mem_usage": True,
            "max_inference_batch_size": 1,
            "max_new_tokens": 512,
        }
        if use_cuda:
            kwargs["attn_implementation"] = "sdpa"

        print(f"[QuickSpeak] Loading {MODEL_ID} from {ASR_MODEL_DIR} (device={device}, dtype={dtype})...", flush=True)
        try:
            model = Qwen3ASRModel.from_pretrained(ASR_MODEL_DIR, dtype=dtype, **kwargs)
        except TypeError:
            kwargs.pop("attn_implementation", None)
            model = Qwen3ASRModel.from_pretrained(ASR_MODEL_DIR, torch_dtype=dtype, **kwargs)

        if hasattr(model, "model") and hasattr(model.model, "eval"):
            model.model.eval()

        state.model = model
        state.device = str(getattr(model, "device", device))
        state.dtype = str(dtype).replace("torch.", "")
        state.status = "warming_up"

        _warmup_model(model)

        state.load_time_sec = round(time.perf_counter() - t_start, 2)
        state.last_used_ts = time.time()
        state.status = "ready"

        vram = _get_vram_stats()
        print(
            f"[QuickSpeak] {MODEL_ID} ready in {state.load_time_sec}s | "
            f"device={state.device} dtype={state.dtype} | "
            f"VRAM alloc={vram['vram_allocated_mb']}MB reserved={vram['vram_reserved_mb']}MB",
            flush=True,
        )
        return state.model


def unload_qwen_model() -> None:
    with state.lock:
        if state.model is not None:
            del state.model
            state.model = None
        _cleanup_gpu_memory()
        state.status = "unloaded"
        print("[QuickSpeak] 模型已卸载，显存已释放。", flush=True)


def _background_loader() -> None:
    try:
        load_qwen_model()
    except Exception as exc:
        state.status = "error"
        state.error = str(exc)
        print(f"[QuickSpeak] 后台加载模型失败: {exc}", flush=True)
        traceback.print_exc()


def _idle_watchdog() -> None:
    if IDLE_UNLOAD_SECONDS <= 0:
        return
    while not state._stop_event.wait(15.0):
        if state.status == "ready" and state.model is not None:
            if (time.time() - state.last_used_ts) >= IDLE_UNLOAD_SECONDS:
                with state.infer_lock:
                    if (time.time() - state.last_used_ts) >= IDLE_UNLOAD_SECONDS:
                        unload_qwen_model()


@asynccontextmanager
async def lifespan(app: FastAPI):
    print(f"[QuickSpeak] Starting backend; loading {MODEL_ID} (bf16) in background...", flush=True)
    threading.Thread(target=_background_loader, daemon=True).start()
    if IDLE_UNLOAD_SECONDS > 0:
        threading.Thread(target=_idle_watchdog, daemon=True).start()
    yield
    state._stop_event.set()
    unload_qwen_model()
    print("[QuickSpeak] Backend shut down.", flush=True)


app = FastAPI(title="QuickSpeak Backend (Qwen3-ASR-0.6B)", version="2.2.0", lifespan=lifespan)


def _status_payload() -> Dict[str, Any]:
    vram = _get_vram_stats()
    return {
        "status": state.status,
        "model": MODEL_ID,
        "aligner_available": _aligner_is_available(),
        "device": state.device,
        "dtype": state.dtype,
        "load_time_sec": state.load_time_sec,
        "error": state.error,
        **vram,
    }


@app.get("/v1/health")
@app.get("/health")
async def health():
    return _status_payload()


@app.get("/v1/models")
@app.get("/models")
async def list_models():
    info = _status_payload()
    return {"data": [{"id": MODEL_ID}], **info}


@app.post("/v1/unload")
async def api_unload():
    await asyncio.to_thread(unload_qwen_model)
    return _status_payload()


@app.post("/v1/reload")
async def api_reload():
    if state.status not in ("loading", "warming_up"):
        threading.Thread(target=_background_loader, daemon=True).start()
    return _status_payload()


class ChatCompletionRequest(BaseModel):
    model: str = MODEL_ID
    messages: List[Dict[str, Any]]
    return_timestamps: bool = False


def extract_qwen_text(results: Any) -> str:
    if not results:
        return ""
    first = results[0] if isinstance(results, (list, tuple)) else results
    if first is None:
        return ""

    if isinstance(first, str):
        text = first
    elif isinstance(first, dict):
        if "text" in first and first["text"] is not None:
            text = str(first["text"])
        elif "content" in first and first["content"] is not None:
            text = str(first["content"])
        elif "transcription" in first and first["transcription"] is not None:
            text = str(first["transcription"])
        else:
            text = ""
    elif hasattr(first, "text"):
        text = "" if first.text is None else str(first.text)
    elif hasattr(first, "content"):
        text = "" if first.content is None else str(first.content)
    else:
        return ""

    text = text.strip()
    if not text:
        return ""

    try:
        from qwen_asr import parse_asr_output
        _language, parsed_text = parse_asr_output(text)
        return (parsed_text or text).strip()
    except Exception:
        return text


def _format_timecode(sec: float) -> str:
    sec = max(0.0, float(sec))
    hours = int(sec // 3600)
    rem = sec - hours * 3600
    mins = int(rem // 60)
    secs = rem - mins * 60
    return f"{hours:02d}:{mins:02d}:{secs:06.3f}"


# Split into clause segments on Chinese/English commas, periods, exclamations, questions, semicolons
_CLAUSE_SPLIT_RE = re.compile(r"[^，,。！？!?；;\r\n]+[，,。！？!?；;]*")
_NON_WORD_RE = re.compile(r"[\s，,。！？!?；;：:、“”\"'‘’（）()【】\[\]《》<>—…·\-]+")


def _normalize_for_align(s: str) -> str:
    return _NON_WORD_RE.sub("", (s or "").lower())


def _build_clause_segments(full_text: str, align_result: Any) -> List[Dict[str, Any]]:
    """
    Split recognized text by clause punctuation (commas, periods, ?, !, ;) and map each clause
    to exact start/end timestamps from Qwen3-ForcedAligner word/char items.
    """
    text = (full_text or "").strip()
    if not text:
        return []

    raw_clauses = [m.group(0).strip() for m in _CLAUSE_SPLIT_RE.finditer(text) if m.group(0).strip()]
    if not raw_clauses:
        raw_clauses = [text]

    items = list(getattr(align_result, "items", None) or [])
    if not items:
        return [
            {
                "index": 1,
                "start": 0.0,
                "end": 0.0,
                "duration": 0.0,
                "start_tc": _format_timecode(0.0),
                "end_tc": _format_timecode(0.0),
                "text": text,
            }
        ]

    # Build a flat character -> (start_time, end_time) timeline from aligner items
    char_spans = []
    for it in items:
        tok = _normalize_for_align(getattr(it, "text", ""))
        st = float(getattr(it, "start_time", 0.0))
        et = float(getattr(it, "end_time", st))
        if not tok:
            continue
        for ch in tok:
            char_spans.append((ch, st, et))

    if not char_spans:
        st0 = float(getattr(items[0], "start_time", 0.0))
        et0 = float(getattr(items[-1], "end_time", st0))
        return [
            {
                "index": 1,
                "start": round(st0, 3),
                "end": round(et0, 3),
                "duration": round(max(0.0, et0 - st0), 3),
                "start_tc": _format_timecode(st0),
                "end_tc": _format_timecode(et0),
                "text": text,
            }
        ]

    segments: List[Dict[str, Any]] = []
    cursor = 0
    total_chars = len(char_spans)
    last_end = char_spans[0][1]

    for idx, clause in enumerate(raw_clauses, start=1):
        norm = _normalize_for_align(clause)
        if not norm:
            continue

        need = len(norm)
        seg_start = None
        seg_end = None

        # Greedy monotonic character consumption with small lookahead for minor normalization diffs
        matched = 0
        scan = cursor
        while matched < need and scan < total_chars:
            if char_spans[scan][0] == norm[matched]:
                if seg_start is None:
                    seg_start = char_spans[scan][1]
                seg_end = char_spans[scan][2]
                matched += 1
                scan += 1
            else:
                # Look ahead up to 4 chars in aligner stream
                found_shift = -1
                for shift in range(1, 5):
                    if scan + shift < total_chars and char_spans[scan + shift][0] == norm[matched]:
                        found_shift = shift
                        break
                if found_shift > 0:
                    scan += found_shift
                else:
                    # Skip one unmatched char in clause
                    matched += 1

        if seg_start is None:
            # Fallback to positional slice if aligner tokens diverged
            take_end = min(total_chars, cursor + max(1, need))
            if cursor < total_chars:
                seg_start = char_spans[cursor][1]
                seg_end = char_spans[max(cursor, take_end - 1)][2]
                scan = take_end
            else:
                seg_start = last_end
                seg_end = last_end
        cursor = max(cursor, scan)

        st = round(max(0.0, float(seg_start)), 3)
        et = round(max(st, float(seg_end if seg_end is not None else st)), 3)
        last_end = et
        segments.append(
            {
                "index": len(segments) + 1,
                "start": st,
                "end": et,
                "duration": round(max(0.0, et - st), 3),
                "start_tc": _format_timecode(st),
                "end_tc": _format_timecode(et),
                "text": clause,
            }
        )

    return segments


def _extract_audio_and_context(messages: List[Dict[str, Any]]):
    context_parts: List[str] = []
    audio_url: Optional[str] = None
    for msg in messages:
        role = (msg.get("role") or "").strip().lower()
        content = msg.get("content")
        if role == "system":
            if isinstance(content, str) and content.strip():
                context_parts.append(content.strip())
            elif isinstance(content, list):
                for item in content:
                    if isinstance(item, dict) and item.get("type") == "text":
                        txt = (item.get("text") or "").strip()
                        if txt:
                            context_parts.append(txt)
        elif role == "user" and isinstance(content, list):
            for item in content:
                if not isinstance(item, dict):
                    continue
                if item.get("type") == "audio_url":
                    audio_url = item.get("audio_url", {}).get("url")
                elif item.get("type") == "text":
                    txt = (item.get("text") or "").strip()
                    if txt:
                        context_parts.append(txt)
    return audio_url, "\n".join(context_parts).strip()


def _decode_media_bytes_with_pyav(raw_bytes: bytes):
    """Decode any video/audio container (.mp4, .mkv, .mov, .mp3, .m4a, etc.) to 16kHz mono float32 via PyAV."""
    import av

    chunks = []
    with av.open(io.BytesIO(raw_bytes)) as container:
        audio_streams = [s for s in container.streams if s.type == "audio"]
        if not audio_streams:
            raise ValueError("该媒体文件中未检测到音轨")
        stream = audio_streams[0]
        resampler = av.audio.resampler.AudioResampler(format="fltp", layout="mono", rate=16000)
        for frame in container.decode(stream):
            for out_frame in resampler.resample(frame):
                arr = out_frame.to_ndarray()
                if arr.ndim > 1:
                    arr = arr[0]
                chunks.append(arr.astype(np.float32, copy=False))
        # Flush resampler
        for out_frame in resampler.resample(None):
            arr = out_frame.to_ndarray()
            if arr.ndim > 1:
                arr = arr[0]
            chunks.append(arr.astype(np.float32, copy=False))

    if not chunks:
        raise ValueError("音频解码结果为空")
    return np.concatenate(chunks, axis=0), 16000


def _decode_audio_to_input(audio_url: str):
    """
    Decode WAV/FLAC/OGG via soundfile, and MP3/M4A/MP4/MKV/MOV via PyAV directly in memory!
    Returns (audio_input, temp_path_to_cleanup).
    """
    if not audio_url.startswith("data:"):
        return audio_url, None

    header, sep, encoded = audio_url.partition(",")
    if not sep:
        raise ValueError("Invalid Base64 media URL format")

    media_bytes = base64.b64decode(encoded)
    mime = header[5:].split(";", 1)[0].strip().lower()

    # Fast path 1: WAV / FLAC / OGG via soundfile in-memory
    if mime in ("audio/wav", "audio/x-wav", "audio/flac", "audio/ogg"):
        try:
            import soundfile as sf

            data, sr = sf.read(io.BytesIO(media_bytes), dtype="float32", always_2d=False)
            if isinstance(data, np.ndarray) and data.ndim > 1:
                data = data.mean(axis=1)
            return (np.asarray(data, dtype=np.float32), int(sr)), None
        except Exception:
            pass

    # Fast path 2: Video & compressed audio (.mp4, .mkv, .mov, .mp3, .m4a, .aac) via PyAV in-memory
    try:
        wav_np, sr = _decode_media_bytes_with_pyav(media_bytes)
        return (wav_np, sr), None
    except Exception:
        pass

    # Fallback temp file
    ext_map = {
        "audio/wav": ".wav",
        "audio/mp3": ".mp3",
        "audio/mpeg": ".mp3",
        "audio/m4a": ".m4a",
        "audio/mp4": ".m4a",
        "video/mp4": ".mp4",
        "video/x-matroska": ".mkv",
        "video/quicktime": ".mov",
        "audio/flac": ".flac",
        "audio/ogg": ".ogg",
    }
    suffix = ext_map.get(mime, ".wav")
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(media_bytes)
        tmp_path = tmp.name
    return tmp_path, tmp_path


def _transcribe_sync(audio_url: str, context_text: str, return_timestamps: bool):
    asr_model = load_qwen_model()
    audio_input, tmp_path = _decode_audio_to_input(audio_url)

    try:
        t0 = time.perf_counter()
        segments: List[Dict[str, Any]] = []
        with state.infer_lock:
            aligner_loaded = False
            try:
                if return_timestamps:
                    if not _aligner_is_available():
                        raise RuntimeError(
                            f"未找到时间戳对齐模型目录 {ALIGNER_MODEL_DIR}，"
                            "请运行 backend/download_model.py --model aligner 下载 Qwen3-ForcedAligner-0.6B。"
                        )
                    from qwen_asr import Qwen3ForcedAligner

                    use_cuda, device, dtype = _resolve_device_and_dtype()
                    aligner_kwargs: Dict[str, Any] = {
                        "device_map": device,
                        "low_cpu_mem_usage": True,
                    }
                    if use_cuda:
                        aligner_kwargs["attn_implementation"] = "sdpa"
                    print("[QuickSpeak] 按需加载 Qwen3-ForcedAligner-0.6B 进行时间戳对齐...", flush=True)
                    try:
                        asr_model.forced_aligner = Qwen3ForcedAligner.from_pretrained(
                            ALIGNER_MODEL_DIR, dtype=dtype, **aligner_kwargs
                        )
                    except TypeError:
                        aligner_kwargs.pop("attn_implementation", None)
                        asr_model.forced_aligner = Qwen3ForcedAligner.from_pretrained(
                            ALIGNER_MODEL_DIR, torch_dtype=dtype, **aligner_kwargs
                        )
                    aligner_loaded = True

                with torch.inference_mode():
                    results = asr_model.transcribe(
                        audio=audio_input,
                        context=context_text or "",
                        language=None,
                        return_time_stamps=return_timestamps,
                    )

                state.last_used_ts = time.time()
                text = extract_qwen_text(results)
                if return_timestamps and results:
                    first = results[0]
                    align_res = getattr(first, "time_stamps", None)
                    segments = _build_clause_segments(text, align_res)
                del results
            finally:
                # Immediately unload on-demand ForcedAligner to keep resident VRAM at ~2.0 GB!
                if aligner_loaded:
                    asr_model.forced_aligner = None
                    _cleanup_gpu_memory()
                    print("[QuickSpeak] 时间戳对齐完成，已立即卸载 Aligner 释放显存。", flush=True)
                elif torch.cuda.is_available():
                    torch.cuda.empty_cache()

        elapsed = time.perf_counter() - t0
        ts_tag = f" [segments:{len(segments)}]" if return_timestamps else ""
        print(f"[QuickSpeak] ({MODEL_ID}){ts_tag} {elapsed:.2f}s -> {text[:80]}", flush=True)
        return text, segments
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


@app.post("/v1/chat/completions")
@app.post("/chat/completions")
async def chat_completions(req: ChatCompletionRequest):
    if state.status in ("loading", "warming_up"):
        raise HTTPException(
            status_code=503,
            detail=f"本地 {MODEL_ID} 模型正在加载预热中，请稍候几秒后重试",
        )
    if state.status == "error":
        raise HTTPException(status_code=500, detail=f"模型加载失败: {state.error}")

    try:
        if not req.messages:
            raise ValueError("Request messages cannot be empty")

        audio_url, context_text = _extract_audio_and_context(req.messages)
        if not audio_url:
            raise ValueError("No audio_url found in user messages")

        text, segments = await asyncio.to_thread(
            _transcribe_sync, audio_url, context_text, bool(req.return_timestamps)
        )

        # Silent / empty audio: return clean empty content instead of throwing 500 traceback
        now = int(time.time())
        resp_body: Dict[str, Any] = {
            "id": f"chatcmpl-{now}",
            "object": "chat.completion",
            "created": now,
            "model": MODEL_ID,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": text.strip()},
                    "finish_reason": "stop",
                }
            ],
        }
        if req.return_timestamps:
            resp_body["segments"] = segments if text.strip() else []
        return resp_body
    except HTTPException:
        raise
    except Exception as exc:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Backend Error: {str(exc)}")


if __name__ == "__main__":
    host = os.environ.get("QUICKSPEAK_HOST", "127.0.0.1")
    port = int(os.environ.get("QUICKSPEAK_PORT", "8000"))
    print(f"[QuickSpeak] Starting Backend on http://{host}:{port} | model={MODEL_ID} ({PRECISION_MODE})", flush=True)
    uvicorn.run("main:app", host=host, port=port, reload=False)
