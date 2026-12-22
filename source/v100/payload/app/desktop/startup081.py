"""One cold-start review of a sealed final dispense. Never issue a device write.

The first three rounds ARE the ordinary guided inspection. A matching
zero extends it to six under the same two open ports and workspace lock.
The archive stays interrupted, with no operator/physical claims.
"""
from dataclasses import dataclass
from pathlib import Path
import executor
import manual034
import outcome080
from power_guard import PowerGuard
from desktop.resume060 import _same
from desktop import (VERSION, guidance077, progress070, quick070, rc_recover as rc,
                     rc_steps, recovery051 as svc, severe074 as severe)

MODE = 'startup-readonly-6'


@dataclass(frozen=True)
class Released:
    message: str
    report: str


def _boundary(runner, project, state):
    rid, record = state['runId'], runner.record
    if (state.get('restarted') is not True or not guidance077.candidate(state)
            or not quick070.pending_archive(record, rid) or not rc_steps.mapped(project)):
        return None
    view = progress070.inspect(record, rid)
    s, original = view['summary'], view['original']
    if (view['appVersion'] not in ('0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0') or not progress070.valid_epoch(record, view)
            or view['first'].get('x1Verified') is not True
            or view['pending'] != len(view['rows']) - 1
            or view['completed'] != len(original['steps']) - 1
            or not rc_steps.mapped(original)
            or sorted((r['id'],r['role']) for r in project['ports']) !=
               sorted((r['id'],r['role']) for r in original['ports'])
            or s.get('scheduleOutcome') != outcome080.ENDED
            or outcome080.classify(original,s) != outcome080.ENDED
            or any(state.get(k) != s.get(k) for k in
                   ('stepId','strokeIndex','valvePort','interruptedPort','postStopReadback'))):
        return None
    return view


