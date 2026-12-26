import json,os,subprocess,sys,pathlib,tempfile,time
S=pathlib.Path(__file__).resolve().parent; F=S/'failover.py'; T=pathlib.Path(tempfile.mkdtemp(dir=S)); os.environ['PYTHONUTF8']='1'
fake=T/'fake.py'; fake.write_text("import sys,json,pathlib\na=sys.argv[1:]\npathlib.Path(__file__).with_name('calls').open('a').write(json.dumps(a)+'\\n')\nst=pathlib.Path(__file__).with_name('flag')\nprint(json.dumps({'ok':True,'result':{'outcome':{'kind':'structured','sessionId':'abc','handle':'structured-agent-session-abc'},'places':[{'state':st.read_text() if st.exists() else 'done'}]}}))")
exe=T/'orca.bat'; exe.write_text(f'@"{sys.executable}" "{fake}" %*')
tr=T/'t.jsonl'; rows=[{'type':'user','message':{'content':'Build the thing – é'}},{'type':'user','message':{'content':'<task-notification>x'}},{'type':'assistant','message':{'content':[{'type':'text','text':'Working on it'},{'type':'tool_use','name':'Edit','input':{'file_path':'a.py'}}]}},{'type':'user','message':{'content':[{'type':'tool_result','content':'SECRET-RESULT'}]}},{'type':'user','message':{'content':[{'type':'text','text':'go on'}]}}]
tr.write_text('\n'.join(json.dumps(r) for r in rows),encoding='utf-8')
ud=T/'ud'; ud.mkdir()
def use(p,reset=9e9): (ud/'orca-usage-readings.json').write_text(json.dumps({'series':{'local|codex|default|weekly':{'points':[[1,p,reset]]}}}))
def run(cmd,sid='s1',st='st',env={},**kw):
    h={'session_id':sid,'transcript_path':str(tr),'cwd':str(T),'error':'rate_limit','last_assistant_message':"You've hit your 5-hour limit · resets 5:40pm (America/Toronto)",**kw}
    e={**{k:v for k,v in os.environ.items() if k!='CLAUDE_CODE_EXECPATH'},'FAILOVER_STATE':str(T/st),'ORCA_CLI_COMMAND':str(exe),'CLAUDE_CODE_ENTRYPOINT':'orca','ORCA_USER_DATA_PATH':str(ud),**env}
    p=subprocess.run([sys.executable,'-I',str(F),cmd],input=json.dumps(h),capture_output=True,text=True,encoding='utf-8',env=e); assert p.returncode==0,p
    lg=T/st/'log.jsonl'; return p.stdout,(json.loads(lg.read_text(encoding='utf-8').splitlines()[-1]) if lg.exists() else None)
ok=lambda n,c: print('PASS' if c else 'FAIL',n)
use(10)
_,l=run('limit',st='a',agent_id='x'); ok('helper agent ignored',l['event']=='skipped')
_,l=run('limit',st='a',last_assistant_message='API Error: Rate limit reached'); ok('short rate limit ignored','short' in l.get('why',''))
_,l=run('limit',st='a',env={'CLAUDE_CODE_ENTRYPOINT':'sdk-cli'}); ok('scripted claude -p ignored','not a chat' in l.get('why',''))
_,l=run('limit',st='a',env={'CLAUDE_CODE_EXECPATH':'x'}); ok('nested helper run ignored','helper run' in l.get('why',''))
use(100); _,l=run('limit',st='a'); ok('Codex full: no launch, waits for reset','every agent' in l.get('why',''))
use(100,1); _,l=run('limit',st='b'); ok('Codex full but already reset: launches',l['event']=='handed over')
use(10); _,l=run('limit'); ok('limit: handed over',l['event']=='handed over' and l['agent_id']=='orca_session_id:abc')
b=pathlib.Path(l['brief']).read_text(encoding='utf-8'); ok('brief has requests, not notices or tool output','Build the thing – é' in b and 'go on' in b and 'a.py' in b and 'SECRET' not in b and 'task-notification' not in b)
import shutil
o,_=run('resume',sid='other'); ok('other chats get no note',o=='')
o,_=run('resume'); ok('returning Claude is told',"handed to codex" in o and 'orca_session_id:abc' in json.loads(o)['hookSpecificOutput']['additionalContext'])
o,_=run('resume'); ok('told only once',o=='')
fake.write_text(fake.read_text().replace("st.read_text() if st.exists() else 'done'","'working'"))
_,l=run('limit',sid='s2'); ok('second chat in same folder does not start a second agent','already working' in l.get('why',''))
p=subprocess.run([sys.executable,'-I',str(F),'limit'],input='not json',capture_output=True,text=True,env={**os.environ,'FAILOVER_STATE':str(T/'c')}); ok('broken input never fails the chat',p.returncode==0)
t=time.time(); [run('resume',sid='zz') for _ in range(5)]; print('cost per message: %.0f ms'%((time.time()-t)/5*1000))
shutil.rmtree(T)
