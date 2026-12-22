"""V0.6.1 automatic-stroke tests. Real runner and RTU codec, memory-only COMs."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch

import executor
import hardware
import modbus
import test_auto036 as auto


def setUpModule():
    # This test also runs outside the release harness after suites creating Tk roots.
    import gc
    gc.collect()


class Endpoint(TestCase):
    def setUp(self):
        t = self.t = auto.LinkedFlow()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.addCleanup(t.tearDown)
        t.project["steps"][0].update(flowUlMin=60, volumeUl=100, transitionUl=20,
                                     aspirateFlowUlMin=120)
        t.valve.update({1: 2, 2: 2})
        t.check = replace(t.check, position=2)
        t.runner.app_version = "0.6.1"
        self.samples = []
        self.dropped = []
        self.opens = set()

    def run_case(self, at=119, *, result="fault", fault="silent", response_delay=None,
                 after=lambda t: None, next_read=lambda p,r,a:a, after_stop=lambda p,r,a:a):
        t = self.t
        # Feed incremental integer pump readings at 2 uL/s and make one
        # transaction after a complete observation disappear. The fake
        # clock advances by the actual per-request timeout if silent.
        start = None
        stopped = False
        active = False

        def on_read(port, reg, count):
            if active and port == "COM4" and reg == 3 and t.runner.status["motion"]=="aspirate":
                position = min(int(2*(t.t-start)), 119 if fault == "stuck" else 120)
                t.pump[3] = position
                t.pump[8] = int(position < 120 and not (fault == "stuck" and position == 119))
        t.rig.on_read = on_read

        def interceptor(port, reg, frame, reply):
            nonlocal start, active, stopped
            fn = frame[1]
            if port == "COM4" and fn == 6 and reg == 4 and t.pump[4] == 120:
                start, active = t.t, True
                t.pump.update({3: 0, 8: 1})
            if port == "COM4" and fn == 6 and reg == 8:
                active, stopped = False, True
                self.stop_offset = t.t - start
                return after_stop(port, reg, reply)
            if stopped:
                return after_stop(port, reg, reply)
            if t.runner.status["motion"] != "aspirate":
                active = False
            if active and port == "COM4":
                handles = [w for w in t.rig.wires if not w.closed and w.port == port]
                self.assertEqual(len(handles), 1)
                self.opens.add(handles[0])
            if not active or fn != 3:
                return reply
            if self.dropped:
                return next_read(port, reg, reply)
            if port == "COM4" and reg == 7:
                self.samples.append((t.pump[3], t.pump[8]))
            if (port == "COM4" and reg == 27 and self.samples and self.samples[-1][0] == at
                    and fault not in ("none", "stuck")):
                self.dropped.append((t.t, reg))
                after(t)
                if fault == "crc":
                    return reply[:-1]+bytes([reply[-1] ^ 1])
                if fault == "partial":
                    return reply[:2]
                if fault == "exception":
                    return modbus.frame(bytes([128, 0x83, 2]))
                if response_delay is not None:
                    t.t += response_delay
                return b""
            return reply
        t.rig.filter = interceptor

        # The in-memory serial implementation returns immediately on an
        # empty buffer. Model the configured wire timeout on the first read.
        original = auto.Rig.open
        def timed_open(rig, **kwargs):
            wire = original(rig, **kwargs)
            wire.write_timeout = kwargs["write_timeout"]
            read = wire.read
            def timed_read(size):
                result = read(size)
                if not result and response_delay is None:
                    t.t += wire.timeout
                return result
            wire.read = timed_read
            return wire
        with patch.object(auto.Rig, "open", timed_open), patch.object(modbus, "_serial_factory", t.rig.open):
            s = t.execute(state=result)
        self.assertEqual(t.commands.count(("COM4", 4, 120)), 1)
        self.assertEqual(len(self.opens), 1)
        saved = t.runner.archive(s["runId"])["summary"]
        if result != "completed":
            self.assertTrue(s["recoveryRequired"])
            self.assertFalse(s["physicalStopConfirmed"])
            self.assertEqual(s["formalVolumeUl"], 0)
            self.assertEqual(t.commands,[("COM4", 7, 2), ("COM4", 4, 120), ("COM4", 8, 0)])
            self.assertGreater(len(saved["transactionTrace"]), 4)
            self.assertLessEqual(len(saved["transactionTrace"]), executor.TRACE_LIMIT)
            self.assertEqual(s["transactionTrace"], saved["transactionTrace"])
            self.assertTrue(saved["lastPumpSampleAt"] and saved["lastValveSampleAt"])
        else:
            self.assertEqual((s["formalVolumeUl"], s["displacedVolumeUl"]), (100, 20))
            self.assertEqual(t.commands,[("COM4",7,2),("COM4",4,120),("COM5",2,1),
                                         ("COM4",7,1),("COM4",4,0)])
        return saved

    def test_normal_passage_through_119(self):
        s = self.run_case(result="completed", fault="none")
        self.assertIn((119,1), self.samples)
        self.assertEqual(s.get("pumpReadRetries", 0), 0)

    def test_silent_identity_at_80_stops_once(self):
        s = self.run_case(at=80)
        self.assertEqual(s["pumpPositionUl"], 80)
        self.assertEqual(s["faultTransaction"]["errorClass"], "NoResponse")
        self.assertNotIn("pumpReadRetries", s)
        self.assertTrue(s["postStopReadback"]["reportedStopped"])
        self.assertEqual(s["postStopReadback"]["samples"], 2)
        self.assertEqual(s["pumpMotion"], 1)
        self.assertEqual(s["postStopReadback"]["pumpMotion"], 0)

    def test_silent_identity_at_119_recovered_inside_original_window(self):
        s = self.run_case(result="completed")
        self.assertEqual(s["pumpReadRetries"], 1)
        item = s["lastPumpReadRetry"]
        self.assertTrue(item["freshRead"])
        self.assertEqual(item["positionUl"], 119)
        self.assertEqual(item["missedExchange"]["timeoutMs"], 200.0)
        self.assertEqual(item["missedExchange"]["rxBytes"], 0)
        self.assertEqual(item["missedExchange"]["txBytes"], 8)
        self.assertLess(item["durationMs"], 750)

    def test_silent_identity_after_first_120_sample_counts_two_new_matches(self):
        t = self.t
        motion = []
        def verify(p,r,a):
            if p == "COM4" and r == 7:
                motion.append(t.runner.snapshot()["matchingPumpSamples"])
            return a
        s = self.run_case(at=120, result="completed", next_read=verify)
        self.assertEqual(s["pumpReadRetries"], 1)
        self.assertGreaterEqual(len(motion), 2)
        self.assertEqual(motion[:2], [0,1])

    def test_real_119_motionless_still_times_out_without_completion(self):
        s = self.run_case(fault="stuck")
        self.assertEqual(s["pumpPositionUl"], 119)
        self.assertIn("did not report the target position", s["error"])
        self.assertNotIn("faultTransaction", s)
        self.assertAlmostEqual(self.stop_offset, 68, places=5)

    def test_full_timeout_cannot_be_extended(self):
        s = self.run_case(response_delay=.75)
        self.assertNotIn("pumpReadRetries", s)
        self.assertTrue(s["faultTransaction"]["noReply"])

    def test_cancel_inside_short_probe_preempts_even_read_only_recheck(self):
        s = self.run_case(result="stopped", after=lambda t:t.runner.stop())
        self.assertNotIn("pumpReadRetries", s)
        self.assertTrue(s["postStopReadback"]["reportedStopped"])

    def test_crc_error_cannot_be_retried(self):
        s = self.run_case(fault="crc")
        self.assertNotIn("pumpReadRetries", s)
        self.assertEqual(s["faultTransaction"]["errorClass"], "ProtocolError")

    def test_partial_reply_cannot_be_retried(self):
        s = self.run_case(fault="partial")
        self.assertNotIn("pumpReadRetries", s)
        self.assertFalse(s["faultTransaction"]["noReply"])
        self.assertTrue(any(e.get("rxBytes") == 2 for e in s["transactionTrace"]))

    def test_exception_cannot_be_retried(self):
        s = self.run_case(fault="exception")
        self.assertNotIn("pumpReadRetries", s)
        self.assertEqual(s["faultTransaction"]["errorClass"], "DeviceException")

    def test_alarm_on_second_identity_block_stops(self):
        s = self.run_case(after=lambda t:t.pump.update({31:4}))
        self.assertEqual(s["faultDevice"],"pump")
        self.assertIn("error register", s["error"])
        self.assertIsNone(s["postStopReadback"]["reportedStopped"])

    def test_valve_drift_on_recheck_stops(self):
        s = self.run_case(after=lambda t:t.valve.update({1:7,2:7}))
        self.assertEqual(s["faultDevice"], "valve")

    def test_late_block_in_type_read_cannot_be_accepted(self):
        def replay(p,r,a):
            if p == "COM4" and r == 29:
                return modbus.frame(bytes.fromhex("80 03 0a 00 80 00 04 02 00 01 00 00 00"))
            return a
        s = self.run_case(next_read=replay)
        self.assertEqual(s["faultTransaction"]["register"], 29)
        self.assertEqual(s["faultTransaction"]["errorClass"], "ProtocolError")

    def test_late_alarm_during_valve_verification_must_not_be_flushed(self):
        def late(p,r,a):
            if p == "COM5" and r == 1:
                active = next(w for w in self.t.rig.wires if w.port=="COM4" and not w.closed)
                alarm = modbus.frame(bytes.fromhex("80 03 0a 00 80 00 04 02 00 01 00 00 04"))
                active.buffer.extend(alarm)
            return a
        s = self.run_case(next_read=late)
        self.assertEqual(s["faultTransaction"]["errorClass"], "ProtocolError")
        self.assertFalse(s["lastPumpReadRetry"]["freshRead"])
        self.assertTrue(s["stopAcknowledged"])

    def test_slow_read_request_does_not_restart_its_timeout_on_return(self):
        def delay(p,r,a):
            if p == "COM4" and r == 29:
                active = next(w for w in self.t.rig.wires if w.port=="COM4" and not w.closed)
                self.assertLessEqual(active.write_timeout, .20)
                self.t.t += .18
                return b""
            return a
        s = self.run_case(next_read=delay)
        self.assertEqual(s["faultTransaction"]["errorClass"], "NoResponse")
        loss = next(e for e in s["transactionTrace"] if e.get("register")==29 and "errorClass" in e)
        self.assertLessEqual(loss["durationMs"], loss["timeoutMs"] + .01)

    def test_slow_pairing_at_end_of_recheck_cannot_extend_budget(self):
        verify = hardware.verify_pairing
        def late_pairing(cfg):
            verify(cfg)
            if self.dropped and self.t.runner.status["motion"]=="aspirate" and self.t.runner.status.get("pumpReadRetries"):
                self.t.t += .55
        with patch.object(hardware, "verify_pairing", late_pairing):
            s = self.run_case()
        self.assertFalse(s["lastPumpReadRetry"]["freshRead"])
        self.assertTrue(s["stopAcknowledged"])

    def test_changed_speed_after_lost_sample_stops(self):
        s = self.run_case(after=lambda t:t.pump.update({7:1}))
        self.assertIn("speed changed", s["error"])

    def test_changed_target_after_lost_sample_stops(self):
        s = self.run_case(after=lambda t:t.pump.update({4:119}))
        self.assertIn("target or direction", s["error"])

    def test_second_loss_after_recovery_is_not_retried(self):
        seen=[]
        def drop(p,r,a):
            if p=="COM4" and r==27:
                seen.append(r)
                if len(seen)==2:
                    return b""
            return a
        s = self.run_case(next_read=drop)
        self.assertEqual(s["pumpReadRetries"], 1)
        self.assertTrue(s["lastPumpReadRetry"]["freshRead"])
        self.assertEqual(s["faultTransaction"]["errorClass"], "NoResponse")

    def test_dispense_final_unit_is_not_an_extra_write(self):
        t = self.t
        samples = []
        def inject(port, reg, frame, response):
            if port == "COM4" and reg==4 and frame[1]==6 and t.pump[4]==0:
                t.pump.update({3:1, 8:1})
            elif port=="COM4" and frame[1]==3 and ("COM4",4,0) in t.commands:
                if reg==7:
                    samples.append(t.pump[3])
                if reg==27 and samples==[1] and not self.dropped:
                    self.dropped.append(t.t)
                    t.pump.update({3:0,8:0})
                    t.t+=.2
                    return b""
            return response
        t.rig.filter=inject
        s=t.execute()
        self.assertEqual(samples[:3], [1,0,0])
        self.assertEqual(s["pumpReadRetries"], 1)
        self.assertEqual(s["formalVolumeUl"],100)
        self.assertEqual([v for p,r,v in t.commands if r==4], [120,0])

    def test_second_loss_is_terminal_within_old_timeout(self):
        s = self.run_case(next_read=lambda p,r,a:b"" if p=="COM4" and r==27 else a)
        self.assertEqual(s["pumpReadRetries"], 1)
        self.assertFalse(s["lastPumpReadRetry"]["freshRead"])
        failure = next(e for e in s["transactionTrace"] if e["operation"]=="verify_and_stop")
        self.assertLessEqual(failure["offsetMs"]-s["lastPumpReadRetry"]["missedExchange"]["offsetMs"], 750)

    def test_stop_ack_preserved_if_readback_silent(self):
        s = self.run_case(at=80, after_stop=lambda p,r,a:b"" if r==8 and a[1]==3 else a)
        self.assertTrue(s["stopAcknowledged"])
        self.assertIsNone(s["postStopReadback"]["reportedStopped"])
        self.assertFalse(s["physicalStopConfirmed"])

    def test_missing_stop_echo_means_no_followup_and_no_retry(self):
        s = self.run_case(at=80, after_stop=lambda p,r,a:b"")
        self.assertFalse(s["stopAcknowledged"])
        self.assertNotIn("postStopReadback", s)
        self.assertEqual(self.t.rig.frames[-1], ("COM4",modbus.write_request(128,8,0)))

    def test_stop_echo_with_movement_reported_does_not_verify_stop(self):
        def moving(p,r,a):
            return modbus.frame(bytes.fromhex("80 03 02 00 01")) if r==8 and a[1]==3 else a
        s = self.run_case(at=80, after_stop=moving)
        self.assertTrue(s["stopAcknowledged"])
        self.assertFalse(s["postStopReadback"]["reportedStopped"])
        self.assertEqual(s["postStopReadback"]["samples"], 1)

    def test_hold_exposes_remaining_time_without_changing_elapsed(self):
        t = self.t
        t.project["steps"]=[dict(id="hold",type="wait",durationSec=3)]
        times=[]
        def wait(seconds):
            if t.runner.snapshot()["phase"]=="wait":
                times.append(t.runner.snapshot()["waitRemainingSeconds"])
            t.advance(seconds)
        t.runner.wait=wait
        s=t.execute()
        self.assertAlmostEqual(times[0], 3)
        self.assertEqual(s["waitRemainingSeconds"], 0)
        self.assertEqual(t.commands, [])
        self.assertEqual(times, sorted(times,reverse=True))
