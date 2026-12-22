"""Linux-only serial integration test. No device name accepted. Uses a new
pseudo-terminal pair on each trial, never a physical serial device.

    python3 -B audit/pty082.py
    python3 -B audit/pty082.py --extracted-payload /path/to/payload

The missing field response is unknown. This simulation injects the three
observed trailing bytes 8.407 ms after a new valid-window timeout. It does
not establish the source of the original bytes or any mechanical state.
"""
import argparse
from collections import Counter
import os
from pathlib import Path
import select
import sys
import threading
import time


def main():
    if not __debug__ or not sys.platform.startswith("linux"):
        raise SystemExit("Use Linux Python without -O. Only pseudo-terminals are supported.")
    import pty
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--extracted-payload", type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    payload = (args.extracted_payload or root / "payload").resolve()
    sys.path[:0] = [str(payload/"app"), str(payload/"vendor"), str(root/"tests")]
    import desktop, hardware, modbus, serial, wire063
    from test_transport082 import MOTION, STOP_ID, ID_REPLY, STOP, STILL, TAIL
    assert desktop.VERSION == "1.0.0" and serial.VERSION == "3.5"
    for module in (hardware, modbus, wire063):
        assert Path(module.__file__).resolve() == payload/"app"/(module.__name__+".py")
    assert Path(serial.__file__).resolve() == payload/"vendor/serial/__init__.py"
    print("Linux pseudo-terminal test on", "EXE payload" if args.extracted_payload else "source",
          "using bundled pySerial", serial.VERSION)
    checks = Counter()
    elapsed = []
    for trial in range(10):
        master, slave = pty.openpty()
        path = os.ttyname(slave)
        assert path.startswith("/dev/pts/") and os.path.samefile(slave, path)
        frames, errors = [], []
        release = threading.Event()

        def device():
            try:
                for expected, response in ((MOTION, None), (STOP_ID, ID_REPLY), (STOP, STOP)):
                    block = b""
                    while len(block) < 8:
                        assert select.select([master], [], [], 1.5)[0], "Missing request"
                        block += os.read(master, 8-len(block))
                    frames.append(block)
                    assert block == expected, "Unexpected request"
                    if response is None:
                        if trial % 2:
                            os.write(master, STILL[:-3])
                        assert release.wait(1)
                        time.sleep(.008407)
                        os.write(master, TAIL)
                    else:
                        time.sleep(.026)
                        os.write(master, response)
            except Exception as exc:
                errors.append(repr(exc))

        worker = threading.Thread(target=device)
        worker.start()
        try:
            wire063.start()
            with modbus.RTUClient(path, 128, timeout=.05) as bus:
                bus.reject_pending = bus.bound_query = True
                bus.timeout = .007566
                try:
                    bus.exchange(MOTION)
                except modbus.ReadBudgetError:
                    assert bus.tx_bytes == bus.rx_bytes == 0
                    checks["withheld"] += 1
                else:
                    raise AssertionError("An impossible query was sent")
                bus.timeout = .05
                try:
                    bus.exchange(MOTION)
                except modbus.ModbusError as exc:
                    assert isinstance(exc, modbus.NoResponse) == (trial % 2 == 0)
                    checks["partial" if trial % 2 else "silent"] += 1
                else:
                    raise AssertionError("No valid motion reply was provided")
            release.set()
            result = hardware.stop_pump(path, 128)
            assert result["command_acknowledged"] and not result["physical_stop_confirmed"]
            info = modbus.take_isolation()
            worker.join(1)
            assert frames == [MOTION, STOP_ID, STOP] and not worker.is_alive() and not errors, errors
            assert info["drainedHex"] == "00 CA FB" and info["quiet"], info
            elapsed.append(info["elapsedMs"])
            rows = wire063.checked(wire063.finish())
            assert len(rows) == 3 and rows[-1]["result"] == rows[-2]["result"] == "ok"
            assert bytes.fromhex(rows[0]["rxHex"]) == (STILL[:-3] if trial % 2 else b"")
            assert [bytes.fromhex(r["rxHex"]) for r in rows[1:]] == [ID_REPLY, STOP]
            checks["isolated_tail_and_one_verified_stop"] += 1
        finally:
            release.set()
            worker.join(2)
            os.close(master)
            os.close(slave)
    assert checks == dict(withheld=10, partial=5, silent=5, isolated_tail_and_one_verified_stop=10)
    print("PASS", dict(checks))
    print("Observed inter-frame isolation time (ms)", min(elapsed), "to", max(elapsed))
    print("Simulated serial link only. No Windows, USB, or physical device validation.")


if __name__ == "__main__":
    main()
