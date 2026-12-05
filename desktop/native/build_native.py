"""Build the portable Windows client and its separate per-user installer."""

import argparse
import hashlib
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from hearth_native import VERSION
from publish_company_package import publish


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--iscc", type=Path)
    parser.add_argument("--handoff", type=Path, help="publish a company package into this existing directory")
    args = parser.parse_args()
    native = Path(__file__).resolve().parent
    output = native.parent / "Output"
    if not output.is_dir():
        raise SystemExit(f"Build output parent does not exist: {output}")
    locations = [Path(os.environ[key]) / suffix for key, suffix in
                 (("LOCALAPPDATA", "Programs/Inno Setup 6/ISCC.exe"),
                  ("ProgramFiles(x86)", "Inno Setup 6/ISCC.exe")) if os.environ.get(key)]
    iscc = args.iscc or next((path for path in locations if path.is_file()), None)
    if not iscc or not iscc.is_file():
        raise SystemExit("Inno Setup 6 not found; pass --iscc with its full path.")
    release = output / f"native-{VERSION}-{datetime.now():%Y%m%d-%H%M%S}"
    release.mkdir()
    portable = release / "portable"
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--distpath", str(portable),
                    "--workpath", str(release / "build"), str(native / "hearth-native.spec")],
                   cwd=native, check=True)
    bundle = portable / "HearthNative"
    room_dist = release / "room-dist"
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--distpath", str(room_dist),
                    "--workpath", str(release / "build-room"), str(native / "hearth-room.spec")],
                   cwd=native, check=True)
    subprocess.run([str(iscc.resolve()), f"/DBundleDir={bundle}", f"/DReleaseDir={release}",
                    f"/DNativeVersion={VERSION}", f"/DRoomDist={room_dist}", f"/DNativeDir={native}",
                    str(native / "install-native.iss")], cwd=native, check=True)
    installer = release / f"HearthSetup-{VERSION}.exe"
    with installer.open("rb") as source:
        checksum = hashlib.file_digest(source, "sha256").hexdigest()
    (release / "SHA256.txt").write_text(f"{checksum}  {installer.name}\n", encoding="ascii")
    print(f"Installer: {installer}\nSHA256: {checksum}", flush=True)
    if args.handoff:
        print(f"Company handoff: {publish(release, args.handoff.resolve())}", flush=True)


if __name__ == "__main__":
    main()
