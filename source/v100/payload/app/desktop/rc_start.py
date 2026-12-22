"""Resolve the persistent controller workspace before starting the desktop."""
from pathlib import Path
OFFLINE = "MicrowellFlowPreview040"
LIVE = "MicrowellFlow"


def resolve_workspace(base, offline=False):
    if type(offline) is not bool:
        raise ValueError("Choose a mode first.")
    base = Path(base).resolve()
    path = base / (OFFLINE if offline else LIVE)
    marker = path / "bench040-offline.json"
    if (path.is_symlink() or getattr(path, "is_junction", lambda: False)()
            or path.resolve() != path or (not offline and (marker.exists() or marker.is_symlink()))):
        raise RuntimeError("工作區路徑或模式不符。Unexpected workspace or device configuration.")
    return path


def check_driver():
    # Importing pySerial does not enumerate adapters or open serial handles.
    import serial
    from serial.tools import list_ports
    if getattr(serial, "VERSION", "") != "3.5" or not callable(serial.Serial) or not callable(list_ports.comports):
        raise RuntimeError("無法載入序列埠驅動程式。Serial package unavailable.")
    return serial.VERSION
