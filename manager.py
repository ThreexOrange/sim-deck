"""Desktop entry point for managing the eUICC in the Quectel modem."""

import base64
import io
import os
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk
import unicodedata

from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageTk

from appearance import BG, BLUE, FONT, LINE, MUTED, PANEL, TEXT, chip_icon, px, switch_image
from esim_backend import Activation, Cancelled, CardError, Duplicate, cellular_enabled, supports_cellular_switch
from scanner import CameraSelection, ScreenSelection


BASE = Path(__file__).resolve().parent
APP_DATA = Path(os.environ["LOCALAPPDATA"]) / "SIM Deck"
KNOWN_LOGOS = {"redteago", "ubigi", "roamless", "gigsky"}


def trimmed(value):
    return value.strip() if isinstance(value, str) else ""


def name_of(profile):
    return (trimmed(profile.get("profileNickname")) or trimmed(profile.get("serviceProviderName"))
            or trimmed(profile.get("profileName")) or "eSIM 套餐")


def profile_icon(profile, size):
    def rounded_logo(image):
        tile = ImageOps.contain(image.convert("RGBA"), (size, size), Image.Resampling.LANCZOS)
        square = Image.new("RGBA", (size, size), "white")
        square.alpha_composite(tile, ((size-tile.width)//2, (size-tile.height)//2))
        mask = Image.new("L", (size*4, size*4))
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, size*4-1, size*4-1), radius=size, fill=255)
        square.putalpha(mask.resize((size, size), Image.Resampling.LANCZOS))
        return ImageTk.PhotoImage(square)

    encoded = profile.get("icon")
    if isinstance(encoded, str) and 0 < len(encoded) < 350_000:
        try:
            with Image.open(io.BytesIO(base64.b64decode(encoded, validate=True))) as asset:
                if asset.width <= 1024 and asset.height <= 1024 and asset.format in ("PNG", "JPEG"):
                    return rounded_logo(asset)
        except (OSError, ValueError, Image.DecompressionBombError):
            pass
    text = trimmed(profile.get("serviceProviderName")) or name_of(profile)
    brand = text.casefold()
    if brand in KNOWN_LOGOS:
        try:
            with Image.open(APP_DATA / "carrier-icons" / f"{brand}.png") as logo:
                return rounded_logo(logo)
        except OSError:
            pass
    initials = "".join(word[0] for word in text.split()[:2]) if " " in text else text[:2]
    target = size
    size *= 4
    tile = Image.new("RGBA", (size, size))
    draw = ImageDraw.Draw(tile)
    draw.rounded_rectangle((0, 0, size - 1, size - 1), radius=size // 4, fill="#e7edff")
    try:
        font = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", max(9, size // 3))
    except OSError:
        font = ImageFont.load_default()
    draw.text((size / 2, size / 2), initials.upper(), anchor="mm", font=font, fill="#345ba7")
    return ImageTk.PhotoImage(tile.resize((target, target), Image.Resampling.LANCZOS))


def clean_name(value):
    value = value.strip()
    if len(value) > 70 or any(unicodedata.category(char) == "Cc" for char in value):
        raise CardError("显示名称最多 70 个字符，且不能包含换行。")
    return value


class Manager:
    def __init__(self, root, backend, endpoint, on_close):
        self.root, self.backend = root, backend
        self.endpoint, self.on_close = endpoint, on_close
        self.events = queue.Queue()
        self.at_lock = threading.Lock()
        self.on_update = lambda: None
        self.eid = None
        self.profiles = []
        self.images = []
        self.busy = False
        self.reading = False
        self.cellular = False
        self.data_enabled = None
        self.sliders = {}
        self.device_text = tk.StringVar(value="正在读取实体卡…")
        self.status = tk.StringVar(value="正在读取卡片…")
        self.frame = ttk.Frame(root, padding=(25, 24, 25, 18))
        self.selected_id = None
        self.rows = {}
        self.switch_images = [switch_image(root, False), switch_image(root, True)]
        self.layout()
        self.frame.pack(fill="both", expand=True)
        self.poll_job = self.frame.after(50, self.poll)

    def layout(self):
        frame = self.frame
        heading = ttk.Frame(frame)
        heading.pack(fill="x")
        self.header_icon = chip_icon(self.root, 46)
        ttk.Label(heading, image=self.header_icon).pack(side="left", padx=(0, 12))
        titles = ttk.Frame(heading)
        titles.pack(side="left", fill="x", expand=True)
        ttk.Label(titles, text="eSIM 套餐", font=(FONT, 20, "bold")).pack(anchor="w")
        ttk.Label(titles, textvariable=self.device_text, style="Muted.TLabel", font=(FONT, 9)).pack(anchor="w")
        ttk.Button(heading, text="‹  卡片列表", command=self.close).pack(side="right")
        actions = ttk.Frame(frame)
        actions.pack(fill="x", pady=(16, 12))
        self.scan_button = ttk.Button(actions, text="扫码添加", style="Accent.TButton", command=self.scan_menu)
        self.scan_button.pack(side="left")
        self.manual_button = ttk.Button(actions, text="手动输入", command=self.manual)
        self.manual_button.pack(side="left", padx=8)
        self.refresh_button = ttk.Button(actions, text="刷新", command=self.refresh)
        self.refresh_button.pack(side="right")
        self.menu = tk.Menu(frame, tearoff=False, font=(FONT, 10))
        self.menu.add_command(label="摄像头扫码", command=lambda: self.scan(CameraSelection))
        self.menu.add_command(label="屏幕框选二维码", command=lambda: self.scan(ScreenSelection))

        footer = ttk.Frame(frame)
        footer.pack(side="bottom", fill="x", pady=(10, 0))
        self.status_label = ttk.Label(footer, textvariable=self.status, style="Muted.TLabel", font=(FONT, 9))
        self.status_label.pack(side="left", fill="x", expand=True)
        footer.bind("<Configure>", lambda e: self.status_label.configure(wraplength=max(180, e.width-200)))
        self.switch_button = ttk.Button(footer, text="设为当前使用", command=self.switch)
        self.switch_button.pack(side="right")
        self.rename_button = ttk.Button(footer, text="修改名称", command=self.rename)
        self.rename_button.pack(side="right", padx=(0, 8))

        card = ttk.Frame(frame, style="Card.TFrame", padding=(12, 8))
        card.pack(fill="both", expand=True)
        header = tk.Frame(card, bg=PANEL)
        header.pack(fill="x", padx=8, pady=(1, 6))
        tk.Label(header, text="我的套餐", bg=PANEL, fg=MUTED, font=(FONT, 9)).pack(side="left")
        self.state_heading = tk.Label(header, text="状态", bg=PANEL, fg=MUTED, font=(FONT, 9))
        self.state_heading.pack(side="right")
        area = tk.Frame(card, bg=PANEL)
        area.pack(fill="both", expand=True)
        self.listing = tk.Canvas(area, bg=PANEL, borderwidth=0, highlightthickness=0)
        self.listing.pack(side="left", fill="both", expand=True)
        scrollbar = ttk.Scrollbar(area, command=self.listing.yview)
        def scroll(first, last):
            scrollbar.set(first, last)
            if float(last)-float(first) < .999:
                scrollbar.pack(side="right", fill="y")
            else:
                scrollbar.pack_forget()
        self.listing.configure(yscrollcommand=scroll)
        self.items = tk.Frame(self.listing, bg=PANEL)
        window = self.listing.create_window((0, 0), window=self.items, anchor="nw")
        self.items.bind("<Configure>", lambda _: self.listing.configure(scrollregion=self.listing.bbox("all")))
        self.listing.bind("<Configure>", lambda e: self.listing.itemconfigure(window, width=e.width))
        self.listing.bind("<MouseWheel>", self.scroll)
        self.update_buttons()

    def scroll(self, event):
        self.listing.yview_scroll(-int(event.delta/120), "units")
        return "break"

    def clear_rows(self):
        for child in self.items.winfo_children():
            child.destroy()
        self.rows.clear()
        self.sliders.clear()
        self.images.clear()
        self.selected_id = None

    def select(self, iccid):
        if iccid == self.selected_id:
            return
        old, self.selected_id = self.selected_id, iccid
        for key in (old, iccid):
            if key in self.rows:
                row = self.rows[key]
                color = "#edf3ff" if key == iccid else PANEL
                for widget in (row, *row.winfo_children()):
                    widget.configure(bg=color)
        self.update_buttons()

    def selected(self):
        return next((p for p in self.profiles if p["iccid"] == self.selected_id), None)

    def update_buttons(self):
        profile = self.selected()
        for slider in self.sliders.values():
            slider.configure(state="disabled" if self.busy else "normal")
        self.refresh_button.state(["disabled" if self.busy else "!disabled"])
        for button in (self.manual_button, self.scan_button):
            button.state(["!disabled" if self.eid and not self.busy else "disabled"])
        self.rename_button.state(["!disabled" if profile and not self.busy else "disabled"])
        can_switch = not self.busy and profile and (self.data_enabled is not None if self.cellular
                                                   else profile.get("profileState") == "disabled")
        if self.cellular:
            on = profile and profile.get("profileState") == "enabled" and self.data_enabled
            self.switch_button.configure(text="关闭蜂窝数据" if on else "开启蜂窝数据")
        else:
            self.switch_button.configure(text="设为当前使用")
        self.switch_button.state(["!disabled" if can_switch else "disabled"])
        if self.cellular:
            self.switch_button.pack_forget()
        elif not self.switch_button.winfo_manager():
            self.switch_button.pack(side="right")

    def display_name(self, profile):
        return self.backend.state.alias(self.eid, profile["iccid"]) or name_of(profile)

    def show_profiles(self, snapshot, selection=None):
        self.eid, self.profiles = snapshot
        self.clear_rows()
        self.state_heading.configure(text="蜂窝数据" if self.cellular else "状态")
        ordered = sorted(self.profiles, key=lambda item: item.get("profileState") != "enabled")
        for index, profile in enumerate(ordered):
            self.add_profile_row(profile, index)
        if not ordered:
            tk.Label(self.items, text="暂无套餐", bg=PANEL, fg=MUTED, pady=20).pack()
        if selection in self.rows:
            self.select(selection)
            self.items.update_idletasks()
            row = self.rows[selection]
            if row.winfo_y() < self.listing.canvasy(0) or row.winfo_y()+row.winfo_height() > self.listing.canvasy(self.listing.winfo_height()):
                self.listing.yview_moveto(row.winfo_y()/max(1,self.items.winfo_height()))
        self.device_text.set(f"{self.endpoint.address if self.endpoint.transport == 'at' else self.endpoint.label}  ·  EID 尾号 {self.eid[-6:]}  ·  {len(ordered)} 个套餐")
        self.update_buttons()

    def add_profile_row(self, profile, index):
        iccid = profile["iccid"]
        enabled = profile.get("profileState") == "enabled"
        if index:
            tk.Frame(self.items, bg=LINE, height=1).pack(fill="x", padx=9)
        row = tk.Frame(self.items, bg=PANEL, padx=8, pady=6, takefocus=True,
                       highlightthickness=1, highlightbackground=PANEL, highlightcolor=BLUE)
        row.pack(fill="x")
        row.columnconfigure(1, weight=1)
        self.rows[iccid] = row
        logo = profile_icon(profile, px(row, 36))
        self.images.append(logo)
        tk.Label(row, image=logo, bg=PANEL).grid(row=0, column=0, rowspan=2, padx=(0,12))
        title = self.display_name(profile)
        tk.Label(row, text=title, anchor="w", bg=PANEL, fg=TEXT, font=(FONT, 11, "bold")).grid(row=0, column=1, sticky="ew")
        provider = trimmed(profile.get("serviceProviderName"))
        detail = (provider + "  ·  " if provider and provider != title else "") + "ICCID 尾号 " + iccid[-6:]
        if self.cellular and enabled:
            detail += "  ·  当前套餐"
        tk.Label(row, text=detail, anchor="w", bg=PANEL, fg=MUTED, font=(FONT, 9)).grid(row=1, column=1, sticky="ew")
        for widget in (row, *row.winfo_children()):
            widget.bind("<Button-1>", lambda _, key=iccid: self.select(key))
            widget.bind("<MouseWheel>", self.scroll)
        row.bind("<FocusIn>", lambda _, key=iccid: self.select(key))
        row.bind("<Return>", lambda _: self.switch())

        def move_focus(step):
            ordered = list(self.rows.values())
            target = ordered[max(0, min(index + step, len(ordered) - 1))]
            target.focus_set()
            if target.winfo_y() < self.listing.canvasy(0) or target.winfo_y() + target.winfo_height() > self.listing.canvasy(self.listing.winfo_height()):
                self.listing.yview_moveto(target.winfo_y() / max(1, self.items.winfo_height()))
            return "break"

        row.bind("<Up>", lambda _: move_focus(-1))
        row.bind("<Down>", lambda _: move_focus(1))
        if self.cellular and self.data_enabled is not None:
            slider = tk.Button(row, image=self.switch_images[int(bool(self.data_enabled and enabled))],
                               command=lambda: self.toggle_data(profile), relief="flat", borderwidth=0,
                               highlightthickness=1, highlightbackground=PANEL, highlightcolor=BLUE,
                               bg=PANEL, activebackground="#edf3ff", cursor="hand2", takefocus=True)
            slider.grid(row=0, column=2, rowspan=2, padx=(8, 0))
            slider.bind("<MouseWheel>", self.scroll)
            self.sliders[iccid] = slider
        else:
            label = "待确认" if self.cellular else {"enabled":"当前使用", "disabled":"未启用"}.get(profile.get("profileState"), "待确认")
            tk.Label(row, text=label, bg=PANEL, fg=BLUE if enabled else MUTED).grid(row=0, column=2, rowspan=2)

    def scan_menu(self):
        self.menu.tk_popup(self.scan_button.winfo_rootx(), self.scan_button.winfo_rooty() + self.scan_button.winfo_height())

    def scan(self, scanner):
        scanner(self.root, self.scan_finished)

    def scan_finished(self, code, error):
        if error:
            messagebox.showwarning("扫码", error, parent=self.root)
        if code:
            self.manual(code)

    def manual(self, scanned=None):
        dialog = tk.Toplevel(self.root)
        dialog.title("添加 eSIM")
        dialog.transient(self.root)
        dialog.grab_set()
        box = ttk.Frame(dialog, padding=22)
        box.pack(fill="both", expand=True)
        ttk.Label(box, text="添加到实体卡", font=(FONT, 17, "bold")).pack(anchor="w")
        ttk.Label(box, text="预览套餐并查重后确认写入。新套餐写入后默认未启用。",
                  style="Muted.TLabel").pack(anchor="w", pady=(4, 14))
        code = tk.StringVar(value=scanned or "")
        switch_tabs = ttk.Notebook(box)
        switch_tabs.pack(fill="x")
        full = ttk.Frame(switch_tabs, padding=13)
        split = ttk.Frame(switch_tabs, padding=13)
        switch_tabs.add(full, text="完整激活码")
        switch_tabs.add(split, text="分开填写")
        full_entry = ttk.Entry(full, textvariable=code, width=58, show="●")
        ttk.Label(full, text="激活码（LPA:1$服务器$匹配码）").pack(anchor="w")
        full_entry.pack(fill="x", pady=(4, 4))
        if scanned:
            ttk.Label(full, text="已从二维码读取。", style="Muted.TLabel").pack(anchor="w")
        ttk.Label(split, text="SM-DP+ 服务器地址").pack(anchor="w")
        host_entry = ttk.Entry(split)
        host_entry.pack(fill="x", pady=(3, 9))
        ttk.Label(split, text="匹配码").pack(anchor="w")
        token_entry = ttk.Entry(split, show="●")
        token_entry.pack(fill="x", pady=(3, 0))
        ttk.Label(box, text="确认码（运营商提供时填写）").pack(anchor="w", pady=(13, 4))
        confirmation = ttk.Entry(box, show="●")
        confirmation.pack(fill="x")
        bar = ttk.Frame(box)
        bar.pack(fill="x", pady=(15, 0))

        def submit():
            try:
                raw = code.get() if switch_tabs.index(switch_tabs.select()) == 0 else f"LPA:1${host_entry.get().strip()}${token_entry.get().strip()}"
                activation = Activation.parse(raw)
                secret = confirmation.get().strip()
                if len(secret) > 128 or any(not (32 <= ord(c) < 127) for c in secret):
                    raise CardError("确认码应为运营商提供的可打印字符。")
            except CardError as exc:
                messagebox.showwarning("请检查输入", str(exc), parent=dialog)
                return
            dialog.destroy()
            self.add(activation, secret)

        ttk.Button(bar, text="取消", command=dialog.destroy).pack(side="right")
        ttk.Button(bar, text="识别套餐", style="Accent.TButton", command=submit).pack(side="right", padx=8)
        dialog.bind("<Escape>", lambda _: dialog.destroy())
        dialog.bind("<Return>", lambda _: submit())
        full_entry.focus_set()

    def progress(self, text):
        self.events.put((self.status.set, (text,)))

    def start(self, text, task, complete):
        self.busy = True
        self.status.set(text)
        self.update_buttons()

        def work():
            try:
                with self.at_lock:
                    result = task()
                self.events.put((self.finished, (complete, result, None)))
            except Exception as exc:
                self.events.put((self.finished, (None, None, exc)))

        self.on_update()
        threading.Thread(target=work, daemon=True).start()

    def poll(self):
        try:
            while True:
                callback, arguments = self.events.get_nowait()
                callback(*arguments)
        except queue.Empty:
            self.poll_job = self.frame.after(55, self.poll)

    def finished(self, complete, result, error):
        self.busy = False
        reading, self.reading = self.reading, False
        if error:
            if reading:
                self.eid, self.profiles, self.data_enabled = None, [], None
                self.clear_rows()
            if not self.eid:
                self.device_text.set("等待重新读取 eUICC")
            if isinstance(error, Cancelled):
                self.status.set("已取消写入。")
            elif isinstance(error, Duplicate):
                self.status.set("重复套餐，写入已取消。")
                messagebox.showinfo("重复套餐", str(error), parent=self.root)
            else:
                self.status.set("操作未确认，请刷新卡片核对。")
                detail = str(error) if isinstance(error, CardError) else "设备或本地程序出现错误。请刷新后重试。"
                messagebox.showwarning("SIM Deck", detail, parent=self.root)
                if self.cellular and self.eid and self.data_enabled is None:
                    self.refresh()
        else:
            complete(result)
        self.update_buttons()
        self.on_update()

    def refresh(self):
        if self.busy:
            return
        # Keep the previous rows visible but disabled until the read completes.
        self.reading = True
        previous = (self.eid, self.profiles, self.cellular, self.data_enabled)
        if not self.eid:
            self.device_text.set("正在读取 eUICC…")

        def read():
            with self.endpoint.open() as card:
                snapshot = self.backend.snapshot(card)
                capable = self.endpoint.transport == "at" and supports_cellular_switch(card)
                return snapshot, capable, cellular_enabled(card) if capable else None

        def show(result):
            snapshot, self.cellular, self.data_enabled = result
            if previous != (*snapshot, self.cellular, self.data_enabled):
                self.show_profiles(snapshot, self.selected_id)
            self.status.set("")

        self.start("正在读取实体卡…", read, show)

    def provider_preview(self, metadata, decision):
        dialog = tk.Toplevel(self.root)
        dialog.title("确认写入 eSIM")
        dialog.transient(self.root)
        dialog.grab_set()
        frame = ttk.Frame(dialog, padding=22)
        frame.pack(fill="both", expand=True)
        logo = profile_icon(metadata, 48)
        label = ttk.Label(frame, image=logo, text=f"  {name_of(metadata)}", compound="left", font=(FONT, 17, "bold"))
        label.image = logo
        label.pack(anchor="w")
        provider = trimmed(metadata.get("serviceProviderName")) or "供应商未填写名称"
        ttk.Label(frame, text=f"{provider}   /   ICCID 尾号 {metadata['iccid'][-6:]}").pack(anchor="w", pady=(9, 4))
        ttk.Label(frame, text="已核对卡内 ICCID。写入后的套餐为未启用状态。", style="Muted.TLabel").pack(anchor="w")
        ttk.Label(frame, text="显示名称").pack(anchor="w", pady=(14, 4))
        alias = ttk.Entry(frame, width=44)
        alias.insert(0, name_of(metadata))
        alias.pack(fill="x")

        def finish(yes):
            try:
                value = clean_name(alias.get()) if yes else ""
            except CardError as exc:
                messagebox.showwarning("显示名称", str(exc), parent=dialog)
                return
            dialog.destroy()
            decision.put((yes, value))

        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(17, 0))
        ttk.Button(buttons, text="取消", command=lambda: finish(False)).pack(side="right")
        ttk.Button(buttons, text="写入实体卡", style="Accent.TButton", command=lambda: finish(True)).pack(side="right", padx=8)
        dialog.protocol("WM_DELETE_WINDOW", lambda: finish(False))
        dialog.bind("<Escape>", lambda _: finish(False))

    def add(self, activation, confirmation):
        eid = self.eid
        alias = ""

        def confirm(metadata):
            nonlocal alias
            decision = queue.Queue(maxsize=1)
            self.events.put((self.provider_preview, (metadata, decision)))
            approved, value = decision.get()
            alias = value if value != name_of(metadata) else ""
            return approved

        def write():
            with self.endpoint.open() as card:
                new_eid, profiles, added, receipt = self.backend.add(card, eid, activation, confirmation, confirm, self.progress)
            if alias:
                self.backend.state.rename(new_eid, added["iccid"], alias)
            return new_eid, profiles, added["iccid"], receipt

        def done(result):
            new_eid, profiles, iccid, receipt = result
            self.show_profiles((new_eid, profiles), iccid)
            self.status.set("已写入实体卡，套餐未启用。" if receipt else "已写入，套餐未启用。运营商安装回执待确认。")

        self.start("正在向运营商识别套餐…", write, done)

    def rename(self):
        profile = self.selected()
        if not profile:
            return
        value = simpledialog.askstring("修改显示名称", "输入新名称。留空恢复套餐原名。",
                                       initialvalue=self.display_name(profile), parent=self.root)
        if value is None:
            return
        try:
            self.backend.state.rename(self.eid, profile["iccid"], clean_name(value))
        except (CardError, OSError) as exc:
            messagebox.showwarning("修改名称", str(exc), parent=self.root)
            return
        self.show_profiles((self.eid, self.profiles), profile["iccid"])
        self.on_update()
        self.status.set("显示名称已保存。")

    def switch(self):
        profile = self.selected()
        if self.cellular and profile:
            return self.toggle_data(profile)
        if not profile or profile.get("profileState") != "disabled":
            return
        if not messagebox.askyesno("切换当前套餐", f"启用「{self.display_name(profile)}」？\n模块会重新注册，5G 可能短暂断线。", parent=self.root):
            return
        eid, iccid = self.eid, profile["iccid"]

        def change():
            with self.endpoint.open() as card:
                return self.backend.switch(card, eid, iccid)

        def done(result):
            self.show_profiles(result, iccid)
            self.status.set("卡片已确认新套餐启用。")

        self.start("正在切换并核对卡片状态…", change, done)

    def toggle_data(self, profile):
        if self.busy or self.data_enabled is None:
            return
        target = profile["iccid"]
        self.select(target)
        current = next((p for p in self.profiles if p.get("profileState") == "enabled"), None)
        active = current["iccid"] if current else None
        if self.data_enabled and current and active != target:
            prompt = f"关闭「{self.display_name(current)}」的蜂窝数据，切换到「{self.display_name(profile)}」？"
            if not messagebox.askyesno("切换蜂窝数据套餐", prompt, default="no", parent=self.root):
                return
        eid, expected = self.eid, self.data_enabled

        def change():
            try:
                with self.endpoint.open() as card:
                    return self.backend.change_cellular(card, eid, target, active, expected)
            except Exception:
                # A disconnect or profile switch may already have completed.
                self.events.put((self.invalidate_data, ()))
                raise

        def done(result):
            snapshot, self.data_enabled = result
            active = next((p["iccid"] for p in snapshot[1] if p.get("profileState") == "enabled"), "")
            self.backend.state.remember_data(snapshot[0], active, self.data_enabled)
            self.show_profiles(snapshot, target)
            self.status.set("蜂窝数据已开启，由模块自动拨号。" if self.data_enabled else "蜂窝数据已关闭。")

        self.start("正在设置蜂窝数据…", change, done)

    def invalidate_data(self):
        self.data_enabled = None
        self.show_profiles((self.eid, self.profiles))

    def close(self):
        if self.busy:
            self.root.bell()
        else:
            self.frame.after_cancel(self.poll_job)
            self.frame.destroy()
            self.on_close()
