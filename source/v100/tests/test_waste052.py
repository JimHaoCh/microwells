"""0.5.2 route and recovery at the RTU frame boundary. No physical adapters."""
import unittest
from copy import deepcopy
from unittest.mock import patch

import test_recovery051 as t

P8 = ("COM5", t.modbus.write_request(128, 2, 8))
EMPTY = ("COM4", t.EMPTY)
HOME = ("COM4", t.HOME)


def interrupt(self, port=1, **metadata):
    """Persist the actual run snapshot for both GUI and backend tests."""
    if not hasattr(self, 'project'):
        self.project = t.model.default_project()
        self.project['hardware'] = self.cfg
    self.valve.update({1: port, 2: port})
    record = t.RunRecord(self.root)
    self.run_id = str(t.uuid4())
    record.acquire()
    try:
        record.prepare(dict(runId=self.run_id, projectSnapshot=deepcopy(self.project),
            deviceIdentities={"pump":list(t.executor.X1_PUMP),"valve":list(t.manual034.TYPE_ONE)}))
        record.begin(self.run_id)
        record.append(dict(interrupted=True, summary=dict(state="fault", valvePort=port,
            pumpPositionUl=114, phase="pulse_on", interruptedMotion="dispense",
            interruptedPort=port, faultDevice="pump", stopAcknowledged=True, **metadata)))
    finally:
        record.release()
    self.runner = t.executor.Runner(storage=self.root)
    return self.read()


