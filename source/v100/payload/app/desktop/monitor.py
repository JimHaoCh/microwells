"""Native, read-only motion view and a disposable run confirmation dialog."""
from copy import deepcopy
from datetime import datetime
import re
from math import ceil

import endpoint066
from desktop import tools, tubing
from desktop.errors import message as translated
from desktop import rate_policy, model, position063, progress063, verify064, quick070
from desktop.flowview import FlowView
from desktop.responsive061 import scale_of, scaled_font

from desktop.widgets import (tk, ttk, card, row, button, label, combo, fmt, clock,
                             FONT, INK, BLUE, TEAL, LINE, WHITE, MUTED, PALE, AMBER, RED)


def _comparison_view(app, state):
    """Keep the recorded hardware snapshot intact, including temporary pairing."""
    snapshot = state.get("projectSnapshot") or app.project
    extra = getattr(app, "transient_pairing", None)
    if (extra and extra[0] == state.get("runId")
            and "usbPairing" not in app.project["hardware"]
            and snapshot["hardware"].get("usbPairing") == extra[1]):
        hw = snapshot["hardware"].copy()
        del hw["usbPairing"]
        return dict(snapshot, hardware=hw)
    return snapshot


def _requirements(p, plan):
    totals = tools.budget(plan)
    for port in sorted(p["ports"], key=lambda v: v["id"]):
        i = port["id"]
        item = (p.get("inventory") or {}).get(str(i), {})
        balance = None
        if (item.get("name") == port["name"] and item.get("role") == port["role"]
                and item.get("availableUl") is not None):
            balance = item["availableUl"] - (item.get("reserveUl") or 0)
        yield port, totals.get(i, 0), balance


def _shortages(p, plan):
    return [f"P{port['id']}" for port, needed, usable in _requirements(p, plan)
            if needed and usable is not None and needed > usable]


def _checks(T, project, prime):
    if prime:
        inlets = tubing.chip_ports(project)
        note = (T(f"{inlets} 另行手動排氣。", f"Prime {inlets} manually.") if inlets else
                T("尚未設定晶片入口。", "No chip inlet configured."))
        return [
            ("primeRouting", T("已確認來源與 P8 廢液管路。", "I verified the source and waste route to P8.")),
            ("primeZero", T("已確認柱塞在零位，設備可開始。", "I verified the pump is at zero and ready.")),
            ("primeWaste", T("已確認廢液空間足夠。", "I checked waste space. ") + note),
        ]
    used = sorted({s["chipPort"] for s in project["steps"] if s["type"] in ("infuse", "chip_rinse")})
    inlets = " / ".join(f"P{i}" for i in used)
    primed = (T(f"已確認幫浦歸零、管路預充及 {inlets} 手動排氣。",
                f"I verified zero, line preparation and manual priming of {inlets}.") if used else
              T("已確認幫浦歸零及管路預充。", "I verified zero position and line preparation."))
    route = T("已確認孔位、管路、試劑餘量與廢液空間。", "I verified ports, tubing, supply and waste capacity.")
    if any(s["type"] == "chip_rinse" for s in project["steps"]):
        route = T("已核對管路、液量及廢液空間，晶片出口暢通並通往外部廢液。",
                  "Routing, supply and waste space checked. Chip outlet open to external waste.")
    return [
        ("routing", route),
        ("primed", primed),
        ("pulsed", T("已核對抽排方向、流率與管路置換量。", "I verified flow direction, rates and line displacement.")),
    ]


def _review_text(T, wiring, p, plan, *, compact=False, current_port=None):
    """Describe the actual snapshot reviewed, never the draft behind the dialog."""
    h, exp = p["hardware"], p.get("experiment") or {}
    prime = bool(plan.get("strokes"))
    parts = [p["name"]]
    identity = [(T("實驗", "Experiment"), exp.get("id")), (T("晶片", "Chip"), exp.get("chipId")),
                (T("操作者", "Operator"), exp.get("operator"))]
    fields = [f"{label}  {value or '—'}" for label, value in identity if value or not compact]
    if fields:
        parts.append("    ·    ".join(fields))
    if any(s["type"] == "chip_rinse" for s in p["steps"]):
        rinse = sum(s["volumeUl"] * s["cycles"] for s in p["steps"] if s["type"] == "chip_rinse")
        parts += [T(f"晶片清洗   P7 → P1   {fmt(rinse)} µL  ·  請確認晶片出口暢通並接至外部廢液。停泵不會封閉流路，請留意虹吸。",
                    f"Chip rinse   P7 → P1   {fmt(rinse)} µL  ·  Keep chip outlet open to external waste. Stopping the pump does not seal the path or prevent siphoning.")]
    if exp.get("notes"):
        parts.append(exp["notes"])
    parts.append(T("兩個獨立 USB 轉接器", "Separate USB adapters") if wiring == "isolated" else
                 T("共用 RS485 匯流排", "Shared RS485 bus") if wiring == "shared" else
                 T("尚未確認接線", "Unconfirmed wiring"))
    endpoints = []
    for device, name in (("pump", T("幫浦", "Pump")), ("valve", T("切換閥", "Valve"))):
        endpoint = h[device]
        line = f"{name}    {endpoint['port'] or '—'}"
        if not compact:
            line += f"     ID {endpoint['address']}     {endpoint['baudrate']} Bd"
        endpoints.append(line)
    parts.append(("   ·   " if compact else "\n").join(endpoints))
    parts.append(T("啟動時重新核對 USB 配對。", "USB bindings will be checked again on start.") if h.get("usbPairing")
                 else T("無 USB 配對紀錄，請核對實體接線。", "No saved USB pairing. Verify both connections."))
    parts += [f"{T('可用容量', 'Usable capacity')}    {fmt(h['usableCapacityUl'])} µL",
              f"{T('預估時間', 'Estimated time')}    {clock(plan['totalSeconds'])}   " +
              T("不含切閥、通訊與人工確認。", "Excludes switching, communication and manual checks.")]
    if prime:
        parts += [T("分段排往 P8。柱塞行程量不等於實際排液量。", "P8 only. Piston travel does not measure liquid discharge."),
                  T("各段行程 (µL)    ", "Strokes (µL)    ") + " + ".join(map(fmt, plan["strokes"]))]
    else:
        if any(s["type"] in ("infuse", "wash", "chip_rinse") for s in p["steps"]):
            limit = endpoint066.tolerance(h)
            band = f"±{limit}" if limit else "0"
            parts.append(T(f"X1 雙 USB 自動抽液容許誤差  {band} µL。原目標解除、位置與新目標一致且停穩才採用。",
                           f"X1 dual USB · Automatic draw tolerance  {band} µL. Accept only a stopped piston at its verified, released endpoint."))
        parts.append(f"{T('新試劑','New dose')}  {fmt(plan['totalDoseUl'])} µL   ·   "
                     f"{T('前段置換','Displacement')}  {fmt(plan['totalTransitionUl'])} µL")
    parts += [f"{T('直接排廢','Direct waste')}   {fmt(plan['totalWasteUl'])} µL",
              "", T("孔位與預估用量  ·  未填餘量須人工確認", "Port requirements  ·  Check unknown balances manually")]
    roles = dict(chip=T("晶片", "Chip"), wash=T("清洗", "Wash"), waste=T("廢液", "Waste"),
                 reagent=T("試劑", "Reagent"), unused=T("未使用", "Unused"))
    # Include active endpoints even when an inlet has no budgeted volume.
    involved = {current_port}
    for step in p["steps"]:
        involved.update(step.get(k) for k in ("sourcePort", "chipPort", "washPort", "wastePort"))
    if prime:
        involved.add(8)
    for port, amount, balance in _requirements(p, plan):
        i = port["id"]
        if compact and i not in involved and not amount:
            continue
        suffix = ""
        if amount:
            available = T("可用空間", "Free space") if port["role"] == "waste" else T("可用", "Available")
            shown = f"{fmt(balance)} µL" if balance is not None else T("待確認", "Unconfirmed")
            suffix = f"     {T('預計','Required')} {fmt(amount)} µL   /   {available} {shown}"
            if balance is not None and amount > balance:
                suffix += T("  【不足】", "  [Insufficient]")
        parts.append(f"P{i}    {roles[port['role']]}    {port['name']}{suffix}")
    parts.extend(["", T("逐步核對", "Step review")])
    for i, s in enumerate(p["steps"], 1):
        kind = s["type"]
        if kind == "infuse":
            detail = (f"P{s['sourcePort']} → P{s['chipPort']}   "
                      f"{T('置換','Displace')} {fmt(s['transitionUl'])} + {T('新液','new')} {fmt(s['volumeUl'])} µL")
            if s.get("conditioningCycles"):
                detail += f"   {T('預洗','Condition')} {fmt(s['conditioningUl'])} µL × {s['conditioningCycles']} → P{s['wastePort']}"
        elif kind == "chip_rinse":
            detail = T("晶片清洗", "Chip rinse") + f"   P{s['washPort']} → P{s['chipPort']}   {fmt(s['volumeUl'])} µL × {s['cycles']}"
        elif kind == "wash":
            detail = f"P{s['washPort']} → P{s['wastePort']}   {fmt(s['volumeUl'])} µL × {s['cycles']}"
        elif kind == "prime":
            detail = f"P{s['sourcePort']} → P8   {fmt(s['volumeUl'])} µL"
        elif kind == "wait":
            detail = f"{T('等待','Wait')}   {fmt(s['durationSec'])} s    {s.get('label', '')}"
        else:
            detail = f"{T('人工確認','Checkpoint')}   {s['label']}"
        if kind in ("infuse", "wash", "prime", "chip_rinse"):
            detail += (f"    {T('吸 / 排','Draw / deliver')}   {fmt(s.get('aspirateFlowUlMin', s['flowUlMin']))}"
                       f" / {fmt(s['flowUlMin'])} µL/min")
        parts.append(f"{i:02d}    {detail}")
    return "\n".join(parts)


def _fresh_x1_plan(app, project, plan, x1_check):
    """Display permission only. The runner rechecks the actual discharge and hardware."""
    import executor
    import manual034
    if (type(x1_check) is not manual034.Check or app.wiring != "isolated"
            or getattr(app, "preview", False) or getattr(app, "resume_source060", None)
            or plan.get("strokes") or plan.get("projectSnapshot") != project):
        return False
    # The fresh binding is committed to the run copy only after Start.
    config = deepcopy(project["hardware"])
    config.setdefault("usbPairing", x1_check.binding)
    try:
        executor._x1_profile(config, x1_check)
    except (executor.ExecutionError, ValueError, KeyError, TypeError):
        return False
    return True


