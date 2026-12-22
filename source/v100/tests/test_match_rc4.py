"""RC4 Set Pos safety regression tests using two synthetic UARTs only."""
from dataclasses import replace
import json
from unittest import TestCase
from unittest.mock import patch

import executor
import manual034
import modbus
import pump036
from desktop import rc_match as match, rc_route
import test_rc_recover as fixtures


class MatchCurrent(TestCase):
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
        rc_route.select_waste(*t.args(), t.check(), confirmed=True, pressure_clear=True,
                              waste_clear=True, allow_x1=True)
        t.rig.frames.clear()
        self.r = t.check()
        self.intent, self.result = match._paths(t.root, self.r)
        self.setpos = ("COM4", modbus.write_request(128, 4, 34))
        self.stop = ("COM4", modbus.write_request(128, 8, 0))
        self.opts = dict(confirmed=True, zero_known=True, primed=True, route_clear=True, allow_x1=True)

    def act(self, reading=None, **kw):
        return match.match_current(*self.t.args(), reading or self.r, **{**self.opts, **kw})

    def tearDown(self):
        self.assertTrue(all(w.closed for w in self.t.rig.wires))
        self.assertIn(self.t.rig.writes, [[], [self.setpos], [self.setpos, self.stop]])
        self.assertEqual(self.t.stroke.read_bytes(), self.raw)

    def test_one_position_write_and_independent_archive(self):
        t = self.t
        self.assertTrue(match.eligible(t.root, self.r))
        self.assertFalse(match.attempted(t.root, self.r))
        def assert_intent(port, reg, value, frame):
            self.assertTrue(self.intent.exists())
            self.assertEqual(json.loads(self.intent.read_bytes())["request"], frame.hex())
            self.assertFalse(self.result.exists())
            return frame
        t.rig.after_write = assert_intent
        self.assertIn("34", self.act())
        self.assertEqual(t.rig.writes, [self.setpos])
        frames = t.rig.frames[t.rig.frames.index(self.setpos)+1:]
        for port, reg in [("COM5",1), ("COM4",3), ("COM4",7)]:
            self.assertGreaterEqual(frames.count((port,modbus.read_request(128,reg,2))), 2)
        proof = json.loads(self.result.read_bytes())
        self.assertTrue(proof["acknowledged"] and proof["verified"])
        self.assertTrue(match.attempted(t.root, self.r))
        self.assertFalse(match.eligible(t.root, self.r))
        r = t.check()
        self.assertTrue(rc_route.stationary_bound(t.root, r))
        self.assertFalse(r.can_unlock or r.can_drain or match.eligible(t.root, r))
        with self.assertRaises(ValueError):
            self.act(r)

    def test_explicit_confirmations_exact_boolean_and_no_arbitrary_target(self):
        for name in self.opts:
            for value in (False, None, 1, "yes"):
                with self.subTest(name=name, value=value), self.assertRaises(ValueError):
                    self.act(**{name:value})
        for name in ("target", "rate", "port", "volume"):
            with self.assertRaises(TypeError):
                self.act(**{name:10})
        self.assertEqual(self.t.rig.writes, [])

    def test_wrong_profile_and_missing_proof(self):
        t = self.t
        for r in (None, replace(self.r, original_port=2), replace(self.r, kind="run"),
                  replace(self.r, _evidence=None), replace(self.r, x1=False), replace(self.r, port=0)):
            self.assertFalse(match.eligible(t.root, r))
        arrival = rc_route._paths(t.root, self.r)[1]
        arrival.write_bytes(b"{}")
        self.assertFalse(match.eligible(t.root, self.r))
        with self.assertRaises(ValueError):
            self.act()
        self.assertEqual(t.rig.writes, [])

    def test_device_changes_before_confirmation(self):
        t = self.t
        for device, changes in ((t.pump,{3:35}),(t.pump,{4:34}),(t.pump,{7:2}),(t.pump,{8:1}),
                                (t.pump,{30:257}),(t.pump,{31:1}),(t.valve,{1:7,2:7}),
                                (t.valve,{2:7}),(t.valve,{29:8}),(t.rig.ports[0],{"location":"other"})):
            with self.subTest(changes=changes), patch.dict(device,changes), self.assertRaises(Exception):
                self.act()
        self.assertFalse(self.intent.exists())
        self.assertEqual(t.rig.writes, [])

    def test_lost_echo_stops_and_blocks_retry_after_restart(self):
        t = self.t
        t.rig.after_write = lambda port,reg,value,frame: b"" if reg == 4 else frame
        with self.assertRaisesRegex(ValueError, "STOP"):
            self.act()
        self.assertEqual(t.rig.writes,[self.setpos,self.stop])
        proof = json.loads(self.result.read_bytes())
        self.assertFalse(proof["acknowledged"] or proof["verified"])
        self.assertTrue(proof["stopAcknowledged"])
        t.pump[4] = 100
        t.runner = executor.Runner(storage=t.root)
        r = t.check()
        self.assertTrue(rc_route.verified(t.root,r))
        self.assertFalse(match.eligible(t.root,r))
        with self.assertRaises(ValueError):
            self.act(r)
        self.assertEqual(t.rig.writes,[self.setpos,self.stop])

    def test_drift_on_second_sample_stops_after_handles_close(self):
        t = self.t
        reads = 0
        def divert(port,reg,count):
            nonlocal reads
            if port == "COM5" and reg == 1 and t.rig.writes:
                reads += 1
                if reads == 2:
                    t.pump[3] = 35
        t.rig.on_read = divert
        stop = pump036._stop
        def checked_stop(*args):
            self.assertTrue(all(w.closed for w in t.rig.wires))
            return stop(*args)
        with patch.object(pump036, "_stop", checked_stop), self.assertRaisesRegex(ValueError,"STOP"):
            self.act()
        self.assertEqual(t.rig.writes,[self.setpos,self.stop])
        self.assertFalse(json.loads(self.result.read_bytes())["verified"])

    def test_stale_target_despite_echo_triggers_stop(self):
        t = self.t
        def stale(port,reg,value,frame):
            if reg == 4:
                t.pump[4] = 100
            return frame
        t.rig.after_write = stale
        with self.assertRaisesRegex(ValueError,"STOP"):
            self.act()
        self.assertEqual(t.rig.writes,[self.setpos,self.stop])
        proof = json.loads(self.result.read_bytes())
        self.assertTrue(proof["acknowledged"])
        self.assertFalse(proof["verified"])

    def test_alarm_after_write_stops(self):
        t = self.t
        def alarm(port,reg,value,frame):
            t.pump[31] = 1
            return frame
        t.rig.after_write = alarm
        with self.assertRaisesRegex(ValueError,"STOP"):
            self.act()
        self.assertEqual(t.rig.writes,[self.setpos,self.stop])

    def test_motion_after_write_stops_even_if_stop_echo_lost(self):
        t = self.t
        def moving(port,reg,value,frame):
            if reg == 4:
                t.pump[8] = 1
                return frame
            return b""
        t.rig.after_write = moving
        with self.assertRaisesRegex(ValueError,"STOP 未確認"):
            self.act()
        self.assertEqual(t.rig.writes,[self.setpos,self.stop])
        self.assertFalse(json.loads(self.result.read_bytes())["stopAcknowledged"])

    def test_cancel_while_arming_durable_no_write(self):
        t = self.t
        write = match.write_new
        def cancel(*args):
            write(*args)
            t.cancel.set()
        with patch.object(match,"write_new",cancel), self.assertRaises(InterruptedError):
            self.act()
        t.cancel.clear()
        self.assertTrue(match.attempted(t.root,t.check()))
        self.assertFalse(self.result.exists())
        self.assertEqual(t.rig.writes,[])

    def test_cancel_after_frame_triggers_stop(self):
        t = self.t
        def cancel(port,reg,value,frame):
            t.cancel.set()
            return frame
        t.rig.after_write = cancel
        with self.assertRaisesRegex(ValueError,"STOP"):
            self.act()
        self.assertEqual(t.rig.writes,[self.setpos,self.stop])

    def test_competing_marker_at_transport_prevents_command(self):
        t = self.t
        write = match.write_new
        def change(*args):
            write(*args)
            (t.root/manual034.PENDING).write_bytes(b"{}")
        with patch.object(match,"write_new",change), self.assertRaises(ValueError):
            self.act()
        self.assertEqual(t.rig.writes,[])

    def test_no_command_if_attempt_cannot_be_logged(self):
        with patch.object(match,"write_new",side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.act()
        self.assertEqual(self.t.rig.writes,[])
