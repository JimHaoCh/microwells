"""Read-only draft and preparation review. Shortcuts never start equipment."""
import sysconfig

from desktop import model, tools, rate_policy
from desktop.widgets import (tk, ttk, card, row, label, button, fmt, clock,
                             TEAL, BLUE, MUTED, AMBER, RED, INK, LINE)


def balances(project, plan):
    """Use the same port demand as the inventory tool, including direct waste."""
    demand = tools.budget(plan)
    result = []
    for port in sorted(project["ports"], key=lambda p: p["id"]):
        pid = port["id"]
        amount = demand.get(pid)
        if not amount:
            continue
        stock = project.get("inventory", {}).get(str(pid), {})
        free = None
        if stock.get("availableUl") is not None and all(stock[k] == port[k] for k in ("name", "role")):
            free = stock["availableUl"] - (stock.get("reserveUl") or 0) - amount
        result.append((port, amount, free))
    return result


def gaps(project, plan):
    tubing = project["hardware"].get("tubing") or model.default_tubing()
    used = {a["portId"] for a in plan["actions"] if a["type"] == "select"}
    missing = [f"P{pid}" for pid in sorted(used) if tubing["portsCm"].get(str(pid)) is None]
    if used and tubing.get("commonCm") is None:
        missing.insert(0, "COM")
    infusions = [s for s in project["steps"] if s["type"] == "infuse"]
    uncovered = {}
    for kind in ("dead", "flow"):
        logs = project.get("calibration", {}).get(kind, [])
        uncovered[kind] = [s["id"] for s in infusions if not any(tools.matches(project, s, r) for r in logs)]
    return missing, infusions, uncovered


def observations(project, records):
    _, latest, _ = tools.acceptance_view(project, records)
    return [latest.get(kind, "pending") for kind in ("connection", "position", "stop")]


def _short(text, limit):
    return text if len(text) <= limit else text[:limit-1] + "…"


