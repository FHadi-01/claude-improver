"""Keep a task going when an agent runs low on usage: Claude hands it to Codex, Codex hands it to Claude, and back again.

Claude Code hooks in ~/.claude/settings.json call this inside every Claude chat:
  failover.py check   after every tool and every message: how much is left? Prepare, or ask Claude to wrap up
  failover.py stop    Claude ended its turn: if it wrapped up with work left, start the next agent
  failover.py limit   the limit cut Claude off anyway: start the next agent at once
One background process, started at sign-in and again by any Claude chat if it is gone:
  failover.py patrol  does the same for the Codex chats, from the logs Codex keeps, and sees when a moved task is finished
For people and agents:
  failover.py left    print what is left for each agent
A hook must never break a chat, so every error is logged and the exit code is always 0.
"""
import json, os, re, subprocess, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.dont_write_bytecode = True
from brief import name_of, note_path, note_says_continue, write_brief
from codex import Log, last_entry, log_files, plan_ended
from usage import NO_WINDOW, STATE, describe, level, load, refresh_claude, refresh_due, save, usage

HERE = Path(__file__).resolve().parent
CONFIG_FILE = os.environ.get("FAILOVER_CONFIG") or HERE / "config.json"
CONFIG = load(CONFIG_FILE, {})
# Only a spent plan limit counts. A short "too many requests" also arrives as rate_limit, but passes by itself.
LIMIT = re.compile(r"hit your .{0,40}limit|usage limit reached|out of (extra )?usage", re.I)
POLL = float(os.environ.get("FAILOVER_POLL", 10))
ALIVE = STATE / "patrol.alive"
OF_ONE_CHAT = ("CLAUDECODE", "CLAUDE_PID", "CLAUDE_CODE_SESSION", "CLAUDE_CODE_CHILD", "CLAUDE_CODE_MESSAGING", "CLAUDE_CODE_ENTRYPOINT",
               "CLAUDE_CODE_EXECPATH", "ORCA_AGENT_", "ORCA_CHAT_", "ORCA_MCP_", "ORCA_STRUCTURED")


def log(**row):
    STATE.mkdir(parents=True, exist_ok=True)
    with (STATE / "log.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"), **row}, ensure_ascii=False) + "\n")


def start_in_background(*args):
    flags = NO_WINDOW | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    command = [sys.executable, "-I", str(Path(__file__).resolve()), *args]
    # it serves every chat, so it must not look like a part of the one that happened to start it
    env = {k: v for k, v in os.environ.items() if not k.startswith(OF_ONE_CHAT)}
    STATE.mkdir(parents=True, exist_ok=True)
    quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=STATE, env=env)
    try:  # leave the chat's process group, so that closing the chat does not stop it
        subprocess.Popen(command, creationflags=flags | getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0), **quiet)
    except OSError:
        subprocess.Popen(command, creationflags=flags, **quiet)


def ensure_patrol():
    try:
        quiet_for = time.time() - ALIVE.stat().st_mtime
    except OSError:
        quiet_for = 9e9
    if quiet_for > max(90, 9 * POLL):
        STATE.mkdir(parents=True, exist_ok=True)
        ALIVE.touch()  # if it cannot start, the next try is not at the very next step
        start_in_background("patrol")


def not_a_chat():
    if not CONFIG.get("enabled") or os.environ.get("FAILOVER_OFF"):
        return "turned off"
    if os.environ.get("CLAUDE_CODE_ENTRYPOINT") not in ("orca", "cli") or not os.environ.get("ORCA_USER_DATA_PATH"):
        return "not a chat inside Orca"
    if os.environ.get("CLAUDE_CODE_EXECPATH"):  # only set in shells Claude opens, so this is a nested `claude -p`
        return "a helper run started by another agent, not a chat"
    return None


# --- Orca -------------------------------------------------------------------------------------------------------

def orca(args, cwd=None, timeout=90):
    usual = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/orca/resources/bin/orca.exe"
    exe = os.environ.get("ORCA_CLI_COMMAND") or (str(usual) if usual.exists() else "orca")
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


