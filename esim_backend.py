"""SGP.22 provisioning through lpac and the Quectel USB AT port."""

from dataclasses import dataclass
import hmac
import ipaddress
import json
import os
from pathlib import Path
import queue
import re
import secrets
import subprocess
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import serial


class CardError(Exception):
    pass


class Duplicate(CardError):
    pass


class Cancelled(CardError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def carrier_request(payload, carrier_host):
    url = urlsplit(payload["url"])
    if (url.scheme != "https" or url.hostname != carrier_host or url.port not in (None, 443)
            or url.username or url.password or not carrier_host):
        raise CardError("下载引擎请求了激活码中未指定的运营商地址。")
    headers = dict(line.split(":", 1) for line in payload["headers"])
    request = Request(url.geturl(), data=bytes.fromhex(payload["tx"]), method="POST",
                      headers={key.strip(): value.strip() for key, value in headers.items()})
    try:
        result = build_opener(NoRedirect()).open(request, timeout=24)
    except HTTPError as error:
        result = error
    with result:
        limit = 16 * 1024 * 1024
        response = result.read(limit + 1)
        if len(response) > limit:
            raise CardError("运营商返回的套餐回应超过大小限制。")
        # Return an HTTP response, including a structured operator error when present.
        return {"rcode": result.code, "rx": (response or b"{}").hex()}


@dataclass(frozen=True)
class Activation:
    host: str
    token: str
    fields: tuple[str, ...]

    @property
    def code(self):
        return "$".join(("LPA:1", self.host, self.token, *self.fields))

    @classmethod
    def parse(cls, raw):
        parts = raw.strip().split("$")
        if len(parts) < 3 or len(parts) > 5 or parts[0].upper() not in ("LPA:1", "1"):
            raise CardError("请输入完整的 eSIM 激活码，格式为 LPA:1$服务器$匹配码。")
        host = parts[1].strip().rstrip(".").lower()
        token = parts[2].strip()
        labels = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
        if len(host) > 253 or not re.fullmatch(rf"(?:{labels}\.)+{labels}", host):
            raise CardError("SM-DP+ 服务器应为运营商提供的域名。")
        if not re.fullmatch(r"[a-zA-Z0-9-]{1,255}", token):
            raise CardError("匹配码为空或包含当前下载引擎不支持的字符。")
        if any(not re.fullmatch(r"[a-zA-Z0-9.-]{0,128}", field) for field in parts[3:]):
            raise CardError("激活码包含无效的附加字段。")
        return cls(host, token, tuple(parts[3:]))


class CardState:
    def __init__(self, path):
        self.path = Path(path)
        if self.path.exists():
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
        else:
            self.data = {"key": secrets.token_hex(32), "codes": {}, "names": {}}

    def key(self, *values):
        return hmac.new(bytes.fromhex(self.data["key"]), "\0".join(values).encode(), "sha256").hexdigest()

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")
        temp.replace(self.path)

    def code_seen(self, eid, activation, profiles):
        installed = {self.key(eid, item["iccid"]) for item in profiles}
        return self.data["codes"].get(self.key(eid, activation.host, activation.token)) in installed

    def record(self, eid, activation, iccid):
        self.data["codes"][self.key(eid, activation.host, activation.token)] = self.key(eid, iccid)
        self.save()

    def rename(self, eid, iccid, name):
        key = self.key(eid, iccid)
        if name:
            self.data["names"][key] = name
        else:
            self.data["names"].pop(key, None)
        self.save()

    def card_key(self, eid, iccid):
        return self.key("power", eid, iccid.rstrip("Ff"))

    @property
    def power(self):
        return self.data.get("power", {})

    def remember_data(self, eid, iccid, enabled, closed=False):
        """Remember whether this card should have mobile data after the next start."""
        self.data["power"] = {"card": self.card_key(eid, iccid) if iccid else "", "data": bool(enabled),
                              "closed": closed}
        self.save()

    def mark_open(self):
        if self.power.get("closed"):
            self.data["power"] = {**self.power, "closed": False}
            self.save()

    def alias(self, eid, iccid):
        return self.data["names"].get(self.key(eid, iccid))


class AtLink:
    def __init__(self, port):
        self.port = port
        self.serial = None
        self.open_channels = set()
        self.use_csim = False

    def __enter__(self):
        try:
            self.serial = serial.Serial(self.port, 115200, timeout=0.2, write_timeout=2)
            self.command("AT", timeout=2)
        except (serial.SerialException, OSError, CardError) as exc:
            self.__exit__(None, None, None)
            raise CardError(f"无法使用 {self.port}。请检查模块连接和串口占用。") from exc
        return self

    def __exit__(self, *_):
        if self.serial:
            for channel in tuple(self.open_channels):
                try:
                    self.close_channel(channel)
                except (CardError, OSError):
                    pass
            self.serial.close()

    def command(self, text, expected=None, timeout=8):
        self.serial.write(text.encode("ascii") + b"\r")
        deadline = time.monotonic() + timeout
        reply = None
        pending = bytearray()
        while time.monotonic() < deadline:
            pending.extend(self.serial.readline())
            if not pending.endswith(b"\n"):
                continue
            line = pending.decode("ascii", errors="ignore").strip()
            pending.clear()
            if line == "OK":
                if expected is not None and reply is None:
                    raise CardError("模块返回了空的卡片响应。")
                return reply
            if re.match(r"^(ERROR|\+CM[ES] ERROR:.*)$", line):
                raise CardError(f"模块拒绝了卡片指令（{line}）。")
            if expected is not None and line.startswith(expected):
                reply = line[len(expected):].strip()
        raise CardError("等待模块响应超时。")

    def transmit(self, name, prefix, command):
        result = self.command(f'{name}={prefix}{len(command)},"{command}"', f'+{name[3:]}:', 12)
        match = re.fullmatch(r'\d+,\s*"?([0-9A-Fa-f]+)"?', result)
        if not match or len(match[1]) < 4 or len(match[1]) % 2:
            raise CardError("模块返回了无法识别的卡片数据。")
        return match[1]

    def close_channel(self, channel):
        if channel in self.open_channels:
            if self.use_csim:
                self.transmit("AT+CSIM", "", f"007080{channel:02X}00")
            else:
                self.command(f"AT+CCHC={channel}", timeout=2)
            self.open_channels.discard(channel)

    def apdu(self, func, value):
        if func in ("connect", "disconnect"):
            return 0, None
        if func == "logic_channel_open":
            aid = bytes.fromhex(value).hex().upper()
            self.use_csim = False
            try:
                response = self.command(f'AT+CCHO="{aid}"', "+CCHO:")
                channel = int(response.split(",", 1)[0])
            except CardError:
                result = self.transmit("AT+CSIM", "", "0070000001")
                if len(result) != 6 or not result.upper().endswith("9000"):
                    raise CardError("模块没有开放 eSIM 逻辑通道。")
                channel = int(result[:2], 16)
                self.use_csim = True
            if not 1 <= channel <= 19:
                raise CardError("模块返回了无效的 SIM 通道号。")
            self.open_channels.add(channel)
            if self.use_csim:
                cla = channel if channel < 4 else 0x40 + channel - 4
                response = self.transmit("AT+CSIM", "", f"{cla:02X}A40400{len(aid)//2:02X}{aid}")
                if response[-4:].upper() != "9000" and response[-4:-2].upper() not in ("61", "9F"):
                    self.close_channel(channel)
                    raise CardError("此卡没有开放 eUICC 管理应用。")
            return channel, None
        if func == "logic_channel_close":
            self.close_channel(int(value, 16))
            return 0, None
        if func == "transmit":
            if len(self.open_channels) != 1:
                raise CardError("未建立唯一的 eSIM 管理通道。")
            apdu = bytes.fromhex(value).hex().upper()
            chan = next(iter(self.open_channels))
            if self.use_csim:
                return 0, self.transmit("AT+CSIM", "", apdu)
            return 0, self.transmit("AT+CGLA", f"{chan},", apdu)
        raise CardError("下载引擎请求了未知的卡片操作。")


def supports_cellular_switch(card):
    try:
        model_suffix = card.command("AT+CGMM", "RM500U", timeout=2)
    except CardError:
        return False
    return model_suffix in ("-CNV", "-CN")


def cellular_setting(card):
    # The module returns a row for each context. RNDIS on this module uses CID 1.
    row = card.command("AT+QNETDEVCTL?", "+QNETDEVCTL: 1,")
    match = re.fullmatch(r"([0-3]),\s*([01])", row)
    if not match:
        raise CardError("无法识别模块的蜂窝数据设置，请刷新。")
    return int(match[1]), match[2] == "1"


def cellular_status(card):
    """Dial mode, and whether the module currently holds an address."""
    mode, connected = cellular_setting(card)
    if mode in (1, 3):
        # The setting can disagree with the live session. An assigned address is
        # direct evidence, so a working session is never redialed by mistake.
        try:
            reply = card.command("AT+QNETDEVSTATUS=1", "+QNETDEVSTATUS:", timeout=3)
            address = ipaddress.IPv4Address(reply.split(",", 1)[0].strip(' "'))
            connected = not address.is_unspecified
        except (CardError, ValueError):
            pass
    return mode, connected


def registered(card):
    """True once the module has joined a home or roaming network."""
    for name in ("CEREG", "C5GREG"):
        try:
            fields = card.command(f"AT+{name}?", f"+{name}:", timeout=3).split(",")
        except CardError:
            continue
        if len(fields) > 1 and fields[1].strip() in ("1", "5"):
            return True
    return False


def signal_levels(card):
    """Return only measured RSRP values. 255 indicates no measurement."""
    try:
        values = [int(v) for v in card.command("AT+CESQ", "+CESQ:", timeout=2).split(",")]
    except (CardError, ValueError):
        return ()
    levels = []
    if len(values) >= 6 and 0 <= values[5] <= 97:
        levels.append(("4G", values[5] - 141))
    if len(values) >= 9 and 0 <= values[7] <= 126:
        levels.append(("5G", values[7] - 157))
    return tuple(levels)


def signal_text(card):
    levels = signal_levels(card)
    if not levels:
        return ""
    weak = "，偏弱" if max(db for _, db in levels) < -110 else ""
    return "信号 " + " / ".join(f"{kind} {db} dBm" for kind, db in levels) + weak


def cellular_enabled(card):
    mode, _ = cellular_setting(card)
    return mode in (1, 3)


def set_cellular(card, enabled):
    operation = "3,1" if enabled else "2,0"
    card.command(f"AT+QNETDEVCTL=1,{operation}", timeout=20)
    if cellular_enabled(card) != enabled:
        raise CardError("模块尚未确认蜂窝数据设置，请刷新后重试。")


def module_enabled(card):
    return card.command("AT+CFUN?", "+CFUN:", timeout=3).split(",", 1)[0].strip() == "1"


def set_module(card, enabled):
    """Full function, or radio and SIM off. Either way the USB ports remain available."""
    card.command(f"AT+CFUN={int(enabled)}", timeout=15)
    if module_enabled(card) != enabled:
        raise CardError("模块尚未确认开关状态。")


class Lpac:
    def __init__(self, engine, state):
        self.engine = Path(engine).resolve()
        self.state = state

    def run(self, card, *args, preview=None, progress=None, carrier_host=None):
        env = {key: val for key, val in os.environ.items() if not key.upper().startswith("LPAC_")}
        env["LPAC_APDU"] = "stdio"
        env["LPAC_HTTP"] = "stdio"
        process = subprocess.Popen(
            [str(self.engine), *args], cwd=self.engine.parent, env=env, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
            errors="replace", creationflags=subprocess.CREATE_NO_WINDOW,
        )
        events = queue.Queue()

        def read_output():
            for line in process.stdout:
                events.put(line)
            events.put(None)

        reader = threading.Thread(target=read_output, daemon=True)
        reader.start()
        final = None
        metadata = None
        accepted = False
        transport_error = None
        pending_decision = None
        try:
            while True:
                try:
                    line = events.get(timeout=120 if preview else 20)
                except queue.Empty as exc:
                    raise CardError("等待 eSIM 引擎超时。请刷新卡片列表再判断是否已写入。") from exc
                if line is None:
                    break
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                payload = event["payload"]
                if event["type"] == "apdu":
                    try:
                        code, data = card.apdu(payload["func"], payload.get("param"))
                    except (ValueError, CardError, OSError) as exc:
                        transport_error = exc
                        code, data = -1, None
                    print(json.dumps({"type": "apdu", "payload": {"ecode": code, "data": data}}),
                          file=process.stdin, flush=True)
                elif event["type"] == "http":
                    try:
                        response = carrier_request(payload, carrier_host)
                    except (CardError, ValueError, OSError):
                        response = {"rcode": 503, "rx": "7b7d"}
                    print(json.dumps({"type": "http", "payload": response}), file=process.stdin, flush=True)
                elif event["type"] == "progress" and preview:
                    stage = payload.get("message")
                    if stage in ("es8p_meatadata_parse", "es8p_metadata_parse"):
                        metadata = payload.get("data")
                    elif stage == "preview":
                        try:
                            accepted = bool(preview(metadata))
                        except (Duplicate, CardError) as exc:
                            pending_decision = exc
                        print("y" if accepted else "n", file=process.stdin, flush=True)
                    elif stage == "es10b_prepare_download" and not accepted:
                        raise CardError("运营商未提供可用于查重的套餐资料，写入已取消。")
                    elif stage == "es10b_load_bound_profile_package" and progress:
                        progress("正在写入实体卡…")
                elif event["type"] == "lpa":
                    final = payload
            process.wait(timeout=4)
            if pending_decision:
                raise pending_decision
            if preview and metadata and not accepted:
                raise Cancelled("已取消写入。")
            if not final or final.get("code") != 0:
                if transport_error:
                    raise CardError(str(transport_error))
                if process.returncode == 0xC0000135:
                    raise CardError("eSIM 引擎缺少 Windows 运行库。请重新解压完整发布包。")
                raise self.result_error(final)
            return final.get("data")
        except (BrokenPipeError, subprocess.TimeoutExpired) as exc:
            raise CardError("eSIM 引擎意外结束。请刷新卡片列表。") from exc
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            reader.join(timeout=2)
            process.stdin.close()
            process.stdout.close()

    @staticmethod
    def result_error(result):
        message = str((result or {}).get("message") or "")
        raw = (result or {}).get("data")
        detail = str(raw).lower()
        compact = re.sub(r"[^a-z]", "", detail)
        if "iccidalreadyused" in compact or "iccidalreadyexists" in compact:
            return Duplicate("重复：卡里已存在这个 ICCID。")
        labels = {
            "es9p_initiate_authentication": "无法与 SM-DP+ 建立认证，请核对地址和网络。",
            "es9p_authenticate_client": "运营商未接受此次请求。激活码可能已使用、已过期或绑定了其他设备。",
            "es10b_prepare_download": "卡片未接受下载请求，请核对运营商确认码。",
            "es9p_get_bound_profile_package": "运营商未提供套餐包，请核对确认码及套餐状态。",
            "es10b_load_bound_profile_package": "套餐包写入失败，请刷新并检查卡内状态。",
            "es10c_enable_profile": "卡片未接受切换，请检查套餐状态和运营商限制。",
        }
        return CardError(labels.get(message, "无法完成卡片操作。请确认 9eSIM 已插好并刷新。"))

    def snapshot(self, card):
        eid = self.read_eid(card)
        profiles = self.list_profiles(card)
        return eid, profiles

    def read_eid(self, card):
        info = self.run(card, "chip", "info")
        eid = info.get("eidValue") if isinstance(info, dict) else None
        if not isinstance(eid, str) or not re.fullmatch(r"\d{32}", eid):
            raise CardError("模块已连接，但卡片未报告有效的 eUICC EID。")
        return eid

    def list_profiles(self, card):
        profiles = self.run(card, "profile", "list")
        if not isinstance(profiles, list) or any(not item.get("iccid") for item in profiles):
            raise CardError("无法读取完整的卡内套餐列表。")
        return profiles

    def add(self, card, expected_eid, activation, confirmation, confirm, progress):
        eid, before = self.snapshot(card)
        if eid != expected_eid:
            raise CardError("实体卡已更换，请刷新后重试。")
        if self.state.code_seen(eid, activation, before):
            raise Duplicate("重复：此激活码对应的套餐已在这张卡内。")
        installed = {item["iccid"] for item in before}
        selected_iccid = None

        def inspect(metadata):
            nonlocal selected_iccid
            selected_iccid = metadata.get("iccid") if isinstance(metadata, dict) else None
            if not isinstance(selected_iccid, str) or not re.fullmatch(r"\d{18,22}", selected_iccid):
                raise CardError("运营商未返回有效 ICCID，无法完成查重。")
            if selected_iccid in installed:
                raise Duplicate("重复：该套餐的 ICCID 已存在于这张卡。")
            return confirm(metadata)

        args = ["profile", "download", "-p", "-a", activation.code]
        if confirmation:
            args.extend(("-c", confirmation))
        download = self.run(card, *args, preview=inspect, progress=progress, carrier_host=activation.host)
        eid_after, after = self.snapshot(card)
        added = next((item for item in after if item["iccid"] == selected_iccid), None)
        if eid_after != eid or added is None:
            raise CardError("下载已返回，请刷新并核对卡内套餐。")
        old_active = {item["iccid"] for item in before if item.get("profileState") == "enabled"}
        new_active = {item["iccid"] for item in after if item.get("profileState") == "enabled"}
        if added.get("profileState") != "disabled" or new_active != old_active:
            raise CardError("卡片返回了意外的启用状态，请刷新查看当前启用套餐。")
        self.state.record(eid, activation, selected_iccid)
        sequence = download.get("seqNumber") if isinstance(download, dict) else None
        receipt_delivered = False
        if isinstance(sequence, int) and not isinstance(sequence, bool) and 0 <= sequence < 2**32:
            progress("卡片已写入，正在向运营商发送安装回执…")
            try:
                self.run(card, "notification", "process", "-r", str(sequence), carrier_host=activation.host)
                receipt_delivered = True
            except CardError:
                # lpac leaves the notification on the card when it receives no acknowledgement.
                pass
        return eid, after, added, receipt_delivered

    def recover_data(self, card, expected_eid, expected_active):
        # Only retry an existing automatic dial that is still disconnected.
        if not expected_eid or not expected_active or not supports_cellular_switch(card):
            raise CardError("未确认当前套餐，未重新拨号。")
        eid, profiles = self.snapshot(card)
        active = [p["iccid"] for p in profiles if p.get("profileState") == "enabled"]
        current = card.command("AT+QCCID", "+QCCID:", timeout=2).strip('"').rstrip("Ff")
        if eid != expected_eid or active != [expected_active] or current != expected_active.rstrip("Ff"):
            raise CardError("卡片或套餐已变化，未重新拨号。")
        if cellular_status(card) != (3, False):
            return
        try:
            card.command("AT+QNETDEVCTL=1,0,0", timeout=20)
            time.sleep(3)
        finally:
            # Stopping here would leave data off as if the user had disabled it.
            for attempt in range(3):
                try:
                    set_cellular(card, True)
                    break
                except CardError:
                    if attempt == 2:
                        raise
                    time.sleep(1)

    def change_cellular(self, card, expected_eid, target, expected_active, expected_data):
        eid, profiles = self.snapshot(card)
        if eid != expected_eid or not supports_cellular_switch(card):
            raise CardError("模块或实体卡已更换，请刷新后重试。")
        active = [p["iccid"] for p in profiles if p.get("profileState") == "enabled"]
        if active != ([expected_active] if expected_active else []) or cellular_enabled(card) != expected_data:
            raise CardError("套餐或蜂窝数据状态已变化，请刷新后重新选择。")
        if target not in {p["iccid"] for p in profiles}:
            raise CardError("套餐已变化，请刷新。")
        if expected_active:
            current = card.command("AT+QCCID", "+QCCID:", timeout=2).strip('"').rstrip("Ff")
            if current != expected_active.rstrip("Ff"):
                raise CardError("模块当前使用的套餐已改变，请刷新后重试。")
        turn_on = not (expected_data and expected_active == target)
        if expected_data:
            set_cellular(card, False)
        if turn_on:
            if expected_active != target:
                eid, profiles = self.switch(card, eid, target)
            # The eUICC and the modem can finish switching at different times.
            for attempt in range(20):
                try:
                    current = card.command("AT+QCCID", "+QCCID:", timeout=2)
                    if current.strip('"').rstrip("Ff") == target.rstrip("Ff"):
                        break
                except CardError:
                    pass
                if attempt == 19:
                    raise CardError("模块尚未识别目标套餐，蜂窝数据保持关闭。请刷新后重试。")
                time.sleep(0.5)
            set_cellular(card, True)
        return (eid, profiles), turn_on

    def switch(self, card, expected_eid, iccid):
        eid, profiles = self.snapshot(card)
        if eid != expected_eid:
            raise CardError("实体卡已更换，请刷新后重试。")
        profile = next((item for item in profiles if item["iccid"] == iccid), None)
        if not profile or profile.get("profileState") != "disabled":
            raise CardError("请选择一个卡内已停用的套餐。")
        self.run(card, "profile", "enable", iccid, "1")
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                eid_after, after = self.snapshot(card)
            except CardError:
                time.sleep(0.5)
                continue
            if eid_after != eid:
                raise CardError("实体卡已更换，请刷新。")
            if {p["iccid"] for p in after if p.get("profileState") == "enabled"} == {iccid}:
                return eid, after
            time.sleep(0.5)
        raise CardError("卡片暂未确认切换结果，请刷新后查看。")
