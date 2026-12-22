"""Additional Check and Flow integration using the in-memory late retry matrix."""
import sys, pathlib, types, collections
p=pathlib.Path
viewer=p(sys.argv.pop(2)).resolve()
sys.path.append(str(viewer/'payload/app'))
import matrix714 as q, evidence068 as e
assert p(e.__file__).resolve()==(viewer/'payload/app/evidence068.py')
assert p(e.compare610.__file__).resolve()==viewer/'payload/app/compare610.py'
assert q.VERSION==e.compare610.VERSION and q.VERSION in ('0.7.14','0.8.2','0.8.3','0.8.5','1.0.0')
counts=collections.Counter()
def crosscheck(log,route,phase,speed,test,outcome):
    report=e.analyze(log)
    all_lanes=[x for k in ('autoP1Monitoring','autoPortMonitoring','autoP8Monitoring') for x in report.get(k,())]
    out=[x for x in all_lanes if 'lateRetry' in x]
    originals=[r for r in log['events'] if r.get('kind')=='automatic_zero_review']
    retry=[v['lateRetry'] for r in originals for name,v in r['evidence'].items() if name.endswith('Monitoring') and 'lateRetry' in v]
    assert len(out)==len(retry),(route,phase,speed,test,outcome,all_lanes,retry,report['notes'])
    if retry:
        assert len(out)==1 and outcome=='completed'
        assert retry[0]==out[0]['lateRetry'] and out[0].get('port',8)==route
        counts[retry[0]['phase']]+=1
    if test=='retry-5150':
        assert outcome=='completed' and len(out)==1
        counts['5150']+=1
    counts[outcome]+=1
src=p(__file__).with_name('ports714.py').read_text()
assert src.count("log=t.runner.record.read(s['runId'])")==1
src=src.replace("log=t.runner.record.read(s['runId'])","log=t.runner.record.read(s['runId'])\n        crosscheck(log,route,phase,speed,test,outcome)")
a=types.ModuleType('port_cross')
a.crosscheck=crosscheck
exec(compile(src,'ports714.py','exec'),vars(a))
for row in a.scenarios():
    if row[4]=='retry-5150' or row[4].startswith('retry-row') or row[4] in ('retry-4419','retry-4420','retry-4421','retry-4999','retry-5000','retry-5001','retry-pass-six','retry-fail-six'):
        a.execute(row)
assert counts['5150']==58
print("Input archived by Flow after simulated memory RTU run. Each credited lateRetry must match the event and the exact same port.")
print("PASS read-only integrated checks",dict(counts))
