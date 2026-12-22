"""Report simulated V1.0.0 budgets for the two possible continuations of the rinse.
Use only a local test harness. No reply after #3759 is a motion measurement.
"""
import sys
from pathlib import Path
root=Path(__file__).resolve().parents[1]
target=Path(sys.argv[1]).resolve() if len(sys.argv)>1 else root
sys.path[:0]=[str(target/'payload/app'),str(target/'payload/vendor'),str(root/'tests')]
import test_field082 as test
import desktop, executor
assert __debug__ and desktop.VERSION=='1.0.0'
assert Path(executor.__file__).resolve()==target/'payload/app/executor.py'
data=test.case('0.8.1')
print('Field V0.8.1 paired motion timeout allocation (ms)',data['outcome']['remainingMs'])
print('V1.0.0 memory UART. Recorded near-zero prefix, silent identity waits until its new deadline.')
print('Times below are model results with original relative response timing. USB/Windows jitter may differ.')
for branch in ('fresh','moving','tail','silent','overrun','reject_stop'):
    t=test.Archive082()
    try:
        state,log=t.replay_rinse(branch)
        first=next(round(dt*1000,3) for i,p,r,dt in log if i==15 and r==27)
        second=next(round(dt*1000,3) for i,p,r,dt in log if i==21 and r==7)
        withheld=any(x.get('errorClass')=='ReadBudgetError' and x['txBytes']==0 for x in state.get('transactionTrace',[]))
        assert withheld is (branch=='overrun')
        print(branch,'ms ID',first,'motion',second,'withheld',withheld,'state',state['state'],
              'STOP echo',state.get('stopAcknowledged','not requested'))
    finally:
        t.doCleanups()
