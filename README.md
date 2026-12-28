# Claude Improver

Tools for getting more out of Claude Code on Windows, and tests of tools that promise to.

| Folder | What it is |
|---|---|
| [`agent-failover`](agent-failover/README.md) | Keeps a task going when a usage limit comes close. In [Orca](https://github.com/stablyai/orca), Claude and Codex hand their work to each other, with a note about where it stands, and hand it back later |
| [`token-tool-test`](token-tool-test/README.md) | A test of whether Graphify lowers Claude Code's token use, over 60 runs. It did not measurably, so it is not used here |

## Use agent failover yourself

You need Windows, Python 3.12, Orca, and Claude Code and Codex both installed and signed in. It has only been used on one computer so far.

1. Clone this repository to a folder that will stay where it is.
2. See what is left of both plans: `python agent-failover/failover.py left`
3. Add these hooks to `.claude/settings.json` in your user folder, next to any hooks that are already there. Replace `C:/path/to` with your folder:

```json
{
  "hooks": {
    "PostToolUse": [{ "hooks": [{ "type": "command", "command": "python -I \"C:/path/to/claude-improver/agent-failover/failover.py\" check", "timeout": 15 }] }],
    "UserPromptSubmit": [{ "hooks": [{ "type": "command", "command": "python -I \"C:/path/to/claude-improver/agent-failover/failover.py\" check", "timeout": 15 }] }],
    "Stop": [{ "hooks": [{ "type": "command", "command": "python -I \"C:/path/to/claude-improver/agent-failover/failover.py\" stop", "timeout": 200 }] }],
    "StopFailure": [{ "matcher": "rate_limit", "hooks": [{ "type": "command", "command": "python -I \"C:/path/to/claude-improver/agent-failover/failover.py\" limit", "timeout": 200 }] }]
  }
}
```

The percentages at which it prepares and switches are in `agent-failover/config.json`; `"enabled": false` there switches it off. [Its own README](agent-failover/README.md) explains the rules, the background process for Codex chats, the limits and how to remove it.

## Check a change

`python agent-failover/test_failover.py` tests every rule with a pretend Orca. It starts no agent and uses no tokens.

## License

MIT. See [LICENSE](LICENSE).

This is a personal project. It is not made or endorsed by Anthropic, OpenAI or Orca.
