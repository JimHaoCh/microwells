"""Native tubing editor. Geometry stays separate from the job sent for review."""
from copy import deepcopy
import math
import unicodedata
from tkinter import messagebox

from desktop import glyphs, model
from desktop.widgets import (tk, ttk, card, label, button, row, entry, combo, clock, fmt,
                             WHITE, INK, MUTED, TEAL, BLUE, AMBER, RED, LINE, FONT)

LINES = (None, *range(1, 9))
BORES = ("0.3", "0.5", "0.8")
VIOLET = "#7754b8"


def _text(n):
    return "" if n is None else str(n)


def _number(n, places=2):
    if n is None:
        return "—"
    if n != 0 and (abs(n) < 0.5 * 10**-places or abs(n) >= 1e6):
        return f"{n:.{places}e}"
    return f"{n:.{places}f}"


def _dimensions(t, pid):
    if pid is None:
        return t.get("commonCm"), t.get("commonDiameterMm")
    return t["portsCm"].get(str(pid)), t.get("portsDiameterMm", {}).get(str(pid))


def _geometry(original, default, edits, T):
    """Keep unedited ports, preserve missing lengths and explicit default-sized IDs."""
    t = deepcopy(original)
    t["innerDiameterMm"] = float(default)
    for pid, (length, bore) in edits.items():
        cm = None if not length.strip() else float(length)
        mm = None if not bore.strip() else float(bore)
        if cm is not None and (not math.isfinite(cm) or cm < 0):
            raise ValueError(T("管長不得為負值。", "Length must be nonnegative."))
        if mm is not None and (not math.isfinite(mm) or mm <= 0):
            raise ValueError(T("內徑必須大於零。", "Bore must be positive."))
        if pid is None:
            t["commonCm"] = cm
            if mm is None:
                t.pop("commonDiameterMm", None)
            else:
                t["commonDiameterMm"] = mm
        else:
            if cm is not None or str(pid) in t["portsCm"]:
                t["portsCm"][str(pid)] = cm
            if mm is None:
                t.get("portsDiameterMm", {}).pop(str(pid), None)
                if not t.get("portsDiameterMm"):
                    t.pop("portsDiameterMm", None)
            else:
                t.setdefault("portsDiameterMm", {})[str(pid)] = mm
    model.validate_tubing(t)
    return t


def _prime_job(project, source, total, stroke, rate):
    """Isolate priming. Never mutate the draft or inherit its timeline."""
    job = {key: deepcopy(project[key]) for key in
           ("format", "version", "name", "hardware", "ports", "experiment", "inventory") if key in project}
    job["steps"] = [dict(id="prime-1", type="prime", sourcePort=source, wastePort=8,
                         volumeUl=total, strokeUl=stroke, flowUlMin=rate)]
    return job


def _ask(app, text):
    return messagebox.askokcancel(app.T("確認變更", "Confirm change"), text,
                                  parent=app.root, default="cancel")


def follow_selection(app):
    """Show the selected editor step on entry, never on a manual route change."""
    selected = getattr(app, "selected_step_id", None)
    step = next((s for s in app.project["steps"] if s["id"] == selected), None)
    if step and step["type"] in ("infuse", "wash", "chip_rinse"):
        pair = ((step["sourcePort"], step["chipPort"]) if step["type"] == "infuse" else
                (step["washPort"], step["chipPort"] if step["type"] == "chip_rinse" else step["wastePort"]))
        app.tube_route = tuple(map(int, pair))
        app.tube_view = "route"


def chip_ports(project):
    """All configured inlets, including ones unused by the current protocol."""
    numbers = sorted(int(p["id"]) for p in project["ports"] if p["role"] == "chip")
    return " / ".join(f"P{i}" for i in numbers)


