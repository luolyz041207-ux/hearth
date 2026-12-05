"""Room-code change control.

Only approved editors (选定的主控 and 小满) change room code directly; anyone
else's change needs the owner's approval. Every agent runs as the same Windows
user, so this cannot stop a determined local process -- it makes every
unapproved change visible, reversible and logged, and the room alerts the owner.
"""

import hashlib
import json
import shutil
import time
from pathlib import Path

from .store import now_ts

CODE = ["hearth/**/*.py", "hearth/**/*.mjs", "hearth/**/*.js", "hearth/vendor/**/*.json",
        "hearth/vendor/**/LICENSE*", "hearth/web/*", "tests/*.py", "docs/**/*.md",
        "hearth.py", "Hearth.pyw", "config.json", "config.example.json", "AGENTS.md",
        "README.md", "README.en.md", "CHANGELOG.md", "LICENSE", ".gitignore"]
# Paths agents must not write without approval (used by permission rules).
CODE_ROOTS = ["hearth", "tests", "docs", "hearth.py", "Hearth.pyw", "config.json",
              "config.example.json", "AGENTS.md", "README.md", "README.en.md", "CHANGELOG.md"]


class CodeGuard:
    def __init__(self, root, data_dir):
        self.root = Path(root)
        self.dir = Path(data_dir) / "code-approval"
        self.manifest_path = self.dir / "manifest.json"
        key = hashlib.sha256(str(self.root.resolve()).encode("utf-8")).hexdigest()[:16]
        self.auto_window_path = self.dir / f"auto-window-{key}.json"

    def current(self):
        files = {}
        for pattern in CODE:
            for path in self.root.glob(pattern):
                if path.is_file() and "__pycache__" not in path.parts:
                    files[path.relative_to(self.root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
        return dict(sorted(files.items()))

    def _root_key(self):
        return str(self.root.resolve())

    def _raw_manifest(self):
        if not self.manifest_path.exists():
            return None
        return json.loads(self.manifest_path.read_text(encoding="utf-8"))

    def manifest(self):
        raw = self._raw_manifest()
        if not raw:
            return None
        roots = raw.get("roots")
        if isinstance(roots, dict):
            entry = roots.get(self._root_key())
            return entry if isinstance(entry, dict) else None
        if raw.get("root") == self._root_key():
            return raw
        if "root" not in raw and set(raw.get("files", {})) <= set(self.current()):
            return raw
        return None

    def diff(self):
        manifest = self.manifest()
        if manifest is None:
            return None
        now, old = self.current(), manifest["files"]
        return {"changed": sorted(k for k in now if k in old and now[k] != old[k]),
                "added": sorted(k for k in now if k not in old),
                "removed": sorted(k for k in old if k not in now)}

    def _log(self, entry):
        self.dir.mkdir(parents=True, exist_ok=True)
        with (self.dir / "log.jsonl").open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps({"at": now_ts(), **entry}, ensure_ascii=False) + "\n")

    def auto_window(self, now=None):
        try:
            state = json.loads(self.auto_window_path.read_text(encoding="utf-8"))
            if state.get("root") != self._root_key():
                return {"active": False, "expires_at": None}
            expires = float(state["expires_at"])
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return {"active": False, "expires_at": None}
        active = expires > (time.time() if now is None else now)
        return {"active": active, "expires_at": expires if active else None}

    def _save_auto_window(self, by, expires):
        self.dir.mkdir(parents=True, exist_ok=True)
        state = {"root": self._root_key(), "by": by, "expires_at": expires}
        temp = self.auto_window_path.with_suffix(".tmp")
        temp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        temp.replace(self.auto_window_path)

    def open_auto_window(self, by, now=None):
        expires = (time.time() if now is None else now) + 20 * 60
        self._save_auto_window(by, expires)
        self._log({"action": "auto-window-open", "by": by, "root": self._root_key(),
                   "expires_at": expires})
        return expires

    def close_auto_window(self, by):
        active = self.auto_window()["active"]
        self._save_auto_window(by, 0)
        if active:
            self._log({"action": "auto-window-close", "by": by, "root": self._root_key()})
        return active

    def approve(self, by, note="", only=None, expected_files=None):
        current = self.current()
        if expected_files is not None and current != expected_files:
            raise OSError("Room code changed during automatic approval")
        previous = self.manifest() or {}
        old = previous.get("files", {})
        if only is None:
            files = current
            selected = set(current)
        else:
            diff = self.diff()
            allowed = set().union(*(diff.values())) if diff else set()
            selected = set(only)
            if not selected or not selected <= allowed:
                raise ValueError("Approval paths must be changed room-code files")
            files = dict(old)
            for rel in selected:
                if rel in current:
                    files[rel] = current[rel]
                else:
                    files.pop(rel, None)
        self.dir.mkdir(parents=True, exist_ok=True)
        snapshot = self.dir / "approved" / time.strftime("%Y%m%d-%H%M%S")
        suffix = 0
        while snapshot.exists():
            suffix += 1
            snapshot = snapshot.with_name(snapshot.name.split("_")[0] + f"_{suffix}")
        for rel in files:
            target = snapshot / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            source = self.root / rel if rel in selected else Path(previous["snapshot"]) / rel
            shutil.copy2(source, target)
            if hashlib.sha256(target.read_bytes()).hexdigest() != files[rel]:
                raise OSError(f"Room code changed during approval: {rel}")
        changed = sorted(k for k in files if old.get(k) != files[k]) + sorted(k for k in old if k not in files)
        manifest = {"files": files, "snapshot": str(snapshot), "approved_by": by,
                    "approved_at": now_ts(), "note": note, "root": self._root_key()}
        raw = self._raw_manifest() or {}
        roots = raw.get("roots") if isinstance(raw.get("roots"), dict) else {}
        roots[self._root_key()] = manifest
        temp = self.manifest_path.with_suffix(".tmp")
        temp.write_text(json.dumps({"roots": roots}, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(self.manifest_path)
        self._log({"action": "approve", "by": by, "note": note, "root": self._root_key(),
                   "files": changed})
        return changed

    def revert(self, by):
        """Restore the last approved version; unapproved files are kept in rejected/."""
        diff = self.diff()
        if not diff or not any(diff.values()):
            return diff
        snapshot = Path(self.manifest()["snapshot"])
        stash = self.dir / "rejected" / time.strftime("%Y%m%d-%H%M%S")
        for rel in diff["changed"] + diff["added"]:
            target = stash / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(self.root / rel, target)
        for rel in diff["changed"] + diff["removed"]:
            target = self.root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(snapshot / rel, target)
        for rel in diff["added"]:
            (self.root / rel).unlink()
        self._log({"action": "revert", "by": by, "stash": str(stash), **diff})
        return diff
