"""SIM Deck desktop entry point and SIM inventory."""

import ctypes
import json
import os
from pathlib import Path
import queue
import re
import shutil
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from background import Tray, background_enabled, set_background, show_running_window
from discovery import (CardEntry, Endpoint, RetryNote, card_endpoints, drop_message, inventory, module_drops,
                       modem_status, module_ports, probe_cellular, restart_module, search_modem)
from esim_backend import CardState, Lpac
from appearance import BG, FONT, MUTED, PANEL, TEXT, chip_icon, install_theme, px
from manager import APP_DATA, BASE, Manager, profile_icon
from power import close_module, log, open_module
from scanner import enable_dpi_awareness


PORT_SETTINGS = APP_DATA / "ports.json"
# Full reads open the modem port. While nothing changes, read once per five 8 s ticks.
QUIET_TICKS = 4
TRANSPORT = {"at": "调制解调器串口", "pcsc": "读卡器", "wwan": "Windows 蜂窝网络"}


def configured_ports():
    try:
        items = json.loads(PORT_SETTINGS.read_text(encoding="utf-8"))
        return tuple(item for item in items if isinstance(item, str) and re.fullmatch(r"COM[1-9]\d*", item))
    except (OSError, ValueError, TypeError):
        return ()


class Deck:
    def __init__(self, root, engine, autoscan=True):
        self.root, self.engine = root, engine
        self.autoscan = autoscan
        self.events = queue.Queue()
        self.manual_ports = configured_ports() if autoscan else ()
        self.cards = []
        self.tiles = []
        self.images = []
        self.scanning = False
        self.restarting = False
        self.recheck = False
        self.probing = False
        self.endpoints = None
        self.skipped = 0
        self.details = None
        self.manual_dialog = False
        self.tray = None
        self.closed = False
        self.background = tk.BooleanVar(root, value=autoscan and background_enabled())
        # Read from the tray thread, where Tk variables are not usable.
        self.keep_running = self.background.get()
        self.root.title("SIM Deck")
        self.root.configure(bg=BG)
        self.root.geometry(f"{px(root, 724)}x{px(root, 535)}")
        self.root.minsize(580, 370)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        icon = BASE / "icons" / "manager.ico"
        if icon.exists():
            self.root.iconbitmap(default=str(icon))
        install_theme(root)
        outer = tk.Frame(root, bg=BG)
        self.home = outer
        outer.pack(fill="both", expand=True, padx=25, pady=22)
        heading = tk.Frame(outer, bg=BG)
        heading.pack(fill="x", pady=(0, 17))
        self.brand_icon = chip_icon(root, 54)
        tk.Label(heading, image=self.brand_icon, bg=BG).pack(side="left", padx=(0, 14))
        self.search_button = ttk.Button(heading, text="搜索 5G 模块", style="Accent.TButton",
                                        command=lambda: self.refresh(search=True))
        self.search_button.pack(side="right")
        titles = tk.Frame(heading, bg=BG)
        titles.pack(side="left")
        tk.Label(titles, text="SIM Deck", font=("Segoe UI Variable Display", 25, "bold"), bg=BG, fg=TEXT).pack(anchor="w")
        self.summary = tk.StringVar(value="正在识别 SIM 卡…")
        tk.Label(titles, textvariable=self.summary, font=(FONT, 10), bg=BG, fg=MUTED).pack(anchor="w")
        self.search_status = tk.StringVar()
        self.drop_warning = False
        self.search_label = tk.Label(outer, textvariable=self.search_status, font=(FONT, 10),
                                     bg=BG, fg=MUTED, justify="left", anchor="w")
        self.section = tk.Label(outer, text="SIM 卡", font=(FONT, 11, "bold"), bg=BG, fg=TEXT)
        self.section.pack(anchor="w", pady=(7, 8))
        outer.bind("<Configure>", lambda e: self.search_label.configure(wraplength=max(200, e.width-8)))
        frame = tk.Frame(outer, bg=BG)
        frame.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(frame, bg=BG, highlightthickness=0)
        self.canvas.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.canvas.yview)
        def scrolled(first, last):
            scroll.set(first, last)
            if float(last)-float(first) < .999:
                scroll.pack(side="right", fill="y")
            else:
                scroll.pack_forget()
        self.canvas.configure(yscrollcommand=scrolled)
        self.items = tk.Frame(self.canvas, bg=BG)
        self.items_id = self.canvas.create_window((0, 0), window=self.items, anchor="nw")
        self.items.bind("<Configure>", lambda _: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self.items_id, width=e.width))
        self.root.bind("<MouseWheel>", self.scroll)

        footer = tk.Frame(outer, bg=BG)
        footer.pack(side="bottom", before=frame, fill="x", pady=(13, 0))
        self.windows_button = ttk.Button(footer, text="Windows 蜂窝网络设置", style="Deck.TButton", command=self.open_windows)
        self.refresh_button = ttk.Button(footer, text="刷新", style="TButton", command=self.refresh)
        self.refresh_button.pack(side="right")
        self.ports_button = ttk.Button(footer, text="串口设置", style="TButton", command=self.configure_ports)
        self.ports_button.pack(side="right", padx=8)
        self.restart_button = ttk.Button(footer, text="重启模块", style="TButton", command=self.restart)
        self.restart_button.pack(side="right")
        self.buttons = (self.refresh_button, self.search_button, self.ports_button, self.restart_button)
        self.background_check = ttk.Checkbutton(outer, text="开机自启动，并在开关机时按顺序开关 5G",
                                                variable=self.background, command=self.change_background)
        self.background_check.pack(side="bottom", before=frame, anchor="w", pady=(11, 0))
        if autoscan:
            self.tray = Tray(icon, lambda action: self.events.put(("tray", action)), self.windows_shutdown,
                             self.keep_running)
            if self.keep_running:
                # Follow the program when a new version is unpacked elsewhere.
                self.save_background(True)
            root.after(80, self.start_up)
            root.after(100, self.poll)
            root.after(8000, self.auto_refresh)

    def scroll(self, event):
        if self.details is None:
            self.canvas.yview_scroll(-int(event.delta / 120), "units")

    def open_windows(self):
        try:
            os.startfile("ms-settings:network-cellular")
        except OSError:
            messagebox.showinfo("Windows 蜂窝网络", "请在 Windows 设置里打开网络和 Internet → 蜂窝网络。", parent=self.root)

    def render(self, cards):
        self.cards = cards
        for child in self.items.winfo_children():
            child.destroy()
        self.tiles.clear()
        self.images.clear()
        self.windows_button.pack_forget()
        if any(card.endpoint.transport == "wwan" for card in cards):
            self.windows_button.pack(side="left")
        self.summary.set(f"已识别 {len(cards)} 张卡" if cards else "暂未识别到 SIM 卡")
        if not cards:
            tk.Label(self.items, text="连接蜂窝模块或 USB 智能卡读卡器，插入的卡会自动出现在这里。",
                     font=(FONT, 10), justify="left", bg=PANEL, fg=MUTED, padx=16, pady=18).pack(fill="x", padx=(0, 7))
        for card in cards:
            self.render_card(card)

    def render_card(self, card):
        tile = ttk.Frame(self.items, style="Card.TFrame", padding=(18, 16))
        tile.pack(fill="x", padx=(0, 7), pady=(0, 9))
        tile.columnconfigure(1, weight=1)
        logo = profile_icon(next((p for p in card.profiles if p.get("profileState") == "enabled"),
                                 {"serviceProviderName": card.provider or "SIM"}), px(tile, 52))
        self.images.append(logo)
        tk.Label(tile, image=logo, bg=PANEL).grid(row=0, column=0, rowspan=3, padx=(0, 12), sticky="w")
        title = card.provider or ("eUICC" if card.manageable else "SIM 卡")
        tk.Label(tile, text=title, font=(FONT, 13, "bold"), bg=PANEL, fg=TEXT).grid(row=0, column=1, sticky="w")
        phone = card.phone or (card.state if card.state.startswith("SIM ") else "号码未提供")
        tk.Label(tile, text=phone, font=(FONT, 10), bg=PANEL, fg=MUTED).grid(row=1, column=1, sticky="w")
        if card.manageable:
            suffix = f" · EID 尾号 {card.eid[-6:]}"
            detail = f"eUICC · {TRANSPORT[card.endpoint.transport]}{suffix}"
            if card.state:
                detail += f" · {card.state}"
            tk.Label(tile, text=detail, font=(FONT, 9), bg=PANEL, fg=MUTED).grid(row=2, column=1, sticky="w", pady=(2, 0))
            label = f"{len(card.profiles)} 个套餐  ›" if not card.state else "读取套餐  ›"
            button = ttk.Button(tile, text=label, style="Deck.TButton", command=lambda: self.open_detail(card))
            button.grid(row=0, column=2, rowspan=3, padx=(9, 0), sticky="e")
            self.tiles.append(button)

    def auto_refresh(self):
        if not self.manual_dialog and self.details is None:
            self.recheck_site()
            self.refresh(quiet=True)
        self.root.after(8000, self.auto_refresh)

    def save_background(self, enabled):
        try:
            set_background(enabled)
        except OSError:
            return False
        return True

    def change_background(self):
        enabled = self.background.get()
        if not self.save_background(enabled):
            self.background.set(not enabled)
            messagebox.showwarning("开机自启动", "Windows 未能保存自启动设置。", parent=self.root)
            return
        self.keep_running = enabled
        if self.tray:
            self.tray.show(enabled)

    def start_up(self):
        """Module first, mobile data second. Also finishes a shutdown made in this mode."""
        if self.keep_running or self.engine.state.power.get("closed"):
            self.open_module()
        else:
            self.refresh()

    def open_module(self):
        self.scanning = True
        for button in self.buttons:
            button.state(["disabled"])

        def work():
            try:
                note = open_module(self.engine, lambda msg: self.events.put(("progress", msg)))
            except Exception:
                note = "未能完成 5G 模块的开启步骤，请点击“搜索 5G 模块”重试。"
            self.events.put(("opened", note))

        threading.Thread(target=work, daemon=True).start()

    def opened(self, note):
        self.scanning = False
        for button in self.buttons:
            button.state(["!disabled"])
        self.refresh(quiet=bool(note))
        if note:
            self.show_status(f"{time.strftime('%H:%M:%S')}  {note}")
            if self.tray and self.root.state() == "withdrawn":
                self.tray.notify(note)

    def windows_shutdown(self):
        # Runs on the tray thread while Windows waits. Never interrupt an eSIM write.
        if not self.keep_running or self.restarting or (self.details and self.details.busy):
            return
        card = next((card for card in self.cards
                     if card.endpoint.transport == "at" and card.endpoint.address in module_ports()), None)
        log(APP_DATA, "Windows 正在关机，先关闭蜂窝数据，再关闭模块。")
        done = close_module(self.engine.state, card)
        log(APP_DATA, "蜂窝数据和模块已关闭。" if done else "未能确认模块已关闭。")

    def tray_action(self, action):
        if action == "quit":
            self.quit()
            return
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()
        if action == "restart":
            self.restart()

    def restart(self):
        if self.scanning or self.restarting or self.details is not None:
            return
        if not messagebox.askyesno("重启模块", "让 5G 模块重新启动？\n5G 会断开，模块启动后再重新联网。",
                                   default="no", parent=self.root):
            return
        self.restarting = True
        self.recheck = False
        for button in self.buttons:
            button.state(["disabled"])
        self.show_status("正在让模块重新启动…")

        def work():
            try:
                if not restart_module():
                    self.events.put(("restarted", "模块没有响应重启指令，请拔下模块断电后重新插入。"))
                    return
                progress = lambda msg: self.events.put(("progress", msg))
                progress("模块正在重新启动，通常需要 30–60 秒才能联网…")
                time.sleep(8)
                self.events.put(("restarted", open_module(self.engine, progress, restore=False)))
            except Exception:
                self.events.put(("restarted", "模块重启后未能确认状态，请点击刷新。"))

        threading.Thread(target=work, daemon=True).start()

    def restarted(self, note):
        self.restarting = False
        self.opened(note)

    def recheck_site(self):
        """Clear a stale failure message once the site answers. Buttons stay usable."""
        if not self.recheck or self.probing or self.scanning:
            return
        self.probing = True

        def probe():
            self.events.put(("probe", probe_cellular()))

        threading.Thread(target=probe, daemon=True).start()

    def refresh(self, quiet=False, search=False):
        if self.scanning or self.restarting or self.details is not None:
            return
        self.scanning = True
        if not quiet:
            self.recheck = False
        if search:
            self.search_status.set("正在搜索 5G 模块…")
            self.search_label.pack(before=self.section, fill="x", pady=(0, 6))
        elif not quiet:
            self.search_label.pack_forget()
            self.summary.set("正在识别 SIM 卡…")
        for button in self.buttons:
            button.state(["disabled"])
        ports = self.manual_ports
        shown = self.cards

        def read():
            try:
                progress = lambda msg: self.events.put(("progress", msg))
                if search:
                    if self.engine.state.power.get("closed"):
                        open_module(self.engine, progress, timeout=20)
                    cards, note = search_modem(self.engine, ports, progress)
                elif not quiet:
                    cards = inventory(self.engine, ports)
                    self.events.put(("cards", cards))
                    note = modem_status(self.engine, cards, progress)
                else:
                    endpoints = card_endpoints(ports)
                    if self.can_skip(endpoints, shown):
                        self.skipped += 1
                        self.events.put(("idle", None))
                        return
                    self.endpoints, self.skipped = endpoints, 0
                    cards = inventory(self.engine, ports)
                    note = None
                    readable = {card.endpoint.address for card in cards if card.endpoint.transport == "at"}
                    if not readable or not readable.intersection(module_ports()):
                        note = drop_message(module_drops())
                    self.events.put(("inventory", (cards, note)))
                    return
                self.events.put(("result", (cards, note)))
            except Exception:
                self.events.put(("result", (None, "搜索失败，请检查模块连接后重试。" if search else None)))

        # Let a manual recovery finish restoring the dial mode on window close.
        threading.Thread(target=read, daemon=not search).start()

    def can_skip(self, endpoints, cards):
        """True while the same modem ports already show cards that were read completely."""
        return (self.skipped < QUIET_TICKS and endpoints == self.endpoints
                and all(endpoint.transport == "at" for endpoint in endpoints)
                and {card.endpoint for card in cards if not card.state} >= set(endpoints) != set())

    def show_status(self, text):
        if not self.search_label.winfo_manager():
            self.search_label.pack(before=self.section, fill="x", pady=(0, 6))
        self.search_status.set(text)
        log(APP_DATA, text)

    def poll(self):
        try:
            kind, payload = self.events.get_nowait()
        except queue.Empty:
            pass
        else:
            if kind in ("progress", "cards", "probe", "restarted", "opened", "tray"):
                if kind == "progress":
                    self.show_status(payload)
                elif kind == "restarted":
                    self.restarted(payload)
                elif kind == "opened":
                    self.opened(payload)
                elif kind == "tray":
                    self.tray_action(payload)
                    if self.closed:
                        return
                elif kind == "cards":
                    if payload != self.cards or not self.items.winfo_children():
                        self.render(payload)
                else:
                    self.probing = False
                    if self.recheck and payload and payload.reached:
                        self.recheck = False
                        self.show_status(f"{time.strftime('%H:%M:%S')}  蜂窝网络已恢复，可达检测站点（{payload.detail}）。")
                self.root.after(100, self.poll)
                return
            cards, note = (self.cards, None) if kind == "idle" else payload
            self.scanning = False
            if kind == "result":
                self.recheck = isinstance(note, RetryNote)
            for button in self.buttons:
                button.state(["!disabled"])
            if note:
                self.drop_warning = kind == "inventory"
                self.show_status(f"{time.strftime('%H:%M:%S')}  {note}")
            elif self.drop_warning or kind == "result" or cards != self.cards:
                self.drop_warning = False
                self.search_label.pack_forget()
            if cards is None:
                self.summary.set("扫描失败，请检查设备后刷新。")
            elif cards != self.cards or not self.items.winfo_children():
                self.render(cards)
            else:
                self.summary.set(f"已识别 {len(cards)} 张卡" if cards else "暂未识别到 SIM 卡")
        self.root.after(100, self.poll)

    def configure_ports(self):
        self.manual_dialog = True
        try:
            raw = simpledialog.askstring("已知 AT 串口", "输入调制解调器的 AT 端口，例如 COM5。多个用逗号分隔，留空恢复自动。",
                                         initialvalue=", ".join(self.manual_ports), parent=self.root)
        finally:
            self.manual_dialog = False
        if raw is None:
            return
        values = tuple(dict.fromkeys(part for part in re.split(r"[,，\s]+", raw.strip().upper()) if part))
        if any(not re.fullmatch(r"COM[1-9]\d{0,3}", v) for v in values):
            messagebox.showwarning("AT 串口", "请输入 COM 端口名称，例如 COM5。", parent=self.root)
            return
        try:
            PORT_SETTINGS.parent.mkdir(parents=True, exist_ok=True)
            PORT_SETTINGS.write_text(json.dumps(values), encoding="utf-8")
        except OSError:
            messagebox.showwarning("AT 串口", "无法保存本机串口设置。", parent=self.root)
            return
        self.manual_ports = values
        self.refresh()

    def open_detail(self, card):
        if self.scanning or self.restarting:
            self.root.after(200, lambda: self.open_detail(card) if card in self.cards else None)
            return
        if self.details or not card.manageable:
            return
        self.home.pack_forget()
        self.root.title("SIM Deck · eSIM 套餐")
        manager = Manager(self.root, self.engine, card.endpoint, self.return_home)
        self.details = manager
        if card.state or (self.autoscan and card.endpoint.transport == "at"):
            manager.refresh()
        else:
            manager.show_profiles((card.eid, card.profiles))
            manager.status.set("")
        return manager

    def return_home(self):
        self.details = None
        self.root.title("SIM Deck")
        self.home.pack(fill="both", expand=True, padx=25, pady=22)
        if self.autoscan:
            self.refresh()

    def close(self):
        if self.details:
            self.details.close()
        elif self.tray and self.keep_running:
            self.root.withdraw()
        else:
            self.quit()

    def quit(self):
        if self.details and self.details.busy:
            self.root.deiconify()
            self.root.bell()
            return
        self.closed = True
        if self.tray:
            self.tray.close()
        self.root.destroy()


