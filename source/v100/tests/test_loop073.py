"""Per-dispense zero checks with real RTU framing, memory-only ports and a temporary run log."""
from datetime import datetime
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import executor
from desktop import VERSION, quick070
import test_auto036 as wire
import test_settled067 as recipe


class PerDispense(unittest.TestCase):
    """Each scenario is driven by the actual sequence of pump target writes."""

    def setUp(self):
        self.t = t = wire.LinkedFlow()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.addCleanup(t.tearDown)
        t.runner.app_version = VERSION
        self.enterContext(patch.object(executor, 'time', SimpleNamespace(
            monotonic=lambda: t.t, sleep=t.advance)))
        t.rig.filter = self.on_reply
        t.rig.on_read = self.on_read
        self.number = 0
        self.active = False
        self.after_hit = None
        self.inject = lambda number, sample: None
        self.raw_reads = []
        self.stops = []

    def on_reply(self, port, reg, request, reply):
        if request[1] == 6:
            value = int.from_bytes(request[4:6], 'big')
            if (port, reg, value) == ('COM4', 4, 0):
                self.number += 1
                self.active = True
                self.count = 0
                self.after_hit = None
            elif (port, reg, value) == ('COM4', 8, 0):
                self.stops.append(self.number)
                # The simulated motor stops at zero. Subsequent reads can
                # contradict this, e.g. a second outlier or a drifting valve.
                self.t.pump.update({3: 0, 4: 0, 8: 0})
            else:
                self.active = False
        return reply

    def on_read(self, port, reg, width):
        if (not self.active or (port, reg) != ('COM4', 3)
                or self.t.runner.status.get('motion') != 'dispense'):
            return
        self.count += 1
        level = self.script[self.number - 1]
        pump = self.t.pump
        pump.update({3: 0, 4: 0, 8: 0})
        if self.after_hit is not None:
            self.after_hit += 1
            self.inject(self.number, self.after_hit)
        elif level:
            # The first moving zero arms the alternating read sequence.
            # Five moving zeros place the anomaly in the paired read; four
            # place it in a singleton read with no contemporaneous motion.
            if self.count <= (4 if level == 'B' else 5):
                pump[8] = 1
            else:
                self.after_hit = 0
                self.raw_reads.append((self.number, width))
                pump.update({3: 26844, 8: int(level != 1)})

    def play(self, script, steps=None, *, terminal='completed', blocked=None, promoted=()):
        # 0 = normal, 1/2 = anomaly with stopped/moving flag, B = singleton.
        self.script = script
        t = self.t
        t.project['steps'] = steps or [recipe.wash(cycles=len(script))]
        s = t.execute(state=terminal)
        ok = terminal == 'completed'
        end = len(script) if ok else blocked
        self.assertEqual(self.number, end)
        self.assertEqual(s['strokeIndex'], end * 2)
        self.assertEqual(t.runner.record.marker.exists(), not ok)
        self.assertEqual(s['recoveryRequired'], not ok)
        self.assertFalse(s['physicalStopConfirmed'])
        self.assertEqual(self.raw_reads, [(i, 1 if x == 'B' else 2)
                                         for i, x in enumerate(script[:end], 1) if x])
        self.assertEqual(self.stops, [i for i, x in enumerate(script[:end], 1)
                                      if x in (2, 'B') or i == blocked or i in promoted])
        # Each cycle has exactly one draw, one dispense, two speed writes
        # and two selections. A repeated dose or an implicit reset must fail.
        self.assertEqual([v == 0 for p, r, v in t.commands if (p, r) == ('COM4', 4)],
                         [False, True] * end)
        self.assertEqual(sum(p == 'COM5' for p, r, v in t.commands), end * 2)
        self.assertEqual(sum(r == 7 for p, r, v in t.commands), end * 2)
        self.assertEqual(len(t.commands), 6 * end + len(self.stops))
        if not ok:
            self.assertEqual(t.commands[-1], ('COM4', 8, 0))
            self.assertEqual(quick070.level(s), quick070.HOLD)
            before = tuple(t.rig.frames)
            reopened = executor.Runner(storage=t.root, clock=lambda: t.t, app_version=VERSION)
            self.addCleanup(reopened.shutdown)
            restored = reopened.snapshot()
            self.assertTrue(restored['recoveryRequired'])
            self.assertEqual(quick070.level(restored), quick070.HOLD)
            self.assertEqual(tuple(t.rig.frames), before)
        self.archive = t.runner.record.read(s['runId'])
        self.assertEqual(self.archive['archiveState'], 'complete' if ok else 'incomplete')
        saved = self.archive['summary']
        self.assertEqual(saved['state'], terminal)
        self.events = [e for e in self.archive['events'] if e.get('kind') == 'automatic_zero_review']
        expected = [(i * 2, 2 if x == 'B' or i in promoted else x)
                    for i, x in enumerate(script[:end], 1) if x and i != blocked]
        self.assertEqual([(e['strokeIndex'], e['level']) for e in self.events], expected)
        for e in self.events:
            self.assertEqual(e['runId'], s['runId'])
            self.assertEqual(e['raw'], 26844)
            self.assertIs(e['volumeConfirmed'], False)
            self.assertIsNotNone(datetime.fromisoformat(e['anomalyAt']).tzinfo)
            evidence = e['evidence']
            if e['level'] == 2:
                self.assertTrue(evidence['stopAcknowledged'])
                self.assertEqual(evidence['postStopReadback']['samples'], 2)
                self.assertEqual(evidence['postStopReview']['samples'], 3)
                self.assertEqual(evidence['finalReview']['samples'], 3)
                self.assertEqual(evidence['anomaly']['strokeIndex'], e['strokeIndex'])
            else:
                self.assertEqual(evidence['samples'], 3)
                self.assertEqual(evidence['strokeIndex'], e['strokeIndex'])
        if expected:
            counts = {f'level{k}': sum(level == k for idx, level in expected) for k in (1, 2)}
            self.assertEqual(s['zeroReviewCounts'], counts)
            self.assertEqual(saved['zeroReviewCounts'], counts)
            if not ok:
                self.assertEqual(restored['zeroReviewCounts'], counts)
        if ok:
            path = t.root / 'statistics' / (s['runId'] + '.stats.json')
            stats = json.loads(path.read_bytes())['payload']
            self.assertFalse(stats['captureIssue'])
            self.assertEqual([w['raw26844'] for w in stats['strokes'][1::2]],
                             [int(bool(x)) for x in script])
            self.assertEqual([w['postStopZero'] for w in stats['strokes'][1::2]],
                             [True if x in (2, 'B') or i in promoted else None for i, x in enumerate(script, 1)])
        return s

    def test_one_one(self):
        self.play([1, 1])

    def test_one_two(self):
        self.play([1, 2])

    def test_two_one(self):
        self.play([2, 1])

    def test_two_two(self):
        self.play([2, 2])
        self.assertEqual([e['stepId'] for e in self.events], ['wash', 'wash'])

    def test_singleton_then_paired_then_singleton(self):
        self.t.runner.app_version='0.7.7'  # historical singleton replay
        self.play(['B', 1, 'B'])

    def test_across_different_steps_and_ports(self):
        self.play([2, 1, 1, 2], [
            recipe.infusion('dose1'), recipe.wash(cycles=2),
            dict(id='wait', type='wait', durationSec=12, label='hold'),
            recipe.infusion('dose2')])
        self.assertEqual([(e['stepId'], e['portId']) for e in self.events],
                         [('dose1', 1), ('wash', 8), ('wash', 8), ('dose2', 1)])

    def test_conditioning_and_delivery_in_one_step(self):
        self.play([1, 2, 2], [recipe.infusion(condition=20, cycles=2)])
        self.assertEqual([e['phase'] for e in self.events],
                         ['conditioning', 'conditioning', 'delivery'])
        self.assertEqual([e['portId'] for e in self.events], [8, 8, 1])

    def test_later_normal_strokes_do_not_erase_history(self):
        self.play([2, 0, 0, 1, 0, 0], [recipe.wash(chip=True, cycles=6)])
        self.assertEqual([e['portId'] for e in self.events], [1, 1])

    def test_past_48_stroke_observer_limit(self):
        self.play([1, 2, 0, 2, 1] * 6)
        self.assertEqual(len(self.events), 24)

    def test_archive_retains_early_events_beyond_live_display_limit(self):
        steps = [dict(recipe.wash(cycles=60), id=key) for key in ('first', 'last')]
        s = self.play([1, 2] + [0] * 116 + [2, 1], steps)
        self.assertTrue(s['eventsTruncated'])
        self.assertGreater(len(self.archive['events']), len(s['events']))
        self.assertEqual([e['strokeIndex'] for e in self.events], [2, 4, 238, 240])

    def interrupt(self, script, sample, action, state='fault', *, persist=False):
        seen = []
        def inject(number, n):
            if number == 2 and (n == sample or persist and n > sample):
                if n == sample:
                    seen.append(n)
                action(self.t)
        self.inject = inject
        s = self.play(script, terminal=state, blocked=2)
        self.assertEqual(seen, [sample])
        self.assertEqual(s['positionAnomaly']['strokeIndex'], 4)
        self.assertTrue(self.t.runner.record.interrupted(s['runId']))
        return s

    def test_duplicate_persistent_in_first_level_cannot_resume(self):
        self.interrupt([2, 1, 0], 2, lambda t: t.pump.update({3: 26844}), persist=True)

    def test_duplicate_after_stop(self):
        self.interrupt([1, 2, 0], 2, lambda t: t.pump.update({3: 26844}), persist=True)

    def test_duplicate_last_pair_after_stop(self):
        self.interrupt([2, 2, 0], 6, lambda t: t.pump.update({3: 26844}), persist=True)

    def _short_relapse(self, script, sample, promoted=()):
        seen = []
        def inject(number, n):
            if number == 2 and n == sample:
                seen.append(n)
                self.t.pump.update({3: 26844})
        self.inject = inject
        self.play(script, promoted=promoted)
        self.assertEqual(seen, [sample])
        evidence = self.events[1]['evidence']
        self.assertIn('portEndpoint', evidence['anomaly'])
        if not promoted:
            self.assertIn('portMonitoring', evidence)

    def test_short_relapse_first_level(self):
        self._short_relapse([2, 1, 0], 2, (2,))

    def test_short_relapse_after_stop(self):
        self._short_relapse([1, 2, 0], 2)

    def test_short_relapse_last_pair(self):
        self._short_relapse([2, 2, 0], 6)

    def test_flag_changes_in_last_pair(self):
        self.interrupt([2, 2, 0], 6, lambda t: t.pump.update({8: 1}))

    def test_wrong_valve_on_second_stroke(self):
        self.interrupt([1, 2, 0], 5, lambda t: t.valve.update({1: 1, 2: 1}))

    def test_cancel_after_first_success(self):
        self.interrupt([1, 2, 0], 6, lambda t: t.runner.stop(), 'stopped')

    def test_manual_stop_during_first_level(self):
        self.interrupt([2, 1, 0], 2, lambda t: t.runner.stop(), 'stopped')

    def drop_second_read(self, cycle):
        dropped = []
        def reply(port, reg, frame, response):
            if (self.active and self.number == cycle and (port, reg) == ('COM4', 3)
                    and self.count == 2 and not dropped):
                dropped.append(cycle)
                return b''
            return self.on_reply(port, reg, frame, response)
        self.t.rig.filter = reply
        return dropped

    def test_resolved_older_retry_does_not_block_a_later_dispense(self):
        dropped = self.drop_second_read(1)
        s = self.play([0, 2])
        self.assertEqual(dropped, [1])
        self.assertEqual(s['pumpReadRetries'], 1)
        self.assertEqual(s['pumpEndpointCheck']['reason'], 'verified_after_retry')
        self.assertEqual(s['pumpEndpointCheck']['strokeIndex'], 2)

    def test_retry_during_current_dispense_disqualifies_release(self):
        dropped = self.drop_second_read(2)
        s = self.play([0, 'B', 0], terminal='fault', blocked=2)
        self.assertEqual(dropped, [2])
        self.assertEqual(s['pumpReadRetries'], 1)
        self.assertEqual(s['pumpEndpointCheck']['reason'], 'recheck_failed')
        self.assertEqual(s['pumpEndpointCheck']['strokeIndex'], 4)
