"""Windows sign-in start, notification-area icon, and shutdown notice."""

import ctypes
from ctypes import wintypes as w
from pathlib import Path
import sys
import threading
import winreg


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "SIM Deck"
TRAY_CLASS = "SIMDeckTray"
TITLE = "SIM Deck"


def launch_command():
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --background'
    python = Path(sys.executable).with_name("pythonw.exe")
    return f'"{python}" "{Path(__file__).resolve().with_name("sim_deck.py")}" --background'


def claim_boot(folder):
    """Do not reboot the modem on a second sign-in in the same Windows boot."""
    stamp = folder / "last-boot.txt"
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management\PrefetchParameters") as key:
            current = str(winreg.QueryValueEx(key, "BootId")[0])
        folder.mkdir(parents=True, exist_ok=True)
        if stamp.exists() and stamp.read_text(encoding="ascii") == current:
            return False
        stamp.write_text(current, encoding="ascii")
    except (OSError, UnicodeError):
        # Some Windows installations do not publish BootId.
        pass
    return True


def background_enabled():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return bool(winreg.QueryValueEx(key, RUN_NAME)[0])
    except OSError:
        return False


def set_background(enabled):
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        if enabled:
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, launch_command())
        else:
            try:
                winreg.DeleteValue(key, RUN_NAME)
            except FileNotFoundError:
                pass


WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
WM_DESTROY, WM_CLOSE, WM_QUERYENDSESSION, WM_ENDSESSION = 0x02, 0x10, 0x11, 0x16
WM_LBUTTONUP, WM_RBUTTONUP = 0x202, 0x205
WM_ICON, WM_OPEN, WM_NOTIFY = 0x8001, 0x8002, 0x8003
ENDSESSION_LOGOFF = 0x80000000
NIF_BASIC, NIF_INFO = 0x7, 0x10
MENU = (("打开 SIM Deck", "open", False), ("设置…", "settings", False), None, ("退出 SIM Deck", "quit", False))


class WndClass(ctypes.Structure):
    _fields_ = [("style", w.UINT), ("proc", WNDPROC), ("cls_extra", ctypes.c_int), ("wnd_extra", ctypes.c_int),
                ("instance", w.HINSTANCE), ("icon", w.HICON), ("cursor", w.HANDLE), ("brush", w.HBRUSH),
                ("menu", w.LPCWSTR), ("name", w.LPCWSTR)]


class IconData(ctypes.Structure):
    _fields_ = [("size", w.DWORD), ("hwnd", w.HWND), ("id", w.UINT), ("flags", w.UINT), ("callback", w.UINT),
                ("icon", w.HICON), ("tip", w.WCHAR * 128), ("state", w.DWORD), ("state_mask", w.DWORD),
                ("info", w.WCHAR * 256), ("version", w.UINT), ("info_title", w.WCHAR * 64),
                ("info_flags", w.DWORD), ("guid", ctypes.c_byte * 16), ("balloon", w.HICON)]


