"""v0.14.1, round PB-3a, commit 1: the last step of a copy (plan section 5; one test per row
L1 to L18). The old copy leaves, the new file takes the name and its row is written together;
nothing is replaced that was not seen; a file another program holds is met while the old copy
is still there; "cannot be asked" is not "not there"."""
import contextlib
import os
import shutil
import sqlite3
import threading
import time

import pytest

import captureone_backup as c1
import mirror_backup as mir
import selective_backup as sb

from conftest import make_tree
from pb3a_kit import (HOUR, PHOTO, SHARE_READ, TWIN, WHEN, Held, answering, argv, at, child,
                      date_of, has_row, log, pressed, put, restore, restored, rows, run,
                      set_aside, shoot, temps)  # noqa: F401
from test_pb2a import (PHOTO as TIFF, bk, data as tiff_data, rel_of, run as run_tiff,
                       write as write_tiff)  # noqa: F401

OLD, NEW, STRANGER = b"photo one " * 300, b"photo two, longer " * 300, b"another program's " * 99
SAME_SIZE = b"photo two " * 300


@pytest.fixture(params=["batch", "one by one"])
def way(request, monkeypatch):
    """The two ways of _copy_all: small files in batches, big ones one by one."""
    monkeypatch.setattr(sb, "FLUSH_BATCH_FILES", 50 if request.param == "batch" else 1)
    return request.param


def hold_the_temp(monkeypatch, name=PHOTO, seconds=None):
    """Another program opens the finished temp file of `name` (no rename, no delete), right
    after it was written. The list of its handles."""
    real, held = shutil.copystat, []

    def copystat(src, dst, **kwargs):
        real(src, dst, **kwargs)
        if str(dst).endswith(name + sb.TEMP_SUFFIX) and not held:
            held.append(Held(dst, seconds=seconds))
    monkeypatch.setattr(sb.shutil, "copystat", copystat)
    return held


def refuse_the_last_rename(monkeypatch, name=PHOTO):
    """The rename that gives a new copy its name fails, whatever was tried before."""
    monkeypatch.setattr(sb, "_RENAME_TRIES_S", 0.05, raising=False)
    for function in ("rename", "replace"):
        real = getattr(os, function)

        def refused(src, dst, *args, real=real, **kwargs):
            if (str(src).endswith(sb.TEMP_SUFFIX) and str(dst).endswith(name)):
                raise PermissionError(13, "in use (test)", str(dst))
            return real(src, dst, *args, **kwargs)
        monkeypatch.setattr(os, function, refused)


# ---- L1 to L5 -----------------------------------------------------------------------------------
def test_l01_a_new_file_at_an_empty_place(shoot, way):
    assert run(shoot) == 0
    assert at(shoot).read_bytes() == OLD and has_row(shoot) and has_row(shoot, TWIN)
    assert date_of(at(shoot)) == 0 and temps(shoot) == []


def test_l02_a_file_that_appears_meanwhile_stays(shoot, way, monkeypatch, capsys):
    """Put there while the question waited: 0.14.0 replaced it, exit 0."""
    answering(monkeypatch, "y", before=lambda _prompt: put(shoot, PHOTO, STRANGER, 5, shoot.dest))
    assert run(shoot, yes=False) == 1
    assert at(shoot).read_bytes() == STRANGER and date_of(at(shoot)) == 5
    assert not has_row(shoot) and has_row(shoot, TWIN)
    assert "a file appeared at its place" in log(shoot) and temps(shoot) == []
    run(shoot)                                          # the next run judges it: changed
    assert at(shoot).read_bytes() == STRANGER
    assert "SKIP CHANGED " in log(shoot)


def test_l03_a_changed_file_goes_to_versions(shoot, way):
    assert run(shoot) == 0
    put(shoot, PHOTO, NEW, 2)
    assert run(shoot, "--update-changed") == 0
    assert at(shoot).read_bytes() == NEW and set_aside(shoot) == {PHOTO: [OLD]}


def no_hash(env):
    """A row without a SHA-256: a new date alone still means a copy (PB-3b: else only the date
    is taken over, test_pb3b_quiet.py::test_t09_...)."""
    path = env.dest / sb.CATALOG_FOLDER / "catalog.sqlite"
    with contextlib.closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("UPDATE files SET sha256 = NULL")


@pytest.mark.parametrize("read_only", [False, True])
def test_l04_the_same_bytes_keep_no_version(shoot, way, read_only):
    assert run(shoot) == 0
    no_hash(shoot)
    put(shoot, PHOTO, OLD, 2)
    if read_only:
        os.chmod(at(shoot), 0o444)
    assert run(shoot, "--update-changed") == 0
    assert date_of(at(shoot)) == 2 and set_aside(shoot) == {}
    assert "IDENTICAL " in log(shoot)


