"""Read-only modem telemetry and immutable actions shared by the home page and tray."""

from dataclasses import dataclass

from discovery import CardEntry, module_ports
from esim_backend import CardError, cellular_status, signal_levels, supports_cellular_switch


@dataclass(frozen=True)
class Radio:
    card: CardEntry | None = None
    enabled: bool | None = None
    connected: bool = False
    levels: tuple = ()

    @property
    def bars(self):
        if not self.levels:
            return 0
        db = self.levels[-1][1]
        return 1 + sum(db >= boundary for boundary in (-110, -100, -90))

    @property
    def signal(self):
        if not self.levels:
            return "暂无信号读数"
        kind, db = self.levels[-1]
        return f"{kind}   {db} dBm"

    @property
    def active(self):
        if self.card:
            return next((p["iccid"] for p in self.card.profiles if p.get("profileState") == "enabled"), None)

    @property
    def selectable(self):
        return (self.card and self.card.manageable and not self.card.state and self.enabled is not None
                and sum(p.get("profileState") == "enabled" for p in self.card.profiles) <= 1)


def read_radio(cards):
    ports = module_ports()
    matches = [c for c in cards if c.endpoint.transport == "at" and c.endpoint.address in ports]
    if len(ports) != 1 or len(matches) != 1:
        return Radio()
    card = matches[0]
    try:
        with card.endpoint.open() as link:
            if supports_cellular_switch(link):
                mode, connected = cellular_status(link)
                enabled = mode in (1, 3)
                return Radio(card, enabled, enabled and connected, signal_levels(link))
    except (CardError, OSError):
        pass
    return Radio(card)


@dataclass(frozen=True)
class Choice:
    eid: str
    active: str | None
    enabled: bool
    target: str
    turn_on: bool

    def valid(self, radio):
        return bool(radio.selectable and radio.card.eid == self.eid and radio.active == self.active
                    and radio.enabled == self.enabled and self.target in {p["iccid"] for p in radio.card.profiles}
                    and self.turn_on == (not self.enabled or self.target != self.active))


def menu_rows(radio, names, status, latency, busy=False):
    """Native menu rows are (text, action, checked). Never resolve clicks by list position."""
    rows = [(f"{radio.signal}   {radio.bars}/4 格     {latency}", None, False), (status, None, False)]
    if radio.selectable and names:
        rows += [None, ("蜂窝数据", None, False)]
        for target, name in names.items():
            current = radio.enabled and radio.active == target
            action = None if busy or current else Choice(radio.card.eid, radio.active, radio.enabled, target, True)
            rows.append((name, action, current))
        off = None
        if radio.enabled and radio.active and not busy:
            off = Choice(radio.card.eid, radio.active, True, radio.active, False)
        rows.append(("关闭蜂窝数据", off, not radio.enabled))
    rows.extend([None, ("打开 SIM Deck", "open", False), ("设置…", "settings", False),
                 None, ("退出 SIM Deck", "quit", False)])
    return tuple(rows)