def can_offer_auto_home(app, project, plan, x1_check):
    from desktop import rc_steps
    if not _fresh_x1_plan(app, project, plan, x1_check) or not rc_steps.mapped(project):
        return False
    return any(a.get("type") == "dispense" and a.get("portId") == 8
               and a.get("phase") in ("wash", "conditioning") and a.get("pistonToUl") == 0
               for a in plan.get("actions", ()))


def can_offer_auto_comm(app, project, plan, x1_check):
    """Opt in to read-only endpoint checks independently of the P8 action."""
    return _fresh_x1_plan(app, project, plan, x1_check) and any(
        a.get("type") == "dispense" and a.get("phase") in ("delivery", "chip_rinse", "wash", "conditioning")
        and type(a.get("portId")) is int and 1 <= a["portId"] <= 8 and a.get("pistonToUl") == 0
        for a in plan.get("actions", ()))


def can_offer_auto_p1_waste(app, project, plan, x1_check):
    """Consent to a physical diversion applies to a fresh P1 discharge only."""
    if not _fresh_x1_plan(app, project, plan, x1_check):
        return False
    from p1waste085 import eligible_project
    actions = plan.get("actions")
    try:
        if not eligible_project(project) or not actions or actions != model.plan(project)["actions"]:
            return False
    except (ValueError, KeyError, TypeError):
        return False
    return any(a.get("type") == "dispense" and a.get("phase") in ("delivery", "chip_rinse")
               and type(a.get("portId")) is int and a["portId"] == 1
               and type(a.get("pistonToUl")) is int and a["pistonToUl"] == 0
               and a.get("pistonFromUl", 0) > 0 for a in actions)


def review(app, project, plan, *, x1_check=None):
    """One explicit review for this snapshot. Only Start can submit these permissions."""
    T = app.T
    problem = rate_policy.explain(project, app.lang)
    if problem:
        app.error(problem)
        return None
    prime = bool(plan.get("strokes"))
    # Both views describe exactly the same candidate captured before showing
    # the modal. Switching views cannot authorize or change a check.
    reports = [_review_text(T, app.wiring, project, plan, compact=compact,
                            current_port=x1_check.position if x1_check is not None else None)
               for compact in (True, False)]
    checks = _checks(T, project, prime)
    if x1_check is not None:
        checks.append(("confirmX1", T("已核對 X1 八通閥銘牌及接線，僅本次允許類型 1 聯動。",
                                     "I verified the 8-port X1 label and wiring. Allow Type 1 for this run only.")))
        info = T("本次鎖定兩個 USB 轉接器，執行前會再次核對。", 
                 "Both USB adapters will be bound for this run and checked again.")
        missing = T("無 USB 配對紀錄，請核對實體接線。", "No saved USB pairing. Verify both connections.")
        x1_notice = (f"HC-JYF-X1-1.6-8-4-R    ·    {T('類型', 'Type')} 1    ·    P{x1_check.position}\n"
                     + T("請確認實體為八通閥。類型碼無法證明孔數。",
                         "Confirm eight physical ports. Type 1 alone cannot establish the port count.") + "\n")
        reports = [x1_notice + text.replace(missing, info) for text in reports]
    shortage = _shortages(project, plan)
    title = T("實機分段排氣前核對", "Hardware priming review") if prime else T("實機執行前核對", "Hardware run review")
    dialog = tk.Toplevel(app.root, bg=WHITE)
    # On Windows, mapping a transient can dispatch an event before the
    # review controls are built. Never expose an incomplete review dialog.
    dialog.withdraw()
    dialog.title(title)
    dialog.transient(app.root)
    dialog.minsize(min(620, dialog.winfo_screenwidth()-40), min(round(475*scale_of(dialog)), dialog.winfo_screenheight()-90))
    body = tk.Frame(dialog, padx=18, pady=14, bg=WHITE)
    body.pack(fill="both", expand=True)
    label(body, title, size=14, color=INK, bold=True).pack(anchor="w")
    notice = T("先確認下列現場條件。核對不會啟動設備，按「啟動實機」才會開始。", "Review the setup below. Only Start will operate the equipment.")
    _wrap(label(body, notice, color=AMBER, wraplength=540)).pack(fill="x")
    if shortage:
        _wrap(label(body, T("餘量或廢液空間不足，請核對存量。", "Insufficient supply or waste space. Check inventory. ")
              + " / ".join(shortage), color=RED, bold=True, wraplength=540)).pack(fill="x")
    result = None
    reviewed = None
    custom = False
    # Never reuse consent after a plan, device, wiring or inventory change.
    original = deepcopy((project, plan, app.wiring, x1_check))
    # Optional and deliberately outside the required gates. Never persist a Tk
    # variable or a consent value on the application, draft or resume record.
    home = tk.BooleanVar(dialog, False) if can_offer_auto_home(app, project, plan, x1_check) else None
    comm = tk.BooleanVar(dialog, False) if can_offer_auto_comm(app, project, plan, x1_check) else None
    divert = tk.BooleanVar(dialog, False) if can_offer_auto_p1_waste(app, project, plan, x1_check) else None

    offered = {key: (var, name) for key, var, name in (
        ("autoCommResume", comm, T("通訊恢復後續跑", "auto-resume after link recovery")),
        ("autoP8Home", home, T("P8 排廢光電復位", "P8 waste return")),
        ("autoP1WasteRecovery", divert, T("P1 轉 P8 復原", "P1 to P8 recovery")),
    ) if var is not None}

    def selection():
        return tuple(k for k, (v, _) in offered.items() if not custom or v.get())

    def accept():
        nonlocal result
        if reviewed is None or reviewed != selection() or shortage or result is not None:
            return
        if (project, plan, app.wiring, x1_check) != original or _shortages(project, plan):
            dialog.destroy()
            app.error(T("流程或設備資料已變更，請重新核對。",
                        "Protocol or device details changed. Review again."))
            return
        # Build the established executor contract only at explicit Start.
        # Application and runner still validate each requested permission.
        result = {k: True for k, _ in checks}
        result.update({k: True for k in reviewed})
        dialog.destroy()

    actions = tk.Frame(body, bg=WHITE)
    actions.pack(side="bottom", fill="x", pady=(8, 0))
    start = button(actions, T("啟動實機排氣", "Start hardware priming") if prime else
                   T("啟動實機", "Start hardware"), accept, "start", state="disabled")
    start.pack(side="right")
    cancel = button(actions, T("取消", "Cancel"), dialog.destroy)
    cancel.pack(side="right", padx=8)
    controls = tk.Frame(body, bg=WHITE)
    controls.pack(side="bottom", fill="x", pady=(6, 0))
    status = label(controls, "", color=TEAL, bold=True, wraplength=220)

    def update_consent():
        keys = selection()
        physical = "autoP8Home" in keys or "autoP1WasteRecovery" in keys
        lines = []
        if keys:
            lines.append(T("按「一鍵核對」即授權本次使用    ", "Confirm review authorizes for this run only    ") + "  ·  ".join(offered[k][1] for k in keys))
            if physical:
                lines.append(T("我會全程在場。P8 已隔離晶片與試劑、無壓，通往暢通且容量足夠的開放廢液桶。",
                               "I will stay present. P8 is isolated from the chip and reagents and drains freely, without pressure, to vented waste with enough capacity."))
                lines.append(T("持續 26844、停穩且無警報才復原。每行程最多光電復位一次，送出後無法中止。",
                               "For persistent 26844 at rest without alarms only. One optical return per stroke at most. Cannot be stopped once sent."))
                if "autoP1WasteRecovery" in keys:
                    lines.append(T("轉至 P8 後會留在 P8，直到下次排程切閥。",
                                   "After diversion the valve stays at P8 until the next scheduled switch."))
            lines.append(T("六輪核實回零、停穩、閥位正確且無警報後才續跑。實際液量待核實，不補打。",
                           "Resume after six checks confirm zero, standstill, the correct port and no alarms. Volume unverified. No top-up."))
        elif offered:
            lines.append(T("本次不授權額外自動續跑、切閥或復位。", "No optional auto-resume, diversion or return for this run."))
        consent.configure(text="\n".join(lines))
        ready = reviewed is not None and reviewed == keys and not shortage
        start.configure(state="normal" if ready else "disabled")
        verify.configure(text=T("取消核對", "Undo review") if ready else T("一鍵核對", "Confirm review"),
                         style="TButton" if ready else "Primary.TButton")
        status.configure(text=(T("存量不足，無法啟動", "Insufficient capacity") if shortage else
                               T("已核對，尚未啟動", "Reviewed · Idle") if ready else
                               T("待核對", "Not reviewed")), fg=RED if shortage else TEAL if ready else MUTED)

    def invalidate():
        nonlocal reviewed
        reviewed = None
        update_consent()

    def confirm():
        nonlocal reviewed
        if shortage:
            return
        reviewed = selection() if reviewed is None else None
        update_consent()

    def customize():
        nonlocal custom
        custom = not custom
        for v, _ in offered.values():
            v.set(False)
        if custom:
            pane.pack(side="bottom", fill="x", before=area)
            viewport.yview_moveto(0)
        else:
            pane.pack_forget()
        settings.configure(text=T("返回全部授權", "Use all options") if custom else
                                T("自訂復原", "Customize recovery"))
        invalidate()

    verify = button(controls, T("一鍵核對","Confirm review"), confirm, "primary",
                    state="disabled" if shortage else "normal")
    verify.pack(side="right")
    if offered:
        settings = button(controls, T("自訂復原","Customize recovery"), customize, "flat")
        settings.pack(side="left", padx=(0,8))
    _wrap(status).pack(side="left", fill="x", expand=True)
    # The default view contains no individual tick boxes. Keep essential
    # physical conditions on screen, separate from the scrollable run report.
    physical_text = "  ".join(text for _, text in checks)
    setup = _wrap(label(body, physical_text, color=INK, wraplength=700))
    setup.pack(fill="x", pady=(6,4))
    consent = _wrap(label(body, "", color=AMBER, wraplength=700))
    if offered:
        consent.pack(fill="x", pady=(0,4))
    update_consent()
    content = tk.Frame(body, bg=WHITE)
    content.pack(fill="both", expand=True)
    if offered:
        pane = tk.Frame(content, bg=WHITE)
        viewport = tk.Canvas(pane, bg=WHITE, highlightthickness=0, bd=0, width=1,
                             height=round(140 * scale_of(dialog)), yscrollincrement=1)
        scroller = ttk.Scrollbar(pane, orient="vertical", command=viewport.yview)
        scroller.pack(side="right", fill="y")
        viewport.configure(yscrollcommand=scroller.set)
        viewport.pack(side="left", fill="both", expand=True)
        checklist = tk.Frame(viewport, bg=WHITE)
        window = viewport.create_window(0, 0, anchor="nw", window=checklist)

    # ttk checkbuttons do not wrap. Reflow at word or CJK glyph boundaries
    # without replacing the widget or invalidating an operator's selection.
    from tkinter.font import Font
    box_font = Font(root=dialog, font=ttk.Style(dialog).lookup("TCheckbutton", "font") or (FONT,10))
    boxes = []
    if comm is not None:
        caption = T("選用｜通訊異常後自動續跑（僅本次）。排液末端若 STOP 未送出或未收到回覆，"
                    "連續六輪唯讀核對回零、停穩、閥位正確且無警報後即續跑。實際排液量待核實，不補液。",
                    "Optional · Auto-resume after a communication fault for this run. At each discharge endpoint, "
                    "even if STOP was withheld or its reply was lost, resume after six consecutive read-only checks confirm zero, "
                    "standstill, correct valve position and no alarms. Volume unverified. No top-up.")
        box = ttk.Checkbutton(checklist, text=caption, variable=comm, command=invalidate)
        box.pack(side="bottom", anchor="w", pady=3)
        boxes.append((box, caption))
    if divert is not None:
        caption = T("選用｜P1 轉 P8 復原（僅本次）。P1 排液末端持續 26844，停穩且無警報才轉 P8。"
                    "必要時光電復位一次，送出後無法中止。六輪核實回零停穩後存檔續跑，晶片到液量待核實，不補打。"
                    "我會全程在場，已確認 P8 與晶片及試劑隔離、無壓、管路暢通，通往容量足夠的開放廢液桶。",
                    "Optional · P1 to P8 recovery for this run. Switch to P8 only for persistent 26844 at the P1 "
                    "discharge endpoint, stopped with no alarms. One optical return if needed. Cannot be stopped once sent. "
                    "Log and resume after six checks confirm zero and standstill. Chip volume unverified. No top-up. "
                    "I will stay present. I verified P8 is isolated from the chip and reagents, unpressurized, "
                    "and drains freely to vented waste with enough capacity.")
        box = ttk.Checkbutton(checklist, text=caption, variable=divert, command=invalidate)
        box.pack(side="bottom", anchor="w", pady=3)
        boxes.append((box, caption))
    if home is not None:
        caption = T("選用｜P8 自動光電復位（僅本次）。排廢持續 26844 且停穩、無警報時，每行程最多一次。"
                    "送出後無法中斷，核實回零停穩後續跑，不補液。"
                    "我會全程在場，已確認 P8 與晶片及試劑隔離、無壓、管路暢通，接至容量足夠的開放廢液桶。",
                    "Optional · P8 auto Hard Return for this run. Once per P8 waste stroke if 26844 persists, "
                    "stopped with no alarms. Cannot be stopped once sent. Resume after verified zero and standstill. "
                    "No top-up. I will stay present. I verified P8 is isolated from the chip and reagents, unpressurized, "
                    "and drains freely to vented waste with enough capacity.")
        box = ttk.Checkbutton(checklist, text=caption, variable=home, command=invalidate)
        box.pack(side="bottom", anchor="w", pady=3)
        boxes.append((box, caption))
    last_width = [None]
    def wrap_checks(ev):
        width = max(120, ev.width - 52)
        if width == last_width[0]:
            return
        last_width[0] = width
        for box, caption in boxes:
            lines, line = [], ""
            for piece in re.findall(r"[a-zA-Z0-9-]+|.", caption):
                if line and box_font.measure(line + piece) > width:
                    lines.append(line.rstrip())
                    line = ""
                if line or not piece.isspace():
                    line += piece
            box.configure(text="\n".join(lines + [line]))
    if offered:
        def resize_list(event):
            if event.widget is viewport:
                viewport.itemconfigure(window, width=event.width)
                wrap_checks(event)
            total = checklist.winfo_reqheight()
            limit = max(68, min(round(160 * scale_of(dialog)), content.winfo_height() - round(90 * scale_of(dialog))))
            viewport.configure(height=min(total, limit),
                               scrollregion=(0, 0, viewport.winfo_width(), total))

        def scroll(event):
            viewport.yview_scroll(-42 if event.delta > 0 else 42, "units")
            return "break"

        def show_focused(event):
            # A keyboard user must be able to inspect every checkbox label.
            y, h = event.widget.winfo_y(), event.widget.winfo_height()
            top = viewport.canvasy(0)
            if y < top or y + h > top + viewport.winfo_height():
                viewport.yview_moveto(y / max(1, checklist.winfo_reqheight()))

        for widget in (content, viewport, checklist):
            widget.bind("<Configure>", resize_list, add="+")
        for widget in (viewport, checklist, *(box for box, _ in boxes)):
            widget.bind("<MouseWheel>", scroll, add="+")
        for box, _ in boxes:
            box.bind("<FocusIn>", show_focused, add="+")
    area = tk.Frame(content, bg=WHITE)
    area.pack(fill="both", expand=True, pady=10)
    summary = tk.Text(area, width=76, height=14, font=scaled_font(area, (FONT, 10)), padx=12, pady=8, spacing3=3,
                      bg=PALE, fg=INK, wrap="word", relief="flat")
    bar = ttk.Scrollbar(area, orient="vertical", command=summary.yview)
    summary.configure(yscrollcommand=bar.set)
    bar.pack(side="right", fill="y")
    summary.pack(fill="both", expand=True)
    full = [False]
    def show_review():
        summary.configure(state="normal")
        summary.delete("1.0","end")
        summary.insert("end", reports[int(full[0])])
        summary.configure(state="disabled")
        summary.yview_moveto(0)
        more.configure(text=T("返回重點", "Key details") if full[0] else T("完整明細", "Full details"))
    def toggle_review():
        full[0] = not full[0]
        show_review()
    more = button(actions, "", toggle_review, "flat")
    more.pack(side="left")
    show_review()
    dialog.bind("<Escape>", lambda e: dialog.destroy())
    dialog.bind("<F12>", lambda e: dialog.destroy())
    dialog.update_idletasks()
    width = (max(680, round(820 * scale_of(dialog))) if home is not None or comm is not None
             else max(dialog.winfo_reqwidth(), 680))
    width = min(width, dialog.winfo_screenwidth()-36)
    height = min(max(dialog.winfo_reqheight(), round((670 if offered else 570) * scale_of(dialog))), dialog.winfo_screenheight()-90)
    dialog.geometry(f"{width}x{height}+{(dialog.winfo_screenwidth()-width)//2}+{(dialog.winfo_screenheight()-height)//2}")
    def present(event):
        if event.widget is dialog:
            dialog.update_idletasks()
    dialog.bind("<Map>", present, add="+")
    dialog.deiconify()
    dialog.grab_set()
    cancel.focus_set()
    dialog.wait_window()
    return result


