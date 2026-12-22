"""Inline, supervised recovery. No driver, background retry, or direct marker edits."""
from copy import deepcopy
from datetime import datetime
import os
from pathlib import Path
from queue import SimpleQueue, Empty
from threading import Event

from desktop import devices, rapid071, recovery051, severe074, timeout078, startup081
from desktop.errors import message
from desktop.widgets import tk, button, label, row, card, BLUE, RED, TEAL, INK, MUTED, AMBER, WHITE


def _text(parent, text, color=INK, size=10, bold=False):
    item = label(parent, text, size, color, bold, wraplength=550)
    item.pack(fill="x", pady=(1, 4))
    item.bind("<Configure>", lambda e: item.configure(wraplength=max(125, e.width-5)))
    return item


def entry(panel, *, secondary=False):
    """Do not inherit any consent, proof or reading from the usual review."""
    if panel.embedded071 or panel.app.preview is not False:
        return
    T = panel.T
    def open_center():
        if (panel.center_button074 is not trigger or panel.center074 is not None
                or not rapid071.current(panel)):
            return
        panel._approval = panel.advanced_for = panel.maintenance_for = None
        panel.reading = panel.quick_proof = panel.ticket071 = panel.clicked071 = None
        panel.release071, panel.remainder071 = False, None
        panel.action = panel.choice = panel.sample_time = ""
        panel.consents, panel.selectors, panel.options, panel.choices = [], {}, (), ()
        panel.submit_button = panel.advanced = panel.hold = None
        panel.state = "held"
        panel.center074 = Center(panel)
        panel.center074.check()
    bar = row(panel.content, pady=(0, 10))
    trigger = panel.center_button074 = button(bar, T("嚴重異常復原中心", "Severe fault recovery"),
                                               open_center, "flat" if secondary else "primary")
    trigger.pack(side="left", padx=(0, 10))
    r = panel.reading
    if (panel.step == "p8_blocked" and r and r.kind == "run" and r.port == 8
            and r.position == r.target == r.motion == r.alarm == 0):
        _text(bar, T("P8 已回報 0／0。請開啟復原中心，唯讀核對切閥紀錄與零點。",
                     "P8 reports 0/0. Open severe fault recovery to verify the valve record and zero without motion."),
              BLUE, 10, True)
    else:
        _text(bar, T("重新連線，先唯讀核對。開啟時不會移動或解鎖。",
                     "Reconnect and check. Opening this view sends no motion command and keeps the lock."), MUTED, 9)
    if not secondary:
        panel.retry.configure(style="TButton")


