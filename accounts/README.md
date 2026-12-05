# Hearth account preview

This milestone contains account registration, login, session verification, sign-out on this device, and sign-out on all devices. Windows and Android use the same service. An account does not unlock, discover, or connect to a room. There is no pairing, relay, mobile chat, billing, email verification, or password reset in this build.

## Local smoke

Start an isolated service on the Windows machine. It needs Python 3.12 and `requirements.txt`. Use a fresh, private directory outside the repository for the database:

```powershell
$state = Join-Path $env:LOCALAPPDATA 'Hearth Account Preview'
New-Item -ItemType Directory -Path $state -Force | Out-Null
python accounts/hearth_accounts.py --db "$state/accounts.sqlite" --dev-http --allow-registration
```

Start the portable Windows client with `--account-server http://127.0.0.1:7941 --account-dev-http`, or, for a trusted HTTPS service, set the origin inside the sidebar's **Hearth account** dialog. An existing native instance must be closed from its tray menu before using different startup arguments. Neither action changes the Edge entry point. The app does not start the account server itself.

For local Android testing, use the preview APK with a connected development handset:

```powershell
adb reverse tcp:7941 tcp:7941
```

Enter `http://127.0.0.1:7941` in the Android preview, then sign in with the test account created on Windows. Do not use a real password in the loopback HTTP preview. The release APK allows only HTTPS and is unsigned. Build commands:

```powershell
python accounts/android/build_apk.py --out <existing-directory>
python accounts/android/build_apk.py --out <existing-directory> --release
```

The build tool uses JDK 17, Android platform 36 and build-tools 36.0.0 via `JAVA_HOME` and `ANDROID_HOME`. The debug signature is generated specifically for a local build, not for updates or public distribution.

## Service and tests

- Account passwords use Argon2id. The SQLite database stores only digests of session tokens, not session tokens themselves. Each sign-in issues a separate, revocable 30-day token.
- Windows stores an optional session with user-bound DPAPI; Android uses an Android Keystore AES key to encrypt the saved session. Credentials are scoped to the configured origin. No passwords or room data are stored by either account client.
- An external account service needs a trusted HTTPS origin; public registration is closed by default. Do not publish the development listener or point the service at any room-data directory. Before public use, add account recovery, enrollment policy, and deployment monitoring and verify the release app on real handsets.

Run `python -m unittest discover -s accounts -q` on Windows. `JAVA_HOME` additionally enables the Android HTTP transport smoke against the same isolated service. The Java transport test is not a device-level test of the Android UI or Android Keystore.