def _progress(s, steps):
    """Keep the original progress/remaining interface for existing callers."""
    p = progress063.progress(s, steps)
    return p.overall, 0 if p.overall == 1 else None


def _step_caption(T, step):
    typ = step.get("type")
    p = lambda key: "P"+str(step.get(key, "?"))
    if typ == "infuse":
        return T("注入", "Infuse")+f"   {p('sourcePort')} → {p('chipPort')}"
    if typ == "chip_rinse":
        return T("晶片清洗", "Chip rinse")+f"   {p('washPort')} → {p('chipPort')}"
    if typ == "wash":
        return T("清洗至廢液", "Wash to waste")+f"   {p('washPort')} → {p('wastePort')}"
    if typ == "prime":
        return T("排氣", "Prime")+f"   {p('sourcePort')} → P8"
    if typ == "wait":
        return T("停泵等待", "Hold")+f"   {fmt(step.get('durationSec'))} s"
    return T("人工確認", "Checkpoint")


def _local_time(value, *, precise=False):
    """Keep an unknown sampling time unknown. Never substitute a STOP timestamp."""
    try:
        stamp = datetime.fromisoformat(value)
        if not stamp.tzinfo:
            return ""
        stamp = stamp.astimezone()
        return stamp.strftime("%m/%d %H:%M:%S.%f")[:-3] if precise else stamp.strftime("%m/%d %H:%M:%S")
    except (ValueError, TypeError, OverflowError, OSError):
        return ""


def _service(app, s):
    """Visit-local display annotation only. No serial operations or latch updates."""
    source = s
    if "recoveryEvents" not in s:
        record = getattr(getattr(app, "runner", None), "record", None)
        if not record or not s.get("runId"):
            return {}
        try:
            from run_record import validate_run_id
            validate_run_id(s["runId"])
            source = record._read_recovery(s["runId"])
        except (OSError, TypeError, ValueError, AttributeError, RecursionError):
            return {}
    items = source.get("recoveryEvents")
    if source.get("recoveryEventsDamaged") or not isinstance(items, list) or not items:
        return {}
    latest = items[-1]
    if not isinstance(latest, dict) or latest.get("runId", s.get("runId")) != s.get("runId"):
        return {}
    return latest


def _home_pending(service):
    return (service.get("action") == "home"
            and service.get("kind") in ("service_unconfirmed", "service_intent"))


def _port(port):
    return f"P{port}" if type(port) is int and 0 <= port <= 8 else "—"


def _returning(s):
    """Position and target are zero but the controller still owes its end checks.

    A fresh sample can reach the UI while the worker is checking the valve,
    before pumpVerification or matchingPumpSamples has caught up. No counters
    or operator actions are derived from this display predicate.
    """
    return (s.get("state") == "running" and s.get("motion") == "dispense"
            and s.get("pumpVerification") in ("tracking", "near_target", "confirming")
            and not any(s.get(k) for k in ("checkpoint", "faultDevice", "error", "recoveryRequired"))
            and all(type(s.get(k)) is int and s[k] == 0
                    for k in ("requestedTargetUl", "pumpPositionUl", "pumpTargetUl"))
            and not position063.anomaly(s))


