"""Read-only interruption check and isolated recovery rehearsal for Preview 040.

Examples are copies, never overrides of the running bench. The review action
uses the original checked, read-only review path only for an identified
preview profile. The panel itself cannot issue a pump or valve command.
"""
from __future__ import annotations

from dataclasses import dataclass
from copy import deepcopy
import json
from pathlib import Path
from threading import Event
from tkinter import messagebox
from modbus import ModbusError

from desktop.widgets import (tk, label, button, combo, row, card,
                             WHITE, MUTED, RED, AMBER, INK, TEAL, LINE, FONT)


SCENARIOS = {
    "bench": ("目前的手動演練", "Current session"),
    "stale": ("抽液中停止 · 保留原目標", "Stopped · target retained"),
    "stopped": ("抽液中停止 · 位置一致", "Stopped · aligned"),
    "offline": ("通訊中斷", "Disconnected"),
    "moving": ("仍在運動", "Still moving"),
    "power": ("運動中斷電", "Power loss during motion"),
    "alarm": ("設備警報", "Device alarm"),
    "identity": ("設備不符", "Wrong device"),
}

HEADINGS = {
    "offline": ("通訊中斷，無法確認停機", "Disconnected · stop unconfirmed"),
    "identity": ("設備與上次操作不符", "Original device not verified"),
    "alarm": ("設備狀態異常", "Device alarm or missing status"),
    "moving": ("尚未確認柱塞停穩", "Stop not confirmed"),
    "route": ("閥位未確認", "Valve position unverified"),
    "power": ("曾於運動中斷電，零點待確認", "Power interrupted · reference lost"),
    "invalid": ("柱塞位置無法核實", "Invalid position"),
    "stale": ("柱塞已停，目標位置仍不同", "Stopped · target differs"),
    "review": ("位置一致，待確認中斷結果", "Stable position · review required"),
    "ready": ("柱塞已停，位置一致", "Stopped · position verified"),
    "zero": ("柱塞已停，回讀位置為零", "Stopped · zero reported"),
    "locked": ("有其他待確認的操作", "Another review is pending"),
    "changed": ("核對期間狀態改變", "Status changed during check"),
    "checking": ("正在核對兩次回讀", "Comparing two readings"),
    "unavailable": ("未啟用離線模擬器", "Offline simulator not available"),
}

HINTS = {
    "offline": ("先確認實機是否仍在移動。接回原設備後再核對，勿重送動作。",
                "Check physical motion. Reconnect the original devices before rechecking. Do not repeat the stroke."),
    "identity": ("請比對原轉接器、接線與設備標示。換回原設備後重新核對。",
                 "Check the original adapters, cable labels and device identities. Reconnect the original pair."),
    "alarm": ("先確認實機停穩並查明警報原因。排除後才能再次核對。",
              "Check physical stop and investigate the alarm. Recheck after resolving it."),
    "moving": ("立即檢查實機。收到停止回覆仍須確認柱塞是否確實停止。",
               "Inspect the pump now. An acknowledged stop alone does not establish physical stop."),
    "route": ("先確認原孔位與流路。系統不會自動切換到 P8。",
              "Verify the original port and tubing. The valve will not switch to P8."),
    "power": ("即使回讀為 0 µL，仍須依原廠指引重新建立機械零點。",
              "A zero reading after power loss is insufficient. Restore the reference per the pump manual."),
    "invalid": ("請核對幫浦容量與位置。勿以重新通電嘗試清除紀錄。",
                "Check capacity and position. Do not power-cycle to clear an interrupted stroke."),
    "stale": ("前一次抽排尚未完成。保留待確認狀態，不續跑、不切閥，也不自動歸零。",
              "The stroke is incomplete. No resume, valve change or automatic homing."),
    "review": ("請核對停機與流路。結束後保留目前柱塞位置，不補作剩餘行程。",
               "Check stop and routing. Closing the stroke keeps the current position without resuming."),
    "ready": ("可保留目前柱塞位置，返回手動控制。需要清空時，請先確認排放路徑。",
              "Return to Manual with the current position. Check the waste route before emptying."),
    "zero": ("無須再次排液。開始新動作前請核對閥位及實際管路。",
             "There is no stroke to empty. Verify the valve and tubing before the next operation."),
    "locked": ("保留中斷紀錄。請依中斷類型完成原有的核對程序。",
               "The interruption remains recorded. Complete the original review for this operation."),
    "changed": ("兩次回讀或中斷紀錄不一致。狀態穩定後請重新核對。",
                "Readings or interruption records differ. Recheck once stable."),
    "checking": ("只讀取狀態，不會移動柱塞或切換孔位。",
                 "Read-only check. No pump or valve movement."),
    "unavailable": ("此頁僅可在離線審閱版使用，未連接任何設備。",
                    "This view requires the offline preview. No equipment was connected."),
}