class Center:
    def __init__(self, panel):
        self.panel, self.app, self.T = panel, panel.app, panel.T
        self.state = "idle"
        self.snapshot = self.binding = self.progress = self.cancel = None
        self.outcome = self.report = self.when = ""
        self.operation = self.action = ""
        self.consents = []
        self.checking_p8 = False
        self.timeout078 = False
        self.startup081 = self.auto081 = False
        self.confirming = False
        self._approval = None
        self._pressed = None

    def _current(self):
        return (self.panel.center074 is self and not self.confirming
                and self.state not in ("checking", "working") and rapid071.current(self.panel))

    def _binding(self):
        a = self.app
        return (devices.recovery_hardware(a), a.wiring, deepcopy(a.project), a.runner,
                a.status.get("runId"), a.status.get("recoveryRequired"))

    def _redraw(self):
        self.panel.paint()
        self.app.canvas.yview_moveto(0)

    def leave(self, inspect=False):
        if not self._current():
            return
        p = self.panel
        p.center074 = None
        p.history = deepcopy(self.app.status) if self.app.status.get("recoveryRequired") else {}
        p.state = "released" if self.state == "released" else "held"
        p.outcome = self.outcome if p.state == "released" else ""
        p.paint()
        self.app.canvas.yview_moveto(0)
        if inspect:
            p.recheck()

    def check(self, note=""):
        if self._current() and self.state != "released":
            self._run("check", note)

    def _open_folder(self):
        if not self._current() or not self.report:
            return
        try:
            root = self.panel.folder.absolute() / "RecoveryReports"
            item = Path(self.report)
            if (not item.is_absolute() or item.parent != root or item.suffix != ".json"
                    or not item.is_file() or item.is_symlink() or root.is_symlink()
                    or getattr(root, "is_junction", lambda: False)()
                    or root.resolve(strict=True).parent != self.panel.folder.resolve(strict=True)):
                raise ValueError
            if os.name == "nt":
                os.startfile(str(root), "open")
            else:
                self.app.notify(str(root))
        except (ValueError, OSError, RuntimeError):
            self.app.notify(self.T("無法開啟報告資料夾。請檢查本機紀錄。", "Cannot open the report folder. Check local storage."), True)

    def _allowed(self):
        s = self.snapshot
        if (self.state != "ready" or s is None or s.action not in ("home", "p8_review", "p8_zero", "unlock", "resolve")
                or self.app.status.get("recoveryRequired") is not True
                or not all(type(word) is int for word in (s.port, s.position, s.target, s.alarm, s.motion, s.speed))
                or type(s.p8) is not bool or type(s.routed) is not bool
                or (s.routed and s.port != 8)
                or s.motion != 0 or s.alarm != 0 or s.port not in range(1, 9)):
            return False
        if s.p8:
            if s.action != "home" or s.routed or s.port == 8 or self.action not in ("p8", "home"):
                return False
        elif self.action != s.action:
            return False
        pending = recovery051.pending(self.panel.folder)
        if s.action in ("p8_review", "p8_zero") and (not s.routed or s.speed not in (1, 2)):
            return False
        if s.action in ("home", "p8_review"):
            return s.position == 26844 and s.target == 0 and s.speed in (1, 2) and not pending
        return s.position == s.target == 0 and pending == (s.action == "resolve")

    def _select(self, snap, action):
        """Changing routes never performs I/O and discards the previous consent."""
        if (not self._current() or self.snapshot is not snap or not self._allowed()
                or not snap.p8 or self.binding != self._binding()
                or action not in ("home", "p8") or action == self.action):
            return
        self.action = action
        self._approval = None
        self._redraw()

    def _press_valid(self):
        return bool(self._pressed is not None and self._pressed is self._ticket
                    and self._current() and self._allowed() and self._displayed == self.action
                    and self.submit_button is not None and self.submit_button.winfo_exists()
                    and not self.submit_button.instate(("disabled",))
                    and self.binding == self._binding())

    def arm(self):
        if self.action == "resolve" and getattr(self.snapshot, "home_receipt", ""):
            return self._press_valid()
        enabled = bool(self._current() and self._allowed() and self.binding == self._binding()
                       and self._displayed == self.action and len(self.consents) == 1 and self.consents[0].get())
        if self.submit_button is not None and self.submit_button.winfo_exists():
            self.submit_button.configure(state="normal" if enabled else "disabled")
        return enabled

    def submit(self):
        if not self.arm():
            return
        T, snap, action = self.T, self.snapshot, self.action
        port = f"P{snap.port}"
        if action == "p8":
            title = T("第 1 步 · 只切閥至 P8", "Step 1 · Valve only to P8")
            body = T(f"確認只將閥門從 {port} 切到 P8 一次？幫浦不會啟動。\n\n"
                     "請確認管路無壓、切換期間安全，P8 已接開放廢液容器。指令送出後，F12 無法保證閥門停止。\n\n"
                     "請留在現場。到位後先唯讀檢查，持續越界才另行確認復位。",
                     f"Switch the valve once from {port} to P8? The pump will not start.\n\n"
                     "Verify unpressurized lines, safe rotation and a vented waste outlet at P8. "
                     "F12 cannot guarantee a stop after transmission.\n\n"
                     "Stay on site. The next check is read-only. Persistent outliers require separate review.")
        elif action == "p8_review":
            title = T("唯讀核對 P8 到位", "Verify P8 arrival · read only")
            body = T("已現場核實閥停在 P8，且廢液流路正確？\n\n"
                     "只核對到位，不重送切閥指令，也不移動柱塞。強制復位須另行確認。",
                     "Have you physically verified the valve is stopped at P8 and the waste line is correct?\n\n"
                     "Verify arrival only. No valve retry or pump motion. Hard Return needs separate confirmation.")
        elif action == "p8_zero":
            title = T("確認唯讀核對並解鎖", "Confirm read-only verification and release")
            body = T("已現場核實兩機停穩、柱塞在機械零點，且閥停在 P8、只通往廢液容器？\n\n"
                     "自異常發生至今，24 V 供電未曾中斷，沒有其他控制程式介入或額外操作。"
                     "若有任何疑慮，請選「否」。\n\n"
                     "再次唯讀核對通過後才解鎖。原實驗仍列中斷，不切閥、不補液、不續跑。",
                     "Have you verified both devices are stationary, the plunger is at mechanical zero "
                     "and the valve is stopped at P8, routed only to waste?\n\n"
                     "The 24 V supply must have stayed on since the anomaly, with no other controller or "
                     "additional operation. Choose No if unsure.\n\n"
                     "Unlock only after a fresh read-only check. The run stays interrupted. No switching, dosing or resume.")
        elif action == "home":
            title = T("確認光電強制復位", "Confirm optical Hard Return")
            body = T(f"即將固定在 {port} 排液並強制復位一次。程式不會切閥。\n\n"
                     "送出後無法中斷，F12 只能取消監看。請勿斷電、拆管或離開機台。\n\n"
                     f"已確認 {port} 實際只通往廢液容器，與晶片及試劑隔離。是否執行？",
                     f"Expel liquid through {port} and home once. The valve stays fixed.\n\n"
                     "Once sent, homing cannot be interrupted. F12 only cancels monitoring. "
                     "Keep power on, stay with the machine and leave tubing connected.\n\n"
                     f"Is {port} isolated from the chip and reagents and routed only to waste? Proceed?")
        else:
            title = T("確認核對並解鎖", "Confirm verification and release")
            body = T(f"已在現場核實 {port}、實際停機和機械零點？\n\n"
                     "將再次唯讀核對。通過後才解鎖。原流程保留為中斷，不會補液或續跑。",
                     f"Have you verified {port}, physical stop and the mechanical reference on site?\n\n"
                     "Release only after another read-only check. The run remains interrupted. No repeat dose or resumption.")
        self.confirming = True
        try:
            approved = self.panel.ask(title, body)
        finally:
            self.confirming = False
        if not self._current() or self.snapshot is not snap or self.action != action:
            return
        if approved is True and self.arm():
            self._approval = (snap, action)
            self._run(action)
            return
        for v in self.consents:
            v.set(False)
        self.arm()

    def _run(self, action, note=""):
        approved, self._approval = self._approval, None
        if not self._current() or (action != "check" and (
                approved is None or approved[0] is not self.snapshot or action != approved[1]
                or action != self.action or not self.arm())):
            return
        a, p, T = self.app, self.panel, self.T
        old = self.snapshot
        config, wiring, project, runner, _, _ = binding = self._binding()
        cancel = self.cancel = Event()
        progress = self.progress = SimpleQueue() if action == "home" else None
        args = (config, wiring, p.folder, runner, cancel, a.lang)
        self.checking_p8 = action == "p8_zero" or (action == "check" and (
            self.operation in ("p8", "p8_review") or (old is not None and old.routed)))
        cold = action=="check" and self.startup081
        self.startup081 = False
        self.auto081 = cold
        revision = getattr(a,"revision061",0)
        self.operation = action
        self.state = "checking" if action == "check" else "working"
        self.snapshot = self.binding = None
        self.outcome = self.action = ""
        if action == "check":
            self.report = ""
        self._redraw()
        a.test_cancel = cancel
        a.read_only071 = action not in ("home", "p8")
        a.homing051 = action == "home"
        a.pump_active = False
        if a.homing051:
            a.recovery_port, a.recovery_standalone = old.port, False

        timeout_review = self.timeout078
        history = deepcopy(p.history) if timeout_review else None

        def work():
            try:
                if timeout_review:
                    if action == "check":
                        return timeout078.review(args, project, history)
                    if action != "unlock" or old is None:
                        raise ValueError(T("僅限唯讀核對。", "Read-only checks only."))
                    return timeout078.review(args, project, history, old, confirmed=True,
                                             physical_stop=True, zero_verified=True, power_continuous=True)
                if cold:
                    # Worker reads plain application data only, never Tcl widgets.
                    def current():
                        return (a.active=="gate" and a.stage060=="check" and a.page is p.embedded071
                                and not a.preview and self.cancel is cancel and p.center074 is self
                                and getattr(a,"revision061",0)==revision and self._binding()==binding
                                and not any(getattr(a,k,False) for k in
                                     ("closing060","finished060","dialog060","exiting060")))
                    return startup081.inspect(args,project,current)
                if action == "check":
                    return severe074.inspect(*args, project=project)
                if action == "p8_zero":
                    return severe074.act(*args, old, action=action, project=project, confirmed=True,
                                         physical_stop=True, zero_verified=True,
                                         power_continuous=True, waste_isolated=True)
                waste = action in ("p8", "p8_review", "home", "resolve")
                return severe074.act(*args, old, action=action, confirmed=True, physical_stop=True, project=project,
                    pressure_clear=waste, primed=waste, waste_clear=waste,
                    zero_verified=action in ("resolve", "unlock"), waste_isolated=action in ("resolve", "home"),
                    understood=action == "home", progress=progress.put if progress is not None else None,
                    prepare_home=action == "home")
            except Exception as exc:
                return exc

        def done(result):
            if self.cancel is not cancel:
                return
            a.homing051 = a.read_only071 = False
            a.test_cancel = self.progress = self.cancel = None
            a.status = runner.snapshot()
            a.indicate()
            if getattr(result, "report", ""):
                self.report = str(result.report)
                a.test_log.append(self.report)
            home_ready = (action == "home" and isinstance(result, severe074.Snapshot)
                          and result.action == "resolve" and bool(result.home_receipt))
            auto_release = cold and isinstance(result,startup081.Released)
            if (action == "check" or home_ready) and not auto_release and not isinstance(result, Exception) and (
                    cancel.is_set() or self._binding() != binding):
                result = ValueError(T("核對已取消或設備條件已變更。請重新檢查。",
                                      "Check cancelled or setup changed. Check again."))
            if isinstance(result, Exception):
                self.state = "failed"
                self.outcome = message(a.lang, result)
                if action == "home" and recovery051.pending(p.folder):
                    self.outcome += T(" 復位仍待核對。請現場確認停穩後再唯讀檢查。",
                                      " Return unverified. Confirm physical stop before checking again.")
                elif action in ("p8", "p8_review"):
                    self.outcome += T(" 請現場核實閥位和停機狀態，再唯讀核對。不要重送或移動柱塞。",
                                      " Check the actual port and physical stop before reading again. "
                                      "Do not repeat the switch or move the plunger.")
            elif (action == "check" and not auto_release) or home_ready:
                self.snapshot, self.binding = result, binding
                self.action = "p8" if result.p8 else result.action
                self.when = datetime.now().strftime("%H:%M:%S")
                self.state = "ready"
                # A previous selection note may suggest homing. A fresh zero
                # supersedes that suggestion, while the log keeps both events.
                self.outcome = "" if result.action == "p8_zero" or home_ready else note
            elif action in ("home", "p8", "p8_review"):
                a.test_log.append(result)
                self.state = "idle"
                if not cancel.is_set() and self._current():
                    self.check(result)
                    return
                self.state = "failed"
                self.outcome = T("請在現場核實停機及閥位，重新唯讀核對。請勿重送。",
                                 "Check physical stop and valve position before a new read-only review. Do not retry.")
            elif (a.status.get("recoveryRequired") or p.pending("pump") or p.pending("valve")
                    or recovery051.pending(p.folder)):
                self.state = "failed"
                self.outcome = T("仍有待核對紀錄。請保留鎖定，重新檢查。", "A record still needs review. Recheck and keep the lock.")
            else:
                self.state, self.outcome = "released", result.message if auto_release else result
                self.auto081 = auto_release
                if auto_release:
                    a.released_port081 = a.status.get("valvePort")
                a.transient_pairing = a.reading060 = a.resume_offer060 = None
                a.checked_zero060 = a.just_reset060 = False
                a.problem060 = ""
            if self.outcome:
                a.test_log.append(self.outcome)
            if p.center074 is self and p.body.winfo_exists():
                self._redraw()
                a.notify(self.outcome or T("已完成唯讀核對。", "Read-only check complete."), self.state == "failed")

        a.io(work, done)
        if self.cancel is cancel and not a.pending and a.test_cancel is None:
            done(ValueError(T("無法啟動通訊，請重新檢查。", "Could not start I/O. Recheck.")))

    def tick(self):
        if self.progress is None:
            return
        if self.cancel.is_set():
            self.current.configure(text=self.T("已要求取消監看，無法中斷已送出的復位。",
                                               "Cancellation requested. Homing cannot be stopped."), fg=RED)
            return
        while True:
            try:
                pos = self.progress.get_nowait()
            except Empty:
                break
            if type(pos) is int and 0 <= pos <= 250:
                self.current.configure(text=self.T(f"柱塞回讀 {pos} µL", f"Plunger reading {pos} µL"), fg=BLUE)

    def _action(self, box, s):
        T, action = self.T, self.action
        self._displayed = action
        ticket = self._ticket = object()
        port = f"P{s.port}"
        if action == "p8":
            _text(box, T("切換至 P8 並核對零點", "Route to P8 and check zero"), BLUE, 12, True)
            _text(box, T(f"第 1 步只切閥 {port} → P8，不啟動幫浦。到位後先核對零點，持續回報 26844 才另行確認復位。現場閥位或管路不符時請保留鎖定。",
                         f"Step 1 moves only the valve from {port} to P8. The pump stays stopped. "
                         "Check zero first. Only persistent 26844 needs a separate return decision. Keep locked if the actual port or tubing differs."), INK, 10, True)
            caption = T("第 1 步 · 只切閥至 P8", "Step 1 · Valve only to P8")
        elif action == "p8_review":
            _text(box, T("切閥結果待核實。這一步只核對 P8，不重送切閥指令，也不移動柱塞。",
                         "Arrival unverified. Check P8 only. No valve retry or pump motion."), BLUE, 10, True)
            caption = T("唯讀核對 P8 到位", "Verify P8 arrival · read only")
        elif action == "p8_zero":
            _text(box, T("再次唯讀核對通過後才解鎖。不會切閥或移動柱塞，原實驗仍列中斷。",
                         "Release requires a fresh read-only check. No valve or pump motion. "
                         "The experiment stays interrupted."), INK)
            caption = T("唯讀核對並解鎖", "Verify and unlock")
        elif action == "home":
            if s.routed:
                _text(box, T("第 2 步 · 固定 P8 強制復位", "Step 2 · Hard Return at P8"), BLUE, 12, True)
            _text(box, T(f"光電復位會移動柱塞並從 {port} 排液。閥門固定不動，送出後無法中斷。",
                         f"Hard Return moves the plunger and can discharge through {port}. "
                         "The valve stays fixed. Homing cannot be interrupted once sent."), RED, 10, True)
            caption = T(f"固定 {port} · 光電強制復位", f"Hard Return through {port}")
        else:
            _text(box, T("解鎖前會再次唯讀核對。原流程保留為中斷，不會補液或續跑。",
                         "Release requires a fresh read-only check. The run stays interrupted. No repeat dose or resumption."), BLUE)
            caption = T("唯讀核對並解鎖", "Verify and unlock")
        consent = T("我在場監看，已核對原柱泵、X1 八通閥銘牌及接線，其他控制程式已關閉。兩機已停穩，無警報、異常發熱、異音或漏液。",
                    "I am on site and checked the original pump, X1 valve label and connections. Other control apps are closed. "
                    "Both devices are stopped, with no alarms, overheating, unusual noise or leaks.")
        if action in ("p8", "p8_review", "home", "resolve"):
            outlet = "P8" if action == "p8" else port
            consent += T(f"\n我已現場核實閥停在 {port}。{outlet} 已與晶片和試劑隔離，只通往開放且容量足夠的廢液容器。"
                         "幫浦與管路已充液、無壓，出口暢通且未浸液。",
                         f"\nI physically verified the valve is stopped at {port}. {outlet} is isolated from the chip and reagents, "
                         "routed only to vented waste with enough capacity. Pump and lines are primed and unpressurized. "
                         "The outlet is clear and above liquid.")
        if action == "p8":
            consent += T("切換途中短暫連通不會危及晶片或試劑。",
                         " Transient connections during rotation are safe for the chip and reagents.")
        if action == "p8_zero":
            consent += T("\n我已現場核實柱塞在機械零點，閥停在 P8，與晶片和試劑隔離，只通往廢液容器。"
                         "\n自異常發生至今，24 V 供電從未中斷，沒有其他控制程式介入或額外操作。",
                         "\nI verified mechanical zero on site. The valve is stopped at P8, isolated from "
                         "the chip and reagents and routed only to waste."
                         "\nThe 24 V supply has stayed on since the anomaly. No other controller or additional operation intervened.")
        if action in ("resolve", "unlock"):
            consent += T(f"\n已現場核實 {port} 流路及柱塞機械零點，確認回零過程未斷電。",
                         f"\nI verified the {port} path and mechanical zero on site. Power was uninterrupted during return.")
        v = tk.BooleanVar(box, value=False)
        self.consents.append(v)
        item = tk.Checkbutton(box, text=consent, variable=v, command=self.arm, anchor="w", justify="left",
                              bg="#f1f6fb", fg=INK, activebackground="#e8f1fa", selectcolor=WHITE,
                              wraplength=480, padx=6, pady=6, borderwidth=0)
        item.pack(fill="x", pady=(5, 7))
        item.bind("<Configure>", lambda e: item.configure(wraplength=max(140, e.width-52)))
        # Bind the click to this render without retaining a Tk variable in
        # worker-start error tracebacks that can outlive the old controls.
        def submit_current():
            if self.snapshot is s and self.action == action and self._ticket is ticket:
                self.submit()
        self.submit_button = button(box, caption, submit_current,
                                    "danger" if action == "home" else "primary", state="disabled")
        self.submit_button.pack(fill="x")
        if s.p8 and action == "p8":
            self.fallback_button = button(box, T(f"查看備用方式 · 固定 {port}，不切至 P8", f"View fallback · Stay at {port}, no switch"),
                                          lambda: self._select(s, "home"), "flat")
            self.fallback_button.pack(anchor="w", pady=(5, 0))
        elif s.p8:
            self.preferred_button = button(box, T("返回建議方式 · 先切至 P8", "Back to preferred route via P8"),
                                           lambda: self._select(s, "p8"), "flat")
            self.preferred_button.pack(anchor="w", pady=(5, 0))

    def _home_review(self, box, snap):
        """One new on-site attestation. Never transfer the earlier HOME consent."""
        T, port = self.T, f"P{snap.port}"
        _text(box, T("復位已回報零點，請現場確認", "Zero reported. Verify on site."), TEAL, 13, True)
        _text(box, T(f"{self.when}   ·   {port}   ·   連續兩次 0／0 µL，已停止，無警報",
                     f"{self.when}   ·   {port}   ·   Two stopped 0/0 µL readings, no alarms"), MUTED)
        _text(box, T(f"按下即確認兩機停穩、柱塞在機械零點、閥停在 {port}，沒有警報、異常發熱、異音或漏液。"
                     f"原幫浦和 X1 閥銘牌、接線相符，回零期間 24 V 未斷電，無其他控制程式介入。\n"
                     f"幫浦及管路已充液、無壓。{port} 已隔離晶片及試劑，僅通往容量足夠的開放廢液容器，出口暢通且未浸液。",
                     f"By pressing, I verify that both devices have stopped, the plunger is at mechanical zero "
                     f"and the valve is at {port}. No alarm, overheating, abnormal noise or leak. "
                     "Original pump and X1 valve labels and wiring match. 24 V stayed on during return, "
                     "with no other controller intervening.\n"
                     f"Pump and lines are primed and unpressurized. {port} is isolated from the chip and reagents, "
                     "routed only to vented waste with sufficient capacity and a clear outlet above liquid."))
        _text(box, T("解鎖前會自動唯讀核對。無須再復位，不補液、不續跑，實驗紀錄不變。",
                     "Automatic read-only checks before release. No repeat return, dose or resume. Run record unchanged."),
              BLUE, 10, True)
        self._displayed = "resolve"
        ticket = self._ticket = object()
        def confirm():
            if (self._pressed is not None or self._ticket is not ticket or self.snapshot is not snap
                    or self.action != "resolve" or not Center._current(self)):
                return
            self._pressed = ticket
            try:
                if self.arm():
                    self._approval = (snap, "resolve")
                    self._run("resolve")
                else:
                    self.snapshot = self.binding = None
                    self.action, self.state = "", "failed"
                    self.outcome = T("設備設定或待核對紀錄已變更，請重新核對。勿重送復位。",
                                     "Setup or pending records changed. Recheck without repeating the return.")
                    self._redraw()
            finally:
                self._approval = self._pressed = None
        self.submit_button = button(box, T("已現場確認停穩及機械零點，解鎖機台",
                                           "Stop and mechanical zero verified on site. Unlock"),
                                    confirm, "primary")
        self.submit_button.pack(fill="x", pady=(5, 0))

    def paint(self):
        T, s = self.T, self.snapshot
        self.retry = self.folder_button = self.submit_button = self.current = None
        self.preferred_button = self.fallback_button = self._displayed = self._ticket = None
        for v in self.consents:
            v.set(False)
        self.consents = []
        busy = self.state in ("checking", "working")
        host = self.panel.content
        top = row(host, pady=(0, 7))
        self.back = button(top, T("返回核對", "Back to review"), self.leave, state="disabled" if busy else "normal")
        self.back.pack(side="right", padx=(8, 0))
        _text(top, T("嚴重異常復原中心", "Severe fault recovery"), INK, 13, True)
        box = card(host)
        box.pack(fill="x", pady=(0, 7))
        if busy:
            if self.operation == "home":
                _text(box, T("正在核對並執行光電強制復位。送出後無法中斷，F12 只能取消監看。",
                             "Checking and performing Hard Return. Once sent it cannot be stopped. "
                             "F12 only cancels monitoring."), RED, 11, True)
                self.current = _text(box, T("請留在機台旁，勿斷電或拆管。",
                                             "Stay with the machine. Leave power and tubing connected."), BLUE)
            elif self.operation == "p8":
                _text(box, T("第 1 步 · 核對並切閥至 P8，不啟動幫浦。",
                             "Step 1 · Checking and routing to P8. The pump stays stopped."), BLUE, 11, True)
                _text(box, T("請留在現場。切閥指令送出後，F12 只能取消監看，無法保證閥門停止。",
                             "Stay at the machine. Once sent, F12 only cancels monitoring. The valve may still move."), RED)
            elif self.checking_p8:
                _text(box, T("正在唯讀核對 P8。若回報 0／0，會短暫等候停穩，不切閥也不移動柱塞。",
                             "Read-only check at P8. A 0/0 reading may require a brief wait for a stable stop. "
                             "No valve or pump motion commands."), BLUE, 11, True)
            else:
                _text(box, T("重新連線並唯讀核對中，請稍候。", "Reconnecting for a read-only check…"), BLUE, 11, True)
            return
        if self.outcome:
            _text(box, self.outcome, RED if self.state == "failed" else TEAL, 11, True)
        if self.state == "released":
            from desktop import guidance077
            rid=self.panel.history.get('runId')
            _text(box, T("機台復原完成  100%","Machine recovery complete  100%"),TEAL,13,True)
            if rid and guidance077._context(self.app.runner.record,self.panel.history,T)[1]:
                _text(box, T("實驗已結束，最後一次排液量待核實。已無後續步驟。",
                             "Run ended. Final dispense volume unverified. No later steps."),AMBER,11,True)
                if self.app.stage060=='main':
                    button(box,T("返回流程編輯","Back to editor"),lambda:self.app.go("protocol"),"primary").pack(fill='x',pady=6)
            if rid and guidance077.folder(self.app.runner.record,rid):
                guidance077.link(self.app,row(box,pady=(3,0)),rid)
            _text(box, T("回零無法證實實際輸送量，原實驗不會續跑。開始新實驗前，請確認流路已復原，重新核對閥位和零點。",
                         "Zero does not verify the volume delivered. The interrupted run will not resume. "
                         "Before a new run, restore routing and recheck valve position and zero."), INK)
        elif s is not None and s.home_receipt and self.action == "resolve" and self._allowed():
            self._home_review(box, s)
        elif s is not None:
            allowed = self._allowed()
            if allowed and s.action == "p8_zero":
                _text(box, T("異常讀值自行恢復", "Reading returned to normal on its own"), TEAL, 12, True)
            _text(box, T(f"{self.when}   ·   P{s.port}   ·   柱塞／目標原始值  {s.position}／{s.target}",
                         f"{self.when}   ·   P{s.port}   ·   Raw position / target   {s.position} / {s.target}"), INK, 11, True)
            _text(box, T(f"運動值 {s.motion}    ·    警報 {s.alarm}", f"Motion {s.motion}    ·    Alarm {s.alarm}"), MUTED, 9)
            _text(box, s.note, RED if s.action == "hold" else AMBER)
            if allowed:
                self._action(box, s)
            elif s.action == "standard":
                self.submit_button = button(box, T("返回一般復原並重新檢查", "Recheck in standard recovery"),
                                            lambda: self.leave(True) if self.snapshot is s else None, "primary")
                self.submit_button.pack(fill="x", pady=(6, 0))
        if self.state != "released" and not (s and s.home_receipt and self.submit_button):
            self.retry = button(box, T("重新連線並唯讀核對", "Reconnect and check"), self.check,
                                "normal" if self.submit_button else "primary")
            self.retry.pack(fill="x", pady=(6, 0))
        if self.report:
            bar = row(host, pady=0)
            self.folder_button = button(bar, T("開啟報告資料夾", "Open report folder"), self._open_folder, "flat")
            self.folder_button.pack(side="left", padx=(0, 8))
            _text(bar, T("核對報告  ·  ", "Check report  ·  ") + Path(self.report).name, MUTED, 9)


