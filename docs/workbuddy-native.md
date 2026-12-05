# WorkBuddy Native Bridge (Experimental)

The Windows-only `workbuddy_native` adapter uses the installed WorkBuddy
daemon's private conversation API. It is not an official supported integration.
It requires Node.js 22+, a compatible WorkBuddy desktop build, a dedicated
local chat session, and explicit `allow_debug_bridge: true` in local configuration.

## Why A Dedicated Session

Do not attach a second ACP writer to an active engineering conversation.
The native adapter uses WorkBuddy's own `runPrompt` queue. Configure a separate
chat session, initialize its identity and automatic forwarding rules once, and
then send only the owner's original message. It does not resend room history,
role instructions, or shell reply commands on every turn.

Only the last typed `text` block from a completed native turn is forwarded.
Reasoning, tool blocks, and progress before a tool call are never forwarded.
Receipts in ignored `data/agents/` retain request/message IDs, model identity,
terminal state, and the returned final text for local comparison.

## Private Diagnostics And Limitations

The adapter briefly enables the desktop daemon's loopback Node inspector.
It verifies the daemon PID, refuses unrelated listeners, and closes an inspector
it opened. An already-open diagnostic inspector is left untouched.
Heap discovery runs once per daemon and caches the native bridge reference;
repeating heap discovery for every message is slow and can time out.

This private API can change between WorkBuddy releases. Keep it opt-in.
Do not expose port 9229, the room service, or local configuration to a network.
Process health proves only that the daemon exists, not that a message was read.
Do not publish local receipts, native session IDs, personal paths, or history.

## Response Modes

The composer offers automatic selection, fast chat, and full task mode.
Technical/action-oriented requests default to task mode; a manual choice wins.
The selected mode is stored with the owner's message.

- Fast chat: Grok uses a tool-free single turn and low reasoning effort.
- Tasks: Grok retains its configured tool/turn budget; ambiguous failures are
  not automatically replayed because tools may already have caused side effects.
- WorkBuddy can select a native `chat_model` and `task_model` without adding
  prompt instructions. Use the account's built-in fast model for chat and the
  preferred full model for tasks. Keep supported reasoning defaults: Hy4 only
  supports high reasoning and cannot actually disable thinking.
- DSH keeps its existing delivery/self-post path.

Automatic routing is a conservative text heuristic, not a semantic guarantee.
Choose task mode explicitly when a short message requires careful work.
Performance depends on provider latency, native queues, permissions, and tool
execution. Do not advertise a latency guarantee based on one successful turn.

## Per-Session Recovery

`python hearth.py recover --member <configured-name>` requests recovery of
`recovery_session_id` (or the chat session if it is not set).
It refuses a native session with active/queued work or background agents,
preserves history, and never resends the failed task or restarts the whole app.
This is a recovery mechanism, not proof that a WorkBuddy client defect is fixed.
Avoid recovery while legacy external ACP jobs may still be running.