def _route(app, ports, parent, rerender):
    T = app.T
    targets = {"reagent": "chip", "wash": "waste"}
    names = {i: f"P{i}   {p['name']}" for i, p in ports.items()}
    sources = [i for i, p in ports.items() if any(
        r["role"] == targets.get(p["role"]) for r in ports.values())]
    if not sources:
        label(parent, T("請先設定來源孔與出口孔。", "Assign a source and outlet in Setup."), color=AMBER).pack(side="left")
        return None
    a, c = getattr(app, "tube_route", (None, None))
    a = a if a in sources else sources[0]
    outlets = [i for i, p in ports.items() if p["role"] == targets[ports[a]["role"]]]
    if a == 7 and ports[a]["role"] == "wash" and ports[1]["role"] == "chip":
        outlets.append(1)
    c = c if c in outlets else outlets[0]
    app.tube_route = (a, c)
    for idx, (caption, options, pid) in enumerate((
            (T("來源", "Source"), sources, a), (T("出口", "Outlet"), outlets, c))):
        label(parent, caption, bold=True).pack(side="left", padx=(0, 8))
        field = combo(parent, [names[i] for i in options], names[pid], width=22)
        field.pack(side="left", padx=(0, 16))

        def select(event, index=idx, options=options):
            choice = event.widget.current()
            if not 0 <= choice < len(options):
                return
            current = list(app.tube_route)
            current[index] = options[choice]
            app.tube_route = tuple(current)
            rerender()

        field.bind("<<ComboboxSelected>>", select)
    return app.tube_route


