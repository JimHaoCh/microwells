"""Native protocol editor. All edits use snapshots and explicit commits."""
from copy import deepcopy
from datetime import date
import re
from tkinter import messagebox, simpledialog
from tkinter.font import Font
from uuid import uuid4

from desktop import model
from desktop.ratepreview068 import open_preview
from desktop.route067 import diagram
from desktop.responsive061 import scaled_font, scale_of
from desktop.tools import _num
from desktop.widgets import (tk, ttk, WHITE, INK, MUTED, TEAL, BLUE, LINE,
                             AMBER, FONT, card, label, row, button, combo, entry, fmt, clock)


FIELDS = {
    "infuse": ("sourcePort", "chipPort", "volumeUl", "transitionUl", "flowUlMin",
               "aspirateFlowUlMin", "wastePort", "conditioningUl", "conditioningCycles"),
    "wash": ("washPort", "wastePort", "volumeUl", "cycles", "aspirateFlowUlMin", "flowUlMin"),
    "chip_rinse": ("washPort", "chipPort", "volumeUl", "cycles", "aspirateFlowUlMin", "flowUlMin"),
    "wait": ("label", "durationSec"), "checkpoint": ("label",)
}
PORT_ROLES = {"sourcePort": "reagent", "chipPort": "chip", "washPort": "wash", "wastePort": "waste"}
TRANSFERS = ("infuse", "wash", "chip_rinse")
RATE_KEYS = ("aspirateFlowUlMin", "flowUlMin")
EXCHANGE_PORTS = {1: "chip", 2: "reagent", 7: "wash", 8: "waste"}
COLORS = {"infuse": TEAL, "wash": "#695185", "chip_rinse": "#275CAA", "wait": "#60768A", "checkpoint": "#955B17"}
TINTS = {"infuse": "#DBF1F0", "wash": "#F1EAF8", "chip_rinse": "#E1EDFA", "wait": "#E9EEF4", "checkpoint": "#FDEDD2"}
ADVANCED = {"infuse": ("transitionUl", "aspirateFlowUlMin", "wastePort",
                       "conditioningUl", "conditioningCycles"), "wash": ("aspirateFlowUlMin",),
            "chip_rinse": ("aspirateFlowUlMin",)}


def time_label(seconds):
    """Keep a short wait visible even when it occupies less than one pixel."""
    if 0 < seconds < 1:
        return f"{seconds:.4g} s"
    whole, ms = divmod(round(seconds * 1000), 1000)
    return clock(whole) + (f".{ms:03}".rstrip("0") if ms else "")


def step_names(T):
    return {"infuse": T("注入", "Infuse"), "wash": T("旁路清洗", "Bypass wash"),
            "chip_rinse": T("晶片清洗", "Chip rinse"),
            "wait": T("等待", "Wait"), "checkpoint": T("人工確認", "Checkpoint")}


def fresh_experiment(operator=""):
    return {"id": f"EXP-{date.today():%Y%m%d}-{uuid4().hex[:8].upper()}",
            "chipId": "", "operator": operator, "notes": ""}


def blank_project(project, T):
    """Start an independent experiment without changing the station or port map."""
    draft = deepcopy(project)
    draft["name"] = T("未命名流程", "Untitled protocol")
    draft["experiment"] = fresh_experiment(project.get("experiment", {}).get("operator", ""))
    draft["steps"] = []
    draft.pop("inventory", None)
    return draft


def change_step(project, index, operation, value=None):
    """Return an independent draft and the row to focus after the change."""
    draft = deepcopy(project)
    steps = draft["steps"]
    if operation == "insert":
        index += 1
        steps.insert(index, deepcopy(value))
    elif not 0 <= index < len(steps):
        raise IndexError(index)
    elif operation == "edit":
        steps[index] = deepcopy(value)
    elif operation == "duplicate":
        steps.insert(index + 1, dict(deepcopy(steps[index]), id=uuid4().hex))
        index += 1
    elif operation == "delete":
        steps.pop(index)
        index = min(index, len(steps) - 1)
    elif operation == "move" and 0 <= value < len(steps):
        steps.insert(value, steps.pop(index))
        index = value
    else:
        raise ValueError(operation)
    return draft, index


def template_steps(steps):
    """Retain legacy pulse metadata for round trips only. Never copy device bindings."""
    result = []
    for step in steps:
        keys = ("id", "type", *FIELDS[step["type"]])
        if step["type"] == "infuse":
            keys += ("pulseVolumeUl",)
        result.append({k: deepcopy(step[k]) for k in keys if k in step})
    return result


def example(project, kind, T, source_index=0):
    # New steps and built-in templates share the continuous-rate defaults.
    if kind in ("infuse", "wash"):
        step = next(s for s in model.default_project()["steps"] if s["type"] == kind)
        for key, role in PORT_ROLES.items():
            if key in step:
                ids = [p["id"] for p in project["ports"] if p["role"] == role]
                i = source_index if key == "sourcePort" else 0
                step[key] = ids[i] if i < len(ids) else None
    elif kind == "chip_rinse":
        step = dict(type=kind, washPort=7, chipPort=1, volumeUl=60, cycles=1,
                    aspirateFlowUlMin=120, flowUlMin=120)
    elif kind == "wait":
        step = {"type": kind, "durationSec": 60, "label": T("反應等待", "Reaction wait")}
    else:
        step = {"type": kind, "label": T("核對流路", "Verify the fluid path")}
    return dict(step, id=uuid4().hex)


def _has_ports(project, expected):
    roles = {p["id"]: p["role"] for p in project["ports"]}
    return all(roles.get(pid) == role for pid, role in expected.items())


def examples(project, T):
    """Resolve example ports from this session. A missing role must fail preview."""
    a = example(project, "infuse", T)
    b = example(project, "infuse", T, 1)
    wash = example(project, "wash", T)
    wait = example(project, "wait", T)
    check = example(project, "checkpoint", T)
    choices = [
        (T("單次注入", "One infusion"), [a]),
        (T("清洗至廢液", "Wash to waste"), [wash]),
        (T("兩種試劑與等待", "Two reagents with a wait"), [a, wait, b]),
        (T("換液與人工確認", "Switch with manual check"), [a, check, wash, b]),
        (T("完整示範流程", "Complete example"), [a, wait, check, wash, b]),
    ]
    # The three chip-treatment stages from FlowBench 1.2, using this station's
    # continuous rates. No relay commands, device bindings or backflush.
    if _has_ports(project, EXCHANGE_PORTS):
        sample = dict(example(project, "infuse", T), sourcePort=2, chipPort=1, wastePort=8,
                      volumeUl=50, transitionUl=0, conditioningUl=0, conditioningCycles=0,
                      flowUlMin=60, aspirateFlowUlMin=120)
        hold = dict(example(project, "wait", T), durationSec=120, label=T("停泵靜置", "Pump-off hold"))
        choices.append((T("晶片換液 · 注入、靜置、清洗", "Chip exchange · Infuse, hold, rinse"),
                        [sample, hold, example(project, "chip_rinse", T)]))
    return choices


def import_steps(project, steps):
    """Only the steps belong to a template. Validate before exposing the draft."""
    draft = deepcopy(project)
    draft["steps"] = [dict(s, id=uuid4().hex) for s in template_steps(steps)]
    model.validate(draft)
    return draft


def rate_label(rate):
    """Display a supported choice or the exact unsupported saved rate."""
    return fmt(rate) if rate in model.CONTINUOUS_RATES else str(rate)


def _parse_rate(text, allowed):
    """Check typed decimal digits exactly before any floating-point conversion."""
    text = text.strip()
    if len(text) <= 32 and re.fullmatch(r"[+]?[0-9]+(?:[.]0+)?", text):
        value = int(text.split(".")[0])
        if value >= 60 and value % 60 == 0 and value in allowed:
            return value
    return None


def _rate_hint(T, allowed):
    return T(f"實機僅兩檔，最低 60、最高 {allowed[-1]} µL/min。",
             f"Two hardware rates only. Min 60, max {allowed[-1]} µL/min.")


def describe(step, T):
    """Return route, quantity and delivery rate columns."""
    kind = step["type"]
    if kind == "infuse":
        route = f"P{step['sourcePort']} → P{step['chipPort']}"
        volume = fmt(step["volumeUl"]) + T("  ＋ 置換 ", "  + offset ") + fmt(step["transitionUl"])
    elif kind in ("wash", "chip_rinse"):
        outlet = step["chipPort" if kind == "chip_rinse" else "wastePort"]
        route = f"P{step['washPort']} → P{outlet}"
        volume = f"{fmt(step['volumeUl'])}  ×  {step['cycles']}"
    else:
        return step["label"], "—", "—"
    rate = step["flowUlMin"]
    return route, volume, rate_label(rate)


