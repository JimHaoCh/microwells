"""One-way calculations for a 250 µL stroke. No project, serial or file access."""
from dataclasses import dataclass
from fractions import Fraction
import re
import tkinter as tk
from tkinter import ttk


RATES = tuple(range(60, 121, 5))
STEPS_PER_UL = 10  # HC-ZS-2-250, 2,500 full steps over 250 µL.


@dataclass(frozen=True)
class Estimate:
    steps: int
    steps_s: float
    seconds: float
    slow_ul: int | None = None
    fast_ul: int | None = None
    moving_s: float | None = None
    average: float | None = None


def calculate(volume, rate):
    """One direction. A two-speed estimate is illustrative, never an instruction."""
    if type(volume) is not int or not 1 <= volume <= 250:
        raise ValueError("Volume")
    if type(rate) is not int or rate not in RATES:
        raise ValueError("Rate")
    ideal = (volume * STEPS_PER_UL, rate * STEPS_PER_UL / 60, 60 * volume / rate)
    if rate in (60, 120) or volume == 1:
        return Estimate(*ideal)
    # At 1 and 2 µL/s, the total motion time for x slow µL is (V+x)/2.
    # Average rate declines monotonically in x. Choose the closest attainable
    # rate with both parts nonempty. No assumed switching or check duration.
    lower = volume * (120-rate) // rate
    options = {min(volume-1, max(1, x)) for x in (lower, lower+1)}
    def distance(x):
        return abs(Fraction(120 * volume, volume+x) - rate), -x
    slow = min(options, key=distance)
    seconds = (volume + slow) / 2
    return Estimate(*ideal, slow, volume-slow, seconds, 60 * volume / seconds)


def _parse(text):
    raw = text.strip()
    return int(raw) if re.fullmatch(r"[0-9]{1,3}", raw) else None


def _lines(volume, rate, T):
    try:
        p = calculate(volume, rate)
    except ValueError as e:
        problem = (T("請輸入 1 到 250 µL 的整數。", "Enter a whole number from 1 to 250 µL.")
                   if str(e) == "Volume" else
                   T("請選擇 60 到 120 µL/min，每級 5 µL/min。", "Select 60–120 µL/min in steps of 5."))
        return problem, "", "", "", ""
    heading = T(f"{volume} µL  ·  {rate} µL/min  ·  理想時間 {p.seconds:.3f} 秒",
                f"{volume} µL  ·  {rate} µL/min  ·  Ideal time {p.seconds:.3f} s")
    frequency = T(f"等效 {p.steps:,} 整步，平均每秒 {p.steps_s:.3f} 步。每整步 0.1 µL。",
                  f"{p.steps:,} full steps at an equivalent {p.steps_s:.3f} steps/s. Each full step represents 0.1 µL.")
    fixed = T(f"實機固定流率   60 µL/min 需 {volume} 秒，120 µL/min 需 {volume/2:g} 秒。",
              f"Fixed hardware rates   60 µL/min takes {volume} s, 120 µL/min takes {volume/2:g} s.")
    if rate in (60, 120):
        title = T("此流率有對應的實機檔位", "This rate has a hardware setting")
        detail = T("若要使用此檔位，請回到編輯視窗自行選擇。", "Select the rate separately in the step editor.")
    elif p.average is None:
        title = T("無對應的實機檔位", "No matching hardware setting")
        detail = T("1 µL 無法拆成兩段正整數體積。", "1 µL cannot form two positive whole-µL portions.")
    else:
        title = T("分段平均試算  ·  途中會停流", "Two-speed estimate  ·  Interrupted flow")
        detail = T(f"60 µL/min 分配 {p.slow_ul} µL，120 µL/min 分配 {p.fast_ul} µL。"
                   f"純移動 {p.moving_s:g} 秒，平均 {p.average:.2f} µL/min（與目標差 {p.average-rate:+.2f} µL/min）。"
                   "計入停穩及換速時間後，平均流率會更低。",
                   f"{p.slow_ul} µL at 60 µL/min and {p.fast_ul} µL at 120 µL/min. "
                   f"Motion only, {p.moving_s:g} s and {p.average:.2f} µL/min ({p.average-rate:+.2f} µL/min from target). "
                   "Settling and switching would lower the average.")
    return heading, frequency, fixed, title, detail


