"""
Personal Speech Corpus & LoRA Dataset Manager (个人语音语料库与 LoRA 训练集导出).

Automatically pairs every microphone transcription with its 16kHz mono PCM_16 WAV file
and stores metadata in `<corpus_dir>/records.jsonl` for review, playback, proofreading,
and one-click export into Qwen3-ASR / ms-swift / generic LoRA training datasets.
"""

import csv
import json
import os
import re
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

import soundfile as sf

from config import get_data_dir

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_LATIN_RE = re.compile(r"[A-Za-z]")


class CorpusManager:
    """Manages personal speech-text corpus records and LoRA dataset exports."""

    SUPPORTED_LANGUAGES = ("Chinese", "English", "None")

    def __init__(self, corpus_dir: str = "") -> None:
        self._custom_dir = (corpus_dir or "").strip()
        self.records: List[Dict] = []
        self._ensure_dirs()
        self.load_records()

    def get_corpus_dir(self) -> Path:
        if self._custom_dir:
            return Path(self._custom_dir)
        return get_data_dir() / "corpus"

    def _audio_dir(self) -> Path:
        return self.get_corpus_dir() / "audio"

    def _records_path(self) -> Path:
        return self.get_corpus_dir() / "records.jsonl"

    def _ensure_dirs(self) -> None:
        os.makedirs(self.get_corpus_dir(), exist_ok=True)
        os.makedirs(self._audio_dir(), exist_ok=True)

    def set_corpus_dir(self, corpus_dir: str) -> None:
        new_dir = (corpus_dir or "").strip()
        if new_dir == self._custom_dir:
            return
        self._custom_dir = new_dir
        self._ensure_dirs()
        self.load_records()

    def resolve_audio_path(self, record: Dict) -> Path:
        rel_or_abs = str(record.get("audio") or "").strip()
        if not rel_or_abs:
            return self.get_corpus_dir() / ""
        p = Path(rel_or_abs)
        if p.is_absolute():
            return p
        return self.get_corpus_dir() / p

    @staticmethod
    def detect_language(text: str) -> str:
        s = (text or "").strip()
        if _CJK_RE.search(s):
            return "Chinese"
        if _LATIN_RE.search(s):
            return "English"
        return "None"

    def load_records(self) -> List[Dict]:
        """Load records from `records.jsonl` (returned newest first)."""
        self._ensure_dirs()
        path = self._records_path()
        loaded: List[Dict] = []
        if path.is_file():
            try:
                with open(path, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            rec = json.loads(line)
                            if isinstance(rec, dict) and rec.get("id"):
                                loaded.append(rec)
                        except Exception:
                            continue
            except Exception as exc:
                print(f"[QuickSpeak] 读取语料库失败: {exc}")

        loaded.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
        self.records = loaded
        return self.records

    def _save_all_records(self) -> None:
        """Atomically persist all records (newest first) to `records.jsonl`."""
        self._ensure_dirs()
        path = self._records_path()
        tmp_path = path.with_suffix(".jsonl.tmp")
        with open(tmp_path, "w", encoding="utf-8") as f:
            for rec in self.records:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        os.replace(tmp_path, path)

    def save_record(
        self,
        audio_src_path: str,
        raw_text: str,
        final_text: str,
        source: str,
        engine: str,
    ) -> Optional[Dict]:
        """
        Copy a valid microphone WAV recording into `<corpus_dir>/audio/` and append a metadata record.
        """
        text_clean = (final_text or "").strip()
        if not text_clean:
            return None
        if not audio_src_path or not os.path.isfile(audio_src_path):
            return None
        if os.path.getsize(audio_src_path) <= 44:
            return None

        self._ensure_dirs()

        try:
            info = sf.info(audio_src_path)
            duration_sec = round(float(info.duration), 3)
            sample_rate = int(info.samplerate)
        except Exception:
            duration_sec = 0.0
            sample_rate = 16000

        now = datetime.now()
        rec_id = f"{now.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        rel_audio = f"audio/{rec_id}.wav"
        dst_audio = self.get_corpus_dir() / rel_audio

        try:
            shutil.copy2(audio_src_path, dst_audio)
        except Exception as exc:
            print(f"[QuickSpeak] 复制语料音频失败: {exc}")
            return None

        rec = {
            "id": rec_id,
            "created_at": now.strftime("%Y-%m-%dT%H:%M:%S"),
            "audio": rel_audio,
            "duration_sec": duration_sec,
            "sample_rate": sample_rate,
            "text": text_clean,
            "raw_text": (raw_text or text_clean).strip(),
            "language": self.detect_language(text_clean),
            "source": source or "quick",
            "engine": engine or "Qwen 0.6B",
            "verified": False,
        }

        self.records.insert(0, rec)
        try:
            self._save_all_records()
        except Exception as exc:
            print(f"[QuickSpeak] 写入语料索引失败: {exc}")
            # Roll back in-memory & copied file on persistence failure
            self.records.pop(0)
            if dst_audio.exists():
                try:
                    dst_audio.unlink()
                except OSError:
                    pass
            return None

        return rec

    def update_record(
        self,
        record_id: str,
        text: Optional[str] = None,
        language: Optional[str] = None,
        verified: Optional[bool] = None,
    ) -> bool:
        target = None
        for rec in self.records:
            if rec.get("id") == record_id:
                target = rec
                break
        if target is None:
            return False

        changed = False
        if text is not None:
            clean = str(text).strip()
            if clean and clean != target.get("text"):
                target["text"] = clean
                if language is None:
                    target["language"] = self.detect_language(clean)
                changed = True
        if language is not None:
            lang = str(language).strip() or "None"
            if lang not in self.SUPPORTED_LANGUAGES:
                lang = "None"
            if lang != target.get("language"):
                target["language"] = lang
                changed = True
        if verified is not None:
            v = bool(verified)
            if v != bool(target.get("verified", False)):
                target["verified"] = v
                changed = True

        if changed:
            self._save_all_records()
        return True

    def delete_records(self, record_ids: List[str], delete_audio: bool = True) -> int:
        id_set = {str(rid) for rid in (record_ids or []) if rid}
        if not id_set:
            return 0

        kept: List[Dict] = []
        removed: List[Dict] = []
        for rec in self.records:
            if rec.get("id") in id_set:
                removed.append(rec)
            else:
                kept.append(rec)

        if not removed:
            return 0

        self.records = kept
        self._save_all_records()

        if delete_audio:
            for rec in removed:
                audio_p = self.resolve_audio_path(rec)
                if audio_p.is_file():
                    try:
                        audio_p.unlink()
                    except OSError:
                        pass

        return len(removed)

    def get_stats(self) -> Dict:
        total_dur = 0.0
        verified_cnt = 0
        for rec in self.records:
            try:
                total_dur += float(rec.get("duration_sec") or 0.0)
            except (TypeError, ValueError):
                pass
            if rec.get("verified"):
                verified_cnt += 1
        return {
            "count": len(self.records),
            "verified_count": verified_cnt,
            "total_duration_sec": round(total_dur, 2),
        }

    def export_lora_dataset(
        self,
        export_dir: str,
        fmt: str = "qwen3_asr",
        only_verified: bool = False,
        copy_audio: bool = True,
        split_val: bool = True,
        min_sec: Optional[float] = 0.3,
        max_sec: Optional[float] = None,
    ) -> Dict:
        """
        Export corpus records into LoRA fine-tuning format:
          - "qwen3_asr": Official QwenLM/Qwen3-ASR SFT JSONL (`{"audio": ..., "text": "language X<asr_text>..."}`)
          - "ms_swift":  ms-swift multimodal LoRA JSONL (`{"messages": [...], "audios": [...]}`)
          - "generic":   Generic JSONL + UTF-8-BOM `metadata.csv`
        """
        out_root = Path(export_dir)
        os.makedirs(out_root, exist_ok=True)
        out_audio_dir = out_root / "audio"
        if copy_audio:
            os.makedirs(out_audio_dir, exist_ok=True)

        valid_entries = []
        skipped = 0
        total_dur = 0.0

        # Export in chronological order (oldest -> newest) for clean dataset indexing
        for rec in reversed(self.records):
            if only_verified and not rec.get("verified"):
                skipped += 1
                continue

            text = str(rec.get("text") or "").strip()
            if not text:
                skipped += 1
                continue

            src_audio = self.resolve_audio_path(rec)
            if not src_audio.is_file() or src_audio.stat().st_size <= 44:
                skipped += 1
                continue

            try:
                dur = float(rec.get("duration_sec") or 0.0)
            except (TypeError, ValueError):
                dur = 0.0

            if dur > 0.0:
                if min_sec is not None and dur < min_sec:
                    skipped += 1
                    continue
                if max_sec is not None and max_sec > 0 and dur > max_sec:
                    skipped += 1
                    continue

            if copy_audio:
                dst_audio = out_audio_dir / src_audio.name
                if src_audio.resolve() != dst_audio.resolve():
                    shutil.copy2(src_audio, dst_audio)
                audio_ref = f"audio/{src_audio.name}"
            else:
                audio_ref = src_audio.resolve().as_posix()

            lang = str(rec.get("language") or self.detect_language(text)).strip() or "None"
            if lang not in self.SUPPORTED_LANGUAGES:
                lang = "None"

            if fmt == "qwen3_asr":
                row_obj = {
                    "audio": audio_ref,
                    "text": f"language {lang}<asr_text>{text}",
                }
            elif fmt == "ms_swift":
                row_obj = {
                    "messages": [
                        {
                            "role": "user",
                            "content": "<audio>请将这段语音准确转写为文字。",
                        },
                        {
                            "role": "assistant",
                            "content": text,
                        },
                    ],
                    "audios": [audio_ref],
                }
            else:
                row_obj = {
                    "audio": audio_ref,
                    "text": text,
                    "duration": round(dur, 3),
                    "language": lang,
                    "verified": bool(rec.get("verified", False)),
                }

            valid_entries.append((row_obj, audio_ref, text, dur, lang, bool(rec.get("verified", False))))
            total_dur += dur

        exported_count = len(valid_entries)
        train_objs = []
        val_objs = []

        if split_val and exported_count >= 10:
            # Deterministic 90/10 split (every 10th sample goes to val)
            for idx, item in enumerate(valid_entries):
                if idx % 10 == 9:
                    val_objs.append(item[0])
                else:
                    train_objs.append(item[0])
        else:
            train_objs = [item[0] for item in valid_entries]

        all_objs = [item[0] for item in valid_entries]

        def _write_jsonl(path: Path, rows: List[Dict]):
            with open(path, "w", encoding="utf-8") as f:
                for r in rows:
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")

        if fmt == "generic":
            _write_jsonl(out_root / "metadata.jsonl", all_objs)
            if split_val and val_objs:
                _write_jsonl(out_root / "train.jsonl", train_objs)
                _write_jsonl(out_root / "val.jsonl", val_objs)
            with open(out_root / "metadata.csv", "w", encoding="utf-8-sig", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(["audio", "text", "duration_sec", "language", "verified"])
                for _obj, audio_ref, text, dur, lang, verified in valid_entries:
                    writer.writerow([audio_ref, text, f"{dur:.3f}", lang, str(verified).lower()])
        else:
            _write_jsonl(out_root / "all.jsonl", all_objs)
            _write_jsonl(out_root / "train.jsonl", train_objs)
            if val_objs:
                _write_jsonl(out_root / "val.jsonl", val_objs)

        readme_text = self._build_export_readme(
            fmt=fmt,
            exported=exported_count,
            train_cnt=len(train_objs),
            val_cnt=len(val_objs),
            skipped=skipped,
            total_dur=total_dur,
            copy_audio=copy_audio,
        )
        (out_root / "DATASET_README.txt").write_text(readme_text, encoding="utf-8")

        return {
            "exported": exported_count,
            "train": len(train_objs),
            "val": len(val_objs),
            "skipped": skipped,
            "total_duration_sec": round(total_dur, 2),
            "output_dir": str(out_root),
            "format": fmt,
        }

    @staticmethod
    def _build_export_readme(
        fmt: str,
        exported: int,
        train_cnt: int,
        val_cnt: int,
        skipped: int,
        total_dur: float,
        copy_audio: bool,
    ) -> str:
        mins, secs = divmod(int(total_dur), 60)
        lines = [
            "QuickSpeak 个人语音语料库导出说明",
            "================================",
            f"导出格式: {fmt}",
            f"有效样本: {exported} 条 (训练集 {train_cnt} / 验证集 {val_cnt} / 跳过 {skipped})",
            f"音频总时长: {mins}分{secs}秒 ({total_dur:.1f}s)，采样率 16000Hz 单声道 PCM_16 WAV",
            f"音频路径模式: {'相对路径 (已复制到 audio/)' if copy_audio else '本地绝对路径'}",
            "",
        ]
        if fmt == "qwen3_asr":
            lines.extend([
                "【Qwen3-ASR 官方微调脚本接入示例】",
                "数据格式: {\"audio\": \"audio/xxx.wav\", \"text\": \"language Chinese<asr_text>...\"}",
                "参考命令 (QwenLM/Qwen3-ASR/finetuning/qwen3_asr_sft.py):",
                "  python qwen3_asr_sft.py \\",
                "    --model_path Qwen/Qwen3-ASR-0.6B \\",
                "    --train_file train.jsonl \\",
                "    --eval_file val.jsonl",
                "",
            ])
        elif fmt == "ms_swift":
            lines.extend([
                "【ms-swift LoRA 微调参考命令】",
                "  swift sft \\",
                "    --model Qwen/Qwen3-ASR-0.6B \\",
                "    --train_type lora \\",
                "    --dataset train.jsonl \\",
                "    --val_dataset val.jsonl \\",
                "    --lora_rank 16 --lora_alpha 32",
                "",
            ])
        else:
            lines.extend([
                "【通用格式说明】",
                "已同时生成 metadata.jsonl 与 metadata.csv (UTF-8 BOM)，可直接用于 HuggingFace datasets / LLaMA-Factory / FunASR。",
                "",
            ])
        return "\n".join(lines)