def test_l05_the_stored_file_changed_since_it_was_read(shoot, way, monkeypatch):
    """The new bytes are the old copy's, so it would be replaced -- but somebody wrote into the
    backup after the look: what is there now is kept."""
    assert run(shoot) == 0
    no_hash(shoot)
    put(shoot, PHOTO, OLD, 2)
    real = sb._handle_old_copy

    def then_written(dest, stamp, status, *args, **kwargs):
        result = real(dest, stamp, status, *args, **kwargs)
        put(shoot, PHOTO, SAME_SIZE, 7, shoot.dest)
        return result
    monkeypatch.setattr(sb, "_handle_old_copy", then_written)
    assert run(shoot, "--update-changed") == 0
    assert at(shoot).read_bytes() == OLD and set_aside(shoot) == {PHOTO: [SAME_SIZE]}


# ---- L6 to L9: a file another program holds ----------------------------------------------------------
def zero_days(monkeypatch, number=1):
    answering(monkeypatch, str(number), "y")
    return ("--versions-keep-days", "0", "--update-changed")


@pytest.mark.parametrize("days", ["kept", "0 days"])
def test_l06_l07_the_new_file_is_held(shoot, way, monkeypatch, days):
    """0.14.0: the old copy was already gone from its name (with 0 days: no copy at all)."""
    assert run(shoot) == 0
    before = rows(shoot)
    put(shoot, PHOTO, NEW, 2)
    held = hold_the_temp(monkeypatch)
    extra = zero_days(monkeypatch) if days == "0 days" else ("--update-changed", "--yes")
    assert run(shoot, *extra, yes=False) == 1
    assert len(held) == 1
    held[0].close()
    assert at(shoot).read_bytes() == OLD and date_of(at(shoot)) == 0
    assert rows(shoot) == before and set_aside(shoot) == {}
    assert f"ERROR {shoot.rel}".replace("/", "\\") in log(shoot)
    code, _said = restore(shoot)
    assert code in (0, 1) and restored(shoot) == OLD
    extra = zero_days(monkeypatch) if days == "0 days" else ("--update-changed", "--yes")
    assert run(shoot, *extra, yes=False) == 0           # the next run does it
    assert at(shoot).read_bytes() == NEW and temps(shoot) == []
    assert set_aside(shoot) == ({} if days == "0 days" else {PHOTO: [OLD]})


@pytest.mark.parametrize("changed", [False, True])
def test_l06_a_file_held_for_a_moment_is_waited_for(shoot, way, monkeypatch, changed):
    if changed:
        assert run(shoot) == 0
        put(shoot, PHOTO, NEW, 2)
    held = hold_the_temp(monkeypatch, seconds=0.6)
    assert run(shoot, "--update-changed") == 0
    assert held and at(shoot).read_bytes() == (NEW if changed else OLD) and has_row(shoot)


@pytest.mark.parametrize("days", ["kept", "0 days"])
def test_l08_the_old_file_is_held(shoot, way, monkeypatch, days):
    assert run(shoot) == 0
    before = rows(shoot)
    put(shoot, PHOTO, NEW, 2)
    extra = zero_days(monkeypatch) if days == "0 days" else ("--update-changed", "--yes")
    with Held(at(shoot)):
        started = time.monotonic()
        assert run(shoot, *extra, yes=False) == 1
        assert time.monotonic() - started > 1
    assert at(shoot).read_bytes() == OLD and rows(shoot) == before
    assert set_aside(shoot) == {} and temps(shoot) == []


def test_l08_the_old_file_held_for_a_moment_is_waited_for(shoot, way):
    assert run(shoot) == 0
    put(shoot, PHOTO, NEW, 2)
    with Held(at(shoot), seconds=0.6):
        assert run(shoot, "--update-changed") == 0
    assert at(shoot).read_bytes() == NEW and set_aside(shoot) == {PHOTO: [OLD]}


@pytest.mark.parametrize("days", ["kept", "0 days", "identical"])
def test_l09_the_last_rename_fails_all_the_same(shoot, way, monkeypatch, days):
    """The old copy has its name again (0 days: it never left it)."""
    assert run(shoot) == 0
    os.chmod(at(shoot), 0o444)
    if days == "identical":
        no_hash(shoot)
    before = rows(shoot)
    put(shoot, PHOTO, OLD if days == "identical" else NEW, 2)
    extra = zero_days(monkeypatch) if days == "0 days" else ("--update-changed", "--yes")
    with monkeypatch.context() as patch:
        refuse_the_last_rename(patch)
        assert run(shoot, *extra, yes=False) == 1
    assert at(shoot).read_bytes() == OLD and rows(shoot) == before
    assert not os.stat(at(shoot)).st_mode & 0o200                       # read-only as it was
    assert set_aside(shoot) == {} and temps(shoot) == []
    assert {"kept": "PUT BACK ", "0 days": "NOT DELETED ", "identical": "ERROR "}[days] in log(shoot)


