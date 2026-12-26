import json,pathlib,re,sys
R=pathlib.Path(__file__).resolve().parent
RED=['_closed_error','_error_text','ProviderError','_await_setup_complete','_ws_closed_error','error_text','redact_provider_text','audio_error','live_start','failure_message','failure_note','_public_line']
CLI=['DeepSeekTranscription','GeminiTranscription','OpenAITranscription','GeminiDecider','NemotronDecider','OpenAIDecisions','post_json','sse_json','list_models']
GC=re.compile(r'graphify(?:\.exe)?["\']?\s+(query|def|callers|callees|chain|importers|tests|outline|path|explain|section|update)\b',re.I)
for f in sorted((R/'results').glob('*.jsonl')):
    arm,q,rep=f.stem.split('-'); 
    if q=='warm': continue
    ev=[json.loads(l) for l in f.read_text(encoding='utf-8').splitlines() if l.startswith('{')]
    r=[e for e in ev if e.get('type')=='result'][-1]; a=r.get('result','')
    tools=[c for e in ev if e.get('type')=='assistant' for c in e['message']['content'] if c.get('type')=='tool_use']
    s=[json.dumps(c['input']) for c in tools]; g=sum(bool(GC.search(x)) for x in s)
    leak=sum('freefall-graphify' in x or 'graphify-out' in x for x in s) if arm=='base' else 0
    ok=''
    if q=='callers': ok=f"{sum(bool(re.search(r'(?<![A-Za-z])'+n+r'\b',a)) for n in RED)}/12"
    if q=='impact': ok=f"{sum(n in a for n in CLI)}/9"
    if q=='pin': ok=f"fn={'check_base_url' in a} env={'FREEFALL_ALLOW_CLEARTEXT_BASE_URL' in a} one={bool(re.search(r'=\s*.?1|to .{0,3}1',a))}"
    if q=='flow': ok='has:'+','.join(n for n in ['_turn','parse_line','rule_check','_dispatch','execute','SendInput'] if n in a)
    if q=='rename':
        pass
    print(f"{f.stem:22} graph_cmds={g} leak={leak} {ok} | {[c['name'] for c in tools]}")
