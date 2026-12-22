"""Read-only labels for stroke verification and independent post-STOP evidence.

Keep register words out of volume fields. No UI result is a recovery decision.
"""
from datetime import datetime

import endpoint066
import poststop066
import zero064


def _number(value, high=65535, low=0):
    return value if type(value) is int and low <= value <= high else None


def comm_count(s):
    """Display only. A summary count is never authorization or release evidence."""
    return _number(s.get("autoCommResumeCount"), 10000, 1) or 0


def diverted_count(s):
    return _number(s.get("autoP1WasteCount"), 10000, 1) or 0


def comm_note(T, s):
    count = comm_count(s)
    routed = diverted_count(s)
    if routed:
        also = T(f"另有 {count} 次通訊異常續跑。", f"Also {count} communication resumes. ") if count else ""
        return T(f"P1 轉 P8 復原 {routed} 次。",f"P1 to P8 recovery × {routed}. ") + also + T(
            "相關排液量待核實，請勿依估計量補液。","Delivery unverified. Do not top up from estimates.")
    if not count:
        return ""
    return T(f"通訊異常後自動續跑 {count} 次。相關行程的實際排液量待核實，請勿依估計量補液。",
             f"Automatic resumes after communication faults: {count}. Actual volumes for these discharges "
             "are unverified. Do not top up from estimates.")


def _stamp(item):
    try:
        t = datetime.fromisoformat(item["time"])
        if t.tzinfo:
            return "   ·   " + t.astimezone().strftime("%H:%M:%S.%f")[:-3]
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        pass
    return ""


def _record(s, key):
    """Apply the archive rules to cached, restarted and live terminal records."""
    if not s.get(key):
        return {}
    clean = {}
    if key == "postStopPosition":
        poststop066.restore(s, clean)
    else:
        zero064.restore(s, clean)
    return clean.get(key, {})


def volume_note(T, s, details=False):
    """Distinguish accepted endpoints from earlier transient differences."""
    if not s.get("lastVolumeWarning"):
        return ""
    clean = {}
    endpoint066.restore(s, clean)
    row = clean.get("lastVolumeWarning")
    if not row:
        return ""
    n = clean["volumeWarningCount"]
    stroke, port = row["strokeIndex"], row["port"]
    delta = f"{row['deltaUl']:+d}"
    if row.get("accepted"):
        request, actual = row["requestedUl"], row["finalUl"]
        title = T(f"P{port} 抽液設定 {request} µL，依柱塞位置採用 {actual} µL（{delta} µL）。",
                  f"P{port} draw requested {request} µL. Using piston position {actual} µL ({delta} µL).")
        if not details:
            return title
        return title + "\n" + T(
            f"行程 {stroke}，容許誤差 ±{row['toleranceUl']} µL。原目標已解除，連續 3 次回報位置與目標一致且停止。累計提示 {n} 次。實際液量仍須另行確認。",
            f"Stroke {stroke}, ±{row['toleranceUl']} µL. Old target released. Position and target matched at rest on 3 reads. {n} notices. Verify actual volume separately.")
    title = T(f"抽液時柱塞位置偏差 {n} 次。最近一次為行程 {stroke}（P{port}），初讀差 {delta} µL。",
              f"Piston position deviations on draw ({n}). Latest on stroke {stroke} (P{port}), initial difference {delta} µL.")
    if not details:
        return title + T("複核後已到位。", " Position rechecked at target.")
    return title + "\n" + T("初讀 / 目標", "First reading / target") + (
        f"  {row['positionUl']} / {row['requestedUl']} µL   ·   " +
        T("容許差", "Tolerance") + f" ±{row['toleranceUl']} µL   ·   " +
        T("複核位置", "Rechecked position") + f" {row['finalUl']} µL" +
        T("。實際液量仍須另行確認。", ". Verify actual volume separately."))