@dataclass(frozen=True)
class Interruption:
    kind: str = ""
    standalone: bool = False
    port: int | None = None
    record: bytes | None = None


def valid_port(port):
    return type(port) is int and 1 <= port <= 8


def status(snapshot, pending=Interruption(), capacity=250):
    """Unknown/malformed data fails closed. Order prevents stale data after power loss."""
    s = snapshot
    if s.get("connected") is not True:
        return "offline"
    if s.get("identity_ok") is not True:
        return "identity"
    if type(s.get("motion")) is not int or s["motion"] != 0:
        return "moving"
    if type(s.get("alarm")) is not int or s["alarm"] != 0:
        return "alarm"
    if not pending.standalone:
        p, target = s.get("port"), s.get("valve_target")
        if (not valid_port(p) or not valid_port(target) or p != target or
                (pending.port is not None and p != pending.port)):
            return "route"
    if s.get("power_loss") is not False:
        return "power" if s.get("power_loss") is True else "invalid"
    pos, goal = s.get("position"), s.get("target")
    if (type(capacity) not in (float, int) or not 0 < capacity <= 250 or
            any(type(v) is not int or not 0 <= v <= capacity for v in (pos, goal))):
        return "invalid"
    if pending.kind not in ("", "pump"):
        return "locked"
    if pos != goal:
        return "stale"
    if pending.kind == "pump":
        return "review"
    return "zero" if pos == 0 else "ready"


def permitted(app):
    """Only the dedicated preview can access even an in-memory bench."""
    if getattr(app, "preview", False) is not True:
        return False
    from desktop import bench040
    return getattr(app, "bench", None) is bench040 and bench040.offline_only()


def preview_folder(app):
    if not permitted(app):
        return None
    root = Path(app.path).parent.parent
    simulator_path = app.bench._current().path
    if (root.name == "MicrowellFlowPreview040" and not root.is_symlink()
            and root.resolve().name == root.name and root.is_absolute()
            and simulator_path is not None and simulator_path.parent.resolve() == root.resolve()):
        return root
    return None


def pending_record(app):
    """A preview record is evidence, not permission to issue any command."""
    root = preview_folder(app)
    if root is None:
        return Interruption("unknown")
    try:
        if (root / "interrupted.run").exists() or app.status.get("recoveryRequired"):
            return Interruption("run")
        if (root / "manual-valve.pending").exists():
            return Interruption("valve")
        path = root / "manual-pump.pending"
        if not path.exists():
            return Interruption()
        if path.is_symlink() or path.resolve().parent != root.resolve() or path.stat().st_size > 65536:
            return Interruption("unknown")
        data = path.read_bytes()
        record = json.loads(data)
        single, port = record["standalone"], record["port"]
        if (type(single) is not bool or (single and port is not None)
                or (not single and not valid_port(port)) or record["run_id"] is not None):
            return Interruption("unknown")
        from pump036 import _bind
        binding = record["binding"]
        if (binding != _bind(app.project["hardware"], single)
                or any(binding[k].get("hardware_id") != "SIM-" + k.upper() for k in binding)
                or record["identities"] != [[128,4,512,256,0], None if single else [128,4,1,256,0]]):
            return Interruption("unknown")
        return Interruption("pump", single, port, data)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, ModbusError):
        return Interruption("unknown")


