"""1.0.0 hardware-only entry point. All runners, ports and dialogs are mocks."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import hardware
import modbus
import run_record
from desktop import __main__ as startup, VERSION, application, migration, rc_start


class StartupTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.ports = self.enterContext(patch.object(hardware, "enumerate_ports", side_effect=AssertionError("unexpected scan")))
        self.serial = self.enterContext(patch.object(modbus, "_serial_factory", side_effect=AssertionError("unexpected port")))
        self.box = self.enterContext(patch.object(startup, "report_problem"))

    def tearDown(self):
        self.ports.assert_not_called()
        self.serial.assert_not_called()

    def test_cli_rejects_retired_switches_before_lock_or_workspace(self):
        with patch.object(startup, "unique") as unique, patch.object(startup, "run") as run:
            for args in (["--smoke","report.json"], ["--check-hardware-stack","file.json"], ["--hold"], ["--offline"], ["?"]):
                with self.subTest(args=args), patch.object(sys,"argv",["desktop",*args]):
                    self.assertEqual(startup.main(), 2)
            unique.assert_not_called()
            run.assert_not_called()
        self.assertFalse(hasattr(rc_start,"choose"))
        for method in ("simulate", "simulated", "pause", "_finish_sim"):
            self.assertFalse(hasattr(application.Application, method))

    def test_mutex_interoperates_with_previous_versions(self):
        with patch.object(startup,"unique",side_effect=[True,False]) as unique, patch.object(startup,"run") as run, patch.object(sys,"argv",["desktop"]):
            self.assertEqual(startup.main(),2)
            self.assertEqual([a.args[0] for a in unique.call_args_list],
                             ["MicrowellFlow.Controller.021","MicrowellFlow.Preview.040"])
            run.assert_not_called()
        self.box.assert_called_once()

    def test_workspace_keeps_pending_files_and_blocks_virtual_marker(self):
        path = self.base / "MicrowellFlow"
        path.mkdir()
        target = path / "manual-pump.pending"
        target.write_bytes(b"locked")
        self.assertEqual(rc_start.resolve_workspace(self.base),path)
        (path / "bench040-offline.json").write_text("{}")
        with self.assertRaises(RuntimeError):
            rc_start.resolve_workspace(self.base)
        self.assertEqual(target.read_bytes(),b"locked")

    def test_launches_directly_without_driver_or_mode_dialog_side_effects(self):
        self.assertEqual(VERSION,"1.0.0")
        root=Mock()
        root.winfo_screenwidth.return_value=1280
        root.winfo_screenheight.return_value=900
        state=self.base/"MicrowellFlow"
        with patch.object(startup, "unique", return_value=True), patch.object(sys,"argv",["desktop"]), \
                patch.object(run_record,"state_directory",return_value=state), \
                patch.object(rc_start, "check_driver") as driver, patch("tkinter.Tk",return_value=root), \
                patch("executor.Runner") as runner, patch.object(application,"Application") as app:
            self.assertEqual(startup.main(),0)
            driver.assert_called_once_with()
            runner.assert_called_once_with(storage=state,app_version="1.0.0")
            app.assert_called_once_with(root,state,runner.return_value)
            root.mainloop.assert_called_once_with()
            runner.return_value.start.assert_not_called()
            self.box.assert_not_called()

    def test_first_refresh_is_passive_even_with_pending_record(self):
        root=Mock()
        root.winfo_screenwidth.return_value=1280
        root.winfo_screenheight.return_value=900
        state=self.base/"MicrowellFlow"
        state.mkdir()
        (state/"manual-pump.pending").write_bytes(b"locked")
        runner=Mock()
        runner.snapshot.return_value={"state":"idle","recoveryRequired":False}
        opened=[]
        with patch.object(application,"theme"), patch.object(application.Application,"shell"), \
                patch.object(application.Application,"refresh",lambda app:opened.append((app.active,app.starting))):
            app=application.Application(root,state,runner)
        self.assertEqual(opened,[("gate",True)])
        self.assertFalse(app.starting or app.preview or app.sim)
        runner.start.assert_not_called()

    def test_callback_failure_preserves_shutdown_protection(self):
        root=Mock()
        root.winfo_screenwidth.return_value=1280
        root.winfo_screenheight.return_value=900
        with patch.object(rc_start, "check_driver"), patch("executor.Runner") as runner, \
                patch.object(application,"Application") as app:
            runner.return_value.snapshot.return_value={"state":"running"}
            with patch("tkinter.Tk",return_value=root):
                startup.run(self.base)
            root.report_callback_exception(RuntimeError,RuntimeError("test only"),None)
            app.return_value.test_cancel.set.assert_called_once_with()
            runner.return_value.stop.assert_called_once_with()
            self.box.assert_called_once()
            self.assertIn("test only",(self.base/"MicrowellFlow/desktop-error.txt").read_text("utf8"))

    def test_simulation_import_never_relabels_history(self):
        app=SimpleNamespace(T=lambda zh,en:zh, notify=Mock(), persist=Mock(),data={"history":[{"id":"s","mode":"simulation"}]})
        for kind in ("microwell-desktop-history","microwell-browser-history","microwell-simulation-log"):
            self.assertTrue(migration.import_extra(app,{"format":kind,"version":1,"record":{"mode":"simulation"}}))
        app.persist.assert_not_called()
        self.assertEqual(app.data,{"history":[{"id":"s","mode":"simulation"}]})

    def test_unsupported_rate_blocked_before_io_and_before_review(self):
        app = application.Application.__new__(application.Application)
        app.stage060 = "main"  # Rate validation runs in the editor after the mandatory handover.
        app.path = self.base / "Desktop" / "workspace.json"
        app.runner = Mock()
        app.lang = "zh"
        app.wiring = "isolated"
        app.runner.snapshot.return_value = {"state": "idle"}
        app.allowed = Mock(return_value=True)
        app.error = Mock()
        app.io = Mock()
        p=application.model.default_project()
        p["steps"][0]["flowUlMin"]=10
        with patch.object(application.monitor,"review", side_effect=AssertionError("Unexpected review")) as review:
            app.start(p)
            app._review_start(p,{})
            review.assert_not_called()
        app.io.assert_not_called()
        app.runner.start.assert_not_called()
        self.assertEqual(app.error.call_count,2)
        for call in app.error.call_args_list:
            self.assertIn("60",str(call.args[0]))
            self.assertIn("120",str(call.args[0]))
        self.assertEqual(p["steps"][0]["flowUlMin"],10)

    def test_recovery_does_not_queue_reads_at_launch(self):
        from desktop import rc_panel
        app=SimpleNamespace(T=lambda zh,en:zh, path=self.base/"Desktop"/"workspace.json",
                            root=Mock(), starting=True, status={"recoveryRequired":True},
                            preview=False, on_tick=Mock())
        with patch.object(rc_panel.tk,"Frame"), patch.object(rc_panel,"row"), \
                patch.object(rc_panel,"button"), patch.object(rc_panel,"label"), \
                patch.object(rc_panel.Panel,"paint"):
            rc_panel.Panel(app,Mock())
            app.root.after_idle.assert_not_called()
            app.status={}
            (self.base/"manual-pump.pending").write_bytes(b"locked")
            rc_panel.Panel(app,Mock())
            app.root.after_idle.assert_not_called()

    def test_hardware_history_can_still_be_imported(self):
        app=SimpleNamespace(T=lambda zh,en:zh,notify=Mock(),busy=Mock(return_value=False),
                            persist=Mock(return_value=True),go=Mock(),root=Mock(),data={})
        item=dict(id="00000000-0000-4000-8000-000000000050", mode="hardware", task="protocol",
                  name="Old recipe",at="2000-01-01T00:00:00+00:00",steps=3, truncated=False,status="fault",
                  events=[{"message":"Pulse cycle completed","pulseIndex":5,"seconds":95.9}])
        data={"format":"microwell-desktop-history","version":1,"record":item}
        with patch.object(migration.messagebox,"askyesno",return_value=True):
            self.assertTrue(migration.import_extra(app,data))
        app.persist.assert_called_once_with()
        self.assertEqual(app.data["legacyHistory"][0]["archiveState"],"unverified")
        self.assertEqual(app.data["legacyHistory"][0]["events"][0]["pulseIndex"],5)
        app.go.assert_called_once_with("history")

    def test_rehearsal_envelopes_cannot_be_reclassified_as_hardware(self):
        app=SimpleNamespace(T=lambda zh,en:zh, notify=Mock(),data={})
        item=dict(mode="hardware")
        marked=dict(item,offlinePreview=True)
        for wrapper in [dict(format="microwell-desktop-history",record=item,offlinePreview=True),
                        dict(format="microwell-browser-history",record=marked),
                        dict(format="microwell-acceptance",records=[item],offlinePreview=True),
                        dict(format="microwell-acceptance",records=[item,marked])]:
            with self.subTest(record=wrapper):
                app.notify.reset_mock()
                self.assertTrue(migration.import_extra(app,dict(wrapper,version=1)))
                app.notify.assert_called_once()
                self.assertEqual(app.data,{})

    def test_hardware_result_labels_are_distinct(self):
        from desktop import history
        self.assertEqual(history.status_labels(lambda a,b:a),
                         dict(stopped="已停止",fault="異常",unknown="待查",completed="已完成",interrupted="已中斷"))
