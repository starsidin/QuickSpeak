import os
import threading

import requests
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from config import APP_AUTHOR, APP_DISPLAY_NAME, APP_NAME, APP_VERSION
from input_hook import (
    PRESET_TRIGGERS,
    TriggerCaptureSession,
    format_trigger_label,
    normalize_trigger_key,
)


class MicTestThread(QThread):
    level_updated = Signal(int)
    finished_signal = Signal(bool, str)

    def __init__(self, device_index=None, duration=4.0, parent=None):
        super().__init__(parent)
        self.device_index = device_index
        self.duration = duration
        self._stop_flag = False

    def stop(self):
        self._stop_flag = True

    def run(self):
        try:
            import time

            import numpy as np
            import sounddevice as sd

            found_sound = False

            def callback(indata, frames, time_info, status):
                nonlocal found_sound
                if self._stop_flag:
                    raise sd.CallbackStop()
                amp = float(np.abs(indata).mean()) * 100.0
                level = min(int(amp * 5.0), 100)
                self.level_updated.emit(level)
                if amp > 0.01:
                    found_sound = True

            with sd.InputStream(
                samplerate=16000,
                channels=1,
                blocksize=1024,
                callback=callback,
                device=self.device_index,
            ):
                start = time.time()
                while time.time() - start < self.duration and not self._stop_flag:
                    QThread.msleep(50)

            if found_sound:
                self.finished_signal.emit(True, "麦克风正常，检测到声音输入")
            else:
                self.finished_signal.emit(False, "未检测到声音，请检查麦克风权限或静音开关")
        except Exception as exc:
            self.finished_signal.emit(False, f"麦克风测试失败: {exc}")


