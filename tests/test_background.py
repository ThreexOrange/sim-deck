import ctypes
import itertools
import threading
import unittest
import winreg
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import serial

import background
from background import ENDSESSION_LOGOFF, LoopGuard, Tray, WM_ENDSESSION, WM_OPEN, restart_module
from sim_deck import Deck


class GuardTest(unittest.TestCase):
    loop = {"1", "2", "3"}

    def test_isolated_removals_are_ignored(self):
        guard = LoopGuard()
        for drops in (set(), {"1"}, {"1", "2"}):
            self.assertIsNone(guard.check(drops, 0))

    def test_two_spaced_attempts_then_one_report(self):
        guard = LoopGuard()
        actions = [(now, guard.check(self.loop, now)) for now in range(0, 400, 8)]
        self.assertEqual([item for item in actions if item[1]],
                         [(0, "restart"), (64, "restart"), (128, "give_up")])

    def test_later_loop_gets_new_attempts(self):
        guard = LoopGuard()
        for now in range(0, 200, 8):
            guard.check(self.loop, now)
        self.assertIsNone(guard.check(set(), 900))
        self.assertEqual(guard.check(self.loop, 908), "restart")


class RestartTest(unittest.TestCase):
    def setUp(self):
        self.ports = self.enterContext(patch("background.module_ports", return_value={"COM42"}))
        self.serial = self.enterContext(patch("background.serial.Serial"))
        self.enterContext(patch("background.time.sleep"))
        self.enterContext(patch("background.time.monotonic", side_effect=itertools.count(0, 0.5)))
        self.link = MagicMock()
        self.link.__enter__.return_value = self.link
        self.serial.return_value = self.link

    def test_reboots_only_the_detected_module(self):
        self.link.read.return_value = b"\r\nOK\r\n"
        self.assertTrue(restart_module())
        self.assertEqual(self.serial.call_args.args[0], "COM42")
        self.link.write.assert_called_once_with(b"AT+CFUN=1,1\r")

    def test_waits_for_a_port_that_comes_and_goes(self):
        self.ports.side_effect = [set(), {"COM42"}, {"COM42"}]
        self.link.read.return_value = b"\r\nOK\r\n"
        self.serial.side_effect = [serial.SerialException("gone"), self.link]
        self.assertTrue(restart_module())

    def test_no_module_or_refusal_is_reported(self):
        self.link.read.return_value = b"\r\nERROR\r\n"
        self.assertFalse(restart_module(3))
        self.ports.return_value = set()
        self.assertFalse(restart_module(3))


class ShutdownTest(unittest.TestCase):
    @patch("sim_deck.restart_module")
    def test_only_in_background_mode_and_never_during_card_work(self, restart):
        def shutdown(keep_running, details=None, restarting=False):
            Deck.windows_shutdown(SimpleNamespace(keep_running=keep_running, details=details, restarting=restarting))
        shutdown(False)
        shutdown(True, SimpleNamespace(busy=True))
        shutdown(True, restarting=True)
        restart.assert_not_called()
        shutdown(True)
        shutdown(True, SimpleNamespace(busy=False))
        self.assertEqual(restart.call_count, 2)

    @patch("sim_deck.threading.Thread")
    def test_automatic_restart_never_interrupts_the_profile_page(self, thread):
        deck = Mock(spec=Deck, restarting=False, details=object())
        Deck.restart(deck, "done")
        thread.assert_not_called()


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
