"""Serious fault recovery against memory-backed RTU devices and real temporary run logs."""
from pathlib import Path
import json
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import executor
import hardware
import modbus
import run_record
import service_guard
from desktop import VERSION, rc_recover, severe074 as center
from test_manual034 import NoDelayEvent
import test_loop073 as loops
import test_settled067 as recipe


HOME = ('COM4', modbus.write_request(128, 4, 0xFFFF))
SINGLE = ('COM4', modbus.read_request(128, 3, 1))
PAIR = ('COM4', modbus.read_request(128, 3, 2))
ERRORS = (ValueError, executor.ExecutionError, hardware.HardwareError, modbus.ModbusError, OSError)


class SevereRecovery(unittest.TestCase):
    def incident(self, *, port=1, version=VERSION, restart=False, earlier=False):
        """Produce a real held run, including STOP echo and a second bad position."""
        run = loops.PerDispense()
        self.addCleanup(run.doCleanups)
        run.setUp()
        t = self.t = run.t
        t.runner.shutdown()
        t.root = t.root / 'MicrowellFlow'
        self.new_runner(version)
        steps = [recipe.infusion() if port == 1 else recipe.wash()]
        script = [2]
        if earlier:
            steps = [recipe.infusion('first'), recipe.wash(cycles=1)] + steps
            script = [1, 0, 2]
        def persist(number, sample):
            if number == len(script):
                t.pump[3] = 26844
        run.inject = persist
        state = run.play(script, steps, terminal='fault', blocked=len(script))
        self.run_id = state['runId']
        self.assertEqual(state['postStopReview']['last']['raw'], 26844)
        self.assertTrue(state['stopAcknowledged'])
        self.assertEqual(state['interruptedPort'], port)
        self.assertEqual(state['postStopReadback']['samples'], 2)
        self.original = run.archive['summary']
        self.assertEqual(run.archive['appVersion'], version)
        if restart:
            self.restart()
        self.cancel = NoDelayEvent()
        self.lang = 'zh'
        # The first frame recorded hereafter belongs to the recovery path.
        t.rig.frames.clear()
        t.rig.on_read = None
        t.rig.filter = lambda *args: args[-1]
        self.home_reply = lambda frame: frame
        self.home_effect = lambda: t.pump.update({3: 0, 4: 0, 8: 0})
        self.latched = []
        old = t.rig.reply
        def reply(port, frame):
            if (port, frame) != HOME:
                return old(port, frame)
            t.rig.frames.append((port, frame))
            self.latched.append((t.runner.record.marker.exists(), service_guard.pending(t.root)))
            self.home_effect()
            return self.home_reply(frame)
        t.rig.reply = reply
        self.enterContext(patch.object(modbus, 'time', SimpleNamespace(
            monotonic=time.monotonic, sleep=lambda seconds: None)))

    def new_runner(self, version):
        t = self.t
        t.runner = executor.Runner(storage=t.root, clock=lambda: t.t, app_version=version)
        t.runner.wait = t.advance
        self.addCleanup(t.runner.shutdown)

    def restart(self):
        t = self.t
        before = tuple(t.rig.frames)
        t.runner.shutdown()
        self.new_runner(VERSION)
        self.assertEqual(tuple(t.rig.frames), before)
        self.assertTrue(t.runner.snapshot()['recoveryRequired'])
        self.assertEqual(t.runner.snapshot()['runId'], self.run_id)

    def args(self):
        t = self.t
        return t.cfg, 'isolated', t.root, t.runner, self.cancel, self.lang

    def read(self):
        return center.inspect(*self.args())

    def act(self, snap, **changes):
        args = dict(action=snap.action, confirmed=True, physical_stop=True,
                    zero_verified=snap.action in ('unlock', 'resolve'),
                    waste_isolated=snap.action in ('resolve', 'home'),
                    understood=snap.action == 'home')
        args.update(changes)
        return center.act(*self.args(), snap, **args)

    def assert_commands(self, homes=0, *, locked=True):
        t = self.t
        self.assertEqual(t.rig.writes, [HOME] * homes)
        self.assertEqual(self.latched, [(True, True)] * homes)
        self.assertEqual(t.runner.record.marker.exists(), locked)
        self.assertIs(t.runner.snapshot()['recoveryRequired'], locked)
        self.assertTrue(all(w.closed for w in t.rig.wires))

    def assert_archive(self):
        a = self.t.runner.record.read(self.run_id)
        self.assertEqual(a['archiveState'], 'incomplete')
        self.assertEqual(a['summary'], self.original)

    def assert_blocked(self):
        before = self.t.rig.writes
        try:
            now = self.read()
        except ERRORS:
            pass
        else:
            self.assertNotIn(now.action, ('home', 'unlock', 'resolve'))
        self.assertEqual(self.t.rig.writes, before)
        self.assertTrue(self.t.runner.record.marker.exists())

    def test_historical_073_p1_raw_available_without_bypassing_regular_inspection(self):
        self.incident(version='0.7.3', restart=True)
        with self.assertRaises(ValueError):
            rc_recover.inspect(*self.args())
        self.t.rig.frames.clear()
        r = self.read()
        self.assertEqual((r.position, r.target, r.port, r.speed, r.motion, r.alarm),
                         (26844, 0, 1, 1, 0, 0))
        self.assertEqual(r.action, 'home')
        self.assertGreaterEqual(self.t.rig.frames.count(SINGLE), 3)
        self.assertGreaterEqual(self.t.rig.frames.count(PAIR), 3)
        path = Path(r.report)
        self.assertEqual(path.parent, self.t.root / 'RecoveryReports')
        obj = json.loads(path.read_text(encoding='utf-8-sig'))
        self.assertIn('26844', str(obj))
        self.assertIn(self.run_id, str(obj))
        old = path.read_bytes()
        wires = len(self.t.rig.wires)
        self.lang = 'en'
        fresh = self.read()
        self.assertGreaterEqual(len(self.t.rig.wires), wires+2)
        self.assertEqual(fresh.action, 'home')
        self.assertNotEqual(Path(fresh.report), path)
        self.assertEqual(path.read_bytes(), old)
        self.assert_commands()

    def test_p1_single_home_only_then_independent_release_after_restart(self):
        self.incident(version='0.7.3', restart=True)
        r = self.read()
        self.assertEqual(r.action, 'home')
        first = len(self.t.rig.frames)
        handles = len(self.t.rig.wires)
        self.act(r)
        self.assert_commands(1)
        self.assertGreaterEqual(len(self.t.rig.wires), handles+2)
        i = self.t.rig.frames.index(HOME)
        self.assertGreaterEqual(self.t.rig.frames[first:i].count(SINGLE), 3)
        self.assertGreaterEqual(self.t.rig.frames[first:i].count(PAIR), 3)
        self.assertGreaterEqual(self.t.rig.frames[i+1:].count(PAIR), 2)
        self.assertTrue(service_guard.pending(self.t.root))
        self.restart()
        r = self.read()
        self.assertEqual(r.action, 'resolve')
        for key in ('confirmed', 'physical_stop', 'zero_verified', 'waste_isolated'):
            with self.subTest(key=key), self.assertRaises(ERRORS):
                self.act(r, **{key:False})
        self.assert_commands(1)
        self.act(self.read())
        self.assert_commands(1, locked=False)
        self.assertFalse(service_guard.pending(self.t.root))
        self.assert_archive()

    def test_p8_only_the_original_waste_port_no_speed_change_or_valve_command(self):
        self.incident(port=8)
        r = self.read()
        self.assertEqual((r.port, r.speed, r.action), (8, 2, 'home'))
        self.act(r)
        self.assert_commands(1)
        self.act(self.read())
        self.assert_commands(1, locked=False)
        self.assert_archive()

    def test_external_zero_after_earlier_review_only_releases_with_fresh_reads(self):
        self.incident(earlier=True)
        self.t.pump[3] = 0
        r = self.read()
        self.assertEqual(r.action, 'unlock')
        self.assert_commands()
        for key in ('confirmed', 'physical_stop', 'zero_verified'):
            with self.subTest(key=key), self.assertRaises(ERRORS):
                self.act(r, **{key:False})
        self.assert_commands()
        self.act(self.read())
        self.assert_commands(locked=False)
        self.assert_archive()
        self.assertEqual(self.original['zeroReviewCounts']['level1'], 1)

    def test_normal_nonzero_uses_ordinary_recovery_only(self):
        self.incident()
        self.t.pump.update({3: 20, 4: 20})
        r = self.read()
        self.assertEqual(r.action, 'standard')
        for action in ('home', 'unlock', 'empty', 'align', 'resolve'):
            with self.subTest(action=action), self.assertRaises(ERRORS):
                self.act(r, action=action, understood=True, waste_isolated=True)
        self.assert_commands()

    def test_no_motion_on_unconfirmed_or_mismatched_action(self):
        self.incident()
        r = self.read()
        self.assertEqual(r.action, 'home')
        for key in ('confirmed', 'physical_stop', 'waste_isolated', 'understood'):
            for value in (False, 1, 'yes'):
                with self.subTest(key=key, value=value), self.assertRaises(ERRORS):
                    self.act(r, **{key:value})
        for action in ('unlock', 'align', 'empty', 'resolve', 'standard'):
            with self.subTest(action=action), self.assertRaises(ERRORS):
                self.act(r, action=action, zero_verified=True)
        self.assert_commands()

    def test_home_denied_when_position_or_target_or_motion_changes(self):
        self.incident()
        for change in ({3:0}, {3:251}, {3:65535}, {4:250}, {4:65535}, {4:26594},
                       {8:1}, {8:2}, {7:0}, {7:2}, {7:3}, {31:1}, {30:257}):
            with self.subTest(change=change):
                r = self.read()
                with patch.dict(self.t.pump, change):
                    with self.assertRaises(ERRORS):
                        self.act(r)
                    if change != {3:0}:
                        self.assert_blocked()
                self.assert_commands()

    def test_valve_drift_alarm_or_changed_valve_id_blocks_motion(self):
        self.incident()
        for change in ({1:0, 2:0}, {1:8, 2:8}, {2:8}, {31:1}, {29:8}, {30:257}):
            with self.subTest(change=change):
                r = self.read()
                with patch.dict(self.t.valve, change):
                    with self.assertRaises(ERRORS):
                        self.act(r)
                    self.assert_blocked()
                self.assert_commands()

    def test_changed_usb_binding_and_run_marker_block_reuse(self):
        self.incident()
        r = self.read()
        with patch.dict(self.t.rig.ports[0], {'serial_number':'different'}):
            with self.assertRaises(ERRORS):
                self.act(r)
            self.assert_blocked()
        self.assert_commands()
        marker = self.t.runner.record.marker
        marker.write_text('00000000-0000-0000-0000-000000000000', encoding='ascii')
        with self.assertRaises(ERRORS):
            self.act(r)
        self.assert_blocked()
        self.assert_commands()

    def test_disagreement_between_single_and_paired_data_vetoes_home(self):
        self.incident()
        r = self.read()
        def mismatch(port, reg, request, reply):
            if (port, request) == SINGLE:
                return modbus.frame(bytes.fromhex('80 03 02 00 00'))
            return reply
        self.t.rig.filter = mismatch
        with self.assertRaises(ERRORS):
            self.act(r)
        self.assert_blocked()
        self.assert_commands()

    def test_reconnect_does_not_clear_bad_crc_or_let_it_trigger_home(self):
        self.incident()
        r = self.read()
        def corrupt(port, reg, request, reply):
            if (port, request) == PAIR:
                return bytes([*reply[:-1], reply[-1] ^ 1])
            return reply
        self.t.rig.filter = corrupt
        with self.assertRaises(ERRORS):
            self.act(r)
        self.assert_blocked()
        self.assert_commands()

    def test_cancellation_before_action(self):
        self.incident()
        r = self.read()
        self.cancel.set()
        with self.assertRaises(ERRORS):
            self.act(r)
        self.assert_commands()

    def test_zero_reverts_to_untrusted_raw_during_final_review(self):
        self.incident()
        self.t.pump[3] = 0
        r = self.read()
        self.assertEqual(r.action, 'unlock')
        self.t.pump[3] = 26844
        with self.assertRaises(ERRORS):
            self.act(r)
        self.assert_commands()

    def test_bad_home_echo_retains_marker_and_never_repeats_home(self):
        self.incident()
        r = self.read()
        self.home_reply = lambda f: bytes([*f[:-1], f[-1] ^ 1])
        self.home_effect = lambda: None
        with self.assertRaises(ERRORS):
            self.act(r)
        self.assert_commands(1)
        self.assertTrue(service_guard.pending(self.t.root))
        self.restart()
        self.assert_blocked()
        with self.assertRaises(ERRORS):
            self.act(r)
        self.assert_commands(1)
        self.t.pump[3] = 0
        review = self.read()
        self.assertEqual(review.action, 'resolve')
        self.act(review)
        self.assert_commands(1, locked=False)
        self.assert_archive()

    def test_persistent_invalid_position_after_home_never_issues_second_write(self):
        self.incident()
        r = self.read()
        self.home_effect = lambda: None
        with self.assertRaises(ERRORS):
            self.act(r)
        self.assert_commands(1)
        self.assertTrue(service_guard.pending(self.t.root))
        self.assert_blocked()
        with self.assertRaises(ERRORS):
            self.act(r)
        self.assert_commands(1)

    def test_recovery_report_storage_failure_does_not_release_or_move(self):
        self.incident()
        path = self.t.root / 'RecoveryReports'
        path.write_bytes(b'not a directory')
        self.assert_blocked()
        self.assert_commands()

    def test_motion_even_at_zero_is_not_unlockable(self):
        self.incident()
        self.t.pump.update({3: 0, 4: 0, 8: 1})
        self.assert_blocked()
        self.assert_commands()

    def test_stale_consent_after_program_restart_cannot_move(self):
        self.incident()
        previous = self.read()
        self.restart()
        with self.assertRaises(ERRORS):
            self.act(previous)
        self.assert_commands()

    def test_silent_command_reply_is_not_retried_on_reconnect(self):
        self.incident()
        self.home_reply = lambda f: b''
        with self.assertRaises(ERRORS):
            self.act(self.read())
        self.assert_commands(1)
        self.assertTrue(service_guard.pending(self.t.root))
        self.restart()
        self.assertEqual(self.read().action, 'resolve')
        self.assert_commands(1)

    def test_alarm_after_persisting_intent_before_tx_prevents_any_move(self):
        self.incident()
        previous = self.read()
        seen = []
        def alarm(port, register, count):
            if not seen and service_guard.pending(self.t.root):
                seen.append(port)
                self.t.pump[31] = 1
                self.t.valve[31] = 1
        self.t.rig.on_read = alarm
        with self.assertRaises(ERRORS):
            self.act(previous)
        self.assertTrue(seen)
        self.assert_commands()

    def test_losing_the_valve_after_home_keeps_pending_evidence(self):
        self.incident()
        def changed():
            self.t.pump[3] = 0
            self.t.valve.update({1:8, 2:8})
        self.home_effect = changed
        with self.assertRaises(ERRORS):
            self.act(self.read())
        self.assertTrue(service_guard.pending(self.t.root))
        self.assert_blocked()
        self.assert_commands(1)

    def test_target_changes_only_after_arming_but_before_output(self):
        self.incident()
        r = self.read()
        def new_target(port, register, count):
            if (port, register, count) == ('COM4', 3, 2) and service_guard.pending(self.t.root):
                self.t.pump[4] = 1
        self.t.rig.on_read = new_target
        with self.assertRaises(ERRORS):
            self.act(r)
        self.assertEqual(self.t.pump[4], 1)
        self.assert_commands()
        self.t.pump[4] = 0
        self.t.rig.on_read = None
        self.restart()
        self.assert_blocked()
        self.assert_commands()

    def test_three_matching_rounds_too_far_apart_are_not_a_pass(self):
        self.incident()
        r = self.read()
        with patch.object(center, 'monotonic', side_effect=[0, 1, 2, 9]):
            with self.assertRaises(center.IncidentError) as failure:
                self.act(r)
        self.assertIsInstance(failure.exception.__cause__, ValueError)
        report = json.loads(Path(failure.exception.report).read_bytes())
        self.assertEqual((report['stage'], len(report['rounds'])), ('error', 3))
        self.assertFalse(report['homeTransmissionPossible'])
        self.assert_commands()

    def test_changed_operator_report_cannot_authorize_action(self):
        self.incident()
        r = self.read()
        path = Path(r.report)
        report = json.loads(path.read_bytes())
        report['rounds'][0]['targetRaw'] = 1
        path.write_bytes(run_record.encoded(report))
        before = len(self.t.rig.frames)
        with self.assertRaises(ERRORS):
            self.act(r)
        self.assertEqual(len(self.t.rig.frames), before)
        self.assert_commands()

    def test_manual_intervention_invalidates_previous_dispense_evidence(self):
        self.incident()
        r = self.read()
        run_record.invalidate_drafts(self.t.root)
        with self.assertRaises(ERRORS):
            self.act(r)
        self.assert_blocked()
        self.assert_commands()

    def test_damaged_progress_or_earlier_attempt_blocks_motion(self):
        self.incident(restart=True)
        for suffix in ('.progress.json', '.snapshot.sha256', '.jsonl', '.recovery.jsonl'):
            with self.subTest(suffix=suffix):
                r = self.read()
                path = self.t.runner.record.runs / (self.run_id + suffix)
                before = path.read_bytes() if path.exists() else None
                path.write_bytes((before or b'') + b'{"torn"')
                with self.assertRaises(ERRORS):
                    self.act(r)
                self.assert_blocked()
                self.assert_commands()
                if before is None:
                    path.unlink()
                else:
                    path.write_bytes(before)

    def test_damaged_home_marker_cannot_be_released_or_repeated(self):
        self.incident()
        self.act(self.read())
        marker = self.t.root / service_guard.PENDING
        marker.write_bytes(b'')
        self.restart()
        for pos in (0, 26844):
            with self.subTest(position=pos):
                self.t.pump[3] = pos
                self.assert_blocked()
                self.assertTrue(service_guard.pending(self.t.root))
                self.assert_commands(1)

    def test_current_fault_must_agree_with_saved_dispense_and_stop(self):
        self.incident()
        r = self.read()
        for key, value in dict(state='stopped', faultDevice='valve', stopAttempted=False,
                               stopAcknowledged=False, interruptedMotion='draw', interruptedPort=8,
                               requestedRateUlMin=120, requestedTargetUl=1).items():
            with self.subTest(key=key), patch.dict(self.t.runner.status, {key:value}):
                self.assert_blocked()
                with self.assertRaises(ERRORS):
                    self.act(r)
                self.assert_commands()

    def test_outlier_stays_raw_in_intent_and_run_history(self):
        self.incident()
        self.act(self.read())
        intent = json.loads((self.t.root / service_guard.PENDING).read_bytes())
        self.assertEqual((intent['runId'], intent['port'], intent['wastePort']), (self.run_id, 1, 1))
        self.assertEqual((intent['startRaw'], intent['startUl']), (26844, None))
        self.assertTrue(intent['fixedWasteConfirmed'])
        self.assertFalse(intent['referenceConfirmed'])
        events = self.t.runner.record.read(self.run_id)['recoveryEvents']
        action, = [e for e in events if e['kind'] == 'service_intent']
        self.assertEqual((action['fromRaw'], action['fromUl']), (26844, None))
        self.assertEqual(action['serviceId'], intent['id'])
        self.assert_commands(1)

    def test_outlier_during_optical_return_then_zero_still_requires_review(self):
        self.incident()
        self.home_effect = lambda: self.t.pump.update({3:26844, 8:1})
        after_home = []
        def settle(port, register, count):
            if self.latched and (port, register) == ('COM4', 3):
                if after_home:
                    self.t.pump.update({3:0, 8:0})
                after_home.append(self.t.pump[3])
        self.t.rig.on_read = settle
        with self.assertRaises(center.IncidentError):
            self.act(self.read())
        self.assertEqual(after_home, [26844, 0, 0])
        self.assert_commands(1)
        self.assertTrue(service_guard.pending(self.t.root))
        review = self.read()
        self.assertEqual(review.action, 'resolve')
        self.act(review)
        self.assert_commands(1, locked=False)
        self.assert_archive()
