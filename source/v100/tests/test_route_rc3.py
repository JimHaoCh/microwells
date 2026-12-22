"""RC3 valve-only recovery tests. All USB adapters and both UARTs are fakes."""
from dataclasses import replace
import json
from unittest import TestCase
from unittest.mock import patch

import executor
import manual034
import modbus
from desktop import rc_route as route
import test_rc_recover as fixtures


class ValveOnly(TestCase):
    def setUp(self):
        t = self.t = fixtures.RecoveryCase()
        self.addCleanup(t.doCleanups)
        t.setUp()
        t.pending()
        data = json.loads(t.stroke.read_bytes())
        data.update(start=0, target=100, port=1, rate=60)
        self.raw = json.dumps(data).encode()
        t.stroke.write_bytes(self.raw)
        t.pump.update({3:34, 4:100, 7:1, 8:0})
        t.valve.update({1:0, 2:0})
        self.initial = t.check()
        self.only = [("COM5", modbus.write_request(128, 2, 8))]

    def tearDown(self):
        self.assertTrue(all(w.closed for w in self.t.rig.wires))
        self.assertIn(self.t.rig.writes, [[], self.only])
        self.assertTrue(self.t.stroke.exists())

    def act(self, r=None, review=False, **kwargs):
        r = self.initial if r is None else r
        options = dict(confirmed=True, pressure_clear=True, waste_clear=True, allow_x1=r.x1)
        method = route.confirm_arrival if review else route.select_waste
        return method(*self.t.args(), r, **{**options, **kwargs})

    def test_only_valve_two_readbacks_and_persistent_receipt(self):
        t = self.t
        self.assertTrue(route.eligible(self.initial))
        self.assertFalse(route.attempted(t.root,self.initial))
        self.assertIn("P8", self.act())
        self.assertEqual(t.rig.writes, self.only)
        frames = t.rig.frames[t.rig.frames.index(self.only[0])+1:]
        for port, reg in [("COM5",1), ("COM4",3), ("COM4",7)]:
            self.assertEqual(frames.count((port,modbus.read_request(128,reg,2))), 2)
        self.assertEqual(t.stroke.read_bytes(), self.raw)
        t.runner = executor.Runner(storage=t.root)
        r = t.check()
        self.assertEqual((r.position,r.target,r.port),(34,100,8))
        self.assertTrue(route.attempted(t.root, r))
        self.assertTrue(route.verified(t.root, r))
        self.assertTrue(route.receipt_bound(t.root, r))
        self.assertFalse(route.can_confirm(t.root, r) or route.eligible(r))
        t.pump.update({3:0,4:0})
        self.assertFalse(route.verified(t.root, t.check()))
        self.assertTrue(route.receipt_bound(t.root, t.check()))
        t.pump.update({8:1})
        self.assertFalse(route.receipt_bound(t.root, t.check()))

    def test_type_eight_and_already_stopped_at_target(self):
        t = self.t
        t.valve[29] = 8
        data = json.loads(self.raw)
        data["identities"][1][2] = 8
        t.stroke.write_text(json.dumps(data), encoding="utf-8")
        t.pump[4] = 34
        self.assertIn("P8", self.act(t.check()))
        self.assertTrue(route.verified(t.root, t.check()))

    def test_confirmations_mandatory_exact_boolean(self):
        for name in ("confirmed", "pressure_clear", "waste_clear", "allow_x1"):
            for value in (False,None,1,"yes"):
                with self.subTest(name=name,value=value), self.assertRaises(ValueError):
                    self.act(**{name:value})
        self.assertEqual(self.t.rig.writes, [])

    def test_no_arbitrary_port_or_pump_command(self):
        for key in ("target", "rate", "port", "volume"):
            with self.assertRaises(TypeError):
                self.act(**{key:1})
        self.assertFalse(route.eligible(replace(self.initial, kind="drain")))
        self.assertFalse(route.eligible(replace(self.initial, kind="run")))
        self.assertFalse(route.eligible(replace(self.initial, _evidence=None)))
        self.assertEqual(self.t.rig.writes, [])

    def test_nonzero_pump_out_of_stroke_or_changing_blocks(self):
        t = self.t
        for values in ({3:0}, {3:102}, {3:150,4:150}, {4:90}, {8:1}):
            with self.subTest(values=values), patch.dict(t.pump,values):
                self.assertFalse(route.eligible(t.check()))
                with self.assertRaises(ValueError):
                    self.act()
        self.assertEqual(t.rig.writes, [])

    def test_no_p8_proof_without_this_generation_and_both_files(self):
        t = self.t
        t.valve.update({1:8,2:8})
        self.assertFalse(route.can_confirm(t.root,t.check()))
        self.assertFalse(route.verified(t.root,t.check()))
        self.assertFalse(route.receipt_bound(t.root,t.check()))
        t.valve.update({1:0,2:0})
        self.act()
        r = t.check()
        intent, arrival = route._paths(t.root,r)
        for path in (arrival, intent):
            data = path.read_bytes()
            path.write_bytes(data[:12])
            self.assertFalse(route.verified(t.root,r))
            self.assertFalse(route.can_confirm(t.root,r))
            path.write_bytes(data)
        t.stroke.rename(t.root / "archived.json")
        t.stroke.write_bytes(self.raw)
        self.assertFalse(route.verified(t.root,r))
        self.assertFalse(route.receipt_bound(t.root,t.check()))

    def test_read_only_review_after_lost_echo_still_locks_stroke(self):
        t = self.t
        t.rig.write_reply = lambda request: b""
        with self.assertRaises(ValueError):
            self.act()
        self.assertTrue(route.attempted(t.root,self.initial))
        r = t.check()
        self.assertFalse(route.verified(t.root,r))
        self.assertTrue(route.can_confirm(t.root,r))
        with self.assertRaises(ValueError):
            self.act(r, review=True, pressure_clear=False)
        t.pump[3] = 36
        self.assertFalse(route.can_confirm(t.root,t.check()))
        with self.assertRaises(ValueError):
            self.act(r, review=True)
        t.pump[3] = 34
        before = len(t.rig.frames)
        self.assertIn("P8",self.act(r, review=True))
        self.assertTrue(all(f[1] == 3 for p,f in t.rig.frames[before:]))
        self.assertTrue(route.verified(t.root,t.check()))
        self.assertEqual(self.raw,t.stroke.read_bytes())
        with self.assertRaises(ValueError):
            self.act(r,review=True)

    def test_lost_ack_no_write_retry_even_after_restart_back_at_p0(self):
        t = self.t
        t.rig.write_reply = lambda request: b""
        with self.assertRaises(ValueError):
            self.act()
        t.runner = executor.Runner(storage=t.root)
        t.valve.update({1:0,2:0})
        r = t.check()
        self.assertTrue(route.attempted(t.root,r))
        self.assertFalse(route.can_confirm(t.root,r))
        with self.assertRaises(ValueError):
            self.act(r)
        self.assertEqual(t.rig.writes, self.only)

    def test_usb_changes_or_competing_marker_abort(self):
        t = self.t
        with patch.dict(t.rig.ports[1], {"location":"other"}), self.assertRaises(Exception):
            self.act()
        (t.root / manual034.PENDING).write_text("{}")
        with self.assertRaises(ValueError):
            self.act()
        self.assertEqual(t.rig.writes, [])

    def test_usb_change_during_arm_detected_before_write(self):
        t = self.t
        original = route.write_new
        def changed(*args):
            original(*args)
            t.rig.ports[0].update(location="changed")
        with patch.object(route,"write_new",changed), self.assertRaises(Exception):
            self.act()
        self.assertEqual(t.rig.writes, [])

    def test_prewrite_persistence_error_prevents_command(self):
        with patch.object(route,"write_new",side_effect=OSError("full")), self.assertRaises(OSError):
            self.act()
        self.assertEqual(self.t.rig.writes, [])

    def test_cancellation_during_arm_prevents_command(self):
        t = self.t
        original = route.write_new
        def arm(*args):
            original(*args)
            t.cancel.set()
        with patch.object(route,"write_new",arm), self.assertRaises(InterruptedError):
            self.act()
        self.assertEqual(t.rig.writes, [])

    def test_cancellation_after_write_leaves_unverified(self):
        t = self.t
        def stop(request):
            t.cancel.set()
            return request
        t.rig.write_reply = stop
        with self.assertRaises(ValueError):
            self.act()
        t.cancel.clear()
        self.assertEqual(t.rig.writes,self.only)
        self.assertFalse(route.verified(t.root,t.check()))

    def test_pump_moves_during_confirmation(self):
        t = self.t
        def move(request):
            t.pump[3] = 35
            return request
        t.rig.write_reply = move
        with self.assertRaises(ValueError):
            self.act()
        self.assertFalse(route.verified(t.root,t.check()))
        self.assertFalse(route.can_confirm(t.root,t.check()))

    def test_unexpected_valve_after_first_read(self):
        t = self.t
        reads = 0
        def divert(port,reg,count):
            nonlocal reads
            if port == "COM5" and reg == 1 and t.rig.writes:
                reads += 1
                if reads == 2:
                    t.valve.update({1:2,2:2})
        t.rig.on_read = divert
        with self.assertRaises(ValueError):
            self.act()
        self.assertEqual(t.rig.writes,self.only)
        self.assertFalse(route.verified(t.root,t.check()))

    def test_time_limit_blocks_without_retry(self):
        t = self.t
        with patch.object(manual034,"TIMEOUT",0), self.assertRaises(ValueError):
            self.act()
        self.assertEqual(t.rig.writes,self.only)
        self.assertFalse(route.verified(t.root,t.check()))

    def test_stationary_bound_only_at_original_position_and_speed(self):
        t = self.t
        self.act()
        self.assertFalse(route.stationary_bound(t.root,t.check()))
        t.pump[4] = t.pump[3]
        r = t.check()
        self.assertFalse(route.verified(t.root,r))
        self.assertTrue(route.stationary_bound(t.root,r))
        for values in ({3:0,4:0}, {3:33,4:33}, {7:2}, {8:1}):
            with self.subTest(values=values), patch.dict(t.pump,values):
                self.assertFalse(route.stationary_bound(t.root,t.check()))

    def test_original_p8_preserves_existing_manual_review_when_matching(self):
        t = self.t
        data = json.loads(self.raw)
        data["port"] = 8
        t.stroke.write_text(json.dumps(data), encoding="utf-8")
        self.act(t.check())
        r = t.check()
        self.assertIsNone(r.original_port)
        self.assertFalse(r.can_unlock)
        self.assertTrue(route.verified(t.root,r))
        t.pump[4] = t.pump[3]
        r = t.check()
        self.assertTrue(route.stationary_bound(t.root,r))
        self.assertTrue(r.can_unlock)