def chat_state(chat_id):
    """('working' | 'done' | 'blocked' | 'waiting' | 'closed' | 'unknown', last message)"""
    reply = orca(["agent", "show", chat_id], timeout=30) if chat_id else {}
    if not reply.get("ok"):
        return "unknown", ""
    places = (reply.get("result") or {}).get("places") or []
    return (places[0].get("state") or "unknown", places[0].get("lastAssistantMessage") or "") if places else ("closed", "")


def send(chat_id, text, now=False):
    """now=True reaches an agent in the middle of its work; otherwise the message waits for its turn to end."""
    return orca(["agent", "send", "--id", chat_id, *(["--now"] if now else []), "--text", text]) if chat_id else {}


def launch(agent, prompt, cwd):
    args = ["agent", "launch", "--agent", agent, "--prompt", prompt]
    reply = orca(args, cwd)
    operation = find_key(reply, "operationId")
    if not reply.get("ok") and operation:  # the reply was lost: same launch again, never a second agent
        reply = orca([*args, "--retry-launch", operation], cwd)
    outcome = (reply.get("result") or {}).get("outcome") or {}
    chat = outcome.get("sessionId")
    return reply, f"orca_session_id:{chat}" if chat else outcome.get("handle")


def same_folder(a, b):
    return os.path.normcase(os.path.normpath(a or "?")) == os.path.normcase(os.path.normpath(b or "??"))


def orca_id_of(thread, cwd):
    """Orca's ID for a Codex chat. Only Orca's own database links the two; it is opened read-only."""
    import sqlite3  # here, because the hooks run at every step and do not need it
    from urllib.parse import quote
    data = Path(os.environ.get("ORCA_USER_DATA_PATH") or Path(os.environ.get("APPDATA", "")) / "orca")
    try:
        db = sqlite3.connect(f"file:{quote((data / 'agent-session-domain.db').as_posix())}?mode=ro", uri=True, timeout=2)
        try:
            row = db.execute("select session_id from agent_session_records where adopted_native_id = ?", (thread,)).fetchone()
        finally:
            db.close()
        return f"orca_session_id:{row[0]}" if row else None
    except sqlite3.Error:  # an Orca update changed it: still certain when only one Codex chat is open in that folder
        agents = (orca(["agent", "list"], timeout=30).get("result") or {}).get("agents") or []
        here = [a["orcaSessionId"] for a in agents if a.get("agent") == "codex" and a.get("kind") == "chat"
                and same_folder(str(a.get("worktreeId")).split("::")[-1], cwd)]
        return f"orca_session_id:{here[0]}" if len(here) == 1 else None


# --- tasks that moved -------------------------------------------------------------------------------------------
# One file per task: which chats worked on it, who has it now ("owner") and who gave it away last ("from").

def tasks():
    for path in (STATE / "tasks").glob("*.json"):
        task = load(path, {})
        if task and time.time() - task.get("since", 0) < 2 * 86400:
            yield path.stem, task


def change(key, **changes):
    path = STATE / "tasks" / f"{key}.json"
    save(path, {**load(path, {}), **changes})


def same_chat(a, b):
    if not a or not b or a["agent"] != b["agent"]:
        return False
    if a.get("session") and b.get("session"):
        return a["session"] == b["session"]
    return bool(a.get("id")) and a["id"] == b.get("id")


def task_of(me):
    """The newest task this chat worked on, or (None, None)."""
    found = [(k, t) for k, t in tasks() if same_chat(t["chats"].get(me["agent"]), me)]
    return max(found, key=lambda x: x[1]["since"]) if found else (None, None)


def busy_here(cwd, me):
    """The other agent that already has a moved task in this folder, if it is still at it."""
    for _, t in tasks():
        owner = t["chats"].get(t["owner"])
        if t.get("status") == "active" and same_folder(t.get("cwd"), cwd) and not same_chat(owner, me):
            if chat_state(owner.get("id"))[0] in ("working", "blocked", "waiting"):
                return name_of(t["owner"])
    return None


