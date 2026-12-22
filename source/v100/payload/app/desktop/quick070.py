"""Read-only UI routing for a zero-return interruption.

Historical (including restarted) evidence may request a fresh inspection.
It never clears a marker, issues I/O, authorises a stroke or asserts delivery.
"""
from datetime import datetime

from desktop import position063, verify064
from run_record import validate_run_id

NORMAL, NOTICE, REVIEW, HOLD = range(4)


def home_pending(s):
    """The STOP evidence predates this return. It cannot prove standstill."""
    return isinstance(s, dict) and bool(s.get("autoP8Homing") or s.get("autoP8HomeUnconfirmed"))


def _same_word(a, b):
    return type(a) is int and a == b


def _ordered(stamps):
    try:
        values = [datetime.fromisoformat(s) for s in stamps]
        return all(v.tzinfo for v in values) and all(x <= y for x,y in zip(values, values[1:]))
    except (TypeError, ValueError, OverflowError):
        return False


def _reviewable(s):
    # Use the existing validator for the two motion replies, three complete
    # post-stop pairs, deadlines and final observation. An older valid result
    # is never a reason to overlook a later motion or a missing sample.
    if not (s.get('faultDevice') == 'pump' and s.get('interruptedMotion') == 'dispense'
            and s.get('mode') == 'hardware-position-derived' and s.get('state') == 'fault'
            and s.get('pumpVerification') == 'out_of_range'
            and s.get('stopAttempted') is True and s.get('stopAcknowledged') is True
            and _same_word(s.get('requestedTargetUl'), 0)
            and not any(s.get(k) for k in ('stopError','stopWritePrevented','storageError',
                        'powerWarning','faultTransaction','postStopWarning','postStopPosition',
                        'recoveryEventsDamaged','recoveryEvents','zeroReview','level2Review','level2Blocked','primeCount'))
            and not verify064.motion_risk(s)):
        return False
    try:
        validate_run_id(s.get('runId'))
    except ValueError:
        return False
    r = verify064._record(s,'postStopReview')
    a = s.get('positionAnomaly')
    if (r.get('state') != 'verified' or type(a) is not dict or
            not _same_word(s.get('valvePort'),r['port']) or not _same_word(a.get('port'),r['port']) or
            not s.get('stepId') or type(s['stepId']) is not str or s['stepId'] != a.get('stepId') or
            type(s.get('strokeIndex')) is not int or not 1 <= s['strokeIndex'] <= 10000 or
            not _same_word(a.get('strokeIndex'),s['strokeIndex']) or not _same_word(a.get('capacityUl'),250) or
            not _same_word(a.get('raw'),26844)):
        return False
    # Single-position aborts intentionally lack a target and motion flag.
    # Only the independent post-STOP evidence may support review in this case.
    if a.get('targetRaw') is None:
        if not (a.get('motion') is None and
                (a.get('singlePositionOnly') is True or s.get('restarted') is True)):
            return False
    elif not (_same_word(a['targetRaw'],0) and type(a.get('motion')) is int
              and a['motion'] in (0,1) and _same_word(a.get('speed'),r['speed'])):
        return False
    # Infusion plans may express the exact rate as 60.0 or 120.0. Only the
    # hardware register itself must be an integer.
    if 'requestedRateUlMin' in s:
        rate = s['requestedRateUlMin']
        if type(rate) not in (int,float) or rate != r['speed'] * 60:
            return False
    stamps = [a.get('time'),s.get('stopRequestedAt'),s.get('stopResultAt'),
              s['postStopReadback'].get('time'),r['time']]
    stamps.extend(row[k] for row in r['readings'] for k in ('pumpAt','valveAt'))
    return (_ordered(stamps) and
            len({datetime.fromisoformat(row['pumpAt']) for row in r['readings']}) == 3)


def level(s):
    """A display hint; devices and records still require independent review."""
    if not isinstance(s, dict):
        return NORMAL
    state = s.get('state')
    if home_pending(s):
        return HOLD if s.get("recoveryRequired") else NORMAL
    if s.get('recoveryRequired') is True and state in ('fault','stopped','interrupted'):
        if _reviewable(s):
            return REVIEW
        # A deliberate, uneventful stop keeps its usual review workflow.
        if (state != 'stopped' or position063.anomaly(s) or verify064.motion_risk(s)
                or s.get('stopError') or (s.get('stopAttempted') and not s.get('stopAcknowledged'))):
            return HOLD
    if state in ('running','completed') and not (s.get('recoveryRequired') or s.get('stopAttempted')
            or s.get('stopAcknowledged') or s.get('positionAnomaly') or s.get('stopError')):
        r = verify064.active(s) if state == 'running' else verify064.zero(s)
        if r.get('state') == 'verified':
            return NOTICE
    return NORMAL


