"""
My frameworks (FEA-15): where each person keeps their copy of each framework of a project. A scenario names a
framework, never a folder; each person's runs and screens read the framework from their own place
(e2e.config.with_places), else from the project's path in frameworks.json.

Kept in the platform's data folder (my_frameworks.json): {project id: {person: {framework: {place, path, saved}}}}.
A person reads and changes only their own; a project's entries are only that project's.

Usage:
    mine = MyFrameworks.of_platform(paths)
    mine.of(pid, person); mine.places(pid, person); mine.save(pid, person, name, place, path); mine.remove(...)
"""

import json
import threading
import time
from pathlib import Path


class MyFrameworks:
    def __init__(self, file):
        self.file = Path(file)
        self._lock = threading.Lock()

    @classmethod
    def of_platform(cls, paths):
        """The platform's: in its data folder."""
        return cls(Path(paths.data) / "my_frameworks.json")

    def _read(self):
        try:
            content = json.loads(self.file.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return {}
        return content if isinstance(content, dict) else {}

    def _write(self, content):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(self.file)

    def of(self, pid, person):
        """{framework: {place, path, saved}} the person has set in the project."""
        entries = ((self._read().get(pid) or {}).get(person) or {})
        return {k: dict(v) for k, v in entries.items() if isinstance(v, dict) and v.get("path")}

    def places(self, pid, person):
        """{framework: folder} the person's runs and screens read the frameworks from."""
        return {k: v["path"] for k, v in self.of(pid, person).items()}

    def save(self, pid, person, name, place, path):
        with self._lock:
            content = self._read()
            content.setdefault(pid, {}).setdefault(person, {})[name] = {"place": place, "path": path,
                                                                         "saved": time.time()}
            self._write(content)

    def remove(self, pid, person, name):
        with self._lock:
            content = self._read()
            mine = (content.get(pid) or {}).get(person) or {}
            if name not in mine:
                return False
            del mine[name]
            self._write(content)
            return True
