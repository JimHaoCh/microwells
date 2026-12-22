"""Hardware-free integration through the production RTU codec and runner."""
from copy import deepcopy
from types import SimpleNamespace
import unittest
import executor
from desktop import editor, history, model, resume060, tools, tubing
import test_auto036 as auto
import test_resume060 as resume


class ChipExchange(unittest.TestCase):
    setUpBase = auto.LinkedFlow.setUp
    tearDown = auto.LinkedFlow.tearDown
    execute = auto.LinkedFlow.execute
    advance = auto.LinkedFlow.advance
    commands = auto.LinkedFlow.commands

    def setUp(self):
        self.setUpBase()
        self.root = self.root / "MicrowellFlow"
        self.runner = executor.Runner(storage=self.root,clock=lambda:self.t,app_version="0.6.1")
        self.runner.wait = self.advance
        name, steps = editor.examples(self.project, lambda zh, en:zh)[5]
        self.project = editor.import_steps(self.project, steps)
        self.cfg = self.project["hardware"]

    def test_complete_transfers_and_timed_hold(self):
        timed=[]
        def watch(port, reg, frame, response):
            if frame[1]==6:
                timed.append((self.t,self.runner.snapshot().get("phase"),port,reg,int.from_bytes(frame[4:6],"big")))
            return response
        self.rig.filter=watch
        s=self.execute()
        self.assertEqual((s["formalVolumeUl"],s["chipRinseVolumeUl"],s["displacedVolumeUl"]),(50,60,0))
        self.assertEqual(s["valvePort"],1)
        self.assertEqual(s["pumpPositionUl"],0)
        self.assertFalse(any(x[1]=="wait" for x in timed))
        self.assertEqual([v for t,phase,port,k,v in timed if port=="COM5"], [2,1,7,1])
        self.assertEqual([v for t,phase,port,k,v in timed if port=="COM4" and k==4],[50,0,60,0])
        wait_start=next(e["elapsedSeconds"] for e in s["events"] if e.get("kind")=="step_completed")
        next_valve=next(t for t,phase,port,k,v in timed if port=="COM5" and v==7)
        self.assertGreaterEqual(next_valve-wait_start,120)
        archive=self.runner.archive(s["runId"])
        self.assertEqual(history._verified(archive)["chipRinse"],60)
        self.assertEqual(archive["summary"]["chipRinseVolumeUl"],60)
        self.assertEqual(archive["archiveState"],"complete")

    def test_direct_waste_not_changed(self):
        self.project["steps"]=[editor.example(self.project,"wash",lambda z,e:z)]
        self.project["steps"][0]["cycles"]=1
        s=self.execute()
        self.assertEqual([v for p,r,v in self.commands if p=="COM5"],[7,8])
        self.assertEqual(s["chipRinseVolumeUl"],0)

    def test_verified_route_and_stocks(self):
        p=self.project
        self.assertEqual(model.parse(model.serialize(p)),p)
        plan=model.plan(p)
        self.assertEqual([plan[k] for k in ("totalDoseUl","totalTransitionUl","totalWasteUl","totalChipRinseUl","totalSeconds")],
                         [50,0,0,60,255])
        self.assertEqual({k:v for k,v in tools.budget(plan).items() if v},{2:50,7:60})
        self.assertEqual(tools.line_history(p["steps"],3)[1],(7,3))
        a=SimpleNamespace(project=p,selected_step_id=p["steps"][2]["id"])
        tubing.follow_selection(a)
        self.assertEqual(a.tube_route,(7,1))
        p["inventory"]={"7":dict(name=p["ports"][6]["name"],role="wash",availableUl=59,reserveUl=0)}
        with self.assertRaisesRegex(ValueError,"Insufficient"):
            executor.validate_project(p,self.acks)

    def test_block_changed_map_invalid_rate_p8_or_wrong_stroke(self):
        for patch in [dict(chipPort=8),dict(chipPort=True),dict(washPort=2),dict(wastePort=8),dict(volumeUl=251),
                      dict(volumeUl=.5),dict(flowUlMin=100),dict(cycles=101),dict(cycles=0),dict(aspirateFlowUlMin=59)]:
            p=deepcopy(self.project)
            p["steps"][-1].update(patch)
            with self.subTest(patch=patch):
                with self.assertRaises(ValueError):
                    model.validate(p)
                with self.assertRaises(ValueError):
                    executor.validate_project(p,self.acks)
        for i in [1,7]:
            p=deepcopy(self.project)
            p["ports"][i-1]["role"]="waste"
            with self.assertRaises(ValueError):
                executor.validate_project(p,self.acks)
        self.assertFalse(self.rig.frames)

    def test_rejected_return_to_chip_never_dispenses(self):
        def wrong(port, reg, frame, response):
            if port=="COM5" and frame[1]==6 and self.pump[3]==60:
                self.valve[1]=8
            return response
        self.rig.filter=wrong
        s=self.execute(state="fault")
        self.assertTrue(s["recoveryRequired"])
        self.assertEqual(s["chipRinseVolumeUl"],0)
        self.assertEqual([v for p,r,v in self.commands if p=="COM4" and r==4],[50,0,60])
        self.assertNotIn(("COM5",2,8),self.commands)

    def test_abort_during_wait_no_replacement_fluid_or_auto_resume(self):
        def tick(dt):
            if self.runner.snapshot().get("phase")=="wait":
                self.runner.stop()
            self.advance(dt)
        self.runner.wait=tick
        s=self.execute(state="stopped")
        self.assertNotIn(("COM5",2,7),self.commands)
        self.assertTrue(s["recoveryRequired"])
        restored=executor.Runner(storage=self.root,app_version="0.6.1")
        self.assertTrue(restored.snapshot()["recoveryRequired"])
        self.assertEqual(restored.snapshot()["pumpTargetUl"],0)
        self.assertEqual(restored.snapshot()["chipRinseVolumeUl"],0)
        self.assertFalse(restored.snapshot()["physicalStopConfirmed"])

    def test_restart_after_rinse_confirmed_boundary(self):
        self.project["steps"].append(dict(id="break",type="wait",durationSec=20,label="Wait"))
        self.preview=lambda:resume060.preview(self.runner,self.project,"isolated")
        r=resume.ResumeTests.interrupt(self,step_id="break")
        self.assertTrue(r["eligible"],r["reason"])
        self.assertEqual([s["id"] for s in r["candidate"]["steps"]],["break"])
        self.assertFalse(self.rig.writes)

    def test_resume_denied_if_post_stop_unverified(self):
        self.project["steps"].append(dict(id="break",type="wait",durationSec=20,label="Wait"))
        self.preview=lambda:resume060.preview(self.runner,self.project,"isolated")
        r=resume.ResumeTests.interrupt(self,step_id="break")
        self.assertTrue(r["eligible"],r["reason"])
        for patch in [{"samples":1},{"pumpMotion":1},{"reportedStopped":False},{"error":"silence"},None]:
            events=deepcopy(self.events)
            s=events[-1]["summary"]
            if patch is None:
                del s["postStopReadback"]
            else:
                s["postStopReadback"].update(patch)
            self.log.write_bytes(b"".join(resume.encoded(e) for e in events))
            self.assertFalse(self.preview()["eligible"])
        self.assertFalse(self.rig.writes)
