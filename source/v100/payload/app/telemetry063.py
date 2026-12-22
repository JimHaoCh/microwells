"""Run-local display estimates. No serial, timing, motion or release authority."""
import math

OUT_OF_RANGE = "Pump position or target is out of range. No volume inferred from the raw reading."
def out_of_range(current,target):
    return not (type(current) is int and type(target) is int and 0 <= current <= 250 and 0 <= target <= 250)


def step_seconds(step):
    """Relative weights for position-driven progress within one step only."""
    kind = step["type"]
    if kind in ("wait","checkpoint"):
        return float(step.get("durationSec",0))
    if kind == "prime":
        return 120.0 * step["volumeUl"] / step["flowUlMin"]
    intake, output = step["aspirateFlowUlMin"],step["flowUlMin"]
    if kind == "infuse":
        conditioning = step.get("conditioningCycles",0)*step.get("conditioningUl",0)
        return 120.0*conditioning/intake + 60.0*(step["volumeUl"]+step["transitionUl"])*(1/intake+1/output)
    return 60.0*step["cycles"]*step["volumeUl"]*(1/intake+1/output)


def fraction(done,weight):
    # Only the ordinary end-of-step readbacks can complete the step.
    return min(.999,max(0.,done/weight)) if weight>0 else 0.


class StrokeTimer:
    """Estimate the elapsed window from the target echo through stop verification.

    Excludes idle, valve movement, explicit waits and operator checkpoints.
    An unfinished stroke is timed only to the observation cutoff, never
    inferred active beyond a fault, or labelled as verified by a STOP echo.
    Access while a runner is active is serialized by the runner lock.
    """
    def __init__(self):
        self.total = self.longest = 0.0
        self.start = None
        self.uncertain = False

    def begin(self, now):
        self.start=now

    def end(self, now, uncertain=False):
        if self.start is not None:
            dt=max(0.,now-self.start)
            self.total += dt
            self.longest = max(self.longest,dt)
            self.start = None
        self.uncertain |= bool(uncertain)

    def view(self, now, elapsed):
        current=0. if self.start is None else max(0.,now-self.start)
        duration=self.total+current
        return dict(totalSec=round(duration,3),currentSec=round(current,3),
                    longestSec=round(max(current,self.longest),3),
                    percent=round(min(100.,100.*duration/elapsed),2) if elapsed>0 else 0.,
                    unconfirmed=self.uncertain)


def restore(summary,result):
    """Restore only display fields from a previous interruption, never commands."""
    def finite(n):
        return type(n) in (float,int) and 0<=n<=1e12 and math.isfinite(n)
    progress=summary.get("stepFraction")
    if finite(progress) and progress < 1:
        result['stepFraction']=progress
    duty=summary.get('pumpDuty')
    fields=('totalSec','longestSec','currentSec','percent')
    if (type(duty) is dict and all(finite(duty.get(k)) for k in fields) and
        duty['currentSec']==0 and duty['longestSec']<=duty['totalSec'] and duty['percent']<=100 and
        type(duty.get('unconfirmed')) is bool):
        result['pumpDuty']={k:duty[k] for k in fields+('unconfirmed',)}
    raw=summary.get('positionAnomaly')
    if (type(raw) is dict and type(raw.get('raw')) is int and 0 <= raw['raw'] <= 65535
            and ((type(raw.get('targetRaw')) is int and 0 <= raw['targetRaw'] <= 65535
                  and out_of_range(raw['raw'],raw['targetRaw']))
                 or (raw.get('singlePositionOnly') is True and raw.get('targetRaw', -1) is None
                     and raw.get('motion') is None and raw['raw'] > 250))):
        a=dict(raw=raw['raw'],targetRaw=raw['targetRaw'],capacityUl=250)
        for k in ('stepId','lastValidAt','time'):
            if type(raw.get(k)) is str and len(raw[k])<=256:
                a[k]=raw[k]
        for k,upper in [('motion',65535),('strokeIndex',10000),('port',8),('lastValidUl',250),
                        ('lastValidTargetUl',250),('movingAtTargetSamples',1000000)]:
            n=raw.get(k)
            a[k]=n if type(n) is int and 0<=n<=upper else None
        if type(raw.get('speed')) is int and 0<=raw['speed']<=65535:
            a['speed']=raw['speed']
        result['positionAnomaly']=a