def build(app, parent):
    T = app.T
    ports = {p["id"]: p for p in sorted(app.project["ports"], key=lambda p: p["id"])}
    t = app.project["hardware"].get("tubing", model.default_tubing())
    tabs = {"route": T("路徑", "Route"), "all": T("全部管路", "All lines"),
            "profiles": T("配置比較", "Compare profiles"), "prime": T("分段抽液排氣", "Segmented priming")}
    view = getattr(app, "tube_view", "route")
    bar = row(parent, pady=(0, 8))
    guard = [None]

    def switch(key):
        if app.busy() or (guard[0] and not guard[0]()):
            return
        app.tube_view = key
        app.dirty(None)
        app.refresh()

    for key, caption in tabs.items():
        button(bar, caption, lambda k=key: switch(k), "primary" if key == view else "normal").pack(side="left", padx=(0, 6))

    if view == "prime":
        return _prime(app, parent, ports, t)
    if view == "profiles":
        return _profiles(app, parent, ports, t)
    default = tk.StringVar(parent, value=_text(t["innerDiameterMm"]))
    fields = {i: tuple(tk.StringVar(parent, value=_text(n)) for n in _dimensions(t, i)) for i in LINES}
    original = {i: tuple(v.get() for v in pair) for i, pair in fields.items()}
    preview = [None]
    changed = [False]

    def discard():
        return not changed[0] or _ask(app, T("要捨棄尚未套用的管路變更嗎？", "Discard unapplied tubing changes?"))

    guard[0] = discard
    app.dirty(discard)
    box = card(parent)
    box.pack(fill="x")
    top = row(box)
    label(top, T("預設內徑 (mm)", "Default ID (mm)"), bold=True).pack(side="left", padx=(0, 8))
    ttk.Combobox(top, values=BORES, textvariable=default, width=8).pack(side="left")
    hint = label(top, "", color=TEAL, bold=True)
    hint.pack(side="left", padx=10)

    def apply():
        if app.busy() or not changed[0] or preview[0] is None:
            return
        new = deepcopy(app.project)
        new["hardware"]["tubing"] = preview[0]
        changed[0] = False
        if not app.commit(new):
            changed[0] = True

    save = button(top, T("套用變更", "Apply changes"), apply, "primary")
    save.pack(side="right")
    button(top, T("還原輸入", "Revert edits"), lambda: switch(view)).pack(side="right", padx=6)

    def reset():
        if not app.busy() and preview[0] and _ask(app, T(
                "清除全部九段的個別內徑並保留管長？按「套用變更」才會寫入流程。",
                "Clear all nine bore overrides and keep lengths? Choose Apply changes to commit.")):
            for _, bore in fields.values():
                bore.set("")

    if view == "all":
        button(top, T("全部沿用預設", "Use default on all"), reset).pack(side="right")
    label(box, T("內徑可選或手動輸入，留白沿用預設值。未知管長請留白，直接連接才填 0 cm。",
                 "Choose or type the ID. Blank IDs inherit the default. Leave unknown lengths blank. Use 0 cm only for a direct connection."),
          size=9, color=MUTED, wraplength=740).pack(anchor="w")
    feedback = label(box, "", color=AMBER, wraplength=740)
    feedback.pack(anchor="w", pady=(2, 0))
    table = tk.Frame(box, bg=WHITE)
    table.pack(fill="x")
    group = {}

    def render():
        for w in table.winfo_children():
            w.destroy()
        group.clear()
        pair = _route(app, ports, row(table), render) if view == "route" else None
        keys = (pair[0], None, pair[1]) if pair else LINES if view == "all" else ()
        grid = tk.Frame(table, bg=WHITE)
        grid.pack(fill="x", pady=4)
        for j, title in enumerate((T("管段", "Line"), T("管長 (cm)", "Length (cm)"),
                                   T("內徑 (mm)", "ID (mm)"), T("實際採用 (mm)", "Effective (mm)"),
                                   "µL/cm", T("容積 (µL)", "Volume (µL)"))):
            grid.columnconfigure(j, weight=1)
            label(grid, title, size=9, color=MUTED).grid(row=0, column=j, padx=4, sticky="w")
        length_boxes = {}
        for index, i in enumerate(keys):
            color = (TEAL, BLUE, VIOLET)[index] if pair else INK
            title = f"P{i}  {ports[i]['name']}" if i else T("COM  共用管", "COM  Common")
            if pair:
                title = "ABC"[index] + "  ·  " + title
            if len(title) > 22:
                title = title[:21] + "…"
            label(grid, title, bold=True, color=color, wraplength=190).grid(row=index+1, column=0, sticky="w", padx=4)
            length, bore = fields[i]
            field = ttk.Entry(grid, textvariable=length, width=11)
            field.grid(row=index+1, column=1, padx=4, pady=3, sticky="w")
            if pair:
                length_boxes["ABC"[index]] = field
            ttk.Combobox(grid, textvariable=bore, values=("", *BORES), width=10).grid(
                row=index+1, column=2, padx=4, pady=3, sticky="w")
            cells = []
            for j in range(3, 6):
                cell = label(grid, "", bold=j == 5, color=color if j == 5 else MUTED)
                cell.grid(row=index+1, column=j, sticky="w", padx=4)
                cells.append(cell)
            group[i] = cells
        if pair:
            canvas = tk.Canvas(table, height=209, width=1, bg="#f5f8fc", highlightthickness=0)
            _bind_lines(canvas, length_boxes)
            canvas.pack(fill="x", pady=5)
            group["diagram"] = (canvas, pair)
            canvas.bind("<Configure>", lambda event: _draw(canvas, app, preview[0], pair))
        label(table, T("僅估算管內容積，未含接頭、閥腔、幫浦與晶片。變更管線後請重新核對校正，流程置換量不會自動更改。",
                       "Tubing only. Fittings, valve, pump and chip are excluded. Recheck calibration after tubing changes. Programmed displacement is unchanged."),
              size=9, color=MUTED, wraplength=740).pack(anchor="w")
        update()

    def update(*_):
        edits = {i: tuple(v.get() for v in pair) for i, pair in fields.items()}
        changed[0] = edits != original or default.get() != _text(t["innerDiameterMm"])
        warning = ""
        try:
            trial = _geometry(t, default.get(), edits, T)
        except (ValueError, OverflowError):
            trial = None
            warning = T("請檢查各段數值。內徑須大於 0，管長不可為負，並請確認數值範圍。",
                        "Check all entries. IDs must be positive and lengths nonnegative, within numeric range.")
        preview[0] = trial
        save.configure(state="normal" if trial and changed[0] else "disabled")
        hint.configure(text=_number(model.per_cm(trial["innerDiameterMm"]), 4) + " µL/cm" if trial else "—")
        for i in LINES:
            if i not in group:
                continue
            d = model.diameter(trial, i) if trial else None
            rate = model.per_cm(d) if d is not None else None
            length = _dimensions(trial, i)[0] if trial else None
            volume = None if length is None else rate * length
            for widget, value in zip(group[i], (_text(d) or "—", _number(rate, 4), _number(volume))):
                widget.configure(text=value)
        if "diagram" in group:
            canvas, pair = group["diagram"]
            _draw(canvas, app, trial, pair)
            if trial:
                volumes = model.tubing_volumes(trial, *pair)
                cap = app.project["hardware"]["usableCapacityUl"]
                if (volumes["intake"] or 0) > cap:
                    warning += T("吸液路徑超過可用容量，請核對分段排氣。", "Intake exceeds capacity. Review segmented priming. ")
                if (volumes["delivery"] or 0) > cap:
                    warning += T("排液路徑超過可用容量，請另行確認出口管。", "Delivery exceeds capacity. Check the outlet separately.")
        state = T("尚未套用", "Unapplied") if changed[0] else ""
        feedback.configure(text="  ·  ".join(filter(None, (state, warning))), fg=RED if not trial else AMBER)

    render()
    _watch(box, [default] + [v for pair in fields.values() for v in pair], update)


