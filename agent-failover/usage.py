"""How much of each agent's plan is used. Nothing here costs tokens.

Claude: `claude -p "/usage"`, which Claude Code answers itself. Codex: the numbers it saves after every reply.
Orca's own readings are the fallback for both; it writes them to disk only every five minutes.
"""
import json, os, re, subprocess, time
from datetime import datetime
from pathlib import Path

STATE = Path(os.environ.get("FAILOVER_STATE") or Path(os.environ.get("LOCALAPPDATA", Path.home())) / "agent-failover")
CACHE = STATE / "usage.json"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
LINE = re.compile(r"Current (session|week \(all models\)): (\d+)% used.*?resets ([^(\n]+)")


def load(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def save(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    for _ in range(5):  # Windows refuses the swap while another process reads the file
        try:
            return tmp.replace(path)
        except PermissionError:
            time.sleep(0.05)
    tmp.unlink(missing_ok=True)


def parse_reset(text, now=None):
    """'Dec 25, 10:40pm', 'Jan 1, 2027, 10pm' or '5:40pm', in local time."""
    now = now or datetime.now()
    text = text.strip().rstrip(",").upper()
    clock = "%I:%M%p" if ":" in text else "%I%p"
    for form in (f"%b %d, %Y, {clock}", f"%Y %b %d, {clock}", f"%Y %m %d {clock}"):
        value = text if form.startswith("%b") else f"{now.year} {text}" if "%b" in form else f"{now:%Y %m %d} {text}"
        try:
            at = datetime.strptime(value, form)
        except ValueError:
            continue
        if "%b" in form and not form.startswith("%b") and (now - at).days > 180:
            at = at.replace(year=now.year + 1)  # "Jan 1" read in December
        if "%m" in form and at < now:
            at = datetime.fromtimestamp(at.timestamp() + 86400)
        return at.timestamp()
    return None


def parse_claude(text):
    windows = {}
    for name, used, reset in LINE.findall(text or ""):
        windows["session" if name == "session" else "weekly"] = {"used": int(used), "resets_at": parse_reset(reset)}
    return windows


def refresh_claude():
    """Ask Claude Code itself. Settings are left out so that this call cannot trigger the hooks again."""
    env = {**os.environ, "FAILOVER_OFF": "1"}
    old = load(CACHE, {})
    save(CACHE, {**old, "asked_at": time.time()})
    try:
        out = subprocess.run(["claude", "-p", "/usage", "--output-format", "json", "--no-session-persistence",
                              "--setting-sources", "local", "--strict-mcp-config"], cwd=STATE, env=env,
                             stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=40, creationflags=NO_WINDOW).stdout
        windows = parse_claude(json.loads(out).get("result"))
    except (OSError, ValueError, subprocess.SubprocessError):
        windows = {}
    now = time.time()
    if not windows:
        return save(CACHE, {**old, "asked_at": now, "failed_at": now})
    history = [h for h in old.get("history", []) if now - h[0] < 1800]
    history.append([now, windows.get("session", {}).get("used", 0)])
    save(CACHE, {"asked_at": now, "at": now, "windows": windows, "history": history[-40:]})


def from_orca(agent):
    readings = load(Path(os.environ.get("ORCA_USER_DATA_PATH", "")) / "orca-usage-readings.json", {})
    windows, at = {}, 0
    for key, series in readings.get("series", {}).items():
        points = series.get("points") or []
        if key.startswith(f"local|{agent}|") and points and key.rsplit("|", 1)[1] in ("session", "weekly"):
            windows[key.rsplit("|", 1)[1]] = {"used": points[-1][1], "resets_at": points[-1][2]}
            at = max(at, points[-1][0])
    return at, windows


def from_codex_logs():
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "sessions"
    days = sorted(home.glob("*/*/*"), reverse=True)[:3]
    logs = sorted((f for d in days for f in d.glob("*.jsonl")), key=lambda f: f.stat().st_mtime, reverse=True)[:3]
    best = (0, {})
    for log in logs:
        with log.open("rb") as f:  # the newest numbers are at the end
            f.seek(max(0, log.stat().st_size - 400_000))
            lines = [x for x in f.read().decode("utf-8", "replace").splitlines() if '"rate_limits"' in x]
        for line in reversed(lines):
            try:
                e = json.loads(line)
                limits = e["payload"]["rate_limits"]
                at = datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00")).timestamp()
            except (ValueError, KeyError, TypeError):
                continue
            windows = {name: {"used": limits[k]["used_percent"], "resets_at": limits[k].get("resets_at")}
                       for name, k in (("session", "primary"), ("weekly", "secondary")) if limits.get(k)}
            if windows and at > best[0]:
                best = (at, windows)
            break
    return best


def usage(agent, now=None):
    """Newest known numbers as {'session': {'used', 'resets_at'}, 'weekly': ...}. A window that has reset counts as 0."""
    now = now or time.time()
    if agent == "claude":
        cache = load(CACHE, {})
        found = [(cache.get("at", 0), cache.get("windows", {})), from_orca(agent)]
    else:
        found = [from_codex_logs() if agent == "codex" else (0, {}), from_orca(agent)]
    at, windows = max(found, key=lambda x: x[0])
    return at, {k: {**w, "used": 0 if (w.get("resets_at") or 9e12) <= now else w["used"]} for k, w in windows.items()}


def minutes_until_full(used, now=None):
    """From the pace of the last half hour, and never slower than 0.3% a minute."""
    now = now or time.time()
    points = [h for h in load(CACHE, {}).get("history", []) if now - h[0] < 1800]
    pace = 0.0
    if len(points) > 1 and points[-1][0] - points[0][0] > 60:
        pace = (points[-1][1] - points[0][1]) / ((points[-1][0] - points[0][0]) / 60)
    return (100 - used) / max(pace, 0.3)


def level(agent, config, now=None):
    """(None | 'prepare' | 'switch', window name, window)"""
    now = now or time.time()
    result = (None, None, None)
    for name, w in usage(agent, now)[1].items():
        if w["used"] >= config["switch_at"][name]:
            left = ((w.get("resets_at") or 9e12) - now) / 60
            if agent == "claude" and name == "session" and w["used"] < 99 and left < minutes_until_full(w["used"], now):
                continue  # it resets before it runs out, so switching would only cost time
            return "switch", name, w
        if w["used"] >= config["prepare_at"][name]:
            result = ("prepare", name, w)
    return result


def refresh_due(now=None):
    now = now or time.time()
    cache = load(CACHE, {})
    used = usage("claude", now)[1].get("session", {}).get("used", 0)
    wait = 45 if used >= 80 else 120 if used >= 60 else 300
    return now - cache.get("asked_at", 0) > wait


def describe(name, w):
    reset = time.strftime("%a %d %b %H:%M", time.localtime(w["resets_at"])) if w.get("resets_at") else "unknown"
    return f"{w['used']:.0f}% of the {'5-hour' if name == 'session' else 'weekly'} limit used, resets {reset}"
