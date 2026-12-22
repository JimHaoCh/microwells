"""Recovery 0.6.1. Recorded Tcl interaction and memory RTU. No real devices."""
import json
import unittest
from unittest.mock import patch

import modbus
import test_ui051 as ui
import test_waste052 as frames
from desktop import recovery051 as svc, resume060


class RecoveryMenus(unittest.TestCase):
    fixture = frames.WasteRoute
    setUp = ui.RecoveryIntegration.setUp
    prepare = ui.RecoveryIntegration.prepare
    click = ui.RecoveryIntegration.click
    consent = ui.RecoveryControls.consent

    def incident(self):
        self.t.pump.update({3:119, 4:120, 7:2})
        return self.t.incident(port=2, requestedTargetUl=120, requestedRateUlMin=120)

    def test_manual_p2_cannot_select_fixed_motion_until_entering_service(self):
        self.incident()
        p = self.prepare()
        self.assertEqual(tuple(p.selectors), ("p8_empty", "p8_home"))
        self.assertIn("固定 P2", p.maintenance["text"])
        self.assertEqual(p.selectors["p8_home"]["style"], "Primary.TButton")
        for key in ("align", "home"):
            p._choose(key, p.reading)
            self.assertFalse(p.action)
            self.assertFalse(p.arm())
            p.submit(key)
        self.assertFalse(self.t.rig.writes)
        self.assertFalse(self.confirm.called)
        p.maintenance.invoke()
        self.assertEqual(set(p.selectors), {"align", "home"})
        p.selectors["home"].invoke()
        self.assertIn("不切至 P8", self.w.labels())
        self.assertEqual(len(p.consents), 1)
        self.consent(p)
        # Even checking the physical conditions alone cannot bypass Yes.
        p._run("home")
        self.assertFalse(self.t.rig.writes)
        self.confirm.return_value = False
        p.submit_button.invoke()
        self.assertIn("無法中斷", self.confirm.call_args.args[1])
        self.assertIn("P2", self.confirm.call_args.args[1])
        self.assertFalse(p.arm())
        p.recheck()
        self.assertEqual(tuple(p.selectors), ("p8_empty", "p8_home"))
        self.assertFalse(p.consents)
        self.assertFalse(self.t.rig.writes)

    def test_two_stages_one_consent_each_declining_pump_writes_nothing_else(self):
        self.incident()
        p = self.prepare()
        p.selectors["p8_home"].invoke()
        self.assertEqual(len(p.consents),1)
        self.assertIn("切換途中", self.w.labels())
        self.consent(p)
        p.submit_button.invoke()
        self.assertEqual(self.t.rig.writes,[frames.P8])
        self.assertFalse(p.consents)
        p.selectors["home"].invoke()
        self.assertEqual(len(p.consents),1)
        self.assertIn("已現場核實閥停在 P8", self.w.labels())
        self.consent(p)
        self.confirm.return_value = False
        p.submit_button.invoke()
        self.assertFalse(p.arm())
        self.assertEqual(self.t.rig.writes,[frames.P8])
        self.confirm.return_value = True
        self.consent(p)
        p.submit_button.invoke()
        self.assertEqual(self.t.rig.writes,[frames.P8,frames.HOME])
        self.assertEqual(p.choices,("resolve",))
        self.assertEqual(len(p.consents),1)
        self.click("resolve")
        self.assertEqual(self.t.rig.writes,[frames.P8,frames.HOME])
        self.assertFalse(svc.pending(self.t.root))
        self.assertFalse(self.w.errors)

    def test_unconfirmed_fixed_p2_home_reopens_with_read_only_check_only(self):
        t = self.t
        incident = self.incident()
        def no_ack(*args):
            t.pump.update({3:119,4:120})
            return b""
        t.rig.after_write = no_ack
        with self.assertRaises(ValueError):
            t.act("home",incident)
        self.assertEqual(t.rig.writes,[frames.HOME])
        self.assertEqual(svc.pending_home_port(t.root),2)
        t.rig.frames.clear()
        t.restart()
        p = self.prepare()
        self.assertIn("唯讀",p.retry["text"])
        self.assertIn("上次 P2 強制復位",self.w.labels())
        self.assertFalse(p.choices)
        self.assertIsNone(p.maintenance)
        self.assertFalse(p.consents)
        p.submit("home")
        p.retry.invoke()
        self.assertFalse(t.rig.writes)
        self.assertTrue(svc.pending(t.root))
        t.pump.update({3:0,4:0})
        p.retry.invoke()
        self.assertEqual(p.choices,("resolve",))
        self.assertFalse(p.arm())
        self.click("resolve")
        self.assertFalse(t.rig.writes)
        self.assertIsNone(svc.pending_home_port(t.root))


