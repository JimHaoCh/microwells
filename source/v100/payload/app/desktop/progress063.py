"""Read-only projections. Estimates never establish completion or motion permission."""
from math import isfinite
from typing import NamedTuple

from desktop.widgets import clock


def _number(value, high):
    return type(value) in (int, float) and 0 <= value <= high and isfinite(value)


class Progress(NamedTuple):
    overall: float
    current: float | None
    done: int
    count: int
    prime: bool

    def caption(self, T):
        if not self.count:
            return ""
        if self.overall == 1:
            return T("已完成 100%", "Completed 100%")
        pct = f"{int(self.overall*100)}%"
        if self.current is None:
            return self.verified(T) + "   ·   " + pct
        return T("整體估計 ", "Overall est. ") + pct

    def verified(self, T):
        if not self.count:
            return ""
        n = f"{self.done} / {self.count}"
        if self.prime:
            return T(f"已核實 {n} 段", f"{n} strokes verified")
        return T(f"已核實 {n} 步", f"{n} steps verified")

    def step(self, T):
        if self.current is None:
            return ""
        pct = int(100*self.current)
        return T(f"本步估計 {pct}%", f"Step est. {pct}%")


def progress(s, steps):
    """Each step receives equal weight. Only the worker estimates within a step.

    Never infer progress from elapsed time, a commanded target or the editable
    draft. A priming fraction already covers the whole series of strokes.
    """
    count = s.get("primeCount")
    index = s.get("primeIndex")
    prime = type(count) is int and 0 < count <= 10**6
    if prime:
        done = index - 1 if type(index) is int and 1 <= index <= count else 0
        active = len(steps) == 1 and steps[0].get("type") == "prime" and steps[0].get("id") == s.get("stepId")
    else:
        count = len(steps)
        last = s.get("lastCompletedStepId")
        done = next((n for n, item in enumerate(steps,1) if last and item.get("id") == last), 0)
        active = (done < count and (not last or done > 0) and
                  steps[done].get("id") == s.get("stepId") and steps[done].get("type") != "checkpoint")
    if s.get("state") == "completed" and not s.get("recoveryRequired"):
        return Progress(1, None, count, count, prime)
    part = s.get("stepFraction")
    # Ignore stale fractions before launch, between steps and during approval.
    if not (active and s.get("stepId") and _number(part, 1) and not s.get("checkpoint") and
            s.get("state") in ("running", "stopping", "fault", "stopped", "interrupted")):
        part = None
    else:
        part = min(.999, part)
    overall = done / count if count else 0.
    if part is not None:
        overall = part if prime else (done + part) / count
    return Progress(min(.999, overall), part, done, count, prime)


def duty(T, s):
    """Pump run intervals from this job. No inferred surface temperature."""
    d = s.get("pumpDuty")
    if not isinstance(d, dict) or s.get("state") == "idle":
        return ""
    values = [d.get(key) for key in ("totalSec","currentSec","longestSec")]
    share = d.get("percent")
    if not (all(_number(v, 10**10) for v in values) and _number(share, 100)
            and type(d.get("unconfirmed")) is bool):
        return ""
    total, current, longest = map(clock, values)
    fields = [T("柱泵運轉估計", "Estimated pump operation"), T("累計 ", "Total ") + total,
              T("本次連續 ", "Current ") + current, T("最長連續 ", "Longest ") + longest,
              T("運轉占比 ", "Duty ") + f"{share:.1f}%"]
    if d["unconfirmed"]:
        fields += [T("行程時間待核實", "Duration unverified")]
    return "   ·   ".join(fields)