def open_preview(parent, T, volume=250):
    """Nested preview. Restore an existing local modal grab on return."""
    win = tk.Toplevel(parent, bg="#FFFFFF", padx=16, pady=10)
    win.title(T("流率換算預覽", "Rate calculator"))
    win.transient(parent)
    old = parent.grab_current()
    ink, teal, muted, amber = "#153144", "#066F70", "#465E70", "#874508"
    bg, tint = "#FFFFFF", "#E8F5F3"
    limit = min(win.winfo_screenwidth()-80, max(470, round(win.winfo_fpixels("1i") * 5.65)))
    height = min(win.winfo_screenheight()-160, max(365, round(win.winfo_fpixels("1i") * 4.1)))
    area = tk.Frame(win, bg=bg)
    area.pack(fill="both", expand=True)
    view = tk.Canvas(area, bg=bg, highlightthickness=0, width=limit, height=height)
    bar = ttk.Scrollbar(area, orient="vertical", command=view.yview)
    view.configure(yscrollcommand=bar.set)
    bar.pack(side="right", fill="y")
    view.pack(fill="both", expand=True)
    panel = tk.Frame(view, bg=bg)
    item = view.create_window(0, 0, window=panel, anchor="nw", width=limit)
    wrapped = []

    def line(text="", fg=ink, fill=bg, pad=3):
        box = tk.Label(panel, text=text, fg=fg, bg=fill, anchor="w", justify="left",
                       wraplength=limit-35, padx=10, pady=pad, borderwidth=0)
        box.pack(fill="x")
        wrapped.append(box)
        return box

    line(T("僅供換算，預覽值不會寫入流程或幫浦。", "Planning only. No values are sent to the protocol or pump."), teal)
    line(T("單次吸液或排液，注入含置換量。每 5 µL/min 一級。",
           "One draw or delivery, including displacement. Rate increment 5 µL/min."), muted)
    inputs = tk.Frame(panel, bg=bg)
    inputs.pack(fill="x", pady=(4, 9))
    value = tk.StringVar(win, str(volume) if type(volume) is int and 1 <= volume <= 250 else "")
    target = tk.StringVar(win, "90")
    entry = ttk.Entry(inputs, textvariable=value, width=8)
    combo = ttk.Combobox(inputs, values=tuple(map(str, RATES)), textvariable=target,
                         state="readonly", width=8, height=13)
    for i, (caption, widget) in enumerate(((T("行程量 (µL)", "Stroke (µL)"), entry),
                                            (T("試算流率 (µL/min)", "Rate (µL/min)"), combo))):
        inputs.columnconfigure(i, weight=1, uniform="inputs")
        tk.Label(inputs, text=caption, fg=ink, bg=bg, anchor="w").grid(row=0, column=i, sticky="ew", padx=8)
        widget.grid(row=1, column=i, sticky="ew", padx=8)
    outputs = [line("", teal, tint, 8), line("", ink, tint, 5), line("", ink, bg, 10),
               line("", amber), line("", ink)]
    line(T("以上為理論估算。幫浦以整數 µL/s 設速，無法直接指定步頻。",
           "Theoretical estimates. This interface sets whole µL/s and has no direct step-rate control."), muted, bg, 9)

    def render(*args):
        lines = _lines(_parse(value.get()), _parse(target.get()), T)
        for widget, text in zip(outputs, lines):
            widget.configure(text=text)
        outputs[0].configure(fg=teal if lines[1] else amber)

    def resize(event):
        width = max(210, event.width)
        view.itemconfigure(item, width=width)
        for widget in wrapped:
            widget.configure(wraplength=width-35)

    def fit(event):
        view.configure(scrollregion=(0, 0, event.width, event.height))

    def close(event=None):
        for var, token in traces:
            var.trace_remove("write", token)
        win.destroy()
        if old is not None and old.winfo_exists():
            old.grab_set()
            old.focus_set()
        return "break"

    traces = [(var, var.trace_add("write", render)) for var in (value, target)]
    render()
    view.bind("<Configure>", resize)
    panel.bind("<Configure>", fit)
    win.bind("<MouseWheel>", lambda e: view.yview_scroll(-int(e.delta / 120), "units")
             if e.widget != combo else None)
    win.bind("<Escape>", close)
    win.protocol("WM_DELETE_WINDOW", close)
    ttk.Button(win, text=T("關閉預覽", "Close preview"), command=close).pack(anchor="e", pady=(9, 0))
    win.update_idletasks()
    for_axis = []
    for axis, dim, pad in (("x", "width", 16), ("y", "height", 58)):
        size = getattr(win, "winfo_req"+dim)()
        centered = getattr(parent, "winfo_root"+axis)() + (getattr(parent, "winfo_"+dim)() - size)//2
        for_axis.append(max(0, min(centered, getattr(win, "winfo_screen"+dim)()-size-pad)))
    win.geometry(f"+{for_axis[0]}+{for_axis[1]}")
    win.grab_set()
    if value.get():
        combo.focus_set()
    else:
        entry.focus_set()
    return win
