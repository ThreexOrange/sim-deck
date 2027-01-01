import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import power
from discovery import CardEntry, Endpoint
from esim_backend import CardError, CardState
from sim_deck import Deck


class Clock:
    def __init__(self):
        self.now = 0

    def monotonic(self):
        self.now += 0.1
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Module:
    """Enough of the module to check the order of real AT commands."""

    def __init__(self, clock):
        self.clock = clock
        self.radio, self.mode, self.iccid = 1, 3, "8900000000000000001F"
        self.sim_ready_at = 0
        self.fail_open = 0
        self.log = []

    def __enter__(self):
        if self.fail_open:
            self.fail_open -= 1
            raise CardError("busy")
        return self

    def __exit__(self, *_):
        pass

    def command(self, text, expected=None, timeout=0):
        online = self.radio == 1 and self.mode == 3 and self.clock.now >= self.sim_ready_at
        replies = {"AT+CGMM": "-CNV", "AT+CFUN?": str(self.radio), "AT+QCCID": self.iccid,
                   "AT+QNETDEVCTL?": f"{self.mode},{int(online)}", "AT+CEREG?": "0,1"}
        if text in replies:
            return replies[text]
        if text == "AT+CPIN?":
            if self.radio != 1 or self.clock.now < self.sim_ready_at:
                raise CardError("SIM busy")
            return "READY"
        if text == "AT+QNETDEVSTATUS=1":
            if not online:
                raise CardError("no address")
            return "192.0.2.5,255.255.255.0"
        self.log.append(text)
        if text.startswith("AT+CFUN="):
            self.radio = int(text[-1])
            self.sim_ready_at = self.clock.now + 5
        elif text.startswith("AT+QNETDEVCTL=1,"):
            if self.radio != 1 or self.clock.now < self.sim_ready_at:
                raise CardError("not ready")
            self.mode = int(text.split(",")[1])
        else:
            raise AssertionError(text)


OFF = ["AT+QNETDEVCTL=1,2,0", "AT+CFUN=0"]
ON = ["AT+CFUN=1", "AT+QNETDEVCTL=1,3,1"]


class PowerTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.module = Module(self.clock)
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "profiles.json"
        self.state = CardState(self.path)
        self.engine = SimpleNamespace(state=self.state, read_eid=Mock(return_value="eid"))
        self.card = CardEntry(Endpoint("at", "COM42", "AT"), iccid="8900000000000000001", eid="eid")
        self.enterContext(patch("power.AtLink", side_effect=lambda port: self.module))
        self.ports = self.enterContext(patch("power.module_ports", return_value={"COM42"}))
        self.drops = self.enterContext(patch("power.module_drops", return_value=set()))
        self.reboot = self.enterContext(patch("power.restart_module", return_value=True))
        for name in ("power.time", "discovery.time"):
            clock = self.enterContext(patch(name))
            clock.monotonic.side_effect, clock.sleep.side_effect = self.clock.monotonic, self.clock.sleep

    def boot(self):
        """Forget everything held in memory, as a Windows restart does."""
        self.state = self.engine.state = CardState(self.path)
        self.module.log.clear()
        self.steps = []
        return power.open_module(self.engine, self.steps.append)

    def test_shutdown_then_start_in_the_requested_order(self):
        self.assertTrue(power.close_module(self.state, self.card))
        self.assertEqual(self.module.log, OFF)
        self.assertIsNone(self.boot())
        self.assertEqual(self.module.log, ON)
        self.assertEqual((self.module.radio, self.module.mode), (1, 3))
        self.assertIn("搜索", self.steps[0])
        self.assertFalse(self.state.power["closed"])

    def test_startup_reboots_once_before_dial(self):
        self.assertTrue(power.close_module(self.state, self.card))
        self.module.log.clear()
        self.drops.return_value = {"1", "2", "3"}
        def restart(*args, **kwargs):
            self.assertEqual(self.module.mode, 2)
            self.module.log.append("reboot")
            self.module.radio = 1
            return True
        self.reboot.side_effect = restart
        self.assertIsNone(power.open_module(self.engine, Mock(), boot=True))
        self.reboot.assert_called_once_with(45, verify=True)
        self.assertEqual(self.module.log, ["reboot", "AT+QNETDEVCTL=1,3,1"])

    def test_boot_without_ack_does_not_repeat_or_enable_disabled_data(self):
        self.module.mode = 2
        self.reboot.return_value = False
        self.assertIn("重启确认", power.open_module(self.engine, Mock(), boot=True))
        self.reboot.assert_called_once()
        self.assertFalse(self.module.log)

    def test_unsaved_or_unidentified_card_never_gets_data(self):
        self.module.mode = 2
        self.state.remember_data("", "", True, closed=True)
        self.assertIn("不同", self.boot())
        self.assertFalse(self.module.log)
        self.state.remember_data(self.card.eid, self.card.iccid, True, closed=False)
        self.assertIsNone(self.boot())
        self.assertFalse(self.module.log)

    def test_failed_disconnect_does_not_turn_off_radio_first(self):
        with patch("power.set_cellular", side_effect=CardError("busy")):
            self.assertFalse(power.close_module(self.state, self.card, timeout=1))
        self.assertEqual(self.module.radio, 1)
        self.assertTrue(self.state.power["data"])

    def test_data_turned_off_by_the_user_stays_off(self):
        self.module.mode = 2
        self.assertTrue(power.close_module(self.state, self.card))
        self.assertEqual(self.module.log, ["AT+CFUN=0"])
        self.assertIsNone(self.boot())
        self.assertEqual(self.module.log, ["AT+CFUN=1"])

    def test_different_card_does_not_get_data(self):
        power.close_module(self.state, self.card)
        self.module.iccid = "8900000000000000002F"
        self.assertIn("不同", self.boot())
        self.assertEqual(self.module.log, ["AT+CFUN=1"])

    def test_running_module_is_left_alone(self):
        self.assertIsNone(self.boot())
        self.assertEqual(self.module.log, [])

    def test_busy_port_during_shutdown_keeps_the_original_choice(self):
        self.module.fail_open = 3
        self.assertTrue(power.close_module(self.state, self.card))
        self.assertTrue(self.state.power["data"])

    def test_shutdown_never_waits_without_a_module(self):
        self.ports.return_value = set()
        self.assertFalse(power.close_module(self.state, self.card))
        self.assertLess(self.clock.now, 1)

    def test_handshake_loop_is_restarted_once(self):
        power.close_module(self.state, self.card)
        self.ports.return_value = set()
        self.drops.return_value = {"1", "2", "3"}

        def reboot(timeout):
            self.ports.return_value = {"COM42"}
            self.module.radio = 1
            return True
        self.reboot.side_effect = reboot
        self.assertIsNone(self.boot())
        self.reboot.assert_called_once()
        self.assertEqual(self.module.log, ["AT+QNETDEVCTL=1,3,1"])

    def test_missing_module_is_reported_and_remembered(self):
        power.close_module(self.state, self.card)
        self.ports.return_value = set()
        self.assertIn("未能连上", self.boot())
        self.reboot.assert_not_called()
        self.assertTrue(self.state.power["closed"])

    def test_saved_record_has_no_card_numbers(self):
        power.close_module(self.state, self.card)
        self.assertNotIn(self.card.iccid, self.path.read_text("utf-8"))

    def test_log_is_bounded(self):
        folder = self.path.parent
        (folder / "activity.log").write_bytes(b"x" * 300000)
        with patch("power.time.strftime", return_value="now"):
            power.log(folder, "状态")
        self.assertLess((folder / "activity.log").stat().st_size, 100)


class ShutdownTest(unittest.TestCase):
    @patch("sim_deck.log")
    @patch("sim_deck.module_ports", return_value={"COM42"})
    @patch("sim_deck.close_module")
    def test_only_in_this_mode_and_never_during_card_work(self, close, ports, log):
        def shutdown(keep_running, details=None, restarting=False):
            Deck.windows_shutdown(SimpleNamespace(keep_running=keep_running, details=details, restarting=restarting,
                                                  cards=[], engine=SimpleNamespace(state=None), switching=False,
                                                  maintaining=False, at_lock=threading.Lock()))
        shutdown(False)
        shutdown(True, SimpleNamespace(busy=True))
        shutdown(True, restarting=True)
        close.assert_not_called()
        shutdown(True)
        shutdown(True, SimpleNamespace(busy=False))
        self.assertEqual(close.call_count, 2)


if __name__ == "__main__":
    unittest.main()
