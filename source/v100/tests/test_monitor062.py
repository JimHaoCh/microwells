"""Read-only interpretation of live and archived stroke evidence. No Tk root or serial I/O."""
from copy import deepcopy
from unittest import TestCase

from desktop import monitor


def zh(a, b):
    return a


def en(a, b):
    return b


def snapshot(reason, *, live=False):
    item = dict(stepId="fill", strokeIndex=3, port=2, targetUl=120, positionUl=119, motion=1,
                reason=reason, elapsedMs=219.5, budgetMs=750)
    s = dict(stepId="fill", strokeIndex=3, requestedTargetUl=120, valvePort=2,
             pumpPositionUl=119, pumpTargetUl=120, pumpMotion=1, pumpEndpointCheck=item)
    if live:
        s.update(state="running", motion="aspirate", motionPort=2, pumpVerification="rechecking")
    else:
        s.update(state="fault", interruptedMotion="aspirate", interruptedPort=2, faultDevice="pump",
                 stopAttempted=True, stopAcknowledged=True, recoveryRequired=True,
                 faultTransaction=dict(function=3, register=27, count=5, errorClass="NoResponse"))
    return s


class EndpointDisplay(TestCase):
    def test_read_only_progress_and_second_sample(self):
        s = snapshot("rechecking", live=True)
        self.assertIn("唯讀", monitor._phase(zh, s))
        self.assertIn("without resending", monitor._phase(en, s))
        self.assertEqual(monitor._next(zh, s, {}, False, False, False, "", {})[0], "stop")
        s["pumpEndpointCheck"].update(reason="readback", positionUl=120, motion=0)
        s.update(pumpPositionUl=120, pumpMotion=0, pumpVerification="confirming", matchingPumpSamples=1)
        self.assertIn("兩次", monitor._phase(zh, s))
        self.assertIn("Two stopped readings at target", monitor._phase(en, s))
        self.assertNotIn("verified", monitor._phase(en, s))
        s["pumpEndpointCheck"]["reason"] = "verified_after_retry"
        self.assertNotIn("verified", monitor._phase(en, s))
        s.update(pumpVerification="verified")
        self.assertEqual(monitor._endpoint_reason(s), "")
        s.update(matchingPumpSamples=2)
        self.assertIn("本段", monitor._phase(zh, s))
        self.assertIn("This stroke verified", monitor._phase(en, s))
        self.assertNotIn("completed", monitor._phase(en, s))

    def test_recent_pump_read_missed_not_equated_to_stalled(self):
        for reason in (None, "recheck_unavailable", "recheck_failed"):
            s = snapshot(reason)
            if not reason:
                del s["pumpEndpointCheck"]  # Earlier archive
            before = deepcopy(s)
            issue, detail = monitor._fault_text(zh, s, "zh", {})
            self.assertIn("識別與警報", issue)
            self.assertIn("119 µL", detail)
            self.assertIn("120 µL", detail)
            self.assertIn("當時運動中", detail)
            self.assertIn("實際液量未知", detail)
            self.assertIn("STOP 已回覆", detail)
            self.assertIn("停機未核實", detail)
            self.assertIn("請勿依差值補液", detail)
            self.assertNotIn("到位逾時", issue)
            self.assertEqual("未重查" in detail, reason == "recheck_unavailable")
            self.assertEqual("嘗試唯讀重查" in detail, reason == "recheck_failed")
            heading, body = monitor._fault_text(en, s, "en", {})
            self.assertIn("identity and alarm", heading)
            self.assertIn("Actual volume unknown", body)
            self.assertEqual("No recheck" in body, reason == "recheck_unavailable")
            self.assertEqual("recheck attempted" in body, reason == "recheck_failed")
            self.assertEqual(monitor._next(zh, s, {}, True, False, False, "", {}),
                             ("recovery", "核對柱泵狀態"))
            self.assertEqual(before, s)

    def test_timeout_and_reported_stop_are_distinct(self):
        s = snapshot("position_timeout")
        del s["faultTransaction"]
        self.assertIn("未能核實到位", monitor._fault_text(zh, s, "zh", {})[0])
        s["pumpEndpointCheck"].update(reason="stalled_short", motion=0)
        self.assertNotIn("距目標", monitor._fault_text(zh, s, "zh", {})[0])  # contradictory motion
        s["pumpMotion"] = 0
        heading, body = monitor._fault_text(zh, s, "zh", {})
        self.assertIn("距目標仍差 1 µL", heading)
        self.assertIn("停機未核實", body)
        self.assertNotIn("運動中", body)
        self.assertIn("1 µL from target", monitor._fault_text(en, s, "en", {})[0])
        s.update(interruptedMotion="dispense", pumpPositionUl=1, pumpTargetUl=0, requestedTargetUl=0)
        s["pumpEndpointCheck"].update(positionUl=1, targetUl=0)
        self.assertIn("距目標仍差 1 µL", monitor._fault_text(zh, s, "zh", {})[0])

    def test_prior_cycle_and_wrong_route_evidence_suppressed(self):
        for key, wrong in (("stepId", "other"), ("port", 7), ("targetUl", 0), ("strokeIndex", 1),
                           ("strokeIndex", None), ("reason", ["recheck_failed"])):
            with self.subTest(key=key):
                s = snapshot("recheck_failed")
                s["pumpEndpointCheck"][key] = wrong
                self.assertEqual(monitor._endpoint_reason(s), "")
                self.assertNotIn("重查", monitor._fault_text(zh, s, "zh", {})[1])
        s = snapshot("verified_after_retry", live=True)
        s.update(pumpVerification="verified", strokeIndex=5)
        self.assertNotIn("重查", monitor._phase(zh, s))

    def test_later_fault_and_cancellation_never_claim_success(self):
        for state in ("fault", "interrupted", "stopped", "stopping", "idle", "completed"):
            s = snapshot("verified_after_retry")
            s["state"] = state
            self.assertEqual(monitor._endpoint_reason(s), "")
            self.assertNotIn("本段到位", " ".join(monitor._fault_text(zh, s, "zh", {})))
        s = snapshot("recheck_failed")
        s.update(state="stopped", error="Stopped by the user.")
        self.assertEqual(monitor._endpoint_reason(s), "")

    def test_home_valve_and_write_issues_keep_priority(self):
        s = snapshot("recheck_failed")
        service = dict(action="home", kind="service_unconfirmed", valvePort=2)
        title, body = monitor._fault_text(zh, s, "zh", service)
        self.assertIn("復位結果", title)
        self.assertNotIn("119", body)
        self.assertNotIn("重查", body)
        s.update(faultDevice="valve")
        self.assertEqual(monitor._endpoint_reason(s), "")
        self.assertIn("切換閥", monitor._fault_text(zh, s, "zh", {})[0])
        self.assertEqual(monitor._next(zh, s, {}, True, False, False, "", {})[1], "核對閥位")
        s.update(faultDevice="pump", faultTransaction=dict(function=6, register=4))
        heading, detail = monitor._fault_text(zh, s, "zh", {})
        self.assertIn("請勿重送", heading)
        self.assertNotIn("重查", detail)
