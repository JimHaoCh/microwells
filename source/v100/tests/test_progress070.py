"""V0.7.0 end-to-end offline RTU receipts and review-only decisions."""
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import executor
import run_record
import test_zero064 as zeros
import test_settled067 as flow
import test_manual034 as valves
import test_pump036 as pumps
from desktop import VERSION,progress070 as p,plan070,quick070


def zh(zh,en): return zh


class Progress(TestCase):
    def fixture(self, cls):
        case=cls()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.addCleanup(case.tearDown)
        return case

    def start(self):
        z=self.fixture(zeros.ZeroProof)
        self.t=t=z.t
        t.runner.app_version="0.7.1"  # generate an interrupted legacy archive
        self.runner=t.runner
        self.record=t.runner.record
        return z

    def incident(self,step=None,*,later=True,restart=False,waste=8,unlock=True,inventory=False):
        z=self.start()
        t=z.t
        if step is None:step=flow.wash(250,2)
        steps=t.project["steps"]=[step]
        speed=(step["flowUlMin"]//60 if not step.get("conditioningCycles") else 2)
        if later:steps.append(dict(type="wait",id="w",durationSec=60,label="demo"))
        if waste!=8:
            t.project["ports"][waste-1].update(role="waste",name="Special waste")
            step["wastePort"]=waste
        if inventory:
            for row in t.project["ports"]:
                if row["role"] in ("reagent","wash","waste"):
                    t.project.setdefault("inventory",{})[str(row["id"])]=dict(
                        name=row["name"],role=row["role"],availableUl=700,reserveUl=None if row["role"]=="waste" else 5)
        z.prev=[(1,0,speed,1),(0,0,speed,1),(0,0,speed,1)]
        z.bad=(26844,0,speed,1)
        z.stop_sample=(0,0,speed,0)
        s=z.run_stroke(writes=False)
        self.assertEqual(t.commands[-1],zeros.STOP)
        self.assertEqual(t.commands.count(zeros.STOP),1)
        self.assertEqual(quick070.level(s),quick070.REVIEW)
        self.writes=list(t.commands)
        self.key=s["runId"]
        self.view=p.inspect(self.record,self.key)
        self.assertIsNone(self.offer())
        t.rig.on_read=lambda *a:None
        t.rig.filter=lambda port,reg,frame,ans:ans
        if restart:
            self.runner.shutdown()
            self.runner=executor.Runner(storage=t.root,clock=lambda:t.t,app_version=VERSION)
            self.addCleanup(self.runner.shutdown)
            self.record=self.runner.record
            self.assertTrue(self.runner.snapshot()["recoveryRequired"])
            self.assertEqual(self.view,p.inspect(self.record,self.key))
        if unlock:
            self.runner.recover(t.cfg,"isolated",True,allow_x1=True)
            self.assertFalse(self.runner.snapshot()["recoveryRequired"])
            self.assertEqual(self.writes,t.commands)
        return self.view

    def path(self,x):return self.record.runs/(self.key+x)
    def offer(self):return p.propose(self.record,self.view,self.t.project,"isolated")
    def take(self,*,sign=True,load=False):
        return p.approve(self.runner,self.view,self.t.project,"isolated",observed=sign,
                         operator="fixture",load_only=load)

    def test_p8_after_restart_one_of_two_cycles_and_wait(self):
        v=self.incident(restart=True,inventory=True)
        self.assertEqual([r["state"] for r in v["rows"]],["verified","pending","future","future","future"])
        self.assertEqual([r["port"] for r in v["rows"]],[7,8,7,8,None])
        self.assertTrue(plan070.completed(SimpleNamespace(runner=self.runner),self.key))
        self.assertIn("P8",plan070._explain(v,self.offer(),False,zh)[0])
        before=self.path(".jsonl").read_bytes()
        self.assertFalse(self.path(".review070.json").exists())
        with self.assertRaises(ValueError):self.take(sign=False)
        self.assertFalse(self.path(".review070.json").exists())
        draft=self.take()
        self.assertEqual(draft["steps"][0]["cycles"],1)
        self.assertEqual(draft["steps"][1]["durationSec"],60)
        for k in ("7","8"):self.assertEqual(draft["inventory"][k]["availableUl"],450)
        self.assertEqual(self.t.project["steps"][0]["cycles"],2)
        self.assertEqual(self.t.commands,self.writes)
        self.assertEqual(self.path(".jsonl").read_bytes(),before)
        self.assertFalse(self.path(".manifest.json").exists())
        self.assertTrue(p.reviewed(self.record,v,draft))
        with self.assertRaises(ValueError):self.take()
        self.assertEqual(self.take(load=True),draft)
        self.assertEqual(v,p.inspect(self.record,self.key))

    def test_p1_outcome_not_measured_or_automatically_credited(self):
        v=self.incident(flow.infusion(amount=4,line=1),inventory=True)
        self.assertEqual(v["rows"][1]["port"],1)
        self.assertIn("獨立核實",plan070._explain(v,self.offer(),False,zh)[0])
        d=self.take()
        self.assertEqual([r["type"] for r in d["steps"]],["wait"])
        self.assertEqual(d["inventory"]["2"]["availableUl"],695)
        self.assertEqual(d["inventory"]["8"]["availableUl"],700)
        self.assertEqual(v["summary"]["state"],"fault")
        self.assertIsNone(v["rows"][1]["actual"])
        self.assertEqual(self.writes,self.t.commands)
        record=p._check(self.path(".review070.json"),"decision",4096*1024)
        self.assertEqual((record["outcome"],record["measurement"]),("chip_delivery","unconfirmed_by_software"))

    def test_last_waste_cycle_records_only_decision(self):
        self.incident(flow.wash(),later=False)
        self.assertEqual(self.take()["steps"],[])
        self.assertEqual(self.writes,self.t.commands)

    def test_chip_rinse_keeps_remaining_cycles(self):
        self.incident(flow.wash(10,3,chip=True))
        step=self.take()["steps"][0]
        self.assertEqual((step["type"],step["cycles"],step["chipPort"]),("chip_rinse",2,1))

    def test_conditioning_keeps_delivery(self):
        self.incident(flow.infusion(condition=50,cycles=1))
        step=self.take()["steps"][0]
        self.assertEqual((step["conditioningUl"],step["conditioningCycles"],step["volumeUl"]),(0,0,100))

    def test_not_chip_if_p1_has_waste_role(self):
        v=self.incident(flow.wash(50),waste=1)
        self.assertEqual((v["rows"][1]["port"],v["rows"][1]["phase"]),(1,"wash"))
        self.assertIsNone(self.offer())
        with self.assertRaises(ValueError):self.take()

    def test_other_waste_port_accounted_in_prior_receipts(self):
        t=self.start().t
        t.rig.on_read=lambda *a:None
        t.project["ports"][5].update(role="waste",name="Special waste")
        t.project["steps"]=[dict(flow.wash(50,2),wastePort=6)]
        v=p.inspect(self.record,t.execute()["runId"])
        self.assertEqual([v["used"][i] for i in (6,7,8)],[100,100,0])
        self.assertTrue(v["completedSeal"])
        self.assertTrue(all(r["state"]=="verified" for r in v["rows"]))

    def test_draw_tolerance_reports_controller_endpoint(self):
        f=self.fixture(flow.Dose)
        f.t.runner.app_version="0.7.1"  # generate an interrupted legacy archive
        f.execute([flow.wash()],[-1])
        v=p.inspect(f.t.runner.record,f.t.runner.snapshot()["runId"])
        self.assertEqual((v["used"][7],v["used"][8]),(249,249))
        self.assertEqual([(r["nominal"],r["actual"]) for r in v["rows"]],[(250,249),(250,0)])

    def test_unreleased_draw_not_claimed_complete(self):
        f=self.fixture(flow.Dose)
        f.t.runner.app_version="0.7.1"  # generate an interrupted legacy archive
        f.clear=False
        f.execute([flow.wash()],[-1],"fault")
        v=p.inspect(f.t.runner.record,f.t.runner.snapshot()["runId"])
        self.assertEqual((v["pending"],v["rows"][0]["state"]),(0,"pending"))
        self.assertIn("抽液中斷",plan070._explain(v,None,False,zh)[0])
        self.assertIsNone(p.propose(f.t.runner.record,v,f.t.project,"isolated"))

    def test_passive_review_three_rounds_no_stop(self):
        z=self.start()
        s=z.run_stroke("completed")
        v=p.inspect(self.record,s["runId"])
        self.assertTrue(v["completedSeal"])
        self.assertEqual(quick070.level(s),quick070.NOTICE)
        self.assertNotIn(zeros.STOP,z.t.commands)
        self.assertIn("零點複核通過",list(plan070._display(v,zh))[-1])

    def test_locked_never_approves(self):
        self.incident(unlock=False)
        with self.assertRaises(ValueError):self.take()
        self.assertTrue(self.record.marker.exists())
        self.assertFalse(self.path(".review070.json").exists())
        self.assertEqual(self.t.commands,self.writes)

    def test_unsealed_log_no_negative_inference(self):
        self.incident()
        self.path(".progress.json").unlink()
        log=self.path(".jsonl")
        log.write_bytes(log.read_bytes()[:-8])
        v=p.inspect(self.record,self.key)
        self.assertFalse(v["sealed"])
        self.assertEqual(v["rows"][0]["state"],"verified")
        self.assertTrue(all(r["state"]=="unknown" for r in v["rows"][1:]))
        self.assertIn("無法判定",list(plan070._display(v,zh))[-1])
        with self.assertRaises(ValueError):self.take()

    def test_changed_log_or_recovery_proof_disallows_acceptance(self):
        self.incident()
        for ext in (".jsonl",".snapshot.json",".progress.json",".recovery.jsonl"):
            path=self.path(ext)
            prior=path.read_bytes()
            path.write_bytes(prior+b'{')
            with self.subTest(ext=ext),self.assertRaises(ValueError):self.take()
            path.write_bytes(prior)
        self.assertEqual(self.writes,self.t.commands)

    def test_service_manual_and_newer_run_disallow_stale_review(self):
        self.incident()
        self.assertIsNotNone(self.offer())
        for filename in ("manual-valve.pending","manual-pump.pending","recovery051.epoch","recovery051.pending"):
            path=self.record.directory/filename
            path.write_bytes(b"new")
            with self.subTest(filename=filename),self.assertRaises(ValueError):self.take()
            path.unlink()
        newer=self.record.runs/("12345678-9abc-def0-1234-56789abcdef0.snapshot.json")
        newer.write_bytes(b"{}")
        import os
        m=self.path(".snapshot.json").stat().st_mtime_ns+2_000_000_000
        os.utime(newer,ns=(m,m))
        self.assertIsNone(self.offer())
        newer.unlink()
        run_record.invalidate_drafts(self.record.directory)
        self.assertIsNone(self.offer())
        with self.assertRaises(ValueError):self.take()

    def test_configuration_and_decision_are_bound_to_this_run(self):
        self.incident()
        original=deepcopy(self.t.project)
        self.t.project["ports"][1]["name"]="Changed"
        self.assertIsNone(self.offer())
        self.t.project=original
        self.assertIsNone(p.propose(self.record,self.view,self.t.project,"shared"))
        self.take()
        path=self.path(".review070.json")
        path.write_bytes(path.read_bytes()[:-1])
        with self.assertRaises(ValueError):self.take(load=True)

    def test_manual_valve_invalidates_but_reads_do_not(self):
        c=self.fixture(valves.ManualSelection)
        a=c.verify()
        self.assertIsNone(run_record.manual_epoch(c.root))
        self.assertTrue(c.select(a).passed)
        self.assertTrue(run_record.manual_epoch(c.root))

    def test_manual_pump_invalidates_but_reads_do_not(self):
        c=self.fixture(pumps.PumpStroke)
        a=c.verify()
        self.assertIsNone(run_record.manual_epoch(c.root))
        self.assertTrue(c.move(a).passed)
        self.assertTrue(run_record.manual_epoch(c.root))
