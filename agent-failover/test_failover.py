"""python test_failover.py - every rule, with a fake Orca and made-up usage numbers. Starts no agent, uses no tokens.
Three parts run side by side; `python test_failover.py claude` runs one of them."""
import json, os, shutil, sqlite3, subprocess, sys, tempfile, time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
T = Path(tempfile.mkdtemp(prefix="failover-test-"))
FAKE = T / "fake_orca.py"
FAKE.write_text('''import json, sys
from pathlib import Path
here = Path(__file__).parent; a = sys.argv[1:]
with (here / "calls").open("a", encoding="utf-8") as f: f.write(json.dumps(a) + "\\n")
states = json.loads((here / "state").read_text(encoding="utf-8"))
out = {"ok": True, "result": {}}
if a[:2] == ["agent", "launch"]: out["result"] = {"outcome": {"kind": "structured", "sessionId": "new-" + a[3], "handle": "structured-agent-session-abc"}}
if a[:2] == ["agent", "show"]:
    state, last = states.get(a[2].split(":")[1], states["*"])
    out["result"] = {"places": [] if state == "closed" else [{"state": state, "lastAssistantMessage": last}]}
if a[:2] == ["agent", "list"]: out["result"] = {"agents": [{"orcaSessionId": "by-folder", "agent": "codex", "kind": "chat", "worktreeId": "x::" + str(here / "work").replace("\\\\", "/")}]}
print(json.dumps(out))
''', encoding="utf-8")
(T / "orca.bat").write_text(f'@"{sys.executable}" "{FAKE}" %*')
CHAT = T / "chat.jsonl"
CHAT.write_text("\n".join(json.dumps(r) for r in [
    {"type": "user", "message": {"content": "Build the thing – é"}},
    {"type": "user", "message": {"content": "<task-notification>x"}},
    {"type": "assistant", "message": {"content": [{"type": "text", "text": "Working on it"}, {"type": "tool_use", "name": "Edit", "input": {"file_path": "a.py"}}]}},
    {"type": "user", "message": {"content": [{"type": "tool_result", "content": "SECRET-RESULT"}]}},
    {"type": "user", "message": {"content": [{"type": "text", "text": "go on"}]}}]), encoding="utf-8")
for d in ("orca-data", "work"):
    (T / d).mkdir()
db = sqlite3.connect(T / "orca-data" / "agent-session-domain.db")
db.execute("create table agent_session_records (session_id text, adopted_native_id text)")
db.executemany("insert into agent_session_records values (?, ?)", [("codex-1", "t1"), ("codex-2", "t2"), ("new-codex", "t3")])
db.commit(); db.close()
SOON, LATER = time.time() + 60, time.time() + 3 * 3600
failed, CASES = 0, []


def ok(name, passed, detail=""):
    global failed
    failed += not passed
    print("PASS" if passed else "FAIL", name, "" if passed else detail)


