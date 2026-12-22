"""One verified pump stroke, with all Tk access confined to the GUI thread."""
from queue import SimpleQueue, Empty
import re
from threading import Event
from tkinter import messagebox

import hardware
import manual034
import pump036
from desktop import devices, manual4guard
from desktop.manual4draw import Gauge
from desktop.errors import message
from desktop.widgets import (tk, ttk, card, row, label, button, entry, combo,
                             fmt, TEAL, RED, AMBER, MUTED, INK, BLUE)


class PumpPanel:
    def __init__(self, app, parent, reset_valve, update_all, show_log, report_status, route):
        self.app, self.lang, self.T = app, app.lang, app.T
        self.reset_valve, self.update_all, self.show_log = reset_valve, update_all, show_log
        self.folder = app.path.parent.parent
        self.pump_pending = self.folder / pump036.PENDING
        self.valve_pending = self.folder / manual034.PENDING
        self.recovery = bool(app.status.get("recoveryRequired"))
        self.config = devices.recovery_hardware(app)
        self.wiring = app.wiring
        self.only = bool(getattr(app, "pump_only060", False))
        self.review_only = getattr(app, "stage060", "main") == "check"
        self.check = self.progress = None
        self.target = None
        T = app.T
        self.report_status, self.route = report_status, route
        self.followup = None
        self.proposed = None
        self.names = {}
        self.card = block = card(parent)
        head = row(block, pady=(0,8))
        label(head, T("柱塞幫浦", "Plunger pump") if not self.recovery else T("中斷退液", "Recovery drain"), 12, INK, True).pack(side="left")
        label(head, f"{fmt(self.config['usableCapacityUl'])} µL", 10, MUTED).pack(side="right")
        controls = row(block, pady=(1,10))
        if self.only:
            self.mode = None
            label(controls, T("幫浦單接", "Pump only"), 10, TEAL, True).pack(side="left")
        else:
            self.mode = combo(controls, [T("雙機 · 固定閥位", "Fixed valve port"),
                                         T("幫浦單接 · 不接閥", "Pump only")], width=16)
            self.mode.pack(side="left", fill="x", expand=True, padx=(0,7))
            self.mode.bind("<<ComboboxSelected>>", self.change_mode)
        self.verify = button(controls, T("核對幫浦位置", "Verify pump position"), self.read)
        self.verify.pack(side="right")
        body = row(block, pady=(0,8))
        self.gauge = Gauge(body, self.config["usableCapacityUl"])
        self.gauge.pack(side="left", fill="y", padx=(0,14))
        data = tk.Frame(body, bg=block.cget("bg"))
        data.pack(fill="both", expand=True)
        position_row = row(data, pady=0)
        label(position_row, T("柱塞位置", "Plunger position"), 9, MUTED).pack(side="left")
        self.absolute = tk.BooleanVar(block, value=False)
        self.set_pos = ttk.Checkbutton(position_row, text=T("指定位置", "Set position"),
                                       variable=self.absolute, command=self.change_input)
        if not self.recovery and not self.review_only:
            self.set_pos.pack(side="right", padx=(6,0))
        self.position = label(data, "— µL", 16, TEAL, True)
        self.position.pack(anchor="w", pady=(0,5))
        self.capacity = label(data, "", 9, INK, wraplength=230)

        self.amount = tk.StringVar(block)
        self.fields = fields = row(data, pady=0)
        fields.columnconfigure(1,weight=1)
        for i, text in enumerate([T("體積", "Volume"), T("流率", "Rate")]):
            field_label = label(fields, text, 10, MUTED)
            field_label.grid(row=i,column=0,sticky="w", padx=(0,7), pady=4)
            if i == 0:
                self.volume_label = field_label
            label(fields, ("µL", "µL/min")[i], 9, MUTED).grid(row=i,column=2,padx=(6,0), sticky="w")
        self.volume = entry(fields, width=6, textvariable=self.amount)
        self.volume.grid(row=0,column=1,sticky="ew",pady=3)
        self.rate = combo(fields, ["60","120"], width=4)
        self.rate.grid(row=1,column=1,sticky="ew",pady=3)
        self.route_hint = label(data, "", 9, MUTED, wraplength=215)

        self.preview = label(block, "", 10, TEAL, True, wraplength=345, bg="#EDF7F7", padx=9, pady=7)
        self.actions = actions = row(block, pady=0)
        self.draw = button(actions, T("抽液一次", "Aspirate once"), lambda: self.move("aspirate"), "primary")
        if not self.recovery:
            self.draw.pack(side="left",fill="x",expand=True,padx=(0,5))
        self.push = button(actions, T("前往安全退液", "Review drain") if self.recovery else
                           T("排液一次", "Dispense once"), lambda: self.move("dispense"))
        self.push.pack(side="left",fill="x",expand=True)
        self.go_pos = button(actions, T("移至指定位置", "Move to position"), lambda: self.move("position"), "primary")
        self.stop = button(block, T("停止幫浦  F12", "Stop pump  F12"), app.stop, "danger", state="disabled")
        self.stop.pack(fill="x", pady=(7,0))
        self.status = label(block, "", 9, MUTED, wraplength=350)
        self.status.pack(fill="x", pady=(8,0))
        # Review-only visits have no stroke controls. Keep stop available.
        if self.review_only:
            fields.pack_forget()
            actions.pack_forget()
        for w in (self.capacity, self.route_hint, self.preview, self.status):
            w.bind("<Configure>", lambda e: e.widget.configure(wraplength=max(100,e.width-22)))
        self.amount.trace_add("write", self.sync)
        self.rate.bind("<<ComboboxSelected>>", self.sync)
        self.reset()
        app.on_tick(self.tick)

    @property
    def standalone(self):
        return self.only or self.mode.current() == 1

    def change_input(self):
        """Changing interpretation must never reuse a volume as a target or vice versa."""
        if self.recovery:
            self.absolute.set(False)
            return
        if self.absolute.get():
            self.draw.pack_forget()
            self.push.pack_forget()
            self.go_pos.pack(side="left", fill="x", expand=True)
            self.volume_label.configure(text=self.T("目標", "Target"))
        else:
            self.go_pos.pack_forget()
            self.draw.pack(side="left", fill="x", expand=True, padx=(0,5))
            self.push.pack(side="left", fill="x", expand=True)
            self.volume_label.configure(text=self.T("體積", "Volume"))
        self.amount.set("")

    def change_mode(self, *_):
        self.reset_valve()
        self.amount.set("")
        self.reset()
        self.update_all()

    def show_position(self, position=None, target=None, verified=False):
        cap, T = self.config["usableCapacityUl"], self.T
        self.position.configure(text=f"{fmt(position)} µL" if target is None or position==target else
                                f"{fmt(position)} → {fmt(target)} µL", fg=TEAL if verified else MUTED)
        self.gauge.show(position, target)
        if verified and not self.review_only:
            self.capacity.pack(fill="x", before=self.fields, pady=(0,8))
        else:
            self.capacity.pack_forget()
        draw = fmt(cap-position) if position is not None and verified else "—"
        push = fmt(position) if position is not None and verified else "—"
        self.capacity.configure(text=T(f"可抽 {draw} µL    可排 {push} µL",
                                       f"Draw {draw} µL    Dispense {push} µL"))

    def reset(self, *_):
        self.check = self.followup = None
        self.show_position()
        T = self.T
        if self.pump_pending.exists():
            hint = T("上次抽排待核對。請先確認停機與原接線。", "Pending stroke. Check stop and original wiring.")
        elif self.wiring != "isolated":
            hint = T("請使用獨立轉接器。", "Use separate adapters.")
        elif self.valve_pending.exists():
            hint = T("先核對上次切閥結果。", "Resolve the previous valve selection first.")
        elif self.standalone:
            hint = T("單接僅限幫浦與閥實際分離時使用。", "Use only with the valve physically disconnected.")
        else:
            hint = T("抽排使用同一孔位。", "Draw and dispense use the same port.")
        self.status.configure(text=hint, fg=AMBER if self.pump_pending.exists() or self.standalone else MUTED)
        self.sync()

    def planned(self, action):
        raw = self.amount.get().strip()
        valid = re.fullmatch("[0-9]{1,3}", raw)
        if action == "position":
            if not self.check or self.recovery or self.check.recovery:
                raise ValueError(self.T("請先完成位置核對與復原。", "Verify position and complete recovery first."))
            limit = int(self.check.capacity)
            if not valid or int(raw) > limit:
                raise ValueError(self.T(f"目標須為 0 至 {limit} µL 的整數。", f"Set a whole target from 0 to {limit} µL."))
            delta = int(raw) - self.check.position
            if not delta:
                raise ValueError(self.T("已在指定位置，不送出指令。", "Already at target. No command will be sent."))
            action = "aspirate" if delta > 0 else "dispense"
            volume = abs(delta)
        else:
            if not valid:
                raise ValueError(self.T("請輸入正整數體積 (µL)。", "Enter a whole positive volume in µL."))
            volume = int(raw)
        rate = int(self.rate.get())
        target = pump036.target_for(self.config, self.check, action, volume, rate, self.lang)
        return action, volume, rate, target

    def sync(self, *_):
        enabled = (not self.app.busy() and self.wiring == "isolated" and
                   not self.valve_pending.exists() and self.proposed is None)
        self.verify.configure(state="normal" if enabled else "disabled")
        if self.mode is not None:
            self.mode.configure(state="readonly" if enabled and not self.recovery else "disabled")
        self.stop.configure(state="normal" if self.app.pump_active and self.app.test_cancel else "disabled")
        editable = enabled and not self.review_only and not self.pump_pending.exists()
        self.volume.configure(state="normal" if editable and not self.recovery else "disabled")
        self.rate.configure(state="readonly" if editable else "disabled")
        self.set_pos.configure(state="normal" if editable and not self.recovery else "disabled")
        absolute = self.absolute.get() and not self.recovery
        preview, notes = [], []
        fixed = (self.check.port if self.check else self.followup.port if self.followup else
                 getattr(self.app, "recovery_port", None) if self.app.pump_active else None)
        self.route_hint.configure(text=self.T("不經切換閥", "Valve disconnected") if self.standalone else
                                  self.T("固定孔位","Fixed port") + f"    P{fixed}   {self.names.get(fixed,'')}" if fixed else
                                  self.T("固定閥位 · 尚待核對","Fixed port · Unverified"))
        if self.standalone or fixed:
            self.route_hint.pack(fill="x", pady=(6,0))
        else:
            self.route_hint.pack_forget()
        valid = (editable and self.check is not None and self.check.standalone == self.standalone
                 and not self.pump_pending.exists())
        for intent, control in (("aspirate", self.draw), ("dispense", self.push), ("position", self.go_pos)):
            control.configure(state="disabled")
            if not valid or (intent == "position") != absolute or (self.recovery and intent == "aspirate"):
                continue
            try:
                action, volume, _, target = self.planned(intent)
            except ValueError as err:
                if str(err) not in notes:
                    notes.append(str(err))
            else:
                control.configure(state="normal")
                title = self.T("抽液", "Aspirate") if action == "aspirate" else self.T("排液", "Dispense")
                if absolute:
                    title += f" {volume} µL  ·"
                preview.append(f"{title}  {self.check.position} → {target} µL")
        # Emphasise a unique permitted direction only. Mid-stroke, both choices remain neutral.
        moves=[c for c in (self.draw,self.push,self.go_pos) if not c.instate(("disabled",))]
        for control in (self.draw,self.push,self.go_pos):
            control.configure(style="Start.TButton" if moves==[control] else "TButton")
        self.verify.configure(style="Primary.TButton" if enabled and not valid and self.standalone else "TButton")
        if valid and self.recovery and self.check.position == 0:
            notes = [self.T("已在零位，請至「檢查與復原」核對中斷紀錄。", "At zero. Open Check & recovery.")]
        if self.proposed is not None:
            notes = [self.T("請先切閥或取消預選。","Switch the valve or clear the preview.")]
        elif self.pump_pending.exists():
            notes = [self.T("抽排鎖定，請先檢查與復原。","Stroke locked. Review recovery first.")]
        elif self.review_only:
            notes = [self.T("核對完成後請回機台狀態確認。", "Return to Machine check after review.")]
        elif not valid:
            notes = [self.T("尚未核對，無法移動柱塞。","Verify before moving the pump.")]
        elif not self.amount.get():
            if absolute:
                limit = int(self.check.capacity)
                notes = [self.T(f"輸入目標位置（0–{limit} µL）。", f"Enter target position (0–{limit} µL).")]
            else:
                notes = [self.T("輸入體積以預覽行程。","Enter a volume to preview the stroke.")]
        self.preview.configure(text="   /   ".join(preview or notes), fg=TEAL if preview else MUTED)
        # Empty controls and the page hint already explain an unverified state.
        # Keep action previews, interlocks and motion notices visible.
        if (self.progress is not None or self.pump_pending.exists() or self.proposed is not None
                or valid or (not self.review_only and (self.amount.get() or absolute))):
            self.preview.pack(fill="x", before=self.stop if self.review_only else self.actions, pady=(0,8))
        else:
            self.preview.pack_forget()
        if self.progress is not None:
            self.preview.configure(text=self.T("正在核對，請稍候…","Checking…") if not self.app.pump_active else
                                         self.T("行程中 · 按 F12 可要求停止","In motion · F12 requests a stop"), fg=BLUE)

    def ask(self, text):
        return messagebox.askyesno(self.T("確認幫浦操作", "Confirm pump action"), text,
                                    parent=self.app.root, default="no")

    def read(self):
        if self.app.busy():
            return
        T = self.T
        review = self.pump_pending.exists()
        if review and not self.ask(T("已確認上次行程、現場停機及管路狀態？若運動中曾斷電，請先依原廠說明恢復零位。唯讀核對通過後才解除手動行程鎖定。",
                  "Have you checked the last stroke, physical stop and tubing? After power loss during motion, first restore zero per the manual. Matching reads will clear the manual stroke lock.")):
            return
        self.begin("verify", review=review)

    def move(self, action):
        if self.recovery:
            # A run interruption has exactly one path that can authorize motion.
            if not self.app.busy():
                self.app.go("recovery")
            return
        check, T = self.check, self.T
        absolute = self.absolute.get()
        if (self.app.busy() or self.review_only or check is None or check.standalone != self.standalone
                or self.pump_pending.exists() or self.valve_pending.exists()
                or self.proposed is not None or (action == "position") != absolute):
            return
        try:
            action, amount, rate, target = self.planned(action)
        except ValueError as exc:
            self.app.error(exc)
            return
        device = self.config["pump"]
        verb = T("抽液", "Aspirate") if action=="aspirate" else T("排液", "Dispense")
        info = [f"{hardware.PUMP_MODEL}    {device['port']}    ID {device['address']}",
                f"{verb} {amount} µL   ·   {rate} µL/min   ·   {check.position} → {target} µL"]
        if check.standalone:
            info.append(T("幫浦單接。已將測試管路與閥實體分開？", "Pump only. Is the test line physically disconnected from the valve?"))
        else:
            name = self.names[check.port]
            info.append(T(f"固定 P{check.port}（{name}），不會切換孔位。", f"Fixed at P{check.port} ({name}). No port selection."))
            if check.valve == manual034.TYPE_ONE:
                info.append(T("已核對 HC-JYF-X1-1.6-8-4-R 八通閥銘牌？",
                              "Have you verified the HC-JYF-X1-1.6-8-4-R eight-port valve label?"))
        info.append(T("限獨立暢通的測試管路，須與晶片、試劑及廢液隔離。\n確認柱塞停穩且零位正確，執行一次？",
                      "Use an open test line isolated from the chip, reagents and waste.\nPump stopped and zero reference verified. Run this stroke once?"))
        if self.ask("\n".join(info)):
            self.target = target
            options = {"absolute_target": target} if absolute else {}
            if not self.app.consume060():
                return
            self.begin(action, volume=amount, rate=rate, previous=check, confirmed=True, **options)

    def tick(self):
        if self.progress is None:
            return
        try:
            while True:
                pos = self.progress.get_nowait()
                self.show_position(pos, self.target)
        except Empty:
            pass

    def begin(self, action, **params):
        app, T = self.app, self.T
        if app.busy() or (self.review_only and action != "verify") or (self.mode is not None and self.mode.current() not in (0,1)):
            return
        standalone = self.standalone
        app.checked_zero060=False
        self.reset_valve()
        self.check = self.followup = None
        app.recovery_standalone = standalone
        stop = app.test_cancel = Event()
        app.pump_active = action != "verify"
        progress = self.progress = SimpleQueue()
        if app.pump_active:
            old = params["previous"].position
            app.recovery_port = params["previous"].port
            self.show_position(old, self.target)
            self.route(app.recovery_port, None)
            self.report_status(T(f"幫浦運動中　{old} → {self.target} µL　·　按 F12 可要求停止。",
                                 f"Pump in motion   {old} → {self.target} µL   ·   F12 requests a stop."), BLUE)
            self.status.configure(text=T("單次行程核對中，F12 可要求停止。", "Monitoring one stroke. F12 requests STOP."), fg=RED)
        else:
            self.show_position()
            self.report_status(T("正在核對位置與設備…", "Verifying position and identity…"), BLUE)
            self.status.configure(text=T("僅讀取位置與設備。", "Reading position and identity only."), fg=MUTED)
        self.preview.configure(text="")
        config, wiring, folder, lang, recovery = self.config, self.wiring, self.folder, self.lang, self.recovery
        def work():
            try:
                if params.get("review"):
                    before = manual4guard.inspect(config, wiring, folder, stop, lang, standalone, recovery)
                    if not before.stopped or before.mismatch:
                        return pump036.Report(lang, lines=[before.trace], summary=before.detail)
                return pump036.run(config, wiring, folder, stop, lang, action=action, standalone=standalone,
                                   progress=progress.put, recovery=recovery, **params)
            except Exception as exc:
                return exc
        app.io(work, self.finished)
        self.update_all()

    def inspect_pending(self):
        """Do not infer stop from an acknowledgement. This path can only read."""
        app, T = self.app, self.T
        if app.busy() or not self.pump_pending.exists():
            return
        app.checked_zero060=False
        self.reset_valve()
        self.reset()
        self.report_status(T("正在確認停止，暫停抽排及切閥。", "Checking stop. Strokes and valve selection blocked."), AMBER)
        self.position.configure(text=T("待核對","Unverified"))
        cancel = app.test_cancel = Event()
        standalone = self.standalone
        cfg, wiring, folder, lang, recovery = self.config, self.wiring, self.folder, self.lang, self.recovery

        def work():
            return manual4guard.inspect(cfg, wiring, folder, cancel, lang, standalone, recovery)

        def done(info):
            app.test_cancel = None
            app.indicate()
            self.followup = info
            app.test_log.append(info.trace)
            self.show_log(info.trace)
            color = AMBER if info.stopped else RED
            self.report_status(info.detail, color)
            self.show_position(info.position, info.target)
            self.route(info.port, None)
            self.status.configure(text=T("保留行程鎖定。未自動排液或復位。", "Stroke locked. No automatic drain or home."),fg=color)
            self.update_all()
            app.notify(info.detail, not info.stopped)

        app.io(work, done)
        self.update_all()

    def finished(self, report):
        self.tick()
        self.progress = None
        app, T = self.app, self.T
        moving = app.pump_active
        if moving and (isinstance(report, Exception) or report.sent):
            app.resume_source060 = None
            app.data.pop("continued060", None)
        app.pump_active = False
        app.test_cancel = None
        app.indicate()
        if isinstance(report, Exception):
            summary = message(self.lang, report)
            app.test_log.append(summary)
            self.show_log(summary)
        else:
            summary = report.summary
            self.check = report.check if report.passed else None
            details = report.text(self.lang)
            app.test_log.append(details)
            self.show_log(details)
        if self.check:
            self.set_check(self.check)
            current = T("幫浦單接","Pump only") if self.check.standalone else f"P{self.check.port}"
            summary = T(f"{current}　·　柱塞 {self.check.position} µL，位置核對完成。",
                        f"{current}   ·   Plunger position verified at {self.check.position} µL.")
            if self.recovery:
                summary += T(" 自動流程仍鎖定。", " Automatic run remains locked.")
        elif self.pump_pending.exists() and moving:
            self.inspect_pending()
            return
        else:
            self.show_position()
            self.status.configure(text=T("核對未通過，請檢查原接線及設備狀態。","Verification failed. Check wiring and device status."), fg=RED)
        self.report_status(summary, TEAL if self.check else RED)
        app.notify(summary, not self.check)
        self.update_all()

    def set_check(self, check):
        self.check = check
        self.show_position(check.position, verified=True)
        if self.recovery:
            self.amount.set(str(check.position))
        self.route(check.port, check)
        self.status.configure(text=self.T("請至「檢查與復原」核對流路及退液條件。","Open Check & recovery to review the current outlet.")
                              if self.recovery else self.T("此處顯示柱塞位置，實際液量須另行量測。","Plunger position only. Measure delivered volume separately."),fg=MUTED)