def test_l09_its_name_was_taken_meanwhile(shoot, way, monkeypatch):
    """A file appears between the old copy's leaving and the new name: it stays, the old copy
    stays in versions, and the log says where."""
    assert run(shoot) == 0
    put(shoot, PHOTO, NEW, 2)
    real = sb._move_file_to_versions

    def then_appears(dest, stamp, rel, log_):
        used = real(dest, stamp, rel, log_)
        put(shoot, PHOTO, STRANGER, 5, shoot.dest)
        return used
    monkeypatch.setattr(sb, "_move_file_to_versions", then_appears)
    assert run(shoot, "--update-changed") == 1
    assert at(shoot).read_bytes() == STRANGER and set_aside(shoot) == {PHOTO: [OLD]}
    assert "a file appeared at its place" in log(shoot) and "ERROR PUT BACK " in log(shoot)


# ---- L10, L11: Ctrl+C ---------------------------------------------------------------------------
@pytest.mark.parametrize("moment", ["the old copy left", "the new name", "the row"])
@pytest.mark.parametrize("changed", [False, True])
def test_l10_ctrl_c_in_the_step_leaves_name_and_row_together(shoot, way, monkeypatch, changed,
                                                             moment):
    if changed:
        assert run(shoot) == 0
        put(shoot, PHOTO, NEW, 2)
        put(shoot, TWIN, NEW, 2)
    elif moment == "the old copy left":
        pytest.skip("no old copy")
    done = []

    def once():
        if not done:
            done.append(True)
            pressed()
    with monkeypatch.context() as patch:
        if moment == "the old copy left":
            real_move = sb._move_file_to_versions
            patch.setattr(sb, "_move_file_to_versions",
                          lambda *args: (real_move(*args), once())[0])
        elif moment == "the new name":
            for function in ("rename", "replace"):
                def renamed(src, dst, *args, real=getattr(os, function), **kwargs):
                    real(src, dst, *args, **kwargs)
                    if str(src).endswith(sb.TEMP_SUFFIX) and str(dst).endswith(".NEF"):
                        once()
                patch.setattr(os, function, renamed)
        else:
            real_upsert = sb._Catalog.upsert

            def upsert(self, *args, **kwargs):
                once()
                return real_upsert(self, *args, **kwargs)
            patch.setattr(sb._Catalog, "upsert", upsert)
        assert run(shoot, "--update-changed") == 130
    assert done and temps(shoot) == []
    held = rows(shoot)
    for name in (PHOTO, TWIN):
        path = at(shoot, name)
        row = held.get(f"{shoot.rel}/{name}")
        assert path.exists() == (row is not None), name
        if row is not None:
            assert row[2] == sb._sha256_file(str(path)), name
    assert run(shoot, "--update-changed") == 0


def test_l11_ctrl_c_while_a_batch_is_flushed_leaves_no_temp_file(shoot, monkeypatch):
    """The flush threads hold their temp files: 0.14.0 could not remove those, and left them."""
    for index in range(20):
        put(shoot, f"many_{index:02}.NEF", b"%d" % index * 500)
    count, lock = [], threading.Lock()

    def slow(tmp):
        with lock:
            count.append(tmp)
            first = len(count) == 1
        with open(sb._io(tmp), "r+b") as handle:
            if first:
                pressed()
                return
            time.sleep(0.4)
            os.fsync(handle.fileno())
    with monkeypatch.context() as patch:
        patch.setattr(sb, "_flush_temp", slow)
        assert run(shoot) == 130
    assert count and temps(shoot) == []
    assert run(shoot) == 0


@pytest.mark.parametrize("seconds", [0.6, None])
def test_l11_a_temp_file_a_scanner_holds(shoot, monkeypatch, seconds):
    """Held for a moment by another program at that very time: waited for; else named."""
    held, lock = [], threading.Lock()

    def flush(tmp):
        with lock:
            if not held:
                held.append(Held(tmp, seconds=seconds))
                pressed()
    with monkeypatch.context() as patch:
        patch.setattr(sb, "_flush_temp", flush)
        assert run(shoot) == 130
    held[0].close()
    assert len(temps(shoot)) == (0 if seconds else 1)
    assert ("TEMP FILE LEFT " in log(shoot)) == (seconds is None)
    assert run(shoot) == 0 and temps(shoot) == []


