"""Live endpoint checks for acknowledged dual-adapter discharge strokes.

All ports share a read-only monitor. An independently opted-in P1 run can hand
off persistent 26844 to p1waste085 after the original monitor expires. A saved status, project or previous stroke
cannot authorise it. Unretired intents still require manual review.
"""
import json
from copy import deepcopy
from hashlib import sha256
from uuid import uuid4
import executor as ex
from desktop import recovery051 as service, rc_recover as rc
from run_record import encoded, write_new, manual_epoch, file_sha256
from modbus import read_request


# Separate, non-renewable deadlines. A mixed P8 assessment has a single
# fixed end even if it starts late. Wire and group limits remain shorter.
RECHECK_WINDOW = 5.0
VERIFY_WINDOW = 2 * ex.READ_WINDOW
POLL_DELAY = .080
# The usual 80 ms pause and one complete probe have a combined 580 ms
# budget. Avoid a dead zone where an earlier relapse gets less protection.
RETRY_FROM_MS = round((RECHECK_WINDOW-POLL_DELAY-ex.MONITOR_INTERVAL)*1000)
MAX_PROBES = 64
ASSESS_WINDOW = 3.0
ASSESS_PROBES = 16


def require(condition):
    if not condition:
        raise ex.ExecutionError("P8 optical return not verified. Check devices. Do not repeat.")


def digest(data):
    return sha256(data).hexdigest()


