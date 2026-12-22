"""Integration tests of RC3 stage selection and archival on two mocked RTU links."""
import json
from hashlib import sha256
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import modbus
from desktop import rc_recover as rc, rc_route, rc_steps
from desktop.model import default_project
import test_rc_recover as fixtures


class CloseWaste(TestCase):
    def setUp(self):
        t = self.t = fixtures.RecoveryCase()
        self.addCleanup(t.doCleanups)
        t.setUp()
        t.pending()
        marker = json.loads(t.stroke.read_bytes())
        marker.update(port=1, start=0, target=100, rate=60)
        self.original = json.dumps(marker).encode()
        t.stroke.write_bytes(self.original)
        t.pump.update({3:34, 4:100, 7:1, 8:0})
        t.valve.update({1:0, 2:0})
        self.app = SimpleNamespace(preview=False, wiring="isolated", project=default_project())
        self.writes = []

    def test_technical_note_omits_usb_and_run_identifiers(self):
        t=self.t
        r=t.check()
        for use_zh in (True, False):
            note=rc_steps.support_note(r, lambda zh,en: zh if use_zh else en)
            for expected in ("P0","34","100","0x0100","0x0200"):
                self.assertIn(expected,note)
            for token in ("COM4","COM5","mock-","manual-pump", "hardware_id"):
                self.assertNotIn(token,note)
        t.pump[4]=34
        with self.assertRaises(ValueError):
            rc_steps.support_note(t.check(),lambda zh,en:zh)

    def tearDown(self):
        self.assertTrue(all(w.closed for w in self.t.rig.wires))
        self.assertEqual(self.t.rig.writes, self.writes)

    def stage(self, reading):
        return rc_steps.stage(self.app, self.t.root, reading)

    def route(self):
        r = self.t.check()
        self.assertEqual(self.stage(r), "route_waste")
        self.writes.append(("COM5", modbus.write_request(128, 2, 8)))
        rc_route.select_waste(*self.t.args(), r, confirmed=True, pressure_clear=True,
                              waste_clear=True, allow_x1=True)
        self.assertEqual(self.t.rig.writes, self.writes)

    def reconciled(self, pos=0):
        self.route()
        # External change in the fake register image, never a pump command.
        self.t.pump.update({3:pos,4:pos})
        r = self.t.check()
        self.assertEqual(self.stage(r), "close_waste")
        return r

    def close(self, r, **kwargs):
        options = dict(confirmed=True, port_confirmed=True, zero_known=True, allow_x1=True)
        return rc.close_waste(*self.t.args(), r, **{**options, **kwargs})

    def archive(self, r):
        t = self.t
        before = len(t.rig.frames)
        self.close(r)
        checks = t.rig.frames[before:]
        self.assertTrue(all(frame[1] == 3 for _, frame in checks))
        for port, register in (("COM4", 3), ("COM4", 7), ("COM5", 1)):
            self.assertGreaterEqual(checks.count((port, modbus.read_request(128,register,2))),2)
        self.assertFalse(t.stroke.exists())
        records = list(t.root.glob("manual-waste-*.review.json"))
        self.assertEqual(len(records),1)
        info = json.loads(records[0].read_bytes())
        self.assertEqual((info["event"],info["outcome"],info["originalPort"]),
                         ("manual_p8_review","interrupted",1))
        self.assertFalse(info["resumed"] or info["deviceWrites"])
        self.assertEqual(info["pendingSHA256"],sha256(self.original).hexdigest())
        self.assertEqual((t.root/info["pendingFile"]).read_bytes(),self.original)
        state = info["readback"]
        self.assertEqual((state["port"], state["valveTarget"], state["positionUl"], state["targetUl"]),
                         (8,8,r.position,r.target))
        with self.assertRaises(ValueError):
            self.close(r)

    def test_p8_stale_no_archive_no_pump_no_resume(self):
        t = self.t
        self.route()
        for lang in ("zh","en"):
            r = rc.inspect(*t.args()[:-1],lang)
            self.assertEqual((r.position,r.target,r.port),(34,100,8))
            self.assertEqual(self.stage(r),"match_current")
            self.assertFalse(r.can_unlock or r.can_drain or r.can_close_reset)
            for action in (self.close,t.dispense,t.release):
                with self.assertRaises(ValueError):
                    action(r)
        self.assertEqual(t.stroke.read_bytes(),self.original)
        self.assertFalse(list(t.root.glob("manual-waste-*")))

    def test_external_zero_archive_only(self):
        self.archive(self.reconciled())
        r = self.t.check()
        self.assertEqual((r.kind,r.position,r.target,r.port),("idle",0,0,8))
        self.assertEqual(self.stage(r),"")
        self.assertFalse(r.can_drain)

    def test_stationary_archive_then_separate_explicit_idle_drain(self):
        t = self.t
        self.archive(self.reconciled(34))
        r = t.check()
        self.assertEqual((r.kind,r.position,r.target,r.port),("idle",34,34,8))
        self.assertTrue(r.can_drain)
        self.assertEqual(t.rig.writes,self.writes)
        with self.assertRaises(ValueError):
            t.dispense(r,isolated=False)
        self.assertEqual(t.rig.writes,self.writes)
        self.writes.extend([("COM4",modbus.write_request(128,7,1)),
                            ("COM4",modbus.write_request(128,4,0))])
        result = t.dispense(r)
        self.assertTrue(result.passed,result.summary)
        final = t.check()
        self.assertEqual((final.kind,final.port,final.position,final.target),("idle",8,0,0))

    def test_no_archive_from_arbitrary_p8_or_missing_receipt(self):
        t = self.t
        for pos in (0,34):
            with patch.dict(t.valve,{1:8,2:8}), patch.dict(t.pump,{3:pos,4:pos}):
                r = t.check()
                self.assertNotEqual(self.stage(r),"close_waste")
                with self.assertRaises(ValueError):
                    self.close(r)
        r = self.reconciled()
        arrival, = t.root.glob("manual-p8-*.arrival.json")
        arrival.rename(t.root/"saved-arrival.json")
        self.assertNotEqual(self.stage(r),"close_waste")
        with self.assertRaises(ValueError):
            self.close(r)
        self.assertEqual(t.stroke.read_bytes(),self.original)

    def test_unexpected_motion_speed_and_position_never_authorize_closure(self):
        t = self.t
        self.route()
        for values in ({3:33,4:33},{3:34,4:34,7:2},{3:0,4:0,8:1},{3:100,4:100}):
            with self.subTest(values=values), patch.dict(t.pump,values):
                r = t.check()
                self.assertEqual(self.stage(r),"" if values.get(8) else "changed")
                with self.assertRaises(ValueError):
                    self.close(r)
        self.assertEqual(t.stroke.read_bytes(),self.original)

    def test_explicit_operator_confirmations_mandatory(self):
        r = self.reconciled()
        for key in ("confirmed","zero_known","port_confirmed","allow_x1"):
            for value in (1,False,None):
                with self.subTest(key=key,value=value), self.assertRaises(ValueError):
                    self.close(r,**{key:value})
        self.assertEqual(self.t.stroke.read_bytes(),self.original)

    def test_rewire_or_change_device_after_preview(self):
        t = self.t
        r = self.reconciled()
        for obj, changes in ((t.rig.ports[1], {"location":"other"}), (t.cfg["pump"],{"port":"COM5"}),
                             (t.valve,{29:8}), (t.pump,{31:2}), (t.valve,{1:1,2:1}), (t.pump,{3:34,4:34})):
            with self.subTest(changes=changes), patch.dict(obj,changes), self.assertRaises((ValueError,modbus.ModbusError)):
                self.close(r)
        self.assertEqual(t.stroke.read_bytes(),self.original)

    def test_replacement_marker_even_same_bytes_rejected(self):
        t = self.t
        r = self.reconciled()
        t.stroke.rename(t.root/"old-stroke.json")
        t.stroke.write_bytes(self.original)
        for previous in (r,t.check()):
            self.assertNotEqual(self.stage(previous),"close_waste")
            with self.assertRaises(ValueError):
                self.close(previous)
        self.assertTrue(t.stroke.exists())

    def test_changed_receipt_during_archive_blocks_rename(self):
        t = self.t
        r = self.reconciled(34)
        arrival, = t.root.glob("manual-p8-*.arrival.json")
        original = rc.write_new
        def replace_receipt(path,data):
            original(path,data)
            arrival.write_bytes(b"{}")
        with patch.object(rc,"write_new",replace_receipt), self.assertRaises(ValueError):
            self.close(r)
        self.assertEqual(t.stroke.read_bytes(),self.original)
        self.assertFalse(list(t.root.glob("manual-waste-*.pending.json")))

    def test_cancel_before_and_during_archive_blocks_rename(self):
        t = self.t
        r = self.reconciled(34)
        t.cancel.set()
        with self.assertRaises(InterruptedError):
            self.close(r)
        t.cancel.clear()
        original = rc.write_new
        def cancel(path,data):
            original(path,data)
            t.cancel.set()
        with patch.object(rc,"write_new",cancel), self.assertRaises(InterruptedError):
            self.close(r)
        self.assertEqual(t.stroke.read_bytes(),self.original)
        self.assertFalse(list(t.root.glob("manual-waste-*.pending.json")))

    def test_wrong_mapping_shared_or_preview_cannot_start_selection(self):
        r = self.t.check()
        with patch.dict(self.app.project["ports"][-1],{"role":"reagent"}):
            self.assertEqual(self.stage(r),"mapping")
        for key, value in (("preview",True), ("wiring","shared")):
            with patch.object(self.app,key,value):
                self.assertEqual(self.stage(r),"")
        self.assertEqual(self.stage(None),"")

    def test_lost_echo_stages_no_new_selection(self):
        t = self.t
        t.rig.write_reply = lambda frame:b""
        with self.assertRaises(ValueError):
            self.route()
        r = t.check()
        self.assertEqual(self.stage(r),"review_waste")
        with patch.dict(t.valve,{1:0,2:0}):
            self.assertEqual(self.stage(t.check()),"used")
        rc_route.confirm_arrival(*t.args(), r, confirmed=True, pressure_clear=True,
                                 waste_clear=True, allow_x1=True)
        self.assertEqual(self.stage(t.check()),"match_current")

