"""Scalable artwork and shared ttk controls for the Windows desktop UI."""

from tkinter import ttk
from PIL import Image, ImageDraw, ImageTk

BG, PANEL, TEXT, MUTED = "#f5f5f7", "#ffffff", "#1d1d1f", "#61616a"
BLUE, LINE = "#0066cc", "#e5e5ea"
FONT = "Microsoft YaHei UI"


def px(widget, value):
    return max(1, round(widget.winfo_fpixels("1i") / 96 * value))


def artwork(master, width, height, paint):
    w, h = px(master, width), px(master, height)
    scale = 4
    image = Image.new("RGBA", (w * scale, h * scale))
    paint(ImageDraw.Draw(image), w * scale, h * scale)
    return ImageTk.PhotoImage(image.resize((w, h), Image.Resampling.LANCZOS), master=master)


def chip_icon(master, size):
    def paint(draw, w, h):
        draw.rounded_rectangle((0, 0, w-1, h-1), w * .25, fill="#e3edff")
        draw.rounded_rectangle((w*.21, h*.22, w*.79, h*.78), w*.10, fill="#356ed1")
        ink = "#d6ebff"
        line = max(1, round(w*.032))
        draw.rounded_rectangle((w*.39, h*.37, w*.61, h*.63), w*.04, outline=ink, width=line)
        for y in (.42, .58):
            draw.line((w*.21, h*y, w*.39, h*y), fill=ink, width=line)
            draw.line((w*.61, h*y, w*.79, h*y), fill=ink, width=line)
        for a, b in ((.22, .37), (.63, .78)):
            draw.line((w*.50, h*a, w*.50, h*b), fill=ink, width=line)
    return artwork(master, size, size, paint)


def switch_image(master, on):
    def paint(draw, w, h):
        draw.rounded_rectangle((0, 0, w-1, h-1), h/2, fill="#34b961" if on else "#c6c6cc")
        diameter = h * .81
        x = w - h * .095 - diameter if on else h * .095
        y = h * .085
        draw.ellipse((x, y+h*.035, x+diameter, y+diameter+h*.035), fill="#248848" if on else "#a5a5ad")
        draw.ellipse((x, y, x+diameter, y+diameter), fill="white")
    return artwork(master, 46, 28, paint)


def install_theme(root):
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", background=BG, foreground=TEXT, font=(FONT, 10))
    style.configure("Muted.TLabel", foreground=MUTED)
    style.configure("TEntry", fieldbackground=PANEL, padding=5, bordercolor=LINE)
    style.configure("TNotebook", borderwidth=0)
    style.configure("TNotebook.Tab", padding=(12, 6))
    style.map("TNotebook.Tab", background=[("selected", PANEL)])
    style.configure("Vertical.TScrollbar", arrowsize=9, troughcolor=BG, background="#ccccd2",
                    borderwidth=0, bordercolor=BG, lightcolor=BG, darkcolor=BG)
    root.theme_images = []

    def surface(color, radius, outline=None, card=False):
        # ttk tiles the centre of an image element on every paint. Keep large
        # panels to a handful of blits instead of thousands of tiny alpha tiles.
        width, height = (360, 200) if card else (144, 44)
        def paint(draw, w, h):
            draw.rounded_rectangle((0, 0, w-1, h-1), radius=h*radius/height, fill=color,
                                   outline=outline, width=max(1, round(h/height)))
        image = artwork(root, width, height, paint)
        root.theme_images.append(image)
        return image

    for key, normal, hover, pressed, ink in (
        ("TButton", "#e9e9ee", "#dfdfe6", "#d4d4dc", TEXT),
        ("Accent.TButton", BLUE, "#005ebd", "#0053a8", PANEL),
        ("Deck.TButton", "#e7efff", "#dae7ff", "#cedfff", "#0057ad"),
    ):
        element = key + ".surface"
        style.element_create(element, "image", surface(normal, 9),
                             ("disabled", surface("#ebebef", 9)),
                             ("pressed", surface(pressed, 9)),
                             ("active", surface(hover, 9)),
                             ("focus", surface(normal, 9, BLUE)), border=px(root, 10), width=px(root, 26), height=px(root, 26), padding=0, sticky="nsew")
        style.layout(key, [(element, {"sticky":"nsew", "children":[("Button.padding", {
            "sticky":"nsew", "children":[("Button.label", {"sticky":"nsew"})]})]})])
        style.configure(key, foreground=ink, background=BG, width=0, padding=(px(root, 15), px(root, 8)), anchor="center")
        style.map(key, background=[("disabled", BG), ("active", BG)], foreground=[("disabled", "#84848b")])
    style.element_create("Deck.card", "image", surface(PANEL, 16, LINE, card=True),
                         border=px(root, 17), width=px(root, 40), height=px(root, 40), sticky="nsew")
    style.layout("Card.TFrame", [("Deck.card", {"sticky":"nsew", "children":[
        ("Frame.padding", {"sticky":"nsew"})]})])
    style.configure("Card.TFrame", background=BG)


def signal_icon(master, bars):
    def paint(draw, w, h):
        for i in range(4):
            x = w * i / 4
            top = h * (.68 - i * .22)
            draw.rounded_rectangle((x, top, x + w * .18, h - 1), w * .05,
                                   fill=TEXT if i < bars else "#d7d9df")
    return artwork(master, 32, 21, paint)


def setting_icon(master, kind, color):
    def paint(draw, w, h):
        draw.rounded_rectangle((0, 0, w-1, h-1), w*.24, fill=color)
        line = max(2, round(w*.075))
        if kind == "power":
            draw.arc((w*.22,h*.22,w*.78,h*.79), -57, 237, fill="white", width=line)
            draw.line((w*.5,h*.14,w*.5,h*.51), fill="white", width=line)
        elif kind == "port":
            draw.rounded_rectangle((w*.18,h*.29,w*.82,h*.71), w*.09, outline="white", width=line)
            for x in (.36,.5,.64):
                draw.ellipse((w*(x-.04),h*.46,w*(x+.04),h*.54),fill="white")
        else:
            for i in range(4):
                x = w*(.2+i*.165)
                draw.rounded_rectangle((x,h*(.61-i*.13),x+w*.105,h*.77), w*.035,fill="white")
    return artwork(master, 30, 30, paint)