def related(s):
    """Only an interrupted automatic out-of-range reading uses this route."""
    return (isinstance(s,dict) and s.get("recoveryRequired") is True and
            s.get("state") in ("fault","stopped","interrupted") and
            (home_pending(s) or bool(position063.anomaly(s)) or s.get("pumpVerification") == "out_of_range"))


def pending_archive(record, key):
    """A previous attempt, even an empty or damaged one, precludes quick release."""
    try:
        validate_run_id(key)
        if (record.runs.is_symlink() or record.marker.is_symlink() or
                not record.interrupted(key)):
            return False
        stamp = record.runs / (key + ".progress.json")
        if stamp.is_symlink() or not stamp.is_file():
            return False
        try:
            (record.runs / (key + ".recovery.jsonl")).lstat()
        except FileNotFoundError:
            return True
    except (OSError, ValueError, AttributeError):
        return False
    return False


def proof(s, runner):
    """Verify the sealed journal on the worker, before inspection and again
    before passing control to the original, independently guarded unlock.
    """
    from desktop import progress070
    if level(s) != REVIEW:
        return None
    key, record = s["runId"], runner.record
    if not pending_archive(record,key):
        return None
    try:
        view = progress070.inspect(record,key)
        if not progress070.valid_epoch(record,view) or view["pending"] is None:
            return None
        saved = dict(view["summary"],runId=key,recoveryRequired=True,mode="hardware-position-derived")
        row = view["rows"][view["pending"]]
        if (level(saved) != REVIEW or row["direction"] != "dispense"
                or row["stepId"] != s["stepId"] or row["index"] != s["strokeIndex"]
                or row["port"] != s["interruptedPort"] or row["requested"] != 0
                or row["rate"] != saved["requestedRateUlMin"]
                or position063.anomaly(saved) != position063.anomaly(s)
                or any(saved.get(k) != s.get(k) for k in (
                    "stepId","strokeIndex","phase","interruptedPort","stopRequestedAt",
                    "stopResultAt","postStopReview","postStopReadback"))):
            return None
        if pending_archive(record,key):
            return view["proof"], view["epoch"], view["manual"]
    except (OSError, AttributeError, ValueError, TypeError, KeyError, IndexError, OverflowError, RecursionError):
        pass
    return None


def fresh(s, app, r, receipt=None):
    """A narrower UI filter on top of the ordinary, freshly read unlock option."""
    if (level(s) != REVIEW or app.wiring != 'isolated' or not r or r.kind != 'run'
            or r.can_unlock is not True or r.x1 is not True or r.original_port is not None
            or not _same_word(r.port,s['interruptedPort'])
            or not all(_same_word(n,0) for n in (r.position,r.target,r.motion,r.alarm))):
        return False
    ev = r._evidence
    if (not ev or ev.runner is not app.runner or ev.route_token or ev.p0_token or ev.offline
            or not receipt or receipt[0]["runId"] != s["runId"]
            or ev.service_token != (None,receipt[1])
            or not pending_archive(app.runner.record,s["runId"])):
        return False
    status = app.status
    return (ev.check.run_id == s['runId'] == status.get('runId')
            and ev.check.port == r.port and ev.speed == s['postStopReview']['speed']
            and level(status) == REVIEW and all(status.get(k) == s.get(k) for k in (
                'stepId','strokeIndex','interruptedPort','positionAnomaly','stopRequestedAt',
                'stopResultAt','postStopReview','postStopReadback','interruptedConnection')))


def label(T, value):
    return {NOTICE:T("第一級  ·  唯讀核對通過", "Level 1  ·  Read-only check passed"),
            REVIEW:T("第二級  ·  待現場核對", "Level 2  ·  On-site check required"),
            HOLD:T("第三級  ·  保留鎖定", "Level 3  ·  Locked")}.get(value,'')


def help_text(T):
    return T("如有異常發熱、異音、漏液，或無法確認溫度與停機狀態，請保留鎖定、停用並依現場程序處理。",
             "If overheating, unusual noise, leaks or uncertain temperature or stop, keep locked, suspend use and follow site procedures.")


def offer(parent, app, run_id=None):
    """Show the review entry only when a saved, eligible record exists."""
    if app.busy() or app.status.get('recoveryRequired'):
        return
    from desktop import plan070
    from desktop.widgets import button
    if plan070.offer(app,run_id):
        def review():
            if not app.busy() and not app.status.get('recoveryRequired'):
                plan070.open_review(app,run_id)
        b = button(parent,app.T("檢視行程與剩餘草稿","Review strokes and remaining draft"),
                   review,"primary" if run_id else "normal")
        b.pack(fill='x',pady=(6,5))
        return b
