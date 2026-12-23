"""
File storage behind a small interface (DEP-03): where the platform keeps the files it writes for a person to read
back (job logs, exports, build and run artifacts).

    storage = open_storage(paths)                    # storage.files_url (QE_FILES_URL): empty = a folder in the data folder
    storage.put("logs/20261127-1.log", data)         # bytes
    storage.get("logs/20261127-1.log")               # bytes; KeyError when missing
    storage.exists(key) / storage.list("logs/") / storage.delete(key)
    storage.local_path(key)                          # a real file path when the files are on this disk, else None

Keys are relative, slash-separated names; a key that leaves the folder ("../x", an absolute path) is refused.

Adapters: LocalFolderStorage (the default) is built in. A blob store (an object-storage bucket) is a class with
the same five methods registered for its address scheme:

    register_adapter("az", lambda url, paths: MyBlobStorage(url))
    # storage.files_url = "az://account/container/prefix"

None ships: it needs the provider's client library and an account, which are the owner's to choose. Nothing in the
platform's existing write sites calls this yet (they hold folder paths); the worker's log hand-over (worker.py)
and the exports are the first places to move, one at a time.
"""

import os
from pathlib import Path
from urllib.parse import urlsplit

_ADAPTERS = {}


class StorageError(RuntimeError):
    pass


class FileStorage:
    """The interface. Methods raise KeyError for a missing key and ValueError for a bad key."""

    def put(self, key, data):
        raise NotImplementedError

    def get(self, key):
        raise NotImplementedError

    def exists(self, key):
        raise NotImplementedError

    def list(self, prefix=""):
        raise NotImplementedError

    def delete(self, key):
        raise NotImplementedError

    def local_path(self, key):
        return None


def clean_key(key):
    key = str(key or "").replace("\\", "/")
    parts = key.split("/")
    if not key or key.startswith("/") or ":" in parts[0] or any(p in ("..", "") for p in parts):
        raise ValueError(f"not a storage key: {key!r}")
    return "/".join(parts)


class LocalFolderStorage(FileStorage):
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key):
        path = (self.root / clean_key(key)).resolve()
        if self.root != path and self.root not in path.parents:
            raise ValueError(f"not a storage key: {key!r}")
        return path

    def put(self, key, data):
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".part")
        tmp.write_bytes(bytes(data))
        os.replace(tmp, path)               # a reader never sees half a file

    def get(self, key):
        try:
            return self._path(key).read_bytes()
        except FileNotFoundError:
            raise KeyError(key) from None

    def exists(self, key):
        return self._path(key).is_file()

    def list(self, prefix=""):
        base = self.root
        out = [p.relative_to(base).as_posix() for p in base.rglob("*") if p.is_file() and not p.name.endswith(".part")]
        return sorted(k for k in out if k.startswith(prefix))

    def delete(self, key):
        try:
            self._path(key).unlink()
        except FileNotFoundError:
            raise KeyError(key) from None

    def local_path(self, key):
        return self._path(key)


def register_adapter(scheme, factory):
    """factory(url, paths) -> a FileStorage, for addresses with this scheme (a blob store's)."""
    _ADAPTERS[scheme.lower()] = factory


def configured_url(paths, settings=None):
    value = os.environ.get("QE_FILES_URL", "").strip()
    if value:
        return value
    if settings is None:
        from qeip.config import Settings
        settings = Settings(paths)
    try:
        return str(settings.get("storage.files_url") or "").strip()
    except Exception:                        # noqa: BLE001
        return ""


def open_storage(paths, url=None, settings=None):
    url = configured_url(paths, settings) if url is None else url.strip()
    if not url:
        return LocalFolderStorage(Path(paths.data) / "files")
    scheme = urlsplit(url).scheme.lower()
    if len(scheme) == 1:                     # a Windows drive letter: a folder
        return LocalFolderStorage(url)
    if scheme in ("", "file"):
        return LocalFolderStorage(urlsplit(url).path.lstrip("/") if scheme == "file" and os.name == "nt"
                                  else (urlsplit(url).path if scheme == "file" else url))
    if scheme in _ADAPTERS:
        return _ADAPTERS[scheme](url, paths)
    raise StorageError(f"no file storage adapter for {scheme}:// - register one (qeip/file_storage.py "
                       "register_adapter) or clear storage.files_url to keep the files in the data folder")
