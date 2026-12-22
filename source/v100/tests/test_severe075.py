"""P8 recovery of an interrupted 26844 dispense using temporary records and simulated RTU."""
from copy import deepcopy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import modbus
import run_record
import service_guard
from desktop import bypass075, severe074 as center, waste052
import test_auto036 as auto
import test_severe074 as old


P8 = ('COM5', modbus.write_request(128, 2, 8))
VALVE_PAIR = ('COM5', modbus.read_request(128, 1, 2))
CONSENT = ('confirmed', 'physical_stop', 'pressure_clear', 'primed', 'waste_clear')


class SevereWasteRecovery(unittest.TestCase):
    # Reuse the actual interrupted automatic dispense without collecting the
    # 0.7.4 tests a second time.
    incident = old.SevereRecovery.incident
    new_runner = old.SevereRecovery.new_runner
    restart = old.SevereRecovery.restart
    args = old.SevereRecovery.args
    assert_archive = old.SevereRecovery.assert_archive

    def read(self):
        return center.inspect(*self.args(), project=self.t.project)

    def initial(self, **options):
        self.incident(**options)
        r = self.read()
        self.assertEqual((r.action, r.port, r.position, r.target), ('home', 1, 26844, 0))
        self.assertIs(r.p8, True)
        self.assertIs(r.routed, False)
        self.intent, self.issued, self.arrival = waste052._paths(self.t.root, r._reading)
        self.check()
        return r

    def route(self, r, **kwargs):
        options = dict.fromkeys(CONSENT, True)
        options.update(action='p8_review' if r.action == 'p8_review' else 'p8', project=self.t.project)
        options.update(kwargs)
        return center.act(*self.args(), r, **options)

    def service(self, r, **kwargs):
        kwargs.setdefault('project', self.t.project)
        if r.routed and r.action == "home":
            for name in ("pressure_clear","primed","waste_clear"):
                kwargs.setdefault(name, True)
        return old.SevereRecovery.act(self, r, **kwargs)

    def check(self, *writes, locked=True):
        t = self.t
        self.assertEqual(t.rig.writes, list(writes))
        self.assertEqual(self.latched, [(True, True)] * writes.count(old.HOME))
        self.assertEqual(t.runner.record.marker.exists(), locked)
        self.assertIs(t.runner.snapshot()['recoveryRequired'], locked)
        self.assertTrue(all(w.closed for w in t.rig.wires))

    def at_waste(self):
        r = self.read()
        self.assertEqual((r.port, r.position, r.target, r.motion, r.action), (8, 26844, 0, 0, 'home'))
        self.assertIs(r.routed, True)
        self.assertIs(r.p8, False)
        self.check(P8)
        return r

    def no_route(self):
        try:
            r = self.read()
        except old.ERRORS:
            return
        self.assertFalse(r.p8)
        self.assertNotEqual(r.action, 'p8_review')
        return r

    def lose_echo(self, r):
        with patch.object(self.t.rig, 'write_reply', lambda frame: b''):
            with self.assertRaises(old.ERRORS):
                self.route(r)
        self.check(P8)
        self.assertTrue(self.intent.is_file() and self.issued.is_file())
        self.assertFalse(self.arrival.exists())
        self.assertFalse(service_guard.pending(self.t.root))

    def test_074_to_075_separate_valve_return_and_release_across_restarts(self):
        r = self.initial(version='0.7.4', restart=True, earlier=True)
        latched = []
        def record_tx(frame):
            latched.append((self.intent.is_file(), self.issued.is_file(), self.arrival.exists(),
                            self.t.runner.record.marker.exists()))
            return frame
        self.t.rig.write_reply = record_tx
        self.assertIsInstance(self.route(r), str)
        self.check(P8)
        self.assertEqual(latched, [(True, True, False, True)])
        self.assertTrue(self.arrival.is_file())
        self.assertFalse(service_guard.pending(self.t.root))
        intent = json.loads(self.intent.read_bytes())
        self.assertEqual((intent['source'], intent['destination'], intent['positionRaw']), (1, 8, 26844))
        self.assertIs(intent['volumeConfirmed'], False)
        history = self.t.runner.record.read(self.run_id)['recoveryEvents']
        self.assertEqual([e['kind'] for e in history], ['p8_selection_intent', 'p8_selection_verified'])
        for event in history:
            self.assertEqual((event['positionRaw'], event['positionUl'], event['pumpWrites']), (26844, None, 0))
        frames = self.t.rig.frames
        after = frames[frames.index(P8) + 1:]
        self.assertGreaterEqual(after.count(VALVE_PAIR), 2)
        self.assertGreaterEqual(after.count(old.PAIR), 2)
        self.assertEqual(self.t.pump[3], 26844)
        self.restart()
        at8 = self.at_waste()
        for key in ('confirmed', 'physical_stop', 'waste_isolated', 'understood'):
            with self.subTest(key=key), self.assertRaises(old.ERRORS):
                self.service(at8, **{key:False})
        self.check(P8)
        self.service(at8)
        self.check(P8, old.HOME)
        self.assertTrue(service_guard.pending(self.t.root))
        self.restart()
        zero = self.read()
        self.assertEqual((zero.action, zero.port, zero.position, zero.target), ('resolve', 8, 0, 0))
        with self.assertRaises(old.ERRORS):
            self.service(zero, zero_verified=False)
        self.check(P8, old.HOME)
        self.service(zero)
        self.check(P8, old.HOME, locked=False)
        self.assertFalse(service_guard.pending(self.t.root))
        self.assert_archive()

    def test_old_run_and_current_map_must_both_identify_p8_as_waste(self):
        default = auto.default_project
        def different_map(*args, **kwargs):
            project = default(*args, **kwargs)
            project['ports'][7]['role'] = 'reagent'
            return project
        with patch.object(auto, 'default_project', different_map):
            self.incident(version='0.7.3', restart=True)
        self.t.project['ports'][7]['role'] = 'waste'
        self.no_route()
        self.check()

    def test_p8_already_selected_cannot_be_selected_again(self):
        self.incident(port=8)
        r = self.read()
        self.assertEqual((r.action, r.port, r.routed, r.p8), ('home', 8, False, False))
        with self.assertRaises(old.ERRORS):
            self.route(r)
        self.check()

    def test_missing_project_or_changed_hardware_map_never_authorizes_switch(self):
        r = self.initial()
        altered = deepcopy(self.t.project)
        altered['hardware']['pump']['port'] = 'COM7'
        for project in (None, {}, altered):
            with self.subTest(project=bool(project)), self.assertRaises(old.ERRORS):
                self.route(r, project=project)
        for change in ({'id':7}, {'role':'chip'}):
            with self.subTest(change=change), patch.dict(self.t.project['ports'][7], change):
                self.no_route()
                with self.assertRaises(old.ERRORS):
                    self.route(r)
        self.check()

    def test_select_and_review_require_independent_explicit_consent(self):
        r = self.initial()
        for reviewing in (False, True):
            if reviewing:
                self.lose_echo(r)
                r = self.read()
                self.assertEqual(r.action, 'p8_review')
            for key in CONSENT:
                for value in (False, None, 1, 'yes'):
                    with self.subTest(review=reviewing, key=key, value=value), self.assertRaises(old.ERRORS):
                        self.route(r, **{key:value})
            self.check(*([P8] if reviewing else []))
            self.assertFalse(self.arrival.exists())

    def test_stale_or_forged_type_of_action_cannot_repeat_or_skip_route(self):
        r = self.initial()
        for action in ('p8_review', 'p8_empty', 'p8_home', 'resolve', 'unlock'):
            with self.subTest(action=action), self.assertRaises(old.ERRORS):
                self.route(r, action=action)
        self.check()
        self.route(r)
        next_read = self.at_waste()
        for previous in (r, next_read):
            for action in ('p8', 'p8_review'):
                with self.subTest(port=previous.port, action=action), self.assertRaises(old.ERRORS):
                    self.route(previous, action=action)
        with self.assertRaises(old.ERRORS):
            self.service(r)
        self.check(P8)

    def test_old_confirmation_invalid_after_restart(self):
        r = self.initial()
        self.restart()
        with self.assertRaises(old.ERRORS):
            self.route(r)
        self.check()

    def test_position_motion_alarm_and_usb_changes_prevent_switch(self):
        r = self.initial()
        t = self.t
        for mapping, changes in ((t.pump, ({3:0}, {3:26843}, {4:1}, {7:2}, {8:1}, {31:1}, {29:513})),
                                 (t.valve, ({1:0, 2:0}, {1:2, 2:2}, {2:8}, {31:1}, {30:257})),
                                 (t.rig.ports[0], ({'serial_number':'other'},)),
                                 (t.rig.ports[1], ({'serial_number':'other'},))):
            for change in changes:
                with self.subTest(change=change), patch.dict(mapping, change):
                    with self.assertRaises(old.ERRORS):
                        self.route(r)
                    self.no_route()
                    self.check()

    def test_altered_run_or_inspection_report_cannot_authorize_switch(self):
        r = self.initial()
        for path in (Path(r.report), self.t.runner.record.marker,
                     self.t.runner.record.runs / (self.run_id + '.jsonl')):
            with self.subTest(file=path.name):
                raw = path.read_bytes()
                path.write_bytes(raw + b'!')
                with self.assertRaises(old.ERRORS):
                    self.route(r)
                path.write_bytes(raw)
                self.check()

    def test_stale_manual_epoch_rejects_valve_command(self):
        r = self.initial()
        run_record.invalidate_drafts(self.t.root)
        with self.assertRaises(old.ERRORS):
            self.route(r)
        self.no_route()
        self.check()

    def test_late_target_change_after_intent_vetoes_valve_write(self):
        r = self.initial()
        def changed(port, reg, width):
            if self.intent.exists():
                self.t.pump[4] = 1
        self.t.rig.on_read = changed
        with self.assertRaises(old.ERRORS):
            self.route(r)
        self.assertEqual(self.t.pump[4], 1)
        self.check()

    def test_io_lost_before_valve_tx(self):
        r = self.initial()
        def lose_pump(port, reg, request, response):
            if (port, request) == old.PAIR:
                raise OSError('Pump disconnected')
            return response
        self.t.rig.filter = lose_pump
        with self.assertRaises(old.ERRORS):
            self.route(r)
        self.check()
        self.assertFalse(self.issued.exists())

    def test_pump_motion_during_reservation_flush_is_seen_before_tx(self):
        r = self.initial()
        save = bypass075.write_new
        def flush(path, data):
            save(path, data)
            if path == self.issued:
                self.t.pump[8] = 1
        with patch.object(bypass075, 'write_new', flush), self.assertRaises(old.ERRORS):
            self.route(r)
        self.assertTrue(self.issued.exists())
        self.assertFalse(self.arrival.exists())
        self.check()
        self.t.pump[8] = 0
        self.restart()
        self.no_route()
        self.check()

    def test_valve_drift_while_recording_audit_prevents_first_tx(self):
        r = self.initial()
        log = run_record.RunRecord.record_recovery
        def drift(record, key, entry):
            log(record, key, entry)
            if entry["kind"] == "p8_selection_intent":
                self.t.valve.update({1: 3, 2: 3})
        with patch.object(run_record.RunRecord, 'record_recovery', drift), self.assertRaises(old.ERRORS):
            self.route(r)
        self.assertEqual(self.t.valve[1], 3)
        self.check()

    def test_expired_final_sample_cannot_be_used_for_switch(self):
        r = self.initial()
        with patch.object(bypass075, 'monotonic', side_effect=[4., 6.01]), self.assertRaises(old.ERRORS):
            self.route(r)
        self.assertTrue(self.issued.exists())
        self.check()

    def test_zero_changed_before_home_requires_explicit_read_only_review(self):
        r = self.initial()
        self.route(r)
        self.t.pump.update({3:0, 4:0, 8:0})
        self.assertEqual(self.read().action, 'p8_zero')
        self.check(P8)

    def test_no_inherited_pressure_or_waste_consent_at_p8(self):
        self.route(self.initial())
        r = self.at_waste()
        for key in ('primed','pressure_clear','waste_clear'):
            with self.subTest(key=key), self.assertRaises(old.ERRORS):
                self.service(r, **{key:False})
        self.check(P8)

    def test_expired_final_sample_inhibits_optical_home_at_p8(self):
        self.route(self.initial())
        r = self.at_waste()
        with patch.object(bypass075,'MAX_FINAL_SAMPLE_AGE',0), self.assertRaises(old.ERRORS):
            self.service(r)
        self.check(P8)

    def test_lost_valve_reply_p8_review_is_read_only_across_restart(self):
        r = self.initial(version='0.7.3', restart=True)
        self.lose_echo(r)
        self.restart()
        review = self.read()
        self.assertEqual((review.port, review.action, review.p8), (8, 'p8_review', False))
        for action in ('p8', 'home', 'resolve', 'unlock'):
            with self.subTest(action=action), self.assertRaises(old.ERRORS):
                self.route(review, action=action)
        start = len(self.t.rig.frames)
        self.route(review)
        self.assertTrue(self.arrival.exists())
        self.assertGreaterEqual(self.t.rig.frames[start:].count(old.PAIR), 3)
        self.assertGreaterEqual(self.t.rig.frames[start:].count(old.SINGLE), 3)
        with self.assertRaises(old.ERRORS):
            self.route(review)
        self.check(P8)
        self.restart()
        self.service(self.at_waste())
        self.check(P8, old.HOME)
        self.service(self.read())
        self.check(P8, old.HOME, locked=False)
        self.assert_archive()

    def test_lost_reply_and_valve_not_at_p8_never_repeats_command(self):
        r = self.initial()
        self.lose_echo(r)
        self.t.valve.update({1:1, 2:1})
        self.restart()
        now = self.no_route()
        if now:
            self.assertNotIn(now.action, ('home', 'resolve', 'unlock'))
        with self.assertRaises(old.ERRORS):
            self.route(r)
        self.check(P8)

    def test_alarm_or_drift_after_lost_echo_prevents_receipt(self):
        r = self.initial()
        self.lose_echo(r)
        review = self.read()
        self.assertEqual(review.action, 'p8_review')
        for words, change in ((self.t.pump, {4:1}), (self.t.pump, {3:26843}), (self.t.pump, {8:1}),
                              (self.t.valve, {31:1}), (self.t.valve, {2:1}), (self.t.pump, {7:2})):
            with self.subTest(change=change), patch.dict(words, change):
                with self.assertRaises(old.ERRORS):
                    self.route(review)
                self.no_route()
                self.assertFalse(self.arrival.exists())
                self.check(P8)

    def test_disconnect_during_post_switch_probe_retains_single_issue(self):
        r = self.initial()
        def disconnect(port, reg, width):
            if port == 'COM4' and self.issued.exists() and self.t.rig.writes:
                raise OSError('Pump no longer connected')
        self.t.rig.on_read = disconnect
        with self.assertRaises(old.ERRORS):
            self.route(r)
        self.check(P8)
        self.assertFalse(self.arrival.exists())
        self.t.rig.on_read = None
        self.restart()
        review = self.read()
        self.assertEqual(review.action, 'p8_review')
        self.route(review)
        self.at_waste()

    def test_receipts_must_still_agree_before_home(self):
        self.route(self.initial())
        at8 = self.at_waste()
        for path in (self.intent, self.issued, self.arrival):
            with self.subTest(file=path.name):
                raw = path.read_bytes()
                data = json.loads(raw)
                data['unexpected'] = True
                path.write_bytes(run_record.encoded(data))
                with self.assertRaises(old.ERRORS):
                    self.service(at8)
                now = self.no_route()
                if now:
                    self.assertNotEqual(now.action, 'home')
                self.check(P8)
                path.write_bytes(raw)

    def test_current_waste_map_or_valve_drift_blocks_routed_home(self):
        self.route(self.initial())
        at8 = self.at_waste()
        for mapping, change in ((self.t.project['ports'][7], {'role':'chip'}),
                                (self.t.valve, {1:1, 2:1}), (self.t.valve, {31:1}),
                                (self.t.pump, {4:2}), (self.t.pump, {8:1})):
            with self.subTest(change=change), patch.dict(mapping, change):
                with self.assertRaises(old.ERRORS):
                    self.service(at8)
                self.check(P8)

    def test_no_routed_home_replay_even_when_pump_echo_is_lost(self):
        self.route(self.initial())
        at8 = self.at_waste()
        self.home_reply = lambda request: b''
        with self.assertRaises(old.ERRORS):
            self.service(at8)
        self.check(P8, old.HOME)
        self.restart()
        r = self.read()
        self.assertEqual(r.action, 'resolve')
        self.assertFalse(r.p8)
        self.service(r)
        self.check(P8, old.HOME, locked=False)
        self.assert_archive()

    def test_unwritable_issue_record_prevents_valve_from_being_sent(self):
        r = self.initial()
        save = bypass075.write_new
        def fail_issue(path, data):
            if path == self.issued:
                raise OSError('Cannot record issue')
            return save(path, data)
        with patch.object(bypass075, 'write_new', fail_issue), self.assertRaises(old.ERRORS):
            self.route(r)
        self.assertFalse(self.issued.exists())
        self.check()

    def test_unwritable_arrival_can_only_be_reviewed(self):
        r = self.initial()
        save = bypass075.write_new
        def fail_arrival(path, data):
            if path == self.arrival:
                raise OSError('Cannot record arrival')
            return save(path, data)
        with patch.object(bypass075, 'write_new', fail_arrival), self.assertRaises(old.ERRORS):
            self.route(r)
        self.check(P8)
        self.restart()
        review = self.read()
        self.assertEqual(review.action, 'p8_review')
        self.route(review)
        self.at_waste()
        history = self.t.runner.record.read(self.run_id)['recoveryEvents']
        self.assertIs(history[-1]['readOnly'], True)

    def test_cancel_while_persisting_intent_prevents_motion(self):
        r = self.initial()
        save = waste052.write_new
        def cancel_intent(path, data):
            save(path, data)
            if path == self.intent:
                self.cancel.set()
        with patch.object(waste052, 'write_new', cancel_intent), self.assertRaises(old.ERRORS):
            self.route(r)
        self.assertTrue(self.cancel.is_set())
        self.assertFalse(self.issued.exists())
        self.check()

    def test_journal_damage_or_service_marker_after_routing_blocks_return(self):
        self.route(self.initial())
        at8 = self.at_waste()
        journal = self.t.runner.record.runs / (self.run_id + '.recovery.jsonl')
        for path in (journal, self.t.root / service_guard.PENDING):
            with self.subTest(file=path.name):
                before = path.read_bytes() if path.exists() else None
                path.write_bytes((before or b'') + b'{"partial"')
                with self.assertRaises(old.ERRORS):
                    self.service(at8)
                now = self.no_route()
                if now:
                    self.assertNotEqual(now.action, 'home')
                self.check(P8)
                if before is None:
                    path.unlink()
                else:
                    path.write_bytes(before)

    def test_arrival_corruption_after_successful_return_blocks_release(self):
        self.route(self.initial())
        self.service(self.at_waste())
        zero = self.read()
        self.assertEqual(zero.action, 'resolve')
        self.arrival.write_bytes(b'{}')
        with self.assertRaises(old.ERRORS):
            self.service(zero)
        self.assertTrue(service_guard.pending(self.t.root))
        self.check(P8, old.HOME)
