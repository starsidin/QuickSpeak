import csv
import json
import os
import shutil
import time
import uuid
from datetime import datetime
from typing import Dict, List, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizeGrip,
    QSizePolicy,
    QStackedWidget,
    QStyle,
    QSystemTrayIcon,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from asr_client import (
    DoubaoASRClient,
    ERROR_LOADING,
    LocalASRClient,
    OpenAICompatibleASRClient,
    format_segments_preview,
    format_timecode,
)
from audio_recorder import AudioRecorder
from backend_manager import BackendProcessManager, is_local_backend_url
from clipboard_util import copy_to_clipboard
from config import (
    APP_DISPLAY_NAME,
    APP_VERSION,
    AUTO_SAVE_FILE,
    TEMP_DIR,
    TEMP_WAV_FILE,
    load_config,
    save_settings,
)
from floating_indicator import FloatingDictationIndicator
from input_hook import (
    GlobalTriggerManager,
    PRESET_TRIGGERS,
    TextInjector,
    TriggerCaptureSession,
    format_trigger_label,
    get_foreground_hwnd,
    normalize_trigger_key,
)
from settings_dialog import SettingsDialog
from corpus_dialog import CorpusDialog
from corpus_manager import CorpusManager
from vocabulary import VocabularyManager
from vocabulary_dialog import VocabularyDialog