class SettingsDialog(QDialog):
    """设置弹窗：快捷输入、识别引擎（Qwen3-ASR 0.6B + 豆包 2.0 + OpenAI 兼容 API）、音频与文件、关于"""

    _backend_test_done = Signal(bool, str)
    _doubao_test_done = Signal(bool, str)
    _openai_test_done = Signal(bool, str)

    def __init__(self, parent=None, current_settings=None, open_log_callback=None):
        super().__init__(parent)
        self.setWindowTitle(f"{APP_DISPLAY_NAME} 设置")
        self.setWindowFlags(self.windowFlags() | Qt.WindowStaysOnTopHint)
        self.setMinimumSize(560, 580)
        self._open_log_callback = open_log_callback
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
                border: 1px solid transparent;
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
            QGroupBox {
                font-weight: 600;
                font-size: 12px;
                color: #1e293b;
                border: 1px solid #e2e8f0;
                border-radius: 8px;
                margin-top: 12px;
                padding: 14px 12px 10px 12px;
                background-color: #fcfdff;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 12px;
                padding: 0 6px;
            }
            QLabel { color: #475569; font-size: 12px; }
            QPushButton {
                background-color: #2563eb;
                color: #ffffff;
                border: none;
                padding: 7px 14px;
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
            QLineEdit, QComboBox {
                background-color: #ffffff;
                color: #0f172a;
                border: 1px solid #cbd5e1;
                border-radius: 6px;
                padding: 6px 10px;
                font-size: 12px;
            }
            QCheckBox { color: #334155; font-size: 12px; spacing: 8px; }
            QProgressBar { border: 1px solid #e2e8f0; border-radius: 6px; background-color: #f1f5f9; }
            QProgressBar::chunk { background-color: #2563eb; border-radius: 5px; }
            """
        )

        self.settings = dict(current_settings or {})
        self._trigger_key = normalize_trigger_key(self.settings.get("trigger_key", "mouse_x1"))
        self._capture_session = TriggerCaptureSession(self)
        self._capture_session.captured.connect(self._on_trigger_captured)
        self._capture_session.canceled.connect(self._on_trigger_capture_canceled)
        self._capturing = False
        self._mic_test_thread = None

        self._backend_test_done.connect(self._on_backend_test_result)
        self._doubao_test_done.connect(self._on_doubao_test_result)
        self._openai_test_done.connect(self._on_openai_test_result)
        self.init_ui()

    def init_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.setContentsMargins(16, 14, 16, 14)

        self.tab_widget = QTabWidget()

        quick_page = QWidget()
        self._init_quick_input_tab(quick_page)
        self.tab_widget.addTab(quick_page, "快捷输入")

        engine_page = QWidget()
        self._init_engine_tab(engine_page)
        self.tab_widget.addTab(engine_page, "识别引擎")

        audio_page = QWidget()
        self._init_audio_tab(audio_page)
        self.tab_widget.addTab(audio_page, "音频与文件")

        about_page = QWidget()
        self._init_about_tab(about_page)
        self.tab_widget.addTab(about_page, "关于")

        layout.addWidget(self.tab_widget)

        btn_row = QHBoxLayout()
        btn_row.addStretch()

        btn_cancel = QPushButton("取消")
        btn_cancel.setProperty("secondary", True)
        btn_cancel.clicked.connect(self.reject)

        btn_save = QPushButton("保存并生效")
        btn_save.clicked.connect(self._on_save)

        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_save)
        layout.addLayout(btn_row)

    # ---- Tab 1: 快捷输入 ----

    def _init_quick_input_tab(self, page: QWidget):
        layout = QVBoxLayout(page)
        layout.setSpacing(12)
        layout.setContentsMargins(16, 16, 16, 16)

        trigger_group = QGroupBox("全局触发方式（鼠标侧键 / 可编程按键）")
        tg_layout = QVBoxLayout(trigger_group)
        tg_layout.setSpacing(10)

        self.chk_quick_enabled = QCheckBox("启用全局快捷语音输入（推荐开启）")
        self.chk_quick_enabled.setChecked(bool(self.settings.get("quick_input_enabled", True)))
        tg_layout.addWidget(self.chk_quick_enabled)

        key_row = QHBoxLayout()
        key_row.addWidget(QLabel("触发按键："))
        self.combo_trigger_preset = QComboBox()
        for code, label in PRESET_TRIGGERS:
            self.combo_trigger_preset.addItem(label, code)
        self._sync_trigger_combo(self._trigger_key)
        self.combo_trigger_preset.currentIndexChanged.connect(self._on_preset_changed)
        key_row.addWidget(self.combo_trigger_preset, 1)

        self.btn_capture_trigger = QPushButton("录制按键/侧键")
        self.btn_capture_trigger.setProperty("secondary", True)
        self.btn_capture_trigger.setCheckable(True)
        self.btn_capture_trigger.clicked.connect(self._toggle_capture_trigger)
        key_row.addWidget(self.btn_capture_trigger)
        tg_layout.addLayout(key_row)

        self.lbl_capture_hint = QLabel(
            f"当前绑定：{format_trigger_label(self._trigger_key)}。"
            "支持鼠标侧键 1/2 及通过驱动映射为 F13~F24 等键盘键的可编程侧键。"
        )
        self.lbl_capture_hint.setStyleSheet("font-size: 11px; color: #64748b;")
        self.lbl_capture_hint.setWordWrap(True)
        tg_layout.addWidget(self.lbl_capture_hint)

        mode_row = QHBoxLayout()
        mode_row.addWidget(QLabel("交互方式："))
        self.combo_trigger_mode = QComboBox()
        self.combo_trigger_mode.addItem("按一下开始，再按一下结束（推荐）", "toggle")
        self.combo_trigger_mode.addItem("按住说话，松开结束", "hold")
        cur_mode = self.settings.get("trigger_mode", "toggle")
        self.combo_trigger_mode.setCurrentIndex(0 if cur_mode == "toggle" else 1)
        mode_row.addWidget(self.combo_trigger_mode, 1)
        tg_layout.addLayout(mode_row)

        self.chk_suppress_side = QCheckBox("拦截鼠标侧键原功能（防止浏览器/编辑器误触发后退或前进）")
        self.chk_suppress_side.setChecked(bool(self.settings.get("suppress_side_button", True)))
        tg_layout.addWidget(self.chk_suppress_side)

        layout.addWidget(trigger_group)

        paste_group = QGroupBox("上屏与剪贴板行为")
        pg_layout = QVBoxLayout(paste_group)
        pg_layout.setSpacing(8)

        self.chk_auto_paste = QCheckBox("识别完成后自动输入到当前光标所在的输入框")
        self.chk_auto_paste.setChecked(bool(self.settings.get("auto_paste", True)))
        pg_layout.addWidget(self.chk_auto_paste)

        self.chk_restore_clip = QCheckBox("自动上屏后恢复原有剪贴板文本（避免覆盖已复制内容）")
        self.chk_restore_clip.setChecked(bool(self.settings.get("restore_clipboard", True)))
        pg_layout.addWidget(self.chk_restore_clip)

        tip = QLabel("提示：录音过程中按 Esc 键或点击悬浮窗右侧 × 可随时取消本次识别。")
        tip.setStyleSheet("font-size: 11px; color: #64748b;")
        pg_layout.addWidget(tip)

        layout.addWidget(paste_group)
        layout.addStretch()

    def _sync_trigger_combo(self, trigger_code: str):
        self.combo_trigger_preset.blockSignals(True)
        idx = self.combo_trigger_preset.findData(trigger_code)
        if idx >= 0:
            self.combo_trigger_preset.setCurrentIndex(idx)
        else:
            label = f"自定义：{format_trigger_label(trigger_code)}"
            self.combo_trigger_preset.addItem(label, trigger_code)
            self.combo_trigger_preset.setCurrentIndex(self.combo_trigger_preset.count() - 1)
        self.combo_trigger_preset.blockSignals(False)

    def _on_preset_changed(self, _index: int):
        data = self.combo_trigger_preset.currentData()
        if data:
            self._trigger_key = normalize_trigger_key(data)
            self.lbl_capture_hint.setText(f"当前绑定：{format_trigger_label(self._trigger_key)}")

    def _toggle_capture_trigger(self):
        if self._capturing:
            self._capturing = False
            self._capture_session.stop()
            self.btn_capture_trigger.setChecked(False)
            self.btn_capture_trigger.setText("录制按键/侧键")
            self.lbl_capture_hint.setText(f"当前绑定：{format_trigger_label(self._trigger_key)}")
        else:
            self._capturing = True
            self.btn_capture_trigger.setChecked(True)
            self.btn_capture_trigger.setText("请按下侧键或键盘键...")
            self.lbl_capture_hint.setText("等待捕获中：请直接按下鼠标侧键或任意键盘按键（按 Esc 取消）")
            self._capture_session.start()

    def _on_trigger_captured(self, key_code: str):
        self._capturing = False
        self._trigger_key = normalize_trigger_key(key_code)
        self.btn_capture_trigger.setChecked(False)
        self.btn_capture_trigger.setText("录制按键/侧键")
        self._sync_trigger_combo(self._trigger_key)
        self.lbl_capture_hint.setText(f"已捕获并绑定：{format_trigger_label(self._trigger_key)}")

    def _on_trigger_capture_canceled(self):
        self._capturing = False
        self.btn_capture_trigger.setChecked(False)
        self.btn_capture_trigger.setText("录制按键/侧键")
        self.lbl_capture_hint.setText(f"已取消录制，保持：{format_trigger_label(self._trigger_key)}")

    # ---- Tab 2: 识别引擎 ----

    def _init_engine_tab(self, page: QWidget):
        outer_layout = QVBoxLayout(page)
        outer_layout.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; }")

        container = QWidget()
        container.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(container)
        layout.setSpacing(10)
        layout.setContentsMargins(16, 14, 16, 14)

        provider_group = QGroupBox("识别引擎（本地千问 0.6B / 豆包语音 2.0 / OpenAI 兼容 API）")
        pv_layout = QVBoxLayout(provider_group)
        pv_layout.setSpacing(8)

        pv_row = QHBoxLayout()
        pv_row.addWidget(QLabel("当前引擎："))
        self.combo_asr = QComboBox()
        self.combo_asr.addItem("本地千问 Qwen3-ASR-0.6B（BF16 · 约 2GB 显存）", "local")
        self.combo_asr.addItem("豆包语音模型 2.0（云端 API · volc.seedasr.auc）", "doubao")
        self.combo_asr.addItem("OpenAI 兼容语音 API（硅基流动 / Groq / OpenAI / 自定义）", "openai")

        cur_provider = self.settings.get("asr_provider", "local")
        idx = self.combo_asr.findData(cur_provider)
        self.combo_asr.setCurrentIndex(idx if idx >= 0 else 0)

        pv_row.addWidget(self.combo_asr, 1)
        pv_layout.addLayout(pv_row)

        self.chk_auto_start = QCheckBox("打开软件时自动后台静默启动本地后端（无命令行黑框）")
        self.chk_auto_start.setChecked(bool(self.settings.get("auto_start_backend", True)))
        pv_layout.addWidget(self.chk_auto_start)

        self.chk_stop_on_cloud = QCheckBox("切换到云端 API（豆包 / OpenAI 兼容）时自动停止本地后端（立即释放显存）")
        self.chk_stop_on_cloud.setChecked(bool(self.settings.get("stop_backend_on_cloud", True)))
        pv_layout.addWidget(self.chk_stop_on_cloud)

        layout.addWidget(provider_group)

        qwen_group = QGroupBox("千问后端服务地址（本地自动托管，也支持填远程服务器）")
        q_layout = QVBoxLayout(qwen_group)
        q_row = QHBoxLayout()
        self.txt_backend_url = QLineEdit(self.settings.get("local_backend_url", "http://127.0.0.1:8000"))
        self.txt_backend_url.setPlaceholderText("http://127.0.0.1:8000")
        q_row.addWidget(self.txt_backend_url, 1)

        self.btn_test_backend = QPushButton("测试连接")
        self.btn_test_backend.setProperty("secondary", True)
        self.btn_test_backend.clicked.connect(self._test_backend_connection)
        q_row.addWidget(self.btn_test_backend)

        btn_log = QPushButton("查看日志")
        btn_log.setProperty("secondary", True)
        btn_log.clicked.connect(self._open_backend_log)
        q_row.addWidget(btn_log)
        q_layout.addLayout(q_row)

        self.lbl_backend_test = QLabel("填 localhost/127.0.0.1 时由前端自动静默启停；填远程 IP 时直连远程服务。")
        self.lbl_backend_test.setStyleSheet("font-size: 11px; color: #64748b;")
        self.lbl_backend_test.setWordWrap(True)
        q_layout.addWidget(self.lbl_backend_test)
        layout.addWidget(qwen_group)

        doubao_group = QGroupBox("豆包语音模型 2.0 云端 API 配置（volc.seedasr.auc）")
        d_layout = QVBoxLayout(doubao_group)
        d_row = QHBoxLayout()
        d_row.addWidget(QLabel("API Key："))
        self.txt_doubao_key = QLineEdit(self.settings.get("doubao_api_key", ""))
        self.txt_doubao_key.setEchoMode(QLineEdit.Password)
        self.txt_doubao_key.setPlaceholderText("输入火山引擎 / 豆包语音模型 2.0 API Key")
        d_row.addWidget(self.txt_doubao_key, 1)

        self.btn_toggle_key = QPushButton("显示")
        self.btn_toggle_key.setProperty("secondary", True)
        self.btn_toggle_key.setCheckable(True)
        self.btn_toggle_key.clicked.connect(self._toggle_api_key_visibility)
        d_row.addWidget(self.btn_toggle_key)

        self.btn_test_doubao = QPushButton("测试连接")
        self.btn_test_doubao.setProperty("secondary", True)
        self.btn_test_doubao.clicked.connect(self._test_doubao_connection)
        d_row.addWidget(self.btn_test_doubao)
        d_layout.addLayout(d_row)

        self.lbl_doubao_test = QLabel("使用豆包语音大模型 2.0 (volc.seedasr.auc)，支持词库热词注入与按句时间戳。")
        self.lbl_doubao_test.setStyleSheet("font-size: 11px; color: #64748b;")
        self.lbl_doubao_test.setWordWrap(True)
        d_layout.addWidget(self.lbl_doubao_test)
        layout.addWidget(doubao_group)

        openai_group = QGroupBox("OpenAI 兼容语音 API 配置（/v1/audio/transcriptions）")
        o_layout = QVBoxLayout(openai_group)
        o_layout.setSpacing(8)

        o_preset_row = QHBoxLayout()
        o_preset_row.addWidget(QLabel("常用预设："))
        self.combo_openai_preset = QComboBox()
        self.combo_openai_preset.addItem("选择预设快速填充（不覆盖 API Key）...", None)
        self.combo_openai_preset.addItem(
            "硅基流动 SiliconFlow（FunAudioLLM/SenseVoiceSmall）",
            ("https://api.siliconflow.cn/v1", "FunAudioLLM/SenseVoiceSmall"),
        )
        self.combo_openai_preset.addItem(
            "Groq（whisper-large-v3-turbo）",
            ("https://api.groq.com/openai/v1", "whisper-large-v3-turbo"),
        )
        self.combo_openai_preset.addItem(
            "OpenAI 官方（whisper-1）",
            ("https://api.openai.com/v1", "whisper-1"),
        )
        self.combo_openai_preset.addItem(
            "OpenAI 官方（gpt-4o-mini-transcribe）",
            ("https://api.openai.com/v1", "gpt-4o-mini-transcribe"),
        )
        self.combo_openai_preset.addItem(
            "本地 / 自建 Faster-Whisper / Speaches",
            ("http://127.0.0.1:8001/v1", "whisper-1"),
        )
        self.combo_openai_preset.currentIndexChanged.connect(self._on_openai_preset_selected)
        o_preset_row.addWidget(self.combo_openai_preset, 1)
        o_layout.addLayout(o_preset_row)

        o_url_row = QHBoxLayout()
        o_url_row.addWidget(QLabel("Base URL："))
        self.txt_openai_url = QLineEdit(self.settings.get("openai_base_url", "https://api.openai.com/v1"))
        self.txt_openai_url.setPlaceholderText("https://api.openai.com/v1")
        o_url_row.addWidget(self.txt_openai_url, 1)
        o_layout.addLayout(o_url_row)

        o_key_row = QHBoxLayout()
        o_key_row.addWidget(QLabel("API Key："))
        self.txt_openai_key = QLineEdit(self.settings.get("openai_api_key", ""))
        self.txt_openai_key.setEchoMode(QLineEdit.Password)
        self.txt_openai_key.setPlaceholderText("sk-...（本地免鉴权服务可留空）")
        o_key_row.addWidget(self.txt_openai_key, 1)

        self.btn_toggle_openai_key = QPushButton("显示")
        self.btn_toggle_openai_key.setProperty("secondary", True)
        self.btn_toggle_openai_key.setCheckable(True)
        self.btn_toggle_openai_key.clicked.connect(self._toggle_openai_key_visibility)
        o_key_row.addWidget(self.btn_toggle_openai_key)

        self.btn_test_openai = QPushButton("测试连接")
        self.btn_test_openai.setProperty("secondary", True)
        self.btn_test_openai.clicked.connect(self._test_openai_connection)
        o_key_row.addWidget(self.btn_test_openai)
        o_layout.addLayout(o_key_row)

        o_model_row = QHBoxLayout()
        o_model_row.addWidget(QLabel("模型名："))
        self.txt_openai_model = QLineEdit(self.settings.get("openai_model", "whisper-1"))
        self.txt_openai_model.setPlaceholderText("whisper-1 / FunAudioLLM/SenseVoiceSmall")
        o_model_row.addWidget(self.txt_openai_model, 1)

        o_model_row.addWidget(QLabel("语言："))
        self.txt_openai_lang = QLineEdit(self.settings.get("openai_language", ""))
        self.txt_openai_lang.setMaximumWidth(95)
        self.txt_openai_lang.setPlaceholderText("留空自动")
        o_model_row.addWidget(self.txt_openai_lang)
        o_layout.addLayout(o_model_row)

        self.lbl_openai_test = QLabel("兼容任意 OpenAI /v1/audio/transcriptions 接口，支持词库热词 prompt 与时间戳导出。")
        self.lbl_openai_test.setStyleSheet("font-size: 11px; color: #64748b;")
        self.lbl_openai_test.setWordWrap(True)
        o_layout.addWidget(self.lbl_openai_test)
        layout.addWidget(openai_group)
        layout.addStretch()

        scroll.setWidget(container)
        outer_layout.addWidget(scroll)

    def _open_backend_log(self):
        if callable(self._open_log_callback):
            self._open_log_callback()

    def _toggle_api_key_visibility(self, checked: bool):
        self.txt_doubao_key.setEchoMode(QLineEdit.Normal if checked else QLineEdit.Password)
        self.btn_toggle_key.setText("隐藏" if checked else "显示")

    def _test_backend_connection(self):
        url = self.txt_backend_url.text().strip().rstrip("/")
        if not url:
            self._on_backend_test_result(False, "请先填写后端地址")
            return
        self.btn_test_backend.setEnabled(False)
        self.lbl_backend_test.setText("正在连接测试...")
        self.lbl_backend_test.setStyleSheet("font-size: 11px; color: #2563eb;")

        def _worker():
            try:
                sess = requests.Session()
                low = url.lower()
                if "127.0.0.1" in low or "localhost" in low or "[::1]" in low:
                    sess.trust_env = False
                for path in ("/v1/health", "/health", "/v1/models", "/models"):
                    try:
                        resp = sess.get(f"{url}{path}", timeout=2.5)
                        if resp.status_code == 200:
                            data = resp.json()
                            st = data.get("status", "ready")
                            model = data.get("model", "Qwen3-ASR")
                            vram = data.get("vram_reserved_mb") or data.get("vram_allocated_mb") or 0
                            dtype = data.get("dtype", "")
                            extra = []
                            if dtype:
                                extra.append(dtype)
                            if vram:
                                extra.append(f"显存 {float(vram)/1024:.2f} GB")
                            suffix = f" ({', '.join(extra)})" if extra else ""
                            if st in ("loading", "warming_up"):
                                self._backend_test_done.emit(True, f"已连接，{model} 正在加载/预热中{suffix}")
                            else:
                                self._backend_test_done.emit(True, f"连接成功：{model} 已就绪{suffix}")
                            return
                    except requests.exceptions.ConnectionError:
                        raise
                    except Exception:
                        continue
                self._backend_test_done.emit(False, "服务已响应但未找到健康检查接口")
            except requests.exceptions.ConnectionError:
                self._backend_test_done.emit(False, "尚未连接，请确认服务已启动或点击查看日志")
            except Exception as exc:
                self._backend_test_done.emit(False, f"连接失败: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _on_backend_test_result(self, ok: bool, msg: str):
        self.btn_test_backend.setEnabled(True)
        color = "#16a34a" if ok else "#dc2626"
        self.lbl_backend_test.setText(("✓ " if ok else "✗ ") + msg)
        self.lbl_backend_test.setStyleSheet(f"font-size: 11px; color: {color};")

    def _test_doubao_connection(self):
        api_key = self.txt_doubao_key.text().strip()
        if not api_key:
            self._on_doubao_test_result(False, "请先填写豆包 2.0 API Key")
            return
        self.btn_test_doubao.setEnabled(False)
        self.lbl_doubao_test.setText("正在验证豆包语音模型 2.0 连接...")
        self.lbl_doubao_test.setStyleSheet("font-size: 11px; color: #2563eb;")

        def _worker():
            import base64
            import io
            import uuid
            import wave

            try:
                buf = io.BytesIO()
                with wave.open(buf, "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(16000)
                    wf.writeframes(b"\x00\x00" * 4000)
                task_id = str(uuid.uuid4())
                headers = {
                    "Content-Type": "application/json",
                    "x-api-key": api_key,
                    "X-Api-Resource-Id": "volc.seedasr.auc",
                    "X-Api-Request-Id": task_id,
                    "X-Api-Sequence": "-1",
                }
                payload = {
                    "user": {"uid": "豆包语音"},
                    "audio": {
                        "data": base64.b64encode(buf.getvalue()).decode("utf-8"),
                        "format": "wav",
                        "codec": "raw",
                        "rate": 16000,
                        "bits": 16,
                        "channel": 1,
                    },
                    "request": {
                        "model_name": "bigmodel",
                        "enable_itn": True,
                        "enable_punc": False,
                        "show_utterances": False,
                    },
                }
                resp = requests.post(
                    "https://openspeech.bytedance.com/api/v3/auc/bigmodel/submit",
                    headers=headers,
                    json=payload,
                    timeout=15,
                )
                code = (resp.headers.get("X-Api-Status-Code") or "").strip()
                msg = (resp.headers.get("X-Api-Message") or "").strip()
                if resp.status_code == 401 or code == "45000010":
                    self._doubao_test_done.emit(False, "API Key 无效或未开通豆包语音 2.0 权限")
                elif resp.status_code == 200 and (not code or code == "20000000"):
                    self._doubao_test_done.emit(True, "连接成功：豆包语音模型 2.0 (volc.seedasr.auc) 可用")
                else:
                    self._doubao_test_done.emit(False, f"验证失败: HTTP {resp.status_code} ({code}) {msg}")
            except requests.exceptions.ConnectionError:
                self._doubao_test_done.emit(False, "网络不可用，无法连接豆包 API")
            except Exception as exc:
                self._doubao_test_done.emit(False, f"验证异常: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _on_doubao_test_result(self, ok: bool, msg: str):
        self.btn_test_doubao.setEnabled(True)
        color = "#16a34a" if ok else "#dc2626"
        self.lbl_doubao_test.setText(("✓ " if ok else "✗ ") + msg)
        self.lbl_doubao_test.setStyleSheet(f"font-size: 11px; color: {color};")

    def _toggle_openai_key_visibility(self, checked: bool):
        self.txt_openai_key.setEchoMode(QLineEdit.Normal if checked else QLineEdit.Password)
        self.btn_toggle_openai_key.setText("隐藏" if checked else "显示")

    def _on_openai_preset_selected(self, index: int):
        data = self.combo_openai_preset.itemData(index)
        if not data:
            return
        base_url, model = data
        self.txt_openai_url.setText(base_url)
        self.txt_openai_model.setText(model)
        self.combo_openai_preset.blockSignals(True)
        self.combo_openai_preset.setCurrentIndex(0)
        self.combo_openai_preset.blockSignals(False)

    def _test_openai_connection(self):
        base_url = self.txt_openai_url.text().strip().rstrip("/")
        api_key = self.txt_openai_key.text().strip()
        model = self.txt_openai_model.text().strip() or "whisper-1"
        if not base_url:
            self._on_openai_test_result(False, "请先填写 Base URL")
            return
        low = base_url.lower()
        is_local = any(host in low for host in ("127.0.0.1", "localhost", "[::1]"))
        if not api_key and not is_local:
            self._on_openai_test_result(False, "请先填写 API Key")
            return

        self.btn_test_openai.setEnabled(False)
        self.lbl_openai_test.setText("正在验证 OpenAI 兼容接口...")
        self.lbl_openai_test.setStyleSheet("font-size: 11px; color: #2563eb;")

        def _worker():
            try:
                sess = requests.Session()
                if is_local:
                    sess.trust_env = False

                norm = base_url
                for suffix in ("/audio/transcriptions",):
                    if norm.endswith(suffix):
                        norm = norm[: -len(suffix)]
                if norm.endswith("/v1") or "/v1/" in norm:
                    model_urls = [f"{norm}/models"]
                else:
                    model_urls = [f"{norm}/v1/models", f"{norm}/models"]

                headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
                resp = None
                for url in model_urls:
                    resp = sess.get(url, headers=headers, timeout=10)
                    if resp.status_code not in (404, 405):
                        break

                if resp is None:
                    self._openai_test_done.emit(False, "未获取到响应，请检查地址")
                elif resp.status_code == 200:
                    self._openai_test_done.emit(True, f"连接成功：服务可用（模型 {model}）")
                elif resp.status_code in (401, 403):
                    self._openai_test_done.emit(False, f"鉴权失败 (HTTP {resp.status_code})，请检查 API Key")
                elif resp.status_code in (404, 405):
                    self._openai_test_done.emit(True, "服务已连通（未开放 /models 列表，可直接保存后试录验证）")
                else:
                    detail = (resp.text or "").strip()[:120]
                    self._openai_test_done.emit(False, f"验证失败: HTTP {resp.status_code} - {detail}")
            except requests.exceptions.ConnectionError:
                self._openai_test_done.emit(False, "无法连接到该接口地址，请检查网络或 URL")
            except requests.exceptions.Timeout:
                self._openai_test_done.emit(False, "连接超时，请检查网络或代理设置")
            except Exception as exc:
                self._openai_test_done.emit(False, f"验证异常: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _on_openai_test_result(self, ok: bool, msg: str):
        self.btn_test_openai.setEnabled(True)
        color = "#16a34a" if ok else "#dc2626"
        self.lbl_openai_test.setText(("✓ " if ok else "✗ ") + msg)
        self.lbl_openai_test.setStyleSheet(f"font-size: 11px; color: {color};")

    # ---- Tab 3: 音频与文件 ----

    def _init_audio_tab(self, page: QWidget):
        layout = QVBoxLayout(page)
        layout.setSpacing(12)
        layout.setContentsMargins(16, 16, 16, 16)

        mic_group = QGroupBox("麦克风输入设备")
        mic_layout = QVBoxLayout(mic_group)

        mic_row = QHBoxLayout()
        mic_row.addWidget(QLabel("输入设备："))
        self.combo_mic = QComboBox()
        mic_row.addWidget(self.combo_mic, 1)

        btn_refresh = QPushButton("刷新")
        btn_refresh.setProperty("secondary", True)
        btn_refresh.clicked.connect(self._refresh_mic_devices)
        mic_row.addWidget(btn_refresh)
        mic_layout.addLayout(mic_row)

        test_row = QHBoxLayout()
        self.btn_test_mic = QPushButton("测试麦克风")
        self.btn_test_mic.setProperty("secondary", True)
        self.btn_test_mic.clicked.connect(self._test_mic)
        test_row.addWidget(self.btn_test_mic)

        self.progress_mic = QProgressBar()
        self.progress_mic.setRange(0, 100)
        self.progress_mic.setValue(0)
        self.progress_mic.setTextVisible(False)
        self.progress_mic.setFixedHeight(14)
        test_row.addWidget(self.progress_mic, 1)
        mic_layout.addLayout(test_row)

        self.lbl_mic_status = QLabel("选择麦克风后点击测试，说话观察音量条是否有反应")
        self.lbl_mic_status.setStyleSheet("font-size: 11px; color: #64748b;")
        mic_layout.addWidget(self.lbl_mic_status)
        layout.addWidget(mic_group)

        save_group = QGroupBox("工作台默认保存目录")
        save_layout = QVBoxLayout(save_group)
        save_row = QHBoxLayout()
        self.txt_save_folder = QLineEdit(self.settings.get("save_folder", ""))
        self.txt_save_folder.setPlaceholderText("留空则默认使用系统「文档」目录")
        self.txt_save_folder.setReadOnly(True)
        save_row.addWidget(self.txt_save_folder, 1)

        btn_browse = QPushButton("浏览...")
        btn_browse.setProperty("secondary", True)
        btn_browse.clicked.connect(self._browse_save_folder)
        save_row.addWidget(btn_browse)
        save_layout.addLayout(save_row)
        layout.addWidget(save_group)

        corpus_group = QGroupBox("语音语料采集（用于 LoRA 训练）")
        corpus_layout = QVBoxLayout(corpus_group)
        corpus_layout.setSpacing(8)

        self.chk_corpus_auto_save = QCheckBox("自动保存每次麦克风录音与识别文字（16kHz WAV + JSONL）")
        self.chk_corpus_auto_save.setChecked(bool(self.settings.get("corpus_auto_save", True)))
        corpus_layout.addWidget(self.chk_corpus_auto_save)

        corpus_row = QHBoxLayout()
        self.txt_corpus_dir = QLineEdit(self.settings.get("corpus_dir", ""))
        self.txt_corpus_dir.setPlaceholderText("留空则默认保存在 data/corpus/")
        self.txt_corpus_dir.setReadOnly(True)
        corpus_row.addWidget(self.txt_corpus_dir, 1)

        btn_browse_corpus = QPushButton("浏览...")
        btn_browse_corpus.setProperty("secondary", True)
        btn_browse_corpus.clicked.connect(self._browse_corpus_dir)
        corpus_row.addWidget(btn_browse_corpus)
        corpus_layout.addLayout(corpus_row)
        layout.addWidget(corpus_group)

        layout.addStretch()

        self._refresh_mic_devices()

    def _refresh_mic_devices(self):
        from audio_recorder import AudioRecorder

        devices = AudioRecorder.get_input_devices()
        self.combo_mic.clear()
        self.combo_mic.addItem("系统默认麦克风", "")
        for dev in devices:
            self.combo_mic.addItem(dev["name"], str(dev["index"]))

        saved = str(self.settings.get("microphone_device", "") or "")
        if saved:
            for i in range(self.combo_mic.count()):
                if str(self.combo_mic.itemData(i)) == saved or saved in self.combo_mic.itemText(i):
                    self.combo_mic.setCurrentIndex(i)
                    break

    def _test_mic(self):
        if self._mic_test_thread and self._mic_test_thread.isRunning():
            self._mic_test_thread.stop()
            self._mic_test_thread.wait()
            self.btn_test_mic.setText("测试麦克风")
            self.progress_mic.setValue(0)
            return

        dev_data = self.combo_mic.currentData()
        dev_idx = int(dev_data) if dev_data not in ("", None) else None
        self.btn_test_mic.setText("停止测试")
        self.lbl_mic_status.setText("正在采集麦克风声音，请随便说一句话...")
        self.lbl_mic_status.setStyleSheet("font-size: 11px; color: #2563eb;")
        self.progress_mic.setValue(0)

        self._mic_test_thread = MicTestThread(device_index=dev_idx, duration=4.0, parent=self)
        self._mic_test_thread.level_updated.connect(self.progress_mic.setValue)
        self._mic_test_thread.finished_signal.connect(self._on_mic_test_finished)
        self._mic_test_thread.start()

    def _on_mic_test_finished(self, ok: bool, msg: str):
        self.btn_test_mic.setText("测试麦克风")
        color = "#16a34a" if ok else "#dc2626"
        self.lbl_mic_status.setText(("✓ " if ok else "✗ ") + msg)
        self.lbl_mic_status.setStyleSheet(f"font-size: 11px; color: {color};")

    def _browse_save_folder(self):
        folder = QFileDialog.getExistingDirectory(
            self,
            "选择默认保存目录",
            self.txt_save_folder.text() or os.path.expanduser("~/Documents"),
        )
        if folder:
            self.txt_save_folder.setText(folder)

    def _browse_corpus_dir(self):
        folder = QFileDialog.getExistingDirectory(
            self,
            "选择语音语料库存储目录",
            self.txt_corpus_dir.text() or os.path.expanduser("~/Documents"),
        )
        if folder:
            self.txt_corpus_dir.setText(folder)

    # ---- Tab 4: 关于 ----

    def _init_about_tab(self, page: QWidget):
        layout = QVBoxLayout(page)
        layout.setSpacing(14)
        layout.setContentsMargins(28, 28, 28, 28)
        layout.setAlignment(Qt.AlignCenter)

        title = QLabel(f"{APP_DISPLAY_NAME} QuickSpeak")
        title.setStyleSheet("font-size: 24px; font-weight: 700; color: #1e293b;")
        title.setAlignment(Qt.AlignCenter)
        layout.addWidget(title)

        ver = QLabel(f"版本 v{APP_VERSION} · 本地千问 0.6B + 豆包 2.0 + OpenAI 兼容 API")
        ver.setStyleSheet("font-size: 12px; color: #64748b;")
        ver.setAlignment(Qt.AlignCenter)
        layout.addWidget(ver)

        desc = QLabel(
            "• 快捷输入（默认）：按鼠标侧键唤起无焦点抢占悬浮窗，再按结束文字直达输入框。\n"
            "• 个人词库知识库：支持专业术语上下文注入与自定义易错词秒级替换。\n"
            "• 无感一键启动：前端自动静默托管本地模型服务，关闭即自动释放显存。"
        )
        desc.setStyleSheet("font-size: 12px; color: #475569; line-height: 1.7;")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        author = QLabel(f"© 2026 {APP_AUTHOR} · MIT License")
        author.setStyleSheet("font-size: 11px; color: #94a3b8; margin-top: 10px;")
        author.setAlignment(Qt.AlignCenter)
        layout.addWidget(author)
        layout.addStretch()

    # ---- 保存与清理 ----

    def _on_save(self):
        self._stop_background_tasks()
        backend_url = self.txt_backend_url.text().strip() or "http://127.0.0.1:8000"
        provider = self.combo_asr.currentData() or "local"

        self.result_settings = {
            "asr_provider": provider,
            "local_backend_url": backend_url.rstrip("/"),
            "auto_start_backend": self.chk_auto_start.isChecked(),
            "stop_backend_on_cloud": self.chk_stop_on_cloud.isChecked(),
            "doubao_api_key": self.txt_doubao_key.text().strip(),
            "openai_base_url": self.txt_openai_url.text().strip().rstrip("/"),
            "openai_api_key": self.txt_openai_key.text().strip(),
            "openai_model": self.txt_openai_model.text().strip() or "whisper-1",
            "openai_language": self.txt_openai_lang.text().strip(),
            "quick_input_enabled": self.chk_quick_enabled.isChecked(),
            "trigger_key": self._trigger_key,
            "trigger_mode": self.combo_trigger_mode.currentData() or "toggle",
            "suppress_side_button": self.chk_suppress_side.isChecked(),
            "auto_paste": self.chk_auto_paste.isChecked(),
            "restore_clipboard": self.chk_restore_clip.isChecked(),
            "microphone_device": self.combo_mic.currentData() or "",
            "save_folder": self.txt_save_folder.text().strip(),
            "corpus_auto_save": self.chk_corpus_auto_save.isChecked(),
            "corpus_dir": self.txt_corpus_dir.text().strip(),
        }
        self.accept()

    def get_settings(self):
        return getattr(self, "result_settings", {})

    def _stop_background_tasks(self):
        if self._capturing:
            self._capturing = False
            self._capture_session.stop()
        if self._mic_test_thread and self._mic_test_thread.isRunning():
            self._mic_test_thread.stop()
            self._mic_test_thread.wait()

    def reject(self):
        self._stop_background_tasks()
        super().reject()

    def closeEvent(self, event):
        self._stop_background_tasks()
        super().closeEvent(event)
