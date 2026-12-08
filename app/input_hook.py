"""
Windows native global trigger hook (mouse side buttons + programmable keyboard keys)
and reliable non-intrusive text injection into the active input box.
"""

import ctypes
import ctypes.wintypes as wintypes
import sys
import threading
import time
from typing import Callable, Optional

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QGuiApplication

IS_WINDOWS = sys.platform == "win32"

# ---- Canonical Trigger Identifiers & Human-Readable Labels ----

TRIGGER_MOUSE_X1 = "mouse_x1"
TRIGGER_MOUSE_X2 = "mouse_x2"
TRIGGER_MOUSE_MIDDLE = "mouse_middle"

PRESET_TRIGGERS = [
    (TRIGGER_MOUSE_X1, "鼠标侧键 1 (后退/下侧键)"),
    (TRIGGER_MOUSE_X2, "鼠标侧键 2 (前进/上侧键)"),
    (TRIGGER_MOUSE_MIDDLE, "鼠标中键 (滚轮按下)"),
    ("RAlt", "右 Alt 键"),
    ("RCtrl", "右 Ctrl 键"),
    ("Pause", "Pause 键"),
    ("F13", "F13 (可编程侧键常用)"),
    ("F14", "F14 (可编程侧键常用)"),
]

# Virtual-key mappings for Windows keyboard hooks
VK_TO_NAME = {
    0x1B: "Esc",
    0x08: "Backspace",
    0x09: "Tab",
    0x0D: "Enter",
    0x13: "Pause",
    0x14: "CapsLock",
    0x20: "Space",
    0x21: "PageUp",
    0x22: "PageDown",
    0x23: "End",
    0x24: "Home",
    0x25: "Left",
    0x26: "Up",
    0x27: "Right",
    0x28: "Down",
    0x2C: "PrintScreen",
    0x2D: "Insert",
    0x2E: "Delete",
    0x70: "F1",
    0x71: "F2",
    0x72: "F3",
    0x73: "F4",
    0x74: "F5",
    0x75: "F6",
    0x76: "F7",
    0x77: "F8",
    0x78: "F9",
    0x79: "F10",
    0x7A: "F11",
    0x7B: "F12",
    0x7C: "F13",
    0x7D: "F14",
    0x7E: "F15",
    0x7F: "F16",
    0x80: "F17",
    0x81: "F18",
    0x82: "F19",
    0x83: "F20",
    0x84: "F21",
    0x85: "F22",
    0x86: "F23",
    0x87: "F24",
    0x90: "NumLock",
    0x91: "ScrollLock",
    0xA0: "LShift",
    0xA1: "RShift",
    0xA2: "LCtrl",
    0xA3: "RCtrl",
    0xA4: "LAlt",
    0xA5: "RAlt",
    0xC0: "`",
}
for _c in range(ord("A"), ord("Z") + 1):
    VK_TO_NAME[_c] = chr(_c)
for _d in range(ord("0"), ord("9") + 1):
    VK_TO_NAME[_d] = chr(_d)

NAME_TO_VK = {v.lower(): k for k, v in VK_TO_NAME.items()}

# Legacy Chinese key names from v1.0.x config
LEGACY_KEY_ALIASES = {
    "ctrl(左)": "LCtrl",
    "ctrl(右)": "RCtrl",
    "alt(左)": "LAlt",
    "alt(右)": "RAlt",
    "alt_gr": "RAlt",
    "shift(左)": "LShift",
    "shift(右)": "RShift",
    "空格": "Space",
    "退格": "Backspace",
    "上": "Up",
    "下": "Down",
    "左": "Left",
    "右": "Right",
}

FRIENDLY_LABELS = {
    TRIGGER_MOUSE_X1: "鼠标侧键 1 (后退)",
    TRIGGER_MOUSE_X2: "鼠标侧键 2 (前进)",
    TRIGGER_MOUSE_MIDDLE: "鼠标中键",
    "LCtrl": "左 Ctrl",
    "RCtrl": "右 Ctrl",
    "LAlt": "左 Alt",
    "RAlt": "右 Alt",
    "LShift": "左 Shift",
    "RShift": "右 Shift",
    "Space": "空格",
    "CapsLock": "CapsLock",
    "Pause": "Pause",
    "ScrollLock": "ScrollLock",
}