class MainWindow(QMainWindow):
    """
    说记 QuickSpeak v2.1 主窗口 — 两大板块 + 词库知识库 + 前端静默托管后端：
      板块 1（默认）：快捷语音输入（鼠标侧键唤起悬浮识别窗，再按结束直接上屏到输入框）
      板块 2（保留原功能）：语音工作台（录音编辑、音频导入、创作富文本模式、TXT/Word 导出）
    """

    PAGE_QUICK = 0
    PAGE_WORKBENCH = 1

    def __init__(self):
        super().__init__()
        self.cfg: Dict = load_config()
        self.vocab = VocabularyManager()
        self.corpus = CorpusManager(self.cfg.get("corpus_dir", ""))
        self.backend_mgr = BackendProcessManager(self)

        self.setWindowTitle(f"{APP_DISPLAY_NAME} QuickSpeak v{APP_VERSION}")
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Window)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.resize(560, 510)
        self.setMinimumSize(500, 450)
        self._drag_pos = None

        # 会话状态
        self._active_session_mode = "quick"  # "quick" | "workbench"
        self._quick_state = "idle"           # "idle" | "recording" | "recognizing"
        self._target_hwnd = 0
        self._backend_state = "loading"      # "ready" | "loading" | "warming_up" | "offline" | "error"
        self._backend_msg = "正在启动..."
        self._backend_crashed = False
        self._quick_history: List[Dict[str, str]] = []
        self._pending_recorded_wav: Optional[str] = None
        self._pending_is_mic_recording: bool = False

        # 工作台状态
        self.is_creative_mode = False
        self.last_transcription_audio_path = None
        self.include_timestamps = False
        self._last_segments: List[Dict] = []
        self.record_start_time = 0.0

        self._cleanup_temp_files()

        mic_device = self._resolve_mic_device_index(self.cfg.get("microphone_device", ""))
        self.recorder = AudioRecorder(TEMP_WAV_FILE, device_index=mic_device)

        self.asr = None
        self._init_asr_client()

        self.floating_pill = FloatingDictationIndicator()
        self.trigger_manager = GlobalTriggerManager(self)
        self._inline_capture = TriggerCaptureSession(self)
        self._inline_capturing = False

        self.wb_timer = QTimer(self)
        self.wb_timer.timeout.connect(self._update_wb_timer)

        self.health_poll_timer = QTimer(self)
        self.health_poll_timer.timeout.connect(self._poll_backend_health)

        self.auto_save_timer = QTimer(self)
        self.auto_save_timer.timeout.connect(self._auto_save_workbench_content)
        self.auto_save_timer.start(30000)

        self.init_ui()
        self.init_tray()
        self.connect_signals()
        self._load_auto_saved_workbench_content()

        # 默认进入「快捷输入」板块，不进旧版工作台
        self.switch_section(self.PAGE_QUICK)
        self._apply_trigger_config()
        self._refresh_vocab_badge()
        self._refresh_corpus_badge()
        self._load_quick_history_from_corpus()

        # 无感静默启动本地后端（无 CMD 黑框）
        self._ensure_local_backend_if_needed()

        self.asr.check_health()
        self._schedule_health_poll(2000)

    # ---- 工具与后端静默托管 ----

    @staticmethod
    def _resolve_mic_device_index(device_cfg):
        if device_cfg in ("", None):
            return None
        try:
            return int(device_cfg)
        except (ValueError, TypeError):
            for dev in AudioRecorder.get_input_devices():
                if str(device_cfg) in dev["name"]:
                    return dev["index"]
        return None

    def _cleanup_temp_files(self):
        import glob

        try:
            if os.path.exists(TEMP_WAV_FILE):
                os.remove(TEMP_WAV_FILE)
            for pattern in ("*.wav", "*.mp3", "*.m4a", "*.flac"):
                for f in glob.glob(os.path.join(TEMP_DIR, pattern)):
                    try:
                        os.remove(f)
                    except OSError:
                        pass
        except Exception as exc:
            print(f"清理临时文件失败: {exc}")

    def _own_hwnds(self) -> set:
        hwnds = set()
        for w in (self, self.floating_pill):
            try:
                if w is not None:
                    hwnds.add(int(w.winId()))
            except Exception:
                pass
        return hwnds

    def _engine_badge_name(self) -> str:
        provider = self.cfg.get("asr_provider", "local")
        if provider == "doubao":
            return "豆包 2.0"
        if provider == "openai":
            return "OpenAI API"
        return "Qwen 0.6B"

    def _ensure_local_backend_if_needed(self):
        if self.cfg.get("asr_provider") != "local":
            return
        url = self.cfg.get("local_backend_url", "http://127.0.0.1:8000")
        if not self.cfg.get("auto_start_backend", True):
            return
        if not is_local_backend_url(url):
            return

        self._backend_crashed = False
        self._set_status_pill("loading", "后台启动 Qwen 0.6B...")
        self.backend_mgr.ensure_started(backend_url=url, model_name="Qwen3-ASR-0.6B")

    def _on_backend_crashed(self, exit_code: int, preview: str):
        self._backend_crashed = True
        self._backend_state = "error"
        self._backend_msg = f"后端异常退出({exit_code})，点击查看日志"
        self._set_status_pill("error", "后端异常 · 点此看日志")
        self.btn_status_pill.setToolTip(f"退出码 {exit_code}: {preview}\n点击打开 backend.log 查看详情")

    def _on_status_pill_clicked(self):
        provider = self.cfg.get("asr_provider", "local")
        if provider == "doubao":
            if not self.cfg.get("doubao_api_key") or self._backend_state == "error":
                self.open_settings()
                return
            self.asr.check_health()
            return
        if provider == "openai":
            url = (self.cfg.get("openai_base_url") or "").strip()
            model = (self.cfg.get("openai_model") or "").strip()
            has_key = bool((self.cfg.get("openai_api_key") or "").strip())
            need_key = not OpenAICompatibleASRClient.is_local_url(url)
            if not url or not model or (need_key and not has_key) or self._backend_state == "error":
                self.open_settings()
                return
            self.asr.check_health()
            return
        if self._backend_crashed or self._backend_state == "error":
            self.backend_mgr.open_log_file()
            return
        if provider == "local" and self._backend_state == "offline":
            self._ensure_local_backend_if_needed()
        self.asr.check_health()

    def _init_asr_client(self):
        provider = self.cfg.get("asr_provider", "local")
        if provider == "doubao":
            self.asr = DoubaoASRClient(api_key=self.cfg.get("doubao_api_key", ""))
        elif provider == "openai":
            self.asr = OpenAICompatibleASRClient(
                base_url=self.cfg.get("openai_base_url", ""),
                api_key=self.cfg.get("openai_api_key", ""),
                model=self.cfg.get("openai_model", "whisper-1"),
                language=self.cfg.get("openai_language", ""),
            )
        else:
            self.asr = LocalASRClient(
                backend_url=self.cfg.get("local_backend_url", "http://127.0.0.1:8000"),
            )
        self._sync_timestamp_mode_to_asr()

    def _switch_asr_client(self):
        if self.asr is not None:
            self._disconnect_asr_signals(self.asr)
        self._init_asr_client()
        self._connect_asr_signals()

        if self.cfg.get("asr_provider") in ("doubao", "openai"):
            if self.cfg.get("stop_backend_on_cloud", True) and self.backend_mgr.is_running():
                self.backend_mgr.stop()
            self._backend_state = "ready"
        else:
            self._backend_state = "loading"
            self._ensure_local_backend_if_needed()

        self._update_engine_ui_state()
        self.asr.check_health()
        self._schedule_health_poll(2000)

    def _connect_asr_signals(self):
        self.asr.backend_status.connect(self.handle_backend_status)
        self.asr.status_detail.connect(self.handle_status_detail)
        self.asr.request_started.connect(self.handle_asr_started)
        self.asr.request_finished.connect(self.handle_asr_finished)
        self.asr.segments_ready.connect(self.handle_segments_ready)
        self.asr.request_failed.connect(self.handle_error)

    def _disconnect_asr_signals(self, client):
        for sig, slot in (
            (client.backend_status, self.handle_backend_status),
            (client.status_detail, self.handle_status_detail),
            (client.request_started, self.handle_asr_started),
            (client.request_finished, self.handle_asr_finished),
            (client.segments_ready, self.handle_segments_ready),
            (client.request_failed, self.handle_error),
        ):
            try:
                sig.disconnect(slot)
            except Exception:
                pass

    def _sync_timestamp_mode_to_asr(self):
        if hasattr(self.asr, "set_include_timestamps"):
            self.asr.set_include_timestamps(self.include_timestamps)

    def _apply_trigger_config(self):
        enabled = bool(self.cfg.get("quick_input_enabled", True))
        trigger_key = normalize_trigger_key(self.cfg.get("trigger_key", "mouse_x1"))
        suppress = bool(self.cfg.get("suppress_side_button", True))
        self.trigger_manager.configure(
            enabled=enabled,
            trigger_key=trigger_key,
            suppress_side_button=suppress,
        )
        self._refresh_quick_panel_state()
        self._update_tray_menu_labels()

    def _schedule_health_poll(self, interval_ms: int):
        if self.cfg.get("asr_provider") == "local":
            self.health_poll_timer.start(interval_ms)
        else:
            self.health_poll_timer.stop()

    def _poll_backend_health(self):
        if self.cfg.get("asr_provider") != "local":
            self.health_poll_timer.stop()
            return
        if self._backend_crashed:
            return
        if self._quick_state == "idle" and not self.recorder.is_recording:
            self.asr.check_health()

    def _dispatch_transcribe(self, wav_path: str):
        """Send audio/video + personal glossary context/hotwords to active ASR engine."""
        ctx = self.vocab.build_asr_context()
        hw = self.vocab.get_hotwords()
        # Only workbench requests timestamps; quick dictation stays ultra-fast with 0 extra VRAM
        want_ts = (self._active_session_mode == "workbench") and self.include_timestamps
        self.asr.transcribe(wav_path, context_text=ctx, hotwords=hw, return_timestamps=want_ts)

    # ---- UI 构建 ----

    def init_ui(self):
        self.central_widget = QWidget(self)
        self.central_widget.setObjectName("MainShell")
        self.central_widget.setStyleSheet(
            """
            QWidget#MainShell {
                background-color: #f8fafc;
                border: 1px solid #cbd5e1;
                border-radius: 14px;
            }
            QLabel {
                color: #334155;
                font-family: 'Segoe UI', 'Microsoft YaHei UI', sans-serif;
            }
            QFrame[card="true"] {
                background-color: #ffffff;
                border: 1px solid #e2e8f0;
                border-radius: 12px;
            }
            QPushButton {
                background-color: #2563eb;
                color: #ffffff;
                border: none;
                padding: 7px 14px;
                border-radius: 8px;
                font-weight: 600;
                font-size: 12px;
                font-family: 'Segoe UI', 'Microsoft YaHei UI', sans-serif;
            }
            QPushButton:hover { background-color: #1d4ed8; }
            QPushButton:pressed { background-color: #1e40af; }
            QPushButton:disabled { background-color: #cbd5e1; color: #94a3b8; }

            QPushButton[variant="secondary"] {
                background-color: #f1f5f9;
                color: #334155;
                border: 1px solid #cbd5e1;
            }
            QPushButton[variant="secondary"]:hover {
                background-color: #e2e8f0;
                color: #0f172a;
            }
            QPushButton[variant="danger"] { background-color: #ef4444; color: #ffffff; }
            QPushButton[variant="danger"]:hover { background-color: #dc2626; }
            QPushButton[variant="warning"] { background-color: #f59e0b; color: #ffffff; }
            QPushButton[variant="warning"]:hover { background-color: #d97706; }
            QPushButton[variant="success"] { background-color: #10b981; color: #ffffff; }
            QPushButton[variant="success"]:hover { background-color: #059669; }

            QPushButton[nav="true"] {
                background-color: transparent;
                color: #64748b;
                border: none;
                padding: 6px 13px;
                border-radius: 7px;
                font-weight: 600;
                font-size: 12px;
            }
            QPushButton[nav="true"]:hover { color: #0f172a; background-color: #e2e8f0; }
            QPushButton[nav="true"]:checked { background-color: #ffffff; color: #2563eb; }

            QPushButton[seg="true"] {
                background-color: transparent;
                color: #475569;
                border: none;
                padding: 5px 10px;
                border-radius: 6px;
                font-weight: 600;
                font-size: 11px;
            }
            QPushButton[seg="true"]:checked { background-color: #2563eb; color: #ffffff; }

            QComboBox {
                background-color: #ffffff;
                color: #0f172a;
                border: 1px solid #cbd5e1;
                border-radius: 7px;
                padding: 5px 10px;
                font-size: 12px;
            }
            QTextEdit {
                background-color: #ffffff;
                color: #0f172a;
                border: 1px solid #e2e8f0;
                border-radius: 10px;
                padding: 10px;
                font-size: 13px;
                font-family: 'Segoe UI', 'Microsoft YaHei UI', sans-serif;
            }
            QTextEdit:focus { border-color: #3b82f6; }
            QListWidget { background-color: transparent; border: none; outline: none; }
            QListWidget::item {
                background-color: #f8fafc;
                border: 1px solid #e2e8f0;
                border-radius: 8px;
                padding: 8px 10px;
                margin-bottom: 6px;
                color: #1e293b;
            }
            QListWidget::item:hover { background-color: #eff6ff; border-color: #bfdbfe; }
            QCheckBox { color: #475569; font-size: 12px; spacing: 6px; }
            """
        )
        self.setCentralWidget(self.central_widget)

        root_layout = QVBoxLayout(self.central_widget)
        root_layout.setContentsMargins(14, 12, 14, 12)
        root_layout.setSpacing(10)

        # ---- 顶部栏 ----
        header = QHBoxLayout()
        header.setSpacing(7)

        brand = QLabel(APP_DISPLAY_NAME)
        brand.setStyleSheet("font-size: 16px; font-weight: 800; color: #0f172a;")
        header.addWidget(brand)

        # 两大板块切换
        nav_box = QFrame()
        nav_box.setStyleSheet("QFrame { background-color: #e2e8f0; border-radius: 9px; }")
        nav_layout = QHBoxLayout(nav_box)
        nav_layout.setContentsMargins(3, 3, 3, 3)
        nav_layout.setSpacing(3)

        self.btn_nav_quick = QPushButton("快捷输入")
        self.btn_nav_quick.setProperty("nav", True)
        self.btn_nav_quick.setCheckable(True)

        self.btn_nav_workbench = QPushButton("语音工作台")
        self.btn_nav_workbench.setProperty("nav", True)
        self.btn_nav_workbench.setCheckable(True)

        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_group.addButton(self.btn_nav_quick, self.PAGE_QUICK)
        self.nav_group.addButton(self.btn_nav_workbench, self.PAGE_WORKBENCH)

        nav_layout.addWidget(self.btn_nav_quick)
        nav_layout.addWidget(self.btn_nav_workbench)
        header.addWidget(nav_box)

        header.addStretch()

        self.btn_status_pill = QPushButton("启动中...")
        self.btn_status_pill.setCursor(Qt.PointingHandCursor)
        self.btn_status_pill.setToolTip("点击刷新状态；若异常则直接打开 backend.log")
        header.addWidget(self.btn_status_pill)

        self.btn_vocab = QPushButton("词库")
        self.btn_vocab.setProperty("variant", "secondary")
        self.btn_vocab.setFixedHeight(28)
        self.btn_vocab.setToolTip("管理个人专业名词、常用词与自动纠错知识库")
        header.addWidget(self.btn_vocab)

        self.btn_corpus = QPushButton("语料")
        self.btn_corpus.setProperty("variant", "secondary")
        self.btn_corpus.setFixedHeight(28)
        self.btn_corpus.setToolTip("管理个人语音语料库（录音+文本）并导出 LoRA 训练集")
        header.addWidget(self.btn_corpus)

        self.btn_settings = QPushButton("设置")
        self.btn_settings.setProperty("variant", "secondary")
        self.btn_settings.setFixedHeight(28)
        header.addWidget(self.btn_settings)

        btn_min = QPushButton("—")
        btn_min.setFixedSize(26, 26)
        btn_min.setStyleSheet(
            "QPushButton { background: transparent; color: #64748b; font-size: 14px; padding: 0; border-radius: 6px; }"
            "QPushButton:hover { background: #e2e8f0; color: #0f172a; }"
        )
        btn_min.clicked.connect(self.showMinimized)
        header.addWidget(btn_min)

        btn_close = QPushButton("×")
        btn_close.setFixedSize(26, 26)
        btn_close.setToolTip("隐藏到系统托盘（侧键快捷输入继续生效）")
        btn_close.setStyleSheet(
            "QPushButton { background: transparent; color: #64748b; font-size: 16px; padding: 0; border-radius: 6px; }"
            "QPushButton:hover { background: #fee2e2; color: #dc2626; }"
        )
        btn_close.clicked.connect(self.hide_to_tray)
        header.addWidget(btn_close)

        root_layout.addLayout(header)

        # ---- 两大板块内容 ----
        self.pages = QStackedWidget()
        self.page_quick = self._build_quick_input_page()
        self.page_workbench = self._build_workbench_page()
        self.pages.addWidget(self.page_quick)
        self.pages.addWidget(self.page_workbench)
        root_layout.addWidget(self.pages, 1)

        self.size_grip = QSizeGrip(self.central_widget)
        self.size_grip.setFixedSize(16, 16)
        self.size_grip.setStyleSheet("background: transparent;")
        self._position_size_grip()

    # ---- 板块 1：快捷语音输入 ----

    def _build_quick_input_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 2, 0, 0)
        layout.setSpacing(10)

        hero_card = QFrame()
        hero_card.setProperty("card", True)
        hero_layout = QVBoxLayout(hero_card)
        hero_layout.setContentsMargins(16, 14, 16, 14)
        hero_layout.setSpacing(11)

        top_row = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(2)

        self.lbl_quick_headline = QLabel("鼠标侧键快捷语音输入")
        self.lbl_quick_headline.setStyleSheet("font-size: 15px; font-weight: 700; color: #0f172a;")
        self.lbl_quick_sub = QLabel("")
        self.lbl_quick_sub.setStyleSheet("font-size: 12px; color: #64748b;")
        title_col.addWidget(self.lbl_quick_headline)
        title_col.addWidget(self.lbl_quick_sub)
        top_row.addLayout(title_col, 1)

        self.btn_toggle_quick = QPushButton("● 监听已开启")
        self.btn_toggle_quick.setCheckable(True)
        self.btn_toggle_quick.setCursor(Qt.PointingHandCursor)
        self.btn_toggle_quick.setFixedHeight(32)
        top_row.addWidget(self.btn_toggle_quick)
        hero_layout.addLayout(top_row)

        cfg_row1 = QHBoxLayout()
        cfg_row1.setSpacing(8)
        lbl_trig = QLabel("触发键")
        lbl_trig.setStyleSheet("font-weight: 600; color: #475569;")
        cfg_row1.addWidget(lbl_trig)

        self.combo_quick_trigger = QComboBox()
        for code, label in PRESET_TRIGGERS:
            self.combo_quick_trigger.addItem(label, code)
        cfg_row1.addWidget(self.combo_quick_trigger, 1)

        self.btn_inline_capture = QPushButton("录制侧键")
        self.btn_inline_capture.setProperty("variant", "secondary")
        self.btn_inline_capture.setCheckable(True)
        cfg_row1.addWidget(self.btn_inline_capture)
        hero_layout.addLayout(cfg_row1)

        cfg_row2 = QHBoxLayout()
        cfg_row2.setSpacing(8)
        lbl_eng = QLabel("引擎")
        lbl_eng.setStyleSheet("font-weight: 600; color: #475569;")
        cfg_row2.addWidget(lbl_eng)

        eng_box = QFrame()
        eng_box.setStyleSheet("QFrame { background-color: #f1f5f9; border-radius: 8px; }")
        eng_layout = QHBoxLayout(eng_box)
        eng_layout.setContentsMargins(3, 3, 3, 3)
        eng_layout.setSpacing(2)

        self.btn_eng_06b = QPushButton("本地千问")
        self.btn_eng_06b.setProperty("seg", True)
        self.btn_eng_06b.setCheckable(True)

        self.btn_eng_doubao = QPushButton("豆包 2.0")
        self.btn_eng_doubao.setProperty("seg", True)
        self.btn_eng_doubao.setCheckable(True)

        self.btn_eng_openai = QPushButton("OpenAI 兼容")
        self.btn_eng_openai.setProperty("seg", True)
        self.btn_eng_openai.setCheckable(True)

        self.eng_group = QButtonGroup(self)
        self.eng_group.setExclusive(True)
        self.eng_group.addButton(self.btn_eng_06b, 0)
        self.eng_group.addButton(self.btn_eng_doubao, 1)
        self.eng_group.addButton(self.btn_eng_openai, 2)

        eng_layout.addWidget(self.btn_eng_06b)
        eng_layout.addWidget(self.btn_eng_doubao)
        eng_layout.addWidget(self.btn_eng_openai)
        cfg_row2.addWidget(eng_box)

        cfg_row2.addStretch()

        self.btn_test_pill = QPushButton("试一下悬浮窗")
        self.btn_test_pill.setProperty("variant", "secondary")
        cfg_row2.addWidget(self.btn_test_pill)
        hero_layout.addLayout(cfg_row2)

        layout.addWidget(hero_card)

        guide_card = QFrame()
        guide_card.setStyleSheet(
            "QFrame { background-color: #eff6ff; border: 1px solid #dbeafe; border-radius: 10px; }"
        )
        guide_layout = QHBoxLayout(guide_card)
        guide_layout.setContentsMargins(14, 9, 14, 9)
        self.lbl_guide = QLabel("")
        self.lbl_guide.setStyleSheet("font-size: 11px; color: #1e40af; font-weight: 500;")
        self.lbl_guide.setWordWrap(True)
        guide_layout.addWidget(self.lbl_guide)
        layout.addWidget(guide_card)

        hist_card = QFrame()
        hist_card.setProperty("card", True)
        hist_layout = QVBoxLayout(hist_card)
        hist_layout.setContentsMargins(14, 12, 14, 12)
        hist_layout.setSpacing(8)

        hist_header = QHBoxLayout()
        lbl_hist = QLabel("最近快捷输入记录")
        lbl_hist.setStyleSheet("font-size: 13px; font-weight: 700; color: #0f172a;")
        hist_header.addWidget(lbl_hist)

        self.lbl_hist_hint = QLabel("点击任意记录可快速复制")
        self.lbl_hist_hint.setStyleSheet("font-size: 11px; color: #94a3b8;")
        hist_header.addWidget(self.lbl_hist_hint)
        hist_header.addStretch()

        self.btn_export_corpus = QPushButton("导出语料")
        self.btn_export_corpus.setProperty("variant", "secondary")
        self.btn_export_corpus.setFixedHeight(26)
        self.btn_export_corpus.setToolTip("打开语音语料库并导出 LoRA 训练集")
        hist_header.addWidget(self.btn_export_corpus)

        self.btn_clear_history = QPushButton("清空")
        self.btn_clear_history.setProperty("variant", "secondary")
        self.btn_clear_history.setFixedHeight(26)
        hist_header.addWidget(self.btn_clear_history)
        hist_layout.addLayout(hist_header)

        self.list_history = QListWidget()
        self.list_history.setWordWrap(True)
        self.list_history.setSpacing(2)
        hist_layout.addWidget(self.list_history, 1)

        self.lbl_history_empty = QLabel(
            "暂无快捷输入记录。关闭窗口藏入托盘后，随时按鼠标侧键即可呼出悬浮窗语音输入。"
        )
        self.lbl_history_empty.setAlignment(Qt.AlignCenter)
        self.lbl_history_empty.setStyleSheet("font-size: 12px; color: #94a3b8; padding: 18px;")
        self.lbl_history_empty.setWordWrap(True)
        hist_layout.addWidget(self.lbl_history_empty)
        self.list_history.hide()

        layout.addWidget(hist_card, 1)
        return page

    # ---- 板块 2：语音工作台（完整保留原有功能） ----

    def _build_workbench_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 2, 0, 0)
        layout.setSpacing(8)

        ctrl_card = QFrame()
        ctrl_card.setProperty("card", True)
        ctrl_layout = QVBoxLayout(ctrl_card)
        ctrl_layout.setContentsMargins(14, 12, 14, 12)
        ctrl_layout.setSpacing(8)

        row1 = QHBoxLayout()
        self.btn_record_start = QPushButton("开始录音")
        self.btn_record_stop = QPushButton("停止并识别")
        self.btn_record_stop.setProperty("variant", "success")
        self.btn_record_stop.setEnabled(False)

        self.btn_record_cancel = QPushButton("取消录音")
        self.btn_record_cancel.setProperty("variant", "warning")
        self.btn_record_cancel.setEnabled(False)

        self.wb_timer_label = QLabel("00:00")
        self.wb_timer_label.setStyleSheet("font-size: 13px; font-weight: 700; color: #ef4444; padding: 0 6px;")
        self.wb_timer_label.hide()

        row1.addWidget(self.btn_record_start)
        row1.addWidget(self.btn_record_stop)
        row1.addWidget(self.btn_record_cancel)
        row1.addWidget(self.wb_timer_label)
        row1.addStretch()

        self.btn_import = QPushButton("导入音视频")
        self.btn_import.setProperty("variant", "secondary")
        self.btn_import.setToolTip("支持导入 MP4/MKV/MOV 视频或 WAV/MP3/M4A 音频提取字幕与时间戳")
        self.btn_save_audio = QPushButton("保存录音")
        self.btn_save_audio.setProperty("variant", "secondary")
        self.btn_save_audio.setEnabled(False)
        row1.addWidget(self.btn_import)
        row1.addWidget(self.btn_save_audio)
        ctrl_layout.addLayout(row1)

        self.volume_widget = QWidget()
        vol_layout = QHBoxLayout(self.volume_widget)
        vol_layout.setContentsMargins(0, 2, 0, 0)
        vol_layout.setSpacing(8)

        self.volume_bar = QProgressBar()
        self.volume_bar.setRange(0, 100)
        self.volume_bar.setValue(0)
        self.volume_bar.setTextVisible(False)
        self.volume_bar.setFixedHeight(10)
        self.volume_bar.setStyleSheet(
            """
            QProgressBar { border: none; border-radius: 5px; background: #e2e8f0; }
            QProgressBar::chunk {
                border-radius: 5px;
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 #10b981, stop:0.6 #f59e0b, stop:1 #ef4444);
            }
            """
        )
        self.volume_label = QLabel("音量 0%")
        self.volume_label.setStyleSheet("font-size: 11px; color: #64748b;")
        self.volume_label.setFixedWidth(56)
        vol_layout.addWidget(self.volume_bar, 1)
        vol_layout.addWidget(self.volume_label)
        self.volume_widget.hide()
        ctrl_layout.addWidget(self.volume_widget)
        layout.addWidget(ctrl_card)

        editor_card = QFrame()
        editor_card.setProperty("card", True)
        editor_layout = QVBoxLayout(editor_card)
        editor_layout.setContentsMargins(14, 12, 14, 12)
        editor_layout.setSpacing(8)

        res_header = QHBoxLayout()
        lbl_res = QLabel("识别结果")
        lbl_res.setStyleSheet("font-size: 13px; font-weight: 700; color: #0f172a;")
        self.wb_status_label = QLabel("就绪")
        self.wb_status_label.setStyleSheet("font-size: 11px; color: #64748b;")

        self.btn_timestamps = QPushButton("按句时间戳")
        self.btn_timestamps.setProperty("variant", "secondary")
        self.btn_timestamps.setCheckable(True)
        self.btn_timestamps.setFixedHeight(26)
        self.btn_timestamps.setToolTip("开启后按逗号/句号等标点自动生成逐句时间戳（支持本地千问与豆包，可导出 CSV/SRT/JSON）")

        self.btn_export_timestamps = QPushButton("导出时间戳")
        self.btn_export_timestamps.setProperty("variant", "success")
        self.btn_export_timestamps.setFixedHeight(26)
        self.btn_export_timestamps.setEnabled(False)
        self.btn_export_timestamps.setToolTip("将逐句时间戳导出为 CSV（推荐）/ SRT / JSON，供视频画面切分与下游软件处理")

        self.btn_retry = QPushButton("重试识别")
        self.btn_retry.setProperty("variant", "warning")
        self.btn_retry.setFixedHeight(26)
        self.btn_retry.hide()
        self.btn_retry.setEnabled(False)

        self.btn_clear = QPushButton("清空")
        self.btn_clear.setProperty("variant", "secondary")
        self.btn_clear.setFixedHeight(26)

        res_header.addWidget(lbl_res)
        res_header.addWidget(self.wb_status_label)
        res_header.addStretch()
        res_header.addWidget(self.btn_timestamps)
        res_header.addWidget(self.btn_export_timestamps)
        res_header.addWidget(self.btn_retry)
        res_header.addWidget(self.btn_clear)
        editor_layout.addLayout(res_header)

        self.format_toolbar_widget = QWidget()
        fmt_layout = QHBoxLayout(self.format_toolbar_widget)
        fmt_layout.setContentsMargins(0, 0, 0, 2)
        fmt_layout.setSpacing(6)

        self.btn_bold = QPushButton("B")
        self.btn_bold.setProperty("variant", "secondary")
        self.btn_bold.setFixedSize(28, 28)
        self.btn_bold.setCheckable(True)
        self.btn_bold.setStyleSheet("font-weight: 800;")

        self.btn_italic = QPushButton("I")
        self.btn_italic.setProperty("variant", "secondary")
        self.btn_italic.setFixedSize(28, 28)
        self.btn_italic.setCheckable(True)
        self.btn_italic.setStyleSheet("font-style: italic;")

        self.btn_underline = QPushButton("U")
        self.btn_underline.setProperty("variant", "secondary")
        self.btn_underline.setFixedSize(28, 28)
        self.btn_underline.setCheckable(True)
        self.btn_underline.setStyleSheet("text-decoration: underline;")

        self.combo_font_size = QComboBox()
        self.combo_font_size.addItems(
            ["8", "9", "10", "11", "12", "13", "14", "16", "18", "20", "24", "28", "32", "36", "48"]
        )
        self.combo_font_size.setCurrentText("13")
        self.combo_font_size.setFixedWidth(62)

        self.btn_import_text = QPushButton("导入文本")
        self.btn_import_text.setProperty("variant", "secondary")
        self.btn_save_txt = QPushButton("导出 TXT")
        self.btn_save_txt.setProperty("variant", "success")
        self.btn_save_word = QPushButton("导出 Word")
        self.btn_exit_creative = QPushButton("退出创作")
        self.btn_exit_creative.setProperty("variant", "danger")

        fmt_layout.addWidget(self.btn_bold)
        fmt_layout.addWidget(self.btn_italic)
        fmt_layout.addWidget(self.btn_underline)
        fmt_layout.addWidget(QLabel("字号"))
        fmt_layout.addWidget(self.combo_font_size)
        fmt_layout.addStretch()
        fmt_layout.addWidget(self.btn_import_text)
        fmt_layout.addWidget(self.btn_save_txt)
        fmt_layout.addWidget(self.btn_save_word)
        fmt_layout.addWidget(self.btn_exit_creative)
        self.format_toolbar_widget.hide()
        editor_layout.addWidget(self.format_toolbar_widget)

        self.text_asr = QTextEdit()
        self.text_asr.setPlaceholderText("工作台识别结果将显示在这里，可直接编辑或导入音频/文本...")
        self.text_asr.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        editor_layout.addWidget(self.text_asr, 1)

        bottom_row = QHBoxLayout()
        self.btn_copy = QPushButton("复制文本")
        self.btn_copy.setProperty("variant", "secondary")

        self.btn_creative = QPushButton("进入创作模式")
        self.btn_creative.setStyleSheet(
            "QPushButton { background-color: #7c3aed; color: white; }"
            "QPushButton:hover { background-color: #6d28d9; }"
        )

        self.chk_auto_copy = QCheckBox("识别后自动复制")
        self.chk_auto_copy.setChecked(True)

        bottom_row.addWidget(self.btn_copy)
        bottom_row.addWidget(self.btn_creative)
        bottom_row.addStretch()
        bottom_row.addWidget(self.chk_auto_copy)
        editor_layout.addLayout(bottom_row)

        layout.addWidget(editor_card, 1)
        return page

    # ---- 系统托盘 ----

    def init_tray(self):
        self.tray_icon = QSystemTrayIcon(self)
        icon = QApplication.windowIcon()
        if icon.isNull():
            icon = QApplication.style().standardIcon(QStyle.SP_ComputerIcon)
        self.tray_icon.setIcon(icon)
        self.tray_icon.setToolTip(f"{APP_DISPLAY_NAME} QuickSpeak v{APP_VERSION}")

        tray_menu = QMenu()
        self.act_show_quick = QAction("打开快捷输入", self)
        self.act_show_quick.triggered.connect(lambda: self._bring_to_front(self.PAGE_QUICK))

        self.act_show_wb = QAction("打开语音工作台", self)
        self.act_show_wb.triggered.connect(lambda: self._bring_to_front(self.PAGE_WORKBENCH))

        self.act_vocab = QAction("个人词库 / 知识库...", self)
        self.act_vocab.triggered.connect(self.open_vocabulary_dialog)

        self.act_corpus = QAction("语音语料库 / LoRA 导出...", self)
        self.act_corpus.triggered.connect(self.open_corpus_dialog)

        self.act_toggle_hook = QAction("暂停侧键监听", self)
        self.act_toggle_hook.triggered.connect(self._toggle_quick_input_enabled)

        self.act_restart_backend = QAction("重启本地识别后端", self)
        self.act_restart_backend.triggered.connect(self._restart_local_backend)

        self.act_open_log = QAction("查看后端日志 (backend.log)", self)
        self.act_open_log.triggered.connect(self.backend_mgr.open_log_file)

        act_settings = QAction("设置...", self)
        act_settings.triggered.connect(self.open_settings)

        act_quit = QAction("退出", self)
        act_quit.triggered.connect(self.quit_app)

        tray_menu.addAction(self.act_show_quick)
        tray_menu.addAction(self.act_show_wb)
        tray_menu.addAction(self.act_vocab)
        tray_menu.addAction(self.act_corpus)
        tray_menu.addSeparator()
        tray_menu.addAction(self.act_toggle_hook)
        tray_menu.addAction(self.act_restart_backend)
        tray_menu.addAction(self.act_open_log)
        tray_menu.addSeparator()
        tray_menu.addAction(act_settings)
        tray_menu.addAction(act_quit)

        self.tray_icon.setContextMenu(tray_menu)
        self.tray_icon.activated.connect(self._on_tray_activated)
        self.tray_icon.show()
        self._update_tray_menu_labels()

    def _update_tray_menu_labels(self):
        if hasattr(self, "act_toggle_hook"):
            enabled = bool(self.cfg.get("quick_input_enabled", True))
            self.act_toggle_hook.setText("暂停侧键监听" if enabled else "开启侧键监听")

    def _on_tray_activated(self, reason):
        if reason in (QSystemTrayIcon.DoubleClick, QSystemTrayIcon.Trigger):
            self._bring_to_front(self.pages.currentIndex())

    def _bring_to_front(self, page_index: int):
        self.switch_section(page_index)
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def hide_to_tray(self):
        self.hide()
        if self.cfg.get("quick_input_enabled", True):
            trig = format_trigger_label(self.cfg.get("trigger_key", "mouse_x1"))
            self.tray_icon.showMessage(
                APP_DISPLAY_NAME,
                f"已最小化到托盘，按 {trig} 可随时唤起悬浮语音输入。",
                QSystemTrayIcon.Information,
                2000,
            )

    def _restart_local_backend(self):
        url = self.cfg.get("local_backend_url", "http://127.0.0.1:8000")
        if not is_local_backend_url(url):
            QMessageBox.information(self, "提示", "当前连接的是远程服务地址，无需重启本地后端。")
            return
        self._backend_crashed = False
        self._backend_state = "loading"
        self._set_status_pill("loading", "正在重启本地服务...")
        self.backend_mgr.restart(url, "Qwen3-ASR-0.6B")
        self._schedule_health_poll(2000)

    # ---- 信号连接 ----

    def connect_signals(self):
        self.nav_group.idClicked.connect(self.switch_section)
        self.btn_status_pill.clicked.connect(self._on_status_pill_clicked)
        self.btn_vocab.clicked.connect(self.open_vocabulary_dialog)
        self.btn_corpus.clicked.connect(self.open_corpus_dialog)
        self.btn_settings.clicked.connect(self.open_settings)
        self.backend_mgr.crashed.connect(self._on_backend_crashed)

        # 板块 1
        self.btn_toggle_quick.clicked.connect(self._toggle_quick_input_enabled)
        self.combo_quick_trigger.currentIndexChanged.connect(self._on_inline_trigger_changed)
        self.btn_inline_capture.clicked.connect(self._toggle_inline_capture)
        self._inline_capture.captured.connect(self._on_inline_captured)
        self._inline_capture.canceled.connect(self._on_inline_capture_canceled)
        self.eng_group.idClicked.connect(self._on_inline_engine_clicked)
        self.btn_test_pill.clicked.connect(self._on_test_floating_pill)
        self.btn_export_corpus.clicked.connect(self.open_corpus_dialog)
        self.btn_clear_history.clicked.connect(self._clear_quick_history)
        self.list_history.itemClicked.connect(self._on_history_item_clicked)

        # 全局侧键 & 悬浮窗
        self.trigger_manager.trigger_pressed.connect(self._on_global_trigger_pressed)
        self.trigger_manager.trigger_released.connect(self._on_global_trigger_released)
        self.trigger_manager.cancel_pressed.connect(self._cancel_quick_dictation)
        self.floating_pill.cancel_requested.connect(self._cancel_quick_dictation)

        # 板块 2：工作台
        self.btn_record_start.clicked.connect(self.on_wb_record_start)
        self.btn_record_stop.clicked.connect(self.on_wb_record_stop)
        self.btn_record_cancel.clicked.connect(self.on_wb_record_cancel)
        self.btn_import.clicked.connect(self.on_import_audio)
        self.btn_save_audio.clicked.connect(self.on_save_audio)
        self.btn_retry.clicked.connect(self.on_retry_transcription)
        self.btn_clear.clicked.connect(self.on_clear)
        self.btn_timestamps.toggled.connect(self.on_timestamp_mode_toggled)
        self.btn_export_timestamps.clicked.connect(self.on_export_timestamps)
        self.btn_copy.clicked.connect(self.on_copy)

        self.btn_creative.clicked.connect(self.enter_creative_mode)
        self.btn_exit_creative.clicked.connect(self.exit_creative_mode)
        self.btn_import_text.clicked.connect(self.on_import_text)
        self.btn_save_txt.clicked.connect(self.on_save_txt)
        self.btn_save_word.clicked.connect(self.on_save_word)
        self.btn_bold.clicked.connect(self.toggle_bold)
        self.btn_italic.clicked.connect(self.toggle_italic)
        self.btn_underline.clicked.connect(self.toggle_underline)
        self.combo_font_size.currentTextChanged.connect(self.change_font_size)
        self.text_asr.cursorPositionChanged.connect(self.update_format_buttons)

        self.recorder.recording_started.connect(self.handle_recording_started)
        self.recorder.recording_stopped.connect(self.handle_recording_stopped)
        self.recorder.recording_canceled.connect(self.handle_recording_canceled)
        self.recorder.error_occurred.connect(lambda msg: self.handle_error(msg, "microphone"))
        self.recorder.volume_level.connect(self.handle_volume_level)

        self._connect_asr_signals()

    # ---- 词库知识库弹窗 ----

    def open_vocabulary_dialog(self):
        dlg = VocabularyDialog(self.vocab, self)
        dlg.exec()
        self._refresh_vocab_badge()

    def _refresh_vocab_badge(self):
        t_cnt, r_cnt = self.vocab.get_counts()
        total = t_cnt + r_cnt
        if self.vocab.enabled and total > 0:
            self.btn_vocab.setText(f"词库 ({total})")
        else:
            self.btn_vocab.setText("词库")

    # ---- 语音语料库与 LoRA 导出弹窗 ----

    def open_corpus_dialog(self):
        dlg = CorpusDialog(
            self.corpus,
            auto_save_enabled=bool(self.cfg.get("corpus_auto_save", True)),
            on_toggle_auto_save=self._on_corpus_auto_save_toggled,
            parent=self,
        )
        dlg.exec()
        self._refresh_corpus_badge()
        self._load_quick_history_from_corpus()

    def _on_corpus_auto_save_toggled(self, enabled: bool):
        self.cfg["corpus_auto_save"] = bool(enabled)
        save_settings({"corpus_auto_save": bool(enabled)})

    def _refresh_corpus_badge(self):
        cnt = len(self.corpus.records)
        self.btn_corpus.setText(f"语料 ({cnt})" if cnt > 0 else "语料")

    def _load_quick_history_from_corpus(self):
        quick_recs = [r for r in self.corpus.records if r.get("source") == "quick"][:30]
        self._quick_history.clear()
        self.list_history.clear()
        if not quick_recs:
            self.list_history.hide()
            self.lbl_history_empty.show()
            return

        self.lbl_history_empty.hide()
        self.list_history.show()
        for rec in quick_recs:
            raw_ts = str(rec.get("created_at") or "")
            ts = raw_ts.split("T")[-1][:8] if "T" in raw_ts else raw_ts[-8:]
            engine = str(rec.get("engine") or "Qwen 0.6B")
            text = str(rec.get("text") or "").strip()
            if not text:
                continue
            self._quick_history.append({"time": ts, "engine": engine, "text": text})
            item = QListWidgetItem(f"[{ts} · {engine}]  {text}")
            item.setData(Qt.UserRole, text)
            item.setToolTip("点击复制这段识别文本")
            self.list_history.addItem(item)

    # ---- 板块切换与窗口拖拽 ----

    def switch_section(self, index: int):
        self.pages.setCurrentIndex(index)
        self.btn_nav_quick.setChecked(index == self.PAGE_QUICK)
        self.btn_nav_workbench.setChecked(index == self.PAGE_WORKBENCH)
        self._update_engine_ui_state()

    def _position_size_grip(self):
        if hasattr(self, "size_grip") and self.size_grip:
            self.size_grip.move(self.width() - 18, self.height() - 18)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._position_size_grip()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            child = self.childAt(event.position().toPoint())
            if child and isinstance(child, (QPushButton, QComboBox, QTextEdit, QListWidget, QCheckBox)):
                event.ignore()
                return
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event):
        if self._drag_pos is not None and (event.buttons() & Qt.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    def mouseReleaseEvent(self, event):
        self._drag_pos = None

    # ---- 板块 1 状态同步与内联控制 ----

    def _refresh_quick_panel_state(self):
        enabled = bool(self.cfg.get("quick_input_enabled", True))
        trig_code = normalize_trigger_key(self.cfg.get("trigger_key", "mouse_x1"))
        trig_label = format_trigger_label(trig_code)
        mode = self.cfg.get("trigger_mode", "toggle")
        mode_desc = "按一下开始 · 再按一下结束" if mode == "toggle" else "按住说话 · 松开结束"

        self.lbl_quick_sub.setText(f"当前：{trig_label}  |  {mode_desc}  |  识别后自动上屏")

        self.btn_toggle_quick.blockSignals(True)
        self.btn_toggle_quick.setChecked(enabled)
        if enabled:
            self.btn_toggle_quick.setText("● 监听已开启")
            self.btn_toggle_quick.setStyleSheet(
                "QPushButton { background-color: #dcfce7; color: #15803d; border: 1px solid #86efac;"
                " border-radius: 16px; padding: 0 14px; font-weight: 700; }"
                "QPushButton:hover { background-color: #bbf7d0; }"
            )
        else:
            self.btn_toggle_quick.setText("○ 监听已暂停")
            self.btn_toggle_quick.setStyleSheet(
                "QPushButton { background-color: #f1f5f9; color: #64748b; border: 1px solid #cbd5e1;"
                " border-radius: 16px; padding: 0 14px; font-weight: 600; }"
                "QPushButton:hover { background-color: #e2e8f0; }"
            )
        self.btn_toggle_quick.blockSignals(False)

        self.combo_quick_trigger.blockSignals(True)
        idx = self.combo_quick_trigger.findData(trig_code)
        if idx >= 0:
            self.combo_quick_trigger.setCurrentIndex(idx)
        else:
            self.combo_quick_trigger.addItem(f"自定义：{trig_label}", trig_code)
            self.combo_quick_trigger.setCurrentIndex(self.combo_quick_trigger.count() - 1)
        self.combo_quick_trigger.blockSignals(False)

        if mode == "toggle":
            self.lbl_guide.setText(
                f"① 点进任意输入框   →   ② 按一下 {trig_label} 弹出悬浮窗说话   →   ③ 再按一下结束，文字自动上屏"
            )
        else:
            self.lbl_guide.setText(
                f"① 点进任意输入框   →   ② 按住 {trig_label} 说话   →   ③ 松开自动识别并上屏到输入框"
            )

        self._update_engine_ui_state()

    def _update_engine_ui_state(self):
        provider = self.cfg.get("asr_provider", "local")
        self.btn_eng_06b.setChecked(provider == "local")
        self.btn_eng_doubao.setChecked(provider == "doubao")
        self.btn_eng_openai.setChecked(provider == "openai")

        if hasattr(self, "btn_timestamps"):
            self.btn_timestamps.setEnabled(True)

    def _toggle_quick_input_enabled(self):
        self.cfg["quick_input_enabled"] = not bool(self.cfg.get("quick_input_enabled", True))
        save_settings({"quick_input_enabled": self.cfg["quick_input_enabled"]})
        self._apply_trigger_config()

    def _on_inline_trigger_changed(self, _index: int):
        code = self.combo_quick_trigger.currentData()
        if code:
            self.cfg["trigger_key"] = normalize_trigger_key(code)
            save_settings({"trigger_key": self.cfg["trigger_key"]})
            self._apply_trigger_config()

    def _toggle_inline_capture(self):
        if self._inline_capturing:
            self._inline_capturing = False
            self._inline_capture.stop()
            self.btn_inline_capture.setChecked(False)
            self.btn_inline_capture.setText("录制侧键")
            self._apply_trigger_config()
            return
        self.trigger_manager.stop()
        self._inline_capturing = True
        self.btn_inline_capture.setChecked(True)
        self.btn_inline_capture.setText("请按侧键/按键...")
        self._inline_capture.start()

    def _on_inline_captured(self, key_code: str):
        self._inline_capturing = False
        self.btn_inline_capture.setChecked(False)
        self.btn_inline_capture.setText("录制侧键")
        self.cfg["trigger_key"] = normalize_trigger_key(key_code)
        save_settings({"trigger_key": self.cfg["trigger_key"]})
        self._apply_trigger_config()

    def _on_inline_capture_canceled(self):
        self._inline_capturing = False
        self.btn_inline_capture.setChecked(False)
        self.btn_inline_capture.setText("录制侧键")
        self._apply_trigger_config()

    def _on_inline_engine_clicked(self, btn_id: int):
        target = {0: "local", 1: "doubao", 2: "openai"}.get(btn_id, "local")
        if self.cfg.get("asr_provider") == target:
            return
        self.cfg["asr_provider"] = target
        save_settings({"asr_provider": target})
        self._switch_asr_client()

    def _on_test_floating_pill(self):
        if self._quick_state == "recording":
            self._stop_quick_dictation()
        elif self._quick_state == "idle":
            self._start_quick_dictation(from_test_button=True)

    # ---- 全局鼠标侧键快捷听写流程 ----

    def _on_global_trigger_pressed(self):
        if not self.cfg.get("quick_input_enabled", True) or self._inline_capturing:
            return
        mode = self.cfg.get("trigger_mode", "toggle")
        if mode == "toggle":
            if self._quick_state == "idle" and not self.recorder.is_recording:
                self._start_quick_dictation()
            elif self._quick_state == "recording":
                self._stop_quick_dictation()
        else:
            if self._quick_state == "idle" and not self.recorder.is_recording:
                self._start_quick_dictation()

    def _on_global_trigger_released(self):
        if not self.cfg.get("quick_input_enabled", True):
            return
        if self.cfg.get("trigger_mode", "toggle") == "hold" and self._quick_state == "recording":
            self._stop_quick_dictation()

    def _start_quick_dictation(self, from_test_button: bool = False):
        if self.cfg.get("asr_provider") == "local":
            if self._backend_state in ("loading", "warming_up"):
                self.floating_pill.show_error(f"{self._engine_badge_name()} 正在加载预热，请稍候")
                self.asr.check_health()
                return
            if self._backend_state in ("offline", "error"):
                if self._backend_crashed:
                    self.floating_pill.show_error("后端启动异常，请点击顶部状态查看日志")
                else:
                    self._ensure_local_backend_if_needed()
                    self.floating_pill.show_error("正在后台拉起本地模型，请稍候几秒")
                self.asr.check_health()
                return
        elif self.cfg.get("asr_provider") == "doubao":
            if not self.cfg.get("doubao_api_key"):
                self.floating_pill.show_error("未配置豆包 2.0 API Key，请先在设置中填写")
                return
        elif self.cfg.get("asr_provider") == "openai":
            url = (self.cfg.get("openai_base_url") or "").strip()
            model = (self.cfg.get("openai_model") or "").strip()
            need_key = not OpenAICompatibleASRClient.is_local_url(url)
            if not url or not model or (need_key and not (self.cfg.get("openai_api_key") or "").strip()):
                self.floating_pill.show_error("请先在设置中配置 OpenAI 兼容 API")
                return

        self._target_hwnd = 0 if from_test_button else get_foreground_hwnd()
        self._active_session_mode = "quick"
        self._quick_state = "recording"

        if os.path.exists(TEMP_WAV_FILE):
            try:
                os.remove(TEMP_WAV_FILE)
            except OSError:
                pass

        mode = self.cfg.get("trigger_mode", "toggle")
        hint = "再按侧键结束" if mode == "toggle" else "松开自动识别"
        self.trigger_manager.set_cancel_esc_active(True)
        self.floating_pill.show_listening(engine_badge=self._engine_badge_name(), trigger_hint=hint)
        self.btn_test_pill.setText("结束本次测试")
        self.recorder.start_recording()

    def _stop_quick_dictation(self):
        if self._quick_state != "recording":
            return
        self._quick_state = "recognizing"
        self.trigger_manager.set_cancel_esc_active(False)
        self.btn_test_pill.setText("试一下悬浮窗")
        self.floating_pill.show_recognizing(engine_badge=self._engine_badge_name())
        self.recorder.stop_recording()

    def _cancel_quick_dictation(self):
        if self._active_session_mode == "quick" and self._quick_state == "recording":
            self._quick_state = "idle"
            self.trigger_manager.set_cancel_esc_active(False)
            self.btn_test_pill.setText("试一下悬浮窗")
            self.floating_pill.hide_indicator()
            self.recorder.cancel_recording()

    def _append_quick_history(self, text: str):
        ts = datetime.now().strftime("%H:%M:%S")
        engine = self._engine_badge_name()
        self._quick_history.insert(0, {"time": ts, "engine": engine, "text": text})
        self._quick_history = self._quick_history[:30]

        self.lbl_history_empty.hide()
        self.list_history.show()

        item = QListWidgetItem(f"[{ts} · {engine}]  {text}")
        item.setData(Qt.UserRole, text)
        item.setToolTip("点击复制这段识别文本")
        self.list_history.insertItem(0, item)
        while self.list_history.count() > 30:
            self.list_history.takeItem(self.list_history.count() - 1)

    def _clear_quick_history(self):
        self._quick_history.clear()
        self.list_history.clear()
        self.list_history.hide()
        self.lbl_history_empty.show()

    def _on_history_item_clicked(self, item: QListWidgetItem):
        text = item.data(Qt.UserRole) or ""
        if copy_to_clipboard(text):
            self.lbl_hist_hint.setText("已复制到剪贴板 ✓")
            self.lbl_hist_hint.setStyleSheet("font-size: 11px; color: #16a34a; font-weight: 600;")
            QTimer.singleShot(
                1800,
                lambda: (
                    self.lbl_hist_hint.setText("点击任意记录可快速复制"),
                    self.lbl_hist_hint.setStyleSheet("font-size: 11px; color: #94a3b8;"),
                ),
            )

    # ---- 录音与 ASR 回调 ----

    def handle_recording_started(self):
        if self._active_session_mode == "workbench":
            self._set_wb_status("正在录音...", "#f59e0b")
            self.btn_record_start.setEnabled(False)
            self.btn_record_stop.setEnabled(True)
            self.btn_record_cancel.setEnabled(True)
            self.btn_exit_creative.setEnabled(False)
            self.volume_widget.show()
            self.volume_bar.setValue(0)
            self.volume_label.setText("音量 0%")

    def _stage_recorded_wav(self, wav_path: str) -> str:
        """Snapshot recorded WAV into a unique staging file to avoid back-to-back overwrite races."""
        self._cleanup_pending_wav()
        staged_path = wav_path
        if wav_path and os.path.isfile(wav_path) and os.path.getsize(wav_path) > 44:
            candidate = os.path.join(TEMP_DIR, f"pending_{uuid.uuid4().hex[:8]}.wav")
            try:
                shutil.copy2(wav_path, candidate)
                staged_path = candidate
            except Exception:
                staged_path = wav_path
        self._pending_recorded_wav = staged_path
        self._pending_is_mic_recording = True
        return staged_path

    def _cleanup_pending_wav(self):
        staged = self._pending_recorded_wav
        self._pending_recorded_wav = None
        self._pending_is_mic_recording = False
        if staged and os.path.basename(staged).startswith("pending_") and os.path.isfile(staged):
            try:
                os.remove(staged)
            except OSError:
                pass

    def handle_recording_stopped(self, wav_path: str):
        staged_wav = self._stage_recorded_wav(wav_path)
        if self._active_session_mode == "quick":
            self.floating_pill.show_recognizing(engine_badge=self._engine_badge_name())
            self._dispatch_transcribe(staged_wav)
            return

        self._set_wb_status("录音结束，正在识别...", "#2563eb")
        self.btn_record_start.setEnabled(True)
        self.btn_record_stop.setEnabled(False)
        self.btn_record_cancel.setEnabled(False)
        self.btn_exit_creative.setEnabled(True)
        self.btn_save_audio.setEnabled(True)
        self.last_transcription_audio_path = wav_path
        self.btn_retry.hide()
        self.btn_retry.setEnabled(False)
        self.volume_widget.hide()
        self._dispatch_transcribe(staged_wav)

    def handle_recording_canceled(self):
        self._cleanup_pending_wav()
        if self._active_session_mode == "quick":
            self._quick_state = "idle"
            self.floating_pill.hide_indicator()
            return
        self._set_wb_status("录音已取消", "#64748b")
        self.btn_record_start.setEnabled(True)
        self.btn_record_stop.setEnabled(False)
        self.btn_record_cancel.setEnabled(False)
        self.btn_exit_creative.setEnabled(True)
        self.volume_widget.hide()

    def handle_volume_level(self, level: float):
        if self._active_session_mode == "quick":
            self.floating_pill.update_volume(level)
        else:
            pct = int(max(0.0, min(1.0, level)) * 100)
            self.volume_bar.setValue(pct)
            self.volume_label.setText(f"音量 {pct}%")

    def _set_status_pill(self, state: str, text: str):
        if state == "ready":
            bg, fg, border, dot = "#ecfdf5", "#15803d", "#86efac", "●"
        elif state in ("loading", "warming_up"):
            bg, fg, border, dot = "#eff6ff", "#1d4ed8", "#93c5fd", "◐"
        else:
            bg, fg, border, dot = "#fef2f2", "#dc2626", "#fca5a5", "○"
        self.btn_status_pill.setText(f"{dot} {text}")
        self.btn_status_pill.setStyleSheet(
            f"QPushButton {{ background-color: {bg}; color: {fg}; border: 1px solid {border};"
            " border-radius: 12px; padding: 4px 10px; font-size: 11px; font-weight: 600; }"
        )

    def handle_status_detail(self, state: str, message: str, _meta: dict):
        if self._backend_crashed and state == "offline":
            return
        if state == "ready":
            self._backend_crashed = False
            self._backend_state = "ready"
            self._set_status_pill("ready", message)
            self._schedule_health_poll(15000)
        elif state in ("loading", "warming_up"):
            self._backend_state = state
            self._set_status_pill(state, message)
            self._schedule_health_poll(2000)
        elif state == "offline" and self.backend_mgr.is_running():
            # 子进程正在导入 PyTorch/FastAPI，还没监听端口
            self._backend_state = "loading"
            self._set_status_pill("loading", f"后台启动 {self._engine_badge_name()}...")
            self._schedule_health_poll(1800)
        else:
            self._backend_state = state
            self._set_status_pill(state, message)
            self._schedule_health_poll(3500)

    def handle_backend_status(self, _is_ok: bool, _error_type: str = ""):
        pass

    def handle_asr_started(self):
        if self._active_session_mode == "quick":
            self.floating_pill.show_recognizing(engine_badge=self._engine_badge_name())
        else:
            self._set_wb_status("正在识别...", "#2563eb")
            self.btn_retry.hide()
            self.btn_retry.setEnabled(False)

    def handle_segments_ready(self, segments: list):
        if self._active_session_mode != "workbench":
            return
        cleaned = []
        for idx, seg in enumerate(segments or [], start=1):
            txt = self.vocab.apply_post_correction((seg.get("text") or "").strip())
            if not txt:
                continue
            st = float(seg.get("start", 0.0))
            et = float(seg.get("end", st))
            cleaned.append(
                {
                    "index": idx,
                    "start": round(st, 3),
                    "end": round(max(st, et), 3),
                    "duration": round(max(0.0, et - st), 3),
                    "start_tc": seg.get("start_tc") or format_timecode(st),
                    "end_tc": seg.get("end_tc") or format_timecode(max(st, et)),
                    "text": txt,
                }
            )
        self._last_segments = cleaned
        has_segs = len(cleaned) > 0
        self.btn_export_timestamps.setEnabled(has_segs)
        if has_segs:
            self.btn_export_timestamps.setText(f"导出时间戳 ({len(cleaned)}句)")
        else:
            self.btn_export_timestamps.setText("导出时间戳")

    def handle_asr_finished(self, text: str):
        raw_text = (text or "").strip()
        clean_text = self.vocab.apply_post_correction(raw_text)
        if self._active_session_mode == "workbench" and self.include_timestamps and self._last_segments:
            corpus_plain_text = "".join(seg["text"] for seg in self._last_segments).strip()
            clean_text = format_segments_preview(self._last_segments)
        else:
            corpus_plain_text = clean_text

        if (
            self.cfg.get("corpus_auto_save", True)
            and self._pending_is_mic_recording
            and self._pending_recorded_wav
            and corpus_plain_text
        ):
            self.corpus.save_record(
                audio_src_path=self._pending_recorded_wav,
                raw_text=raw_text,
                final_text=corpus_plain_text,
                source=self._active_session_mode,
                engine=self._engine_badge_name(),
            )
            self._refresh_corpus_badge()
        self._cleanup_pending_wav()

        if self._active_session_mode == "quick":
            self._quick_state = "idle"
            self.btn_test_pill.setText("试一下悬浮窗")
            if not clean_text:
                self.floating_pill.show_error("未识别到有效语音")
                return

            self._append_quick_history(clean_text)

            if self.cfg.get("auto_paste", True) and self._target_hwnd:
                def _after_inject(ok: bool):
                    self.floating_pill.show_done(clean_text, pasted=ok)

                TextInjector.inject_text(
                    clean_text,
                    target_hwnd=self._target_hwnd,
                    own_hwnds=self._own_hwnds(),
                    restore_clipboard=bool(self.cfg.get("restore_clipboard", True)),
                    on_done=_after_inject,
                )
            else:
                copy_to_clipboard(clean_text)
                self.floating_pill.show_done(clean_text, pasted=False)
            return

        # 板块 2：语音工作台
        self._set_wb_status("识别完成", "#16a34a")
        self.btn_retry.hide()
        self.btn_retry.setEnabled(False)

        if self.is_creative_mode:
            cursor = self.text_asr.textCursor()
            current_text = self.text_asr.toPlainText()
            if current_text and cursor.position() > 0:
                cursor.insertText("\n" + clean_text)
            else:
                cursor.insertText(clean_text)
        else:
            self.text_asr.setText(clean_text)

        self.text_asr.ensureCursorVisible()
        if self.chk_auto_copy.isChecked() and not self.is_creative_mode:
            self.on_copy()

    def handle_error(self, err_msg: str, error_type: str = ""):
        print(f"ERROR [{error_type}]: {err_msg}")
        self._cleanup_pending_wav()
        if self._active_session_mode == "quick":
            self._quick_state = "idle"
            self.trigger_manager.set_cancel_esc_active(False)
            self.btn_test_pill.setText("试一下悬浮窗")
            self.floating_pill.show_error(err_msg)
            if error_type == ERROR_LOADING:
                self.asr.check_health()
            return

        self._set_wb_status(f"失败：{err_msg[:36]}", "#dc2626")
        self.wb_status_label.setToolTip(err_msg)
        can_retry = bool(self.last_transcription_audio_path)
        self.btn_retry.setVisible(can_retry)
        self.btn_retry.setEnabled(can_retry)
        self.btn_record_start.setEnabled(True)
        self.btn_record_stop.setEnabled(False)
        self.btn_record_cancel.setEnabled(False)
        self.btn_exit_creative.setEnabled(True)
        self.volume_widget.hide()

    # ---- 板块 2：语音工作台逻辑 ----

    def _set_wb_status(self, text: str, color: str = "#64748b"):
        self.wb_status_label.setText(text)
        self.wb_status_label.setToolTip(text)
        self.wb_status_label.setStyleSheet(f"font-size: 11px; color: {color}; font-weight: 600;")

    def _auto_save_workbench_content(self):
        try:
            text = self.text_asr.toPlainText()
            if text.strip():
                with open(AUTO_SAVE_FILE, "w", encoding="utf-8") as f:
                    f.write(text)
        except Exception:
            pass

    def _load_auto_saved_workbench_content(self):
        try:
            if os.path.exists(AUTO_SAVE_FILE):
                with open(AUTO_SAVE_FILE, "r", encoding="utf-8") as f:
                    content = f.read()
                if content.strip():
                    self.text_asr.setText(content)
                    self._set_wb_status("已恢复上次工作台内容", "#f59e0b")
        except Exception:
            pass

    def on_wb_record_start(self):
        if self._quick_state != "idle":
            return
        self._active_session_mode = "workbench"
        if os.path.exists(TEMP_WAV_FILE):
            try:
                os.remove(TEMP_WAV_FILE)
            except OSError:
                pass
        self.btn_save_audio.setEnabled(False)
        self.record_start_time = time.time()
        self.wb_timer_label.setText("00:00")
        self.wb_timer_label.show()
        self.wb_timer.start(500)
        self.last_transcription_audio_path = None
        self.btn_retry.hide()
        self.btn_retry.setEnabled(False)
        self.recorder.start_recording()

    def on_wb_record_stop(self):
        self.wb_timer.stop()
        self.wb_timer_label.hide()
        self.recorder.stop_recording()

    def on_wb_record_cancel(self):
        self.wb_timer.stop()
        self.wb_timer_label.hide()
        self.recorder.cancel_recording()

    def _update_wb_timer(self):
        elapsed = int(time.time() - self.record_start_time)
        mins, secs = divmod(elapsed, 60)
        self.wb_timer_label.setText(f"{mins:02d}:{secs:02d}")

    def on_import_audio(self):
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "选择视频或音频文件",
            "",
            "音视频文件 (*.mp4 *.mkv *.mov *.webm *.wav *.mp3 *.flac *.ogg *.m4a *.aac);;"
            "视频文件 (*.mp4 *.mkv *.mov *.webm);;"
            "音频文件 (*.wav *.mp3 *.flac *.ogg *.m4a *.aac);;"
            "All Files (*)",
        )
        if file_path:
            self._cleanup_pending_wav()
            self._active_session_mode = "workbench"
            self._last_segments = []
            self.btn_export_timestamps.setEnabled(False)
            self.btn_export_timestamps.setText("导出时间戳")
            tip = "正在识别并对齐逐句时间戳..." if self.include_timestamps else "正在识别导入的音视频..."
            self._set_wb_status(tip, "#2563eb")
            self.last_transcription_audio_path = file_path
            self.btn_retry.hide()
            self.btn_retry.setEnabled(False)
            self._dispatch_transcribe(file_path)

    def _get_default_save_path(self, prefix: str, ext: str) -> str:
        folder = self.cfg.get("save_folder", "")
        save_dir = folder if (folder and os.path.isdir(folder)) else os.path.join(os.path.expanduser("~"), "Documents")
        return os.path.join(save_dir, f"{prefix}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.{ext}")

    def on_save_audio(self):
        if not os.path.exists(TEMP_WAV_FILE):
            self.handle_error("未找到录音文件")
            return
        file_path, _ = QFileDialog.getSaveFileName(
            self, "保存录音", self._get_default_save_path("录音", "wav"), "Audio Files (*.wav);;All Files (*)"
        )
        if file_path:
            try:
                shutil.copy2(TEMP_WAV_FILE, file_path)
                self._set_wb_status("录音已保存", "#16a34a")
            except Exception as exc:
                self.handle_error(f"保存录音失败: {exc}")

    def on_clear(self):
        self.text_asr.clear()
        self._last_segments = []
        self.btn_export_timestamps.setEnabled(False)
        self.btn_export_timestamps.setText("导出时间戳")
        self._set_wb_status("已清空", "#64748b")

    def on_timestamp_mode_toggled(self, checked: bool):
        self.include_timestamps = checked
        self._sync_timestamp_mode_to_asr()
        if checked:
            self._set_wb_status("已开启按句时间戳（识别后可导出 CSV/SRT/JSON）", "#16a34a")
        else:
            self._set_wb_status("已关闭时间戳", "#64748b")

    @staticmethod
    def _to_srt_tc(sec: float) -> str:
        return format_timecode(sec).replace(".", ",")

    def on_export_timestamps(self):
        if not self._last_segments:
            self._set_wb_status("暂无可导出的时间戳，请先开启“按句时间戳”并识别", "#f59e0b")
            return

        file_path, selected_filter = QFileDialog.getSaveFileName(
            self,
            "导出逐句时间戳",
            self._get_default_save_path("时间轴", "csv"),
            "CSV 表格 (*.csv);;SRT 字幕 (*.srt);;JSON 时间轴 (*.json)",
        )
        if not file_path:
            return

        ext = os.path.splitext(file_path)[1].lower()
        if not ext:
            if "SRT" in selected_filter:
                ext = ".srt"
            elif "JSON" in selected_filter:
                ext = ".json"
            else:
                ext = ".csv"
            file_path += ext

        try:
            if ext == ".csv":
                # UTF-8 with BOM so Windows Excel & downstream tools read Chinese cleanly
                with open(file_path, "w", encoding="utf-8-sig", newline="") as f:
                    writer = csv.writer(f)
                    writer.writerow(["序号", "开始秒", "结束秒", "时长秒", "开始时间码", "结束时间码", "文案"])
                    for seg in self._last_segments:
                        writer.writerow([
                            seg["index"],
                            f"{seg['start']:.3f}",
                            f"{seg['end']:.3f}",
                            f"{seg['duration']:.3f}",
                            seg["start_tc"],
                            seg["end_tc"],
                            seg["text"],
                        ])
            elif ext == ".srt":
                blocks = []
                for seg in self._last_segments:
                    blocks.append(
                        f"{seg['index']}\n"
                        f"{self._to_srt_tc(seg['start'])} --> {self._to_srt_tc(seg['end'])}\n"
                        f"{seg['text']}\n"
                    )
                with open(file_path, "w", encoding="utf-8") as f:
                    f.write("\n".join(blocks))
            else:
                with open(file_path, "w", encoding="utf-8") as f:
                    json.dump(
                        {
                            "model": self._engine_badge_name(),
                            "segment_count": len(self._last_segments),
                            "segments": self._last_segments,
                        },
                        f,
                        ensure_ascii=False,
                        indent=2,
                    )
            self._set_wb_status(f"已导出 {len(self._last_segments)} 句时间戳 ({ext.upper()})", "#16a34a")
        except Exception as exc:
            self.handle_error(f"导出时间戳失败: {exc}")

    def on_retry_transcription(self):
        if not self.last_transcription_audio_path:
            return
        if not self.last_transcription_audio_path.startswith(("http://", "https://")):
            if not os.path.exists(self.last_transcription_audio_path):
                self._set_wb_status("上次录音文件不存在", "#dc2626")
                return
        self._active_session_mode = "workbench"
        self._set_wb_status("正在重试识别...", "#2563eb")
        self.btn_retry.setEnabled(False)
        self._dispatch_transcribe(self.last_transcription_audio_path)

    def on_copy(self):
        if copy_to_clipboard(self.text_asr.toPlainText()):
            self._set_wb_status("已复制到剪贴板", "#16a34a")

    def enter_creative_mode(self):
        self.is_creative_mode = True
        self.format_toolbar_widget.show()
        self.btn_creative.hide()
        self.btn_copy.hide()
        self.chk_auto_copy.hide()
        self.resize(700, 560)

    def exit_creative_mode(self):
        reply = QMessageBox.question(
            self,
            "退出创作模式",
            "退出创作模式后，当前编辑区内容将清空，是否确认？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply == QMessageBox.Yes:
            self.is_creative_mode = False
            self.format_toolbar_widget.hide()
            self.btn_creative.show()
            self.btn_copy.show()
            self.chk_auto_copy.show()
            self.text_asr.clear()
            self.resize(560, 510)

    def toggle_bold(self):
        self.text_asr.setFontWeight(700 if self.btn_bold.isChecked() else 400)

    def toggle_italic(self):
        self.text_asr.setFontItalic(self.btn_italic.isChecked())

    def toggle_underline(self):
        self.text_asr.setFontUnderline(self.btn_underline.isChecked())

    def change_font_size(self, size_str: str):
        try:
            self.text_asr.setFontPointSize(float(size_str))
        except ValueError:
            pass

    def update_format_buttons(self):
        self.btn_bold.setChecked(self.text_asr.fontWeight() >= 700)
        self.btn_italic.setChecked(self.text_asr.fontItalic())
        self.btn_underline.setChecked(self.text_asr.fontUnderline())
        size = self.text_asr.fontPointSize()
        if size > 0:
            self.combo_font_size.blockSignals(True)
            idx = self.combo_font_size.findText(str(int(size)))
            if idx >= 0:
                self.combo_font_size.setCurrentIndex(idx)
            self.combo_font_size.blockSignals(False)

    def on_import_text(self):
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "导入文本文件",
            "",
            "文本文件 (*.txt *.docx);;TXT 文件 (*.txt);;Word 文件 (*.docx);;All Files (*)",
        )
        if not file_path:
            return
        cursor = self.text_asr.textCursor()
        try:
            if file_path.lower().endswith(".docx"):
                from docx import Document

                doc = Document(file_path)
                html_parts = []
                for para in doc.paragraphs:
                    runs_html = []
                    for run in para.runs:
                        t = (
                            run.text.replace("&", "&amp;")
                            .replace("<", "&lt;")
                            .replace(">", "&gt;")
                            .replace("\n", "<br>")
                        )
                        pt = (run.font.size.pt if run.font and run.font.size else None) or (
                            run.style.font.size.pt if run.style and run.style.font and run.style.font.size else None
                        )
                        if pt:
                            t = f"<span style='font-size:{pt}pt;'>{t}</span>"
                        if run.bold:
                            t = f"<b>{t}</b>"
                        if run.italic:
                            t = f"<i>{t}</i>"
                        if run.underline:
                            t = f"<u>{t}</u>"
                        runs_html.append(t)
                    p_html = "".join(runs_html)
                    html_parts.append(f"<p>{p_html}</p>" if p_html.strip() else "<br>")
                cursor.insertHtml("".join(html_parts))
            else:
                with open(file_path, "r", encoding="utf-8") as f:
                    cursor.insertText(f.read())
            self._set_wb_status("文本已导入", "#16a34a")
            self.text_asr.setFocus()
        except Exception as exc:
            self.handle_error(f"导入文本失败: {exc}")

    def on_save_txt(self):
        text = self.text_asr.toPlainText()
        if not text.strip():
            self._set_wb_status("没有可保存的内容", "#f59e0b")
            return
        file_path, _ = QFileDialog.getSaveFileName(
            self, "保存为 TXT 文件", self._get_default_save_path("语音识别", "txt"), "Text Files (*.txt);;All Files (*)"
        )
        if file_path:
            try:
                with open(file_path, "w", encoding="utf-8") as f:
                    f.write(text)
                self._set_wb_status("已保存为 TXT", "#16a34a")
            except Exception as exc:
                self.handle_error(f"保存 TXT 失败: {exc}")

    def on_save_word(self):
        text = self.text_asr.toPlainText()
        if not text.strip():
            self._set_wb_status("没有可保存的内容", "#f59e0b")
            return
        file_path, _ = QFileDialog.getSaveFileName(
            self, "保存为 Word 文件", self._get_default_save_path("语音识别", "docx"), "Word Files (*.docx);;All Files (*)"
        )
        if file_path:
            try:
                from docx import Document

                doc = Document()
                text_doc = self.text_asr.document()
                for i in range(text_doc.blockCount()):
                    block = text_doc.findBlockByNumber(i)
                    p = doc.add_paragraph()
                    it = block.begin()
                    while not it.atEnd():
                        frag = it.fragment()
                        if frag.isValid():
                            run = p.add_run(frag.text())
                            cf = frag.charFormat()
                            if cf.fontWeight() >= 700:
                                run.bold = True
                            if cf.fontItalic():
                                run.italic = True
                            if cf.fontUnderline():
                                run.underline = True
                        it += 1
                doc.save(file_path)
                self._set_wb_status("已保存为 Word", "#16a34a")
            except Exception as exc:
                self.handle_error(f"保存 Word 失败: {exc}")

    # ---- 设置与退出 ----

    def open_settings(self):
        self.trigger_manager.stop()
        try:
            dlg = SettingsDialog(
                self,
                dict(self.cfg),
                open_log_callback=self.backend_mgr.open_log_file,
            )
            if dlg.exec() == SettingsDialog.Accepted:
                self._apply_settings(dlg.get_settings())
            else:
                self._apply_trigger_config()
        except Exception as exc:
            import traceback

            traceback.print_exc()
            print(f"打开设置失败: {exc}")
            self._apply_trigger_config()

    def _apply_settings(self, new_settings: dict):
        old_provider = self.cfg.get("asr_provider")
        old_url = self.cfg.get("local_backend_url")
        old_key = self.cfg.get("doubao_api_key")
        old_openai_url = self.cfg.get("openai_base_url")
        old_openai_key = self.cfg.get("openai_api_key")
        old_openai_model = self.cfg.get("openai_model")
        old_openai_lang = self.cfg.get("openai_language")
        old_mic = self.cfg.get("microphone_device")
        old_corpus_dir = self.cfg.get("corpus_dir", "")

        self.cfg = save_settings(new_settings)

        if self.cfg.get("microphone_device") != old_mic:
            self.recorder.set_device(self._resolve_mic_device_index(self.cfg.get("microphone_device", "")))

        if self.cfg.get("corpus_dir", "") != old_corpus_dir:
            self.corpus.set_corpus_dir(self.cfg.get("corpus_dir", ""))
            self._refresh_corpus_badge()
            self._load_quick_history_from_corpus()

        if (
            self.cfg.get("asr_provider") != old_provider
            or self.cfg.get("local_backend_url") != old_url
            or self.cfg.get("doubao_api_key") != old_key
            or self.cfg.get("openai_base_url") != old_openai_url
            or self.cfg.get("openai_api_key") != old_openai_key
            or self.cfg.get("openai_model") != old_openai_model
            or self.cfg.get("openai_language") != old_openai_lang
        ):
            self._switch_asr_client()

        self._apply_trigger_config()

    def quit_app(self):
        reply = QMessageBox.question(
            self,
            "退出程序",
            "确认退出说记 QuickSpeak 吗？退出时会自动关闭本地识别服务并释放全部显存。",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply == QMessageBox.Yes:
            self.health_poll_timer.stop()
            self.trigger_manager.stop()
            self.floating_pill.hide_indicator()
            self.backend_mgr.stop()
            self.tray_icon.hide()
            self._cleanup_temp_files()
            QApplication.quit()
