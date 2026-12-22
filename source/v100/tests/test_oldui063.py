"""Display-only 0.6.2 and 0.6.3 interrupted plunger readings. No COM I/O."""
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from desktop import application, flowstate, history, position063, rc_recover
import test_headless050 as view
import test_pump036 as pump

def words(current=26844,target=0,legacy=False):
    s = dict(state="fault", valvePort=1, pumpPositionUl=current, pumpTargetUl=target,
             interruptedMotion="dispense", interruptedPort=1, stepId="five", strokeIndex=6,
             recoveryRequired=True, stopAcknowledged=True)
    if not legacy:
        s.update(pumpPositionUl=0,pumpTargetUl=0,
                 positionAnomaly=dict(raw=current, targetRaw=target, capacityUl=250, lastValidUl=0,
                                      stepId="five", strokeIndex=6,movingAtTargetSamples=5))
    return s

zh = lambda z,e:z
en = lambda z,e:e

class HistoricalPosition(TestCase):
    def test_archive_summary_does_not_change_source_or_count_raw_as_fluids(self):
        for old in (False,True):
            previous=dict(archiveState="incomplete",projectSnapshot={},summary=dict(words(legacy=old),formalVolumeUl=199))
            before=deepcopy(previous)
            row=history._verified(previous)
            self.assertEqual(row["formal"],199)
            self.assertEqual(row["status"],"fault")
            self.assertIn("原始值 26844",position063.short_notice(row,zh))
            self.assertEqual(before,previous)
            self.assertNotIn("pumpPositionUl",row)
            history._apply_check(row,(dict(status="fault"),None,None))
            self.assertFalse(position063.anomaly(row))

    def test_non_volume_words_legacy_new_and_mixed(self):
        for old in (False,True):
            for pair in ((26844,0),(0,26844),(26844,65535)):
                s=words(*pair,legacy=old)
                for T in (zh,en):
                    result=position063.short_notice(s,T)
                    self.assertIn("26844",result)
                    self.assertNotIn("µL",result)
                    self.assertNotIn("26844",position063.short_notice(s,T,compact=True))
                self.assertEqual(position063.anomaly(s)["movingAtTargetSamples"],None if old else 5)
                self.assertEqual(position063.anomaly(s)["lastValidUl"],None if old else 0)
        for pos in (0,1,119,120,250,None):
            self.assertIsNone(position063.anomaly(dict(pumpPositionUl=pos,pumpTargetUl=0)))

    def test_stale_anomaly_cannot_replace_current_or_hide_invalid_current_word(self):
        for changes in ({"stepId":"other"},{"strokeIndex":7},{"strokeIndex":6.}):
            s=dict(words(),**changes)
            self.assertFalse(position063.anomaly(s))
            self.assertIn("300",position063.short_notice(dict(s,pumpTargetUl=300),zh))
            self.assertNotIn("26844",position063.short_notice(dict(s,pumpTargetUl=300),zh))
        for bad in (-1,True,float('nan'),"26844 µL",[],65536):
            self.assertNotIn("µL",position063.short_notice(dict(pumpPositionUl=bad),en))
            s=words()
            s["positionAnomaly"].update(movingAtTargetSamples=bad if bad!=65536 else 2000000)
            self.assertIsNone(position063.anomaly(s)["movingAtTargetSamples"])

    def test_no_flow_arrow_or_stale_fill_for_malformed_sample(self):
        s=dict(words(),state="running",motion="dispense",motionPort=1,recoveryRequired=False,
               pumpAgeSeconds=0,valveAgeSeconds=0)
        self.assertEqual(flowstate.frame(s),flowstate.Frame("unconfirmed"))

    def test_single_pump_read_shows_raw_values_and_stays_blocked(self):
        t=pump.PumpStroke()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.addCleanup(t.tearDown)
        for lang in ("zh","en"):
            for pair in ((26844,0),(0,26844)):
                t.pump.update({3:pair[0],4:pair[1]})
                out=t.call(lang=lang)
                t.blocked(out)
                self.assertIn("26844",out.summary)
                self.assertNotIn("µL",out.summary)

    def test_shared_recovery_diagnostic_never_labels_raw_word_as_volume(self):
        for pair in ((26844,0),(0,26844)):
            log=[]
            d=SimpleNamespace(state=lambda what:pair if what=="pump" else (1,1),
                              _identity=dict(pump=(),valve=()),pump_motion=1,pump_speed=1)
            result=rc_recover._shared_sample(d,SimpleNamespace(log=log.append,tr=en))
            self.assertEqual(result[3:5],pair)
            self.assertIn("26844",log[0])
            self.assertNotIn("µL",log[0])

class HistoricalViews(TestCase):
    setUp=view.HardwareViews.setUp
    tearDown=view.HardwareViews.tearDown

    def _application(self,old):
        self.runner.status.update(words(legacy=old))
        with patch.object(application.Application,"io",side_effect=AssertionError("unexpected I/O")):
            app=application.Application(self.widgets.root,self.root_dir,self.runner)
        self.assertEqual(app.active,"gate")
        return app

    def _check(self,old):
        app=self._application(old)
        for lang in ("zh","en"):
            app.set_lang(lang)
            for page in ("gate","setup","recovery"):
                if page=="gate":
                    app.back060()
                else:
                    app.go(page)
                text=self.widgets.labels()
                self.assertIn(app.T("原始值 26844","raw 26844"),text, page)
                self.assertNotIn("26844 µL",text)
                self.assertTrue(app.status["recoveryRequired"])
            self.assertIsNone(app.page.reading)
            app.back060()
            self.assertTrue(app.continue_button060.instate(("disabled",)))

    def test_legacy_warning_passive_on_gate_setup_recovery(self):
        self._check(True)

    def test_latest_warning_passive_on_gate_setup_recovery(self):
        self._check(False)

    def test_summary_strip_uses_fresh_reading_after_anomaly(self):
        a=self._application(False)
        a.strip060=application.tk.Label(a.root,text="")
        a.active="run"
        a.just_reset060=True
        a.hardware_live=True
        a.update_strip060()
        self.assertNotIn("0 µL",a.strip060.cget("text"))
        self.assertIn("超出量程",a.strip060.cget("text"))
        a.hardware_live=False
        a.update_strip060()
        self.assertIn("中斷紀錄",a.strip060.cget("text"))
        self.assertNotIn("0 µL",a.strip060.cget("text"))
        a.reading060=dict(position=0,port=1)
        a.update_strip060()
        self.assertIn("P1",a.strip060.cget("text"))
        self.assertIn("0 µL",a.strip060.cget("text"))
