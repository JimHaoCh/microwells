"""Pure projection of the controller snapshot onto a read-only schematic."""
from math import isfinite
from typing import NamedTuple

from executor import MONITOR_INTERVAL
from desktop.position063 import anomaly

# Display policy only. Never change the driver's timeouts or the motion plan.
MAX_VISUAL_AGE = 3 * MONITOR_INTERVAL
class Frame(NamedTuple):
    activity: str
    direction: int = 0
    valve: int | None = None
    target: int | None = None
    piston: float | None = None


def _bounded(value, high):
    return type(value) in (int, float) and 0 <= value <= high and isfinite(value)


def _port(value):
    return value if type(value) is int and 1 <= value <= 8 else None


def frame(status, capacity=250):
    """A command alone cannot establish flow, valve position or physical stop."""
    state = status.get("state", "idle")
    if status.get("mode") == "simulation" or status.get("recoveryRequired") or anomaly(status):
        return Frame("unconfirmed")
    if state in ("idle", "fault", "stopping", "preflight", "interrupted", "stopped"):
        return Frame(state)
    if state not in ("completed", "running", "stopped"):
        return Frame("unconfirmed")
    valve = _port(status.get("valvePort"))
    piston = status.get("pumpPositionUl")
    if not _bounded(capacity, 1e6) or capacity == 0 or not _bounded(piston, capacity):
        piston = None
    if state != "running":
        return Frame(state, 0, valve, None, piston)
    phase, motion = status.get("phase"), status.get("motion")
    target = _port(status.get("motionPort"))
    if not _bounded(status.get("pumpAgeSeconds"), MAX_VISUAL_AGE):
        piston = None
    if not _bounded(status.get("valveAgeSeconds"), MAX_VISUAL_AGE):
        valve = None
    if status.get("checkpoint") or phase == "checkpoint":
        return Frame("checkpoint", 0, valve, None, piston)
    if status.get("paused") or phase == "paused":
        return Frame("paused", 0, valve, None, piston)
    if phase in ("pulse_off", "wait"):
        return Frame(phase, 0, valve, None, piston)
    if motion == "select" or phase == "select":
        return Frame("select", 0, valve, target, piston)
    if status.get("error") or status.get("faultDevice"):
        return Frame("unconfirmed")
    if motion not in ("aspirate", "dispense") or not (target and valve) or piston is None:
        return Frame("unconfirmed", 0, valve, target, piston)
    if target != valve:
        return Frame("mismatch", 0, valve, target, piston)
    # A missing query or a stationary target sample never justifies motion
    # arrows, even if the controller still has a stroke pending verification.
    if status.get("pumpVerification") == "rechecking":
        return Frame("rechecking", 0, valve, target)
    if status.get("pumpVerification") in ("confirming", "verified", "checking_release", "released") or status.get("pumpMotion") == 0:
        return Frame("confirming", 0, valve, target, piston)
    return Frame(motion, 1 if motion == "aspirate" else -1, valve, target, piston)