def prepare(app, parent):
    T, p = app.T, app.project
    h = p["hardware"]
    exp = p.get("experiment") or {}
    runtime = sysconfig.get_platform()
    cpu = {"win32": "x86", "win-amd64": "x64", "win-arm64": "ARM64"}.get(runtime, runtime)
    summary = card(parent)
    summary.pack(fill="x", pady=(0, 10))
    top = row(summary, pady=0)
    label(top, _short(p["name"], 25), size=14, bold=True).pack(side="left")
    button(top, T("編輯流程", "Edit protocol"), lambda: app.go("protocol"), "primary").pack(side="right")
    button(top, T("實驗紀錄", "Run history"), lambda: app.go("history")).pack(side="right", padx=8)
    desc = "   ·   ".join(x for x in (exp.get("id"), exp.get("chipId"), exp.get("operator")) if x)
    label(top, _short(desc, 26), color=MUTED).pack(side="left", padx=12)
    try:
        plan = model.plan(p)
        usage = balances(p, plan)
        missing, doses, uncovered = gaps(p, plan)
    except ValueError as exc:
        label(summary, T("請先檢查流程。", "Check the protocol. ") + str(exc),
              color=AMBER, wraplength=750).pack(anchor="w", pady=8)
        startup(app, parent, cpu)
        return

    metrics = row(summary, pady=(8, 4))
    for idx, (name, metric, color) in enumerate((
        (T("預計新液量", "Target dose"), fmt(plan["totalDoseUl"]) + " µL", TEAL),
        (T("前段置換", "Displacement"), fmt(plan["totalTransitionUl"]) + " µL", BLUE),
        (T("直接排廢", "Direct waste"), fmt(plan["totalWasteUl"]) + " µL", INK),
        (T("流程估時", "Est. duration"), clock(plan["totalSeconds"]), INK))):
        metrics.columnconfigure(idx, weight=1, uniform="kpi")
        label(metrics, name, color=MUTED).grid(row=0, column=idx, sticky="w")
        label(metrics, metric, size=15, bold=True, color=color).grid(row=1, column=idx, sticky="w")
    if plan["totalChipRinseUl"]:
        label(summary,T("經晶片清洗  P7 → P1   ", "Through-chip rinse  P7 → P1   ")+fmt(plan["totalChipRinseUl"])+" µL",
              color=BLUE,bold=True).pack(anchor="w")
    flags = {w["code"] for w in plan["warnings"]}
    estimate = str(len(p["steps"])) + T(" 步  ·  未計切閥、通訊及人工確認時間",
                                        " steps  ·  Excludes switching, communication and manual checks")
    issue = rate_policy.explain(p, app.lang)
    label(summary, issue or estimate, color=RED if issue else MUTED, size=9, wraplength=780).pack(anchor="w")

    def open_page(key):
        if key in ("stock", "dead", "flow"):
            app.tool_tab = key
            if uncovered.get(key):
                app.selected_step_id = uncovered[key][0]
            key = "tools"
        elif key == "tubing":
            app.tube_view = "all"
        app.go(key)

    body = row(parent, pady=0)
    body.columnconfigure(0, weight=1, uniform="sides")
    body.columnconfigure(1, weight=1, uniform="sides")
    supply = card(body, T("各孔預計用量  ·  µL", "Port demand  ·  µL"))
    supply.grid(row=0, column=0, sticky="nsew", padx=(0, 5))
    checks = card(body, T("執行前核對", "Before a run"))
    checks.grid(row=0, column=1, sticky="nsew", padx=(5, 0))

    if not usage:
        label(supply, T("沒有吸液或直接排廢。", "No draw or direct waste."), color=MUTED).pack(anchor="w")
    peak = max((n for _, n, _ in usage), default=1)
    for port, amount, free in usage:
        line = row(supply, pady=(4, 0))
        color = BLUE if port["role"] == "wash" else AMBER if port["role"] == "waste" else TEAL
        label(line, "P" + str(port["id"]), bold=True, color=color).pack(side="left")
        label(line, _short(port["name"], 10), color=MUTED).pack(side="left", padx=5)
        balance = (T("待核對", "Unchecked") if free is None else
                   T("不足 ", "Short ") + fmt(-free) if free < 0 else T("餘 ", "Left ") + fmt(free))
        label(line, balance, color=AMBER if free is None else RED if free < 0 else TEAL,
              size=9).pack(side="right")
        label(line, fmt(amount), bold=True).pack(side="right", padx=8)
        track = tk.Frame(supply, height=4, bg=LINE)
        track.pack(fill="x", pady=(1, 3))
        tk.Frame(track, bg=color).place(relwidth=amount / peak, relheight=1)
    label(supply, T("餘量已扣保留量。廢液欄為可用空間。排氣與晶片流出液另計。",
                    "Balance excludes reserves. Waste shows free space. Priming and chip effluent are separate."),
          size=9, color=MUTED, wraplength=346).pack(anchor="w", pady=6)
    button(supply, T("核對試劑與廢液", "Check inventory"), lambda: open_page("stock")).pack(anchor="w")

    def check(caption, note, key, color):
        line = row(checks, pady=2)
        button(line, caption, lambda: open_page(key), width=15).pack(side="left")
        label(line, note, color=color, size=9, wraplength=200).pack(side="left", padx=(8, 0))

    from desktop.shell040 import unresolved
    recovery = unresolved(app)
    ports = [h[k]["port"].strip() for k in ("pump", "valve")]
    if recovery:
        serial_note = T("中斷待復原", "Recovery required")
    elif not all(ports) or flags & {"SHARED_ADDRESS", "SHARED_BAUDRATE"}:
        serial_note = T("請核對通訊設定", "Check connections")
    else:
        serial_note = T("待讀取", "Not polled")
    check(T("設備設定", "Devices"), serial_note, "setup", RED if recovery else AMBER)
    if issue or flags & {"HARDWARE_VOLUME_RESOLUTION", "HARDWARE_FLOW_RESOLUTION"}:
        check(T("流程編輯", "Protocol"), T("請修正不支援的參數", "Correct unsupported settings"), "protocol", RED)
    needs = [T("共用管", "Common") if key == "COM" else key for key in missing]
    check(T("管長", "Tubing"), T("缺 ", "Missing ") + ", ".join(needs) if needs else
          T("無缺漏", "No gaps"), "tubing", AMBER if needs else TEAL)
    for kind, title in (("dead", T("置換校正", "Displacement")), ("flow", T("流量校正", "Flow rate"))):
        count = len(doses) - len(uncovered[kind])
        value = f"{count} / {len(doses)}" + T(" 步有相符紀錄", " matched") if doses else T("無注入步驟", "No infusions")
        check(title, value, kind, AMBER if uncovered[kind] else MUTED)
    _, latest, skipped = tools.acceptance_view(p, app.data.get("acceptance", []))
    observed = list(latest.values())
    results = f"{observed.count('pass')} / 3" + T(" 人工驗收通過", " manual passes")
    if "fail" in observed:
        results += "  ·  " + str(observed.count("fail")) + T(" 項未通過", " failed")
    if skipped:
        results += T(f"  ·  略過 {skipped} 筆異常紀錄", f"  ·  {skipped} invalid records excluded")
    check(T("實機驗收", "Device tests"), results, "acceptance",
          RED if "fail" in observed else AMBER if skipped or observed.count("pass") < 3 else TEAL)
    if doses:
        inlets = ", ".join("P" + str(i) for i in sorted({s["chipPort"] for s in doses}))
        label(checks, inlets + T(" 入口需另行排氣，請手動確認。", " · Confirm inlet priming manually."),
              color=AMBER, size=9, wraplength=355).pack(anchor="w", pady=(6, 0))

    button(parent, T("返回總覽","Overview"), lambda:app.go("home")).pack(anchor="w",pady=8)