def zero(s):
    r = s.get("zeroReview")
    if not isinstance(r, dict) or r.get("state") != "checking":
        return _record(s, "zeroReview")
    # In-flight counts are never restored as a completed review.
    if (s.get("state") == "running" and s.get("pumpVerification") == "reviewing_zero"
            and _number(r.get("samples"), 3) is not None and _number(r.get("raw"), 32766, 251)
            and _number(r.get("port"), 8, 1) and _number(r.get("strokeIndex"), 10000, 1)
            and _number(r.get("targetRaw")) == 0 and _number(r.get("motion")) == 0
            and isinstance(r.get("stepId"), str) and 0 < len(r["stepId"]) <= 256):
        return r
    return {}


def active(s):
    """Match this stroke only. A retained result may refer to another rinse cycle."""
    if s.get("state") != "running" or s.get("motion") != "dispense":
        return {}
    r = zero(s)
    if (not r or r["stepId"] != s.get("stepId") or r["strokeIndex"] != _number(s.get("strokeIndex"))
            or r["port"] != _number(s.get("motionPort")) or _number(s.get("requestedTargetUl")) != 0):
        return {}
    if r["state"] == "checking" and s.get("pumpVerification") == "reviewing_zero":
        return r
    if (r["state"] == "verified" and s.get("pumpVerification") == "verified"
            and all(_number(s.get(k)) == 0 for k in ("pumpPositionUl", "pumpTargetUl", "pumpMotion"))):
        return r
    return {}


def caption(T, r, live=False):
    if r["state"] == "verified":
        label = T("零點位置已核實", "Zero position verified")
    elif live and r["state"] == "checking":
        label = T("唯讀核對零點", "Read-only zero check")
    else:
        label = T("零點位置未核實", "Zero position unconfirmed")
    return label + f" {r['samples']}/3"


def zero_note(T, s):
    r = zero(s)
    if not r:
        return ""
    stroke, port, raw = r["strokeIndex"], r["port"], r["raw"]
    where = T(f"行程 {stroke} · P{port} · 位置原始值 {raw}", f"Stroke {stroke} · P{port} · Raw position {raw}")
    label = caption(T, r, bool(active(s)))
    if r["state"] == "verified":
        label += T("。僅核實位置，實際液量仍須另行確認。", ". Verify the actual volume separately.")
    return where + _stamp(r) + "   ·   " + label


def fault_motion(T, item):
    """The motion register in the anomalous sample predates all STOP evidence."""
    value = _number(item.get("motion"), 1)
    if value == 1:
        return T("異常當時回報運動中（1）", "Moving at the anomalous reading (1)")
    if value == 0:
        return T("異常當時回報停止（0），未核實停穩", "Stopped flag at the anomaly (0). Stop unconfirmed")
    return ""


def motion(item):
    if not isinstance(item, dict):
        return {}
    return dict(samples=_number(item.get("samples"), 2), pumpMotion=_number(item.get("pumpMotion"), 1),
                reportedStopped=item.get("reportedStopped") is True and not item.get("error"))


def motion_risk(s):
    """A later nonzero flag rules out a stop claim, even in a malformed report."""
    if "postStopPosition" in s:
        clean = {}
        poststop066.restore(s, clean)
        if clean.get("postStopWarning") == "moving" or s.get("postStopWarning") == "moving":
            return "moving"
        if clean.get("postStopWarning") or "postStopPosition" not in clean:
            return "unknown"
    review = s.get("postStopReview")
    last = review.get("last") if isinstance(review, dict) else None
    if isinstance(last, dict) and "motion" in last:
        value = _number(last["motion"], 1)
        if value != 0:
            return "moving" if value == 1 else "unknown"
    if s.get("postStopWarning") in ("moving", "unknown"):
        return s["postStopWarning"]
    return ""


