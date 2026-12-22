"""Offline Tcl exercise of V0.7.0 stroke decisions, draft adoption and repeat warnings.

Uses the production runner with memory-backed serial devices and a Tcl command
recorder instead of a window server. No widget layout or real display is assumed.
"""
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import test_zero064 as sim
from test_settled067 import wash
from test_headless050 import WidgetRecorder
from desktop import plan070 as panel


class ReviewUI(TestCase):
    def setUp(self):
        self.case = sim.ZeroProof()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.t = self.case.t
        self.t.runner.app_version = '0.7.0'
        self.w = w = WidgetRecorder()
        self.addCleanup(w.root.destroy)
        w.tcl.createcommand("toplevel", w.make)
        w.tcl.createcommand("grab", lambda *a:"")
        self.ask = self.enterContext(patch.object(panel.messagebox, "askyesno", return_value=False))

    def fault(self, *, released=True, chip=False, last=False):
        t,case = self.t,self.case
        t.project['steps']=[wash(cycles=1 if last else 2,chip=chip)]
        if not last:
            t.project['steps'].append(dict(id='w',type='wait',durationSec=60,label='settle'))
        case.prev=[(1,0,2,1),(0,0,2,1),(0,0,2,1)]
        case.bad=(26844,0,2,1)
        case.stop_sample=(0,0,2,0)
        self.rid=case.run_stroke(writes=False)['runId']
        t.rig.on_read=lambda *a:None
        self.rec=t.runner.record
        self.decision=self.rec.runs/(self.rid+'.review070.json')
        if released:
            t.runner.recover(t.cfg,'isolated',True,allow_x1=True)
        self.frames=list(t.rig.frames)
        self.app=SimpleNamespace(root=self.w.root,path=t.root/'Desktop'/'workspace.json',
            runner=t.runner, project=deepcopy(t.project), wiring='isolated', status=t.runner.snapshot(),
            user060='Reviewer',stage060='main',active='history', preview=False,
            T=lambda zh,en:en,busy=Mock(return_value=False), commit=Mock(return_value=True),
            refresh=Mock(), notify=Mock(), error=Mock(), page060=Mock(), start=Mock(), io=Mock())
        self.app.project['hardware'].pop('usbPairing',None)
        self.view=panel.progress.inspect(self.rec,self.rid)
        return self.app

    def tearDown(self):
        self.assertFalse(self.w.errors, self.w.errors)
        if hasattr(self,'app'):
            self.app.start.assert_not_called()
            self.app.io.assert_not_called()
            self.assertEqual(self.frames,self.t.rig.frames)

    def click(self,title):
        buttons=[p for p,v in self.w.options.items() if v.get('-text')==title and v.get('-command')]
        self.assertEqual(len(buttons),1,self.w.labels())
        self.w.tcl.call(buttons[0],"invoke")
        self.assertFalse(self.w.errors,self.w.errors)

    def test_detail_while_locked_is_read_only(self):
        app=self.fault(released=False)
        self.assertTrue(panel.offer(app))
        panel.open_review(app)
        app.error.assert_not_called()
        self.assertIn('View only',self.w.labels())
        self.assertNotIn('Review waste discharge',self.w.labels())
        rows=list(panel._display(self.view,app.T))
        self.assertEqual([r[-1] for r in rows],['Verified','Unverified']+['Not started']*3)
        self.assertEqual(rows[1][3:6],('P8','250','—'))
        self.assertEqual(rows[0][5],'250')
        self.assertEqual(rows[-1][4],'60 s')
        self.click("Close")
        self.assertTrue(self.rec.marker.exists())
        self.assertFalse(self.decision.exists())
        self.ask.assert_not_called()
        app.commit.assert_not_called()

    def test_chip_default_no_and_accept_require_separate_decision(self):
        app=self.fault(chip=True)
        app.T=lambda zh,en:zh
        panel.open_review(app,self.rid)
        self.assertIn('P1',self.w.labels())
        self.click('確認晶片輸送結果')
        self.assertEqual(self.ask.call_args.kwargs['default'],'no')
        self.assertIn('獨立確認',self.ask.call_args.args[1])
        self.assertFalse(self.decision.exists())
        app.commit.assert_not_called()
        self.ask.return_value=True
        self.click('確認晶片輸送結果')
        app.error.assert_not_called()
        self.assertEqual(json.loads(self.decision.read_bytes())['decision']['outcome'],'chip_delivery')
        app.commit.assert_called_once()
        app.refresh.assert_called_once()
        self.assertEqual(app.active,'protocol')

    def test_accept_waste_only_remaining_cycles_and_backup(self):
        app=self.fault()
        before=deepcopy(app.project)
        panel.open_review(app)
        self.ask.return_value=True
        self.click("Review waste discharge")
        app.error.assert_not_called()
        app.commit.assert_called_once()
        self.assertTrue(app.commit.call_args.kwargs['reset'])
        p=app.commit.call_args.args[0]
        self.assertEqual([s["type"] for s in p["steps"]],["wash","wait"])
        self.assertEqual(p["steps"][0]["cycles"],1)
        self.assertNotIn('usbPairing',p['hardware'])
        self.assertEqual(p['experiment']['operator'],'Reviewer')
        self.assertFalse(app.checked_zero060 or app.just_reset060 or app.reading060 or app.resume_offer060)
        backups=list((app.path.parent/'SavedDrafts').glob('*.json'))
        self.assertEqual(len(backups),1)
        self.assertEqual(json.loads(backups[0].read_bytes())['steps'],before['steps'])
        decision=json.loads(self.decision.read_bytes())['decision']
        self.assertEqual(decision['operator'],'Reviewer')
        self.assertEqual(decision['outcome'],'waste_discharge')
        self.assertEqual(decision['measurement'],'unconfirmed_by_software')
        self.assertEqual(self.t.runner.archive(self.rid)['archiveState'],'incomplete')

    def test_last_stroke_never_commits_empty_workflow(self):
        app=self.fault(last=True)
        self.ask.return_value=True
        panel.open_review(app)
        self.click("Review waste discharge")
        app.error.assert_not_called()
        app.commit.assert_not_called()
        self.assertTrue(self.decision.exists())
        self.assertIn('No steps remain',app.notify.call_args.args[0])
        panel.open_review(app)
        self.assertNotIn('Load reviewed draft',self.w.labels())
        self.click('Close')

    def test_save_failure_reuses_decision_at_machine_check(self):
        app=self.fault()
        app.stage060='check'
        app.commit.return_value=False
        self.ask.return_value=True
        panel.open_review(app)
        self.click("Review waste discharge")
        app.error.assert_called_once()
        app.page060.assert_not_called()
        proof=self.decision.read_bytes()
        app.commit.return_value=True
        panel.open_review(app)
        self.click("Load reviewed draft")
        self.assertEqual(self.decision.read_bytes(),proof)
        app.page060.assert_called_once_with('check','gate')
        app.refresh.assert_not_called()

    def test_stale_view_after_consent_cannot_commit(self):
        app=self.fault()
        panel.open_review(app)
        app.project['steps'][-1]['durationSec']=77
        self.ask.return_value=True
        self.click("Review waste discharge")
        app.error.assert_called_once()
        app.commit.assert_not_called()
        self.assertFalse(self.decision.exists())

    def test_repeat_warning_preserves_project_and_respects_no(self):
        app=self.fault()
        p=deepcopy(app.project)
        p['experiment']['operator']='Other'
        saved=deepcopy(p)
        self.assertFalse(panel.confirm_repeat(app,p))
        self.assertEqual(self.ask.call_args.kwargs['default'],'no')
        self.assertEqual(p,saved)
        self.ask.return_value=True
        self.assertTrue(panel.confirm_repeat(app,p))
        self.ask.reset_mock()
        p['steps'][0]['cycles']=1
        self.assertTrue(panel.confirm_repeat(app,p))
        self.ask.assert_not_called()

    def test_busy_or_locked_cannot_adopt_approved_looking_plan(self):
        app=self.fault()
        for stage,busy,locked in [('main',True,False),('main',False,True),('names',False,False)]:
            app.stage060=stage
            app.busy.return_value=busy
            app.status['recoveryRequired']=locked
            with self.assertRaises(ValueError):
                panel._adopt(app,self.view)
        self.assertFalse(self.decision.exists())
        app.commit.assert_not_called()

    def test_torn_proof_still_warns_on_new_run(self):
        app=self.fault()
        proof=self.rec.runs/(self.rid+".progress.json")
        for damage in (lambda:proof.write_bytes(b"!"),proof.unlink):
            damage()
            self.assertFalse(panel.confirm_repeat(app,app.project))
            self.assertEqual(self.ask.call_args.kwargs["default"],"no")
            self.assertIn("unknown",self.ask.call_args.args[0])

    def test_decision_remains_visible_when_original_is_no_longer_current(self):
        app=self.fault()
        self.ask.return_value=True
        panel.open_review(app)
        self.click("Review waste discharge")
        app.project=app.commit.call_args.args[0]
        panel.open_review(app,self.rid)
        self.assertIn("Decision saved.",self.w.labels())
        self.assertNotIn("Load reviewed draft",self.w.labels())
        self.click("Close")