def startup(app, parent, cpu):
    T = app.T
    footer = row(parent, pady=8)
    pinned = tk.BooleanVar(footer, value=bool(app.data.get("home")))
    def pin():
        prev = bool(app.data.get("home"))
        app.data["home"] = pinned.get()
        if app.persist() is False:
            app.data["home"] = prev
            pinned.set(prev)
    ttk.Checkbutton(footer, variable=pinned, command=pin,
                    text=T("啟動時顯示總覽", "Show overview at startup")).pack(side="left")
    label(footer, cpu + T("   ·   本頁未查詢設備", "   ·   No device queries on this page"),
          color=MUTED, size=9).pack(side="right")
def build(app,parent):
    from tkinter import messagebox
    from desktop import shell040,history,rc_pair
    from desktop.widgets import WHITE, BG, PALE
    from math import sin, cos, pi
    T=app.T
    p=app.project
    blocked=shell040.unresolved(app)
    # The overview is passive. Never display historical readings as live state.
    pump_port, valve_port = (p["hardware"][name]["port"].strip() for name in ("pump", "valve"))
    configured = bool(pump_port and valve_port and
                      (app.wiring != "isolated" or pump_port.upper() != valve_port.upper()))
    area=row(parent,pady=(0,14))
    label(area,T("實驗總覽","Overview"),16,bold=True).pack(side="left")
    def fresh():
        if not app.allowed():return
        if not messagebox.askyesno(T("新建實驗","New experiment"),
                T("保留孔位與管路設定，清空目前的流程步驟？可用「復原」回到上一份草稿。",
                  "Keep ports and tubing, and clear the current steps? Undo restores the previous draft."),
                parent=app.root,default="no"):return
        import copy
        draft=copy.deepcopy(p)
        draft.update(name=T("新實驗","New experiment"),steps=[],experiment=model.default_project(app.lang)["experiment"])
        app.active="protocol"
        if not app.commit(draft):app.active="home"
    button(area,T("＋ 新建實驗","+ New"),fresh,"primary").pack(side="right")
    button(area,T("開啟流程","Open workflow"),app.open).pack(side="right",padx=8)
    if configured and app.wiring == "isolated" and not blocked:
        button(area,T("連動測試","Pair test"),lambda:rc_pair.launch(app)).pack(side="right")
    strip=row(parent,pady=(0,14))
    def tile(i,title,value,sub,color):
        strip.columnconfigure(i,weight=1,uniform="t")
        f=card(strip);f.grid(row=0,column=i,sticky="nsew",padx=[(0,7),(4,4),(7,0)][i])
        pic=tk.Canvas(f,width=57,height=64,bg=WHITE,highlightthickness=0)
        pic.pack(side="right",padx=(2,0))
        if i==0:
            pic.create_rectangle(18,6,39,55,outline=color,width=2,fill="#ebf6f6")
            for y in range(13,52,8):pic.create_line(19,y,25,y,fill=color)
            pic.create_line(12,5,45,5,fill=color,width=2)
            pic.create_line(28,55,28,62,fill=color,width=3)
        elif i==1:
            pic.create_oval(3,6,54,57,outline="#d6e4eb",width=2,fill="#f6f9fc")
            for n in range(8):
                x,y=28+19*sin(pi*n/4),32-19*cos(pi*n/4)
                pic.create_oval(x-3,y-3,x+3,y+3,fill="#9cb3c9",outline="")
            pic.create_oval(24,28,32,36,fill=color,outline="")
        else:
            pic.create_oval(4,8,52,56,fill="#fff0e0",outline="")
            pic.create_text(28,31,text="!" if blocked else "?",fill=color,font=("Segoe UI",18,"bold"))
        label(f,title,10,MUTED).pack(anchor="w")
        label(f,value,15,color,True).pack(anchor="w",pady=(3,2))
        label(f,sub,9,MUTED).pack(anchor="w")
    tile(0,T("柱塞位置","Plunger"),"—",(pump_port or "—") + T("  ·  未讀取","  ·  Not polled"),TEAL)
    tile(1,T("八通切換閥","Selector valve"),"—",(valve_port or "—") + T("  ·  未讀取","  ·  Not polled"),BLUE)
    caption = T("待復原","Locked") if blocked else (T("待核對","Review") if configured else T("待設定","Set up"))
    tile(2,T("實機狀態","Hardware"), caption,
         T("本頁不讀取設備","No polling here"), RED if blocked else AMBER)

    def banner():
        attention = blocked
        box=tk.Frame(parent,bg="#fff0db" if attention else "#e4f3f4",padx=15,pady=12)
        box.pack(fill="x",pady=(0,14))
        if attention:
            title=T("上次操作尚待確認","Unresolved operation")
            note=T("先核對柱塞與閥位，再決定下一步。","Check both positions before continuing.")
            action,fn=T("檢查與復原","Review stop"),lambda:app.go("recovery")
        else:
            title=T("操作前核對兩台設備","Check both devices before use") if configured else T("請先設定設備連線","Set up device connections")
            note=T("進入單獨測試，按「核對幫浦位置」讀取柱塞與閥位。","In Manual, select Verify pump position to read both positions.") if configured else T(
                "分別選擇幫浦與切換閥的串列埠，確認站號與鮑率後套用。","Choose both serial ports, check addresses and baud rates, then apply.")
            if configured:
                action,fn=T("單獨測試","Manual"),lambda:app.go("manual")
            else:
                action,fn=T("設備與孔位","Devices and ports"),lambda:app.go("setup")
        button(box,action,fn,"primary").pack(side="right")
        if configured and not attention:
            button(box,T("設備與孔位","Devices and ports"),lambda:app.go("setup")).pack(side="right",padx=8)
        label(box,title,11,INK,True).pack(anchor="w")
        label(box,note,10,MUTED,wraplength=465).pack(anchor="w",pady=(3,0))
    banner()
    draft=card(parent);draft.pack(fill="x",pady=(0,14))
    bar=row(draft,pady=(0,9))
    label(bar,T("目前草稿","Current draft"),10,MUTED).pack(side="left")
    label(bar,_short(p["name"],26),13,INK,True).pack(side="left",padx=12)
    button(bar,T("編輯流程","Edit protocol"),lambda:app.go("protocol"),"primary").pack(side="right")
    button(bar,T("準備清單","Preflight"),lambda:app.go("prepare")).pack(side="right",padx=8)
    try:plan=model.plan(p)
    except ValueError:plan=None
    if plan:
        stats=row(draft,pady=(4,4))
        for i,(title,value) in enumerate(((T("步驟","Steps"),str(len(p["steps"]))),
                (T("晶片目標量","Chip target"),fmt(plan["totalDoseUl"])+" µL"),
                (T("前段置換","Displacement"),fmt(plan["totalTransitionUl"])+" µL"),
                (T("直接排廢","Direct waste"),fmt(plan["totalWasteUl"])+" µL"),
                (T("預估時間","Est. time"),clock(plan["totalSeconds"])))):
            stats.columnconfigure(i,weight=1,uniform="x")
            label(stats,title,9,MUTED).grid(row=0,column=i,sticky="w")
            label(stats,value,13,INK,True).grid(row=1,column=i,sticky="w")
        line=tk.Canvas(draft,width=80,height=7,bg=WHITE,highlightthickness=0)
        line.pack(fill="x",pady=(8,9))
        def plot(e,line=line):
            line.delete("all")
            n=max(1,len(p["steps"]))
            for i,s in enumerate(p["steps"]):
                color={"chip_rinse":"#775396","wash":"#4081c8","infuse":"#11968c","wait":"#d2dce6"}.get(s["type"],"#8971be")
                line.create_rectangle(i*e.width/n,0,(i+1)*e.width/n-2,7,fill=color,outline="")
        line.bind("<Configure>",plot)
        foot=row(draft,pady=0)
        issue = rate_policy.explain(p, app.lang)
        label(foot,issue or T("估時未計切閥、通訊與人工等待。","Estimate excludes switching, communications and operator waits."),
              9, RED if issue else MUTED, wraplength=740).pack(side="left")
    else:
        label(draft,T("請在流程編輯中新增或修正步驟。","Add or correct steps in Protocol."),color=AMBER).pack(anchor="w")
    recent=card(parent);recent.pack(fill="x")
    line=row(recent,pady=(0,6))
    label(line,T("最近的實驗","Recent runs"),12,bold=True).pack(side="left")
    button(line,T("單獨測試","Manual"),lambda:app.go("manual")).pack(side="right")
    button(line,T("查看紀錄  ›","History  ›"),lambda:app.go("history"),"flat").pack(side="right",padx=8)
    logs=history._records(app)
    if not logs:
        label(recent,T("尚無執行紀錄。完成或停止後，結果會列在這裡。","Completed and stopped runs will appear here."),10,MUTED).pack(anchor="w",pady=(2,8))
    states = history.status_labels(T)
    for r in logs[:3]:
        st=r.get("status")
        l=row(recent,pady=2)
        origin = T("實機", "Hardware")
        label(l,origin,9,MUTED).pack(side="left",padx=(0,10))
        label(l,_short(str(r.get("name") or "—"),32),10,INK,True).pack(side="left")
        label(l,states.get(st,states["unknown"]),10,TEAL if st=="completed" else AMBER).pack(side="right")
        label(l,history._time(r.get("at")).astimezone().strftime("%Y-%m-%d   %H:%M"),9,MUTED).pack(side="right",padx=16)

