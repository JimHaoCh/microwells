"""Same-worker transport review for an acknowledged X1 discharge near zero.

No recovery entry point for saved runs. A STOP attempt is single-use even
if the verification, cancellation, log commit or subsequent step fails.
No commands other than the normal fault STOP are issued in this module.
"""
from copy import deepcopy
import json

import executor as ex
import modbus as mb
from p8home079 import destination, rc, manual_epoch


def _require(ok):
    if not ok:
        raise ex.ExecutionError("Automatic communication review could not verify this discharge.")


def _tail(err, speed):
    # A known three-byte suffix cannot establish motion, identity or rest.
    # Only consider it when waiting for the exact lost 7/8 response. Never
    # accept another station, wrong identity, device exception or CRC error.
    expected = mb.frame(bytes((128,3,4,0,speed,0,0)))
    return (type(err) is mb.ProtocolError
            and getattr(err, "unmatched_prefix", None) == expected[-3:])


def _candidate(w, d, step, err, speed, deadline):
    r, history = w.runner, w.reviews
    s, now = r.status, d._clock()
    tx, role = getattr(err, "transaction", {}), getattr(err, "device", None)
    tail = list(d.trace)[-3:]
    if (len(tail)!=3 or tail[0].get("operation")!="exchange"
            or any(x.get("operation")!="close" or x.get("port")!=d.config[k]["port"]
                   or x.get("errorClass") for x,k in zip(tail[1:],("valve","pump")))):
        return
    last = tail[0]
    pair = (tx.get("register"),tx.get("count"))
    allowed = {"valve": ((27,5),(1,2)), "pump": ((27,5),(3,2),(7,2),(3,1),(7,1),(8,1))}
    if not (not getattr(err,"close_failed",False) and role in allowed and pair in allowed[role] and tx.get("function") == 3
            and getattr(err, "command_may_have_executed", None) is False
            and last.get("port")==d.config[role]["port"]
            and all(last.get(k)==tx.get(k) for k in ("function","register","count","errorClass"))
            and ((type(err) is mb.ReadBudgetError and last.get("txBytes")==0)
                 or (type(err) is mb.NoResponse and (last.get("txBytes"), last.get("rxBytes"))==(8,0))
                 or (role=="pump" and pair==(7,2) and _tail(err,speed)
                     and (last.get("txBytes"),last.get("rxBytes"))==(8,3)))):
        return
    # An unresolved singleton could be misread as STOP status. A known
    # never-transmitted scalar cannot leave a response in the adapter.
    if role=="pump" and pair[1]==1 and type(err) is not mb.ReadBudgetError:
        return
    if not (w.last and not d.position_excursion and not d.isolated_alert
            and not d._ambiguous_single and d._ready and not d._review_only and d._x1
            and not history.claimed and history.ordinal not in w.used
            and s.get("mode")=="hardware-position-derived" and not s.get("primeCount")
            and s.get("runId")==history.run and step["id"]==s.get("stepId")
            and w.port==s.get("motionPort")==s.get("valvePort")
            and destination(w.project,step,s["phase"],w.port)
            and not any(s.get(k) for k in ("faultDevice","postStopReadback","autoP8HomeUnconfirmed"))
            and not r.cancel.is_set() and now<deadline):
        return
    key,tick,proof=w.last
    pending=s.get("pumpReadRetries",0)-history.retries
    retry=s.get("lastPumpReadRetry") or {}
    if not (key==history.key and pending in (0,1)
            and (not pending or (retry.get("strokeIndex")==history.ordinal
                 and retry.get("stepId")==step["id"] and retry.get("port")==w.port
                 and retry.get("reason") in ("rechecking","readback")))
            and history.matches(s,pending_retry=pending) and history.same_history(s)
            and s.get("lastPumpSampleAt")==proof["sampleAt"] and r.last_read["pump"]==tick
            and 0<=now-tick<ex.MONITOR_INTERVAL and 0<=now-r.last_read["valve"]<ex.MONITOR_INTERVAL
            and s.get("requestedRateUlMin")==speed*60 and speed in (1,2)
            and s.get("pumpSpeedUlSec")==proof["speed"]==speed
            and s.get("pumpTargetUl")==proof["targetUl"]==0
            and s.get("pumpMotion")==proof["motion"] in (0,1)
            and s.get("pumpPositionUl")==proof["positionUl"]<=2
            and (proof["positionUl"]==0 or proof["motion"]==1)):
        return
    if role=="pump" and pair[0] in (7,8):
        pos=d._position_pair
        if not (pos and 0<=pos[0]<=proof["positionUl"] and pos[1]==0
                and (pair[0]!=8 or d.pump_speed==speed)):
            return
    return pending, dict(faultTransaction=deepcopy(tx),faultDevice=role,
                         exchange=deepcopy(last),endpoint=deepcopy(proof),rounds=[])


