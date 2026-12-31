import ctypes
import threading
import unittest
import winreg
from types import SimpleNamespace
from unittest.mock import Mock, patch

import background
from background import ENDSESSION_LOGOFF, Tray, WM_ENDSESSION


class SignInTest(unittest.TestCase):
    key = r"Software\SIMDeckTest"

    def test_setting_round_trip(self):
        self.addCleanup(winreg.DeleteKey, winreg.HKEY_CURRENT_USER, self.key)
        with patch("background.RUN_KEY", self.key):
            background.set_background(True)
            self.assertTrue(background.background_enabled())
            background.set_background(False)
            background.set_background(False)
            self.assertFalse(background.background_enabled())

    def test_command_starts_hidden_and_quotes_paths(self):
        with patch("background.sys", SimpleNamespace(frozen=True, executable=r"C:\A B\SIM Deck.exe")):
            self.assertEqual(background.launch_command(), r'"C:\A B\SIM Deck.exe" --background')


class TrayTest(unittest.TestCase):
    def test_window_messages(self):
        actions, shutdown, opened = [], Mock(), threading.Event()
        with patch("background.TRAY_CLASS", "SIMDeckTrayTest"):
            tray = Tray(background.Path("icons/manager.ico"), lambda a: (actions.append(a), opened.set()), shutdown, False)
            send = ctypes.WinDLL("user32").SendMessageW
            send.argtypes = (ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t)
            self.assertTrue(tray.hwnd)
            self.assertEqual(send(tray.hwnd, 0x11, 0, 0), 1)
            send(tray.hwnd, WM_ENDSESSION, 0, 0)
            send(tray.hwnd, WM_ENDSESSION, 1, ENDSESSION_LOGOFF)
            shutdown.assert_not_called()
            send(tray.hwnd, WM_ENDSESSION, 1, 0)
            shutdown.assert_called_once()
            self.assertTrue(background.show_running_window())
            self.assertTrue(opened.wait(2))
            self.assertEqual(actions, ["open"])
            tray.close()
            self.assertFalse(tray.thread.is_alive())


if __name__ == "__main__":
    unittest.main()
