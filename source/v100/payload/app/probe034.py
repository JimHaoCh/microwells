"""Bounded FC03 diagnostics for the Microwell desktop controller.

The UI must explicitly confirm a single valve on an isolated bus before
selecting compare/vendor mode. No probe result authorizes motion.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import re
import time
from unicodedata import east_asian_width

import modbus


_BAUD_CODES = (1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200)
_FIELDS = {
    0x1D: ("設備類型", "Type"),
    0x1B: ("回報站號", "Device ID"),
    0x1C: ("鮑率代碼", "Baud code"),
    0x1E: ("版本原值", "Version"),
    0x1F: ("錯誤碼", "Alarm"),
    1: ("目前閥位", "Valve"),
    2: ("目標閥位", "Target"),
    3: ("柱塞位置", "Plunger"),
    4: ("目標位置", "Target"),
    7: ("速度原值", "Speed"),
    8: ("運動狀態", "Motion"),
}
_MODES = {
    "addressed": ("定址", "Addressed"),
    "compare": ("定址與原廠比對", "Compare"),
    "vendor": ("原廠廣播", "Vendor"),
}
_ERRORS = {
    "cancel": ("查詢已取消", "Query cancelled"),
    "stale": ("傳送前收到資料，已中止查詢", "Unsolicited bytes before transmission"),
    "short-write": ("查詢封包傳送不完整", "Incomplete request transmission"),
    "timeout": ("等待回覆逾時", "Reply timeout"),
    "partial": ("回覆不完整", "Truncated reply"),
    "overflow": ("回覆過長，請檢查重複回覆或回顯", "Excess bytes or echo"),
    "The response CRC is invalid.": ("回覆 CRC 錯誤", "Invalid response CRC"),
    "The response frame is incomplete.": ("回覆不完整", "Truncated reply"),
    "The response address does not match the requested device.": ("回覆站號不符", "Wrong reply address"),
    "The response function code does not match.": ("回覆功能碼不符", "Wrong function code"),
    "The read response data length does not match the request.": ("回覆長度不符", "Incorrect response length"),
    "The exception response length is invalid.": ("例外回覆長度不符", "Incorrect exception length"),
}


def _now():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


@dataclass(frozen=True)
class Query:
    address: int
    start: int
    count: int = 1

    def includes(self, reg):
        return self.start <= reg < self.start + self.count

    def column(self, lang):
        kinds = ("單讀", "連讀", "全讀") if lang == "zh" else ("One", "Block", "All")
        kind = kinds[0] if self.count == 1 else kinds[2] if self.count == 31 else kinds[1]
        return f"{self.address:02X} {kind}"


def _plan(device, address, mode):
    """Keep the short reads ahead of optional long reads, as in v0.3.3."""
    valve = device == "valve"
    if mode != "vendor":
        yield Query(address, 0x1D)
        yield Query(address, 0x1B, 5)
        position = 1 if valve else 3
        yield Query(address, position, 2)
        if mode == "compare":
            yield Query(0x7F, 0x1D)
        yield Query(address, position)
        if not valve:
            yield Query(address, 7, 2)
        for reg in (0x1B, 0x1C, 0x1E, 0x1F):
            yield Query(address, reg)
    if mode != "addressed":
        if mode == "vendor":
            yield Query(0x7F, 0x1D)
        for reg in (1, 0x1E, 0x1B, 0x1C, 0x1F):
            yield Query(0x7F, reg)
        yield Query(0x7F, 1, 31)
    if valve and mode != "vendor":
        yield Query(address, 1, 31)


@dataclass
class Record:
    query: Query
    timestamp: str = field(default_factory=_now)
    tx: bytes = b""
    sent: bool = False
    rx: bytes = b""
    values: list[int] | None = None
    error: str = ""
    elapsed_ms: int = 0


class _Cancelled(Exception):
    pass


def _exchange(wire, address, row, cancel):
    q = row.query
    directed = modbus.read_request(address, q.start, q.count)
    # Only these factory FC03 presets may use the special address. Never relax
    # validate_address() on the application-wide RTU client.
    if q.address == 0x7F:
        if not ((q.count == 1 and q.start in (1, 27, 28, 29, 30, 31)) or
                (q.start == 1 and q.count == 31)):
            raise ValueError("Unexpected broadcast read.")
        request = modbus.frame(b"\x7f" + directed[1:6])
    else:
        request = directed

    if cancel.wait(0.05):
        raise _Cancelled("cancel")
    pending = wire.in_waiting
    if pending:
        row.rx = wire.read(min(256, pending))
        raise modbus.ProtocolError("stale")
    if cancel.is_set():
        raise _Cancelled("cancel")
    row.tx = request
    row.sent = wire.write(request) == len(request)
    if not row.sent:
        raise modbus.ModbusError("short-write")
    deadline = time.monotonic() + 1.2
    # A 60 ms quiet interval covers 3.5 characters even at 1200 Bd.
    # Keep the entire frame, including any unexpected echo or extra bytes.
    while True:
        if cancel.is_set():
            raise _Cancelled("cancel")
        chunk = wire.read(256 - len(row.rx))
        row.rx += chunk
        if len(row.rx) >= 256:
            raise modbus.ProtocolError("overflow")
        if not chunk and row.rx:
            break
        if time.monotonic() >= deadline:
            raise modbus.NoResponse("partial" if row.rx else "timeout")

    # A vendor request may be answered with the broadcast address or the
    # configured station. Validate against the original unmodified reply.
    expected = directed if q.address == 0x7F and row.rx[0] == address else request
    row.values = modbus.decode_response(expected, row.rx)


def _error_text(code, lang):
    return _ERRORS.get(code, (code, code))[lang != "zh"]


def _pad(value, width):
    size = sum(2 if east_asian_width(c) in ("W", "F") else 1 for c in value)
    return value + " " * max(0, width - size)


@dataclass
class Report:
    device: str
    port: str
    address: int
    baudrate: int
    mode: str
    plan: tuple[Query, ...]
    started: str = field(default_factory=_now)
    rows: list[Record] = field(default_factory=list)
    failure: str = ""
    cancelled: bool = False

    @property
    def valid(self):
        return sum(row.values is not None for row in self.rows)

    @property
    def complete(self):
        """Transmission status only. This does not check hardware identity."""
        return not self.failure and not self.cancelled and self.valid == len(self.plan)

    def readings(self, reg):
        return [r.values[reg - r.query.start] for r in self.rows
                if r.values is not None and r.query.includes(reg)]

    def summary(self, lang="zh"):
        zh = lang == "zh"
        valve = self.device == "valve"

        def value(reg):
            readings = set(self.readings(reg))
            if not readings:
                return "—"
            if len(readings) > 1:
                return "不一致" if zh else "conflict"
            return str(next(iter(readings)))

        kind, reported, alarm = value(29), value(27), value(31)
        expected = "8" if valve else ("高位 0x02" if zh else "high byte 0x02")
        if kind.isdecimal():
            matches = int(kind) == 8 if valve else int(kind) >> 8 == 2
            if not matches:
                kind += f"（預期 {expected}）" if zh else f" (expected {expected})"
        if reported.isdecimal() and int(reported) != self.address:
            reported += f" ≠ {self.address}"
        pos = value(1 if valve else 3)
        count = f"{self.valid}/{len(self.plan)}"
        if zh:
            first = f"{self.port} 通訊 {count} · 站號 {reported} · 類型 {kind} · 錯誤碼 {alarm}"
        else:
            first = f"{self.port} reads {count} | ID {reported} | Type {kind} | Alarm {alarm}"
        if valve:
            goal = value(2)
            pos = "P" + pos if pos.isdecimal() else pos
            goal = "P" + goal if goal.isdecimal() else goal
            if pos == "P0":
                pos += " 復位位置" if zh else " reset"
            first += f"\n目前 {pos} · 目標 {goal}" if zh else f"\nCurrent {pos} | Target {goal}"
        else:
            first += f" · 位置 {pos}" if zh else f" | Position {pos}"
        if self.cancelled or self.failure:
            detail = _error_text("cancel" if self.cancelled else self.failure, lang)
            return first + "\n" + detail.splitlines()[0][:110]
        if not self.complete:
            return first + ("\n請核對 Modbus 例外回覆。" if zh else "\nCheck Modbus exception replies.")
        codes = set(self.readings(28))
        code = _BAUD_CODES.index(self.baudrate) + 1
        if len(set(self.readings(30))) > 1 or (codes != {code} and not (
                not valve and self.baudrate == 9600 and codes == {0})):
            return first + ("\n請核對鮑率代碼與版本。" if zh else "\nCheck baud code and firmware version.")
        if valve and set(self.readings(29)) == {1}:
            return first + ("\n類型 1 無法單獨確認通道數，自動執行仍鎖定。" if zh else
                            "\nType 1 alone cannot verify port count. Automation remains blocked.")
        return first

    def _table(self, lang):
        zh = lang == "zh"
        ordered = sorted(self.plan, key=lambda q: (q.address == 0x7F, q.count))
        columns = list(dict.fromkeys(q.column(lang) for q in ordered))
        head = "暫存器 項目       " if zh else "Reg    Field      "
        yield head + "".join(_pad(name, 9) for name in columns) + ("比對" if zh else "Check")
        by_query = {r.query: r for r in self.rows}
        # Registers 3/4/7/8 in the valve's long reply are reserved, not pump data.
        positions = (1, 2) if self.device == "valve" else (3, 4, 7, 8)
        for reg in (29, 27, 28, 30, 31, *positions):
            names = _FIELDS[reg]
            planned = [q for q in self.plan if q.includes(reg)]
            cells = {}
            for q in planned:
                row = by_query.get(q)
                if row is None:
                    cell = "—"
                elif row.values is None:
                    cell = "錯誤" if zh else "Error"
                else:
                    cell = str(row.values[reg - q.start])
                cells[q.column(lang)] = cell
            vals = self.readings(reg)
            if len(set(vals)) > 1:
                verdict = "有差異" if zh else "Differs"
            elif len(vals) != len(planned):
                verdict = "未完整" if zh else "Partial"
            elif len(vals) == 1:
                verdict = "單次" if zh else "Once"
            else:
                verdict = "一致" if zh else "Agrees"
            line = f"0x{reg:04X} " + _pad(names[not zh], 11)
            yield line + "".join(_pad(cells.get(col, ""), 9) for col in columns) + verdict

    def text(self, lang="zh"):
        zh = lang == "zh"
        device = ("八通切換閥" if zh else "8-port valve") if self.device == "valve" else (
            "250 µL 幫浦" if zh else "250 µL pump")
        lines = [
            self.summary(lang),
            f"{self.started}  {device}  {_MODES[self.mode][not zh]}",
            f"{self.port}  {self.baudrate} Bd  8N1  ID {self.address} (0x{self.address:02X})  FC03",
            "",
            "欄首為十六進位查詢站號，表內為十進位原始值。" if zh
            else "Column IDs in hex. Register values in decimal.",
            *self._table(lang),
        ]
        if self.failure:
            lines.append("ERR  " + _error_text(self.failure, lang))
        for row in self.rows:
            q = row.query
            lines.extend(("", f"{row.timestamp}  {q.column(lang)}  0x{q.start:04X} × {q.count}  {row.elapsed_ms} ms"))
            marker = "TX  " if row.sent else "TX? "
            lines.append(marker + (row.tx.hex(" ").upper() or "—"))
            lines.append("RX  " + (row.rx.hex(" ").upper() or "—"))
            if row.rx:
                crc = "—" if len(row.rx) < 5 else ("OK" if modbus.crc16(row.rx) == 0 else "FAIL")
                lines.append(f"RX ID 0x{row.rx[0]:02X}  CRC {crc}")
            if row.error:
                lines.append("ERR  " + _error_text(row.error, lang))
            if row.values:
                lines.extend(f"  0x{q.start + i:04X} = {v} (0x{v:04X})" for i, v in enumerate(row.values))
        return "\n".join(lines)


def run(device, port, address, baudrate, mode, cancel, *, serial_factory=None):
    """Run one user-selected read plan. Preserve partial data on any I/O failure."""
    if device not in ("pump", "valve") or mode not in _MODES:
        raise ValueError("Unknown device or diagnostic mode.")
    if device != "valve" and mode != "addressed":
        raise ValueError("Only the isolated valve supports vendor diagnostics.")
    if not isinstance(port, str) or not re.fullmatch(r"COM[1-9][0-9]{0,3}", port.strip(), re.I):
        raise ValueError("Select a COM port.")
    port = port.strip().upper()
    client = modbus.RTUClient(port, address, baudrate, serial_factory=serial_factory)
    report = Report(device, port, address, baudrate, mode, tuple(_plan(device, address, mode)))
    if cancel.is_set():
        report.cancelled = True
        return report
    try:
        # Share the regular per-port lock, validated serial settings and close
        # path. Read raw bytes here so malformed/partial frames can be exported.
        with client:
            wire = client._serial
            wire.timeout = 0.06
            for q in report.plan:
                if cancel.is_set():
                    report.cancelled = True
                    break
                row = Record(q)
                report.rows.append(row)
                start = time.monotonic()
                try:
                    _exchange(wire, address, row, cancel)
                except modbus.DeviceException as exc:
                    # A complete exception frame closes its own transaction.
                    row.error = f"Modbus 0x83 / 0x{exc.code:02X}"
                except Exception as exc:
                    row.error = str(exc) or type(exc).__name__
                    raise
                finally:
                    row.elapsed_ms = round((time.monotonic() - start) * 1000)
    except _Cancelled:
        report.cancelled = True
    except Exception as exc:
        report.failure = str(exc) or type(exc).__name__
    return report
