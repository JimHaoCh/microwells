"""V0.8.2 common endpoint card. Real runner, Tcl recorder and in-memory UARTs only."""
from copy import deepcopy
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import executor
import modbus
from desktop import VERSION, errors, guidance077, quick070, timeout078
from test_center074 import SevereCenterRig
from test_settled067 import infusion, wash
from test_zero069 import STOP


class Endpoint082(SevereCenterRig, TestCase):
    def mount(self, kind="legacy", *, stop_ack=False, restart=False, lang="zh"):
        t = self.t
        t.runner.app_version = "0.8.1" if kind == "legacy" else VERSION
        t.project["steps"] = [infusion(amount=50, line=0),
                             dict(id="wait", type="wait", durationSec=120, label="Wait"),
                             wash(60, chip=True)]
        t.runner.wait = t.advance
        counts = []
        active = False
        def reply(port, reg, tx, rx):
            nonlocal active
            if port != "COM4":
                return rx
            if tx[1] == 6:
                active = reg == 4 and tx[4:6] == bytes(2) and t.runner.status["phase"] == "chip_rinse"
                if active:
                    t.pump[8] = 1
                return rx
            if not active:
                return rx
            if reg == 27 and tx[5] == 3:
                active = False
                if not stop_ack:
                    return bytes.fromhex("00 CA FB")
            if reg == 27 and tx[5] == 5 and len(counts) == 3:
                if kind == "identity":
                    return rx[:4]
                if kind == "legacy":
                    counts.append("silent")
                    return b""
            if reg == 7 and tx[5] == 2:
                counts.append("moving")
                if len(counts) == 4 and kind == "partial":
                    return rx[:3]
                if len(counts) == 4 and kind == "protocol":
                    return bytes.fromhex("00 CA FB")
                if len(counts) == 5 and kind == "legacy":
                    return b""
            return rx

        before = executor.SerialDriver._check_read
        def guard(driver, bus, register):
            before(driver, bus, register)
            if active and len(counts) == 3 and register == 7 and bus.port == "COM4":
                if kind == "budget":
                    bus.timeout = .007566
                if kind == "unsettled":
                    raise modbus.LineNotQuiet("Delayed or unexpected serial data. Request not sent.")
        t.rig.filter = reply
        with patch.object(executor.SerialDriver, "_check_read", guard):
            s = t.execute(state="fault")
        self.assertEqual(s["phase"], "chip_rinse", s.get("error"))
        self.assertEqual(s["strokeIndex"], 4)
        self.assertEqual(s["interruptedPort"], 1)
        self.assertEqual((s["pumpPositionUl"], s["pumpTargetUl"], s["pumpMotion"]), (0,0,1))
        self.assertEqual(s["faultTransaction"]["errorClass"], {
            "partial":"ModbusError", "protocol":"ProtocolError", "identity":"ModbusError",
            "budget":"ReadBudgetError", "legacy":"NoResponse", "unsettled":"LineNotQuiet"}[kind])
        self.assertEqual(t.commands.count(STOP), int(stop_ack))
        self.assertIs(s["stopAcknowledged"], stop_ack)
        self.assertIs(s.get("stopWritePrevented",False), not stop_ack)
        self.assertFalse(s.get("positionAnomaly"))
        self.assertFalse(timeout078.candidate(s))
        self.assertTrue(timeout078.incident(s), (s.get("postStopReadback"),s.get("postStopPosition")))
        self.assertEqual(quick070.level(s),quick070.HOLD)
        self.key = s["runId"]
        self.original = t.runner.record.read(self.key)["summary"]
        self.before = len(t.rig.frames)
        t.rig.filter = lambda p,r,f,a:a
        t.pump.update({3:0,4:0,7:2,8:0})
        if restart:
            t.runner.shutdown()
            self.h.new_runner()
        self.app = a = self.h.gate(lang)
        if not restart:
            a.page060("main","run")
        self.v = a.page if restart else a.page.inline
        self.assertIsInstance(self.v, guidance077.Inline)
        self.assertTrue(guidance077.eligible(a, a.status))
        self.assertEqual(self.before, len(t.rig.frames))
        self.c = self.v.panel.center074
        self.assertTrue(self.c.timeout078)
        self.assertEqual(self.c.state, "idle")
        self.check_lock()
        return self.c

    def check(self, **kwargs):
        c = self.mount(**kwargs)
        jobs = [j[1] for j in self.h.w.pending if j[0] == "idle" and j[1].endswith("inspect")]
        self.assertTrue(jobs)
        self.h.w.tcl.call(jobs[-1])
        self.app.callback()
        self.assertEqual((c.state,c.action), ("ready","unlock"), c.outcome)
        self.assertFalse(c.auto081)
        c.submit()
        self.assertEqual(self.reads(),6)
        self.assertFalse(self.h.ask.called)
        self.check_lock()
        return c

    def reads(self):
        frames = self.t.rig.frames[self.before:]
        self.assertTrue(all(f[1] == 3 for p,f in frames))
        return frames.count(("COM4",modbus.read_request(128,7,2)))

    def unlock(self):
        c = self.c
        c.submit_button.invoke()
        self.app.callback()
        self.assertEqual(c.state, "released", c.outcome)
        self.check_lock(released=True)
        self.assertEqual(self.reads(), 14)
        self.assertEqual(self.app.status["state"],"idle")
        self.assertIsNotNone(self.v.result)
        entry = self.t.runner.record.read(self.key)["recoveryEvents"][-1]
        self.assertTrue(entry["operatorConfirmed"])
        self.assertEqual(entry["verification"], "timeout-paired")
        self.assertEqual(entry["kind"], "recovery_verified")
        self.assertEqual(entry["valvePort"],1)
        self.assertFalse(entry.get("automatic") or entry.get("volumeConfirmed"))
        return entry

    def test_081_silent_motion_and_fragment_before_stop(self):
        c = self.check()
        self.assertIn("當時未送出 STOP",self.h.w.labels())
        self.assertIn("唯讀核對 6／6",self.h.w.labels())
        report = json.loads(Path(c.snapshot.report).read_bytes())
        self.assertEqual(len(report["rounds"]), 6)
        self.assertIs(report["stopWritePrevented"],True)
        self.assertIs(report["stopAcknowledged"],False)
        self.assertEqual(report["deviceWrites"],0)
        self.assertNotIn("STOP 已收到回覆",self.h.w.labels())
        before = self.t.runner.snapshot()
        entry = self.unlock()
        self.assertTrue(entry["stopWritePrevented"])
        self.assertEqual((entry["inspectionRounds"],entry["preflightRounds"]), (6,6))
        # Independently corrupt each prior sample. No damaged or replayed
        # report may replace the new observation required after the click.
        stages = {r["stage"]:r for r in
                  (json.loads(p.read_bytes()) for p in (self.t.root/"RecoveryReports").glob("*.json"))}
        groups = (stages["inspection"]["rounds"],stages["preflight"]["rounds"])
        self.assertTrue(executor._blocked_review(before,groups,1,2))
        self.assertFalse(executor._blocked_review(before,(groups[0],groups[0]),1,2))
        for i in range(2):
            missing = deepcopy(groups)
            missing[i].pop()
            self.assertFalse(executor._blocked_review(before,missing,1,2))
            for j in range(6):
                for key,bad in (("valveTarget",8), ("valvePort",8), ("targetRaw",1),
                                ("positionRaw",26844), ("motion",1), ("motion",False),
                                ("speedRaw",1), ("at",before["stopRequestedAt"]),
                                ("pump",[128,4,512,256,1]), ("valve",[128,4,1,256,1])):
                    damaged = deepcopy(groups)
                    damaged[i][j][key] = bad
                    self.assertFalse(executor._blocked_review(before,damaged,1,2),(i,j,key))
        self.assertFalse(entry.get("stopAcknowledged"))
        self.assertIn("最後一次排液量待核實",self.h.w.labels())

    def test_081_restart_requires_on_site_click(self):
        self.check(restart=True,lang="en")
        self.assertIn("STOP was not sent",self.h.w.labels())
        self.unlock()

    def test_082_budget_insufficient_acknowledged_stop(self):
        self.check(kind="budget",stop_ack=True)
        self.assertIn("STOP 已收到回覆",self.h.w.labels())
        self.unlock()

    def test_082_no_stop_budget_after_restart(self):
        self.check(kind="budget",restart=True)
        self.unlock()

    def test_082_partial_acknowledged_stop(self):
        self.check(kind="partial",stop_ack=True)
        self.unlock()

    def test_082_protocol_acknowledged_stop(self):
        self.check(kind="protocol",stop_ack=True, restart=True)
        self.unlock()

    def test_082_unsettled_port(self):
        self.check(kind="unsettled")
        self.unlock()

    def test_082_truncated_identity_starts_with_other_length(self):
        self.check(kind="identity")
        self.assertEqual(self.t.rig.frames[self.before],("COM4",modbus.read_request(128,29,1)))
        self.unlock()

    def test_cancel_before_confirmation_or_incorrect_origin(self):
        c = self.check()
        p = Path(c.snapshot.report)
        p.write_bytes(b"{}")
        c.submit_button.invoke()
        self.assertEqual(c.state,"failed")
        self.assertEqual(self.reads(),6)
        self.check_lock()
        self.t.rig.on_read = lambda *args: c.cancel.set()
        c.check()
        self.assertEqual(c.state,"failed")
        self.check_lock()

    def test_late_nonzero_and_mismatched_route_never_choose_home(self):
        c = self.mount()
        for dev,update in ((self.t.pump,{8:1}), (self.t.pump,{3:26844}),
                          (self.t.pump,{3:1}), (self.t.pump,{4:1}), (self.t.pump,{31:1}),
                          (self.t.valve,{31:1}),(self.t.valve,{1:8,2:8}),(self.t.valve,{2:0})):
            old = dev.copy()
            dev.update(update)
            c.check()
            self.assertEqual(c.state,"failed")
            self.assertIsNone(c.submit_button)
            self.check_lock()
            dev.update(old)

    def test_motion_on_sixth_round_after_consent(self):
        c = self.check()
        n = []
        def late(p,r,k):
            if (p,r,k)==("COM4",7,2):
                n.append(1)
                if len(n)==6:
                    self.t.pump[8]=1
        self.t.rig.on_read = late
        c.submit_button.invoke()
        self.assertEqual(c.state, "failed")
        self.assertEqual(self.reads(),12)
        self.check_lock()

    def test_unconfirmed_stop_write_and_inconsistent_history_hold(self):
        c = self.mount()
        s = self.app.status
        for k,v in (("stopWritePrevented",False),("stopError",""),("stopAcknowledged",True),
                    ("stopError",str(modbus.DeviceException(2))),
                    ("powerWarning","suspend"),("storageError","full"),
                    ("interruptedMotion","aspirate"),("stopAttempted",False),
                    ("valvePort",8),("postStopReadback",{}),("autoP8HomeUnconfirmed",True),
                    ("pumpTargetUl",1),("requestedTargetUl",1),("pumpPositionUl",4),
                    ("recoveryEventsDamaged",True),("stopRequestedAt","invalid")):
            self.assertFalse(guidance077.candidate(dict(s, **{k:v})), k)
        for k,v in (("function",6),("register",2),("errorClass","DeviceException"),
                    ("mayHaveExecuted",False),("noReply",False)):
            tx = dict(s["faultTransaction"], **{k:v})
            self.assertFalse(guidance077.candidate(dict(s,faultTransaction=tx)), k)
        c.panel.history["stopError"] = "changed"
        c.check()
        self.assertEqual(c.state,"failed")
        self.assertEqual(self.reads(),0)
        self.check_lock()

    def test_error_labels(self):
        self.assertIn("未送出查詢",errors.message("zh","Read window too short for a complete reply. Query not sent."))
        self.assertIn("未送出請求",errors.message("zh","Delayed or unexpected serial data. Request not sent."))
