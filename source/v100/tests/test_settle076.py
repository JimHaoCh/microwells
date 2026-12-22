"""P8-only transition polling, deadlines, consent and late I/O failures."""
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import modbus
from desktop import severe074 as center, p8zero076
import test_severe074 as old
import test_severe075 as p8
import test_severe076 as zero


class Transition(TestCase):
    def setUp(self):
        self.h = zero.RoutedZero()
        self.addCleanup(self.h.doCleanups)
        self.start = self.h.initial()
        self.t = self.h.t

    def script(self, *values):
        observed = []
        def sample(port, reg, width):
            if self.t.rig.writes and port == 'COM4' and reg == 3 and width == 2:
                pos,motion = values[min(len(observed),len(values)-1)]
                self.t.pump.update({3:pos,4:0,8:motion})
                observed.append((pos,motion))
        self.t.rig.on_read = sample
        return observed

    def finish(self, snap):
        self.assertEqual((snap.action,snap.port,snap.position,snap.motion),("p8_zero",8,0,0))
        self.t.rig.on_read = None
        self.h.release(snap)
        self.h.assert_released()

    def test_early_zero_settles_while_polling_acknowledged_p8(self):
        rows = self.script((0,1),(0,1),(0,0))
        self.h.route(self.start)
        self.assertGreaterEqual(len(rows),5)
        self.assertEqual(self.h.history()[1]['positionRaw'],0)
        self.assertFalse(json.loads(self.h.arrival.read_bytes())['pumpUnchanged'])
        self.h.restart()
        self.finish(self.h.read())

    def test_zero_first_seen_on_post_poll_single_block_comparison(self):
        rows = self.script((26844,0),(26844,0),(0,0))
        self.h.route(self.start)
        self.assertEqual(len(rows),5)
        self.finish(self.h.read())

    def test_early_zero_then_reversion_cannot_confirm_arrival(self):
        self.script((0,0),(26844,0))
        with self.assertRaises(old.ERRORS):
            self.h.route(self.start)
        self.assertFalse(self.h.arrival.exists())
        self.h.check(p8.P8)

    def test_zero_before_valve_at_destination_cannot_confirm_arrival(self):
        self.script((0,0))
        def lag(frame):
            self.t.valve[1] = 1
            return frame
        self.t.rig.write_reply = lag
        with self.assertRaises(old.ERRORS):
            self.h.route(self.start)
        self.assertFalse(self.h.arrival.exists())
        self.h.check(p8.P8)

    def test_zero_during_indexing_does_not_authorize_later_raw_home(self):
        self.script((0,0))
        self.h.route(self.start)
        self.script((26844,0))
        self.h.restart()
        with self.assertRaises(old.ERRORS):
            self.h.read()
        self.h.check(p8.P8)

    def test_first_display_can_transition_to_zero_and_collect_three_fresh_samples(self):
        self.h.route(self.start)
        samples = self.script((26844,0),(0,1),(0,1),(0,0))
        snap = self.h.read()
        self.assertEqual(len(samples),6)
        self.assertEqual(samples[-3:],[(0,0)]*3)
        self.finish(snap)

    def test_moving_does_not_count_toward_the_three(self):
        self.h.route(self.start)
        samples = self.script((0,1),(0,0))
        snap = self.h.read()
        self.assertEqual(samples,[(0,1)]+[(0,0)]*3)
        self.finish(snap)

    def test_motion_restart_invalidates_entire_fresh_batch(self):
        self.h.route(self.start)
        self.script((0,1),(0,0),(0,1))
        self.h.no_offer()
        self.h.check(p8.P8)

    def test_initial_monitoring_is_bounded_and_never_writes(self):
        self.h.route(self.start)
        samples = self.script((0,1))
        with self.assertRaises(old.ERRORS):
            self.h.read()
        self.assertEqual(len(samples),16)
        self.h.check(p8.P8)

    def test_time_limit_also_holds_if_sixteen_rounds_not_reached(self):
        self.h.route(self.start)
        samples = self.script((0,1))
        with patch.object(center,'monotonic',side_effect=[0,1,4,7,9]), self.assertRaises(old.ERRORS):
            self.h.read()
        self.assertEqual(len(samples),3)
        self.h.check(p8.P8)

    def test_position_oscillation_not_a_stable_zero(self):
        self.h.route(self.start)
        self.script((26844,0),(0,0),(26844,0))
        with self.assertRaises(old.ERRORS):
            self.h.read()
        self.h.check(p8.P8)

    def test_moving_in_consent_recheck_invalidates_consent_even_if_later_stops(self):
        self.h.route(self.start)
        snap=self.h.zero()
        self.script((0,1),(0,0))
        self.h.assert_locked(snap)

    def test_valve_single_disagreement_holds_zero(self):
        self.h.route(self.start)
        snap=self.h.zero()
        def mismatch(port,reg,tx,rx):
            if port=='COM5' and tx==modbus.read_request(128,2,1):
                return modbus.frame(tx[:2]+bytes((2,0,1)))
            return rx
        self.t.rig.filter=mismatch
        self.h.assert_locked(snap)

    def test_marker_unlink_error_needs_new_consent_and_new_readings(self):
        self.h.route(self.start)
        snap=self.h.zero()
        unlink=Path.unlink
        def deny(p,*a,**kw):
            if p==self.t.runner.record.marker:
                raise PermissionError("Simulated file in use")
            return unlink(p,*a,**kw)
        with patch.object(Path,"unlink",deny):
            self.h.assert_locked(snap)
        self.assertEqual(self.h.history()[-1]["kind"],"recovery_verified")
        self.h.restart()
        self.h.assert_locked(snap)
        fresh=self.h.zero()
        self.h.release(fresh)
        self.h.check(p8.P8,locked=False)
        self.h.assert_archive()

    def test_supplemental_report_failure_after_release_never_suggests_repeat(self):
        self.h.route(self.start)
        snap=self.h.zero()
        save=center._save
        def fail_result(folder, data):
            if data.get("stage")=="result":
                raise OSError("Disk full")
            return save(folder,data)
        with patch.object(center,"_save",fail_result):
            message=self.h.release(snap)
        self.assertIn("已解鎖",message)
        self.assertIn("未能儲存",message)
        self.h.assert_released()

    def test_sleep_guard_cleanup_warning_after_release(self):
        self.h.route(self.start)
        snap=self.h.zero()
        with patch.object(p8zero076.PowerGuard,"close",side_effect=RuntimeError("sleep state")):
            message=self.h.release(snap)
        self.assertIn("睡眠",message)
        self.h.assert_released()

    def test_suspend_detected_during_confirmed_samples_blocks_review(self):
        self.h.route(self.start)
        snap=self.h.zero()
        with patch.object(p8zero076.PowerGuard,'check',side_effect=[None, RuntimeError("suspend")]):
            self.h.assert_locked(snap)
        self.assertFalse(any(e['kind']=='p8_zero_review' for e in self.h.history()))

    def test_failed_final_verification_revokes_same_runner_consent(self):
        self.h.route(self.start)
        snap=self.h.zero()
        # The review and runner use independent handles to the same archive.
        from run_record import RunRecord
        save_event=RunRecord.record_recovery
        def change(rec,key,entry):
            save_event(rec,key,entry)
            if entry["kind"]=="p8_zero_review":
                self.t.pump[8]=1
        with patch.object(RunRecord,"record_recovery",change):
            self.h.assert_locked(snap)
        self.assertEqual(self.h.history()[-1]['kind'],'recovery_failed')
        self.t.pump[8]=0
        self.h.assert_locked(snap)
        self.h.release(self.h.zero())
        self.h.check(p8.P8,locked=False)
