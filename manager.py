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

from PIL import Image, ImageDraw, ImageFont, ImageTk

from esim_backend import Activation, Cancelled, CardError, Duplicate
from scanner import CameraSelection, ScreenSelection


BASE = Path(__file__).resolve().parent
APP_DATA = Path(os.environ["LOCALAPPDATA"]) / "SIM Deck"
BG, PANEL, TEXT, MUTED, TEAL = "#f1f5f6", "#ffffff", "#152329", "#4e666d", "#087e72"
FONT = "Microsoft YaHei UI"
KNOWN_LOGOS = {"redteago", "ubigi", "roamless", "gigsky"}


def trimmed(value):
    return value.strip() if isinstance(value, str) else ""


def name_of(profile):
    return (trimmed(profile.get("profileNickname")) or trimmed(profile.get("serviceProviderName"))
            or trimmed(profile.get("profileName")) or "eSIM 套餐")


def profile_icon(profile, size):
    encoded = profile.get("icon")
    if isinstance(encoded, str) and 0 < len(encoded) < 350_000:
        try:
            with Image.open(io.BytesIO(base64.b64decode(encoded, validate=True))) as asset:
                if asset.width <= 1024 and asset.height <= 1024 and asset.format in ("PNG", "JPEG"):
                    asset.thumbnail((size, size), Image.Resampling.LANCZOS)
                    tile = Image.new("RGBA", (size, size), "white")
                    image = asset.convert("RGBA")
                    tile.alpha_composite(image, ((size - image.width) // 2, (size - image.height) // 2))
                    return ImageTk.PhotoImage(tile)
        except (OSError, ValueError, Image.DecompressionBombError):
            pass
    text = trimmed(profile.get("serviceProviderName")) or name_of(profile)
    brand = text.casefold()
    if brand in KNOWN_LOGOS:
        try:
            with Image.open(APP_DATA / "carrier-icons" / f"{brand}.png") as logo:
                return ImageTk.PhotoImage(logo.resize((size, size), Image.Resampling.LANCZOS))
        except OSError:
            pass
    initials = "".join(word[0] for word in text.split()[:2]) if " " in text else text[:2]
    tile = Image.new("RGBA", (size, size))
    draw = ImageDraw.Draw(tile)
    draw.rounded_rectangle((0, 0, size - 1, size - 1), radius=size // 4, fill="#d5eeea")
    try:
        font = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", max(9, size // 3))
    except OSError:
        font = ImageFont.load_default()
    draw.text((size / 2, size / 2), initials.upper(), anchor="mm", font=font, fill="#15594e")
    return ImageTk.PhotoImage(tile)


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
        self.eid = None
        self.profiles = []
        self.images = []
        self.busy = False
        self.device_text = tk.StringVar(value="正在读取实体卡…")
        self.status = tk.StringVar(value="正在读取卡片…")
        self.action_hint = tk.StringVar(value="请先选择一个套餐。")
        self.root.configure(bg=BG)
        self.root.title("SIM Deck · eSIM 套餐")
        if (BASE / "icons" / "manager.ico").exists():
            self.root.iconbitmap(default=str(BASE / "icons" / "manager.ico"))
        self.root.geometry("850x560")
        self.root.minsize(650, 450)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.setup_style()
        self.layout()
        self.root.after(50, self.poll)

    def setup_style(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", font=(FONT, 10), foreground=TEXT, background=BG)
        style.configure("TButton", padding=(14, 7), borderwidth=1, background=PANEL)
        style.map("TButton", background=[("active", "#e1eeeb")], foreground=[("disabled", "#89989b")])
        style.configure("Accent.TButton", background=TEAL, foreground="white", bordercolor=TEAL)
        style.map("Accent.TButton", background=[("disabled", "#a3bcba"), ("active", "#096a63")],
                  foreground=[("disabled", "#ffffff"), ("active", "#ffffff")])
        style.configure("Treeview", rowheight=46, background=PANEL, fieldbackground=PANEL,
                        foreground=TEXT, borderwidth=0)
        style.configure("Treeview.Heading", font=(FONT, 10, "bold"), background="#e9f1f1", padding=(6, 8))
        style.map("Treeview", background=[("selected", "#d7efeb")], foreground=[("selected", TEXT)])
        style.configure("Muted.TLabel", foreground=MUTED)

    def layout(self):
        frame = ttk.Frame(self.root, padding=(25, 24, 25, 18))
        frame.pack(fill="both", expand=True)
        heading = ttk.Frame(frame)
        heading.pack(fill="x")
        ttk.Label(heading, text="eSIM 套餐", font=(FONT, 24, "bold")).pack(side="left")
        ttk.Button(heading, text="返回卡片列表", command=self.close).pack(side="right")
        ttk.Label(frame, textvariable=self.device_text, style="Muted.TLabel").pack(anchor="w", pady=(6, 17))
        actions = ttk.Frame(frame)
        actions.pack(fill="x", pady=(0, 13))
        self.scan_button = ttk.Button(actions, text="扫码 ▾", style="Accent.TButton", command=self.scan_menu)
        self.scan_button.pack(side="left")
        self.manual_button = ttk.Button(actions, text="手动输入", command=self.manual)
        self.manual_button.pack(side="left", padx=8)
        self.refresh_button = ttk.Button(actions, text="刷新卡片", command=self.refresh)
        self.refresh_button.pack(side="right")
        self.menu = tk.Menu(self.root, tearoff=False, font=(FONT, 10))
        self.menu.add_command(label="摄像头扫码", command=lambda: self.scan(CameraSelection))
        self.menu.add_command(label="屏幕框选二维码", command=lambda: self.scan(ScreenSelection))

        profile_actions = ttk.Frame(frame)
        profile_actions.pack(fill="x", pady=(0, 10))
        self.rename_button = ttk.Button(profile_actions, text="修改名称", command=self.rename)
        self.rename_button.pack(side="left")
        self.switch_button = ttk.Button(profile_actions, text="设为当前使用", style="Accent.TButton", command=self.switch)
        self.switch_button.pack(side="left", padx=8)
        ttk.Label(profile_actions, textvariable=self.action_hint, style="Muted.TLabel").pack(side="left", padx=(4, 0))

        footer = ttk.Frame(frame)
        footer.pack(side="bottom", fill="x", pady=(10, 0))
        ttk.Label(footer, textvariable=self.status, style="Muted.TLabel", wraplength=560).pack(side="left")

        listing = ttk.Frame(frame)
        listing.pack(side="top", fill="both", expand=True)
        self.table = ttk.Treeview(listing, columns=("provider", "state", "iccid"), selectmode="browse")
        self.table.heading("#0", text="套餐名称", anchor="w")
        self.table.heading("provider", text="供应商", anchor="w")
        self.table.heading("state", text="状态", anchor="w")
        self.table.heading("iccid", text="ICCID 尾号", anchor="w")
        self.table.column("#0", width=270, minwidth=160)
        self.table.column("provider", width=190, minwidth=100)
        self.table.column("state", width=110, minwidth=90, stretch=False)
        self.table.column("iccid", width=100, minwidth=90, stretch=False)
        scroll = ttk.Scrollbar(listing, orient="vertical", command=self.table.yview)
        self.table.configure(yscrollcommand=scroll.set)
        self.table.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.table.bind("<<TreeviewSelect>>", lambda _: self.update_buttons())
        self.table.tag_configure("enabled", foreground=TEAL)

        self.update_buttons()

    def selected(self):
        selected = self.table.selection()
        return next((item for item in self.profiles if selected and item["iccid"] == selected[0]), None)

    def update_buttons(self):
        profile = self.selected()
        self.refresh_button.state(["disabled" if self.busy else "!disabled"])
        for button in (self.manual_button, self.scan_button):
            button.state(["!disabled" if self.eid and not self.busy else "disabled"])
        self.rename_button.state(["!disabled" if profile and not self.busy else "disabled"])
        can_switch = not self.busy and profile and profile.get("profileState") == "disabled"
        self.switch_button.state(["!disabled" if can_switch else "disabled"])
        if self.busy:
            self.action_hint.set("正在操作卡片…")
        elif not profile:
            self.action_hint.set("请先选择一个套餐。")
        elif profile.get("profileState") == "enabled":
            self.action_hint.set("此套餐正在使用。")
        else:
            self.action_hint.set("")

    def display_name(self, profile):
        return self.backend.state.alias(self.eid, profile["iccid"]) or name_of(profile)

    def show_profiles(self, snapshot, selection=None):
        self.eid, self.profiles = snapshot
        self.table.delete(*self.table.get_children())
        self.images = []
        for profile in sorted(self.profiles, key=lambda item: item.get("profileState") != "enabled"):
            iccid, state = profile["iccid"], profile.get("profileState")
            logo = profile_icon(profile, 29)
            self.images.append(logo)
            self.table.insert("", "end", iid=iccid, image=logo, tags=(state or "unknown",),
                              text=self.display_name(profile), values=(profile.get("serviceProviderName") or "—",
                              {"enabled": "当前使用", "disabled": "未启用"}.get(state, "待确认"), iccid[-6:]))
        if selection and self.table.exists(selection):
            self.table.selection_set(selection)
            self.table.see(selection)
        self.device_text.set(f"{self.endpoint.label}   /   eUICC 尾号 {self.eid[-6:]}   /   {len(self.profiles)} 个套餐")
        self.update_buttons()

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
                result = task()
                self.events.put((self.finished, (complete, result, None)))
            except Exception as exc:
                self.events.put((self.finished, (None, None, exc)))

        threading.Thread(target=work, daemon=True).start()

    def poll(self):
        try:
            while True:
                callback, arguments = self.events.get_nowait()
                callback(*arguments)
        except queue.Empty:
            self.root.after(55, self.poll)

    def finished(self, complete, result, error):
        self.busy = False
        if error:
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
        else:
            complete(result)
        self.update_buttons()

    def refresh(self):
        if self.busy:
            return
        self.eid = None
        self.profiles = []
        self.table.delete(*self.table.get_children())
        self.device_text.set("正在读取 eUICC…")

        def read():
            with self.endpoint.open() as card:
                return self.backend.snapshot(card)

        def show(snapshot):
            self.show_profiles(snapshot)
            self.status.set("请选择套餐或添加新的 eSIM。")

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
        self.status.set("显示名称已保存。")

    def switch(self):
        profile = self.selected()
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

    def close(self):
        if self.busy:
            self.root.bell()
        else:
            self.root.destroy()
            self.on_close()
