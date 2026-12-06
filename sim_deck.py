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
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from discovery import CardEntry, Endpoint, inventory
from esim_backend import CardState, Lpac
from manager import APP_DATA, BASE, BG, FONT, MUTED, PANEL, TEAL, TEXT, Manager, profile_icon
from scanner import enable_dpi_awareness


PORT_SETTINGS = APP_DATA / "ports.json"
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
        self.details = None
        self.manual_dialog = False
        self.root.title("SIM Deck")
        self.root.configure(bg=BG)
        self.root.geometry("760x535")
        self.root.minsize(580, 370)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        icon = BASE / "icons" / "manager.ico"
        if icon.exists():
            self.root.iconbitmap(default=str(icon))
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("Deck.TButton", font=(FONT, 10), foreground=TEXT, background=PANEL, padding=(13, 7))
        style.map("Deck.TButton", background=[("active", "#deeeeb")])
        outer = tk.Frame(root, bg=BG)
        self.home = outer
        outer.pack(fill="both", expand=True, padx=25, pady=22)
        heading = tk.Frame(outer, bg=BG)
        heading.pack(fill="x", pady=(0, 17))
        tk.Label(heading, text="SIM Deck", font=("Segoe UI", 26, "bold"), bg=BG, fg=TEXT).pack(anchor="w")
        self.summary = tk.StringVar(value="正在识别 SIM 卡…")
        tk.Label(heading, textvariable=self.summary, font=(FONT, 10), bg=BG, fg=MUTED).pack(anchor="w", pady=(5, 0))

        frame = tk.Frame(outer, bg=BG)
        frame.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(frame, bg=BG, highlightthickness=0)
        self.canvas.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.canvas.yview)
        scroll.pack(side="right", fill="y")
        self.canvas.configure(yscrollcommand=scroll.set)
        self.items = tk.Frame(self.canvas, bg=BG)
        self.items_id = self.canvas.create_window((0, 0), window=self.items, anchor="nw")
        self.items.bind("<Configure>", lambda _: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self.items_id, width=e.width))
        self.root.bind("<MouseWheel>", self.scroll)

        footer = tk.Frame(outer, bg=BG)
        footer.pack(fill="x", pady=(13, 0))
        self.windows_button = ttk.Button(footer, text="Windows 蜂窝网络设置", style="Deck.TButton", command=self.open_windows)
        self.refresh_button = ttk.Button(footer, text="刷新", style="Deck.TButton", command=self.refresh)
        self.refresh_button.pack(side="right")
        ttk.Button(footer, text="串口设置", style="Deck.TButton", command=self.configure_ports).pack(side="right", padx=8)
        if autoscan:
            root.after(80, self.refresh)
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
        tile = tk.Frame(self.items, bg=PANEL, highlightthickness=1, highlightbackground="#d9e6e7", padx=16, pady=12)
        tile.pack(fill="x", padx=(0, 7), pady=(0, 9))
        tile.columnconfigure(1, weight=1)
        logo = profile_icon(next((p for p in card.profiles if p.get("profileState") == "enabled"),
                                 {"serviceProviderName": card.provider or "SIM"}), 43)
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
            self.refresh(quiet=True)
        self.root.after(8000, self.auto_refresh)

    def refresh(self, quiet=False):
        if self.scanning or self.details is not None:
            return
        self.scanning = True
        if not quiet:
            self.summary.set("正在识别 SIM 卡…")
        self.refresh_button.state(["disabled"])
        ports = self.manual_ports

        def read():
            try:
                self.events.put((inventory(self.engine, ports), None))
            except Exception as error:
                self.events.put((None, error))

        threading.Thread(target=read, daemon=True).start()

    def poll(self):
        try:
            cards, error = self.events.get_nowait()
        except queue.Empty:
            pass
        else:
            self.scanning = False
            self.refresh_button.state(["!disabled"])
            if error:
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
        if self.scanning:
            self.root.after(200, lambda: self.open_detail(card) if card in self.cards else None)
            return
        if self.details or not card.manageable:
            return
        self.home.pack_forget()
        self.root.title("SIM Deck · eSIM 套餐")
        manager = Manager(self.root, self.engine, card.endpoint, self.return_home)
        self.details = manager
        if card.state:
            manager.refresh()
        else:
            manager.show_profiles((card.eid, card.profiles))
            manager.status.set("请选择套餐或添加新的 eSIM。")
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
        else:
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
            return
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SIMDeck.Desktop")
    enable_dpi_awareness()
    root = tk.Tk()
    if smoke:
        root.attributes("-alpha", 0)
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
        for scaling in (96 / 72, 144 / 72):
            root.tk.call("tk", "scaling", scaling)
            for geometry in ("850x560+240+150", "650x450+80+60"):
                root.geometry(geometry)
                root.update()
                bounds = root.geometry()
                window_id = root.winfo_id()
                deck.tiles[0].invoke()
                manager = deck.details
                root.update()
                assert root.geometry() == bounds and root.winfo_id() == window_id and root.state() == "normal"
                assert manager.frame.winfo_toplevel() is root
                assert manager.table.winfo_height() > 75
                for button in (manager.rename_button, manager.switch_button):
                    assert button.winfo_ismapped() and button.winfo_height() > 1
                    assert root.winfo_rootx() <= button.winfo_rootx()
                    assert button.winfo_rootx() + button.winfo_width() <= root.winfo_rootx() + root.winfo_width()
                    assert button.winfo_rooty() + button.winfo_height() <= manager.table.winfo_rooty()
                for selection, permit_rename, permit_switch in ((None, False, False), (profiles[0], True, False), (profiles[1], True, True)):
                    if selection:
                        manager.table.selection_set(selection["iccid"])
                    manager.update_buttons()
                    assert manager.rename_button.instate(["!disabled"]) == permit_rename
                    assert manager.switch_button.instate(["!disabled"]) == permit_switch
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