def _bind_lines(c, entries):
    """One binding per canvas, not per redraw. Both drawings of B share a field."""
    shades = {"A": "#d5f2ed", "B": "#dbeaff", "C": "#ece3fb"}

    def locate(event):
        for item in reversed(c.find_overlapping(event.x, event.y, event.x, event.y)):
            for tag in c.gettags(item):
                if tag.startswith("segment-"):
                    return tag[-1]
        return None

    def highlight(code):
        c.configure(cursor="hand2" if code else "")
        for key, tint in shades.items():
            c.itemconfigure("tube-hit-" + key, fill=tint if key == code else c.cget("bg"))

    def edit(event):
        code = locate(event)
        if code:
            field = entries[code]
            field.focus_set()
            field.selection_range(0, "end")
            field.icursor("end")

    c.bind("<Motion>", lambda event: highlight(locate(event)))
    c.bind("<Leave>", lambda event: highlight(None))
    c.bind("<Button-1>", edit)


def _draw(c, app, tubing, pair):
    """Two traversals with the same pump and valve. B reverses direction."""
    T = app.T
    c.delete("all")
    c.configure(cursor="")
    w = c.winfo_width()
    if w < 50:
        return
    a, outlet = pair
    ports = {p["id"]: p for p in app.project["ports"]}
    vals = model.tubing_volumes(tubing, a, outlet)

    def text(x, y, s, color=INK, anchor="center", bold=False, tags=(), size=10):
        c.create_text(x, y, text=s, fill=color, anchor=anchor, tags=tags,
                      font=(FONT, size, "bold" if bold else "normal"))

    def link(x1, x2, y, color, code, pid, key):
        d = model.diameter(tubing, pid) or 0
        width = 5 if d >= 0.8 else 3 if d >= 0.5 else 2
        tag = "segment-" + code
        c.create_rectangle(min(x1, x2)-4, y-32, max(x1, x2)+4, y+13,
                           fill=c.cget("bg"), outline="", tags=(tag, "tube-hit-" + code))
        c.create_line(x1, y, x2, y, width=width, fill=color, arrow="last", arrowshape=(10, 12, 5),
                      tags=(tag, "tube-" + code))
        text((x1 + x2)/2, y-18, code + "  ·  " + _number(vals[key]) + " µL", color,
             bold=True, tags=(tag,))

    x, v, pump = .165*w, .44*w, .72*w
    for y, pid, caption, key, color in [(36, a, T("吸液", "Intake"), "intake", TEAL),
                                        (114, outlet, T("排液", "Delivery"), "delivery", VIOLET)]:
        text(14, y, caption, bold=True, anchor="w")
        role = ports[pid]["role"]
        glyphs.endpoint(c, x, y, role, 40, color, tags=("endpoint-" + role,))
        glyphs.valve(c, v, y, pid, 44, color)
        glyphs.pump(c, pump, y, 59, BLUE)
        text(x, y+30, f"P{pid}", color, bold=True, size=9)
        text(v, y+30, T("閥", "Valve") + f"  P{pid}", MUTED, size=9)
        text(pump, y+30, T("幫浦", "Pump"), MUTED, size=9)
        text(w-16, y, _number(vals[key])+" µL", anchor="e", bold=True)
    link(x+28, v-30, 36, TEAL, "A", a, "source")
    link(v+30, pump-37, 36, BLUE, "B", None, "common")
    link(pump-37, v+30, 114, BLUE, "B", None, "common")
    link(v-30, x+28, 114, VIOLET, "C", outlet, "outlet")
    c.create_line(16, 161, w-16, 161, fill=LINE)
    text(16, 178, T("實體管線合計   A + B + C  ·  共用管 B 只計一次", "Total A + B + C  ·  B counted once"),
         TEAL, "w", True)
    text(w*.64, 178, T("點選管段可編輯管長", "Click a line to edit length"), MUTED, size=9)
    text(w-16, 178, _number(vals["total"])+" µL", TEAL, "e", True)
    if vals["total"]:
        left = 16
        for code, key, color in (("A", "source", TEAL), ("B", "common", BLUE), ("C", "outlet", VIOLET)):
            right = left + vals[key]/vals["total"]*(w-32)
            if right > left:
                c.create_rectangle(left, 195, right, 202, fill=color, outline="", tags=("segment-"+code,))
            left = right


