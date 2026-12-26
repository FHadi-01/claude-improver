"""Hand a task to the next agent when Claude Code hits its usage limit inside Orca.

Called by two Claude Code hooks (see ~/.claude/settings.json):
  failover.py limit    StopFailure/rate_limit: writes a brief, starts the next agent in the same workspace
  failover.py resume   UserPromptSubmit: tells the returning Claude that another agent worked on the task
A hook must never break a chat, so every error is logged and the exit code is always 0.
"""
import json, os, re, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATE = Path(os.environ.get("FAILOVER_STATE") or Path.home() / ".claude" / "agent-failover")
# Only a spent plan limit counts. A short "too many requests" also arrives as rate_limit, but passes by itself.
LIMIT = re.compile(r"hit your .{0,40}limit|usage limit reached|out of (extra )?usage", re.I)
NOT_TYPED = ("<task-notification", "<system-reminder", "<local-command", "<command-", "[Request interrupted", "Caveat:")


def log(**row):
    STATE.mkdir(parents=True, exist_ok=True)
    with (STATE / "log.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"), **row}, ensure_ascii=False) + "\n")


def load(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def save_record(session, record):
    folder = STATE / "handovers"
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f"{session}.tmp"
    tmp.write_text(json.dumps(record, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(folder / f"{session}.json")


def has_room(agent, full_at, now=None):
    """False only when Orca's newest reading says a window is spent and has not reset yet."""
    now = now or time.time()
    readings = load(Path(os.environ.get("ORCA_USER_DATA_PATH", "")) / "orca-usage-readings.json", {})
    for key, series in readings.get("series", {}).items():
        points = series.get("points") or []
        if key.startswith(f"local|{agent}|") and points:
            _, used, resets_at = points[-1]
            if used >= full_at and (resets_at or 0) > now:
                return False
    return True


def text_of(content):
    if isinstance(content, str):
        return content
    if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content or []):
        return ""
    return "\n".join(b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text")


def read_chat(path):
    asked, said, files, todos = [], [], [], None
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("isSidechain") or e.get("isMeta") or e.get("isApiErrorMessage"):
                continue
            message = e.get("message") or {}
            text = text_of(message.get("content")).strip()
            if e.get("type") == "user" and text and not text.startswith(NOT_TYPED):
                asked.append(text)
            elif e.get("type") == "assistant":
                if text:
                    said.append(text)
                for b in message.get("content") or []:
                    if isinstance(b, dict) and b.get("type") == "tool_use":
                        args = b.get("input") or {}
                        if b.get("name") in ("Edit", "Write", "NotebookEdit"):
                            p = args.get("file_path") or args.get("notebook_path")
                            if p and p not in files:
                                files.append(p)
                        elif b.get("name") == "TodoWrite":
                            todos = args.get("todos")
    return asked, said, files, todos


def clip(text, n):
    return text if len(text) <= n else text[:n] + " [cut]"


def quote(items, n):
    return "\n\n".join("> " + clip(t, n).replace("\n", "\n> ") for t in items) or "(none)"


def write_brief(hook, cwd):
    asked, said, files, todos = read_chat(hook["transcript_path"])
    if not asked:
        return None
    git = subprocess.run(["git", "status", "--short", "--branch"], cwd=cwd, capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=20).stdout
    recent = asked[-8:]
    if asked[0] not in recent:
        recent.insert(0, asked[0])
    todo = "\n".join(f"- [{t.get('status')}] {t.get('content')}" for t in todos or []) or "(no list was kept)"
    brief = f"""# Task taken over from Claude Code

Claude Code stopped in the middle of this task: {hook.get('last_assistant_message', '')}
Folder: {cwd}
Full chat, if you need more detail (large, search it instead of reading it all): {hook['transcript_path']}

## What the user asked, oldest first
The last message is the current request, unless it only says to go on.

{quote(recent, 3000)}

## What Claude said last

{quote(said[-10:], 1800)}

## Claude's task list
{todo}

## Files Claude changed in this chat
{chr(10).join('- ' + f for f in files[-40:]) or '(none)'}

## Git status when it stopped
```
{clip(git, 4000) or '(not a Git folder)'}
```
"""
    out = STATE / "briefs" / f"{time.strftime('%Y%m%d-%H%M%S')}-{hook['session_id'][:8]}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(brief, encoding="utf-8")
    return out


def orca(args, cwd, timeout=90):
    exe = os.environ.get("ORCA_CLI_COMMAND") or "orca"
    p = subprocess.run([exe, *args, "--json"], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout)
    try:
        return json.loads(p.stdout)
    except ValueError:
        return {"ok": False, "error": (p.stderr or p.stdout)[-600:]}


def find_key(node, key):
    if isinstance(node, dict):
        if isinstance(node.get(key), str):
            return node[key]
        node = list(node.values())
    if isinstance(node, list):
        for child in node:
            found = find_key(child, key)
            if found:
                return found
    return None


def launch(agent, brief, cwd):
    prompt = (
        f"Claude Code reached its usage limit in the middle of a task in this folder, and you take over. "
        f"First read the brief at {brief.as_posix()}. Then check git status to see what is already done, and finish "
        f"the task without redoing finished work. What the user allowed or refused in the brief also applies to you; "
        f"do not push, publish or delete anything they did not ask for. If the computer has an active-work note for "
        f"this task, take it over. When done, say briefly what you finished and what is left."
    )
    args = ["agent", "launch", "--agent", agent, "--prompt", prompt]
    reply = orca(args, cwd)
    operation = find_key(reply, "operationId")
    if not reply.get("ok") and operation:  # the reply was lost: same launch again, never a second agent
        reply = orca([*args, "--retry-launch", operation], cwd)
    return reply


def still_working(agent_id, cwd):
    shown = orca(["agent", "show", agent_id], cwd, timeout=30) if agent_id else {}
    return '"working"' in json.dumps(shown.get("result", {}))


def on_limit(hook):
    config = load(HERE / "config.json", {})
    session, cwd = hook.get("session_id", ""), hook.get("cwd") or os.getcwd()
    seen = {"session": session[:8], "cwd": cwd, "message": hook.get("last_assistant_message")}
    skip = None
    if not config.get("enabled"):
        skip = "turned off in config.json"
    elif hook.get("agent_id"):
        skip = "a helper agent stopped, not the chat itself"
    elif not LIMIT.search(f"{hook.get('last_assistant_message', '')} {hook.get('error_details', '')}"):
        skip = "short rate limit, not a spent plan limit"
    elif os.environ.get("CLAUDE_CODE_ENTRYPOINT") not in ("orca", "cli") or not os.environ.get("ORCA_USER_DATA_PATH"):
        skip = "not a chat inside Orca"
    elif os.environ.get("CLAUDE_CODE_EXECPATH"):  # only set in shells Claude opens, so this is a nested `claude -p`
        skip = "a helper run started by another agent, not a chat"
    if skip:
        return log(event="skipped", why=skip, **seen)

    for path in (STATE / "handovers").glob("*.json"):
        old = load(path, {})
        same_place = os.path.normcase(old.get("cwd", "")) == os.path.normcase(cwd)
        if same_place and time.time() - old.get("time", 0) < 86400 and still_working(old.get("agent_id"), cwd):
            return log(event="skipped", why=f"{old['agent']} is already working in this folder", **seen)

    agents = [a for a in config.get("order", []) if has_room(a, config.get("treat_as_full_at_percent", 98))]
    if not agents:
        return log(event="skipped", why="every agent in the list is at its limit; Orca continues Claude after the reset", **seen)
    brief = write_brief(hook, cwd)
    if not brief:
        return log(event="skipped", why="nothing asked in this chat yet", **seen)
    for agent in agents:
        reply = launch(agent, brief, cwd)
        if reply.get("ok"):
            outcome = (reply.get("result") or {}).get("outcome") or {}
            chat = outcome.get("sessionId")
            agent_id = f"orca_session_id:{chat}" if chat else outcome.get("handle")
            save_record(session, {"time": time.time(), "agent": agent, "agent_id": agent_id, "cwd": cwd,
                                  "brief": str(brief), "told": False})
            orca(["worktree", "set", "--worktree", "active", "--comment",
                  f"Claude hit its limit at {time.strftime('%H:%M')}; {agent} continues"], cwd, timeout=30)
            return log(event="handed over", to=agent, agent_id=agent_id, brief=str(brief), **seen)
        log(event="launch failed", to=agent, error=reply.get("error"), **seen)


def on_resume(hook):
    session = hook.get("session_id", "")
    path = STATE / "handovers" / f"{session}.json"
    if not session or not path.exists():
        return
    record = load(path, {})
    if not record or record.get("told"):
        return
    at = time.strftime("%H:%M on %d %B", time.localtime(record["time"]))
    exe = "orca"
    note = (
        f"While you were at your usage limit, this task was handed to {record['agent']} at {at}, in this same folder. "
        f"Before you change anything, run `{exe} agent show {record['agent_id']}` and "
        f"`{exe} agent read {record['agent_id']} --limit 5`. If it is still working, change nothing, tell the user it "
        f"has the task, and stop. If it finished, check its work with git status and git diff and do only what is left. "
        f"If it stopped halfway, continue from where it stopped. Brief it received: {record['brief']}"
    )
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": note}}))
    save_record(session, {**record, "told": True})
    log(event="told Claude about the hand-over", session=session[:8], agent=record["agent"])


if __name__ == "__main__":
    try:
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        {"limit": on_limit, "resume": on_resume}[sys.argv[1]](json.load(sys.stdin))
    except Exception as error:
        try:
            log(event="error", error=repr(error))
        except Exception:
            pass
    sys.exit(0)
