"""Offline replay of the P8 write echo and the first missing status reply.

The subsequent P8 frames model recovery inside the confirmation window.
The original hardware trace only established P8 during a later manual query.
"""
import unittest
from unittest.mock import patch

import manual034
import modbus
import test_manual034 as base


SELECT = ("COM5", bytes.fromhex("80 06 00 02 00 08 37 DD"))
STATUS = ("COM5", bytes.fromhex("80 03 00 1B 00 05 EB DF"))
POSITION = ("COM5", bytes.fromhex("80 03 00 01 00 02 8B DA"))
P8 = bytes.fromhex("80 03 04 00 08 00 08 EB 3F")
PUMP = ("COM4", modbus.read_request(128, 3, 2))


class Readback(unittest.TestCase):
    # Reuse the simulated UART and production codec without rediscovering
    # ManualSelection's test methods a second time.
    tearDown = base.ManualSelection.tearDown
    request = base.ManualSelection.request
    verify = base.ManualSelection.verify
    select = base.ManualSelection.select

    def setUp(self):
        base.ManualSelection.setUp(self)
        self.elapsed = 0.0
        self.after = []
        self.enterContext(patch.object(manual034, "monotonic", lambda: self.elapsed))

        def wait(timeout=None):
            self.elapsed += timeout or 0
            return self.cancel.is_set()

        self.cancel.wait = wait

    def simulate(self, alter):
        previous = self.verify()
        real_reply = self.rig.reply

        def reply(port, frame):
            response = real_reply(port, frame)
            if frame[1] == 6:
                self.elapsed = 0.0
            elif self.rig.writes:
                self.after.append((port, frame))
                response = alter((port, frame), response)
                if not response:
                    self.elapsed += 0.75  # Simulated serial read timeout.
            return response

        self.rig.reply = reply
        result = self.select(previous)
        self.assertEqual(self.rig.writes, [SELECT])
        self.assertTrue(result.sent)
        self.assertEqual(self.pending.exists(), not result.passed)
        return result

    def test_first_status_silent_then_two_fresh_p8_pairs(self):
        result = self.simulate(lambda key, reply: b"" if len(self.after) == 1 else reply)
        self.assertTrue(result.passed, result.summary)
        self.assertTrue(result.acknowledged)
        self.assertEqual(result.missed_reads, 1)
        self.assertIn("Only one write", result.summary)
        self.assertEqual(self.after[:5], [STATUS, STATUS, POSITION, STATUS, POSITION])
        self.assertIn(PUMP, self.after[5:])
        self.assertEqual(result.text("en").count(P8.hex(" ").upper()), 2)
        self.assertLess(self.elapsed, 8)

    def test_overslept_poll_sends_no_late_query(self):
        wait = self.cancel.wait
        def oversleep(seconds):
            return wait(9 if self.rig.writes else seconds)
        self.cancel.wait = oversleep
        result = self.simulate(lambda key, reply: reply)
        self.assertFalse(result.passed)
        self.assertEqual(self.after, [])
        self.assertTrue(result.acknowledged)
        self.assertIn("8 seconds", result.summary)

    def test_deadline_between_identity_and_position(self):
        def delayed_identity(key, reply):
            self.elapsed = 8.001
            return reply
        result = self.simulate(delayed_identity)
        self.assertFalse(result.passed)
        self.assertEqual(self.after, [STATUS])
        self.assertIn("8 seconds", result.summary)

    def test_silent_position_resets_consecutive_count_and_rechecks_identity(self):
        result = self.simulate(lambda key, reply: b"" if len(self.after) == 4 else reply)
        self.assertTrue(result.passed, result.summary)
        self.assertEqual(self.after[:8], [STATUS, POSITION] * 4)
        self.assertIn(PUMP, self.after[8:])

    def test_permanent_silence_stops_within_window_and_keeps_pending(self):
        attempts = []

        def silent(key, reply):
            attempts.append(self.elapsed)
            return b""

        result = self.simulate(silent)
        self.assertFalse(result.passed)
        self.assertGreater(len(attempts), 1)
        self.assertLess(max(attempts), 8)
        self.assertEqual(self.after, [STATUS] * len(attempts))
        self.assertIn("8 seconds", result.summary)

    def test_cancel_after_silence_stops_all_more_queries(self):
        def cancel(key, reply):
            self.cancel.set()
            return b""

        result = self.simulate(cancel)
        self.assertFalse(result.passed)
        self.assertEqual(self.after, [STATUS])
        self.assertTrue(self.cancel.is_set())

    def test_final_pump_silence_does_not_restart_readback(self):
        result = self.simulate(lambda key, reply: b"" if key == PUMP else reply)
        self.assertFalse(result.passed)
        self.assertEqual(self.after, [STATUS, POSITION, STATUS, POSITION, PUMP])

    def test_preflight_silence_aborts_without_retry_or_write(self):
        previous = self.verify()
        real_reply = self.rig.reply
        self.rig.frames.clear()

        def reply(port, frame):
            response = real_reply(port, frame)
            return b"" if (port, frame) == STATUS else response

        self.rig.reply = reply
        result = self.select(previous)
        self.assertFalse(result.passed)
        self.assertFalse(result.sent)
        self.assertFalse(self.pending.exists())
        self.assertEqual(self.rig.writes, [])
        self.assertEqual(self.rig.frames.count(STATUS), 1)
        self.assertEqual(self.rig.frames[-1], STATUS)

    def assert_fatal(self, corrupt):
        result = self.simulate(lambda key, reply: corrupt(reply))
        self.assertFalse(result.passed)
        self.assertEqual(self.after, [STATUS])

    def test_one_byte_of_prefix_is_not_silence(self):
        self.assert_fatal(lambda reply: reply[:1])

    def test_truncated_body_is_not_silence(self):
        self.assert_fatal(lambda reply: reply[:-1])

    def test_crc_error_is_not_silence(self):
        self.assert_fatal(lambda reply: reply[:-1] + bytes([reply[-1] ^ 1]))

    def test_wrong_station_is_not_silence(self):
        self.assert_fatal(lambda reply: modbus.frame(b"\x81" + reply[1:-2]))

    def test_device_exception_is_not_silence(self):
        self.assert_fatal(lambda reply: modbus.frame(b"\x80\x83\x06"))

    def test_wrong_length_late_position_reply_is_rejected_after_silence(self):
        result = self.simulate(lambda key, reply: b"" if len(self.after) == 1 else P8)
        self.assertFalse(result.passed)
        self.assertEqual(self.after, [STATUS, STATUS])


if __name__ == "__main__":
    unittest.main()