def _prime_diagram(c, T, port, inlets):
    """Two strokes to waste. The manual inlet reminder is visually separate."""
    c.delete("all")
    w = c.winfo_width()
    if w < 50:
        return
    y, pid = 29, port["id"]
    if not inlets:
        reminder = T("未設定晶片入口", "No chip inlet")
    elif "/" in inlets:
        reminder = T("各入口另行手動排氣", "Prime each inlet")
    else:
        reminder = T(f"{inlets}  另行手動排氣", f"{inlets}  Prime manually")
    for x in (.38*w, .76*w):
        c.create_line(x, 10, x, 72, fill=LINE)
    for x, tag, color, label_text in [
            (.19*w, "prime-intake", TEAL, T(f"吸液  ·  P{pid} → 幫浦", f"Draw  ·  P{pid} → Pump")),
            (.57*w, "prime-waste", BLUE, T("排液  ·  幫浦 → P8", "Dispense  ·  Pump → P8")),
            (.88*w, "prime-manual", AMBER, reminder)]:
        caption = c.create_text(x, 63, text=label_text, font=(FONT, 10, "bold"), fill=color, tags=(tag,))
        bounds = c.bbox(caption)
        limit = w * (.22 if tag == "prime-manual" else .36)
        if bounds and bounds[2] - bounds[0] > limit:
            c.itemconfigure(caption, font=(FONT, max(7, int(10 * limit / (bounds[2]-bounds[0]))), "bold"))
        if tag == "prime-manual":
            glyphs.endpoint(c, x, y, "chip" if inlets else "unused", 42, color)
            continue
        draw = tag == "prime-intake"
        dx = w * .121
        glyphs.endpoint(c, x-dx, y, port["role"] if draw else "waste", 37, color)
        glyphs.valve(c, x, y, pid if draw else 8, 39, color)
        glyphs.pump(c, x+dx, y, 54, BLUE)
        for start, end in ((x-dx+22, x-24), (x+24, x+dx-30)):
            c.create_line(start, y, end, y, fill=color, width=3, arrow="last" if draw else "first")