def normalize_trigger_key(trigger_key: str) -> str:
    """Normalize legacy or user-entered trigger strings into canonical identifiers."""
    if not trigger_key:
        return TRIGGER_MOUSE_X1
    raw = str(trigger_key).strip()
    low = raw.lower()
    if low in (TRIGGER_MOUSE_X1, TRIGGER_MOUSE_X2, TRIGGER_MOUSE_MIDDLE):
        return low
    if low in LEGACY_KEY_ALIASES:
        return LEGACY_KEY_ALIASES[low]
    if low in NAME_TO_VK:
        return VK_TO_NAME[NAME_TO_VK[low]]
    if low.startswith("vk") and low[2:].isdigit():
        vk = int(low[2:])
        return VK_TO_NAME.get(vk, f"VK{vk}")
    return raw


def format_trigger_label(trigger_key: str) -> str:
    """Return user-facing Chinese label for a trigger key."""
    norm = normalize_trigger_key(trigger_key)
    return FRIENDLY_LABELS.get(norm, norm)


def is_mouse_trigger(trigger_key: str) -> bool:
    return normalize_trigger_key(trigger_key) in (
        TRIGGER_MOUSE_X1,
        TRIGGER_MOUSE_X2,
        TRIGGER_MOUSE_MIDDLE,
    )


def trigger_key_to_vk(trigger_key: str) -> Optional[int]:
    norm = normalize_trigger_key(trigger_key)
    if is_mouse_trigger(norm):
        return None
    low = norm.lower()
    if low in NAME_TO_VK:
        return NAME_TO_VK[low]
    if low.startswith("vk") and low[2:].isdigit():
        return int(low[2:])
    return None


# ---- Win32 Low-Level Hook & SendInput Definitions ----

if IS_WINDOWS:
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32
    LRESULT = ctypes.c_ssize_t
    WPARAM = ctypes.c_size_t
    LPARAM = ctypes.c_ssize_t

    WH_KEYBOARD_LL = 13
    WH_MOUSE_LL = 14

    WM_QUIT = 0x0012
    WM_KEYDOWN = 0x0100
    WM_KEYUP = 0x0101
    WM_SYSKEYDOWN = 0x0104
    WM_SYSKEYUP = 0x0105

    WM_MBUTTONDOWN = 0x0207
    WM_MBUTTONUP = 0x0208
    WM_XBUTTONDOWN = 0x020B
    WM_XBUTTONUP = 0x020C

    XBUTTON1 = 0x0001
    XBUTTON2 = 0x0002

    VK_ESCAPE = 0x1B
    VK_CONTROL = 0x11
    VK_LCONTROL = 0xA2
    VK_RCONTROL = 0xA3
    VK_SHIFT = 0x10
    VK_MENU = 0x12
    VK_V = 0x56

    INPUT_KEYBOARD = 1
    KEYEVENTF_KEYUP = 0x0002

    class MSLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("pt", wintypes.POINT),
            ("mouseData", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class KBDLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("vkCode", wintypes.DWORD),
            ("scanCode", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", wintypes.DWORD),
            ("wParamL", wintypes.WORD),
            ("wParamH", wintypes.WORD),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [
            ("mi", MOUSEINPUT),
            ("ki", KEYBDINPUT),
            ("hi", HARDWAREINPUT),
        ]

    class INPUT(ctypes.Structure):
        _fields_ = [
            ("type", wintypes.DWORD),
            ("union", _INPUT_UNION),
        ]

    HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, WPARAM, LPARAM)

    user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
    user32.SetWindowsHookExW.restype = wintypes.HHOOK

    user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
    user32.UnhookWindowsHookEx.restype = wintypes.BOOL

    user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, WPARAM, LPARAM]
    user32.CallNextHookEx.restype = LRESULT

    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    user32.GetMessageW.restype = wintypes.BOOL

    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]

    user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, WPARAM, LPARAM]
    user32.PostThreadMessageW.restype = wintypes.BOOL

    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD

    user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    user32.SendInput.restype = wintypes.UINT

    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = ctypes.c_short

    kernel32.GetCurrentThreadId.restype = wintypes.DWORD
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE


def get_foreground_hwnd() -> int:
    """Return the native HWND of the currently focused window (0 on non-Windows)."""
    if not IS_WINDOWS:
        return 0
    try:
        return int(user32.GetForegroundWindow() or 0)
    except Exception:
        return 0


def _send_key_events(events) -> int:
    """Send a sequence of (vk, is_keyup) keyboard events via Win32 SendInput."""
    if not IS_WINDOWS or not events:
        return 0
    arr_type = INPUT * len(events)
    inputs = arr_type()
    for idx, (vk, is_up) in enumerate(events):
        inputs[idx].type = INPUT_KEYBOARD
        inputs[idx].union.ki.wVk = vk
        inputs[idx].union.ki.wScan = 0
        inputs[idx].union.ki.dwFlags = KEYEVENTF_KEYUP if is_up else 0
        inputs[idx].union.ki.time = 0
        inputs[idx].union.ki.dwExtraInfo = 0
    return int(user32.SendInput(len(events), inputs, ctypes.sizeof(INPUT)))


class GlobalTriggerManager(QObject):
    """
    Global low-level trigger listener for mouse side buttons (XButton1 / XButton2 / Middle)
    and programmable keyboard keys, with optional side-button suppression so browsers/IDEs
    do not navigate Back/Forward while toggling dictation.
    """

    trigger_pressed = Signal()
    trigger_released = Signal()
    cancel_pressed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._enabled = False
        self._trigger_key = TRIGGER_MOUSE_X1
        self._suppress_side_button = True
        self._listen_cancel_esc = False
        self._is_down = False
        self._last_press_ts = 0.0

        self._thread: Optional[threading.Thread] = None
        self._thread_id: Optional[int] = None
        self._stop_requested = False
        self._lock = threading.Lock()
        self._mouse_proc_ref = None
        self._kb_proc_ref = None

    def configure(
        self,
        enabled: bool,
        trigger_key: str,
        suppress_side_button: bool = True,
    ) -> None:
        self._enabled = bool(enabled)
        self._trigger_key = normalize_trigger_key(trigger_key)
        self._suppress_side_button = bool(suppress_side_button)
        self._is_down = False

        if self._enabled:
            self.start()
        else:
            self.stop()

    def set_cancel_esc_active(self, active: bool) -> None:
        """Enable Esc cancellation while a quick dictation recording is active."""
        self._listen_cancel_esc = bool(active)

    def start(self) -> None:
        if not IS_WINDOWS:
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_requested = False
            self._thread = threading.Thread(
                target=self._hook_loop,
                name="QuickSpeak-GlobalHook",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        if not IS_WINDOWS:
            return
        with self._lock:
            self._stop_requested = True
            tid = self._thread_id
            thread = self._thread
        if tid:
            try:
                user32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
            except Exception:
                pass
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        with self._lock:
            self._thread = None
            self._thread_id = None
            self._is_down = False

    def _match_mouse_button(self, wparam: int, mouse_data: int) -> Optional[str]:
        if wparam in (WM_XBUTTONDOWN, WM_XBUTTONUP):
            xbtn = (mouse_data >> 16) & 0xFFFF
            if xbtn == XBUTTON1:
                return TRIGGER_MOUSE_X1
            if xbtn == XBUTTON2:
                return TRIGGER_MOUSE_X2
        elif wparam in (WM_MBUTTONDOWN, WM_MBUTTONUP):
            return TRIGGER_MOUSE_MIDDLE
        return None

    def _hook_loop(self) -> None:
        self._thread_id = int(kernel32.GetCurrentThreadId())
        h_mouse = None
        h_kb = None

        def low_level_mouse_proc(nCode, wParam, lParam):
            try:
                if nCode >= 0 and self._enabled:
                    wp = int(wParam)
                    if wp in (WM_XBUTTONDOWN, WM_XBUTTONUP, WM_MBUTTONDOWN, WM_MBUTTONUP):
                        info = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                        btn = self._match_mouse_button(wp, int(info.mouseData))
                        if btn and btn == self._trigger_key:
                            is_down_evt = wp in (WM_XBUTTONDOWN, WM_MBUTTONDOWN)
                            if is_down_evt:
                                now = time.monotonic()
                                if not self._is_down and (now - self._last_press_ts) >= 0.08:
                                    self._is_down = True
                                    self._last_press_ts = now
                                    self.trigger_pressed.emit()
                            else:
                                if self._is_down:
                                    self._is_down = False
                                    self.trigger_released.emit()

                            if self._suppress_side_button and btn in (TRIGGER_MOUSE_X1, TRIGGER_MOUSE_X2):
                                return 1
            except Exception:
                pass
            return user32.CallNextHookEx(h_mouse, nCode, wParam, lParam)

        def low_level_kb_proc(nCode, wParam, lParam):
            try:
                if nCode >= 0 and self._enabled:
                    wp = int(wParam)
                    if wp in (WM_KEYDOWN, WM_SYSKEYDOWN, WM_KEYUP, WM_SYSKEYUP):
                        info = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                        vk = int(info.vkCode)
                        is_down_evt = wp in (WM_KEYDOWN, WM_SYSKEYDOWN)

                        # Esc cancels active quick dictation without stealing focus
                        if is_down_evt and vk == VK_ESCAPE and self._listen_cancel_esc:
                            self.cancel_pressed.emit()

                        target_vk = trigger_key_to_vk(self._trigger_key)
                        if target_vk is not None and vk == target_vk:
                            if is_down_evt:
                                now = time.monotonic()
                                if not self._is_down and (now - self._last_press_ts) >= 0.08:
                                    self._is_down = True
                                    self._last_press_ts = now
                                    self.trigger_pressed.emit()
                            else:
                                if self._is_down:
                                    self._is_down = False
                                    self.trigger_released.emit()
            except Exception:
                pass
            return user32.CallNextHookEx(h_kb, nCode, wParam, lParam)

        self._mouse_proc_ref = HOOKPROC(low_level_mouse_proc)
        self._kb_proc_ref = HOOKPROC(low_level_kb_proc)

        h_mouse = user32.SetWindowsHookExW(WH_MOUSE_LL, self._mouse_proc_ref, None, 0)
        h_kb = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._kb_proc_ref, None, 0)

        msg = wintypes.MSG()
        while not self._stop_requested:
            ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if ret <= 0:
                break
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        if h_mouse:
            user32.UnhookWindowsHookEx(h_mouse)
        if h_kb:
            user32.UnhookWindowsHookEx(h_kb)
        self._mouse_proc_ref = None
        self._kb_proc_ref = None


