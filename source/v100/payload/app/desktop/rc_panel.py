"""One review page for interrupted automatic runs and manual strokes.

Every command is tied to a fresh review. Choice never moves hardware.
The worker revalidates all evidence off the Tk thread.
"""
from copy import deepcopy
from datetime import datetime
from queue import SimpleQueue, Empty
from threading import Event
from tkinter import messagebox

from desktop import devices, position063, verify064, quick070, rc_steps, recovery051 as svc, waste052 as waste, responsive061
from desktop.errors import message
from desktop.widgets import tk, label, row, button, card, fmt, WHITE, MUTED, TEAL, RED, BLUE, INK, AMBER, LINE


_SERVICE = ("align", "empty", "home", "resolve")
_ROUTES = ("p8_empty", "p8_home")
_P8 = _ROUTES + ("p8_review",)
_REVIEW_ACTIONS = _SERVICE + _P8 + ("unlock", "close_reset", "archive_p0") + tuple(
    k for k in rc_steps.ACTIONS if k != "match_current")
_MOTION = ("align", "empty", "home")


def _hard_warning(T):
    return T("復位中幫浦不接受其他指令。送出後 F12 只能取消監看，無法停止復位。",
             "The pump ignores commands during homing. After transmission F12 cancels monitoring only. It cannot stop homing.")


def _valve_warning(T):
    return T("切閥指令送出後，F12 只能取消監看，無法保證閥會停止。",
             "After transmission F12 cancels monitoring only. The valve may still move.")


def _route_text(action, r, T):
    if action == "p8_review":
        return T("唯讀核對 P8", "Verify P8 • read only"), T(
            "核對實際閥位與兩台設備的回讀。不重送切閥指令，也不移動柱塞。",
            "Verify the physical port and both readings. No valve retry or pump motion.")
    if action == "p8_empty":
        title = T("切至 P8 並排空", "Route to P8 and drain")
        if r.position != r.target and (r.target == 0 or r._evidence and r._evidence.speed != 1):
            return title, T("零點有效時選用。到位後須先取消未完成行程並核對，才能另行排空。",
                            "For a valid reference. At P8, cancel the old stroke and verify before draining separately.")
        return title, T("零點有效時選用。到位後再確認以 60 µL/min 排空。",
                        "For a valid reference. Confirm draining at 60 µL/min separately at P8.")
    return T("切至 P8 並強制復位", "Route to P8 and home"), T(
        "需要重建零點時選用。到位後再確認強制復位。",
        "To restore the reference. Confirm Hard Return separately at P8.")


def _service_label(key, T):
    return {
        "align": T("取消未完成行程", "Cancel unfinished stroke"),
        "empty": T("正常排空", "Drain to zero"),
        "home": T("強制復位", "Hard Return"),
        "resolve": T("唯讀核對與結案", "Verify and close"),
    }[key]


def _service_note(key, r, T, routed=False):
    if key == "align":
        return T(f"將舊目標 {r.target} µL 改成目前的 {r.position} µL。柱塞可能向任一方向移動。"
                 "不補打差額，也不續跑。",
                 f"Replace the old target of {r.target} µL with the current {r.position} µL. "
                 "Motion is possible in either direction. No compensation or resume.")
    if key == "empty":
        note = T(f"以 60 µL/min 從 {r.position} µL 排至 0 µL。僅適用於機械零點有效時。",
                 f"Drain from {r.position} µL to 0 µL at 60 µL/min. Requires a valid reference.")
        if routed and r.target and r.target != r.position:
            note += T(f"將直接以 0 µL 取代舊目標 {r.target} µL，不補打差額。",
                      f" Replace the old {r.target} µL target directly with 0 µL. No compensation.")
        return note
    if key == "home":
        return T("需要重建零點時，排空並以光電開關定位。", "For re-homing only. Expels liquid and locates optical zero. ") + _hard_warning(T)
    return T(f"只核對 P{r.port} 和柱塞位置 {r.position} µL，不移動也不續跑。"
             + ("自動流程仍須排空並核對零點才能解鎖。" if r.position and r.kind in ("run","drain") else ""),
             f"Verify P{r.port} and {r.position} µL without motion or resume."
             + (" The run stays locked until zero is verified." if r.position and r.kind in ("run","drain") else ""))


def _operator_check(r, T):
    equipment = T("X1 銘牌", "X1 label") if r.x1 else T("設備", "devices")
    return T(f"我在場監看，已核對{equipment}和原接線。其他控制程式已關閉，兩機停穩、無警報。",
             f"I checked the {equipment} and wiring. I am present, other controllers are closed, "
             "both devices are stationary and alarm-free.")


def _route_checks(action, r, T):
    conditions = [
        _operator_check(r, T),
        T("幫浦及管路已充液，無壓且暢通。P8 只通往開放、容量足夠的廢液容器，出口未浸液。",
          "Pump and lines primed, clear and unpressurized. P8 leads only to vented waste with ample capacity, outlet above liquid.")
    ]
    if action == "p8_review":
        conditions.append(T("已現場核實閥停在 P8。", "I physically verified the valve stopped at P8."))
    else:
        conditions.append(T("切換途中短暫連通不會危及晶片或試劑。", "Transient connections are safe for chip and reagents."))
        if action == "p8_empty":
            conditions.append(T("機械零點有效。", "I verified the mechanical reference."))
    return conditions


def _service_checks(action, r, T, routed=False):
    items = [_operator_check(r, T)]
    if routed or r.port == 8:
        items.append(T("已現場核實閥停在 P8。", "I physically verified the valve stopped at P8."))
    if action == "resolve":
        items.append(T(f"P{r.port} 通往廢液，管路已充液、無壓且暢通。柱塞實際位置 {r.position} µL，機械零點有效。",
                       f"P{r.port} leads to waste. Lines primed, clear and unpressurized. Physical position {r.position} µL, reference verified."))
        return items
    items.append(T(f"P{r.port} 已與晶片、試劑隔離，只通往開放且容量足夠的廢液容器，出口未浸液。幫浦及管路已充液、無壓且暢通。",
                   f"P{r.port} isolated from chip and reagents. Vented waste only, ample capacity, outlet above liquid. "
                   "Pump and lines primed, clear and unpressurized."))
    if action == "home":
        items.append(T("我了解送出後無法中斷復位。", "I understand homing cannot be interrupted."))
    elif action == "align":
        items.append(T("機械零點有效，可承受任一方向的意外抽排。",
                       "Reference valid. Unexpected motion in either direction is safe."))
    else:
        items.append(T("機械零點有效。", "I verified the mechanical reference."))
        if routed and r.target and r.target != r.position:
            items.append(T(f"同意將舊目標 {r.target} µL 直接改為 0 µL，僅執行一次。",
                           f"I agree to replace the {r.target} µL target with 0 µL once."))
    return items


def build(app, parent):
    return Panel(app, parent)


def wrapped(parent, text, color=MUTED, size=10, bold=False, width=320):
    w = label(parent, text, size, color, bold, wraplength=width)
    w.pack(fill="x", pady=(1, 4))
    w.bind("<Configure>", lambda e: w.configure(wraplength=max(140, e.width-5)))
    return w


