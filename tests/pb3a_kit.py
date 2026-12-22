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
WHEN = 1766000000 * 10 ** 9 + 123_456_700   # the date of the source files: December 2025, with a
                                        # fraction of a second as every camera's and program's
                                        # (whole seconds hid the blocker of v0.14.1-rc2)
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
    files = sorted(env.logs.glob("*_restore*.csv"), key=lambda path: path.stat().st_mtime_ns)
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


# ---- the menu, as a process of its own with its real children -------------------------------------
def from_the_root(env):
    """The same shoot as the menu backs it up: without --base, from the drive's root."""
    source = env.src / "2025"
    drive = Path(source.anchor)
    return SimpleNamespace(**{**vars(env), "source": source, "src": drive,
                              "rel": str((source.parent / env.rel).relative_to(drive))})


def session(env, **more):
    """What the menu stores for a backup of the shoot (no Capture One step)."""
    return {"sources": [str(env.source)], "dest": str(env.dest), "export_formats": "all",
            "exclude_export_subfolders": "", "unselected": "skip", "unexported": "copy",
            "c1_cache": False, "derivatives": False, "captureone": False,
            "captureone_verify": False, "verify_mode": "quick", "max_gb": 0.0, **more}


def write_config(env, last=None, presets=None, **more):
    import json
    path = env.root / "menu.json"
    path.write_text(json.dumps({"last": last or {}, "presets": presets or {}, **more},
                               ensure_ascii=False), encoding="utf-8")
    return path


def read_config(env):
    import json
    return json.loads((env.root / "menu.json").read_text(encoding="utf-8"))


def talk(env, *steps, argv_=(), hook="", timeout=120):
    """photo_backup.py with a person who answers each question when it comes: `steps` =
    (words of the prompt, the answer; None = the end of the input). Returns (exit code, all
    that was on the screen). A question that is not in `steps` fails the test."""
    here = os.path.dirname(sb.__file__)
    code = (f"import sys\nsys.path.insert(0, {here!r})\nimport photo_backup as menu\n"
            f"menu.list_drives = lambda: []\n{hook}\nsys.exit(menu.main({list(argv_)!r}))\n")
    empty = env.root / "no_capture_one"
    process = subprocess.Popen(
        [sys.executable, "-u", "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, env={
            **os.environ, "PHOTOBACKUP_CONFIG": str(env.root / "menu.json"),
            "PHOTOBACKUP_LOG_DIR": str(env.logs), "PYTHONIOENCODING": "utf-8",
            "PHOTOBACKUP_C1_LOCALAPPDATA": str(empty), "PHOTOBACKUP_C1_INSTALL": str(empty),
            "PHOTOBACKUP_C1_WINDOWS_COLOR": str(empty)})
    screen, grew = bytearray(), threading.Condition()

    def read():
        while True:
            data = process.stdout.read1(4096)
            with grew:
                screen.extend(data)
                grew.notify()
            if not data:
                return
    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    timer = threading.Timer(timeout, process.kill)
    timer.start()
    seen = 0
    try:
        for words, answer in steps:
            wanted = words.encode("utf-8")
            with grew:
                came = grew.wait_for(lambda: wanted in screen[seen:] or not reader.is_alive(),
                                     timeout)
                text = bytes(screen).decode("utf-8", "replace")
                assert came and wanted in screen[seen:], f"never asked {words!r}:\n{text}"
                seen = screen.index(wanted, seen) + len(wanted)
            if answer is None:
                process.stdin.close()
            else:
                process.stdin.write(f"{answer}\n".encode("utf-8"))
                process.stdin.flush()
        reader.join(timeout)
        code = process.wait(timeout)
    finally:
        timer.cancel()
        process.kill()
        process.wait()
        with contextlib.suppress(OSError):
            process.stdin.close()
    return code, bytes(screen).decode("utf-8", "replace").replace("\r\n", "\n")
