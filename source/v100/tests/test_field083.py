"""Replay the recorded moving zeroes and split read, then branch at the
first unsent request. The field archive contains no reply for that query."""
from pathlib import Path
from hashlib import sha256
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import executor as ex
import modbus as mb
from desktop import VERSION
from test_field080 import expand
import test_auto036 as wire

def fixture():
    b=Path(__file__).with_name("fixtures").joinpath("field083.json").read_bytes().replace(b"\r\n",b"\n")
    if sha256(b).hexdigest()!="7d1f002a302d7a891c2f0ff1ef15e74d4d982056cfa5793f6eda1af1d3b8c2dd":
        raise ValueError("Changed field data")
    return json.loads(b)

class Field083(TestCase):
    def test_terminal_evidence(self):
        d=fixture()
        rows=list(expand(d))
        self.assertEqual(len(rows),128)
        for idx,(start,end,port,tx,rx) in enumerate(rows,1466):
            self.assertEqual(mb.crc16(tx),0)
            if idx==1581:
                self.assertEqual(tx,mb.read_request(128,7,2))
                self.assertEqual(rx,b"")
                continue
            result=mb.decode_response(tx,rx)
            if idx in (1570,1575,1580):
                self.assertEqual(result,[0,0])
            if idx in (1571,1576):
                self.assertEqual(result,[1,1])
            if idx in range(1583,1587):
                self.assertEqual(result,[[0],[0],[1],[0]][idx-1583])
            if idx==1588:self.assertEqual(tx,mb.read_request(128,27,3))
            if idx==1589:self.assertEqual(tx,mb.write_request(128,8,0))
        self.assertEqual(d["outcome"]["remainingMs"],29.432)
        self.assertLess(.029432,mb.minimum_read_seconds(9600,2))

    def replay(self,version=VERSION,branch="ok",opt=False):
        d=fixture()
        rows=list(expand(d))[1569-1466:1588-1466]
        t=wire.LinkedFlow()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.addCleanup(t.tearDown)
        t.runner.app_version=version
        t.project["steps"]=d["steps"]
        if opt:t.acks["autoCommResume"]=True
        self.enterContext(patch.object(ex,"time",SimpleNamespace(monotonic=lambda:t.t,sleep=t.advance)))
        seen=[]
        checks=[]
        unexpected=[]
        live=False
        epoch=None
        original=ex.SerialDriver._check_read
        def precise(driver,bus,reg):
            if live and len(seen)==len(rows) and bus.port=="COM5" and reg==1:
                # Preserve host/USB delay preceding the withheld request. The
                # logged send guard was 29.432 ms before the old pump deadline.
                t.t=epoch+rows[1575-1569][1]/1e6+.500-.029432
                if branch=="late": t.t+=.132
                original(driver,bus,reg)
                checks.append(round(bus.timeout*1000,3))
                return
            original(driver,bus,reg)
        self.enterContext(patch.object(ex.SerialDriver,"_check_read",precise))
        def simulate(port,reg,tx,a):
            nonlocal live,epoch
            if tx[1]==6:
                live=(port=="COM4" and reg==4 and tx[4:6]==bytes(2) and t.runner.status.get("phase")=="delivery")
                return a
            if not live or (epoch is None and port=="COM5"):
                t.t+=.026
                return a
            if epoch is None:
                epoch=t.t-rows[0][0]/1e6
            if len(seen)<len(rows):
                start,end,expected,query,rx=rows[len(seen)]
                if (port,tx)!=(expected,query):
                    unexpected.append((len(seen),reg,tx.hex(),query.hex()))
                    raise AssertionError(unexpected[-1])
                seen.append(tx)
                t.t=epoch+end/1e6
                return rx
            live=False
            if port=="COM5" and reg==1:
                if branch=="wrong":return mb.frame(bytes.fromhex("80 03 04 00 08 00 08"))
                if branch=="silent":return b""
            t.t+=.023
            return a
        t.rig.filter=simulate
        t.runner.start(t.project,t.acks,x1_check=t.check)
        t.runner.thread.join(4)
        s=t.runner.snapshot()
        self.assertFalse(t.runner.thread.is_alive())
        self.assertEqual(unexpected,[])
        self.assertEqual(len(seen),19)
        self.assertEqual(len(checks),1)
        self.assertEqual(t.commands.count(("COM4",4,50)),1)
        self.assertEqual(t.commands.count(("COM4",8,0)),int(branch!="ok" or version=="0.8.2"))
        self.assertEqual(s["lastPumpReadRetry"]["transaction"]["register"],7)
        if version=="0.8.2":
            self.assertEqual(checks,[29.432])
            self.assertEqual(s["faultTransaction"]["errorClass"],"ReadBudgetError")
            self.assertEqual(s["faultDevice"],"valve")
            self.assertTrue(s["stopAcknowledged"])
        elif branch!="late":
            self.assertGreater(checks[0],100)
        completed=version==VERSION and (branch=="ok" or (branch in ("silent","late") and opt))
        self.assertEqual(s["state"],"completed" if completed else "fault",(s.get("error"),str(s.get("lastCommFailure"))[-180:]))
        self.assertEqual(t.commands.count(("COM4",4,0)),1+int(completed))
        self.assertEqual(t.commands.count(("COM4",4,60)),int(completed))
        self.assertEqual(s.get("autoCommResumeCount",0),int(completed and branch!="ok"))
        self.assertEqual(s["chipRinseVolumeUl"],60 if completed else 0)
        if branch=="ok" and version==VERSION:
            self.assertEqual(s["lastPumpReadRetry"]["reason"],"verified_after_retry")
    def test_previous_deadline(self):self.replay("0.8.2")
    def test_timely_new_valve_reply(self):self.replay()
    def test_timely_with_opt_in_no_stop(self):self.replay(opt=True)
    def test_no_reply_opted_in(self):self.replay(branch="silent",opt=True)
    def test_still_no_reply_no_permission(self):self.replay(branch="silent")
    def test_wrong_port_blocks(self):self.replay(branch="wrong",opt=True)
    def test_valve_original_deadline_still_enforced(self):self.replay(branch="late")