def _profiles(app, parent, ports, current):
    T = app.T
    box = card(parent, T("管路配置", "Tubing profiles"), T(
        "僅儲存管路尺寸。流程 JSON 只匯出目前採用的配置。",
        "Profiles store dimensions only. Workflow JSON exports just the applied geometry."))
    box.pack(fill="x")
    profiles = app.data.get("profiles", [])
    normalize = lambda s: unicodedata.normalize("NFKC", s).casefold()

    def valid(name):
        return (isinstance(name, str) and name == name.strip() and 1 <= len(name.encode("utf-16-le")) <= 128
                and all(ord(c) >= 32 and ord(c) != 127 for c in name))

    names = {}
    try:
        if not isinstance(profiles, list):
            raise ValueError
        for p in profiles:
            if not valid(p["name"]) or normalize(p["name"]) in names:
                raise ValueError
            model.validate_tubing(p["tubing"])
            names[normalize(p["name"])] = p
    except (ValueError, KeyError, TypeError):
        label(box, T("配置資料異常，保留原始紀錄。", "Invalid profiles. Existing records are preserved."), color=RED).pack(anchor="w")
        return
    bar = row(box)
    caption = T("新配置名稱", "New profile name")
    label(bar, caption).pack(side="left")
    name = entry(bar, width=24)
    name.pack(side="left", padx=10)

    def store(rows, selected):
        if app.busy():
            return
        app.data["profiles"] = rows
        if app.persist():
            app.tube_profile = selected
            app.refresh()
        else:
            app.data["profiles"] = profiles

    def save():
        title = name.get().strip()
        if not valid(title) or normalize(title) in names:
            return app.error(T("請輸入不重複的名稱（1–64 字）。", "Use a unique name of 1–64 characters."))
        store(profiles + [dict(name=title, tubing=deepcopy(current))], title)

    button(bar, T("儲存目前配置", "Save current"), save, "primary").pack(side="left")
    if not profiles:
        label(box, T("尚無已儲存配置。", "No saved profiles."), color=MUTED).pack(anchor="w")
        return
    choices = [r["name"] for r in profiles]
    selected = getattr(app, "tube_profile", "")
    if selected not in choices:
        selected = choices[0]
    panel = row(box)
    label(panel, T("比較配置", "Compare with")).pack(side="left")
    select = combo(panel, choices, selected, width=24)
    select.pack(side="left", padx=10)
    section = tk.Frame(box, bg=WHITE)
    section.pack(fill="x")

    def compare(*_):
        for w in section.winfo_children():
            w.destroy()
        app.tube_profile = select.get()
        other = profiles[select.current()]["tubing"]
        pair = _route(app, ports, row(section), compare)
        if pair:
            a, b = [model.tubing_volumes(t, *pair) for t in (current, other)]
            tree = ttk.Treeview(section, show="headings", columns=("part", "draft", "saved", "diff"), height=6)
            for i, caption in enumerate((T("路徑", "Route"), T("目前 (µL)", "Current (µL)"),
                                         T("已存 (µL)", "Saved (µL)"), T("已存 − 目前 (µL)", "Saved − current (µL)"))):
                key = tree["columns"][i]
                tree.heading(key, text=caption, anchor="w" if not i else "e")
                tree.column(key, width=180, anchor="w" if not i else "e")
            tree.pack(fill="x", pady=6)
            for key, title in [("source", f"A  ·  P{pair[0]}"), ("common", T("B  ·  共用管", "B  ·  Common")),
                               ("outlet", f"C  ·  P{pair[1]}"), ("intake", T("吸液 A + B", "Intake A + B")),
                               ("delivery", T("排液 B + C", "Delivery B + C")), ("total", T("合計 A + B + C", "Total A + B + C"))]:
                x, y = a[key], b[key]
                diff = y-x if x is not None and y is not None else None
                tree.insert("", "end", values=(title, _number(x), _number(y),
                            ("+" if diff is not None and diff > 0 else "") + _number(diff)))
        changes = []
        if current["innerDiameterMm"] != other["innerDiameterMm"]:
            changes.append(T("預設內徑", "Default ID") + f"   {current['innerDiameterMm']} → {other['innerDiameterMm']} mm")
        for i in LINES:
            if _dimensions(current, i) == _dimensions(other, i):
                continue
            fields = []
            for t in (current, other):
                cm, mm = _dimensions(t, i)
                spec = _text(mm) or T("預設 ", "Default ") + _text(t["innerDiameterMm"])
                fields.append(spec + " mm × " + (_text(cm) or "—") + " cm")
            changes.append((f"P{i}" if i else "COM") + "   " + "   →   ".join(fields))
        apply.configure(state="normal" if changes else "disabled")
        label(section, "\n".join(changes) or T("所有尺寸相同。", "Identical dimensions."), color=MUTED).pack(anchor="w")

    def use():
        if app.busy() or not _ask(app, T(
                f"以「{select.get()}」取代全部九段管路（含空白管長）？套用後請核對校正。可按復原還原原值。",
                f"Apply “{select.get()}” to all nine lines, including blank lengths? Recheck calibration. Undo restores previous settings.")):
            return
        project = deepcopy(app.project)
        project["hardware"]["tubing"] = deepcopy(profiles[select.current()]["tubing"])
        app.commit(project)

    def delete():
        if _ask(app, T(f"永久刪除「{select.get()}」？不會變更目前管路。", f"Permanently delete “{select.get()}”? The draft stays unchanged.")):
            store([p for p in profiles if p["name"] != select.get()], "")

    apply = button(panel, T("套用配置", "Apply profile"), use)
    apply.pack(side="left")
    button(panel, T("刪除配置", "Delete profile"), delete, "danger").pack(side="left", padx=8)
    select.bind("<<ComboboxSelected>>", compare)
    compare()


