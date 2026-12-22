"""Hard Return anomaly regressions. Temporary profiles and two in-memory RTU peers."""
from hashlib import sha256
import json
import unittest
from unittest.mock import Mock, patch

import modbus
import test_waste052 as w
import test_station060 as s
import test_pending060 as p
from desktop import recovery051 as home, session060, station060

MOVING = (286, 0, 2, 1)
ZERO = (0, 0, 2, 0)


def zh(text, english):
    return text


def en(text, english):
    return english


class Replay(unittest.TestCase):
    def fixture(self, cls=w.WasteRoute):
        t = cls()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.addCleanup(t.tearDown)
        t.pump.update({3:119, 4:120, 7:2, 8:0})
        t.valve.update({1:2, 2:2})
        return t

    def sequence(self, t, *samples, change=None):
        seen = []
        def replay(port, reg, _count):
            if port == "COM5" and reg == 27 and w.HOME in t.rig.writes:
                step = len(seen)
                sample = samples[min(step,len(samples)-1)]
                t.pump.update(dict(zip((3,4,7,8),sample)))
                seen.append(sample)
                if change:
                    change(step)
        t.rig.on_read = replay
        return seen

    def service(self, *samples, change=None, routed=False):
        t = self.fixture()
        r = t.incident(port=2, requestedTargetUl=120, requestedRateUlMin=120)
        if routed:
            t.route("p8_home",r)
            r = t.read()
        self.t = t
        seen = self.sequence(t,*samples,change=change)
        progress = []
        with self.assertRaises(ValueError) as cm:
            t.act("home",r,progress=progress.append)
        self.assertEqual(t.rig.writes, ([w.P8] if routed else [])+[w.HOME])
        self.assertTrue(home.pending(t.root))
        self.assertTrue(t.runner.snapshot()["recoveryRequired"])
        self.assertTrue(t.runner.record.marker.exists())
        self.assertTrue(all(0 <= n <= 250 for n in progress))
        e = t.runner.archive(t.run_id)["recoveryEvents"][-1]
        self.assertEqual(e["kind"],"service_unconfirmed")
        self.assertIsNone(e["stopReply"])
        self.assertTrue(e["acknowledged"])
        path = home._file(t.root,e["serviceId"],"result")
        d = json.loads(path.read_bytes())
        self.assertEqual(d["event"],"unconfirmed")
        self.assertEqual(d["homeAnomaly"],e["homeAnomaly"])
        self.assertTrue(d["homeAnomaly"]["reviewRequired"])
        self.assertIn(str(samples[0][0]),str(cm.exception))
        self.seen, self.progress, self.err, self.result, self.path = seen, progress, cm.exception, d, path
        return d["homeAnomaly"]

    def test_fixed_p2_two_zeros_retain_both_locks_and_need_new_operator_review(self):
        a = self.service(MOVING,ZERO,ZERO)
        self.assertIsInstance(self.err,home.HomeReviewRequired)
        self.assertEqual(self.seen,[MOVING,ZERO,ZERO])
        self.assertEqual(self.progress,[0,0])
        self.assertEqual((a["count"],a["outcome"],a["zeroSamples"]),(1,"zero_readback",2))
        self.assertEqual(a["first"]["positionRaw"],286)
        self.assertEqual(a["latest"]["motion"],0)
        t = self.t
        self.assertIn("連續兩次",home.pending_home_notice(t.root,zh))
        self.assertIn("286",home.pending_home_notice(t.root,en))
        r = t.restart()
        self.assertEqual(t.options(r),("resolve",))
        with self.assertRaises(ValueError):
            t.act("resolve",r,confirmed=False)
        self.assertTrue(home.pending(t.root))
        t.resolve()
        self.assertFalse(home.pending(t.root))
        self.assertEqual(home.pending_home_notice(t.root,zh),"")
        self.assertFalse(t.runner.snapshot()["recoveryRequired"])
        self.assertEqual(t.runner.archive(t.run_id)["archiveState"],"incomplete")
        self.assertEqual(t.rig.writes,[w.HOME])

    def test_p8_first_last_raw_and_monotonic_evidence_even_if_transient_repeats(self):
        a = self.service(MOVING,ZERO,(261,65535,2,1),ZERO,ZERO,routed=True)
        self.assertEqual(len(self.seen),5)
        self.assertEqual(a["count"],2)
        self.assertEqual(a["first"]["positionRaw"],286)
        self.assertEqual(a["last"]["positionRaw"],261)
        self.assertEqual(a["last"]["targetRaw"],65535)
        self.assertEqual(a["zeroSamples"],2)
        self.assertEqual(self.result["verifiedSamples"],2)
        self.assertEqual(self.t.options(self.t.restart()),("resolve",))
        self.assertEqual(self.t.rig.writes,[w.P8,w.HOME])

    def test_guided_reset_never_reaches_automatic_review_after_anomaly(self):
        t = self.fixture(p.PendingRecovery)
        t.incident(2)
        self.sequence(t,MOVING,ZERO,ZERO)
        review = Mock(return_value=True)
        with self.assertRaises(home.HomeReviewRequired):
            t.reset(t.inspect(),confirm_zero=review)
        review.assert_not_called()
        self.assertTrue(home.pending(t.root))
        self.assertTrue(t.runner.snapshot()["recoveryRequired"])
        self.assertFalse(t.inspect()["can_reset"])
        self.assertEqual(t.rig.writes,[w.P8,w.HOME])

    def test_stopped_out_of_range_raw_does_not_count_as_volume_or_confirmation(self):
        a = self.service(MOVING,(251,0,2,0),ZERO,ZERO)
        self.assertEqual(len(self.seen),2)
        self.assertEqual((a["count"],a["outcome"],a["zeroSamples"]),(2,"unverified",0))
        self.assertNotIn("positionUl",self.result["lastSample"])
        self.assertEqual(self.result["lastSample"]["positionRaw"],251)
        self.assertFalse(self.progress)

    def test_sentinel_positions_rejected_even_while_moving(self):
        for value in (0x7fff,0x8000,0xfffe,0xffff):
            with self.subTest(raw=value):
                a = self.service((value,0,2,1),ZERO,ZERO)
                self.assertEqual(len(self.seen),1)
                self.assertEqual(a["outcome"],"unverified")
                self.assertFalse(self.progress)

    def test_wrong_target_motion_and_speed_cannot_continue(self):
        for sample in ((286,120,2,1),(286,0,2,2),(286,0,65535,1),(24,19,2,1)):
            with self.subTest(sample=sample):
                a = self.service(MOVING,sample,ZERO,ZERO)
                self.assertEqual(len(self.seen),2)
                self.assertEqual(a["outcome"],"unverified")

    def test_changed_valve_identity_port_and_alarm_stop_review(self):
        for device,edit in (("valve",{1:3,2:3}),("valve",{30:259}),("valve",{31:7}),
                            ("pump",{30:259}),("pump",{31:5})):
            with self.subTest(device=device,edit=edit):
                def mutate(i):
                    if i == 1:
                        getattr(self.t,device).update(edit)
                a = self.service(MOVING,ZERO,ZERO,change=mutate)
                self.assertEqual(len(self.seen),2)
                self.assertEqual((a["outcome"],a["zeroSamples"]),("unverified",0))
                self.assertIn("286",home.pending_home_notice(self.t.root,zh))

    def test_adapter_change_blocks_before_next_read(self):
        def mutate(i):
            if i == 0:
                self.t.rig.ports[0]["location"]="moved"
        a = self.service(MOVING,ZERO,ZERO,change=mutate)
        self.assertEqual(len(self.seen),1)
        self.assertEqual(a["outcome"],"unverified")

    def test_no_new_deadline_for_excursion(self):
        now=[30.]
        def advance(i):
            if i == 1:
                now[0]+=home.HOME_WINDOW+1
        with patch.object(home,"monotonic",side_effect=lambda:now[0]):
            a=self.service(MOVING,ZERO,ZERO,change=advance)
        self.assertEqual(len(self.seen),2)
        self.assertEqual(a["outcome"],"unverified")
        self.assertIn("期限",self.result["detail"])

    def test_silent_sample_breaks_zero_sequence(self):
        t=self.fixture()
        r=t.incident(port=2)
        seen=self.sequence(t,MOVING,ZERO,ZERO,ZERO,ZERO)
        normal=t.rig.reply
        def silent(port,packet):
            response=normal(port,packet)
            if len(seen)==3 and port=="COM4" and packet==modbus.read_request(128,27,5):
                return b""
            return response
        with patch.object(t.rig,"reply",silent),self.assertRaises(home.HomeReviewRequired):
            t.act("home",r)
        self.assertEqual(len(seen),5)
        e=t.runner.archive(t.run_id)["recoveryEvents"][-1]
        self.assertEqual(e["pumpSilentReads"],1)
        self.assertEqual(e["homeAnomaly"]["zeroSamples"],2)
        self.assertEqual(t.rig.writes,[w.HOME])

    def test_no_echo_no_post_command_poll_or_review_credit(self):
        t=self.fixture()
        r=t.incident(port=2)
        seen=self.sequence(t,MOVING,ZERO,ZERO)
        t.rig.after_write=lambda *args:b""
        with self.assertRaises(ValueError):
            t.act("home",r)
        self.assertFalse(seen)
        self.assertEqual(t.rig.writes,[w.HOME])
        self.assertTrue(home.pending(t.root))
        self.assertEqual(home.pending_home_notice(t.root,zh),"")

    def test_position_outside_range_followed_by_missing_motion_never_loses_anomaly(self):
        t=self.fixture()
        r=t.incident(port=2)
        seen=self.sequence(t,MOVING,ZERO,ZERO)
        normal=t.rig.reply
        def silent(port,packet):
            response=normal(port,packet)
            if len(seen)==1 and port=="COM4" and packet==modbus.read_request(128,7,2):
                return b""
            return response
        with patch.object(t.rig,"reply",silent),self.assertRaisesRegex(ValueError,"未收到運動狀態"):
            t.act("home",r)
        self.assertEqual(seen,[MOVING])
        a=t.runner.archive(t.run_id)["recoveryEvents"][-1]["homeAnomaly"]
        self.assertIsNone(a["first"]["motion"])
        self.assertEqual(a["first"]["positionRaw"],286)
        self.assertEqual(a["outcome"],"unverified")
        self.assertTrue(home.pending(t.root))
        self.assertEqual(t.rig.writes,[w.HOME])

    def test_legacy_trace_bound_to_intent_crc_and_port_is_display_only(self):
        self.service((286,0,2,0))
        t=self.t
        legacy={k:self.result[k] for k in ("event","targetAcknowledged","trace","intentSHA256")}
        legacy["trace"][-1]=legacy["trace"][-1].split(" RX  ")[0]+" RX  "+modbus.frame(bytes.fromhex(
            "80 03 04 00 02 00 01")).hex(" ").upper()
        before=len(t.rig.frames)
        self.path.write_text(json.dumps(legacy))
        self.assertIn("286",home.pending_home_notice(t.root,zh))
        self.assertIn("unverified",home.pending_home_notice(t.root,en))
        for edit in (dict(intentSHA256="bad"),dict(targetAcknowledged=False),
                     dict(trace=legacy["trace"][:-1]+[legacy["trace"][-1]+" FF"]),
                     dict(trace=[v.replace("COM4","COM5") for v in legacy["trace"]])):
            self.path.write_text(json.dumps({**legacy,**edit}))
            self.assertEqual(home.pending_home_notice(t.root,zh),"")
        self.assertEqual(len(t.rig.frames),before)
        self.assertTrue(home.pending(t.root))

    def test_station_restart_requires_new_approval_and_stable_p8(self):
        t=self.fixture(s.Station)
        self.sequence(t,MOVING,ZERO,ZERO)
        with self.assertRaisesRegex(home.HomeReviewRequired,"286"):
            t.reset(t.read())
        self.assertTrue(station060.blocked(t.root))
        proof=next(t.root.glob("station060-*.home-monitor.json"))
        data=json.loads(proof.read_bytes())
        self.assertEqual(data["intentSHA256"],sha256((t.root/home.PENDING).read_bytes()).hexdigest())
        self.assertEqual(data["homeAnomaly"]["zeroSamples"],2)
        self.assertIn("286",home.pending_home_notice(t.root,en))
        r=t.restart()
        self.assertTrue(r["blocked"])
        self.assertFalse(r["can_reset"])
        with self.assertRaises(ValueError):
            station060.review_station(*t.args(),r,confirmed=False)
        self.assertTrue(home.pending(t.root))
        t.review(r)
        self.assertFalse(home.pending(t.root))
        self.assertTrue(proof.is_file())
        self.assertEqual(t.rig.writes,[w.P8,w.HOME])

    def test_station_failure_keeps_cause_in_english_and_pending(self):
        t=self.fixture(s.Station)
        self.sequence(t,MOVING,(286,0,2,0),ZERO)
        with self.assertRaisesRegex(ValueError,"Raw position 286.*motion 0"):
            station060.reset_station(*t.args()[:-1],"en",t.read(),confirmed=True)
        self.assertTrue(station060.blocked(t.root))
        self.assertIn("Lock retained",home.pending_home_notice(t.root,en))
        self.assertEqual(t.rig.writes,[w.P8,w.HOME])

    def test_station_postcheck_out_of_range_after_clean_samples_blocks_exit(self):
        t=self.fixture(s.Station)
        self.sequence(t,ZERO,ZERO,MOVING)
        with self.assertRaisesRegex(ValueError,"286.*最終核對"):
            t.reset(t.read())
        self.assertTrue(station060.blocked(t.root))
        self.assertIn("286",home.pending_home_notice(t.root,en))
        self.assertEqual(t.rig.writes,[w.P8,w.HOME])

    def test_station_save_failure_cannot_retire_latch(self):
        t=self.fixture(s.Station)
        self.sequence(t,MOVING,ZERO,ZERO)
        write=station060.write_new
        def fail(path,data):
            if path.name.endswith("home-monitor.json"):
                raise OSError("disk unavailable")
            return write(path,data)
        with patch.object(station060,"write_new",side_effect=fail),self.assertRaisesRegex(ValueError,"寫入失敗"):
            t.reset(t.read())
        self.assertTrue(station060.blocked(t.root))
        self.assertEqual(t.rig.writes,[w.P8,w.HOME])

    def test_session_dispatch_does_not_close_or_advance_on_home_excursion(self):
        # Real session worker and callbacks. Only the Tk widgets/event loop are replaced.
        for closing in (False, True):
            with self.subTest(closing=closing):
                t=self.fixture(s.Station)
                self.sequence(t,MOVING,ZERO,ZERO)
                a=session060.Session()
                a.path=t.root/"Desktop"/"workspace.json"
                a.runner,a.project,a.data,a.lang,a.wiring=t.runner,t.project,{},"zh","isolated"
                a.init060()
                a.T=zh
                a.busy=lambda:False
                a.pending=False
                a.io=lambda work,done:done(work())
                a.indicate=a.shell=a.refresh=Mock()
                a.error,a.finish_exit060,a._name060=Mock(),Mock(),Mock()
                a.test_log=[]
                r,_=session060._probe(t.args())
                with patch.object(session060,"Event",w.t.NoDelayEvent):
                    a._reset060(closing,None if closing else r)
                a.error.assert_called_once()
                self.assertIn("286",a.error.call_args.args[0])
                self.assertIn("唯讀核對",a.error.call_args.args[0])
                a.finish_exit060.assert_not_called()
                a._name060.assert_not_called()
                self.assertEqual(a.active,"gate")
                self.assertFalse(a.finished060)
                self.assertTrue(station060.blocked(t.root))
                self.assertEqual(t.rig.writes,[w.P8,w.HOME])