def popup(app, title):
    dialog = tk.Toplevel(app.root, bg=WHITE, padx=20, pady=14)
    dialog.title(title)
    dialog.transient(app.root)
    dialog.resizable(False, False)
    dialog.bind("<Escape>", lambda e: dialog.destroy())
    label(dialog, title, 13, INK, True).pack(anchor="w", pady=(0, 8))
    return dialog


def show(dialog, app):
    dialog.update_idletasks()
    x = app.root.winfo_rootx() + (app.root.winfo_width() - dialog.winfo_reqwidth()) // 2
    y = app.root.winfo_rooty() + (app.root.winfo_height() - dialog.winfo_reqheight()) // 2
    if app.root.winfo_rootx() >= 0 and app.root.winfo_rooty() >= 0:
        x = max(0, min(x, dialog.winfo_screenwidth()-dialog.winfo_reqwidth()-16))
        y = max(0, min(y, dialog.winfo_screenheight()-dialog.winfo_reqheight()-55))
        dialog.geometry(f"+{x}+{y}")
    dialog.grab_set()


def _form(win):
    """Keep the title and bottom buttons visible even at large text scales."""
    box = row(win, pady=0)
    width = min(round(450 * scale_of(win)), max(240, win.winfo_screenwidth()-95))
    view = tk.Canvas(box, width=width, height=1, highlightthickness=0, bg=WHITE)
    view.pack(fill="both", expand=True)
    body = tk.Frame(view, bg=WHITE)
    panel = view.create_window(0, 0, anchor="nw", window=body, width=width)
    horizontal = ttk.Scrollbar(box, orient="horizontal", command=view.xview)
    vertical = ttk.Scrollbar(box, orient="vertical", command=view.yview)
    view.configure(xscrollcommand=horizontal.set, yscrollcommand=vertical.set)

    def fit(event=None):
        w, h = max(width, body.winfo_reqwidth()), body.winfo_reqheight()
        limit = max(95, win.winfo_screenheight()-105-win.winfo_reqheight()+box.winfo_reqheight()
                    - (horizontal.winfo_reqheight() if w > width else 0))
        view.itemconfigure(panel, width=w)
        view.configure(height=min(h, limit), scrollregion=(0, 0, w, h))
        for bar, needed, side, fill in ((horizontal, w > width, "bottom", "x"),
                                        (vertical, h > limit, "right", "y")):
            if needed and not bar.winfo_manager():
                bar.pack(before=view, side=side, fill=fill)
            elif not needed and bar.winfo_manager():
                bar.pack_forget()

    def reveal(event):
        widget = event.widget
        if not isinstance(widget, tk.Misc) or not str(widget).startswith(str(body)+"."):
            return
        for axis, size, scroll in (("y", "height", view.yview_moveto), ("x", "width", view.xview_moveto)):
            rootpos = "winfo_root"+axis
            span = "winfo_"+size
            top = getattr(widget, rootpos)() - getattr(view, rootpos)()
            visible = getattr(view, span)()
            if top < 0 or top + getattr(widget, span)() > visible:
                pos = getattr(widget, rootpos)() - getattr(body, rootpos)()
                scroll(max(0, pos-8) / max(1, getattr(body, span)()))

    def wheel(event):
        if not isinstance(event.widget, ttk.Combobox):
            view.yview_scroll(-int(event.delta / 120), "units")

    body.bind("<Configure>", fit)
    win.bind("<FocusIn>", reveal, add="+")
    win.bind("<MouseWheel>", wheel, add="+")
    body.wrap = width - 20
    body.fit = fit
    return body