def make_engine():
    state_path = APP_DATA / "profiles.json"
    previous = APP_DATA.parent / "9eSIM Manager" / "profiles.json"
    if not state_path.exists() and previous.is_file():
        APP_DATA.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(previous, state_path)
    return Lpac(BASE / "engine" / "lpac.exe", CardState(state_path))


def main():
    engine = make_engine()
    if len(sys.argv) == 3 and sys.argv[1] == "--probe-file":
        slots = inventory(engine, configured_ports())
        report = {"cards": len(slots), "managed": sum(slot.manageable for slot in slots),
                  "profiles": sum(len(slot.profiles) for slot in slots)}
        Path(sys.argv[2]).write_text(json.dumps(report), encoding="utf-8")
        return
    smoke = "--smoke-ui" in sys.argv
    if not smoke:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p)
        kernel.CreateMutexW.restype = ctypes.c_void_p
        kernel.CreateMutexW(None, False, "Local\\SIMDeckDesktop")
        if ctypes.get_last_error() == 183:
            show_running_window()
            return
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SIMDeck.Desktop")
    enable_dpi_awareness()
    root = tk.Tk()
    if smoke:
        root.attributes("-alpha", 0)
    if "--background" in sys.argv:
        root.withdraw()
    deck = Deck(root, engine, autoscan=not smoke)
    if smoke:
        import cv2
        import numpy as np
        import zxingcpp
        from scanner import esim_codes

        sample = "LPA:1$example.org$TEST-42"
        symbol = zxingcpp.create_barcode(sample, zxingcpp.BarcodeFormat.QRCode)
        matrix = np.asarray(zxingcpp.write_barcode_to_image(symbol, scale=5))
        assert esim_codes(cv2.cvtColor(matrix, cv2.COLOR_GRAY2BGR)) == {sample}
        regular = CardEntry(Endpoint("pcsc", "Test", "Test"), "普通卡", "+1234567890", "89123456789012345678")
        profiles = [
            {"iccid": "89123456789012345679", "profileState": "enabled", "serviceProviderName": "Active"},
            {"iccid": "89123456789012345680", "profileState": "disabled", "serviceProviderName": "Standby"},
        ]
        esim = CardEntry(Endpoint("at", "COM42", "Test Modem"), "eUICC",
                         eid="89000000000000000000000000000000", profiles=profiles)
        deck.render([regular, esim])
        assert len(deck.cards) == 2 and len(deck.tiles) == 1
        for scaling in (96 / 72, 120 / 72, 144 / 72):
            root.tk.call("tk", "scaling", scaling)
            for geometry in ("850x560+240+150", "650x450+80+60"):
                root.geometry(geometry)
                root.update()
                bounds = root.geometry()
                window_id = root.winfo_id()
                assert deck.search_button.winfo_ismapped()
                assert deck.search_button.winfo_width() >= deck.search_button.winfo_reqwidth()
                for button in (deck.restart_button, deck.ports_button, deck.refresh_button, deck.background_check):
                    assert button.winfo_ismapped() and button.winfo_width() >= button.winfo_reqwidth()
                    assert button.winfo_rootx() >= root.winfo_rootx()
                    assert button.winfo_rooty() + button.winfo_height() <= root.winfo_rooty() + root.winfo_height()
                deck.tiles[0].invoke()
                manager = deck.details
                root.update()
                assert root.geometry() == bounds and root.winfo_id() == window_id and root.state() == "normal"
                assert manager.frame.winfo_toplevel() is root
                assert manager.listing.winfo_height() > 55
                for button in (manager.rename_button, manager.switch_button):
                    assert button.winfo_ismapped() and button.winfo_height() > 1
                    assert root.winfo_rootx() <= button.winfo_rootx()
                    assert button.winfo_rootx() + button.winfo_width() <= root.winfo_rootx() + root.winfo_width()
                    assert button.winfo_rooty() >= manager.listing.winfo_rooty() + manager.listing.winfo_height()
                for selection, permit_rename, permit_switch in ((None, False, False), (profiles[0], True, False), (profiles[1], True, True)):
                    if selection:
                        manager.select(selection["iccid"])
                    manager.update_buttons()
                    assert manager.rename_button.instate(["!disabled"]) == permit_rename
                    assert manager.switch_button.instate(["!disabled"]) == permit_switch
                manager.cellular = True
                manager.data_enabled = True
                manager.show_profiles((esim.eid, profiles))
                root.update()
                assert len(manager.sliders) == len(profiles)
                for profile in profiles:
                    widget = manager.sliders[profile["iccid"]]
                    assert widget.winfo_ismapped() and widget.winfo_width() >= 40
                    expected = manager.switch_images[int(profile["profileState"] == "enabled")]
                    assert widget.cget("image") == str(expected)
                clicked = []
                manager.toggle_data = clicked.append
                widget.invoke()
                assert clicked == [profiles[-1]]
                manager.close()
                root.update()
                assert deck.home.winfo_ismapped() and root.geometry() == bounds
        root.state("zoomed")
        root.update()
        bounds = root.geometry()
        deck.tiles[0].invoke()
        root.update()
        assert root.state() == "zoomed" and root.geometry() == bounds
        deck.close()
        root.update()
        assert deck.home.winfo_ismapped() and root.state() == "zoomed" and root.geometry() == bounds
        root.destroy()
        if sys.stdout:
            print("Inventory, QR, eUICC toolbar, and window geometry tests passed")
        return
    root.mainloop()


if __name__ == "__main__":
    main()
