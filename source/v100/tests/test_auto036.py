"""Offline protocol tests using the production runner, Modbus codec and file latches."""
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import executor
import hardware
import manual034
import modbus
from desktop.model import default_project
from test_manual034 import Rig


class FlowRig(Rig):
    """Two memory-backed ports. A write echo and physical progress are independent."""
    def __init__(self):
        super().__init__()
        self.words["COM5"].update({1: 8, 2: 8})
        self.filter = lambda port, reg, request, response: response

    def reply(self, port, frame):
        reg, val = int.from_bytes(frame[2:4], "big"), int.from_bytes(frame[4:6], "big")
        if port == "COM4" and frame[1] == 6:
            self.frames.append((port, frame))
            if modbus.write_request(128, reg, val) != frame or not (
                reg == 7 and val in (1, 2) or reg == 4 and 0 <= val <= 250 or reg == 8 and val == 0
            ):
                raise AssertionError("Unexpected pump command")
            self.words[port][reg] = val
            if reg == 4:
                self.words[port][3] = val
            response = frame
        else:
            response = super().reply(port, frame)
        return self.filter(port, reg, frame, response)


class LinkedFlow(unittest.TestCase):
    def setUp(self):
        self.rig = FlowRig()
        self.pump, self.valve = self.rig.words["COM4"], self.rig.words["COM5"]
        self.t = 0.
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(modbus, "_serial_factory", self.rig.open))
        self.enterContext(patch.object(hardware, "enumerate_ports", lambda: self.rig.ports))
        self.enterContext(patch.object(modbus, "time", SimpleNamespace(monotonic=lambda: self.t,
                                                                      sleep=lambda _: None)))
        self.project = default_project("en")
        self.project["steps"] = [self.project["steps"][0]]
        self.project["steps"][0].update(flowUlMin=60, volumeUl=4, transitionUl=1)
        self.cfg = self.project["hardware"]
        self.cfg["pump"]["port"], self.cfg["valve"]["port"] = "COM4", "COM5"
        self.cfg["usbPairing"] = manual034._bindings(self.cfg)
        self.check = manual034.Check((128, 4, 512, 256, 0), (128, 4, 1, 256, 0), 8, deepcopy(self.cfg["usbPairing"]))
        self.acks = dict(routing=True, primed=True, pulsed=True)
        self.runner = executor.Runner(storage=self.root, clock=lambda: self.t)
        self.runner.wait = self.advance

    def advance(self, seconds):
        self.t += seconds
        self.runner.check_cancel()

    def tearDown(self):
        self.assertTrue(all(w.closed for w in self.rig.wires))
        self.assertFalse(self.runner.thread and self.runner.thread.is_alive())

    def execute(self, *, authorize=True, state="completed"):
        self.runner.start(self.project, self.acks, x1_check=self.check if authorize else None)
        self.runner.thread.join(4)
        status = self.runner.snapshot()
        self.assertEqual(status["state"], state, status.get("error"))
        self.assertEqual(status["recoveryRequired"], self.runner.record.marker.exists())
        return status

    @property
    def commands(self):
        return [(port, int.from_bytes(f[2:4], "big"), int.from_bytes(f[4:6], "big"))
                for port, f in self.rig.writes]

    def test_x1_infusion_read_twice_before_each_stroke(self):
        status = self.execute()
        self.assertEqual(status["formalVolumeUl"], 4)
        self.assertEqual(status["displacedVolumeUl"], 1)
        self.assertEqual(self.commands, [
            ("COM5", 2, 2), ("COM4", 7, 2), ("COM4", 4, 5),
            ("COM5", 2, 1), ("COM4", 7, 1), ("COM4", 4, 0)])
        self.assertEqual(status["archiveState"], "complete")
        for idx, (port, packet) in enumerate(self.rig.frames):
            if port == "COM5" and packet[1] == 6:
                next_write = next(i for i in range(idx + 1, len(self.rig.frames)) if self.rig.frames[i][1][1] == 6)
                self.assertGreaterEqual(self.rig.frames[idx+1:next_write].count(("COM5", modbus.read_request(128, 1, 2))), 2)
        self.assertFalse(status["physicalStopConfirmed"])

    def test_type_eight_without_x1_confirmation(self):
        self.valve[29] = 8
        self.cfg.pop("usbPairing")
        self.execute(authorize=False)
        self.assertEqual(len(self.commands), 6)

    def test_unauthorized_type_one_cannot_be_enabled_from_project(self):
        self.cfg.update(allow_x1=True, x1_check={"position": 8}, confirmed=True)
        self.acks["allow_x1"] = True
        status = self.execute(authorize=False, state="fault")
        self.assertFalse(status["recoveryRequired"])
        self.assertEqual(self.commands, [])

    def test_wrong_profile_binding_p0_and_untyped_consent(self):
        for bad in [True, 1, {"confirmed": True}, replace(self.check, position=0),
                    replace(self.check, binding={}), replace(self.check, pump=(128, 4, 513, 256, 0)),
                    replace(self.check, valve=(128, 4, 1, 257, 0))]:
            with self.subTest(check=bad), self.assertRaises(executor.ExecutionError):
                self.runner.start(self.project, self.acks, x1_check=bad)
        for key, bad in [("pumpModel", "other"), ("valveModel", "other"), ("usbPairing", {})]:
            with self.subTest(key=key), patch.dict(self.cfg, {key: bad}), self.assertRaises(executor.ExecutionError):
                self.runner.start(self.project, self.acks, x1_check=self.check)
        self.assertEqual(self.rig.frames, [])

    def test_stale_valve_position(self):
        self.valve[1] = self.valve[2] = 7
        self.execute(state="fault")
        self.assertEqual(self.commands, [])

    def test_changed_version_on_real_reads(self):
        self.valve[30] += 1
        self.execute(state="fault")
        self.assertEqual(self.commands, [])

    def test_changed_usb_before_start(self):
        self.rig.ports[1]["location"] = "another"
        self.execute(state="fault")
        self.assertEqual(self.rig.frames, [])

    def test_busy_pump_blocks_selection(self):
        self.pump[8] = 1
        self.execute(state="fault")
        self.assertEqual(self.commands, [])

    def test_same_port_is_never_reselected(self):
        self.valve[1] = self.valve[2] = 2
        self.check = replace(self.check, position=2)
        self.execute()
        self.assertEqual(self.commands[0], ("COM4", 7, 2))

    def test_one_silent_identity_rechecks_without_write_retry(self):
        polls = []
        def simulate(port, reg, frame, response):
            if len(self.rig.writes) == 1 and port == "COM5" and frame[1] == 3:
                polls.append((round(self.t, 3), reg))
                if len(polls) == 1:
                    self.t += .75
                    return b""
            return response
        self.rig.filter = simulate
        status = self.execute()
        self.assertEqual([p[1] for p in polls[:5]], [27, 27, 1, 27, 1])
        self.assertAlmostEqual(polls[1][0] - polls[0][0], 1.)
        self.assertEqual(self.commands.count(("COM5", 2, 2)), 1)
        self.assertEqual(sum(e.get("kind") == "valve_read_retry" for e in status["events"]), 1)

    def test_silent_position_resets_match_counter(self):
        polls = []
        def simulate(port, reg, frame, response):
            if len(self.rig.writes) == 1 and port == "COM5" and frame[1] == 3:
                polls.append(reg)
                if len(polls) == 4:
                    return b""
            return response
        self.rig.filter = simulate
        self.execute()
        self.assertEqual(polls[:8], [27, 1] * 4)

    def test_silence_deadline_latches_without_any_pump_command(self):
        polls = []
        def simulate(port, reg, frame, response):
            if frame[1] == 6:
                self.echo = self.t
            elif self.rig.writes:
                polls.append(round(self.t - self.echo, 4))
                self.t += .75
                return b""
            return response
        self.rig.filter = simulate
        status = self.execute(state="fault")
        self.assertTrue(status["recoveryRequired"])
        self.assertEqual(polls, [i + .3 for i in range(8)])
        self.assertEqual(self.commands, [("COM5", 2, 2)])
        self.assertFalse(status["stopAttempted"])
        with self.assertRaises(executor.ExecutionError):
            self.runner.start(self.project, self.acks, x1_check=self.check)

    def test_deadline_between_identity_and_port(self):
        observed = []
        def simulate(port, reg, frame, response):
            if self.rig.writes and frame[1] == 3:
                observed.append(reg)
                self.t += 8.01
            return response
        self.rig.filter = simulate
        self.execute(state="fault")
        self.assertEqual(observed, [27])
        self.assertEqual(self.commands, [("COM5", 2, 2)])

    def test_partial_reply_never_treated_as_silence(self):
        def simulate(port, reg, frame, response):
            return response[:2] if self.rig.writes and frame[1] == 3 else response
        self.rig.filter = simulate
        status = self.execute(state="fault")
        self.assertFalse(any(e.get("kind") == "valve_read_retry" for e in status["events"]))
        self.assertEqual(self.commands, [("COM5", 2, 2)])

    def test_valve_crc_failure_forbids_pump(self):
        def simulate(port, reg, frame, response):
            if self.rig.writes and frame[1] == 3:
                return response[:-1] + bytes([response[-1] ^ 1])
            return response
        self.rig.filter = simulate
        status = self.execute(state="fault")
        self.assertIn("CRC", status["error"])
        self.assertEqual(self.commands, [("COM5", 2, 2)])

    def test_alarm_after_echo(self):
        def simulate(port, reg, frame, response):
            if frame[1] == 6:
                self.valve[31] = 0x4
            return response
        self.rig.filter = simulate
        status = self.execute(state="fault")
        self.assertEqual(status["faultDevice"], "valve")
        self.assertEqual(self.commands, [("COM5", 2, 2)])

    def test_unexpected_target_after_echo(self):
        def simulate(port, reg, frame, response):
            if frame[1] == 6:
                self.valve[2] = 7
            return response
        self.rig.filter = simulate
        status = self.execute(state="fault")
        self.assertEqual(status["faultDevice"], "valve")
        self.assertEqual(self.commands, [("COM5", 2, 2)])

    def test_missing_write_echo_then_verified_recovery_on_restart(self):
        self.rig.write_reply = lambda _: b""
        self.execute(state="fault")
        self.assertEqual(self.rig.frames[-1][1][1], 6)
        fresh = executor.Runner(storage=self.root)
        self.assertEqual(fresh.snapshot()["interruptedConnection"], executor.connection_details(self.cfg))
        with self.assertRaises(executor.ExecutionError):
            fresh.recover(self.cfg, "isolated", True)
        changed = deepcopy(self.cfg)
        changed["usbPairing"]["pump"]["location"] = "different"
        with self.assertRaises(executor.ExecutionError):
            fresh.recover(changed, "isolated", True, connection_confirmed=True, allow_x1=True)
        pending = self.root / executor.PUMP_PENDING
        pending.write_bytes(b"pending")
        with self.assertRaisesRegex(executor.ExecutionError, "pending pump"):
            fresh.recover(self.cfg, "isolated", True, allow_x1=True)
        pending.unlink()
        self.pump[8] = 1
        with self.assertRaises(executor.ExecutionError):
            fresh.recover(self.cfg, "isolated", True, allow_x1=True)
        self.pump[8] = 0
        self.valve[1] = self.valve[2] = 0
        self.assertFalse(fresh.recover(self.cfg, "isolated", True, allow_x1=True)["recoveryRequired"])
        self.assertFalse(fresh.record.marker.exists())
        self.assertEqual(self.commands, [("COM5", 2, 2)])

    def test_speed_not_applied_blocks_position(self):
        def simulate(port, reg, frame, response):
            if reg == 7 and frame[1] == 6:
                self.pump[7] = 50
            return response
        self.rig.filter = simulate
        status = self.execute(state="fault")
        self.assertTrue(status["stopAcknowledged"])
        self.assertEqual(self.commands, [("COM5", 2, 2), ("COM4", 7, 2), ("COM4", 8, 0)])

    def test_usb_removed_during_stroke_attempts_one_stop_on_original_pump(self):
        def simulate(port, reg, frame, response):
            if reg == 4 and frame[1] == 6:
                self.rig.ports.pop()
            return response
        self.rig.filter = simulate
        status = self.execute(state="fault")
        self.assertTrue(status["stopAcknowledged"])
        self.assertEqual(self.commands[-1], ("COM4", 8, 0))
        self.assertEqual(len(self.commands), 4)

    def test_cancellation_during_speed_command_and_missing_stop_reply(self):
        def simulate(port, reg, frame, response):
            if reg == 7 and frame[1] == 6:
                self.runner.stop()
            if reg == 8 and frame[1] == 6:
                return b""
            return response
        self.rig.filter = simulate
        status = self.execute(state="stopped")
        self.assertFalse(status["stopAcknowledged"])
        self.assertEqual(self.commands, [("COM5", 2, 2), ("COM4", 7, 2), ("COM4", 8, 0)])

    def test_position_echo_loss_never_replays_stroke(self):
        self.rig.filter = lambda p, reg, frame, response: b"" if reg == 4 and frame[1] == 6 else response
        status = self.execute(state="fault")
        self.assertTrue(status["recoveryRequired"])
        self.assertEqual(self.commands, [("COM5", 2, 2), ("COM4", 7, 2), ("COM4", 4, 5), ("COM4", 8, 0)])
        with self.assertRaises(executor.ExecutionError):
            self.runner.recover(self.cfg, "isolated", True, allow_x1=True)

    def test_recovery_after_restart_rejects_type_eight_even_on_original_adapters(self):
        self.rig.write_reply = lambda _: b""
        status = self.execute(state="fault")
        identities = self.runner.record.read_identities(status["runId"])
        self.assertEqual(identities, {"pump": list(self.check.pump), "valve": list(self.check.valve)})
        fresh = executor.Runner(storage=self.root)
        self.valve[29] = 8
        for allow in (False, True):
            with self.subTest(allow=allow), self.assertRaises(executor.ExecutionError):
                fresh.recover(self.cfg, "isolated", True, allow_x1=allow)
            self.assertTrue(fresh.record.marker.exists())
        self.assertEqual(self.commands, [("COM5", 2, 2)])

    def test_corrupt_or_malformed_snapshot_cannot_dismiss_latch(self):
        self.rig.write_reply = lambda _: b""
        run_id = self.execute(state="fault")["runId"]
        snap = self.runner.record.runs / (run_id + ".snapshot.json")
        digest = self.runner.record.runs / (run_id + ".snapshot.sha256")
        meta = json.loads(snap.read_bytes())
        meta["deviceIdentities"]["valve"] = [128, 4, True, 256, 0]
        snap.write_text(json.dumps(meta), encoding="utf-8")
        for mode in ("corrupt", "malformed"):
            if mode == "malformed":
                digest.write_text(hashlib.sha256(snap.read_bytes()).hexdigest(), encoding="ascii")
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                self.runner.record.read_identities(run_id)
            fresh = executor.Runner(storage=self.root)
            with self.assertRaises(executor.ExecutionError):
                fresh.recover(self.cfg, "isolated", True, allow_x1=True)
            self.assertTrue(fresh.record.marker.exists())
        self.assertEqual(self.commands, [("COM5", 2, 2)])

    def test_type_eight_legacy_snapshot_omits_x1_identity_record(self):
        self.valve[29] = 8
        self.rig.write_reply = lambda _: b""
        status = self.execute(authorize=False, state="fault")
        self.assertIsNone(self.runner.record.read_identities(status["runId"]))
        fresh = executor.Runner(storage=self.root)
        self.assertFalse(fresh.recover(self.cfg, "isolated", True)["recoveryRequired"])
        self.assertEqual(self.commands, [("COM5", 2, 2)])

    def test_interrupted_manual_pump_stroke_excludes_execution(self):
        (self.root / executor.PUMP_PENDING).write_bytes(b"pending")
        with self.assertRaisesRegex(executor.ExecutionError, "pending pump"):
            self.runner.start(self.project, self.acks, x1_check=self.check)
        self.assertFalse(self.rig.frames)

    def test_authorization_cannot_be_reused_after_an_entire_run(self):
        self.execute()
        self.valve[1] = self.valve[2] = 8
        before = list(self.rig.frames)
        with self.assertRaisesRegex(executor.ExecutionError, "X1"):
            self.runner.start(self.project, self.acks, x1_check=self.check)
        self.assertEqual(self.rig.frames, before)

    def test_speed_drift_during_motion_stops_without_valve_change(self):
        def simulate(port, reg, frame, response):
            if reg == 4 and frame[1] == 6:
                self.pump[7] = 50
            return response
        self.rig.filter = simulate
        status = self.execute(state="fault")
        self.assertEqual(status["faultDevice"], "pump")
        self.assertEqual(self.commands, [("COM5", 2, 2), ("COM4", 7, 2), ("COM4", 4, 5), ("COM4", 8, 0)])

    def test_motion_flag_must_clear_before_valve_turns(self):
        samples = []
        def simulate(port, reg, frame, response):
            if reg == 4 and frame[1] == 6 and self.pump[3] == 5:
                self.pump[8] = 1
            elif reg == 7 and frame[1] == 3 and self.pump[3] == 5:
                samples.append(self.pump[8])
                if len(samples) == 2:
                    self.pump[8] = 0
            if reg == 2 and frame[1] == 6 and frame[5] == 1:
                self.assertEqual(samples[:4], [1, 1, 0, 0])
            return response
        self.rig.filter = simulate
        self.execute()
        self.assertEqual(samples[:4], [1, 1, 0, 0])

    def test_valve_changed_after_speed_before_position(self):
        def simulate(port, reg, frame, response):
            if reg == 7 and frame[1] == 6:
                self.valve[1] = self.valve[2] = 8
            return response
        self.rig.filter = simulate
        status = self.execute(state="fault")
        self.assertEqual(status["faultDevice"], "valve")
        self.assertEqual(self.commands, [("COM5", 2, 2), ("COM4", 7, 2), ("COM4", 8, 0)])

    def test_no_write_when_cancelled_during_last_rtu_gap(self):
        driver = executor.SerialDriver(self.cfg, x1_check=self.check)
        driver.identify()
        # An immediately preceding FC03 valve-position read always leads to
        # the FC06 selection in this path. Cancel inside the final RTU gap.
        def interval(seconds):
            if self.rig.frames[-1] == ("COM5", modbus.read_request(128, 1, 2)):
                self.runner.cancel.set()
        modbus.time.sleep = interval
        with self.assertRaises(executor.Cancelled):
            driver.select(2, check_cancel=self.runner.check_cancel, expected=0, previous=8)
        self.assertTrue(self.runner.cancel.is_set())
        self.assertIsNone(driver.valve_echo)
        self.assertEqual(self.commands, [])

    def test_stale_pump_port_blocks_stop_on_wrong_device(self):
        def simulate(port, reg, frame, response):
            if reg == 4 and frame[1] == 6:
                self.rig.ports[0]["serial_number"] = "different-adapter"
                return b""
            return response
        self.rig.filter = simulate
        status = self.execute(state="fault")
        self.assertTrue(status["stopWritePrevented"])
        self.assertFalse(status["stopAcknowledged"])
        self.assertEqual(self.commands, [("COM5", 2, 2), ("COM4", 7, 2), ("COM4", 4, 5)])

    def test_type_eight_shared_bus_distinct_ids(self):
        self.cfg.pop("usbPairing")
        self.cfg["valve"].update(port="COM4", address=129)
        self.valve[29], self.valve[27] = 8, 129
        reply = self.rig.reply

        def shared(port, frame):
            self.assertEqual(port, "COM4")
            self.assertEqual(modbus.crc16(frame), 0)
            if frame[0] == 128:
                return reply("COM4", frame)
            self.assertEqual(frame[0], 129)
            answer = reply("COM5", modbus.frame(b"\x80" + frame[1:-2]))
            return modbus.frame(b"\x81" + answer[1:-2])

        self.rig.reply = shared
        self.execute(authorize=False)
        self.assertEqual(len(self.commands), 6)

    def test_x1_priming_split_and_waste_only(self):
        self.project["steps"] = [dict(id="prime", type="prime", sourcePort=7, wastePort=8,
                                      volumeUl=253, strokeUl=250, flowUlMin=120)]
        self.acks = dict(primeRouting=True, primeZero=True, primeWaste=True)
        status = self.execute()
        self.assertEqual(status["primeDischargedUl"], 253)
        self.assertEqual([v for _, reg, v in self.commands if reg == 2], [7, 8, 7, 8])
        self.assertEqual([v for _, reg, v in self.commands if reg == 4], [250, 0, 3, 0])

    def test_legacy_pulses_block_all_steps_until_explicit_rate_change(self):
        self.project["steps"][0].update(flowUlMin=30, pulseVolumeUl=2)
        self.project["steps"].append(dict(id="wash", type="wash", washPort=7, wastePort=8,
                                          volumeUl=4, cycles=1, flowUlMin=120, aspirateFlowUlMin=60))
        with self.assertRaisesRegex(ValueError, "60.*120"):
            self.execute()
        self.assertFalse(self.rig.frames)
        self.assertEqual(self.project["steps"][0]["flowUlMin"],30)
        self.project["steps"][0]["flowUlMin"]=60
        self.execute()
        self.assertEqual([v for _, reg, v in self.commands if reg == 2], [2, 1, 7, 8])
        self.assertEqual([v for _, reg, v in self.commands if reg == 4], [5, 0, 4, 0])


if __name__ == "__main__":
    unittest.main()