def _return_detail(T, s):
    age = s.get("pumpAgeSeconds")
    if type(age) not in (float, int) or not 0 <= age <= .5:
        return T("等待最新回讀，尚未確認停穩。", "Awaiting fresh readings. Stop not confirmed.")
    motion, count = s.get("pumpMotion"), s.get("matchingPumpSamples")
    if type(motion) is int and motion == 1:
        return T("柱塞回報零點，幫浦仍回報運動。正在確認停穩。",
                 "Zero reported. The pump still reports motion. Checking for a stop.")
    if type(motion) is int and motion == 0 and type(count) is int and count in (1, 2):
        return T(f"柱塞回報零點，停穩核對 {count}/2。請等待本次核對完成。",
                 f"Zero reported. Stopped readings {count}/2. Awaiting final checks.")
    return T("柱塞回報零點，正在確認停穩。", "Zero reported. Checking for a stop.")


def _amount_pending(s):
    """Do not present the last pre-zero display estimate as an actual shortage."""
    if s.get("state") == "running":
        return (_returning(s) or
                (s.get("motion") == "dispense" and s.get("requestedTargetUl") == 0
                 and s.get("pumpVerification") in ("rechecking", "reviewing_zero")))
    return (s.get("state") in ("fault", "interrupted", "stopped", "stopping")
            and s.get("interruptedMotion") == "dispense")


def _endpoint_reason(s):
    """Only the latest *matching* stroke can explain a live check or a fault.

    A rinse may repeat the very same step, port and target. The retained
    endpoint record from an earlier cycle is not evidence for the next one.
    """
    event = s.get("pumpEndpointCheck")
    active = s.get("state") == "running"
    if not isinstance(event, dict) or not (active or s.get("state") in ("fault", "interrupted")):
        return ""
    direction = s.get("motion" if active else "interruptedMotion")
    port = s.get("motionPort" if active else "interruptedPort")
    target, index = s.get("requestedTargetUl"), s.get("strokeIndex")
    if (direction not in ("aspirate", "dispense") or not s.get("stepId")
            or event.get("stepId") != s["stepId"]
            or type(index) is not int or index < 1 or type(event.get("strokeIndex")) is not int
            or event["strokeIndex"] != index
            or type(port) is not int or not 1 <= port <= 8 or type(event.get("port")) is not int
            or event["port"] != port
            or type(target) is not int or type(event.get("targetUl")) is not int
            or event["targetUl"] != target):
        return ""
    reason = event.get("reason")
    if active:
        if reason == "verified_after_retry" and (s.get("matchingPumpSamples") != 2
                or s.get("pumpPositionUl") != target or s.get("pumpMotion") != 0):
            return ""
        states = {"rechecking": ("rechecking",), "readback": ("near_target", "confirming", "tracking"),
                  "verified_after_retry": ("verified",)}
        return reason if isinstance(reason, str) and s.get("pumpVerification") in states.get(reason, ()) else ""
    if s.get("faultDevice") == "valve" or (s.get("faultTransaction") or {}).get("function") == 6:
        return ""
    if reason == "stalled_short":
        pos = s.get("pumpPositionUl")
        if (type(pos) is not int or not 1 <= abs(pos - target) <= 3 or s.get("pumpMotion") != 0
                or event.get("positionUl") != pos or event.get("motion") != 0):
            return ""
    if reason in ("stalled_short", "position_timeout") and not s.get("faultTransaction"):
        return reason
    return reason if reason in ("recheck_unavailable", "recheck_failed") else ""


def _phase(T, s):
    """Only describe the recorded direction. Planned or interrupted != moving."""
    historical = s.get("state") in ("stopping", "stopped", "fault", "interrupted")
    motion = s.get("interruptedMotion" if historical else "motion")
    port = _port(s.get("interruptedPort" if historical else "motionPort"))
    if motion == "select":
        return T("切換至 ", "Select ") + port
    if motion in ("aspirate", "dispense"):
        action = T("抽液", "Draw") if motion == "aspirate" else T("排液", "Dispense")
        if motion == "dispense" and s.get("phase") == "delivery":
            action = (T("置換管路", "Displace") if s.get("deliveryStage") == "transition"
                      else T("注入新液", "Deliver") if s.get("deliveryStage") == "formal" else T("注入", "Infuse"))
        if not historical:
            review = verify064.active(s)
            if review:
                return f"{port} {action}  ·  " + verify064.caption(T, review, live=True)
            if s.get("pumpVerification") == "reviewing_zero":
                return f"{port} {action}  ·  " + T("唯讀核對零點", "Read-only zero check")
            if _returning(s):
                return f"{port} {action}  ·  " + T("回零確認中", "Checking zero return")
            check = {
                "near_target": T("接近目標", "Near target"),
                "rechecking": T("重新讀取狀態", "Rechecking status"),
                "checking_release": T("核對停穩及原目標解除", "Checking stop and target release"),
                "released": T("已採用回讀位置", "Using verified position"),
                "confirming": T("核對到位", "Verifying target"),
                "verified": T("到位已核對", "Target verified"),
            }.get(s.get("pumpVerification"))
            reason = _endpoint_reason(s)
            register = s["pumpEndpointCheck"].get("register") if reason else None
            subject = _topic(T, register) or T("狀態", "status")
            check = {
                "rechecking": T(f"正以唯讀方式重新讀取{subject}", f"Rechecking {subject} without resending the move"),
                "readback": T("重查已收到回覆，仍須兩次核對到位", "Reply received. Two stopped readings at target required"),
                "verified_after_retry": T("重查後已核對本段到位", "This stroke verified after recheck"),
            }.get(reason, check)
            if check:
                action += "  ·  " + check
        return f"{port} {action}"
    return {
        "preflight": T("核對裝置與位置", "Checking devices and positions"),
        "preparation": T("準備抽液", "Prepare draw"), "delivery": T("注入", "Delivery"),
        "checkpoint": T("等待人工確認", "Checkpoint"), "select": T("核對閥位", "Check valve"),
        "wait": T("停泵等待", "Hold"), "conditioning": T("試劑預洗", "Conditioning"),
        "chip_rinse": T("晶片清洗", "Chip rinse"), "wash": T("清洗至廢液", "Wash to waste"),
        "prime": T("分段排氣", "Priming"),
    }.get(s.get("phase"), "")


def _topic(T, register):
    if type(register) is int:
        return {3: T("柱塞位置", "piston position"), 7: T("速度與運動", "speed and motion"),
                27: T("識別與警報", "identity and alarm")}.get(register)


def _stop_status(T, s, *, include_warning=True):
    post = s.get("postStopReadback")
    if not isinstance(post, dict):
        post = {}
    warning = verify064.motion_warning(T, s)
    if s.get("state") == "stopping" and not warning:
        return T("正處理停止要求，請留意實機。", "Processing the stop request. Watch the devices.")
    if s.get("stopAcknowledged") is True:
        ack = T("STOP 已回覆", "STOP acknowledged")
    elif s.get("stopWritePrevented"):
        ack = T("STOP 未送出", "STOP not sent")
    elif s.get("stopAttempted") or warning:
        ack = T("STOP 回覆未確認", "STOP reply unconfirmed")
    else:
        return ""
    if warning or isinstance(s.get("postStopReview"), dict) or isinstance(s.get("postStopPosition"), dict):
        prefix = warning + "\n" if warning and include_warning else ""
        return prefix + f"{ack}  ·  " + verify064.motion_note(T, s)
    if post.get("pumpMotion") == 1:
        flag = T("柱泵仍回報運動，請立即檢查", "Pump still reports motion. Check immediately")
    elif (post.get("reportedStopped") is True and post.get("samples") == 2
          and post.get("pumpMotion", 0) == 0 and not post.get("error")):
        flag = T("柱泵回報停止（2 次）", "Pump reports stopped (2 readings)")
    else:
        flag = T("柱泵停機未核實", "Pump stop unverified")
    return f"{ack}  ·  {flag}"


def _range_notice(T, fault):
    """Out-of-range register words are evidence, never volumes or top-up estimates."""
    raw, target = fault.get("raw"), fault.get("targetRaw")
    invalid_goal = target is not None and not 0 <= target <= fault["capacityUl"]
    if invalid_goal and raw is not None and raw > fault["capacityUl"]:
        issue = T("柱塞位置及目標回傳超出量程", "Pump position and target readings out of range")
    elif invalid_goal:
        issue = T("柱塞目標回傳超出量程", "Pump target reading out of range")
    elif raw is not None and raw > fault["capacityUl"]:
        issue = T("柱塞位置回傳超出量程", "Pump position reading out of range")
    else:
        issue = T("柱塞讀值無效", "Invalid pump reading")
    word = lambda value: "—" if value is None else str(value)
    values = T("位置原始值 ", "Raw position ") + word(raw)
    values += "    ·    " + T("目標原始值 ", "Raw target ") + word(target)
    motion = verify064.fault_motion(T, fault)
    if motion:
        values += "    ·    " + motion
    stamp = _local_time(fault.get("time"), precise=True)
    if stamp:
        values += "    ·    " + stamp
    lines = [values]
    last = fault.get("lastValidUl")
    if last is not None:
        when = _local_time(fault.get("lastValidAt"), precise=True)
        note = T(f"上次量程內位置 {fmt(last)} µL", f"Last in-range position {fmt(last)} µL")
        lines.append(note + ("   ·   " + when if when else ""))
    moving = fault.get("movingAtTargetSamples")
    if moving:
        lines.append(T(f"先前 {moving} 次位置符合目標，但柱泵仍回報運動，未核實停穩。",
                       f"The pump reported motion at target on {moving} earlier checks. Stop was unverified."))
    lines.append(T("原始值不可換算為液量，請勿補打或重送。",
                   "Actual volume unknown. Do not top up or repeat the command."))
    return issue, lines


