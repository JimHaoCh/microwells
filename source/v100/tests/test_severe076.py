"""Operator-reviewed zero after a *verified* P8 transfer. Temporary files and memory RTU only."""
from pathlib import Path
import unittest
from unittest.mock import patch

import manual034
import modbus
import pump036
import run_record
import service_guard
from desktop import rc_route, severe074 as center
import test_settled067 as recipe
import test_severe074 as old
import test_severe075 as p8


P8 = p8.P8
CONSENT = ('confirmed', 'physical_stop', 'zero_verified', 'power_continuous', 'waste_isolated')


class RoutedZero(unittest.TestCase):
    # Use the previous version's verified switch and interrupted-dispense fixture.
    # The position changes here only *after* that switch has a durable receipt.
    incident = p8.SevereWasteRecovery.incident
    new_runner = p8.SevereWasteRecovery.new_runner
    restart = p8.SevereWasteRecovery.restart
    args = p8.SevereWasteRecovery.args
    read = p8.SevereWasteRecovery.read
    initial = p8.SevereWasteRecovery.initial
    route = p8.SevereWasteRecovery.route
    at_waste = p8.SevereWasteRecovery.at_waste
    lose_echo = p8.SevereWasteRecovery.lose_echo
    service = p8.SevereWasteRecovery.service
    check = p8.SevereWasteRecovery.check
    assert_archive = p8.SevereWasteRecovery.assert_archive

    def zero(self):
        self.assertTrue(self.arrival.is_file())
        self.check(P8)
        self.t.pump.update({3:0, 4:0, 8:0})
        start = len(self.t.rig.frames)
        r = self.read()
        self.assertEqual((r.action, r.routed, r.p8), ('p8_zero', True, False))
        self.assertEqual((r.port, r.position, r.target, r.motion, r.alarm), (8, 0, 0, 0, 0))
        self.check_probe(start)
        self.check(P8)
        return r

    def ready(self, **options):
        self.route(self.initial(**options))
        return self.zero()

    def release(self, r, **changes):
        options = dict.fromkeys(CONSENT, True)
        options.update(action='p8_zero', project=self.t.project)
        options.update(changes)
        return center.act(*self.args(), r, **options)

    def check_probe(self, start):
        frames = self.t.rig.frames[start:]
        self.assertTrue(all(f[1] == 3 for port, f in frames))
        for request in (old.SINGLE, old.PAIR, p8.VALVE_PAIR):
            self.assertGreaterEqual(frames.count(request), 3)

    def history(self):
        return self.t.runner.record.read(self.run_id)['recoveryEvents']

    def no_offer(self):
        try:
            result = self.read()
        except old.ERRORS:
            return
        self.assertNotIn(result.action, ('p8_zero', 'unlock', 'resolve'))

    def assert_locked(self, r):
        with self.assertRaises(old.ERRORS):
            self.release(r)
        self.check(P8)

    def assert_released(self):
        self.check(P8, locked=False)
        self.assertFalse(service_guard.pending(self.t.root))
        self.assert_archive()
        self.assertFalse((self.t.runner.record.runs / (self.run_id + '.manifest.json')).exists())
        review, = [e for e in self.history() if e['kind'] == 'p8_zero_review']
        self.assertEqual((review['samples'], review['deviceWrites'], review['toPort']), (3, 0, 8))
        for key in ('physicalStop', 'referenceConfirmed', 'powerContinuous'):
            self.assertIs(review[key], True)
        for key in ('resumed', 'volumeConfirmed'):
            self.assertIs(review[key], False)

    def test_read_only_release_audited_before_unlock_preserves_original_experiment(self):
        r = self.ready(earlier=True)
        self.assertEqual(r.speed, 1)
        self.assertEqual(self.original['zeroReviewCounts']['level1'], 1)
        self.assertNotIn('p8_zero_review', [e['kind'] for e in self.history()])
        before = len(self.t.rig.frames)
        handles = len(self.t.rig.wires)
        observed = []
        original = run_record.RunRecord.record_recovery
        def record(record, key, entry):
            original(record, key, entry)
            if entry['kind'] == 'p8_zero_review':
                observed.append((key, record.marker.exists(), self.t.runner.snapshot()['recoveryRequired']))
        with patch.object(run_record.RunRecord, 'record_recovery', record):
            self.assertIsInstance(self.release(r), str)
        self.assertEqual(observed, [(self.run_id, True, True)])
        self.assertGreaterEqual(len(self.t.rig.wires), handles + 2)
        self.check_probe(before)
        self.assert_released()
        with self.assertRaises(old.ERRORS):
            self.release(r)
        self.assert_released()

    def test_original_120_ul_min_release_requires_speed_two(self):
        step = dict(recipe.infusion(), flowUlMin=120)
        with patch.object(recipe, 'infusion', return_value=step):
            r = self.ready()
        self.assertEqual(r.speed, 2)
        with patch.dict(self.t.pump, {7:1}):
            self.assert_locked(r)
            self.no_offer()
        self.release(self.read())
        self.assert_released()

    def test_075_verified_route_restored_without_replaying_switch(self):
        start = self.initial(version='0.7.5')
        original = run_record.RunRecord.record_recovery
        def previous_version(record, key, entry):
            # The saved route audit carries its writer's version on both lines.
            original(record, key, dict(entry, appVersion='0.7.5'))
        with patch.object(run_record.RunRecord, 'record_recovery', previous_version):
            self.route(start)
        self.assertEqual([e['appVersion'] for e in self.history()], ['0.7.5', '0.7.5'])
        self.restart()
        self.release(self.zero())
        self.assert_released()

    def test_reviewed_arrival_then_new_zero_observation_can_be_released(self):
        start = self.initial()
        self.lose_echo(start)
        review = self.read()
        self.assertEqual(review.action, 'p8_review')
        self.route(review)
        self.assertIs(self.history()[-1]['readOnly'], True)
        self.restart()
        self.release(self.zero())
        self.assert_released()

    def test_restart_invalidates_consent_but_fresh_zero_can_be_reviewed(self):
        stale = self.ready()
        self.restart()
        self.assert_locked(stale)
        self.lang = 'en'
        self.release(self.zero())
        self.assert_released()

    def test_power_continuity_zero_and_isolation_are_new_strict_consents(self):
        r = self.ready()
        before = len(self.t.rig.frames)
        for key in CONSENT:
            for value in (False, None, 1, 'yes'):
                with self.subTest(key=key, value=value), self.assertRaises(old.ERRORS):
                    self.release(r, **{key:value})
        with self.assertRaises(old.ERRORS):
            center.act(*self.args(), r, action='p8_zero', confirmed=True, physical_stop=True,
                       zero_verified=True, waste_isolated=True, project=self.t.project)
        self.assertEqual(len(self.t.rig.frames), before)
        self.check(P8)

    def test_zero_receipt_and_optical_return_are_not_interchangeable(self):
        self.route(self.initial())
        home = self.at_waste()
        self.assert_locked(home)
        zero = self.zero()
        with self.assertRaises(old.ERRORS):
            self.service(home)
        for action in ('unlock', 'resolve', 'p8', 'p8_review', 'home'):
            with self.subTest(action=action), self.assertRaises(old.ERRORS):
                self.release(zero, action=action, understood=True, pressure_clear=True,
                             waste_clear=True, primed=True)
        self.check(P8)

    def test_home_already_issued_must_use_original_service_review(self):
        self.route(self.initial())
        self.service(self.at_waste())
        self.assertTrue(service_guard.pending(self.t.root))
        self.restart()
        review = self.read()
        self.assertEqual(review.action, 'resolve')
        with self.assertRaises(old.ERRORS):
            self.release(review)
        self.check(P8, old.HOME)
        self.assertTrue(service_guard.pending(self.t.root))

    def test_unrouted_p8_does_not_inherit_zero_review(self):
        self.initial()
        self.t.pump.update({3:0, 4:0, 8:0})
        self.t.valve.update({1:8, 2:8})
        self.no_offer()
        self.check()

    def test_missing_or_torn_receipts_fail_closed(self):
        r = self.ready()
        for path in (self.intent, self.issued, self.arrival):
            raw = path.read_bytes()
            for content in (None, b'{"partial"'):
                with self.subTest(name=path.name, absent=content is None):
                    if content is None:
                        path.unlink()
                    else:
                        path.write_bytes(content)
                    self.assert_locked(r)
                    self.no_offer()
                    path.write_bytes(raw)

    def test_arrival_conflicting_with_original_valve_ack_cannot_authorize_zero(self):
        r = self.ready()
        raw = self.intent.read_bytes()
        self.assertEqual(self.arrival.read_bytes(), rc_route._receipt(raw, False))
        self.arrival.write_bytes(rc_route._receipt(raw, True))
        self.assert_locked(r)
        self.restart()
        self.no_offer()
        self.check(P8)

    def test_changed_run_snapshot_progress_and_journal_reject_zero(self):
        r = self.ready()
        runs = self.t.runner.record.runs
        for suffix in ('.snapshot.json', '.snapshot.sha256', '.progress.json', '.jsonl', '.recovery.jsonl'):
            with self.subTest(suffix=suffix):
                path = runs / (self.run_id + suffix)
                raw = path.read_bytes()
                path.write_bytes(raw + b'!')
                self.assert_locked(r)
                self.no_offer()
                path.write_bytes(raw)

    def test_service_manual_marker_or_new_manual_epoch_blocks_release(self):
        r = self.ready()
        for name in (service_guard.PENDING, 'recovery051.epoch', manual034.PENDING, pump036.PENDING):
            with self.subTest(name=name):
                marker = self.t.root / name
                self.assertFalse(marker.exists())
                marker.write_bytes(b'{}')
                self.assert_locked(r)
                self.no_offer()
                marker.unlink()
        run_record.invalidate_drafts(self.t.root)
        self.assert_locked(r)
        self.no_offer()

    def test_changed_run_marker_or_report_cannot_release(self):
        r = self.ready()
        for path in (self.t.runner.record.marker, Path(r.report)):
            with self.subTest(name=path.name):
                raw = path.read_bytes()
                path.write_bytes(raw + b'!')
                self.assert_locked(r)
                path.write_bytes(raw)

    def test_usb_or_waste_map_change_blocks_release(self):
        r = self.ready()
        for mapping, change in ((self.t.rig.ports[0], {'serial_number':'other-pump'}),
                                (self.t.rig.ports[1], {'serial_number':'other-valve'}),
                                (self.t.project['ports'][7], {'role':'chip'}),
                                (self.t.project['ports'][7], {'id':7})):
            with self.subTest(change=change), patch.dict(mapping, change):
                self.assert_locked(r)
                self.no_offer()
        with self.assertRaises(old.ERRORS):
            self.release(r, project=None)
        self.check(P8)

    def test_reversal_alarm_speed_identity_or_valve_change_blocks_zero_review(self):
        r = self.ready()
        for registers, changes in (
                (self.t.pump, ({3:26844}, {3:1}, {4:1}, {4:65535}, {7:0}, {7:2}, {7:3},
                               {31:1}, {29:513}, {30:257})),
                (self.t.valve, ({1:1, 2:1}, {1:0, 2:0}, {2:1}, {31:1}, {29:8}, {30:257}))):
            for change in changes:
                with self.subTest(change=change), patch.dict(registers, change):
                    self.assert_locked(r)
                    self.no_offer()

    def test_single_register_disagreement_vetoes_even_matching_paired_zeros(self):
        r = self.ready()
        def mismatch(port, reg, request, reply):
            if (port, request) == old.SINGLE:
                return modbus.frame(bytes.fromhex('80 03 02 00 01'))
            return reply
        self.t.rig.filter = mismatch
        self.assert_locked(r)
        self.no_offer()

    def test_disconnect_or_bad_crc_during_confirmation_keeps_lock(self):
        r = self.ready()
        for mode in ('lost', 'crc'):
            def fail(port, reg, frame, response):
                if (port, frame) == old.PAIR:
                    if mode == 'lost':
                        raise OSError('Pump disconnected')
                    return bytes([*response[:-1], response[-1] ^ 1])
                return response
            with self.subTest(mode=mode), patch.object(self.t.rig, 'filter', fail):
                self.assert_locked(r)
        self.assertNotIn('p8_zero_review', [e['kind'] for e in self.history()])

    def test_cancel_before_confirmation_preserves_route(self):
        r = self.ready()
        self.cancel.set()
        self.assert_locked(r)
        self.assertTrue(self.arrival.is_file())

    def test_release_fails_if_zero_review_cannot_be_saved(self):
        r = self.ready()
        attempted = []
        original = run_record.RunRecord.record_recovery
        def fail(record, key, entry):
            if entry['kind'] == 'p8_zero_review':
                attempted.append(key)
                raise OSError('Cannot persist zero evidence')
            original(record, key, entry)
        with patch.object(run_record.RunRecord, 'record_recovery', fail):
            self.assert_locked(r)
        self.assertEqual(attempted, [self.run_id])
        self.assertNotIn('p8_zero_review', [e['kind'] for e in self.history()])
        self.assert_archive()

    def test_unrelated_service_entry_even_with_valid_checksum_blocks_zero(self):
        r = self.ready()
        record = self.t.runner.record
        record.acquire()
        try:
            record.record_recovery(self.run_id, dict(kind='service_intent', action='home'))
        finally:
            record.release()
        self.assert_locked(r)
        self.restart()
        self.no_offer()
        self.check(P8)

    def test_final_pump_reversal_after_review_requires_new_checks_after_restart(self):
        r = self.ready()
        original = run_record.RunRecord.record_recovery
        def reversal(record, key, entry):
            original(record, key, entry)
            if entry['kind'] == 'p8_zero_review':
                self.t.pump[3] = 26844
        with patch.object(run_record.RunRecord, 'record_recovery', reversal):
            self.assert_locked(r)
        self.assertEqual([e['kind'] for e in self.history()][-2:], ['p8_zero_review', 'recovery_failed'])
        self.assert_archive()
        self.restart()
        self.no_offer()
        fresh = self.zero()
        before = len(self.t.rig.frames)
        self.release(fresh)
        self.check_probe(before)
        self.check(P8, locked=False)
        self.assertEqual([e['kind'] for e in self.history()][-2:], ['p8_zero_review', 'recovery_verified'])
        self.assert_archive()

    def test_final_runner_rechecks_original_speed_even_with_stationary_zero(self):
        r = self.ready()
        original = run_record.RunRecord.record_recovery
        def changed(record, key, entry):
            original(record, key, entry)
            if entry['kind'] == 'p8_zero_review':
                self.t.pump[7] = 2
        with patch.object(run_record.RunRecord, 'record_recovery', changed):
            self.assert_locked(r)
        self.assertEqual(self.history()[-1]['kind'], 'recovery_failed')
        self.assert_archive()

    def test_stable_but_wrong_port_during_final_runner_check_vetoes_release(self):
        r = self.ready()
        original = run_record.RunRecord.record_recovery
        def changed(record, key, entry):
            original(record, key, entry)
            if entry['kind'] == 'p8_zero_review':
                self.t.valve.update({1:1, 2:1})
        with patch.object(run_record.RunRecord, 'record_recovery', changed):
            self.assert_locked(r)
        self.assertEqual(self.history()[-1]['kind'], 'recovery_failed')
        self.assert_archive()

    def test_arrival_changed_while_runner_reads_cannot_be_released(self):
        r = self.ready()
        armed = []
        original = run_record.RunRecord.record_recovery
        def review(record, key, entry):
            original(record, key, entry)
            if entry['kind'] == 'p8_zero_review':
                armed.append(key)
        def corrupt(port, reg, count):
            if armed and port == 'COM4' and reg == 3:
                self.arrival.write_bytes(b'{}')
        self.t.rig.on_read = corrupt
        with patch.object(run_record.RunRecord, 'record_recovery', review):
            self.assert_locked(r)
        self.assertEqual(armed, [self.run_id])
        self.assertEqual(self.arrival.read_bytes(), b'{}')
        self.assert_archive()
