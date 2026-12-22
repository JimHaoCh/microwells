"""Reboot at P0 after a distinct, echoed fixed-port home. In-memory transports only."""
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import json
import unittest
from unittest.mock import patch

import executor
import hardware
import manual034
import modbus
import run_record
import test_waste052 as fx
from desktop import p0_review062 as review, recovery051 as svc, rc_recover as rc, resume060

CONSENT=dict(confirmed=True,zero_known=True,stopped_before_power_off=True,port_confirmed=True,allow_x1=True)

class Reboot(unittest.TestCase):
    def setUp(self):
        self.t=t=fx.WasteRoute()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.addCleanup(t.tearDown)
        t.pump.update({3:119,4:120,7:2,8:0})
        before=t.incident(port=2,requestedTargetUl=120,requestedRateUlMin=120)
        # Reconstruct the legacy receipt with the original field names only.
        with rc._checked_reading(*t.args(),service=True) as r:
            with patch.object(svc,'VERSION','0.6.0'):
                d,stamp=svc._commit(t.root,r,'home')
                self.key=d['id']
                self.receipt=svc._file(t.root,self.key,'result')
                run_record.write_new(self.receipt,run_record.encoded(dict(event='unconfirmed',
                    timeUtc=svc._now(),intentSHA256=stamp[0],targetAcknowledged=True,
                    stopReply=None,samples=0,detail='Recovery conditions changed.',trace=[])))
                svc._audit(r,self.key,'unconfirmed',action='home',acknowledged=True,stopReply=None,verifiedSamples=0)
        t.valve.update({1:0,2:0})
        t.pump.update({3:0,4:0,7:2,8:0})
        self.r=t.restart()
        self.marker=t.root/svc.PENDING
        self.audit=t.root/'runs'/(t.run_id+'.recovery.jsonl')
        self.log=t.root/'runs'/(t.run_id+'.jsonl')
        self.snapshot=t.root/'runs'/(t.run_id+'.snapshot.json')
        self.reviewed=svc._file(t.root,self.key,'reviewed')
        self.assertTrue(review.assess(t.root,self.r,'zh')[0])
        self.assertFalse(t.rig.writes)
        t.rig.frames.clear()

    def tearDown(self):
        self.assertFalse(self.t.rig.writes)
        self.assertTrue(all(f[1]==3 for _,f in self.t.rig.frames))
        self.t.runner.shutdown()

    def perform(self,**kw):
        return review.close(*self.t.args(),self.r,**{**CONSENT,**kw})

    def blocked(self):
        self.assertTrue(self.t.runner.snapshot()['recoveryRequired'])
        self.assertTrue(self.t.runner.record.marker.exists())
        self.assertTrue(self.marker.exists())
        self.assertFalse(self.reviewed.exists())

    def test_reboot_archives_interruption_not_success(self):
        t=self.t
        before={p:p.read_bytes() for p in (self.snapshot,self.log,self.receipt,svc._file(t.root,self.key,'intent'))}
        old=self.marker.read_bytes()
        self.assertIn('P2',review.assess(t.root,self.r,'en')[1])
        self.assertFalse(t.rig.frames)
        self.assertFalse(self.r.can_unlock or self.r.can_drain or self.r.can_close_reset)
        self.assertEqual(t.options(self.r),())
        self.assertIn('中斷',self.perform())
        self.assertGreaterEqual(sum(f==modbus.read_request(128,3,2) for _,f in t.rig.frames),4)
        self.assertEqual(self.reviewed.read_bytes(),old)
        self.assertFalse(t.runner.snapshot()['recoveryRequired'])
        self.assertFalse(t.runner.record.marker.exists() or self.marker.exists())
        self.assertEqual(before,{p:p.read_bytes() for p in before})
        log=t.runner.archive(t.run_id)
        self.assertEqual(log['archiveState'],'incomplete')
        self.assertEqual(log['summary']['state'],'fault')
        self.assertEqual([v['kind'] for v in log['recoveryEvents']],
                         ['service_intent','service_unconfirmed','service_p0_review','recovery_verified'])
        event=log['recoveryEvents'][-2]
        self.assertEqual((event['originalPort'],event['valvePort'],event['positionUl'],event['deviceWrites']),(2,0,0,0))
        self.assertEqual(event['resultSHA256'],sha256(before[self.receipt]).hexdigest())
        self.assertFalse(event['resumed'])
        self.assertTrue(event['stoppedBeforePowerOff'])
        proposal=resume060.preview(t.runner,t.project,'isolated')
        self.assertFalse(proposal['eligible'])
        self.assertIsNone(proposal['candidate'])
        self.assertEqual(t.restart().kind,'idle')
        with self.assertRaises(ValueError):
            self.perform()

    def test_no_implicit_confirmation(self):
        with self.assertRaises(ValueError):
            review.close(*self.t.args(),self.r)
        for key in CONSENT:
            for bad in (None,False,1,'yes'):
                with self.subTest(key=key,value=bad),self.assertRaises(ValueError):
                    self.perform(**{key:bad})
        self.assertFalse(self.t.rig.frames)
        self.blocked()

    def test_refuse_manual_or_nonzero_or_moving(self):
        for delta in ({'kind':'manual'},{'kind':'idle'},{'kind':'drain'},{'target':1},{'position':1},
                      {'port':2},{'port':False},{'motion':1},{'alarm':1},{'x1':False},{'can_unlock':True}):
            different=replace(self.r,**delta)
            self.assertFalse(review.assess(self.t.root,different,'en')[0])
            with self.assertRaises(ValueError):
                review.close(*self.t.args(),different,**CONSENT)
        self.blocked()

    def test_change_before_fresh_samples(self):
        for role,reg,val in [('COM4',3,1),('COM4',4,1),('COM4',8,1),('COM4',31,1),
                             ('COM5',31,2),('COM5',2,1),('COM5',29,8)]:
            t=self.t
            old=t.rig.words[role][reg]
            t.rig.words[role][reg]=val
            try:
                with self.subTest(role=role,reg=reg),self.assertRaises((ValueError,modbus.ModbusError)):
                    self.perform()
            finally:
                t.rig.words[role][reg]=old
            self.blocked()

    def test_loss_during_fresh_inspection(self):
        reply=self.t.rig.reply
        def lose(port,frame):
            data=reply(port,frame)
            return b'' if len(self.t.rig.frames)>=11 else data
        with patch.object(self.t.rig,'reply',lose),self.assertRaises(modbus.NoResponse):
            self.perform()
        self.blocked()

    def test_new_usb_location_or_swapped_com(self):
        self.t.rig.ports[0]['location']='moved'
        with self.assertRaises((ValueError,hardware.HardwareError)):
            self.perform()
        self.blocked()

    def test_cancelled_before_start(self):
        self.t.cancel.set()
        with self.assertRaises(InterruptedError):
            self.perform()
        self.assertFalse(self.t.rig.frames)
        self.blocked()

    def test_receipt_changed_after_consent(self):
        altered=json.loads(self.receipt.read_bytes())
        altered['detail']='different'
        self.receipt.write_bytes(run_record.encoded(altered))
        with self.assertRaises(ValueError):
            self.perform()
        self.blocked()

    def test_missing_echo_or_unequal_document(self):
        orig=json.loads(self.receipt.read_bytes())
        for delta in ({'targetAcknowledged':False},{'targetAcknowledged':1},{'intentSHA256':'1'*64},
                      {'samples':2},{'event':'readback'}):
            self.receipt.write_bytes(run_record.encoded({**orig,**delta}))
            self.assertFalse(review.assess(self.t.root,self.t.read(),'en')[0])
        self.blocked()

    def test_manual_marker_blocks_old_reading(self):
        for file in ('manual-pump.pending','manual-valve.pending'):
            p=self.t.root/file
            p.write_bytes(b'pending')
            with self.assertRaises(ValueError):
                self.perform()
            p.unlink()
        self.blocked()

    def test_bad_data_or_stale_approval_does_not_release(self):
        for f in (self.t.root/svc.EPOCH,self.audit,self.snapshot,self.log,self.marker,
                  svc._file(self.t.root,self.key,'intent'),self.receipt):
            old=f.read_bytes()
            f.write_bytes(b'invalid')
            with self.subTest(name=f.name),self.assertRaises(ValueError):
                self.perform()
            f.write_bytes(old)
            self.blocked()

    def test_replacement_result_mid_review_is_blocked(self):
        def mutate(port,reg,n):
            if port=='COM4' and reg==3:
                doc=json.loads(self.receipt.read_bytes())
                self.receipt.write_bytes(run_record.encoded({**doc,'detail':'new data'}))
        self.t.rig.on_read=mutate
        with self.assertRaises(ValueError):
            self.perform()
        self.blocked()

    def test_no_review_record_on_storage_failure(self):
        with patch.object(review,'write_new',side_effect=OSError('readonly')),self.assertRaises(OSError):
            self.perform()
        self.blocked()

    def test_crash_between_archive_and_final_check_keeps_auto_lock(self):
        t=self.t
        with patch.object(svc,'_finish',side_effect=OSError('I/O')),self.assertRaises(ValueError):
            self.perform()
        self.assertTrue(t.runner.snapshot()['recoveryRequired'])
        self.assertTrue(t.runner.record.marker.exists())
        self.assertTrue(self.reviewed.exists())
        new=t.restart()
        self.assertFalse(t.runner.archive(t.run_id)['archiveState']=='complete')
        self.assertTrue(new.can_unlock)
        with self.assertRaises(ValueError):
            self.perform()
        rc.unlock(*t.args(),new,confirmed=True,zero_known=True,allow_x1=True)
        self.assertFalse(t.runner.record.marker.exists())
        self.assertEqual(t.runner.archive(t.run_id)['archiveState'],'incomplete')

    def test_cross_run_result_never_consumed(self):
        cfg,wiring,root,runner,cancel,lang=self.t.args()
        other=executor.Runner(storage=root)
        with self.assertRaises(ValueError):
            review.close(cfg,wiring,root,other,cancel,lang,self.r,**CONSENT)
        self.blocked()
