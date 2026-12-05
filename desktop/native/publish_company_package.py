"""Publish a versioned Windows handoff without copying a room or a user profile."""

import argparse
import hashlib
import re
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

NATIVE = Path(__file__).resolve().parent
RELEASES = NATIVE.parent / "Output"
ROOT = NATIVE.parents[1]
RELEASE_NAME = re.compile(r"native-(\d+\.\d+\.\d+)-(\d{8}-\d{6})")
PACKAGE_NAME = re.compile(r"Hearth-Company-\d+\.\d+\.\d+-\d{8}-\d{6}-\d{6}\n?")
PORTABLE_TYPES = {".exe", ".dll", ".pyd", ".ico", ".qm", ".txt"}
ROOM_FILES = (
    "*.py", "adapters/*.py", "adapters/*.mjs", "vendor/*/*.js",
    "vendor/*/package.json", "vendor/*/LICENSE*",
    "web/*.html", "web/*.js", "web/*.css", "web/*.ico", "web/*.svg",
    "web/*.jpg", "web/*.webp", "web/avatars/*.jpg",
)


def sha256(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def newest_release():
    builds = []
    for path in RELEASES.iterdir():
        match = RELEASE_NAME.fullmatch(path.name)
        if match and (path / "SHA256.txt").is_file():
            version, stamp = match.groups()
            builds.append((tuple(map(int, version.split("."))), stamp, path))
    if not builds:
        raise ValueError("No completed Hearth Native builds found.")
    return max(builds)[2]


def publish(release, destination):
    match = RELEASE_NAME.fullmatch(release.name)
    if not match or not destination.is_dir():
        raise ValueError("Provide a native build directory and an existing handoff directory.")
    version = match[1]
    installer = release / f"HearthSetup-{version}.exe"
    portable = release / "portable" / "HearthNative"
    expected = (release / "SHA256.txt").read_text(encoding="utf-8").strip().split()
    if (len(expected) != 2 or expected[1] != installer.name or sha256(installer) != expected[0].lower()
            or not (portable / "HearthNative.exe").is_file() or not (portable / "_internal").is_dir()):
        raise ValueError("The native build is incomplete or its installer checksum is incorrect.")

    current = destination / "HEARTH-LATEST.txt"
    if current.exists() and not PACKAGE_NAME.fullmatch(current.read_text(encoding="ascii")):
        raise ValueError("Refusing to replace an unrecognized HEARTH-LATEST.txt.")
    final = destination / f"Hearth-Company-{version}-{datetime.now():%Y%m%d-%H%M%S-%f}"
    with tempfile.TemporaryDirectory(prefix=".hearth-handoff-", dir=destination) as temp:
        staging = Path(temp)
        package = staging / "package"
        manifest = {}

        def copy(source, relative):
            if source.resolve() != source.absolute() or not source.is_file():
                raise ValueError(f"Not a regular release file: {source}")
            target = package / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            checksum = sha256(target)
            if checksum != sha256(source):
                raise ValueError(f"Copy verification failed: {relative}")
            manifest[relative.as_posix()] = checksum

        copy(installer, Path(installer.name))
        if manifest[installer.name] != expected[0].lower():
            raise ValueError("Installer changed during publication.")
        for path in sorted(portable.rglob("*")):
            if path.is_symlink() or path.is_junction():
                raise ValueError(f"Unexpected link in portable bundle: {path}")
            if not path.is_file():
                continue
            relative = path.relative_to(portable)
            if (path.suffix.lower() not in PORTABLE_TYPES
                    and relative.as_posix() not in {"_internal/base_library.zip", "_internal/licenses/Hearth/LICENSE", "_internal/guide.html"}):
                raise ValueError(f"Unexpected portable file: {relative}")
            copy(path, Path("portable/HearthNative") / relative)

        # Copy program files, not config.json, example configs from this machine, or runtime data.
        room = ROOT / "hearth"
        server = Path("room-service")
        copy(ROOT / "hearth.py", server / "hearth.py")
        copy(ROOT / "LICENSE", server / "LICENSE")
        for pattern in ROOM_FILES:
            for path in sorted(room.glob(pattern)):
                copy(path, server / "hearth" / path.relative_to(room))
        copy(NATIVE / "config.company-echo.example.json", server / "config.company-echo.example.json")
        copy(NATIVE / "COMPANY-DEPLOY.md", Path("COMPANY-DEPLOY.md"))
        copy(NATIVE / "guide.html", Path("guide.html"))
        (package / "SHA256SUMS.txt").write_text(
            "".join(f"{checksum}  {name}\n" for name, checksum in sorted(manifest.items())), encoding="utf-8")
        pointer = staging / current.name
        pointer.write_text(final.name + "\n", encoding="ascii")
        package.rename(final)
        pointer.replace(current)
    return final


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", type=Path, required=True, help="existing handoff directory")
    parser.add_argument("--release", type=Path, help="use this native build instead of the latest complete build")
    args = parser.parse_args()
    try:
        print(publish((args.release or newest_release()).resolve(), args.destination.resolve()))
    except (OSError, ValueError) as error:
        parser.exit(1, f"Handoff failed: {error}\n")


if __name__ == "__main__":
    main()
