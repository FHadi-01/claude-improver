"""python test_failover.py - every rule, with a fake Orca and made-up usage numbers. Starts no agent, uses no tokens."""
import json, os, shutil, subprocess, sys, tempfile, threading, time
from datetime import datetime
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
state = (here / "state").read_text().split("|")
out = {"ok": True, "result": {}}
if a[:2] == ["agent", "launch"]: out["result"] = {"outcome": {"kind": "structured", "sessionId": "abc", "handle": "structured-agent-session-abc"}}
if a[:2] == ["agent", "show"]: out["result"] = {"places": [] if state[0] == "closed" else [{"state": state[0], "lastAssistantMessage": state[1]}]}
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
for d in ("orca-data", "codex", "work"):
    (T / d).mkdir()
SOON, LATER = time.time() + 60, time.time() + 3 * 3600
failed = 0


def ok(name, passed, detail=""):
    global failed
    failed += not passed
    print("PASS" if passed else "FAIL", name, "" if passed else detail)


class Case:
    """One fresh state folder: who has used how much, and what the other agent is doing."""
    def __init__(self, name, claude=10, codex=10, weekly=5, resets=LATER, agent="working|"):
        self.state = T / name
        self.state.mkdir()
        self.set(claude, codex, weekly, resets, agent)

    def set(self, claude=10, codex=10, weekly=5, resets=LATER, agent="working|"):
        now = time.time()
        (self.state / "usage.json").write_text(json.dumps({"asked_at": now + 1e6, "at": now + 1e6, "history": [], "windows": {
            "session": {"used": claude, "resets_at": resets}, "weekly": {"used": weekly, "resets_at": now + 5e5}}}))
        (T / "orca-data" / "orca-usage-readings.json").write_text(json.dumps({"series": {"local|codex|default|session": {"points": [[now, codex, LATER]]}}}))
        (T / "state").write_text(agent)

    def run(self, command, *args, sid="s1", env={}, **fields):
        (T / "calls").write_text("")
        hook = {"session_id": sid, "transcript_path": str(CHAT), "cwd": str(T / "work"), "hook_event_name": "PostToolUse", **fields}
        full = {**{k: v for k, v in os.environ.items() if k not in ("CLAUDE_CODE_EXECPATH", "FAILOVER_OFF")}, "FAILOVER_STATE": str(self.state),
                "FAILOVER_POLL": "0.2", "ORCA_CLI_COMMAND": str(T / "orca.bat"), "CLAUDE_CODE_ENTRYPOINT": "orca", "ORCA_AGENT_SESSION_ID": "own",
                "ORCA_USER_DATA_PATH": str(T / "orca-data"), "CODEX_HOME": str(T / "codex"), **env}
        p = subprocess.run([sys.executable, "-I", str(HERE / "failover.py"), command, *args], input=json.dumps(hook), capture_output=True,
                           text=True, encoding="utf-8", env=full, timeout=20)
        self.crashed = p.returncode != 0
        out = json.loads(p.stdout) if p.stdout.strip() else {}
        return (out.get("hookSpecificOutput") or {}).get("additionalContext", "")

    def limit(self, **fields):
        return self.run("limit", **{"error": "rate_limit", "last_assistant_message": "You've hit your 5-hour limit · resets 5:40pm (America/Toronto)", **fields})

    def events(self):
        f = self.state / "log.jsonl"
        return [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()] if f.exists() else []

    def last(self):
        return (self.events() or [{}])[-1]

    def note(self, status, sid="s1"):
        (self.state / "notes").mkdir(exist_ok=True)
        (self.state / "notes" / f"{sid}.md").write_text(f"STATUS: {status}\nGoal: x\nNext: NEXT-STEP", encoding="utf-8")

    def record(self, sid="s1", **changes):
        f = self.state / "handovers" / f"{sid}.json"
        r = json.loads(f.read_text(encoding="utf-8"))
        if changes:
            r.update(changes)
            f.write_text(json.dumps(r), encoding="utf-8")
        return r

    def finish(self):  # stop the watcher that the hand-over started
        for f in (self.state / "handovers").glob("*.json"):
            self.record(f.stem, status="stopped by test")


