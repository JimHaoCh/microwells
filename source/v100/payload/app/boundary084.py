"""One passive retry immediately after a fully committed return to zero.

Only the live owner can construct this object. This is an extra idle check
after a verified stroke, not an alternative path for motion or STOP review.
"""
import json
import executor as ex
from p8home079 import manual_epoch, rc


class IdleZero:
    def __init__(self, watch, speed):
        self.watch = watch
        r = watch.runner
        self.stroke = watch.reviews.ordinal
        self.step = r.status["stepId"]
        self.speed = speed
        self.used = False
        # Do not renew this window with later status reads or with a wait.
        self.expires = min(r.last_read["pump"], r.last_read["valve"]) + ex.MONITOR_INTERVAL

    def read(self, d, device):
        started=d._clock()
        if (self.used or started>=self.expires or d._comm_context is not None
                or self.watch.runner.status.get("phase") in ("checkpoint","wait","select","prime")):
            return d.state(device),None
        strict=d._strict_readback
        d._strict_readback=True
        d._comm_context=(self.watch.port,self.speed)
        try:
            try:
                result=d.state(device)
            finally:
                token=d._comm_gap
                d._comm_context=d._comm_gap=None
                d._strict_readback=strict
        except ex.NoResponse as lost:
            if (not token or token[0] is not lost or token[1].get("device")!=device
                    or token[1].get("isolated") is not True or getattr(lost,"close_failed",False)):
                raise
            retry=self.retry(d,device,lost,started,token[1])
            if retry is None:
                raise
            return retry
        return result,None

    def retry(self, d, device, failure, started, gap):
        w = self.watch
        r, rec, h = w.runner, w.record, w.reviews
        s = r.status
        tx = getattr(failure, "transaction", {})
        pair = (tx.get("register"), tx.get("count"))
        tail = list(d.trace)[-2:]
        port = d.config[device]["port"]
        # Only complete transmissions with zero returned bytes. A partially
        # observed position or status must not conceal contrary evidence.
        if (self.used or started >= self.expires or d._clock() < started
                or type(failure) is not ex.NoResponse or failure.command_may_have_executed
                or tx.get("function") != 3 or tx.get("noReply") is not True
                or pair not in ({"pump": ((27,5),(3,2),(7,2)), "valve": ((27,5),(1,2))}[device])
                or (pair==(7,2) and d._position_pair!=(0,0))
                or len(tail)!=2 or [t.get("operation") for t in tail]!=["exchange","close"]
                or any(t.get("port")!=port for t in tail)
                or any(tail[0].get(k)!=tx.get(k) for k in ("function","register","count","errorClass"))
                or (tail[0].get("txBytes"),tail[0].get("rxBytes"))!=(8,0)
                or d._stroke_buses or d.readback_deadline is not None or d._limit is not None):
            return None
        self.used = True
        until = min(started+2*ex.READ_WINDOW, d._clock()+ex.READ_WINDOW)

        def guard():
            r._before_motion()
            if not (d._ready and d._x1 and not d._review_only and not d._ambiguous_single
                    and not d.isolated_alert and not d.position_excursion
                    and d.config==w.project["hardware"] and h.ordinal==self.stroke and h.key is None
                    and not h.claimed and h.same_history(s)
                    and s.get("state")=="running" and s.get("motion") is None
                    and s.get("phase") not in ("checkpoint","wait","select","prime")
                    and s.get("runId")==h.run and s.get("strokeIndex")==self.stroke
                    and s.get("pumpPositionUl")==s.get("pumpTargetUl")==s.get("pumpMotion")==0
                    and s.get("pumpSpeedUlSec")==self.speed and self.speed in (1,2)
                    and s.get("valvePort")==w.port and s.get("pumpVerification")=="verified"
                    and not any(s.get(k) for k in ("powerWarning","recoveryRequired","faultDevice","faultTransaction",
                        "positionAnomaly","autoP8HomeUnconfirmed","stopRequestedAt","level2Blocked"))
                    and r.record is rec and rec.run_id==h.run and rec.lock and not rec.lock.closed
                    and rec.log and not rec.log.closed and manual_epoch(w.folder)==w.manual
                    and rc.service_token(w.folder)==w.stamp
                    and rc._markers(w.folder,lambda zh,en:en)==(w.mark,None,None)):
                raise ex.ExecutionError(ex.VERIFY_FIRST)
            ex._x1_profile(d.config,w.check)
            r.check_cancel()
            if d._clock()>=until:
                raise ex.ExecutionError(ex.READ_TIMEOUT)

        guard()
        w.verify_snapshot()
        archive=json.loads((rec.runs/(h.run+".snapshot.json")).read_bytes())
        if not (archive["runId"]==h.run and archive["appVersion"]==r.app_version in ("0.8.5","1.0.0")
                and archive["acknowledgements"].get("autoCommResume") is True
                and archive["projectSnapshot"]==w.project):
            raise ex.ExecutionError(ex.VERIFY_FIRST)
        guard()
        # Never use a former reply. Require idle lines and a distinct first
        # reply shape at the failed port, even if the old request was an ID.
        stamps={}
        with d.stroke_sessions(), d.client("pump") as pump, d.client("valve") as valve:
            guard()
            until=min(until,d._clock()+ex.MONITOR_INTERVAL)
            with d.read_window(until):
                d._check_pairing()
                pump.require_quiet()
                valve.require_quiet()
                if pair==(27,5):
                    bus=pump if device=="pump" else valve
                    if d._single_word(bus,29)!=d._identity[device][2]:
                        raise ex.ExecutionError(ex.IDENTITY_CHANGED)
                    bus.require_quiet()
                d._check_identity(valve,"valve",initial=True)
                if d._read(valve,1,2)!=[w.port,w.port]:
                    raise ex.ExecutionError(ex.VALVE_CHANGED)
                stamps["valve"]=(d._clock(),ex.utc_time())
                d._check_identity(pump,"pump",initial=True)
                if d._read(pump,3,2)!=[0,0]:
                    raise ex.ExecutionError(ex.PUMP_BUSY)
                stamps["pump"]=(d._clock(),ex.utc_time())
                if d._read(pump,7,2)!=[self.speed,0]:
                    raise ex.ExecutionError(ex.PUMP_BUSY)
                d._check_pairing()
                guard()
                pump.require_quiet()
                valve.require_quiet()
        w.verify_snapshot()
        guard()
        with r.lock:
            r.check_cancel()
            if d._clock()>=until:
                raise ex.ExecutionError(ex.READ_TIMEOUT)
            d.pump_speed,d.pump_motion,d._position_pair=self.speed,0,(0,0)
            d._position_at.update(stamps)
            r.last_read.update({name:stamp[0] for name,stamp in stamps.items()})
            s.update(lastPumpSampleAt=stamps["pump"][1],lastValveSampleAt=stamps["valve"][1])
            s.setdefault("boundaryReadRetries",[]).append(dict(
                stepId=self.step,strokeIndex=self.stroke,portId=w.port,device=device,
                register=pair[0],count=pair[1],result="verified",at=ex.utc_time(),
                isolated=True,lateBytes=gap["lateBytes"]))
        pair=(0,0) if device=="pump" else (w.port,w.port)
        return pair,stamps[device]
