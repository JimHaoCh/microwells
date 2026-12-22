"""Native, manual flow tools. No serial or controller access."""
from copy import deepcopy
import csv
from datetime import datetime, timezone
import json
import math
import re
import statistics
from tkinter import filedialog, messagebox
import uuid

from desktop import glyphs, model, storage
from desktop.widgets import (tk, ttk, card, row, button, entry, label, combo, fmt,
                             MUTED, AMBER, TEAL, RED, BLUE, BG, PALE)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _fmt(value):
    if value is None:
        return "—"
    if abs(value) >= 1e7 or 0 < abs(value) < 0.0005:
        return f"{value:.3e}"
    return fmt(value)


def _num(field, optional=False):
    s = field.get().strip()
    if not s and optional:
        return None
    if not re.fullmatch(r"[+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", s):
        raise ValueError
    n = float(s)
    if not math.isfinite(n) or n < 0 or n == 0 and re.search(r"[1-9]", re.split("[eE]", s)[0]):
        raise ValueError
    return int(n) if n.is_integer() and n < 2**53 else n


def _text(value, limit):
    return (isinstance(value, str) and not re.search(r"[\x00-\x1f\x7f\ud800-\udfff]", value)
            and len(value.encode("utf-16-le")) <= 2 * limit)


def _export(app, name, data):
    ext = name.rsplit(".", 1)[1]
    dest = filedialog.asksaveasfilename(parent=app.root, initialfile=name, defaultextension="." + ext,
                                        filetypes=[(ext.upper(), "*." + ext)])
    if not dest:
        return
    try:
        dest = storage.require_export_path(dest, app.path.parent.parent)
        if ext == "json":
            with open(dest, "w", encoding="utf-8") as out:
                json.dump(data, out, ensure_ascii=False, indent=2, allow_nan=False)
        else:
            def cell(v):
                if isinstance(v, str) and re.match(r"^[\s\x00-\x1f\u200b]*[=+\-@＝＋－＠\t\r\n]", v):
                    return "'" + v
                return v
            with open(dest, "w", encoding="utf-8-sig", newline="") as out:
                csv.writer(out, quoting=csv.QUOTE_ALL).writerows([cell(v) for v in r] for r in data)
        app.notify(app.T("已匯出", "Exported") + " · " + name)
    except (OSError, ValueError) as exc:
        app.error(str(exc))


def _box(parent, title, note=""):
    panel = card(parent, title, note)
    panel.pack(fill="x", pady=(0, 10))
    return panel


def _field(parent, title, value="", width=12):
    label(parent, title, color=MUTED).pack(side="left", padx=(0, 5))
    widget = entry(parent, value, width=width)
    widget.pack(side="left", padx=(0, 14))
    return widget


def _pick(parent, title, choices, width=16):
    label(parent, title, color=MUTED).pack(side="left", padx=(0, 5))
    w = combo(parent, list(choices), width=width)
    if choices:
        w.current(0)
    w.pack(side="left", padx=(0, 14))
    return w


def _guard(app, widgets):
    original = [field.get() for field in widgets]

    def leave():
        return original == [f.get() for f in widgets] or messagebox.askyesno(
            "Microwell Flow", app.T("放棄尚未儲存的輸入？", "Discard unsaved entries?"), parent=app.root)
    app.dirty(leave)
    return leave