class WasteRoute(unittest.TestCase):
    args = t.RecoveryService.args
    read = t.RecoveryService.read
    options = t.RecoveryService.options
    resolve = t.RecoveryService.resolve
    paired_reads_after = t.RecoveryService.paired_reads_after
    incident = interrupt

    def setUp(self):
        t.RecoveryService.setUp(self)
        self.project = t.model.default_project()
        self.project['hardware'] = self.cfg

    def tearDown(self):
        self.assertTrue(all(w.closed for w in self.rig.wires))
        for port, frame in self.rig.writes:
            if port != "COM4":
                self.assertEqual((port, frame), P8)

    def manual(self, port=1):
        t.RecoveryService.manual(self)
        self.valve.update({1:port, 2:port})
        return self.read()

    def choices(self, r):
        from desktop import waste052
        return waste052.choices(self.project, "isolated", self.root, r)

    def stage(self, r):
        from desktop import waste052
        return waste052.stage(self.root, r)

    def route(self, action, r, **changes):
        from desktop import waste052
        kwargs = dict(action=action, confirmed=True, pressure_clear=True, waste_clear=True,
                      allow_x1=r.x1, primed=True, zero_known=action=="p8_empty", project=self.project)
        return waste052.perform(*self.args(), r, **{**kwargs, **changes})

    def act(self, action, r, **changes):
        return t.RecoveryService.act(self, action, r, **{"project": self.project, **changes})

    def restart(self):
        self.runner = t.executor.Runner(storage=self.root)
        self.cancel = t.NoDelayEvent()
        return self.read()

    def test_113_114_route_then_empty_only_with_fresh_consent(self):
        before = self.incident()
        self.assertEqual((before.port, before.position, before.target), (1, 113, 114))
        self.assertEqual(self.stage(before), "")
        self.assertEqual(self.choices(before), ("p8_empty", "p8_home"))
        self.assertNotIn("empty", self.options(before))
        self.assertIsInstance(self.route("p8_empty", before), str)
        self.assertEqual(self.rig.writes, [P8])
        self.assertTrue(self.runner.record.marker.exists())
        after = self.restart()
        self.assertEqual((after.port, after.position, after.target), (8, 113, 114))
        self.assertEqual(self.stage(after), "empty")
        self.assertFalse(self.choices(after))
        self.assertIn("empty", self.options(after))
        for other in ("home", "align", "resolve"):
            self.assertNotIn(other, self.options(after))
            with self.assertRaises(ValueError):
                self.act(other, after)
        for key, value in (("confirmed", False), ("zero_known", False), ("primed", False),
                           ("allow_x1", False), ("waste_port", 1), ("project", None)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.act("empty", after, **{key:value})
        self.assertEqual(self.rig.writes, [P8])
        self.act("empty", after)
        self.assertIn(self.rig.writes, ([P8, EMPTY], [P8, ("COM4", t.modbus.write_request(128, 7, 1)), EMPTY]))
        self.paired_reads_after(t.EMPTY)
        self.assertTrue(self.runner.snapshot()["recoveryRequired"])
        self.restart()
        self.resolve()
        self.assertFalse(self.runner.snapshot()["recoveryRequired"])
        self.assertEqual(self.runner.archive(self.run_id)["archiveState"], "incomplete")

    def test_route_then_home_no_crossover_or_replay(self):
        start = self.incident()
        self.route("p8_home", start)
        after = self.restart()
        self.assertEqual(self.stage(after), "home")
        self.assertIn("home", self.options(after))
        for action in ("p8_home", "p8_empty"):
            with self.assertRaises(ValueError):
                self.route(action, start)
        for action in ("empty", "align"):
            self.assertNotIn(action, self.options(after))
            with self.assertRaises(ValueError):
                self.act(action, after)
        for key in ("confirmed", "home_understood", "primed", "allow_x1"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.act("home", after, **{key:False})
        self.assertEqual(self.rig.writes, [P8])
        self.act("home", after)
        self.paired_reads_after(t.HOME)
        self.restart()
        self.resolve()
        self.assertEqual(self.rig.writes, [P8, HOME])
        self.assertFalse(self.runner.record.marker.exists())

    def test_manual_34_100_route_then_home_and_close(self):
        start = self.manual()
        self.assertIn("p8_home", self.choices(start))
        self.route("p8_home", start)
        self.assertEqual(self.rig.writes, [P8])
        after = self.restart()
        self.assertEqual((after.position, after.target, after.port), (34, 100, 8))
        self.act("home", after)
        self.assertTrue(self.stroke.exists())
        self.restart()
        self.resolve()
        self.assertFalse(self.stroke.exists())
        self.assertEqual(self.rig.writes, [P8, HOME])

    def test_p0_stays_on_legacy_path(self):
        r = self.manual(port=0)
        self.assertFalse(self.choices(r))
        for action in ("p8_home", "p8_empty", "p8_review"):
            with self.assertRaises(ValueError):
                self.route(action, r)
        self.assertEqual(self.rig.writes, [])

    def test_p7_is_eligible_but_p8_is_never_reselected(self):
        start = self.incident(port=7)
        self.assertIn("p8_home", self.choices(start))
        self.route("p8_home", start)
        self.assertFalse(self.choices(self.read()))
        self.assertEqual(self.rig.writes, [P8])

    def test_every_routing_confirmation_is_strictly_boolean(self):
        r = self.incident()
        for key in ("confirmed", "pressure_clear", "waste_clear", "allow_x1", "primed", "zero_known"):
            for value in (False, None, 1, "yes"):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    self.route("p8_empty", r, **{key:value})
        self.assertEqual(self.stage(self.read()), "")
        self.assertEqual(self.rig.writes, [])

    def test_live_waste_map_required_at_both_stages(self):
        start = self.incident()
        with patch.dict(self.project["ports"][7], role="reagent"):
            self.assertFalse(self.choices(start))
            with self.assertRaises(ValueError):
                self.route("p8_home", start)
        self.assertEqual(self.rig.writes, [])
        self.route("p8_home", start)
        after = self.read()
        with patch.dict(self.project["ports"][7], role="reagent"), self.assertRaises(ValueError):
            self.act("home", after)
        self.assertEqual(self.rig.writes, [P8])

    def test_saved_waste_map_required(self):
        with patch.dict(self.project["ports"][7], role="reagent"):
            r = self.incident()
        self.assertFalse(self.choices(r))
        with self.assertRaises(ValueError):
            self.route("p8_home", r)
        self.assertEqual(self.rig.writes, [])

    def test_p8_readback_alone_cannot_replace_route_proof(self):
        self.incident()
        self.valve.update({1:8, 2:8})
        try:
            r = self.read()
        except ValueError:
            # A changed run port can already be rejected by the paired inspection.
            self.assertTrue(self.runner.record.marker.exists())
            self.assertEqual(self.rig.writes, [])
            return
        self.assertFalse(self.choices(r))
        for action in ("empty", "home", "align"):
            self.assertNotIn(action, self.options(r))
            with self.assertRaises(ValueError):
                self.act(action, r)
        self.assertEqual(self.rig.writes, [])

    def test_stale_readings_alarm_motion_and_binding_prevent_switch(self):
        r = self.incident()
        for obj, delta in ((self.pump, {3:112}), (self.pump, {4:115}), (self.pump, {8:1}),
                           (self.valve, {1:2,2:2}), (self.pump, {31:3}), (self.valve, {31:3}),
                           (self.rig.ports[0], {"location":"other"}), (self.rig.ports[1], {"location":"other"})):
            with self.subTest(delta=delta), patch.dict(obj,delta), self.assertRaises(
                    (ValueError, t.modbus.ModbusError, t.hardware.HardwareError)):
                self.route("p8_home", r)
        self.assertEqual(self.rig.writes, [])

    def test_stop_before_switch_sends_nothing(self):
        r = self.incident()
        self.cancel.set()
        with self.assertRaises((InterruptedError, ValueError)):
            self.route("p8_home", r)
        self.assertEqual(self.rig.writes, [])
        self.assertTrue(self.runner.record.marker.exists())

    def test_stop_during_switch_never_starts_pump(self):
        r = self.incident()
        def stop(frame):
            self.cancel.set()
            return frame
        self.rig.write_reply = stop
        with self.assertRaises((InterruptedError, ValueError)):
            self.route("p8_home", r)
        self.assertEqual(self.rig.writes, [P8])
        self.assertTrue(self.runner.record.marker.exists())

    def test_missing_echo_requires_readonly_review_after_restart(self):
        r = self.incident()
        self.rig.write_reply = lambda _: b""
        with self.assertRaises((ValueError, OSError, t.modbus.ModbusError, t.hardware.HardwareError)):
            self.route("p8_home", r)
        self.assertEqual(self.rig.writes, [P8])
        after = self.restart()
        self.assertEqual(self.stage(after), "review")
        self.assertNotIn("home", self.options(after))
        self.assertFalse(self.choices(after))
        with self.assertRaises(ValueError):
            self.route("p8_review", after, pressure_clear=False)
        self.route("p8_review", after)
        self.assertEqual(self.rig.writes, [P8])
        self.assertEqual(self.stage(self.read()), "home")

    def test_lost_switch_with_old_port_never_retries(self):
        r = self.incident()
        def failed(frame):
            self.valve.update({1:1, 2:1})
            return b""
        self.rig.write_reply = failed
        with self.assertRaises((ValueError, OSError, t.modbus.ModbusError, t.hardware.HardwareError)):
            self.route("p8_home", r)
        after = self.restart()
        self.assertEqual(self.stage(after), "blocked")
        self.assertFalse(self.choices(after))
        for action in ("p8_review", "p8_empty", "p8_home"):
            with self.assertRaises(ValueError):
                self.route(action, after)
        for action in ("empty", "home", "align"):
            self.assertNotIn(action, self.options(after))
        self.assertEqual(self.rig.writes, [P8])

    def test_switch_fails_if_pump_changes_while_valve_indexes(self):
        start = self.incident()
        def drift(frame):
            self.pump[3] = 111
            return frame
        self.rig.write_reply = drift
        with self.assertRaises((ValueError, OSError, t.modbus.ModbusError, t.hardware.HardwareError)):
            self.route("p8_empty", start)
        self.assertEqual(self.rig.writes, [P8])
        self.assertTrue(self.runner.record.marker.exists())

    def test_binding_and_readbacks_checked_again_just_before_pump(self):
        self.route("p8_empty", self.incident())
        after = self.read()
        for obj, delta in ((self.pump, {3:112}), (self.pump, {4:113}), (self.pump, {8:1}),
                           (self.valve, {1:7,2:7}), (self.pump, {31:3}), (self.valve, {31:3}),
                           (self.rig.ports[0], {"location":"other"}), (self.rig.ports[1], {"location":"other"})):
            with self.subTest(delta=delta), patch.dict(obj,delta), self.assertRaises(
                    (ValueError, t.modbus.ModbusError, t.hardware.HardwareError)):
                self.act("empty", after)
        self.assertEqual(self.rig.writes, [P8])
        self.assertTrue(self.runner.record.marker.exists())

    def test_two_paired_samples_before_p8_acceptance(self):
        self.route("p8_home", self.incident())
        tail = self.rig.frames[self.rig.frames.index(P8)+1:]
        for port, register in (("COM4", 3), ("COM4", 7), ("COM5", 1)):
            self.assertGreaterEqual(tail.count((port, t.modbus.read_request(128, register, 2))), 2)
        self.assertEqual(self.rig.writes, [P8])

    def assert_alignment_then_empty(self, speed, target):
        self.pump.update({4:target, 7:speed})
        self.route("p8_empty", self.incident())
        after = self.restart()
        self.assertEqual(self.options(after), ("align",))
        with self.assertRaises(ValueError):
            self.act("empty", after)
        self.act("align", after)
        align = ("COM4", t.ALIGN)
        self.assertEqual(self.rig.writes, [P8, align])
        self.restart()
        self.resolve()
        self.assertTrue(self.runner.record.marker.exists())
        after = self.restart()
        self.assertEqual(self.options(after), ("empty",))
        self.act("empty", after)
        speed_change = [("COM4", t.modbus.write_request(128, 7, 1))] if speed != 1 else []
        self.assertEqual(self.rig.writes, [P8, align, *speed_change, EMPTY])
        self.restart()
        self.resolve()
        self.assertFalse(self.runner.record.marker.exists())

    def test_higher_speed_align_and_confirm_before_changing_speed_and_emptying(self):
        self.assert_alignment_then_empty(2, 114)

    def test_zero_original_target_never_repeated_without_alignment(self):
        self.assert_alignment_then_empty(1, 0)

    def test_corrupt_or_replaced_route_files_invalidate_pump_confirmation(self):
        from desktop import waste052
        self.route("p8_home", self.incident())
        r = self.read()
        files = waste052._paths(self.root, r)
        for path in files:
            with self.subTest(file=path.suffixes):
                saved = path.read_bytes()
                try:
                    path.write_bytes(b"{")
                    self.assertEqual(self.stage(r), "blocked")
                    self.assertFalse(self.options(r))
                    with self.assertRaises(ValueError):
                        self.act("home", r)
                finally:
                    path.write_bytes(saved)
        self.assertEqual(self.rig.writes, [P8])
        self.assertTrue(self.runner.record.marker.exists())

    def test_damaged_receipt_blocks_final_release(self):
        from desktop import waste052
        self.route("p8_home", self.incident())
        self.act("home", self.read())
        r = self.restart()
        self.assertEqual(self.options(r), ("resolve",))
        arrival = waste052._paths(self.root, r)[2]
        arrival.write_bytes(b'{"operatorConfirmed":true}')
        with self.assertRaises(ValueError):
            self.act("resolve", r)
        self.assertTrue(self.runner.record.marker.exists())
        self.assertTrue(t.svc.pending(self.root))
        self.assertEqual(self.rig.writes, [P8, HOME])

    def test_lost_pump_echo_stops_drain_once_and_never_falls_back_to_home(self):
        self.route("p8_empty", self.incident())
        def lost_echo(port, reg, value, frame):
            if reg == 4:
                self.pump.update({3:80, 4:0})
                return b""
            return frame
        self.rig.after_write = lost_echo
        with self.assertRaises((ValueError, OSError, t.modbus.ModbusError, t.hardware.HardwareError)):
            self.act("empty", self.read())
        after = self.restart()
        self.assertTrue(self.runner.record.marker.exists())
        self.assertTrue(t.svc.pending(self.root))
        self.assertFalse(self.choices(after))
        self.assertFalse(self.options(after))
        for action in ("home", "empty"):
            with self.assertRaises(ValueError):
                self.act(action, after)
        self.assertEqual(self.rig.writes, [P8, EMPTY, ("COM4", t.STOP)])

    def test_lost_home_echo_prevents_replay_and_accepts_only_verified_review(self):
        self.route("p8_home", self.incident())
        self.rig.after_write = lambda *args: b""
        with self.assertRaises((ValueError, OSError, t.modbus.ModbusError, t.hardware.HardwareError)):
            self.act("home", self.read())
        after = self.restart()
        self.assertTrue(self.runner.record.marker.exists())
        self.assertTrue(t.svc.pending(self.root))
        self.assertEqual(self.options(after), ("resolve",))
        for action in ("home", "empty"):
            with self.assertRaises(ValueError):
                self.act(action, after)
        with self.assertRaises(ValueError):
            self.act("resolve", after, confirmed=False)
        self.assertTrue(self.runner.record.marker.exists())
        self.resolve()
        self.assertEqual(self.rig.writes, [P8, HOME])

    def test_recorded_target_matches_or_excludes_ordinary_empty(self):
        r = self.incident(requestedTargetUl=97, requestedRateUlMin=60)
        self.assertEqual(self.choices(r), ("p8_home",))
        with self.assertRaises(ValueError):
            self.route("p8_empty", r)
        self.assertEqual(self.rig.writes, [])

    def test_arrival_io_failure_permits_only_review(self):
        from desktop import waste052
        r = self.incident(requestedTargetUl=114, requestedRateUlMin=60)
        arrival = waste052._paths(self.root, r)[2]
        save = waste052.write_new
        def fail_receipt(path, data):
            if path == arrival:
                raise OSError("Unable to persist arrival")
            return save(path, data)
        with patch.object(waste052, "write_new", fail_receipt), self.assertRaises((OSError, ValueError)):
            self.route("p8_empty", r)
        after = self.restart()
        self.assertEqual(self.stage(after), "review")
        self.assertFalse(self.options(after))
        self.route("p8_review", after)
        self.assertEqual(self.options(self.restart()), ("empty",))
        self.assertEqual(self.rig.writes, [P8])

    def test_cannot_transmit_when_issue_record_cannot_be_persisted(self):
        from desktop import waste052
        r = self.incident()
        issued = waste052._paths(self.root, r)[1]
        save = waste052.write_new
        def fail_issued(path, data):
            if path == issued:
                raise OSError("Unable to persist issue intent")
            return save(path, data)
        with patch.object(waste052, "write_new", fail_issued), self.assertRaises(
                (OSError, ValueError, t.modbus.ModbusError, t.hardware.HardwareError)):
            self.route("p8_home", r)
        self.assertTrue(self.runner.record.marker.exists())
        self.assertEqual(self.rig.writes, [])

    def test_cancel_while_logging_valve_issues_no_frame_then_allows_recheck(self):
        from desktop import waste052
        r = self.incident()
        save = waste052.write_new
        def cancel_on_commit(path,data):
            save(path,data)
            if path.name.endswith(".intent.json"):
                self.cancel.set()
        with patch.object(waste052,"write_new",cancel_on_commit), self.assertRaises((ValueError,InterruptedError)):
            self.route("p8_empty",r)
        self.assertEqual(self.rig.writes,[])
        r=self.restart()
        self.assertEqual(self.choices(r),("p8_empty","p8_home"))
        self.route("p8_empty",r)
        self.assertEqual(self.rig.writes,[P8])

    def test_cancel_before_pump_tx_retains_route_for_fresh_review(self):
        self.route("p8_home",self.incident())
        real=t.svc._commit
        def stop_after_commit(*args):
            result=real(*args)
            self.cancel.set()
            return result
        with patch.object(t.svc,"_commit",stop_after_commit), self.assertRaises((ValueError,InterruptedError)):
            self.act("home",self.read())
        self.assertEqual(self.rig.writes,[P8])
        r=self.restart()
        self.assertFalse(t.svc.pending(self.root))
        self.assertEqual(self.options(r),("home",))
        self.act("home",r)
        self.resolve()
        self.assertEqual(self.rig.writes,[P8,HOME])

    def test_pre_tx_cancel_preserves_reviewed_alignment(self):
        self.pump[7]=2
        self.route("p8_empty",self.incident())
        self.act("align",self.read())
        self.resolve()
        real=t.svc._commit
        def stop_after_commit(*args):
            result=real(*args)
            self.cancel.set()
            return result
        with patch.object(t.svc,"_commit",stop_after_commit), self.assertRaises((ValueError,InterruptedError)):
            self.act("empty",self.read())
        self.assertEqual(self.rig.writes,[P8,("COM4",t.ALIGN)])
        r=self.restart()
        self.assertEqual(self.options(r),("empty",))
        self.act("empty",r)
        self.resolve()
        self.assertFalse(self.runner.record.marker.exists())

    def test_partial_acknowledged_empty_and_acknowledged_stop_allow_separate_home(self):
        self.route("p8_empty",self.incident())
        def stop(port,reg,value,frame):
            if reg==4:
                self.pump.update({3:80,4:0})
                self.cancel.set()
            return frame
        self.rig.after_write=stop
        with self.assertRaises(ValueError):
            self.act("empty",self.read())
        stopped=[P8,EMPTY,("COM4",t.STOP)]
        self.assertEqual(self.rig.writes,stopped)
        self.rig.after_write=lambda *args:args[-1]
        r=self.restart()
        self.assertEqual(self.options(r),("home",))
        with self.assertRaises(ValueError):
            self.act("home",r,home_understood=False)
        self.assertEqual(self.rig.writes,stopped)
        self.act("home",r)
        self.restart()
        self.resolve()
        self.assertFalse(self.runner.record.marker.exists())
        self.assertEqual(self.rig.writes,stopped+[HOME])