class EndpointWatch:
    """Shared identity, evidence and original-port FC03 checks only."""

    def require(self, condition):
        if not condition:
            raise ex.ExecutionError("Original port read-only verification failed. Check devices.")

    def __init__(self, runner, project, reviews, check):
        self.runner, self.project, self.reviews = runner, project, reviews
        self.record, self.folder = runner.record, runner.record.directory
        self.mark = (reviews.run + "\n").encode("ascii")
        self.used = set()
        self.check = check
        self.manual = manual_epoch(self.folder)
        self.stamp = rc.service_token(self.folder)
        self.require(self.stamp[0] is None)
        self.successes = 0
        self.last = self.proof = None

    def observe(self, start, current, target, speed, motion):
        """Retain a real, accepted observation; not an estimate or a preflight."""
        self.last = self.proof = None
        if not (self.reviews.key and 0 <= current <= 2 and 0 == target
                and current < start <= 250 and motion in (0,1) and speed in (1,2)):
            return
        self.last = (self.reviews.key, self.runner.last_read["pump"], dict(
            fromUl=start, positionUl=current, targetUl=target, speed=speed, motion=motion,
            sampleAt=self.runner.status["lastPumpSampleAt"]))

    def capture(self, d, hit):
        """Freeze eligibility on the triggering paired read, before STOP."""
        self.proof = None
        if self.last is None:
            return
        key, tick, row = self.last
        s, times = self.runner.status, self.runner.last_read
        now = d._clock()
        if not (self.reviews.key == key and self.reviews.matches(s)
                and hit.get("raw")==26844 and hit.get("targetRaw")==0
                and hit.get("speed")==row["speed"] and hit.get("motion") in (0,1)
                and d._limit is not None and now < d._limit
                and not d._split_pump and not d._ambiguous_single
                and times.get("pump")==tick and 0 <= now-tick < ex.MONITOR_INTERVAL
                and "valve" in times and 0 <= now-times["valve"] < ex.MONITOR_INTERVAL
                and s.get("lastPumpSampleAt")==row["sampleAt"]
                and s.get("pumpPositionUl")==row["positionUl"] and s.get("pumpTargetUl")==0
                and s.get("pumpMotion")==row["motion"] and s.get("pumpSpeedUlSec")==row["speed"]):
            return
        self.proof = dict(row,strokeIndex=key[1],ageMs=round(1000*(now-tick),3),
                          valveAgeMs=round(1000*(now-times["valve"]),3))
        hit[self.proof_name] = self.proof.copy()


    def persistent(self, step, port, hit, speed, receipt):
        return (self.eligible(step, port, hit, speed)
                and receipt["stopAcknowledged"] is True and receipt["interruptedPort"] == self.port
                and receipt["postStopReadback"].get("reportedStopped") is True
                and self.recurrence(receipt["postStopReview"], speed))

    def recurrence(self, review, speed):
        last = review.get("last") or {}
        return (review.get("state") == "mismatch" and review.get("samples") in (0,1,2)
                and review.get("errorClass") == "ZeroMismatch" and review.get("port") == self.port
                and review.get("speed") == speed
                and (last.get("raw"),last.get("targetRaw"),last.get("speed"),last.get("motion"))
                    == (26844,0,speed,0))

    def guard(self, d):
        r = self.record
        self.runner.check_cancel()
        self.require(self.runner.record is r and r.run_id == self.reviews.run and r.lock and not r.lock.closed
                and r.log and not r.log.closed and self.reviews.claimed == 2
                and self.reviews.matches(self.runner.status) and self.reviews.same_history(self.runner.status)
                and self.key == self.reviews.key and d._x1 and not d._ambiguous_single
                and not d._review_only and d._ready and d.config == self.project["hardware"]
                and manual_epoch(self.folder) == self.manual and rc.service_token(self.folder) == self.stamp
                and rc._markers(self.folder, lambda zh,en:en) == (self.mark, None, None))
        if self.stamp[0]:
            self.require(not self.path.is_symlink() and self.path.read_bytes() == self.raw)
        ex._x1_profile(d.config, self.check)
        self.runner.check_cancel()

    def verify_snapshot(self):
        r = self.record
        file = r.runs / (r.run_id + ".snapshot.json")
        seal = r.runs / (r.run_id + ".snapshot.sha256")
        events = r.runs / (r.run_id + ".jsonl")
        self.require(not events.is_symlink() and events.is_file()
                and file_sha256(events) == r.events_hash.hexdigest())
        self.require(not file.is_symlink() and not seal.is_symlink()
                and file_sha256(file) == r.snapshot_hash and seal.read_bytes() == r.snapshot_hash.encode("ascii"))

    def sample(self, d, pump, valve, limit, speed):
        # Keep the original anomaly intact. In this one specific inspection
        # only, the raw pair is data to compare, never a piston position.
        def pair(bus, reg):
            original = bus.timeout
            bus.bound_query = True
            try:
                return d._exchange(bus,read_request(bus.address,reg,2),
                                   lambda:d._check_read(bus,reg))
            finally:
                bus.timeout, bus.bound_query = original, False
        with d.read_window(limit):
            self.guard(d)
            d._check_pairing()
            d._check_identity(valve,"valve",initial=True)
            port,target = pair(valve,1)
            self.require(port == target == self.port)
            d._check_identity(pump,"pump",initial=True)
            raw,goal = pair(pump,3)
            rate,moving = pair(pump,7)
            self.require(rate == speed and moving in (0,1))
            self.guard(d)
            valve.require_quiet()
            pump.require_quiet()
            return dict(raw=raw,targetRaw=goal,speed=rate,motion=moving,valvePort=port,
                        valveTarget=target,pumpAlarm=0,valveAlarm=0,time=ex.utc_time())

    def six(self, d, hit, speed, receipt, final_check, owned, until, outliers=None, timer=None):
        # Once the existing monitor owns the stroke (including a confirmed
        # HOME echo), a communication retry may only restart the read groups.
        # Never return to the HOME command. Only a communication gap in
        # the initial window may qualify for a fresh read-only tail.
        retries=[]
        while True:
            def first():
                if "at" not in timer:
                    now=d._clock()
                    self.require(now<timer["end"])
                    timer["at"]=now
            after_gap=timer is not None and bool(retries)
            if after_gap:
                timer.pop("at",None)
            try:
                return self._groups(d,hit,speed,receipt,final_check,owned,until,outliers,
                                    first if after_gap else None)
            except Exception:
                if d._comm_context is None or not d._comm_gap or until is None:
                    raise
                from comm083 import consistent_partial
                error,gap=d._comm_gap
                d._comm_gap=None
                post=receipt.get("postStopReview",{})
                restart_end=timer["end"] if timer is not None else until
                if (getattr(error,"close_failed",False) or post.get("state")!="incomplete"
                        or not consistent_partial(post,self.port,speed)
                        or len(retries)>=6 or d._clock()+.060>=restart_end):
                    raise
                owned()
                row=dict(gap,at=ex.utc_time(),discarded=post.get("groupOffset",0)+post.get("samples",0))
                if timer is not None:
                    # Neither the actuation nor the original five seconds
                    # can be restarted. Each 3-row group still has 750 ms.
                    until=restart_end+VERIFY_WINDOW
                retries.append(row)
                receipt.setdefault("communicationResets",[]).append(row)
                self.runner.wait(.060)
                owned()
                if gap["count"]==5:
                    role=gap["device"]
                    with d.read_window(min(until,d._clock()+ex.MONITOR_INTERVAL)), d.stroke_sessions(), d.client(role) as bus:
                        self.require(d._read(bus,29,1)==[d._identity[role][2]])
                        bus.require_quiet()
                owned()

    def _groups(self, d, hit, speed, receipt, final_check, owned, until, outliers=None, on_round=None):
        # Two newly opened groups, without carrying good rows across a
        # relapse. A missing echo, stale frame or other fault is terminal.
        owned()
        if until is not None and d._clock() >= until:
            raise ex.ExecutionError(ex.READ_TIMEOUT)
        def observe(offset):
            if outliers is not None:
                return lambda at, index: outliers.append((at, offset+index+1))
        first = d.post_stop_zero(self.runner.check_cancel,self.port,speed,until=until,
                                 on_outlier=observe(0), on_round=on_round)
        receipt["postStopReview"] = first
        owned()
        if until is not None and d._clock() >= until:
            raise ex.ExecutionError(ex.READ_TIMEOUT)
        if first.get("state") == "verified" and first.get("samples") == 3:
            try:
                return final_check(first, owned, until, on_outlier=observe(3))
            except ex.ZeroMismatch:
                if not self.recurrence(receipt["postStopReview"],speed):
                    raise
        elif not self.recurrence(first,speed):
            raise ex.ExecutionError(first.get("error") or "Zero verification incomplete.")
        d.position_excursion = hit
        return None


    def verify_candidate(self, d, hit, speed, receipt, final_check, owned,
                         monitor, phase, started, arrived):
        # Timestamp the complete, checked reply while the observation
        # adapters are still open. Closing/reopening also costs time.
        window = ASSESS_WINDOW if phase=="finalAssessment" else RECHECK_WINDOW
        self.require(started <= arrived < started+window)
        deadline = arrived+VERIFY_WINDOW
        outliers = []
        check_start = arrived
        timer = (dict(end=started+RECHECK_WINDOW)
                 if self.runner.app_version in ("0.8.5","1.0.0") and phase!="finalAssessment"
                 and d._comm_context is not None else None)
        verified = self.six(d,hit,speed,receipt,final_check,owned,deadline,outliers,timer)
        if timer and "at" in timer and verified is not None:
            arrived=check_start=timer["at"]
            deadline=min(arrived+VERIFY_WINDOW,timer["end"]+VERIFY_WINDOW)
            monitor["communicationFirstMs"]=int((arrived-started)*1000)
        if verified is None and phase in ("original", "preHome", "postHome"):
            # Only six()'s exact stationary 26844/0 recurrence returns None.
            # The candidate had to arrive in the original five seconds.
            self.require(len(outliers)==1)
            at, number = outliers[0]
            end = started+RECHECK_WINDOW
            # Already eligible oscillating P8 waste strokes keep their one
            # bounded assessment. Do not eat into or renew its write window.
            assessing = (phase=="preHome" and monitor["preHome"]["resets"]>=2
                         and d._clock()<end+ex.MONITOR_INTERVAL)
            if at >= started+RETRY_FROM_MS/1000 and not assessing:
                self.require(arrived <= at < deadline and d._clock()<deadline
                             and "lateRetry" not in monitor and 1<=number<=6
                             and self.recurrence(receipt["postStopReview"],speed))
                owned()
                # This claim belongs to this stroke's monitor, shared by
                # both sides of HOME. No re-entry, extra probe or write.
                # Only the exported millisecond values are quantized.
                # Keep the exact comparisons above for all time limits.
                trigger_ms = max(RETRY_FROM_MS, int((at-started)*1000))
                if at >= end:
                    trigger_ms = max(trigger_ms, int(RECHECK_WINDOW*1000))
                delta_ms = trigger_ms-int((arrived-started)*1000)
                initial_ms = max(delta_ms-1, min(delta_ms, int((at-arrived)*1000)))
                monitor["lateRetry"] = dict(count=1, phase=phase, windowMs=int(VERIFY_WINDOW*1000),
                    triggerMs=trigger_ms, initialMs=initial_ms,
                    round=number, raw=26844, targetRaw=0, motion=0, speed=speed)
                check_start = at
                deadline = min(at+VERIFY_WINDOW, end+2*VERIFY_WINDOW)
                self.verify_snapshot()
                verified = self.six(d,hit,speed,receipt,final_check,owned,deadline)
                # A further excursion is terminal even on pre-authorized P8.
                # It cannot qualify a HOME, renew the wait or reuse a prefix.
                self.require(verified is not None)
        if verified is not None:
            now = d._clock()
            if not check_start <= now < min(deadline,verified[2]):
                raise ex.ExecutionError(ex.READ_TIMEOUT)
            monitor["verification"] = dict(phase=phase,waitMs=int((arrived-started)*1000),
                                           elapsedMs=int((now-check_start)*1000))
        return verified

    def wait_zero(self,d,hit,speed,receipt,final_check,owned,monitor,phase,started):
        """One immutable observation deadline. Read-only on every route.

        Each FC03 probe keeps its 500 ms per-sample watchdog. Don't shorten
        it at the end of a wait and manufacture an incomplete valve reply.
        A completed sample at or beyond the cutoff never grants six checks.
        """
        end = started+RECHECK_WINDOW
        counter = monitor if phase=="original" else monitor[phase]
        recent = []
        while counter["observations"] < MAX_PROBES:
            candidate = None
            with d.stroke_sessions(), d.client("pump") as pump, d.client("valve") as valve:
                while counter["observations"] < MAX_PROBES:
                    owned()
                    if counter["observations"] or phase!="preHome":
                        left = end-d._clock()
                        if left <= 0:
                            break
                        self.runner.wait(min(POLL_DELAY,left))
                    owned()
                    now = d._clock()
                    if now >= end:
                        break
                    row = self.sample(d,pump,valve,now+ex.MONITOR_INTERVAL,speed)
                    arrived = d._clock()
                    self.require(row["motion"] == row["targetRaw"] == 0 and row["raw"] in (0,26844))
                    counter["observations"] += 1
                    if arrived >= end:
                        break
                    recent = (recent+[row])[-4:]
                    if row["raw"] == 0:
                        candidate = arrived
                        break
                    if phase!="preHome":
                        counter["resets"] += 1
            owned()
            if candidate is None:
                if phase=="original" and getattr(self,"divert",False):
                    self.persistent_rows=recent.copy()
                break
            if phase=="preHome":
                receipt["p8ReadOnlyChecks"] = list(recent)
            result = self.verify_candidate(d,hit,speed,receipt,final_check,owned,
                                           monitor,phase,started,candidate)
            if result is not None:
                return result
            # Only an exact stationary relapse reaches here. Clear the
            # entire prefix. The original wait end never moves forward.
            counter["resets"] += 1
            recent = []
            if d._clock() >= end:
                break
        owned()
        if phase=="preHome":
            # Only a previously established persistent or oscillating
            # pattern can enter the opt-in P8 decision. A late sample is
            # excluded from both the pattern and the fresh write checks.
            self.require(counter["observations"] < MAX_PROBES and d._clock() >= end
                         and (counter["resets"]>=3 or
                              (len(recent)==4 and all(x["raw"]==26844 for x in recent))))
        return None


