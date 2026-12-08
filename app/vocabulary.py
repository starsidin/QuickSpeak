"""
Personal Glossary & Knowledge Base Manager (个人词库与知识库).

Two-layer accuracy enhancement with zero extra VRAM:
  1. Recognition-time context injection:
     - Qwen3-ASR native `context` system prompt
     - Doubao cloud API `corpus.hotwords`
  2. Post-recognition deterministic replacement table (wrong -> standard)
"""

import csv
import json
import os
import re
from pathlib import Path
from typing import Dict, List, Tuple

from config import get_data_dir

DEFAULT_VOCABULARY = {
    "enabled": True,
    "prompt_note": "",
    "terms": [],          # List[str], e.g. ["PySide6", "FastAPI", "Qwen3-ASR"]
    "replacements": [],   # List[{"wrong": str, "right": str}]
}


def get_vocabulary_path() -> Path:
    return get_data_dir() / "vocabulary.json"


class VocabularyManager:
    def __init__(self) -> None:
        self.data: Dict = dict(DEFAULT_VOCABULARY)
        self.load()

    def load(self) -> Dict:
        path = get_vocabulary_path()
        if path.exists():
            try:
                with open(path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    merged = dict(DEFAULT_VOCABULARY)
                    merged.update(raw)
                    # Normalize structures
                    merged["enabled"] = bool(merged.get("enabled", True))
                    merged["prompt_note"] = str(merged.get("prompt_note") or "").strip()
                    merged["terms"] = self._dedupe_terms(merged.get("terms") or [])
                    merged["replacements"] = self._normalize_replacements(merged.get("replacements") or [])
                    self.data = merged
                    return self.data
            except Exception as exc:
                print(f"[QuickSpeak] 读取词库失败: {exc}")

        self.data = {
            "enabled": True,
            "prompt_note": "",
            "terms": [],
            "replacements": [],
        }
        return self.data

    def save(self) -> None:
        path = get_vocabulary_path()
        self.data["terms"] = self._dedupe_terms(self.data.get("terms") or [])
        self.data["replacements"] = self._normalize_replacements(self.data.get("replacements") or [])
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)

    @staticmethod
    def _dedupe_terms(terms: List[str]) -> List[str]:
        seen = set()
        out = []
        for t in terms:
            clean = str(t).strip()
            if not clean:
                continue
            key = clean.lower()
            if key not in seen:
                seen.add(key)
                out.append(clean)
        return out

    @staticmethod
    def _normalize_replacements(items: List[Dict]) -> List[Dict[str, str]]:
        seen = set()
        out = []
        for item in items:
            if not isinstance(item, dict):
                continue
            wrong = str(item.get("wrong") or "").strip()
            right = str(item.get("right") or "").strip()
            if not wrong or not right or wrong == right:
                continue
            key = wrong.lower()
            if key not in seen:
                seen.add(key)
                out.append({"wrong": wrong, "right": right})
        return out

    @property
    def enabled(self) -> bool:
        return bool(self.data.get("enabled", True))

    def set_enabled(self, enabled: bool) -> None:
        self.data["enabled"] = bool(enabled)
        self.save()

    def get_counts(self) -> Tuple[int, int]:
        return len(self.data.get("terms", [])), len(self.data.get("replacements", []))

    def add_terms_from_text(self, raw_text: str) -> int:
        """Split comma/newline/semicolon separated text into clean terms."""
        tokens = re.split(r"[\r\n,，;；、]+", raw_text or "")
        before = len(self.data["terms"])
        cleaned = []
        for tok in tokens:
            t = tok.strip().lstrip("-*•# ").strip()
            if t and len(t) <= 64:
                cleaned.append(t)
        self.data["terms"] = self._dedupe_terms(self.data["terms"] + cleaned)
        self.save()
        return len(self.data["terms"]) - before

    def add_replacement(self, wrong: str, right: str) -> bool:
        w = (wrong or "").strip()
        r = (right or "").strip()
        if not w or not r or w == r:
            return False
        existing = [x for x in self.data["replacements"] if x["wrong"].lower() != w.lower()]
        existing.append({"wrong": w, "right": r})
        self.data["replacements"] = existing
        self.save()
        return True

    def import_from_file(self, file_path: str) -> Tuple[int, int]:
        """
        Import terms & replacement rules from .txt, .md, or .csv.
        Lines like `错词 -> 标准词`, `错词 => 标准词`, `错词=标准词`, or 2-column CSV
        are imported as replacements (and the right-hand side is also added to terms).
        """
        if not file_path or not os.path.isfile(file_path):
            return 0, 0

        ext = os.path.splitext(file_path)[1].lower()
        new_terms: List[str] = []
        new_repls: List[Dict[str, str]] = []

        if ext == ".csv":
            with open(file_path, "r", encoding="utf-8-sig", newline="") as f:
                reader = csv.reader(f)
                for row in reader:
                    cols = [c.strip() for c in row if c.strip()]
                    if not cols:
                        continue
                    # Skip common header row
                    if cols[0].lower() in ("term", "word", "wrong", "词条", "错词", "专业名词"):
                        continue
                    if len(cols) >= 2:
                        new_repls.append({"wrong": cols[0], "right": cols[1]})
                        new_terms.append(cols[1])
                    else:
                        new_terms.append(cols[0])
        else:
            with open(file_path, "r", encoding="utf-8-sig") as f:
                for line in f:
                    s = line.strip()
                    if not s or s.startswith("#") or s.startswith("//"):
                        continue
                    s = s.lstrip("-*• ").strip()
                    match = re.split(r"\s*(?:->|=>|→|=|\t)\s*", s, maxsplit=1)
                    if len(match) == 2 and match[0].strip() and match[1].strip():
                        w, r = match[0].strip(), match[1].strip()
                        new_repls.append({"wrong": w, "right": r})
                        new_terms.append(r)
                    else:
                        for tok in re.split(r"[,，;；、]+", s):
                            t = tok.strip()
                            if t and len(t) <= 64:
                                new_terms.append(t)

        before_t, before_r = self.get_counts()
        self.data["terms"] = self._dedupe_terms(self.data["terms"] + new_terms)
        self.data["replacements"] = self._normalize_replacements(self.data["replacements"] + new_repls)
        self.save()
        after_t, after_r = self.get_counts()
        return after_t - before_t, after_r - before_r

    def build_asr_context(self, max_terms: int = 150) -> str:
        """Build compact context prompt for Qwen3-ASR native context biasing."""
        if not self.enabled:
            return ""
        parts: List[str] = []
        note = (self.data.get("prompt_note") or "").strip()
        if note:
            parts.append(note)
        terms = (self.data.get("terms") or [])[:max_terms]
        if terms:
            parts.append("常用专业名词与热词：" + "、".join(terms))
        return "\n".join(parts).strip()

    def get_hotwords(self, max_terms: int = 100) -> List[str]:
        if not self.enabled:
            return []
        return list((self.data.get("terms") or [])[:max_terms])

    def apply_post_correction(self, text: str) -> str:
        """Apply deterministic post-ASR replacement rules in <1ms."""
        if not self.enabled or not text:
            return text
        repls = self.data.get("replacements") or []
        if not repls:
            return text

        result = text
        # Apply longer patterns first to avoid partial shadowing
        for item in sorted(repls, key=lambda x: len(x["wrong"]), reverse=True):
            wrong = item["wrong"]
            right = item["right"]
            if not wrong:
                continue
            # Case-insensitive replacement for ASCII words; exact for CJK
            if wrong.isascii():
                pattern = re.compile(re.escape(wrong), re.IGNORECASE)
                result = pattern.sub(right, result)
            else:
                result = result.replace(wrong, right)
        return result
