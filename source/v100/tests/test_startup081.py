"""Launch from a persisted terminal incident with a Tcl-only UI and memory RTU.

Replay the complete 128-frame 120 µL tail before each relaunch. Readings after
reopening are simulated. No live COM port or user approval is involved.
"""
import gc
import json
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

import bundle077
import executor
import modbus
import test_field080 as field
from desktop import VERSION, application, center074, history071, rc_panel, storage
from test_manual034 import NoDelayEvent
from test_headless050 import WidgetRecorder


class Startup081(TestCase):

    def mount(self, *, extra=False, prior_l2=False, lang='zh', manual=False, source=VERSION):
        gc.collect()
        replay = field.TailReplay()
        self.addCleanup(replay.doCleanups)
        with patch.object(field, 'VERSION', source):
            project, status, self.original = replay.replay(120, extra_step=extra, prior_l2=prior_l2)
        self.t = t = replay.rig
        replay.cold.shutdown()
        t.runner.shutdown()
        self.runner = runner = executor.Runner(storage=t.root, clock=lambda: t.t, app_version=VERSION)
        self.addCleanup(runner.shutdown)
        self.rid = status['runId']
        self.assertEqual(runner.archive(self.rid)['appVersion'], source)
        self.assertTrue(runner.snapshot()['restarted'])
        self.assertTrue(runner.snapshot()['recoveryRequired'])
        self.assertEqual(self.original.get('scheduleOutcome'), None if extra else 'ended_unverified')
        self.enterContext(patch.object(modbus, 'time', SimpleNamespace(monotonic=time.monotonic, sleep=lambda _: None)))
        self.enterContext(patch.object(rc_panel, 'Event', NoDelayEvent))
        self.enterContext(patch.object(center074, 'Event', NoDelayEvent))
        self.prompt = self.enterContext(patch.object(application.messagebox, '_show', return_value='no'))
        t.rig.on_read = None
        t.rig.filter = lambda port, reg, tx, rx: rx
        t.pump.update({3: 0, 4: 0, 7: 1, 8: 0})
        self.assertEqual((t.valve[1], t.valve[2]), (1, 1))
        self.before = len(t.rig.frames)
        self.originalEvents = runner.archive(self.rid)['events']
        storage.save(t.root/'Desktop'/'workspace.json', project, dict(lang=lang, wiring='isolated'))
        if manual:
            (t.root/'manual-pump.pending').write_bytes(b'{}')
        self.w = w = WidgetRecorder()
        self.addCleanup(w.root.destroy)
        a = self.app = application.Application(w.root, t.root, runner)

        # Run the unmodified device worker and UI completion callbacks on this
        # thread. Tk must remain on its owning thread in the headless harness.
        def io(worker, done):
            a.pending = True
            a.indicate()
            value = worker()
            a.pending = False
            done(value)

        self.enterContext(patch.object(a, 'io', side_effect=io))
        self.assertEqual(a.active, 'gate')
        self.assertEqual(len(t.rig.frames), self.before)

    def inspect(self):
        jobs = [j[1] for j in self.w.pending if j[0] == 'idle' and j[1].endswith('inspect')]
        self.assertEqual(len(jobs), 1, self.w.labels())
        self.w.tcl.call(jobs[0])
        if self.app.callback:
            self.app.callback()
        self.assertEqual(self.w.errors, [])

    def check_lock(self, *, released=False):
        self.assertFalse(self.app.busy())
        self.assertEqual((self.app.active, self.app.stage060), ('gate', 'check'))
        self.assertIsNone(self.app.test_cancel)
        self.assertEqual(self.w.errors, [])
        self.prompt.assert_not_called()
        self.assertEqual(self.runner.record.marker.exists(), not released)
        self.assertIs(self.runner.snapshot()['recoveryRequired'], not released)
        self.assertIs(self.app.status['recoveryRequired'], not released)
        self.assertTrue(all(w.closed for w in self.t.rig.wires))
        self.assertEqual([tx for p, tx in self.t.rig.frames[self.before:] if tx[1] != 3], [])
        original = self.runner.archive(self.rid)
        self.assertEqual(original['summary'], self.original)
        self.assertEqual(original['events'], self.originalEvents)
        self.assertEqual(original['archiveState'], 'incomplete')
        if not released:
            self.assertFalse(any(e['kind'] == 'recovery_verified' for e in original.get('recoveryEvents', [])))
        return original

    def released(self):
        archive = self.check_lock(released=True)
        events = archive['recoveryEvents']
        self.assertEqual([e['kind'] for e in events], ['recovery_verified'])
        entry, = events
        self.assertEqual(entry['verification'], 'startup-readonly-6')
        for key in ('operatorConfirmed', 'physicalStopConfirmed', 'volumeConfirmed'):
            self.assertIs(entry[key], False)
        self.assertIs(entry['automatic'], True)
        self.assertEqual((entry['pumpPositionUl'], entry['valvePort'], entry['deviceWrites']), (0, 1, 0))
        self.assertEqual((entry['samples'], len(entry['rounds'])), (6, 6))
        # Check the actual wire requests independently of the saved count.
        frames = self.t.rig.frames[self.before:]
        for port, regs in [('COM4', ((27, 5), (29, 1), (3, 2), (7, 2), (3, 1), (4, 1), (7, 1), (8, 1))),
                           ('COM5', ((27, 5), (29, 1), (1, 2)))]:
            for reg, width in regs:
                self.assertEqual(frames.count((port, modbus.read_request(128, reg, width))), 6, (port, reg, width))
        self.assertEqual(self.runner.snapshot()['state'], 'idle')
        self.assertIsNone(self.app.resume_offer060)
        self.assertFalse(self.app.checked_zero060)
        self.assertFalse(self.app.just_reset060)
        self.assertNotIn('確認已停穩回零，核對並解鎖', self.w.labels())
        return entry

    def test_cold_start_terminal_120_without_click_movement_or_redose(self):
        self.mount()
        self.inspect()
        entry = self.released()
        labels = self.w.labels()
        self.assertRegex(labels, r'六輪|6[／/]6')
        self.assertIn('自動解鎖', labels)
        self.assertIn('待核實', labels)
        n = len(self.t.rig.frames)
        for _ in range(3):
            if self.app.callback:
                self.app.callback()
        self.assertEqual(len(self.t.rig.frames), n)
        self.assertEqual(self.runner.archive(self.rid)['recoveryEvents'], [entry])
        with ZipFile(bundle077.location(self.runner.record, self.rid)) as z:
            saved = json.loads(z.read('run.json'))
            self.assertEqual(saved['summary'], self.original)
            self.assertEqual(saved['recoveryEvents'], [entry])
        row = dict(id=self.rid, origin='disk', mode='hardware', status='fault')
        _, summary, receipt = history071.local_review(self.app, row)
        self.assertEqual(summary, self.original)
        self.assertIsNotNone(receipt)
        self.assertEqual(history071.lock_state(self.app), 'clear')

    def test_upgrade_from_080_preserves_old_record(self):
        self.mount(source='0.8.0')
        self.inspect()
        self.released()
        self.assertEqual(self.runner.archive(self.rid)['appVersion'], '0.8.0')

    def test_prior_verified_recovery_does_not_authorize_or_block_this_stroke(self):
        self.mount(prior_l2=True, lang='en')
        self.inspect()
        self.released()
        self.assertIn('unverified', self.w.labels().lower())

    def test_mismatch_between_valve_actual_and_target(self):
        self.mount()
        self.t.valve[2] = 8
        self.inspect()
        self.check_lock()

    def test_other_stable_valve_port_is_not_the_original_port(self):
        self.mount()
        self.t.valve.update({1: 8, 2: 8})
        self.inspect()
        self.check_lock()

    def test_changed_adapter_location(self):
        self.mount()
        self.t.rig.ports[1]['location'] = 'different'
        self.inspect()
        self.check_lock()

    def test_changed_firmware(self):
        self.mount()
        self.t.pump[30] += 1
        self.inspect()
        self.check_lock()

    def test_stopped_nonzero_is_not_accepted_as_home(self):
        self.mount()
        self.t.pump.update({3: 1, 4: 1})
        self.inspect()
        self.check_lock()

    def test_zero_with_active_target(self):
        self.mount()
        self.t.pump[4] = 1
        self.inspect()
        self.check_lock()

    def test_alarm_on_pump(self):
        self.mount()
        self.t.pump[31] = 1
        self.inspect()
        self.check_lock()

    def test_motion_flag_set_at_zero(self):
        self.mount()
        self.t.pump[8] = 1
        self.inspect()
        self.check_lock()

    def test_manual_pending_blocks_automatic_path(self):
        self.mount(manual=True)
        self.assertFalse(any(j[0] == 'idle' and j[1].endswith('inspect') for j in self.w.pending))
        self.assertEqual(len(self.t.rig.frames), self.before)
        self.check_lock()

    def test_progress_seal_damaged_before_idle_callback(self):
        self.mount()
        path = self.runner.record.runs / (self.rid + '.progress.json')
        path.write_bytes(b'{}')
        self.inspect()
        self.check_lock()

    def test_missing_receipt_write_cannot_clear_latch(self):
        self.mount()
        with patch.object(type(self.runner.record), 'record_recovery', side_effect=OSError('disk full')) as log:
            self.inspect()
        self.assertTrue(log.called)
        self.check_lock()

    def test_later_wait_keeps_manual_review_even_at_clean_zero(self):
        self.mount(extra=True)
        self.inspect()
        self.check_lock()
        self.assertIn('確認已停穩回零，核對並解鎖', self.w.labels())

    def test_still_out_of_range_offers_manual_route_without_writing(self):
        self.mount()
        self.t.pump[3] = 26844
        self.inspect()
        self.check_lock()
        self.assertIn('只切閥至 P8', self.w.labels())

    def on_sixth(self, channel, effect):
        self.mount()
        reached = []

        def read(port, reg, width):
            if (port, reg, width) == channel:
                reached.append(len(self.t.rig.frames))
                if len(reached) == 6:
                    effect()

        self.t.rig.on_read = read
        self.inspect()
        self.assertGreaterEqual(len(reached), 6, self.w.labels())
        self.check_lock()

    def test_valve_alarm_in_round_six(self):
        self.on_sixth(('COM5', 27, 5), lambda: self.t.valve.update({31: 1}))

    def test_recurrent_26844_in_round_six(self):
        self.on_sixth(('COM4', 3, 2), lambda: self.t.pump.update({3: 26844}))

    def test_last_single_disagrees_with_pair(self):
        self.on_sixth(('COM4', 8, 1), lambda: self.t.pump.update({8: 1}))

    def test_f12_during_last_read_prevents_release_and_stop_write(self):
        self.on_sixth(('COM4', 8, 1), lambda: self.app.stop())

    def test_lost_connection_in_round_six(self):
        def offline():
            raise OSError('simulated serial disconnect')
        self.on_sixth(('COM4', 7, 2), offline)

    def test_progress_seal_changed_on_final_single(self):
        def replace_seal():
            path = self.runner.record.runs / (self.rid + '.progress.json')
            path.write_bytes(b'{}')
        self.on_sixth(('COM4', 8, 1), replace_seal)