def destination(project,step,phase,port):
    """Require the original configured role AND the live stroke phase."""
    route = {
        ("infuse","delivery"): ("chipPort","chip"),
        ("chip_rinse","chip_rinse"): ("chipPort","chip"),
        ("infuse","conditioning"): ("wastePort","waste"),
        ("wash","wash"): ("wastePort","waste"),
    }.get((step.get("type"),phase))
    if (not route or type(port) is not int or not 1<=port<=8
            or step.get(route[0]) != port):
        return None
    if any(p["id"]==port and p["role"]==route[1] for p in project["ports"]):
        return route[1]


class OriginalPort(EndpointWatch):
    """Read-only at a validated discharge destination. No HOME or routing."""
    def __init__(self,runner,project,reviews,check,port,phase):
        self.port, self.phase = port,phase
        legacy = port==1 and phase=="delivery"
        self.proof_name = "p1Endpoint" if legacy else "portEndpoint"
        self.first_mismatch = "firstChipMismatch" if legacy else "firstPortMismatch"
        self.monitoring = "p1Monitoring" if legacy else "portMonitoring"
        super().__init__(runner,project,reviews,check)

    def eligible(self, step, port, hit, speed):
        s = self.runner.status
        proof = self.proof
        return (self.reviews.matches(s) and self.reviews.ordinal not in self.used
                and port == s["motionPort"] == s["valvePort"] == self.port
                and s["phase"] == self.phase and destination(self.project,step,self.phase,port) is not None
                and step["id"] == s["stepId"] and s.get("mode")=="hardware-position-derived"
                and not s.get("primeCount") and proof is not None and hit.get(self.proof_name)==proof
                and proof["strokeIndex"]==self.reviews.ordinal and proof["motion"]==1
                and s.get("pumpPositionUl")==proof["positionUl"]==s.get("pumpTargetUl")==0
                and s.get("lastPumpSampleAt")==proof["sampleAt"]
                and s.get("requestedRateUlMin")==speed*60 and speed in (1,2)
                and hit.get("raw")==26844 and hit.get("targetRaw")==0
                and hit.get("speed")==speed and hit.get("motion") in (0,1))

    def attempt(self,d,hit,speed,receipt,final_check,journal,started):
        self.key = self.reviews.key
        self.require(self.reviews.ordinal not in self.used and self.stamp[0] is None
                     and hit["movingAtTargetSamples"]>=2 and self.key[-1]==self.port)
        self.used.add(self.reviews.ordinal)
        def owned():
            self.guard(d)
            self.runner._before_motion()
        owned()
        self.verify_snapshot()
        monitor = receipt[self.monitoring] = dict(windowMs=int(RECHECK_WINDOW*1000),
            verificationMs=int(VERIFY_WINDOW*1000),resets=1,observations=0)
        confirmed = self.wait_zero(d,hit,speed,receipt,final_check,owned,monitor,"original",started)
        if confirmed is None:
            if getattr(self,"divert",False):
                from p1waste085 import divert
                return divert(self,d,hit,speed,receipt,journal,started,monitor,final_check)
            raise ex.ExecutionError("Original port zero not verified in time. Manual recovery required.")
        self.verify_snapshot()
        owned()
        if d._clock()>=confirmed[2]:
            raise ex.ExecutionError(ex.READ_TIMEOUT)
        journal(confirmed,owned)
        return confirmed


