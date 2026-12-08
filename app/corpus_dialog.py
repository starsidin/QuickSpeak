"""
Personal Speech Corpus & LoRA Dataset Dialog (语音语料库与 LoRA 训练集导出).
"""

import os
import sys
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from corpus_manager import CorpusManager


class CorpusDialog(QDialog):
    """Manage recorded speech-text pairs, play audio, proofread text, and export LoRA datasets."""

    COL_VERIFIED = 0
    COL_TIME = 1
    COL_DURATION = 2
    COL_LANG = 3
    COL_TEXT = 4
    COL_SOURCE = 5

    def __init__(
        self,
        corpus_mgr: CorpusManager,
        auto_save_enabled: bool = True,
        on_toggle_auto_save: Optional[Callable[[bool], None]] = None,
        parent=None,
    ):
        super().__init__(parent)
        self.corpus = corpus_mgr
        self._auto_save_enabled = bool(auto_save_enabled)
        self._on_toggle_auto_save = on_toggle_auto_save
        self._populating = False
        self._is_playing = False

        self.setWindowTitle("语音语料库与 LoRA 训练导出")
        self.setWindowFlags(self.windowFlags() | Qt.WindowStaysOnTopHint)
        self.setMinimumSize(820, 600)
        self.setStyleSheet(
            """
            QDialog {
                background-color: #f8fafc;
                font-family: 'Segoe UI', 'Microsoft YaHei UI', sans-serif;
            }
            QGroupBox {
                font-weight: 600;
                font-size: 12px;
                color: #1e293b;
                border: 1px solid #e2e8f0;
                border-radius: 10px;
                margin-top: 10px;
                padding: 14px 12px 10px 12px;
                background-color: #ffffff;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 12px;
                padding: 0 6px;
            }
            QLabel { color: #334155; font-size: 12px; }
            QLineEdit, QComboBox {
                background-color: #ffffff;
                color: #0f172a;
                border: 1px solid #cbd5e1;
                border-radius: 6px;
                padding: 6px 10px;
                font-size: 12px;
            }
            QPushButton {
                background-color: #2563eb;
                color: #ffffff;
                border: none;
                padding: 6px 14px;
                border-radius: 7px;
                font-weight: 600;
                font-size: 12px;
            }
            QPushButton:hover { background-color: #1d4ed8; }
            QPushButton:disabled { background-color: #cbd5e1; color: #94a3b8; }
            QPushButton[secondary="true"] {
                background-color: #f1f5f9;
                color: #334155;
                border: 1px solid #cbd5e1;
            }
            QPushButton[secondary="true"]:hover { background-color: #e2e8f0; }
            QPushButton[success="true"] {
                background-color: #10b981;
                color: #ffffff;
            }
            QPushButton[success="true"]:hover { background-color: #059669; }
            QPushButton[danger="true"] {
                background-color: #fee2e2;
                color: #dc2626;
                border: 1px solid #fecaca;
            }
            QPushButton[danger="true"]:hover { background-color: #fecaca; }
            QTableWidget {
                background-color: #ffffff;
                border: 1px solid #e2e8f0;
                border-radius: 8px;
                font-size: 12px;
                color: #0f172a;
                gridline-color: #f1f5f9;
            }
            QTableWidget::item:selected {
                background-color: #eff6ff;
                color: #0f172a;
            }
            QHeaderView::section {
                background-color: #f1f5f9;
                color: #475569;
                padding: 6px 8px;
                border: none;
                border-bottom: 1px solid #e2e8f0;
                font-weight: 600;
                font-size: 12px;
            }
            QCheckBox { color: #334155; font-size: 12px; spacing: 6px; }
            """
        )

        self._build_ui()
        self.corpus.load_records()
        self._refresh_table()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        # ---- 顶部统计与开关栏 ----
        top_row = QHBoxLayout()
        self.lbl_stats = QLabel("")
        self.lbl_stats.setStyleSheet("font-size: 13px; font-weight: 700; color: #0f172a;")
        top_row.addWidget(self.lbl_stats)
        top_row.addStretch()

        self.chk_auto_save = QCheckBox("自动保存每次录音语料")
        self.chk_auto_save.setChecked(self._auto_save_enabled)
        self.chk_auto_save.toggled.connect(self._handle_auto_save_toggled)
        top_row.addWidget(self.chk_auto_save)

        btn_open_dir = QPushButton("打开语料目录")
        btn_open_dir.setProperty("secondary", True)
        btn_open_dir.clicked.connect(self._open_corpus_dir)
        top_row.addWidget(btn_open_dir)
        layout.addLayout(top_row)

        # ---- 搜索与筛选行 ----
        filter_row = QHBoxLayout()
        self.txt_search = QLineEdit()
        self.txt_search.setPlaceholderText("搜索转写文本关键字...")
        self.txt_search.textChanged.connect(self._refresh_table)
        filter_row.addWidget(self.txt_search, 1)

        self.combo_filter = QComboBox()
        self.combo_filter.addItem("全部语料", "all")
        self.combo_filter.addItem("仅已校对", "verified")
        self.combo_filter.addItem("待校对", "unverified")
        self.combo_filter.currentIndexChanged.connect(self._refresh_table)
        filter_row.addWidget(self.combo_filter)
        layout.addLayout(filter_row)

        # ---- 语料列表表格 ----
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["校对", "录制时间", "时长", "语言", "转写文本（双击可校对修改）", "来源"]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(32)

        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(self.COL_VERIFIED, QHeaderView.Fixed)
        hdr.resizeSection(self.COL_VERIFIED, 52)
        hdr.setSectionResizeMode(self.COL_TIME, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(self.COL_DURATION, QHeaderView.Fixed)
        hdr.resizeSection(self.COL_DURATION, 64)
        hdr.setSectionResizeMode(self.COL_LANG, QHeaderView.Fixed)
        hdr.resizeSection(self.COL_LANG, 92)
        hdr.setSectionResizeMode(self.COL_TEXT, QHeaderView.Stretch)
        hdr.setSectionResizeMode(self.COL_SOURCE, QHeaderView.ResizeToContents)

        self.table.itemChanged.connect(self._on_table_item_changed)
        layout.addWidget(self.table, 1)

        # ---- 播放与行操作栏 ----
        action_row = QHBoxLayout()
        self.btn_play = QPushButton("▶ 试听音频")
        self.btn_play.setProperty("secondary", True)
        self.btn_play.clicked.connect(self._on_play_selected)
        action_row.addWidget(self.btn_play)

        self.btn_stop_play = QPushButton("⏹ 停止播放")
        self.btn_stop_play.setProperty("secondary", True)
        self.btn_stop_play.clicked.connect(self._stop_playback)
        action_row.addWidget(self.btn_stop_play)

        btn_mark_verified = QPushButton("✓ 批量标记已校对")
        btn_mark_verified.setProperty("secondary", True)
        btn_mark_verified.clicked.connect(self._on_mark_selected_verified)
        action_row.addWidget(btn_mark_verified)

        btn_delete = QPushButton("删除选中")
        btn_delete.setProperty("danger", True)
        btn_delete.clicked.connect(self._on_delete_selected)
        action_row.addWidget(btn_delete)

        action_row.addStretch()
        self.lbl_play_status = QLabel("提示：双击表格文本修改后会自动标记为「已校对」")
        self.lbl_play_status.setStyleSheet("color: #64748b; font-size: 11px;")
        action_row.addWidget(self.lbl_play_status)
        layout.addLayout(action_row)

        # ---- LoRA 训练集导出卡片 ----
        export_group = QGroupBox("导出 LoRA 训练集")
        eg_layout = QVBoxLayout(export_group)
        eg_layout.setSpacing(8)

        row_fmt = QHBoxLayout()
        row_fmt.addWidget(QLabel("导出格式："))
        self.combo_export_fmt = QComboBox()
        self.combo_export_fmt.addItem("Qwen3-ASR 官方 SFT/LoRA JSONL（推荐）", "qwen3_asr")
        self.combo_export_fmt.addItem("ms-swift 多模态 LoRA JSONL", "ms_swift")
        self.combo_export_fmt.addItem("通用 JSONL + CSV 清单", "generic")
        row_fmt.addWidget(self.combo_export_fmt, 1)

        btn_export = QPushButton("导出 LoRA 训练集...")
        btn_export.setProperty("success", True)
        btn_export.clicked.connect(self._on_export_lora)
        row_fmt.addWidget(btn_export)
        eg_layout.addLayout(row_fmt)

        row_opts = QHBoxLayout()
        self.chk_copy_audio = QCheckBox("复制音频到导出目录（相对路径，可直接迁移训练）")
        self.chk_copy_audio.setChecked(True)
        row_opts.addWidget(self.chk_copy_audio)

        self.chk_only_verified = QCheckBox("仅导出已校对样本")
        self.chk_only_verified.setChecked(False)
        row_opts.addWidget(self.chk_only_verified)

        self.chk_split_val = QCheckBox("自动按 9:1 拆分 train/val")
        self.chk_split_val.setChecked(True)
        row_opts.addWidget(self.chk_split_val)

        self.chk_limit_30s = QCheckBox("仅导出 ≤30s 短音频")
        self.chk_limit_30s.setChecked(False)
        row_opts.addWidget(self.chk_limit_30s)
        row_opts.addStretch()
        eg_layout.addLayout(row_opts)

        layout.addWidget(export_group)

        # ---- 底部关闭按钮 ----
        bottom_row = QHBoxLayout()
        bottom_row.addStretch()
        btn_close = QPushButton("关闭")
        btn_close.setProperty("secondary", True)
        btn_close.clicked.connect(self.accept)
        bottom_row.addWidget(btn_close)
        layout.addLayout(bottom_row)

    def _handle_auto_save_toggled(self, checked: bool):
        self._auto_save_enabled = bool(checked)
        if callable(self._on_toggle_auto_save):
            self._on_toggle_auto_save(bool(checked))

    def _open_corpus_dir(self):
        target = str(self.corpus.get_corpus_dir())
        os.makedirs(target, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(target)
        else:
            QDesktopServices.openUrl(QUrl.fromLocalFile(target))

    def _refresh_stats(self):
        st = self.corpus.get_stats()
        total_sec = int(st["total_duration_sec"])
        mins, secs = divmod(total_sec, 60)
        self.lbl_stats.setText(
            f"共 {st['count']} 条语料 · 总时长 {mins:02d}:{secs:02d} · 已校对 {st['verified_count']} 条"
        )

    def _refresh_table(self):
        self._populating = True
        try:
            kw = self.txt_search.text().strip().lower()
            flt = self.combo_filter.currentData() or "all"

            filtered = []
            for rec in self.corpus.records:
                if flt == "verified" and not rec.get("verified"):
                    continue
                if flt == "unverified" and rec.get("verified"):
                    continue
                if kw and kw not in str(rec.get("text") or "").lower():
                    continue
                filtered.append(rec)

            self.table.setRowCount(len(filtered))
            for row, rec in enumerate(filtered):
                rec_id = rec.get("id", "")

                # Col 0: Verified checkbox
                chk_item = QTableWidgetItem()
                chk_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
                chk_item.setCheckState(Qt.Checked if rec.get("verified") else Qt.Unchecked)
                chk_item.setData(Qt.UserRole, rec_id)
                self.table.setItem(row, self.COL_VERIFIED, chk_item)

                # Col 1: Created time
                ts_str = str(rec.get("created_at") or "").replace("T", " ")
                time_item = QTableWidgetItem(ts_str)
                time_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                self.table.setItem(row, self.COL_TIME, time_item)

                # Col 2: Duration
                dur = float(rec.get("duration_sec") or 0.0)
                dur_item = QTableWidgetItem(f"{dur:.1f}s")
                dur_item.setTextAlignment(Qt.AlignCenter)
                dur_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                self.table.setItem(row, self.COL_DURATION, dur_item)

                # Col 3: Language dropdown
                lang_combo = QComboBox()
                lang_combo.addItems(list(CorpusManager.SUPPORTED_LANGUAGES))
                cur_lang = rec.get("language") or "Chinese"
                idx = lang_combo.findText(cur_lang)
                lang_combo.setCurrentIndex(idx if idx >= 0 else 0)
                lang_combo.currentTextChanged.connect(
                    lambda val, rid=rec_id: self._on_language_changed(rid, val)
                )
                self.table.setCellWidget(row, self.COL_LANG, lang_combo)

                # Col 4: Text (editable)
                text_item = QTableWidgetItem(str(rec.get("text") or ""))
                text_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsEditable)
                text_item.setData(Qt.UserRole, rec_id)
                self.table.setItem(row, self.COL_TEXT, text_item)

                # Col 5: Source + Engine
                src_label = "快捷" if rec.get("source") == "quick" else "工作台"
                eng_label = str(rec.get("engine") or "")
                src_item = QTableWidgetItem(f"{src_label} · {eng_label}" if eng_label else src_label)
                src_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                self.table.setItem(row, self.COL_SOURCE, src_item)
        finally:
            self._populating = False
        self._refresh_stats()

    def _on_language_changed(self, rec_id: str, new_lang: str):
        if self._populating:
            return
        self.corpus.update_record(rec_id, language=new_lang)

    def _on_table_item_changed(self, item: QTableWidgetItem):
        if self._populating:
            return
        row = item.row()
        col = item.column()
        chk_item = self.table.item(row, self.COL_VERIFIED)
        if not chk_item:
            return
        rec_id = chk_item.data(Qt.UserRole)
        if not rec_id:
            return

        if col == self.COL_VERIFIED:
            verified = item.checkState() == Qt.Checked
            self.corpus.update_record(rec_id, verified=verified)
            self._refresh_stats()
        elif col == self.COL_TEXT:
            new_text = item.text().strip()
            if not new_text:
                # Revert empty text edit
                for rec in self.corpus.records:
                    if rec.get("id") == rec_id:
                        self._populating = True
                        item.setText(str(rec.get("text") or ""))
                        self._populating = False
                        break
                return
            self.corpus.update_record(rec_id, text=new_text, verified=True)
            self._populating = True
            chk_item.setCheckState(Qt.Checked)
            self._populating = False
            self._refresh_stats()

    def _selected_record_ids(self):
        rows = sorted({idx.row() for idx in self.table.selectedIndexes()})
        ids = []
        for r in rows:
            item = self.table.item(r, self.COL_VERIFIED)
            if item and item.data(Qt.UserRole):
                ids.append(item.data(Qt.UserRole))
        return ids

    def _get_record_by_id(self, rec_id: str):
        for rec in self.corpus.records:
            if rec.get("id") == rec_id:
                return rec
        return None

    def _stop_playback(self):
        try:
            import sounddevice as sd

            sd.stop()
        except Exception:
            pass
        if self._is_playing:
            self._is_playing = False
            self.lbl_play_status.setText("已停止播放")

    def _on_play_selected(self):
        ids = self._selected_record_ids()
        if not ids:
            QMessageBox.information(self, "提示", "请先在列表中选中一条语料再试听。")
            return
        rec = self._get_record_by_id(ids[0])
        if not rec:
            return

        audio_path = self.corpus.resolve_audio_path(rec)
        if not audio_path.is_file():
            QMessageBox.warning(self, "文件缺失", f"找不到音频文件：{audio_path}")
            return

        self._stop_playback()
        try:
            import sounddevice as sd
            import soundfile as sf

            data, sr = sf.read(str(audio_path), dtype="float32")
            sd.play(data, sr)
            self._is_playing = True
            self.lbl_play_status.setText(f"正在播放：{audio_path.name} ({rec.get('duration_sec', 0)}s)")
        except Exception as exc:
            QMessageBox.warning(self, "播放失败", f"无法播放音频：{exc}")

    def _on_mark_selected_verified(self):
        ids = self._selected_record_ids()
        if not ids:
            return
        for rid in ids:
            self.corpus.update_record(rid, verified=True)
        self._refresh_table()

    def _on_delete_selected(self):
        ids = self._selected_record_ids()
        if not ids:
            return
        reply = QMessageBox.question(
            self,
            "删除语料",
            f"确定删除选中的 {len(ids)} 条语料及其本地 WAV 音频文件吗？此操作不可撤销。",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return
        self._stop_playback()
        self.corpus.delete_records(ids, delete_audio=True)
        self._refresh_table()

    def _on_export_lora(self):
        if not self.corpus.records:
            QMessageBox.information(self, "暂无语料", "当前还没有已保存的语音语料，请先录制并识别几条语音。")
            return

        default_dir = str(Path(self.corpus.get_corpus_dir()).parent / "lora_dataset")
        export_dir = QFileDialog.getExistingDirectory(
            self,
            "选择 LoRA 训练集导出目录",
            str(Path(default_dir).parent),
        )
        if not export_dir:
            return

        fmt = self.combo_export_fmt.currentData() or "qwen3_asr"
        only_verified = self.chk_only_verified.isChecked()
        copy_audio = self.chk_copy_audio.isChecked()
        split_val = self.chk_split_val.isChecked()
        max_sec = 30.0 if self.chk_limit_30s.isChecked() else None

        try:
            summary = self.corpus.export_lora_dataset(
                export_dir=export_dir,
                fmt=fmt,
                only_verified=only_verified,
                copy_audio=copy_audio,
                split_val=split_val,
                max_sec=max_sec,
            )
        except Exception as exc:
            QMessageBox.warning(self, "导出失败", f"导出 LoRA 训练集失败：{exc}")
            return

        if summary["exported"] == 0:
            QMessageBox.warning(
                self,
                "无可导出样本",
                f"没有符合条件的样本（已跳过 {summary['skipped']} 条）。\n"
                "提示：如果勾选了“仅导出已校对样本”，请先在列表勾选校对后再导出。",
            )
            return

        mins, secs = divmod(int(summary["total_duration_sec"]), 60)
        QMessageBox.information(
            self,
            "导出成功",
            f"已成功导出 {summary['exported']} 条 LoRA 训练语料！\n"
            f"• 训练集：{summary['train']} 条 | 验证集：{summary['val']} 条（跳过 {summary['skipped']} 条）\n"
            f"• 总时长：{mins} 分 {secs} 秒\n"
            f"• 导出目录：{summary['output_dir']}\n\n"
            "目录内已附带 DATASET_README.txt 训练命令示例。",
        )

    def reject(self):
        self._stop_playback()
        super().reject()

    def accept(self):
        self._stop_playback()
        super().accept()

    def closeEvent(self, event):
        self._stop_playback()
        super().closeEvent(event)
