"""Offline FC03 checks. No enumerated ports or physical serial access."""
import threading
import unittest
from unittest.mock import patch

import modbus
import probe034


# Captured 2026-12-16 at 11:25:58 and 11:26:15. The long replies have
# 26 zero registers before ID, baud code, type, version and alarm.
VALVE = {
    "80 03 00 1D 00 01 0A 1D": "80 03 02 00 01 45 9A",
    "80 03 00 1B 00 05 EB DF": "80 03 0A 00 80 00 04 00 01 01 00 00 00 C1 CC",
    "80 03 00 01 00 02 8B DA": "80 03 04 00 00 00 00 6B 3B",
    "80 03 00 01 00 01 CB DB": "80 03 02 00 00 84 5A",
    "80 03 00 1B 00 01 EA 1C": "80 03 02 00 80 85 FA",
    "80 03 00 1C 00 01 5B DD": "80 03 02 00 04 85 99",
    "80 03 00 1E 00 01 FA 1D": "80 03 02 01 00 85 CA",
    "80 03 00 1F 00 01 AB DD": "80 03 02 00 00 84 5A",
    "80 03 00 01 00 1F 4B D3": "80 03 3E " + "00 00 " * 26 + "00 80 00 04 00 01 01 00 00 00 A8 8C",
    "7F 03 00 1D 00 01 1E 12": "7F 03 02 00 01 51 8E",
    "7F 03 00 01 00 01 DF D4": "7F 03 02 00 00 90 4E",
    "7F 03 00 1E 00 01 EE 12": "7F 03 02 01 00 91 DE",
    "7F 03 00 1B 00 01 FE 13": "7F 03 02 00 80 91 EE",
    "7F 03 00 1C 00 01 4F D2": "7F 03 02 00 04 91 8D",
    "7F 03 00 1F 00 01 BF D2": "7F 03 02 00 00 90 4E",
    "7F 03 00 01 00 1F 5F DC": "7F 03 3E " + "00 00 " * 26 + "00 80 00 04 00 01 01 00 00 00 F9 6C",
}
PUMP = {
    "80 03 00 1D 00 01 0A 1D": "80 03 02 02 00 85 3A",
    "80 03 00 1B 00 05 EB DF": "80 03 0A 00 80 00 04 02 00 01 00 00 00 FD EE",
    "80 03 00 03 00 02 2A 1A": "80 03 04 00 00 00 00 6B 3B",
    "80 03 00 03 00 01 6A 1B": "80 03 02 00 00 84 5A",
    "80 03 00 07 00 02 6B DB": "80 03 04 00 32 00 00 CA F4",
    "80 03 00 1B 00 01 EA 1C": "80 03 02 00 80 85 FA",
    "80 03 00 1C 00 01 5B DD": "80 03 02 00 04 85 99",
    "80 03 00 1E 00 01 FA 1D": "80 03 02 01 00 85 CA",
    "80 03 00 1F 00 01 AB DD": "80 03 02 00 00 84 5A",
}


