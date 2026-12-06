"""Local QR scanning for the desktop and a Windows camera."""

import ctypes
from ctypes import wintypes
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageGrab, ImageTk
import zxingcpp

from esim_backend import Activation, CardError


def esim_codes(image):
    result = set()
    for item in zxingcpp.read_barcodes(image, formats=zxingcpp.BarcodeFormat.QRCode):
        try:
            result.add(Activation.parse(item.text).code)
        except CardError:
            continue
    return result


def enable_dpi_awareness():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except OSError:
        ctypes.windll.user32.SetProcessDPIAware()


class ScreenSelection:
    def __init__(self, root, done):
        self.root, self.done = root, done
        self.origin = None
        self.box = None
        self.window = None
        root.withdraw()
        root.after(180, self.capture)

    def capture(self):
        try:
            self.image = ImageGrab.grab(all_screens=True)
        except OSError:
            self.finish(error="Windows 无法截取当前屏幕。")
            return
        user = ctypes.windll.user32
        x, y = user.GetSystemMetrics(76), user.GetSystemMetrics(77)
        width, height = self.image.size
        self.window = tk.Toplevel(self.root)
        self.window.withdraw()
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        self.window.geometry(f"{width}x{height}+0+0")
        canvas = tk.Canvas(self.window, cursor="crosshair", bg="#121820", highlightthickness=0)
        canvas.pack(fill="both", expand=True)
        self.capture_image = ImageTk.PhotoImage(self.image)
        canvas.create_image(0, 0, image=self.capture_image, anchor="nw")
        canvas.create_rectangle(10, 10, 330, 48, fill="#13202b", outline="#4daaa2")
        canvas.create_text(24, 29, anchor="w", text="拖动框选 eSIM 二维码   ·   Esc 取消", fill="white", font=("Microsoft YaHei UI", 11))
        canvas.bind("<ButtonPress-1>", self.start)
        canvas.bind("<B1-Motion>", self.drag)
        canvas.bind("<ButtonRelease-1>", self.release)
        self.window.bind("<Escape>", lambda _: self.finish())
        self.canvas = canvas
        self.window.deiconify()
        self.window.update_idletasks()
        user.GetParent.argtypes = (wintypes.HWND,)
        user.GetParent.restype = wintypes.HWND
        user.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_int, ctypes.c_int, wintypes.UINT)
        hwnd = user.GetParent(self.window.winfo_id()) or self.window.winfo_id()
        user.SetWindowPos(hwnd, -1, x, y, width, height, 0x0040)
        self.window.focus_force()
        self.window.grab_set()

    def start(self, event):
        self.origin = (event.x, event.y)
        self.box = self.canvas.create_rectangle(event.x, event.y, event.x, event.y, outline="#00b7a7", width=3)

    def drag(self, event):
        if self.box:
            self.canvas.coords(self.box, *self.origin, event.x, event.y)

    def release(self, event):
        if not self.origin:
            return
        width, height = self.image.size
        left, right = sorted((self.origin[0], event.x))
        top, bottom = sorted((self.origin[1], event.y))
        bounds = (max(left, 0), max(top, 0), min(right, width), min(bottom, height))
        if bounds[2] - bounds[0] < 12 or bounds[3] - bounds[1] < 12:
            self.finish(error="框选范围太小，请框住完整二维码。")
            return
        codes = esim_codes(self.image.crop(bounds))
        if len(codes) == 1:
            self.finish(codes.pop())
        elif codes:
            self.finish(error="区域内有多张 eSIM 二维码，请只框选一张。")
        else:
            self.finish(error="未识别到 eSIM 二维码，请把二维码和四周的留白一起框住。")

    def finish(self, code=None, error=None):
        if self.window:
            self.window.destroy()
            self.window = None
        self.image = None
        self.capture_image = None
        self.root.deiconify()
        self.done(code, error)


class CameraSelection:
    def __init__(self, root, done):
        self.root, self.done = root, done
        self.halt = threading.Event()
        self.frames = queue.Queue(maxsize=1)
        self.results = queue.Queue()
        self.window = tk.Toplevel(root)
        self.window.title("摄像头扫描 eSIM")
        self.window.transient(root)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.bind("<Escape>", lambda _: self.close())
        self.window.grab_set()
        contents = ttk.Frame(self.window, padding=16)
        contents.pack(fill="both", expand=True)
        self.view = ttk.Label(contents, text="正在打开摄像头…", anchor="center", width=56)
        self.view.pack(fill="both", expand=True)
        ttk.Label(contents, text="让完整二维码出现在画面中。", padding=(0, 10)).pack()
        ttk.Button(contents, text="取消", command=self.close).pack()
        self.window.geometry("570x460")
        threading.Thread(target=self.scan, daemon=True).start()
        root.after(35, self.poll)

    def scan(self):
        import cv2

        camera = cv2.VideoCapture(0, cv2.CAP_MSMF)
        if not camera.isOpened() and not self.halt.is_set():
            camera.release()
            camera = cv2.VideoCapture(0, cv2.CAP_DSHOW)
        try:
            if not camera.isOpened():
                self.results.put((None, "无法打开摄像头，请检查摄像头连接、权限或占用。"))
                return
            last_scan, last_frame = 0.0, time.monotonic()
            while not self.halt.is_set():
                ok, frame = camera.read()
                now = time.monotonic()
                if not ok:
                    if now - last_frame > 4:
                        self.results.put((None, "摄像头未返回画面。"))
                        return
                    self.halt.wait(0.06)
                    continue
                last_frame = now
                if now - last_scan > 0.22:
                    last_scan = now
                    codes = esim_codes(frame)
                    if len(codes) == 1:
                        self.results.put((codes.pop(), None))
                        return
                if self.frames.empty():
                    rgb = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
                    rgb.thumbnail((530, 355))
                    self.frames.put_nowait(rgb)
        except (OSError, ValueError, RuntimeError, cv2.error):
            self.results.put((None, "摄像头扫码失败，请重试或使用屏幕框选。"))
        finally:
            camera.release()

    def poll(self):
        if self.halt.is_set():
            return
        try:
            result = self.results.get_nowait()
        except queue.Empty:
            try:
                self.image = ImageTk.PhotoImage(self.frames.get_nowait())
                self.view.configure(image=self.image, text="")
            except queue.Empty:
                pass
            self.root.after(35, self.poll)
        else:
            self.close(*result)

    def close(self, code=None, error=None):
        self.halt.set()
        self.window.destroy()
        self.done(code, error)