class _Six(severe._Probe):
    def __init__(self, lang, power, view, current):
        super().__init__(lang)
        self.power, self.view, self.current = power, view, current
        self.port = view['summary']['interruptedPort']
        self.speed = int(view['summary']['requestedRateUlMin'] / 60)

    def guard(self, cancel):
        manual034._wait(cancel,self.report.tr)
        self.power.check()
        severe._check(self.current() and not self.report.sent,self.report.tr)

    def collect(self, pump, valve, cancel):
        self.guard(cancel)
        # Only an unchanged original route is eligible. In particular,
        # settling while on a diverted P8 can never be counted here.
        self.settle = False
        first, last = super().collect(pump,valve,cancel)
        if first == (executor.X1_PUMP, manual034.TYPE_ONE,self.port,0,0,self.speed,0):
            self.guard(cancel)
            manual034._wait(cancel,self.report.tr,.10)
            again, last = super().collect(pump,valve,cancel)
            severe._check(first == again == last and len(self.rows)==6,self.report.tr)
            for row in self.rows:
                # rc._sample rejects actual != target on every valve read.
                row['valveTarget'] = row['valvePort']
        self.guard(cancel)
        return first, last

    def release(self, args, project, reading, info):
        config,wiring,folder,runner,cancel,lang = args
        ev, tr = reading._evidence, self.report.tr
        record, rid = ev.locked_record, ev.check.run_id
        state = runner.snapshot()
        severe._check(record.lock is not None and record.log is None and rid==self.view['id']
            and not ev.route_token and not ev.p0_token and not ev.offline
            and not ev.service_token[0] and ev.markers[1] is None
            and reading.kind=='run' and reading.x1 and reading.can_unlock
            and reading.port==self.port and ev.speed==self.speed
            and reading.position==reading.target==reading.motion==reading.alarm==0
            and len(self.rows)==6 and wiring=='isolated',tr)

        def verify():
            self.guard(cancel)
            svc._verify_scope(config,folder,runner,reading,cancel,tr,ev.service_token)
            severe._check(state == runner.snapshot() and
                          _boundary(runner,project,state) == self.view,tr)
            runner._require_service_clear()
            self.guard(cancel)

        verify()
        proof = severe._dispense_proof(reading,tr)
        # A report and a durable, independent journal receipt precede release.
        path,digest = severe._save(folder,dict(info,stage='startup_checks',action=MODE,
            sourceEvidenceSHA256=proof, deviceWrites=0,operatorConfirmed=False,
            physicalStopConfirmed=False,automatic=True,samples=6))
        event = dict(runId=rid,kind='recovery_verified',time=svc._now(),verification=MODE,
            appVersion=VERSION,connection=executor.connection_details(config),wiring=wiring,
            originalAvailable=True,connectionChanged=False,changeConfirmed=False,
            automatic=True,operatorConfirmed=False,physicalStopConfirmed=False,
            volumeConfirmed=False,resumed=False,deviceWrites=0,pumpPositionUl=0,
            valvePort=self.port,rounds=self.rows,samples=6,sourceEvidenceSHA256=proof,
            report=Path(path).name,reportSHA256=digest)
        severe._check(valid_receipt(event,self.view['summary'],self.view['identities']),tr)
        verify()
        with runner.lock:
            runner._require_inactive()
            self.guard(cancel)
            record.record_recovery(rid,event)
            severe._check(record._read_recovery(rid)=={'recoveryEvents':[event]},tr)
            # Once the receipt exists there must be no second automatic pass,
            # including if a disk error prevents releasing the original marker.
            progress070.verify_boundary(record,rid,self.view['proof']['snapshotSHA256'],
                                         self.view['proof']['eventsSHA256'])
            svc._verify_scope(config,folder,runner,reading,cancel,tr,ev.service_token)
            runner._require_service_clear()
            severe._check(state==runner.snapshot() and record.interrupted(rid),tr)
            self.guard(cancel)
            record.complete()
            runner.record._export_ok077 = getattr(record,'_export_ok077',None)
            runner.last_read.clear()
            runner._recent_trace = (rid,state.get('wireTrace',[]))
            runner._run_identities = None
            runner.status = dict(runner.idle_status(),valvePort=self.port)
        return Released(tr('啟動唯讀核對 6／6，機台已自動解鎖。未切閥、復位或續跑。',
                           'Startup checks 6/6. Automatically unlocked. No routing, homing or resumption.'),path)


def valid_receipt(e,s,identities):
    """Validate fresh readings independently of UI labels. Used for history only after release."""
    if (e.get('verification')!=MODE or e.get('kind')!='recovery_verified'
            or e.get('operatorConfirmed') is not False or e.get('physicalStopConfirmed') is not False
            or e.get('volumeConfirmed') is not False or e.get('resumed') is not False
            or e.get('automatic') is not True or e.get('wiring')!='isolated'
            or type(e.get('deviceWrites')) is not int or e['deviceWrites']!=0
            or type(e.get('samples')) is not int or e['samples']!=6 or len(e['rounds'])!=6
            or s.get('scheduleOutcome')!=outcome080.ENDED or e['valvePort']!=s['interruptedPort']
            or identities!={'pump':list(executor.X1_PUMP),'valve':list(manual034.TYPE_ONE)}):
        return False
    port, speed = s['interruptedPort'], int(s['requestedRateUlMin']/60)
    for r in e['rounds']:
        expected = dict(at=r['at'],pump=identities['pump'],valve=identities['valve'],
                        valvePort=port,valveTarget=port,positionRaw=0,targetRaw=0,
                        speedRaw=speed,motion=0,singles=[0,0,speed,0])
        if not r['at'] or not _same(r,expected):
            return False
    return True


def inspect(args, project, current):
    config,wiring,folder,runner,cancel,lang = args
    try:
        view = _boundary(runner,project,runner.snapshot())
    except progress070.handoff._BAD:
        view = None
    if view is None:
        return severe.inspect(*args,project=project)
    power = PowerGuard()
    try:
        power.start()
        return severe._operate(args,None,None,None,project,power,
                               startup=_Six(lang,power,view,current))
    finally:
        power.close()