def calls():
    return (T / "calls").read_text(encoding="utf-8")


try:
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
    ok("95%: wrap up, once", "moves to codex" in c.run("check") and c.run("check") == "")
    c.run("stop")
    ok("finished without a note: nothing moves", c.last()["event"] == "no hand-over needed" and "launch" not in calls(), c.last())

    c = Case("planned", claude=95)
    c.run("check"); c.note("continue"); c.run("stop")
    ok("wrapped up with work left: Codex starts", c.last()["event"] == "handed over" and c.last()["kind"] == "planned", c.last())
    ok("Claude's note is in the brief", "NEXT-STEP" in Path(c.last()["brief"]).read_text(encoding="utf-8"))
    ok("returning Claude is told, once", "handed to codex" in c.run("check") and c.run("check") == "")
    c.run("check", sid="s2")
    ok("second chat in that folder is not asked to move", "asked to wrap up" not in [e["event"] for e in c.events() if e.get("session") == "s2"])
    c.finish()

    c = Case("old-note", claude=95)
    c.note("continue"); os.utime(c.state / "notes" / "s1.md", (1, 1)); c.run("check"); c.run("stop")
    ok("an old note does not count", c.last()["event"] == "no hand-over needed", c.last())
    c = Case("reset-soon", claude=95, resets=SOON)
    ok("95% but it resets in a minute: no switch", "moves to codex" not in c.run("check"))
    c = Case("codex-low", claude=95, codex=90)
    ok("Codex is low too: only prepare", "be ready to hand over" in c.run("check"))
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
    c.finish()

    def way_back(name, kind="planned", **start):
        c = Case(name, **start)
        (c.state / "handovers").mkdir()
        (c.state / "handovers" / "s1.json").write_text(json.dumps({"time": time.time(), "kind": kind, "status": "active", "agent": "codex", "agent_id": "orca_session_id:abc",
                                                                  "claude_id": "orca_session_id:own", "cwd": str(T / "work"), "brief": "b.md", "told": kind == "planned"}), encoding="utf-8")
        return c
    c = way_back("done", agent="done|All finished."); c.run("watch", "s1")
    ok("Codex finished: nothing goes back", c.record()["status"] == "finished" and "send" not in calls(), c.record())
    c = way_back("back", agent="done|You've hit your usage limit. Try again later."); c.run("watch", "s1")
    ok("Codex cut off: the same Claude chat gets the task back", c.record()["status"] == "returned" and '"--id", "orca_session_id:own"' in calls(), calls())
    c = way_back("orca-first", kind="cut off", agent="done|You've hit your usage limit."); t = time.time(); c.run("watch", "s1")
    ok("after a hard stop Orca gets time to wake Claude first", c.record()["status"] == "returned" and time.time() - t > 1.6)

    c = way_back("codex-warned", codex=95)
    def codex_wraps_up():
        for _ in range(100):
            if "--now" in calls():
                c.note("continue"); (T / "state").write_text("done|Claude continues.")
                return
            time.sleep(0.1)
    th = threading.Thread(target=codex_wraps_up); th.start(); c.run("watch", "s1"); th.join()
    ok("Codex runs low: asked to wrap up, then Claude continues", c.record()["status"] == "returned" and calls().count('"--now"') == 1 and '"orca_session_id:own"' in calls(), calls())

    p = subprocess.run([sys.executable, "-I", str(HERE / "failover.py"), "stop"], input="not json", text=True, capture_output=True, env={**os.environ, "FAILOVER_STATE": str(T / "broken")})
    ok("broken input never fails a chat", p.returncode == 0)
    c = Case("speed", claude=50); t = time.time()
    for _ in range(5):
        c.run("check")
    print(f"time added per step: {(time.time() - t) / 5 * 1000:.0f} ms")
finally:
    time.sleep(1)
    shutil.rmtree(T, ignore_errors=True)
print("ALL PASS" if not failed else f"{failed} FAILED")
sys.exit(bool(failed))
