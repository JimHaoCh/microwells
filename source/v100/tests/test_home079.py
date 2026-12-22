"""Real runner and service, temporary storage and an isolated RTU simulation."""
from unittest import TestCase
from unittest.mock import patch
import json
import executor, modbus, service_guard, p8home079
from desktop import VERSION, rc_recover as rc, recovery051 as service, quick070
from test_manual034 import NoDelayEvent
import test_loop073 as loops
import test_settled067 as plan


HOME = bytes.fromhex("80 06 00 04 FF FF D7 AA")


class Optical079(TestCase):
    def setUp(self):
        f = self.case = loops.PerDispense()
        self.addCleanup(f.doCleanups)
        f.setUp()
        t = self.t = f.t
        t.root = t.root / 'MicrowellFlow'
        t.runner = executor.Runner(storage=t.root,app_version=VERSION,clock=lambda:t.t)
        t.runner.wait = t.advance
        t.acks['autoP8Home'] = True
        self.service_path = t.root / service_guard.PENDING
        self.echo, self.seen, self.read = HOME, [], 0
        self.pre = self.after = lambda *args: None
        self.on_send = lambda: None
        self.waiting = False
        self.transitions = set()
        write = t.rig.reply
        def reply(port, tx):
            if port == 'COM4' and tx == HOME:
                t.rig.frames.append((port,tx))
                row = json.loads(self.service_path.read_bytes())
                self.assertTrue(t.runner.record.marker.exists() and t.runner.status['autoP8Homing'])
                self.assertTrue(t.runner.status['autoP8HomeUnconfirmed'])
                self.assertEqual(row['strokeIndex'],f.number*2)
                self.assertEqual(row['runId'],t.runner.status['runId'])
                self.assertEqual(row['recoveryMode'],'auto_p8_079')
                self.assertFalse(row['physicalStopConfirmed'])
                self.assertEqual(tuple(t.pump[k] for k in (3,4,8,31)),(26844,0,0,0))
                self.assertEqual(tuple(t.valve[k] for k in (1,2,31)),(8,8,0))
                self.assertNotIn(f.number,self.seen)
                self.seen.append(f.number)
                t.pump.update({3:0,4:0,8:0})
                self.waiting = False
                self.on_send()
                return self.echo
            out = write(port,tx)
            if port=='COM4' and tx==modbus.write_request(128,8,0):
                f.active = False
                self.read = 0
                self.waiting = True
                t.pump.update({3:26844,4:0,8:0})
            return out
        def read(port, reg, count):
            f.on_read(port,reg,count)
            if port=='COM4' and reg==3:
                if self.waiting:
                    self.read += 1
                    self.pre(self.read)
                elif self.seen:
                    self.after()
        def inject(n,i):
            if n not in self.transitions:
                t.pump.update({3:26844,4:0,8:0})
        f.inject = inject
        t.rig.reply, t.rig.on_read = reply, read

    def run_case(self, script=(2,), steps=None, terminal="completed"):
        t = self.t
        self.case.script = script
        t.project["steps"] = steps or [plan.wash(100,len(script))]
        s = t.execute(state=terminal)
        self.assertEqual(t.runner.record.marker.exists(),terminal!="completed")
        self.log=t.runner.archive(s["runId"])
        self.events=self.log["events"]
        self.assertEqual(sum(p=="COM4" and r==4 and v==65535 for p,r,v in t.commands),len(self.seen))
        return s

    def test_scoped_wash_conditioning_and_normal_delivery(self):
        s = self.run_case([2,1,0,2,0],[plan.wash(100,3),plan.infusion(condition=40,cycles=1)])
        self.assertEqual(self.seen,[1,2,4])
        self.assertEqual(self.case.stops,self.seen)
        self.assertEqual(s["autoP8HomeCount"],3)
        self.assertEqual(s["zeroReviewCounts"],{"level1":0,"level2":3})
        self.assertEqual(s["formalVolumeUl"],100)
        self.assertFalse(s['autoP8Homing'] or s['autoP8HomeUnconfirmed'])
        self.assertFalse(self.service_path.exists())
        self.assertEqual(len(list(self.t.root.glob('recovery051-*.reviewed.json'))),3)
        self.assertEqual([v for p,r,v in self.t.commands if p=="COM4" and r==4],
                         [100,0,65535,100,0,65535,100,0,40,0,65535,120,0])
        audit=[e for e in self.events if e.get('kind')=='automatic_p8_home']
        self.assertEqual([e["strokeIndex"] for e in audit],[2,4,8])
        self.assertEqual([e["phase"] for e in audit],["wash","wash","conditioning"])
        for event in audit:
            self.assertFalse(event["volumeConfirmed"])
            self.assertTrue(event["verified"])
            self.assertEqual(event["after"]["samples"],3)
            self.assertEqual(len(event['before']),4)
            self.assertEqual(event['command']['reply'],'echo')
        self.assertNotIn("autoP8Home",self.log["projectSnapshot"])

    def test_first_level_then_stationary_escalation(self):
        self.transitions.add(1)
        s=self.run_case([1,1,1])
        self.assertEqual(s["zeroReviewCounts"],{"level1":1,"level2":2})
        self.assertEqual(self.seen,[2,3])
        self.assertEqual(self.case.stops,[2,3])

    def test_p1_after_success_is_not_authorized(self):
        s=self.run_case([2,2],[plan.wash(80),plan.infusion()],terminal="fault")
        self.assertEqual(s["interruptedPort"],1)
        self.assertEqual(self.seen,[1])
        self.assertEqual(s["autoP8HomeCount"],1)
        self.assertEqual(self.t.commands[-1],("COM4",8,0))
        self.assertEqual(self.t.valve[1],1)

    def test_unknown_echo_creates_readonly_review_across_restart(self):
        self.echo=b''
        s=self.run_case(terminal='fault')
        self.assertTrue(s['autoP8HomeUnconfirmed'] and self.service_path.exists())
        self.assertFalse(s.get('autoP8HomeCount'))
        self.assertEqual(self.seen,[1])
        t=self.t
        writes=list(t.commands)
        runner=executor.Runner(storage=t.root,app_version=VERSION)
        snap=runner.snapshot()
        self.assertTrue(snap["autoP8HomeUnconfirmed"])
        self.assertEqual(quick070.level(snap),quick070.HOLD)
        with self.assertRaises(executor.ExecutionError):
            runner.start(t.project,t.acks,x1_check=t.check)
        args=(t.cfg,'isolated',t.root,runner,NoDelayEvent(),'en')
        r=rc.inspect(*args)
        self.assertEqual(service.options(t.cfg,'isolated',t.root,r),('resolve',))
        service.perform(*args,r,action='resolve',confirmed=True,primed=True,zero_known=True,
                        allow_x1=True,waste_port=8)
        self.assertFalse(self.service_path.exists() or runner.record.marker.exists())
        self.assertEqual(runner.snapshot()['state'],'idle')
        self.assertEqual(writes,list(t.commands))

    def test_power_loss_no_terminal_summary_only_manual_review(self):
        self.echo=b''
        s=self.run_case(terminal='fault')
        t=self.t
        log=t.runner.record.runs / (s['runId']+'.jsonl')
        lines=log.read_bytes().splitlines(keepends=True)
        end=next(i for i,row in enumerate(lines)
                 if json.loads(row).get('kind')=='automatic_p8_home_intent')
        log.write_bytes(b''.join(lines[:end+1]))
        log.with_suffix('.progress.json').unlink(missing_ok=True)
        writes=list(t.commands)
        runner=executor.Runner(storage=t.root,app_version=VERSION)
        snap=runner.snapshot()
        self.assertTrue(snap.get('autoP8HomeUnconfirmed'))
        self.assertTrue(snap['recoveryRequired'])
        self.assertFalse(snap.get('stopAcknowledged') or snap.get('physicalStopConfirmed'))
        args=(t.cfg,'isolated',t.root,runner,NoDelayEvent(),'en')
        r=rc.inspect(*args)
        self.assertEqual(service.options(t.cfg,'isolated',t.root,r),('resolve',))
        service.perform(*args,r,action='resolve',confirmed=True,primed=True,zero_known=True,
                        allow_x1=True,waste_port=8)
        self.assertEqual(runner.snapshot()['state'],'idle')
        self.assertEqual(writes,list(t.commands))

    def test_changed_event_journal_after_commit_blocks_write(self):
        orig=p8home079.AutomaticP8.commit
        def change(auto,*args):
            orig(auto,*args)
            record=auto.record
            name=record.runs / (record.run_id+'.jsonl')
            with name.open('r+b') as file:
                file.write(b'!')
        self.case.script=[2]
        self.t.project['steps']=[plan.wash(100)]
        with patch.object(p8home079.AutomaticP8,'commit',change):
            self.t.execute(state="fault")
        self.assertEqual(self.t.commands[-1],('COM4',8,0))
        self.assertTrue(self.service_path.exists())
        self.assertFalse(self.seen)

    def test_no_checkbox_even_when_present_in_imported_settings(self):
        self.t.acks.pop('autoP8Home')
        self.t.project['autoP8Home']=True
        s=self.run_case(terminal='fault')
        self.assertFalse(self.seen or self.service_path.exists())
        self.assertTrue(s['level2Blocked'])

    def test_string_is_not_consent(self):
        self.t.acks["autoP8Home"]="true"
        self.run_case(terminal="fault")
        self.assertFalse(self.seen or self.service_path.exists())

    def test_recovered_during_fresh_probes(self):
        def change(i):
            if i==3:
                self.t.pump[3]=0
        self.pre=change
        s=self.run_case()
        self.assertFalse(self.seen or self.service_path.exists())
        self.assertEqual(s['zeroReviewCounts']['level2'],1)

    def test_recovered_after_intent_before_write(self):
        def change(i):
            if self.service_path.exists():
                self.t.pump[3]=0
        self.pre=change
        self.run_case()
        self.assertFalse(self.seen or self.service_path.exists())
        self.assertEqual(len(list(self.t.root.glob('recovery051-*.not-sent.json'))),1)
        self.assertTrue(any(e.get("kind")=="automatic_p8_home_skipped" for e in self.events))

    def test_no_home_on_damaged_snapshot(self):
        def change(i):
            if i==1:
                r=self.t.runner.record
                (r.runs/(r.run_id+".snapshot.json")).write_bytes(b'{}')
        self.pre=change
        self.case.script=[2]
        self.t.project["steps"]=[plan.wash(100)]
        self.t.execute(state="fault")
        self.assertFalse(self.seen or self.service_path.exists())

    def test_guard_veto_after_intent(self):
        def change(i):
            if self.service_path.exists():
                self.t.valve[31]=1
                (self.t.root/'manual070.epoch').write_bytes(b'x'*32)
        self.pre=change
        s=self.run_case(terminal="fault")
        self.assertFalse(self.seen)
        self.assertTrue(s['autoP8HomeUnconfirmed'] and self.service_path.exists())

    def test_alarm_on_last_full_check(self):
        def change(i):
            if i==4:
                self.t.pump[31]=1
        self.pre=change
        self.run_case(terminal="fault")
        self.assertFalse(self.seen)

    def test_no_motion_if_journal_io_failure(self):
        orig=p8home079.write_new
        def fail(path,data):
            if path==self.service_path:
                raise OSError('full')
            orig(path,data)
        with patch.object(p8home079,'write_new',side_effect=fail):
            self.run_case(terminal='fault')
        self.assertFalse(self.seen)

    def test_post_return_silent_position_never_retries(self):
        base=self.t.rig.reply
        def lose(port,frame):
            data=base(port,frame)
            if self.seen and port=='COM4' and frame==modbus.read_request(128,3,2):
                return b''
            return data
        self.t.rig.reply=lose
        s=self.run_case(terminal='fault')
        self.assertTrue(s['autoP8HomeUnconfirmed'])
        self.assertEqual(self.seen,[1])
        self.assertEqual(self.t.commands[-1],('COM4',4,65535))

    def test_cancel_while_optical_return_cannot_start_new_action(self):
        self.on_send=self.t.runner.stop
        s=self.run_case(terminal="stopped")
        self.assertEqual(self.seen,[1])
        self.assertTrue(self.service_path.exists())
        self.assertTrue(s['autoP8HomeUnconfirmed'])
        self.assertEqual(self.t.commands[-1],("COM4",4,65535))