def test_l11_ctrl_c_pressed_again_and_again(shoot, monkeypatch):
    """The temp files go and the rows are written however often it is pressed."""
    for index in range(20):
        put(shoot, f"many_{index:02}.NEF", b"%d" % index * 500)
    real = sb._ctrl_c_after
    again = []

    def pressed_before():
        if len(again) < 3:
            again.append(True)
            pressed()
        return real()

    def flush(tmp):
        monkeypatch.setattr(sb, "_ctrl_c_after", pressed_before)
        pressed()
    with monkeypatch.context() as patch:
        patch.setattr(sb, "_flush_temp", flush)
        assert run(shoot) == 130
    assert len(again) == 3 and temps(shoot) == []


def test_l11_ctrl_c_that_python_loses_behind_its_own_error(shoot, monkeypatch):
    """Pressed while the flush pool starts a thread, it came as RuntimeError: a traceback."""
    class Pool(sb.ThreadPoolExecutor):
        def map(self, *_args, **_kwargs):
            try:
                raise KeyboardInterrupt
            except KeyboardInterrupt:
                raise RuntimeError("release unlocked lock")
    with monkeypatch.context() as patch:
        patch.setattr(sb, "ThreadPoolExecutor", Pool)
        assert run(shoot) == 130
    assert temps(shoot) == [] and run(shoot) == 0


# ---- L12 to L14: a hard stop ----------------------------------------------------------------------
def test_l12_a_hard_stop_after_the_old_copy_left(shoot):
    """The same as before: the next run copies it again, and the old one is in versions."""
    assert run(shoot) == 0
    put(shoot, PHOTO, NEW, 2)
    hook = ("real = sb._move_file_to_versions\n"
            "sb._move_file_to_versions = lambda *args: (real(*args), END())")
    assert child(shoot, hook, *argv(shoot, "--update-changed")).returncode == 9
    assert not at(shoot).exists() and set_aside(shoot) == {PHOTO: [OLD]}
    assert run(shoot) == 0                                  # new again: no question of a change
    assert at(shoot).read_bytes() == NEW and has_row(shoot) and temps(shoot) == []


def test_l12_a_hard_stop_with_0_days_leaves_one_of_the_two(shoot, monkeypatch):
    """0 days: the old copy is replaced in one step, never deleted before."""
    assert run(shoot) == 0
    put(shoot, PHOTO, NEW, 2)
    hook = ("import builtins\nbuiltins.input = iter(['1', 'y']).__next__\n"
            "builtins.input = (lambda answers: lambda prompt='': next(answers))(iter(['1', 'y']))\n"
            "for name in ('rename', 'replace'):\n"
            "    def ended(src, dst, *args, real=getattr(os, name)):\n"
            f"        if str(dst).endswith({PHOTO!r}) and str(src).endswith('.pbtmp'):\n"
            "            END()\n"
            "        return real(src, dst, *args)\n"
            "    setattr(os, name, ended)")
    done = child(shoot, hook, *argv(shoot, "--update-changed", "--versions-keep-days", "0",
                                    yes=False))
    assert done.returncode == 9, done.stderr
    assert at(shoot).read_bytes() == OLD


def test_l13_a_hard_stop_before_the_rows_are_written(shoot):
    """The files have their names and no rows: the next run records them."""
    hook = "sb._Catalog.commit = lambda self, real=sb._Catalog.commit: (" \
           "END() if self.conn.execute('SELECT count(*) FROM files').fetchone()[0] else real(self))"
    assert child(shoot, hook, *argv(shoot)).returncode == 9
    assert at(shoot).read_bytes() == OLD and rows(shoot) == {}
    assert run(shoot) == 0
    assert has_row(shoot) and has_row(shoot, TWIN)


def test_l14_a_catalog_that_cannot_be_written(shoot, way, monkeypatch, capsys):
    def broken(self, planned, *args, **kwargs):
        raise sqlite3.OperationalError("disk I/O error (test)")
    with monkeypatch.context() as patch:
        patch.setattr(sb._Catalog, "upsert", broken)
        assert run(shoot) == 1
    assert "have no row" in capsys.readouterr().out
    assert run(shoot) == 0 and has_row(shoot)


