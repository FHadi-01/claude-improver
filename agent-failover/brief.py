"""The brief for the agent that takes over, made from the chat log of the one that stops: Claude or Codex."""
import json, subprocess, time

from usage import NO_WINDOW, STATE

NAMES = {"claude": "Claude", "codex": "Codex"}
NOT_TYPED = ("<task-notification", "<system-reminder", "<local-command", "<command-", "[Request interrupted", "Caveat:",
             "[Agent failover]", "<environment_context", "<user_instructions", "# AGENTS.md instructions")


def name_of(agent):
    return NAMES.get(agent, agent.capitalize())


def text_of(content):
    if isinstance(content, str):
        return content
    if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content or []):
        return ""
    return "\n".join(b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") in ("text", "Text"))


def claude_entries(line):
    e = json.loads(line)
    if e.get("isSidechain") or e.get("isMeta") or e.get("isApiErrorMessage"):
        return
    message = e.get("message") or {}
    if e.get("type") == "user":
        yield "asked", text_of(message.get("content"))
    elif e.get("type") == "assistant":
        yield "said", text_of(message.get("content"))
        for b in message.get("content") or []:
            if isinstance(b, dict) and b.get("type") == "tool_use":
                args = b.get("input") or {}
                if b.get("name") in ("Edit", "Write", "NotebookEdit"):
                    yield "file", args.get("file_path") or args.get("notebook_path")
                elif b.get("name") == "TodoWrite":
                    yield "todos", args.get("todos")


def codex_entries(line):
    if '"item_completed"' not in line[:220]:
        return
    item = json.loads(line)["payload"].get("item") or {}
    if item.get("type") == "UserMessage":
        yield "asked", text_of(item.get("content"))
    elif item.get("type") == "AgentMessage":
        yield "said", text_of(item.get("content"))
    elif item.get("type") == "FileChange":
        for path in item.get("changes") or {}:
            yield "file", path


def read_chat(agent, path):
    asked, said, files, todos = [], [], [], None
    entries = codex_entries if agent == "codex" else claude_entries
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                found = list(entries(line))
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            for kind, value in found:
                if kind == "todos":
                    todos = value
                elif kind == "file":
                    if value and value not in files:
                        files.append(value)
                elif value.strip() and not (kind == "asked" and value.strip().startswith(NOT_TYPED)):
                    (asked if kind == "asked" else said).append(value.strip())
    return asked, said, files, todos


def clip(text, n):  # the request is often at the end of a long message
    return text if len(text) <= n else f"{text[:n // 2]}\n[cut]\n{text[-n // 2:]}"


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


def write_brief(me, cwd, why, running=(), earlier=None):
    who = name_of(me["agent"])
    asked, said, files, todos = read_chat(me["agent"], me["log"])
    if not asked and not earlier:
        return None
    git = subprocess.run(["git", "status", "--short", "--branch"], cwd=cwd, capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=20, creationflags=NO_WINDOW).stdout
    recent = asked[-8:]
    if asked and asked[0] not in recent:
        recent.insert(0, asked[0])
    note = note_path(me["session"])
    own = note.read_text(encoding="utf-8", errors="replace") if note.exists() else "(it had no time to write one)"
    todo = "\n".join(f"- [{t.get('status')}] {t.get('content')}" for t in todos or [])
    still = "\n".join(f"- {t.get('type')}: {t.get('description')} {t.get('command', '')}" for t in running)
    text = f"""# Task taken over from {who}

{who} stopped before this task was finished: {why}
Folder: {cwd}
Full chat, if you need more detail (large, search it instead of reading it all): {me['log']}
{f"Brief from the previous switch of this same task: {earlier}" if earlier else ""}

## {who}'s hand-over note
{clip(own, 9000)}

## What the user asked, oldest first
The last message is the current request, unless it only says to go on.

{quote(recent, 3000)}

## What {who} said last

{quote(said[-6:], 1500)}
{f"{chr(10)}## {who}'s task list{chr(10)}{todo}{chr(10)}" if todo else ""}{f"{chr(10)}## Still running in the background when it stopped{chr(10)}{still}{chr(10)}" if still else ""}
## Files {who} changed in this chat
{chr(10).join('- ' + f for f in files[-40:]) or '(none recorded; see git status)'}

## Git status when it stopped
```
{clip(git, 4000) or '(not a Git folder)'}
```
"""
    out = STATE / "briefs" / f"{time.strftime('%Y%m%d-%H%M%S')}-{me['agent']}-{me['session'][:13]}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    return out
