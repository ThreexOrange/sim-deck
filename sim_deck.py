"""SIM Deck desktop entry point and SIM inventory."""

import ctypes
from dataclasses import replace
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

from background import Tray, background_enabled, claim_boot, set_background, show_running_window
from cellular import Choice, Radio, menu_rows, read_radio
from dashboard import Settings, StatusPanel, image_button
from discovery import (CardEntry, Endpoint, RetryNote, card_endpoints, drop_message, inventory, module_drops,
                       module_ports, probe_cellular, restart_module, search_modem)
from esim_backend import CardError, CardState, Lpac
from appearance import BG, FONT, LINE, MUTED, PANEL, TEXT, chip_icon, install_theme, px, switch_image
from manager import APP_DATA, BASE, Manager, name_of, profile_icon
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
    def __init__(self, root, engine, autoscan=True, boot=False):
        self.root, self.engine = root, engine
        self.autoscan, self.boot = autoscan, boot
        self.radio, self.probe = Radio(), None
        self.switching = self.in_settings = self.ending = self.maintaining = False
        self.deferred = None
        self.aliases = {}
        self.generation = 0
        self.next_probe = 0
        self.checked_at = ""
        self.at_lock = threading.Lock()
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
        self.root.geometry(f"{px(root, 644)}x{px(root, 644)}")
        self.root.minsize(px(root, 550), px(root, 488))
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
        self.settings_button = ttk.Button(heading, text="设置", style="Deck.TButton", command=self.show_settings)
        self.settings_button.pack(side="right")
        titles = tk.Frame(heading, bg=BG)
        titles.pack(side="left")
        tk.Label(titles, text="SIM Deck", font=("Segoe UI Variable Display", 25, "bold"), bg=BG, fg=TEXT).pack(anchor="w")
        self.summary = tk.StringVar(value="正在识别 SIM 卡…")
        tk.Label(titles, textvariable=self.summary, font=(FONT, 10), bg=BG, fg=MUTED).pack(anchor="w")
        self.panel = StatusPanel(outer)
        self.switches = [switch_image(root, x) for x in (False, True)]
        self.search_status = tk.StringVar()
        self.drop_warning = False
        self.search_label = tk.Label(outer, textvariable=self.search_status, font=(FONT, 10),
                                     bg=BG, fg=MUTED, justify="left", anchor="w")
        self.section = tk.Label(outer, text="蜂窝数据", font=(FONT, 11, "bold"), bg=BG, fg=TEXT)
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

        self.windows_button = ttk.Button(heading, text="Windows 蜂窝设置", command=self.open_windows)
        self.refresh_button = ttk.Button(heading, text="刷新", command=self.refresh)
        self.refresh_button.pack(side="right", padx=8)
        self.settings = Settings(self)
        self.buttons = (self.refresh_button, *self.settings.buttons)
        if autoscan:
            self.tray = Tray(icon, lambda action: self.events.put(("tray", action)), self.windows_shutdown,
                             True)
            if self.keep_running and not self.boot:
                # Follow the program when a new version is unpacked elsewhere.
                self.save_background(True)
            root.after(80, self.start_up)
            root.after(100, self.poll)
            root.after(8000, self.auto_refresh)

    def show_settings(self):
        if self.details or self.in_settings:
            return
        self.home.pack_forget()
        self.in_settings = True
        self.root.title("SIM Deck · 设置")
        self.settings.page.pack(fill="both", expand=True, padx=25, pady=22)

    def hide_settings(self):
        if self.in_settings:
            self.settings.page.pack_forget()
            self.in_settings = False
            self.root.title("SIM Deck")
            self.home.pack(fill="both", expand=True, padx=25, pady=22)

    def scroll(self, event):
        if self.details is None and not self.in_settings:
            self.canvas.yview_scroll(-int(event.delta / 120), "units")

    def open_windows(self):
        try:
            os.startfile("ms-settings:network-cellular")
        except OSError:
            messagebox.showinfo("Windows 蜂窝网络", "请在 Windows 设置里打开网络和 Internet → 蜂窝网络。", parent=self.root)

    def render(self, cards):
        self.cards = cards
        self.aliases = self.names()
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
        self.publish()

    def render_card(self, card):
        tile = ttk.Frame(self.items, style="Card.TFrame", padding=(18, 16))
        tile.pack(fill="x", padx=(0, 7), pady=(0, 9))
        tile.columnconfigure(1, weight=1)
        logo = profile_icon(next((p for p in card.profiles if p.get("profileState") == "enabled"),
                                 {"serviceProviderName": card.provider or "SIM"}), px(tile, 52))
        self.images.append(logo)
        tk.Label(tile, image=logo, bg=PANEL).grid(row=0, column=0, rowspan=3, padx=(0, 12), sticky="w")
        names = self.names() if card == self.radio.card and self.radio.selectable else {}
        title = card.provider or ("eUICC" if card.manageable else "SIM 卡")
        if names:
            title = names.get(self.radio.active, title).rsplit("  ·  ", 1)[0]
        tk.Label(tile, text=title[:22], font=(FONT, 13, "bold"), bg=PANEL, fg=TEXT).grid(row=0, column=1, sticky="w")
        phone = card.phone or (card.state if card.state.startswith("SIM ") else "号码未提供")
        if names and not card.phone:
            phone = "当前数据套餐" if self.radio.enabled else "当前套餐 · 蜂窝数据已关闭"
        tk.Label(tile, text=phone, font=(FONT, 10), bg=PANEL, fg=MUTED).grid(row=1, column=1, sticky="w")
        if card.manageable:
            suffix = f" · EID 尾号 {card.eid[-6:]}"
            transport = card.endpoint.address if names else TRANSPORT[card.endpoint.transport]
            detail = f"eUICC · {transport}{suffix}"
            if card.state:
                detail += f" · {card.state}"
            tk.Label(tile, text=detail, font=(FONT, 9), bg=PANEL, fg=MUTED).grid(row=2, column=1, sticky="w", pady=(2, 0))
            label = "管理套餐  ›" if not card.state else "读取套餐  ›"
            button = ttk.Button(tile, text=label, style="Deck.TButton", command=lambda: self.open_detail(card))
            button.grid(row=0, column=2, rowspan=3, padx=(9, 0), sticky="e")
            self.tiles.append(button)
            if names:
                for i, (iccid, name) in enumerate(names.items()):
                    tk.Frame(tile, bg=LINE, height=1).grid(row=3+i*2, column=0, columnspan=3,
                                                         sticky="ew", pady=(10, 8))
                    row = tk.Frame(tile, bg=PANEL)
                    row.grid(row=4+i*2, column=0, columnspan=3, sticky="ew")
                    on = self.radio.enabled and self.radio.active == iccid
                    choice = Choice(card.eid, self.radio.active, self.radio.enabled, iccid, not on)
                    toggle = image_button(row, lambda c=choice: self.choose(c), self.switches[int(on)])
                    toggle.pack(side="right", padx=4)
                    profile = card.profiles[i]
                    logo = profile_icon(profile, px(row, 33))
                    self.images.append(logo)
                    tk.Label(row, image=logo, bg=PANEL).pack(side="left", padx=(0, 10))
                    if on:
                        tk.Label(row, text="已开启", bg=PANEL, font=(FONT, 9), fg="#167545").pack(
                            side="right", padx=10)
                    tk.Label(row, text=name, anchor="w", bg=PANEL, font=(FONT, 11), fg=TEXT).pack(
                        side="left", fill="x", expand=True)


    def names(self):
        card = self.radio.card
        if not self.radio.selectable:
            return {}
        result = {}
        for profile in card.profiles:
            key = profile["iccid"]
            alias = self.engine.state.alias(card.eid, key) or name_of(profile)
            alias = " ".join(alias.split())[:24]
            result[key] = f"{alias}  ·  {key.rstrip('Ff')[-4:]}"
        return result

    def publish(self):
        radio, probe = self.radio, self.probe
        latency = "—"
        if self.switching:
            state = "正在设置蜂窝数据…"
        elif self.restarting or self.maintaining:
            state = "正在准备模块…"
        elif not radio.card:
            state = "未检测到可用的蜂窝模块"
        elif radio.enabled is None:
            state = "暂时无法读取蜂窝数据"
        elif not radio.enabled:
            state = "蜂窝数据已关闭"
        elif not radio.connected:
            state = "蜂窝数据已开启，等待拨号"
        elif not probe:
            state = "已拨号，等待延迟检测" if self.probing else "已拨号，未检测外网"
        elif not probe.reached:
            state = f"已拨号 · {probe.detail}，正在复查"
        else:
            state = "蜂窝网络已连接"
            latency = probe.detail.removeprefix("连接耗时 ").replace("毫秒", "ms")
        self.panel.update(radio, state, latency)
        self.settings.telemetry(radio, latency, self.checked_at)
        if self.tray:
            busy = self.switching or self.maintaining or self.restarting or bool(self.details and self.details.busy)
            rows = menu_rows(radio, self.names(), state, latency, busy)
            self.tray.publish(rows, f"SIM Deck · {state}\n{rows[0][0]}")

    def invalidate_probe(self):
        self.generation += 1
        self.next_probe = 0
        self.probe = None
        self.checked_at = ""
        self.recheck = False

    def choose(self, choice):
        if self.switching or self.manual_dialog or self.restarting or self.maintaining or self.ending:
            return
        if self.scanning:
            self.deferred = choice
            return
        if self.details:
            if self.details.busy:
                return
            self.deferred = choice
            self.details.close()
            return
        if not choice.valid(self.radio):
            if self.tray:
                self.tray.notify("套餐或数据状态已变化，请重新选择。")
            return
        names = self.names()
        if choice.enabled and choice.turn_on and choice.active:
            prompt = f"断开「{names[choice.active]}」，切换到「{names[choice.target]}」？"
            self.manual_dialog = True
            try:
                if not messagebox.askyesno("切换蜂窝数据套餐", prompt, default="no", parent=self.root):
                    return
            finally:
                self.manual_dialog = False
        if self.ending or not choice.valid(self.radio) or self.closed:
            return
        self.switching = True
        self.invalidate_probe()
        self.publish()
        card = self.radio.card
        for button in self.buttons:
            button.configure(state="disabled")

        def apply():
            try:
                with self.at_lock, card.endpoint.open() as link:
                    snapshot, on = self.engine.change_cellular(link, choice.eid, choice.target,
                                                               choice.active, choice.enabled)
                    self.engine.state.remember_data(snapshot[0], choice.target, on)
                error = None
            except CardError as exc:
                error = str(exc)
            except Exception:
                error = "无法确认切换结果，请刷新后核对。"
            self.events.put(("changed", error))

        threading.Thread(target=apply, daemon=False).start()

    def auto_refresh(self):
        if not self.manual_dialog and not self.ending:
            if self.details is None:
                self.refresh(quiet=True)
            elif not self.details.busy and not self.scanning:
                self.scanning = True
                def sample():
                    try:
                        with self.at_lock:
                            radio = read_radio(self.cards)
                    except Exception:
                        radio = Radio()
                    self.events.put(("sample", radio))
                threading.Thread(target=sample, daemon=True).start()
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
        self.publish()

    def start_up(self):
        """Module first, mobile data second. Also finishes a shutdown made in this mode."""
        self.boot = self.boot and self.keep_running and claim_boot(APP_DATA)
        if self.boot or self.engine.state.power.get("closed"):
            self.open_module()
        else:
            self.refresh()

    def open_module(self):
        self.scanning = self.maintaining = True
        self.publish()
        for button in self.buttons:
            button.configure(state="disabled")

        def work():
            try:
                with self.at_lock:
                    note = open_module(self.engine, lambda msg: self.events.put(("progress", msg)),
                                       boot=self.boot and self.keep_running)
            except Exception:
                note = "未能完成 5G 模块的开启步骤，请点击“搜索 5G 模块”重试。"
            self.events.put(("opened", note))

        threading.Thread(target=work, daemon=True).start()

    def opened(self, note):
        self.scanning = self.maintaining = False
        for button in self.buttons:
            button.configure(state="normal")
        self.refresh(quiet=bool(note))
        if note:
            self.show_status(f"{time.strftime('%H:%M:%S')}  {note}")
            if self.tray and self.root.state() == "withdrawn":
                self.tray.notify(note)

    def windows_shutdown(self):
        # Runs on the tray thread while Windows waits. Never interrupt an eSIM write.
        if not self.keep_running or self.restarting or (self.details and self.details.busy):
            return
        self.ending = True
        if self.switching or self.maintaining:
            return
        card = next((card for card in self.cards
                     if card.endpoint.transport == "at" and card.endpoint.address in module_ports()), None)
        log(APP_DATA, "Windows 正在关机，先关闭蜂窝数据，再关闭模块。")
        if not self.at_lock.acquire(timeout=3):
            log(APP_DATA, "串口仍忙，跳过关机操作。")
            return
        try:
            done = close_module(self.engine.state, card)
        finally:
            self.at_lock.release()
        log(APP_DATA, "蜂窝数据和模块已关闭。" if done else "未能确认模块已关闭。")

    def tray_action(self, action):
        if isinstance(action, Choice):
            self.choose(action)
            return
        if action == "quit":
            self.quit()
            return
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()
        if action == "settings":
            if self.details and not self.details.busy:
                self.details.close()
            self.show_settings()

    def restart(self):
        if self.scanning or self.restarting or self.details is not None or self.switching or self.ending:
            return
        self.manual_dialog = True
        try:
            if not messagebox.askyesno("重启模块", "让 5G 模块重新启动？\\n蜂窝连接会短暂中断。",
                                       default="no", parent=self.root):
                return
        finally:
            self.manual_dialog = False
        self.hide_settings()
        self.restarting = True
        self.invalidate_probe()
        self.publish()
        for button in self.buttons:
            button.configure(state="disabled")
        self.show_status("正在让模块重新启动…")

        def work():
            try:
                if not restart_module():
                    self.events.put(("restarted", "模块没有响应重启指令，请拔下模块断电后重新插入。"))
                    return
                progress = lambda msg: self.events.put(("progress", msg))
                progress("模块正在重新启动，通常需要 30–60 秒才能联网…")
                time.sleep(8)
                self.events.put(("restarted", open_module(self.engine, progress, restore=False, allow_recovery=False)))
            except Exception:
                self.events.put(("restarted", "模块重启后未能确认状态，请点击刷新。"))

        threading.Thread(target=work, daemon=True).start()

    def restarted(self, note):
        self.restarting = False
        self.opened(note)

    def recheck_site(self):
        """Clear a stale failure message once the site answers. Buttons stay usable."""
        if self.probing or self.scanning or (not self.recheck and not self.radio.connected):
            return
        if not self.recheck and time.monotonic() < self.next_probe:
            return
        self.probing = True
        generation = self.generation

        def probe():
            result = probe_cellular()
            self.events.put(("probe", (generation, result)))

        threading.Thread(target=probe, daemon=True).start()

    def refresh(self, quiet=False, search=False):
        if self.scanning or self.switching or self.restarting or self.details or self.ending or self.manual_dialog:
            return
        self.scanning = True
        self.maintaining = search
        if not quiet:
            self.invalidate_probe()
            self.search_label.pack_forget()
            self.summary.set("正在识别 SIM 卡…")
        if search:
            self.show_status("正在搜索 5G 模块…")
            self.publish()
        for button in self.buttons:
            button.configure(state="disabled")
        ports = self.manual_ports
        shown = self.cards

        def read():
            try:
                note = None
                progress = lambda msg: self.events.put(("progress", msg))
                with self.at_lock:
                    if search:
                        if self.engine.state.power.get("closed"):
                            open_module(self.engine, progress, timeout=20)
                        cards, note = search_modem(self.engine, ports, progress)
                    else:
                        endpoints = card_endpoints(ports)
                        if quiet and self.can_skip(endpoints, shown):
                            self.skipped += 1
                            cards = shown
                        else:
                            self.endpoints, self.skipped = endpoints, 0
                            cards = inventory(self.engine, ports)
                            if not any(c.endpoint.address in module_ports() for c in cards
                                       if c.endpoint.transport == "at"):
                                note = drop_message(module_drops())
                    radio = read_radio(cards)
                self.events.put(("inventory" if quiet else "result", (cards, note, radio)))
            except Exception:
                self.events.put(("result", (None, "无法读取设备，请检查模块连接后刷新。", Radio())))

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

    def update_radio(self, radio):
        old = self.radio
        self.radio = radio
        if (old.card, old.enabled, old.connected) != (radio.card, radio.enabled, radio.connected):
            self.invalidate_probe()
        if radio.connected:
            self.recheck_site()
        self.publish()
        return old.enabled != radio.enabled or old.card != radio.card

    def poll(self):
        try:
            kind, payload = self.events.get_nowait()
        except queue.Empty:
            pass
        else:
            if kind not in ("inventory", "result"):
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
                elif kind == "changed":
                    self.switching = False
                    self.radio = Radio()
                    self.refresh()
                    if payload:
                        self.show_status(payload)
                        if self.tray and self.root.state() == "withdrawn":
                            self.tray.notify(payload)
                elif kind == "sample":
                    self.scanning = False
                    if not self.details:
                        self.refresh()
                    elif not self.details.busy:
                        self.update_radio(payload)
                elif kind == "probe":
                    self.probing = False
                    generation, result = payload
                    if generation == self.generation:
                        self.probe = result
                        self.checked_at = time.strftime("%H:%M:%S") if result else ""
                        self.next_probe = time.monotonic() + 30
                        if self.recheck and result and result.reached:
                            log(APP_DATA, f"蜂窝网络已恢复，可达检测站点（{result.detail}）。")
                            self.search_label.pack_forget()
                        elif not self.recheck and result and not result.reached:
                            log(APP_DATA, f"检测站点暂时不可达（{result.detail}），正在自动复查。")
                        self.recheck = bool(result and not result.reached)
                        self.publish()
                    elif self.radio.connected and not self.switching and not self.maintaining and not self.restarting:
                        self.recheck_site()
                self.root.after(40, self.poll)
                return
            cards, note, radio = payload
            self.scanning = self.maintaining = False
            redraw = self.update_radio(radio)
            if kind == "result" and isinstance(note, RetryNote):
                self.recheck = True
            for button in self.buttons:
                button.configure(state="normal")
            if note:
                self.drop_warning = kind == "inventory"
                self.show_status(f"{time.strftime('%H:%M:%S')}  {note}")
            elif self.drop_warning or kind == "result" or cards != self.cards:
                self.drop_warning = False
                self.search_label.pack_forget()
            if cards is None:
                self.render([])
                self.summary.set("扫描失败，请检查设备后刷新。")
            elif redraw or cards != self.cards or not self.items.winfo_children():
                self.render(cards)
            else:
                self.summary.set(f"已识别 {len(cards)} 张卡" if cards else "暂未识别到 SIM 卡")
        if self.deferred and not self.scanning:
            choice, self.deferred = self.deferred, None
            self.choose(choice)
        self.root.after(40, self.poll)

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
        self.settings.ports.configure(text=self.settings.port_text())
        self.refresh()

    def open_detail(self, card):
        if self.switching or self.manual_dialog or self.in_settings or self.ending:
            return
        if self.scanning or self.restarting:
            self.root.after(50, lambda: self.open_detail(card) if card in self.cards else None)
            return
        if self.details or not card.manageable:
            return
        self.home.pack_forget()
        self.root.title("SIM Deck · eSIM 套餐")
        manager = Manager(self.root, self.engine, card.endpoint, self.return_home)
        self.details = manager
        manager.at_lock = self.at_lock
        manager.on_update = self.detail_update
        if self.autoscan and self.radio.selectable and card == self.radio.card:
            # Already read by the home page. Mutations still verify live EID, ICCID and data mode.
            manager.cellular = True
            manager.data_enabled = self.radio.enabled
            manager.show_profiles((card.eid, card.profiles))
            manager.status.set("")
        elif card.state or (self.autoscan and card.endpoint.transport == "at"):
            manager.refresh()
        else:
            manager.show_profiles((card.eid, card.profiles))
            manager.status.set("")
        return manager

    def detail_update(self):
        manager = self.details
        radio = self.radio
        if (manager and not manager.busy and radio.card and radio.card.endpoint == manager.endpoint
                and manager.eid == radio.card.eid):
            profile = next((p for p in manager.profiles if p.get("profileState") == "enabled"), {})
            card = replace(radio.card, profiles=manager.profiles, iccid=profile.get("iccid", ""))
            self.cards = [card if c == radio.card else c for c in self.cards]
            changed = radio.active != card.iccid or manager.data_enabled != radio.enabled
            self.radio = replace(radio, card=card, enabled=manager.data_enabled,
                                 connected=radio.connected and not changed)
            if changed:
                self.invalidate_probe()
            if changed or card != radio.card or self.aliases != self.names():
                self.render(self.cards)
                return
        self.publish()

    def return_home(self):
        self.details = None
        self.root.title("SIM Deck")
        self.home.pack(fill="both", expand=True, padx=25, pady=22)
        if self.autoscan:
            self.refresh(quiet=True)

    def close(self):
        self.hide_settings()
        if self.details:
            self.details.close()
            if self.autoscan and self.keep_running and not self.details:
                self.root.withdraw()
        elif self.tray and self.keep_running:
            self.root.withdraw()
        else:
            self.quit()

    def quit(self):
        if self.manual_dialog or self.switching or self.maintaining or self.restarting or (self.details and self.details.busy):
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
            if "--background" not in sys.argv and "--tray" not in sys.argv:
                show_running_window()
            return
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SIMDeck.Desktop")
    enable_dpi_awareness()
    root = tk.Tk()
    if smoke:
        root.attributes("-alpha", 0)
    if "--background" in sys.argv or "--tray" in sys.argv:
        root.withdraw()
    deck = Deck(root, engine, autoscan=not smoke, boot="--background" in sys.argv)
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
        deck.radio = Radio(esim, True, True, (("4G", -92), ("5G", -106)))
        deck.render([regular, esim])
        assert len(deck.cards) == 2 and len(deck.tiles) == 1
        for scaling in (96 / 72, 120 / 72, 144 / 72):
            root.tk.call("tk", "scaling", scaling)
            for geometry in ("850x560+240+150", "650x450+80+60"):
                root.geometry(geometry)
                root.update()
                bounds = root.geometry()
                window_id = root.winfo_id()
                assert deck.settings_button.winfo_ismapped()
                assert deck.panel.bars.winfo_ismapped()
                deck.settings_button.invoke()
                root.update()
                assert deck.settings.page.winfo_ismapped() and not deck.home.winfo_ismapped()
                for button in (*deck.settings.buttons, deck.settings.toggle):
                    assert button.winfo_ismapped() and button.winfo_width() >= button.winfo_reqwidth()
                    assert button.winfo_rootx() >= root.winfo_rootx()
                    assert button.winfo_rooty() + button.winfo_height() <= root.winfo_rooty() + root.winfo_height()
                deck.hide_settings()
                root.update()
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
