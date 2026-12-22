"""Timeout-only guided review. Tcl recorder, memory UART, real archive and Runner."""
from copy import deepcopy
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

import bundle077
import modbus
from desktop import VERSION, guidance077, quick070, timeout078 as review
from test_center074 import SevereCenterRig
from test_manual034 import NoDelayEvent
from test_settled067 import wash
from test_zero069 import MOVING, STOP


class TimeoutCard(SevereCenterRig, TestCase):
    def attach(self, *, version="0.7.7", restart=False, lang="zh", paired=None, waste=False):
        t, sim = self.t, self.h.sim
        t.runner.app_version = version
        if waste:
            t.project["steps"] = [wash()]
        else:
            t.project["steps"].append(wash())
        misses = []
        def missing(port, reg, index, reply):
            if port == "COM4":
                if version == "0.7.7":
                    silent = (reg, index) == (4, 3)
                elif paired:
                    # One identity timeout consumes the original per-stroke
                    # recheck, then a fresh (3,2) or (7,2) request is silent.
                    silent = ((reg, index) == (27, 2) and not misses) or (reg, index) == (paired, 3)
                else:
                    # First (3,2) then the (4,1) fallback are both silent.
                    silent = (reg, index) in ((3, 3), (4, 4))
                if silent:
                    misses.append(reg)
                    return b""
            return reply
        sim.on_query = missing
        s = sim.drive([MOVING] * 4, "fault")
        self.assertEqual(misses, [4] if version == "0.7.7" else [27, paired] if paired else [3, 4])
        self.assertEqual(t.commands.count(STOP), 1)
        self.assertEqual(s["faultTransaction"], dict(function=3, register=paired or 4, count=2 if paired else 1,
                                                     errorClass="NoResponse", noReply=True))
        self.assertIs(s["postStopReadback"]["reportedStopped"], True if paired else None)
        self.assertEqual(quick070.level(s), quick070.HOLD)
        self.key = s["runId"]
        self.original = t.runner.record.read(self.key)["summary"]
        self.before = len(t.rig.frames)
        if restart:
            t.runner.shutdown()
            self.h.new_runner()
        self.app = app = self.h.gate(lang)
        if not restart:
            app.page060("main", "run")
        self.v = app.page if restart else app.page.inline
        self.assertIsInstance(self.v, guidance077.Inline)
        self.assertTrue(guidance077.eligible(app, app.status))
        self.c = self.v.panel.center074
        self.assertTrue(self.c.timeout078)
        self.assertEqual(self.c.state, "idle")
        self.assertEqual(len(t.rig.frames), self.before)
        self.check_lock()
        return self.c

    def inspect(self, **kw):
        c = self.attach(**kw)
        pending = [f for when, f, *_ in self.h.w.pending if when == "idle" and f.endswith("inspect")]
        self.assertTrue(pending)
        self.h.w.tcl.call(pending[-1])
        self.app.callback()
        self.assertEqual((c.state, c.action), ("ready", "unlock"), c.outcome)
        self.assertFalse(c.snapshot.p8 or c.snapshot.routed)
        self.assertFalse(c.arm())
        self.check_lock()
        self.reads(3)
        self.v.inspect()
        c.submit()
        self.reads(3)
        self.assertFalse(self.h.ask.called)
        return c

    def reads(self, n):
        frames = self.t.rig.frames[self.before:]
        self.assertTrue(all(f[1] == 3 for p, f in frames))
        for port, reg in (("COM4", 3), ("COM4", 7), ("COM5", 1)):
            self.assertEqual(frames.count((port, modbus.read_request(128, reg, 2))), n)
        self.assertFalse(any(p == "COM4" and f[3] in (3, 4, 7, 8) and f[5] == 1 for p, f in frames))

    def success(self):
        self.c.submit_button.invoke()
        self.app.callback()
        self.assertEqual(self.c.state, "released", self.c.outcome)
        self.check_lock(released=True)
        self.reads(8)  # 3 inspection, 3 preflight and 2 independent Runner rounds
        self.assertIsNotNone(self.v.result)
        self.assertEqual(self.app.status["state"], "idle")
        with ZipFile(bundle077.location(self.t.runner.record, self.key)) as z:
            act = json.loads(z.read("run.json"))
            self.assertEqual(act["summary"], self.original)
            self.assertEqual(act["archiveState"], "incomplete")
            self.assertEqual([e["kind"] for e in act["recoveryEvents"]], ["recovery_verified"])
            self.assertEqual(act["recoveryEvents"][0]["verification"], "timeout-paired")
            self.assertEqual(act["recoveryEvents"][0]["valvePort"], self.original["interruptedPort"])
        reports = [json.loads(p.read_bytes()) for p in (self.t.root / "RecoveryReports").glob("*.json")]
        self.assertEqual({r["stage"] for r in reports}, {"inspection", "preflight", "result"})
        for r in reports:
            self.assertEqual(len(r["rounds"]), 3)
            self.assertFalse(r["resumed"] or r["volumeConfirmed"] or r["deviceWrites"])

    def test_077_interruption_after_restart(self):
        self.inspect(restart=True)
        self.assertIn("排液末端通訊逾時", self.h.w.labels())
        self.assertIn("自異常起 24 V 未斷電", self.h.w.labels())
        self.success()
        self.assertIn("實驗仍列中斷", self.h.w.labels())
        self.assertIn("返回機台狀態確認", self.h.w.labels())

    def test_078_second_silent_read_in_run(self):
        self.inspect(version=VERSION, lang="en")
        self.success()
        self.assertIn("Run interrupted. Dispensed volume unverified.", self.h.w.labels())

    def test_078_exhausted_position_timeout(self):
        self.inspect(version=VERSION, paired=3)
        self.success()

    def test_078_exhausted_motion_timeout_at_waste(self):
        self.inspect(version=VERSION, paired=7, waste=True, restart=True)
        self.success()
        self.assertIn("最後一次排液量待核實", self.h.w.labels())

    def test_no_stop_ambiguity_shortcuts(self):
        self.attach()
        s = self.app.status
        for k, v in (("stopAttempted", False), ("stopAcknowledged", False),
                     ("interruptedMotion", "aspirate"), ("interruptedPort", 2), ("valvePort", 2),
                     ("faultDevice", "valve"), ("pumpTargetUl", 1), ("pumpMotion", 2),
                     ("pumpPositionUl", 4), ("postStopWarning", "moving"), ("powerWarning", "sleep"),
                     ("positionAnomaly", {"raw": 26844}), ("recoveryEventsDamaged", True),
                     ("strokeIndex", False), ("requestedTargetUl", 1), ("primeCount", 1),
                     ("stopRequestedAt", "invalid")):
            self.assertFalse(guidance077.candidate(dict(s, **{k:v})), k)
        for k, v in (("function", 6), ("register", 1), ("register", 27), ("count", 2),
                     ("errorClass", "ProtocolError"), ("noReply", False), ("mayHaveExecuted", True)):
            self.assertFalse(guidance077.candidate(dict(s, faultTransaction=dict(s["faultTransaction"], **{k:v}))), k)
        for k, v in (("samples", 1), ("error", "other"), ("reportedStopped", True),
                     ("pumpMotion", 1), ("pumpMotion", False), ("time", "invalid")):
            self.assertFalse(guidance077.candidate(dict(s, postStopReadback=dict(s["postStopReadback"], **{k:v}))), k)
        self.check_lock()

    def test_bad_poststop_pair_blocks_shortcut(self):
        self.attach(version=VERSION, paired=7)
        s = deepcopy(self.app.status)
        s["postStopPosition"]["readings"][0]["motion"] = 1
        self.assertFalse(guidance077.candidate(s))
        self.check_lock()

    def test_fresh_zero_is_mandatory_and_route_is_fixed(self):
        c = self.attach()
        for unit, values in [(self.t.pump, {3:26844}), (self.t.pump, {3:1}), (self.t.pump, {4:1}),
                             (self.t.pump, {7:2}), (self.t.pump, {8:1}), (self.t.pump, {31:8}),
                             (self.t.valve, {31:1}), (self.t.valve, {1:8, 2:8}),
                             (self.t.valve, {2:8}), (self.t.valve, {29:8})]:
            old = unit.copy()
            unit.update(values)
            c.check()
            self.assertEqual(c.state, "failed")
            self.assertIsNone(c.submit_button)
            self.check_lock()
            unit.update(old)
        c.retry.invoke()
        self.assertEqual(c.state, "ready")
        self.check_lock()

    def test_stale_single_or_extra_frame_during_fresh_probe(self):
        c = self.attach()
        stale = modbus.frame(bytes.fromhex("80 03 02 00 00"))
        for extra in (False, True):
            self.t.rig.filter = lambda p, r, f, rx: ((rx if extra else b"") + stale) if p=="COM4" and r==3 else rx
            c.check()
            self.assertEqual(c.state, "failed")
            self.assertIsNone(c.submit_button)
            self.check_lock()

    def test_changing_port_on_last_runner_round_vetoes_release(self):
        c = self.inspect()
        polls = []
        def drift(p, reg, count):
            if p=="COM5" and reg==1:
                polls.append(count)
                if len(polls)==5:
                    self.t.valve.update({1:8, 2:8})
        self.t.rig.on_read = drift
        c.submit_button.invoke()
        self.assertEqual(polls, [2]*5)
        self.assertEqual(c.state, "failed")
        self.assertFalse(guidance077.eligible(self.app,self.app.status))
        self.check_lock()

    def test_no_click_on_a_changed_archive_or_older_report(self):
        c = self.inspect()
        Path(c.snapshot.report).write_bytes(b"{}")
        c.submit_button.invoke()
        self.assertEqual(c.state, "failed")
        self.reads(3)
        self.check_lock()
        c.retry.invoke()
        self.assertEqual(c.state, "ready")
        p = self.t.runner.record.runs / (self.key+".progress.json")
        raw = p.read_bytes()
        p.write_bytes(b"{}")
        c.submit_button.invoke()
        self.assertEqual(c.state, "failed")
        self.reads(6)
        p.write_bytes(raw)
        self.check_lock()

    def test_no_intervening_manual_epoch(self):
        c = self.inspect()
        (self.t.root / "manual070.epoch").write_bytes(bytes(32))
        c.submit_button.invoke()
        self.assertEqual(c.state, "failed")
        self.reads(3)
        self.check_lock()

    def test_no_permission_reuse_from_old_button(self):
        c = self.inspect()
        old = (c.snapshot, c.action, c._ticket)
        c.check()
        c._activate(*old)
        self.assertEqual(c.state, "ready")
        self.reads(6)
        self.check_lock()

    def test_cancel_and_sleep_on_review(self):
        c = self.inspect()
        self.t.rig.on_read = lambda *args: c.cancel.set()
        c.submit_button.invoke()
        self.assertEqual(c.state, "failed")
        self.check_lock()
        self.t.rig.on_read = None
        with patch.object(review.PowerGuard, "check", side_effect=RuntimeError("suspend")):
            c.retry.invoke()
        self.assertEqual(c.state, "failed")
        self.check_lock()

    def test_no_direct_release_without_explicit_consent(self):
        c = self.inspect()
        cfg, wiring, project, runner, *_ = c.binding
        args = cfg, wiring, self.t.root, runner, NoDelayEvent(), self.app.lang
        options = dict(confirmed=True, physical_stop=True, power_continuous=True, zero_verified=True)
        for key in options:
            with self.assertRaises(ValueError):
                review.review(args,project,c.panel.history,c.snapshot,**dict(options,**{key:False}))
        self.reads(3)
        self.check_lock()

    def test_stale_complete_observation_blocks_confirmation(self):
        c = self.attach()
        with patch.object(review, "monotonic", side_effect=[0., .501]):
            self.v.inspect()
        self.assertEqual(c.state, "failed")
        self.assertIsNone(c.submit_button)
        self.check_lock()

    def test_no_initial_probe_if_unmounted(self):
        self.attach()
        self.app.go("recovery")
        self.v.inspect()
        self.assertEqual(len(self.t.rig.frames), self.before)
        self.check_lock()