class TriggerCaptureSession(QObject):
    """
    One-shot global capture that listens for the next mouse side button (X1/X2/Middle)
    OR keyboard key (including programmable F13-F24 buttons).
    """

    captured = Signal(str)
    canceled = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._thread: Optional[threading.Thread] = None
        self._thread_id: Optional[int] = None
        self._active = False
        self._mouse_proc_ref = None
        self._kb_proc_ref = None

    def start(self) -> None:
        if not IS_WINDOWS or self._active:
            return
        self._active = True
        self._thread = threading.Thread(
            target=self._capture_loop,
            name="QuickSpeak-TriggerCapture",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._active = False
        tid = self._thread_id
        if IS_WINDOWS and tid:
            try:
                user32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
            except Exception:
                pass

    def _capture_loop(self) -> None:
        self._thread_id = int(kernel32.GetCurrentThreadId())
        h_mouse = None
        h_kb = None
        captured_key: Optional[str] = None
        was_canceled = False

        def finish_capture(key_name: Optional[str], cancel: bool = False):
            nonlocal captured_key, was_canceled
            if not self._active:
                return
            self._active = False
            captured_key = key_name
            was_canceled = cancel
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)

        def mouse_proc(nCode, wParam, lParam):
            try:
                if nCode >= 0 and self._active:
                    wp = int(wParam)
                    if wp == WM_XBUTTONDOWN:
                        info = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                        xbtn = (int(info.mouseData) >> 16) & 0xFFFF
                        if xbtn == XBUTTON1:
                            finish_capture(TRIGGER_MOUSE_X1)
                            return 1
                        if xbtn == XBUTTON2:
                            finish_capture(TRIGGER_MOUSE_X2)
                            return 1
                    elif wp == WM_MBUTTONDOWN:
                        finish_capture(TRIGGER_MOUSE_MIDDLE)
                        return 1
            except Exception:
                pass
            return user32.CallNextHookEx(h_mouse, nCode, wParam, lParam)

        def kb_proc(nCode, wParam, lParam):
            try:
                if nCode >= 0 and self._active:
                    wp = int(wParam)
                    if wp in (WM_KEYDOWN, WM_SYSKEYDOWN):
                        info = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                        vk = int(info.vkCode)
                        if vk == VK_ESCAPE:
                            finish_capture(None, cancel=True)
                            return 1
                        name = VK_TO_NAME.get(vk, f"VK{vk}")
                        finish_capture(name)
                        return 1
            except Exception:
                pass
            return user32.CallNextHookEx(h_kb, nCode, wParam, lParam)

        self._mouse_proc_ref = HOOKPROC(mouse_proc)
        self._kb_proc_ref = HOOKPROC(kb_proc)

        h_mouse = user32.SetWindowsHookExW(WH_MOUSE_LL, self._mouse_proc_ref, None, 0)
        h_kb = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._kb_proc_ref, None, 0)

        msg = wintypes.MSG()
        while self._active:
            ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if ret <= 0:
                break
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        if h_mouse:
            user32.UnhookWindowsHookEx(h_mouse)
        if h_kb:
            user32.UnhookWindowsHookEx(h_kb)
        self._mouse_proc_ref = None
        self._kb_proc_ref = None
        self._thread_id = None

        if captured_key:
            self.captured.emit(captured_key)
        elif was_canceled:
            self.canceled.emit()


