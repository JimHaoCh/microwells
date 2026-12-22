"""X1 release gate. The production runner sees framed, in-memory RTU only.

Every negative test checks actual output frames, not only the reported state.
Each input tuple is current position, controller target and motion, in that
order. The last tuple persists until the next write.
"""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import executor
import test_auto036 as transport

DRAW = [('COM5', 2, 7), ('COM4', 7, 2), ('COM4', 4, 250)]
DISPENSE = [('COM5', 2, 8), ('COM4', 7, 2), ('COM4', 4, 0)]
STOP = ('COM4', 8, 0)
MOVING = (248, 250, 1)
RELEASED = (249, 249, 0)
PENDING = (249, 250, 0)


class ReleaseGate(TestCase):
    def setUp(self):
        self.rig = t = transport.LinkedFlow()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.addCleanup(t.tearDown)
        t.runner.app_version = '0.6.7'
        t.project['steps'] = [dict(id='rinse', type='wash', washPort=7, wastePort=8,
                                   volumeUl=250, cycles=1, aspirateFlowUlMin=120, flowUlMin=120)]
        self.enterContext(patch.object(executor, 'time',
                                        SimpleNamespace(monotonic=lambda: t.t, sleep=t.advance)))
        self.active = False
        self.reads = 0
        self.samples = [MOVING, RELEASED]
        self.evidence = []
        self.latency = 0
        self.injection = None
        self.fired = False
        t.rig.on_read = self._before
        t.rig.filter = self._after

    def _before(self, port, reg, width):
        if not self.active:
            return
        t = self.rig
        t.t += self.latency
        if port == 'COM4' and reg == 3:
            pos, target, motion = self.samples[min(self.reads, len(self.samples)-1)]
            t.pump.update({3: pos, 4: target, 8: motion})
            self.reads += 1
        self.evidence.append((self.reads, port, reg))

    def _after(self, port, reg, frame, reply):
        if frame[1] == 6:
            self.active = (port == 'COM4' and reg == 4 and int.from_bytes(frame[4:6], 'big') == 250)
        elif self.active and self.injection and not self.fired:
            sample, device, address, apply = self.injection
            if (self.reads, port, reg) == (sample, device, address):
                self.fired = True
                changed = apply(reply)
                if changed is not None:
                    return changed
        return reply

    def inject(self, action, at=3, port='COM4', reg=3):
        """Apply an effect once, after the reply bytes have been assembled."""
        self.injection = at, port, reg, action

    def run_draw(self, state='fault', *, stop=True, paired=True, minimum_samples=1):
        t = self.rig
        if not paired:
            t.valve[29] = 8
            t.cfg.pop('usbPairing')
        status = t.execute(state=state, authorize=paired)
        self.assertGreaterEqual(self.reads, minimum_samples)
        if self.injection:
            self.assertTrue(self.fired, 'Test condition never reached')
        summary = t.runner.archive(status['runId'])['summary']
        self.assertEqual(summary['state'], state)
        self.assertFalse(summary['physicalStopConfirmed'])
        if state == 'completed':
            self.assertEqual(t.commands, DRAW + DISPENSE)
            self.assertEqual(summary['volumeWarningCount'], 1)
            self.assertEqual(summary['lastVolumeWarning']['finalUl'], 249)
            self.assertEqual(summary['pumpPositionUl'], 0)
        else:
            self.assertTrue(status['recoveryRequired'])
            self.assertEqual(summary['stopAttempted'], True)
            self.assertEqual(t.commands, DRAW + ([STOP] if stop else []))
            self.assertNotEqual(status.get('lastCompletedStepId'), 'rinse')
            self.assertIsNone(status.get('lastDispense'))
        return summary

    def test_control_uses_three_paired_samples_and_no_alignment_write(self):
        self.run_draw('completed', minimum_samples=4)
        for n in range(2, 5):
            self.assertIn((n, 'COM4', 7), self.evidence)
            self.assertIn((n, 'COM5', 1), self.evidence)

    def test_pending_only_then_released_checks_again(self):
        self.samples = [MOVING, PENDING, RELEASED]
        self.run_draw('completed', minimum_samples=5)
        for n in range(3, 6):
            self.assertIn((n, 'COM5', 1), self.evidence)

    def test_fresh_pairs_under_ordinary_rtu_load(self):
        self.latency = .026
        self.samples = [MOVING, PENDING, RELEASED]
        self.run_draw('completed', minimum_samples=5)

    def test_missing_first_release_pair_does_not_authorize_short_stroke(self):
        self.inject(lambda _: b'', at=2)
        self.run_draw()

    def test_motion_unknown_during_release(self):
        self.samples = [MOVING, RELEASED, (249, 249, 2)]
        self.run_draw(minimum_samples=3)

    def test_expired_just_before_final_valve_confirmation(self):
        self.inject(lambda _: self.rig.advance(.521), at=4, port='COM5', reg=1)
        self.run_draw()

    def test_no_prior_in_motion_sample(self):
        self.samples = [RELEASED]
        self.run_draw()

    def test_pending_unchanged_never_counts_as_release(self):
        self.samples = [MOVING, PENDING]
        s = self.run_draw()
        self.assertEqual(s['volumeWarningCount'], 0)

    def test_motionless_prior_pair_is_not_trajectory(self):
        self.samples = [(248, 250, 0), RELEASED]
        self.run_draw()

    def test_previous_position_higher_than_matched_target(self):
        self.samples = [(249, 250, 1), (248, 248, 0)]
        self.run_draw()

    def test_release_after_exact_match_is_a_reversal(self):
        self.samples = [MOVING, (250, 250, 0), RELEASED]
        self.run_draw(minimum_samples=3)

    def test_wrong_target_in_band(self):
        self.samples = [MOVING, (249, 248, 0)]
        self.run_draw()

    def test_motion_when_controller_target_changes(self):
        self.samples = [MOVING, (249, 249, 1), RELEASED]
        self.run_draw()

    def test_persistent_shortfall_outside_default(self):
        self.samples = [(247, 250, 1), (247, 247, 0)]
        self.run_draw()

    def test_zero_tolerance_disallows_release(self):
        self.rig.cfg['volumeToleranceUl'] = 0
        self.run_draw()

    def test_no_release_for_unpaired_type_eight(self):
        self.run_draw(paired=False)

    def test_motion_restarts_at_third_match(self):
        self.samples = [MOVING, RELEASED, RELEASED, (249, 249, 1), RELEASED]
        self.run_draw(minimum_samples=4)

    def test_pending_target_comes_back_on_third_match(self):
        self.samples = [MOVING, RELEASED, RELEASED, PENDING, RELEASED]
        self.run_draw(minimum_samples=4)

    def test_release_drifts_to_another_in_band_value(self):
        self.samples = [MOVING, (248, 248, 0), RELEASED]
        self.run_draw(minimum_samples=3)

    def test_out_of_range_during_confirmation(self):
        self.samples = [MOVING, RELEASED, (26844, 249, 0)]
        self.run_draw(minimum_samples=3)

    def test_pending_target_comes_back_before_switch(self):
        self.samples = [MOVING, RELEASED, RELEASED, RELEASED, PENDING]
        self.run_draw(minimum_samples=5)

    def test_speed_changes(self):
        self.inject(lambda _: self.rig.pump.update({7: 1}))
        self.run_draw()

    def test_pump_alarm(self):
        self.inject(lambda _: self.rig.pump.update({31: 1}))
        self.run_draw()

    def test_pump_version_changes(self):
        self.inject(lambda _: self.rig.pump.update({30: 257}))
        self.run_draw()

    def test_valve_alarm(self):
        self.inject(lambda _: self.rig.valve.update({31: 1}))
        self.run_draw()

    def test_valve_version_changes(self):
        self.inject(lambda _: self.rig.valve.update({30: 257}))
        self.run_draw()

    def test_valve_target_changes(self):
        self.inject(lambda _: self.rig.valve.update({2: 8}), at=4)
        self.run_draw()

    def test_valve_position_changes(self):
        self.inject(lambda _: self.rig.valve.update({1: 8}), at=4)
        self.run_draw()

    def test_pump_adapter_swap_even_blocks_stop(self):
        self.inject(lambda _: self.rig.rig.ports[0].update(location="new USB"))
        s = self.run_draw(stop=False)
        self.assertFalse(s['stopAcknowledged'])

    def test_valve_adapter_swap_still_stops_original_pump(self):
        self.inject(lambda _: self.rig.rig.ports[1].update(location="new USB"))
        self.run_draw()

    def test_stop_requested_during_final_match(self):
        def cancel(_):
            self.rig.runner.stop()
        self.inject(cancel, at=4)
        self.run_draw('stopped')

    def test_power_continuity_interrupted(self):
        def power_discontinuity(_):
            self.rig.runner.power._last = (0., 0., 0.)
        self.inject(power_discontinuity)
        self.run_draw()

    def test_stale_previous_position(self):
        self.inject(lambda _: self.rig.advance(.520), at=1, reg=7)
        self.run_draw()

    def test_stale_before_final_valve_read(self):
        self.inject(lambda _: self.rig.advance(.520), at=4, reg=7)
        self.run_draw()

    def test_no_position_response(self):
        self.inject(lambda _: b'')
        self.run_draw()

    def test_missing_speed_on_third_match(self):
        self.inject(lambda _: b'', at=4, reg=7)
        self.run_draw()

    def test_valve_crc_failure(self):
        self.inject(lambda b: b[:-1]+bytes([b[-1]^1]), port='COM5', reg=1)
        self.run_draw()

    def test_partial_position_frame(self):
        self.inject(lambda b: b[:4])
        self.run_draw()

    def test_unsolicited_extra_bytes(self):
        self.inject(lambda b: b+b'late')
        self.run_draw()

    def test_late_pump_bytes_during_valve_check(self):
        def delayed(_):
            pump = next(w for w in self.rig.rig.wires if w.port == 'COM4' and not w.closed)
            pump.buffer.extend(b'late')
        self.inject(delayed, at=4, port='COM5', reg=1)
        self.run_draw()
