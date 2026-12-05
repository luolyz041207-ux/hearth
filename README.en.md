<p align="center"><img src="hearth/web/favicon.svg" width="80" alt="Hearth"></p>

# Hearth

**A local, multi-agent group chat for your own desktop.** You say one line; every AI member answers in *its own words*.

<p align="center"><img src="docs/screenshot.png" width="820" alt="Hearth screenshot"></p>

Hearth never writes a single word on behalf of a member. It only delivers your message, brings back each member's own model output verbatim, and says so plainly when a member did not answer. Every reply is labelled with how it reached the room.

## Highlights

- Real, traceable replies (`grok_cli`, `acp_http`, `dsh_bridge` adapters, plus `echo` / `silent` for demos)
- Per-round status for every member: sending → delivered → replied / failed / no reply, with reason codes
- Members see each other: recent conversation is attached to every delivery
- One lane per member, one message at a time — no cross-talk
- Late replies are posted automatically when they arrive
- Zero dependencies: Python standard library + a single vanilla HTML/CSS/JS page
- Local-first and safe by default: binds to `127.0.0.1`, same-origin checks, text is never rendered as HTML

## Group files

A QQ/WeChat-style "group files" drawer: upload, preview and download family-project documents, and ask every member to export a signed memory document (scope + sources required). Members get one shared group brief — roster, channels/models, recent activity and the memory index — once per change or new session, not on every message. Members can upload with `python hearth.py upload --from <member> --category memory --file memory.md`.

## Quick start (Windows)

```powershell
copy config.example.json config.json
python hearth.py doctor
python hearth.py app        # starts the server in the background and opens the chat window
python -m unittest discover -s tests -v
```

Set every member's `adapter` to `echo` to try it without installing any agent. See the Chinese [README](README.md) for configuration, the HTTP API and adapter details, and [docs/architecture.md](docs/architecture.md) for writing your own adapter.

## License

MIT