def agents_with_room(limit_name, me):
    """The other agents, in the order you chose, whose every window is below that threshold. Codex only while it has a paid plan."""
    others = [a for a in CONFIG.get("order", []) if a != me["agent"] and not (a == "codex" and plan_ended())]
    if "claude" in others and refresh_due():
        refresh_claude()
    return [a for a in others if all(w["used"] < CONFIG[limit_name][n] for n, w in usage(a)[1].items())]


def pass_on(me, cwd, kind, why, agents, running=()):
    """Move the task to the chat that had it before, if that agent has room and its chat is open, or else to a new chat."""
    key, task = task_of(me)
    if task and task["status"] != "active":
        key = task = None  # that one is finished, so this is a new task
    who = name_of(me["agent"])
    brief = write_brief(me, cwd, why, running, (task or {}).get("brief"))
    if not brief:
        log(event="skipped", why="nothing asked in this chat yet", session=me["session"][:13])
        return None
    chats = dict((task or {}).get("chats", {}))
    chats[me["agent"]] = me
    agent = None
    for a in agents:
        old = chats.get(a) or {}
        if old.get("id") and chat_state(old["id"])[0] != "closed" and send(old["id"], yours_again(who, me, brief)).get("ok"):
            agent = a  # sent even if it is busy: it may just be reading that the other one still has the task
            break
        reply, chat_id = launch(a, take_over(who, brief), cwd)
        if reply.get("ok"):
            agent, chats[a] = a, {"agent": a, "id": chat_id}
            break
        log(event="launch failed", to=a, error=reply.get("error"), session=me["session"][:13])
    if not agent:
        return None
    change(key or me["session"], cwd=cwd, status="active", owner=agent, since=time.time(), kind=kind, brief=str(brief), told=False,
           chats=chats, **{"from": me["agent"]})
    ensure_patrol()
    orca(["worktree", "set", "--worktree", "active", "--comment",
          f"{time.strftime('%H:%M')}: {who} is low on usage, {name_of(agent)} continues"], cwd, timeout=30)
    log(event="handed over", kind=kind, to=agent, chat=chats[agent].get("id"), brief=str(brief), session=me["session"][:13], cwd=cwd,
        **{"from": me["agent"]})
    return agent


# --- what the agents are told -----------------------------------------------------------------------------------

def take_over(who, brief):
    return (
        f"{who} is out of usage in the middle of a task in this folder, and you take over. First read the brief at "
        f"{brief.as_posix()}. Then check git status to see what is already done, and finish the task without redoing "
        f"finished work. What the user allowed or refused in the brief also applies to you; do not push, publish or "
        f"delete anything they did not ask for. If the computer has an active-work note for this task, take it over. "
        f"When done, say briefly what you finished and what is left."
    )


def yours_again(who, me, brief):
    read = f" Its chat: `orca agent read {me['id']} --limit 5`." if me.get("id") else ""
    return (
        f"[Agent failover] {who} ran out of usage before it finished the task you worked on before, so it is yours again.{read} "
        f"First read the new brief at {brief.as_posix()}, then check git status and git diff, keep what {who} finished, and "
        f"complete the task."
    )


def wrap_up_text(me, window, to):
    return (
        f"[Agent failover] Your {name_of(me['agent'])} plan is almost used up: {window}. This task moves to {name_of(to)} as soon as you end "
        f"your turn. Do this now, in as few steps as you can:\n"
        f"1. Leave the files in a working state and start nothing new. Stop background work that would still change files.\n"
        f"2. Write the hand-over note {note_path(me['session']).as_posix()}. The first line must be exactly `STATUS: continue`. Then, under a "
        f"page: the goal in the user's words, what is done and how you know, the exact next step, what is half finished, what the "
        f"user allowed and refused, and what not to repeat. No passwords or keys.\n"
        f"3. End your turn with one sentence that tells the user {name_of(to)} continues.\n"
        f"Exception: if the task is done or only your final answer is left, give that and do not write the note; then nothing moves."
    )


