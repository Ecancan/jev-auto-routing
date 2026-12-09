# Claude Code worker (`provider: claude-code`)

Claude Code runs on the router host as a **steerable worker**, not as a model API.
When policy delegates a prompt, the router executes the unmodified `claude` binary
(signed in on the host by the account owner) with `-p --output-format json`. Claude
uses its own tools in `claude_worker.workdir`; its final report is returned to the
harness as a plain assistant message (never `tool_calls`). The harness reviews it,
and the next user turn is re-decided by Jev: another provider may take over, or the
same Claude session resumes (`--resume`, only new messages are sent).

No OAuth token is read or forwarded. Delegated tool schemas from the harness are ignored.

## Config (`var/routes.json`, off by default)

```json
"claude_worker": {
  "enabled": true,
  "workdir": "/home/hermes/claude-workspace",
  "workloads": ["coding", "agentic"],
  "min_difficulty": "medium",
  "permission_mode": "acceptEdits",
  "allowed_tools": ["Read","Glob","Grep","Edit","Write","Bash(git:*)"],
  "disallowed_tools": ["Bash(sudo:*)","Bash(ssh:*)"],
  "max_turns": 25, "timeout_seconds": 540, "model": ""
}
```

Failover: the original Jev/pool choice and remaining candidates form the chain; a
worker error (401/429/timeout/any) walks it exactly like other subscriptions.
Limits: buffered reply (no streaming while Claude works), keep `timeout_seconds`
below the harness HTTP timeout; the worker can touch anything the service user can,
so keep the tool allow-list tight.
Tests: `tests/test_claude_worker.py` (fake binary).
