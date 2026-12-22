"""Full monitor/gate transitions using Tcl recorders and memory-only RTU."""
from unittest import TestCase
from unittest.mock import patch
import json
from zipfile import ZipFile
from desktop import guidance077 as ui, VERSION, quick070, finish080
from test_center074 import SevereCenterRig
from test_settled067 import wash
import bundle077


class GuidedRun(SevereCenterRig,TestCase):
    def mount(self,*,restart=False,extra=False,lang="zh",version=VERSION):
        t=self.t
        if extra:
            t.project['steps'].append(wash())
        t.runner.app_version=version
        self.s=s=self.h.incident(n=5,persistent=True,restart=restart)
        self.key=s['runId']
        self.original=t.runner.record.read(self.key)['summary']
        self.before=len(t.rig.frames)
        self.app=a=self.h.gate(lang)
        self.assertTrue(ui.eligible(a,a.status),a.status.get('postStopReadback'))
        if not restart:
            a.page060('main','run')
            v=a.page.inline
            if not extra and version==VERSION:
                self.assertIsInstance(v,finish080.EndPanel)
                self.assertEqual(len(t.rig.frames),self.before)
                v.recover.invoke()
                v=a.page.inline
        else:
            v=a.page
        self.assertIsInstance(v,ui.Inline)
        self.assertEqual(v.panel.state,'idle')
        self.assertEqual(self.h.w.errors,[])
        self.assertEqual(len(t.rig.frames),self.before)
        return v

    def read(self,**kwargs):
        self.v=v=self.mount(**kwargs)
        pending=[job[1] for job in self.h.w.pending if job[0]=='idle' and job[1].endswith('inspect')]
        self.assertTrue(pending)
        self.h.w.tcl.call(pending[-1])
        c=v.panel.center074
        self.app.callback()
        self.assertEqual((c.state,c.action),('ready','p8'),(self.h.w.errors,self.h.w.labels()))
        self.check_lock()
        before=len(self.t.rig.frames)
        v.inspect()
        self.assertEqual(len(self.t.rig.frames),before)
        return c

    def expect_bundle(self,after):
        path=bundle077.location(self.t.runner.record,self.key)
        with ZipFile(path) as z:
            self.assertIsNone(z.testzip())
            idx=json.loads(z.read('index.json'))
            run=json.loads(z.read("run.json"))
            self.assertTrue(idx['completeCapture'],idx)
            self.assertEqual(idx['expectedDispenses'],1)
            self.assertEqual(run['archiveState'],'incomplete')
            self.assertEqual(run['summary'],self.original)
            self.assertEqual(json.loads(z.read('dispense-000002.json'))['outcome'],'fault')
            if after:
                self.assertEqual(run['recoveryEvents'][-1]['kind'],'recovery_verified')
            else:
                self.assertFalse(run.get('recoveryEvents'))

    def home(self,c):
        self.optical_switch()
        self.h.ask.return_value=True
        c.submit_button.invoke()
        self.check_lock(route=True)
        self.assertEqual(c.action,'home')
        c.submit_button.invoke()
        self.check_lock(route=True,home=True)
        self.assertEqual(c.action,'resolve')
        self.h.ask.assert_called_once()
        c.submit_button.invoke()
        self.app.callback()
        self.check_lock(route=True,home=True,released=True)
        self.assertIsNotNone(self.v.result)
        self.assertEqual(self.app.status['state'],'idle')
        self.assertEqual(self.app.page if self.app.active=='gate' else self.app.page.inline,self.v)
        self.assertTrue(self.v.result.winfo_manager())
        self.assertFalse(self.v.footer.winfo_manager())
        self.assertFalse(self.v.body.winfo_manager())

    def test_on_screen_persistent_with_updated_zip_and_return_to_editor(self):
        c=self.read()
        self.assertTrue(self.v.last)
        self.assertTrue(self.s['diagnosticsReady'])
        self.expect_bundle(False)
        self.home(c)
        self.expect_bundle(True)
        labels=self.h.w.labels()
        for line in ('機台復原完成  100%','最後一次排液量待核實','已無後續步驟','返回流程編輯','已更新本次診斷 ZIP'):
            self.assertIn(line,labels)
        self.v.next.invoke()
        self.assertEqual(self.app.active,'protocol')
        self.check_lock(route=True,home=True,released=True)

    def test_earlier_stroke_never_claims_no_more_actions(self):
        c=self.read(extra=True,lang="en")
        self.assertIs(self.v.last,False)
        self.home(c)
        self.assertNotIn('No later steps',self.h.w.labels())
        self.assertIn('Review remaining actions',self.h.w.labels())

    def test_initial_gate_does_not_skip_machine_check(self):
        c=self.read(restart=True)
        self.home(c)
        self.expect_bundle(True)
        self.assertEqual(self.app.active,'gate')
        self.assertIn('返回機台狀態確認',self.h.w.labels())
        self.v.next.invoke()
        self.assertEqual(self.app.stage060,'check')
        self.check_lock(route=True,home=True,released=True)

    def test_previous_version_075_history_kept(self):
        c=self.read(restart=True,version='0.7.5')
        self.home(c)
        with ZipFile(bundle077.location(self.t.runner.record,self.key)) as z:
            self.assertFalse(json.loads(z.read('index.json'))['completeCapture'])
        self.assertIn('未齊全',self.h.w.labels())

    def test_two_taps_if_p8_immediately_reports_zero(self):
        c=self.read()
        def spontaneous(tx):
            self.t.pump.update({3:0,4:0,8:0})
            return tx
        self.t.rig.write_reply=spontaneous
        c.submit_button.invoke()
        self.check_lock(route=True)
        self.assertEqual(c.action,'p8_zero')
        c.submit_button.invoke()
        self.app.callback()
        self.h.ask.assert_not_called()
        self.check_lock(route=True,released=True)
        self.expect_bundle(True)
        self.assertIsNotNone(self.v.result)

    def test_unmounted_deferred_check_makes_no_device_request(self):
        v=self.mount()
        self.app.go('protocol')
        v.inspect()
        self.assertEqual(len(self.t.rig.frames),self.before)
        self.check_lock()

    def test_guarded_and_advanced_path(self):
        v=self.mount()
        for k,val in (("postStopReadback",{}),("primeCount",1),("faultDevice","valve"),
                      ("stopAcknowledged",False),("positionAnomaly",{}),("stopError","uncertain"),
                      ("requestedTargetUl",1),("storageError","write"),("interruptedMotion","aspirate")):
            self.assertFalse(ui.eligible(self.app,dict(self.s,**{k:val})),k)
        v.advanced.invoke()
        self.assertEqual(self.app.active,'recovery')
        v.inspect()
        self.assertEqual(len(self.t.rig.frames),self.before)
        self.check_lock()
