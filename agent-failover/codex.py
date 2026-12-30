"""What Codex is doing and how much of its plan is used, read from the log it keeps of every chat.

The file time of these logs is useless: it stays at the start of the chat. So the end of each log is read instead.
"""
import json, os, re, time
from datetime import datetime
from pathlib import Path

TAIL = 1_000_000
UNPAID = ("free", "go")  # With these plans of ChatGPT, Codex only works in its own app, and not in Orca
TURN = (b'"task_started"', b'"task_complete"', b'"turn_aborted"')


def log_files(days=30):
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "sessions"
    first = time.strftime("%Y/%m/%d", time.localtime(time.time() - days * 86400))
    return [f for d in home.glob("*/*/*") if d.relative_to(home).as_posix() >= first for f in d.glob("*.jsonl")]


def seconds(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


class Log:
    """One chat. update() reads only what was added since the last time."""
    def __init__(self, path):
        self.path, self.offset, self.last_at = Path(path), 0, 0.0
        self.working, self.started_at, self.ended_at, self.end = False, None, None, None  # end: ok, limit, failed, aborted
        self.rates = []  # (time, windows), oldest first
        self.plan = (0.0, False)  # (time, whether there was no paid plan then)
        with self.path.open("rb") as f:
            try:
                meta = json.loads(f.readline())["payload"]
            except (ValueError, KeyError, TypeError):
                meta = {}
        self.thread, self.cwd = meta.get("id"), meta.get("cwd")
        self.in_orca = str(meta.get("originator", "")).startswith("orca")
        self.helper = meta.get("thread_source") == "subagent" or isinstance(meta.get("source"), dict)

    def update(self):
        with self.path.open("rb") as f:
            size = f.seek(0, 2)
            if size == self.offset:
                return False
            start = self.offset if 0 < self.offset < size else max(0, size - TAIL)
            f.seek(start)
            data = f.read(size - start)
        whole = data.rfind(b"\n") + 1  # a line that is still being written waits for the next time
        if not whole:
            return False
        self.offset = start + whole
        for line in data[:whole].splitlines():
            head = line[:220]
            stamp = re.match(rb'\{"timestamp":"([^"]+)"', head)
            if stamp:
                self.last_at = seconds(stamp[1].decode())
                if not self.started_at and not self.ended_at:
                    self.working = True  # a turn that started before the part that was read
            if b'"event_msg"' in head and (b'"token_count"' in head or any(t in head for t in TURN)):
                try:
                    self._event(json.loads(line)["payload"])
                except (ValueError, KeyError, TypeError):
                    pass
        return True

    def _event(self, p):
        if p["type"] == "token_count":
            r = p.get("rate_limits") or {}
            if r.get("plan_type"):
                self.plan = (self.last_at, r["plan_type"] in UNPAID)
            windows = {name: {"used": r[k]["used_percent"], "resets_at": r[k].get("resets_at")}
                       for name, k in (("session", "primary"), ("weekly", "secondary")) if r.get(k)}
            if windows and r.get("limit_id", "codex") == "codex":  # at the limit an empty entry for another plan follows
                self.rates = [*self.rates[-300:], (self.last_at, windows)]
        elif p["type"] == "task_started":
            self.working, self.started_at, self.end = True, self.last_at, None
        else:
            error = p.get("error") or {}
            self.working, self.ended_at = False, self.last_at
            if "upgrade to plus" in str(error.get("message")).lower():  # what it says without a plan
                self.plan = (self.last_at, True)
            self.end = ("aborted" if p["type"] == "turn_aborted" else "ok" if not error else
                        "limit" if error.get("codex_error_info") == "usage_limit_exceeded" else "failed")
            if self.end == "limit" and self.rates:  # the last number before the stop is often 99
                windows = {k: dict(w) for k, w in self.rates[-1][1].items()}
                max(windows.values(), key=lambda w: w["used"])["used"] = 100
                self.rates.append((self.last_at, windows))


def last_entry(path):
    with open(path, "rb") as f:
        f.seek(max(0, f.seek(0, 2) - 65536))
        stamps = re.findall(rb'^\{"timestamp":"([^"]+)"', f.read(), re.M)
    return seconds(stamps[-1].decode()) if stamps else time.time()  # one huge last line: may well be the newest


def newest_logs():
    """The three chats that were active last."""
    logs = [Log(path) for path in sorted(log_files(), key=last_entry, reverse=True)[:3]]
    for log in logs:
        log.update()
    return logs


def plan_ended():
    """Whether Codex last said that there is no paid plan. Its limits then look unused, but it cannot take over."""
    return max((log.plan for log in newest_logs()), default=(0.0, False))[1]


def newest_usage():
    """(time, windows, [(time, 5-hour percentage), ...]) for the account"""
    rates = [rate for log in newest_logs() for rate in log.rates]
    rates.sort(key=lambda r: r[0])
    return (*rates[-1], [(at, w["session"]["used"]) for at, w in rates if "session" in w]) if rates else (0, {}, [])
