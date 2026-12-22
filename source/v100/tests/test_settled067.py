"""Position-based draw acceptance, downstream accounting and UI. In-memory RTU."""
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import endpoint066
import executor
from desktop import history, verify064
import test_auto036 as transport


def infusion(name="dose", amount=100, line=20, condition=0, cycles=0):
    return dict(id=name,type="infuse",volumeUl=amount,transitionUl=line,sourcePort=2,
                chipPort=1,wastePort=8,conditioningUl=condition,conditioningCycles=cycles,
                flowUlMin=60,aspirateFlowUlMin=120)


def wash(amount=250, cycles=1, chip=False):
    return dict(id="wash",type="chip_rinse" if chip else "wash",volumeUl=amount,
                cycles=cycles,washPort=7,aspirateFlowUlMin=120,flowUlMin=120,
                **({"chipPort":1} if chip else {"wastePort":8}))


class Dose(TestCase):
    def setUp(self):
        t=self.t=transport.LinkedFlow()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.addCleanup(t.tearDown)
        t.runner.app_version="0.6.7"
        self.enterContext(patch.object(executor,"time",SimpleNamespace(monotonic=lambda:t.t,sleep=t.advance)))
        self.seen=[]
        self.waiting=False
        self.on_accept=None
        self.use_still=False
        self.clear=True
        self.latency=0

    def budget(self, port, remaining, reserve=None):
        row=self.t.project["ports"][port-1]
        self.t.project.setdefault("inventory",{})[str(port)]=dict(name=row["name"],role=row["role"],
            availableUl=remaining,reserveUl=reserve)

    def execute(self,steps,deltas,expected="completed"):
        t=self.t
        t.project["steps"]=steps
        before=deepcopy(t.project)
        deltas=iter(deltas)
        samples=[]
        def place(port,reg,count):
            t.t+=self.latency
            if port=="COM4" and reg==3 and samples:
                pos,goal,motion=samples.pop(0) if len(samples)>1 else samples[0]
                t.pump.update({3:pos,4:goal,8:motion})

        def wrote(port,reg,frame,response):
            if frame[1]==6 and port=="COM4" and reg==4:
                n=int.from_bytes(frame[4:6],"big")
                samples.clear()
                if n:
                    delta=next(deltas)
                    q=n+delta
                    samples.append((max(1,min(q,n-2)),n,1))
                    if self.waiting:samples.append((q,n,0))
                    samples.append((q,q if self.clear else n,0))
            return response

        real_event=t.runner.event
        def record(text,**kw):
            if kw.get('kind')=='draw_reconciled':
                self.seen.append((kw.copy(),t.runner.status["stepFraction"]))
                if self.on_accept:self.on_accept()
            return real_event(text,**kw)
        t.runner.event=record
        t.rig.on_read=place
        t.rig.filter=wrote
        status=t.execute(state=expected)
        archived=t.runner.archive(status["runId"])
        self.assertEqual(t.project,before)
        self.assertEqual(archived['projectSnapshot'],before)
        self.assertEqual(archived['summary']['state'],expected)
        self.assertFalse(archived['summary']['physicalStopConfirmed'])
        self.events=archived["events"]
        self.targets=[v for p,r,v in t.commands if p=="COM4" and r==4]
        self.dispenses=[e["pumpPositionUl"] for e in self.events if e.get("motion")=="dispense"]
        self.cycles=[e["volumeUl"] for e in self.events if "volumeUl" in e]
        if expected=="completed":
            self.assertEqual(archived["summary"]["pumpPositionUl"],0)
            self.assertFalse(status["recoveryRequired"])
            self.assertFalse(any(r==8 for _,r,_ in t.commands))
            self.assertEqual([e['evidence'] for e,_ in self.seen],
                [a for e in self.events for a in e.get('volumeWarnings',[]) if a.get('accepted')])
        else:
            self.assertTrue(status["recoveryRequired"])
            self.assertEqual(t.commands[-1],("COM4",8,0))
            self.assertEqual(sum(r==8 for _,r,_ in t.commands),1)
        return archived["summary"]

    def test_default_minus_two_at_full_stroke(self):
        s=self.execute([wash()],[-2])
        self.assertEqual((s["volumeToleranceUl"],s["volumeWarningCount"]),(2,1))
        self.assertEqual(self.cycles,[248])
        self.assertEqual(self.targets,[250,0])
        self.assertEqual(self.dispenses,[248])
        self.assertEqual(s["lastVolumeWarning"]["deltaUl"],-2)

    def test_positive_deviation_never_writes_extra_motion(self):
        s=self.execute([infusion()],[2])
        self.assertEqual(self.targets,[120,0])
        self.assertEqual(self.dispenses,[122])
        self.assertEqual(s["formalVolumeUl"],102)

    def test_249_250_not_released(self):
        self.clear=False
        s=self.execute([wash()],[-1],"fault")
        self.assertFalse(self.dispenses)
        self.assertEqual(self.targets,[250])
        self.assertEqual(s["volumeWarningCount"],0)

    def test_delayed_release_and_realistic_timing(self):
        self.waiting=True
        self.latency=.028
        s=self.execute([wash()],[-1])
        self.assertEqual(s["lastVolumeWarning"]["finalUl"],249)
        self.assertEqual(self.dispenses,[249])

    def test_strict_still_waits_for_exact_endpoint(self):
        self.t.cfg["volumeToleranceUl"]=0
        self.execute([wash()],[-1],"fault")
        self.assertEqual(self.targets,[250])

    def test_three_only_on_explicit_selection(self):
        self.t.cfg["volumeToleranceUl"]=3
        s=self.execute([wash(),infusion()],[-3,3])
        self.assertEqual(s["volumeWarningCount"],2)
        self.assertEqual(self.dispenses,[247,123])

    def test_larger_delta_still_faults(self):
        s=self.execute([infusion()],[3],"fault")
        self.assertEqual(s["formalVolumeUl"],0)

    def test_cannot_exceed_usable_capacity(self):
        self.t.cfg["usableCapacityUl"]=120
        self.execute([infusion()],[1],"fault")
        self.assertFalse(self.dispenses)

    def test_displacement_cannot_consume_entire_infusion(self):
        self.execute([infusion(amount=2,line=118)],[-2],"fault")
        self.assertFalse(self.dispenses)

    def test_multiple_doses_adjusted_unrelated_steps_unchanged(self):
        s=self.execute([infusion(),wash(120),infusion("next")],[-1,0,-2])
        self.assertEqual((s["formalVolumeUl"],s["displacedVolumeUl"]),(197,40))
        self.assertEqual(self.targets,[120,0]*3)
        self.assertEqual(self.dispenses,[119,120,118])
        self.assertEqual(s["volumeWarningCount"],2)

    def test_conditioning_and_wash_adjust_independent_volumes(self):
        s=self.execute([infusion(condition=20,cycles=2),wash(75,2,True)],[-1,-2,-1,-2,1])
        self.assertEqual(self.cycles,[19,18,73,76])
        self.assertEqual(self.dispenses,[19,18,119,73,76])
        self.assertEqual(self.targets,[20,0,20,0,120,0,75,0,75,0])
        self.assertEqual(s["chipRinseVolumeUl"],149)
        self.assertEqual(s["formalVolumeUl"],99)
        self.assertEqual(s["displacedVolumeUl"],20)
        self.assertEqual(s["volumeWarningCount"],5)

    def test_waste_capacity_blocks_before_switch(self):
        self.budget(8,120)
        self.execute([wash(120)],[1],"fault")
        self.assertEqual([c for c in self.t.commands if c[0]=="COM5"],[("COM5",2,7)])

    def test_cumulative_source_reserve(self):
        self.budget(7,245,4)
        self.execute([wash(120,2)],[1,1],"fault")
        self.assertEqual(self.dispenses,[121])
        self.assertEqual(self.targets,[120,0,120])

    def test_budget_delta_counted_exactly_once(self):
        self.budget(8,240)
        self.budget(7,248,8)
        self.execute([wash(120,2)],[-2,2])
        self.assertEqual(self.cycles,[118,122])

    def test_unverified_draw_data_cannot_be_published_as_accepted(self):
        s=self.execute([wash()],[-1])
        for change in (dict(matchingSamples=2),dict(controllerTargetUl=250),dict(motion=True),
                       dict(finalUl=250),dict(accepted=False),dict(toleranceUl=3),dict(port=11)):
            copy=deepcopy(s);copy["lastVolumeWarning"].update(change)
            row={};endpoint066.restore(copy,row)
            self.assertNotIn("lastVolumeWarning",row)

    def test_nonmodal_and_history_show_both_values(self):
        s=self.execute([wash()],[-1])
        for language in (lambda z,e:z,lambda z,e:e):
            for row in (s,history._summary(s)):
                for detail in (False,True):
                    text=verify064.volume_note(language,row,details=detail)
                    for expected in ("P7","250","249","-1"):
                        self.assertIn(expected,text)
                    self.assertNotIn("初讀差",text)
                    self.assertNotIn("rechecked at target",text)

    def test_cancellation_after_receipt_never_dispenses(self):
        self.on_accept=lambda:self.t.runner.stop()
        self.execute([wash()],[-1],"stopped")
        self.assertEqual(self.targets,[250])

    def test_missing_receipt_storage_no_further_writes(self):
        def lost():
            self.t.runner.record.append=lambda e:(_ for _ in ()).throw(OSError())
        self.on_accept=lost
        t=self.t
        # With a disk failure there cannot be a valid completed archive.
        with self.assertRaises((KeyError,executor.ExecutionError,FileNotFoundError,TypeError,ValueError)):
            self.execute([wash()],[-1],"fault")
        self.assertEqual(t.runner.status["state"],"fault")
        self.assertTrue(t.runner.status["recoveryRequired"])
        self.assertEqual(t.commands[-2:],[("COM4",4,250),("COM4",8,0)])


