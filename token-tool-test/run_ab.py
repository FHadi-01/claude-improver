import json,os,subprocess,sys,concurrent.futures as cf,pathlib,time
R=pathlib.Path(__file__).resolve().parent; OUT=R/'results'; OUT.mkdir(exist_ok=True)
Q={
'callers':"In src/freefall, which functions or methods call the function `redact` defined in src/freefall/redact.py? List every caller as file:function. Production code only, not tests. Do not change any files.",
'impact':"If I change the signature of the helper `client` in src/freefall/providers/_http.py, which files, and which functions or methods in them, call it directly and would need to change? List them as file:function. Production code only, not tests. Do not change any files.",
'flow':"Trace how one line of streamed model text becomes a real mouse or keyboard event in this project. Name the functions in order, with file names, from where the reply is streamed in the brain loop, through parsing and the safety check, to where the OS event is posted on Windows. Keep it under 250 words. Do not change any files.",
'pin':"Freefall refuses plain http:// base URLs for remote hosts. Which function enforces that, and what exactly must a user set to allow it anyway? Answer in two sentences. Do not change any files.",
'rename':"Rename the function `parse_retry_after` to `retry_after_seconds` everywhere it is defined, imported, called or mentioned in this repository, including tests. Do not run the test suite. Finish with a one-sentence summary.",
'chesscallers':"In code-samples/app.js, which functions (or event handlers) call `draw()`? List each one by name. Do not change any files.",
'chessflow':"How does this extension decide a move's grade (such as blunder or brilliant), and how do those grades leave the review page? Name the functions in order with file names, under 200 words. Do not change any files.",
}
def job(spec):
    arm,q,rep,cwd=spec.split(':')
    env=dict(os.environ); env['PYTHONUTF8']='1'
    for k in list(env):
        if k.startswith('CLAUDE_CODE') or k=='CLAUDECODE': env.pop(k)
    if arm=='graphify': env['PATH']=str(R/'venv/Scripts')+os.pathsep+env['PATH']
    cmd=['claude','-p',Q.get(q,'Reply with the single word ok.'),'--model','sonnet','--output-format','stream-json','--verbose','--setting-sources','project,local','--strict-mcp-config','--mcp-config','{"mcpServers":{}}','--allowedTools','Bash,PowerShell,Read,Grep,Glob,Edit,Write','--disallowedTools','Agent,WebSearch,WebFetch','--max-budget-usd','2','--no-session-persistence']
    t=time.time(); p=subprocess.run(cmd,cwd=R/cwd,env=env,capture_output=True,text=True,encoding='utf-8',stdin=subprocess.DEVNULL,timeout=540)
    (OUT/f'{arm}-{q}-{rep}.jsonl').write_text(p.stdout,encoding='utf-8')
    ev=[json.loads(l) for l in p.stdout.splitlines() if l.startswith('{')]
    r=[e for e in ev if e.get('type')=='result']
    if not r: return f'{spec} FAILED rc={p.returncode} {p.stderr[-300:]} {p.stdout[-300:]}'
    r=r[-1]; u=r['usage']; tools=[c for e in ev if e.get('type')=='assistant' for c in e['message']['content'] if c.get('type')=='tool_use']
    g=sum('graphify' in json.dumps(c['input']) for c in tools)
    inp=u['input_tokens']+u.get('cache_creation_input_tokens',0)+u.get('cache_read_input_tokens',0)
    return f"{arm:9}{q:13}{rep} in={inp:7} new={u['input_tokens']+u.get('cache_creation_input_tokens',0):6} out={u['output_tokens']:5} cost=${r['total_cost_usd']:.4f} turns={r['num_turns']} tools={len(tools)} graphify={g} {time.time()-t:.0f}s {r['subtype']} {list(r.get('modelUsage',{}))}"
with cf.ThreadPoolExecutor(10) as ex:
    for f in cf.as_completed([ex.submit(job,s) for s in sys.argv[1:]]): print(f.result(),flush=True)