class RecoveryTrace(unittest.TestCase):
    def setUp(self):
        self.t = t = frames.WasteRoute()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.addCleanup(t.tearDown)
        t.route("p8_home", t.incident(port=2))
        self.addCleanup(t.runner.shutdown)
        self.before = t.read()

    def fault(self, device, register, n, mutate):
        t = self.t
        original = t.rig.reply
        matches = []
        def hook(port, request):
            reply = original(port, request)
            if (port == device and request == modbus.read_request(128, register, 5)
                    and frames.HOME in t.rig.writes):
                matches.append(reply)
                if len(matches) == n:
                    return mutate(reply)
            return reply
        self.enterContext(patch.object(t.rig, "reply", hook))
        return matches

    def exported(self, kind):
        t = self.t
        archive = json.loads(json.dumps(t.runner.archive(t.run_id)))
        self.assertFalse(archive.get("recoveryEventsDamaged"))
        self.assertEqual(archive["archiveState"], "incomplete")
        self.assertEqual(t.rig.writes,[frames.P8,frames.HOME])
        self.assertTrue(svc.pending(t.root))
        self.assertFalse(resume060.preview(t.runner,t.project,"isolated")["eligible"])
        entry = archive["recoveryEvents"][-1]
        self.assertEqual(entry["kind"],kind)
        result = json.loads(svc._file(t.root,entry["serviceId"],"result").read_bytes())
        self.assertEqual(result["samples"],entry["verifiedSamples"])
        self.assertEqual(result["lastTransaction"],entry["lastTransaction"])
        return entry

    def test_second_read_corrupt_keeps_first_and_includes_evidence_in_archive(self):
        calls = self.fault("COM4",27,2,lambda b:b[:-1]+bytes([b[-1] ^ 1]))
        with self.assertRaises(ValueError):
            self.t.act("home",self.before)
        self.assertEqual(len(calls),2)
        event = self.exported("service_unconfirmed")
        self.assertTrue(event["acknowledged"])
        self.assertEqual(event["samplesRead"],1)
        self.assertEqual(event["verifiedSamples"],1)
        self.assertEqual(event["lastSample"]["positionUl"],0)
        self.assertEqual(event["lastTransaction"]["device"],"pump")
        self.assertEqual(event["lastTransaction"]["register"],27)
        self.assertEqual(event["errorClass"],"ProtocolError")
        self.assertIn("CRC",event["detail"])
        self.assertIn("COM4 RX",event["trace"][-1])
        self.assertLessEqual(len(event["trace"]),20)
        self.assertEqual(self.t.options(self.t.read()),("resolve",))

    def test_valve_silence_fails_even_when_pump_acknowledged(self):
        calls = self.fault("COM5",27,1,lambda b:b"")
        with self.assertRaises(ValueError):
            self.t.act("home",self.before)
        self.assertEqual(len(calls),1)
        event = self.exported("service_unconfirmed")
        self.assertEqual(event["lastTransaction"]["device"],"valve")
        self.assertEqual(event["errorClass"],"NoResponse")
        self.assertEqual(event["samplesRead"],0)
        self.assertEqual(event["pumpSilentReads"],0)

    def test_pump_silence_resets_consecutive_samples_but_retains_history(self):
        calls = self.fault("COM4",27,2,lambda b:b"")
        self.t.act("home",self.before)
        self.assertEqual(len(calls),4)
        event = self.exported("service_readback")
        self.assertEqual(event["pumpSilentReads"],1)
        self.assertEqual(event["samplesRead"],3)
        self.assertEqual(event["matchingSamples"],3)
        self.assertEqual(event["verifiedSamples"],2)
        self.assertNotIn("trace",event)

    def test_partial_pump_response_is_not_silence(self):
        calls = self.fault("COM4",27,1,lambda b:b[:2])
        with self.assertRaises(ValueError):
            self.t.act("home",self.before)
        self.assertEqual(len(calls),1)
        event = self.exported("service_unconfirmed")
        self.assertEqual(event["lastTransaction"]["device"],"pump")
        self.assertEqual(event["errorClass"],"ModbusError")
        self.assertEqual(event["pumpSilentReads"],0)
        self.assertEqual(event["verifiedSamples"],0)