def isolate_read(d,bus,frame,exc,port,speed):
    """Only a clean read gap can be discarded. Inspect the original handle
    before teardown. A tardy alarm, exception, bad CRC or conflicting data
    cannot be hidden by starting a fresh round."""
    kind=type(exc).__name__
    late=getattr(exc,"late_frame",b"")
    queued=getattr(exc,"queued_after_timeout",False)
    if type(exc) is mb.ReadBudgetError:
        if bus.tx_bytes!=0 or bus.rx_bytes!=0:
            return
        bus.require_quiet()
        spare=b""
    elif (type(exc) is mb.NoResponse and bus.tx_bytes==8 and bus.rx_bytes==0
          or type(exc) is mb.ModbusError and (late or queued) and bus.tx_bytes==8 and bus.rx_bytes==len(late)):
        if late or queued:
            kind="LateRead"
        spare=bus.quarantine(late)
        if queued and not spare:
            return
    else:
        return
    role=next(k for k in ("valve","pump") if bus.port==d.config[k]["port"])
    reg,count=int.from_bytes(frame[2:4],"big"),int.from_bytes(frame[4:6],"big")
    expected={(27,5):list(d._identity[role]),(29,1):[d._identity[role][2]]}
    expected.update({(3,2):[0,0],(7,2):[speed,0],(8,1):[0]} if role=="pump"
                    else {(1,2):[port,port]})
    if (reg,count) not in expected:
        return
    if spare and mb.decode_response(frame,spare)!=expected[reg,count]:
        return
    return exc,dict(device=role,register=reg,count=count,errorClass=kind,
                    isolated=True,lateBytes=len(spare))


def _stop(d, failure, speed, stopped, info):
    requested=ex.utc_time()
    receipt=dict(stopAttempted=True, stopRequestedAt=requested, stopAcknowledged=False,
                 stopWritePrevented=False)
    stopped.update(ack=False, requested=requested, receipt=receipt)
    info.update(stopIsolated=False,stopLateEcho=False)
    d._fence_stop=True
    try:
        result=d.stop()
    except Exception as err:
        prevented=ex._stop_write_prevented(err)
        receipt.update(stopError=str(err),stopWritePrevented=prevented,stopResultAt=ex.utc_time())
        tx=info["faultTransaction"]
        suffix=(info["faultDevice"]=="pump" and tx["register"]==7 and tx["count"]==2
                and type(failure) is mb.NoResponse and _tail(err,speed))
        if getattr(err,"close_failed",False):
            raise
        if (prevented and getattr(err,"stop_identity_read_failed",False)
                and (type(err) is mb.NoResponse or suffix)):
            info.update(stopDisposition="prevented",stopWriteAttempts=0)
        elif (type(err) is mb.NoResponse and err.command_may_have_executed is True
                and getattr(err,"silent_stop",None)==dict(function=6,register=8,value=0,
                   txBytes=8,rxBytes=0,errorClass="NoResponse")):
            info.update(stopDisposition="sent_no_echo",stopWriteAttempts=1,
                        stopCommand=err.silent_stop,stopIsolated=True,stopLateEcho=err.late_echo)
        else:
            raise
    else:
        ack=result.get("command_acknowledged") is True
        receipt.update(stopAcknowledged=ack,stopResultAt=ex.utc_time())
        stopped.update(ack=ack)
        _require(ack)
        info.update(stopDisposition="acknowledged",stopWriteAttempts=1)
    finally:
        d._fence_stop=False
    stopped["reviewStart"]=d._clock()
    info.update(receipt)


def outlier_context(w,d,step,hit,speed):
    # Capture the authorized original-port proof BEFORE issuing the one STOP.
    # Never use a frozen summary or synthesize STOP acknowledgement.
    if not (w and w.last and w.reviews.claimed==2 and not d.isolated_alert
            and w.eligible(step,w.port,hit,speed) and hit.get("raw")==26844
            and hit.get("targetRaw")==0 and hit.get("motion") in (0,1)
            and hit.get("speed")==speed and not d._ambiguous_single):
        return
    pos=next((v for v in reversed(d.trace) if v.get("port")==d.config["pump"]["port"]
              and v.get("function")==3 and v.get("register")==3 and v.get("count")==2
              and v.get("reply")==[26844,0] and v.get("txBytes")==8 and v.get("rxBytes")==9),None)
    if pos is None:
        return
    return dict(faultTransaction=dict(function=3,register=3,count=2,errorClass="PositionExcursion",noReply=False),
                faultDevice="pump",exchange=deepcopy(pos),endpoint=deepcopy(w.last[2]),
                rounds=[],anomaly=deepcopy(hit))