def prepare_text(me, window):
    return (
        f"[Agent failover] Your {name_of(me['agent'])} plan is running low: {window}. Keep working, but be ready to hand over: write a short "
        f"note to {note_path(me['session']).as_posix()} now and update it after each finished step (goal, done, next step, what the user "
        f"allowed and refused, what not to repeat; no passwords or keys). First line: `STATUS: working`. No need to mention this to the user."
    )


def told_text(task):
    at, owner = time.strftime("%H:%M on %d %B", time.localtime(task["since"])), task["chats"][task["owner"]]
    look = f"run `orca agent show {owner['id']}` and `orca agent read {owner['id']} --limit 5`" if owner.get("id") else "check git status"
    return (
        f"[Agent failover] This task was handed to {name_of(task['owner'])} at {at}, in this same folder, because your usage was running out. "
        f"Before you change anything, {look}. "
        f"If it is still working, change nothing, tell the user it has the task, and stop. If it finished, check its work "
        f"with git status and git diff and do only what is left. If it stopped halfway, continue from where it stopped. "
        f"Brief it received: {task['brief']}"
    )


# --- Claude chats: hooks ----------------------------------------------------------------------------------------

def me_in(hook):
    own = os.environ.get("ORCA_AGENT_SESSION_ID")
    return {"agent": "claude", "id": f"orca_session_id:{own}" if own else None, "session": hook["session_id"],
            "log": hook.get("transcript_path")}


def period_of(name, window):
    return f"{name} {int((window.get('resets_at') or 0) // 600)}"


def on_limit(hook):
    seen = {"session": hook.get("session_id", "")[:13], "message": hook.get("last_assistant_message")}
    skip = not_a_chat()
    if not skip and hook.get("agent_id"):
        skip = "a helper agent stopped, not the chat itself"
    if not skip and not LIMIT.search(f"{hook.get('last_assistant_message', '')} {hook.get('error_details', '')}"):
        skip = "short rate limit, not a spent plan limit"
    if skip:
        return log(event="skipped", why=skip, **seen)
    me, cwd = me_in(hook), hook.get("cwd") or os.getcwd()
    busy = busy_here(cwd, me)
    if busy:
        return log(event="skipped", why=f"{busy} is already working in this folder", **seen)
    agents = agents_with_room("switch_at", me)
    if not agents:
        return log(event="skipped", why="every agent in the list is at its limit; Orca continues Claude after the reset", **seen)
    pass_on(me, cwd, "cut off", hook.get("last_assistant_message", ""), agents, hook.get("background_tasks") or [])


def on_stop(hook):
    if not_a_chat() or hook.get("agent_id"):
        return
    me, cwd = me_in(hook), hook.get("cwd") or os.getcwd()
    path = STATE / "chats" / f"{me['session']}.json"
    chat = load(path, {})
    asked = chat.get("wrap_up_asked_at")
    if not asked:
        return
    save(path, {**chat, "wrap_up_asked_at": None})
    if not note_says_continue(me["session"], asked):
        return log(event="no hand-over needed", why="Claude finished the task before the limit", session=me["session"][:13])
    agents = agents_with_room("prepare_at", me)
    if busy_here(cwd, me) or not agents:
        return log(event="skipped", why="no free agent at the moment Claude stopped", session=me["session"][:13])
    agent = pass_on(me, cwd, "planned", "it is almost out of usage and wrapped up in time", agents, hook.get("background_tasks") or [])
    if agent:
        print(json.dumps({"systemMessage": f"Claude is almost out of usage. {name_of(agent)} continues this task."}))


