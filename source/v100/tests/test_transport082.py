"""Memory-only USB packet boundaries for 0.8.2, using the actual RTU and STOP paths."""
from unittest import TestCase
from unittest.mock import patch

import hardware
import modbus
import wire063


# 2026-12-22 V0.8.1 field incident, entries 3754 and 3759-3761.
ID5 = bytes.fromhex("80 03 00 1B 00 05 EB DF")
POS = bytes.fromhex("80 03 00 03 00 02 2A 1A")
MOTION = bytes.fromhex("80 03 00 07 00 02 6B DB")
STOP_ID = bytes.fromhex("80 03 00 1B 00 03 6B DD")
TAIL = bytes.fromhex("00 CA FB")
STOP = modbus.write_request(128, 8, 0)
ID_REPLY = modbus.frame(bytes.fromhex("80 03 06 00 80 00 04 02 00"))
ALARM = modbus.frame(bytes.fromhex("80 03 0A 00 80 00 04 02 00 01 00 00 04"))
STILL = modbus.frame(bytes.fromhex("80 03 04 00 02 00 00"))


class Link:
    """Time-based receive queue shared by the successive handles to one COM."""
    def __init__(self):
        self.now = 1.
        self.queue = bytearray()
        self.events = []
        self.tx = []
        self.resets = 0
        self.on_tx = {STOP_ID: ID_REPLY, STOP: STOP}

    def monotonic(self):
        return self.now

    def sleep(self, duration):
        self.now += duration
        while self.events and self.events[0][0] <= self.now:
            self.queue.extend(self.events.pop(0)[1])

    def after(self, delay, fragment):
        self.events.append((self.now+delay, fragment))
        self.events.sort()

    def open(self, **config):
        self.timeout = config["timeout"]
        self.write_timeout = config["write_timeout"]
        return self

    @property
    def in_waiting(self):
        self.sleep(0)
        return len(self.queue)

    def reset_input_buffer(self):
        self.resets += 1
        self.queue.clear()

    def read(self, n):
        if not self.in_waiting and self.timeout:
            self.sleep(min(self.timeout, self.events[0][0]-self.now) if self.events else self.timeout)
        n = min(n, 2)
        block = bytes(self.queue[:n])
        del self.queue[:n]
        return block

    def write(self, data):
        self.tx.append(data)
        self.queue.extend(self.on_tx.get(data, b""))
        return len(data)

    def close(self):
        pass


