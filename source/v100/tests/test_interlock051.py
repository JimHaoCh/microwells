"""Service markers interlock other workflows without disabling operator STOP.

All I/O uses a private temporary directory and in-memory serial transport.
"""
from copy import deepcopy
import json
from pathlib import Path
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import executor
import hardware
import manual034
import modbus
import pump036
import service_guard
from desktop import application, devices, rc_recover, shell040
import test_auto036 as auto
from test_manual034 import NoDelayEvent

class RecoveryLock(unittest.TestCase):
    # Reuse the in-memory device setup without duplicating the runner suite.
    advance = auto.LinkedFlow.advance

    def setUp(self):
        auto.LinkedFlow.setUp(self)
        self.root = self.root / "MicrowellFlow"
        self.root.mkdir()
        self.runner = executor.Runner(storage=self.root)
        self.marker = self.root / service_guard.PENDING
        self.cancel = NoDelayEvent()
        self.app = SimpleNamespace(path=self.root/"Desktop"/"workspace.json", status={})
        self.args = self.cfg, "isolated", self.root, self.cancel, "en"

    tearDown = auto.LinkedFlow.tearDown

    def latch(self, action="home"):
        raw = json.dumps({"action":action,"binding":self.cfg["usbPairing"]}).encode()
        self.marker.write_bytes(raw)
        return raw

    def test_locked_files_links_unreadable_paths_but_missing_workspace_ok(self):
        self.assertFalse(service_guard.pending(self.root))
        self.assertFalse(service_guard.pending(self.root/"new"))
        self.marker.mkdir()
        self.assertTrue(service_guard.pending(self.root))
        self.marker.rmdir()
        self.marker.touch()
        self.assertTrue(service_guard.pending(self.root))
        self.assertTrue(service_guard.pending(self.marker))
        self.marker.unlink()
        with patch.object(Path,"lstat",side_effect=PermissionError):
            self.assertTrue(service_guard.pending(self.root))
        self.assertTrue(service_guard.pending(None))

    def test_dangling_link_is_a_latch(self):
        try:
            self.marker.symlink_to(self.root/"missing")
        except OSError:
            self.skipTest("Links not supported on this host.")
        self.assertTrue(service_guard.pending(self.root))
        with self.assertRaises(ValueError):
            devices.stop_binding(self.app,self.cfg)

    def test_pending_alone_blocks_launch_after_restart_before_any_transport(self):
        raw = self.latch()
        self.assertTrue(shell040.unresolved(self.app))
        self.runner = executor.Runner(storage=self.root)
        with self.assertRaisesRegex(executor.ExecutionError, "Check & recovery"):
            self.runner.start(self.project, self.acks, x1_check=self.check)
        self.assertIsNone(self.runner.thread)
        self.assertFalse(self.rig.frames)
        self.assertEqual(self.marker.read_bytes(),raw)

    def test_worker_rechecks_after_acquiring_workspace_lock(self):
        acquire = self.runner._acquire
        def race():
            acquire()
            self.latch()
        with patch.object(self.runner, "_acquire", race):
            self.runner.start(self.project, self.acks, x1_check=self.check)
            self.runner.thread.join(4)
        self.assertFalse(self.rig.frames)
        self.assertEqual(self.runner.snapshot()["error"], service_guard.REVIEW)
        self.assertFalse(self.runner.record.marker.exists())
        self.assertTrue(self.marker.exists())

    def test_read_only_recovery_still_available_but_old_readings_cannot_move(self):
        self.pump.update({3:30,4:30})
        args=self.cfg, "isolated", self.root, self.runner, self.cancel, "en"
        snapshot=rc_recover.inspect(*args)
        self.assertTrue(snapshot.can_drain)
        self.latch()
        fresh=rc_recover.inspect(*args)
        self.assertEqual((fresh.position,fresh.target,fresh.port),(30,30,8))
        try:
            result=rc_recover.drain(*args,snapshot,confirmed=True,isolated=True,
                                   zero_known=True,allow_x1=True)
        except ValueError:
            pass
        else:
            self.assertFalse(result.passed)
        self.assertTrue(self.marker.exists())
        self.assertFalse(self.rig.writes)

    def test_pump_and_valve_including_standalone_cannot_bypass_latch(self):
        previous = pump036.run(*self.args).check
        alone = pump036.run(*self.args,standalone=True).check
        self.assertTrue(previous and alone)
        self.rig.frames.clear()
        self.latch("empty")
        for standalone,check in ((False,previous),(True,alone)):
            r = pump036.run(*self.args,action="aspirate",volume=12,rate=60,confirmed=True,
                            standalone=standalone, previous=check)
            self.assertFalse(r.passed or r.sent)
            self.assertEqual(r.summary,service_guard.REVIEW)
        v=manual034.run(*self.args, target=7,previous=self.check,confirmed=True,allow_one=True)
        self.assertFalse(v.passed or v.sent)
        self.assertEqual(v.summary, service_guard.REVIEW)
        self.assertFalse(self.rig.frames)

    def test_pending_review_cannot_clear_other_markers(self):
        self.latch()
        for name in (manual034.PENDING,pump036.PENDING):
            path=self.root/name
            path.write_bytes(b"{}")
            for verify in (pump036.run,manual034.run):
                result=verify(*self.args,review=True)
                self.assertFalse(result.passed)
                self.assertEqual(result.summary,service_guard.REVIEW)
            self.assertEqual(path.read_bytes(), b"{}")
        self.assertFalse(self.rig.frames)

    def test_restart_recover_cannot_close_automatic_latch(self):
        self.runner.record.marker.write_bytes(b"interrupted")
        self.latch()
        self.runner=executor.Runner(storage=self.root)
        with self.assertRaisesRegex(executor.ExecutionError,"Check & recovery"):
            self.runner.recover(self.cfg,"isolated",True)
        self.assertTrue(self.runner.snapshot()["recoveryRequired"])
        self.assertEqual(self.runner.record.marker.read_bytes(), b"interrupted")
        self.assertFalse(self.rig.frames)

    def test_manual_stop_uses_original_binding_even_for_idle_service(self):
        self.latch("empty")
        cfg=deepcopy(self.cfg)
        binding=cfg.pop("usbPairing")
        self.assertEqual(devices.stop_binding(self.app,cfg), binding)
        hardware.stop_pump(**cfg["pump"], usb_pairing=devices.stop_binding(self.app,cfg))
        self.assertEqual(self.rig.writes,[("COM4",modbus.write_request(128,8,0))])
        cfg["pump"]["port"]="COM6"
        with self.assertRaises(ValueError):
            devices.stop_binding(self.app,cfg)
        self.assertTrue(self.marker.exists())

    def test_homing_f12_cancels_monitor_only(self):
        app=application.Application.__new__(application.Application)
        app.lang="zh"
        app.homing051=True
        app.pump_active=app.hardware_live=app.reviewing=False
        app.pending=True
        app.indicator=Mock()
        app.edits={}
        app.stop_btn=Mock()
        app.notify=Mock()
        app.test_cancel=Event()
        with patch.object(application.shell040,"update"), patch.object(hardware,"stop_pump") as stop:
            app.indicate()
            self.assertIn("取消監看",app.stop_btn.configure.call_args.kwargs["text"])
            app.stop()
            self.assertTrue(app.test_cancel.is_set())
            self.assertIn("無法用 F12 停止",app.notify.call_args.args[0])
            stop.assert_not_called()
        self.assertFalse(self.rig.frames)

    def test_interlock_appearing_in_last_transport_gap_blocks_valve(self):
        def latch_if_armed(_):
            if (self.root / manual034.PENDING).exists():
                self.latch()
        with patch.object(modbus.time, "sleep", latch_if_armed):
            result=manual034.run(*self.args,target=1,previous=self.check,
                                 confirmed=True,allow_one=True)
        self.assertFalse(result.sent or result.passed)
        self.assertTrue(self.marker.exists())
        self.assertFalse(self.rig.writes)

    def test_interlock_appearing_in_last_transport_gap_blocks_pump(self):
        previous=pump036.run(*self.args).check
        def latch_if_armed(_):
            if (self.root / pump036.PENDING).exists():
                self.latch()
        with patch.object(modbus.time,"sleep",latch_if_armed):
            result=pump036.run(*self.args,action="aspirate",volume=1,rate=60,
                               confirmed=True,previous=previous)
        self.assertFalse(result.sent or result.passed)
        self.assertTrue(self.marker.exists())
        self.assertFalse(self.rig.writes)

    def test_pending_alone_opens_review_without_accessing_devices(self):
        root=Mock()
        root.winfo_screenwidth.return_value=1200
        root.winfo_screenheight.return_value=860
        self.latch()
        with patch.object(application,"theme"), patch.object(application.Application,"shell"), \
                patch.object(application.Application,"refresh"), patch.object(self.runner,"start") as start:
            app=application.Application(root,self.root,self.runner)
            self.assertEqual(app.active,"gate")
            app.go=Mock()
            app.io=Mock()
            app.start(self.project)
            app.go.assert_called_once_with("recovery")
            app.io.assert_not_called()
            start.assert_not_called()
        self.assertFalse(self.rig.frames)