class AutomaticP8(EndpointWatch):
    port = 8
    proof_name = "p8Endpoint"
    first_mismatch = "preHomeReview"
    require = staticmethod(require)

    def eligible(self, step, port, hit, speed):
        s = self.runner.status
        phase = s.get("phase")
        return (self.reviews.matches(s) and self.reviews.ordinal not in self.used
                and port == s["motionPort"] == s["valvePort"] == step.get("wastePort") == 8
                and any(p["id"] == 8 and p["role"] == "waste" for p in self.project["ports"])
                and step["id"] == s["stepId"]
                and ((phase == "wash" and step["type"] == "wash" and step["cycles"] > 0)
                     or (phase == "conditioning" and step["type"] == "infuse"
                         and step["conditioningCycles"] > 0))
                and s.get("mode") == "hardware-position-derived" and not s.get("primeCount")
                and self.proof is not None and hit.get("p8Endpoint")==self.proof
                and self.proof["strokeIndex"]==self.reviews.ordinal
                and s.get("pumpPositionUl")==self.proof["positionUl"] and s.get("pumpTargetUl")==0
                and s.get("lastPumpSampleAt")==self.proof["sampleAt"]
                and s.get("requestedRateUlMin") == speed * 60 and speed in (1, 2)
                and hit.get("raw") == 26844 and hit.get("targetRaw") == 0
                and hit.get("speed") == speed and hit.get("motion") in (0, 1))

    def commit(self, d, speed):
        c = d.config
        info = dict(schema=1,id=self.id,version=self.runner.app_version,timeUtc=ex.utc_time(),action="home",
                    kind="run",runId=self.reviews.run,binding=deepcopy(c["usbPairing"]),
                    capacity=c["usableCapacityUl"],pumpId=list(ex.X1_PUMP),valveId=list(ex.TYPE_ONE),
                    port=8,originalPort=None,runHash=digest(self.mark),strokeHash=None,strokeSerial=None,
                    startUl=None,startRaw=26844,previousTargetUl=0,speed=speed,x1=True,
                    operatorConfirmed=True,primed=True,wastePort=8,referenceConfirmed=False,
                    homeUnderstood=True,fixedWasteConfirmed=True,physicalStopConfirmed=False,
                    recoveryMode="auto_p8_079",strokeIndex=self.reviews.ordinal,
                    p8Endpoint=self.proof.copy(),authorization="run_start",stepId=self.key[2],phase=self.key[3],
                    snapshotSHA256=self.record.snapshot_hash,eventsSHA256=self.record.events_hash.hexdigest())
        if getattr(self,"divert",False):
            info.update(recoveryMode="auto_p1_waste_085",sourcePort=1)
            info["p1Endpoint"]=info.pop("p8Endpoint")
        self.path = service._file(self.folder,self.id,"intent")
        self.raw = encoded(info)
        epoch = encoded(dict(id=self.id,digest=digest(self.raw)))
        tmp = service._file(self.folder,self.id,"epoch")
        write_new(self.path,self.raw)
        write_new(tmp,epoch)
        self.guard(d)
        tmp.replace(self.folder/service.EPOCH)
        write_new(self.folder/service.PENDING,self.raw)
        self.stamp = (digest(self.raw),digest(epoch))
        self.runner.update(autoP8HomeUnconfirmed=True, autoP8Homing=True)
        self.guard(d)

    def attempt(self, d, hit, speed, receipt, final_check, journal, started):
        until = started+RECHECK_WINDOW
        r = self.runner
        self.key = self.reviews.key
        require(self.reviews.ordinal not in self.used and self.stamp[0] is None)
        self.used.add(self.reviews.ordinal)
        self.id = str(uuid4())
        common = dict(runId=self.reviews.run,strokeIndex=self.reviews.ordinal,stepId=self.key[2],
                      phase=self.key[3],port=8,portId=8,raw=26844,volumeConfirmed=False,serviceId=self.id)
        self.guard(d)
        self.verify_snapshot()
        monitor = receipt["p8Monitoring"] = dict(windowMs=int(RECHECK_WINDOW*1000),
            verificationMs=int(VERIFY_WINDOW*1000),
            preHome=dict(resets=1,observations=0),postHome=dict(resets=0,observations=0))
        sent = False
        command = None
        intent = None

        def owned():
            self.guard(d)

        def check_time():
            if until is not None and d._clock() >= until:
                raise ex.ExecutionError(ex.READ_TIMEOUT)

        def await_stop(pump, valve):
            # Retain the ORIGINAL pair of handles from the HOME write
            # through the last motion reply. No reopening while in motion.
            end = d._clock()+service.HOME_WINDOW
            for _ in range(550):
                r.wait(.5)
                limit = min(end,d._clock()+ex.MONITOR_INTERVAL)
                row = self.sample(d,pump,valve,limit,speed)
                if not row["motion"]:
                    require(row["targetRaw"] == 0 and row["raw"] in (0,26844))
                    return row
                require(0 <= row["raw"] <= 250 and row["targetRaw"] in (0,service.HOME_WORD))
            else:
                raise ex.ExecutionError(ex.READ_TIMEOUT)

        def pause():
            if until is None or d._clock()+.06 >= until:
                raise ex.ExecutionError(ex.READ_TIMEOUT)
            r.wait(.06)

        def prepare(rows):
            nonlocal intent
            require(len(rows) == 3 and any(x["raw"] == 26844 for x in rows))
            if intent is None:
                intent = deepcopy(rows)
                r.event("Persistent 26844 on the original P8 waste stroke. Preparing one optical return." if not mixed
                        else "Repeated 26844 on the original P8 waste stroke. Preparing one optical return.",
                        kind="automatic_p8_home_intent",**common,anomaly=deepcopy(hit),
                        before=deepcopy(receipt),samples=deepcopy(intent))
                r.check_cancel()
                self.record.sync_stroke()
                check_time()
                self.commit(d,speed)
            self.verify_snapshot()

        try:
            confirmed = self.wait_zero(d,hit,speed,receipt,final_check,owned,monitor,"preHome",started)
            if confirmed is None:
                # The one-shot P8 assessment is never entered early, and
                # never receives a deadline based on a late wake-up.
                now = d._clock()
                require(not sent and until <= now < until+ex.MONITOR_INTERVAL)
                decision_start = now
                until += ASSESS_WINDOW
                relapses = monitor["preHome"]["resets"]-1
                mixed = relapses>=2
                assessment = monitor["finalAssessment"] = dict(
                    windowMs=int(ASSESS_WINDOW*1000),observations=0,relapses=relapses,
                    mode="oscillation" if mixed else "persistent",
                    elapsedBeforeMs=int(round((now-started)*1000)))
                r.event("Repeated zero and 26844. Checking the original waste route before deciding." if mixed
                        else "P8 still reports 26844. Checking the original waste route before deciding.",
                        kind="automatic_p8_assessment",**common,assessment=deepcopy(assessment))
                r.check_cancel()
                self.record.sync_stroke()
                self.verify_snapshot()
                owned()
                check_time()

            while confirmed is None and not sent:
                samples = []
                with d.stroke_sessions(), d.client("pump") as pump, d.client("valve") as valve:
                    while True:
                        require(assessment["observations"]<ASSESS_PROBES)
                        if len(samples)>=3:
                            prepare(samples[-3:])
                        elif samples:
                            pause()
                        owned()
                        check_time()
                        limit = min(until,d._clock()+ex.MONITOR_INTERVAL)
                        row = self.sample(d,pump,valve,limit,speed)
                        arrived = d._clock()
                        require(arrived<limit and row["motion"]==row["targetRaw"]==0 and row["raw"] in (0,26844))
                        assessment["observations"] += 1
                        samples = (samples+[row])[-4:]
                        if row["raw"] == 0:
                            if not mixed or (len(samples)>=2 and samples[-2]["raw"]==0):
                                receipt["p8ReadOnlyChecks"] = list(samples)
                                break
                            continue
                        if len(samples)<4:
                            continue
                        require(intent is not None and len(samples)==4 and samples[-1]["raw"]==26844
                                and sum(x["raw"]==26844 for x in samples) >= (2 if mixed else 4))
                        def before():
                            owned()
                            valve.require_quiet()
                            pump.require_quiet()
                            r.check_cancel()
                            require(d._clock() < limit)
                        sent = True
                        d._write(pump,4,service.HOME_WORD,before)
                        command = deepcopy(d.trace[-1])
                        require(command.get("reply")=="echo" and command.get("txBytes")==command.get("rxBytes")==8)
                        row = await_stop(pump,valve)
                        stopped = d._clock()
                        break
                if not sent:
                    confirmed = self.verify_candidate(d,hit,speed,receipt,final_check,owned,
                                                     monitor,"finalAssessment",decision_start,arrived)
                    if confirmed is None:
                        pause()

            if sent:
                # No return edge from here to the write site. HOME success
                # always needs two new groups, including at the wait boundary.
                phase = monitor["postHome"]
                phase["observations"] = 1
                if row["raw"]==0:
                    confirmed = self.verify_candidate(d,hit,speed,receipt,final_check,owned,
                                                     monitor,"postHome",stopped,stopped)
                if confirmed is None:
                    phase["resets"] = 1
                    post_start = stopped
                    confirmed = self.wait_zero(d,hit,speed,receipt,final_check,owned,monitor,"postHome",post_start)
                    require(confirmed is not None)

            owned()
            self.verify_snapshot()
            require(d._clock() < confirmed[2])
            if sent:
                r.event("P8 optical return verified at rest. Volume unknown. No discharge repeated.",
                        kind="automatic_p8_home",**common,verified=True,command=command,
                        before=intent+[samples[-1]],atWrite=deepcopy(samples),
                        after=deepcopy(confirmed[0]["postStopReview"]),finalReview=deepcopy(confirmed[0]["finalReview"]),
                        p8Endpoint=self.proof.copy(),p8Monitoring=deepcopy(monitor))
            elif intent is not None:
                r.event("P8 zero verified before optical return. No return command sent.",
                        kind="automatic_p8_home_skipped",**common,p8Monitoring=deepcopy(monitor))
            journal(confirmed, owned)
            self.verify_snapshot()
            owned()
            require(d._clock() < confirmed[2])
            if intent is not None:
                reviewed = service._file(self.folder,self.id,"reviewed" if sent else "not-sent")
                require(not reviewed.exists() and not reviewed.is_symlink())
                (self.folder/service.PENDING).rename(reviewed)
                self.stamp = (None,self.stamp[1])
                require(reviewed.read_bytes()==self.raw and rc.service_token(self.folder)==self.stamp)
                if sent:
                    self.successes += 1
                r.update(autoP8HomeUnconfirmed=False,autoP8HomeCount=self.successes)
            return confirmed
        except Exception as exc:
            if self.stamp[0] or sent:
                r.update(autoP8HomeUnconfirmed=True)
                r.event("P8 optical return unconfirmed. Do not resend.",kind="automatic_p8_home_unconfirmed",
                        **common,errorClass=type(exc).__name__,mayHaveExecuted=sent,command=command,
                        p8Monitoring=deepcopy(monitor))
            raise
        finally:
            if r.status.get("autoP8Homing"):
                r.update(autoP8Homing=False)