# ---- L15: a file copied as it is where a JXL was, or should be -------------------------------------
@pytest.mark.parametrize("has", ["a copy", "a JXL", "both"])
@pytest.mark.parametrize("stop", range(1, 9))
def test_l15_ctrl_c_in_copy_as_is(bk, monkeypatch, has, stop):
    """Ctrl+C at each change of --no-convert's copy of a changed TIFF: file and row together."""
    write_tiff(bk, TIFF, 1)
    if has in ("a copy", "both"):
        assert run_tiff(bk, "jxl", "--no-convert") == 0
    if has in ("a JXL", "both"):
        real_retire = sb._retire_replaced
        with monkeypatch.context() as patch:            # the copy stays beside its JXL
            if has == "both":
                patch.setattr(sb, "_retire_replaced", lambda *_args: "originals")
            assert run_tiff(bk, "jxl") == 0
        assert real_retire is sb._retire_replaced
    write_tiff(bk, TIFF, 2)
    changes = []

    def counted(real):
        def call(*args, **kwargs):
            result = real(*args, **kwargs)
            if any(TIFF in str(item) for item in args):
                changes.append(real.__name__)
                if len(changes) == stop:
                    pressed()
            return result
        return call
    with monkeypatch.context() as patch:
        for name in ("rename", "replace"):
            patch.setattr(os, name, counted(getattr(os, name)))
        for name in ("upsert", "delete"):
            real = getattr(sb._Catalog, name)

            def method(self, *args, real=real, **kwargs):
                result = real(self, *args, **kwargs)
                changes.append(real.__name__)
                if len(changes) == stop:
                    pressed()
                return result
            patch.setattr(sb._Catalog, name, method)
        code = run_tiff(bk, "jxl", "--no-convert", "--update-changed")
    if len(changes) < stop:
        pytest.skip("fewer changes than that")
    assert code == 130
    held = {key.rsplit("/", 1)[-1] for key in _tiff_keys(bk)}
    for name in (TIFF, TIFF + ".jxl"):
        assert (bk.dest / rel_of(name)).exists() == (name in held), (name, changes)
    assert not list(bk.dest.rglob("*" + sb.TEMP_SUFFIX))
    assert run_tiff(bk, "jxl", "--no-convert", "--update-changed") == 0
    assert (bk.dest / rel_of(TIFF)).read_bytes() == tiff_data(TIFF, 2)


def _tiff_keys(bk_):
    import contextlib
    with contextlib.closing(sqlite3.connect(
            bk_.dest / sb.CATALOG_FOLDER / "catalog.sqlite")) as conn:
        return [rel.replace("\\", "/") for rel, in conn.execute("SELECT rel FROM files")
                if TIFF in rel]


@pytest.mark.parametrize("days", ["kept", "0 days"])
def test_l15_copy_as_is_whose_last_rename_fails(bk, monkeypatch, days):
    """The old copy and its row are back, and nothing is in a store."""
    write_tiff(bk, TIFF, 1)
    assert run_tiff(bk, "jxl", "--no-convert") == 0
    before = _all_rows(bk)
    write_tiff(bk, TIFF, 2)
    extra = ["--no-convert", "--update-changed"]
    if days == "0 days":
        extra += ["--originals-keep-days", "0"]
        monkeypatch.setattr(sb, "_typed_confirmation", lambda *_args: True)
        real_parse = sb.argparse.ArgumentParser.parse_args

        def not_yes(self, *args, **kwargs):
            parsed = real_parse(self, *args, **kwargs)
            parsed.yes = False
            return parsed
        monkeypatch.setattr(sb.argparse.ArgumentParser, "parse_args", not_yes)
        answering(monkeypatch, "y")
    with monkeypatch.context() as patch:
        refuse_the_last_rename(patch, TIFF)
        assert run_tiff(bk, "jxl", *extra) == 1
    assert (bk.dest / rel_of(TIFF)).read_bytes() == tiff_data(TIFF, 1)
    assert _all_rows(bk) == before
    for store in ("versions", sb.ORIGINALS_FOLDER):
        folder = bk.dest / sb.CATALOG_FOLDER / store
        assert not folder.exists() or not [path for path in folder.rglob("*") if path.is_file()]


def _all_rows(bk_):
    import contextlib
    with contextlib.closing(sqlite3.connect(
            bk_.dest / sb.CATALOG_FOLDER / "catalog.sqlite")) as conn:
        return {table: sorted(conn.execute(f"SELECT * FROM {table}").fetchall(), key=repr)
                for table in ("files", "converted", "originals")}