def _api():
    user, shell = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("shell32")
    kernel = ctypes.WinDLL("kernel32")
    kernel.GetModuleHandleW.argtypes, kernel.GetModuleHandleW.restype = (w.LPCWSTR,), w.HMODULE
    user.DefWindowProcW.argtypes = (w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    user.DefWindowProcW.restype = ctypes.c_ssize_t
    user.CreateWindowExW.argtypes = (w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, *(ctypes.c_int,) * 4,
                                     w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID)
    user.CreateWindowExW.restype = w.HWND
    user.LoadImageW.argtypes = (w.HINSTANCE, w.LPCWSTR, w.UINT, ctypes.c_int, ctypes.c_int, w.UINT)
    user.LoadImageW.restype = w.HANDLE
    user.FindWindowW.argtypes, user.FindWindowW.restype = (w.LPCWSTR, w.LPCWSTR), w.HWND
    user.PostMessageW.argtypes = (w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    user.GetWindowThreadProcessId.argtypes = (w.HWND, ctypes.POINTER(w.DWORD))
    user.SetForegroundWindow.argtypes = user.DestroyWindow.argtypes = (w.HWND,)
    user.CreatePopupMenu.restype = w.HMENU
    user.AppendMenuW.argtypes = (w.HMENU, w.UINT, ctypes.c_size_t, w.LPCWSTR)
    user.TrackPopupMenu.argtypes = (w.HMENU, w.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.HWND, w.LPVOID)
    user.DestroyMenu.argtypes = (w.HMENU,)
    user.ShutdownBlockReasonCreate.argtypes = (w.HWND, w.LPCWSTR)
    user.ShutdownBlockReasonDestroy.argtypes = (w.HWND,)
    user.GetMessageW.argtypes = (ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT)
    user.DispatchMessageW.argtypes = (ctypes.POINTER(w.MSG),)
    shell.Shell_NotifyIconW.argtypes = (w.DWORD, ctypes.POINTER(IconData))
    return user, shell, kernel


def show_running_window():
    """Bring the running copy forward when SIM Deck is started again."""
    user, _, _ = _api()
    hwnd = user.FindWindowW(TRAY_CLASS, None)
    if hwnd:
        pid = w.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        user.AllowSetForegroundWindow(pid.value)
        user.PostMessageW(hwnd, WM_OPEN, 0, 0)
    return bool(hwnd)


class Tray:
    """A hidden window on its own thread. It reports clicks and Windows shutdown."""

    def __init__(self, icon, on_action, on_shutdown, visible):
        self.icon_path, self.on_action, self.on_shutdown = str(icon), on_action, on_shutdown
        self.visible = visible
        self.rows, self.tip = MENU, TITLE
        self.message = ""
        self.hwnd = None
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()
        self.ready.wait(3)

    def run(self):
        self.user, self.shell, kernel = _api()
        # Ask Windows to notify this program early, while the USB stack still works.
        kernel.SetProcessShutdownParameters(0x3FF, 0)
        instance = kernel.GetModuleHandleW(None)
        self.taskbar_created = self.user.RegisterWindowMessageW("TaskbarCreated")
        self.proc = WNDPROC(self.handle)
        window = WndClass(proc=self.proc, instance=instance, name=TRAY_CLASS)
        self.user.RegisterClassW(ctypes.byref(window))
        self.icon = self.user.LoadImageW(None, self.icon_path, 1, 0, 0, 0x10 | 0x40)
        # A message-only window would not receive shutdown or taskbar broadcasts.
        self.hwnd = self.user.CreateWindowExW(0, TRAY_CLASS, TITLE, 0, 0, 0, 0, 0, None, None, instance, None)
        self.update()
        self.ready.set()
        message = w.MSG()
        while self.user.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            self.user.DispatchMessageW(ctypes.byref(message))

    def update(self, text=""):
        data = IconData(size=ctypes.sizeof(IconData), hwnd=self.hwnd, id=1, flags=NIF_BASIC, callback=WM_ICON,
                        icon=self.icon, tip=self.tip)
        if not self.visible:
            self.shell.Shell_NotifyIconW(2, ctypes.byref(data))
            return
        if text:
            data.flags |= NIF_INFO
            data.info, data.info_title = text[:255], TITLE
        if not self.shell.Shell_NotifyIconW(1, ctypes.byref(data)):
            self.shell.Shell_NotifyIconW(0, ctypes.byref(data))

    def publish(self, rows, tip):
        self.rows = rows
        if self.tip != tip:
            self.tip = tip[:120]
            self.user.PostMessageW(self.hwnd, WM_NOTIFY, 0, 0)

    def show(self, visible):
        self.visible = visible
        self.user.PostMessageW(self.hwnd, WM_NOTIFY, 0, 0)

    def notify(self, text):
        self.message = text
        self.user.PostMessageW(self.hwnd, WM_NOTIFY, 0, 0)

    def close(self):
        self.user.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
        self.thread.join(2)

    def handle(self, hwnd, message, wparam, lparam):
        if message == WM_QUERYENDSESSION:
            if self.visible and not lparam & (ENDSESSION_LOGOFF | 1):
                # Windows shows this text and waits if the module needs over five seconds.
                self.user.ShutdownBlockReasonCreate(hwnd, "正在关闭 5G 模块，请稍候…")
            return 1
        if message == WM_ENDSESSION:
            try:
                if wparam and not lparam & (ENDSESSION_LOGOFF | 1):
                    self.on_shutdown()
            finally:
                self.user.ShutdownBlockReasonDestroy(hwnd)
            return 0
        if message == WM_ICON:
            if lparam == WM_LBUTTONUP:
                self.on_action("open")
            elif lparam == WM_RBUTTONUP:
                self.menu(hwnd)
            return 0
        if message == WM_OPEN:
            self.on_action("open")
            return 0
        if message == WM_NOTIFY:
            text, self.message = self.message, ""
            self.update(text)
            return 0
        if message == self.taskbar_created:
            self.update()
            return 0
        if message == WM_CLOSE:
            self.visible = False
            self.update()
            self.user.DestroyWindow(hwnd)
            return 0
        if message == WM_DESTROY:
            self.user.PostQuitMessage(0)
            return 0
        return self.user.DefWindowProcW(hwnd, message, wparam, lparam)

    def menu(self, hwnd):
        menu = self.user.CreatePopupMenu()
        actions = {}
        for number, row in enumerate(self.rows, 1):
            if row is None:
                self.user.AppendMenuW(menu, 0x800, 0, None)
                continue
            label, action, checked = row
            flags = (0x08 if checked else 0) | (0x01 if action is None else 0)
            self.user.AppendMenuW(menu, flags, number, label.replace("&", "&&"))
            if action is not None:
                actions[number] = action
        point = w.POINT()
        self.user.GetCursorPos(ctypes.byref(point))
        self.user.SetForegroundWindow(hwnd)
        choice = self.user.TrackPopupMenu(menu, 0x100 | 0x80, point.x, point.y, 0, hwnd, None)
        self.user.DestroyMenu(menu)
        if choice in actions:
            self.on_action(actions[choice])
