"""P8 relapse tests. Real Runner, on-disk latches and simulated RTU replies only."""
from itertools import product
from unittest import TestCase

import executor
import modbus
import test_endpoint0710 as fixtures
from desktop import VERSION, quick070


BAD = 26844
STOP = ("COM4", 8, 0)
HOME = ("COM4", 4, 65535)
WASH = [("COM5", 2, 7), ("COM4", 7, 2), ("COM4", 4, 100),
        ("COM5", 2, 8), ("COM4", 7, 2), ("COM4", 4, 0)]
PAIRS = {("COM4", modbus.read_request(128, 3, 2)): "position",
         ("COM4", modbus.read_request(128, 7, 2)): "motion",
         ("COM5", modbus.read_request(128, 1, 2)): "valve"}
ZERO = [("position", 0, 0), ("motion", 2, 0), ("valve", 8, 8)]


class Loop711(TestCase):
    def rig(self, *, before=lambda i: BAD, after=lambda i: 0, disturb=None, prior=1):
        helper = fixtures.Endpoint710()
        self.addCleanup(helper.doCleanups)
        f = helper.rig(prior)
        t = f.t
        f.times = {"pre": [], "post": []}
        f.pairs = []

        def sample(stage, script):
            times = f.times[stage]
            times.append(t.t)
            i = len(times)
            if i > 256:
                raise AssertionError("Unbounded read loop")
            t.pump[3] = script(i)
            if disturb:
                disturb(t, stage, i)

        f.pre = lambda i: sample("pre", before)
        f.after = lambda: sample("post", after)
        original = t.rig.reply

        def reply(port, request):
            response = original(port, request)
            name = PAIRS.get((port, request))
            if name and f.case.stops:
                f.pairs.append((name, *modbus.decode_response(request, response)))
            return response

        t.rig.reply = reply
        return f

    def check_writes(self, f, home):
        self.assertEqual(f.case.stops, [1])
        self.assertEqual(f.seen, [1] if home else [])
        self.assertEqual(f.t.commands, WASH + [STOP] + ([HOME] if home else []))

    def check_success(self, f, s, home):
        self.check_writes(f, home)
        self.assertFalse(s.get("autoP8HomeUnconfirmed") or f.service_path.exists())
        self.assertEqual(s.get("autoP8HomeCount", 0), int(home))
        self.assertEqual(s["zeroReviewCounts"], {"level1": 0, "level2": 1})
        # Check the actual bus traffic too. No clean prefix before the last
        # excursion or initial HOME poll may substitute for a complete group.
        self.assertEqual(f.pairs[-18:], ZERO * 6)
        reviews = [e for e in f.events if e.get("kind") == "automatic_zero_review"]
        self.assertEqual(len(reviews), 1)
        self.assertIs(reviews[0]["volumeConfirmed"], False)
        for key in ("postStopReview", "finalReview"):
            group = reviews[0]["evidence"][key]
            self.assertEqual((group["state"], group["samples"]), ("verified", 3))
            self.assertEqual(len(group["readings"]), 3)
            for row in group["readings"]:
                self.assertEqual(tuple(row[k] for k in ("raw", "targetRaw", "speed", "motion",
                                                        "valvePort", "valveTarget")),
                                 (0, 0, 2, 0, 8, 8))

    def check_hold(self, f, s, home):
        self.check_writes(f, home)
        self.assertTrue(s["recoveryRequired"])
        self.assertFalse(s.get("autoP8HomeCount") or s.get("zeroReviewCounts"))
        self.assertFalse(any(e.get("kind") in ("automatic_p8_home", "automatic_zero_review")
                             for e in f.events))
        if home:
            self.assertTrue(s["autoP8HomeUnconfirmed"] and f.service_path.exists())
            self.assertEqual(quick070.level(s), quick070.HOLD)

    def test_pre_home_relapse_after_one_to_five_zeros_can_still_home_once(self):
        for n in range(1, 6):
            with self.subTest(prefix=n):
                f = self.rig(before=lambda i: 0 if i <= n else BAD)
                self.check_success(f, f.run_case(), True)
                # Three fresh probes and the last check before transmitting.
                self.assertGreaterEqual(len(f.times["pre"]), n + 1 + 4)

    def test_stationary_relapse_discards_the_prefix_before_escalating_to_stop(self):
        for prior, prefix, home in product((0, 1), (1, 2), (False, True)):
            with self.subTest(prior=prior, prefix=prefix, home=home):
                f = self.rig(prior=prior, before=lambda i: BAD if home else 0)

                def stationary(stroke, i):
                    f.t.pump[3] = 0 if i <= prefix else BAD

                f.case.inject = stationary
                s = f.run_case([1])
                self.check_success(f, s, home)
                hit = s["level2Review"]["anomaly"]
                self.assertEqual(hit["stationaryDiscarded"], prefix)
                self.assertEqual(hit["stationaryProbe"], {"raw": BAD, "targetRaw": 0})

    def test_pre_home_intermittent_outlier_clears_without_a_write(self):
        for last in (2, 6, 12):
            with self.subTest(last=last):
                f = self.rig(before=lambda i: BAD if i <= last and i % 2 == 0 else 0)
                self.check_success(f, f.run_case(), False)
                self.assertGreaterEqual(len(f.times["pre"]), last + 6)

    def test_relapse_does_not_bypass_consent_or_endpoint_requirements(self):
        for prior, consent in ((1, False), (3, True)):
            with self.subTest(prior=prior, consent=consent):
                f = self.rig(prior=prior, before=lambda i: BAD if i == 6 else 0)
                f.t.acks["autoP8Home"] = consent
                self.check_hold(f, f.run_case(terminal="fault"), False)
                self.assertEqual(len(f.times["pre"]), 6)

    def test_relapse_after_intent_but_before_first_transmission(self):
        # A zero after writing the durable intent, before transmitting HOME.
        for persistent in (False, True):
            with self.subTest(persistent=persistent):
                intent = []
                pending = []

                def before(i):
                    if not pending and not f.service_path.exists():
                        return BAD
                    pending.append(i)
                    if len(pending) == 1:
                        intent.append((f.service_path.exists(), list(f.seen)))
                        return 0
                    return BAD if persistent or len(pending) == 2 else 0

                f = self.rig(before=before)
                self.check_success(f, f.run_case(), persistent)
                self.assertEqual(intent, [(True, [])])
                self.assertGreaterEqual(f.times["pre"][pending[0]-1]-f.times["pre"][0], 5.)
                self.assertGreaterEqual(len(pending), 6 if persistent else 9)

    def test_post_home_restarts_both_groups_even_on_the_last_read(self):
        # 1 = initial HOME poll, 2..4 = first group, 5..7 = independent group.
        cases = [(i,) for i in range(1, 8)] + [(1, 2, 3, 4), (4, 7, 9, 12), (7, 8, 9)]
        for outliers in cases:
            with self.subTest(outliers=outliers):
                f = self.rig(after=lambda i: BAD if i in outliers else 0)
                self.check_success(f, f.run_case(), True)
                self.assertGreaterEqual(len(f.times["post"]), max(outliers) + 6)

    def test_two_separate_time_windows_with_one_home(self):
        starts = {}

        def wait_then_settle(t, stage, i):
            t.t += .06
            if t.t - starts.setdefault(stage, t.t) < 2.65:
                t.pump[3] = BAD if i % 2 else 0

        f = self.rig(disturb=wait_then_settle)
        self.check_success(f, f.run_case(), True)
        for stage in ("pre", "post"):
            self.assertGreater(f.times[stage][-1] - starts[stage], 2.5)

    def test_next_wash_has_its_own_home_and_audit_after_relapse(self):
        helper = fixtures.Endpoint710()
        self.addCleanup(helper.doCleanups)
        f = helper.rig([1, 2])
        counts = {1: 0, 2: 0}

        def after():
            if f.t.runner.status.get("autoP8Homing"):
                n = f.seen[-1]
                counts[n] += 1
                f.t.pump[3] = BAD if counts[n] == 7 else 0

        f.after = after
        s = f.run_case([2, 2])
        self.assertEqual(f.t.commands, (WASH + [STOP, HOME]) * 2)
        self.assertEqual(f.seen, [1, 2])
        self.assertTrue(all(n >= 13 for n in counts.values()))
        self.assertEqual(s["autoP8HomeCount"], 2)
        self.assertEqual(s["zeroReviewCounts"], {"level1": 0, "level2": 2})
        for kind in ("automatic_p8_home", "automatic_zero_review"):
            self.assertEqual([e["strokeIndex"] for e in f.events if e.get("kind") == kind], [2, 4])

    def test_persistent_or_oscillating_readback_does_not_renew_the_deadline(self):
        def alternating(i):
            return BAD if i % 2 else 0

        def latency(t, stage, i):
            t.t += .045

        for stage, pattern in (("pre", alternating), ("post", alternating), ("post", lambda i: BAD)):
            with self.subTest(stage=stage, pattern=pattern.__name__):
                post = stage == "post"
                script = {"after" if post else "before": pattern}
                f = self.rig(**script, disturb=latency)
                if not post:
                    # V0.7.12: a *complete* oscillation before the only
                    # HOME can enter one final assessment, never a new loop.
                    s = f.run_case()
                    self.check_success(f,s,True)
                    decision = s["level2Review"]["p8Monitoring"]["finalAssessment"]
                    self.assertTrue(5000 <= decision["elapsedBeforeMs"] < 5500)
                    self.assertTrue(4 <= decision["observations"] <= 16)
                    self.assertGreaterEqual(decision["relapses"],2)
                    self.assertLessEqual(f.times[stage][-1]-f.times[stage][0],8.045)
                    continue
                s = f.run_case(terminal="fault")
                self.check_hold(f, s, post)
                times = f.times[stage]
                # The initial 45 ms reply is not in the window. Even the last
                # query must start before the deadline. Reopened verification
                # groups consume time, but are not fresh monitoring probes.
                self.assertEqual(s["p8Monitoring"]["windowMs"], 5000)
                probes = s["p8Monitoring"][stage + "Home"]["observations"]
                self.assertTrue(6 < probes <= 64)
                if pattern is alternating:
                    # V0.7.14 uses the final available probe budget for fresh
                    # checks. The next outlier on row two must end the run.
                    retry = s["p8Monitoring"]["lateRetry"]
                    self.assertEqual((retry["count"], retry["phase"], retry["round"]),
                                     (1, "postHome", 1))
                    self.assertIn(retry["triggerMs"], (4589,4590))
                    self.assertAlmostEqual(times[-1] - times[0], 4.740, places=6)
                    self.assertEqual(len(times),57)
                    bad = [("position",BAD,0), ("motion",2,0)]
                    self.assertEqual(f.pairs[-7:],bad+ZERO+bad)
                    self.assertNotIn("verification",s["p8Monitoring"])
                else:
                    self.assertNotIn("lateRetry",s["p8Monitoring"])
                    self.assertTrue(4.8 < times[-1] - times[0] <= 5.045)
                frames = list(f.t.rig.frames)
                reopened = executor.Runner(storage=f.t.root, app_version=VERSION)
                self.addCleanup(reopened.shutdown)
                snap = reopened.snapshot()
                self.assertTrue(snap["recoveryRequired"])
                if post:
                    self.assertTrue(snap["autoP8HomeUnconfirmed"])
                    self.assertEqual(quick070.level(snap), quick070.HOLD)
                with self.assertRaises(executor.ExecutionError):
                    reopened.start(f.t.project, f.t.acks, x1_check=f.t.check)
                self.assertEqual(f.t.rig.frames, frames)

    def test_fast_readback_is_also_bounded_by_probe_count(self):
        for post in (False, True):
            with self.subTest(post=post):
                if post:
                    f = self.rig(after=lambda i: BAD)
                else:
                    f = self.rig(before=lambda i: BAD if i % 2 else 0)
                if post:
                    s = f.run_case(terminal="fault")
                    self.check_hold(f, s, True)
                    monitor = s["p8Monitoring"]["postHome"]
                    self.assertTrue(4.9 < f.times["post"][-1]-f.times["post"][0] <= 5.1)
                else:
                    s = f.run_case()
                    self.check_success(f, s, True)
                    review = s["level2Review"]["p8Monitoring"]
                    self.assertTrue(5000 <= review["finalAssessment"]["elapsedBeforeMs"] < 5500)
                    monitor = review["preHome"]
                self.assertTrue(60 <= monitor["observations"] <= 64)

    def test_late_sixth_read_cannot_clear_pending_home(self):
        f = self.rig(after=lambda i: BAD if i == 7 else 0)
        reply = f.t.rig.reply
        late = []

        def late_valve(port, request):
            answer = reply(port, request)
            if (len(f.times["post"]) >= 13 and PAIRS.get((port, request)) == "valve"
                    and f.pairs[-18:] == ZERO * 6):
                late.append(True)
                f.t.t += 5.001
            return answer

        f.t.rig.reply = late_valve
        self.check_hold(f, f.run_case(terminal="fault"), True)
        self.assertEqual(late, [True])

    def test_interruptions_do_not_enter_the_retry_path(self):
        for stage, at in product(("pre", "post"), (3, 9)):
            def relapse(i):
                return BAD if i == 2 or (at == 3 and i > 2) else 0

            for name, change in (
                    ("cancel", lambda t: t.runner.stop()),
                    ("target", lambda t: t.pump.update({4: 1})),
                    ("other code", lambda t: t.pump.update({3: 26843})),
                    ("motion", lambda t: t.pump.update({8: 1})),
                    ("speed", lambda t: t.pump.update({7: 1})),
                    ("pump alarm", lambda t: t.pump.update({31: 1})),
                    ("valve alarm", lambda t: t.valve.update({31: 1})),
                    ("valve moved", lambda t: t.valve.update({1: 1})),
                    ("valve target", lambda t: t.valve.update({2: 1})),
                    ("unplugged", lambda t: t.rig.ports.clear())):
                with self.subTest(stage=stage, fault=name, sample=at):
                    # Pump identity precedes position. For a fault on the
                    # sixth identity reply, assert its alarm after the fifth.
                    index = 8 if at == 9 and name == "pump alarm" else at

                    def disrupt(t, phase, i):
                        if phase == stage and i == index:
                            change(t)

                    post = stage == "post"
                    script = {"after" if post else "before": relapse}
                    f = self.rig(**script, disturb=disrupt)
                    terminal = "stopped" if name == "cancel" else "fault"
                    self.check_hold(f, f.run_case(terminal=terminal), post)
                    # An alarm asserted during the position read can first be
                    # visible on the next device identity response.
                    self.assertIn(len(f.times[stage]), (index, index + 1))

    def test_missing_pair_in_probe_or_final_verification_locks_without_retry(self):
        for stage in ("pre", "post"):
            for probe in (True, False):
                for missing in ("position", "motion", "valve"):
                    with self.subTest(stage=stage, probe=probe, missing=missing):
                        post = stage == "post"
                        script = {"after" if post else "before": lambda i: BAD if i == 2 else 0}
                        f = self.rig(**script)
                        original = f.t.rig.reply
                        dropped = []
                        # Read 2 relapses, 3 is a fresh probe (valve first),
                        # then reads 4..9 verify both groups (valve last).
                        index = (2 if missing == "valve" else 3) if probe else 9

                        def lose(port, request):
                            answer = original(port, request)
                            if (len(f.times[stage]) == index
                                    and PAIRS.get((port, request)) == missing):
                                dropped.append(True)
                                return b""
                            return answer

                        f.t.rig.reply = lose
                        self.check_hold(f, f.run_case(terminal="fault"), post)
                        self.assertEqual(dropped, [True])
                        self.assertEqual(len(f.times[stage]), index)
