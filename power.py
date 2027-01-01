"""Ordered module shutdown and start-up around a Windows shutdown."""

import time

from discovery import module_drops, module_ports, restart_module, wait_for_dial
from esim_backend import (AtLink, CardError, cellular_enabled, cellular_status, module_enabled, set_cellular,
                          set_module, supports_cellular_switch)


def single_port():
    ports = module_ports()
    return next(iter(ports)) if len(ports) == 1 else None


def close_module(state, card, timeout=15):
    """Mobile data off, then radio and SIM off. The AT port stays usable for the next start."""
    deadline = time.monotonic() + timeout
    wanted = None
    while True:
        port = single_port()
        if not port:
            return False
        try:
            with AtLink(port) as link:
                if not supports_cellular_switch(link):
                    return False
                if wanted is None:
                    enabled = cellular_enabled(link)
                    # Save first, so an interrupted shutdown is still restored.
                    eid, iccid = (card.eid, card.iccid) if card and card.endpoint.address == port else ("", "")
                    try:
                        live = link.command("AT+QCCID", "+QCCID:", timeout=2).strip('"')
                        if live.rstrip("Ff") != iccid.rstrip("Ff"):
                            eid, iccid = "", live
                    except CardError:
                        pass
                    state.remember_data(eid, iccid, enabled, closed=True)
                    wanted = enabled
                if cellular_enabled(link):
                    set_cellular(link, False)
                set_module(link, False)
                return True
        except (CardError, OSError):
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.3)


def wait_for_sim(link, seconds=40):
    for attempt in range(seconds):
        if attempt:
            time.sleep(1)
        try:
            if link.command("AT+CPIN?", "+CPIN:", timeout=2) == "READY":
                return
        except CardError:
            pass
    raise CardError("SIM 卡尚未就绪。")


def same_card(engine, link, expected):
    iccid = link.command("AT+QCCID", "+QCCID:", timeout=2).strip('"')
    try:
        eid = engine.read_eid(link)
    except (CardError, OSError):
        eid = ""
    return expected in (engine.state.card_key(eid, iccid), engine.state.card_key("", iccid))


def open_module(engine, progress, restore=True, timeout=120, boot=False, allow_recovery=True):
    """Find the module, switch it on, then bring mobile data up. Returns a warning or None."""
    record = engine.state.power if restore and engine.state.power.get("closed") else {}
    started = time.monotonic()
    deadline = started + timeout
    restarted = not allow_recovery
    warning = None
    if boot:
        progress("正在等待模块通电并重启…")
        restarted = True
        if not restart_module(min(45, timeout), verify=True):
            warning = "未收到模块的重启确认，已检查当前连接。"
        # The USB interface may briefly still answer on the old COM port.
        time.sleep(8)
    progress("正在搜索 5G 模块…")
    while True:
        try:
            if port := single_port():
                with AtLink(port) as link:
                    if not supports_cellular_switch(link):
                        return None
                    return prepare(engine, link, record, progress) or warning
        except (CardError, OSError):
            pass
        if not restarted and time.monotonic() - started >= 15 and len(module_drops()) >= 3:
            # The USB handshake is looping. A module reboot starts it from the beginning.
            progress("模块反复掉线，正在让它重新启动…")
            restarted = True
            restart_module(20)
            deadline = time.monotonic() + 90
        if time.monotonic() >= deadline:
            return "未能连上 5G 模块。请点击“重启模块”，仍无效时拔下模块断电后重新插入。"
        time.sleep(1)


def prepare(engine, link, record, progress):
    if not module_enabled(link):
        progress("已找到模块，正在开启…")
        set_module(link, True)
    mode, connected = cellular_status(link)
    if record.get("data") or mode in (1, 3):
        progress("模块已开启，正在等待 SIM 卡…")
        wait_for_sim(link)
    if record.get("closed") and not record.get("data") and mode in (1, 3):
        if record.get("card") and same_card(engine, link, record["card"]):
            set_cellular(link, False)
            mode = 2
    if record.get("data") and not connected:
        if not record.get("card") or not same_card(engine, link, record["card"]):
            engine.state.mark_open()
            return "SIM 卡或套餐与关机前不同，蜂窝数据保持原状，请在套餐页确认。"
        if mode != 3:
            progress("SIM 卡已就绪，正在打开蜂窝数据…")
            set_cellular(link, True)
            mode = 3
    if mode == 3 and not connected:
        progress("蜂窝数据已打开，正在注册网络…")
        wait_for_dial(link, 60)
    engine.state.mark_open()
    return None


def log(folder, text):
    """Small local activity log. It holds status text only, never card numbers."""
    path = folder / "activity.log"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > 256 * 1024:
            path.replace(folder / "activity.old.log")
        with path.open("a", encoding="utf-8") as output:
            output.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {text}\n")
    except OSError:
        pass