# ---- L16 to L18 ----------------------------------------------------------------------------------
def test_l16_two_runs_at_once(shoot, way, monkeypatch):
    """The second one finishes while the first waits at its question: the first replaces nothing."""
    def second_run(_prompt):
        assert child(shoot, "", *argv(shoot)).returncode == 0
        put(shoot, PHOTO, NEW, 2)
    answering(monkeypatch, "y", before=second_run)
    assert run(shoot, yes=False) == 1
    assert at(shoot).read_bytes() == OLD and "a file appeared at its place" in log(shoot)
    assert run(shoot, "--update-changed") == 0
    assert at(shoot).read_bytes() == NEW and set_aside(shoot) == {PHOTO: [OLD]}


def mirror(env, *extra, yes=True):
    return mir.main(["--source", str(env.src / "2025"), "--dest", str(env.dest), "--base",
                     str(env.src), "--unexported", "copy", "--export-formats", "all",
                     "--allow-mass-delete", *(("--yes",) if yes else ()), *extra])


@pytest.mark.parametrize("fails", ["held", "rename"])
@pytest.mark.parametrize("which", ["trash", "0 days", "not ours"])
def test_l17_the_mirror_puts_the_old_copy_back(shoot, monkeypatch, which, fails, capsys):
    assert mirror(shoot) == 0
    old = OLD
    if which == "not ours":
        old = STRANGER
        put(shoot, PHOTO, STRANGER, 5, shoot.dest)
    before = rows(shoot)
    put(shoot, PHOTO, NEW, 2)
    extra = ["--versions-keep-days", "0"] if which == "0 days" else []
    if which == "0 days":
        answering(monkeypatch, "1", "y")
    with monkeypatch.context() as patch:
        if fails == "held":
            held = hold_the_temp(patch)
        else:
            refuse_the_last_rename(patch)
        capsys.readouterr()
        assert mirror(shoot, *extra, yes=which != "0 days") == 1
        if fails == "held":
            held[0].close()
    out = capsys.readouterr().out
    assert at(shoot).read_bytes() == old and rows(shoot) == before
    assert set_aside(shoot) == {} and set_aside(shoot, mir.MIRROR_TRASH_VERSIONS_FOLDER) == {}
    box = out[out.rindex("MIRROR "):] if "MIRROR " in out else out
    assert "old copy to the trash" not in box and "old copy deleted" not in box
    if which == "0 days":
        answering(monkeypatch, "1", "y")
    assert mirror(shoot, *extra, yes=which != "0 days") == 0
    assert at(shoot).read_bytes() == NEW
    kept = set_aside(shoot, mir.MIRROR_TRASH_VERSIONS_FOLDER if which == "trash" else "versions")
    assert kept == ({} if which == "0 days" else {PHOTO: [old]})


@pytest.fixture
def capture_one(tmp_path, monkeypatch):
    data = tmp_path / "local"
    path = make_tree(data, {"CaptureOne/Styles50/伊豆沼 [1] %d.costyle": OLD}) \
        / "CaptureOne/Styles50/伊豆沼 [1] %d.costyle"
    os.utime(path, ns=(WHEN, WHEN))
    monkeypatch.setenv("PHOTOBACKUP_C1_LOCALAPPDATA", str(data))
    monkeypatch.setattr(c1, "_captureone_running", lambda: False)
    dest = tmp_path / "dest"

    def backup(*extra):
        return c1.main(["--dest", str(dest), "--yes", *extra])
    stored = lambda: next((dest / c1.BACKUP_SUBFOLDER).rglob("*.costyle"))  # noqa: E731
    return path, backup, stored, dest


@pytest.mark.parametrize("fails", ["held", "rename"])
def test_l17_capture_one_puts_the_old_copy_back(capture_one, monkeypatch, fails, capsys):
    path, backup, stored, dest = capture_one
    assert backup() == 0
    path.write_bytes(NEW)
    with monkeypatch.context() as patch:
        if fails == "held":
            held = hold_the_temp(patch, path.name)
        else:
            refuse_the_last_rename(patch, path.name)
        capsys.readouterr()
        assert backup() == 1
        if fails == "held":
            held[0].close()
    assert stored().read_bytes() == OLD
    assert "old copies kept in versions 0, failed 1" in capsys.readouterr().out
    assert backup() == 0 and c1.main(["--verify", str(dest)]) == 0
    assert "old copies kept in versions 1" in capsys.readouterr().out


def test_l17_capture_one_never_replaces_a_file_that_appears(capture_one, monkeypatch):
    path, _backup, _stored, dest = capture_one
    target = dest / c1.BACKUP_SUBFOLDER

    def appears(_prompt):
        folder = target / "UserData" / "Styles50"
        folder.mkdir(parents=True)
        (folder / path.name).write_bytes(STRANGER)
    answering(monkeypatch, "y", before=appears)
    assert c1.main(["--dest", str(dest)]) == 1
    assert next(target.rglob("*.costyle")).read_bytes() == STRANGER