def on_check(hook):
    if not_a_chat():
        return
    me, event, now = me_in(hook), hook.get("hook_event_name", "PostToolUse"), time.time()
    if refresh_due(now):
        start_in_background("refresh")
    ensure_patrol()

    def say(text):
        print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}))

    helper = hook.get("agent_id")
    key, task = (None, None) if helper else task_of(me)
    if task and task["from"] == "claude" and not task["told"]:
        change(key, told=True)
        log(event="told about the hand-over", agent="claude", session=me["session"][:13])
        return say(told_text(task))

    state, name, window = level("claude", CONFIG, now)
    if not state:
        return
    path = STATE / "chats" / f"{me['session']}.json"
    chat, period = load(path, {}), period_of(name, window)
    if helper:  # its own work is lost if the limit cuts it off, so let it report in time
        if state == "switch" and helper not in chat.get("helpers", []):
            save(path, {**chat, "helpers": [*chat.get("helpers", []), helper][-50:]})
            say(f"[Agent failover] Claude's plan is almost used up ({describe(name, window)}). Stop here and report what you have found or finished so far, and what is left.")
        return
    seen = {"agent": "claude", "session": me["session"][:13], "used": describe(name, window)}
    note_path(me["session"]).parent.mkdir(parents=True, exist_ok=True)
    if state == "switch" and chat.get("wrapped_up") != period:
        agents = agents_with_room("prepare_at", me)
        if agents and not busy_here(hook.get("cwd") or os.getcwd(), me):
            save(path, {**chat, "wrapped_up": period, "prepared": period, "wrap_up_asked_at": now})
            log(event="asked to wrap up", next=agents[0], **seen)
            return say(wrap_up_text(me, describe(name, window), agents[0]))
    if chat.get("prepared") != period:
        save(path, {**chat, "prepared": period})
        log(event="asked to prepare", **seen)
        say(prepare_text(me, describe(name, window)))


# --- Codex chats: the patrol ------------------------------------------------------------------------------------

class CodexChat:
    def __init__(self, path):
        self.log, self.id, self.next_try = Log(path), None, 0
        self.file = STATE / "chats" / f"{self.log.thread}.json"
        self.memory = load(self.file, {})

    def remember(self, **changes):
        self.memory.update(changes)
        save(self.file, self.memory)

    def note(self, event, **more):
        log(event=event, agent="codex", session=self.log.thread[:13], **more)

    def look_after(self, now):
        changed = self.log.update()
        if not self.log.in_orca or self.log.helper or now - self.log.last_at > 86400:
            return
        if not self.id and now > self.next_try:
            self.id, self.next_try = orca_id_of(self.log.thread, self.log.cwd), now + 60
        me = {"agent": "codex", "id": self.id, "session": self.log.thread, "log": str(self.log.path)}
        if self.log.working:
            if changed:
                self.while_working(me, now)
        elif changed or self.memory.get("move"):
            self.after_turn(me, now)

    def while_working(self, me, now):
        if self.memory.get("move"):  # Orca or the user started it again before another agent had room
            self.remember(move=None)
        key, task = task_of(me)
        if task and task["from"] == "codex" and not task["told"] and (self.log.started_at or 0) > task["since"]:
            if send(self.id, told_text(task), now=True).get("ok"):
                change(key, told=True)
                self.note("told about the hand-over")
            return
        state, name, window = level("codex", CONFIG, now)
        if not state or now < self.memory.get("wait_until", 0):
            return
        period = period_of(name, window)
        wrap_up = state == "switch" and self.memory.get("wrapped_up") != period
        if not wrap_up and self.memory.get("prepared") == period:
            return
        agents = agents_with_room("prepare_at", me) if wrap_up else []
        wrap_up = bool(agents) and not busy_here(self.log.cwd, me)
        if not wrap_up and self.memory.get("prepared") == period or chat_state(self.id)[0] != "working":
            return self.remember(wait_until=now + 3 * POLL)
        note_path(me["session"]).parent.mkdir(parents=True, exist_ok=True)
        used = describe(name, window)
        reply = send(self.id, wrap_up_text(me, used, agents[0]) if wrap_up else prepare_text(me, used), now=True)
        if not reply.get("ok"):
            self.remember(wait_until=now + 3 * POLL)
            return self.note("could not reach the chat", error=reply.get("error"))
        self.remember(prepared=period, **({"wrapped_up": period, "wrap_up_asked_at": now} if wrap_up else {}))
        self.note("asked to wrap up" if wrap_up else "asked to prepare", used=used)

    def after_turn(self, me, now):
        ended, asked = self.log.ended_at or 0, self.memory.get("wrap_up_asked_at")
        if self.log.end == "limit" and self.memory.get("cut_at") != ended and now - ended < 600:
            self.remember(cut_at=ended, wrap_up_asked_at=None, move="cut off", move_since=now)
        elif asked and ended >= asked:
            left = self.log.end == "ok" and note_says_continue(self.log.thread, asked)
            self.remember(wrap_up_asked_at=None, move="planned" if left else None, move_since=now)
            if not left:
                self.note("no hand-over needed", why="Codex finished the task before the limit, or was stopped by the user")
        kind = self.memory.get("move")
        if not kind:
            return
        if now - self.memory["move_since"] > 12 * 3600:
            return self.remember(move=None)
        busy = busy_here(self.log.cwd, me)
        if busy:
            self.remember(move=None)
            return self.note("skipped", why=f"{busy} is already working in this folder")
        agents = agents_with_room("switch_at" if kind == "cut off" else "prepare_at", me)
        if not agents:
            if self.memory.get("said_waiting") != self.memory["move_since"]:
                self.remember(said_waiting=self.memory["move_since"])
                self.note("waiting", why="no other agent has usage left; whoever resets first continues")
            return
        self.remember(move=None)
        why = "the usage limit cut it off" if kind == "cut off" else "it is almost out of usage and wrapped up in time"
        pass_on(me, self.log.cwd, kind, why, agents)