class TextInjector:
    """
    Reliably inserts Chinese/English text into whichever Windows input box currently has focus,
    using clipboard + Win32 SendInput Ctrl+V, with optional clipboard restoration.
    """

    @staticmethod
    def inject_text(
        text: str,
        target_hwnd: int = 0,
        own_hwnds: Optional[set] = None,
        restore_clipboard: bool = True,
        on_done: Optional[Callable[[bool], None]] = None,
    ) -> bool:
        """
        Must be invoked from the Qt main thread (for safe QClipboard access).
        """
        if not text:
            if on_done:
                on_done(False)
            return False

        clipboard = QGuiApplication.clipboard()
        previous_text = None
        if restore_clipboard:
            try:
                mime = clipboard.mimeData()
                if mime and mime.hasText():
                    previous_text = clipboard.text()
            except Exception:
                previous_text = None

        clipboard.setText(text)

        if not IS_WINDOWS:
            if on_done:
                on_done(True)
            return True

        own_set = own_hwnds or set()

        def _do_paste():
            pasted = False
            try:
                current_fg = get_foreground_hwnd()
                # If focus somehow ended up on one of our own windows, gently restore target_hwnd
                if target_hwnd and (current_fg in own_set or current_fg == 0):
                    if user32.IsWindow(target_hwnd):
                        user32.SetForegroundWindow(target_hwnd)
                        time.sleep(0.03)

                # Release any lingering modifier keys that could corrupt Ctrl+V
                release_events = []
                for mod_vk in (VK_SHIFT, VK_MENU):
                    if user32.GetAsyncKeyState(mod_vk) & 0x8000:
                        release_events.append((mod_vk, True))
                if release_events:
                    _send_key_events(release_events)

                sent = _send_key_events([
                    (VK_CONTROL, False),
                    (VK_V, False),
                    (VK_V, True),
                    (VK_CONTROL, True),
                ])
                pasted = sent == 4
            except Exception as exc:
                print(f"[QuickSpeak] SendInput Ctrl+V failed: {exc}")
                pasted = False

            if restore_clipboard and previous_text is not None:
                def _restore():
                    try:
                        if clipboard.text() == text:
                            clipboard.setText(previous_text)
                    except Exception:
                        pass
                QTimer.singleShot(280, _restore)

            if on_done:
                on_done(pasted)

        # Brief delay lets clipboard ownership settle across Win32 apps
        QTimer.singleShot(35, _do_paste)
        return True
