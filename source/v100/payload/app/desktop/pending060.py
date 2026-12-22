"""Guided Hard Return for an interrupted 0.5.2 run or manual stroke.

No raw writes or lock manipulation here. The old guarded workers own every
frame, receipt, and release. The preflight dialog authorizes one P8 selection
(if needed) and one conditional Hard Return. Only a separate, post-motion
operator observation may sign the 0.5.2 physical-stop and zero review.
"""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

import manual034
import pump036
import service_guard
from desktop import rc_recover as rc, rc_route, recovery051 as home, waste052


def _args(project, wiring, folder, runner, cancel, lang):
    # A 0.5.2 automatic job could pair the original USB adapters just for
    # its run. Restore their expected IDs for comparison, never their ports.
    config = deepcopy(project["hardware"])
    original = runner.snapshot().get("interruptedConnection") or {}
    if (wiring == "isolated" and "usbPairing" not in config and original.get("usbPairing")
            and all(original.get(k) == config.get(k) for k in ("pump", "valve"))):
        config["usbPairing"] = deepcopy(original["usbPairing"])
    return config, wiring, Path(folder), runner, cancel, lang


def _saved_waste(r):
    """A live P8 assignment cannot override a different original run map."""
    ev = r._evidence
    if r.kind == "manual":
        return rc_route._manual(r, r.port)
    if r.kind != "run":
        return False
    record, uid = ev.runner.record, ev.check.run_id
    try:
        ids = record.read_identities(uid)
        path = record.runs / (uid + ".snapshot.json")
        raw = path.read_bytes()
        digest = (record.runs / (uid + ".snapshot.sha256")).read_bytes()
        run = json.loads(raw)
        original = run["projectSnapshot"]
        return (not path.is_symlink() and sha256(raw).hexdigest().encode("ascii") == digest
                and run["runId"] == uid and ids == {"pump": list(ev.check.pump), "valve": list(ev.check.valve)}
                and waste052.mapped(original, original["hardware"])
                and original["hardware"].get("usbPairing") == ev.check.binding
                and pump036._capacity(original["hardware"], rc_route._english) == ev.check.capacity)
    except (AttributeError, OSError, TypeError, KeyError, ValueError, RecursionError):
        return False


def _eligible(project, args, r):
    config, wiring, folder, runner, _, _ = args
    ev = r._evidence
    if (wiring != "isolated" or not ev or ev.runner is not runner or ev.offline
            or ev.check.standalone or ev.check.pump[2] != 512
            or r.motion or r.alarm or service_guard.pending(folder) or ev.service_token[0] is not None
            or not waste052.mapped(project, config) or not _saved_waste(r)):
        return False
    if r.port == 0:
        return rc_route.eligible(r) and not rc_route.attempted(folder, r)
    if r.port in range(1, 8):
        return "p8_home" in waste052.choices(project, wiring, folder, r)
    if r.port != 8 or "home" not in home.options(config, wiring, folder, r):
        return False
    if r.kind == "run" and not ev.route_token:
        state = runner.snapshot()
        if state.get("valvePort") != 8 or state.get("interruptedMotion") == "select":
            return False
    # A service already at zero can still have an original, unarchived
    # interruption. A shortcut must not repeat it. Use read-only review.
    return bool(r.position or r.target)


def _view(r, pending, eligible=False):
    return dict(port=r.port, valve_target=r.port, position=r.position, target=r.target,
                alarm=r.alarm, moving=bool(r.motion), speed=r._evidence.speed, x1=r.x1,
                kind=r.kind, phase="pending" if pending else "idle", blocked=pending,
                can_reset=eligible, detail=r.detail, trace=r.trace, _reading=r)


def inspect_pending(project, wiring, folder, runner, cancel, lang):
    """Read fresh paired samples. Eligibility is informational, never authority."""
    args = _args(project, wiring, folder, runner, cancel, lang)
    r = rc.inspect(*args)
    active = r.kind != "idle" or service_guard.pending(folder)
    result = _view(r, active, _eligible(project, args, r))
    if active and not result["can_reset"]:
        tr = pump036.Report(lang).tr
        result["detail"] = r.detail + tr(" 請到「檢查與復原」核對原紀錄。",
                                         " Review the original record in Recovery.")
    return result


def _same_pair(a, b):
    first, second = a._evidence, b._evidence
    x, y = first.check, second.check
    return (first.runner is second.runner and first.offline is second.offline
            and x.binding == y.binding and x.pump == y.pump and x.valve == y.valve
            and x.capacity == y.capacity and not y.standalone)


