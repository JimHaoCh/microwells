"""Real application page callbacks with recorded Tcl widgets, simulated RTU and temporary archives."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch
import executor
import outcome080
from desktop import VERSION, finish080, guidance077, history, welcome060, history071, bypass075
from test_center074 import SevereCenterRig
import test_severe075 as waste


class EndScreen(SevereCenterRig,TestCase):
    def build(self,lang="zh"):
        t=self.t
        t.runner.app_version=VERSION
        self.s=s=self.h.incident(n=5,persistent=True)
        self.key=s["runId"]
        self.original=t.runner.record.read(self.key)["summary"]
        self.before=len(t.rig.frames)
        self.app=a=self.h.gate(lang)
        history.add(a,s)
        # The harness creates the startup gate for an interrupted runner
        # before visiting the main page. Its deferred jobs predate this view.
        self.pending_jobs=list(self.h.w.pending)
        a.page060("main","run")
        v=a.page.inline
        self.assertIsInstance(v,finish080.EndPanel)
        self.assertTrue(finish080.sealed(t.runner.record,s))
        self.assertTrue(s["scheduleSaved"])
        self.assertEqual(self.original["scheduleOutcome"],outcome080.ENDED)
        return v

    def untouched(self):
        self.check_lock()
        self.assertEqual(len(self.t.rig.frames),self.before)
        self.assertFalse(self.h.w.errors,self.h.w.errors)
        self.assertEqual(self.t.runner.record.read(self.key)["summary"],self.original)
        self.assertFalse((self.t.runner.record.runs/(self.key+".manifest.json")).exists())

    def test_end_opens_history_without_any_device_read_or_release(self):
        v=self.build()
        with patch.object(guidance077.Inline,"__init__",side_effect=AssertionError("Unexpected inspection")):
            for _ in range(4):
                self.app.callback()
            self.assertTrue(v.box.winfo_manager())
            self.assertIn("實驗排程已結束",self.h.w.labels())
            self.assertIn("最後一次排液量待核實",self.h.w.labels())
            self.assertEqual([j for j in self.pending_jobs if j[0]=="idle" and j[1].endswith("inspect")],
                             [j for j in self.h.w.pending if j[0]=="idle" and j[1].endswith("inspect")])
            with patch.object(history.ttk.Treeview,"selection",return_value=("0",)), \
                 patch.object(history.ttk.Treeview,"get_children",return_value=("0",)):
                v.end.invoke()
                self.assertEqual(self.app.active,"history")
                self.assertIn("排程已結束，末次排液量待核實",self.h.w.labels())
            self.untouched()
            v.review()
            self.assertEqual(self.app.active,"history")
            self.assertEqual(history071.lock_state(self.app),"held")
            self.untouched()

    def test_english_and_exit_no_automatic_home(self):
        v=self.build("en")
        self.assertIn("End experiment",self.h.w.labels())
        self.assertIn("Recover equipment",self.h.w.labels())
        self.h.w.tcl.createcommand("toplevel",self.h.w.make)
        with patch.object(welcome060,"_show"):
            self.assertEqual(welcome060.exit_choice(self.app),"cancel")
        self.assertIn("Close and keep equipment locked",self.h.w.labels())
        self.assertNotIn("Hard Return and close",self.h.w.labels())
        self.untouched()

    def test_end_does_not_authorize_run_after_relaunch(self):
        self.build()
        a=self.app
        with patch.object(welcome060,"exit_choice",return_value="skip"), \
             patch.object(a.root,"destroy"), patch.object(a,"_reset060") as home:
            a.close()
            self.assertTrue(a.finished060)
            home.assert_not_called()
        self.untouched()
        reopened=executor.Runner(storage=self.t.root,app_version=VERSION)
        self.addCleanup(reopened.shutdown)
        s=reopened.snapshot()
        self.assertTrue(s["recoveryRequired"])
        self.assertFalse(outcome080.saved(s))
        self.assertTrue(s["restarted"])
        self.assertEqual(self.key,s["runId"])
        self.assertTrue(reopened.record.interrupted(self.key))
        self.untouched()

    def test_busy_or_stale_end_buttons_cannot_trigger_recovery(self):
        v=self.build()
        for key,value in [("pending",True),("reviewing",True),("dialog060",True),("active","history"),
                          ("status",dict(self.s,runId="another"))]:
            with patch.object(self.app,key,value):
                v.review()
                v.finish()
                self.assertIs(self.app.page.inline,v)
        self.untouched()

    def test_invalid_seal_is_not_a_saved_terminal_screen(self):
        self.build()
        t=self.t
        path=t.runner.record.runs/(self.key+".progress.json")
        path.write_bytes(b"{}")
        self.assertFalse(finish080.sealed(t.runner.record,self.s))
        self.assertEqual(len(t.rig.frames),self.before)
        self.assertTrue(t.runner.record.interrupted(self.key))

    def test_malformed_evidence_and_earlier_cycle_not_terminal(self):
        self.build()
        base=self.s["projectSnapshot"]
        for name,value in (("autoP8HomeUnconfirmed",True),("recoveryEventsDamaged",True),
                           ("stopError","missing"),("storageError","disk"),("level2Review",{}),
                           ("level2Review",{"anomaly":{"strokeIndex":2}}),
                           ("error","Timeout"),("state","stopped"),("postStopWarning","alarm"),
                           ("interruptedMotion","aspirate"),("stepFraction",1.0)):
            s=dict(self.s,**{name:value})
            self.assertEqual(outcome080.classify(base,s),outcome080.ENDED if name=="stepFraction" else None,name)
        for k, val in (("strokeIndex",4),("motion",0),("sampleAt","old")):
            s=deepcopy(self.s)
            s["positionAnomaly"]["p1Endpoint"][k]=val
            self.assertIsNone(outcome080.classify(base,s))
        self.untouched()


class Migration(TestCase):
    def test_0714_p8_arrival_is_recognised_without_a_second_valve_write(self):
        t=waste.SevereWasteRecovery()
        self.addCleanup(t.doCleanups)
        r=t.initial(version="0.7.14")
        with patch.object(bypass075,"_event",wraps=bypass075._event) as ev:
            def previous(*args,**kwargs):
                if len(args)<6:
                    kwargs["version"]="0.7.14"
                return ev._mock_wraps(*args,**kwargs)
            ev.side_effect=previous
            t.route(r)
        t.restart()
        self.assertTrue(t.at_waste().routed)
        t.check(waste.P8)


class VerifiedEnd(SevereCenterRig, TestCase):
    def test_end_and_close_completed_run_without_another_command(self):
        t=self.t
        t.runner.app_version=VERSION
        t.rig.on_read=None
        t.rig.filter=lambda *args:args[-1]
        s=t.execute(state="completed")
        self.assertEqual(s["archiveState"],"complete")
        self.assertEqual(outcome080.classify(s["projectSnapshot"],s),"completed")
        before=list(t.rig.frames)
        a=self.h.gate()
        history.add(a,s)
        a.page060("main","run")
        self.assertEqual(a.page.current_action["text"],"結束實驗")
        self.assertIn("100%",a.page.percent_label["text"])
        with patch.object(history.ttk.Treeview,"selection",return_value=("0",)), \
             patch.object(history.ttk.Treeview,"get_children",return_value=("0",)):
            a.page.current_action.invoke()
        self.assertEqual(a.active,"history")
        self.assertEqual(a.live()["state"],"idle")
        self.assertEqual(t.runner.snapshot()["state"],"completed")
        self.h.w.tcl.createcommand("toplevel",self.h.w.make)
        with patch.object(welcome060,"_show"):
            self.assertEqual(welcome060.exit_choice(a,True),"cancel")
        self.assertIn("直接關閉，不再復位",self.h.w.labels())
        self.assertIn("強制復位並關閉",self.h.w.labels())
        self.assertFalse(self.h.w.errors,self.h.w.errors)
        self.assertEqual(before,t.rig.frames)