def wrapped(parent, text, size=10, color=MUTED, bold=False, limit=280):
    item = label(parent, text, size, color, bold, wraplength=limit)
    item.pack(fill="x", pady=(1, 5))
    item.bind("<Configure>", lambda e: item.configure(wraplength=max(160, e.width - 4)))
    return item


def build(app, parent):
    return RecoveryPage(app, parent)


class RecoveryPage:
    """Every confirmation expires on a changed sample, navigation or recheck."""
    def __init__(self, app, parent):
        self.app, self.T = app, app.T
        self.keys = tuple(SCENARIOS)
        self.body = tk.Frame(parent, bg=parent.cget("bg"))
        self.body.pack(fill="x")
        self.serial = 0
        self.fixture = None
        self.verified = None
        self.outcome = ""
        self.case = "bench"
        self.example_pending = False
        self.result, self.state = {}, "unavailable"
        T = self.T
        top = row(self.body, pady=(0, 10))
        label(top, T("檢查與復原", "Check & recovery"), 16, INK, True).pack(side="left")
        self.reset_button = button(top, T("重設演練", "Reset demo"), self.reset)
        self.reset_button.pack(side="right")
        self.chooser = combo(top, [T(*choices) for choices in SCENARIOS.values()], width=26)
        self.chooser.pack(side="right", padx=(6, 10))
        self.chooser.bind("<<ComboboxSelected>>", lambda _: self.select(self.keys[self.chooser.current()]))
        label(top, T("模擬情境", "Scenario"), 9, MUTED).pack(side="right")
        self.content = tk.Frame(self.body, bg=self.body.cget("bg"))
        self.content.pack(fill="x")
        self.body.bind("<Destroy>", self._leave)
        preset = getattr(app, "recovery_example", None)
        app.recovery_example = None
        self.select(preset if preset in self.keys else "bench")

    def _leave(self, event):
        if event.widget is self.body:
            self.serial += 1
            self.verified = None

    def select(self, key):
        if self.app.busy():
            self.chooser.current(self.keys.index(self.case))
            return
        self.case = key
        self.chooser.current(self.keys.index(key))
        self.fixture = None
        self.example_pending = key in ("stale", "stopped")
        self.outcome = ""
        if key != "bench" and permitted(self.app):
            self.fixture = dict(self.app.bench.example(key))
        self.recheck()

    def _read(self):
        if not permitted(self.app):
            return None
        if self.case != "bench":
            record = Interruption("pump", False, 2) if self.example_pending else Interruption()
            return self.case, dict(self.fixture), record, 250
        capacity = self.app.project["hardware"]["usableCapacityUl"]
        return self.case, self.app.bench.snapshot(), pending_record(self.app), capacity

    def recheck(self, note=""):
        """Two samples, no device commands, no lock release, no automatic movement."""
        if self.app.busy():
            return
        self.verified, self.outcome = None, note
        self.serial += 1
        token = self.serial
        first = self._read()
        if first is None:
            self.result, self.record, self.state = {}, Interruption("unknown"), "unavailable"
            self.render()
            return
        _, self.result, self.record, _ = first
        self.state = "checking"
        self.render()

        def finish():
            if self.serial != token or not self.content.winfo_exists():
                return
            second = self._read()
            if second != first or self.app.busy():
                self.state = "changed"
            else:
                self.verified = second
                self.state = status(*second[1:])
            self.render()
        # The parent can be destroyed before the next event. Use the app's root.
        self.app.root.after(115, finish)

    def current(self):
        if self.app.busy() or self.verified is None:
            return False
        current = self._read()
        if self.verified == current and self.state == status(*current[1:]):
            return True
        self.verified, self.state = None, "changed"
        self.render()
        return False

    def _line(self, parent, title, value, good):
        box = row(parent, pady=0)
        color = TEAL if good is True else AMBER if good is None else RED
        dot = tk.Canvas(box, bg=WHITE, width=18, height=32, highlightthickness=0)
        dot.pack(side="left", padx=(0, 5))
        dot.create_oval(2, 9, 16, 23, fill=color, outline=color)
        if good is True:
            dot.create_line(5, 16, 8, 19, 13, 13, fill=WHITE, width=2)
        elif good is False:
            dot.create_line(9, 12, 9, 17, fill=WHITE, width=2)
            dot.create_line(9, 18, 9, 20, fill=WHITE, width=2)
        else:
            dot.create_line(6, 16, 12, 16, fill=WHITE, width=2)
        label(box, title, 10, MUTED).pack(side="left")
        label(box, value, 10, INK if good is True else color, True).pack(side="right")
        tk.Frame(parent, height=1, bg=LINE).pack(fill="x")

    def _facts(self, parent):
        T, s, record = self.T, self.result, self.record
        online = s.get("connected") is True
        identified = online and s.get("identity_ok") is True and record.kind != "unknown"
        fresh = self.verified is not None and identified
        pos, target = s.get("position"), s.get("target")
        power_ok = s.get("power_loss") is False
        label(parent, T("設備回讀", "Device readings"), 12, INK, True).pack(anchor="w")
        m = row(parent, pady=(8, 3))
        for i, (name, value) in enumerate(((T("柱塞位置","Position"), pos),
                                          (T("目標位置","Target"), target))):
            m.columnconfigure(i, weight=1, uniform="metrics")
            cell = tk.Frame(m, bg="#F1F6FA", padx=10, pady=4)
            cell.grid(row=0, column=i, sticky="nsew", padx=(0, 4) if not i else (4, 0))
            label(cell, name, 9, MUTED).pack(anchor="w")
            text = f"{value} µL" if fresh and type(value) is int else "—"
            col = AMBER if not power_ok or pos != target else INK
            label(cell, text, 15, col if i or not power_ok else INK, True).pack(anchor="w")
        cap = self.verified[-1] if self.verified else None
        scale = tk.Canvas(parent, width=150, height=40, bg=WHITE, highlightthickness=0)
        scale.pack(fill="x")

        def draw(e):
            scale.delete("all")
            x0, x1 = 5, e.width-5
            scale.create_line(x0, 12, x1, 12, width=6, fill=LINE)
            if not fresh or not power_ok or self.state == "invalid" or not (
                    type(cap) in (int, float) and 0 < cap <= 250 and
                    all(type(v) is int and 0 <= v <= cap for v in (pos, target))):
                scale.create_text(e.width // 2, 28, fill=MUTED, text=T("行程待核對","Stroke unverified"), font=(FONT,9))
                return
            x = x0 + (x1-x0)*pos/cap
            mark = x0 + (x1-x0)*target/cap
            scale.create_line(x0, 12, x, 12, width=6, fill=TEAL)
            scale.create_oval(x-5, 7, x+5, 17, fill=TEAL, outline=WHITE)
            if target != pos:
                scale.create_line(mark, 3, mark, 20, width=2, fill=AMBER)
                scale.create_polygon(mark-4, 2, mark+4, 2, mark, 8, fill=AMBER)
            scale.create_text(0, 28, anchor="w", fill=MUTED, text="0", font=(FONT,9))
            scale.create_text(e.width-2, 28, anchor="e", fill=MUTED, text=f"{cap:g} µL", font=(FONT,9))
        scale.bind("<Configure>", draw)
        ok, no = T("相符","Matched"), T("待確認","Unknown")
        self._line(parent, T("原設備", "Identity"),
                   T("離線", "Offline") if not online else ok if fresh else no, fresh)
        self._line(parent, T("運動狀態", "Motion"),
                   (T("已停止", "Stopped") if s.get("motion") == 0 else T("仍在運動", "In motion")) if fresh else no,
                   fresh and s.get("motion") == 0)
        p = s.get("port")
        route_ok = fresh and valid_port(p) and p == s.get("valve_target") and record.port in (None, p)
        val = T("單接", "Pump only") if record.standalone else f"P{p}" if route_ok else no
        self._line(parent, T("閥位", "Valve"), val, None if record.standalone else route_ok)
        alarm_ok = fresh and s.get("alarm") == 0
        self._line(parent, T("警報", "Alarm"), T("無", "None") if alarm_ok else
                   T("有警報", "Active") if fresh else no, alarm_ok)
        self._line(parent, T("運動中供電", "Power during stroke"),
                   (T("持續供電", "Continuous") if power_ok else T("曾中斷", "Interrupted")) if fresh else no,
                   power_ok and fresh)
        wrapped(parent, T("柱塞位置不代表實際吸入或排出的液量。", "Position does not measure delivered volume."), 9)

    def _guide(self, parent):
        T, s = self.T, self.state
        label(parent, T("下一步", "Next action"), 12, INK, True).pack(anchor="w", pady=(0, 7))
        self.primary = None
        self.consents = []
        if s == "stale":
            title = T("舊目標處理演練", "Retained target")
            text = T("模擬取消舊目標，保留目前位置。\n實機能否取消仍待驗證，勿用排液或復位代替。",
                     "Rehearse clearing a target while keeping the position. This behavior is unverified on hardware. Do not empty or home as a workaround.")
            checks = [T("已確認停穩，僅演練取消原目標", "Stopped · simulate cancellation only")]
            action = T("模擬取消舊目標", "Simulate cancellation")
        elif s == "review":
            title = T("結束本次操作", "Close this stroke")
            text = T("再次核對原設備與位置後，結束未完成的手動抽排。此步驟不會移動柱塞。",
                     "Recheck the original devices and conclude this interrupted stroke. The plunger will not move.")
            checks = [T("已確認停穩、原接線與流路", "Stop, devices and routing checked")]
            action = T("結束本次操作", "Close stroke")
        elif s in ("ready", "power") and self.record.kind == "":
            home = s == "power"
            title = T("機械復位", "Mechanical homing") if home else T("選用操作 · 排至零位", "Optional · empty to zero")
            text = (T("復位會排空幫浦，以光電開關尋找零點。期間不接受其他指令，不能依賴 F12 停止。",
                      "Homing empties the pump to locate the optical reference. No other command, including F12, can be relied on during homing.")
                    if home else
                    T("沿目前管路排至 0 µL，不會切到 P8，也不會重新尋找機械零點。",
                      "Empty along the current line to 0 µL. No switch to P8 and no mechanical homing."))
            checks = [T("已停穩、無壓，已隔離晶片與試劑", "Stopped, no pressure, chip and stock isolated"),
                      T("目前管路已接廢液，餘量足夠", "Current line to waste with capacity")]
            action = T("模擬機械復位", "Simulate homing") if home else T("模擬排至零位", "Simulate emptying")
        else:
            if s == "locked" and self.record.kind in ("valve", "run"):
                route = "manual" if self.record.kind == "valve" else "setup"
                txt = T("核對上次切閥", "Review last valve move") if route == "manual" else T("核對自動流程", "Review interrupted run")
                wrapped(parent, T("這項中斷須依原紀錄核對，無法在這裡解除。",
                                  "This interruption retains its original review procedure."))
                button(parent, txt, lambda: self.app.go(route), "primary").pack(anchor="w")
                return
            if s == "zero":
                wrapped(parent, T("本次核對完成", "Check complete"), 11, TEAL, True)
                wrapped(parent, T("返回手動控制後，請重新檢查抽排量與管路。原行程不會自動繼續。",
                                  "Verify the volume and line in Manual. The previous stroke will not resume."))
            elif s == "checking":
                wrapped(parent, T("等待第二次回讀", "Waiting for second sample"))
            else:
                wrapped(parent, T("保留操作鎖定", "Movement blocked"), 11, RED, True)
                wrapped(parent, T("不能續跑、切閥、排液或機械復位。重新核對不會清除中斷紀錄。",
                                  "Resume, valve movement, emptying and homing are blocked. A recheck preserves the pending record."))
                if self.case == "bench" and self.app.test_log:
                    button(parent, T("查看通訊紀錄","View diagnostics"),
                           lambda: self.app.go("diagnostics")).pack(anchor="w", pady=(6, 0))
            return
        wrapped(parent, title, 11, INK, True)
        wrapped(parent, text)
        for prompt in checks:
            var = tk.BooleanVar(parent)
            self.consents.append(var)
            box = tk.Checkbutton(parent, text=prompt, anchor="w", justify="left", variable=var,
                                 command=self.arm, bg=WHITE, fg=INK, activebackground=WHITE,
                                 selectcolor=WHITE, wraplength=263, borderwidth=0, pady=3)
            box.pack(fill="x", pady=(0, 3))
            box.bind("<Configure>", lambda e, b=box: b.configure(wraplength=max(150, e.width-30)))
        self.primary = button(parent, action, self.rehearse, "primary", state="disabled")
        self.primary.pack(anchor="w", pady=(8, 0))

    def arm(self):
        if self.primary is not None:
            ok = self.verified and self.consents and all(x.get() for x in self.consents)
            self.primary.configure(state="normal" if ok else "disabled")

    def render(self):
        T, state = self.T, self.state
        for item in self.content.winfo_children():
            item.destroy()
        bright, tint = ((TEAL, "#E5F5F2") if state in ("ready", "zero")
                        else (AMBER, "#FFF3DB") if state in ("stale", "review", "power")
                        else (MUTED, "#E7EFF6") if state == "checking"
                        else (RED, "#FCEBED"))
        banner = tk.Frame(self.content, bg=tint)
        banner.pack(fill="x", pady=(0, 12))
        tk.Frame(banner, bg=bright, width=4).pack(side="left", fill="y")
        self.retry = button(banner, T("重新核對", "Recheck"), self.recheck,
                            "primary" if state not in ("ready", "stale", "review", "power") else "normal",
                            state="disabled" if state in ("checking", "unavailable") else "normal")
        self.retry.pack(side="right", padx=15, pady=12)
        info = tk.Frame(banner, bg=tint)
        info.pack(side="left", fill="both", expand=True, padx=(14, 0), pady=(10, 5))
        wrapped(info, T(*HEADINGS[state]), 13, bright, True, 400)
        wrapped(info, T(*HINTS[state]), 10, INK, limit=520)
        pair = row(self.content, pady=0)
        pair.columnconfigure(0, weight=1, uniform="halves")
        pair.columnconfigure(1, weight=1, uniform="halves")
        left, right = card(pair), card(pair)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        right.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        self._facts(left)
        self._guide(right)
        if self.outcome:
            wrapped(right, self.outcome, 9, TEAL, True)
        foot = row(self.content, pady=(10, 0))
        button(foot, T("返回手動控制", "Back to Manual"), lambda: self.app.go("manual")).pack(side="right")
        if self.case == "bench":
            note = T("目前為離線演練。核對不會切閥、排液或解除操作鎖定。",
                     "Offline session. Rechecking never changes the valve, empties or unlocks a stroke.")
        else:
            note = T("獨立範例。所有變更只影響這個範例，原演練與待確認紀錄均保留。",
                     "Isolated example. The current session and pending records remain unchanged.")
            button(foot, T("回目前演練", "Current session"), lambda: self.select("bench")).pack(side="right", padx=8)
        note_box = tk.Frame(foot, bg=foot.cget("bg"))
        note_box.pack(side="left", fill="both", expand=True)
        wrapped(note_box, note, 9, MUTED, limit=360)
        self.reset_button.configure(state="disabled" if state in ("checking","unavailable") else "normal")

    def _review(self, reset=False):
        # The in-memory transport and exact operator-confirmed preview record
        # are both mandatory. Only the legacy verified reader owns its latch.
        from pump036 import run
        root = preview_folder(self.app)
        config = deepcopy(self.app.project["hardware"])
        rec, wiring, lang, app = self.record, self.app.wiring, self.app.lang, self.app
        if self.case != "bench" or root is None or rec.kind != "pump" or rec != pending_record(app):
            self.verified, self.state = None, "changed"
            self.render()
            return
        self.serial += 1
        self.verified, self.state = None, "checking"
        self.render()

        def work():
            if (preview_folder(app) != root or pending_record(app) != rec or
                    status(app.bench.snapshot(), rec, config["usableCapacityUl"]) != "review"):
                return None
            return run(config, wiring, root, Event(), lang, action="verify", review=True,
                       standalone=rec.standalone)

        def done(report):
            if report:
                app.test_log.append(report.text(lang))
            if not report or not report.passed or not report.check:
                self.recheck(self.T("未完成核對，請檢查紀錄。", "Review incomplete. Inspect the log."))
                return
            if reset:
                self._clear()
            else:
                self.recheck(self.T("已結束演練中的手動抽排。", "Simulated stroke closed."))
            app.indicate()
        app.io(work, done)

    def rehearse(self):
        """Explicitly confirmed fixture transitions only. Never a serial write."""
        if not self.consents or not all(x.get() for x in self.consents) or not self.current():
            return
        T, s = self.T, self.state
        if s not in ("ready", "review", "stale", "power"):
            return
        if s == "power" and self.record.kind:
            return
        detached = self.case != "bench"
        try:
            if s == "stale":
                if detached:
                    self.fixture.update(target=self.fixture["position"], scenario="stopped")
                else:
                    self.app.bench.simulate_cancel(confirmed=True)
                msg = T("已模擬取消舊目標。柱塞位置不變。", "Target cleared in simulation. Position unchanged.")
            elif s == "review":
                if not detached:
                    self._review()
                    return
                self.example_pending = False
                msg = T("範例中的手動操作已結束。", "Example stroke closed.")
            else:
                if detached:
                    self.fixture.update(position=0, target=0, power_loss=False, scenario="normal")
                elif s == "power":
                    self.app.bench.simulate_home(confirmed=True)
                else:
                    self.app.bench.simulate_empty(confirmed=True)
                msg = T("已模擬機械復位。", "Homing simulated.") if s == "power" else T("已模擬排至零位。", "Emptying simulated.")
            self.recheck(msg)
            self.app.indicate()
        except (ValueError, RuntimeError, OSError):
            self.verified, self.state = None, "changed"
            self.render()

    def _clear(self):
        if self.case != "bench" or preview_folder(self.app) is None or pending_record(self.app).kind:
            self.recheck()
            return
        try:
            self.app.bench.scenario("normal")
            self.recheck(self.T("已重設虛擬幫浦與切換閥。", "Simulated pump and valve reset."))
        except (ValueError, RuntimeError, OSError):
            self.recheck()
        self.app.indicate()

    def reset(self):
        """Start over in this example, or restart an explicitly checked virtual session."""
        T = self.T
        if self.app.busy():
            return
        if self.case != "bench":
            self.select(self.case)
            return
        if not self.current():
            return
        if self.state not in ("stale","review","ready","zero") or self.record.kind not in ("","pump"):
            self.app.notify(T("請先排除異常或處理待確認紀錄。", "Resolve alerts or pending records first."), True)
            return
        text = T("僅重設離線演練。若有未完成的模擬抽排，將模擬取消舊目標並再次核對。通過後回到 P2、0 µL。流程草稿不變。",
                 "Reset this offline rehearsal only? Any unfinished simulated stroke will undergo target cancellation and review. On success the simulator returns to P2, 0 µL. Drafts are preserved.")
        if not messagebox.askyesno(T("重設演練", "Reset rehearsal"), text,
                                   parent=self.app.root, default=messagebox.NO) or not self.current():
            return
        try:
            if self.state == "stale":
                self.app.bench.simulate_cancel(confirmed=True)
            if self.record.kind == "pump":
                self._review(reset=True)
            else:
                self._clear()
        except (ValueError, RuntimeError, OSError):
            self.recheck()