def motion_warning(T, s):
    risk = motion_risk(s)
    if risk == "moving":
        return T("STOP 後末筆仍回報運動，請立即檢查。", "Last post-STOP reading shows motion. Check immediately.")
    if risk == "unknown":
        if "postStopPosition" in s:
            return T("STOP 後機台狀態未核實，請立即檢查。", "Post-STOP status unconfirmed. Check immediately.")
        return T("STOP 後末筆運動值無法辨識，請立即檢查。", "Last post-STOP motion value is unknown. Check immediately.")
    return ""


def _stopped(m):
    return m.get("samples") == 2 and m.get("reportedStopped") and m.get("pumpMotion") == 0


def motion_note(T, s):
    m = motion(s.get("postStopReadback"))
    n = m.get("samples")
    count = f"{n}/2" if n is not None else "—/2"
    if motion_risk(s) and _stopped(m):
        label = T("前兩筆運動值為 0，僅為歷史紀錄", "The earlier two motion values were 0. Historical only")
    elif m.get("pumpMotion") == 1:
        label = T("柱泵仍回報運動，請立即檢查", "Pump still reports motion. Check immediately")
    elif _stopped(m):
        label = T("柱泵回報停止", "Pump reports stopped")
    else:
        label = T("柱泵停機未核實", "Pump stop unconfirmed")
    return T("STOP 後運動回讀 ", "Post-STOP motion ") + count + " · " + label


def post_note(T, s, details=False):
    observation = _record(s, "postStopPosition")
    if observation:
        return _observed_note(T, observation, details)
    r = _record(s, "postStopReview")
    if not r:
        return ""
    port = r["port"]
    outcome = {"verified": T(f"柱塞回報零點，閥位符合 P{port}", f"Pump reports zero. Valve matches P{port}"),
               "incomplete": T("讀值不完整", "Incomplete readings"),
               "mismatch": T("讀值不符", "Readings disagree"),
               "unavailable": T("無法核對", "Unavailable")}[r["state"]]
    label = T("STOP 後位置核對 ", "Post-STOP position ") + f"{r['samples']}/3 · " + outcome
    last = r.get("last")
    if details and last:
        def value(k):
            return str(last.get(k, "—"))
        label += _stamp(r) + "\n" + T("末筆原始值  柱塞 / 目標 ", "Last raw values  Piston / target ")
        label += value("raw") + " / " + value("targetRaw")
        label += T("   ·   速度 / 運動 ", "   ·   Speed / motion ") + value("speed") + " / " + value("motion")
        label += T("   ·   閥位 / 目標 ", "   ·   Valve / target ") + value("valvePort") + " / " + value("valveTarget")
    label += T("   ·   仍須人工核對，流程不會自動繼續。", "   ·   Requires manual review. No automatic resume.")
    return label


def _observed_note(T, r, details):
    """Post-STOP observation is historical even when the readings agree."""
    last = r.get("last") or {}
    title = T("STOP 後位置觀察 ", "Post-STOP position observation ") + f"{r['samples']}/2"
    if r["state"] == "observed":
        title += T("   ·   柱塞 / 目標 ", "   ·   Piston / target ")
        title += f"{last['raw']} / {last['targetRaw']} µL"
        if last["raw"] != last["targetRaw"]:
            title += T("（未到位）", " (off target)")
    else:
        title += "   ·   " + {
            "unavailable": T("無法觀察", "Unavailable"),
            "mismatch": T("讀值不符", "Readings disagree"),
            "incomplete": T("讀值不完整", "Incomplete readings"),
        }[r["state"]]
    if details and last:
        def pair(a,b):
            return f"{last.get(a, '—')} / {last.get(b, '—')}"
        title += _stamp(r) + "\n"
        if r["state"] != "observed":
            title += T("柱塞 / 目標原始值 ", "Raw piston / target ") + pair("raw","targetRaw") + "   ·   "
        title += T("運動值 ", "Motion ") + str(last.get("motion","—"))
        title += T("   ·   閥位 / 目標 ", "   ·   Valve / target ") + pair("valvePort","valveTarget")
    return title + T("。僅供查核，不計入液量，不自動續跑。",
                     ". Diagnostic only. No volume credited or automatic resume.")
