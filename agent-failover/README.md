# Agent failover

When a Claude chat in Orca stops on its 5-hour or weekly limit, the next agent (Codex) continues the task in the same folder.

1. Claude Code's `StopFailure` hook runs `failover.py limit`. It writes a brief (your requests, Claude's last messages, changed files, Git status) and starts Codex with `orca agent launch`.
2. After the reset Orca continues the Claude chat by itself. The `UserPromptSubmit` hook runs `failover.py resume`, which tells Claude to check Codex's work first and not to interfere while Codex is busy.

It does nothing when: the limit is only a short "too many requests", a helper agent stopped, another agent already took over in that folder, or Codex is at its own limit.

- Switch off: `"enabled": false` in `config.json`. Other agents: add their Orca id to `order` (`orca agent installed`); they must be signed in.
- What happened and why: `C:\Users\consu\.claude\agent-failover\log.jsonl`; briefs are in `briefs\` there.
- Remove: delete the `StopFailure` and `UserPromptSubmit` entries from `C:\Users\consu\.claude\settings.json`. Do not move this folder without changing those paths.
- Test after a change: `python test_failover.py`

Limit: Codex does not tell its hooks that it ran out, so Codex chats are not handed on; Orca continues them after the reset.