def test_l17_a_restore_waits_for_a_held_file_and_replaces_nothing(shoot, monkeypatch):
    assert run(shoot) == 0
    held = hold_the_temp(monkeypatch, seconds=0.6)
    code, _said = restore(shoot)
    assert held and code == 0 and restored(shoot) == OLD
    path = shoot.out / shoot.rel / PHOTO
    path.write_bytes(STRANGER)
    code, _said = restore(shoot, fresh=False)
    assert code == 1 and path.read_bytes() == STRANGER


def moved(env, name="DSC_0777.NEF"):
    """The photo's shoot renamed on the source."""
    new_rel = env.rel + "_renamed"
    os.rename(env.src / env.rel, env.src / new_rel)
    return new_rel


def test_l18_a_photo_moved_and_saved_while_it_is_read_is_copied(shoot, monkeypatch):
    """0.14.0 put the new date on the old bytes, exit 0, and said "up to date" from then on."""
    assert run(shoot) == 0
    new_rel = moved(shoot)
    source = shoot.src / new_rel / PHOTO
    real = sb._sha256_file

    def then_saved(path, *args, **kwargs):
        digest = real(path, *args, **kwargs)
        if os.path.normcase(str(path)) == os.path.normcase(str(source)) and date_of(source) == 0:
            source.write_bytes(SAME_SIZE)
            os.utime(source, ns=(WHEN + HOUR, WHEN + HOUR))
        return digest
    monkeypatch.setattr(sb, "_sha256_file", then_saved)
    assert run(shoot) == 0
    text = log(shoot)
    assert "MOVE REJECTED " in text and "MOVE 2025" in text         # its twin moved
    assert (shoot.dest / new_rel / PHOTO).read_bytes() == SAME_SIZE
    assert rows(shoot)[f"{new_rel}/{PHOTO}"][2] == real(str(source))


def test_l18_a_read_only_photo_moves_with_its_date(shoot):
    """Windows refuses a new date for a read-only file: 0.14.0 said ERROR MOVE, exit 1."""
    os.chmod(shoot.src / shoot.rel / PHOTO, 0o444)
    assert run(shoot) == 0
    new_rel = moved(shoot)
    assert run(shoot) == 0
    path = shoot.dest / new_rel / PHOTO
    assert path.read_bytes() == OLD and date_of(path) == 0 and "ERROR" not in log(shoot)
    assert not os.stat(path).st_mode & 0o200
    os.chmod(shoot.src / new_rel / PHOTO, 0o666)


@pytest.mark.parametrize("moment", ["rename", "upsert"])
def test_l18_ctrl_c_in_a_move(shoot, monkeypatch, moment):
    assert run(shoot) == 0
    new_rel = moved(shoot)
    done = []

    def once(real):
        def call(*args, **kwargs):
            result = real(*args, **kwargs)
            if not done and any("_renamed" in str(item) for item in args):
                done.append(True)
                pressed()
            return result
        return call
    with monkeypatch.context() as patch:
        if moment == "rename":
            patch.setattr(os, "rename", once(os.rename))
        else:
            patch.setattr(sb._Catalog, "upsert", once(sb._Catalog.upsert))
        assert run(shoot) == 130
    assert done
    held = rows(shoot)
    for rel in (shoot.rel, new_rel):
        for name in (PHOTO, TWIN):
            assert (shoot.dest / rel / name).exists() == (f"{rel}/{name}" in held)


@pytest.mark.parametrize("what", ["a move", "an orphan"])
@pytest.mark.parametrize("moment", ["rename", "delete", "commit"])
def test_l18_ctrl_c_writes_the_rows_of_what_has_moved(shoot, monkeypatch, what, moment):
    """The file and its row went together, but the row was not written: found by stopping the
    run before each of its changes."""
    assert run(shoot) == 0
    if what == "a move":
        moved(shoot)
    else:
        os.remove(shoot.src / shoot.rel / PHOTO)
    started, done = [], []

    def once(real):
        def call(*args, **kwargs):
            if started and not done:
                done.append(True)
                pressed()
            return real(*args, **kwargs)
        return call
    with monkeypatch.context() as patch:
        name = "_apply_moves" if what == "a move" else "_move_orphans"
        real_step = getattr(sb, name)
        patch.setattr(sb, name, lambda *args: started.append(True) or real_step(*args))
        if moment == "rename":
            patch.setattr(sb, "_rename_no_clobber", once(sb._rename_no_clobber))
        else:
            patch.setattr(sb._Catalog, moment, once(getattr(sb._Catalog, moment)))
        assert run(shoot, *(("--move-orphans",) if what == "an orphan" else ())) == 130
    assert done
    on_disk = {str(path.relative_to(shoot.dest)).replace("\\", "/")
               for path in (shoot.dest / "2025").rglob("*") if path.is_file()}
    assert set(rows(shoot)) == on_disk


