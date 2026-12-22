"""Offline recovery contracts. No Windows ports or existing user state."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import gc
import json
import time
import tkinter as tk

import hardware
import modbus
import pump036
from desktop import model, bench040, recovery040 as recovery
from desktop.widgets import theme, BG


class Decisions(TestCase):
    def test_different_target_is_not_homing(self):
        self.assertEqual(recovery.status(bench040.example("stale")), "stale")
        self.assertEqual(recovery.status(bench040.example("stopped")), "ready")
        self.assertEqual(recovery.status(bench040.example("power")), "power")

    def test_unknown_or_inconsistent_samples_fail_closed(self):
        s = bench040.example("normal")
        for field in ("identity_ok","connected","power_loss","motion","port","target","position","alarm","valve_target"):
            with self.subTest(field=field):
                reading = dict(s)
                del reading[field]
                self.assertNotIn(recovery.status(reading), ("zero","ready","review","stale","power"))
        for item in (True, None, "0", -1, 251):
            self.assertEqual(recovery.status(dict(s, position=item)), "invalid")
        self.assertEqual(recovery.status(dict(s, port=1)), "route")
        self.assertEqual(recovery.status(dict(s, motion=1, power_loss=True)), "moving")
        self.assertEqual(recovery.status(dict(s, alarm=1, power_loss=True)), "alarm")
        self.assertEqual(recovery.status(s, recovery.Interruption("run")), "locked")
        self.assertEqual(recovery.status(s, recovery.Interruption("pump", port=7)), "route")
        self.assertEqual(recovery.status(s, recovery.Interruption("pump", port=2)), "review")
        self.assertEqual(recovery.status(s, capacity=float("nan")), "invalid")

    def test_non_preview_unavailable(self):
        self.assertFalse(recovery.permitted(SimpleNamespace(bench=bench040)))
        self.assertFalse(recovery.permitted(SimpleNamespace(preview=True, bench=None)))


class RecoveryPanel(TestCase):
    def setUp(self):
        gc.collect()
        self.folder = Path(self.enterContext(TemporaryDirectory())) / "MicrowellFlowPreview040"
        self.enterContext(patch.object(hardware, "enumerate_ports"))
        self.enterContext(patch.object(modbus, "_serial_factory"))
        self.enterContext(patch.object(bench040, "_bench", None))
        self.ask = self.enterContext(patch.object(recovery.messagebox, "askyesno", return_value=True))
        bench040.install(self.folder)
        self.root = tk.Tk()
        self.root.geometry("1090x665-0-0")
        self.root.withdraw()
        self.errors = []
        self.root.report_callback_exception = lambda exc, value, tb: self.errors.append(value)
        theme(self.root)
        self.root.configure(bg=BG)
        self.app = SimpleNamespace(root=self.root, status={}, test_log=[], lang="zh", T=lambda zh, en: zh,
                                   path=self.folder / "Desktop" / "workspace.json", preview=True,
                                   bench=bench040, project=model.default_project(), wiring="isolated",
                                   indicate=lambda: None, busy=lambda:False, io=lambda work, done:done(work()),
                                   notify=lambda *a: None)
        self.hw = self.app.project["hardware"]
        bench040.configure(self.hw)
        self.page = recovery.build(self.app, self.root)
        self.marker = self.folder / pump036.PENDING
        self.wait()

    def tearDown(self):
        for task in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.after_cancel(task)
        self.root.destroy()
        self.assertFalse(self.errors)

    def wait(self):
        deadline = time.monotonic() + 4
        while self.page.state == "checking" and time.monotonic() < deadline:
            self.root.update()
            time.sleep(.01)
        self.root.update()
        self.assertNotEqual(self.page.state, "checking", self.errors)
        self.assertFalse(self.errors)

    def consent(self):
        self.assertTrue(self.page.consents)
        self.assertTrue(self.page.primary.instate(("disabled",)))
        for item in self.page.consents:
            item.set(True)
        self.page.arm()
        self.page.primary.invoke()
        self.wait()

    def interrupted(self, standalone=False):
        report = pump036.run(self.hw, "isolated", self.folder, Event(), "zh", standalone=standalone)
        self.assertTrue(report.passed, report.summary)
        stop = Event()
        result = pump036.run(self.hw, "isolated", self.folder, stop, "zh", action="aspirate",
                            volume=100, rate=60, standalone=standalone, confirmed=True, previous=report.check,
                            progress=lambda pos:stop.set())
        self.assertFalse(result.passed)
        self.assertTrue(self.marker.exists())
        self.page.recheck()
        self.wait()
        self.assertEqual(self.page.state, "stale")
        return bench040.snapshot()

    def test_stale_manual_recovery_no_writes(self):
        original = self.interrupted()
        data = self.marker.read_bytes()
        self.page.retry.invoke()
        self.wait()
        self.assertEqual(self.marker.read_bytes(), data)
        self.page.rehearse()
        self.assertEqual(bench040.snapshot(), original)
        self.consent()
        self.assertEqual(self.page.state, "review")
        self.assertEqual(self.marker.read_bytes(), data)
        self.assertEqual(bench040.snapshot()["position"], original["position"])
        self.consent()
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.page.state, "ready")
        self.consent()
        self.assertEqual(self.page.state, "zero")
        self.assertEqual(bench040.snapshot()["writes"], original["writes"])
        self.assertEqual(bench040.snapshot()["port"], original["port"])

    def test_reset_only_after_fresh_review(self):
        original = self.interrupted()
        self.ask.return_value = False
        self.page.reset()
        self.assertEqual(original, bench040.snapshot())
        self.assertTrue(self.marker.exists())
        self.ask.return_value = True
        self.page.reset()
        self.wait()
        self.assertEqual(self.page.state, "zero")
        self.assertFalse(self.marker.exists())
        self.assertTrue(self.app.test_log)

    def test_examples_leave_pending_session_intact(self):
        original = self.interrupted()
        marker = self.marker.read_bytes()
        for key in ("alarm", "identity", "moving", "offline"):
            self.page.select(key)
            self.wait()
            self.assertEqual(self.page.state, key)
            self.assertIsNone(self.page.primary)
        self.page.select("power")
        self.wait()
        self.assertEqual(self.page.state, "power")
        self.assertEqual(len(self.page.consents), 2)
        self.consent()
        self.assertEqual(self.page.state, "zero")
        self.page.select("stale")
        self.wait()
        for expected in ("review", "ready", "zero"):
            self.consent()
            self.assertEqual(self.page.state, expected)
        self.page.select("bench")
        self.wait()
        self.assertEqual(self.page.state, "stale")
        self.assertEqual(bench040.snapshot(), original)
        self.assertEqual(self.marker.read_bytes(), marker)

    def test_reject_changed_profile_and_corrupt_binding(self):
        before = self.interrupted()
        original = json.loads(self.marker.read_bytes())
        original["binding"]["pump"]["hardware_id"] = "other"
        self.marker.write_text(json.dumps(original), encoding="utf8")
        self.page.reset()
        self.assertEqual(self.page.state, "changed")
        self.page.recheck()
        self.wait()
        self.assertEqual(self.page.state, "locked")
        self.page.reset()
        self.assertTrue(self.marker.exists())
        self.assertEqual(before, bench040.snapshot())
        self.app.path = self.folder.parent / "MicrowellFlow" / "Desktop" / "workspace.json"
        self.assertIsNone(recovery.preview_folder(self.app))

    def test_callback_invalidated_on_switch_or_teardown(self):
        self.page.select("offline")
        self.page.select("alarm")
        self.page.select("power")
        self.wait()
        self.assertEqual(self.page.state, "power")
        self.page.recheck()
        self.page.body.destroy()
        time.sleep(.15)
        self.root.update()
        self.assertFalse(self.errors)

    def test_standalone_profile_review(self):
        self.interrupted(standalone=True)
        self.assertTrue(self.page.record.standalone)
        self.consent()
        self.consent()
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.page.state, "ready")

    def test_operator_cannot_open_rehearsal_from_live_application(self):
        import inspect
        from desktop.application import Application
        from desktop.rc_panel import Panel
        self.assertNotIn("bench", inspect.signature(Application).parameters)
        self.assertFalse(hasattr(Panel, "reset"))
        self.assertFalse(hasattr(Panel, "legacy"))
