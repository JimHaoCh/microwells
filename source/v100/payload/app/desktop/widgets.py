"""Standard desktop controls and shared spacing."""
import math
import sys
import tkinter as tk
from tkinter import ttk
from desktop import responsive061 as responsive

BG, WHITE, INK, MUTED = "#F3F6F8", "#ffffff", "#153144", "#536B7B"
TEAL, BLUE, RED, LINE, PALE, AMBER = "#066F70", "#1E5988", "#BF3140", "#DDE6EB", "#E0F4F0", "#8A4C06"
FONT = "Microsoft JhengHei UI" if sys.platform == "win32" else "Noto Sans CJK TC"


def theme(root, percent=100):
    style = ttk.Style(root)
    style.theme_use("clam")
    root.option_add("*Font", (FONT, 10))
    root.option_add("*tearOff", False)
    root.option_add("*Listbox.background", WHITE)
    root.option_add("*Listbox.foreground", INK)
    root.option_add("*Listbox.selectBackground", TEAL)
    style.configure(".", background=WHITE, foreground=INK, font=(FONT, 10), bordercolor=LINE)
    for kind, base, txt, border, hover in (
        ("TButton", WHITE, INK, LINE, "#e8f0f7"),
        ("Primary.TButton", "#1D4E89", WHITE, "#1D4E89", "#153B6B"),
        ("Start.TButton", "#087047", WHITE, "#087047", "#035A3B"),
        ("Review.TButton", "#8A4B08", WHITE, "#8A4B08", "#703803"),
        ("Standby.TButton", WHITE, "#A62032", "#DCA8B1", "#FDEEF0"),
        ("Danger.TButton", RED, WHITE, RED, "#8c2334"),
        ("Flat.TButton", WHITE, TEAL, WHITE, PALE),
    ):
        style.configure(kind, padding=(10, 7), anchor="center", relief="flat", font=(FONT, 10, "bold") if kind in ("Primary.TButton", "Danger.TButton") else (FONT,10),
                        background=base, foreground=txt, bordercolor=border,
                        lightcolor=base, darkcolor=base, focusthickness=1)
        style.map(kind, background=[("disabled", "#e6edf3"), ("active", hover)],
                  foreground=[("disabled", "#596F82")],
                  bordercolor=[("disabled", LINE), ("focus", "#2278D4"), ("active", BLUE)])
    for name in ("TEntry", "TCombobox"):
        style.configure(name, padding=5, fieldbackground=WHITE, bordercolor="#b9cbdc", arrowsize=14)
        style.map(name, bordercolor=[("focus", BLUE)], fieldbackground=[("readonly", WHITE)],
                  selectbackground=[("readonly", WHITE)], selectforeground=[("readonly", INK)])
    style.configure("Rail.TMenubutton",background="#1B4155",foreground="#E7F2F6",
                    arrowcolor="#D4EAEF",bordercolor="#1B4155",lightcolor="#1B4155",
                    darkcolor="#1B4155",relief="flat")
    style.map("Rail.TMenubutton",background=[("active","#245366")],
              foreground=[("active",WHITE)],bordercolor=[("focus","#72DED0")])
    style.configure("TNotebook", background=BG, borderwidth=0)
    style.configure("TNotebook.Tab", padding=(12, 7))
    style.map("TNotebook.Tab", background=[("selected", PALE)], foreground=[("selected", TEAL)])
    style.configure("Treeview", rowheight=max(31, int(root.winfo_fpixels("1i") / 3.1)),
                    background=WHITE, fieldbackground=WHITE)
    style.configure("Treeview.Heading", background=BG, font=(FONT, 10, "bold"), padding=(5, 6))
    style.map("Treeview", foreground=[("selected", "#075b56")], background=[("selected", "#d3efea")])
    style.configure("Horizontal.TProgressbar", troughcolor=BG, background=TEAL, bordercolor=LINE)
    style.configure("Vertical.TScrollbar", arrowsize=12, troughcolor=BG, background="#dae3ed")
    return responsive.Sizing(root, FONT, style, percent)


def label(parent, text, size=10, color=INK, bold=False, **kw):
    opts = dict(bg=parent.cget("bg"), fg=color, anchor="w", justify="left",
                font=(FONT, size, "bold" if bold else "normal"), borderwidth=0)
    opts.update(kw)
    opts["font"] = responsive.scaled_font(parent, opts["font"])
    return tk.Label(parent, text=text, **opts)


def card(parent, title="", subtitle=""):
    inner = tk.Frame(parent, bg=WHITE, highlightbackground=LINE, highlightthickness=1, padx=15, pady=12)
    responsive.register_card(inner)
    if title:
        label(inner, title, 12, bold=True).pack(fill="x", pady=(0, 4))
    if subtitle:
        hint = label(inner, subtitle, 9, MUTED, wraplength=790)
        hint.pack(fill="x", pady=(0, 6))
        hint.bind("<Configure>", lambda e: hint.configure(wraplength=min(740, max(140, e.width - 4))))
    return inner


def row(parent, **kw):
    item = tk.Frame(parent, bg=parent.cget("bg"))
    item.pack(**dict(dict(fill="x", pady=4), **kw))
    return item


def button(parent, text, command, kind="normal", **kw):
    kw.setdefault("width", -8)
    kw.setdefault("style", {"normal":"TButton", "flat":"Flat.TButton", "primary":"Primary.TButton",
                            "danger":"Danger.TButton", "start":"Start.TButton", "review":"Review.TButton"}[kind])
    return ttk.Button(parent, text=text, command=command, **kw)


def entry(parent, value="", width=12, **kw):
    kw.setdefault("font", responsive.scaled_font(parent, (FONT, 10)))
    box = ttk.Entry(parent, width=width, **kw)
    if value is not None and value != "":
        box.insert(0, str(value))
    return box


def combo(parent, values, value=None, width=18, editable=False, **kw):
    kw.setdefault("state", "normal" if editable else "readonly")
    kw.setdefault("font", responsive.scaled_font(parent, (FONT, 10)))
    box = ttk.Combobox(parent, values=values, width=width, **kw)
    if value is not None:
        box.set(str(value))
    elif values:
        box.current(0)
    return box


def fmt(x):
    if x is None:
        return "—"
    if isinstance(x, (int,float)) and math.isfinite(x):
        return f"{x:.3f}".rstrip("0").rstrip(".")
    return str(x)


def clock(seconds):
    if seconds is None:
        return "—"
    hours, remainder = divmod(max(0, int(seconds)), 3600)
    return f"{hours:02}:{remainder // 60:02}:{remainder % 60:02}"
