"""Station-level interlocks and actual Modbus codec using an in-memory serial double."""
import unittest
from unittest.mock import patch

import service_guard
import test_recovery051 as t
from desktop import station060 as st

P8 = ("COM5", t.modbus.write_request(128, 2, 8))
HOME = ("COM4", t.HOME)


class Station(unittest.TestCase):
    def setUp(self):
        t.RecoveryService.setUp(self)
        self.project = t.model.default_project()
        self.project["hardware"] = self.cfg
        self.messages = []

    def args(self):
        return self.project, "isolated", self.root, self.runner, self.cancel, "zh"

    def tearDown(self):
        self.assertTrue(all(w.closed for w in self.rig.wires))
        self.assertIn(self.rig.writes, ([], [P8], [P8, HOME], [HOME]))

    def read(self):
        return st.inspect_station(*self.args())

    def reset(self, r):
        return st.reset_station(*self.args(), r, self.messages.append, confirmed=True)

    def review(self, r):
        return st.review_station(*self.args(), r, confirmed=True)

    def restart(self):
        self.runner = t.executor.Runner(storage=self.root)
        self.cancel = t.NoDelayEvent()
        return self.read()

    def test_no_writes_before_confirmation_even_if_selection_needed(self):
        r = self.read()
        self.assertEqual((r["port"], r["position"], r["target"]), (1,113,114))
        with self.assertRaises(ValueError):
            st.reset_station(*self.args(), r)
        for value in (False, 1, "yes", None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                st.reset_station(*self.args(), r, confirmed=value)
        self.assertFalse(service_guard.pending(self.root))
        self.assertEqual(self.rig.writes, [])

    def test_nonzero_mismatch_select_once_then_home_once(self):
        start = self.read()
        def valve_echo(frame):
            self.assertTrue(service_guard.pending(self.root))
            self.assertTrue(st.blocked(self.root))
            return frame
        def pump_echo(port, reg, value, frame):
            self.assertTrue(st.blocked(self.root))
            self.assertEqual(self.valve[1], 8)
            return frame
        self.rig.write_reply = valve_echo
        self.rig.after_write = pump_echo
        done = self.reset(start)
        self.assertEqual((done["position"], done["target"], done["port"]), (0,0,8))
        self.assertEqual(self.rig.writes,[P8,HOME])
        between = self.rig.frames[self.rig.frames.index(P8)+1:self.rig.frames.index(HOME)]
        for device, register in (("COM5", 1), ("COM4", 3), ("COM4", 7)):
            self.assertGreaterEqual(between.count((device, t.modbus.read_request(128, register, 2))), 2)
        self.assertEqual(done["_reading"], self.read()["_reading"])
        self.assertFalse(service_guard.pending(self.root))
        self.assertTrue(self.messages)

    def test_first_launch_no_saved_pair_on_p0(self):
        del self.cfg["usbPairing"]
        self.pump.update({3:0,4:0,7:50})
        self.valve.update({1:0,2:0})
        self.reset(self.read())
        self.assertEqual(self.rig.writes,[P8,HOME])

    def test_p8_no_selection_zero_confirmed_explicit_home_stale_previous_not_reusable(self):
        self.pump.update({3:0,4:0})
        self.valve.update({1:8,2:8})
        start = self.read()
        self.reset(start)
        with self.assertRaises(ValueError):
            self.reset(start)
        self.assertEqual(self.rig.writes,[HOME])

    def test_invalid_waste_mapping_never_moves(self):
        start = self.read()
        self.project["ports"][-1]["role"] = "wash"
        with self.assertRaises(ValueError):
            self.reset(start)
        self.assertEqual(self.rig.writes, [])

    def test_active_or_stale_or_moved_or_unstable_no_writes(self):
        r = self.read()
        for item, diff in ((self.pump,{3:114}), (self.pump,{4:0}), (self.pump,{8:1}),
                           (self.valve,{1:3,2:3}), (self.valve,{2:3}), (self.valve,{31:1}),
                           (self.pump,{31:1}), (self.pump,{3:251}), (self.rig.ports[0],{"location":"changed"})):
            with self.subTest(diff=diff),patch.dict(item,diff),self.assertRaises((ValueError,t.hardware.HardwareError)):
                self.reset(r)
        with self.assertRaises(ValueError):
            self.reset(dict(r, target=113))
        self.assertFalse(service_guard.pending(self.root))
        self.assertEqual(self.rig.writes, [])

    def test_legacy_latches_cannot_be_taken_over(self):
        before = self.read()
        for name in (service_guard.PENDING, t.pump036.PENDING, t.manual034.PENDING, "interrupted.run"):
            marker = self.root/name
            marker.write_bytes(b'{}')
            self.assertFalse(st.blocked(self.root))
            with self.assertRaises(ValueError):
                self.reset(before)
            self.assertEqual(marker.read_bytes(), b'{}')
            marker.unlink()
        self.assertEqual(self.rig.writes, [])

    def test_valve_echo_lost_no_automatic_home_select_review_readonly(self):
        self.rig.write_reply = lambda frame:b""
        with self.assertRaises(ValueError):
            self.reset(self.read())
        r = self.restart()
        self.assertEqual((r["blocked"], r["phase"]), (True, "select"))
        with self.assertRaises(ValueError):
            self.reset(r)
        with self.assertRaises(ValueError):
            st.review_station(*self.args(), r)
        self.assertTrue(service_guard.pending(self.root))
        a = self.review(r)
        self.assertFalse(a["blocked"])
        self.assertEqual((a["port"], a["position"], a["target"]), (8,113,114))
        self.assertEqual(self.rig.writes, [P8])

    def test_change_during_selection_blocks_home_and_review(self):
        def changed(frame):
            self.pump[3] = 112
            return frame
        self.rig.write_reply = changed
        with self.assertRaises(ValueError):
            self.reset(self.read())
        with self.assertRaises(ValueError):
            self.review(self.restart())
        self.assertEqual(self.rig.writes, [P8])
        self.assertTrue(service_guard.pending(self.root))

    def test_home_echo_lost_reboot_does_not_retry_or_issue_stop(self):
        self.rig.after_write = lambda *args:b""
        with self.assertRaises(ValueError):
            self.reset(self.read())
        r = self.restart()
        self.assertEqual((r["blocked"],r["phase"]), (True, "home"))
        with self.assertRaises(ValueError):
            self.reset(r)
        self.assertTrue(service_guard.pending(self.root))
        verified = self.review(r)
        self.assertEqual(verified["_reading"],self.read()["_reading"])
        self.assertFalse(service_guard.pending(self.root))
        self.assertEqual(self.rig.writes,[P8,HOME])

    def test_home_cancel_only_stops_monitoring_and_preserves_latch(self):
        def cancel(port,reg,value,frame):
            self.cancel.set()
            return frame
        self.rig.after_write = cancel
        with self.assertRaises(ValueError):
            self.reset(self.read())
        self.assertTrue(st.blocked(self.root))
        self.pump.update({3:7,4:0})
        with self.assertRaises(ValueError):
            self.review(self.restart())
        self.assertTrue(service_guard.pending(self.root))
        self.assertEqual(self.rig.writes,[P8, HOME])

    def test_p8_route_changed_after_home_blocks_closure(self):
        def change(port,reg,value,frame):
            self.valve.update({1:2,2:2})
            return frame
        self.rig.after_write = change
        with self.assertRaises(ValueError):
            self.reset(self.read())
        with self.assertRaises(ValueError):
            self.review(self.restart())
        self.assertTrue(st.blocked(self.root))
        self.assertEqual(self.rig.writes,[P8,HOME])

    def test_transport_guard_rejects_changed_adapter_at_write(self):
        def change(message):
            self.rig.ports[0]["location"] = "different"
        with self.assertRaises(t.hardware.HardwareError):
            st.reset_station(*self.args(),self.read(),change,confirmed=True)
        self.assertFalse(service_guard.pending(self.root))
        self.assertEqual(self.rig.writes, [])

    def test_storage_write_failure_no_commands(self):
        with patch.object(st,"write_new",side_effect=OSError("No storage")), self.assertRaises(OSError):
            self.reset(self.read())
        self.assertEqual(self.rig.writes, [])

    def test_tampered_receipt_blocks_review(self):
        self.rig.write_reply = lambda frame:b""
        with self.assertRaises(ValueError):
            self.reset(self.read())
        (next(self.root.glob("station060-*.select.json"))).write_bytes(b'{}')
        with self.assertRaises(ValueError):
            self.restart()
        self.assertTrue(service_guard.pending(self.root))
        self.assertEqual(self.rig.writes, [P8])

    def test_before_pump_tx_fault_can_review_completed_valve_motion_only(self):
        original = t.pump036._Bus.write_register
        def fail_before_tx(bus, register, value):
            if register == 4:
                raise OSError("Disconnected before pump TX")
            return original(bus, register, value)
        with patch.object(t.pump036._Bus, "write_register", fail_before_tx), self.assertRaises(ValueError):
            self.reset(self.read())
        r = self.restart()
        self.assertEqual(r["phase"],"select")
        self.review(r)
        self.assertFalse(service_guard.pending(self.root))
        self.assertEqual(self.rig.writes, [P8])

    def test_stopped_unconfirmed_readout_never_authorizes_dispatch(self):
        self.pump[8] = 1
        reading = self.read()
        self.assertTrue(reading["moving"])
        self.assertFalse(reading["can_reset"])
        with self.assertRaises(ValueError):
            self.reset(reading)
        self.assertEqual(self.rig.writes, [])

    def test_cancel_between_valve_and_pump_keeps_readonly_review(self):
        def update(_text):
            if self.rig.writes == [P8]:
                self.cancel.set()
        with self.assertRaises(ValueError):
            st.reset_station(*self.args(),self.read(),update,confirmed=True)
        self.assertTrue(st.blocked(self.root))
        checked = self.review(self.restart())
        self.assertEqual((checked["port"],checked["position"]), (8,113))
        self.assertEqual(self.rig.writes,[P8])
