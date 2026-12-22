"""Vendor IO_Modbus.txt L229–271. Reproduce target frames, never open real ports."""
from unittest import TestCase
import modbus
import test_pump036 as fixtures


class SetPositionTrace(TestCase):
    def setUp(self):
        self.t = t = fixtures.PumpStroke()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.addCleanup(t.tearDown)
        t.pump.update({3:34,4:34,7:1,8:0})
        t.valve.update({1:7,2:7})

    def test_trace_bytes_fixed_speed(self):
        t=self.t
        for goal,frame in [(125,"80060004007d163b"),(250,"8006000400fa5659"),(0,"800600040000d61a")]:
            if goal==0:
                t.valve.update({1:8,2:8})  # External test-fixture change, no valve TX
            p=t.verify()
            direction="aspirate" if goal>p.position else "dispense"
            result=t.move(p,direction,abs(goal-p.position),absolute_target=goal)
            self.assertTrue(result.passed,result.summary)
            self.assertEqual(t.rig.writes[-1],("COM4",bytes.fromhex(frame)))
            self.assertEqual(result.check.position,goal)
            self.assertIn("acknowledged",result.text("en"))
        self.assertEqual(len(t.rig.writes),3)
        self.assertEqual(modbus.write_request(128,4,34),bytes.fromhex("8006000400225603"))

    def test_absolute_target_must_match_delta_at_worker(self):
        t=self.t
        p=t.verify()
        for goal in [True,125.0,"125",126,34,-1,251]:
            t.blocked(t.move(p,volume=91,absolute_target=goal))
        t.blocked(t.call(absolute_target=34))

    def test_position_response_is_not_a_readback(self):
        t=self.t
        p=t.verify()
        def accept_only(port,reg,v,reply):
            if reg==4:
                t.pump[3]=34
                t.pump[4]=100
            return reply
        t.rig.after_write=accept_only
        out=t.move(p,volume=91,absolute_target=125)
        t.failed_move(out)
        t.writes((4,125),(8,0))
        self.assertIn("acknowledged",out.text("en"))
        self.assertFalse(out.passed)

    def test_speed_mismatch_requires_verified_speed_change(self):
        t=self.t
        t.pump[7]=2
        p=t.verify()
        out=t.move(p,volume=91,absolute_target=125)
        self.assertTrue(out.passed,out.summary)
        t.writes((7,1),(4,125))