def reset_pending(project, wiring, folder, runner, cancel, lang, previous, progress,
                  *, confirmed=False, confirm_zero=None):
    """Execute only the explicitly approved guarded recovery; no implicit retry.

    confirmed must authorize original wiring, identity, stop, priming, safe
    unpressurized routing, the open P8 waste line, and the non-interruptible
    Hard Return. confirm_zero is the UI's subsequent physical review.
    """
    tr = pump036.Report(lang).tr
    if (confirmed is not True or not callable(confirm_zero) or not isinstance(previous, dict)
            or previous.get("can_reset") is not True or previous.get("blocked") is not True
            or type(previous.get("_reading")) is not rc.Reading):
        raise ValueError(tr("尚未確認本次復位，或需先至「檢查與復原」核對中斷紀錄。",
                            "Confirm this return or review the interruption in Recovery first."))
    args = _args(project, wiring, folder, runner, cancel, lang)
    config, _, folder, _, _, _ = args
    tell = progress if progress is not None else lambda text: None
    changed = tr("設備、位置或中斷紀錄已變更。請至「檢查與復原」重新核對，勿重送。",
                 "Device, position or interruption changed. Recheck in Recovery. Do not retry.")
    r = rc.inspect(*args)
    if (not _eligible(project, args, r) or any(previous.get(k) != value
            for k, value in _view(r, True, True).items() if k not in ("detail", "trace"))):
        raise ValueError(changed)

    if r.port != 8:
        tell(tr(f"正在切換 P{r.port} → P8，核對閥位及柱塞位置。",
                f"Selecting P{r.port} → P8 and checking the valve and plunger."))
        controls = dict(confirmed=confirmed, pressure_clear=confirmed, waste_clear=confirmed, allow_x1=r.x1)
        if r.port == 0:
            rc_route.select_waste(*args, r, **controls)
        else:
            waste052.perform(*args, r, action="p8_home", primed=confirmed, project=project, **controls)
        arrived = rc.inspect(*args)
        if (arrived.port != 8 or not _same_pair(r, arrived) or r.kind != arrived.kind
                or r._evidence.markers != arrived._evidence.markers
                or r._evidence.service_token != arrived._evidence.service_token
                or (r.position, r.target, r._evidence.speed) !=
                   (arrived.position, arrived.target, arrived._evidence.speed)
                or not _eligible(project, args, arrived)):
            raise ValueError(changed)
        r = arrived

    tell(tr("P8 已核對。即將強制復位，指令送出後無法中斷。請在場監看。",
            "P8 verified. Hard Return cannot be stopped once issued. Stay with the equipment."))
    manual034._wait(cancel, tr)
    if not _eligible(project, args, r):
        raise ValueError(changed)
    controls = dict(confirmed=confirmed, primed=confirmed, allow_x1=r.x1, waste_port=8, project=project)
    home.perform(*args, r, action="home", home_understood=confirmed, **controls)
    tell(tr("正在核對 P8、停止狀態與零點。", "Verifying P8, stopped state and zero."))
    zero = rc.inspect(*args)
    if (not _same_pair(r, zero) or r.kind != zero.kind or zero.port != 8
            or r._evidence.markers != zero._evidence.markers
            or r._evidence.route_token != zero._evidence.route_token
            or zero.position or zero.target or zero.alarm or zero.motion
            or home.options(config, wiring, folder, zero) != ("resolve",)
            or home._load(folder, zero)["action"] != "home"):
        raise ValueError(changed)
    manual034._wait(cancel, tr)
    if confirm_zero() is not True:
        raise ValueError(tr("尚未確認實際停機及零點。保留鎖定，請至「檢查與復原」唯讀核對，勿重送。",
                            "Stop and zero not confirmed. Lock retained. Use read-only Recovery. Do not retry."))
    manual034._wait(cancel, tr)
    if not waste052.mapped(project, config):
        raise ValueError(changed)
    home.perform(*args, zero, action="resolve", zero_known=True, **controls)
    end = rc.inspect(*args)
    if (not _same_pair(zero, end) or end.kind != "idle" or end.position or end.target
            or end.motion or end.alarm or end.port != 8 or service_guard.pending(folder)
            or runner.snapshot().get("recoveryRequired")):
        raise ValueError(changed)
    return _view(end, False)
