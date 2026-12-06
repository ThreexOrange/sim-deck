import unittest
from types import SimpleNamespace
from unittest.mock import patch

from discovery import CardEntry, Endpoint, merge, read_at_card, serial_endpoints
from pcsc import read_contact_card


class DiscoveryTest(unittest.TestCase):
    def test_candidates_use_device_capability_names_without_vendor_filter(self):
        devices = [
            SimpleNamespace(device="COM5", description="Generic 5G USB AT Port", interface=None, product=None),
            SimpleNamespace(device="COM6", description="Generic 5G GNSS AT Port", interface=None, product=None),
            SimpleNamespace(device="COM8", description="USB Serial Device", interface=None, product=None),
        ]
        with patch("discovery.list_ports.comports", return_value=devices):
            self.assertEqual([p.address for p in serial_endpoints()], ["COM5"])
            self.assertEqual([p.address for p in serial_endpoints(("COM8",))], ["COM5", "COM8"])

    def test_merges_interfaces_preserving_manageability_and_phone(self):
        first = CardEntry(Endpoint("at", "COM5", "AT"), "Example", iccid="89123456789012345678", eid="8" * 32)
        second = CardEntry(Endpoint("wwan", "known", "Windows"), "Example", "+1234567890", first.iccid)
        third = CardEntry(Endpoint("pcsc", "second", "Reader"), "Example", second.phone, "89123456789012345679")
        result = merge([second, third, first])
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0].endpoint, first.endpoint)
        self.assertEqual(result[0].phone, second.phone)
        self.assertEqual(result[0].eid, first.eid)

    def test_ordinary_sim_extracts_phone_and_network_when_available(self):
        class AT:
            def command(self, cmd, *_, **_options):
                return {"AT+CPIN?": "READY", "AT+CCID": "89123456789012345678",
                        "AT+CNUM": '\"\",\"+12025550101\",145', "AT+CSPN?": '\"MVNO\",0'}.get(cmd, "")
        self.assertEqual(read_at_card(AT()), ("89123456789012345678", "+12025550101", "MVNO", ""))

    def test_pcsc_bcd_iccid_does_not_invent_a_phone_number(self):
        class PCSC:
            def read(self, command):
                if command.startswith("00A4"):
                    return b""
                if command == "00B000000A":
                    return bytes.fromhex("98214365870921436587")
                return None
        self.assertEqual(read_contact_card(PCSC()), ("89123456789012345678", "", ""))


if __name__ == "__main__":
    unittest.main()
