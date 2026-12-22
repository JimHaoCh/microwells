"""Display-only history across restart, older firmware logs and invalid evidence."""
from copy import deepcopy
from datetime import datetime
from hashlib import sha256
from io import StringIO
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import json

import executor
from run_record import encoded
from desktop import history, history071 as h, VERSION
from test_headless050 import WidgetRecorder
from test_monitor063 import zh, en
import test_zero064 as sim


class PreviousRun(TestCase):
    def make(self,version="0.7.1",recover=True):
        case=sim.ZeroProof()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.t=t=case.t
        t.runner.app_version=version
        t.project["steps"][0].update(volumeUl=100,transitionUl=20)
        case.prev=[(1,0,1,1)]+[(0,0,1,1)]*5
        case.bad=(26844,0,1,1)
        s=t.execute(state="fault")
        self.assertEqual(s["positionAnomaly"]["raw"],26844)
        self.assertEqual(s["formalVolumeUl"],99)
        self.rec=t.runner.record
        self.rid=s["runId"]
        self.app=a=SimpleNamespace(path=t.root/"Desktop"/"workspace.json",status=s,runner=t.runner,
                            data={},T=zh,preview=False)
        self.assertTrue(history.add(a,s))
        if recover:
            t.rig.on_read=lambda *a:None
            t.rig.filter=lambda p,r,f,a:a
            t.runner.recover(t.cfg,"isolated",True,allow_x1=True)
            a.status=t.runner.snapshot()
        self.row=history._records(a)[0]
        self.frames=list(t.rig.frames)

    def path(self,suffix):
        return self.rec.runs/(self.rid+suffix)

    def check(self):
        return h.local_review(self.app,self.row)

    def tearDown(self):
        if hasattr(self,'frames'):
            self.assertEqual(self.frames,self.t.rig.frames)

    def test_interruption_is_independent_of_recovery_and_current_lock(self):
        self.make()
        self.assertEqual(h.lock_state(self.app),"clear")
        version,summary,stamp=self.check()
        self.assertEqual((version,summary["state"],stamp[1]),("0.7.1","fault",1))
        self.assertEqual(self.row["status"],"fault")
        self.rec.marker.write_bytes((self.rid+"\n").encode("ascii"))
        self.assertEqual(h.lock_state(self.app),"held")
        self.assertEqual(self.check()[2],stamp)
        self.rec.marker.unlink()
        for name in ("manual-valve.pending","manual-pump.pending","recovery051.pending"):
            p=self.rec.directory/name
            p.write_bytes(b"?")
            self.assertEqual(h.lock_state(self.app),"held")
            p.unlink()
        self.app.status["recoveryRequired"]=True
        self.assertEqual(h.lock_state(self.app),"held")
        self.app.status={}
        self.assertEqual(h.lock_state(self.app),"unknown")
        self.app.preview=True
        self.assertIsNone(self.check()[2])

    def test_before_recovery_does_not_infer_a_pass_from_post_stop_zero(self):
        self.make(recover=False)
        version,summary,stamp=self.check()
        self.assertEqual(summary["postStopReview"]["state"],"verified")
        self.assertIsNone(stamp)
        self.assertEqual(h.lock_state(self.app),"held")
        self.assertIn("無可核實",h.recovery_text(zh,stamp)[0])

    def test_cached_and_restarted_new_archive_share_only_native_evidence(self):
        self.make("0.7.0")
        first=self.check()
        self.assertTrue(first[-1])
        self.app.runner=executor.Runner(storage=self.t.root,app_version=VERSION)
        self.addCleanup(self.app.runner.shutdown)
        self.app.status=self.app.runner.snapshot()
        self.app.data={}
        self.row=history._records(self.app)[0]
        self.assertEqual(self.row["origin"],"disk")
        self.assertEqual(first,self.check())
        self.path(".progress.json").unlink()
        self.assertIsNone(self.check()[-1])

    def test_torn_or_missing_files_cannot_prove_recovery(self):
        self.make()
        for ext in (".snapshot.sha256",".snapshot.json",".jsonl",".progress.json",".recovery.jsonl"):
            p=self.path(ext)
            raw=p.read_bytes()
            with self.subTest(ext=ext):
                self.assertTrue(self.check()[2])
                p.write_bytes(raw[:-1])
                self.assertIsNone(self.check()[2])
                p.unlink()
                self.assertIsNone(self.check()[2])
                p.write_bytes(raw)

    def test_receipt_rejects_inconsistent_confirmation_even_with_valid_checksum(self):
        self.make("0.6.10")
        p=self.path(".recovery.jsonl")
        good=p.read_bytes()
        row=json.loads(good)["entry"]
        for change in (dict(kind="recovery_failed"),dict(operatorConfirmed=False),
                       dict(connectionChanged=True), dict(pumpPositionUl=False),dict(valvePort=10),
                       dict(connection={}),dict(time="2020-01-01T02:02:01+00:00"),
                       dict(runId="00000000-0000-0000-0000-000000000000")):
            event=dict(row,**change)
            with self.subTest(change=change):
                p.write_bytes(good+encoded(dict(entry=event,sha256=sha256(encoded(event)).hexdigest())))
                self.assertIsNone(self.check()[2])
                p.write_bytes(good)
                self.assertTrue(self.check()[2])

    def test_no_recovery_claim_from_import_or_forged_cache(self):
        self.make()
        original=self.app.runner.archive(self.rid)
        self.row.update(origin="legacyHistory",recoveryEvents=original["recoveryEvents"])
        self.assertIsNone(self.check()[2])
        self.row["origin"]="history"
        self.path(".recovery.jsonl").unlink()
        self.assertIsNone(self.check()[2])
        self.assertNotIn("recoveryEvents",history._verified(original))

    def test_old_recovery_visible_bilingual_without_overwriting_csv_or_archive(self):
        self.make("0.6.10")
        source=self.app.runner.archive(self.rid)
        now=datetime.fromisoformat(source["recoveryEvents"][-1]["time"]).astimezone().strftime("%Y-%m-%d %H:%M:%S")
        self.assertEqual(self.check()[2],(now,1))
        frozen=deepcopy(self.app.data)
        def export():
            stream=StringIO()
            history._csv(stream,[self.row])
            return stream.getvalue()
        csv=export()
        for translate in (zh,en):
            w=WidgetRecorder()
            self.addCleanup(w.root.destroy)
            self.app.root=w.root
            self.app.T=translate
            with patch.object(history.ttk.Treeview,"selection",return_value=("0",)), \
                 patch.object(history.ttk.Treeview,"get_children",return_value=("0",)):
                history.build(self.app,w.root)
            def visible(parent):
                for item in parent.winfo_children():
                    if item.winfo_manager():
                        yield str(item.cget("text"))
                        yield from visible(item)
            text=" ".join(visible(w.root))
            for word in ("V0.6.10",now,translate("原流程中斷","Run interrupted"),
                         translate("核對通過","Passed"),translate("P1 實際輸送量未確認","P1 Actual delivery unconfirmed"),
                         translate("未見待核對鎖定","No pending lock detected")):
                self.assertIn(word,text)
            self.assertNotIn("99 µL",text)
            self.assertNotIn("26844",text)
            self.assertIn("99 µL",w.labels())
            self.assertIn("26844",w.labels())
            self.assertNotIn(translate("仍須人工核對","Requires manual review"),w.labels())
            self.assertFalse(w.errors,w.errors)
        self.assertEqual(self.app.data,frozen)
        self.assertEqual(self.app.runner.archive(self.rid),source)
        self.assertEqual(export(),csv)
