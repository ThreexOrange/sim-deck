"""SIM Deck home status and settings. All widgets live on the Tk thread."""

import tkinter as tk
from tkinter import ttk

from appearance import (BG, BLUE, FONT, LINE, MUTED, PANEL, TEXT, setting_icon,
                        signal_icon, switch_image)


def label(parent, text="", size=10, color=TEXT, weight="normal", **options):
    return tk.Label(parent, text=text, font=(FONT, size, weight), bg=PANEL, fg=color, **options)


def image_button(parent, command, image):
    return tk.Button(parent, command=command, image=image, cursor="hand2", bd=0, bg=PANEL,
                     activebackground=PANEL, relief="flat", highlightthickness=0, takefocus=True)


class StatusPanel:
    def __init__(self, parent):
        box = ttk.Frame(parent, style="Card.TFrame", padding=(18, 13))
        box.pack(fill="x", pady=(0, 9))
        box.columnconfigure(1, weight=1)
        self.last = None
        self.icons = [signal_icon(parent, count) for count in range(5)]
        self.bars = label(box, image=self.icons[0])
        self.bars.grid(row=0, column=0, rowspan=2, padx=(0, 14))
        self.signal = label(box, "正在读取信号…", 12, TEXT, "bold")
        self.signal.grid(row=0, column=1, sticky="w")
        self.state = label(box, "正在检查蜂窝网络", 9, MUTED)
        self.state.grid(row=1, column=1, sticky="w")
        self.latency = label(box, "—", 14, TEXT, "bold")
        self.latency.grid(row=0, column=2, sticky="e")
        label(box, "连接延迟", 9, MUTED).grid(row=1, column=2, sticky="e")

    def update(self, radio, status, latency):
        state_key = (radio.bars, radio.signal, status, latency)
        if state_key == self.last:
            return
        self.last = state_key
        self.bars.configure(image=self.icons[radio.bars])
        self.signal.configure(text=radio.signal)
        self.state.configure(text=status, fg="#167545" if radio.connected and latency.endswith("ms") else MUTED)
        self.latency.configure(text=latency)


class Settings:
    def __init__(self, deck):
        self.deck = deck
        page = self.page = tk.Frame(deck.root, bg=BG)
        top = tk.Frame(page, bg=BG)
        top.pack(fill="x", pady=(0, 10))
        ttk.Button(top, text="‹  返回", command=deck.hide_settings, style="Deck.TButton").pack(side="left")
        tk.Label(top, text="设置", bg=BG, fg=TEXT, font=(FONT, 19, "bold")).pack(side="left", padx=12)
        tk.Label(top, text="SIM Deck  0.4.0", bg=BG, fg=MUTED, font=(FONT, 9)).pack(side="right")
        self.icons = [setting_icon(page, name, color) for name, color in (
            ("power", "#30b95b"), ("port", "#797d88"), ("signal", "#1677ee"))]
        self.switches = [switch_image(page, on) for on in (False, True)]

        def group():
            box = ttk.Frame(page, style="Card.TFrame", padding=(16, 6))
            box.pack(fill="x", pady=(0, 10))
            return box

        def row(box, icon, title):
            frame = tk.Frame(box, bg=PANEL)
            frame.pack(fill="x", pady=8)
            label(frame, image=icon).pack(side="left", padx=(0, 10))
            label(frame, title, 11).pack(side="left")
            return frame

        def link(frame, text, command):
            b = tk.Button(frame, command=command, text=text, font=(FONT, 10), fg=BLUE, cursor="hand2",
                          bg=PANEL, activebackground=PANEL, activeforeground=BLUE, bd=0, highlightthickness=0)
            b.pack(side="right", padx=5)
            return b

        box = group()
        start = row(box, self.icons[0], "开机自启动并在后台运行")
        self.toggle = image_button(start, self.switch, self.switches[int(deck.keep_running)])
        self.toggle.pack(side="right", padx=4)
        note = label(box, "登录后在托盘运行，重启一次模块并恢复原套餐的数据开关。"
                          "关机时先关闭蜂窝数据，再关闭模块射频和 SIM。", 9, MUTED, justify="left", anchor="w")
        note.pack(fill="x", padx=(42, 6), pady=(0, 8))
        box.bind("<Configure>", lambda e: note.configure(wraplength=max(180, e.width-92)))
        box = group()
        self.ports = link(row(box, self.icons[1], "AT 串口"), self.port_text(), deck.configure_ports)
        tk.Frame(box, bg=LINE, height=1).pack(fill="x", padx=(42, 0))
        tools = row(box, self.icons[2], "模块维护")
        self.restart = link(tools, "重启模块", deck.restart)
        self.search = link(tools, "搜索 5G 模块", self.search_module)
        self.buttons = (self.search, self.restart, self.ports)
        box = group()
        self.values = []
        for title in ("信号强度", "蜂窝连接延迟", "最近检测"):
            frame = tk.Frame(box, bg=PANEL)
            frame.pack(fill="x", padx=4, pady=5)
            label(frame, title, 10).pack(side="left")
            value = label(frame, "—", 10, MUTED)
            value.pack(side="right")
            self.values.append(value)
        caption = tk.Label(page, text="延迟为通过蜂窝网络连接检测站点的 TCP 耗时。", fg=MUTED,
                           bg=BG, font=(FONT, 9))
        caption.pack(anchor="w", padx=12)

    def telemetry(self, radio, latency, checked_at):
        levels = "   /   ".join(f"{kind}  {db} dBm" for kind, db in radio.levels)
        for label_widget, text in zip(self.values, (levels, latency, checked_at)):
            if label_widget.cget("text") != (text or "—"):
                label_widget.configure(text=text or "—")

    def search_module(self):
        self.deck.hide_settings()
        self.deck.refresh(search=True)

    def port_text(self):
        ports = self.deck.manual_ports
        return (", ".join(ports[:2]) + (" 等" if len(ports) > 2 else "") if ports else "自动识别") + "  ›"

    def switch(self):
        self.deck.background.set(not self.deck.keep_running)
        self.deck.change_background()
        self.toggle.configure(image=self.switches[int(self.deck.keep_running)])
