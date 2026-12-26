import json,pathlib,statistics as st,random,re
R=pathlib.Path(__file__).resolve().parent; D={}
CH=['load','go','back','select','playUci','retryMistake']
for f in (R/'results').glob('*.jsonl'):
    arm,q,rep=f.stem.split('-')
    if q=='warm': continue
    ev=[json.loads(l) for l in f.read_text(encoding='utf-8').splitlines() if l.startswith('{')]
    r=[e for e in ev if e.get('type')=='result'][-1]; u=r['usage']
    cr=u.get('cache_read_input_tokens',0); new=u['input_tokens']+u.get('cache_creation_input_tokens',0)
    D.setdefault((q,arm),[]).append(dict(tot=cr+new+u['output_tokens'],new=new,out=u['output_tokens'],cost=r['total_cost_usd'],sec=r['duration_ms']/1000,turns=r['num_turns']))
    if q=='chesscallers':
        a=r['result']; print(f.stem,'found',sum(bool(re.search(r'\b'+n+r'\b',a)) for n in CH),'/6')
    if q=='chessflow':
        a=r['result']; print(f.stem,'has',[n for n in ['classifyMove','quality','publishReviewGrades','sendMessage','background.js','finished.js'] if n in a])
def m(x,k): return st.mean(d[k] for d in x)
print(f"\n{'task':13}{'n':>3} {'tokens base':>12}{'graph':>9}{'diff':>7} {'cost base':>10}{'graph':>8}{'diff':>7} {'sec':>9} {'out':>11}")
big=['callers','impact','flow','pin','rename']; sm=['chesscallers','chessflow']
for q in big+sm:
    b,g=D[q,'base'],D[q,'graphify']
    print(f"{q:13}{len(b):>3} {m(b,'tot'):12.0f}{m(g,'tot'):9.0f}{m(g,'tot')/m(b,'tot')-1:7.0%} {m(b,'cost'):10.4f}{m(g,'cost'):8.4f}{m(g,'cost')/m(b,'cost')-1:7.0%} {m(b,'sec'):4.0f}/{m(g,'sec'):3.0f} {m(b,'out'):5.0f}/{m(g,'out'):4.0f}")
random.seed(1)
for name,qs in [('BIG',big),('SMALL',sm),('ALL',big+sm)]:
    for k in ['tot','cost','sec']:
        f=lambda s:sum(m(s[q,'graphify'],k) for q in qs)/sum(m(s[q,'base'],k) for q in qs)-1
        bs=sorted(f({kk:random.choices(v,k=len(v)) for kk,v in D.items()}) for _ in range(4000))
        print(f"{name:6}{k:5} diff={f(D):+.1%}  95% range {bs[100]:+.0%} to {bs[3899]:+.0%}")
print('runs',sum(map(len,D.values())),'total cost equiv $',round(sum(d['cost'] for v in D.values() for d in v),2))
