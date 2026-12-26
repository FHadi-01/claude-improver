"""Keep a task going when an agent runs low on usage: hand it to the next agent, and back again.

Claude Code hooks in ~/.claude/settings.json call this inside every chat:
  failover.py check   after every tool and every message: how much is left? Prepare, or ask Claude to wrap up
  failover.py stop    Claude ended its turn: if it wrapped up with work left, start the next agent
  failover.py limit   the limit cut Claude off anyway: start the next agent at once
Started by this script itself:
  failover.py watch <chat>   follows the agent that took over, and gives the task back when that one runs low
For people and agents:
  failover.py left    print what is left for each agent
A hook must never break a chat, so every error is logged and the exit code is always 0.
"""
import json, os, re, subprocess, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.dont_write_bytecode = True
from usage import NO_WINDOW, STATE, describe, level, load, refresh_claude, refresh_due, save, usage

HERE = Path(__file__).resolve().parent
CONFIG = load(os.environ.get("FAILOVER_CONFIG") or HERE / "config.json", {})
# Only a spent plan limit counts. A short "too many requests" also arrives as rate_limit, but passes by itself.
LIMIT = re.compile(r"hit your .{0,40}limit|usage limit reached|out of (extra )?usage", re.I)
NOT_TYPED = ("<task-notification", "<system-reminder", "<local-command", "<command-", "[Request interrupted", "Caveat:",
             "[Agent failover]")
POLL = float(os.environ.get("FAILOVER_POLL", 30))


def log(**row):
    STATE.mkdir(parents=True, exist_ok=True)
    with (STATE / "log.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"), **row}, ensure_ascii=False) + "\n")


def start_in_background(*args):
    flags = NO_WINDOW | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    command = [sys.executable, "-I", str(Path(__file__).resolve()), *args]
    quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=STATE)
    try:  # leave the chat's process group, so that closing the chat does not stop the watcher
        subprocess.Popen(command, creationflags=flags | getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0), **quiet)
    except OSError:
        subprocess.Popen(command, creationflags=flags, **quiet)


def not_a_chat(hook):
    if not CONFIG.get("enabled") or os.environ.get("FAILOVER_OFF"):
        return "turned off"
    if os.environ.get("CLAUDE_CODE_ENTRYPOINT") not in ("orca", "cli") or not os.environ.get("ORCA_USER_DATA_PATH"):
        return "not a chat inside Orca"
    if os.environ.get("CLAUDE_CODE_EXECPATH"):  # only set in shells Claude opens, so this is a nested `claude -p`
        return "a helper run started by another agent, not a chat"
    return None


# --- the brief for the next agent -------------------------------------------------------------------------------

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


def note_path(session):
    return STATE / "notes" / f"{session}.md"


def note_says_continue(session, since):
    """True when the agent wrapped up after `since` and said that work is left."""
    try:
        path = note_path(session)
        head = path.read_text(encoding="utf-8", errors="replace")[:200].upper()
        return path.stat().st_mtime >= since - 1 and "STATUS: CONTINUE" in head
    except OSError:
        return False


