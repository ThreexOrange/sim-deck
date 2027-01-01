"""Read SIM inventory from modem AT ports, PC/SC readers and Windows WWAN."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import time
from typing import NamedTuple
from xml.etree import ElementTree

import serial
from serial.tools import list_ports

from esim_backend import (AtLink, CardError, cellular_status, registered, set_cellular, signal_text,
                          supports_cellular_switch)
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


def card_endpoints(manual_ports=()):
    """List interfaces without opening any of them."""
    return serial_endpoints(manual_ports) + [Endpoint("pcsc", name, name) for name in pcsc.readers()]


def inventory(engine, manual_ports=()):
    endpoints = card_endpoints(manual_ports)
    with ThreadPoolExecutor(max_workers=5) as pool:
        native = pool.submit(windows_cards)
        readings = [pool.submit(inspect, endpoint, engine) for endpoint in endpoints]
        entries = [reading.result() for reading in readings]
        return merge([entry for entry in entries if entry] + native.result())


def module_drops():
    """Recent removals of the USB composite parent, independent of COM lifetime."""
    query = "*[System[(EventID=1010) and TimeCreated[timediff(@SystemTime) <= 20000]]]"
    try:
        result = subprocess.run(
            [str(Path(os.environ["SystemRoot"]) / "System32/wevtutil.exe"), "qe",
             "Microsoft-Windows-Kernel-PnP/Device Management", "/q:" + query,
             "/rd:true", "/c:100", "/f:xml", "/e:Events", "/uni:true"],
            capture_output=True, timeout=3, check=True, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        events = ElementTree.fromstring(result.stdout.decode("utf-16"))
        drops = {}
        for event in events:
            device = event.findtext("./{*}EventData/{*}Data[@Name='DeviceInstanceId']", "").upper()
            record = event.findtext("./{*}System/{*}EventRecordID")
            if record and device.startswith("USB\\VID_2C7C&PID_0900\\"):
                drops.setdefault(device, set()).add(record)
        return next(iter(drops.values())) if len(drops) == 1 else set()
    except (OSError, ValueError, ElementTree.ParseError, subprocess.SubprocessError):
        return set()


def drop_message(drops):
    if len(drops) >= 2:
        return f"近 20 秒内 5G 模块从 USB 断开 {len(drops)} 次。请检查供电和数据线，必要时让模块完全断电再接入。"
    return None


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


def module_ports():
    return {port.device for port in list_ports.comports()
            if (port.vid, port.pid) == (0x2C7C, 0x0900) and not IGNORED_PORT.search(port.description or "")}


def restart_module(timeout=30, verify=False):
    """Ask the module to reboot itself. This does not switch off USB power."""
    deadline = time.monotonic() + timeout
    while True:
        # During a disconnect loop the port exists for only a few seconds at a time.
        ports = module_ports()
        if len(ports) > 1:
            return False
        for port in ports:
            try:
                if verify:
                    with AtLink(port) as candidate:
                        if not supports_cellular_switch(candidate):
                            continue
                        try:
                            candidate.command("AT+CFUN=1,1", timeout=2)
                            return True
                        except (CardError, OSError):
                            # Loss of the port is also possible on a successful reboot.
                            return False
                with serial.Serial(port, 115200, timeout=0.1, write_timeout=1) as link:
                    # After a write the port can disappear before OK. Never send a second reboot.
                    try:
                        link.write(b"AT+CFUN=1,1\r")
                    except (serial.SerialException, OSError):
                        return False
                    reply = b""
                    until = time.monotonic() + 1.5
                    while time.monotonic() < until and b"ERROR" not in reply:
                        try:
                            reply += link.read(256)
                        except (serial.SerialException, OSError):
                            return False
                        if b"\r\nOK\r\n" in reply:
                            return True
                    return False
            except (CardError, serial.SerialException, OSError):
                pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.2)


class Probe(NamedTuple):
    reached: bool
    detail: str = ""


class RetryNote(str):
    """A failed site check that can be repeated without touching the modem."""


CURL_ERRORS = {
    6: "域名解析失败",
    7: "无法建立连接",
    28: "连接超时",
    35: "TLS 连接中断",
    45: "本机没有配置的源地址，请检查蜂窝网关或虚拟网卡",
    52: "连接中断",
    56: "连接中断",
    60: "证书校验失败",
}


def probe_cellular():
    """Optional local check. Never use an unbound socket or a proxy."""
    path = Path(os.environ["LOCALAPPDATA"]) / "SIM Deck" / "cellular-check.json"
    if not path.is_file():
        return None
    try:
        config = json.loads(path.read_text(encoding="utf-8-sig"))
        address = ipaddress.IPv4Address(str(config["source"]))
        host = config["host"]
        if (address.is_unspecified or address.is_loopback or address.is_multicast or
                not re.fullmatch(r"(?:[a-zA-Z0-9-]+\.)+[a-zA-Z]{2,63}", host)):
            return Probe(False, "检测配置无效")
        curl = Path(os.environ["SystemRoot"]) / "System32" / "curl.exe"
        result = subprocess.run(
            [str(curl), "-q", "--ipv4", "--noproxy", "*", "--interface", str(address),
             "--max-time", "6", "--silent", "--head", "--output", "NUL",
             "--write-out", "%{local_ip} %{http_code} %{time_namelookup} %{time_connect}", f"https://{host}/"],
            capture_output=True, timeout=9, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if result.returncode:
            return Probe(False, CURL_ERRORS.get(result.returncode, f"curl 错误 {result.returncode}"))
        local, status, lookup, connect = result.stdout.decode("ascii").split()
        if local != str(address) or not 100 <= int(status) < 600:
            return Probe(False, "未收到有效回应")
        return Probe(True, f"连接耗时 {max(0, round((float(connect) - float(lookup)) * 1000))} 毫秒")
    except subprocess.TimeoutExpired:
        return Probe(False, CURL_ERRORS[28])
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        return Probe(False, "检测配置无效或无法运行 curl")


def wait_for_dial(link, seconds):
    for attempt in range(seconds):
        if attempt:
            time.sleep(1)
        mode, connected = cellular_status(link)
        if connected or mode != 3:
            break
    return mode, connected


def wait_for_network(link, seconds=60, settle=10):
    """Give a starting module time to register. Stop early if it registers but does not dial."""
    ready = 0
    for attempt in range(seconds):
        if attempt:
            time.sleep(1)
        mode, connected = cellular_status(link)
        if connected or mode != 3:
            break
        ready = ready + 1 if registered(link) else 0
        if ready >= settle:
            break
    return mode, connected, ready > 0


def reachable(port, signal, detail):
    return f"已找到模块（{port}），蜂窝网络可达检测站点（{detail}）。{signal}"


def check_data(engine, card, progress, repair=True):
    """Report the live connection. Only repair=True may redial."""
    port = card.endpoint.address
    signal = ""
    redialed = False
    try:
        with card.endpoint.open() as link:
            if not supports_cellular_switch(link):
                return f"已找到模块（{port}），无法检测拨号状态。" if repair else None
            mode, connected = cellular_status(link)
            if repair and mode == 0:
                # Turning data off in SIM Deck uses mode 2. Mode 0 is an unfinished redial.
                progress("上次拨号没有完成，正在重新打开蜂窝数据…")
                set_cellular(link, True)
                mode, connected = cellular_status(link)
            if repair and mode == 3 and not connected and card.manageable and card.iccid:
                # The module may still be registering. A redial would restart that.
                progress("自动拨号尚未连上，正在等待模块注册网络，最多约一分钟…")
                mode, connected, joined = wait_for_network(link)
                if mode == 3 and not connected:
                    probe = probe_cellular()
                    if probe and probe.reached:
                        return reachable(port, signal_text(link), probe.detail)
                    if not joined:
                        return (f"已找到模块（{port}），尚未注册到运营商网络，请检查信号和套餐，或稍后再搜索。"
                                f"{signal_text(link)}")
                    progress("自动拨号未连上，正在核对当前套餐并尝试重拨…")
                    engine.recover_data(link, card.eid, card.iccid)
                    redialed = True
                    mode, connected = wait_for_dial(link, 30)
            signal = signal_text(link)
    except (OSError, CardError):
        return f"已找到模块（{port}），无法确认当前套餐或拨号状态，请重新搜索。"
    if mode not in (1, 3):
        return f"已找到模块（{port}），蜂窝数据开关已关闭。"
    if not connected:
        return f"已找到模块（{port}），蜂窝数据已开启但未拨通，请检查信号和套餐。{signal}"
    progress("模块已拨通，正在检测蜂窝网络…")
    # A gateway behind the module may need extra time to renew its lease after a redial.
    for attempt in range(6 if redialed else 3 if repair else 1):
        if attempt:
            time.sleep(4)
        probe = probe_cellular()
        if probe is None:
            return f"已找到模块（{port}），蜂窝拨号已连接，未检测外网。{signal}"
        if probe.reached:
            return reachable(port, signal, probe.detail)
    return RetryNote(f"已找到模块（{port}），已拨号但暂时无法访问检测站点（{probe.detail}），正在自动复查。{signal}")


def modem_status(engine, cards, progress):
    """Describe the live connection for a manual refresh without changing it."""
    ports = module_ports()
    modems = [card for card in cards if card.endpoint.transport == "at" and card.endpoint.address in ports]
    if len(modems) != 1:
        return None if modems else drop_message(module_drops())
    return check_data(engine, modems[0], progress, repair=False)


def search_modem(engine, manual_ports, progress):
    cards = inventory(engine, manual_ports)
    initial = module_drops()
    if len(initial) >= 2:
        progress(f"近 20 秒内 USB 断开 {len(initial)} 次。正在检查模块，必要时请求授权重启该设备…")
    else:
        progress("正在检查模块和 USB 网卡。修复故障设备时可能需要 Windows 授权。")
    code = scan_hardware()
    errors = {
        21: "检测到多个移远模块，请在设备管理器中确认故障设备。",
        22: "模块或 AT 串口已停用，请在设备管理器中启用。",
        24: "模块串口或 USB 网卡未就绪，请检查连接和驱动后重试。",
        25: "Windows 未能重启模块，请检查模块供电。",
        27: "等待 Windows 扫描超时，请稍后刷新。",
        28: "已取消管理员授权，可再次点击搜索。",
        30: "重新启用后模块仍未就绪，请检查设备管理器中的 Remote NDIS 网卡。",
        32: "Windows 提示设备需重启电脑后才能重新启动。请先检查模块供电和 USB 连接。",
    }
    if code not in (0, 23, 29, 31):
        return cards, errors.get(code, f"硬件扫描失败（{code}），请检查 Windows 设备管理器。")
    progress("已请求重启模块，正在检查 USB 连接是否稳定…" if code == 31 else "正在等待模块启动并读取 SIM 卡…")
    baseline = module_drops()
    seen = baseline.copy()
    watch = code in (29, 31) or len(initial) >= 2 or len(baseline) >= 2
    deadline = time.monotonic() + (6 if code == 23 and not watch else 24)
    first_seen = {}
    while True:
        cards = inventory(engine, manual_ports)
        ports = module_ports()
        modems = [card for card in cards if card.endpoint.transport == "at" and card.endpoint.address in ports]
        now = time.monotonic()
        recent = module_drops()
        if recent - seen:
            first_seen.clear()
            watch = True
            if len(recent - baseline) >= 2 and not modems:
                return cards, drop_message(recent)
            seen |= recent
        first_seen = {card.endpoint: first_seen.get(card.endpoint, now) for card in modems}
        # A faulty USB connection can disappear every five seconds during startup.
        stable = [m for m in modems if not watch or now - first_seen[m.endpoint] >= 6]
        if stable:
            if code == 0 or len(stable) != 1:
                return cards, f"已找到模块（{stable[0].endpoint.address}），请再次搜索以核对 USB 网卡。"
            return cards, check_data(engine, stable[0], progress)
        if now >= deadline:
            if warning := drop_message(recent):
                return cards, warning
            if watch:
                return cards, "仍无法稳定读取 SIM 卡，请检查模块供电、串口占用和卡片状态。"
            if module_ports():
                return cards, "发现串口，但未读到卡。请检查模块供电、SIM 卡或串口占用。"
            return cards, "未检测到可用的模块串口。请检查 USB 连接和模块供电。"
        time.sleep(1)
