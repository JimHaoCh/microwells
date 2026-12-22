"""Bounded, read-only endpoint checks for paired X1 runs."""
def tolerance(config):
    value = config.get("volumeToleranceUl", 2)
    if type(value) is not int or value not in (0, 2, 3):
        raise ValueError("Invalid automatic volume tolerance.")
    return value


# 26 ms typical in the archived run. This is a probe budget, not time
# added to the 750 ms observation window or to the movement deadline.
PROBE_SECONDS = .100


def can_recheck(driver, transaction, previous, target, port, status):
    import threading
    tx = driver.trace[-1] if driver.trace else {}
    reg = transaction.get("register")
    if not (driver._x1 and driver._ready and not driver._review_only
            and not driver._split_pump and not driver.position_excursion
            and driver._owner == threading.get_ident()
            and set(driver._stroke_buses) == {"valve", "pump"}
            and transaction.get("function") == 3 and transaction.get("noReply") is True
            and transaction.get("count") == 2 and reg in (3,7)
            and tx.get("errorClass") == "NoResponse"
            and (tx.get("txBytes"),tx.get("rxBytes")) == (8,0)
            and tx.get("port") == driver.config["pump"]["port"]
            and (tx.get("function"),tx.get("register"),tx.get("count")) == (3,reg,2)
            and port in range(1,9) and status.get("valvePort") == port == status.get("motionPort")
            and status.get("motion") in ("aspirate","dispense")
            and status.get("pumpPositionUl") == previous
            and status.get("pumpTargetUl") == status.get("requestedTargetUl") == target
            and 0 <= previous <= 250 and abs(previous-target) <= 3
            and (previous == target or status.get("pumpMotion") == 1)):
        return False
    if reg == 3:
        return driver._position_pair is None
    # A speed/motion timeout must not hide a changed target, reversed
    # trajectory, or an out-of-range position observed just before it.
    pair = driver._position_pair
    return bool(pair and pair[1] == target and min(previous,target) <= pair[0] <= max(previous,target))


def restore(summary,result):
    """Small display-only copy. Never used by execution, release or recovery."""
    tol = summary.get("volumeToleranceUl")
    if type(tol) is not int or tol not in (0,2,3):
        return
    result["volumeToleranceUl"] = tol
    for name in ("volumeWarningCount","positionReadRetries"):
        value = summary.get(name)
        if type(value) is int and 0 <= value <= 10000:
            result[name] = value
    w = summary.get("lastVolumeWarning")
    if not (type(w) is dict and result.get("volumeWarningCount") and tol
            and isinstance(w.get("stepId"),str) and 0 < len(w["stepId"]) <= 256):
        return
    keys = ("strokeIndex","port","requestedUl","positionUl","deltaUl","toleranceUl","finalUl")
    accepted = w.get("accepted") is True
    if accepted:
        if (type(w.get("controllerTargetUl")) is not int or w["controllerTargetUl"] != w.get("positionUl")
                or type(w.get("motion")) is not int or w["motion"] != 0
                or type(w.get("matchingSamples")) is not int or w["matchingSamples"] != 3):
            return
        keys += ("controllerTargetUl","motion","matchingSamples")
    elif "accepted" in w:
        return
    if (all(type(w.get(k)) is int for k in keys)
            and 0 < w["strokeIndex"] <= 10000 and 1 <= w["port"] <= 8
            and 0 < w["positionUl"] <= 250 and 0 < w["requestedUl"] <= 250
            and w["finalUl"] == (w["positionUl"] if accepted else w["requestedUl"])
            and w["positionUl"] - w["requestedUl"] == w["deltaUl"]
            and 0 < abs(w["deltaUl"]) <= tol == w["toleranceUl"]):
        result["lastVolumeWarning"] = {k:w[k] for k in ("stepId",*keys)}
        if accepted:
            result["lastVolumeWarning"]["accepted"] = True