def _previous_prime(project, step):
    """A snapshot may prefill the review form once. The current draft remains authoritative."""
    if not isinstance(step, dict) or step.get("type") != "prime":
        return None
    candidate = dict(project, steps=[step])
    try:
        model.validate(candidate, prime=True)
    except (TypeError, ValueError, KeyError, OverflowError):
        return None
    return {k: int(step[k]) for k in ("sourcePort", "volumeUl", "strokeUl", "flowUlMin")}


def _prime(app, parent, ports, t):
    T = app.T
    previous = getattr(app, "return_prime", None)
    app.return_prime = None
    restored = _previous_prime(app.project, previous)
    inlets = chip_ports(app.project)
    note = (T(f"晶片入口 {inlets} 需另行手動排氣。", f"Prime {inlets} manually.")
            if inlets else T("尚未設定晶片入口。", "No chip inlet configured."))
    box = card(parent, T("分段抽液排氣", "Segmented priming"),
               T("獨立執行，所有排液都走 P8，結束後不會接續正式流程。",
                 "Separate job to P8 only. The protocol will not start afterward. ") + note)
    box.pack(fill="x")
    sources = [i for i, p in ports.items() if 2 <= i <= 7 and p["role"] in ("wash", "reagent")]
    if not sources or ports[8]["role"] != "waste":
        label(box, T("請將 P2–P7 其中一孔設為試劑或清洗液，並將 P8 設為廢液。",
                     "Assign a reagent or wash to P2–P7 and waste to P8."), color=RED).pack(anchor="w")
        button(box, T("設備設定", "Setup"), lambda: app.go("setup")).pack(anchor="w", pady=8)
        return
    if previous is not None:
        message = (T("已帶入上次排氣參數，請重新核對。", "Previous priming settings loaded for review.")
                   if restored else T("上次排氣參數與目前設定不相容，請重新輸入。",
                                      "Previous priming settings are incompatible. Enter new values."))
        label(box, message, color=AMBER).pack(anchor="w")
    top = row(box)
    label(top, T("來源孔", "Source"), bold=True).pack(side="left", padx=(0, 8))
    preferred = restored["sourcePort"] if restored else getattr(app, "tube_route", (None, None))[0]
    names = [f"P{i}   {ports[i]['name']}" for i in sources]
    source = combo(top, names, names[sources.index(preferred)] if preferred in sources else names[0], width=22)
    source.pack(side="left")
    label(top, T("  →  幫浦  →  P8   ", "  →  Pump  →  P8   ") + ports[8]["name"], color=TEAL,
          bold=True, wraplength=320).pack(side="left")
    schematic = tk.Canvas(box, height=82, width=1, bg="#f5f8fc", highlightthickness=0)
    schematic.pack(fill="x", pady=(2, 6))
    def draw_prime(*_):
        _prime_diagram(schematic, T, ports[sources[source.current()]], inlets)
    schematic.bind("<Configure>", draw_prime)
    source.bind("<<ComboboxSelected>>", draw_prime)
    estimate = row(box)
    basis = label(estimate, "", color=MUTED)
    basis.pack(side="left", padx=(0, 12))
    total = tk.StringVar(box, value=str(restored["volumeUl"]) if restored else "")
    cap = math.floor(app.project["hardware"]["usableCapacityUl"])
    limit = tk.StringVar(box, value=str(restored["strokeUl"] if restored else cap))
    fields = row(box)
    for caption, var in ((T("總量 (µL)", "Total (µL)"), total), (T("每段上限 (µL)", "Per stroke (µL)"), limit)):
        label(fields, caption).pack(side="left")
        ttk.Entry(fields, textvariable=var, width=9).pack(side="left", padx=(5, 15))
    label(fields, T("吸排流率 (µL/min)", "Both directions (µL/min)")).pack(side="left")
    rate = combo(fields, ["60", "120"], str(restored["flowUlMin"]) if restored else "60", width=7)
    rate.pack(side="left", padx=6)
    label(box, T(f"每段可用容量上限 {cap} µL，最多 100 段。請輸入整數。", f"Up to {cap} µL per stroke and 100 strokes. Enter whole µL."),
          size=9, color=MUTED).pack(anchor="w")
    summary = label(box, "", color=TEAL, bold=True, wraplength=820)
    summary.pack(anchor="w", pady=(6, 2))
    advice = label(box, "", color=AMBER, wraplength=820)
    advice.pack(anchor="w")
    actions = row(box)
    result = label(box, "", wraplength=820, color=MUTED)
    result.pack(anchor="w", pady=(4, 0))

    def values():
        origin = sources[source.current()]
        amount, maximum = total.get().strip(), limit.get().strip()
        if not all(s.isdecimal() and len(s) <= 8 for s in (amount, maximum)) or not 1 <= int(maximum) <= cap or not 1 <= int(amount) <= 100*int(maximum):
            raise ValueError(T("請輸入有效的總量及每段上限。", "Enter a valid total and stroke limit."))
        job = _prime_job(app.project, origin, int(amount), int(maximum), int(rate.get()))
        return job, model.plan(job)

    def submit():
        if app.busy():
            return
        try:
            job, _ = values()
        except ValueError as exc:
            return app.error(str(exc))
        # app.start checks the three priming acknowledgements and the fresh snapshot.
        app.start(job)

    use = button(estimate, T("採用估算值（進位至整數）", "Use rounded-up estimate"), lambda: None)
    use.pack(side="left")
    start = button(actions, T("實機啟動前核對", "Hardware review"), submit)
    start.pack(side="left")

    def preview(*_):
        v = model.tubing_volumes(t, sources[source.current()], 8)
        n = v["intake"]
        basis.configure(text=T("來源管 + 共用管", "Source + common") + "   " + _number(n) + " µL")
        use.configure(state="normal" if n and n > 0 else "disabled")
        try:
            job, plan = values()
        except ValueError as exc:
            start.configure(state="disabled")
            summary.configure(text=str(exc) if total.get().strip() else T("輸入總量以預覽各段。", "Enter a total to preview the strokes."), fg=RED if total.get().strip() else MUTED)
            result.configure(text="")
            advice.configure(text="")
            return
        from desktop.shell040 import unresolved
        locked = unresolved(app)
        start.configure(state="disabled" if locked else "normal")
        count = len(plan["strokes"])
        volume = job["steps"][0]["volumeUl"]
        summary.configure(text=T(f"共 {count} 段", f"{count} strokes") +
                          f"    ·    {volume} µL → P8    ·    ≈ {clock(plan['totalSeconds'])}", fg=TEAL)
        result.configure(text="    ".join(f"{i:02d}   {v} µL" for i, v in enumerate(plan["strokes"], 1)))
        warning = ""
        if v["common"] is not None and v["common"] >= max(plan["strokes"]):
            warning = T("各段皆未超過共用管容積，仍可能殘留空氣。", "No stroke exceeds the common line volume. Air may remain.")
        elif n is not None and n > volume:
            warning = T("總量低於來源管與共用管估算容積。", "Total is below the estimated intake volume.")
        if locked:
            warning += T("  請先完成中斷復原。", "  Recovery is required.")
        advice.configure(text=warning)

    def rounded():
        n = model.tubing_volumes(t, sources[source.current()], 8)["intake"]
        if n and n > 0:
            total.set(str(math.ceil(n)))

    use.configure(command=rounded)
    source.bind("<<ComboboxSelected>>", lambda _: total.set(""), add="+")
    rate.bind("<<ComboboxSelected>>", preview)
    _watch(box, [total, limit], preview)
    preview()


def _watch(owner, variables, callback):
    # Explicit cleanup breaks Tk's variable / callback reference cycle on navigation.
    traces = [(v, v.trace_add("write", callback)) for v in variables]

    def cleanup(event):
        for v, trace in traces:
            v.trace_remove("write", trace)
        traces.clear()

    owner.bind("<Destroy>", cleanup, add="+")