def write_brief(hook, cwd, why):
    asked, said, files, todos = read_chat(hook["transcript_path"])
    if not asked:
        return None
    git = subprocess.run(["git", "status", "--short", "--branch"], cwd=cwd, capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=20, creationflags=NO_WINDOW).stdout
    recent = asked[-8:]
    if asked[0] not in recent:
        recent.insert(0, asked[0])
    todo = "\n".join(f"- [{t.get('status')}] {t.get('content')}" for t in todos or []) or "(no list was kept)"
    running = "\n".join(f"- {t.get('type')}: {t.get('description')} {t.get('command', '')}"
                        for t in hook.get("background_tasks") or []) or "(nothing)"
    note = note_path(hook["session_id"])
    own = note.read_text(encoding="utf-8", errors="replace") if note.exists() else "(it had no time to write one)"
    brief = f"""# Task taken over from Claude Code

Claude Code stopped before this task was finished: {why}
Folder: {cwd}
Full chat, if you need more detail (large, search it instead of reading it all): {hook['transcript_path']}

## Claude's hand-over note
{clip(own, 9000)}

## What the user asked, oldest first
The last message is the current request, unless it only says to go on.

{quote(recent, 3000)}

## What Claude said last

{quote(said[-6:], 1500)}

## Claude's task list
{todo}

## Still running in the background when it stopped
{running}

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


# --- Orca -------------------------------------------------------------------------------------------------------

def orca(args, cwd=None, timeout=90):
    exe = os.environ.get("ORCA_CLI_COMMAND") or "orca"
    p = subprocess.run([exe, *args, "--json"], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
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


def chat_state(agent_id):
    """('working' | 'done' | 'blocked' | 'waiting' | 'closed' | 'unknown', last message)"""
    reply = orca(["agent", "show", agent_id], timeout=30) if agent_id else {}
    if not reply.get("ok"):
        return "unknown", ""
    places = (reply.get("result") or {}).get("places") or []
    return (places[0].get("state") or "unknown", places[0].get("lastAssistantMessage") or "") if places else ("closed", "")


def send(agent_id, text, now=False):
    """now=True reaches an agent in the middle of its work; otherwise the message waits for its turn to end."""
    return orca(["agent", "send", "--id", agent_id, *(["--now"] if now else []), "--text", text])


def launch(agent, prompt, cwd):
    args = ["agent", "launch", "--agent", agent, "--prompt", prompt]
    reply = orca(args, cwd)
    operation = find_key(reply, "operationId")
    if not reply.get("ok") and operation:  # the reply was lost: same launch again, never a second agent
        reply = orca([*args, "--retry-launch", operation], cwd)
    outcome = (reply.get("result") or {}).get("outcome") or {}
    chat = outcome.get("sessionId")
    return reply, f"orca_session_id:{chat}" if chat else outcome.get("handle")


# --- handing over ----------------------------------------------------------------------------------------------

def records():
    for path in (STATE / "handovers").glob("*.json"):
        record = load(path, {})
        if record and time.time() - record.get("time", 0) < 2 * 86400:
            yield path.stem, record


def busy_here(cwd):
    """The agent that already took over in this folder, if it is still at it."""
    for _, r in records():
        if r.get("status") == "active" and os.path.normcase(r.get("cwd", "")) == os.path.normcase(cwd):
            if chat_state(r.get("agent_id"))[0] in ("working", "blocked", "waiting"):
                return r["agent"]
    return None


def agents_with_room(limit_name):
    """Agents in the order you chose whose every window is below that threshold."""
    return [a for a in CONFIG.get("order", [])
            if all(w["used"] < CONFIG[limit_name][name] for name, w in usage(a)[1].items())]


def hand_over(hook, kind, why, agents):
    session, cwd = hook["session_id"], hook.get("cwd") or os.getcwd()
    brief = write_brief(hook, cwd, why)
    if not brief:
        return log(event="skipped", why="nothing asked in this chat yet", session=session[:8])
    prompt = (
        f"Claude Code is out of usage in the middle of a task in this folder, and you take over. First read the brief at "
        f"{brief.as_posix()}. Then check git status to see what is already done, and finish the task without redoing "
        f"finished work. What the user allowed or refused in the brief also applies to you; do not push, publish or "
        f"delete anything they did not ask for. If the computer has an active-work note for this task, take it over. "
        f"When done, say briefly what you finished and what is left."
    )
    for agent in agents:
        reply, agent_id = launch(agent, prompt, cwd)
        if reply.get("ok"):
            own = os.environ.get("ORCA_AGENT_SESSION_ID")
            save(STATE / "handovers" / f"{session}.json", {
                "time": time.time(), "kind": kind, "status": "active", "agent": agent, "agent_id": agent_id,
                "claude_id": f"orca_session_id:{own}" if own else None, "cwd": cwd, "brief": str(brief), "told": False,
                "seen_at": time.time()})
            start_in_background("watch", session)
            orca(["worktree", "set", "--worktree", "active", "--comment",
                  f"{time.strftime('%H:%M')}: Claude is low on usage, {agent} continues"], cwd, timeout=30)
            log(event="handed over", kind=kind, to=agent, agent_id=agent_id, brief=str(brief), session=session[:8], cwd=cwd)
            return agent
        log(event="launch failed", to=agent, error=reply.get("error"), session=session[:8])
    return None


def on_limit(hook):
    seen = {"session": hook.get("session_id", "")[:8], "message": hook.get("last_assistant_message")}
    skip = not_a_chat(hook)
    if not skip and hook.get("agent_id"):
        skip = "a helper agent stopped, not the chat itself"
    if not skip and not LIMIT.search(f"{hook.get('last_assistant_message', '')} {hook.get('error_details', '')}"):
        skip = "short rate limit, not a spent plan limit"
    if not skip:
        busy = busy_here(hook.get("cwd") or os.getcwd())
        skip = f"{busy} is already working in this folder" if busy else None
    agents = [] if skip else agents_with_room("switch_at")
    if not skip and not agents:
        skip = "every agent in the list is at its limit; Orca continues Claude after the reset"
    if skip:
        return log(event="skipped", why=skip, **seen)
    hand_over(hook, "cut off", hook.get("last_assistant_message", ""), agents)


def on_stop(hook):
    if not_a_chat(hook) or hook.get("agent_id"):
        return
    session = hook["session_id"]
    path = STATE / "chats" / f"{session}.json"
    chat = load(path, {})
    asked = chat.get("wrap_up_asked_at")
    if not asked:
        return
    save(path, {**chat, "wrap_up_asked_at": None})
    if not note_says_continue(session, asked):
        return log(event="no hand-over needed", why="Claude finished the task before the limit", session=session[:8])
    agents = agents_with_room("prepare_at")
    if busy_here(hook.get("cwd") or os.getcwd()) or not agents:
        return log(event="skipped", why="no free agent at the moment Claude stopped", session=session[:8])
    agent = hand_over(hook, "planned", "it is almost out of usage and wrapped up in time", agents)
    if agent:
        print(json.dumps({"systemMessage": f"Claude is almost out of usage. {agent} continues this task in a new tab."}))


# --- watching what is left --------------------------------------------------------------------------------------

def wrap_up_text(note, whose, window, to):
    return (
        f"[Agent failover] {whose} plan is almost used up: {window}. This task moves to {to} as soon as you end your turn. "
        f"Do this now, in as few steps as you can:\n"
        f"1. Leave the files in a working state and start nothing new. Stop background work that would still change files.\n"
        f"2. Write the hand-over note {note}. The first line must be exactly `STATUS: continue`. Then, under a page: the goal in "
        f"the user's words, what is done and how you know, the exact next step, what is half finished, what the user "
        f"allowed and refused, and what not to repeat. No passwords or keys.\n"
        f"3. End your turn with one sentence that tells the user {to} continues.\n"
        f"Exception: if only your final answer is left, give it and do not write the note; then nothing moves."
    )


def prepare_text(note, whose, window):
    return (
        f"[Agent failover] {whose} plan is running low: {window}. Keep working, but be ready to hand over: write a short "
        f"note to {note} now and update it after each finished step (goal, done, next step, what the user allowed and "
        f"refused, what not to repeat; no passwords or keys). First line: `STATUS: working`. No need to mention this to the user."
    )


def told_text(r):
    at = time.strftime("%H:%M on %d %B", time.localtime(r["time"]))
    return (
        f"[Agent failover] This task was handed to {r['agent']} at {at}, in this same folder, because your usage was running out. "
        f"Before you change anything, run `orca agent show {r['agent_id']}` and `orca agent read {r['agent_id']} --limit 5`. "
        f"If it is still working, change nothing, tell the user it has the task, and stop. If it finished, check its work "
        f"with git status and git diff and do only what is left. If it stopped halfway, continue from where it stopped. "
        f"Brief it received: {r['brief']}"
    )


def on_check(hook):
    if not_a_chat(hook):
        return
    session, event, now = hook["session_id"], hook.get("hook_event_name", "PostToolUse"), time.time()
    if refresh_due(now):
        start_in_background("refresh")
    for name, r in records():  # a watcher that died, for example in a restart, is started again
        if r.get("status") == "active" and now - r.get("seen_at", 0) > max(180, 6 * POLL):
            save(STATE / "handovers" / f"{name}.json", {**r, "seen_at": now})
            start_in_background("watch", name)

    def say(text):
        print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}))

    helper = hook.get("agent_id")
    record_path = STATE / "handovers" / f"{session}.json"
    record = load(record_path, {})
    if record and not record.get("told") and not helper:
        save(record_path, {**record, "told": True})
        log(event="told Claude about the hand-over", session=session[:8], agent=record["agent"])
        return say(told_text(record))

    state, name, window = level("claude", CONFIG, now)
    if not state:
        return
    path = STATE / "chats" / f"{session}.json"
    chat, period = load(path, {}), f"{name} {int((window.get('resets_at') or 0) // 600)}"
    if helper:  # its own work is lost if the limit cuts it off, so let it report in time
        if state == "switch" and helper not in chat.get("helpers", []):
            save(path, {**chat, "helpers": [*chat.get("helpers", []), helper][-50:]})
            say(f"[Agent failover] Claude's plan is almost used up ({describe(name, window)}). Stop here and report what you have found or finished so far, and what is left.")
        return
    note = note_path(session).as_posix()
    if state == "switch" and chat.get("wrapped_up") != period:
        agents = agents_with_room("prepare_at")
        busy = busy_here(hook.get("cwd") or os.getcwd())
        if agents and not busy:
            note_path(session).parent.mkdir(parents=True, exist_ok=True)
            save(path, {**chat, "wrapped_up": period, "prepared": period, "wrap_up_asked_at": now})
            log(event="asked to wrap up", session=session[:8], used=describe(name, window), next=agents[0])
            return say(wrap_up_text(note, "Your Claude", describe(name, window), agents[0]))
    if chat.get("prepared") != period:
        note_path(session).parent.mkdir(parents=True, exist_ok=True)
        save(path, {**chat, "prepared": period})
        log(event="asked to prepare", session=session[:8], used=describe(name, window))
        say(prepare_text(note, "Your Claude", describe(name, window)))


def give_back(session, r):
    """Send the task back to the Claude chat it came from; a new Claude chat only if that one is gone."""
    text = (
        f"[Agent failover] {r['agent']} ran out of usage before it finished the task it took over from you, so it is yours again. "
        f"Its chat: `orca agent read {r['agent_id']} --limit 5`. Its hand-over note, if it wrote one: {note_path(session).as_posix()}. "
        f"Brief it received: {r['brief']}. Check git status and git diff, keep what it finished, and complete the task."
    )
    reply = send(r["claude_id"], text) if r.get("claude_id") else {}
    if not reply.get("ok"):
        reply, _ = launch("claude", text, r["cwd"])
    log(event="gave the task back to Claude" if reply.get("ok") else "could not give the task back", session=session[:8],
        error=None if reply.get("ok") else reply.get("error"))
    return reply.get("ok")


def watch(session):
    path = STATE / "handovers" / f"{session}.json"
    started, quiet, room_since = load(path, {}).get("time"), 0, None
    note = note_path(session).as_posix()

    def update(**changes):
        r = load(path, {})
        if r.get("time") == started:
            save(path, {**r, **changes, "seen_at": time.time()})

    while True:
        r = load(path, {})
        if not r or r.get("time") != started or r.get("status") != "active" or time.time() - started > 2 * 86400:
            return
        update()
        state, last = chat_state(r["agent_id"])
        low, name, window = level(r["agent"], CONFIG)
        if state == "working":
            quiet = 0
            if low == "switch" and not r.get("asked_at"):
                if refresh_due():
                    refresh_claude()
                if not level("claude", CONFIG)[0]:  # only hurry it if Claude can really take over
                    whose = f"Your {r['agent']}"
                    send(r["agent_id"], wrap_up_text(note, whose, describe(name, window), "Claude"), now=True)
                    update(asked_at=time.time())
                    log(event="asked to wrap up", agent=r["agent"], session=session[:8], used=describe(name, window))
            elif low == "prepare" and not r.get("prepared"):
                send(r["agent_id"], prepare_text(note, f"Your {r['agent']}", describe(name, window)), now=True)
                update(prepared=True)
        elif state in ("done", "closed"):
            quiet += 1
            cut_off = bool(LIMIT.search(last))
            left = cut_off or (r.get("asked_at") and note_says_continue(session, r["asked_at"]))
            if quiet >= 2 and not left:
                update(status="finished" if state == "done" else "closed")
                return log(event=f"{r['agent']} {'finished the task' if state == 'done' else 'was closed by the user'}", session=session[:8])
            if quiet >= 2:
                if refresh_due():
                    refresh_claude()
                if level("claude", CONFIG)[0]:
                    room_since = None
                else:
                    room_since = room_since or time.time()
                    # After a hard stop Orca wakes Claude itself. Give it a few minutes before sending a second message.
                    orca_wakes_it = r["kind"] == "cut off" and not r.get("told")
                    if not orca_wakes_it or time.time() - room_since > 8 * POLL:
                        update(told=True, status="returned" if give_back(session, r) else "failed")
                        return
        time.sleep(POLL)


def left():
    refresh_claude()
    for agent in ["claude", *CONFIG.get("order", [])]:
        at, windows = usage(agent)
        when = time.strftime("%a %H:%M", time.localtime(at)) if at else "never"
        print(f"{agent}: " + ("; ".join(describe(n, w) for n, w in windows.items()) or "unknown") + f" (measured {when})")


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "left"
    try:
        if command in ("check", "stop", "limit"):
            sys.stdin.reconfigure(encoding="utf-8", errors="replace")
            {"check": on_check, "stop": on_stop, "limit": on_limit}[command](json.load(sys.stdin))
        elif command == "watch":
            watch(sys.argv[2])
        elif command == "refresh":
            refresh_claude()
        elif command == "left":
            left()
    except Exception as error:
        try:
            log(event="error", command=command, error=repr(error))
        except Exception:
            pass
    sys.exit(0)
