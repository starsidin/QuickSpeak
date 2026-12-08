import base64
import json
import os
import re
import threading
import time
import uuid
from typing import Dict, List, Optional

import requests
from PySide6.QtCore import QObject, Signal

# 错误类型常量
ERROR_NETWORK = "network"         # 未联网
ERROR_API_KEY = "api_key"         # API Key 无效
ERROR_BACKEND = "backend"         # 后端未启动
ERROR_LOADING = "loading"         # 模型正在加载/预热
ERROR_MICROPHONE = "microphone"   # 麦克风不可用
ERROR_FORMAT = "format"           # 文件格式不支持
ERROR_TIMEOUT = "timeout"         # 识别超时
ERROR_UNKNOWN = "unknown"         # 未知错误

_CLAUSE_SPLIT_RE = re.compile(r"[^，,。！？!?；;\r\n]+[，,。！？!?；;]*")


def format_timecode(sec: float) -> str:
    sec = max(0.0, float(sec))
    hours = int(sec // 3600)
    rem = sec - hours * 3600
    mins = int(rem // 60)
    secs = rem - mins * 60
    return f"{hours:02d}:{mins:02d}:{secs:06.3f}"


def format_segments_preview(segments: List[Dict]) -> str:
    lines = []
    for seg in segments:
        st = format_timecode(seg.get("start", 0.0))
        et = format_timecode(seg.get("end", 0.0))
        txt = (seg.get("text") or "").strip()
        if txt:
            lines.append(f"[{st} - {et}] {txt}")
    return "\n".join(lines)


class BaseASRClient(QObject):
    """ASR 客户端基类，定义统一信号接口"""

    request_started = Signal()
    request_finished = Signal(str)           # 成功返回识别文本（开启时间戳时为带时间码的行文本）
    segments_ready = Signal(list)            # 结构化逐句时间戳段列表（用于导出 CSV / SRT / JSON）
    request_failed = Signal(str, str)        # 失败返回 (错误信息, 错误类型)
    backend_status = Signal(bool, str)       # 兼容简版状态
    status_detail = Signal(str, str, dict)   # 详细状态 (state, 展示文案, meta)

    def __init__(self):
        super().__init__()
        self.include_timestamps = False

    def set_include_timestamps(self, include_timestamps: bool):
        self.include_timestamps = bool(include_timestamps)

    def check_health(self):
        pass

    def transcribe(
        self,
        media_path: str,
        context_text: str = "",
        hotwords: Optional[List[str]] = None,
        return_timestamps: Optional[bool] = None,
    ):
        pass

    @staticmethod
    def _detect_media_mime(file_path: str) -> str:
        if not file_path or file_path.startswith(("http://", "https://")):
            return "audio/wav"
        ext = os.path.splitext(file_path)[1].lower()
        return {
            ".wav": "audio/wav",
            ".mp3": "audio/mp3",
            ".m4a": "audio/m4a",
            ".flac": "audio/flac",
            ".ogg": "audio/ogg",
            ".aac": "audio/aac",
            ".mp4": "video/mp4",
            ".mkv": "video/x-matroska",
            ".mov": "video/quicktime",
            ".webm": "video/webm",
        }.get(ext, "audio/wav")

    @staticmethod
    def _detect_audio_format(file_path: str) -> str:
        if not file_path:
            return "wav"
        clean_path = file_path.split("?", 1)[0].split("#", 1)[0]
        ext = os.path.splitext(clean_path)[1].lower()
        return {
            ".wav": "wav",
            ".mp3": "mp3",
            ".m4a": "m4a",
            ".flac": "flac",
            ".ogg": "ogg",
            ".aac": "aac",
            ".mp4": "mp4",
        }.get(ext, "wav")


class LocalASRClient(BaseASRClient):
    """
    本地 / 自建 OpenAI 兼容 Qwen3-ASR-0.6B 客户端（原生 BF16 + 按需 ForcedAligner 逐句时间戳）。
    """

    def __init__(self, backend_url: str = "http://127.0.0.1:8000"):
        super().__init__()
        self.backend_url = (backend_url or "http://127.0.0.1:8000").rstrip("/")
        self.model_name = "Qwen3-ASR-0.6B"
        self._session = requests.Session()
        low = self.backend_url.lower()
        if "127.0.0.1" in low or "localhost" in low or "[::1]" in low:
            self._session.trust_env = False

    def _candidate_urls(self, endpoint: str):
        base = self.backend_url.rstrip("/")
        endpoint = endpoint.lstrip("/")
        urls = [f"{base}/{endpoint}"]
        if base.split("/")[-1] != "v1" and not endpoint.startswith("v1/"):
            urls.append(f"{base}/v1/{endpoint}")
        elif endpoint.startswith("v1/"):
            urls.append(f"{base}/{endpoint[3:]}")
        seen = set()
        return [u for u in urls if not (u in seen or seen.add(u))]

    def _parse_json_response(self, resp):
        try:
            return resp.json()
        except ValueError:
            text = resp.text.strip()
            if len(text) > 3 and text[:3].isdigit():
                try:
                    return json.loads(text[3:].strip())
                except ValueError:
                    pass
            preview = text[:300] if text else "<empty>"
            raise ValueError(f"服务返回非标准 JSON: HTTP {resp.status_code} - {preview}")

    def _extract_error_detail(self, resp) -> str:
        try:
            data = self._parse_json_response(resp)
            return str(data.get("detail", resp.text))
        except ValueError:
            return resp.text[:300] if resp.text else f"HTTP {resp.status_code}"

    def _post_json_with_fallback(self, endpoints, payload):
        last_resp = None
        for endpoint in endpoints:
            for url in self._candidate_urls(endpoint):
                resp = self._session.post(url, json=payload, timeout=300)
                last_resp = resp
                if resp.status_code not in (404, 405):
                    return resp
        return last_resp

    @staticmethod
    def _format_ready_meta(info: dict) -> str:
        parts = ["千问 0.6B 就绪"]
        dtype = info.get("dtype", "")
        if dtype and dtype != "unknown":
            parts.append("BF16" if dtype == "bfloat16" else dtype.upper())
        vram_res = info.get("vram_reserved_mb") or info.get("vram_allocated_mb") or 0
        if vram_res and float(vram_res) > 0:
            parts.append(f"{float(vram_res) / 1024:.1f}GB")
        elif info.get("device") == "cpu":
            parts.append("CPU")
        return " · ".join(parts)

    def check_health(self):
        def _check():
            try:
                for url in self._candidate_urls("v1/health"):
                    try:
                        resp = self._session.get(url, timeout=2.0)
                        if resp.status_code == 200:
                            info = self._parse_json_response(resp)
                            st = info.get("status", "ready")
                            if st == "ready":
                                msg = self._format_ready_meta(info)
                                self.status_detail.emit("ready", msg, info)
                                self.backend_status.emit(True, "")
                                return
                            if st == "loading":
                                self.status_detail.emit("loading", "正在加载千问 0.6B...", info)
                                self.backend_status.emit(False, ERROR_LOADING)
                                return
                            if st == "warming_up":
                                self.status_detail.emit("warming_up", "正在预热 GPU...", info)
                                self.backend_status.emit(False, ERROR_LOADING)
                                return
                            if st == "unloaded":
                                self.status_detail.emit("ready", "千问 0.6B (待命)", info)
                                self.backend_status.emit(True, "")
                                return
                            err = info.get("error", "模型加载失败")
                            self.status_detail.emit("error", f"模型异常: {err[:24]}", info)
                            self.backend_status.emit(False, ERROR_BACKEND)
                            return
                    except requests.exceptions.ConnectionError:
                        raise
                    except Exception:
                        continue

                for url in self._candidate_urls("v1/models"):
                    resp = self._session.get(url, timeout=2.5)
                    if resp.status_code == 200:
                        info = self._parse_json_response(resp)
                        self.status_detail.emit("ready", "千问 0.6B 已连接", info)
                        self.backend_status.emit(True, "")
                        return

                self.status_detail.emit("offline", "本地服务启动中...", {})
                self.backend_status.emit(False, ERROR_BACKEND)
            except requests.exceptions.ConnectionError:
                self.status_detail.emit("offline", "本地服务未连接", {})
                self.backend_status.emit(False, ERROR_BACKEND)
            except requests.exceptions.Timeout:
                self.status_detail.emit("offline", "连接超时", {})
                self.backend_status.emit(False, ERROR_TIMEOUT)
            except Exception as exc:
                self.status_detail.emit("error", f"检测失败: {exc}", {})
                self.backend_status.emit(False, ERROR_BACKEND)

        threading.Thread(target=_check, daemon=True).start()

    def transcribe(
        self,
        media_path: str,
        context_text: str = "",
        hotwords: Optional[List[str]] = None,
        return_timestamps: Optional[bool] = None,
    ):
        want_ts = self.include_timestamps if return_timestamps is None else bool(return_timestamps)
        self.request_started.emit()

        def _process():
            try:
                if not media_path.startswith(("http://", "https://")):
                    if not os.path.exists(media_path):
                        self.request_failed.emit("音视频文件不存在，无法识别", ERROR_FORMAT)
                        return
                    if media_path.lower().endswith(".wav") and os.path.getsize(media_path) <= 44:
                        self.request_failed.emit("未采集到声音，请检查麦克风设备", ERROR_MICROPHONE)
                        return

                mime_type = self._detect_media_mime(media_path)
                with open(media_path, "rb") as f:
                    media_b64 = base64.b64encode(f.read()).decode("utf-8")

                messages = []
                if context_text and context_text.strip():
                    messages.append({"role": "system", "content": context_text.strip()})
                messages.append(
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "audio_url",
                                "audio_url": {"url": f"data:{mime_type};base64,{media_b64}"},
                            }
                        ],
                    }
                )

                payload = {
                    "model": self.model_name,
                    "messages": messages,
                    "return_timestamps": want_ts,
                }
                resp = self._post_json_with_fallback(
                    ["v1/chat/completions", "chat/completions"],
                    payload,
                )
                if resp is None:
                    self.request_failed.emit("未找到可用的识别接口", ERROR_BACKEND)
                    return

                if resp.status_code == 200:
                    result = self._parse_json_response(resp)
                    choices = result.get("choices", [])
                    if not choices:
                        self.request_failed.emit("本地千问返回结果为空", ERROR_UNKNOWN)
                        return
                    text = (choices[0].get("message", {}).get("content", "") or "").strip()
                    if not text or text.startswith("ASRTranscription("):
                        self.request_failed.emit("未识别到语音内容", ERROR_MICROPHONE)
                        return

                    segments = result.get("segments") or []
                    if want_ts and segments:
                        self.segments_ready.emit(segments)
                        self.request_finished.emit(format_segments_preview(segments))
                    else:
                        self.segments_ready.emit([])
                        self.request_finished.emit(text)
                elif resp.status_code == 503:
                    detail = self._extract_error_detail(resp)
                    self.request_failed.emit(detail or "模型正在加载预热中，请稍候", ERROR_LOADING)
                else:
                    detail = self._extract_error_detail(resp)
                    self.request_failed.emit(f"千问识别失败: {detail}", ERROR_UNKNOWN)

            except requests.exceptions.ConnectionError:
                self.request_failed.emit("本地识别服务尚未就绪，请稍候或点击顶部状态查看日志", ERROR_BACKEND)
            except requests.exceptions.Timeout:
                self.request_failed.emit("识别超时，请稍后重试", ERROR_TIMEOUT)
            except Exception as exc:
                self.request_failed.emit(f"本地识别异常: {exc}", ERROR_UNKNOWN)

        threading.Thread(target=_process, daemon=True).start()


