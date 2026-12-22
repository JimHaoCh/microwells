"""RC2 manual STOP review. Temporary workspaces and simulated serial frames only."""
import json
import unittest
from unittest.mock import patch

import executor
import manual034
import modbus
import pump036
from desktop import bench040, rc_recover as rc
from run_record import RunRecord
import test_rc_recover as fixtures


class StopReview(unittest.TestCase):
    def setUp(self):
        # Compose the fixture rather than inheriting and rerunning its test cases.
        t = self.t = fixtures.RecoveryCase()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.addCleanup(t.tearDown)
        t.pending()
        data = json.loads(t.stroke.read_bytes())
        data.update(start=0, target=100, port=1, rate=60)
        self.original = json.dumps(data).encode()
        t.stroke.write_bytes(self.original)
        t.pump.update({3:0, 4:0, 7:1, 8:0})
        t.valve.update({1:0, 2:0})

    def tearDown(self):
        # Includes invalid submissions, archived strokes and all failure paths.
        self.assertEqual(self.t.rig.writes, [])

    def close(self, reading, **changes):
        confirmations = dict(confirmed=True, zero_known=True, port_confirmed=True, allow_x1=reading.x1)
        return rc.close_reset(*self.t.args(), reading, **{**confirmations, **changes})

    def locked(self):
        self.assertEqual(self.t.stroke.read_bytes(), self.original)
        self.assertEqual(list(self.t.root.glob("manual-reset-*.pending.json")), [])

    def test_stop_p1_to_p0_retains_original_target_in_both_languages(self):
        t = self.t
        t.pump.update({3:34, 4:100})
        for lang in ("zh", "en"):
            with self.subTest(lang=lang):
                r = rc.inspect(*t.args()[:-1], lang)
                self.assertEqual((r.position, r.target, r.motion, r.alarm), (34,100,0,0))
                self.assertEqual((r.original_port, r.port, r.x1), (1,0,True))
                self.assertFalse(r.can_drain or r.can_unlock or r.can_close_reset)
                self.assertNotIn(executor.IDENTITY_CHANGED, r.detail)
                for action in (t.release, t.dispense, self.close):
                    with self.assertRaises(ValueError):
                        action(r)
                self.locked()

    def test_original_identity_error_takes_precedence_over_port_change(self):
        t = self.t
        data = json.loads(self.original)
        data["identities"][0][2] = 511
        t.stroke.write_text(json.dumps(data), encoding="utf8")
        with self.assertRaises(ValueError) as caught:
            t.check()
        self.assertEqual(str(caught.exception), executor.IDENTITY_CHANGED)
        self.assertEqual(json.loads(t.stroke.read_bytes()), data)

    def test_zero_on_the_original_port_uses_standard_review_only(self):
        t = self.t
        t.valve.update({1:1, 2:1})
        r = t.check()
        self.assertTrue(r.can_unlock)
        self.assertFalse(r.can_close_reset or r.can_drain)
        with self.assertRaises(ValueError):
            self.close(r)
        self.locked()
        t.release(r)
        self.assertFalse(t.stroke.exists())

    def test_nonzero_moving_or_other_working_port_never_offers_closure(self):
        t = self.t
        for obj, diff in ((t.pump,{3:34,4:34}), (t.pump,{4:100}), (t.pump,{8:1}),
                          (t.valve,{1:8,2:8})):
            with self.subTest(change=diff), patch.dict(obj, diff):
                r = t.check()
                self.assertFalse(r.can_close_reset or r.can_unlock or r.can_drain)
                with self.assertRaises(ValueError):
                    self.close(r)
                self.locked()

    def test_zero_requires_separate_review_and_exact_confirmations(self):
        t = self.t
        r = t.check()
        self.assertTrue(r.can_close_reset)
        self.assertFalse(r.can_unlock or r.can_drain)
        for action in (t.dispense, t.release):
            with self.assertRaises(ValueError):
                action(r)
        for key in ("confirmed","zero_known","port_confirmed","allow_x1"):
            for value in (False, 1, "yes", None):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    self.close(r, **{key:value})
        self.locked()

    def test_close_resamples_twice_archives_exact_bytes_and_rejects_replay(self):
        t = self.t
        r = t.check()
        self.locked()
        t.rig.frames.clear()
        status = self.close(r)
        self.assertFalse(status["recoveryRequired"])
        for port, reg in (("COM4",3), ("COM4",7), ("COM5",1)):
            count = sum(p == port and int.from_bytes(f[2:4],"big") == reg
                        for p, f in t.rig.frames)
            self.assertGreaterEqual(count, 2)
        self.assertFalse(t.stroke.exists())
        archive, = t.root.glob("manual-reset-*.pending.json")
        review, = t.root.glob("manual-reset-*.review.json")
        self.assertEqual(archive.name.removesuffix(".pending.json"), review.name.removesuffix(".review.json"))
        self.assertEqual(archive.read_bytes(), self.original)
        self.assertTrue(json.loads(review.read_bytes()))
        with self.assertRaises(ValueError):
            self.close(r)
        self.assertEqual(list(t.root.glob("manual-reset-*.pending.json")), [archive])
        t.runner = executor.Runner(storage=t.root)
        self.assertFalse(t.check().can_close_reset)
        self.assertFalse(t.stroke.exists())

    def test_recheck_rejects_changed_measurements_alarm_usb_or_identity(self):
        t = self.t
        r = t.check()
        for obj, diff in ((t.pump,{3:1,4:1}), (t.pump,{4:100}), (t.pump,{8:1}),
                          (t.valve,{1:1,2:1}), (t.valve,{2:1}), (t.pump,{31:1}),
                          (t.valve,{31:1}), (t.valve,{29:8}), (t.rig.ports[0],{"location":"another"})):
            with self.subTest(change=diff), patch.dict(obj,diff):
                with self.assertRaises((ValueError,modbus.ModbusError)):
                    self.close(r)
                self.locked()

    def test_second_sample_drift_is_rejected(self):
        t = self.t
        r = t.check()
        reads = []
        def drift(port, reg, count):
            if port == "COM4" and reg == 3:
                reads.append(reg)
                if len(reads) == 2:
                    t.pump[4] = 100
        t.rig.on_read = drift
        with self.assertRaises(ValueError):
            self.close(r)
        self.assertEqual(len(reads), 2)
        self.locked()

    def test_cancel_during_second_read_blocks_archive(self):
        t = self.t
        r = t.check()
        samples = []
        def cancel_on_last_read(port, reg, count):
            if port == "COM4" and reg == 7:
                samples.append(reg)
                if len(samples) == 2:
                    t.cancel.set()
        t.rig.on_read = cancel_on_last_read
        with self.assertRaises((InterruptedError, modbus.ModbusError)):
            self.close(r)
        self.assertTrue(t.cancel.is_set())
        self.locked()

    def test_automatic_marker_appearing_during_recheck_prevents_archive(self):
        t = self.t
        r = t.check()
        auto = t.runner.record.marker
        def new_marker(port, reg, count):
            if port == "COM4" and reg == 7 and not auto.exists():
                auto.write_bytes(t.key.encode("ascii"))
        t.rig.on_read = new_marker
        with self.assertRaises((ValueError, executor.ExecutionError)):
            self.close(r)
        self.assertEqual(auto.read_bytes(), t.key.encode("ascii"))
        self.locked()

    def test_new_valve_marker_preserved_during_recheck(self):
        t = self.t
        r = t.check()
        valve_marker = t.root / manual034.PENDING
        valve_marker.write_bytes(b"pending")
        with self.assertRaises(ValueError):
            self.close(r)
        self.assertEqual(valve_marker.read_bytes(), b"pending")
        self.locked()

    def test_even_whitespace_change_to_marker_invalidates_previous_check(self):
        t = self.t
        r = t.check()
        changed = self.original + b" "
        t.stroke.write_bytes(changed)
        with self.assertRaises(ValueError):
            self.close(r)
        self.assertEqual(t.stroke.read_bytes(), changed)

    def test_cancel_and_busy_runner_preserve_pending(self):
        t = self.t
        r = t.check()
        t.cancel.set()
        with self.assertRaises(InterruptedError):
            self.close(r)
        self.locked()
        t.cancel.clear()
        t.runner.status.update(state="running")
        with self.assertRaises((ValueError,executor.ExecutionError)):
            self.close(r)
        self.locked()

    def test_concurrent_control_lock_prevents_closure(self):
        t = self.t
        r = t.check()
        other = RunRecord(t.root)
        other.acquire()
        try:
            with self.assertRaises((OSError,ValueError)):
                self.close(r)
        finally:
            other.release()
        self.locked()

    def test_archive_failure_does_not_discard_pending_or_leave_control_locked(self):
        t = self.t
        r = t.check()
        with patch.object(rc, "_archive_reset", side_effect=OSError("disk full")):
            with self.assertRaises((OSError,ValueError)):
                self.close(r)
        self.locked()
        self.assertTrue(t.check().can_close_reset)

    def test_no_manual_reset_closure_for_interrupted_automatic_drain(self):
        t = self.t
        t.interrupt()
        t.pending()
        original = t.stroke.read_bytes()
        r = t.check()
        self.assertFalse(r.can_close_reset or r.can_unlock or r.can_drain)
        with self.assertRaises(ValueError):
            self.close(r)
        self.assertEqual(t.stroke.read_bytes(), original)
        self.assertTrue(t.runner.record.marker.exists())

    def test_pump_only_stroke_does_not_gain_a_reset_path(self):
        t = self.t
        t.pending(standalone=True)
        r = t.check()
        self.assertFalse(r.can_close_reset)
        with self.assertRaises(ValueError):
            self.close(r)
        self.assertTrue(t.stroke.exists())
        self.assertTrue(all(p == "COM4" for p, _ in t.rig.frames))

    def test_preview_cannot_use_hardware_reset_closure(self):
        t = self.t
        t.root = t.root.parent / "MicrowellFlowPreview040"
        t.stroke = t.root / pump036.PENDING
        t.runner = executor.Runner(storage=t.root)
        bench = bench040.install(t.root)
        bench.configure(t.cfg)
        t.cfg["usbPairing"] = manual034._bindings(t.cfg)
        sim = bench._current()
        sim.reading.update(position=0, target=0, port=0, valve_target=0)
        t.pending()
        r = t.check()
        self.assertFalse(r.can_close_reset)
        with self.assertRaises(ValueError):
            self.close(r)
        self.assertTrue(t.stroke.exists())
        self.assertEqual(sim.reading["writes"], 0)

    def test_stale_consent_cannot_archive_equal_replacement_marker(self):
        t = self.t
        r = t.check()
        other = t.root / "replacement"
        other.write_bytes(self.original)
        other.replace(t.stroke)
        with self.assertRaises(ValueError):
            self.close(r)
        self.locked()
        self.assertTrue(t.check().can_close_reset)

    def test_rename_failure_keeps_original_pending_even_after_review_was_saved(self):
        t = self.t
        r = t.check()
        with patch.object(rc.Path, "rename", side_effect=OSError("archive not writable")):
            with self.assertRaises(OSError):
                self.close(r)
        self.locked()
        intent, = t.root.glob("manual-reset-*.review.json")
        self.assertFalse((t.root / json.loads(intent.read_bytes())["pendingFile"]).exists())
        self.assertTrue(t.check().can_close_reset)

    def test_cancel_during_archive_prevents_rename(self):
        t = self.t
        r = t.check()
        write = rc.write_new
        def cancel_after_write(*args):
            write(*args)
            t.cancel.set()
        with patch.object(rc, "write_new", side_effect=cancel_after_write):
            with self.assertRaises(InterruptedError):
                self.close(r)
        self.locked()

    def test_duplicate_keys_rejected_even_when_values_equal(self):
        t = self.t
        t.stroke.write_bytes(b'{"port":1,' + self.original[1:])
        with self.assertRaises(ValueError):
            t.check()
        self.assertTrue(t.stroke.exists())
        self.assertEqual(t.rig.frames, [])
