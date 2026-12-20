import unittest
from unittest.mock import Mock, patch

from discovery import CardEntry, Endpoint, search_modem


class ModemSearchTest(unittest.TestCase):
    modem = CardEntry(Endpoint("at", "COM42", "USB AT Port"), eid="8" * 32)
    reader = CardEntry(Endpoint("pcsc", "reader", "USB Reader"), eid="9" * 32)

    @patch("discovery.scan_hardware")
    @patch("discovery.inventory")
    def test_ready_modem_skips_elevation(self, inventory, scan):
        inventory.return_value = [self.modem]
        cards, _ = search_modem(None, (), Mock())
        self.assertEqual(cards, [self.modem])
        scan.assert_not_called()

    @patch("discovery.time.sleep")
    @patch("discovery.scan_hardware", return_value=0)
    @patch("discovery.inventory")
    def test_reader_does_not_mask_delayed_modem(self, inventory, scan, sleep):
        inventory.side_effect = [[self.reader], [self.reader], [self.reader, self.modem]]
        cards, message = search_modem(None, ("COM42",), Mock())
        self.assertEqual(cards, [self.reader, self.modem])
        self.assertIn("COM42", message)
        scan.assert_called_once()
        inventory.assert_called_with(None, ("COM42",))

    @patch("discovery.scan_hardware", return_value=28)
    @patch("discovery.inventory")
    def test_cancel_keeps_reader_and_does_not_retry(self, inventory, scan):
        inventory.return_value = [self.reader]
        cards, message = search_modem(None, (), Mock())
        self.assertEqual(cards, [self.reader])
        self.assertIn("取消", message)
        scan.assert_called_once()

    @patch("discovery.time.sleep")
    @patch("discovery.time.monotonic", side_effect=[0, 2, 5, 8, 10, 24])
    @patch("discovery.scan_hardware", return_value=29)
    @patch("discovery.inventory")
    def test_transient_reappearance_is_not_success(self, inventory, scan, clock, sleep):
        inventory.side_effect = [[], [self.modem], [], [self.modem], [], []]
        cards, message = search_modem(None, (), Mock())
        self.assertEqual(cards, [])
        self.assertIn("无法稳定读取", message)
        scan.assert_called_once()

    @patch("discovery.time.sleep")
    @patch("discovery.time.monotonic", side_effect=[0, 3, 6, 9])
    @patch("discovery.scan_hardware", return_value=29)
    @patch("discovery.inventory")
    def test_recovered_card_must_remain_present(self, inventory, scan, clock, sleep):
        inventory.side_effect = [[], [self.modem], [self.modem], [self.modem]]
        cards, message = search_modem(None, (), Mock())
        self.assertEqual(cards, [self.modem])
        self.assertIn("COM42", message)
        self.assertEqual(inventory.call_count, 4)