class Editor:
    def __init__(self, app, parent):
        self.app, self.T, self.project = app, app.T, app.project
        T, project = self.T, self.project
        self.steps = project["steps"]
        # Session-only disclosure state follows this experiment through edits
        # and Back. A fresh experiment starts with the timeline collapsed.
        self.timeline_key = project.get("experiment",{}).get("id") or project["name"]
        self.names = step_names(T)
        self.index = next((i for i, step in enumerate(self.steps)
                           if step["id"] == getattr(app, "selected_step_id", None)), 0 if self.steps else -1)
        self.drag, self.moving = None, False
        self.spans = []
        self.durations = {s["id"]: 0 for s in self.steps}
        plan = None
        if self.steps:
            try:
                plan = model.plan(project)
                for action in plan["actions"]:
                    self.durations[action["stepId"]] += action["durationSec"]
            except ValueError as exc:
                label(parent, str(exc), color=AMBER, wraplength=820).pack(anchor="w")

        # Only the draft name, its length and the next action are always visible.
        # Identifiers, operator and notes remain editable in Experiment.
        bar = row(parent, pady=(0, 12))
        bar.columnconfigure(0, weight=1)
        self.rate_errors = model.unsupported_rate_steps(project)
        self.review = button(bar, T("實機前核對", "Hardware review"), lambda: app.start(app.project),
                             "primary" if plan and not self.rate_errors else "normal",
                             state="normal" if plan and not self.rate_errors else "disabled")
        self.review.grid(row=0, column=2, sticky="e")
        identity = tk.Frame(bar, bg=parent.cget("bg"))
        identity.grid(row=0, column=0, sticky="ew")
        self.heading = label(identity, project["name"], 15, INK, True, wraplength=260)
        self.heading.pack(anchor="w")
        if self.steps:
            count = len(self.steps)
            brief = T(f"{count} 個步驟", f"{count} step" + ("s" if count != 1 else ""))
            if plan:
                brief += T("    ·    預估 ", "    ·    Est. ") + time_label(plan["totalSeconds"])
                if any(s["type"] == "checkpoint" for s in self.steps):
                    brief += T("（另加人工確認時間）", " + manual holds")
        else:
            brief = T("匯入範例或新增第一個步驟。", "Import an example or add the first step.")
        self.brief = label(identity, brief, 10, MUTED, wraplength=260)
        self.brief.pack(anchor="w", pady=(2,0))
        actions = tk.Frame(bar, bg=parent.cget("bg"))
        button(actions, T("空白新實驗", "New blank experiment"), self.new_blank,
               "flat", width=-3).pack(side="left", padx=(0,5))
        button(actions, T("實驗資料", "Experiment"), self.metadata,
               "flat", width=-3).pack(side="left")
        def fit_heading(event=None):
            # A long experiment name must never push the review off-screen.
            viewport = getattr(app, "canvas", parent)
            room = viewport.winfo_width() - self.review.winfo_reqwidth() - 90
            narrow = room < actions.winfo_reqwidth() + round(210*scale_of(bar))
            limit = max(130, room - (0 if narrow else actions.winfo_reqwidth()+12))
            if (narrow, limit) == getattr(self, "_heading_layout", None):
                return
            self._heading_layout = narrow, limit
            for item in (self.heading, self.brief):
                item.configure(wraplength=limit)
            if narrow:
                actions.grid(row=1, column=0, columnspan=3, sticky="w", padx=0, pady=(6,0))
            else:
                actions.grid(row=0, column=1, columnspan=1, sticky="e", padx=(0,10), pady=0)
        bar.bind("<Configure>", fit_heading)
        fit_heading()
        origin = getattr(app, "resume_source060", None)
        number = origin.get("next_step") if isinstance(origin, dict) else None
        if number is not None:
            label(parent, T(f"接續流程  ·  原流程第 {number} 步起。先按「實機前核對」，再按「啟動實機」才會動作。",
                            f"Continuation  ·  From original step {number}. Select Hardware review, then Start hardware to run."),
                  11, AMBER, True, bg=TINTS["checkpoint"], padx=12, pady=9,
                  wraplength=705).pack(fill="x", pady=(0, 10))
        if self.rate_errors:
            ids = T("、", ", ").join(map(str, self.rate_errors[:12]))
            if len(self.rate_errors) > 12:
                ids += "…"
            warning = T(f"第 {ids} 步流率不支援，請在進階參數核對吸液與排液流率。",
                        f"Run blocked at steps {ids}. Review both rates in Advanced. ") + _rate_hint(T, model.rates_for(project))
            label(parent, warning, 10, AMBER, True, wraplength=725, bg=TINTS["checkpoint"],
                  padx=10, pady=7).pack(fill="x", pady=(0,9))
        box = card(parent)
        box.pack(fill="x")
        if plan:
            head = self.overview = tk.Frame(box, bg=WHITE)
            amounts = [(T("新液", "Target"),plan["totalDoseUl"]),
                       (T("置換", "Displacement"),plan["totalTransitionUl"]),
                       (T("晶片清洗", "Chip rinse"),plan.get("totalChipRinseUl", 0)),
                       (T("直接排廢", "Direct waste"),plan["totalWasteUl"])]
            totals = "     ·     ".join(f"{name} {fmt(amount)} µL" for name, amount in amounts if amount)
            if totals:
                label(head, totals, 10, INK, True, wraplength=790).pack(anchor="w",pady=(4,8))
            def track_font(weight):
                f = scaled_font(head, (FONT, 9, weight))
                return Font(root=head, font=f) if isinstance(f, tuple) else f
            self.small = track_font("normal")
            self.bold = track_font("bold")
            self.track_scale = None
            self.width, self.hover, self.offset = 0, None, 0
            self.short, self.chips = [], []
            self.canvas = tk.Canvas(head, bg=WHITE, height=85, width=1, highlightthickness=0)
            self.canvas.pack(fill="x")
            self.canvas.bind("<Configure>", self.draw)
            # An explicit text-size change need not change canvas width.
            binding = app.root.bind("<<ScaleChanged>>", self.draw, add="+")
            self.canvas.bind("<Destroy>", lambda e: app.root.unbind("<<ScaleChanged>>", binding))
            self.canvas.bind("<ButtonPress-1>", self.press)
            self.canvas.bind("<ButtonRelease-1>", self.release)
            self.canvas.bind("<Motion>", self.point)
            self.canvas.bind("<Leave>", lambda e: self.preview(None))
            self.canvas.bind("<Escape>", self.cancel)
            self.canvas.bind("<FocusOut>", self.cancel)
            self.canvas.bind("<Alt-Left>", lambda e: self.move(self.index - 1))
            self.canvas.bind("<Alt-Right>", lambda e: self.move(self.index + 1))
            label(head, T("拖曳可排序。估時不含切閥、通訊、到位與人工確認。",
                          "Drag to reorder. Estimates exclude valve changes, communication, position checks and manual holds."),
                  9, MUTED, wraplength=735).pack(anchor="w")
        else:
            self.canvas = self.overview = None
        add = row(box, pady=(0, 9))
        self.section = label(add, T("實驗步驟", "Steps") if self.steps else T("範例流程", "Examples"),
                             12, INK, True)
        self.section.pack(side="left", padx=(0, 9))
        insert = button(add, T("＋ 新增步驟 ▾", "+ Add step ▾"), self.choose_step)
        insert.pack(side="right", padx=(6,0))
        self.import_button = button(add, T("匯入範例流程", "Import example"), self.templates,
                                    "normal" if self.steps else "primary")
        self.import_button.pack(side="right")

        table = row(box, pady=0)
        cols = [("#", 48), (T("動作", "Action"), 115), (T("路徑／說明", "Route / note"), 165),
                (T("體積 (µL)", "Volume (µL)"), 158), (T("排液 (µL/min)", "Out (µL/min)"), 132),
                (T("時間", "Duration"), 98)]
        # Constrain the initial request so high DPI does not push the main
        # review button beyond the viewport. Columns expand with the table.
        tree = self.tree = ttk.Treeview(table, columns=[str(i) for i in range(len(cols))],
                                        show="headings", selectmode="browse", height=min(8, max(3, len(self.steps))))
        scroll = ttk.Scrollbar(table, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        tree.pack(fill="both", expand=True)
        for i, (title, width) in enumerate(cols):
            tree.heading(str(i), text=title, anchor="w")
            tree.column(str(i), width=width, minwidth=35, stretch=i != 0)
        def fit_headers(event=None):
            # Preserve the step, route and quantity on narrow or zoomed screens.
            # Rate and time remain in the selected row's readout if omitted.
            scale = scale_of(tree)
            width = tree.winfo_width() / scale
            compact = width < 720
            columns = 4 if width < 510 else 5 if width < 605 else 6
            key = (compact, columns, scale)
            if key == getattr(self, "_table_layout", None):
                return
            self._table_layout = key
            short = ("#", T("動作", "Action"), T("路徑", "Route"), "µL", T("排 µL/min","Out µL/min"), T("時間", "Time"))
            widths = [43, 96, 118, 153, 86, 89]
            tree.configure(displaycolumns=tuple(str(i) for i in range(columns)))
            for i, (title, base) in enumerate(cols):
                tree.heading(str(i), text=short[i] if compact else title)
                tree.column(str(i), width=round((widths[i] if compact else base)*scale))
            if getattr(self,"_columns",6) != columns and hasattr(self,"fields"):
                self._columns = columns
                self.select()
            self._columns = columns
        self.fit_headers = fit_headers
        tree.bind("<Configure>", fit_headers)
        font_event = app.root.bind("<<ScaleChanged>>", fit_headers, add="+")
        tree.bind("<Destroy>", lambda e: app.root.unbind("<<ScaleChanged>>", font_event))
        for i, step in enumerate(self.steps):
            kind = step["type"]
            duration = self.durations[step["id"]]
            time = T("待確認", "Manual") if kind == "checkpoint" else time_label(duration) if plan else "—"
            route, amount, rate = describe(step, T)
            if (kind == "infuse" and not step["transitionUl"]) or (kind in ("wash","chip_rinse") and step["cycles"] == 1):
                amount = fmt(step["volumeUl"])
            tree.insert("", "end", iid=f"s{i}", values=(f"{i+1:02}", self.names[kind], route, amount, rate, time),
                        tags=("rate_error",) if i+1 in self.rate_errors else ("alternate",) if i % 2 else ())
        tree.tag_configure("rate_error", foreground=AMBER, background=TINTS["checkpoint"])
        tree.tag_configure("alternate", background="#F6F9FC")
        tree.bind("<<TreeviewSelect>>", self.select)
        tree.bind("<Double-Button-1>", lambda e: self.edit() if tree.identify_row(e.y) else None)
        tree.bind("<Return>", lambda e: self.edit())
        tree.bind("<ButtonPress-1>", self.press)
        tree.bind("<ButtonRelease-1>", self.release)
        tree.bind("<Alt-Up>", lambda e: self.move(self.index - 1))
        tree.bind("<Alt-Down>", lambda e: self.move(self.index + 1))
        # Keep selection, safety notices and the edit button together. Secondary
        # controls are ordinary keyboard-accessible buttons in a disclosure.
        self.inspector = panel = tk.Frame(box, bg="#F3F7FA", padx=12, pady=10)
        panel.columnconfigure(0, weight=1)
        self.kind = label(panel, "", 11, INK, True)
        self.kind.grid(row=0, column=0, sticky="w")
        self.fields = tk.Frame(panel, bg=panel.cget("bg"))
        self.fields.grid(row=1, column=0, sticky="ew", pady=(3,0))
        self.details = label(panel, "", 10, MUTED, wraplength=730)
        self.details.grid(row=2, column=0, columnspan=2, sticky="w", pady=(5,0))
        command = tk.Frame(panel, bg=panel.cget("bg"))
        self.edit_btn = button(command, T("編輯步驟參數", "Edit parameters"), self.edit)
        self.edit_btn.pack(side="left")
        self.ops = tk.Frame(panel, bg=panel.cget("bg"))
        self.more = button(command, "", self.toggle_ops, "flat")
        self.more.pack(side="left",padx=(6,0))
        self.tools = []
        for title, action in ((T("上移", "Move up"), lambda: self.move(self.index - 1)),
                              (T("下移", "Move down"), lambda: self.move(self.index + 1)),
                              (T("複製", "Duplicate"), lambda: self.modify("duplicate")),
                              (T("刪除", "Delete"), self.remove)):
            self.tools.append(button(self.ops, title, action, width=-3))
        self.rest_btn = button(self.ops, T("插入休息", "Insert rest"), self.insert_rest, width=-4)
        self.show_ops(False)
        self.controls = command
        self.overview_btn = None
        if self.steps:
            panel.pack(fill="x", pady=(10, 0))
            self.fit_selected()
            panel.bind("<Configure>", self.fit_selected)
            if self.overview is not None:
                self.overview_btn = button(box, "", self.toggle_overview, "flat")
                self.overview_btn.pack(anchor="w", pady=(9,0))
                self.show_overview(getattr(app, "timeline_experiment065", None) == self.timeline_key)
        else:
            app.timeline_experiment065 = None
            table.pack_forget()
            self.example_list(box)
        if self.index >= 0:
            self.focus(self.index)
        self.select()

    def fit_selected(self, event=None):
        # Only reflow the same widgets, preserving selection and focus.
        panel = self.inspector
        measured = panel.winfo_width() if event is None else event.width
        available = max(245, measured - 36)
        wide = available >= self.controls.winfo_reqwidth()+round(285*scale_of(panel))
        room = max(180, available - (self.controls.winfo_reqwidth()+15 if wide else 0))
        buttons = [*self.tools[:3], self.rest_btn, self.tools[-1]]
        columns = 5 if sum(w.winfo_reqwidth()+6 for w in buttons) <= available else 3
        layout = (wide,room,columns,available)
        if layout == getattr(self, "_selection_layout", None):
            return
        self._selection_layout = layout
        self.controls.grid(row=0 if wide else 3, column=1 if wide else 0,
                           rowspan=2 if wide else 1, sticky="e" if wide else "w",
                           pady=0 if wide else (9,0))
        for i, control in enumerate(buttons):
            control.grid(row=i//columns, column=i%columns, sticky="w", padx=(0,6), pady=(5,0))
        self.wrap_fields(room)
        self.details.configure(wraplength=available)

    def wrap_fields(self, room):
        for line in self.fields.winfo_children():
            line.configure(wraplength=max(78,(room-36)//2) if getattr(line,"route_name",False) else room)

    def show_ops(self, expanded):
        self.more.configure(text=self.T("收合操作  −", "Less  −") if expanded else
                            self.T("步驟操作  ＋", "Step actions  +"))
        if expanded:
            self.ops.grid(row=4, column=0, columnspan=2, sticky="w", pady=(5,0))
        else:
            self.ops.grid_remove()

    def toggle_ops(self):
        self.show_ops(not self.ops.winfo_manager())

    def show_overview(self, expanded):
        if not self.overview_btn:
            return
        self.app.timeline_experiment065 = self.timeline_key if expanded else None
        self.overview_btn.configure(text=self.T("時間軸與用量  −", "Timeline & volumes  −") if expanded else
                                     self.T("時間軸與用量  ＋", "Timeline & volumes  +"))
        if expanded:
            self.overview.pack(fill="x",pady=(4,2))
        else:
            self.cancel()
            self.overview.pack_forget()

    def toggle_overview(self):
        self.show_overview(not self.overview.winfo_manager())

    def draw(self, event=None):
        c = self.canvas
        if c is None:
            return
        w = c.winfo_width()
        size = (self.small.metrics("linespace"), self.bold.metrics("linespace"), scale_of(c))
        if w < 100 or (self.width == w and self.track_scale == size):
            return
        self.track_scale = size
        self.track_y = size[0] + 11
        self.track_end = self.track_y + max(36, size[1] + 12)
        self.line_height = size[0] + 8
        self.width, self.drag, self.hover = w, None, None
        c.delete("all")
        self.spans.clear()
        self.times, self.short = [], []
        top, bottom = self.track_y, self.track_end
        total = sum(self.durations.values())
        if total:
            for i in range(5):
                x = min(max(1, w*i/4), w-1)
                caption = time_label(total*i/4) if total < 4 else clock(total*i/4)
                c.create_text(x, 2, text=caption, font=self.small, fill=MUTED,
                              anchor="nw" if i == 0 else "ne" if i == 4 else "n",
                              tags="timeline-ruler")
                c.create_line(x, top-7, x, top-1, fill=MUTED)
        else:
            c.create_text(0, 2, text=self.T("等待人工確認，不計時", "Manual checkpoints · no timed steps"),
                          font=self.small, fill=MUTED, anchor="nw")
        elapsed = 0
        for i, step in enumerate(self.steps):
            d = self.durations[step["id"]]
            self.times.append(elapsed)
            x = w*elapsed/total if total else w*i/len(self.steps)
            elapsed += d
            end = w*elapsed/total if total else w*(i+1)/len(self.steps)
            self.spans.append((x, end))
            kind = step["type"]
            if d == 0 or end-x < 40:
                self.short.append(i)
            if total and d == 0:
                continue
            c.create_rectangle(x, top, max(x+1, end-3), bottom, fill=TINTS[kind],
                               outline="", tags="timeline-segment")
            if end-x >= 12:
                c.create_rectangle(x, top, x+4, bottom, fill=COLORS[kind], outline="")
            if end-x >= 25:
                title = f"{i+1:02}   {self.names[kind]}"
                route = describe(step, self.T)[0] if kind in TRANSFERS else ""
                detail = f"{title}    {route}    {time_label(d)}" if d else title
                for text in (detail, title, str(i+1)):
                    if self.bold.measure(text) + 10 < end-x:
                        c.create_text((x+end)/2, (top+bottom)/2, text=text, font=self.bold, fill=INK)
                        break
        for i in self.short:
            if self.steps[i]["type"] == "checkpoint":
                x = min(max(self.spans[i][0], 7), w-7)
                c.create_polygon(x, top-7, x+7, top, x, top+7, x-7, top,
                                 fill=COLORS["checkpoint"], outline=WHITE, tags="timeline-gate")
        self.preview_y = bottom+7
        self.chip_y = self.preview_y+self.line_height
        height = self.chip_y + (self.line_height + 4 if self.short else 0)
        c.configure(height=height)
        self.mark_selection()

    def mark_selection(self):
        """Keep the proportional track unchanged on selection or mouse motion."""
        if not self.spans:
            return
        c = self.canvas
        c.delete("selection")
        x, end = self.spans[self.index]
        x = min(x, self.width-4)
        c.create_line(x, self.track_end+4, max(x+4, end-1), self.track_end+4,
                      fill=COLORS[self.steps[self.index]["type"]], width=3, tags="selection")
        if self.short:
            self.shortcuts()
        self.preview(self.hover, force=True)

    def shortcuts(self, shift=0):
        """Bound compact buttons to a single row, including consecutive checkpoints."""
        c = self.canvas
        c.delete("shortcuts")
        self.chips.clear()
        gap = max(self.bold.measure("000   " + caption) for caption in self.names.values()) + 26
        page = max(1, (self.width-78)//gap)
        if shift:
            self.offset += shift*page
        elif self.index in self.short:
            self.offset = self.short.index(self.index)//page*page
        self.offset = max(0, min(self.offset, (len(self.short)-1)//page*page))
        visible = self.short[self.offset:self.offset+page]
        y, h = self.chip_y, self.line_height
        for j, i in enumerate(visible):
            x = j*gap
            kind = self.steps[i]["type"]
            color = COLORS[kind]
            self.chips.append((x, x+gap-6, i))
            c.create_rectangle(x+1, y+1, x+gap-6, y+h-1, outline=color,
                               fill=color if i == self.index else WHITE, tags=("shortcuts", "timeline-short"))
            c.create_text(x+gap/2-3, y+h/2, text=f"{i+1:02}   {self.names[kind]}", font=self.bold,
                          fill=WHITE if i == self.index else color, tags="shortcuts")
        for direction, x, enabled, icon in ((-1, self.width-72, self.offset>0, "‹"),
                                             (1, self.width-36, self.offset+page<len(self.short), "›")):
            if enabled:
                self.chips.append((x, x+34, direction-2))
                c.create_rectangle(x, y, x+34, y+h, fill="#edf3fa", outline="", tags="shortcuts")
                c.create_text(x+17, y+h/2, text=icon, fill=BLUE, font=self.bold, tags="shortcuts")

    def preview(self, i, force=False):
        c = self.canvas
        if not self.spans or (i == self.hover and not force):
            return
        self.hover = i
        c.configure(cursor="hand2" if i is not None else "")
        c.delete("timeline-preview")
        c.delete("timeline-drop")
        dragging = self.drag is not None and self.moving
        if dragging:
            if i is None or i < 0 or i == self.drag:
                caption = self.T("放開以保留原順序", "Release to keep the current order")
            else:
                boundary = self.spans[i][int(i > self.drag)]
                x = min(max(boundary, 2), self.width-2)
                c.create_line(x, self.track_y-6, x, self.track_end+6, fill="#f9ae35",
                              width=4, tags="timeline-drop")
                caption = self.T(f"將步驟 {self.drag+1} 移到第 {i+1} 位",
                                 f"Move step {self.drag+1} to position {i+1}")
        else:
            i = self.index if i is None or i < 0 else i
            step = self.steps[i]
            start, d = self.times[i], self.durations[step["id"]]
            route = " ".join(describe(step, self.T)[0].split())
            route = route if len(route) <= 16 else route[:15] + "…"
            span = self.T("等待人工確認", "Until confirmed") if not d else (
                f"– {time_label(start+d)}    ({time_label(d)})")
            caption = f"{i+1:02}   {self.names[step['type']]}    {route}    ·    {time_label(start)}  {span}"
        c.create_text(1, self.preview_y+2, text=caption, font=self.small, fill=INK,
                      anchor="nw", tags="timeline-preview")

    def hit(self, event):
        if event.widget is self.tree:
            item = self.tree.identify_row(event.y)
            return int(item[1:]) if item else None
        if not self.spans or not 0 <= event.x < self.width:
            return None
        if self.chip_y <= event.y < self.chip_y+self.line_height:
            return next((i for x, end, i in self.chips if x <= event.x <= end), None)
        if abs(event.y-self.track_y) <= 8:
            for i in self.short:
                if self.steps[i]["type"] == "checkpoint" and abs(event.x-self.spans[i][0]) <= 8:
                    return i
        if self.track_y <= event.y <= self.track_end:
            return next((i for i, (x, end) in enumerate(self.spans) if x <= event.x < end), None)

    def cancel(self, event=None):
        if self.drag is not None and self.drag_widget is self.canvas:
            self.drag = None
            self.preview(None, force=True)

    def point(self, event):
        if self.drag is not None and not self.moving and abs(event.x-self.origin) >= 6:
            self.moving = True
            self.preview(self.hit(event), force=True)
        else:
            self.preview(self.hit(event))

    def press(self, event):
        if self.app.busy():
            return
        self.drag_widget = event.widget
        self.drag, self.moving, self.origin = self.hit(event), False, event.x
        if self.drag is not None and event.widget is self.canvas:
            if self.drag < 0:
                shift, self.drag = self.drag+2, None
                self.shortcuts(shift)
                self.preview(None, force=True)
                return
            self.canvas.focus_set()
            self.focus(self.drag)

    def release(self, event):
        source, self.drag = self.drag, None
        if source is None:
            return
        dest = self.hit(event)
        if event.widget is self.canvas:
            self.preview(dest, force=True)
            if not self.moving and abs(event.x-self.origin) < 6:
                return
        if dest is not None and dest >= 0 and source != dest and not self.app.busy():
            self.index = source
            self.move(dest)
            return "break"

    def focus(self, index):
        key = f"s{index}"
        self.tree.selection_set(key)
        self.tree.focus(key)
        self.tree.see(key)

    def select(self, event=None):
        selection = self.tree.selection()
        if selection:
            self.index = int(selection[0][1:])
        i = self.index
        for tool, allowed in zip(self.tools, (i > 0, 0 <= i < len(self.steps) - 1, i >= 0, i >= 0)):
            tool.config(state="normal" if allowed else "disabled")
        T = self.T
        for field in self.fields.winfo_children():
            field.destroy()
        self.edit_btn.configure(state="normal" if i >= 0 else "disabled")
        self.more.configure(state="normal" if i >= 0 else "disabled")
        self.rest_btn.configure(state="normal" if 0 <= i < len(self.steps) < 500 else "disabled")
        if i < 0:
            self.kind.config(text=T("步驟參數", "Parameters"))
            self.details.config(text=T("請新增步驟或選用範本。", "Add a step or choose a template."))
            return
        step = self.steps[i]
        kind = step["type"]
        self.kind.config(text=T(f"第 {i+1} 步",f"Step {i+1}")+"    ·    "+self.names[kind], fg=COLORS[kind])
        self.app.selected_step_id = step["id"]
        names = {p["id"]: p["name"] for p in self.project["ports"]}
        port = lambda n: f"P{n} · {names.get(n, '—')}"
        text, color = step.get("label", ""), MUTED
        lines = []
        if kind in TRANSFERS:
            wash = kind in ("wash", "chip_rinse")
            source = step["washPort" if wash else "sourcePort"]
            dest = step["wastePort" if kind == "wash" else "chipPort"]
            for col, endpoint in enumerate((port(source), "→", port(dest))):
                cell = label(self.fields, endpoint, 10, MUTED if col == 1 else INK)
                cell.route_name = col != 1
                cell.grid(row=0, column=col, sticky="nw", padx=6 if col == 1 else 0)
            columns = getattr(self, "_columns", 6)
            compact = []
            intake, output = step["aspirateFlowUlMin"], step["flowUlMin"]
            if intake != output:
                compact.append(T("抽液 ", "Draw ")+rate_label(intake)+T("  /  排液 ", "  /  Deliver ")
                               +rate_label(output)+" µL/min")
            elif columns < 5:
                compact.append(rate_label(output)+" µL/min")
            if columns < 6 and self.durations[step["id"]]:
                compact.append(time_label(self.durations[step["id"]]))
            if compact:
                lines.append("    ·    ".join(compact))
            if kind == "chip_rinse":
                text = T("清洗液流經晶片。請將晶片出口另接廢液容器，確認流路暢通。",
                         "Route the chip outlet to a separate waste container. Check that the rinse can flow freely.")
                color = AMBER
            elif wash:
                text = T("清洗液排往廢液，不經晶片入口。", "Wash drains to waste and bypasses the chip inlet.")
            else:
                if step["transitionUl"]:
                    total = fmt(step["volumeUl"] + step["transitionUl"])
                    text = T(f"含置換共 {total} µL。", f"Stroke including offset is {total} µL.")
                if step["conditioningCycles"]:
                    text += T(" 預洗 ", " Condition ") + f"{fmt(step['conditioningUl'])} µL × {step['conditioningCycles']} → P{step['wastePort']}"
            if i+1 in self.rate_errors:
                color = AMBER
                text += T("\n請核對排液流率及進階參數中的吸液流率。", "\nReview delivery and the aspiration rate in Advanced.")
        elif kind == "wait":
            lines.append(time_label(step["durationSec"]))
            text += T("。暫停抽排，流路未密封，請留意殘流。",
                      ". Pumping paused. The path stays open. Check for residual flow.")
            if step["label"] in ("幫浦休息", "Pump rest"):
                text += T("休息不保證馬達降溫。", " Rest does not guarantee motor cooling.")
        elif kind == "checkpoint":
            lines.append(T("操作者確認後繼續", "Continue after operator confirmation"))
        room = getattr(self, "_selection_layout", (False,360))[1]
        # One route across the row on larger screens, otherwise wrap each
        # endpoint. Keep both names visible even with long custom port labels.
        for j, line in enumerate(lines, 1):
            label(self.fields, line, 10, INK).grid(row=j,column=0,columnspan=3,sticky="w")
        self.wrap_fields(room)
        text = text.strip()
        self.details.configure(text=text, foreground=color)
        if text:
            self.details.grid()
        else:
            self.details.grid_remove()
        self.mark_selection()

    def apply(self, draft, index, dialog=None):
        if self.app.busy() or self.app.project is not self.project:
            return
        try:
            model.validate(draft, allow_empty=True)
        except ValueError as exc:
            messagebox.showerror(self.T("核對流程", "Review protocol"), str(exc), parent=dialog or self.app.root)
            return
        if dialog:
            dialog.destroy()
        self.app.selected_step_id = draft["steps"][index]["id"] if draft["steps"] else None
        self.app.commit(draft)

    def modify(self, operation, value=None, dialog=None):
        project, index = change_step(self.project, self.index, operation, value)
        self.apply(project, index, dialog)

    def move(self, dest):
        if 0 <= dest < len(self.steps) and self.index != dest:
            self.modify("move", dest)
        return "break"

    def remove(self):
        if messagebox.askyesno(self.T("刪除步驟", "Delete step"),
                                self.T("確定刪除所選步驟？", "Delete the selected step?"), parent=self.app.root):
            self.modify("delete")

    def insert_rest(self):
        """Insert a monitored wait only at the selected step boundary."""
        app, T, index = self.app, self.T, self.index
        if (app.busy() or app.project is not self.project
                or not 0 <= index < len(self.steps) < 500):
            return
        snapshot = deepcopy(self.steps)
        selected = snapshot[index]
        route = " ".join(describe(selected, T)[0].split())
        if len(route) > 40:
            route = route[:39] + "…"
        title = T("插入休息", "Insert rest")
        win = popup(app, title)
        wrap = min(win.winfo_screenwidth() - 90, round(420 * scale_of(win)))
        label(win, T(f"第 {index+1} 步完成後休息", f"Rest after step {index+1}"),
              11, TEAL, True, wraplength=wrap).pack(anchor="w")
        label(win, f"{self.names[selected['type']]}  ·  {route}", 10, MUTED,
              wraplength=wrap).pack(anchor="w", pady=(0, 10))
        label(win, T("休息時間（秒）", "Rest duration (s)")).pack(anchor="w")
        seconds = entry(win, width=20)
        seconds.pack(fill="x", pady=(3, 7))
        label(win, T("幫浦暫停抽排，程式仍會核對設備。閥位不變，流路未密封，請留意殘流。"
                     "休息會延長實驗時間，無法保證馬達降溫。",
                     "Pumping pauses while device checks continue. The valve stays in place and the path remains open. "
                     "Check for residual flow. Rest extends the protocol and does not guarantee motor cooling."),
              9, AMBER, wraplength=wrap).pack(anchor="w", pady=(0, 6))

        def save():
            if (app.busy() or app.project is not self.project or self.index != index
                    or self.project["steps"] != snapshot or getattr(app, "page", self) is not self):
                win.destroy()
                messagebox.showwarning(title, T("未插入休息。請重新選取步驟。",
                                               "No rest inserted. Select the step again."), parent=app.root)
                return
            try:
                duration = _num(seconds)
                if not 0 < duration <= 604800:
                    raise ValueError
            except ValueError:
                messagebox.showerror(title, T("請輸入大於 0 且不超過 604800 的秒數。",
                                              "Enter more than 0 and at most 604800 seconds."), parent=win)
                seconds.focus_set()
                return
            rest = dict(id=uuid4().hex, type="wait", label=T("幫浦休息", "Pump rest"), durationSec=duration)
            self.modify("insert", rest, win)

        actions = row(win)
        button(actions, T("插入", "Insert"), save, "primary").pack(side="right")
        button(actions, T("取消", "Cancel"), win.destroy).pack(side="right", padx=8)
        show(win, app)
        seconds.focus_set()

    def choose_step(self):
        if self.app.busy() or self.project is not self.app.project:
            return
        T = self.T
        win = popup(self.app, T("新增步驟", "Add step"))
        body = _form(win)

        def choose(kind):
            win.destroy()
            if self.project is self.app.project:
                self.edit(kind)

        for kind in TRANSFERS:
            line = row(body, pady=(0, 7))
            blocked = kind == "chip_rinse" and not _has_ports(self.project, {1: "chip", 7: "wash"})
            choose_this = lambda event=None, k=kind: choose(k)
            button(line, self.names[kind], choose_this, width=11,
                   state="disabled" if blocked else "normal").pack(side="left", fill="y", padx=(0, 8))
            if blocked:
                label(line, T("需設定 P7 清洗液孔及 P1 晶片入口。",
                              "Requires P7 wash and P1 chip inlet."), 9, AMBER,
                      wraplength=int(body.wrap*.63)).pack(anchor="w")
                continue
            path = diagram(line, self.project, example(self.project, kind, T), T, compact=True)
            path.configure(cursor="hand2")
            path.pack(side="left", expand=True, fill="x")
            path.bind("<ButtonRelease-1>", choose_this)
        more = row(body, pady=(3, 0))
        for kind in ("wait", "checkpoint"):
            button(more, self.names[kind], lambda k=kind: choose(k)).pack(
                side="left", fill="x", expand=True, padx=3)
        button(win, T("取消", "Cancel"), win.destroy, "flat").pack(anchor="e", pady=(8, 0))
        win.update_idletasks()
        body.fit()
        show(win, self.app)

    def edit(self, kind=None):
        if self.app.busy() or (kind is None and self.index < 0):
            return
        T = self.T
        step = example(self.project, kind, T) if kind else deepcopy(self.steps[self.index])
        typ = step["type"]
        title = T("新增", "Add") if kind else T("編輯", "Edit")
        win = popup(self.app, f"{title}  ·  {self.names[typ]}")
        fields, choices = {}, {}
        captions = {
            "sourcePort": T("來源孔", "Source"),
            "chipPort": T("晶片入口", "Chip inlet"),
            "washPort": T("清洗液孔", "Wash port"),
            "wastePort": T("廢液孔", "Waste port"),
            "volumeUl": T("晶片新液量 (µL)", "Chip target (µL)") if typ == "infuse" else T("每次清洗量 (µL)", "Wash per cycle (µL)"),
            "transitionUl": T("前段置換量 (µL)", "Displacement (µL)"),
            "flowUlMin": T("排液流率 (µL/min)", "Delivery (µL/min)"),
            "aspirateFlowUlMin": T("吸液流率 (µL/min)", "Aspiration (µL/min)"),
            "conditioningUl": T("每次預洗量 (µL)", "Conditioning (µL)"),
            "conditioningCycles": T("預洗次數", "Conditioning cycles"),
            "cycles": T("清洗次數", "Wash cycles"),
            "durationSec": T("等待時間 (s)", "Duration (s)"),
            "label": T("步驟說明", "Instruction")
        }
        transfer = typ in TRANSFERS
        body = _form(win) if transfer else win
        wrap = body.wrap if transfer else 435
        main = row(body)
        optional = tk.Frame(body, bg=WHITE)
        advanced = [k for k in ADVANCED.get(typ, ()) if k not in RATE_KEYS]
        basic = [k for k in FIELDS[typ] if k not in advanced and k not in RATE_KEYS]
        for grid in (main, optional):
            grid.columnconfigure(0, weight=1)
            if transfer:
                grid.columnconfigure(1, weight=1)
        for key in basic + list(advanced):
            grid = optional if key in advanced else main
            index = (advanced if key in advanced else basic).index(key)
            r, col = divmod(index, 2) if typ in TRANSFERS else (index, 0)
            span = 2 if typ == "infuse" and key == "volumeUl" else 1
            label(grid, captions[key], 9, MUTED).grid(row=2*r, column=col, columnspan=span, sticky="w", padx=5)
            if key in PORT_ROLES:
                ports = [p for p in self.project["ports"] if p["role"] == PORT_ROLES[key]]
                if typ == "chip_rinse":
                    ports = [p for p in ports if p["id"] == (7 if key == "washPort" else 1)]
                choices[key] = {f"P{p['id']} · {p['name']}": p["id"] for p in ports}
                value = next((k for k, n in choices[key].items() if n == step.get(key)), "")
                control = combo(grid, list(choices[key]), value, width=14)
            else:
                control = entry(grid, step.get(key, 1), width=14 if transfer else 45)
            fields[key] = control
            control.grid(row=2*r + 1, column=col, columnspan=span, sticky="ew", padx=5, pady=(0, 6))
        editing = False
        if transfer:
            allowed = model.rates_for(self.project)
            rates = row(body, pady=0)
            for col, key in enumerate(RATE_KEYS):
                rates.columnconfigure(col, weight=1, uniform="rates")
                label(rates, captions[key], 9, TEAL if not col else BLUE, True).grid(
                    row=0, column=col, sticky="w", padx=5)
                fields[key] = combo(rates, ["60", "120"], rate_label(step[key]), width=14)
                fields[key].grid(row=1, column=col, sticky="ew", padx=5, pady=(0, 3))
            hint = label(body, "", 9, MUTED, wraplength=wrap)
            hint.pack(anchor="w", padx=4)
            collapsed = T("進階參數  ＋", "Advanced  +")
            warned = {}

            def rate_info(event=None):
                for key in RATE_KEYS:
                    raw = fields[key].get().strip()
                    if warned.get(key) != raw:
                        warned.pop(key, None)
                    if _parse_rate(raw, allowed) is None:
                        hint.config(text=captions[key]+"  ·  "+_rate_hint(T, allowed), fg=AMBER)
                        return
                hint.config(text=_rate_hint(T, allowed), fg=MUTED)

            def check_rate(key, focus=True):
                field = fields[key]
                raw = field.get().strip()
                rate_info()
                if _parse_rate(raw, allowed) is not None:
                    return True
                if warned.get(key) != raw:
                    warned[key] = raw
                    shown = raw[:32] + ("…" if len(raw) > 32 else "") if raw else T("空白", "blank")
                    messagebox.showwarning(captions[key],
                        T(f"輸入的流率「{shown}」無法使用。", f"The rate “{shown}” is unavailable. ")
                        + _rate_hint(T, allowed), parent=win)
                if focus:
                    field.focus_set()
                    if editing:
                        field.selection_range(0, "end")
                return False

            def on_leave(key):
                # Selecting from the drop-down temporarily moves focus outside
                # the form. Do not race the selection or intercept cancellation.
                if not win.winfo_exists():
                    return
                focus = str(win.tk.call("focus"))
                current = str(fields[key])
                if (focus.startswith(str(win)+".") and focus != current and
                        not focus.startswith(current+".") and focus != str(cancel)):
                    check_rate(key, False)

            def on_return(key):
                check_rate(key)
                return "break"

            def toggle_extra():
                nonlocal editing
                if editing and not all(check_rate(key) for key in RATE_KEYS):
                    return
                editing = not editing
                if advanced:
                    (main if editing else optional).pack_forget()
                    (optional if editing else main).pack(fill="x", before=rates, pady=4)
                for key in RATE_KEYS:
                    fields[key].configure(state="normal" if editing else "readonly")
                toggle.configure(text=T("返回基本參數", "Back to basic") if editing else collapsed)
                rate_info()
                show(win, self.app)

            for key in RATE_KEYS:
                field = fields[key]
                field.bind("<KeyRelease>", rate_info)
                field.bind("<<ComboboxSelected>>", rate_info)
                field.bind("<Return>", lambda e, k=key: on_return(k))
                field.bind("<FocusOut>", lambda e, k=key: self.app.root.after_idle(lambda: on_leave(k)))
            rate_info()

            def preview_rate():
                # Copy a single stroke, never rate controls or the project.
                # An invalid draft opens with an empty input, not a default dose.
                try:
                    v = _num(fields["volumeUl"])
                    offset = _num(fields["transitionUl"]) if typ == "infuse" else 0
                    volume = v + offset if type(v) is type(offset) is int and v > 0 else None
                except ValueError:
                    volume = None
                open_preview(win, T, volume)

            links = row(body, pady=0)
            toggle = button(links, collapsed, toggle_extra, "flat")
            toggle.pack(side="left")
            button(links, T("流率換算預覽", "Rate calculator"), preview_rate).pack(side="right")
        note = {
            "infuse": T("新液量加置換量須在單次行程內。", "Dose and displacement must fit one stroke."),
            "wash": T("清洗液排向廢液孔，無法清除晶片入口管內殘液。", "Wash drains to waste and bypasses the chip inlet."),
            "chip_rinse": T("P7 清洗液經 P1 流入晶片。請確認晶片出口另接廢液容器，並核對管路置換量及晶片耐受流率。",
                            "Wash buffer from P7 enters the chip via P1. Route the chip outlet to waste. Verify line displacement and the chip flow limit."),
            "checkpoint": T("需由操作者確認後才會繼續。", "Requires operator confirmation to continue."),
            "wait": T("維持目前閥位並暫停抽排。流路未密封，請留意壓差及殘流。等待不保證馬達降溫。",
                      "Pumping pauses with the valve unchanged. Check for residual flow through the open path. "
                      "Waiting does not guarantee motor cooling.")
        }
        if typ == "infuse":
            summary = label(body, "", 10, TEAL, True, wraplength=wrap)
            summary.pack(anchor="w", pady=(3,1))
            def travel(*args):
                try:
                    offset = _num(fields["transitionUl"])
                    total = _num(fields["volumeUl"]) + offset
                    conditioning = _num(fields["conditioningCycles"])
                    summary.config(text=T(f"置換 {fmt(offset)} µL  ·  單次行程 {fmt(total)} µL  ·  預洗 {fmt(conditioning)} 次",
                                          f"Offset {fmt(offset)} µL  ·  Stroke {fmt(total)} µL  ·  Conditioning × {fmt(conditioning)}"))
                except ValueError:
                    summary.config(text=T("請核對體積與預洗次數。", "Check volume and conditioning cycles."))
            for key in ("transitionUl", "volumeUl", "conditioningCycles"):
                fields[key].bind("<KeyRelease>", travel)
            travel()
        if transfer:
            preview = diagram(body, self.project, step, T, fields, choices)
            preview.pack(fill="x", before=main, pady=(0,4))
        label(body, note[typ], 9, AMBER if typ in ("infuse", "chip_rinse") else MUTED, wraplength=wrap).pack(anchor="w", pady=4)

        def save():
            edited = deepcopy(step)
            if transfer and not all(check_rate(key) for key in RATE_KEYS):
                return
            for key, field in fields.items():
                text = field.get().strip()
                if key in RATE_KEYS:
                    if text != rate_label(step[key]):
                        edited[key] = _parse_rate(text, allowed)
                elif key in choices:
                    edited[key] = choices[key].get(text)
                elif key == "label":
                    edited[key] = text
                else:
                    try:
                        edited[key] = _num(field)
                    except ValueError:
                        if advanced and ((key in advanced) != editing):
                            toggle_extra()
                        messagebox.showerror(captions[key], T("請輸入有效數值。", "Enter a finite number."), parent=win)
                        field.focus_set()
                        return
            self.modify("insert" if kind else "edit", edited, win)

        actions = row(win)
        button(actions, T("套用", "Apply"), save, "primary").pack(side="right")
        cancel = button(actions, T("取消", "Cancel"), win.destroy)
        cancel.pack(side="right", padx=8)
        if transfer:
            win.update_idletasks()
            body.fit()
        show(win, self.app)

    def new_blank(self):
        if self.app.busy() or self.app.project is not self.project:
            return
        T = self.T
        if messagebox.askyesno(T("空白新實驗", "New blank experiment"),
                               T("建立新實驗編號並清空目前步驟、晶片編號、備註及備液紀錄？\n將保留操作者、孔位及設備設定。",
                                 "Create a new experiment ID and clear the steps, chip ID, notes and inventory?\nThe operator, ports and hardware settings will be retained."),
                               default="no", parent=self.app.root):
            self.apply(blank_project(self.project, T), -1)

    def metadata(self):
        if self.app.busy():
            return
        T = self.T
        win = popup(self.app, T("實驗資料", "Experiment"))
        exp = self.project.get("experiment") or fresh_experiment()
        fields = {}
        for key, name in (("name", T("流程名稱", "Protocol")), ("id", T("實驗編號", "Experiment ID")),
                          ("chipId", T("晶片編號", "Chip ID")), ("operator", T("操作者", "Operator"))):
            line = row(win)
            label(line, name, 10, MUTED, width=14).pack(side="left")
            if key == "operator":
                fields[key] = combo(line, getattr(self.app, "operators060", []), exp[key], width=34, editable=True)
            else:
                fields[key] = entry(line, self.project["name"] if key == "name" else exp[key], width=34)
            fields[key].pack(side="right", expand=True, fill="x")
        label(win, T("備註", "Notes"), 10, MUTED).pack(anchor="w")
        notes = tk.Text(win, height=4, width=51, font=scaled_font(win, (FONT, 10)), wrap="word",
                        relief="flat", highlightbackground=LINE, highlightthickness=1)
        notes.insert("1.0", exp["notes"])
        notes.pack(fill="x")

        def save(new=False):
            draft = deepcopy(self.project)
            values = {k: field.get().strip() for k, field in fields.items()}
            if not model._text(values["operator"], 64) or any(c in values["operator"] for c in "\r\n\t"):
                messagebox.showerror(T("操作者", "Operator"),
                    T("請選擇或輸入操作者姓名，最多 64 字。", "Select or enter an operator name (up to 64 characters)."),
                    parent=win)
                fields["operator"].focus_set()
                return
            draft["name"] = values.pop("name")
            if new:
                if not messagebox.askyesno(T("新實驗", "New experiment"),
                        T("保留流程與操作者。產生新編號並清除晶片編號、備註與備液紀錄？",
                          "Keep the workflow and operator, create an ID and clear chip ID, notes and inventory?"), parent=win):
                    return
                draft["experiment"] = fresh_experiment(values["operator"])
                draft.pop("inventory", None)
            else:
                draft["experiment"] = dict(values, notes=notes.get("1.0", "end-1c"))
            self.apply(draft, self.index, win)

        actions = row(win)
        button(actions, T("沿用流程開新實驗", "Reuse protocol"), lambda: save(True)).pack(side="left")
        button(actions, T("套用", "Apply"), save, "primary").pack(side="right")
        button(actions, T("取消", "Cancel"), win.destroy).pack(side="right", padx=6)
        show(win, self.app)

    def example_list(self, parent):
        """One compact option per row. Preview shows actual ports before import."""
        T = self.T
        grid = row(parent, pady=(3, 2))
        grid.columnconfigure(0, weight=1)
        for i, (name, steps) in enumerate(examples(self.project, T)):
            tint = WHITE if i % 2 == 0 else "#F3F7FA"
            try:
                plan = model.plan(dict(self.project, steps=steps))
            except (KeyError, TypeError, ValueError):
                estimate = T("核對孔位及容量", "Check ports and capacity")
                color = AMBER
            else:
                estimate = time_label(plan["totalSeconds"])
                color = MUTED
            label(grid, name, 10, INK, True, wraplength=286, bg=tint, padx=10, pady=7).grid(
                  row=i, column=0, sticky="nsew")
            label(grid, estimate, 10, color, wraplength=155, bg=tint, padx=8, pady=7).grid(
                  row=i, column=1, sticky="nsew")
            button(grid, T("預覽", "Preview"), lambda index=i: self.templates(index), "flat",
                   width=-6).grid(row=i, column=2, padx=(2,0), pady=1)
        if not _has_ports(self.project, EXCHANGE_PORTS):
            label(parent, T("晶片換液範例需 P1 晶片、P2 試劑、P7 清洗液及 P8 廢液。請核對孔位功能。",
                            "Chip exchange requires P1 chip, P2 reagent, P7 wash and P8 waste. Verify port roles."),
                  9, AMBER, wraplength=700).pack(anchor="w", pady=(6, 0))
        label(parent, T("預覽及匯入都不會啟動設備。估時不含切閥、通訊、到位及人工確認。",
                        "Preview and import do not start the devices. Estimates exclude switching, communication, position checks and manual holds."),
              9, MUTED, wraplength=700).pack(anchor="w", pady=(6, 0))

    def templates(self, initial=0):
        if self.app.busy():
            return
        app, T = self.app, self.T
        win = popup(app, T("匯入範例流程", "Import example"))
        presets = examples(self.project, T)
        custom = list(app.data.get("templates", []))
        pick = combo(win, [], width=54)
        pick.pack(fill="x")
        frame = row(win, pady=8)
        preview = tk.Listbox(frame, width=64, height=5, relief="flat", bg="#f3f6fa",
                             font=scaled_font(win, (FONT, 10)), fg=INK, borderwidth=0, activestyle="none")
        sx = ttk.Scrollbar(frame, orient="horizontal", command=preview.xview)
        sy = ttk.Scrollbar(frame, orient="vertical", command=preview.yview)
        preview.configure(xscrollcommand=sx.set, yscrollcommand=sy.set)
        sx.pack(side="bottom", fill="x")
        sy.pack(side="right", fill="y")
        preview.pack(fill="both", expand=True)
        wrap = min(win.winfo_screenwidth()-90, round(490*scale_of(win)))
        note = label(win, T("只匯入步驟，保留孔位、管路與設備設定。請核對流路和用量後再啟動。",
                            "Only steps are imported. Review routes and volumes before starting."),
                     9, MUTED, wraplength=wrap)
        note.pack(anchor="w")
        caution = label(win, "", 9, AMBER, wraplength=wrap)
        caution.pack(anchor="w")
        totals = label(win, "", 10, TEAL, True, wraplength=wrap)
        totals.pack(anchor="w", pady=(5,0))

        def selected():
            i = pick.current()
            if not 0 <= i < len(presets) + len(custom):
                raise ValueError("No template selected")
            return template_steps(presets[i][1] if i < len(presets) else custom[i-len(presets)]["steps"])

        def display(event=None):
            preview.delete(0, "end")
            totals.configure(text="")
            caution.configure(text="")
            preview.xview_moveto(0)
            delete.configure(state="normal" if pick.current() >= len(presets) else "disabled")
            try:
                steps = selected()
                plan = model.plan(dict(self.project, steps=steps))
            except (KeyError, TypeError, ValueError):
                preview.insert("end", T("請檢查範本、孔位與幫浦容量是否相符。", "Check the template, port roles and capacity."))
                apply.configure(state="disabled")
                return
            for i, step in enumerate(steps):
                route, vol, rate = describe(step, T)
                detail = f"{vol} µL   ·   {rate} µL/min" if vol != "—" else ""
                if step["type"] in ("wash", "chip_rinse"):
                    detail = f"{fmt(step['volumeUl'])} µL  ×  {step['cycles']}   ·   {rate} µL/min"
                elif step["type"] == "infuse" and not step["transitionUl"]:
                    detail = f"{fmt(step['volumeUl'])} µL   ·   {rate} µL/min"
                elif step["type"] == "wait":
                    detail = fmt(step["durationSec"]) + " s"
                preview.insert("end", f"  {i+1:02}   {self.names[step['type']]}   {route}   {detail}")
            count = len(steps)
            if plan.get("totalChipRinseUl"):
                notice = T("P7 清洗液經 P1 流過晶片，晶片出口須另接廢液容器。請先核對置換量及晶片耐受流率。",
                           "P7 buffer passes through the chip via P1. Route the chip outlet to waste. Check displacement and the chip flow limit.")
                if pick.current() < len(presets):
                    notice = T("沿用 PF102 範例的 50 µL，注入流率由 100 改為本機支援的 60 µL/min。"
                               "靜置時停泵，流路未密封。靜置後才抽取清洗液。\n",
                               "The PF102 example keeps 50 µL at 60 µL/min on this pump (originally 100). "
                               "The pump-off hold does not seal the path. Buffer aspiration follows the hold.\n") + notice
                caution.configure(text=notice)
            totals.configure(text=(T(f"{count} 步", f"{count} step" + ("s" if count != 1 else "")) +
                T("    預估時間 ", "    Estimate ") + time_label(plan["totalSeconds"]) +
                ((T("    晶片清洗 ", "    Chip rinse ") + fmt(plan["totalChipRinseUl"]) + " µL")
                 if plan.get("totalChipRinseUl") else "") +
                T("    直接排廢 ", "    Direct waste ") + fmt(plan["totalWasteUl"]) + " µL"))
            apply.configure(state="normal")
            if event is not None:
                show(win, app)

        def fill(i):
            pick.configure(values=[n for n, _ in presets] + [T("自訂", "Saved") + " · " + r["name"] for r in custom])
            pick.current(i)
            display()

        def store(index):
            previous = app.data.get("templates")
            app.data["templates"] = custom.copy()
            saved = False
            try:
                saved = app.persist()
            finally:
                if not saved:
                    custom[:] = previous or []
                    if previous is None:
                        app.data.pop("templates", None)
                    else:
                        app.data["templates"] = previous
            if saved:
                fill(index)

        def save():
            name = simpledialog.askstring(T("儲存範本", "Save template"), T("範本名稱", "Template name"), parent=win)
            if name is None:
                return
            name = name.strip()
            if not 1 <= len(name) <= 64 or any(s["name"] == name for s in custom):
                messagebox.showerror(T("範本", "Templates"), T("請輸入不重複的名稱（1–64 字）。",
                                     "Enter a unique name (1–64 characters)."), parent=win)
                return
            try:
                model.validate(self.project)
                custom.append(dict(id="tpl-" + uuid4().hex, name=name, steps=template_steps(self.steps)))
            except ValueError as exc:
                messagebox.showerror(T("範本", "Templates"), str(exc), parent=win)
                return
            store(len(presets) + len(custom) - 1)

        def remove():
            offset = pick.current() - len(presets)
            if offset >= 0 and messagebox.askyesno(T("刪除範本", "Delete template"),
                    T("確定刪除此範本？此操作無法復原。", "Delete this template permanently?"), parent=win):
                custom.pop(offset)
                store(0)

        def replace():
            if self.steps and not messagebox.askyesno(T("替換流程", "Replace timeline"),
                    T("以預覽的步驟取代目前流程？", "Replace the current timeline with these steps?"),
                    parent=win, default="no"):
                return
            try:
                draft = import_steps(self.project, selected())
            except (KeyError, TypeError, ValueError):
                display()
                return
            self.apply(draft, 0, win)

        actions = row(win, pady=(10, 2))
        button(actions, T("儲存目前流程", "Save current"), save,
               state="normal" if self.steps else "disabled").pack(side="left")
        delete = button(actions, T("刪除範本", "Delete"), remove, "danger")
        delete.pack(side="left", padx=5)
        apply = button(actions, T("匯入步驟", "Import steps"), replace, "primary")
        apply.pack(side="right")
        button(actions, T("關閉", "Close"), win.destroy).pack(side="right", padx=5)
        pick.bind("<<ComboboxSelected>>", display)
        fill(initial)
        show(win, app)


def build(app, parent):
    return Editor(app, parent)