def route_key(project, step):
    """Keep the route-v1 key independent of UI language, experiment and dose."""
    hw = project["hardware"]
    t = hw.get("tubing", {"innerDiameterMm": 0.8, "portsCm": {}})
    common = model.diameter(t)
    ports = {p["id"]: p for p in project["ports"]}

    def tube(n):
        if n is None:
            return None
        segment = [n, ports[n]["role"], ports[n]["name"], t["portsCm"].get(str(n))]
        d = model.diameter(t, n)
        if d != common:
            segment.append(d)
        return segment

    def device(name):
        port = hw[name]
        pair = (hw.get("usbPairing") or {}).get(name) or {}
        return [hw[name + "Model"], port["port"], port["address"], port["baudrate"],
                *(pair.get(k) for k in ("serial_number", "serial", "vid", "pid", "location"))]

    previous_outlet = previous_common = None
    for earlier in project["steps"]:
        if earlier["id"] == step["id"]:
            break
        if earlier["type"] == "infuse":
            previous_common = earlier["sourcePort"]
            if earlier["chipPort"] == step["chipPort"]:
                previous_outlet = previous_common
        elif earlier["type"] == "chip_rinse":
            previous_common = earlier["washPort"]
            if earlier["chipPort"] == step["chipPort"]:
                previous_outlet = previous_common
        elif earlier["type"] == "wash":
            previous_common = earlier["washPort"]
    key = ["route-v1", tube(step["sourcePort"]), tube(step["chipPort"]), common, t.get("commonCm"),
           tube(previous_outlet), tube(previous_common), hw["usableCapacityUl"], device("pump"), device("valve"),
           step["flowUlMin"], step["aspirateFlowUlMin"], step.get("pulseVolumeUl", 1) if step["flowUlMin"] < 60 else None,
           step.get("conditioningCycles", 0), step.get("conditioningUl", 0),
           tube(step["wastePort"]) if step.get("conditioningCycles") else None]

    def canonical(x):
        if isinstance(x, list):
            return [canonical(v) for v in x]
        return int(x) if isinstance(x, float) and x.is_integer() and abs(x) < 1e21 else x
    return json.dumps(canonical(key), ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def matches(project, step, record):
    return bool(step and record and record["stepId"] == step["id"]
                and all(record[k] == step[k] for k in ("sourcePort", "chipPort", "flowUlMin"))
                and record["key"] == route_key(project, step))


def budget(compiled):
    totals = {int(k): v for k, v in compiled["perPortConsumption"].items()}
    for action in compiled["actions"]:
        if action["type"] == "dispense" and action["phase"] in ("prime", "conditioning", "wash"):
            pid = action["portId"]
            totals[pid] = totals.get(pid, 0) + action["volumeUl"]
    return totals


def _stock(app, parent):
    T, p = app.T, app.project
    panel = _box(parent, T("單次流程用量  ·  µL", "Single protocol  ·  µL"),
                 T("廢液欄填可用空間。只計直接排廢，排氣和晶片流出液另計。執行後需手動更新。",
                   "Enter free space for waste. Direct waste only. Excludes priming and chip effluent. Update manually."))
    try:
        totals = budget(model.plan(p))
    except ValueError:
        totals = {}
        label(panel, T("請先檢查流程。", "Check the protocol before estimating."), color=AMBER).pack(anchor="w")
    grid = row(panel)
    for col, caption in enumerate((T("孔位", "Port"), T("現有量或空間", "Volume / space"), T("保留量", "Reserve"),
                                   T("預計用量", "Planned"), T("剩餘", "Remaining"), T("可用餘量", "Usable balance"))):
        grid.columnconfigure(col, weight=1)
        label(grid, caption, color=MUTED, bold=True).grid(row=0, column=col, sticky="w", pady=6)
    items = []
    for n, port in enumerate(sorted(p["ports"], key=lambda x: x["id"]), 1):
        if port["role"] not in ("reagent", "wash", "waste"):
            continue
        pid = port["id"]
        current = p.get("inventory", {}).get(str(pid), {})
        stale = bool(current and any(port[k] != current[k] for k in ("name", "role")))
        if stale:
            current = {}
        label(grid, f"P{pid}  {port['name']}", wraplength=172).grid(row=n, column=0, sticky="w", pady=3)
        fields = []
        for i, key in enumerate(("availableUl", "reserveUl"), 1):
            if i == 2 and port["role"] == "waste":
                label(grid, "—").grid(row=n, column=i, sticky="w")
                continue
            value = current.get(key)
            control = entry(grid, "" if value is None else str(value), width=12)
            control.grid(row=n, column=i, sticky="w", pady=4)
            fields.append(control)
        demand = totals.get(pid)
        label(grid, _fmt(demand)).grid(row=n, column=3, sticky="w")
        left, check = label(grid, ""), label(grid, "")
        left.grid(row=n, column=4, sticky="w")
        check.grid(row=n, column=5, sticky="w")
        items.append((port, fields, demand, left, check, stale))

    def update(*_):
        invalid = False
        inventory = deepcopy(p.get("inventory", {}))
        for port, fields, demand, left, check, stale in items:
            key = str(port["id"])
            left.config(text="—")
            try:
                available = _num(fields[0], True)
                reserve = _num(fields[1], True) if len(fields) > 1 else None
                if max(available or 0, reserve or 0) > 2**53 - 1:
                    raise ValueError
            except ValueError:
                invalid = True
                check.config(text=T("請輸入非負數", "Invalid amount"), fg=RED)
                continue
            if available is None and reserve is None:
                if not stale:
                    inventory.pop(key, None)
            else:
                inventory[key] = dict(name=port["name"], role=port["role"], availableUl=available, reserveUl=reserve)
            if available is not None and demand is not None:
                left.config(text=_fmt(available - demand))
            if stale and available is None:
                check.config(text=T("孔位已變更，請重填", "Port changed"), fg=AMBER)
            elif demand is None or not demand:
                check.config(text="—" if demand is None else T("未使用", "Unused"), fg=MUTED)
            elif available is None:
                check.config(text=T("待核對", "Unchecked"), fg=AMBER)
            else:
                free = available - (reserve or 0) - demand
                check.config(text=_fmt(free) if free >= 0 else T("不足 ", "Short ") + _fmt(-free),
                             fg=TEAL if free >= 0 else RED)
        return None if invalid else inventory

    def save():
        inventory = update()
        if inventory is None:
            return app.error(T("請輸入非負體積，未知欄位留白。", "Enter nonnegative volumes or leave blank."))
        q = deepcopy(p)
        if inventory:
            q["inventory"] = inventory
        else:
            q.pop("inventory", None)
        app.commit(q)

    controls = [w for item in items for w in item[1]]
    for w in controls:
        w.bind("<KeyRelease>", update)
        w.bind("<FocusOut>", update)
    update()
    button(panel, T("儲存用量", "Save amounts"), save, "primary").pack(anchor="e", pady=6)
    return _guard(app, controls)


def line_history(steps, count):
    history = {}
    for n, step in enumerate(steps[:count], 1):
        if step["type"] not in ("infuse", "wash", "chip_rinse", "prime"):
            continue
        source = step["washPort"] if step["type"] in ("wash", "chip_rinse") else step["sourcePort"]
        outlet = step["chipPort"] if step["type"] in ("infuse", "chip_rinse") else step["wastePort"]
        for key in (source, outlet, "COM"):
            history[key] = (source, n)
        if step.get("conditioningCycles"):
            history[step["wastePort"]] = (source, n)
    return history


def _liquid(app, parent):
    T, p = app.T, app.project
    panel = _box(parent, T("各管段上次使用的來源", "Last planned source in each line"),
                 T("依流程推算，無法判定管內實際液體或濃度。", "Based on the planned sequence. Actual contents and concentration are unknown."))
    bar = row(panel)
    steps = p["steps"]
    titles = [T("開始前", "Before step 1")]
    for n, step in enumerate(steps, 1):
        kind = step["type"]
        text = {"wait": T("等待", "Wait"), "checkpoint": T("人工確認", "Manual check")}.get(kind)
        if not text:
            a = step["washPort"] if kind in ("wash", "chip_rinse") else step["sourcePort"]
            b = step["chipPort"] if kind in ("infuse", "chip_rinse") else step["wastePort"]
            text = f"P{a} → P{b}"
        titles.append(f"{n:02}    {text}")
    chosen = _pick(bar, T("步驟結束後", "After step"), titles, 26)
    chosen.current(next((i for i, s in enumerate(steps, 1) if s["id"] == getattr(app, "selected_step_id", None)), len(steps)))
    grid = row(panel)
    notice = label(panel, "", color=AMBER, wraplength=760)
    notice.pack(anchor="w", pady=8)
    names = {x["id"]: x["name"] for x in p["ports"]}
    roles = {x["id"]: x["role"] for x in p["ports"]}

    def draw(*_):
        for widget in grid.winfo_children():
            widget.destroy()
        n = chosen.current()
        last = line_history(steps, n)
        prev = line_history(steps, max(n - 1, 0))
        for i, pid in enumerate(["COM", *sorted(names)]):
            source, when = last.get(pid, (None, None))
            active = when == n
            bg = PALE if active else BG
            f = tk.Frame(grid, bg=bg, padx=6, pady=8)
            f.grid(row=i // 3, column=i % 3, sticky="nsew", padx=4, pady=4)
            grid.columnconfigure(i % 3, weight=1, uniform="line")
            icon = tk.Canvas(f, width=42, height=42, bg=bg, highlightthickness=0, bd=0)
            icon.pack(side="left", padx=(0, 6))
            tags = ("line-symbol", f"line-{pid}", "active-line" if active else "inactive-line")
            if pid == "COM":
                glyphs.pump(icon, 21, 21, 40, TEAL if active else BLUE, tags=tags)
            else:
                glyphs.endpoint(icon, 21, 21, roles[pid], 40, TEAL if active else MUTED, tags=tags)
            title = T("COM  共用管", "COM  Common") if pid == "COM" else f"P{pid}  {names[pid]}"
            label(f, title, bold=True, wraplength=160).pack(anchor="w")
            msg = f"P{source}  {names[source]}   ·   #{when}" if source else T("尚無紀錄", "No record")
            label(f, msg, color=TEAL if active else MUTED, wraplength=160).pack(anchor="w")
        msg = T("起始管內液體請自行核對。", "Check initial contents manually.")
        if n:
            step = steps[n - 1]
            if step["type"] == "wash":
                msg = T("清洗液直接排廢，不會改變晶片入口管。", "Wash goes to waste. Chip inlet lines remain unchanged.")
            elif step["type"] == "chip_rinse":
                msg = T("P7 清洗液經 P1 進入晶片。晶片出口須另外接到廢液容器。",
                        "Rinse via P7 and P1. The chip outlet must drain to an external waste container.")
            elif step["type"] == "infuse":
                dest = step["chipPort"]
                before = prev.get(dest)
                msg = T("晶片入口首次使用，起始液體未知。", "First use of this inlet. Initial contents unknown.") if not before else (
                    T("來源變更，請檢查殘留。", "Source changed. Check residual liquid.") if before[0] != step["sourcePort"]
                    else T("與上次注入來源相同。", "Same source as before."))
                msg += T("  預計置換 ", "   Planned displacement ") + _fmt(step["transitionUl"]) + " µL"
            else:
                msg = T("本步驟未移動液體。", "This step moves no liquid.")
            if "COM" in prev and last["COM"][0] != prev["COM"][0]:
                msg += T("   共用管 ", "   Common line ") + f"P{prev['COM'][0]} → P{last['COM'][0]}"
        notice.config(text=msg)

    def change(delta):
        chosen.current(min(len(steps), max(0, chosen.current() + delta)))
        draw()

    for delta, caption in ((-1, T("上一步", "Previous")), (1, T("下一步", "Next"))):
        button(bar, caption, lambda d=delta: change(d)).pack(side="left", padx=3)
    chosen.bind("<<ComboboxSelected>>", draw)
    draw()
    return lambda: True


def _rate(r):
    return r["volumeUl"] / r["seconds"] * 60


def _calibration(app, parent, kind):
    T, p = app.T, app.project
    dead = kind == "dead"
    steps = [(i, s) for i, s in enumerate(p["steps"], 1) if s["type"] == "infuse"]
    records = list(reversed(p.get("calibration", {}).get(kind, [])))
    panel = _box(parent, T("置換校正", "Displacement") if dead else T("流量校正", "Flow rate"),
                 T("手動登錄量測值，儲存不會更動流程。", "Enter manual observations. Saving does not change the protocol."))
    bar = row(panel)
    choices = [f"#{n}    P{s['sourcePort']} → P{s['chipPort']}    ·    {_fmt(s['flowUlMin'])} µL/min" for n, s in steps]
    select = _pick(bar, T("注入步驟", "Infusion"), choices, 34)
    select.current(next((i for i, (_, s) in enumerate(steps) if s["id"] == getattr(app, "selected_step_id", None)), 0)) if steps else None
    step = steps[select.current()][1] if steps else None
    inputs = {}
    if step:
        v = model.tubing_volumes(p["hardware"].get("tubing"), step["sourcePort"], step["chipPort"])
        label(bar, T("吸液路徑 / 排液路徑  ", "Intake / delivery  ") +
              f"{_fmt(v['intake'])} / {_fmt(v['delivery'])} µL", color=MUTED).pack(side="left")
        a = row(panel)
        if dead:
            inputs["firstUl"] = _field(a, T("首次到達 (µL)", "First arrival (µL)"))
            inputs["stableUl"] = _field(a, T("穩定 (µL)", "Stable (µL)"))
        else:
            inputs["seconds"] = _field(a, T("時間 (s)", "Time (s)"))
            mode = _pick(a, T("量測方式", "Method"), [T("體積", "Volume"), T("質量", "Mass")], 10)
            b = row(panel)
            inputs["volumeUl"] = _field(b, T("體積 (µL)", "Volume (µL)"))
            inputs["massMg"] = _field(b, T("淨重 (mg)", "Net mass (mg)"))
            inputs["density"] = _field(b, T("密度 (g/mL)", "Density (g/mL)"))

            def method(*_):
                for name in ("volumeUl", "massMg", "density"):
                    inputs[name].configure(state="normal" if (name == "volumeUl") == (mode.current() == 0) else "disabled")
            mode.bind("<<ComboboxSelected>>", method)
            method()
        a = row(panel)
        inputs["notes"] = _field(a, T("備註", "Notes"), width=38)

        def save():
            if app.busy():
                return
            try:
                if dead:
                    obs = {k: _num(inputs[k]) for k in ("firstUl", "stableUl")}
                    if not obs["stableUl"] or obs["stableUl"] < obs["firstUl"]:
                        raise ValueError
                else:
                    mass = mode.current() == 1
                    mg = _num(inputs["massMg"]) if mass else None
                    density = _num(inputs["density"]) if mass else None
                    volume = mg / density if mass else _num(inputs["volumeUl"])
                    obs = dict(seconds=_num(inputs["seconds"]), massMg=mg, density=density, volumeUl=volume)
                    if not math.isfinite(_rate(obs)) or _rate(obs) <= 0:
                        raise ValueError
            except (ValueError, ArithmeticError):
                return app.error(T("穩定量須大於零且不小於首次到達量。", "Stable must be positive and at least first arrival.")
                                 if dead else T("請輸入有效的正數。", "Enter positive readings."))
            exp, notes = p.get("experiment", {}), inputs["notes"].get().strip()
            if not exp.get("id") or not _text(notes, 240) or len(records) >= 100:
                return app.error(T("請核對實驗編號、備註（最多 240 字）與紀錄數（最多 100 筆）。",
                                   "Check experiment ID, note length (240) and record limit (100)."))
            record = dict(id=str(uuid.uuid4()), stepId=step["id"], key=route_key(p, step), at=_now(),
                          experimentId=exp["id"], chipId=exp["chipId"], sourcePort=step["sourcePort"],
                          chipPort=step["chipPort"], flowUlMin=step["flowUlMin"], notes=notes, **obs)
            q = deepcopy(p)
            q.setdefault("calibration", {"dead": [], "flow": []})[kind].append(record)
            app.selected_step_id = step["id"]
            app.commit(q)

        button(a, T("儲存量測", "Save reading"), save, "primary").pack(side="left")
    else:
        label(panel, T("請先加入注入步驟。", "Add an infusion first."), color=AMBER).pack(anchor="w")
    leave = _guard(app, list(inputs.values()))

    def move(*_):
        if leave():
            app.selected_step_id = steps[select.current()][1]["id"]
            app.refresh()
        else:
            select.current([s for _, s in steps].index(step))
    select.bind("<<ComboboxSelected>>", move)
    history = _box(parent, T("量測紀錄", "Measurements"))
    if not records:
        label(history, T("尚無紀錄", "No measurements"), color=MUTED).pack(anchor="w")
        return leave
    compatible = [r for r in records if matches(p, step, r)]
    if not dead and compatible:
        rates = [_rate(r) for r in compatible]
        mean = statistics.mean(rates)
        cv = _fmt(statistics.stdev(rates) / mean * 100) + "%" if len(rates) > 1 else "—"
        err = (mean / step["flowUlMin"] - 1) * 100
        label(history, T("相符量測", "Matching") + f"  {len(rates)}/{len(records)}      " +
              T("平均 ", "Mean ") + _fmt(mean) + " µL/min      CV " + cv + "     " +
              T("偏差 ", "Error ") + _fmt(err) + "%", color=TEAL, bold=True).pack(anchor="w")
    opts = [f"{r['at'][:19]} UTC    {r['experimentId']}    P{r['sourcePort']} → P{r['chipPort']}    " +
            (_fmt(r["stableUl"]) + " µL" if dead else _fmt(_rate(r)) + " µL/min") for r in records]
    pick = _pick(row(history), T("紀錄", "Record"), opts, 64)
    pick.current(records.index(compatible[0]) if compatible else 0)
    detail = label(history, "", wraplength=740)
    detail.pack(anchor="w", pady=5)
    actions = row(history)

    def proposal(r):
        rounded = math.ceil(r["stableUl"])
        return rounded, rounded + step["volumeUl"] <= p["hardware"]["usableCapacityUl"]

    def apply():
        r = records[pick.current()]
        if not matches(app.project, step, r) or app.busy():
            return
        value, fits = proposal(r)
        if fits and leave() and messagebox.askyesno(T("套用置換量", "Apply displacement"),
                f"{_fmt(step['transitionUl'])} → {value} µL", parent=app.root):
            q = deepcopy(p)
            q["steps"][p["steps"].index(step)]["transitionUl"] = value
            app.commit(q)

    def remove():
        if not app.busy() and leave() and messagebox.askyesno("Microwell Flow", T("刪除此筆量測？", "Delete reading?"), parent=app.root):
            q = deepcopy(p)
            q["calibration"][kind].remove(records[pick.current()])
            app.commit(q)

    def export():
        common = ["id", "at", "experimentId", "chipId", "stepId", "sourcePort", "chipPort", "flowUlMin", "notes"]
        headers = "record_id date_utc experiment_id chip_id step_id source_port chip_port setpoint_uL_min notes "
        table = [(headers + ("first_uL stable_uL rounded_up_uL" if dead else
                             "time_s mass_mg density_g_mL volume_uL measured_uL_min error_pct")).split()]
        for r in reversed(records):
            extra = [r["firstUl"], r["stableUl"], math.ceil(r["stableUl"])] if dead else [
                r["seconds"], r["massMg"], r["density"], r["volumeUl"], _rate(r), (_rate(r) / r["flowUlMin"] - 1) * 100]
            table.append([r[k] for k in common] + extra)
        _export(app, "microwell-displacement.csv" if dead else "microwell-flow.csv", table)

    if dead:
        apply_btn = button(actions, T("套用置換量", "Apply displacement"), apply, "primary")
        apply_btn.pack(side="left", padx=(0, 6))
    button(actions, T("匯出全部 CSV", "Export all CSV"), export).pack(side="left")
    button(actions, T("刪除紀錄", "Delete record"), remove, "danger").pack(side="right")

    def review(*_):
        r = records[pick.current()]
        fit = matches(p, step, r)
        lines = [T("設定相符", "Matching setup") if fit else T("步驟或設定不同，已排除此筆。", "Step or setup differs. Record excluded."),
                 f"{r['experimentId']}  ·  {r['chipId']}  ·  {r['notes']}"]
        if dead:
            lines.append(T("首次到達 → 穩定   ", "First → stable   ") + f"{_fmt(r['firstUl'])} → {_fmt(r['stableUl'])} µL")
            apply_btn.config(state="disabled")
            if fit:
                value, fits = proposal(r)
                lines.append(T("置換量  ", "Displacement  ") + f"{_fmt(step['transitionUl'])} → {value} µL    " +
                             T("合計 ", "Total ") + f"{_fmt(value + step['volumeUl'])} / {_fmt(p['hardware']['usableCapacityUl'])} µL")
                if fits and value != step["transitionUl"]:
                    apply_btn.config(state="normal")
                if not fits:
                    lines.append(T("超出可用容量。", "Exceeds usable capacity."))
        else:
            lines.append(f"{_fmt(r['volumeUl'])} µL  /  {_fmt(r['seconds'])} s     {_fmt(_rate(r))} µL/min")
            if r["massMg"] is not None:
                lines.append(f"{_fmt(r['massMg'])} mg   ·   {_fmt(r['density'])} g/mL")
        detail.config(text="\n".join(lines), fg=TEAL if fit else AMBER)
    pick.bind("<<ComboboxSelected>>", review)
    review()
    return leave


def build(app, parent):
    T = app.T
    active = getattr(app, "tool_tab", "dead")
    tabs = row(parent, pady=(0, 10))

    def switch(key):
        if key != active and leave():
            app.tool_tab = key
            app.refresh()

    for key, title in [("dead", T("置換校正", "Displacement")), ("flow", T("流量校正", "Flow rate")),
                       ("stock", T("試劑與廢液", "Inventory")), ("liquid", T("管路液體", "Line history"))]:
        button(tabs, title, lambda k=key: switch(k), "primary" if active == key else "normal").pack(side="left", padx=(0, 6))
    if active == "stock":
        leave = _stock(app, parent)
    elif active == "liquid":
        leave = _liquid(app, parent)
    else:
        leave = _calibration(app, parent, active)


def acceptance_context(project):
    hw = project["hardware"]
    experiment = project.get("experiment", {})

    def endpoint(key):
        info = hw[key]
        usb = (hw.get("usbPairing") or {}).get(key) or {}
        return dict(port=info["port"], address=info["address"], baudrate=info["baudrate"],
                    model=hw[key + "Model"], serial=usb.get("serial_number"), location=usb.get("location"),
                    vid=usb.get("vid"), pid=usb.get("pid"), hardwareId=usb.get("hardware_id"))

    return dict(experimentId=experiment.get("id", ""), chipId=experiment.get("chipId", ""),
                hardware=dict(pump=endpoint("pump"), valve=endpoint("valve"), paired=bool(hw.get("usbPairing"))))


def validate_acceptance(record, T=lambda zh, en: en):
    r = record
    kind, result = r.get("kind"), r.get("outcome")
    if kind not in ("connection", "position", "stop") or result not in ("pending", "pass", "fail"):
        raise ValueError(T("請選擇項目與結果。", "Choose an item and result."))
    for key, limit in (("operator", 64), ("experimentId", 64), ("chipId", 64), ("notes", 500)):
        if not _text(r.get(key), limit) or not r[key].strip() and (
                key in ("operator", "experimentId") or key == "notes" and result != "pass"):
            raise ValueError(T("請填實驗編號與操作人。待測或未通過時需備註，最多 500 字。",
                               "Enter experiment ID and operator. Pending or failed tests need a note (500 max)."))
    hw = r.get("hardware")
    bad = T("請核對設備設定。", "Check device settings.")
    for name in ("pump", "valve"):
        d = hw.get(name) if isinstance(hw, dict) else None
        if (not isinstance(d, dict) or not _text(d.get("model"), 120) or not _text(d.get("port"), 256)
                or type(d.get("address")) is not int or not 1 <= d["address"] <= 247 or d["address"] == 127
                or d.get("baudrate") not in model.BAUDRATES):
            raise ValueError(bad)
    if result == "pending":
        if r.get("observed") is not False:
            raise ValueError(T("待測項目不可標示為已觀察。", "An untested item cannot be marked observed."))
        return
    a, b = hw["pump"], hw["valve"]
    if (not a["port"].strip() or not b["port"].strip() or
            (a["port"].strip().casefold() == b["port"].strip().casefold() and
             (a["address"] == b["address"] or a["baudrate"] != b["baudrate"] or hw.get("paired")))):
        raise ValueError(bad)
    if r.get("observed") is not True:
        raise ValueError(T("請確認已觀察實體設備。", "Confirm direct observation of the equipment."))
    passed = result == "pass"
    if kind == "connection":
        pair = [r.get("pumpLink"), r.get("valveLink")]
        if (any(x not in ("ok", "unknown", "fail") for x in pair) or pair == ["unknown"] * 2
                or passed and pair != ["ok"] * 2):
            raise ValueError(T("通訊通過須記錄兩台設備的回覆。", "A pass requires both device replies."))
    elif kind == "position":
        for key, low, high in (("positionUl", 0, 250), ("valvePort", 1, 8)):
            value = r.get(key)
            if not (value is None and not passed or type(value) is int and low <= value <= high):
                raise ValueError(T("需為整數，幫浦 0–250 µL，閥位 1–8。通過須有兩項讀值。",
                                   "Use whole pump (0–250 µL) and valve (1–8) readings. A pass needs both."))
    else:
        for key in ("softwareMs", "physicalMs"):
            n = r.get(key)
            if n is None and (not passed or key == "softwareMs"):
                continue
            if type(n) not in (int, float) or not math.isfinite(n) or n < 0:
                raise ValueError(T("請填非負時間。停止測試通過需實測停機時間。", "A pass requires physical stop time. Use nonnegative times."))


def _acceptance_time(record):
    value = record["at"]
    if not _text(value, 48):
        raise ValueError("Invalid observation time")
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None or not 1900 <= stamp.year <= 9998:
        raise ValueError("Expected a timestamp with a time zone")
    return stamp.astimezone(timezone.utc)


def acceptance_view(project, records):
    """Order valid observations by absolute time. Do not change stored or imported data."""
    context = acceptance_context(project)
    outcomes = {}
    ranked = []
    priority = {"fail": 2, "pending": 1, "pass": 0}
    if not isinstance(records, list):
        return [], outcomes, 1
    for record in records:
        if not isinstance(record, dict):
            continue
        try:
            stamp = _acceptance_time(record)
            validate_acceptance(record)
            if not (_text(record.get("id"), 128) and record["id"].strip() and
                    type(record["hardware"].get("paired")) is bool):
                continue
        except (LookupError, TypeError, ValueError, OverflowError):
            continue
        ranked.append((stamp, priority[record["outcome"]], record["id"], record))
    ranked.sort(key=lambda item: item[:3], reverse=True)
    ordered = [item[3] for item in ranked]
    for record in ordered:
        if all(record.get(k) == v for k, v in context.items()):
            outcomes.setdefault(record["kind"], record["outcome"])
    return ordered, outcomes, len(records) - len(ordered)


def _acceptance_csv(records):
    head = "date_utc record_id experiment_id chip_id operator kind outcome physical_observation pump_link valve_link pump_reading_uL valve_port software_ms physical_ms notes paired".split()
    keys = "at id experimentId chipId operator kind outcome observed pumpLink valveLink positionUl valvePort softwareMs physicalMs notes".split()
    devices = ("pump", "valve")
    attributes = "model port address baudrate serial location vid pid hardwareId".split()
    table = [head + [d + "_" + k.replace("hardwareId", "hardware_id") for d in devices for k in attributes]]
    for r in records:
        hw = r["hardware"]
        stamp = _acceptance_time(r).isoformat().replace("+00:00", "Z")
        table.append([stamp] + [r.get(k) for k in keys[1:]] + [hw.get("paired")] + [hw[d].get(k) for d in devices for k in attributes])
    return table


def acceptance(app, parent):
    T = app.T
    context = acceptance_context(app.project)
    stored = app.data.get("acceptance", [])
    records, latest, skipped = acceptance_view(app.project, stored)
    kinds = dict(connection=T("通訊", "Communication"), position=T("位置回讀", "Position readback"), stop=T("停止反應", "Stop response"))
    results = dict(pending=T("待測", "Not tested"), fail=T("未通過", "Failed"), **{"pass": T("通過", "Passed")})
    links = dict(unknown=T("未核對", "Unchecked"), ok=T("收到回覆", "Replied"), fail=T("通訊失敗", "Failed"))

    def fits(r):
        return all(r.get(k) == v for k, v in context.items())

    def endpoints(hw):
        return "    ·    ".join(name + " " + (hw[k]["port"] or "—") + f"  #{hw[k]['address']}  {hw[k]['baudrate']} Bd"
                              for k, name in (("pump", T("幫浦", "Pump")), ("valve", T("閥", "Valve"))))

    def choice(control, values):
        return list(values)[control.current()]

    panel = _box(parent, T("目前實驗與設備", "Current experiment and devices"),
                 T("僅記錄人工觀察，不會控制設備或解除鎖定。", "Manual observations only. No commands or recovery actions."))
    label(panel, "   ·   ".join(filter(None, (context["experimentId"], context["chipId"], endpoints(context["hardware"])))),
          wraplength=785).pack(anchor="w")
    if skipped:
        label(panel, T(f"已保留 {skipped} 筆格式或時間異常的紀錄，不列入驗收結果和匯出檔。",
                       f"Kept {skipped} invalid or undated records. Excluded from results and exports."),
              color=AMBER, wraplength=740).pack(anchor="w")
    bar = row(panel)
    colors = dict(pending=MUTED, fail=RED, **{"pass": TEAL})
    for k, title in kinds.items():
        state = latest.get(k, "pending")
        label(bar, title + "   " + results[state], color=colors[state], bold=True).pack(side="left", padx=(0, 28))
    button(bar, T("設備設定", "Devices"), lambda: app.go("setup")).pack(side="right")
    form = _box(parent, T("登錄觀察", "Record observation"))
    bar = row(form)
    category = _pick(bar, T("項目", "Item"), kinds.values(), 17)
    outcome = _pick(bar, T("結果", "Result"), results.values(), 12)
    operator = _field(bar, T("操作人", "Operator"), app.project.get("experiment", {}).get("operator", ""), 16)
    area = row(form, pady=0)
    readings = {}
    observed = tk.BooleanVar(master=form, value=False)

    def reload(*_):
        for child in area.winfo_children():
            child.destroy()
        observed.set(False)
        readings.clear()
        if choice(outcome, results) == "pending":
            return
        kind = choice(category, kinds)
        group = row(area)
        if kind == "connection":
            readings["pumpLink"] = _pick(group, T("幫浦", "Pump"), links.values())
            readings["valveLink"] = _pick(group, T("閥", "Valve"), links.values())
        elif kind == "position":
            readings["positionUl"] = _field(group, T("柱塞位置 (µL)", "Piston (µL)"))
            readings["valvePort"] = _field(group, T("閥位 (1–8)", "Valve (1–8)"))
        else:
            readings["softwareMs"] = _field(group, T("軟體回覆 (ms)", "Software reply (ms)"))
            readings["physicalMs"] = _field(group, T("實際停機 (ms)", "Physical stop (ms)"))
        ttk.Checkbutton(area, text=T("我已觀察實體設備", "I observed the physical equipment"), variable=observed).pack(anchor="w")

    def switch(*_):
        outcome.current(0)
        reload()

    category.bind("<<ComboboxSelected>>", switch)
    outcome.bind("<<ComboboxSelected>>", reload)
    bar = row(form)
    notes = _field(bar, T("備註", "Notes"), width=47)
    leave = _guard(app, [operator, notes, outcome, category])

    def replace(new):
        if app.busy():
            return
        app.data["acceptance"] = new
        if app.persist():
            app.refresh()
        else:
            app.data["acceptance"] = stored

    def save():
        if context != acceptance_context(app.project):
            return app.error(T("設定已改變，請重新核對。", "Device settings changed. Review the observation again."))
        r = dict(id=str(uuid.uuid4()), at=_now(), **context, kind=choice(category, kinds), outcome=choice(outcome, results),
                 operator=operator.get().strip(), notes=notes.get().strip(), observed=observed.get())
        try:
            for k, widget in readings.items():
                r[k] = choice(widget, links) if k.endswith("Link") else _num(widget, True)
            validate_acceptance(r, T)
        except ValueError as exc:
            return app.error(str(exc) or T("讀值須為非負數。", "Use nonnegative readings."))
        if not isinstance(stored, list):
            return app.error(T("驗收資料異常，未寫入。", "Invalid test records. No changes saved."))
        replace([r] + stored)

    button(bar, T("儲存紀錄", "Save record"), save, "primary").pack(side="left")
    panel = _box(parent, T("歷次驗收", "Test records"))
    if not records:
        label(panel, T("尚無紀錄", "No records"), color=MUTED).pack(anchor="w")
        return
    options = [f"{i}   {_acceptance_time(r):%Y-%m-%d %H:%M:%S} UTC   ·   {kinds[r['kind']]}   ·   "
               f"{results[r['outcome']]}   ·   {r['experimentId']}" for i, r in enumerate(records, 1)]
    select = _pick(row(panel), T("紀錄", "Record"), options, 62)
    detail = label(panel, "", wraplength=760)
    detail.pack(anchor="w", pady=5)

    def review(*_):
        r = records[select.current()]
        reading = results["pending"]
        if r["outcome"] != "pending":
            if r["kind"] == "connection":
                reading = T("幫浦 ", "Pump ") + links[r["pumpLink"]] + T("  ·  閥 ", "  ·  Valve ") + links[r["valveLink"]]
            elif r["kind"] == "position":
                reading = T("柱塞 ", "Piston ") + _fmt(r.get("positionUl")) + " µL  ·  P" + _fmt(r.get("valvePort"))
            else:
                reading = T("軟體 ", "Software ") + _fmt(r.get("softwareMs")) + T(" ms   ·   實際停機 ", " ms   ·   Physical stop ") + _fmt(r.get("physicalMs")) + " ms"
        desc = T("設定相符", "Matching setup") if fits(r) else T("實驗、晶片或設備不同", "Different experiment, chip or devices")
        detail.config(text="\n".join([desc + "   ·   " + "   ·   ".join(filter(None, [r["experimentId"], r["chipId"], r["operator"]])),
                                      endpoints(r["hardware"]), reading, r["notes"]]), fg=TEAL if fits(r) else AMBER)
    select.bind("<<ComboboxSelected>>", review)
    review()

    def remove():
        if leave() and messagebox.askyesno("Microwell Flow", T("確定刪除此筆驗收紀錄？無法復原。", "Permanently delete this test record?"), parent=app.root):
            chosen = records[select.current()]
            replace([r for r in stored if r is not chosen])

    bar = row(panel)
    button(bar, T("匯出 CSV", "Export CSV"), lambda: _export(app, "microwell-acceptance.csv", _acceptance_csv(records))).pack(side="left")
    button(bar, T("匯出 JSON", "Export JSON"), lambda: _export(app, "microwell-acceptance.json",
           dict(format="microwell-acceptance", version=1, exportedAt=_now(), records=records))).pack(side="left", padx=8)
    button(bar, T("刪除紀錄", "Delete record"), remove, "danger").pack(side="right")
