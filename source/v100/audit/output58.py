"""Use the 58 incident tests in ports714.py. Print only synthetic results."""
import ports714 as a
cases=[x for x in a.scenarios() if x[4]=='retry-5150']
assert len(cases)==58
print('Offline FC03 simulation only. No hardware measurements. V'+a.q.VERSION)
print('First full stationary zero at 4000 ms. Sixth check reports stationary 26844/0 at 5150 ms.')
print('port\tphase\trate_uL_min\tP8_opt_in\tprior_HOME\tstate\tretry_FC03\textra_writes\ttotal_RTU')
for case in cases:
    port,phase,speed,opt,test,post,result,wire,sent,seen,initial=a.execute(case)
    assert sent==int(post)
    print('P'+str(port),phase,speed*60,int(opt),sent,result,0 if result=='fault' else 30,0,wire,sep='\t')