class DoubaoASRClient(BaseASRClient):
    """豆包语音模型 2.0 (SeedASR / volc.seedasr.auc) 云端远程 ASR API 客户端，支持热词注入与逐句时间戳导出"""

    def __init__(self, api_key: str = ""):
        super().__init__()
        self.api_key = (api_key or "").strip()
        self.resource_id = "volc.seedasr.auc"
        self.submit_url = "https://openspeech.bytedance.com/api/v3/auc/bigmodel/submit"
        self.query_url = "https://openspeech.bytedance.com/api/v3/auc/bigmodel/query"

    @staticmethod
    def _build_segments_from_utterances(result: dict) -> List[Dict]:
        utterances = result.get("utterances") or []
        segments: List[Dict] = []
        for utt in utterances:
            text = (utt.get("text") or "").strip()
            if not text:
                continue
            st = round(float(utt.get("start_time") or 0) / 1000.0, 3)
            et = round(float(utt.get("end_time") or 0) / 1000.0, 3)
            clauses = [m.group(0).strip() for m in _CLAUSE_SPLIT_RE.finditer(text) if m.group(0).strip()]
            if len(clauses) <= 1 or et <= st:
                segments.append(
                    {
                        "index": len(segments) + 1,
                        "start": st,
                        "end": max(st, et),
                        "duration": round(max(0.0, et - st), 3),
                        "start_tc": format_timecode(st),
                        "end_tc": format_timecode(max(st, et)),
                        "text": text,
                    }
                )
            else:
                total_len = sum(max(1, len(c)) for c in clauses)
                cur = st
                span = et - st
                for idx, c in enumerate(clauses):
                    c_end = et if idx == len(clauses) - 1 else round(cur + span * (max(1, len(c)) / total_len), 3)
                    segments.append(
                        {
                            "index": len(segments) + 1,
                            "start": round(cur, 3),
                            "end": round(max(cur, c_end), 3),
                            "duration": round(max(0.0, c_end - cur), 3),
                            "start_tc": format_timecode(cur),
                            "end_tc": format_timecode(max(cur, c_end)),
                            "text": c,
                        }
                    )
                    cur = c_end
        return segments

    def check_health(self):
        if self.api_key:
            self.status_detail.emit("ready", "豆包语音 2.0 已配置", {"resource_id": self.resource_id})
            self.backend_status.emit(True, "")
        else:
            self.status_detail.emit("error", "未配置豆包 2.0 API Key", {})
            self.backend_status.emit(False, ERROR_API_KEY)

    def transcribe(
        self,
        media_path: str,
        context_text: str = "",
        hotwords: Optional[List[str]] = None,
        return_timestamps: Optional[bool] = None,
    ):
        want_ts = self.include_timestamps if return_timestamps is None else bool(return_timestamps)
        self.request_started.emit()

        def _process():
            try:
                if not self.api_key:
                    self.request_failed.emit("未配置豆包 2.0 API Key，请在设置中填写", ERROR_API_KEY)
                    return

                audio_format = self._detect_audio_format(media_path)
                audio_payload = {
                    "format": audio_format,
                    "codec": "raw",
                    "rate": 16000,
                    "bits": 16,
                    "channel": 1,
                }
                if media_path.startswith(("http://", "https://")):
                    audio_payload["url"] = media_path
                else:
                    if not os.path.exists(media_path):
                        self.request_failed.emit("音频文件不存在", ERROR_FORMAT)
                        return
                    if media_path.lower().endswith(".wav") and os.path.getsize(media_path) <= 44:
                        self.request_failed.emit("未采集到声音，请检查麦克风设备", ERROR_MICROPHONE)
                        return
                    with open(media_path, "rb") as f:
                        audio_payload["data"] = base64.b64encode(f.read()).decode("utf-8")

                task_id = str(uuid.uuid4())
                headers = {
                    "Content-Type": "application/json",
                    "x-api-key": self.api_key,
                    "X-Api-Resource-Id": self.resource_id,
                    "X-Api-Request-Id": task_id,
                    "X-Api-Sequence": "-1",
                }
                req_body = {
                    "model_name": "bigmodel",
                    "enable_itn": True,
                    "enable_punc": True,
                    "enable_ddc": False,
                    "enable_speaker_info": False,
                    "enable_channel_split": False,
                    "show_utterances": True,
                    "vad_segment": False,
                    "sensitive_words_filter": "",
                }
                if hotwords:
                    req_body["corpus"] = {
                        "context": json.dumps(
                            {"hotwords": [{"word": w} for w in hotwords[:100]]},
                            ensure_ascii=False,
                        )
                    }

                payload = {
                    "user": {"uid": "豆包语音"},
                    "audio": audio_payload,
                    "request": req_body,
                }

                submit_resp = requests.post(self.submit_url, headers=headers, json=payload, timeout=30)
                submit_code = (submit_resp.headers.get("X-Api-Status-Code") or "").strip()
                submit_msg = (submit_resp.headers.get("X-Api-Message") or "").strip()
                if submit_resp.status_code == 401 or submit_code == "45000010":
                    self.request_failed.emit("豆包 2.0 API Key 无效，请在设置中检查", ERROR_API_KEY)
                    return
                if submit_resp.status_code != 200 or (submit_code and submit_code != "20000000"):
                    detail = submit_msg or submit_resp.text[:200]
                    self.request_failed.emit(
                        f"豆包 2.0 提交失败: HTTP {submit_resp.status_code} ({submit_code or 'unknown'}) - {detail}",
                        ERROR_UNKNOWN,
                    )
                    return

                poll_intervals = [0.7, 0.9, 1.2, 1.5, 2.0, 2.5]
                deadline = time.monotonic() + 240.0
                attempt = 0
                while time.monotonic() < deadline:
                    time.sleep(poll_intervals[min(attempt, len(poll_intervals) - 1)])
                    attempt += 1

                    query_headers = {
                        "x-api-key": self.api_key,
                        "X-Api-Resource-Id": self.resource_id,
                        "X-Api-Request-Id": task_id,
                    }
                    query_resp = requests.post(self.query_url, headers=query_headers, json={}, timeout=30)
                    q_code = (query_resp.headers.get("X-Api-Status-Code") or "").strip()
                    q_msg = (query_resp.headers.get("X-Api-Message") or "").strip()

                    if query_resp.status_code == 401 or q_code == "45000010":
                        self.request_failed.emit("豆包 2.0 API Key 无效，请在设置中检查", ERROR_API_KEY)
                        return

                    if q_code in ("20000001", "20000002"):
                        continue

                    if q_code == "20000003":
                        self.request_failed.emit("未识别到语音内容", ERROR_MICROPHONE)
                        return

                    if query_resp.status_code == 200 and (not q_code or q_code == "20000000"):
                        res_json = query_resp.json()
                        result = res_json.get("result")
                        if result and "text" in result:
                            raw_text = (result.get("text") or "").strip()
                            if not raw_text:
                                self.request_failed.emit("未识别到语音内容", ERROR_MICROPHONE)
                                return
                            if want_ts:
                                segments = self._build_segments_from_utterances(result)
                                self.segments_ready.emit(segments)
                                self.request_finished.emit(
                                    format_segments_preview(segments) if segments else raw_text
                                )
                            else:
                                self.segments_ready.emit([])
                                self.request_finished.emit(raw_text)
                            return
                        if q_code == "20000000":
                            self.request_failed.emit("未识别到语音内容", ERROR_MICROPHONE)
                            return
                    elif query_resp.status_code != 200 or q_code:
                        detail = q_msg or query_resp.text[:200]
                        self.request_failed.emit(
                            f"豆包 2.0 识别失败: HTTP {query_resp.status_code} ({q_code or 'unknown'}) - {detail}",
                            ERROR_UNKNOWN,
                        )
                        return

                self.request_failed.emit("豆包 2.0 识别超时，请稍后重试", ERROR_TIMEOUT)
            except requests.exceptions.ConnectionError:
                self.request_failed.emit("未联网，请检查网络连接", ERROR_NETWORK)
            except requests.exceptions.Timeout:
                self.request_failed.emit("识别超时，请稍后重试", ERROR_TIMEOUT)
            except Exception as exc:
                self.request_failed.emit(f"豆包 2.0 转写失败: {exc}", ERROR_UNKNOWN)

        threading.Thread(target=_process, daemon=True).start()


