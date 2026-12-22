"""0.6.0 guided legacy recovery on in-memory RTU wires and temporary journals."""
import json
from unittest import TestCase
from unittest.mock import patch

import test_waste052 as old
from desktop import pending060 as p


class PendingRecovery(TestCase):
    setUp = old.WasteRoute.setUp
    tearDown = old.WasteRoute.tearDown
    args = old.WasteRoute.args
    read = old.WasteRoute.read
    incident = old.interrupt
    route = old.WasteRoute.route
    restart = old.WasteRoute.restart
    paired_reads_after = old.WasteRoute.paired_reads_after

    def manual(self, port=1):
        old.WasteRoute.manual(self, port)
        if port:
            data = json.loads(self.stroke.read_bytes())
            data["port"] = port
            self.stroke.write_text(json.dumps(data), encoding="utf8")
        return self.read()

    def inspect(self):
        return p.inspect_pending(self.project, *self.args()[1:])

    def reset(self, view, **kwargs):
        self.messages = []
        params = dict(confirmed=True, confirm_zero=self.review)
        params.update(kwargs)
        return p.reset_pending(self.project, *self.args()[1:], view, self.messages.append, **params)

    def review(self):
        self.assertEqual(self.rig.writes[-1], old.HOME)
        self.assertTrue(old.t.svc.pending(self.root))
        self.assertEqual(self.inspect()['port'], 8)
        self.paired_reads_after(old.HOME[1])
        return True

    def test_p1_pending_113_114_two_authorizations_and_double_reads(self):
        self.incident()
        before = self.inspect()
        self.assertEqual((before["port"], before["position"], before["target"]), (1, 113, 114))
        self.assertTrue(before["can_reset"])
        self.assertFalse(self.rig.writes)
        for denied in (False, None, 1, "yes"):
            with self.subTest(value=denied), self.assertRaises(ValueError):
                self.reset(before, confirmed=denied)
        with self.assertRaises(ValueError):
            self.reset(before, confirm_zero=None)
        self.assertFalse(self.rig.writes)
        result = self.reset(before)
        self.assertEqual(self.rig.writes, [old.P8, old.HOME])
        self.assertEqual((result["port"], result["position"], result["target"]), (8, 0, 0))
        self.assertEqual(result["phase"], "idle")
        self.assertFalse(result["blocked"])
        self.assertFalse(self.runner.snapshot()["recoveryRequired"])
        self.assertEqual(self.runner.archive(self.run_id)["archiveState"], "incomplete")
        with self.assertRaises(ValueError):
            self.reset(before)
        self.assertEqual(self.rig.writes, [old.P8, old.HOME])

    def test_old_transient_usb_pair_is_checked_without_altering_draft(self):
        self.incident(7)
        del self.cfg["usbPairing"]
        self.reset(self.inspect())
        self.assertNotIn("usbPairing", self.cfg)
        self.assertEqual(self.rig.writes, [old.P8, old.HOME])

    def test_manual_p0_interrupted_stroke_never_dispenses_at_p0(self):
        self.manual(0)
        self.reset(self.inspect())
        self.assertEqual(self.rig.writes, [old.P8, old.HOME])
        self.assertFalse(self.stroke.exists())

    def test_manual_p3_and_original_p8(self):
        self.manual(3)
        self.reset(self.inspect())
        self.assertEqual(self.rig.writes, [old.P8, old.HOME])
        self.assertFalse(self.stroke.exists())
        self.incident(8)
        self.pump.update({3: 90, 4: 100})
        self.reset(self.inspect())
        self.assertEqual(self.rig.writes, [old.P8, old.HOME, old.HOME])

    def test_p8_receipt_after_restart_does_not_repeat_selection(self):
        self.route("p8_home", self.incident(6))
        self.restart()
        self.reset(self.inspect())
        self.assertEqual(self.rig.writes, [old.P8, old.HOME])

    def test_previously_approved_normal_empty_cannot_become_home(self):
        self.route("p8_empty", self.incident())
        self.restart()
        view = self.inspect()
        self.assertFalse(view["can_reset"])
        with self.assertRaises(ValueError):
            self.reset(view)
        self.assertEqual(self.rig.writes, [old.P8])

    def test_idle_is_not_a_pending_case(self):
        view = self.inspect()
        self.assertFalse(view["blocked"])
        self.assertFalse(view["can_reset"])
        with self.assertRaises(ValueError):
            self.reset(view)
        self.assertFalse(self.rig.writes)

    def test_reject_stale_display_or_changed_target_or_waste_map(self):
        self.incident()
        v = self.inspect()
        for key, value in (("target", 0), ("port", 8), ("position", 99), ("valve_target", 8)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.reset({**v, key: value})
        for obj, change in ((self.pump, {3:122}), (self.pump, {4:115}), (self.pump, {8:1}),
                            (self.pump,{31:1}), (self.valve,{31:1}),
                            (self.project["ports"][7], {"role":"chip"})):
            with self.subTest(change=change), patch.dict(obj,change), self.assertRaises(ValueError):
                self.reset(v)
        self.assertEqual(self.rig.writes, [])

    def test_incompatible_original_p8_map_blocks_even_when_current_map_ok(self):
        with patch.dict(self.project["ports"][7], role="chip"):
            self.incident(8)
        self.assertFalse(self.inspect()["can_reset"])
        self.assertFalse(self.rig.writes)

    def test_missing_valve_reply_blocks_home_and_reissue(self):
        self.incident()
        self.rig.write_reply = lambda frame: b""
        with self.assertRaises((ValueError, old.t.modbus.ModbusError)):
            self.reset(self.inspect())
        self.restart()
        view = self.inspect()
        self.assertFalse(view["can_reset"])
        with self.assertRaises(ValueError):
            self.reset(view)
        self.assertEqual(self.rig.writes, [old.P8])
        self.assertTrue(self.runner.record.marker.exists())

    def test_missing_home_reply_never_rewrites_calls_review_or_stops(self):
        self.incident()
        self.rig.after_write = lambda *args: b""
        with self.assertRaises(ValueError):
            self.reset(self.inspect(), confirm_zero=lambda: self.fail("No stop evidence"))
        self.restart()
        with self.assertRaises(ValueError):
            self.reset(self.inspect())
        self.assertEqual(self.rig.writes, [old.P8, old.HOME])
        self.assertTrue(old.t.svc.pending(self.root))

    def test_declined_zero_review_leaves_both_locks_and_no_automatic_retry(self):
        self.incident()
        with self.assertRaises(ValueError):
            self.reset(self.inspect(), confirm_zero=lambda: False)
        self.assertTrue(self.runner.record.marker.exists())
        self.assertTrue(old.t.svc.pending(self.root))
        self.restart()
        with self.assertRaises(ValueError):
            self.reset(self.inspect())
        self.assertEqual(self.rig.writes, [old.P8, old.HOME])

    def test_changed_position_during_review_prevents_unlock(self):
        self.incident()
        def drift():
            self.pump[3] = 9
            return True
        with self.assertRaises(ValueError):
            self.reset(self.inspect(), confirm_zero=drift)
        self.assertTrue(self.runner.record.marker.exists())
        self.assertTrue(old.t.svc.pending(self.root))
        self.assertEqual(self.rig.writes, [old.P8, old.HOME])

    def test_cancel_after_selection_before_home_permits_no_pump_write(self):
        self.incident()
        def stop(frame):
            self.cancel.set()
            return frame
        self.rig.write_reply = stop
        with self.assertRaises((ValueError, InterruptedError)):
            self.reset(self.inspect())
        self.assertTrue(self.runner.record.marker.exists())
        self.assertEqual(self.rig.writes, [old.P8])

    def test_f12_after_home_does_not_send_stop_or_sign_zero(self):
        self.incident()
        def stop(*args):
            self.cancel.set()
            return args[-1]
        self.rig.after_write = stop
        with self.assertRaises((ValueError, InterruptedError)):
            self.reset(self.inspect(), confirm_zero=lambda: self.fail("No stop evidence"))
        self.assertTrue(self.runner.record.marker.exists())
        self.assertTrue(old.t.svc.pending(self.root))
        self.assertEqual(self.rig.writes, [old.P8, old.HOME])

    def test_older_marker_replaced_while_selecting_cannot_release(self):
        self.manual(3)
        def change(frame):
            raw = self.stroke.read_bytes()
            self.stroke.unlink()
            self.stroke.write_bytes(raw + b"\n")
            return frame
        self.rig.write_reply = change
        with self.assertRaises(ValueError):
            self.reset(self.inspect())
        self.assertTrue(self.stroke.exists())
        self.assertEqual(self.rig.writes, [old.P8])

    def test_absent_route_receipt_does_not_grant_home_at_p8(self):
        self.manual(4)
        self.valve.update({1: 8, 2: 8})
        view = self.inspect()
        self.assertFalse(view["can_reset"])
        with self.assertRaises(ValueError):
            self.reset(view)
        self.assertTrue(self.stroke.exists())
        self.assertFalse(self.rig.writes)

    def test_zero_at_original_p8_requires_read_only_review_not_repeat_home(self):
        self.incident(8)
        self.pump.update({3: 0, 4: 0})
        view = self.inspect()
        self.assertFalse(view["can_reset"])
        with self.assertRaises(ValueError):
            self.reset(view)
        self.assertTrue(self.runner.record.marker.exists())
        self.assertFalse(self.rig.writes)

    def test_original_manual_p8_does_not_switch_again(self):
        self.manual(8)
        view = self.inspect()
        self.assertTrue(view["can_reset"])
        self.reset(view)
        self.assertEqual(self.rig.writes, [old.HOME])
        self.assertFalse(self.stroke.exists())

    def test_p8_map_changed_after_selection_hold_old_lock(self):
        self.incident()
        def map_changed(frame):
            self.project["ports"][7]["role"] = "reagent"
            return frame
        self.rig.write_reply = map_changed
        with self.assertRaises(ValueError):
            self.reset(self.inspect())
        self.assertTrue(self.runner.record.marker.exists())
        self.assertEqual(self.rig.writes, [old.P8])

    def test_confirm_zero_must_be_strict_boolean(self):
        self.manual(0)
        with self.assertRaises(ValueError):
            self.reset(self.inspect(), confirm_zero=lambda: 1)
        self.assertTrue(self.stroke.exists())
        self.assertTrue(old.t.svc.pending(self.root))
        self.assertEqual(self.rig.writes, [old.P8, old.HOME])
