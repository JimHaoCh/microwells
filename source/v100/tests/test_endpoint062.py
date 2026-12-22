"""Offline RTU and full-run regressions for the 0.6.2 endpoint review."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import gc

import hardware
import modbus
import test_motion061 as previous


def setUpModule():
    gc.collect()


class BoundedRead(TestCase):
    def setUp(self):
        self.now = 0.
        self.enterContext(patch.object(modbus, "time", SimpleNamespace(
            monotonic=lambda: self.now, sleep=lambda seconds: None)))
        self.frame = modbus.frame(bytes.fromhex("80 03 0a 00 80 00 04 02 00 01 00 00 00"))
        self.buffer = bytearray()
        self.request = modbus.read_request(128, 27, 5)
        self.bus = self.enterContext(modbus.RTUClient("COM4", 128, serial_factory=lambda **kw:self))
        self.bus.bound_query = self.bus.reject_pending = True
        self.sent, self.delay, self.no_read = 0, .205, False

    @property
    def in_waiting(self):
        return len(self.buffer)

    def write(self, data):
        self.assertEqual(data,self.request)
        self.sent += 1
        self.buffer.extend(self.frame)
        return len(data)

    def read(self, size):
        if self.no_read:
            return b""
        data = self.buffer[:size]
        del self.buffer[:size]
        if not self.buffer:
            self.now += self.delay
        return bytes(data)

    def close(self):
        pass

    def test_final_bytes_after_probe_deadline_are_not_silence_or_success(self):
        self.bus.timeout = .2
        with self.assertRaises(modbus.ModbusError) as err:
            self.bus.read_registers(27,5)
        self.assertNotIsInstance(err.exception, modbus.NoResponse)
        self.assertEqual(self.bus.rx_bytes, len(self.frame))
        self.assertEqual(self.sent,1)

    def test_same_frame_inside_normal_750ms_window_still_succeeds(self):
        self.assertEqual(self.bus.timeout,.75)
        self.assertEqual(self.bus.read_registers(27,5),[128,4,512,256,0])
        self.assertEqual(self.sent,1)

    def test_empty_read_with_pending_data_is_not_silence(self):
        self.no_read = True
        with self.assertRaises(modbus.ProtocolError):
            self.bus.read_registers(27,5)
        self.assertEqual(self.sent,1)
        self.assertEqual(self.buffer,self.frame)

    def test_late_data_during_guard_blocks_request_without_flushing(self):
        with self.assertRaises(modbus.ProtocolError):
            self.bus.exchange(self.request,before_send=lambda:self.buffer.extend(self.frame))
        self.assertEqual(self.sent,0)
        self.assertEqual(self.buffer,self.frame)


class EndpointReview(TestCase):
    """Use the same 2 µL/s simulated pump and independent valve as 0.6.1."""
    def setUp(self):
        rig = self.fixture = previous.Endpoint()
        self.addCleanup(rig.doCleanups)
        rig.setUp()
        self.t = rig.t
        self.t.runner.app_version = "0.6.2"

    def test_success_bound_to_original_stroke_even_after_later_dispense(self):
        s = self.fixture.run_case(result="completed")
        item = s["pumpEndpointCheck"]
        self.assertEqual(item["reason"],"verified_after_retry")
        self.assertEqual((item["strokeIndex"],s["strokeIndex"]),(1,2))
        self.assertEqual(item["stepId"],s["stepId"])
        self.assertEqual((item["port"],item["positionUl"],item["targetUl"],item["motion"]),(2,120,120,0))
        self.assertEqual(item["budgetMs"],750)
        self.assertLess(item["elapsedMs"],item["budgetMs"])
        self.assertTrue(s["lastPumpReadRetry"]["freshRead"])
        self.assertEqual(s["lastPumpReadRetry"]["positionUl"],119)

    def test_real_shortfall_is_not_a_communication_fault(self):
        s = self.fixture.run_case(fault="stuck")
        item = s["pumpEndpointCheck"]
        self.assertEqual(item["reason"],"stalled_short")
        self.assertEqual((item["positionUl"],item["targetUl"],item["motion"]),(119,120,0))
        self.assertAlmostEqual(item["elapsedMs"],68000,2)
        self.assertNotIn("pumpReadRetries",s)
        self.assertNotIn("faultTransaction",s)

    def test_ambiguous_speed_is_not_a_verified_fresh_sample(self):
        s = self.fixture.run_case(after=lambda t:t.pump.update({7:1}))
        self.assertEqual(s["pumpEndpointCheck"]["reason"],"recheck_failed")
        self.assertFalse(s["lastPumpReadRetry"]["freshRead"])

    def test_adapter_change_at_final_register_forces_stop_before_completion(self):
        def change(port,reg,answer):
            if port=="COM4" and reg==7:
                self.t.rig.ports[1]["location"]="replugged"
            return answer
        s = self.fixture.run_case(next_read=change)
        self.assertEqual(s["faultDevice"],"valve")
        self.assertTrue(s["stopAcknowledged"])
        self.assertFalse(s["lastPumpReadRetry"]["freshRead"])
        self.assertEqual(s["pumpEndpointCheck"]["reason"],"recheck_failed")

    def test_slow_speed_query_does_not_rejuvenate_119_position(self):
        raw = modbus.RTUClient.exchange
        def delayed(bus,frame,**kwargs):
            value = raw(bus,frame,**kwargs)
            if (bus.port=="COM4" and frame[1:4]==b"\x03\x00\x07"
                    and self.t.pump[3]==119 and not self.fixture.dropped):
                self.t.t += .32
            return value
        with patch.object(modbus.RTUClient,"exchange",delayed):
            s = self.fixture.run_case()
        self.assertEqual(s["pumpEndpointCheck"]["reason"],"recheck_unavailable")
        self.assertNotIn("pumpReadRetries",s)
        self.assertEqual(s["faultTransaction"]["register"],27)
        self.assertTrue(s["stopAcknowledged"])

    def test_stationary_119_plus_silence_never_rechecks(self):
        raw = modbus.RTUClient.exchange
        def stationary(bus,frame,**kwargs):
            value = raw(bus,frame,**kwargs)
            if bus.port=="COM4" and frame[1:4]==b"\x03\x00\x07" and self.t.pump[3]==119:
                value[1] = 0
            return value
        with patch.object(modbus.RTUClient,"exchange",stationary):
            s = self.fixture.run_case()
        self.assertNotIn("pumpReadRetries",s)
        self.assertNotIn("pumpEndpointCheck",s)
        self.assertEqual(s["pumpMotion"],0)

    def test_queued_data_during_final_valve_check_cannot_be_discarded(self):
        def late(port,reg,answer):
            if port=="COM5" and reg==1 and self.t.runner.status.get("matchingPumpSamples")==2:
                w = next(x for x in self.t.rig.wires if x.port=="COM4" and not x.closed)
                w.buffer.extend(modbus.frame(bytes.fromhex("80 03 0a 00 80 00 04 02 00 01 00 00 04")))
            return answer
        s = self.fixture.run_case(next_read=late)
        self.assertTrue(s["lastPumpReadRetry"]["freshRead"])
        self.assertEqual(s["pumpEndpointCheck"]["reason"],"recheck_failed")
        self.assertEqual(s["faultDevice"],"pump")
        self.assertTrue(s["stopAcknowledged"])

    def test_rechecking_usb_cannot_renew_750ms_budget(self):
        count = []
        verify = hardware.verify_pairing
        def delay(config):
            verify(config)
            if self.t.runner.status.get("pumpReadRetries") and self.t.runner.status["motion"]=="aspirate":
                count.append(1)
                if len(count)==2:
                    self.t.t+=.56
        with patch.object(hardware,"verify_pairing",delay):
            s = self.fixture.run_case()
        item = s["pumpEndpointCheck"]
        self.assertGreaterEqual(len(count),2)
        self.assertFalse(s["lastPumpReadRetry"]["freshRead"])
        self.assertEqual(item["reason"],"recheck_failed")
        self.assertEqual(item["budgetMs"],750)
        self.assertGreaterEqual(item["elapsedMs"],item["budgetMs"])
        self.assertTrue(s["stopAcknowledged"])

    def test_delayed_memory_transport_with_normal_reply_times(self):
        # Apply a range of plausible response delays to every simulated
        # exchange. The silent read consumes its own configured timeout.
        raw = modbus.RTUClient.exchange
        def timed(bus,frame,**kwargs):
            value = raw(bus,frame,**kwargs)
            reg = int.from_bytes(frame[2:4],"big")
            self.t.t += {27:.033,29:.024,1:.022,3:.026,7:.025}.get(reg,.020)
            return value
        with patch.object(modbus.RTUClient,"exchange",timed):
            s = self.fixture.run_case(result="completed")
        item = s["pumpEndpointCheck"]
        self.assertEqual(item["reason"],"verified_after_retry")
        self.assertTrue(350 < item["elapsedMs"] < 750)
        self.assertEqual(s["lastPumpReadRetry"]["missedExchange"]["rxBytes"],0)
        self.assertEqual(s["pumpReadRetries"],1)