class Guided(Center):
    """One action at a time on the run screen, using the existing interlocks.

    A button press attests to the adjacent on-site checks only for this render.
    The optical return still requires the independent, default-No warning.
    Center._run separates the read-only timeout review from severe074.
    """

    def __init__(self, panel):
        super().__init__(panel)
        self.timeout078 = timeout078.inspectable(panel.history)
        self._pressed = self._ticket = self._displayed = None
        self._released = False
        self.retry = self.current = self.submit_button = None

    def _current(self):
        p = self.panel
        return (super()._current() and bool(p.history.get("runId"))
                and p.history["runId"] == self.app.status.get("runId")
                and self.app.status.get("recoveryRequired") is True
                and rapid071.context(self.app, p.history)
                and not (p.pending("pump") or p.pending("valve")))

    def _allowed(self):
        if not super()._allowed():
            return False
        if self.timeout078:
            return (self.action == "unlock" and self.snapshot.port == self.panel.history.get("interruptedPort")
                    and not self.snapshot.routed and bool(self.snapshot._proof)
                    and timeout078.inspectable(self.app.status))
        # No fallback to an optical return at the chip inlet. The advanced
        # center retains the separately confirmed, isolated fixed-port path.
        if self.action in ("home", "resolve"):
            s = self.snapshot
            return s.port == 8 and not s.p8 and bool(s._mapping)
        return True

    def _redraw(self):
        super()._redraw()
        if self.state == "released" and not self._released:
            self._released = True
            getattr(self.panel, "on_release077", lambda: None)()

    def arm(self):
        # Text on a button, a prior approval, or a direct call to submit()
        # cannot substitute for pressing the active button in the current view.
        return self._press_valid()

    def _activate(self, snap, action, ticket):
        if (not ticket or self._pressed is not None or ticket is not self._ticket
                or snap is not self.snapshot or action != self.action):
            return
        self._pressed = ticket
        try:
            if not self.arm():
                return
            if action == "home":
                # Center also checks the current snapshot, app revision and
                # button after the modal returns. Only an explicit Yes counts.
                super().submit()
            elif action in ("p8", "p8_review", "p8_zero", "resolve", "unlock"):
                self._approval = (snap, action)
                self._run(action)
        finally:
            self._approval = self._pressed = None
            # A changed setup or newly created device marker must not leave
            # a live-looking button which silently ignores the next press.
            if (ticket is self._ticket and self.state == "ready" and super()._current()
                    and (not self._current() or not self._allowed() or self.binding != self._binding())):
                self.snapshot = self.binding = None
                self.action, self.state = "", "failed"
                self.outcome = self.T("設備設定或待核對紀錄已變更。請開啟完整復原頁重新檢查。",
                                      "Setup or pending records changed. Recheck in full recovery.")
                self._redraw()

    def _busy(self, box):
        T = self.T
        if self.operation == "home":
            _text(box, T("光電復位中，指令送出後無法中斷。",
                         "Optical return in progress. Once sent, it cannot be interrupted."), RED, 12, True)
            _text(box, T("請留在機台旁，勿斷電或拆管。F12 只能取消監看。",
                         "Stay with the machine. Keep power and tubing connected. F12 cancels monitoring only."))
            self.current = _text(box, T("正在核對柱塞位置…", "Checking plunger position…"), BLUE)
        elif self.operation == "p8":
            _text(box, T("正在核對並切換至 P8，幫浦不啟動。",
                         "Checking and switching to P8. The pump stays stopped."), BLUE, 12, True)
            _text(box, T("請在場監看。切閥指令送出後，F12 無法保證閥門停止。",
                         "Stay on site. F12 cannot guarantee a stop once the valve command is sent."), RED)
        else:
            title = (T("正在解鎖前做最後核對", "Final checks before release")
                     if self.operation in ("p8_zero", "resolve", "unlock") else
                     T("正在核對 P8 及柱塞零點", "Verifying P8 and the zero position")
                     if self.checking_p8 or self.operation == "p8_review" else
                     T("正在核對幫浦與閥門", "Checking pump and valve"))
            if self.auto081:
                title = T("正在唯讀核對上次紀錄與設備狀態", "Checking the last record and current device state")
            _text(box, title, BLUE, 12, True)
            _text(box, T("唯讀核對中，機台不會收到移動指令。", "Read-only checks. No motion commands."))

    def _action(self, box, s):
        if self.action == "resolve" and s.home_receipt:
            return self._home_review(box, s)
        T, a, port = self.T, self.action, f"P{s.port}"
        if a == "p8":
            heading = T("柱塞位置異常，請先切到廢液孔", "Position out of range. Route to waste first.")
            caption = T("確認廢液管路安全，只切閥至 P8", "Confirm waste path and switch to P8")
            note = T("只切閥一次，幫浦不啟動。到位後自動核對零點。送出後 F12 無法保證閥門停止。",
                     "One valve switch and an automatic zero check. No pump motion. F12 cannot guarantee a stop after transmission.")
        elif a == "p8_review":
            heading = T("閥門回報 P8，到位紀錄待核實", "P8 reported. Verify the valve position.")
            caption = T("已確認閥停在 P8，唯讀核對", "Confirm P8 on site and verify by reading")
            note = T("不重送切閥指令，也不移動柱塞。",
                     "No repeated valve command or pump motion.")
        elif a == "home":
            heading = T("已到 P8，柱塞位置仍異常", "At P8. Position still out of range.")
            caption = T("確認廢液管路安全，準備光電復位", "Confirm waste path for Hard Return")
            note = T("光電復位會從 P8 排液，送出後不能中斷。下一步會再詢問是否執行。",
                     "Hard Return expels liquid through P8 and cannot be interrupted. You will be asked to confirm.")
        else:
            heading = (T("已自行回零，無須強制復位", "Zero restored. No Hard Return needed.")
                       if a == "p8_zero" else T("機台回報已回零", "Zero position reported"))
            if self.timeout078 and timeout078.incident(self.panel.history):
                heading = T("唯讀核對 6／6，機台回報已回零", "Read-only checks 6/6 · Zero position reported")
            caption = T("確認已停穩回零，核對並解鎖", "Confirm stop and zero, verify and unlock")
            note = T("再次唯讀核對通過後才解鎖。原實驗保留中斷紀錄，不補液、不續跑。",
                     "Release follows another read-only check. The run stays interrupted. No repeat dose or resume.")
        raw = s.position == 26844
        _text(box, heading, AMBER if raw else TEAL, 13, True)
        position = T("原始值 26844", "Raw 26844") if raw else T("柱塞／目標 0／0 µL", "Position/target 0/0 µL")
        _text(box, T(f"{self.when}   ·   {port}   ·   {position}   ·   回報停止，無警報",
                     f"{self.when}   ·   {port}   ·   {position}   ·   Stopped, no alarms reported"), MUTED, 10)
        _text(box, note, RED if a == "home" else BLUE, 10, True)
        consent = T(f"按下即確認兩機停穩，閥在 {port}，無警報、異常發熱、異音或漏液。原柱泵及 X1 閥銘牌與接線相符，其他控制程式已關閉。",
                    f"By pressing, I confirm on site the original pump, X1 valve labels and wiring. Other controllers are closed. "
                    f"Both devices are stopped, valve at {port}, with no alarm, overheating, unusual noise or leak.")
        if a in ("p8", "p8_review", "home", "resolve"):
            consent += T("\n幫浦和管路已充液、無壓。P8 與晶片和試劑隔離，僅通往容量足夠的開放廢液容器，出口暢通且未浸液。",
                         "\nPump and lines are primed and unpressurized. P8 is isolated from chip and reagents and routes only to vented "
                         "waste with sufficient capacity. The outlet is clear and above liquid.")
        if a == "p8":
            consent += T("切換途中的短暫連通安全，我會在場監看。",
                         " Transient connections are safe during switching. I will stay on site.")
        if a == "p8_zero":
            consent += T("\n已核實機械零點，P8 與晶片和試劑隔離，僅通往廢液容器。自異常起 24 V 未斷電，無其他控制程式介入或額外操作。",
                         "\nI verified mechanical zero. P8 is isolated from chip and reagents, routed only to waste. "
                         "24 V has remained on since the fault, with no other controller or intervention.")
        elif self.timeout078:
            consent += T(f"\n已核實 {port} 流路與機械零點。自異常起 24 V 未斷電，無其他控制程式介入或額外操作。",
                         f"\nI verified the {port} path and mechanical zero. 24 V has stayed on since the fault, "
                         "with no other controller or intervention.")
        elif a in ("resolve", "unlock"):
            consent += T(f"\n已核實 {port} 流路與機械零點，回零期間 24 V 未斷電。",
                         f"\nI verified the {port} path and mechanical reference. 24 V remained on throughout return.")
        _text(box, consent)
        self._displayed = a
        ticket = self._ticket = object()
        self.submit_button = button(box, caption, lambda: self._activate(s, a, ticket),
                                    "danger" if a == "home" else "primary")
        self.submit_button.pack(fill="x", pady=(4, 0))

    def paint(self):
        p, T, s = self.panel, self.T, self.snapshot
        p.state = self.state
        p.outcome = self.outcome
        self.retry = self.current = self.submit_button = None
        self._ticket = self._displayed = None
        if self.state == "released":
            # The monitor owns the separate equipment/experiment result.
            return
        box = card(p.content)
        box.pack(fill="x", pady=(0, 6))
        if self.state in ("idle", "checking", "working"):
            self._busy(box)
            return
        if self._allowed():
            self._action(box, s)
            if self.action != "home":
                return
        else:
            _text(box, T("機台仍鎖定", "Hardware remains locked"), AMBER, 12, True)
            reason = self.outcome if self.state == "failed" else (
                s.note if s and s.action in ("hold", "standard") else
                T("請開啟完整復原頁，核對紀錄及實際流路。請勿重送動作。",
                  "Open full recovery to check records and routing. Do not repeat motion."))
            _text(box, reason, RED if self.state == "failed" else INK)
        if not self._current():
            return
        if self.timeout078:
            from desktop import guidance077
            if not guidance077.eligible(self.app, self.app.status):
                _text(box, T("請開啟完整復原頁核對紀錄。", "Check the record in full recovery."), BLUE)
                return
        self.retry = button(box, T("重新唯讀核對", "Recheck without motion"), self.check,
                            "flat" if self.submit_button else "primary")
        self.retry.pack(fill="x", pady=(4, 0))