def _fault_text(T, s, lang, service):
    if _home_pending(service):
        where = _port(service.get("valvePort"))
        when = _local_time(service.get("time"))
        if when:
            where += "   ·   " + when
        ack = service.get("acknowledged") is True
        result = T("指令已回覆", "Command acknowledged") if ack else T("指令回覆未確認", "Reply unconfirmed")
        return T(f"{where} 強制復位結果待核對", f"{where} hard return unverified"), (
            result + T("，尚未核實零點。可能仍在復位，請勿切閥、重送或續跑。先確認停穩，再唯讀核對。",
                       ". Zero unverified. Homing may still be active. Do not switch, resend or resume. Verify physical stop before a read-only check."))
    tx = s.get("faultTransaction") or {}
    device = {"pump": T("柱泵", "Pump"), "valve": T("切換閥", "Valve")}.get(s.get("faultDevice"), T("設備", "Device"))
    fault = position063.anomaly(s)
    reason = "" if fault else _endpoint_reason(s)
    lines = []
    if fault:
        issue, lines = _range_notice(T, fault)
    if tx.get("function") == 3 and tx.get("errorClass") == "NoResponse":
        topic = {27: T("識別與警報", "identity and alarm"), 3: T("柱塞位置", "position"),
                 7: T("運動狀態", "motion"), 1: T("閥位", "port")}.get(tx.get("register"), T("狀態", "status"))
        missed = T(f"{device}未回覆{topic}查詢", f"{device} did not reply to the {topic} check")
        if fault:
            lines.append(missed)
        else:
            issue = missed
    elif tx.get("function") == 6:
        issue = T(f"{device}寫入結果未確認，請勿重送", f"{device} write unconfirmed. Do not resend")
    elif reason == "stalled_short":
        gap = abs(s["pumpPositionUl"] - s["requestedTargetUl"])
        issue = T(f"到位逾時。柱泵最後回報停止，距目標仍差 {gap} µL",
                  f"Position timed out. The pump last reported a stop {gap} µL from target")
        if (s.get("interruptedMotion") == "aspirate" and s.get("pumpTargetUl") == s.get("requestedTargetUl")):
            lines.append(T("原目標仍未解除，未套用抽液容差。", "Previous target still pending. Draw tolerance not applied."))
    elif reason == "position_timeout":
        issue = T("柱泵逾時，未能核實到位", "Pump position could not be verified in time")
    elif not fault:
        issue = translated(lang, s.get("error") or "") or T("操作狀態待核對", "Review required")
    if not fault and s.get("pumpPositionUl") is not None:
        stamp = _local_time(s.get("lastPumpSampleAt"))
        target = s.get("pumpTargetUl")
        origin = T("中斷前柱塞回讀", "Pre-stop piston reading") if s.get("postStopPosition") else T("最後柱塞回讀", "Last piston reading")
        text = origin + f"  {fmt(s['pumpPositionUl'])} µL"
        if target is not None:
            text += "   /   " + T("目標", "Target") + f"  {fmt(target)} µL"
        if s.get("pumpMotion") == 1:
            text += T("   ·   當時運動中", "   ·   Moving then")
        if (s.get("faultDevice") == "pump" and tx.get("function") == 3 and tx.get("errorClass") == "NoResponse"
                and type(target) is int and type(s["pumpPositionUl"]) is int
                and 1 <= abs(target - s["pumpPositionUl"]) <= 3):
            gap = abs(target - s["pumpPositionUl"])
            text += T(f"   ·   相差 {gap} µL，實際液量未知", f"   ·   {gap} µL from target. Actual volume unknown")
        if stamp:
            text += "   ·   " + stamp
        lines.append(text)
    zero = verify064.zero(s)
    if (fault and zero and zero["state"] == "failed" and zero["stepId"] == s.get("stepId")
            and zero["strokeIndex"] == s.get("strokeIndex") and zero["port"] == s.get("interruptedPort")):
        lines.append(verify064.caption(T, zero))
    stop = _stop_status(T, s, include_warning=False)
    if stop:
        lines.append(stop)
    post = verify064.post_note(T, s)
    if post and s.get("state") != "stopping":
        lines.append(post)
    if reason == "recheck_unavailable":
        lines.append(T("已超過核對時限或上筆讀值已過期，未重查。",
                       "No recheck. The time limit expired or the last reading was too old."))
    elif reason == "recheck_failed":
        lines.append(T("已嘗試唯讀重查，仍未能核實到位。", "Read-only recheck attempted. Position still unverified."))
    if fault and s.get("state") != "stopping":
        lines.append(T("先確認兩機實際停穩，再唯讀核對。請保留通訊診斷與實驗紀錄。",
                       "Verify physical stop before read-only review. Keep diagnostics and the run log."))
    elif s.get("recoveryRequired") and s.get("state") != "stopping":
        lines.append(T("先確認兩機實際停穩，再唯讀核對。請勿依差值補液。",
                       "Check both devices physically before read-only review. Do not top up from the difference."))
    warning = verify064.motion_warning(T, s)
    if warning:
        issue = warning + "   " + issue
    return issue, "\n".join(lines)


def _next(T, s, project, locked, prime, mismatch, rate_error, service, grade=None):
    """Return a single next action. The route is just navigation, never a command."""
    if s.get("state") in ("preflight", "running", "stopping"):
        if s.get("autoP8Homing"):
            return "stop", T("取消後續流程", "Cancel remaining run")
        return "stop", T("停止", "Stop")
    if s.get("autoP8HomeUnconfirmed"):
        return "recovery", T("核對復位結果", "Review Hard Return")
    raw = s.get("error") or ""
    if locked:
        if _home_pending(service):
            return "recovery", T("唯讀核對復位結果", "Review hard return")
        if not service and not prime and (quick070.level(s) if grade is None else grade) == quick070.REVIEW:
            return "recovery", T("快速復原核對", "Quick recovery check")
        if s.get("faultDevice") == "valve" or s.get("interruptedMotion") == "select":
            return "recovery", T("核對閥位", "Review valve position")
        if s.get("faultDevice") == "pump":
            return "recovery", T("核對柱泵狀態", "Review pump status")
        return "recovery", T("檢查與復原", "Check & recover")
    if prime:
        return "tubing", T("返回排氣設定", "Back to priming")
    if s.get("state")=="completed" and s.get("archiveState")=="complete" and s.get("runId"):
        return "end", T("結束實驗", "End experiment")
    if (rate_error or mismatch or not project["steps"] or re.match(r"Step \d+\b", raw)
            or "volume exceeds" in raw):
        return "protocol", T("編輯主流程", "Edit protocol")
    if s.get("state") in ("fault", "interrupted"):
        if position063.anomaly(s):
            return "diagnostics", T("檢視診斷", "View diagnostics")
        if raw.startswith("P0 "):
            return "manual", T("核對工作孔位", "Review working port")
        if "initial valve position" in raw or "positions must be 0" in raw or "not stationary" in raw:
            return "recovery", T("檢查與復原", "Check & recover")
        if "archive" in raw or "storage" in raw:
            return "diagnostics", T("檢視診斷", "View diagnostics")
        return "setup", T("檢查連線", "Check connections")
    if any(not project["hardware"][k].get("port") for k in ("pump", "valve")):
        return "setup", T("設定連線", "Set up connections")
    return "start", T("實機核對", "Review hardware")


def _diagnostics(T, lang, s, service):
    lines = []
    home = quick070.home_pending(s)
    warning = "" if home else verify064.motion_warning(T, s)
    if home:
        lines.append(T("P8 光電復位尚未核實。先前的 STOP 回覆不代表復位已停止。",
                       "P8 Hard Return unverified. An earlier STOP reply cannot confirm a stop after homing."))
    if warning:
        lines.append(warning)
    fault = position063.anomaly(s)
    if fault:
        issue, readings = _range_notice(T, fault)
        lines.extend([issue, *readings])
    if _amount_pending(s) and s.get("phase") == "delivery":
        estimate = s.get("formalVolumeUl")
        if type(estimate) in (int, float) and 0 <= estimate < float("inf"):
            lines.append(T(f"上次更新的累計注入估計量 {fmt(estimate)} µL。實際輸送量待核實，請勿依差值補打。",
                           f"Last cumulative dose estimate {fmt(estimate)} µL. Actual delivery unverified. Do not top up."))
    review = verify064.zero_note(T, s)
    if review:
        lines.append(review)
    post_check = "" if home else verify064.post_note(T, s, details=True)
    if post_check or warning:
        lines.append(_stop_status(T, s, include_warning=False))
    if post_check:
        lines.append(post_check)
    for key in ("error", "stopError", "storageError", "powerWarning"):
        if s.get(key):
            lines.append(translated(lang, s[key]))
    tx = s.get("faultTransaction") or {}
    if tx:
        fn, register = tx.get("function"), tx.get("register")
        if type(fn) is int and type(register) is int:
            lines.append(f"FC{fn:02d}    0x{register:04X}    {tx.get('errorClass', '—')}")
    if service:
        lines.append("   ·   ".join(filter(None, (_local_time(service.get("time")), _port(service.get("valvePort")),
                                                    str(service.get("kind", "")), str(service.get("detail", ""))))))
    post = s.get("postStopReadback") or {}
    if isinstance(post, dict) and post.get("error"):
        lines.append(translated(lang, post["error"]))
    if s.get("pumpReadRetries"):
        lines.append(T("本次流程柱泵唯讀重查總次數", "Total pump read retries in this run") + f"   {s['pumpReadRetries']}")
        last = s.get("lastPumpReadRetry")
        tx = last.get("transaction") if isinstance(last, dict) else None
        endpoint = s.get("pumpEndpointCheck")
        reg = (tx.get("register") if type(tx) is dict and tx.get("function") == 3
               else endpoint.get("register") if type(endpoint) is dict else None)
        subject = _topic(T, reg)
        if subject:
            lines.append(T("最近一次重查   ", "Latest recheck   ") + subject + f"   ·   FC03 0x{reg:04X}")
    advisory = verify064.volume_note(T, s, details=True)
    if advisory:
        lines.append(advisory)
    for event in reversed((s.get("events") or [])[-5:]):
        msg = event.get("message") or event.get("label") or event.get("kind") or "—"
        lines.append(clock(event.get("elapsedSeconds") or 0) + "    " + translated(lang, msg))
    return "\n".join(lines) or T("尚無事件", "No events yet")


