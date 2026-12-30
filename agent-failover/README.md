# Agent failover

Keeps a task going when an agent runs low on usage. In Orca, Claude and Codex hand their tasks to each other before a limit is reached, whichever of the two you started in, and back again.

| Used | What happens |
|---|---|
| 85% of the 5-hour limit, 95% of the weekly one | The agent starts a hand-over note and keeps working |
| 94%, or 98% weekly | It finishes its current step, completes the note and stops. The other agent opens in the same folder and continues |
| Cut off without warning | The other agent starts at once, with a brief made from the chat |
| The agent that took over runs low too | The task goes back to the chat it came from, once that one has usage again |

It does not switch when the limit resets before it would run out, when the other agent has no room or no paid plan any more, when an agent that took over is already working in that folder, when only the final answer is left, or when you stop the agent yourself. If nobody has room, whoever resets first continues (for its own chats Orca does this, a setting that is on by default).

## How it knows what is left
- Claude: `claude -p "/usage"`, which costs no tokens. Asked in the background every 5 minutes, every 2 minutes above 60% and every 45 seconds above 80%.
- Codex: the numbers it saves in its chat log after every reply. The same log tells when its paid plan has ended. Claude then keeps its tasks and goes on after the reset.
- See it yourself: `python failover.py left`

## Parts
- `failover.py`: the rules. It runs in two ways:
  - For Claude chats: four Claude Code hooks in `C:\Users\consu\.claude\settings.json`: `PostToolUse` and `UserPromptSubmit` (`check`), `Stop` (`stop`), `StopFailure` (`limit`).
  - For Codex chats: one background process (`patrol`), because Codex hooks do not get to see the limit. It looks at the Codex logs every 10 seconds. The shortcut `Agent failover` in the Windows Startup folder starts it at sign-in, and any Claude chat starts it again if it is gone. After a change to these files it restarts itself.
- `codex.py`: reads the Codex logs. `usage.py`: what is left. `brief.py`: the brief for the next agent.
- `config.json`: `"enabled": false` switches everything off. `order` lists who may take over, by Orca id (`orca agent installed`); they must be signed in. The thresholds are here too.
- `test_failover.py`: run it after a change. It starts no agent and uses no tokens.

What happened and why: `C:\Users\consu\AppData\Local\agent-failover\log.jsonl`, with the notes and briefs next to it.

To remove it: delete those four hooks and the Startup shortcut, and sign out once. Do not move this folder without changing the paths there.

## Limits
- Only chats inside Orca, not the separate Codex app and not agents in a terminal tab.
- A step that uses more than the last 6% in one go still gets cut off. Then the third row of the table applies.
- To send a message to a Codex chat, its Orca ID is looked up in Orca's own database (read-only). If an Orca update changes that, it still works for a folder with one open Codex chat.
