"""Worker-local RTU tail for diagnostics. Never an interlock or a source of truth."""
from collections import deque
from datetime import datetime, timezone
import re
import threading
from time import perf_counter_ns, time_ns

LIMIT = 128
_local = threading.local()


def start():
    """Reset at the start of an automatic run, before the first identification."""
    _local.tail = deque(maxlen=LIMIT)
    _local.seq = 0
    _local.observer = None
    _local.dispenses = None


def active():
    return getattr(_local, "tail", None) is not None


def begin():
    """Take two timestamps only. Formatting and validation wait until finish()."""
    if getattr(_local, "tail", None) is not None:
        return (time_ns(), perf_counter_ns(), bytearray())


def end(token, port, request, sent, result):
    """Append only transactions that reached serial.write, including uncertain writes."""
    if token is not None:
        start_ns, tick, data = token
        elapsed = perf_counter_ns() - tick
        _local.seq += 1
        row = (_local.seq, start_ns, time_ns(), elapsed, port, bytes(request), sent, data, result)
        _local.tail.append(row)
        dispenses = getattr(_local, "dispenses", None)
        if dispenses is not None:
            try:
                dispenses.add(row, tick)
            except Exception:
                dispenses.lost = True
        observer = getattr(_local, "observer", None)
        if observer is not None:
            observer.add(row, tick)


def attach_dispenses(recorder):
    _local.dispenses = recorder


def missed():
    dispenses = getattr(_local, "dispenses", None)
    if dispenses is not None:
        dispenses.lost = True
    observer = getattr(_local, "observer", None)
    if observer is not None:
        observer.lost = True


def attach(observer):
    _local.observer = observer


def _stamp(ns):
    sec, frac = divmod(ns, 1_000_000_000)
    return datetime.fromtimestamp(sec, timezone.utc).replace(microsecond=frac//1000).isoformat(timespec="microseconds")


def _row(seq, start_ns, end_ns, duration, port, request, sent, data, result):
    known = type(sent) is int and 0 <= sent <= len(request)
    row = dict(seq=seq, txAt=_stamp(start_ns), endAt=_stamp(end_ns), elapsedUs=duration//1000,
               port=port, txHex=request[:sent].hex(" ").upper() if known else None,
               rxHex=data.hex(" ").upper(), result=result)
    if not known or sent != len(request):
        row["requestHex"] = request.hex(" ").upper()
    return row


def snapshot():
    """Serialize without consuming the ring. A failed commit may still require STOP."""
    tail = getattr(_local, "tail", None)
    try:
        return [_row(*record) for record in tail] if tail else []
    except Exception:
        # An unavailable system clock must never mask a STOP outcome.
        return []


def finish():
    """Return the last snapshot and disable capture on this worker."""
    try:
        return snapshot()
    finally:
        discard()


def discard():
    _local.tail = None
    _local.observer = None
    _local.dispenses = None


def _hex(s, length):
    return (type(s) is str and len(s) <= 3*length-1
            and (not s or re.fullmatch(r"[0-9A-F]{2}(?: [0-9A-F]{2})*", s)))


def _utc(s):
    return (type(s) is str and len(s)==32 and s.endswith("+00:00") and s[10]=="T"
            and datetime.fromisoformat(s).isoformat(timespec="microseconds")==s)


def checked(rows):
    """Only restore bounded, well-formed diagnostic rows. Never interpret them as state."""
    if type(rows) is not list or not 0 < len(rows) <= LIMIT:
        return []
    expected = None
    fields = {"seq","txAt","endAt","elapsedUs","port","txHex","rxHex","result"}
    try:
        for row in rows:
            if type(row) is not dict or row.keys() not in (fields, fields | {"requestHex"}):
                return []
            num, port, result, tx = row["seq"], row["port"], row["result"], row["txHex"]
            if not (type(num) is int and 1 <= num < 2**63 and expected in (None,num)
                    and type(port) is str and 1 <= len(port)<=256 and port.isprintable()
                    and type(result) is str and re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,63}",result)
                    and type(row["elapsedUs"]) is int and 0 <= row["elapsedUs"] < 2**63
                    and _utc(row["txAt"]) and _utc(row["endAt"])
                    and _hex(row["rxHex"],255) and (tx is None or _hex(tx,8))):
                return []
            if tx is None or len(tx) != 23:
                request = row.get("requestHex")
                if (not _hex(request,8) or len(request) != 23 or not request.startswith(tx or "")
                        or result == "ok" or row["rxHex"]):
                    return []
            elif "requestHex" in row:
                return []
            expected = num+1
    except (ValueError, TypeError, OverflowError):
        return []
    return [dict(row) for row in rows]
