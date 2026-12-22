"""Display-only classification of out-of-range automatic pump readings.

Never interpret an old raw value or the previous in-range sample as a
measurement of present position. This module does not authorise motion.
"""
_CAPACITY = 250  # The only supported automatic pump. Never trust a larger archive field.


def _word(value):
    return value if type(value) is int and 0 <= value <= 65535 else None


def _outside(value, capacity):
    return value is not None and (type(value) not in (int, float) or not 0 <= value <= capacity)


def anomaly(s):
    """A sanitised diagnostic for the indicated stroke, or None."""
    if not isinstance(s, dict):
        return None
    raw, target = s.get("pumpPositionUl"), s.get("pumpTargetUl")
    item = s.get("positionAnomaly")
    # Older archives stored the anomalous word directly in a volume field.
    # A stale or mismatched nested record cannot override the current sample.
    if not isinstance(item, dict) or any(
            s.get(k) is not None and item.get(k) is not None and
            (type(s[k]) is not type(item[k]) or s[k] != item[k])
            for k in ("stepId", "strokeIndex")):
        item = {}
    cap = item.get("capacityUl")
    if type(cap) not in (int, float) or not 0 < cap <= _CAPACITY:
        cap = _CAPACITY
    if not (_outside(item.get("raw"), cap) or _outside(item.get("targetRaw"), cap)):
        if not (_outside(raw, cap) or _outside(target, cap)):
            return None
        item = dict(raw=raw, targetRaw=target)
    last = _word(item.get("lastValidUl"))
    last_target = _word(item.get("lastValidTargetUl"))
    samples = item.get("movingAtTargetSamples")
    if type(samples) is not int or not 0 <= samples <= 1000000:
        samples = None
    return dict(movingAtTargetSamples=samples, raw=_word(item.get("raw")), targetRaw=_word(item.get("targetRaw")),
                capacityUl=cap, lastValidUl=None if _outside(last, cap) else last,
                lastValidTargetUl=None if _outside(last_target, cap) else last_target,
                time=item.get("time"), lastValidAt=item.get("lastValidAt"),
                motion=_word(item.get("motion")), port=item.get("port"),
                stepId=item.get("stepId"), strokeIndex=item.get("strokeIndex"))


def short_notice(s, T, compact=False):
    """Compact displays conceal both the anomalous word and any stale fallback."""
    info = anomaly(s)
    if not info:
        return ""
    pos, target, cap = info["raw"], info["targetRaw"], info["capacityUl"]
    if _outside(pos, cap) and _outside(target, cap):
        label = T("柱塞位置及目標超出量程", "Position and target out of range")
        value = f"{pos} / {target}"
    elif _outside(pos, cap):
        label = T("柱塞位置超出量程", "Plunger position out of range")
        value = str(pos)
    elif _outside(target, cap):
        label = T("柱塞目標超出量程", "Pump target out of range")
        value = str(target)
    else:
        return T("柱塞讀值無效", "Invalid pump reading")
    return label if compact else label + T(f"（原始值 {value}）", f" (raw {value})")