# ---- "cannot be asked" (P5, A24; minor 6 of the repo check) ------------------------------------------
def denied(patch, name):
    """The backup's file `name` gives no answer: not to os.stat, and its folder's listing
    lacks it."""
    real_stat, real_list = os.stat, sb._list_dest_folder

    def stat(path, *args, **kwargs):
        if os.path.basename(str(path)) == name and "SRC" not in str(path):
            raise PermissionError(13, "access is denied (test)")
        return real_stat(path, *args, **kwargs)

    def listed(folder):
        found = real_list(folder)
        if found:
            found.pop(name, None)
        return found
    patch.setattr(os, "stat", stat)
    real_exists = os.path.exists
    patch.setattr(os.path, "exists", lambda path: (
        False if os.path.basename(str(path)) == name and "SRC" not in str(path)
        else real_exists(path)))
    patch.setattr(sb, "_list_dest_folder", listed)


@pytest.mark.parametrize("extra", [(), ("--update-changed",)])
def test_p05_a_place_that_cannot_be_asked_is_left_alone(shoot, way, monkeypatch, extra, capsys):
    """0.14.0 took it for new, and replaced what was there without a version."""
    assert run(shoot) == 0
    put(shoot, PHOTO, STRANGER, 5, shoot.dest)
    before = rows(shoot)
    with monkeypatch.context() as patch:
        denied(patch, PHOTO)
        capsys.readouterr()
        assert run(shoot, *extra) == 1
    out = capsys.readouterr().out
    assert at(shoot).read_bytes() == STRANGER and rows(shoot) == before
    assert "could not be looked at in the backup: left as they are" in out and "NOT BACKED UP: 1 " in out
    assert "NOT LOOKED AT " in log(shoot) and "SKIP CHANGED" not in log(shoot)


def test_p05_in_the_mirror(shoot, monkeypatch):
    assert mirror(shoot) == 0
    with monkeypatch.context() as patch:
        denied(patch, PHOTO)
        assert mirror(shoot) == 1
    assert at(shoot).read_bytes() == OLD


def test_p05_in_capture_ones_backup(capture_one, monkeypatch, capsys):
    path, backup, stored, _dest = capture_one
    assert backup() == 0
    stored().write_bytes(STRANGER)
    with monkeypatch.context() as patch:
        real_stat, real_list = os.stat, sb._list_dest_folder

        def stat(where, *args, **kwargs):
            if c1.BACKUP_SUBFOLDER in str(where) and str(where).endswith(path.name):
                raise PermissionError(13, "access is denied (test)")
            return real_stat(where, *args, **kwargs)
        patch.setattr(os, "stat", stat)
        patch.setattr(sb, "_list_dest_folder",
                      lambda folder: {key: value for key, value in (real_list(folder) or {}).items()
                                      if key != path.name})
        assert backup() == 1
    assert stored().read_bytes() == STRANGER and "NOT LOOKED AT" in capsys.readouterr().out


@pytest.mark.parametrize("state", ["denied", "gone", "held"])
def test_minor6_an_orphan_that_cannot_be_asked_keeps_its_row(shoot, monkeypatch, state):
    assert run(shoot) == 0
    os.remove(shoot.src / shoot.rel / PHOTO)
    held = None
    with monkeypatch.context() as patch:
        if state == "denied":
            denied(patch, PHOTO)
        elif state == "gone":
            shutil.rmtree(shoot.dest / "2025")          # with its folder: proven all the same
            put(shoot, TWIN, b"the twin " * 300, 0, shoot.dest)
            patch.setattr(sb, "_RENAME_TRIES_S", 0.05, raising=False)
        else:
            held = Held(at(shoot), share=SHARE_READ)
        code = run(shoot, "--move-orphans")
    if held is not None:
        held.close()
    if state == "gone":
        assert code == 0 and not has_row(shoot) and "ORPHAN (missing)" in log(shoot)
        return
    assert code == 1 and has_row(shoot) and at(shoot).read_bytes() == OLD
    assert "ERROR ORPHAN " in log(shoot)
    assert run(shoot, "--move-orphans") == 0
    assert not has_row(shoot) and set_aside(shoot, "orphans") == {PHOTO: [OLD]}