class Isolation082(TestCase):
    PORT = "COM882"

    def setUp(self):
        self.clock = Link()
        self.enterContext(patch.object(modbus, "time", self.clock))
        self.enterContext(patch.object(modbus, "_serial_factory", self.clock.open))
        self.enterContext(patch.object(modbus, "_unsettled", {}))
        wire063.start()
        self.addCleanup(wire063.finish)
        modbus.take_isolation()
        self.addCleanup(modbus.take_isolation)

    def live(self):
        bus = modbus.RTUClient(self.PORT, 128, timeout=.050)
        bus.bound_query = bus.reject_pending = True
        return bus

    def miss_read(self, request=MOTION, fragment=b""):
        with self.live() as bus:
            self.clock.on_tx[request] = fragment
            with self.assertRaises(modbus.ModbusError) as error:
                bus.exchange(request)
            self.assertEqual(isinstance(error.exception, modbus.NoResponse), not fragment)
            self.assertEqual((bus.tx_bytes, bus.rx_bytes), (8, len(fragment)))
            self.assertEqual(self.clock.tx, [request])

    def stop(self):
        return hardware.stop_pump(self.PORT.lower(), 128)

    def test_field_window_7566us_withheld_no_fake_wire_row(self):
        with self.live() as bus:
            with self.assertRaises(modbus.ReadBudgetError) as e:
                bus.exchange(MOTION, before_send=lambda:setattr(bus,"timeout",.007566))
            self.assertFalse(e.exception.command_may_have_executed)
            self.assertNotIsInstance(e.exception, modbus.NoResponse)
            self.assertEqual((bus.tx_bytes,bus.rx_bytes), (0,0))
            self.assertEqual(self.clock.tx, [])
            self.assertEqual(wire063.snapshot(), [])
            self.assertFalse(modbus._unsettled)

    def test_minimum_budget_depends_on_count_and_rate(self):
        for baud in (1200,9600,115200):
            for count in (1,2,5,125):
                self.assertAlmostEqual(modbus.minimum_read_seconds(baud, count),
                                       (8+5+2*count)*10/baud+.016)
        with self.live() as bus:
            bus.timeout = .035
            with self.assertRaises(modbus.ReadBudgetError):
                bus.exchange(ID5)
            self.clock.after(.004011+.026515, STILL)
            self.assertEqual(bus.exchange(MOTION), [2,0])
        self.assertEqual(self.clock.tx, [MOTION])

    def test_sleep_during_capture_cannot_start_an_impossible_read(self):
        begin = wire063.begin
        def slow():
            self.clock.sleep(.020)
            return begin()
        with self.live() as bus, patch.object(wire063, "begin", slow):
            with self.assertRaises(modbus.ReadBudgetError):
                bus.exchange(MOTION)
        self.assertEqual(self.clock.tx, [])
        self.assertEqual(wire063.snapshot(), [])

    def test_stop_on_reopened_port_isolates_field_tail(self):
        # Keep the field tail's relative lateness but let the original
        # query have a valid 50ms window (7.566ms cannot be sent anymore).
        self.miss_read()
        self.clock.after(.008407, TAIL)
        self.assertTrue(self.stop()["command_acknowledged"])
        self.assertEqual(self.clock.tx, [MOTION, STOP_ID, STOP])
        self.assertEqual(self.clock.resets, 0)
        info = modbus.take_isolation()
        self.assertIsNone(modbus.take_isolation())
        self.assertTrue(info["quiet"])
        self.assertEqual(info["drainedHex"], "00 CA FB")
        self.assertEqual(info["previousError"], "NoResponse")
        self.assertLessEqual(info["elapsedMs"], 60)
        rows = wire063.checked(wire063.snapshot())
        self.assertEqual([bytes.fromhex(r["rxHex"]) for r in rows], [b"", ID_REPLY, STOP])

    def test_two_late_chunks_after_partial_body_are_only_diagnostics(self):
        self.miss_read(fragment=STILL[:-3])
        self.clock.after(.006, TAIL[:1])
        self.clock.after(.024, TAIL[1:])
        self.stop()
        self.assertEqual(modbus.take_isolation()["drainedHex"], "00 CA FB")
        rows = wire063.checked(wire063.snapshot())
        self.assertEqual([bytes.fromhex(r["rxHex"]) for r in rows], [STILL[:-3], ID_REPLY, STOP])
        self.assertEqual(self.clock.tx, [MOTION, STOP_ID, STOP])

    def test_live_stroke_never_flushes_or_accepts_a_delayed_alarm(self):
        with self.live() as bus:
            with self.assertRaises(modbus.NoResponse):
                bus.exchange(ID5)
            self.clock.after(.009, ALARM)
            with self.assertRaises(modbus.ProtocolError):
                bus.read_registers(29)
            self.assertFalse(bus.isolation["quiet"])
            self.assertEqual(self.clock.queue, ALARM)
            self.assertEqual((bus.tx_bytes,bus.rx_bytes), (0,0))
        self.assertEqual(self.clock.tx, [ID5])
        self.stop()
        detail = modbus.take_isolation()
        self.assertTrue(detail["alarmSeen"])
        self.assertEqual(detail["alarmRaw"], 4)
        self.assertEqual(self.clock.resets, 0)

    def test_partial_delayed_alarm_is_negative_evidence_only(self):
        self.miss_read(ID5, ALARM[:9])
        self.clock.after(.005, ALARM[9:])
        self.stop()
        detail = modbus.take_isolation()
        self.assertTrue(detail["alarmSeen"])
        self.assertEqual(detail["alarmRaw"],4)

    def test_delayed_identity_during_different_sized_query_can_still_veto(self):
        self.miss_read(MOTION, ALARM[:3])
        self.clock.after(.003, ALARM[3:])
        self.stop()
        detail = modbus.take_isolation()
        self.assertTrue(detail["alarmSeen"])
        self.assertEqual(detail["alarmRaw"],4)

    def test_data_arriving_during_final_stop_guard_is_not_part_of_identity(self):
        self.miss_read()
        begin = wire063.begin
        def inject():
            self.clock.queue.extend(TAIL)
            return begin()
        with patch.object(wire063, "begin", inject):
            with self.assertRaises(modbus.LineNotQuiet):
                self.stop()
        self.assertEqual(self.clock.tx,[MOTION])
        self.assertEqual(len(wire063.snapshot()),1)
        self.assertFalse(modbus.take_isolation()["quiet"])

    def test_delayed_exception_never_substitutes_for_stop_identity(self):
        self.miss_read()
        self.clock.after(.008,modbus.frame(bytes.fromhex("80 83 02")))
        self.clock.on_tx[STOP_ID] = modbus.frame(bytes.fromhex("80 03 06 00 80 00 04 00 01"))
        with self.assertRaises(hardware.HardwareError):
            self.stop()
        self.assertEqual(self.clock.tx, [MOTION,STOP_ID])
        detail = modbus.take_isolation()
        self.assertTrue(detail["exceptionSeen"])
        self.assertEqual(detail["exceptionRaw"],2)

    def test_same_size_disallowed_until_live_discriminator(self):
        with self.live() as bus:
            with self.assertRaises(modbus.NoResponse):
                bus.exchange(MOTION)
            with self.assertRaises(modbus.LineNotQuiet):
                bus.exchange(POS)
            self.assertEqual(self.clock.tx,[MOTION])
            self.clock.on_tx[ID5] = ALARM
            self.assertEqual(bus.exchange(ID5)[-1],4)
            self.assertTrue(bus.isolation["quiet"])

    def test_another_port_can_absorb_the_settling_interval(self):
        with self.live() as bus:
            with self.assertRaises(modbus.NoResponse):
                bus.exchange(ID5)
            other = Link()
            with modbus.RTUClient("COM883",128,serial_factory=other.open) as valve:
                valve.exchange(STOP_ID)
                self.assertIsNone(valve.isolation)
            self.clock.sleep(.070)
            discriminator = modbus.read_request(128,29,1)
            self.clock.on_tx[discriminator] = modbus.frame(bytes.fromhex("80 03 02 02 00"))
            self.assertEqual(bus.exchange(discriminator), [512])
            self.assertAlmostEqual(bus.isolation["elapsedMs"], 4.010, places=3)
            self.assertEqual(bus.isolation["drainedHex"], "")

    def test_noisy_stop_line_cannot_loop_or_allow_a_write(self):
        self.miss_read()
        for delay in (.010,.029,.044):
            self.clock.after(delay, b"!")
        with self.assertRaises(modbus.LineNotQuiet):
            self.stop()
        info = modbus.take_isolation()
        self.assertFalse(info["quiet"])
        self.assertLessEqual(info["elapsedMs"],60)
        self.assertEqual(self.clock.tx,[MOTION])

    def test_flood_and_late_guard_block_identity_without_writes(self):
        self.miss_read()
        self.clock.queue.extend(b"x"*256)
        with self.assertRaises(modbus.LineNotQuiet):
            self.stop()
        self.assertEqual(len(self.clock.queue),256)
        self.clock.queue.clear()
        with modbus.RTUClient(self.PORT,128) as stop:
            with self.assertRaises(modbus.LineNotQuiet):
                stop.exchange(STOP_ID, before_send=lambda:self.clock.queue.extend(TAIL))
        self.assertEqual(self.clock.tx,[MOTION])

    def test_late_echo_never_causes_a_second_stop_write(self):
        self.miss_read()
        self.clock.on_tx[STOP] = b""
        with self.assertRaises(modbus.NoResponse) as ex:
            self.stop()
        self.assertTrue(ex.exception.command_may_have_executed)
        self.assertEqual(self.clock.tx,[MOTION,STOP_ID,STOP])

    def test_recent_failure_expires_before_an_unrelated_new_session(self):
        self.miss_read()
        self.clock.sleep(.800)
        self.stop()
        self.assertIsNone(modbus.take_isolation())
        self.assertFalse(modbus._unsettled)