class OpenAICompatibleASRClient(BaseASRClient):
    """兼容任意 OpenAI /v1/audio/transcriptions 协议的语音识别客户端"""

    def __init__(
        self,
        base_url: str = "",
        api_key: str = "",
        model: str = "whisper-1",
        language: str = "",
    ):
        super().__init__()
        self.base_url = (base_url or "").strip().rstrip("/")
        self.api_key = (api_key or "").strip()
        self.model = (model or "whisper-1").strip()
        self.language = (language or "").strip()
        self._session = requests.Session()
        if self.is_local_url(self.base_url):
            self._session.trust_env = False

    @staticmethod
    def is_local_url(url: str) -> bool:
        low = (url or "").lower()
        return any(host in low for host in ("127.0.0.1", "localhost", "[::1]"))

    def _candidate_transcription_urls(self) -> List[str]:
        if not self.base_url:
            return []
        base = self.base_url.rstrip("/")
        if base.endswith("/audio/transcriptions"):
            return [base]
        if base.endswith("/v1") or "/v1/" in base:
            return [f"{base}/audio/transcriptions"]
        return [
            f"{base}/v1/audio/transcriptions",
            f"{base}/audio/transcriptions",
        ]

    @staticmethod
    def _build_segments_from_openai(result: dict) -> List[Dict]:
        raw_segments = result.get("segments") or []
        segments: List[Dict] = []
        for seg in raw_segments:
            if not isinstance(seg, dict):
                continue
            text = (seg.get("text") or "").strip()
            if not text:
                continue
            st = round(float(seg.get("start") or 0.0), 3)
            et = round(max(st, float(seg.get("end") or st)), 3)
            segments.append(
                {
                    "index": len(segments) + 1,
                    "start": st,
                    "end": et,
                    "duration": round(max(0.0, et - st), 3),
                    "start_tc": format_timecode(st),
                    "end_tc": format_timecode(et),
                    "text": text,
                }
            )
        return segments

    def check_health(self):
        if not self.base_url:
            self.status_detail.emit("error", "未配置 OpenAI 兼容接口地址", {})
            self.backend_status.emit(False, ERROR_API_KEY)
            return
        if not self.model:
            self.status_detail.emit("error", "未配置语音识别模型名", {})
            self.backend_status.emit(False, ERROR_API_KEY)
            return
        if not self.api_key and not self.is_local_url(self.base_url):
            self.status_detail.emit("error", "未配置 OpenAI 兼容 API Key", {})
            self.backend_status.emit(False, ERROR_API_KEY)
            return

        short_model = self.model.split("/")[-1][:18]
        self.status_detail.emit(
            "ready",
            f"OpenAI API · {short_model}",
            {"base_url": self.base_url, "model": self.model},
        )
        self.backend_status.emit(True, "")

    def transcribe(
        self,
        media_path: str,
        context_text: str = "",
        hotwords: Optional[List[str]] = None,
        return_timestamps: Optional[bool] = None,
    ):
        want_ts = self.include_timestamps if return_timestamps is None else bool(return_timestamps)
        self.request_started.emit()

        def _process():
            try:
                if not self.base_url:
                    self.request_failed.emit("未配置 OpenAI 兼容接口地址，请在设置中填写", ERROR_API_KEY)
                    return
                if not self.model:
                    self.request_failed.emit("未配置语音识别模型名，请在设置中填写", ERROR_API_KEY)
                    return
                if not self.api_key and not self.is_local_url(self.base_url):
                    self.request_failed.emit("未配置 OpenAI 兼容 API Key，请在设置中填写", ERROR_API_KEY)
                    return
                if not os.path.exists(media_path):
                    self.request_failed.emit("音视频文件不存在，无法识别", ERROR_FORMAT)
                    return
                if media_path.lower().endswith(".wav") and os.path.getsize(media_path) <= 44:
                    self.request_failed.emit("未采集到声音，请检查麦克风设备", ERROR_MICROPHONE)
                    return

                urls = self._candidate_transcription_urls()
                if not urls:
                    self.request_failed.emit("OpenAI 兼容接口地址无效", ERROR_API_KEY)
                    return

                headers: Dict[str, str] = {}
                if self.api_key:
                    headers["Authorization"] = f"Bearer {self.api_key}"

                prompt = (context_text or "").strip()
                if not prompt and hotwords:
                    prompt = "、".join(hotwords[:60])

                mime_type = self._detect_media_mime(media_path)
                file_name = os.path.basename(media_path)

                def _send_request(response_format: str):
                    form_data: Dict[str, str] = {
                        "model": self.model,
                        "response_format": response_format,
                    }
                    if self.language:
                        form_data["language"] = self.language
                    if prompt:
                        form_data["prompt"] = prompt

                    last_resp = None
                    for url in urls:
                        with open(media_path, "rb") as f:
                            files = {"file": (file_name, f, mime_type)}
                            resp = self._session.post(
                                url,
                                headers=headers,
                                data=form_data,
                                files=files,
                                timeout=240,
                            )
                        last_resp = resp
                        if resp.status_code not in (404, 405):
                            return resp
                    return last_resp

                if want_ts:
                    resp = _send_request("verbose_json")
                    if resp is not None and resp.status_code in (400, 422):
                        resp = _send_request("json")
                else:
                    resp = _send_request("json")

                if resp is None:
                    self.request_failed.emit("未找到可用的转写接口地址", ERROR_UNKNOWN)
                    return

                if resp.status_code in (401, 403):
                    self.request_failed.emit("OpenAI 兼容 API Key 无效或无权限，请在设置中检查", ERROR_API_KEY)
                    return

                if resp.status_code != 200:
                    detail = ""
                    try:
                        err_json = resp.json()
                        if isinstance(err_json, dict):
                            err_obj = err_json.get("error")
                            if isinstance(err_obj, dict):
                                detail = str(err_obj.get("message") or "")
                            elif isinstance(err_obj, str):
                                detail = err_obj
                            if not detail:
                                detail = str(err_json.get("detail") or err_json.get("message") or "")
                    except ValueError:
                        pass
                    if not detail:
                        detail = (resp.text or "").strip()[:220] or f"HTTP {resp.status_code}"
                    self.request_failed.emit(
                        f"OpenAI 兼容接口失败: HTTP {resp.status_code} - {detail}",
                        ERROR_UNKNOWN,
                    )
                    return

                raw_text = ""
                segments: List[Dict] = []
                try:
                    res_json = resp.json()
                    if isinstance(res_json, dict):
                        raw_text = (res_json.get("text") or "").strip()
                        if want_ts:
                            segments = self._build_segments_from_openai(res_json)
                    else:
                        raw_text = str(res_json).strip()
                except ValueError:
                    raw_text = (resp.text or "").strip()

                if not raw_text and not segments:
                    self.request_failed.emit("未识别到语音内容", ERROR_MICROPHONE)
                    return

                if want_ts and segments:
                    self.segments_ready.emit(segments)
                    self.request_finished.emit(format_segments_preview(segments))
                else:
                    self.segments_ready.emit([])
                    self.request_finished.emit(raw_text)
            except requests.exceptions.ConnectionError:
                self.request_failed.emit("未联网或无法连接 OpenAI 兼容接口", ERROR_NETWORK)
            except requests.exceptions.Timeout:
                self.request_failed.emit("识别超时，请稍后重试", ERROR_TIMEOUT)
            except Exception as exc:
                self.request_failed.emit(f"OpenAI 兼容接口转写失败: {exc}", ERROR_UNKNOWN)

        threading.Thread(target=_process, daemon=True).start()
