"""Read SIM inventory from modem AT ports, PC/SC readers and Windows WWAN."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
import json
import os
from pathlib import Path
import re
import subprocess
import time

from serial.tools import list_ports

from esim_backend import AtLink, CardError
import pcsc


RESOURCE = Path(__file__).resolve().parent
IGNORED_PORT = re.compile(r"bluetooth|nmea|diag|debug|download|trace|gps|gnss|logging|log port|qmdl", re.I)
MODEM_PORT = re.compile(r"\b(?:AT|modem|WWAN)\b|MDM|移动宽带|调制解调器", re.I)


@dataclass(frozen=True)
class Endpoint:
    transport: str
    address: str
    label: str

    def open(self):
        if self.transport == "at":
            return AtLink(self.address)
        if self.transport == "pcsc":
            return pcsc.PcscLink(self.address)
        raise CardError("该卡由 Windows 蜂窝网络管理。")


@dataclass(frozen=True)
class CardEntry:
    endpoint: Endpoint
    provider: str = ""
    phone: str = ""
    iccid: str = ""
    eid: str = ""
    profiles: list = field(default_factory=list)
    state: str = ""

    @property
    def manageable(self):
        return bool(self.eid)


def serial_endpoints(manual_ports=()):
    candidates = []
    for port in list_ports.comports():
        descriptor = port.description or port.device
        text = f"{descriptor} {port.interface or ''} {port.product or ''}"
        if port.device.upper() in manual_ports or (not IGNORED_PORT.search(text) and MODEM_PORT.search(text)):
            candidates.append(Endpoint("at", port.device, descriptor))
    return candidates


def at_result(link, cmd, prefix):
    try:
        return link.command(cmd, prefix, timeout=0.8) or ""
    except CardError:
        return ""


def read_at_card(link):
    pin = at_result(link, "AT+CPIN?", "+CPIN:")
    if not pin:
        return None
    if pin != "READY":
        return "", "", "", "SIM 已锁定" if pin.startswith(("SIM PIN", "SIM PUK")) else "SIM 尚未就绪"
    iccid = ""
    for cmd, prefix in (("AT+CCID", "+CCID:"), ("AT+ICCID", "+ICCID:"), ("AT+QCCID", "+QCCID:")):
        value = at_result(link, cmd, prefix)
        result = re.search(r"\b89\d{16,20}\b", value)
        if result:
            iccid = result[0]
            break
    number = at_result(link, "AT+CNUM", "+CNUM:")
    match = re.search(r',\s*"(\+?\d{3,18})"\s*,', number)
    phone = match[1] if match else ""
    spn = at_result(link, "AT+CSPN?", "+CSPN:") or at_result(link, "AT+COPS?", "+COPS:")
    provider = re.search(r'"([^"\r\n]{1,80})"', spn)
    return iccid, phone, provider[1] if provider else "", ""


def inspect(endpoint, engine):
    try:
        with endpoint.open() as link:
            if endpoint.transport == "at":
                basic = read_at_card(link)
                if basic is None:
                    return None
                iccid, phone, provider, state = basic
                if state:
                    return CardEntry(endpoint, state=state)
            else:
                iccid, phone, provider = pcsc.read_contact_card(link)
            try:
                eid = engine.read_eid(link)
            except (CardError, OSError):
                if iccid or endpoint.transport == "at":
                    return CardEntry(endpoint, provider, phone, iccid)
                return None
            try:
                profiles = engine.list_profiles(link)
                state = ""
            except (CardError, OSError):
                profiles, state = [], "已识别 eUICC，套餐列表待重读"
            active = next((p for p in profiles if p.get("profileState") == "enabled"), {})
            return CardEntry(endpoint, active.get("serviceProviderName") or provider, phone,
                             active.get("iccid") or iccid, eid, profiles, state)
    except (OSError, CardError):
        return None


def windows_cards():
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command",
             (RESOURCE / "windows_cellular.ps1").read_text(encoding="utf-8")],
            capture_output=True, encoding="utf-8-sig", errors="replace", timeout=7, check=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        found = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    return [CardEntry(Endpoint("wwan", row["iccid"], "Windows 蜂窝网络"), row.get("provider") or "",
                      row.get("phone") or "", row["iccid"], state="由 Windows 蜂窝网络管理")
            for row in found if isinstance(row, dict) and row.get("iccid")]


def merge(entries):
    cards = []
    for card in sorted(entries, key=lambda item: (not item.manageable, item.endpoint.transport == "wwan")):
        for index, present in enumerate(cards):
            both_euicc = bool(card.eid and present.eid)
            same = card.eid == present.eid if both_euicc else bool(card.iccid and present.iccid == card.iccid)
            if same:
                cards[index] = replace(present, phone=present.phone or card.phone,
                                       provider=present.provider or card.provider)
                break
        else:
            cards.append(card)
    return cards


def inventory(engine, manual_ports=()):
    endpoints = serial_endpoints(manual_ports)
    endpoints += [Endpoint("pcsc", name, name) for name in pcsc.readers()]
    with ThreadPoolExecutor(max_workers=5) as pool:
        native = pool.submit(windows_cards)
        readings = [pool.submit(inspect, endpoint, engine) for endpoint in endpoints]
        entries = [reading.result() for reading in readings]
        return merge([entry for entry in entries if entry] + native.result())


def scan_hardware():
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = (RESOURCE / "search_modem.ps1").read_text(encoding="utf-8")
    try:
        result = subprocess.run(
            [str(powershell), "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, timeout=160, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return 27
    return result.returncode


def search_modem(engine, manual_ports, progress):
    # A working modem needs only a fresh read. Reader-only cards do not
    # establish that Windows has enumerated the modem.
    cards = inventory(engine, manual_ports)
    if any(card.endpoint.transport == "at" for card in cards):
        return cards, "已找到模块，卡片列表已更新。"
    progress("正在检查 USB 设备，必要时会重启故障模块。请留意 Windows 授权提示。")
    code = scan_hardware()
    errors = {
        21: "检测到多个移远模块，请在设备管理器中确认故障设备。",
        22: "模块或 AT 串口已停用，请在设备管理器中启用。",
        24: "无法确认模块对应的 USB 网卡，请检查连接后重试。",
        25: "Windows 未能重启模块，请检查模块供电。",
        27: "等待 Windows 扫描超时，请稍后刷新。",
        28: "已取消管理员授权，可再次点击搜索。",
        30: "网卡未能重新启用，请在设备管理器中启用该模块的 Remote NDIS 网卡。",
    }
    if code not in (0, 23, 29):
        return cards, errors.get(code, f"硬件扫描失败（{code}），请检查 Windows 设备管理器。")
    progress("正在等待模块启动并读取 SIM 卡…")
    deadline = time.monotonic() + (6 if code == 23 else 24)
    first_seen = {}
    while True:
        cards = inventory(engine, manual_ports)
        modems = [card for card in cards if card.endpoint.transport == "at"]
        now = time.monotonic()
        first_seen = {card.endpoint: first_seen.get(card.endpoint, now) for card in modems}
        # A faulty USB connection can disappear every five seconds during startup.
        stable = [ep.address for ep, since in first_seen.items() if code != 29 or now - since >= 6]
        if stable:
            ports = "、".join(stable)
            return cards, f"已找到模块（{ports}），卡片列表已更新。"
        if now >= deadline:
            if code == 29:
                return cards, "尝试恢复后仍无法稳定读取 SIM 卡。请让模块完全断电后再连接。"
            if serial_endpoints(manual_ports):
                return cards, "发现串口，但未读到卡。请检查模块供电、SIM 卡或串口占用。"
            return cards, "未检测到可用的模块串口。请检查 USB 连接和模块供电。"
        time.sleep(1)