class Wire:
    def __init__(self, replies):
        self.replies = replies
        self.writes = []
        self.pending = b""
        self.closed = False
        self.options = {}

    def open(self, **options):
        self.options = options
        return self

    @property
    def in_waiting(self):
        return len(self.pending)

    def write(self, request):
        self.writes.append(request)
        self.pending = bytes.fromhex(self.replies[request.hex(" ").upper()])
        return len(request)

    def read(self, size):
        # Split frames to exercise partial reads across USB packets.
        size = min(size, 5)
        chunk, self.pending = self.pending[:size], self.pending[size:]
        return chunk

    def close(self):
        self.closed = True


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.wire = Wire(VALVE.copy())
        self.stop = threading.Event()
        self.stop.wait = lambda seconds: self.stop.is_set()

    def probe(self, mode="addressed", device="valve", baud=9600, address=128):
        return probe034.run(device, "COM4" if device == "pump" else "COM5", address,
                            baud, mode, self.stop, serial_factory=self.wire.open)

    def test_observed_valve(self):
        report = self.probe("compare")
        self.assertTrue(report.complete, report.failure)
        self.assertEqual(report.valid, 16)
        self.assertEqual({r.hex(" ").upper() for r in self.wire.writes}, set(VALVE))
        self.assertTrue(all(r[1] == 3 for r in self.wire.writes))
        self.assertEqual(report.readings(29), [1] * 5)
        self.assertEqual(report.readings(27), [128] * 5)
        self.assertEqual(report.readings(30), [256] * 5)
        self.assertEqual(report.readings(2), [0] * 3)
        self.assertIn("P0 復位位置", report.summary("zh"))
        self.assertIn("預期 8", report.summary("zh"))
        self.assertIn("Type 1", report.summary("en"))
        self.assertIn("7F 03 02 00 01 51 8E", report.text("en"))
        self.assertIn("0x001D = 1 (0x0001)", report.text("zh"))
        self.assertNotIn("柱塞位置", report.text("zh"))
        self.assertEqual(report.text("zh").count("CRC OK"), 16)
        self.assertTrue(self.wire.closed)

    def test_p8_addressed_readback_from_151155(self):
        self.wire.replies.update({
            "80 03 00 01 00 02 8B DA": "80 03 04 00 08 00 08 EB 3F",
            "80 03 00 01 00 01 CB DB": "80 03 02 00 08 85 9C",
            "80 03 00 01 00 1F 4B D3": "80 03 3E 00 08 00 08 " + "00 00 " * 24 +
                                         "00 80 00 04 00 01 01 00 00 00 C9 41",
        })
        report = self.probe()
        self.assertTrue(report.complete, report.failure)
        self.assertEqual(report.readings(1), [8, 8, 8])
        self.assertEqual(report.readings(2), [8, 8])
        self.assertIn("目前 P8 · 目標 P8", report.summary("zh"))
        self.assertIn("自動執行仍鎖定", report.summary("zh"))
        self.assertIn("Current P8 | Target P8", report.summary("en"))
        self.assertIn("Automation remains blocked", report.summary("en"))
        self.assertEqual(report.text("zh").count("CRC OK"), 9)
        self.assertTrue(all(req[1] == 3 for req in self.wire.writes))

    def test_pump(self):
        self.wire = Wire(PUMP)
        report = self.probe(device="pump")
        self.assertTrue(report.complete, report.failure)
        self.assertEqual(report.valid, 9)
        self.assertEqual(report.readings(29), [512, 512])
        self.assertEqual(report.readings(7), [50])
        self.assertIn("Type 512", report.text("en"))
        self.assertNotIn("P0", report.text("zh"))
        self.assertTrue(all(q[:2] == b"\x80\x03" for q in self.wire.writes))

    def test_vendor_only(self):
        report = self.probe("vendor")
        self.assertEqual(report.valid, 7)
        self.assertTrue(all(q[:2] == b"\x7f\x03" for q in self.wire.writes))
        self.assertIn("7F 單讀", report.text())

    def test_vendor_alternate_address(self):
        self.wire.replies["7F 03 00 1D 00 01 1E 12"] = "80 03 02 00 01 45 9A"
        report = self.probe("vendor")
        self.assertTrue(report.complete)
        self.assertIn("RX ID 0x80", report.text())
        self.assertEqual(report.readings(29), [1, 1])

    def test_addressed_mode_rejects_vendor_frame(self):
        self.wire.replies["80 03 00 1D 00 01 0A 1D"] = "7F 03 02 00 01 51 8E"
        report = self.probe()
        self.assertIn("回覆站號不符", report.summary())
        self.assertEqual(len(self.wire.writes), 1)

    def test_invalid_configuration(self):
        for kw in ({"mode": "bad"}, {"device": "pump", "mode": "compare"}, {"device": "other"},
                   {"mode": "vendor", "device": "pump"}, {"address": 127}, {"baud": 115201}):
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                self.probe(**kw)
        self.assertFalse(self.wire.options)

    def test_supported_baud_rates(self):
        for rate in (1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200):
            self.wire = Wire(VALVE)
            report = self.probe(baud=rate)
            self.assertTrue(report.complete)
            self.assertEqual(self.wire.options["baudrate"], rate)
            self.assertEqual("鮑率代碼" in report.summary(), rate != 9600)

    def test_inconsistent_type(self):
        self.wire.replies["80 03 00 1D 00 01 0A 1D"] = "80 03 02 00 08 85 9C"
        report = self.probe()
        self.assertIn("Type conflict", report.summary("en"))
        self.assertIn("有差異", report.text())

    def test_truncated_and_invalid(self):
        for payload in ("80 03 02", "80 03 02 00 01 45 9B", "80 03 00 1D 00 01 0A 1D",
                        "80 03 02 00 01 45 9A 80 03 02 00 01 45 9A"):
            with self.subTest(payload=payload):
                self.wire = Wire(VALVE.copy())
                self.wire.replies["80 03 00 1D 00 01 0A 1D"] = payload
                report = self.probe()
                self.assertFalse(report.complete)
                self.assertTrue(report.failure)
                self.assertEqual(len(self.wire.writes), 1)
                self.assertIn("RX  " + payload, report.text())
                self.assertTrue(self.wire.closed)

    def test_modbus_exception(self):
        self.wire.replies["80 03 00 1D 00 01 0A 1D"] = "80 83 02 90 D9"
        report = self.probe()
        self.assertFalse(report.complete)
        self.assertEqual(report.valid, 8)
        self.assertIn("Modbus 0x83 / 0x02", report.text())

    def test_stale(self):
        self.wire.pending = b"\x80\x03"
        report = self.probe()
        self.assertEqual(report.failure, "stale")
        self.assertEqual(report.rows[0].rx, b"\x80\x03")
        self.assertFalse(self.wire.writes)

    def test_cancel_before_open(self):
        self.stop.set()
        report = self.probe()
        self.assertTrue(report.cancelled)
        self.assertFalse(self.wire.options)

    def test_cancel_after_partial_reply(self):
        read = self.wire.read

        def cancel_after(size):
            self.stop.set()
            return read(size)

        self.wire.read = cancel_after
        report = self.probe()
        self.assertTrue(report.cancelled)
        self.assertEqual(report.rows[0].rx, bytes.fromhex("80 03 02 00 01"))
        self.assertEqual(len(self.wire.writes), 1)
        self.assertTrue(self.wire.closed)

    def test_timeout(self):
        self.wire.replies["80 03 00 1D 00 01 0A 1D"] = ""
        with patch("probe034.time.monotonic", side_effect=[0.0, 0.0, 1.3, 1.3]):
            report = self.probe()
        self.assertEqual(report.failure, "timeout")
        self.assertFalse(report.complete)
        self.assertEqual(len(self.wire.writes), 1)
        self.assertTrue(self.wire.closed)

    def test_disconnect(self):
        with patch.object(self.wire, "read", side_effect=OSError("disconnected")):
            report = self.probe()
        self.assertFalse(report.complete)
        self.assertIn("disconnected", report.text())
        self.assertEqual(len(self.wire.writes), 1)
        self.assertTrue(self.wire.closed)

    def test_open_failure(self):
        with patch.object(self.wire, "open", side_effect=OSError("occupied")):
            report = self.probe()
        self.assertFalse(report.complete)
        self.assertIn("occupied", report.text())
        self.assertEqual(report.rows, [])

    def test_partial_write(self):
        with patch.object(self.wire, "write", return_value=5):
            report = self.probe()
        self.assertFalse(report.complete)
        self.assertEqual(report.failure, "short-write")
        self.assertIn("TX? 80 03 00 1D 00 01 0A 1D", report.text())
        self.assertTrue(self.wire.closed)


if __name__ == "__main__":
    unittest.main()
