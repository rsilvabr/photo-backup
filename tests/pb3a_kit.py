"""Shared by the tests of round PB-3a (v0.14.1): a small backup in a plain and in a hostile
folder (Japanese, `[1]` beside the name it would match, `%d`, a path over 260), what is in
it, a file held as another program holds it, and a run in a process of its own that ends the
hard way."""
import contextlib
import csv
import ctypes
import os
import signal
import sqlite3
import subprocess
import sys
import threading
from ctypes import wintypes
from pathlib import Path
from types import SimpleNamespace

import pytest

import restore_backup as rb
import selective_backup as sb

from conftest import argv_for, latest_log, make_tree

HOUR = 3600 * 10 ** 9
WHEN = 1766000000 * 10 ** 9             # the date of the source files: December 2025
SHOOTS = {"plain": "2025/250101_Day",
          "hostile": "2025/190815_伊豆沼 [1] %d 100% off/" + "long folder name " * 6 + "x/"
                     + "another long folder " * 5 + "y"}
PHOTO, TWIN, SIDECAR = "DSC_0001 [1].NEF", "DSC_0001 1.NEF", "DSC_0001 [1].xmp"


@pytest.fixture(params=["plain", "hostile"])
def shoot(request, tmp_path):
    """A shoot of three files, not backed up yet."""
    rel = SHOOTS[request.param]
    env = SimpleNamespace(root=tmp_path, src=tmp_path / "SRC", dest=tmp_path / "dest", rel=rel,
                          out=tmp_path / "restored", logs=tmp_path / "logs", kind=request.param)
    for name, data in ((PHOTO, b"photo one " * 300), (TWIN, b"the twin " * 300),
                       (SIDECAR, b"<xmp one/>")):
        put(env, name, data)
    if request.param == "hostile":
        assert len(str(env.src / rel / PHOTO)) > 260
    return env


def put(env, name, data, hours=0, where=None):
    """A file of the shoot on the source (`where`: in the backup), `hours` newer."""
    path = (where or env.src) / env.rel / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        os.chmod(path, 0o666)
    path.write_bytes(data)
    os.utime(path, ns=(WHEN + hours * HOUR, WHEN + hours * HOUR))
    return path


def at(env, name=PHOTO):
    return env.dest / env.rel / name


def date_of(path):
    return round((os.stat(path).st_mtime_ns - WHEN) / HOUR, 3)


def argv(env, *extra, yes=True):
    return argv_for(env.src / "2025", env.dest, env.src, *(("--yes",) if yes else ()),
                    "--unexported", "copy", "--export-formats", "all", *extra)


def run(env, *extra, yes=True):
    return sb.main(argv(env, *extra, yes=yes))


def restore(env, *extra, fresh=True):
    """(exit code, {rel with /: status}) of a restore into an empty folder."""
    import shutil
    if fresh and env.out.exists():
        shutil.rmtree(env.out)
    code = rb.main(["--backup", str(env.dest), "--to", str(env.out), "--yes",
                    *(str(item) for item in extra)])
    said = {}
    files = sorted(env.logs.glob("*_restore.csv"), key=lambda path: path.stat().st_mtime_ns)
    if files:
        with open(files[-1], encoding="utf-8-sig", newline="") as handle:
            said = {row["rel"].replace("\\", "/"): row["status"] for row in csv.DictReader(handle)}
    return code, said


def restored(env, name=PHOTO):
    path = env.out / env.rel / name
    return path.read_bytes() if path.exists() else None


def rows(env, columns="rel, size, mtime_ns, sha256"):
    """{rel with /: the other columns} of the catalog's files."""
    path = env.dest / sb.CATALOG_FOLDER / "catalog.sqlite"
    with contextlib.closing(sqlite3.connect(path)) as conn:
        return {row[0].replace("\\", "/"): row[1:] for row in
                conn.execute(f"SELECT {columns} FROM files")}


def has_row(env, name=PHOTO):
    return f"{env.rel}/{name}" in rows(env)


def set_aside(env, store="versions"):
    """{name: [bytes, ...]} of what a store of the backup keeps."""
    found = {}
    folder = env.dest / sb.CATALOG_FOLDER / store
    for path in sorted(folder.rglob("*")) if folder.exists() else []:
        if path.is_file():
            found.setdefault(path.name, []).append(path.read_bytes())
    return found


def temps(env):
    return [str(path) for path in env.dest.rglob("*" + sb.TEMP_SUFFIX)]


def log(env):
    return latest_log(env.logs)


def pressed():
    """Ctrl+C, now: a real SIGINT to this process."""
    signal.raise_signal(signal.SIGINT)


def answering(monkeypatch, *replies, before=None):
    """input() answers `replies` in order; `before(prompt)` runs first. Returns the prompts."""
    prompts, queue = [], list(replies)

    def fake(prompt=""):
        prompts.append(prompt)
        if before is not None:
            before(prompt)
        if not queue:
            raise EOFError
        return queue.pop(0)
    monkeypatch.setattr("builtins.input", fake)
    return prompts


_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True) if os.name == "nt" else None
SHARE_READ, SHARE_WRITE, SHARE_DELETE = 1, 2, 4


class Held:
    """A file another program has open (default: a scanner that lets others read and write but
    not rename or delete), closed after `seconds` or with close()."""

    def __init__(self, path, share=SHARE_READ | SHARE_WRITE, seconds=None):
        create = _kernel32.CreateFileW
        create.restype = wintypes.HANDLE
        create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                           wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        self.handle = create(sb._io(str(path)), 0x80000000, share, None, 3, 0x80, None)
        assert self.handle != wintypes.HANDLE(-1).value, ctypes.WinError(ctypes.get_last_error())
        self.lock = threading.Lock()
        self.timer = None
        if seconds is not None:
            self.timer = threading.Timer(seconds, self.close)
            self.timer.start()

    def close(self):
        with self.lock:
            if self.handle is not None:
                _kernel32.CloseHandle(wintypes.HANDLE(self.handle))
                self.handle = None

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        if self.timer is not None:
            self.timer.join()
        self.close()


def child(env, hook, *argv_, main="selective_backup", timeout=120):
    """`main`'s script in a process of its own after `hook` (Python text: `sb` is the module, `END()`
    ends the process at once, as a power cut or taskkill /F does). The finished process."""
    code = (f"import os, sys\nsys.path.insert(0, {os.path.dirname(sb.__file__)!r})\n"
            f"import selective_backup as sb\nimport {main} as program\n"
            f"sb.KEEP_TOOLS_IN_BACKUP = False\n"
            f"def END():\n    os._exit(9)\n{hook}\nsys.exit(program.main({list(argv_)!r}))\n")
    return subprocess.run([sys.executable, "-c", code], stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, env={**os.environ, "PHOTOBACKUP_LOG_DIR": str(env.logs),
                                                "PYTHONIOENCODING": "utf-8"})


def tree(root, spec):
    return make_tree(Path(root), spec)