def follow(key, task, codex_chats, quiet):
    """Close a moved task when its owner is done with it. Being cut off by a limit is not done."""
    owner = task["chats"][task["owner"]]
    state, last = chat_state(owner.get("id"))
    leaving = LIMIT.search(last)
    for c in codex_chats:
        if task["owner"] == "codex" and c.id and c.id == owner.get("id"):
            leaving = c.log.end == "limit" or c.memory.get("move") or c.memory.get("wrap_up_asked_at")
    if state not in ("done", "closed") or leaving:
        quiet[key] = 0
        return
    quiet[key] = quiet.get(key, 0) + 1
    if quiet[key] >= 2:
        change(key, status="finished" if state == "done" else "closed")
        log(event=f"{name_of(task['owner'])} {'finished the task' if state == 'done' else 'was closed by the user'}", session=key[:13])


def patrol():
    import msvcrt
    STATE.mkdir(parents=True, exist_ok=True)
    lock = (STATE / "patrol.lock").open("w")
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)  # Windows frees it when this process ends, also after a crash
    except OSError:
        return  # one is running already
    version = lambda: max(f.stat().st_mtime for f in HERE.glob("*.py"))
    born, chats, quiet, turn, last_error = version(), {}, {}, 0, None
    while True:
        ALIVE.touch()
        try:
            if born != version():  # updated: start again with the new code
                time.sleep(3)
                lock.close()
                return start_in_background("patrol")
            CONFIG.update(load(CONFIG_FILE, {}))
            if CONFIG.get("enabled"):
                now = time.time()
                for path in log_files():
                    if path not in chats and now - last_entry(path) < 86400:
                        chats[path] = CodexChat(path)
                    if path in chats:
                        chats[path].look_after(now)
                if turn % 3 == 0:
                    for key, task in tasks():
                        if task["status"] == "active":
                            follow(key, task, chats.values(), quiet)
        except Exception as error:
            if repr(error) != last_error:
                last_error = repr(error)
                log(event="error", command="patrol", error=last_error)
        turn += 1
        time.sleep(POLL)


def left():
    refresh_claude()
    for agent in CONFIG.get("order", []):
        at, windows = usage(agent)
        when = time.strftime("%a %H:%M", time.localtime(at)) if at else "never"
        print(f"{name_of(agent)}: " + ("; ".join(describe(n, w) for n, w in windows.items()) or "unknown") + f" (measured {when})")


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "left"
    try:
        if command in ("check", "stop", "limit"):
            sys.stdin.reconfigure(encoding="utf-8", errors="replace")
            {"check": on_check, "stop": on_stop, "limit": on_limit}[command](json.load(sys.stdin))
        elif command == "patrol":
            patrol()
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