class LiveFeedback(TestCase):
    def test_after_observing_release_use_three_not_two_without_popup(self):
        from test_notes066 import WidgetRecorder,program,zh,monitor,snapshot
        from unittest.mock import Mock
        w=WidgetRecorder()
        self.addCleanup(w.root.destroy)
        s=snapshot("unused",live=True)
        s.update(phase="preparation",sleepProtected=True,pumpVerification="checking_release",
                 pumpMotion=0,pumpPositionUl=119,pumpTargetUl=119,matchingPumpSamples=1)
        app=SimpleNamespace(root=w.root,project=program(),status=s,data={},lang="zh",T=zh,
                            live=lambda:s,on_tick=lambda f:setattr(self,"tick",f),
                            go=Mock(),start=Mock(),stop=Mock(),confirm_step=Mock())
        app.project["hardware"]["pump"]["port"]="COM4"
        app.project["hardware"]["valve"]["port"]="COM5"
        ui=monitor.build(app,w.root)
        self.tick()
        self.assertIn("停穩核對 1/3",ui.follow_label["text"])
        self.assertIn("原目標解除",monitor._phase(zh,s))
        s.update(pumpVerification="released",matchingPumpSamples=3,volumeToleranceUl=2,volumeWarningCount=1,
            lastVolumeWarning=dict(stepId="fill",strokeIndex=3,port=2,positionUl=119,requestedUl=120,
                deltaUl=-1,toleranceUl=2,finalUl=119,accepted=True,matchingSamples=3,motion=0,controllerTargetUl=119))
        self.tick()
        self.assertIn("119 µL",ui.warning_label["text"])
        self.assertIn("-1 µL",ui.warning_label["text"])
        self.assertNotIn("3/2",ui.follow_label["text"])
        app.start.assert_not_called()
        app.stop.assert_not_called()
        app.confirm_step.assert_not_called()
        self.assertFalse(w.errors)

    def test_stale_target_explanation(self):
        from test_notes066 import zh,monitor,snapshot
        s=snapshot("stalled_short")
        del s["faultTransaction"]
        s["pumpMotion"]=s["pumpEndpointCheck"]["motion"]=0
        self.assertIn("原目標仍未解除",monitor._fault_text(zh,s,"zh",{})[1])
