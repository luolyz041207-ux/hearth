# Hearth for the company PC

Copy the versioned package named in `HEARTH-LATEST.txt`. It contains the Windows installer, the entire portable client, the room-service program, and `SHA256SUMS.txt`. Keep `portable/HearthNative/_internal` next to `HearthNative.exe`. The Windows installer is unsigned.

## Install or update Windows

1. Quit a running Hearth from its tray menu.
2. Run `HearthSetup-<version>.exe`. To enable sign-in startup, select **Start the client in the notification area on sign-in** in the installer. Alternatively, run `portable/HearthNative/HearthNative.exe` without installing.
3. Select the **Company** room in Hearth. It looks for room ID `company` at `127.0.0.1:7932` by default. For a different company port, pass `--company-port <port>` when launching the client.

Use the same steps with a later version to update the client in place. The installer does not launch or replace any backend. Auto-start is for the client only. The account preview requires a separately configured account service and does not grant room access.

## Room service

If the company computer already runs Hearth, keep its service, configuration, member logins, session bindings, and data in place. **Do not** overlay the existing room with the example below or start a second service on its port. Treat backend code changes as a separate, approved update with a data backup and an idle restart.

For a fresh setup, `room-service/` contains the Python 3.12 room program. With nothing already listening on port 7932, an optional local demo with a synthetic Echo member is:

```powershell
python -B .\room-service\hearth.py --config .\room-service\config.company-echo.example.json serve
```

The demo stores its own data under LocalAppData. It is not the real company room. To run the real room, use only the company computer's authorized configuration and native member clients. The package does not contain family or company `config.json`, chat data, sessions, or credentials.
