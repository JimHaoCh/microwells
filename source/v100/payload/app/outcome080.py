"""Terminal run labels. Never grant a motion, release a latch or infer a dose.

These checks operate only on already recorded observations. The executor
retains its normal fault and STOP path. In particular, the old 0/0 samples
with motion=1 are not stationary samples, even after a later STOP.
"""
ENDED = "ended_unverified"
EXHAUSTED = "Original port zero not verified in time. Manual recovery required."


def _int(v, n):
    return type(v) is int and v == n


def _eligible(project, s):
    if (s.get("state") != "fault" or s.get("error") != EXHAUSTED
            or s.get("faultDevice") != "pump" or s.get("interruptedMotion") != "dispense"
            or s.get("mode","hardware-position-derived") != "hardware-position-derived"
            or s.get("pumpVerification") != "out_of_range" or s.get("level2Blocked") is not True
            or not all(s.get(k) is True for k in ("stopAttempted","stopAcknowledged"))
            or any(s.get(k) for k in ("stopError","stopWritePrevented","postStopWarning",
                    "faultTransaction","powerWarning","storageError","primeCount","checkpoint",
                    "autoP8Homing","autoP8HomeUnconfirmed","recoveryEventsDamaged",
                    "offlinePreview"))):
        return False
    # The last physical action must also end the last scheduled step.
    # A later hold/checkpoint, another cycle or conditioning excludes it.
    from desktop import model
    steps = project["steps"]
    actions = model.plan(project)["actions"]
    last, step = actions[-1], steps[-1]
    index = sum(x["type"] in ("aspirate","dispense") for x in actions)
    # Completed level-2 recoveries belong to their own stroke. A prior
    # receipt neither certifies nor disqualifies the terminal one.
    if "level2Review" in s:
        prior = s["level2Review"]
        n = prior["anomaly"]["strokeIndex"]
        if (type(n) is not int or not 0<n<index or prior["stopAcknowledged"] is not True
                or prior["finalReview"]["state"]!="verified"):
            return False
    port = last.get("portId")
    if (last.get("type") != "dispense" or last.get("phase") not in ("delivery","wash","chip_rinse")
            or s["phase"] != last["phase"] or last.get("pistonToUl") != 0
            or not (s["stepId"] == last["stepId"] == step["id"])
            or s.get("lastCompletedStepId") != (steps[-2]["id"] if len(steps)>1 else None)
            or not _int(s["strokeIndex"],index) or type(port) is not int or not 1<=port<=8
            or not _int(s["valvePort"],port) or not _int(s["interruptedPort"],port)
            or not _int(s["requestedTargetUl"],0) or s["requestedRateUlMin"] != last["flowUlMin"]):
        return False
    speed = int(last["flowUlMin"] / 60)
    a, stop, check = s["positionAnomaly"], s["postStopReadback"], s["postStopReview"]
    legacy = port == 1 and last["phase"] == "delivery"
    prefix = "p1" if legacy else "port"
    proof, monitor = a[prefix+"Endpoint"], s[prefix+"Monitoring"]
    hit = check["last"]
    return (last["flowUlMin"] in (60,120) and _int(a["raw"],26844) and _int(a["targetRaw"],0)
            and _int(a["port"],port) and a["stepId"] == s["stepId"]
            and _int(a["strokeIndex"],index) and _int(a["speed"],speed)
            and type(a["motion"]) is int and a["motion"] in (0,1)
            and _int(proof["strokeIndex"],index) and _int(proof["motion"],1)
            and _int(proof["positionUl"],0) and _int(proof["targetUl"],0)
            and _int(proof["speed"],speed) and proof["sampleAt"] == s["lastPumpSampleAt"]
            and type(a["movingAtTargetSamples"]) is int and a["movingAtTargetSamples"] >= 2
            and stop.get("reportedStopped") is True and _int(stop["samples"],2)
            and _int(stop["pumpMotion"],0) and not stop.get("error") and not stop.get("errorClass")
            and check["state"]=="mismatch" and check["errorClass"]=="ZeroMismatch"
            and _int(check["port"],port) and _int(check["speed"],speed)
            and _int(hit["raw"],26844) and _int(hit["targetRaw"],0)
            and _int(hit["motion"],0) and _int(hit["speed"],speed)
            and type(monitor["observations"]) is int and monitor["observations"]>0
            and not monitor.get("verification"))


def classify(project, status):
    """For the end screen and offline regression, never a control decision."""
    try:
        if status.get("state") == "completed":
            # The existing completion path owns success. Do not convert a
            # damaged/missing completion archive or a partial record.
            if (status.get("archiveState","complete")=="complete" and not status.get("error")
                    and not status.get("recoveryRequired") and not status.get("storageError")
                    and status.get("lastCompletedStepId")==project["steps"][-1]["id"]):
                return "completed"
        elif _eligible(project, status):
            return ENDED
    except (KeyError, IndexError, TypeError, ValueError, ArithmeticError, AttributeError, RecursionError):
        pass
    return None


def saved(s):
    """Present only after fsync + the interrupted journal seal, in a live session."""
    return bool(s.get("state") == "fault" and s.get("scheduleOutcome") == ENDED
                and s.get("scheduleSaved") is True and s.get("recoveryRequired") is True
                and s.get("archiveState")=="incomplete" and s.get("runId")
                and not any(s.get(k) for k in ("restarted","storageError","powerWarning",
                     "postStopWarning","autoP8HomeUnconfirmed","autoP8Homing","stopError")))
