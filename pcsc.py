"""Windows PC/SC transport for ISO 7816 cards and SGP.22 logical channels."""

import ctypes as c
from ctypes import wintypes as w

from esim_backend import CardError


class IoRequest(c.Structure):
    _fields_ = [("protocol", w.DWORD), ("length", w.DWORD)]


def _bind(name, *arguments):
    function = getattr(c.windll.winscard, name)
    function.argtypes = arguments
    function.restype = w.LONG
    return function


handle = c.c_size_t
establish = _bind("SCardEstablishContext", w.DWORD, w.LPCVOID, w.LPCVOID, c.POINTER(handle))
release = _bind("SCardReleaseContext", handle)
list_readers = _bind("SCardListReadersW", handle, w.LPCWSTR, w.LPWSTR, c.POINTER(w.DWORD))
connect = _bind("SCardConnectW", handle, w.LPCWSTR, w.DWORD, w.DWORD, c.POINTER(handle), c.POINTER(w.DWORD))
disconnect = _bind("SCardDisconnect", handle, w.DWORD)
transmit = _bind("SCardTransmit", handle, c.POINTER(IoRequest), w.LPCVOID, w.DWORD, w.LPVOID, w.LPVOID,
                 c.POINTER(w.DWORD))


def check(status):
    if status:
        raise CardError(f"PC/SC 读卡器返回 0x{status & 0xffffffff:08X}。")


def readers():
    context, length = handle(), w.DWORD()
    if establish(0, None, None, c.byref(context)):
        return []
    try:
        if list_readers(context, None, None, c.byref(length)) or not length.value:
            return []
        result = c.create_unicode_buffer(length.value)
        if list_readers(context, None, result, c.byref(length)):
            return []
        return [reader for reader in result[:].split("\0") if reader]
    finally:
        release(context)


class PcscLink:
    def __init__(self, reader):
        self.reader = reader
        self.context, self.card, self.protocol = handle(), handle(), w.DWORD()
        self.channels = set()

    def __enter__(self):
        try:
            check(establish(0, None, None, c.byref(self.context)))
            check(connect(self.context, self.reader, 1, 3, c.byref(self.card), c.byref(self.protocol)))
        except CardError:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *_):
        if self.card.value:
            for channel in tuple(self.channels):
                try:
                    self.close_channel(channel)
                except CardError:
                    pass
            disconnect(self.card, 0)
        if self.context.value:
            release(self.context)

    def send(self, apdu):
        io = IoRequest(self.protocol.value, c.sizeof(IoRequest))
        out = c.create_string_buffer(4096)
        size = w.DWORD(len(out))
        check(transmit(self.card, c.byref(io), apdu, len(apdu), None, out, c.byref(size)))
        if size.value < 2:
            raise CardError("读卡器返回了不完整的 APDU。")
        return out.raw[:size.value]

    def read(self, command):
        data = bytes.fromhex(command)
        content = b""
        for _ in range(5):
            result = self.send(data)
            status1, status2 = result[-2:]
            if status1 == 0x6C and len(data) == 5:
                data = data[:-1] + bytes([status2])
                continue
            content += result[:-2]
            if status1 in (0x61, 0x9F):
                data = bytes([data[0], 0xC0, 0, 0, status2])
                continue
            if status1 == 0x90 and status2 == 0:
                return content
            break
        return None

    def close_channel(self, channel):
        if channel in self.channels:
            self.send(bytes([0, 0x70, 0x80, channel]))
            self.channels.discard(channel)

    def apdu(self, func, value):
        if func in ("connect", "disconnect"):
            return 0, None
        if func == "transmit":
            return 0, self.send(bytes.fromhex(value)).hex()
        if func == "logic_channel_close":
            self.close_channel(int(value, 16))
            return 0, None
        if func != "logic_channel_open":
            raise CardError("eSIM 引擎请求了未知的读卡操作。")
        response = self.send(bytes.fromhex("0070000001"))
        if len(response) != 3 or response[-2:] != b"\x90\x00" or not 1 <= response[0] <= 19:
            raise CardError("卡片未开放逻辑通道。")
        channel = response[0]
        self.channels.add(channel)
        cla = channel if channel < 4 else 0x40 + channel - 4
        aid = bytes.fromhex(value)
        selected = self.send(bytes([cla, 0xA4, 0x04, 0x00, len(aid)]) + aid)
        if selected[-2:] != b"\x90\x00" and selected[-2] not in (0x61, 0x9F):
            self.close_channel(channel)
            raise CardError("卡片未开放 eUICC 管理应用。")
        return channel, None


def sim_bcd(raw):
    return "".join(f"{byte & 15:x}{byte >> 4:x}" for byte in raw).rstrip("f")


def read_contact_card(link):
    """Read base ICCID and optional SIM phonebook fields without verification or writes."""
    for cla in ("00", "A0"):
        if link.read(cla + "A40000023F00") is None or link.read(cla + "A40000022FE2") is None:
            continue
        iccid = sim_bcd(link.read(cla + "B000000A") or b"")
        if iccid.startswith("89") and iccid.isdecimal() and 18 <= len(iccid) <= 22:
            break
    else:
        return "", "", ""
    link.read(cla + "A40000023F00")
    link.read(cla + "A40000027F10")
    phone_file = link.read(cla + "A40000026F40")
    record = (link.read(cla + "B2010400") or b"") if phone_file is not None else b""
    record = record[-14:]
    phone = ""
    if len(record) == 14 and 2 <= record[0] <= 11:
        digits = sim_bcd(record[2:1 + record[0]])
        if digits.isdecimal():
            phone = ("+" if record[1] & 0x70 == 0x10 else "") + digits
    link.read(cla + "A40000023F00")
    link.read(cla + "A40000027F20")
    spn_file = link.read(cla + "A40000026F46")
    spn = (link.read(cla + "B0000011") or b"")[1:].rstrip(b"\xff\x00") if spn_file is not None else b""
    provider = spn.decode("ascii") if spn.isascii() and all(32 <= byte < 127 for byte in spn) else ""
    return iccid, phone, provider
