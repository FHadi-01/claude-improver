# Agent failover

Keeps a task going when an agent runs low on usage. In Orca, Claude hands the task to Codex before its limit is reached, and Codex hands it back when it runs low itself.

| Used | What happens |
|---|---|
| 85% of the 5-hour limit, 95% of the weekly one | Claude starts a hand-over note and keeps working |
| 94%, or 98% weekly | Claude finishes its current step, completes the note and stops. Codex opens in the same folder and continues |
| Cut off without warning | Codex starts at once, with a brief made from the chat |
| Codex runs low | It writes the note and stops. The same Claude chat continues as soon as Claude has usage again |

It does not switch when the limit resets before it would run out, when no other agent has room, when another agent already took over in that folder, or when only the final answer is left. If nobody has room, Orca continues the Claude chat after the reset (its own setting, on by default).

## How it knows what is left
- Claude: `claude -p "/usage"`, which costs no tokens. Asked in the background every 5 minutes, every 2 minutes above 60% and every 45 seconds above 80%.
- Codex: the numbers it saves after every reply.
- See it yourself: `python failover.py left`

## Parts
- `failover.py`: called by four Claude Code hooks in `C:\Users\consu\.claude\settings.json`: `PostToolUse` and `UserPromptSubmit` (`check`), `Stop` (`stop`), `StopFailure` (`limit`). After a hand-over it leaves a small watcher running until the task is finished.
- `usage.py`: reads what is left.
- `config.json`: `"enabled": false` switches everything off. `order` lists who takes over, by Orca id (`orca agent installed`); they must be signed in. The thresholds are here too.
- `test_failover.py`: run it after a change. It starts no agent and uses no tokens.

What happened and why: `C:\Users\consu\AppData\Local\agent-failover\log.jsonl`, with the notes and briefs next to it.

To remove it, delete those four hooks from the settings file. Do not move this folder without changing the paths there.

## Limits
- Only chats that start in Claude inside Orca. A chat you start in Codex is not handed on; Orca continues it after the reset.
- A step that uses more than the last 6% in one go still gets cut off. Then the third row of the table applies.
