"""Display projection only. Imported records never authorize commands or recovery."""
from datetime import datetime


def _word(n, lo=0, hi=65535):
    return type(n) is int and lo <= n <= hi


def _time(v):
    try:
        return type(v) is str and len(v) <= 48 and datetime.fromisoformat(v).tzinfo is not None
    except (ValueError, OverflowError):
        return False


def _reading(row):
    if type(row) is not dict:
        return {}
    result = {k:row[k] for k in ("raw", "targetRaw", "motion", "speed", "valvePort", "valveTarget")
              if _word(row.get(k))}
    for k in ("pumpAt", "valveAt"):
        if _time(row.get(k)):
            result[k] = row[k]
    return result


def _clean(item, post):
    if type(item) is not dict:
        return
    states = ("verified","incomplete","unavailable","mismatch") if post else ("verified","failed")
    state, n, port = item.get("state"), item.get("samples"), item.get("port")
    if state not in states or not _word(n,0,3) or not _word(port,1,8) or not _time(item.get("time")):
        return
    r = dict(state=state, samples=n, port=port, time=item["time"])
    if not post:
        if not (_word(item.get("raw"),251,32766) and _word(item.get("strokeIndex"),1,10000)
                and type(item.get("stepId")) is str and 0 < len(item["stepId"]) <= 256
                and _word(item.get("targetRaw"),0,0) and _word(item.get("motion"),0,0)):
            return
        r.update({k:item[k] for k in ("raw","strokeIndex","stepId","targetRaw","motion")})
    for k in ("error","errorClass"):
        if type(item.get(k)) is str and len(item[k]) <= 512:
            r[k] = item[k]
    if post and state == "unavailable" and n == 0:
        return r
    if not _word(item.get("speed"),1,2):
        return
    r["speed"] = item["speed"]
    for k in ("elapsedMs", "budgetMs"):
        if type(item.get(k)) in (int,float) and 0 <= item[k] <= 1e9:
            r[k] = item[k]
    if type(item.get("last")) is dict:
        r["last"] = _reading(item["last"])
    rows = item.get("readings")
    if type(rows) is not list or len(rows) != n:
        return
    r["readings"] = [_reading(row) for row in rows]
    for row in r["readings"]:
        if not (row.get("raw") == row.get("targetRaw") == row.get("motion") == 0
                and row.get("speed") == r["speed"] and row.get("valvePort") == row.get("valveTarget") == port
                and "pumpAt" in row and "valveAt" in row):
            return
    if state == "verified" and not (n == 3 and r.get("last") == r["readings"][-1]
            and not r.get("error") and not r.get("errorClass")
            and 0 <= r.get("elapsedMs",-1) <= r.get("budgetMs",-1) <= 750):
        return
    return r


def restore(summary, result):
    """Copy bounded, typed evidence only. No fresh positions or timing authority."""
    counts, n = summary.get("zeroReviewCounts"), summary.get("strokeIndex")
    if (_word(n, 1, 10000) and type(counts) is dict and set(counts) == {"level1","level2"}
            and all(_word(value, 0, n) for value in counts.values()) and 0 < sum(counts.values()) <= n):
        result["zeroReviewCounts"] = counts.copy()
    for key in ("zeroReview","postStopReview"):
        post = key == "postStopReview"
        review = _clean(summary.get(key), post)
        if not review:
            continue
        if post and review["state"] == "verified":
            prior = summary.get("postStopReadback")
            if not (summary.get("stopAcknowledged") is True and type(prior) is dict
                    and prior.get("reportedStopped") is True and _word(prior.get("samples"),2,2)
                    and _word(prior.get("pumpMotion"),0,0) and not prior.get("error")
                    and _word(summary.get("interruptedPort"), review["port"], review["port"])
                    and summary.get("interruptedMotion") == "dispense"):
                continue
        result[key] = review