class Panel:
    def __init__(self, app, parent, *, embedded=None):
        self.embedded071=embedded
        self.center074 = self.center_button074 = None
        self.revision071=getattr(app,"revision061",0)
        self.ticket071=self.clicked071=None
        self.release071=False
        self.remainder071=None
        self.app, self.T = app, app.T
        self.folder = app.path.parent.parent
        self.reading = self.progress = None
        self.sample_time = ""
        self.state = "idle"
        self.running = self.choice = ""
        self.maintenance_for = self.maintenance = self._approval = None
        self.advanced_for = self.advanced = None
        self.quick_proof = None
        self.home_port = None
        self.p0_detail = ""
        self.options = ()
        self.service_lock = False
        self.outcome = ""
        self.abort = None
        self.history = deepcopy(app.status) if app.status.get("recoveryRequired") else {}
        T = self.T
        # Take the viewport width, never the longest previous label. Let the
        # scrollable container grow vertically as text wraps and cards stack.
        container = tk.Frame(parent, bg=parent.cget("bg"), width=1, height=1)
        container.pack(fill="x")
        self.body = tk.Frame(container, bg=container.cget("bg"))
        self.body.place(x=0, y=0, relwidth=1)
        self.body.bind("<Configure>", lambda event: container.configure(height=event.height))
        self.top071=top = row(self.body, pady=(0, 10))
        label(top, T("檢查與復原", "Check & recovery"), 16, INK, True).pack(side="left")
        self.retry = button(top, T("重新檢查", "Recheck"), self.recheck, "primary")
        self.retry.pack(side="right")
        self.reset_button = None
        self.content = tk.Frame(self.body, bg=self.body.cget("bg"))
        self.content.pack(fill="x")
        self.paint()
        if not embedded:
            app.on_tick(self.tick)
        # Never poll an idle hardware profile just because Settings was opened.
        if embedded or (not getattr(app,"starting",False) and not svc.pending(self.folder)
                and (self.history or self.pending("pump") or self.pending("valve"))):
            app.root.after_idle(self._auto)

    def pending(self, device):
        return (self.folder / ("manual-" + device + ".pending")).exists()

    def _auto(self):
        if self.center074 is not None:
            return
        if self.embedded071:
            from desktop import rapid071
            if self.state!="idle" or not self.body.winfo_exists():
                return
            if (not rapid071.current(self) or not rapid071.context(self.app,self.history)
                    or svc.pending(self.folder) or self.pending("valve") or self.pending("pump")):
                self.state="held"
                self.outcome=self.T("檢查已暫停。請先核對目前操作與設備狀態。","Check paused. Review current operations and equipment.")
                self.paint()
                return
            # A terminal summary may be published just before the run
            # worker closes its files. Do not race its exclusive lock.
            worker=getattr(self.app.runner,"thread",None)
            if worker is not None and worker.is_alive():
                self.app.root.after(150,self._auto)
                return
        if self.state == "idle" and self.body.winfo_exists() and not self.app.busy() and not svc.pending(self.folder):
            self.recheck()

    def ask(self, title, body):
        return messagebox.askyesno(title, body, parent=self.app.root, default=messagebox.NO)

    def _summary(self):
        T, r = self.T, self.reading
        if self.state == "checking":
            return BLUE, T("自動檢查中", "Checking devices"), T(
                "唯讀核對設備、閥位及柱塞位置，不會退液或解除鎖定。",
                "Reading identities, valve and pump twice. No drainage or unlock.")
        if self.state == "working":
            if self.running in _ROUTES:
                return AMBER, self.outcome, _valve_warning(T)
            return (AMBER if self.running in _MOTION else BLUE), self.outcome, (
                _hard_warning(T) if self.running == "home" else "")
        if self.state == "failed":
            if self.grade == quick070.HOLD:
                return RED, quick070.label(T,self.grade), self.outcome + "\n" + quick070.help_text(T)
            context = T(f"上次 P{self.home_port} 強制復位仍待核對。勿重送。",
                        f"Previous P{self.home_port} Hard Return is still unverified. Do not retry.") if self.home_port else ""
            return RED, T("核對未完成", "Review incomplete"), "\n".join(filter(None,(self.outcome, context)))
        if self.state == "held":
            if self.grade == quick070.HOLD:
                return RED, quick070.label(T,self.grade), self.outcome + "\n" + quick070.help_text(T)
            return AMBER, T("保留目前位置", "Position retained"), self.outcome
        if self.state == "archived":
            return TEAL, T("已封存中斷實驗", "Interrupted run archived"), self.outcome
        if self.state == "released":
            return TEAL, T("已解除鎖定", "Review complete"), self.outcome
        if self.grade == quick070.REVIEW:
            return AMBER, quick070.label(T,self.grade), T(
                "STOP 已回覆，停止回報 2/2，原孔位零點 3/3。本次再讀兩次相符，實際輸送量未確認。\n",
                "STOP acknowledged. Stop reported 2/2, zero at the original port 3/3. Two fresh readings agree. Actual volume unknown.\n"
                ) + quick070.help_text(T)
        if self.grade == quick070.HOLD:
            from desktop import rapid071
            return RED, quick070.label(T,self.grade), rapid071.reason(self.app,self.history,r)+"\n"+quick070.help_text(T)
        if self.home_port and "resolve" not in self.choices:
            title = T(f"上次 P{self.home_port} 強制復位結果待核對",
                      f"Previous P{self.home_port} Hard Return unverified")
            if r and r.port is not None:
                title += T(f"  ·  本次回報 P{r.port}", f"  ·  Now reporting P{r.port}")
            if r and (r.motion or r.alarm):
                return RED, title, T("設備回報運動中或有警報。請確認實際狀態，勿切閥、補液或重送復位。",
                                     "Motion or alarm reported. Check the devices. Do not switch, refill or repeat homing.") + (
                                         T("P0 不可排液。", " Do not drain at P0.") if r.port == 0 else "")
            if self.step == "archive_p0":
                return BLUE, title, T("P0 是閥門復位位置，不能排液。柱塞回報 0 µL，仍須現場核實機械零點。",
                                      "P0 is the valve reset position. Do not drain. The pump reports 0 µL. Verify physical zero on site.")
            if self.step == "blocked_p0":
                warning = T("P0 不可排液。", "Do not drain at P0. ")
                return AMBER, title, ("" if "P0" in self.p0_detail else warning) + self.p0_detail
            if r and r.port != self.home_port:
                return AMBER, title, T("回讀閥位與原孔不同。保留鎖定，請勿切回原孔或重送復位。",
                                       "The valve no longer reports the original port. Lock retained. Do not switch back or repeat homing.")
            if r and (r.position or r.target):
                return AMBER, title, T("柱塞位置與目標須同為 0 µL。保留鎖定，請勿補液或重送復位。",
                                       "Position and target must both read 0 µL. Lock retained. Do not refill or repeat homing.")
            return AMBER, title, T("請確認兩機停穩、實際閥位及零點。勿重送復位、切閥或補液。",
                                   "Verify physical stop, port and zero. Do not re-home, switch or compensate.")
        if self.step == "blocked_p0":
            return AMBER, T("目前回報 P0，不可排液", "Now at P0 • do not drain"), self.p0_detail
        if self.step == "p8_blocked":
            return AMBER, T("切閥結果待確認", "Valve selection unverified"), T(
                "已記錄切閥嘗試，保留鎖定。請勿重送或移動柱塞。",
                "Selection attempt recorded. Locked. Do not retry or move the plunger.")
        if self.step == "p8_review":
            return BLUE, T("待核對 P8 到位", "P8 arrival needs review"), T(
                "上次切閥未完整確認。請在現場核對 P8，再進行唯讀檢查。",
                "Previous selection unconfirmed. Verify P8 in person before the read-only check.")
        if self.step == "p8_archive":
            return BLUE, T("幫浦復原已核對，原行程待結案", "Recovery verified • interruption still open"), T(
                "請核對 P8 與實際零點後結案。這一步不會切閥、移動柱塞或續跑。",
                "Verify P8 and physical zero before closing. No valve or pump motion and no resume.")
        if self.step == "mapping":
            return AMBER, *rc_steps.describe(self.step, r, T)[:2]
        if self.service_lock:
            if self.options == ("home",):
                return AMBER, T("前次復原未到位，已回報停止", "Recovery incomplete • stop reported"), T(
                    "保留鎖定，不重送原動作。強制復位會另行排液並移動柱塞，請先確認機械已停穩。",
                    "Lock retained. No retry of the previous action. Hard Return is a separate motion that expels liquid. Verify physical stop first.")
            if "resolve" in self.options:
                if self.home_port:
                    return BLUE, T(f"P{self.home_port} 復位回讀相符，待現場確認",
                                   f"P{self.home_port} return readings match • review required"), T(
                        "確認實際停機與零點後，唯讀核對並結案。此步不移動柱塞或切閥。",
                        "Confirm physical stop and zero, then review and close. No plunger or valve motion.")
                return BLUE, T("復原後待核對", "Verify recovery"), self.outcome or T(
                    "請現場確認位置與停機，再完成唯讀核對。", "Confirm the physical position and stop before closing.")
            return AMBER, T("復原結果待確認", "Recovery unverified"), self.outcome or T(
                "保留鎖定，不會重送動作。僅在兩機停穩後按「重新檢查」。",
                "Lock retained. No command retry. Recheck only after both devices stop.")
        if r is None:
            return BLUE, T("準備檢查", "Ready to check"), T(
                "確認兩台設備停穩、原廠程式已關閉後，請按「重新檢查」取得目前讀值。",
                "Verify both devices are stationary and close the vendor utility. Select Recheck to read both devices.")
        if self.step in _ROUTES:
            planned = _service_label(self.step[3:], T)
            detail = T("先現場核對 P8，再單獨確認幫浦動作。", "Verify P8 in person before confirming pump motion separately.")
            if self.options == ("align",):
                detail = T("須先取消未完成行程，唯讀核對後才能另行排空。",
                           "Cancel the old stroke first. Verify the result before draining separately.")
            elif not self.options:
                detail = T("讀值不符合條件，保留鎖定。", "Readings do not qualify. Lock retained.")
            heading = T(f"閥回報 P8，預定{planned}", f"Valve reports P8 • {planned} selected")
            return BLUE if self.options else AMBER, heading, detail
        if self.step:
            heading, detail, _ = rc_steps.describe(self.step, r, T)
            if self.outcome and self.step=="close_waste" and r.position:
                detail = self.outcome
            return (BLUE if self.step in ("close_waste", "review_waste", "close_external") else AMBER), heading, detail
        if r.motion or r.alarm:
            heading, tone = T("停機或警報狀態待確認", "Check stop and alarms"), RED
        elif r.can_close_reset:
            heading, tone = T("復位後核對待確認", "Review after reset"), BLUE
        elif r.original_port is not None and r.position != r.target:
            heading, tone = T("閥位已變更，柱塞未達目標", "Port changed and target not reached"), AMBER
        elif r.original_port is not None:
            heading, tone = T("閥位與原行程不同", "Valve port differs from saved stroke"), AMBER
        elif r.position != r.target:
            heading, tone = T("柱塞位置與目標不同", "Position and target differ"), AMBER
        elif r.can_drain:
            heading, tone = T("柱塞尚未歸零", "Plunger above zero"), AMBER
        elif r.can_unlock:
            heading, tone = T("讀值一致，等待確認", "Readings match • review required"), BLUE
        elif r.kind == "idle":
            heading, tone = T("目前沒有待解除的鎖定", "No pending lock"), TEAL
        else:
            heading, tone = T("暫停後續操作", "Actions blocked"), AMBER
        detail = r.detail
        if self.options and r.position != r.target:
            detail = T("停止回覆不會確認舊目標已取消。讀值差不能用來補液。",
                       "STOP does not confirm target cancellation. Do not compensate for the difference.")
        elif self.options and r.can_drain:
            detail = T("核對零點及廢液流路後再選擇動作。", "Verify the reference and waste line before choosing an action.")
        return tone, heading, "  ".join(x for x in (self.outcome, detail) if x)

    def _readings(self, parent):
        T, r = self.T, self.reading
        head = row(parent, pady=(0, 5))
        label(head, T("本次回讀", "Latest readings"), 12, INK, True).pack(side="left")
        label(head, self.sample_time, 9, MUTED).pack(side="right")
        if not r and self.state!="working":
            wrapped(parent, T("尚未取得本次讀值。", "No current readings."),size=10)
            self._interruption065(parent)
            return
        values = row(parent, pady=(1, 6))
        for n, (title, value) in enumerate((
                (T("柱塞位置", "Position"), r.position if r else None),
                (T("目標位置", "Target"), r.target if r else None))):
            values.columnconfigure(n, weight=1, uniform="value")
            f = tk.Frame(values, bg="#f0f6fa", padx=10, pady=7)
            f.grid(row=0, column=n, sticky="nsew", padx=(5,0) if n else (0,5))
            label(f, title, 9, MUTED).pack(anchor="w")
            value_label = label(f, f"{fmt(value)} µL" if value is not None else "—", 15,
                                AMBER if r and n and r.position != r.target else INK, True)
            value_label.pack(anchor="w")
            if not n:
                self.current_label = value_label

        def fact(title, value, color=INK):
            bar = row(parent, pady=5)
            label(bar, title, 10, MUTED).pack(side="left")
            label(bar, value if r else "—", 10, color, True).pack(side="right")
            tk.Frame(parent, height=1, bg=LINE).pack(fill="x")

        if r and r.original_port is not None:
            fact(T("原行程閥位", "Original port"), f"P{r.original_port}")
        elif self.grade in (quick070.REVIEW,quick070.HOLD) and self.history.get("interruptedPort") in range(1,9):
            fact(T("原行程閥位", "Original port"), f"P{self.history['interruptedPort']}")
        port = f"P{r.port}" if r and r.port is not None else T("幫浦單接", "Pump only")
        if r and r.port == 0:
            port = T("P0（復位位置）", "P0 (reset)")
        fact(T("目前閥位", "Valve port"), port, AMBER if r and r.original_port is not None else INK)
        fact(T("運動回報", "Motion report"), T("運動中", "Moving") if r and r.motion else T("回報停止", "Stop reported"),
             RED if r and r.motion else INK)
        if self.grade == quick070.REVIEW:
            fact(T("實際輸送量", "Actual volume"), T("未確認", "Unknown"), AMBER)
        fact(T("警報", "Alarm"), str(r.alarm) if r and r.alarm else T("無", "None"), RED if r and r.alarm else INK)
        if r:
            ports = self.app.project["hardware"]
            scope = T("幫浦 ", "Pump ") + ports["pump"]["port"]
            if r.port is not None:
                scope += T("   ·   閥 ", "   ·   Valve ") + ports["valve"]["port"]
            link=tk.Frame(parent,bg=parent.cget("bg"))
            wrapped(link, scope, size=9)
            def show_link():
                if link.winfo_manager():
                    link.pack_forget()
                    more.configure(text=T("＋  連線明細", "＋  Connection details"))
                else:
                    link.pack(after=more,fill="x")
                    more.configure(text=T("−  連線明細", "−  Connection details"))
            more=button(parent,T("＋  連線明細", "＋  Connection details"),show_link,"flat")
            more.pack(anchor="w",pady=(3,0))
        wrapped(parent, T("柱塞位置不代表實際液量。", "Position is not a measured liquid volume."), size=9)
        if (self.state=="ready" and r and self.step in ("route_waste","stale","used","mapping")
                and r.position != r.target):
            def copy_question():
                if self.reading is r and self.state=="ready" and not self.app.busy():
                    value = rc_steps.support_note(r, T)
                    self.app.root.clipboard_clear()
                    self.app.root.clipboard_append(value)
                    self.app.notify(T("已複製型號、韌體及讀值，未對外傳送。", "Copied firmware and readings. Nothing sent."))
            button(parent, T("複製原廠詢問內容", "Copy support question"), copy_question).pack(anchor="w", pady=(4,0))
        self._interruption065(parent)

    def _interruption065(self, parent):
        T = self.T
        if self.history:
            h = self.history
            hist = tk.Frame(parent, bg="#f4f6f9", padx=9, pady=6)
            hist.pack(fill="x", pady=(7,0))
            heading = T("中斷時的歷史讀值", "At interruption • history")
            try:
                when = datetime.fromisoformat(h["endedAt"]).astimezone().strftime("%m/%d %H:%M:%S")
                heading += "   ·   " + when
            except (KeyError, TypeError, ValueError, OSError, OverflowError):
                pass
            wrapped(hist, heading, MUTED, 10, True)
            port = h.get("valvePort")
            pos = h.get("pumpPositionUl")
            data = position063.short_notice(h, T) or (f"{fmt(pos)} µL" if pos is not None else "—")
            if port is not None:
                data += f"   ·   P{port}"
            if quick070.home_pending(h):
                data = T("P8 復位當時未核實。先前 STOP 回覆不代表復位已停止。",
                         "P8 return was unverified. A prior STOP reply does not confirm a stop after homing.")
            elif h.get("stopAcknowledged"):
                data += T("   ·   STOP 已回覆", "   ·   STOP acknowledged")
            wrapped(hist, data, size=9)
            if h.get("runId"):
                wrapped(hist, T("執行編號 ", "Run ") + str(h["runId"]), size=9)

    def _checks(self, parent):
        T, r = self.T, self.reading
        if self.step == "p8_archive":
            texts = _service_checks("resolve", r, T, routed=True)
        elif self.action in _P8:
            texts = _route_checks(self.action, r, T)
        elif self.action in _SERVICE:
            texts = _service_checks(self.action, r, T, self.step in _ROUTES)
        elif self.action in rc_steps.ACTIONS:
            texts = rc_steps.checks(self.action, r, T)
        elif self.action == "close_reset":
            texts = [T("已確認柱塞與閥停穩，並依原廠說明確認機械零點",
                       "Both devices are stationary. I verified the mechanical zero per the manual."),
                     T("已現場核對 P0、原接線與流路",
                       "I verified P0, original wiring and routing on site.")]
            if r.x1:
                texts.append(T("已核對 X1 八通閥銘牌", "I verified the X1 eight-port label."))
            texts.append(T("原行程以中斷結案，不續跑也不補作",
                           "Archive as interrupted without resuming or repeating."))
        else:
            texts = [T("已確認柱塞與閥實際停穩、流路正確",
                       "Pump and valve physically stopped, route checked"),
                     T("零點有效，運動時未斷電或已依原廠說明恢復零點",
                       "Reference verified. No power loss in motion, or reference restored per manual.")]
            if r.x1:
                texts.append(T("已核對 X1 八通閥銘牌與原接線", "X1 eight-port label and original wiring verified"))
        if quick070.related(self.history) and r.kind == "run":
            texts = [*texts,T("已在現場確認無異常發熱、異音或漏液",
                              "I verified no overheating, unusual noise or leaks on site.")]
        # One unchecked, action-specific attestation. All its physical
        # preconditions are visible and reissued whenever the reading changes.
        var = tk.BooleanVar(parent, value=False)
        self.consents.append(var)
        wrapped(parent, T("請在現場確認", "Confirm on site"), INK, 10, True)
        check = tk.Checkbutton(parent, text="\n".join(texts), variable=var, command=self.arm,
                               bg="#f1f6fb", fg=INK, activebackground="#e8f1fa",
                               selectcolor=WHITE, anchor="w", justify="left", wraplength=285,
                               padx=6, pady=6, borderwidth=0)
        check.pack(fill="x", pady=(0,3))
        check.bind("<Configure>", lambda e: check.configure(wraplength=max(120, e.width-58)))

    def _routing(self):
        """Only narrow the original controls. No recovery authority is added."""
        raw = self._standard()
        r = self.reading
        if quick070.home_pending(self.app.status):
            # Do not issue a second movement or use a pre-return STOP to
            # authorize a shortcut. Preserve freshly verified manual closure.
            locked, step, options, choices = raw
            allowed = ("resolve", "archive_p0") if locked else ("unlock",)
            return (locked, step, tuple(k for k in options if k in allowed),
                    tuple(k for k in choices if k in allowed)), quick070.NORMAL
        if (raw[0] or raw[1] or not quick070.related(self.history)
                or self.pending("pump") or self.pending("valve")):
            return raw, quick070.NORMAL
        if self.state in ("failed","held"):
            return raw, quick070.HOLD
        if self.state != "ready" or not r or r.kind != "run":
            return raw, quick070.NORMAL
        if r is self.advanced_for:
            return raw, quick070.NORMAL
        from desktop import rapid071
        if ("unlock" in raw[3] and rapid071.context(self.app,self.history)
                and quick070.fresh(self.history,self.app,r,self.quick_proof)):
            return (False,"",(),("unlock",)), quick070.REVIEW
        return (False,"",(),()), quick070.HOLD

    def _advanced(self,r):
        # Show the original, separately guarded recovery choices only. This
        # selection neither unlocks nor grants consent to any operation.
        app, T = self.app, self.T
        def current():
            return (not app.busy() and app.page is self and app.active == "recovery"
                    and self.reading is r and self.state == "ready"
                    and self.grade in (quick070.REVIEW,quick070.HOLD)
                    and self._routing()[1] == self.grade and self._standard()[3])
        if not current():
            return
        if self.ask(T("進階復原", "Advanced recovery"),
                    T("已確認設備停穩，無異常發熱、異音或漏液，且已排除異常原因？\n"
                      "僅顯示原有復原選項，不會移動或解鎖。若有疑慮請選「否」。",
                      "Verified stationary devices, no overheating, unusual noise or leaks, and resolved the cause?\n"
                      "Show existing recovery options only. No motion or unlock. Choose No if unsure.")) is True and current():
            self.advanced_for = r
            self.choice = ""
            self.paint()

    def _standard(self):
        """Menu hints only. The worker must validate again under the record lock."""
        app, r = self.app, self.reading
        locked = svc.pending(self.folder)
        self.p0_detail = ""
        if (self.state != "ready" or not r or r.motion or r.alarm or app.preview is not False
                or self.pending("valve")):
            return locked, "", (), ()
        if locked and r.port == 0:
            from desktop import p0_review062
            eligible, self.p0_detail = p0_review062.assess(self.folder, r, getattr(app, "lang", "zh"))
            if (eligible is True and type(r.port) is int and r.kind == "run" and r.x1 is True
                    and app.wiring == "isolated" and not self.pending("pump")
                    and svc.pending_home_port(self.folder) in range(1, 9)
                    and all(type(v) is int and v == 0 for v in (r.position, r.target, r.motion, r.alarm))):
                return True, "archive_p0", (), ("archive_p0",)
            if eligible or not self.p0_detail:
                self.p0_detail = self.T("原始雙機或中斷紀錄無法核實，保留鎖定。",
                                        "Original devices or interruption could not be verified. Lock retained.")
            return True, "blocked_p0", (), ()
        route = waste.stage(self.folder, r)
        if route:
            if route not in ("review", "empty", "home") or r.port != 8 or app.wiring != "isolated":
                return locked, "p8_blocked", (), ()
            if not rc_steps.mapped(app.project):
                return locked, "mapping", (), ()
            if route == "review":
                if locked:
                    return True, "p8_blocked", (), ()
                return False, "p8_review", (), ("p8_review",)
            # Recovery may have been reviewed just before a restart, leaving
            # only the original run or stroke marker to archive.
            if not locked and r.position == r.target == 0:
                if waste.completed(self.folder, r):
                    if r.kind == "run" and r.can_unlock:
                        return False, "p8_archive", (), ("unlock",)
                    if r.kind == "manual" and r.original_port in range(1, 8):
                        return False, "p8_archive", (), ("close_waste",)
                return False, "p8_blocked", (), ()
        step = "p8_" + route if route else ""
        raw = svc.options(devices.recovery_hardware(app), app.wiring, self.folder, r)
        if locked:
            # A previous motion with positively confirmed STOP can qualify for
            # a separate Hard Return. Never offer a retry or fall back to legacy
            # controls. Ambiguous sets of options fail closed.
            options = raw if raw in (("resolve",), ("home",)) and r.port in range(1, 9) else ()
            return True, step, options, options
        if route:
            allowed = (("empty",), ("align",)) if route == "empty" else (("home",),)
            options = raw if raw in allowed else ()
            return False, step, options, options
        step = rc_steps.stage(app, self.folder, r)
        options = tuple(k for k in _MOTION if k in raw and r.port in range(1, 9))
        if step in ("mapping", "review_waste", "used", "route_waste"):
            options = ()
        # The old one-off target writer must never bypass the service latch.
        if step == "match_current":
            step = "" if options else "stale"
        if step in ("attempted", "stale") and options:
            step = ""
        primary = ""
        if step in _REVIEW_ACTIONS:
            primary = step
        elif not step and r.can_close_reset and r.port == 0 and r.kind == "manual" and r.original_port is not None:
            primary = "close_reset"
        elif not step and r.original_port is None and r.can_unlock:
            primary = "unlock"
        routes = ()
        if not step and app.wiring == "isolated" and r.port in range(1, 8) and rc_steps.mapped(app.project):
            available = waste.choices(app.project, app.wiring, self.folder, r)
            routes = tuple(key for key in _ROUTES if key in available)
        choices = routes + ((primary,) if primary else ()) + options
        return False, step, options, choices

    def _action_text(self, key):
        T, r = self.T, self.reading
        if key == "unlock" and self.grade == quick070.REVIEW:
            return T("唯讀複核並解除鎖定","Recheck and unlock"), T(
                "再次唯讀核對通過才解除鎖定。原流程仍列中斷，不補液、不切閥、不復位、不續跑。",
                "Only successful read-only checks release the lock. Run stays interrupted. No dosing, switching, homing or resume.")
        if key in _P8:
            return _route_text(key, r, T)
        if key in _SERVICE:
            return _service_label(key, T), _service_note(key, r, T, self.step in _ROUTES)
        names = {"unlock": T("復原並解除鎖定", "Verify and unlock"),
                 "close_reset": T("復位後核對並結案", "Verify and archive after reset"),
                 "route_waste": T("只切閥  P0 → P8", "Valve only  P0 → P8"),
                 "review_waste": T("唯讀核對 P8", "Verify P8 • read only"),
                 "close_external": T("核對外部操作並封存", "Review external move"),
                 "close_waste": T("核對並封存行程", "Verify and archive")}
        if key in rc_steps.ACTIONS:
            note = rc_steps.describe(key, r, T)[2]
        elif key == "close_reset":
            note = T("僅唯讀核對與封存。此按鈕不會執行機械復位。",
                     "Read and archive only. This action does not reset the mechanism.")
        elif r.kind == "run":
            note = T("再次唯讀核對後解除自動流程鎖定。不會補液或續跑。",
                     "Repeat read-only checks to unlock. No refill or resume.")
        elif r.kind == "drain":
            note = T("只解除這段退液的鎖定。自動流程仍須另行核對。",
                     "Close the interrupted drain only. The automatic run still needs review.")
        else:
            note = T("結束手動行程並保留柱塞位置，不會補作剩餘行程。",
                     "Close this stroke without moving or completing the remaining travel.")
        return names[key], note

    def _fixed(self):
        return bool(self.reading and self.reading.port in range(1, 8)
                    and any(key in _MOTION for key in self.choices))

    def _visible(self):
        """Fixed-outlet motion at a non-waste port requires a new service view."""
        if not self._fixed():
            return self.choices
        advanced = self.maintenance_for is self.reading
        return tuple(k for k in self.choices if (k in _MOTION) == advanced)

    def _maintenance(self, reading, enabled):
        if self.app.busy() or self.state != "ready" or self.reading is not reading or not self._fixed():
            return
        self.maintenance_for = reading if enabled else None
        self.choice = ""
        self.paint()

    def _choose(self, key, reading):
        if (self.app.busy() or self.state != "ready" or self.reading is not reading
                or (key and key not in self._visible())):
            return
        self.choice = key
        self.paint()

    def _choices(self, parent):
        T, r = self.T, self.reading
        visible = self._visible()
        fixed = self._fixed()
        advanced = fixed and self.maintenance_for is r
        if self.choice not in visible:
            self.choice = ""
        # A single read-only action can show its checks directly. Motion always
        # requires explicit selection first, followed by its own unchecked form.
        if not fixed and len(visible) == 1 and visible[0] not in _MOTION + _ROUTES:
            self.choice = visible[0]
        if self.choice:
            key = self.action = self.choice
            if key == "archive_p0":
                wrapped(parent, T("下一步", "Next action"), INK, 12, True)
                wrapped(parent, T("只結束這筆中斷紀錄，保留原始異常。再次唯讀核對通過後才解除鎖定。"
                                  "不切閥、不移動柱塞，也不續跑。",
                                  "Keep the original fault and archive this run as interrupted. The lock is released only after another read-only check. No motion or resume."), INK)
                self.submit_button = button(parent, T("封存中斷實驗", "Archive interrupted run"),
                                            lambda: self.submit(key) if self.reading is r else None, "primary")
                self.submit_button.pack(fill="x", pady=(6,0))
                self.arm()
                return
            title, note = self._action_text(key)
            head = row(parent, pady=(0, 5))
            if fixed or len(visible) > 1 or key in _MOTION + _ROUTES:
                button(head, T("‹ 重選", "‹ Back"), lambda: self._choose("", r), "flat", width=-5).pack(side="right")
            wrapped(head, title, INK, 11, True)
            if key in _ROUTES:
                wrapped(parent, T(f"第 1 步只切閥 P{r.port} → P8，不啟動幫浦。",
                                  f"Step 1 moves only the valve from P{r.port} to P8. No pump motion."), AMBER, 10, True)
                wrapped(parent, _valve_warning(T), RED)
            elif key in _MOTION:
                if r.port == 1:
                    wrapped(parent, T("P1 仍接晶片時，禁止執行。", "Do not proceed while P1 connects to a chip."), RED, 10, True)
                if advanced:
                    wrapped(parent, T(f"進階維護 · 固定 P{r.port}，不切至 P8。僅限此孔已改接廢液。",
                                      f"Service only · stay at P{r.port}. No switch to P8. This port must lead only to waste."),
                            RED, 10, True)
                else:
                    wrapped(parent, T("第 2 步 · 固定 P8 廢液孔，不切閥。" if self.step in _ROUTES else "固定 P8 廢液孔，不切閥。",
                                      "Step 2 · Hold P8 waste." if self.step in _ROUTES else "Hold P8 waste."), AMBER, 10, True)
            wrapped(parent, note, RED if key == "home" else AMBER if key in _MOTION or key == "route_waste" else INK)
            self._checks(parent)
            motion = key in _MOTION + _ROUTES or key == "route_waste"
            if key in _ROUTES:
                title = T("只切閥至 P8", "Valve only to P8")
            elif key in _MOTION:
                title = f"P{r.port}  " + title
            self.submit_button = button(parent, T("確認", "Confirm") + "  ·  " + title, lambda: self.submit(key),
                                        "danger" if motion else "primary", state="disabled")
            self.submit_button.pack(fill="x", pady=(6,0))
            return
        if advanced:
            button(parent, T("‹ 返回一般復原", "‹ Back to recovery"),
                   lambda: self._maintenance(r,False), "flat").pack(anchor="w")
            wrapped(parent, T(f"進階維護 · 固定 P{r.port}，不切閥",
                              f"Service only · stay at P{r.port}"), RED, 12, True)
            if r.port == 1:
                wrapped(parent, T("P1 仍接晶片時，禁止移動柱塞。",
                                  "Do not move the plunger while P1 connects to a chip."), RED, 10, True)
            wrapped(parent, T(f"僅限 P{r.port} 已與晶片及試劑隔離，並改接廢液。此處不會切至 P8。",
                              f"Use only if P{r.port} is isolated from chip and reagents and connected to waste. No switch to P8."), RED)
        elif any(key in _ROUTES for key in visible):
            wrapped(parent, T(f"第 1 步 · P{r.port} → P8 廢液孔", f"Step 1 · P{r.port} → P8 waste"), BLUE, 12, True)
            wrapped(parent, T("先只切閥，核對 P8 後再確認幫浦動作。", "Valve only. Verify P8 before confirming pump motion."), INK)
        elif not visible:
            wrapped(parent, T("這次無法確認 P8 路徑，請先核對設備與流路。", "P8 route unavailable. Check setup and routing first."), AMBER, 10, True)
        else:
            wrapped(parent, T("下一步", "Next action"), INK, 12, True)
        priority = next((key for key in ("unlock", "close_reset", "close_waste", "p8_home", "home",
                                         "p8_empty", "empty", "align") if key in visible), None)
        for key in visible:
            title, note = self._action_text(key)
            if key in _MOTION:
                title = f"P{r.port}  " + title
            style = "primary" if key == priority and not advanced else "normal"
            choose = button(parent, title + "  ›", lambda k=key: self._choose(k, r), style)
            choose.pack(fill="x", pady=(6,3))
            self.selectors[key] = choose
            wrapped(parent, note, AMBER if key == "home" else MUTED, 9)
        if fixed and not advanced:
            tk.Frame(parent, bg=LINE, height=1).pack(fill="x", pady=(9,4))
            self.maintenance = button(parent,
                T(f"進階維護 · 固定 P{r.port}，不切閥", f"Service · stay at P{r.port}"),
                lambda: self._maintenance(r,True), "flat")
            self.maintenance.pack(fill="x")

    def _guide(self, parent):
        T, r = self.T, self.reading
        self.maintenance = self._approval = self.advanced = None
        self.consents, self.selectors, self.action, self.submit_button = [], {}, "", None
        if self.choices:
            self._choices(parent)
        else:
            label(parent, T("下一步", "Next action"), 12, INK, True).pack(anchor="w", pady=(0,5))
            if self.state == "working" and self.running in _ROUTES:
                text = T("只切閥，請在旁確認實際閥位。幫浦不會自動啟動。",
                         "Valve only. Observe the physical port. The pump will not start automatically.")
            elif self.state == "working" and self.running in _MOTION:
                port = self.app.recovery_port
                if self.running == "home":
                    text = T(f"固定 P{port}。請在旁監看，確認柱塞實際停穩。勿重送。",
                             f"Fixed at P{port}. Monitor the plunger until physically stopped. Do not retry.")
                else:
                    text = T(f"固定 P{port}。按 F12 可要求停止。", f"Fixed at P{port}. F12 requests a stop.")
            elif self.state in ("checking","working"):
                text = T("請等待核對結果。", "Wait for verification.")
            elif self.state == "archived":
                text = T("請回到機台狀態確認，按「重新檢查」。閥門仍在 P0，不能排液。",
                         "Return to Machine check and select Read devices. Do not drain at P0.")
                button(parent,T("回機台狀態確認","Machine check"),self.app.back060,"primary").pack(fill="x",pady=(0,7))
            elif self.step == "blocked_p0":
                text = T("請保留原始紀錄，勿切回原孔或重送復位。若條件無法確認，請保留鎖定並匯出通訊診斷。",
                         "Keep the original records. Do not switch back or repeat homing. If uncertain, keep the lock and export Diagnostics.")
            elif self.home_port:
                text = T("兩機停穩後，按「唯讀核對上次復位」。核對時只讀取閥位、柱塞狀態及設備資料，"
                         "不會切閥或驅動柱塞。若復位仍在進行，F12 無法停止復位。",
                         "Once both devices have stopped, select “Review return · read only”. "
                         "This checks port, pump state and identity without motion. F12 cannot stop homing.")
            elif self.step in _ROUTES + ("p8_blocked",):
                text = T("核對原接線、實際閥位及 P8 廢液流路。兩機停穩後按「重新檢查」，勿重送動作。",
                         "Verify original wiring, the physical port and P8 waste line. Recheck after both devices stop. Do not retry.")
            elif self.step == "mapping":
                text = rc_steps.describe(self.step, r, T)[2]
            elif self.service_lock:
                text = T("尚未確認復原結果。請核對原設備、流路、實際停機與零點。僅在停穩後按「重新檢查」，勿重送動作。",
                         "Recovery unverified. Verify original devices, route, stop and reference. Recheck only when stationary. Do not retry.")
                if "F12" not in self.outcome:
                    text += T("\n若強制復位已送出，F12 無法停止復位。",
                              "\nIf Hard Return was sent, F12 cannot stop it.")
            elif self.state == "released":
                text = T("重新開始前請核對流路與位置。原流程仍列為中斷。",
                         "Check routing and position before starting again. The interrupted run stays incomplete.")
                if r and r.kind == "run" and self.history.get("runId"):
                    quick070.offer(parent,self.app,self.history["runId"])
            elif self.state == "held":
                text = T("需要處理時再按「重新檢查」。", "Select Recheck when ready to continue.")
            elif self.pending("valve"):
                text = T("請至「單獨測試」核對上次切閥結果。", "Verify the previous valve selection in Manual.")
            elif self.state != "ready" or not r:
                text = T("尚無可用讀值。無法確認停機時，請先檢查設備與供電，勿重送動作。",
                         "No verified readings. Check motion and power if stop is uncertain. Do not retry the stroke.")
            elif r.motion or r.alarm:
                text = T("請立即確認設備狀態，停穩並排除警報後重新檢查。",
                         "Inspect devices now. Recheck after stopping and resolving alarms.")
            elif self.grade == quick070.HOLD:
                text = T("保留中斷紀錄。請匯出通訊診斷，確認設備狀態及異常原因後重新檢查。",
                         "Keep the interruption record. Export diagnostics and recheck after investigating the fault and device status.")
            elif self.step:
                text = rc_steps.describe(self.step, r, T)[2]
            elif r.port == 0:
                text = T("P0 沒有可確認的排液出口。禁止排液或強制復位，請核對閥位。",
                         "P0 has no verified outlet. Do not drain or home. Check the valve.")
            elif r.original_port is not None or r.position != r.target or r.kind != "idle":
                text = T("保留鎖定。勿續跑、切閥或退液。核對原設備、停機與流路後重新檢查。",
                         "Locked. Do not resume, switch ports or drain. Verify the original devices, stop and route, then recheck.")
            else:
                text = T("確認流路後可返回單獨測試。", "Check routing before returning to Manual.")
            wrapped(parent, text, AMBER if self.service_lock or self.state == "failed" else INK)
            if self.grade == quick070.HOLD or self.step == "blocked_p0" or (self.state == "failed" and self.home_port):
                button(parent, T("通訊診斷  ›", "Diagnostics  ›"),
                       lambda: self.app.go("diagnostics")).pack(fill="x", pady=(6,0))
        if (self.grade in (quick070.REVIEW,quick070.HOLD) and r and self.state=="ready"
                and self._standard()[3]):
            self.advanced = button(parent,T("進階復原  ›","Advanced recovery  ›"),lambda:self._advanced(r),"flat")
            self.advanced.pack(fill="x",pady=(8,0))
        if (not self.service_lock and not self.step and r and r.kind in ("manual", "idle") and r.port == 8
                and r.position == r.target == 0 and not self.action
                and self.state in ("released","ready") and not (self.pending("pump") or self.pending("valve"))
                and not self.app.status.get("recoveryRequired") and not (r.motion or r.alarm)):
            from desktop import rc_pair
            button(parent, T("連動測試  P7 → P8", "Pair test  P7 → P8"), lambda: rc_pair.launch(self.app),
                   "primary").pack(fill="x",pady=(7,0))

    def arm(self):
        if self.center074 is not None:
            return False
        # The on-site action is valid only during the original button callback.
        if self.grade==quick070.REVIEW:
            from desktop import rapid071
            return bool(self.state=="ready" and self.action=="unlock" and self.reading is not None
                        and self.clicked071 is self.reading and self._visible()==("unlock",)
                        and rapid071.current(self))
        # The P0 archive uses one explicit, default-cancel confirmation instead
        # of a checkbox. No motion action is armed by this branch.
        review = (self.action == "archive_p0" and self.step == "archive_p0" and self.service_lock
                  and self.choices == ("archive_p0",) and self.home_port in range(1,9)
                  and self.app.page is self and self.app.active == "recovery")
        enabled = bool(self.state == "ready" and self.reading and not self.app.busy()
                       and self.action in self._visible()
                       and (review if self.action == "archive_p0" else self.consents and all(v.get() for v in self.consents)))
        if self.submit_button is not None and self.submit_button.winfo_exists():
            self.submit_button.configure(state="normal" if enabled else "disabled")
        return enabled

    def paint(self):
        T = self.T
        for w in self.content.winfo_children():
            w.destroy()
        self.center_button074 = None
        if self.center074 is not None:
            self.top071.pack_forget()
            self.retry.configure(state="disabled")
            self.center074.paint()
            return
        (self.service_lock, self.step, self.options, self.choices), self.grade = self._routing()
        self.home_port = svc.pending_home_port(self.folder) if self.service_lock else None
        if self.state != "ready":
            self.maintenance_for = None
            self.advanced_for = None
        self.retry.configure(
            text=T("唯讀核對上次復位", "Review return · read only") if self.home_port else T("重新檢查", "Recheck"),
            style="TButton" if self._visible() or self.state == "archived" else "Review.TButton" if self.home_port else "Primary.TButton")
        self.ticket071=None
        if self.embedded071 or self.grade==quick070.REVIEW or (self.release071 and self.state in ("working","released")):
            from desktop import rapid071
            self.top071.pack_forget()
            self.retry.configure(state="disabled" if self.state in ("checking","working") else "normal")
            rapid071.paint(self)
            if not self.embedded071 and self.state == "ready" and quick070.related(self.history):
                from desktop import center074
                center074.entry(self, secondary=True)
            return
        if not self.top071.winfo_manager():
            self.top071.pack(fill="x",pady=(0,10),before=self.content)
        tone, heading, text = self._summary()
        # A STOP echo alone cannot clear a later movement warning. Keep
        # the earlier warning visible before a new independent reading.
        warning = verify064.motion_warning(T,self.history) if self.history and self.reading is None else ""
        if quick070.home_pending(self.app.status) and self.reading is None:
            warning = T("P8 復位未核實，請先確認兩機實際停穩。", "P8 return unverified. Check both devices for physical stop.")
        if warning and self.state not in ("working","archived"):
            tone, heading, text = RED, T("中斷紀錄  ·  ","At interruption  ·  ")+warning, "  ".join(filter(None,(heading,text)))
        banner = tk.Frame(self.content, bg={RED:"#fcebed", AMBER:"#fff3db", TEAL:"#e5f5f2"}.get(tone,"#e9f2fd"))
        banner.pack(fill="x", pady=(0,10))
        tk.Frame(banner, bg=tone, width=4).pack(side="left",fill="y")
        self.hold = button(banner, T("保留鎖定","Keep locked") if self.grade == quick070.REVIEW else T("保留目前位置", "Keep position"), self.keep)
        if self.state == "ready" and self.choices and not self.service_lock:
            self.hold.pack(side="right",padx=12,pady=8)
        strip = tk.Frame(banner, bg=banner.cget("bg"))
        strip.pack(side="left", fill="both", expand=True, padx=12, pady=7)
        wrapped(strip, heading, tone, 12, True, 460)
        if text:
            wrapped(strip, text, INK, 10, width=500)
        if self.service_lock and self.state not in ("checking","working"):
            notice = svc.pending_home_notice(self.folder,T)
            if notice and notice not in text:
                wrapped(strip, notice, AMBER, 10, width=500)
        busy = self.state in ("checking","working")
        for btn in (self.retry, self.hold):
            btn.configure(state="disabled" if busy else "normal")
        if not busy and self.state not in ("released","archived") and (
                quick070.HOLD in (self.grade, quick070.level(self.history)) or self.state == "failed" or self.home_port
                or quick070.related(self.history)):
            from desktop import center074
            center074.entry(self, secondary=bool(self.choices))
        pair = row(self.content, pady=0)
        blocks = []
        for n, render in enumerate((self._readings, self._guide)):
            pair.columnconfigure(n,weight=1,uniform="columns")
            block = card(pair)
            blocks.append(block)
            block.grid(row=0,column=n,sticky="nsew",padx=(6,0) if n else (0,6))
            render(block)
        # Move existing controls rather than rerendering on resize. Consent is
        # tied to the evidence and action, independent of the layout.
        def arrange(event):
            compact = event.width < max(680, int(775 * responsive061.scale_of(pair)))
            if getattr(pair, "_compact", False) == compact:
                return
            pair._compact = compact
            pair.columnconfigure(1, weight=0 if compact else 1, uniform="" if compact else "columns")
            for i, block in enumerate(blocks):
                if compact:
                    block.grid_configure(row=1-i, column=0, padx=0, pady=(0,8))
                else:
                    block.grid_configure(row=0, column=i, padx=(6,0) if i else (0,6), pady=0)
        pair.bind("<Configure>", arrange)
        foot = row(self.content, pady=(9,0))
        button(foot,T("設備與孔位", "Devices"),lambda:self.app.go("setup")).pack(side="right")
        if getattr(self.app,"stage060","main")=="main" or self.pending("valve") or self.pending("pump"):
            button(foot,T("單獨測試", "Manual tests"),lambda:self.app.go("manual")).pack(side="right",padx=6)
        wrapped(foot, T("移動中斷電後須重建機械零點。帶壓時勿拆管或切閥。",
                        "After power loss in motion, re-establish the reference. Never disconnect or switch a pressurized line."), size=9)

    def keep(self, reason=""):
        if self.app.busy() or self.center074 is not None:
            return
        self.state = "held"
        self.reading, self.sample_time = None, ""
        self.outcome = reason or self.T("未發出移動或停止指令，待核對紀錄保留。請確認實際停機。",
                                       "No move or STOP sent. Pending records retained. Verify actual stop.")
        self.paint()
        self.app.notify(self.outcome)

    def recheck(self, note=""):
        if not self.app.busy():
            self._run("check", note)

    def submit(self, action):
        if self.grade==quick070.REVIEW or self.embedded071:
            return
        r, T = self.reading, self.T
        if action not in _REVIEW_ACTIONS or action != self.action or not self.arm():
            return
        if action == "archive_p0":
            title = T("封存中斷實驗", "Archive interrupted run")
            note = T(f"上次在 P{self.home_port} 強制復位，現在回報 P0。請確認以下情況都屬實。\n\n"
                     "我親眼確認柱塞已回零並停穩後才斷電，運動中沒有斷電。\n"
                     "我已核對原柱泵、X1 八通閥與接線。兩機停穩，閥在 P0，機械零點有效。\n\n"
                     "若有任何不確定，請按「取消」。按「確定」將再次唯讀核對後封存為中斷，不移動也不續跑。",
                     f"Previous Hard Return at P{self.home_port}. Now reporting P0. Confirm all statements.\n\n"
                     "I saw the plunger return to zero and stop before power was removed. Power was not lost during motion.\n"
                     "I verified the original pump, X1 valve and wiring. Both are stationary, the valve is at P0, and the mechanical reference is valid.\n\n"
                     "If unsure, cancel. OK repeats the read-only check and archives the interruption without motion or resume.")
        elif action in _ROUTES:
            title = T("只切閥至 P8", "Valve only to P8")
            note = T(f"已確認無壓且切換途中安全。只切閥 P{r.port} → P8 一次？\n"
                     "幫浦不會啟動。到位後須現場核實 P8，再另行確認幫浦動作。\n",
                     f"Unpressurized and safe throughout rotation. Switch only the valve P{r.port} → P8 once?\n"
                     "The pump stays stopped. Verify P8 in person and confirm pump motion separately.\n") + _valve_warning(T)
        elif action == "p8_review":
            title, note = self._action_text(action)
            note += T("\n已現場核實閥停在 P8，是否唯讀核對到位結果？",
                      "\nValve physically verified at P8. Check arrival without motion?")
        elif action in _SERVICE:
            title, note = self._action_text(action)
            if action in _MOTION:
                if action == "home":
                    title = T(f"確認強制復位至零點 · 固定 P{r.port}", f"Confirm Hard Return · P{r.port}")
                    note = T("接下來的復位程序無法中斷。請勿關閉電源。\n",
                             "Hard Return cannot be interrupted. Do not power off.\n") + note
                if self.service_lock:
                    note += T("\n前次復原未到位。這次將單獨執行強制復位。",
                              "\nPrevious recovery incomplete. This starts a separate Hard Return.")
                note += T(f"\n\n固定 P{r.port}。已確認該孔與晶片、試劑隔離，僅通往開放廢液容器且無壓。"
                          "是否只執行一次？",
                          f"\n\nFixed at P{r.port}. Confirm isolation from the chip and reagents, with an unpressurized outlet to vented waste only. Send once?")
            else:
                note += T("\n\n已核實實際停機、位置與零點。是否核對並結束這筆復原？",
                          "\n\nPhysical stop, position and reference verified. Review and close this recovery?")
        elif action in rc_steps.ACTIONS:
            title, note = rc_steps.confirm(action, r, T)
        elif action == "close_reset":
            title = T("復位後核對並結案", "Verify and archive after reset")
            note = T(f"原行程 P{r.original_port}，目前 P0。柱塞與目標均回報 0 µL。\n"
                     "再次唯讀核對後，將原行程封存為中斷並解除這筆鎖定？不會移動、切閥或續跑。",
                     f"Original P{r.original_port}, now P0. Position and target both read 0 µL.\n"
                     "Recheck, archive the stroke as interrupted and release its lock? No motion, valve switching or resume.")
        else:
            title = T("復原並解除鎖定", "Verify and unlock")
            note = T("確認已停穩、流路正確、零點有效。重新核對後解除本次鎖定？不會續跑、補液或切閥。",
                     "Stopped, routing checked and reference valid? Verify and close this interruption without resuming, refilling or switching ports.")
            if quick070.related(self.history):
                note += T("\n實際輸送量未確認。若無法確認溫度或有異常發熱，請選「否」並保留鎖定。",
                          "\nActual volume unknown. If temperature is uncertain or abnormal, choose No and keep locked.")
        approved = (messagebox.askokcancel(title, note, parent=self.app.root, default=messagebox.CANCEL, icon=messagebox.WARNING)
                    if action == "archive_p0" else self.ask(title, note))
        if approved is True and self.reading is r and self.action == action and self.arm():
            self._approval = (r, action)
            self._run(action)
        elif self.reading is r:
            for var in self.consents:
                var.set(False)
            self.arm()

    def tick(self):
        if self.center074 is not None:
            self.center074.tick()
            return
        if self.progress is not None and self.abort is not None:
            if self.abort.is_set():
                status = (self.T("取消監看", "Monitoring off") if self.running == "home"
                          else self.T("等待停機核對", "Checking stop"))
                self.current_label.configure(text=status,fg=RED)
                return
            while True:
                try:
                    pos = self.progress.get_nowait()
                except Empty:
                    return
                self.current_label.configure(text=f"{pos} µL",fg=BLUE)

    def _run(self, action, note=""):
        if self.center074 is not None:
            return
        # Snapshot all UI inputs on the main thread before starting background I/O.
        app, T, previous = self.app, self.T, self.reading
        approval, self._approval = self._approval, None
        if self.embedded071:
            from desktop import rapid071
            if (not rapid071.current(self) or action not in ("check","unlock")
                    or (action=="unlock" and self.grade!=quick070.REVIEW)):
                return
        if action not in _REVIEW_ACTIONS + ("check",) or app.preview is not False or app.busy():
            return
        if action in _REVIEW_ACTIONS and (not approval or approval[0] is not previous or approval[1] != action
                                         or self.action != action or not self.arm()):
            return
        if action != "check" and self._routing() != ((self.service_lock, self.step, self.options, self.choices),self.grade):
            if action == "archive_p0":
                self.keep(T("核對條件已改變，未封存。請重新檢查。", "Review conditions changed. No archive. Recheck. ")
                          + self.p0_detail)
            else:
                self.keep()
            return
        runner, lang, folder = app.runner, app.lang, self.folder
        # Read the journal off the UI thread. Bind a fresh inspection to the
        # exact same sealed interruption until consent is submitted or dropped.
        require_quick = action == "unlock" and self.grade == quick070.REVIEW
        self.release071=require_quick
        receipt, self.quick_proof = self.quick_proof, None
        inspected_proof = None
        cancel = Event()
        config = devices.recovery_hardware(app)
        params = (config, app.wiring, folder, runner, cancel, lang)
        # Keep a route-bound project independent of later edits in the Tk event loop.
        archive = self.step == "p8_archive"
        routed = archive or action in _P8 or (action in _SERVICE and self.step in _ROUTES)
        project = deepcopy(app.project) if routed or require_quick else None
        remainder=None
        self.running, self.choice = action, ""
        queue = SimpleQueue() if action in ("empty", "home") else None
        self.state = "checking" if action == "check" else "working"
        routing = T("只切閥至 P8，等待到位回讀", "Selecting P8 • waiting for readback")
        reviewing = T("唯讀核對 P8", "Verifying P8 without motion")
        self.outcome = {
            "p8_empty": routing, "p8_home": routing, "p8_review": reviewing,
            "route_waste": routing, "review_waste": reviewing,
            "align": T("正在設定目標為目前位置", "Setting target to current position"),
            "empty": T("正在排空，等待位置核對", "Draining and checking position"),
            "home": T("強制復位與零點核對中", "Hard Return and reference check"),
            "resolve": T("正在唯讀核對復原結果", "Verifying recovery without motion"),
            "close_external": T("唯讀核對原廠操作後的位置與 P8", "Verifying external position and P8 • read only"),
            "close_waste": T("重新核對紀錄與 P8", "Reviewing records and P8"),
            "unlock": T("正在核對解除條件", "Verifying unlock conditions"),
            "close_reset": T("正在唯讀核對復位狀態", "Verifying reset readings"),
            "archive_p0": T("正在唯讀核對 P0、柱塞零點與中斷紀錄", "Checking P0, plunger zero and records without motion"),
            "check": "",
        }[action]
        self.progress, self.abort = queue, cancel
        self.reading, self.sample_time = None, ""
        if action in _MOTION:
            app.recovery_port = previous.port
            app.recovery_standalone = False
        self.paint()
        app.test_cancel = cancel
        app.read_only071=bool(require_quick or action=="check")
        app.homing051 = action == "home"
        app.pump_active = action in ("empty", "align")

        def work():
            nonlocal inspected_proof,remainder
            try:
                from desktop import rc_recover
                if action == "check":
                    inspected_proof = quick070.proof(self.history,runner)
                    if self.embedded071 and not inspected_proof:
                        raise ValueError(T("行程封存、原始紀錄或復原歷程已變更。保留鎖定。",
                                           "Stroke or recovery records changed. Lock retained."))
                    return rc_recover.inspect(*params)
                if require_quick and not receipt:
                    raise ValueError(T("中斷紀錄或復原歷程無法核對，請保留鎖定。",
                                       "Interruption or recovery history cannot be verified. Keep locked."))
                if action == "archive_p0":
                    from desktop import p0_review062
                    return p0_review062.close(*params, previous, confirmed=True, zero_known=True,
                                              stopped_before_power_off=True, port_confirmed=True, allow_x1=previous.x1)
                if archive and (action not in ("unlock", "close_waste")
                                or not waste.mapped(project, config) or not waste.completed(folder, previous)):
                    raise ValueError(T("P8 復原紀錄或設定已變更。請重新檢查。",
                                       "P8 recovery records or settings changed. Recheck."))
                if action in _P8:
                    return waste.perform(*params, previous, project=project, action=action,
                                         confirmed=True, pressure_clear=True, waste_clear=True,
                                         allow_x1=previous.x1, primed=True, zero_known=action == "p8_empty")
                if action in ("route_waste", "review_waste"):
                    from desktop import rc_route
                    fn = rc_route.select_waste if action == "route_waste" else rc_route.confirm_arrival
                    return fn(*params, previous, confirmed=True, pressure_clear=True,
                              waste_clear=True, allow_x1=previous.x1)
                if action in _SERVICE:
                    return svc.perform(*params, previous, action=action, confirmed=True,
                                       allow_x1=previous.x1, waste_port=previous.port, primed=True,
                                       zero_known=action != "home", home_understood=action == "home",
                                       progress=queue.put if queue is not None else None,
                                       **({"project": project} if routed else {}))
                if action == "close_external":
                    return rc_recover.close_external(*params, previous, confirmed=True, zero_known=True,
                                                      primed=True, port_confirmed=True, allow_x1=previous.x1)
                if action == "close_waste":
                    return rc_recover.close_waste(*params, previous, confirmed=True, zero_known=True,
                                                  port_confirmed=True, allow_x1=previous.x1)
                if action == "close_reset":
                    return rc_recover.close_reset(*params, previous, confirmed=True, zero_known=True,
                                                  port_confirmed=True, allow_x1=previous.x1)
                released=rc_recover.unlock(*params, previous, confirmed=True, zero_known=True,
                                         allow_x1=previous.x1,
                                         **({"quick_receipt": receipt} if require_quick else {}))
                # A separate local projection cannot veto or perform a release.
                # Opening the review and accepting it both re-verify this evidence.
                if require_quick and not released.get("recoveryRequired"):
                    try:
                        from desktop import progress070
                        view=progress070.inspect(runner.record,self.history["runId"])
                        remainder=progress070.propose(runner.record,view,project,params[1])
                    except progress070.handoff._BAD:
                        remainder=None
                return released
            except Exception as exc:
                return exc

        def done(result):
            app.homing051 = app.pump_active = False
            app.test_cancel = self.progress = self.abort = None
            app.read_only071=False
            self.running = ""
            app.status = runner.snapshot()
            if action=="check" and cancel.is_set():
                result=ValueError(T("已取消唯讀核對。未解除鎖定。","Check cancelled. No lock released."))
            app.indicate()
            if isinstance(result,Exception):
                self.state, self.outcome = "failed", message(lang, result)
                if action == "home":
                    self.outcome += " " + _hard_warning(T)
                elif action in _ROUTES:
                    self.outcome += " " + _valve_warning(T)
                app.test_log.append(self.outcome)
            elif action == "check":
                if result.trace:
                    app.test_log.append(result.trace)
                self.quick_proof = inspected_proof
                self.reading, self.sample_time = result, datetime.now().strftime("%H:%M:%S")
                self.state, self.outcome = "ready", note
            elif action == "archive_p0":
                if (not isinstance(result,str) or not result or app.status.get("recoveryRequired")
                        or svc.pending(folder) or self.pending("pump") or self.pending("valve")):
                    self.state = "failed"
                    self.outcome = T("未能確認封存結果，請保留原始紀錄並重新核對。",
                                     "Archive not verified. Keep the records and recheck.")
                else:
                    app.transient_pairing = None
                    app.reading060 = app.resume_offer060 = None
                    self.state, self.outcome = "archived", result
                app.test_log.append(self.outcome)
            elif action in _SERVICE + _P8 or action in ("route_waste", "review_waste"):
                app.test_log.append(result)
                if action == "resolve" and not (app.status.get("recoveryRequired") or svc.pending(folder)
                                                or self.pending("pump") or self.pending("valve")):
                    app.transient_pairing = None
                self.recheck(result)
                return
            elif action in ("close_waste","close_external") and previous.position:
                self.recheck(T("已封存原行程，柱塞保留原位。", "Archived. Plunger position retained."))
                return
            elif app.status.get("recoveryRequired") or self.pending("pump") or self.pending("valve"):
                self.recheck(T("仍有待核對紀錄。", "Another review is required."))
                return
            else:
                app.transient_pairing = None
                self.state = "released"
                if require_quick:
                    self.remainder071=remainder if app.project==project else None
                    app.reading060=app.resume_offer060=None
                    app.checked_zero060=app.just_reset060=False
                    app.problem060=""
                self.reading, self.sample_time = previous, datetime.now().strftime("%H:%M:%S")
                self.outcome = T("未重送動作，也未續跑。", "No retries or automatic resume.")
                if action == "close_reset":
                    self.outcome = T("已將未完成的手動行程封存為中斷。未移動也未續跑。",
                                     "Manual stroke archived as interrupted. No motion or resume.")
                if action == "close_waste":
                    self.outcome = T("已封存原行程。請確認測試液與管路後再進行連動測試。",
                                     "Archived. Verify test liquid and routing before a pair test.")
                if previous.port == 0:
                    self.outcome += T(" 閥在 P0，請先至單獨測試選擇工作孔位。",
                                      " Valve at P0. Select a working port in Manual.")
            self.paint()
            app.notify(self.outcome or self._summary()[1], self.state == "failed")
        app.io(work, done)
        # A failed thread creation never entered the worker. Discard consents
        # and require a fresh inspection just as for a failed worker check.
        if self.abort is cancel and not app.pending and app.test_cancel is None:
            app.homing051 = app.pump_active = app.read_only071 = False
            self.abort = self.progress = None
            self.state, self.running = "failed", ""
            self.outcome = T("無法啟動通訊，請重新檢查。", "Could not start I/O. Recheck.")
            self.paint()