def pending_history(record, status):
    """Only recover a historical route for a manual read-only review.
    A process can disappear between intent fsync and the terminal summary.
    Never restore a live pump state, a STOP receipt or execution authority.
    """
    folder, rid = record.directory, status["runId"]
    try:
        token = rc.service_token(folder)
        if not token[0]:
            return
        raw = (folder/service.PENDING).read_bytes()
        data = json.loads(raw)
        if (not isinstance(data,dict) or data.get("recoveryMode") not in ("auto_p8_079","auto_p1_waste_085")
                or data.get("runId") != rid):
            return
        status["autoP8HomeUnconfirmed"] = True
        if status.get("valvePort") is not None:
            return
        key = data["id"]
        intent = service._file(folder,key,"intent")
        mark = (rid+"\n").encode("ascii")
        snap = record.runs/(rid+".snapshot.json")
        log = record.runs/(rid+".jsonl")
        if (token != (digest(raw),digest(encoded(dict(id=key,digest=digest(raw)))))
                or intent.is_symlink() or intent.read_bytes()!=raw or data["action"]!="home"
                or data["kind"]!="run" or data["port"]!=8 or data["wastePort"]!=8
                or data["runHash"]!=digest(mark) or record.marker.read_bytes()!=mark
                or snap.is_symlink() or log.is_symlink() or file_sha256(snap)!=data["snapshotSHA256"]
                or file_sha256(log)!=data["eventsSHA256"]
                or record.read_identities(rid)!={"pump":data["pumpId"],"valve":data["valveId"]}):
            return
        snapshot = json.loads(snap.read_bytes())
        if (snapshot["appVersion"] in ("0.7.9","0.7.10","0.7.11","0.7.12","0.7.13","0.7.14","0.8.0","0.8.1","0.8.2","0.8.3","0.8.4","0.8.5","1.0.0") and snapshot["acknowledgements"].get(
                "autoP1WasteRecovery" if data["recoveryMode"]=="auto_p1_waste_085" else "autoP8Home") is True
                and snapshot["projectSnapshot"]["hardware"]["usbPairing"]==data["binding"]):
            status["valvePort"] = 8
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return
