"""Optional idle X1 read-only comparison. Never contributes proof to a run or release."""
from contextlib import ExitStack
from copy import deepcopy
from threading import Event

import executor
from desktop import VERSION
from manual034 import PENDING, PUMP_PENDING, _bindings


def compare(runner, config, wiring, cancel):
    """Proof of matching reads at rest only, not a test of endpoint dynamics."""
    if wiring != "isolated" or runner.record is None:
        raise executor.ExecutionError(executor.X1_INVALID)
    record = runner.record

    def guard():
        if cancel.is_set():
            raise InterruptedError("A/B cancelled.")
        runner._require_service_clear()
        if (runner.status.get("recoveryRequired") or any(
                p.exists() or p.is_symlink() for p in (record.marker,
                record.directory / PUMP_PENDING, record.directory / PENDING))):
            raise executor.ExecutionError(executor.RECOVERY_NOTICE)

    with runner.lock:
        runner._require_inactive()
        guard()
        runner._acquire()
        try:
            guard()
            # X1 setup can use transient USB pairing. Keep the snapshot
            # private to this read, never authorize motion or edit the draft.
            config = deepcopy(config)
            executor.validate_connection(config, wiring)
            config["usbPairing"] = _bindings(config)
            driver = executor.SerialDriver(config)
            driver.x1_review_only()
            driver._strict_readback = True
            driver.monitor(driver._clock, guard)
            with driver.read_window(driver._clock()+executor.READ_WINDOW):
                driver.identify()
            rows = []
            with ExitStack() as stack:
                pump, valve = (stack.enter_context(driver.client(role)) for role in ("pump","valve"))
                for label in ("A","B","A"):
                    with driver.read_window(driver._clock()+executor.MONITOR_INTERVAL):
                        guard()
                        driver._check_pairing()
                        driver._check_identity(valve, "valve")
                        port, goal = driver._read(valve, 1, 2)
                        if port != goal or port not in range(1,9) or (rows and port != rows[0]["port"]):
                            raise executor.ExecutionError(executor.VALVE_CHANGED)
                        driver._check_identity(pump, "pump")
                        if label == "A":
                            pos, target = driver._read(pump, 3, 2)
                            speed, motion = driver._read(pump, 7, 2)
                        else:
                            pos, target, speed, motion = (driver._read(pump, reg, 1)[0]
                                                          for reg in (3,4,7,8))
                        rows.append(dict(method=label, position=pos, target=target, speed=speed,
                                         motion=motion, port=port, at=executor.utc_time()))
                        for bus in (pump, valve):
                            bus.require_quiet()
                        if (motion != 0 or pos != target or pos > 250
                                or pos != rows[0]["position"]
                                or speed != rows[0]["speed"]):
                            break
                driver._check_pairing()
                guard()
            return dict(version=VERSION, atRestOnly=True, readings=rows, matched=len(rows)==3 and
                        all(r['motion']==0 and r['position']==r['target']==rows[0]['position']<=250
                        and r['speed']==rows[0]['speed'] for r in rows))
        finally:
            runner._release()


def start(app, ready, parent, report, raw):
    from desktop import shell040, widgets
    from desktop.devices import x1_candidate
    tr = app.T
    if not ready():
        return
    cfg = deepcopy(app.project["hardware"])
    wiring = app.wiring
    if (getattr(app, "preview", True) or shell040.unresolved(app)
            or not x1_candidate(cfg, wiring)):
        app.error(tr("請先確認雙 USB 設定並完成待核對操作。","Check both USB settings and resolve pending actions first."))
        return
    cancel = Event()
    app.test_cancel = cancel
    app.read_only071 = True
    raw.pack_forget()
    report.configure(text=tr("A/B 唯讀比較中…","Comparing A/B reads…"), fg=widgets.MUTED)
    report.pack(fill="x", pady=(3,0))

    def job():
        try:
            return compare(app.runner, cfg, wiring, cancel)
        except Exception as exc:
            return exc

    def finish(result):
        app.test_cancel = None
        app.read_only071 = False
        app.indicate()
        if not parent.winfo_exists():
            return
        ok = not cancel.is_set() and isinstance(result,dict) and result['matched']
        if cancel.is_set():
            msg=tr("已取消 A/B 唯讀比較。","A/B comparison cancelled.")
        elif isinstance(result,Exception):
            msg=tr("無法完成唯讀比較。","Read-only comparison incomplete. ") + str(result)
        else:
            msg=(tr("三輪讀值一致，僅供靜止狀態診斷。","All three reads agree at rest only.")
                 if ok else tr("讀值有差異或未停穩，已停止比較。","Mismatch or motion. Comparison stopped."))
            lines=[tr("位置／目標、速度原始值、運動值、閥位","Position / target, raw speed, motion, valve")]
            lines += [f"{r['method']}   {r['position']} / {r['target']} µL    {r['speed']}    {r['motion']}    P{r['port']}"
                      for r in result['readings']]
            raw.configure(text="\n".join(lines))
            raw.pack(fill="x",pady=(6,0))
        report.configure(text=msg, fg=widgets.TEAL if ok else widgets.AMBER)
    app.io(job,finish)
    if not app.pending:
        app.test_cancel = None
        app.read_only071 = False