def _priority_notice(T, s, lang, service):
    """Keep stop evidence, uncertainty and immediate instructions above diagnostics."""
    if s.get("autoP8HomeUnconfirmed"):
        return (T("P8 光電復位結果未核實，幫浦可能仍在動作。", "P8 Hard Return unverified. The pump may still be moving."),
                T("先前 STOP 回覆無法證明復位已停止。請在現場確認兩機停穩，再到「檢查與復原」核對。請勿重送或補液。",
                  "An earlier STOP reply cannot confirm a stop after homing. Check both devices physically before "
                  "opening Recovery. Do not resend or top up."))
    if s.get("autoP8Homing"):
        return "", ""
    issue, full = _fault_text(T, s, lang, service)
    if _home_pending(service) or not position063.anomaly(s):
        return issue, full
    # Raw words, earlier positions, timestamps and retry history remain available
    # in Events. Never replace the newest motion warning with an older zero.
    lines = [_stop_status(T, s, include_warning=False)]
    zero = verify064.zero(s)
    if (zero and zero["state"] == "failed" and zero["stepId"] == s.get("stepId")
            and zero["strokeIndex"] == s.get("strokeIndex") and zero["port"] == s.get("interruptedPort")):
        lines.append(verify064.caption(T, zero))
    if s.get("state") != "stopping":
        lines.append(verify064.post_note(T, s))
        lines.append(T("實際液量未知，請勿補打或重送。先確認兩機停穩，再唯讀核對。",
                       "Actual volume unknown. Do not top up or resend. Check both devices physically before read-only review."))
    return issue, "\n".join(line for line in lines if line)


def _wrap(widget):
    def fit(ev):
        width = max(80, ev.width - 6)
        if int(widget.cget("wraplength")) != width:
            widget.configure(wraplength=width)
    widget.bind("<Configure>", fit, add="+")
    return widget

