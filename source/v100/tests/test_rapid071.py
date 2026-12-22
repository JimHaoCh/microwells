"""V0.7.1 one-click consent and fresh read vetoes, with no hardware or patient data."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch
import executor
import test_quick070 as rig
import test_settled067 as recipe
from desktop import rapid071,plan070,quick070,VERSION
from desktop import history071
from desktop import rc_panel


def zh(z,e):
    return z


class OneClick(TestCase):
    def setUp(self):
        self.c=c=rig.Recovery070()
        self.addCleanup(c.doCleanups)
        c.setUp()

    def opened(self,restart=True):
        c=self.c
        self.s=c.incident(n=5,restart=restart)
        a=self.a=c.gate()
        self.assertIn("V"+VERSION,c.w.labels())
        return a.page.panel

    def armed(self):
        p=self.opened()
        p._auto()
        self.c.untouched()
        self.assertFalse(p.consents)
        self.assertEqual(p.grade,quick070.REVIEW)
        self.assertIsNotNone(p.submit_button)
        self.assertFalse(p.arm())
        return p

    def test_at_startup_background_only_then_one_click(self):
        p=self.opened()
        c=self.c
        self.assertIsNone(p.submit_button)
        n=len(c.t.rig.frames)
        idle=[x for x in c.w.pending if len(x)>1 and x[0]=="idle" and x[1].endswith("_auto")]
        self.assertTrue(idle)
        c.w.tcl.call(idle[-1][1])
        m=len(c.t.rig.frames)
        self.assertGreater(m,n)
        self.assertEqual(p.grade,quick070.REVIEW)
        self.assertIn("已確認現場正常，解除鎖定",c.w.labels())
        c.untouched()
        p._auto()
        self.assertEqual(m,len(c.t.rig.frames))
        ticket,reading,proof=p.ticket071,p.reading,p.quick_proof
        p.submit_button.invoke()
        self.assertEqual(p.state,"released",p.outcome)
        c.ask.assert_not_called()
        c.untouched(False)
        self.assertIn("沒有剩餘步驟",c.w.labels())
        self.assertIn("已中斷",c.w.labels())
        self.assertEqual(self.a.active,"gate")
        self.assertGreater(len(c.t.rig.frames),m)
        self.assertTrue(all(f[1]==3 for _,f in c.t.rig.frames[n:]))
        self.assertEqual(sum(port=="COM4" and f[3]==3 for port,f in c.t.rig.frames[m:]),4)
        old=len(c.t.rig.frames)
        rapid071.activate(p,ticket,reading,proof)
        self.assertEqual(old,len(c.t.rig.frames))
        self.assertFalse(any(c.t.runner.record.runs.glob("*.review070.json")))

    def test_original_rate_changed_in_penultimate_sample(self):
        self.drift(3)

    def test_original_rate_changed_in_final_sample(self):
        self.drift(4)

    def drift(self,when):
        p=self.armed()
        c=self.c
        polls=[]
        def changed(port,r,n):
            if port=="COM4" and r==7:
                polls.append(n)
                c.t.pump[7]=1 if len(polls)==when else 2
        c.t.rig.on_read=changed
        p.submit_button.invoke()
        self.assertEqual(len(polls),when)
        self.assertEqual(p.state,"failed",p.outcome)
        self.assertIn("速度",p.outcome)
        self.assertIsNone(p.submit_button)
        self.assertIsNone(p.clicked071)
        c.untouched()
        c.ask.assert_not_called()

    def test_f12_cancel_during_last_pair_retains_lock(self):
        p=self.armed()
        c=self.c
        polls=[]
        def cancel(port,r,n):
            if port=="COM4" and r==7:
                polls.append(n)
                if len(polls)==4:
                    self.a.stop()
        c.t.rig.on_read=cancel
        p.submit_button.invoke()
        self.assertEqual(len(polls),4)
        self.assertEqual(p.state,"failed")
        c.untouched()

    def test_old_view_replaced_before_click(self):
        p=self.armed()
        proof,ticket,reading=p.quick_proof,p.ticket071,p.reading
        n=len(self.c.t.rig.frames)
        self.a.refresh()
        rapid071.activate(p,ticket,reading,proof)
        self.assertEqual(len(self.c.t.rig.frames),n)
        self.c.untouched()

    def test_operator_can_hold_without_any_additional_exchange(self):
        p=self.armed()
        proof,ticket,reading=p.quick_proof,p.ticket071,p.reading
        n=len(self.c.t.rig.frames)
        p.hold.invoke()
        self.assertEqual(p.state,"held")
        self.assertIn("保留鎖定",self.c.w.labels())
        self.assertIsNone(p.submit_button)
        rapid071.activate(p,ticket,reading,proof)
        self.assertEqual(len(self.c.t.rig.frames),n)
        self.c.untouched()

    def test_pending_service_during_idle_does_not_leave_a_spinner(self):
        p=self.opened()
        c=self.c
        n=len(c.t.rig.frames)
        (c.t.root/"recovery051.pending").write_bytes(b"pending")
        p._auto()
        self.assertEqual(p.state,"held")
        self.assertIsNone(p.submit_button)
        self.assertEqual(len(c.t.rig.frames),n)
        c.untouched()

    def test_cancelled_dialog_before_idle_never_arms_or_sends(self):
        p=self.opened()
        self.a.dialog060=True
        n=len(self.c.t.rig.frames)
        p._auto()
        self.assertEqual(p.state,"held")
        self.assertEqual(len(self.c.t.rig.frames),n)
        self.c.untouched()

    def test_bad_seal_before_idle_makes_no_requests(self):
        p=self.opened()
        c=self.c
        n=len(c.t.rig.frames)
        (c.t.runner.record.runs/(self.s["runId"]+".progress.json")).write_bytes(b"bad")
        p._auto()
        self.assertEqual(p.state,"failed")
        self.assertIsNone(p.submit_button)
        self.assertEqual(len(c.t.rig.frames),n)
        c.untouched()

    def test_cannot_rebind_to_other_port_or_reassign_waste(self):
        p=self.opened()
        a=self.a
        a.project=deepcopy(a.project)
        a.project["hardware"]["pump"]["port"]="COM8"
        a.refresh()
        self.assertNotIsInstance(a.page,rapid071.Inline)
        self.assertNotIn("快速復原核對",self.c.w.labels())
        self.assertIn("原本的 COM",self.c.w.labels())
        a.project["hardware"]["pump"]["port"]="COM4"
        a.project["ports"][-1]["role"]="unused"
        a.refresh()
        self.assertNotIsInstance(a.page,rapid071.Inline)
        self.assertIn("P8 廢液設定",self.c.w.labels())
        self.c.untouched()

    def test_after_restart_070_receipt_still_consumable(self):
        c=self.c
        c.t.runner.app_version="0.7.0"
        self.opened()
        self.assertEqual(c.t.runner.app_version,VERSION)
        p=self.a.page.panel
        p._auto()
        self.assertEqual(p.grade,quick070.REVIEW)
        p.submit_button.invoke()
        c.untouched(False)

    def test_replay_five_zeros_then_outlier_at_p1(self):
        # Anonymous reproduction of the 60 uL/min field sequence. This
        # deliberately does not infer transferred volume or actual timing.
        c=self.c
        t=c.t
        t.project["steps"]=[recipe.infusion(),dict(id="waiting",type="wait",
                   label="Test wait",durationSec=60),dict(id="verify",type="checkpoint",label="Check"),
                   recipe.wash(100),dict(recipe.infusion("next"),sourcePort=3)]
        flow=([(v,0,1) for v in (3,2,1) for _ in range(4)] +
              [(0,0,1)]*5+[(26844,0,1)])
        stop=executor.SerialDriver.stop
        def stopped(driver):
            result=stop(driver)
            t.pump.update({3:0,4:0,8:0})
            return result
        with patch.object(executor.SerialDriver,"stop",stopped):
            s=c.sim.drive(flow,"fault")
        c.writes=tuple(t.commands)
        self.assertEqual(s["positionAnomaly"]["movingAtTargetSamples"],5)
        self.assertEqual(s["formalVolumeUl"],99)
        self.assertEqual(s["valvePort"],1)
        self.assertEqual([k for p,r,k,i,dt in c.sim.readings if p=="COM4" and r==3][-6:],[1,2,1,2,1,2])
        a=c.gate()
        p=a.page.panel
        p._auto()
        self.assertEqual(p.grade,quick070.REVIEW)
        c.untouched()
        self.assertNotIn("99 µL",c.w.labels())
        self.assertNotIn("載入剩餘",c.w.labels())
        p.submit_button.invoke()
        self.assertEqual(p.state,"released",p.outcome)
        c.ask.assert_not_called()
        c.untouched(False)
        self.assertIn("剩餘 4 步",c.w.labels())
        self.assertIn("重新計時",c.w.labels())
        self.assertIn("回零無法證明晶片收液量",c.w.labels())
        self.assertFalse(any(t.runner.record.runs.glob("*.review070.json")))
        self.assertEqual(len(a.project["steps"]),5)

    def test_preview_next_explicitly_distinguishes_wait_and_cycles(self):
        self.assertIn("3 輪",plan070.preview_next(dict(steps=[recipe.wash(20,3)]),zh))
        self.assertIn("預洗",plan070.preview_next(dict(steps=[recipe.infusion(condition=4,cycles=2)]),zh))
        self.assertIn("人工確認",plan070.preview_next(dict(steps=[dict(type="checkpoint")]),zh))
        self.assertEqual(plan070.preview_next(None,zh),"")