def consistent_partial(post,port,speed):
    # A timeout may not mask an already contradictory partial row.
    part=post.get("last") or {}
    expected=dict(raw=0,targetRaw=0,speed=speed,motion=0,valvePort=port,valveTarget=port)
    return all(part.get(k,v)==v for k,v in expected.items())


def _reset(r,d,info,stage,discarded,issue=None):
    token=d._comm_gap
    d._comm_gap=None
    _require(token is not None and not getattr(token[0],"close_failed",False)
             and (issue is None or issue is token[0]))
    return _discard(r,info,stage,discarded,token[1])


def _discard(r,info,stage,discarded,reason):
    r.check_cancel()
    history=info["reviewResets"]
    # A second independent bound avoids spinning on non-advancing clocks.
    _require(len(history)<64)
    history.append(dict(reason,at=ex.utc_time(),stage=stage,discarded=discarded))
    info["reviewResetCount"]=len(history)
    info["rounds"].clear()
    info.pop("firstRoundMs",None)
    r.update(matchingPumpSamples=0)
    return reason


def _proof(r,d,info,start,guard,port,speed,reset):
    """The original five seconds must contain a complete first round.
    That round counts once. Never renew the first-round cutoff after a gap.
    """
    rows=info["rounds"]
    first_limit=start+5.
    while len(rows)<6:
        until=first_limit
        guard()
        if reset:
            _require(d._clock()+.060<until)
            r.wait(.060)
        guard()
        _require(d._clock()<until)
        # Start another set on fresh, exclusive sessions after an isolated
        # gap. A different-length discriminator separates lost identities.
        with d.stroke_sessions(), d.client("pump") as pump, d.client("valve") as valve:
            while len(rows)<6:
                if rows:
                    _require(d._clock()+.060<until)
                    r.wait(.060)
                guard()
                _require(d._clock()<until)
                try:
                    with d.read_window(min(until,d._clock()+ex.MONITOR_INTERVAL)):
                        d._check_pairing()
                        if reset and reset["count"]==5:
                            role=reset["device"]
                            bus=pump if role=="pump" else valve
                            _require(d._read(bus,29,1)==[d._identity[role][2]])
                        reset=None
                        d._check_identity(valve,"valve",initial=True)
                        current,goal=d._read(valve,1,2)
                        vt=d._clock()
                        _require(current==goal==port)
                        d._check_identity(pump,"pump",initial=True)
                        pos,target=d._read(pump,3,2)
                        pt=d._clock()
                        _require(pos in (0,26844) and target==0)
                        try:
                            rate,motion=d._read(pump,7,2)
                        except ex.PositionExcursion:
                            hit=d.position_excursion or {}
                            _require(pos==hit.get("raw")==26844 and hit.get("targetRaw")==0
                                     and hit.get("speed")==speed and hit.get("motion")==0)
                            rate,motion=speed,0
                            d.position_excursion=None
                        _require(rate==speed and motion==0)
                        d._check_pairing()
                        guard()
                        valve.require_quiet()
                        pump.require_quiet()
                        row=dict(at=ex.utc_time(),pump=list(d._identity["pump"]),
                                 valve=list(d._identity["valve"]),valvePort=current,valveTarget=goal,
                                 positionRaw=pos,targetRaw=target,speedRaw=rate,motion=motion)
                    if pos==26844:
                        reset=_discard(r,info,"rounds",len(rows),dict(errorClass="PositionExcursion",
                            isolated=True,device="pump",register=3,count=2,raw=pos,targetRaw=target,
                            speed=rate,motion=motion))
                        break
                    at=d._clock()
                    _require(start<=at<until)
                    us=int((at-start)*1000000)
                    if not rows:
                        _require(us<5000000)
                        info["firstRoundMs"]=us/1000
                        # Keep all existing read time for early recoveries.
                        # A late recovery gets up to 1.5 s for rounds 2-6.
                        cap=max(5000000,us+1500000)
                        until=start+cap/1000000
                    if len(rows)==5:
                        _require(us<cap)
                        info["reviewElapsedMs"]=us/1000
                    rows.append(row)
                except mb.ModbusError as exc:
                    if not d._comm_gap or d.position_excursion:
                        raise
                    reset=_reset(r,d,info,"rounds",len(rows),exc)
                    break
    return pt,vt,rows[-1]