def build(app, parent):
    """One active task. Inline review owns the only release control."""
    from desktop.shell040 import unresolved
    from desktop import guidance077, finish080
    T = app.T
    states = dict(idle=T("待機", "Idle"), preflight=T("啟動檢查", "Preflight"),
                  running=T("執行中", "Running"), stopping=T("停止處理中", "Stopping"),
                  stopped=T("流程已中止", "Stopped"), completed=T("流程完成", "Completed"),
                  fault=T("異常中斷", "Interrupted"), interrupted=T("中斷", "Interrupted"))
    pending = [None]
    next_action = [None]
    def act():
        page = next_action[0]
        if page == "stop":
            app.stop()
        elif page == "end":
            now=app.live()
            rid=now.get("runId")
            if (rid and rid==last_state[0].get("runId") and now.get("state")=="completed"
                    and now.get("archiveState")=="complete" and not now.get("recoveryRequired")
                    and not app.busy() and getattr(app,"active",None)=="run"):
                app.history_focus080=rid
                app._dismissed_run=rid
                app.go("history")
        elif page == "start":
            # Application.start takes another immutable snapshot and checks latches.
            app.start(app.project)
        elif page:
            if page == "tubing":
                last = _comparison_view(app, app.live())
                steps = last.get("steps") or []
                if (len(steps) == 1 and steps[0].get("type") == "prime" and
                        all(last.get(k) == app.project.get(k) for k in ("ports", "hardware"))):
                    app.return_prime = deepcopy(steps[0])
                app.tube_view = "prime"
            if page == "protocol":
                invalid = model.unsupported_rate_steps(app.project)
                match = re.match(r"Step (\d+)\b", app.live().get("error") or "")
                pos = invalid[0] if invalid else int(match[1]) if match else 0
                if 0 < pos <= len(app.project.get("steps", [])):
                    app.selected_step_id = app.project["steps"][pos-1]["id"]
            app.go(page)

    panel = card(parent)
    panel.pack(fill="x", pady=(0, 10))
    summary = tk.Frame(panel, bg=WHITE)
    summary.pack(fill="x")
    inline_frame = tk.Frame(panel, bg=WHITE)
    top = row(summary, pady=(0, 6))
    cta = button(top, "", act, "primary")
    cta.pack(side="right")
    title = _wrap(label(top, "", 11, TEAL, True, width=1, wraplength=260))
    title.pack(fill="x", expand=True, side="left", padx=(0, 6))
    context = row(summary, pady=(0, 5))
    percent = label(context, "", 10, TEAL, True)
    percent.pack(side="right")
    current = _wrap(label(context, "", 10, MUTED, width=1, wraplength=310))
    current.pack(side="left", fill="x", expand=True, padx=(0,5))
    progress = ttk.Progressbar(summary, maximum=1.0, mode="determinate")
    stage = _wrap(label(summary, "", 16, INK, True, width=1, wraplength=420))
    stage.pack(fill="x")
    follow = _wrap(label(summary, "", 10, MUTED, width=1, wraplength=420))
    alert = tk.Frame(summary, bg="#FFF4DF", padx=12, pady=8)
    problem = _wrap(label(alert, "", 11, RED, True, width=1, wraplength=410))
    problem.pack(fill="x")
    guidance = _wrap(label(alert, "", 10, INK, width=1, wraplength=410))
    gate = tk.Frame(summary, bg="#EAF3FC", padx=10, pady=8)

    def approve():
        now = app.live()
        item = now.get("checkpoint")
        if (pending[0] and item and now.get("state") == "running" and
                pending[0] == (now.get("runId"), item.get("stepId"))):
            pending[0] = None
            accept.configure(state="disabled")
            app.confirm_step()

    accept = button(gate, T("確認並繼續", "Confirm and continue"), approve, "primary")
    accept.pack(side="right")
    question = _wrap(label(gate, "", bold=True, color=INK, width=1, wraplength=300))
    question.pack(side="left", fill="x", expand=True, padx=(0, 6))
    # A fixed insertion point keeps confirmation and warning panels above
    # either disclosure, including during a transition from a scrolled view.
    anchor = tk.Frame(summary, height=1, bg=WHITE)
    anchor.pack(fill="x")
    tools_anchor = tk.Frame(panel, bg=WHITE)
    tools_anchor.pack(fill="x")
    tools_row = row(tools_anchor, pady=(6,0))
    export_note = _wrap(label(panel, "", 9, MUTED, width=1, wraplength=420))
    info077 = [None, None]
    numbers = tk.Frame(panel, bg=WHITE)
    subtitle = _wrap(label(numbers, "", 10, BLUE, True, width=1, wraplength=310))
    subtitle.pack(fill="x", pady=(5,0))
    meter = row(numbers, pady=(8, 2))
    meters = []
    for i in range(6):
        cell = tk.Frame(meter, bg=WHITE)
        key = label(cell, "", 9, MUTED)
        key.pack(anchor="w")
        value = label(cell, "", 12, INK, True)
        value.pack(anchor="w")
        meters.append((key, value))

    def fit_cells(_=None):
        # Do not let stale grid requisitions decide the viewport width.
        width = min(meter.winfo_width(), app.root.winfo_width() - 42)
        unit = max(114 * scale_of(meter), max(max(k.winfo_reqwidth(), v.winfo_reqwidth())+6 for k,v in meters))
        columns = next((n for n in (6,3,2) if width >= n * unit), 1)
        if getattr(meter, "columns", 0) == columns:
            return
        meter.columns = columns
        for i, (key, _) in enumerate(meters):
            meter.columnconfigure(i, weight=int(i < columns), uniform="metric" if i < columns else "")
            key.master.grid(row=i//columns, column=i%columns, sticky="ew", pady=(1 if i < columns else 6,0))

    meter.bind("<Configure>", fit_cells)
    duty = _wrap(label(numbers, "", 10, MUTED, width=1, wraplength=420))
    age = _wrap(label(numbers, "", 9, MUTED, width=1, wraplength=420))
    flow = card(parent)
    diagram = FlowView(flow, app)
    diagram.inline = None
    diagram.progress, diagram.metrics = progress, meters
    info = _wrap(label(flow, "", 9, MUTED, width=1, wraplength=420))
    info.pack(fill="x", pady=(5, 0))
    log = _wrap(label(panel, "", 9, INK, width=1, wraplength=420))
    latest = [{}]
    expanded = [None]
    last_state = [{}]
    focus = [None]

    def show_extras():
        # Presentation only. Opening either view reuses the last rendered
        # snapshot and never polls a port, replays a command or approves a gate.
        s = last_state[0]
        idle = s.get("state", "idle") == "idle"
        metrics_open = expanded[0] == "metrics"
        events_open = expanded[0] == "events"
        def show(widget, on, **kw):
            if on and not widget.winfo_manager():
                widget.pack(**kw)
            elif not on and widget.winfo_manager():
                widget.pack_forget()
        stats.configure(text=(T("收合流路圖", "Hide diagram") if metrics_open else T("流路圖", "Flow diagram"))
                        if idle else (T("收合運轉數據", "Hide run data") if metrics_open else T("運轉數據", "Run data")))
        disclosure.configure(text=T("收合事件與通訊", "Hide diagnostics") if events_open else
                             T("事件與通訊", "Events and diagnostics"))
        show(stats, not idle or diagram.flow_allowed, side="left", before=disclosure)
        show(numbers, metrics_open and not idle, fill="x", pady=(3,0))
        show(log, events_open, fill="x", pady=(6,0))
        if events_open:
            log.configure(text=_diagnostics(T, app.lang, s, latest[0]))
        # No drawing of a historical or interrupted route as current operation.
        show(flow, diagram.flow_allowed and (diagram.live_route or metrics_open), fill="x", pady=(0,10))

    def toggle(name):
        expanded[0] = None if expanded[0] == name else name
        show_extras()

    stats = button(tools_row, "", lambda: toggle("metrics"), "flat")
    stats.pack(side="left")
    disclosure = button(tools_row, "", lambda: toggle("events"), "flat")
    disclosure.pack(side="left", padx=(6,0))
    diagram.stats, diagram.numbers = stats, numbers
    diagram.step_label, diagram.follow_label = current, follow
    diagram.approval, diagram.flow_card, diagram.age_label = accept, flow, age
    diagram.current_action, diagram.stage_label = cta, stage
    diagram.duty_label, diagram.percent_label, diagram.progress_label = duty, percent, subtitle
    diagram.warning_label, diagram.review_text = problem, guidance
    diagram.details, diagram.detail_log = disclosure, log
    manual_pending = hasattr(app, "path") and unresolved(app) and not app.status.get("recoveryRequired")
    visit = [None]
    receipt_present = [False]
    hold_reason = [None]

    def tick():
        if not panel.winfo_exists():
            return
        s = app.live()
        last_state[0] = s
        p = s.get("projectSnapshot") or app.project
        state = s.get("state", "idle")
        operating = state in ("running", "preflight", "stopping")
        homing = operating and quick070.home_pending(s)
        uncertain_home = not operating and quick070.home_pending(s)
        locked = bool(uncertain_home or manual_pending or s.get("recoveryRequired") or app.status.get("recoveryRequired"))
        worker=getattr(getattr(app,"runner",None),"thread",None)
        finishing=bool(locked and not operating and worker is not None and worker.is_alive())
        visit_key = (s.get("runId"), locked, operating, finishing)
        if visit[0] != visit_key:
            visit[0] = visit_key
            hold_reason[0] = None
            latest[0] = _service(app, s) if locked and not operating else {}
            receipt_present[0] = (locked and not operating and quick070.related(s) and
                                  quick070.pending_archive(getattr(getattr(app,"runner",None),"record",None),s.get("runId")))
        service = latest[0]
        # A restarted controller may have only a historical summary. Never put
        # a new draft's step count, valve names, or rate next to the old stroke.
        unknown = bool(s.get("restarted") and not s.get("projectSnapshot"))
        steps = [] if unknown else p.get("steps") or []
        prime = s.get("primeCount")
        is_prime = bool(prime) or (len(steps) == 1 and steps[0].get("type") == "prime")
        mismatch = not is_prime and not operating and _comparison_view(app, s) != app.project
        rate_error = "" if operating or is_prime or locked else rate_policy.explain(app.project, app.lang)
        grade = quick070.level(s) if not service and not is_prime else quick070.NORMAL
        if homing or uncertain_home:
            # An earlier readback or STOP describes the discharge, not the later Hard Return.
            grade = quick070.NORMAL
        if grade == quick070.REVIEW and not receipt_present[0]:
            grade = quick070.HOLD
        # Only an actual hardware owner can request a fresh read. Archived
        # summaries and read-only views never instantiate the release panel.
        if (grade == quick070.REVIEW and locked and not operating
                and callable(getattr(app, "io", None)) and getattr(app, "active", None) == "run"):
            from desktop import rapid071
            if getattr(app, "preview", True) is not False or not rapid071.context(app, s):
                grade = quick070.HOLD
            elif diagram.inline is None:
                diagram.inline = rapid071.Inline(app, inline_frame)
        if (grade == quick070.HOLD and locked and not operating and not finishing and not is_prime
                and diagram.inline is None and getattr(app,"active",None)=="run"
                and not getattr(app,"preview",True) and not app.busy()):
            def start_review():
                diagram.inline = guidance077.Inline(app, inline_frame, app.status)
            if not service and finish080.sealed(app.runner.record,s):
                diagram.inline = finish080.EndPanel(app,inline_frame,s,start_review)
            elif guidance077.eligible(app,s):
                start_review()
            if diagram.inline is not None and getattr(app, "canvas", None):
                app.canvas.yview_moveto(0)
        inline = not uncertain_home and diagram.inline is not None and diagram.inline.update(s, grade) and not operating
        if inline:
            if summary.winfo_manager():
                summary.pack_forget()
            if not inline_frame.winfo_manager():
                inline_frame.pack(fill="x", before=tools_anchor)
        else:
            if inline_frame.winfo_manager():
                inline_frame.pack_forget()
            if not summary.winfo_manager():
                summary.pack(fill="x", before=tools_anchor)
        if inline and state == "idle":
            if tools_row.winfo_manager():
                tools_row.pack_forget()
        elif not tools_row.winfo_manager():
            tools_row.pack(fill="x", pady=(6,0))
        stats077 = s.get('dispenseDiagnostics') or {}
        key077 = (s.get('runId'),state,inline,type(diagram.inline),stats077.get('saved'),stats077.get('issues'),s.get('diagnosticsReady'))
        if key077 != info077[0]:
            info077[0] = key077
            if info077[1] is not None:
                info077[1].destroy()
                info077[1] = None
            export_note.pack_forget()
            if (not operating and state in ('stopped','completed','fault') and stats077 and
                    not isinstance(diagram.inline,guidance077.Inline)):
                info077[1]=guidance077.link(app,tools_row,s.get('runId'))
                saved=stats077.get('saved',0)
                if stats077.get('issues') or s.get('diagnosticsReady') is False:
                    export_note.configure(text=T('診斷紀錄未完整儲存，請檢查儲存空間並保留原始紀錄。',
                           'Incomplete diagnostics. Check local storage and retain the run archive.'),fg=AMBER)
                elif s.get('diagnosticsReady') and saved:
                    export_note.configure(text=T(f'已保存 {saved} 次排液的末段通訊與診斷 ZIP。',
                           f'Saved end traces for {saved} dispenses and diagnostic ZIP.'),fg=MUTED)
                else:
                    export_note.configure(text="")
                if export_note.cget("text"):
                    export_note.pack(fill="x",pady=(6,0),before=tools_anchor)
        page, caption = _next(T, s, app.project, locked, is_prime, mismatch, rate_error, service,grade)
        next_action[0] = None if inline else page
        style = ("Danger.TButton" if page == "stop" else "Review.TButton" if locked or rate_error or
                 state in ("fault", "interrupted") else "Primary.TButton")
        cta.configure(text=caption, style=style, state="disabled" if state == "stopping" or inline else "normal")
        # A mounted station has its own always-visible F12 control. Keep one
        # stop target rather than two identical buttons stacked on the right.
        if inline or (operating and getattr(app, "stop_btn", None) and app.stop_btn.winfo_manager()):
            cta.pack_forget()
        elif not cta.winfo_manager():
            cta.pack(side="right", before=title)
        mode = T("實機排氣", "Hardware priming") if is_prime else T("實機監控", "Hardware monitor")
        caption = states.get(state,state)
        if grade == quick070.REVIEW:
            caption = T("已中斷，待現場核對","Interrupted, review required")
        title.configure(text=f"{mode}   ·   {caption}",
                        fg=AMBER if grade == quick070.REVIEW else RED if state in ("fault","stopping","interrupted") else TEAL)
        cp = s.get("checkpoint") if state == "running" else None
        if cp:
            pending[0] = (s.get("runId"), cp.get("stepId"))
            question.configure(text=cp.get("label", ""))
            accept.configure(state="normal")
            if not gate.winfo_manager():
                gate.pack(fill="x", before=anchor, pady=(8,0))
        else:
            pending[0] = None
            gate.pack_forget()
        idx = next((i for i, step in enumerate(steps, 1) if step["id"] == s.get("stepId")), None)
        selected = steps[idx-1] if idx else {}
        returning = _returning(s)
        pending_volume = _amount_pending(s)
        meter_state = progress063.progress(s, steps)
        progress.configure(value=meter_state.overall)
        show_progress = state != "idle" and bool(meter_state.count)
        pending_zero = homing or uncertain_home or returning or (state == "running" and s.get("pumpVerification") == "reviewing_zero")
        counter = meter_state.verified(T) if pending_zero else meter_state.caption(T)
        percent.configure(text=counter if show_progress else "", fg=AMBER if locked or pending_zero else TEAL)
        if show_progress and not progress.winfo_manager():
            progress.pack(fill="x", before=stage, pady=(0,7))
        elif not show_progress and progress.winfo_manager():
            progress.pack_forget()
        step = f"{idx or '—'} / {len(steps)}" if not prime else f"{s.get('primeIndex', '—')} / {prime}"
        crumb = T("中斷紀錄", "Interruption") if unknown else p.get("name", "")
        if idx:
            crumb = T("行程  ", "Stroke  ") if prime else T("步驟  ", "Step  ")
            crumb += step + "   ·   " + _step_caption(T, selected)
        elif state == "idle" and steps:
            crumb = (crumb + "   ·   " if crumb else "") + T(f"共 {len(steps)} 步", f"{len(steps)} steps")
        current.configure(text=crumb)
        subtitle.configure(text="   ·   ".join(item for item in
                                ("" if pending_zero else meter_state.step(T), meter_state.verified(T)) if item) or crumb)
        phase = _phase(T, s)
        if state == "idle":
            phase = T("執行前核對", "Before you start") if steps else T("先建立流程", "Create a protocol first")
        elif state == "completed":
            n = verify064.comm_count(s) + verify064.diverted_count(s)
            phase = (T(f"排程完成，{n} 次排液量待核實", f"Schedule complete · unverified discharges: {n}")
                     if n else T("各步驟回讀已核對", "All steps verified by readback"))
        elif state in ("fault", "stopping", "interrupted", "stopped"):
            phase = T("中斷位置   ", "Interrupted at   ") + phase if phase else T("狀態待核對", "Review required")
        elif state == "running" and s.get("phase") == "wait" and not cp:
            left = s.get("waitRemainingSeconds")
            if left is not None:
                phase = T("等待剩餘   ", "Hold remaining   ") + clock(ceil(left))
        if cp:
            phase = T("等待人工確認", "Checkpoint")
        if grade == quick070.NOTICE and state == "running" and not cp:
            phase = T("第一級  ·  ","Level 1  ·  ") + phase
        if homing:
            phase = T("P8 自動光電復位中", "P8 auto Hard Return")
        elif uncertain_home:
            phase = T("P8 自動光電復位待核對", "P8 auto Hard Return requires review")
        if state=="running" and s.get("p1WasteActive") and not homing:
            phase = (T("核對 P8 廢液孔","Checking waste port P8") if s.get("valvePort")==8 else
                     T("P1 轉 P8 復原中","Switching P1 to P8 for recovery"))
        stage.configure(text=phase or T("核對狀態", "Checking status"))
        if state == "running" and s.get("phase") == "wait":
            detail = selected.get("label") or T("保持停泵，繼續監看設備。", "Pump idle. Monitoring continues.")
        elif idx and idx < len(steps) and operating and state != "stopping":
            detail = T("下一步   ", "Next   ") + _step_caption(T, steps[idx])
        elif state == "idle" and steps:
            detail = T("第一步   ", "First   ") + _step_caption(T, steps[0])
        elif state == "completed":
            review = verify064.zero(s)
            if verify064.diverted_count(s):
                detail = verify064.comm_note(T,s)
            elif verify064.comm_count(s):
                detail = T("通訊異常後已自動續跑，詳見實驗紀錄。請勿依估計量補液。",
                           "Auto-resume after communication faults logged in history. Do not top up from estimates.")
            elif review and review["state"] == "verified":
                detail = verify064.caption(T, review) + T("。實際液量仍須另行確認。", ". Verify the actual volume separately.")
            else:
                detail = T("體積依柱塞位置估算，請另行核對實際出液。", "Position-derived volume. Verify actual output separately.")
        elif not operating and locked:
            detail = T("實機已鎖定，僅顯示中斷紀錄。", "Controls locked. Historical data only.")
        else:
            detail = ""
        checking_zero = state == "running" and s.get("pumpVerification") == "reviewing_zero"
        checking_position = state == "running" and s.get("pumpVerification") in ("rechecking","checking_release")
        if returning:
            detail = _return_detail(T, s)
        elif checking_zero:
            review = verify064.active(s)
            detail = T("核對期間不重送動作指令。", "No movement command is resent during this check.")
            if review:
                raw = review["raw"]
                detail = T(f"位置原始值 {raw}。", f"Raw position {raw}. ") + detail
        elif (state == "running" and s.get("motion") in ("aspirate", "dispense") and
                s.get("requestedTargetUl") is not None and not position063.anomaly(s)):
            target = fmt(s["requestedTargetUl"])
            prefix = T(f"柱塞目標 {target} µL", f"Piston target {target} µL")
            if s.get("pumpVerification") == "checking_release":
                count = s.get("matchingPumpSamples", 0)
                prefix = T(f"原設定 {target} µL   ·   停穩核對 {count}/3",
                           f"Requested {target} µL   ·   Stop checks {count}/3")
            elif s.get("pumpVerification") == "released":
                prefix = T("已核實原目標解除", "Previous target released")
            elif s.get("pumpVerification") == "confirming":
                count = s.get("matchingPumpSamples", 0)
                prefix += T(f"   ·   停止回讀 {count}/2", f"   ·   Stopped readings {count}/2")
            detail = prefix + ("      " + detail if idx and idx < len(steps) else "")
        # An operator instruction takes precedence over the planned next step.
        if cp or state == "stopping":
            detail = ""
        if homing:
            detail = (T("已要求取消後續流程。", "Cancellation requested. ") if state == "stopping" else
                      T("F12 僅取消後續流程。", "F12 cancels the remaining run only. "))
            detail += T("已送出的復位無法中斷，請留在現場監看。", "A sent Hard Return cannot be stopped. Stay at the machine.")
        follow.configure(text=detail)
        if detail and not follow.winfo_manager():
            follow.pack(fill="x", before=alert if alert.winfo_manager() else anchor, pady=(3,1))
        elif not detail and follow.winfo_manager():
            follow.pack_forget()

        header, notes = "", []
        if (locked and not operating) or state in ("stopped", "fault", "stopping", "interrupted"):
            header, advice = _priority_notice(T, s, app.lang, service)
            if advice:
                notes.append(advice)
            if manual_pending and not s.get("recoveryRequired") and not verify064.motion_risk(s):
                header = T("先核對未結案的設備操作", "Check the pending device action first")
        elif rate_error:
            header = rate_error
        elif page == "setup":
            header = T("請先在連線設定指定兩台設備的 COM 埠。", "Set both device ports before reviewing a run.")
        if grade in (quick070.REVIEW,quick070.HOLD):
            header = quick070.label(T,grade) + "   " + header
            if grade == quick070.REVIEW:
                notes.append(T("確認現場停穩且無異常發熱後，按「快速復原核對」。此步只讀取設備。",
                               "Check for physical stop and abnormal heat before Quick recovery check. Read only."))
            elif position063.anomaly(s):
                if getattr(app, "active", None) == "run" and callable(getattr(app, "io", None)):
                    from desktop import rapid071
                    if hold_reason[0] is None:
                        hold_reason[0] = rapid071.reason(app, s)
                    why = hold_reason[0]
                    if why:
                        notes.insert(0, why)
                notes.append(quick070.help_text(T))
        elif grade == quick070.NOTICE and not cp and state == "completed":
            review = verify064.zero(s)
            notes.append(quick070.label(T,grade) + T(f"。P{review['port']} 行程 {review['strokeIndex']} 的回零異常已記錄。",
                          f". P{review['port']} stroke {review['strokeIndex']}: zero-return anomaly logged."))
        if mismatch:
            notes.append(T("此紀錄與目前草稿不同，請回編輯器核對。", "This record differs from your draft. Review it in the editor."))
        if is_prime:
            inlets = tubing.chip_ports(p)
            note = T(f"{inlets} 需另行手動排氣。", f"Prime {inlets} manually.") if inlets else T("尚未設定晶片入口。", "No chip inlet configured.")
            notes.append(T("行程量無法判斷是否有空氣。", "Stroke volume cannot detect air. ") + note)
        if state == "running" and not s.get("sleepProtected"):
            notes.append(T("電腦休眠防護未啟用。", "Sleep protection is unavailable."))
        for key in ("storageError", "powerWarning", "stopError"):
            if s.get(key):
                notes.append(translated(app.lang, s[key]))
        has_notice = bool(header or notes)
        # Advisory only. Do not close an open detail view or steal focus.
        if not locked and not cp and state in ("running", "completed") and not (checking_zero or checking_position):
            advisory = verify064.volume_note(T, s)
            if advisory:
                notes.append(advisory)
        if has_notice or notes:
            problem.configure(text=header or notes.pop(0),
                              fg=AMBER if grade == quick070.REVIEW else
                              TEAL if grade == quick070.NOTICE and not header else
                              RED if grade == quick070.HOLD or state in ("fault","stopping") or verify064.motion_risk(s) else AMBER)
            guidance.configure(text="\n".join(notes))
            if notes and not guidance.winfo_manager():
                guidance.pack(fill="x", pady=(3,0))
            elif not notes:
                guidance.pack_forget()
            if not alert.winfo_manager():
                alert.pack(fill="x", before=gate if gate.winfo_manager() else anchor, pady=(8,0))
        else:
            alert.pack_forget()

        flow_rate = s.get("requestedRateUlMin") if not (homing or uncertain_home) and s.get("motion") in ("aspirate", "dispense") else None
        if state == "running" and s.get("phase") == "wait":
            left = s.get("waitRemainingSeconds")
            rate_or_eta = T("等待剩餘", "Hold left"), clock(ceil(left)) if left is not None else "—"
        elif state == "completed":
            rate_or_eta = T("預估剩餘", "Remaining"), clock(0)
        else:
            rate_or_eta = T("設定流率", "Set rate"), f"{fmt(flow_rate)} µL/min" if flow_rate else "—"
        def volume(key):
            if pending_volume and key == {"delivery":"formalVolumeUl", "chip_rinse":"chipRinseVolumeUl",
                                          "prime":"primeDischargedUl"}.get(s.get("phase")):
                return T("核對中", "Checking") if operating and state != "stopping" else T("待核實", "Unverified")
            return fmt(s[key]) + " µL" if s.get(key) is not None else "—"
        vals = [(T("已用時間", "Elapsed"), clock(s.get("elapsedSeconds"))),
                rate_or_eta, (T("行程", "Stroke") if prime else T("步驟", "Step"), step if steps or prime else "—"),
                (T("累計行程量", "Stroke total") if prime else T("新試劑估計量", "Dose estimate"),
                 volume("primeDischargedUl" if prime else "formalVolumeUl")),
                (T("本段行程量", "Stroke size") if prime else T("前段置換量", "Displacement"),
                 volume("primeStrokeUl" if prime else "displacedVolumeUl")),
                ((T("排廢孔", "Waste port"), "P8") if prime else
                 (T("晶片清洗估計量", "Chip rinse est."), volume("chipRinseVolumeUl")))]
        for (k, v), (name, val) in zip(meters, vals):
            k.configure(text=name)
            v.configure(text=val)
        fit_cells()
        duty_text = progress063.duty(T, s)
        if duty_text:
            duty.configure(text=duty_text, fg=AMBER if s["pumpDuty"]["unconfirmed"] else MUTED)
            if not duty.winfo_manager():
                duty.pack(fill="x", pady=(5, 0))
        else:
            duty.configure(text="")
            duty.pack_forget()
        # Suppress the last valid piston fill and motion arrow during a zero check.
        # A zero reading may precede the worker's "confirming" flag. Do not
        # animate a dispense during that interval or change the real snapshot.
        view_state = dict(s, pumpVerification="confirming") if returning else s
        if homing or uncertain_home:
            view_state = dict(s, motion=None, pumpPositionUl=None, pumpAgeSeconds=None)
        elif checking_zero:
            view_state = dict(s, pumpAgeSeconds=None)
        diagram.update(view_state, p)
        diagram.flow_allowed = not homing and not inline and not locked and state in ("idle", "running", "completed") and not cp and not unknown
        diagram.live_route = state == "running" and not cp
        if state == "idle":
            hint = T("尚未啟動。核對後仍須手動啟動。", "Idle. Review does not start the equipment.")
        elif state == "completed":
            hint = T("實驗結束時的紀錄，非即時讀值。", "Recorded at completion. Not a live reading.")
        else:
            hint = T("箭頭表示指令方向。請現場核對流量與停機。",
                     "Arrows show command direction. Verify flow and stop physically.")
        info.configure(text=hint)
        if operating:
            age.configure(text=f"{T('回讀距今','Reading age')}  {T('柱泵','Pump')} {fmt(s.get('pumpAgeSeconds'))} s  ·  {T('閥','Valve')} {fmt(s.get('valveAgeSeconds'))} s")
            if not age.winfo_manager():
                age.pack(fill="x", pady=(4,0))
        else:
            age.configure(text="")
            age.pack_forget()

        attention = (s.get("runId"), state, locked, pending[0], checking_zero, inline, homing, uncertain_home,
                     verify064.motion_risk(s), has_notice, bool(s.get("stopError")), bool(s.get("storageError")))
        if focus[0] != attention:
            first = focus[0] is None
            focus[0] = attention
            expanded[0] = None
            if not first and getattr(app, "inner", None) is parent and getattr(app, "canvas", None):
                app.canvas.yview_moveto(0)
        show_extras()

    tick()
    app.on_tick(tick)
    return diagram