class Case:
    """One fresh state folder: who has used how much, and what the chats are doing."""
    def __init__(self, name, claude=10, codex=10, weekly=5, resets=LATER, **chats):
        self.state, self.codex_home, self.process, self.lines = T / name, T / name / "codex", None, {}
        self.codex_home.mkdir(parents=True)
        CASES.append(self)
        self.set(claude, codex, weekly, resets, **chats)
        self.env = {**{k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "ORCA", "FAILOVER"))}, "FAILOVER_STATE": str(self.state),
                    "FAILOVER_POLL": "0.1", "ORCA_CLI_COMMAND": str(T / "orca.bat"), "ORCA_USER_DATA_PATH": str(T / "orca-data"),
                    "CODEX_HOME": str(self.codex_home)}

    def set(self, claude=10, codex=10, weekly=5, resets=LATER, **chats):
        """chats: what Orca says about a chat by its ID, as state="done" or state=("done", "last message")"""
        now = time.time()
        (self.state / "patrol.alive").touch()
        os.utime(self.state / "patrol.alive", (now + 1e6, now + 1e6))  # no patrol unless a test starts it
        (self.state / "usage.json").write_text(json.dumps({"asked_at": now + 1e6, "at": now + 1e6, "history": [], "windows": {
            "session": {"used": claude, "resets_at": resets}, "weekly": {"used": weekly, "resets_at": now + 5e5}}}))
        (T / "orca-data" / "orca-usage-readings.json").write_text(json.dumps({"series": {"local|codex|default|session": {"points": [[now - 9999, codex, LATER]]}}}))
        (T / "state").write_text(json.dumps({"*": ["working", ""], **{k.replace("_", "-"): [v, ""] if isinstance(v, str) else v for k, v in chats.items()}}), encoding="utf-8")
        (T / "calls").write_text("")

    def run(self, command, *args, sid="s1", env={}, **fields):
        (T / "calls").write_text("")
        hook = {"session_id": sid, "transcript_path": str(CHAT), "cwd": str(T / "work"), "hook_event_name": "PostToolUse", **fields}
        p = subprocess.run([sys.executable, "-I", str(HERE / "failover.py"), command, *args], input=json.dumps(hook), capture_output=True, text=True,
                           encoding="utf-8", env={**self.env, "CLAUDE_CODE_ENTRYPOINT": "orca", "ORCA_AGENT_SESSION_ID": "own", **env}, timeout=20)
        out = json.loads(p.stdout) if p.stdout.strip() else {}
        return (out.get("hookSpecificOutput") or {}).get("additionalContext", "")

    def limit(self, **fields):
        return self.run("limit", **{"error": "rate_limit", "last_assistant_message": "You've hit your 5-hour limit · resets 5:40pm (America/Toronto)", **fields})

    def events(self, event=None):
        f = self.state / "log.jsonl"
        rows = [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()] if f.exists() else []
        return [r for r in rows if event in (None, r["event"])]

    def last(self):
        return (self.events() or [{}])[-1]

    def note(self, status, sid="s1"):
        (self.state / "notes").mkdir(exist_ok=True)
        (self.state / "notes" / f"{sid}.md").write_text(f"STATUS: {status}\nGoal: x\nNext: NEXT-STEP", encoding="utf-8")

    def task(self):
        return json.loads(next((self.state / "tasks").glob("*.json")).read_text(encoding="utf-8"))

    # Codex chats, written the way Codex writes its log
    def codex(self, *rows, chat="t1", ago=0, originator="orca_desktop", source="user"):
        day = self.codex_home / "sessions" / time.strftime("%Y/%m/%d")
        day.mkdir(parents=True, exist_ok=True)
        f = day / f"rollout-{chat}.jsonl"
        if not f.exists():
            rows = [("session_meta", {"id": chat, "cwd": str(T / "work"), "originator": originator, "thread_source": source, "source": "vscode"}), *rows]
        with f.open("a", encoding="utf-8") as out:
            for kind, payload in rows:
                at = datetime.fromtimestamp(time.time() - ago, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
                out.write(json.dumps({"timestamp": at, "ordinal": 1, "type": kind, "payload": payload}, separators=(",", ":"), ensure_ascii=False) + "\n")
        os.utime(f, (1, 1))  # as in real life, the file time says nothing

    def patrol(self):
        self.process = subprocess.Popen([sys.executable, "-I", str(HERE / "failover.py"), "patrol"], env=self.env, stdin=subprocess.DEVNULL)

    def until(self, check, seconds=8):
        end = time.time() + seconds
        while time.time() < end:
            try:
                if check():
                    return True
            except (OSError, StopIteration, ValueError):
                pass
            time.sleep(0.05)
        return False

    def quiet(self, seconds=1.2):  # time for about ten rounds of the patrol
        time.sleep(seconds)
        return True

    def end(self):
        if self.process:
            self.process.kill()
            self.process.wait()


START, OK = ("event_msg", {"type": "task_started"}), ("event_msg", {"type": "task_complete", "last_agent_message": "bye"})
STOPPED = ("event_msg", {"type": "turn_aborted", "reason": "interrupted"})
CUT = ("event_msg", {"type": "task_complete", "last_agent_message": None, "error": {"message": "You’ve hit your usage limit. Try again at 6:42 PM.", "codex_error_info": "usage_limit_exceeded"}})
UPGRADE = ("event_msg", {"type": "task_complete", "last_agent_message": None, "error": {"message": "To use Codex with your ChatGPT plan, upgrade to Plus: https://chatgpt.com/explore/plus.", "codex_error_info": "usage_limit_exceeded"}})
EMPTY = ("event_msg", {"type": "token_count", "rate_limits": {"limit_id": "premium", "primary": None, "secondary": None}})


def used(session, weekly=5, resets=None):
    return "event_msg", {"type": "token_count", "rate_limits": {"limit_id": "codex", "primary": {"used_percent": session, "resets_at": resets or LATER},
                                                               "secondary": {"used_percent": weekly, "resets_at": LATER + 5e5}}}


def item(kind, **fields):
    return "event_msg", {"type": "item_completed", "thread_id": "t1", "item": {"type": kind, **fields}}


ASKED = item("UserMessage", content=[{"type": "text", "text": "Paint the shed – é"}])
WORK = [START, ASKED, item("AgentMessage", content=[{"type": "Text", "text": "Mixing paint"}]), item("FileChange", changes={"shed.py": {}})]
NOW = '"--now"'


def calls():
    return (T / "calls").read_text(encoding="utf-8")


def claude():
    import usage as u
    now = datetime(2026, 12, 25, 22, 0)
    w = u.parse_claude("Current session: 86% used · 4h 21m of 5h · resets Dec 25, 10:40pm (America/Toronto)\nCurrent week (all models): 0% used · resets Jan 1, 2027, 10pm (America/Toronto)")
    ok("reads Claude's /usage text", w["session"]["used"] == 86 and w["weekly"]["used"] == 0 and w["weekly"]["resets_at"] == datetime(2027, 1, 1, 22).timestamp(), w)
    ok("reads every way a reset time is written", [u.parse_reset(t, now) for t in ("Dec 25, 10:40pm", "Jan 1, 10pm", "5:40pm")] ==
       [datetime(2026, 12, 25, 22, 40).timestamp(), datetime(2027, 1, 1, 22).timestamp(), datetime(2026, 12, 26, 17, 40).timestamp()])

    c = Case("quiet", claude=50)
    ok("plenty left: says nothing", c.run("check") == "" and not c.events())
    c.set(claude=88)
    first = c.run("check")
    ok("88%: prepare, once per limit period", "be ready to hand over" in first and c.run("check") == "", first)
    c.set(claude=95)
    ok("95%: wrap up, once", "moves to Codex" in c.run("check") and c.run("check") == "")
    c.run("stop")
    ok("finished without a note: nothing moves", c.last()["event"] == "no hand-over needed" and "launch" not in calls(), c.last())

    c = Case("planned", claude=95)
    c.run("check"); c.note("continue"); c.run("stop")
    ok("wrapped up with work left: Codex starts", c.last()["event"] == "handed over" and c.last()["kind"] == "planned", c.last())
    ok("Claude's note is in the brief", "NEXT-STEP" in Path(c.last()["brief"]).read_text(encoding="utf-8"))
    ok("returning Claude is told, once", "handed to Codex" in c.run("check") and c.run("check") == "")
    c.run("check", sid="s2")
    ok("second chat in that folder is not asked to move", "asked to wrap up" not in [e["event"] for e in c.events() if e.get("session") == "s2"])

    c = Case("old-note", claude=95)
    c.note("continue"); os.utime(c.state / "notes" / "s1.md", (1, 1)); c.run("check"); c.run("stop")
    ok("an old note does not count", c.last()["event"] == "no hand-over needed", c.last())
    c = Case("reset-soon", claude=95, resets=SOON)
    ok("95% but it resets in a minute: no switch", "moves to Codex" not in c.run("check"))
    c = Case("codex-low", claude=95, codex=90)
    ok("Codex is low too: only prepare", "be ready to hand over" in c.run("check"))
    c = Case("no-plan", claude=95)
    c.codex(START, ("event_msg", {"type": "token_count", "rate_limits": {"limit_id": "codex", "plan_type": "plus", "primary": {"used_percent": 1, "resets_at": LATER}}}), OK, ago=60, originator="Codex Desktop")
    ok("Codex has a paid plan: it takes over", "moves to Codex" in c.run("check", sid="s8"))
    c.codex(START, UPGRADE, chat="t2", originator="Codex Desktop")
    said = c.run("check"); c.limit()
    ok("Codex has no plan any more: nothing moves to it", "moves to Codex" not in said and "launch" not in calls() and "every agent" in c.last()["why"], (said, c.last()))
    c = Case("weekly", claude=20, weekly=98)
    ok("the weekly limit counts as well", "weekly limit" in c.run("check"))
    c = Case("helper", claude=95)
    ok("a helper agent reports in time, once", "report what you have found" in c.run("check", agent_id="h1") and c.run("check", agent_id="h1") == "")

    c = Case("cut-off")
    c.limit(agent_id="x"); ok("cut off: helper agent ignored", c.last()["event"] == "skipped")
    c.limit(last_assistant_message="API Error: Rate limit reached"); ok("cut off: short rate limit ignored", "short" in c.last()["why"])
    c.limit(env={"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"}); ok("cut off: scripted claude -p ignored", "not a chat" in c.last()["why"])
    c.limit(env={"CLAUDE_CODE_EXECPATH": "x"}); ok("cut off: nested helper run ignored", "helper run" in c.last()["why"])
    c.set(codex=100); c.limit(); ok("cut off: Codex full, waits for the reset", "every agent" in c.last()["why"])
    c.set(); c.limit(); ok("cut off: Codex starts at once", c.last()["event"] == "handed over", c.last())
    text = Path(c.last()["brief"]).read_text(encoding="utf-8")
    ok("brief has requests, not notices or tool output", all(x in text for x in ("Build the thing – é", "go on", "a.py")) and "SECRET" not in text and "task-notification" not in text)
    c.limit(sid="s2"); ok("cut off: no second agent in the same folder", "already working" in c.last()["why"], c.last())

    p = subprocess.run([sys.executable, "-I", str(HERE / "failover.py"), "stop"], input="not json", text=True, capture_output=True, env={**os.environ, "FAILOVER_STATE": str(T / "broken")})
    ok("broken input never fails a chat", p.returncode == 0)


def both_ways():
    # --- Codex took over from Claude (chat t3 is the one that was launched)
    def taken_over(name, **start):
        c = Case(name, claude=95, **start)
        c.run("check"); c.note("continue"); c.run("stop")
        c.set(**start)
        return c
    c = taken_over("done", new_codex=("done", "All finished.")); c.codex(*WORK, used(20), OK, chat="t3"); c.patrol()
    ok("Codex finished: nothing goes back", c.until(lambda: c.task()["status"] == "finished") and '"send"' not in calls(), c.events()); c.end()
    c = taken_over("back", new_codex="done"); c.codex(*WORK, used(99), EMPTY, CUT, chat="t3"); c.patrol()
    ok("Codex cut off: the same Claude chat gets the task back", c.until(lambda: c.task()["owner"] == "claude") and '"send", "--id", "orca_session_id:own"' in calls() and "launch" not in calls(), c.events())
    c.quiet(); ok("and only once", calls().count('"send"') == 1, calls()); c.end()
    c = taken_over("codex-warned"); c.codex(*WORK, used(95), chat="t3"); c.patrol()
    ok("Codex runs low: asked to wrap up", c.until(lambda: NOW in calls()) and "moves to Claude" in calls() and "orca_session_id:new-codex" in calls(), calls())
    c.note("continue", sid="t3"); c.codex(OK, chat="t3")
    ok("then the same Claude chat continues", c.until(lambda: c.task()["owner"] == "claude") and '"--id", "orca_session_id:own"' in calls() and "launch" not in calls(), calls()); c.end()

    # --- chats that start in Codex
    c = Case("x-quiet"); c.codex(*WORK, used(50)); c.patrol(); c.quiet()
    ok("Codex, plenty left: says nothing", not c.events() and '"send"' not in calls(), c.events())
    c.codex(used(88)); first = c.until(lambda: NOW in calls()); c.codex(used(89)); c.quiet()
    ok("Codex 88%: prepare, once", first and calls().count(NOW) == 1 and "be ready to hand over" in calls() and "orca_session_id:codex-1" in calls(), calls())
    c.codex(used(95)); c.until(lambda: calls().count(NOW) == 2); c.codex(used(96)); c.quiet()
    ok("Codex 95%: wrap up, once", calls().count(NOW) == 2 and "moves to Claude" in calls(), calls())
    c.codex(OK); ok("Codex finished without a note: nothing moves", c.until(lambda: c.events("no hand-over needed")) and "launch" not in calls(), c.events()); c.end()

    c = Case("x-planned"); c.codex(*WORK, used(95)); c.patrol(); c.until(lambda: NOW in calls()); c.note("continue", sid="t1"); c.codex(OK)
    ok("Codex wrapped up with work left: Claude starts", c.until(lambda: c.events("handed over")) and '"--agent", "claude"' in calls(), c.events())
    text = Path(c.last()["brief"]).read_text(encoding="utf-8")
    ok("Codex's note, request, reply and files are in the brief", all(x in text for x in ("NEXT-STEP", "Paint the shed – é", "Mixing paint", "shed.py")), text)
    c.codex(START, used(3)); told = c.until(lambda: "handed to Claude" in calls()); c.codex(used(4)); c.quiet()
    ok("Codex wakes after its reset: told that Claude has the task, once", told and calls().count("handed to Claude") == 1, calls()); c.end()
    c.set(claude=95); asked = c.run("check", sid="s9", env={"ORCA_AGENT_SESSION_ID": "new-claude"})
    ok("the Claude chat that took over runs low: asked to wrap up", "moves to Codex" in asked, asked)
    c.note("continue", sid="s9"); c.codex(used(4)); c.run("stop", sid="s9", env={"ORCA_AGENT_SESSION_ID": "new-claude"})
    ok("and the same Codex chat gets it back", '"send", "--id", "orca_session_id:codex-1"' in calls() and "launch" not in calls() and c.task()["owner"] == "codex", calls())


def codex():
    c = Case("x-cut"); c.codex(*WORK, used(99, 70), EMPTY, CUT); c.patrol()
    ok("Codex cut off: Claude starts at once", c.until(lambda: c.events("handed over")) and c.last()["kind"] == "cut off" and "launch" in calls(), c.events())
    c.codex(*WORK, used(100), EMPTY, CUT, chat="t2"); skipped = c.until(lambda: c.events("skipped"))
    ok("Codex cut off: no second agent in the same folder", skipped and "Claude is already working" in c.last()["why"], c.events())
    c.set(new_claude="done"); ok("Claude finished it: closed", c.until(lambda: c.task()["status"] == "finished"), c.task()); c.end()

    c = Case("x-both", claude=100); c.codex(*WORK, used(99), EMPTY, CUT); c.patrol(); waited = c.until(lambda: c.events("waiting")); c.quiet()
    ok("both out: waits", waited and "launch" not in calls() and len(c.events()) == 1, c.events())
    c.set(claude=0); ok("Claude resets first: Claude continues", c.until(lambda: c.events("handed over")), c.events()); c.end()
    c = Case("x-both-2", claude=100); c.codex(*WORK, used(99), EMPTY, CUT); c.patrol(); c.until(lambda: c.events("waiting"))
    c.codex(START, used(1)); c.quiet(); c.set(claude=0); c.quiet()
    ok("Codex resets first: Codex keeps it", "launch" not in calls() and not c.events("handed over"), c.events()); c.end()

    c = Case("x-ignored"); c.codex(*WORK, used(99), CUT, ago=3600); c.codex(*WORK, used(99), CUT, chat="t2", source="subagent")
    c.codex(*WORK, used(99), CUT, chat="t4", originator="Codex Desktop"); c.patrol(); c.quiet()
    ok("old stops, helper agents and the Codex app are left alone", not c.events() and "launch" not in calls(), c.events()); c.end()
    c = Case("x-stopped"); c.codex(*WORK, used(95)); c.patrol(); c.until(lambda: NOW in calls()); c.note("continue", sid="t1"); c.codex(STOPPED)
    ok("you stop Codex yourself: nothing moves", c.until(lambda: c.events("no hand-over needed")) and c.quiet() and "launch" not in calls(), c.events()); c.end()
    c = Case("x-soon"); c.codex(*WORK, used(95, resets=SOON + 60)); c.patrol(); c.quiet()
    ok("Codex 95% but it resets in two minutes: no switch", NOW not in calls(), calls()); c.end()
    c = Case("x-newest"); c.codex(*WORK, used(95))
    for n in range(4):
        c.codex(*WORK, used(20), OK, chat=f"old{n}", ago=7200, originator="Codex Desktop")
        os.utime(next(c.codex_home.rglob(f"*old{n}*")))
    c.patrol(); ok("the active chat is found among logs with a newer file time", c.until(lambda: NOW in calls()), c.events()); c.end()
    c = Case("x-no-db"); os.rename(T / "orca-data" / "agent-session-domain.db", T / "hidden.db"); (T / "orca-data" / "agent-session-domain.db").write_text("changed")
    c.codex(*WORK, used(95)); c.patrol(); ok("Orca's database changed: found by folder", c.until(lambda: NOW in calls()) and "orca_session_id:by-folder" in calls(), calls()); c.end()
    os.replace(T / "hidden.db", T / "orca-data" / "agent-session-domain.db")

    c = Case("one"); c.patrol(); c.quiet(0.6); second = subprocess.run([sys.executable, "-I", str(HERE / "failover.py"), "patrol"], env=c.env, timeout=10)
    ok("only one patrol runs", second.returncode == 0 and c.process.poll() is None); c.end()


def speed():
    c = Case("speed", claude=50); t = time.time()
    for _ in range(5):
        c.run("check")
    print(f"time added per step: {(time.time() - t) / 5 * 1000:.0f} ms")


PARTS = {f.__name__: f for f in (claude, both_ways, codex)}
try:
    if len(sys.argv) > 1:
        PARTS[sys.argv[1]]()
    else:
        running = [subprocess.Popen([sys.executable, __file__, p], stdout=subprocess.PIPE, text=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"}) for p in PARTS]
        for p in running:
            print(p.communicate()[0].rsplit("\n", 2)[0])
            failed += p.returncode != 0
        speed()
finally:
    for c in CASES:
        c.end()
    time.sleep(0.5)
    shutil.rmtree(T, ignore_errors=True)
print("ALL PASS" if not failed else "SOMETHING FAILED")
sys.exit(bool(failed))
