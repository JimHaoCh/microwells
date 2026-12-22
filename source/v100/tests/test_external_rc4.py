"""External Set Pos reconciliation. Synthetic registers and disposable markers only."""
from dataclasses import replace
from hashlib import sha256
import json
from unittest import TestCase
from unittest.mock import patch

import manual034
import modbus
from desktop import rc_recover as rc, rc_route
import test_rc_recover as fixtures


class ExternalReview(TestCase):
    def setUp(self):
        t = self.t = fixtures.RecoveryCase()
        self.addCleanup(t.doCleanups)
        t.setUp()
        t.pending()
        marker = json.loads(t.stroke.read_bytes())
        marker.update(port=1, start=0, target=100, rate=60)
        self.original = json.dumps(marker).encode()
        t.stroke.write_bytes(self.original)
        t.pump.update({3:34, 4:100, 7:1, 8:0})
        t.valve.update({1:0, 2:0})
        rc_route.select_waste(*t.args(), t.check(), confirmed=True, pressure_clear=True,
                              waste_clear=True, allow_x1=True)
        self.assertEqual(t.rig.writes, [("COM5", modbus.write_request(128, 2, 8))])
        t.rig.frames.clear()
        # Simulate a separately completed vendor operation without writing any RTU frame.
        t.pump.update({3:125, 4:125})
        self.intent, self.receipt = rc_route._paths(t.root, t.check())

    def tearDown(self):
        self.assertTrue(all(w.closed for w in self.t.rig.wires))
        self.assertEqual(self.t.rig.writes, [])

    def close(self, previous, **changes):
        opts = dict(confirmed=True, zero_known=True, port_confirmed=True, allow_x1=True, primed=True)
        return rc.close_external(*self.t.args(), previous, **{**opts, **changes})

    def success(self, pos):
        t = self.t
        t.pump.update({3:pos, 4:pos})
        r = t.check()
        self.assertTrue(rc.can_external(t.root, r))
        self.assertFalse(r.can_unlock or r.can_drain or r.can_close_reset)
        with self.assertRaises(ValueError):
            rc.close_waste(*t.args(), r, confirmed=True, zero_known=True,
                           port_confirmed=True, allow_x1=True)
        before = len(t.rig.frames)
        self.close(r)
        frames = t.rig.frames[before:]
        self.assertTrue(all(frame[1] == 3 for port, frame in frames))
        for port, register in (("COM4", 3), ("COM4", 7), ("COM5", 1)):
            self.assertGreaterEqual(frames.count((port, modbus.read_request(128, register, 2))), 2)
        self.assertFalse(t.stroke.exists())
        review, = t.root.glob("manual-waste-*.review.json")
        detail = json.loads(review.read_bytes())
        self.assertEqual(detail["event"], "manual_p8_external_review")
        self.assertEqual(detail["outcome"], "interrupted")
        self.assertEqual(detail["pendingSHA256"], sha256(self.original).hexdigest())
        self.assertEqual((t.root / detail["pendingFile"]).read_bytes(), self.original)
        self.assertEqual(detail["deviceWrites"], 0)
        self.assertFalse(detail["resumed"])
        self.assertTrue(all(detail["confirmedByOperator"].values()))
        self.assertTrue(detail["confirmedByOperator"]["primed"])
        self.assertTrue(detail["confirmedByOperator"]["externalControlClosed"])
        self.assertEqual(detail["externalReview"]["positionAtP8Ul"], 34)
        self.assertEqual(detail["externalReview"]["targetAtP8Ul"], 100)
        self.assertEqual(detail["externalReview"]["p8ReceiptSHA256"],
                         sha256(self.receipt.read_bytes()).hexdigest())
        self.assertEqual(detail["readback"]["positionUl"], pos)
        latest = t.check()
        self.assertEqual((latest.kind, latest.position, latest.target, latest.port), ("idle", pos, pos, 8))
        self.assertFalse(rc.can_external(t.root, latest))
        with self.assertRaises(ValueError):
            self.close(r)

    def test_vendor_125_read_only(self):
        self.success(125)

    def test_vendor_250_at_usable_capacity_read_only(self):
        self.success(250)

    def test_explicit_confirmations_and_workspace(self):
        t = self.t
        r = t.check()
        for key in ("confirmed", "zero_known", "allow_x1", "primed", "port_confirmed"):
            for value in (False, 1, None):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    self.close(r, **{key:value})
        with self.assertRaises(ValueError):
            rc.close_external(t.cfg, "shared", *t.args()[2:], r, confirmed=True, zero_known=True,
                              port_confirmed=True, allow_x1=True, primed=True)
        self.assertEqual(t.stroke.read_bytes(), self.original)

    def test_no_ambiguous_completion_drift_stale_echo_or_speed_change(self):
        t = self.t
        for changes in ({3:0,4:0}, {3:33,4:33}, {3:34,4:34}, {3:100,4:100},
                        {3:34,4:100}, {3:250,4:0}, {8:1}, {7:0}, {7:2}, {7:3}):
            with self.subTest(changes=changes), patch.dict(t.pump, changes):
                r = t.check()
                self.assertFalse(rc.can_external(t.root, r))
                with self.assertRaises(ValueError):
                    self.close(r)
        for r in (None, replace(t.check(), position=251, target=251),
                  replace(t.check(), x1=False), replace(t.check(), kind="run")):
            self.assertFalse(rc.can_external(t.root, r))
        self.assertEqual(t.stroke.read_bytes(), self.original)

    def test_identity_scope_alarm_or_value_changed_since_preview(self):
        t = self.t
        r = t.check()
        for obj, changes in ((t.rig.ports[1], {"location":"other"}), (t.cfg, {"usableCapacityUl":124}),
                             (t.pump,{31:1}), (t.valve,{31:1}), (t.valve,{29:8}), (t.pump,{30:77}),
                             (t.valve,{1:1,2:1}), (t.pump,{3:250,4:250}), (t.pump,{8:1})):
            with self.subTest(changes=changes), patch.dict(obj,changes), self.assertRaises(
                    (ValueError, modbus.ModbusError)):
                self.close(r)
        self.assertEqual(t.stroke.read_bytes(), self.original)

    def test_two_identical_fresh_reads_required(self):
        t = self.t
        r = t.check()
        def drift(port, register, count):
            if port == "COM4" and register == 3:
                t.pump[3] += 1
                t.pump[4] += 1
        t.rig.on_read = drift
        with self.assertRaises(ValueError):
            self.close(r)
        self.assertEqual(t.stroke.read_bytes(), self.original)

    def test_invalid_receipt_or_marker(self):
        t = self.t
        r = t.check()
        for path in (self.intent, self.receipt):
            original = path.read_bytes()
            path.write_bytes(b"{}")
            self.assertFalse(rc.can_external(t.root, r))
            with self.assertRaises(ValueError):
                self.close(r)
            path.write_bytes(original)
        t.stroke.rename(t.root / "original.json")
        t.stroke.write_bytes(self.original)
        for prev in (r, t.check()):
            self.assertFalse(rc.can_external(t.root, prev))
            with self.assertRaises(ValueError):
                self.close(prev)
        self.assertEqual(t.stroke.read_bytes(), self.original)

    def test_pending_valve_or_automatic_run_blocks_external_review(self):
        t = self.t
        r = t.check()
        for filename in (manual034.PENDING, "interrupted.run"):
            path = t.root / filename
            path.write_bytes(b"pending")
            self.assertFalse(rc.can_external(t.root, r))
            with self.assertRaises(ValueError):
                self.close(r)
            path.rename(t.root / ("test-" + filename))
        self.assertEqual(t.stroke.read_bytes(), self.original)

    def test_cancel_or_change_during_archive_leaves_original_locked(self):
        t = self.t
        r = t.check()
        t.cancel.set()
        with self.assertRaises(InterruptedError):
            self.close(r)
        t.cancel.clear()
        original = rc.write_new
        def invalidate(path, contents):
            original(path, contents)
            self.receipt.write_bytes(b"{}")
        with patch.object(rc, "write_new", invalidate), self.assertRaises(ValueError):
            self.close(r)
        self.assertEqual(t.stroke.read_bytes(), self.original)
        self.assertFalse(list(t.root.glob("manual-waste-*.pending.json")))