def recover(w,d,step,failure,speed,deadline,stopped,*,outlier=None):
    if outlier is None:
        candidate=_candidate(w,d,step,failure,speed,deadline)
        if not candidate:
            return False
        pending,info=candidate
    else:
        # Enter only before any HOME decision. Consume the existing STOP.
        pending,info=0,outlier
        if (not stopped or w.reviews.claimed!=2 or w.reviews.ordinal in w.used
                or "reviewStart" not in stopped or "stopDisposition" not in info
                or (stopped["ack"] and not d._comm_gap)):
            return False
    r,h,rec=w.runner,w.reviews,w.record
    key=h.key
    w.used.add(h.ordinal)
    s=r.status
    meta=dict(runId=h.run,stepId=step["id"],strokeIndex=h.ordinal,portId=w.port,
              phase=s["phase"],volumeConfirmed=False)
    info.update(meta,reviewResets=[],reviewResetCount=0)
    if pending:
        info["firstMiss"]=deepcopy(s["lastPumpReadRetry"]["missedExchange"])

    def guard():
        r._before_motion()
        _require(r.record is rec and rec.run_id==h.run and rec.lock and not rec.lock.closed
                 and rec.log and not rec.log.closed and h.claimed==(2 if outlier else 0) and key==h.key
                 and h.matches(s,pending_retry=pending) and h.same_history(s)
                 and d._x1 and not d._ambiguous_single and not d.isolated_alert
                 and not d.position_excursion and d._ready and not d._review_only
                 and d.config==w.project["hardware"] and d._clock()<until
                 and manual_epoch(w.folder)==w.manual and rc.service_token(w.folder)==w.stamp
                 and rc._markers(w.folder,lambda zh,en:en)==(w.mark,None,None))
        ex._x1_profile(d.config,w.check)
        r.check_cancel()

    try:
        if not outlier:
            _stop(d,failure,speed,stopped,info)
        else:
            d.position_excursion=None
        start=stopped["reviewStart"]
        # The original actuation deadline already gated admission. No
        # motion or second STOP may borrow time from the read-only proof.
        until=start+5.
        guard()
        r.update(pumpVerification="reviewing_zero",matchingPumpSamples=0)
        d._comm_context=(w.port,speed)
        reset=None
        if stopped["ack"]:
            if not outlier:
                stopped["receipt"]["postStopReadback"]=d.post_stop(r.check_cancel)
            result=stopped["receipt"]["postStopReadback"]
            if result.get("reportedStopped") is True:
                _require(result.get("samples")==2 and result.get("pumpMotion")==0)
                info["postStopReadback"]=result
            else:
                _require(result.get("reportedStopped") is None and d._comm_gap
                         and result.get("pumpMotion",0)==0)
            if d._comm_gap:
                post=stopped["receipt"].get("postStopReview",{})
                _require(consistent_partial(post,w.port,speed))
                reset=_reset(r,d,info,"post_stop",post.get("groupOffset",0)+post.get("samples",0))
        guard()
        w.verify_snapshot()
        saved=json.loads((rec.runs/(h.run+".snapshot.json")).read_bytes())
        _require(saved["runId"]==h.run and saved["appVersion"]==r.app_version in ("0.8.5","1.0.0")
                 and saved["acknowledgements"].get("autoCommResume") is True
                 and saved["projectSnapshot"]==w.project)
        until=start+6.5
        pt,vt,row=_proof(r,d,info,start,guard,w.port,speed,reset)
        # Log commit is still bounded by the overall limit and freshness
        # of BOTH last samples. Never extend the active motion deadline.
        until=min(until,vt+ex.MONITOR_INTERVAL,pt+ex.MONITOR_INTERVAL)
        guard()
        w.verify_snapshot()
        r.event("Communication reviewed at original port. Actual volume unverified.",
                kind="automatic_comm_review",evidence=deepcopy(info),**meta)
        rec.sync_stroke()
        guard()
        w.verify_snapshot()
        guard()
        with r.lock:
            r.check_cancel()
            _require(d._clock()<until)
            if pending:
                s["pumpEndpointCheck"]=dict(s["pumpEndpointCheck"],motion=0,positionUl=0)
                for name in ("lastPumpReadRetry","pumpEndpointCheck"):
                    s[name]=dict(s[name],reason="verified_after_comm_review")
            if outlier:
                h.claimed=0  # committed as a comm receipt, not a normal L2 receipt
            d._split_pump=False
            d.pump_speed,d.pump_motion=speed,0
            d._position_pair=(0,0)
            r.last_read.update(pump=pt,valve=vt)
            s.update(autoCommResumeCount=s.get("autoCommResumeCount",0)+1,lastCommReview=info,
                     lastPumpSampleAt=row["at"],lastValveSampleAt=row["at"],
                     pumpMotion=0,pumpSpeedUlSec=speed,pumpTargetUl=0,pumpPositionUl=0,
                     matchingPumpSamples=6,pumpVerification="verified")
        return True
    except Exception as err:
        r.update(lastCommFailure=dict(info,reviewError=type(err).__name__,detail=str(err)))
        return False
    finally:
        d._comm_context=d._comm_gap=None
