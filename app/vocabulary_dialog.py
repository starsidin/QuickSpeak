"""
Personal Glossary & Knowledge Base Dialog (个人词库与知识库管理).
"""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from vocabulary import VocabularyManager


class VocabularyDialog(QDialog):
    def __init__(self, vocab: VocabularyManager, parent=None):
        super().__init__(parent)
        self.vocab = vocab
        self.setWindowTitle("个人词库与知识库")
        self.setWindowFlags(self.windowFlags() | Qt.WindowStaysOnTopHint)
        self.setMinimumSize(580, 520)
        self.setStyleSheet(
            """
            QDialog {
                background-color: #f8fafc;
                font-family: 'Segoe UI', 'Microsoft YaHei UI', sans-serif;
            }
            QTabWidget::pane {
                border: 1px solid #e2e8f0;
                background-color: #ffffff;
                border-radius: 10px;
                top: -1px;
            }
            QTabBar::tab {
                background-color: #eef2f7;
                color: #475569;
                padding: 8px 18px;
                border-top-left-radius: 8px;
                border-top-right-radius: 8px;
                margin-right: 4px;
                font-weight: 600;
                font-size: 12px;
            }
            QTabBar::tab:selected {
                background-color: #ffffff;
                color: #2563eb;
                border: 1px solid #e2e8f0;
                border-bottom: 1px solid #ffffff;
            }
            QLabel { color: #334155; font-size: 12px; }
            QLineEdit, QTextEdit {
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
            QPushButton[secondary="true"] {
                background-color: #f1f5f9;
                color: #334155;
                border: 1px solid #cbd5e1;
            }
            QPushButton[secondary="true"]:hover { background-color: #e2e8f0; }
            QPushButton[danger="true"] {
                background-color: #fee2e2;
                color: #dc2626;
                border: 1px solid #fecaca;
            }
            QPushButton[danger="true"]:hover { background-color: #fecaca; }
            QListWidget, QTableWidget {
                background-color: #fcfdff;
                border: 1px solid #e2e8f0;
                border-radius: 8px;
                font-size: 12px;
                color: #0f172a;
            }
            """
        )

        self._build_ui()
        self._refresh_all()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        top_bar = QHBoxLayout()
        self.chk_enabled = QCheckBox("启用词库与知识库增强（自动注入千问上下文与豆包热词 + 纠错替换）")
        self.chk_enabled.setChecked(self.vocab.enabled)
        self.chk_enabled.toggled.connect(self._on_toggle_enabled)
        top_bar.addWidget(self.chk_enabled, 1)

        btn_import = QPushButton("导入文件 (.txt/.md/.csv)")
        btn_import.setProperty("secondary", True)
        btn_import.clicked.connect(self._on_import_file)
        top_bar.addWidget(btn_import)
        layout.addLayout(top_bar)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_terms_tab(), "专业名词 / 常用词")
        self.tabs.addTab(self._build_replacements_tab(), "易错词自动替换")
        layout.addWidget(self.tabs, 1)

        bottom = QHBoxLayout()
        self.lbl_summary = QLabel("")
        self.lbl_summary.setStyleSheet("color: #64748b; font-size: 11px;")
        bottom.addWidget(self.lbl_summary)
        bottom.addStretch()

        btn_close = QPushButton("完成")
        btn_close.clicked.connect(self._on_finish)
        bottom.addWidget(btn_close)
        layout.addLayout(bottom)

    def _build_terms_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        hint = QLabel(
            "添加你的常用专业名词、英文缩写、项目名或人名（支持逗号/换行批量粘贴）。"
            "千问 Qwen3-ASR 会在识别阶段直接参考这些词，显著提升中英混输准确率。"
        )
        hint.setStyleSheet("color: #64748b; font-size: 11px;")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        add_row = QHBoxLayout()
        self.txt_new_terms = QLineEdit()
        self.txt_new_terms.setPlaceholderText("例如：PySide6, FastAPI, Qwen3-ASR, Kubernetes, 张三")
        self.txt_new_terms.returnPressed.connect(self._on_add_terms)
        add_row.addWidget(self.txt_new_terms, 1)

        btn_add = QPushButton("添加词条")
        btn_add.clicked.connect(self._on_add_terms)
        add_row.addWidget(btn_add)
        layout.addLayout(add_row)

        self.list_terms = QListWidget()
        self.list_terms.setSelectionMode(QListWidget.ExtendedSelection)
        layout.addWidget(self.list_terms, 1)

        action_row = QHBoxLayout()
        btn_del = QPushButton("删除选中")
        btn_del.setProperty("secondary", True)
        btn_del.clicked.connect(self._on_delete_selected_terms)
        action_row.addWidget(btn_del)

        btn_clear = QPushButton("清空词条")
        btn_clear.setProperty("danger", True)
        btn_clear.clicked.connect(self._on_clear_terms)
        action_row.addWidget(btn_clear)
        action_row.addStretch()
        layout.addLayout(action_row)

        # 可选领域说明（如“医疗放射科 / 前端 React / 量化金融”）
        note_lbl = QLabel("领域背景提示（可选，一句话告诉模型你常聊什么领域）：")
        note_lbl.setStyleSheet("font-weight: 600; color: #334155;")
        layout.addWidget(note_lbl)

        self.txt_prompt_note = QTextEdit()
        self.txt_prompt_note.setFixedHeight(54)
        self.txt_prompt_note.setPlaceholderText("例如：日常内容涉及 Python 后端开发、AI 模型部署与中英文技术术语。")
        self.txt_prompt_note.setPlainText(self.vocab.data.get("prompt_note", ""))
        layout.addWidget(self.txt_prompt_note)

        return page

    def _build_replacements_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        hint = QLabel(
            "对模型反复识别错的专有名词设置确定性替换（识别后 0 延迟生效，本地与豆包均有效）。"
        )
        hint.setStyleSheet("color: #64748b; font-size: 11px;")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        add_row = QHBoxLayout()
        self.txt_wrong = QLineEdit()
        self.txt_wrong.setPlaceholderText("易错写法（如：派塞德）")
        add_row.addWidget(self.txt_wrong, 1)

        add_row.addWidget(QLabel("→"))

        self.txt_right = QLineEdit()
        self.txt_right.setPlaceholderText("正确写法（如：PySide6）")
        self.txt_right.returnPressed.connect(self._on_add_replacement)
        add_row.addWidget(self.txt_right, 1)

        btn_add = QPushButton("添加规则")
        btn_add.clicked.connect(self._on_add_replacement)
        add_row.addWidget(btn_add)
        layout.addLayout(add_row)

        self.table_repls = QTableWidget(0, 2)
        self.table_repls.setHorizontalHeaderLabels(["识别出的易错词", "自动替换为"])
        self.table_repls.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table_repls.setSelectionBehavior(QTableWidget.SelectRows)
        self.table_repls.setEditTriggers(QTableWidget.NoEditTriggers)
        layout.addWidget(self.table_repls, 1)

        btn_row = QHBoxLayout()
        btn_del = QPushButton("删除选中规则")
        btn_del.setProperty("secondary", True)
        btn_del.clicked.connect(self._on_delete_selected_repl)
        btn_row.addWidget(btn_del)
        btn_row.addStretch()
        layout.addLayout(btn_row)

        return page

    def _refresh_all(self):
        self.list_terms.clear()
        for t in self.vocab.data.get("terms", []):
            self.list_terms.addItem(t)

        repls = self.vocab.data.get("replacements", [])
        self.table_repls.setRowCount(len(repls))
        for row, item in enumerate(repls):
            self.table_repls.setItem(row, 0, QTableWidgetItem(item["wrong"]))
            self.table_repls.setItem(row, 1, QTableWidgetItem(item["right"]))

        t_cnt, r_cnt = self.vocab.get_counts()
        self.lbl_summary.setText(f"当前共 {t_cnt} 个常用专业词 · {r_cnt} 条自动替换规则")

    def _on_toggle_enabled(self, checked: bool):
        self.vocab.set_enabled(checked)

    def _on_add_terms(self):
        raw = self.txt_new_terms.text().strip()
        if not raw:
            return
        self.vocab.add_terms_from_text(raw)
        self.txt_new_terms.clear()
        self._refresh_all()

    def _on_delete_selected_terms(self):
        selected = {item.text() for item in self.list_terms.selectedItems()}
        if not selected:
            return
        self.vocab.data["terms"] = [t for t in self.vocab.data["terms"] if t not in selected]
        self.vocab.save()
        self._refresh_all()

    def _on_clear_terms(self):
        if not self.vocab.data.get("terms"):
            return
        reply = QMessageBox.question(
            self, "清空常用词", "确定要清空所有专业名词词条吗？", QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        )
        if reply == QMessageBox.Yes:
            self.vocab.data["terms"] = []
            self.vocab.save()
            self._refresh_all()

    def _on_add_replacement(self):
        wrong = self.txt_wrong.text().strip()
        right = self.txt_right.text().strip()
        if not wrong or not right:
            return
        self.vocab.add_replacement(wrong, right)
        # Also include the canonical term in terms list for better upstream recognition
        self.vocab.add_terms_from_text(right)
        self.txt_wrong.clear()
        self.txt_right.clear()
        self._refresh_all()

    def _on_delete_selected_repl(self):
        rows = sorted({idx.row() for idx in self.table_repls.selectedIndexes()}, reverse=True)
        if not rows:
            return
        repls = list(self.vocab.data.get("replacements", []))
        for r in rows:
            if 0 <= r < len(repls):
                repls.pop(r)
        self.vocab.data["replacements"] = repls
        self.vocab.save()
        self._refresh_all()

    def _on_import_file(self):
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "导入词库 / 知识库文件",
            "",
            "词库文件 (*.txt *.md *.csv);;All Files (*)",
        )
        if not file_path:
            return
        try:
            added_t, added_r = self.vocab.import_from_file(file_path)
            self._refresh_all()
            QMessageBox.information(
                self,
                "导入完成",
                f"成功导入 {added_t} 个新专业词、{added_r} 条新替换规则。",
            )
        except Exception as exc:
            QMessageBox.warning(self, "导入失败", f"读取文件失败：{exc}")

    def _on_finish(self):
        self.vocab.data["prompt_note"] = self.txt_prompt_note.toPlainText().strip()
        self.vocab.save()
        self.accept()
