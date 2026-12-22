"""v0.14.1-rc3: what the check of round PB-3b found (_AI_tools/photo-backup/261223_PB3b_fix_report.md).
The rule: the SHA-256 and the copied_at of a row say what was READ; no path clears, replaces or
renews them unless the bytes were read, or copied, in that run. B = the blocker, N = the notes, V = a
moved row, R = a row of another version, C = the copy before "the same bytes", W = the work disk, M = the
mirror's names."""
import collections
import csv
import ctypes
import os
import struct
import time
from ctypes import wintypes

import pytest

import captureone_backup as c1
import selective_backup as sb

from conftest import row_count
from pb3a_kit import (HOUR, PHOTO, SHARE_READ, SIDECAR, TWIN, Held, argv, at, child, date_of,
                      has_row, log, put, restore, restored, rows, run, set_aside, shoot)  # noqa: F401
from test_pb2a import (CONTENT, GROUP2, JPEG, PHOTO as TIFF, bk, calls_of, group_rels, rel_of,
                       restore as restore_tiff, run as run_tiff, write as write_tiff)  # noqa: F401
from test_pb3a_land import mirror
from test_pb3a_plain import sql
from test_pb3b_moved import moved  # noqa: F401
from test_pb3b_quiet import (BESIDE, EDITED, OLD, OTHER, TOUCHED, catalog_bytes, edit, notes, read,  # noqa: F401
                             src, tiff_quiet, touch)
from test_pb3b_small import capture  # noqa: F401

THIRD = b"Photo One " * 300
TWICE = "kept twice, as JXL and as it is: two versions"
STALE = "like the source, their record of another date, not read yet"
WHOLE = "rel, size, mtime_ns, sha256, copied_at, verified_at"


def row_of(env, name=PHOTO):
    return dict(zip(WHOLE.split(", ")[1:], rows(env, WHOLE)[f"{env.rel}/{name}"]))


def sha(path):
    return sb._sha256_file(path)


def kept(env):
    """Every old copy in versions\\ (two runs of one second share a folder: "name (2)")."""
    return sorted(data for datas in set_aside(env).values() for data in datas)


def carried_in(path, hours):
    """As a Windows copy leaves it: a change time of `hours` ago."""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = wintypes.HANDLE
    k.SetFileInformationByHandle.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    handle = k.CreateFileW(ctypes.c_wchar_p(sb._io(str(path))), 0x100 | 0x80, 7, None, 3, 0x02000000, None)
    when = int((time.time() - hours * 3600) * 1e7) + sb._FILETIME_1970
    try:
        basic = ctypes.create_string_buffer(struct.pack("<qqqqI4x", 0, 0, 0, when, 0), 40)
        assert k.SetFileInformationByHandle(wintypes.HANDLE(handle), 0, basic, 40)
    finally:
        k.CloseHandle(wintypes.HANDLE(handle))
    assert sb._change_time(str(path)) == when


def older_rows(env, days=-3):
    """The copies were made some days ago."""
    sql(env, "UPDATE files SET copied_at = strftime('%Y-%m-%dT%H:%M:%S', copied_at, ?)", f"{days} days")


# ---- B1: a date some microseconds beside clears nothing -------------------------------------------------
def test_b1_an_edit_past_the_limit_is_read_by_the_next_runs(shoot, read, capsys):
    """rc2: the row lost its SHA-256 in the run that said "the next runs read them"."""
    assert run(shoot) == 0
    names = (PHOTO, TWIN)
    before = {name: row_of(shoot, name) for name in names}
    for name in names:
        edit(src(shoot, name), src(shoot, name).read_bytes().upper())
    capsys.readouterr()
    assert run(shoot, "--changed", "replace", "--check-gb", "1e-9") == 0 and len(read) == 1
    assert row_count(capsys.readouterr().out, TOUCHED) == "1"
    left = next(name for name in names if name not in read)
    assert row_of(shoot, left) == before[left]
    assert run(shoot, "--changed", "replace", "--check-gb", "1e-9") == 0 and len(read) == 2
    assert all(at(shoot, name).read_bytes() == src(shoot, name).read_bytes() for name in names)
    code, said = restore(shoot)
    assert code == 0 and set(said.values()) == {"RESTORED"}


@pytest.mark.parametrize("beside", [BESIDE, -BESIDE, 10 ** 9])
def test_b1_an_edit_that_cannot_be_read_today(shoot, beside):
    assert run(shoot) == 0
    before = row_of(shoot)
    edit(src(shoot), EDITED, beside)
    with Held(src(shoot), share=0):
        assert run(shoot, "--changed", "replace") == 1 and "NOT READ " in log(shoot)
    assert row_of(shoot) == before
    assert run(shoot) == 1 and run(shoot, "--changed", "replace") == 0
    assert at(shoot).read_bytes() == EDITED


def test_b1_the_same_bytes_beside_and_then_an_edit(shoot, read):
    assert run(shoot) == 0
    before = row_of(shoot)
    edit(src(shoot), OLD)
    assert run(shoot) == 0 and row_of(shoot) == before
    held = catalog_bytes(shoot)
    read.clear()
    assert run(shoot) == 0 and read == [] and catalog_bytes(shoot) == held
    edit(src(shoot), EDITED)
    assert run(shoot) == 1


def test_b1_a_date_that_moves_a_little_each_run_never_drifts(shoot):
    """Each step is under the 2 s: the row and the copy keep their date until the source is more
    than 2 s away; then all three have the source's, by the bytes."""
    assert run(shoot) == 0
    start, first = os.stat(src(shoot)).st_mtime_ns, row_of(shoot)
    for step in (1, 2):
        os.utime(src(shoot), ns=(0, start + step * 900_000_000))
        assert run(shoot) == 0 and row_of(shoot) == first
    os.utime(src(shoot), ns=(0, start + 3 * 900_000_000))
    assert run(shoot) == 0
    now = row_of(shoot)
    assert now["mtime_ns"] == os.stat(at(shoot)).st_mtime_ns == start + 3 * 900_000_000
    assert now["sha256"] == first["sha256"] and now["copied_at"] == first["copied_at"]
    assert set_aside(shoot) == {} and run(shoot) == 0


def test_b1_two_edits_under_two_seconds(shoot):
    assert run(shoot) == 0
    edit(src(shoot), EDITED, -900_000_000)
    assert run(shoot, "--changed", "replace", "--check-gb", "1e-9") == 0
    edit(src(shoot), THIRD, -900_000_000)
    assert run(shoot) == 1 and run(shoot, "--changed", "replace") == 0
    assert at(shoot).read_bytes() == THIRD and kept(shoot) == sorted([OLD, EDITED])


@pytest.mark.parametrize("beside, renewed", [(BESIDE, False), (-5 * 10 ** 9, True)])
def test_b1_a_row_without_a_hash(shoot, beside, renewed):
    """Nothing recorded: a date under 2 s apart leaves it alone, another one is adopted as ever."""
    assert run(shoot) == 0
    older_rows(shoot)
    sql(shoot, "UPDATE files SET sha256 = NULL")
    before = row_of(shoot)
    for path in (src(shoot), at(shoot)):
        os.utime(path, ns=(0, os.stat(path).st_mtime_ns - beside))
    assert run(shoot) == 0
    now = row_of(shoot)
    assert now["sha256"] is None and (now["copied_at"] > before["copied_at"]) == renewed
    assert (now["mtime_ns"] != before["mtime_ns"]) == renewed


@pytest.mark.parametrize("how", ["no convert", "JP-25"])
def test_b1_a_tiff_that_is_there_as_it_is(bk, monkeypatch, how):
    """The other two callers of adopt: _adopt_rows for a TIFF kept as TIFF, _copy_as_is."""
    extra = ("--no-convert",) if how == "no convert" else ()
    paths = [write_tiff(bk, name, 1) for name in (TIFF, GROUP2)]
    if how == "JP-25":
        monkeypatch.setenv("FAKE_JXLPHOTO_LEFT_OUT", "tif")
        for path in paths:
            stamp = path.stat().st_mtime_ns
            path.write_bytes(path.read_bytes() + b" LEFTOUT=picture:photoshop-layers ")
            os.utime(path, ns=(stamp, stamp))
    assert run_tiff(bk, "jxl", *extra) == 0
    assert all((bk.dest / path.relative_to(bk.src)).exists() for path in paths)
    before = {rel: row[2] for rel, row in rows(bk).items()}
    for path in paths:
        edit(path, path.read_bytes()[:-1] + b"!")
    assert run_tiff(bk, "jxl", *extra, "--changed", "replace", "--check-gb", "1e-9") == 0
    same = [rel for rel, row in rows(bk).items() if row[2] == before.get(rel)]
    assert all(row[2] for row in rows(bk).values()) and len(same) >= 1
    assert run_tiff(bk, "jxl", *extra, "--changed", "replace", "--check-gb", "0") == 0
    assert all((bk.dest / path.relative_to(bk.src)).read_bytes() == path.read_bytes() for path in paths)


# ---- N: the note of the recorded bytes stays ----------------------------------------------------------
@pytest.fixture
def seen_edit(shoot):
    """An edit carried in by a Windows copy (its change time is older than the backup's copy), found."""
    assert run(shoot) == 0
    edit(src(shoot), EDITED)
    carried_in(src(shoot), 100)
    assert run(shoot) == 1
    return shoot


@pytest.mark.parametrize("why", ["held", "stopped", "Ctrl+C"])
def test_n1_a_yes_whose_copy_fails(seen_edit, monkeypatch, why):
    """rc2: the notes went before the copy, and the next run took the edit for untouched, exit 0."""
    env = seen_edit
    recorded = row_of(env)["sha256"]
    if why == "held":
        with Held(at(env), share=SHARE_READ):
            assert run(env, "--changed", "replace") == 1
    elif why == "stopped":
        hook = "sb._land_temp = lambda *a, **k: END()"
        assert child(env, hook, *argv(env, "--changed", "replace")).returncode == 9
    else:
        with monkeypatch.context() as patch:
            patch.setattr(sb, "_copy_all", lambda *a, **k: (0, 0, 0, True))
            assert run(env, "--changed", "replace") == 130
    assert at(env).read_bytes() == OLD
    assert recorded in notes(env)[PHOTO.casefold()] and sha(src(env)) not in notes(env)[PHOTO.casefold()]
    assert run(env) == 1 and run(env, "--changed", "replace") == 0 and at(env).read_bytes() == EDITED


@pytest.mark.parametrize("first_note", [True, False])
def test_n2_a_photo_that_waits_through_two_edits(shoot, first_note):
    """rc2: the second edit's note pushed the recorded one out; a third version with an old change time
    was then "nothing wrote to it". Also when the backup never had a note (made by 0.14.0)."""
    assert run(shoot) == 0
    if not first_note:
        sql(shoot, "DELETE FROM source_seen")
    for data in (EDITED, THIRD):
        edit(src(shoot), data)
        assert run(shoot) == 1
    edit(src(shoot), OTHER)
    carried_in(src(shoot), 100)
    assert run(shoot) == 1 and run(shoot, "--changed", "replace") == 0
    assert at(shoot).read_bytes() == OTHER


@pytest.mark.parametrize("kind", ["plain", "jxl"])
def test_n_cut_after_the_row_and_before_its_note(shoot, bk, kind):
    """Found by the random sequences: the edit was copied, the run was killed before it noted the change
    time, and a next version was carried in with an old one: the young copied_at vouched for it."""
    env, name = (shoot, PHOTO) if kind == "plain" else (bk, TIFF)
    go = (lambda *a: run(env, *a)) if kind == "plain" else (lambda *a: run_tiff(bk, "jxl", *a))
    path = src(shoot) if kind == "plain" else write_tiff(bk, TIFF, 1)
    assert go() == 0
    edit(path, path.read_bytes().swapcase())
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sb, "_notes_of_copies", lambda *a, **k: {})
        assert go("--changed", "replace") == 0
    assert notes(env)[name.casefold()][:2] == [0, sha(path)]
    edit(path, b"!" * path.stat().st_size)
    carried_in(path, 100)
    assert go() == 1


def test_n_a_cut_first_backup_is_not_read_again(shoot, read):
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sb, "_notes_of_copies", lambda *a, **k: {})
        assert run(shoot) == 0
    older_rows(shoot, +3)
    assert notes(shoot) == {} and run(shoot) == 0 and read == [] and len(notes(shoot)) == 3


def test_n_which_notes_are_kept(shoot):
    assert run(shoot) == 0
    catalog = sb._Catalog(str(shoot.dest), create=True)

    def after(*added):
        catalog.forget_notes("k")
        for note in added:
            catalog.note_source("k", *note)
        return catalog.source_notes()["k"]
    try:
        assert after((1, "R", "R"), (2, "a", "R"), (3, "b", "R")) == ((3, "b"), (1, "R"))
        assert after((1, "R", "R"), (2, "a", "R"), (2, "b", "R")) == ((2, "b"), (1, "R"))
        assert after((1, "R", "R"), (1, "a", "R")) == ((1, "a"), (0, "R"))
        assert after((2, "a", "R"), (3, "b", "R")) == ((3, "b"), (0, "R"))
        assert after((2, "a", "R"), (3, "R", "R")) == ((3, "R"), (2, "a"))
        assert after((1, "R", "R"), (2, "R", "R"), (3, "a", "R")) == ((3, "a"), (2, "R"))   # two disks
        assert after((1, "R", "R"), (2, "a", "R"), (3, "R", "R")) == ((3, "R"), (1, "R"))
        assert after((1, "R", "R"), (2, "a", "a")) == ((2, "a"), (1, "R"))                 # copied
        changes = catalog.conn.total_changes
        catalog.note_source("k", 2, "a", "a")
        assert catalog.conn.total_changes == changes
        after((1, "R", "R"), (2, "a", "R"))
        catalog.forget_notes("k", "R")
        assert catalog.source_notes()["k"] == ((1, "R"),)
        after((2, "a", "a"))
        catalog.forget_notes("k", "R")
        assert catalog.source_notes()["k"] == ((0, "R"),)
    finally:
        catalog.close()


def test_n_a_verify_keeps_it_too(shoot, read):
    assert run(shoot) == 0
    for data in (EDITED, THIRD):
        edit(src(shoot), data)
        assert run(shoot, "--verify", "full") == 1
    assert row_of(shoot)["sha256"] in notes(shoot)[PHOTO.casefold()]


# ---- V: the row of a moved file ----------------------------------------------------------------------
def test_v3_the_moved_row_keeps_when_it_was_copied(moved):
    """rc2: copied_at = now vouched for a source nobody read: edited more than 26 h before this run."""
    older_rows(moved)
    when = row_of(moved)["copied_at"]
    new = moved.src / moved.rel / "sub" / PHOTO
    edit(new, EDITED)
    carried_in(new, 30)
    assert run(moved) == 0 and not has_row(moved)
    assert row_of(moved, f"sub/{PHOTO}")["copied_at"] == when
    assert run(moved) == 1 and run(moved, "--changed", "replace") == 0
    assert moved.new.read_bytes() == EDITED


def test_v3_beside_a_jxl_of_its_own(moved):
    """The restore takes the version recorded last: there the row stays the young one, and a note
    says that the source is to be read."""
    key = f"{moved.rel}/sub/{PHOTO}".replace("/", "\\").casefold()
    older_rows(moved)
    when = row_of(moved)["copied_at"]
    real = sb._Catalog.converted_rows
    group = sb._Converted(key + ".jxl", key, key, 1, 1, "x", 0, 1, "t", "s")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sb._Catalog, "converted_rows", lambda self: {**real(self), group.key: group})
        assert run(moved) == 0 and not has_row(moved)
    assert row_of(moved, f"sub/{PHOTO}")["copied_at"] > when
    assert notes(moved)[PHOTO.casefold()][:2] == [0, sha(moved.new)]


# ---- R: a row of another version, its copy like the source ------------------------------------------------
def cut(env, data=EDITED, hours=5):
    """The source changed; the run that copied it was cut before the row."""
    assert run(env) == 0
    put(env, PHOTO, data, hours)
    hook = "sb._Catalog.upsert = lambda *a, **k: END()"
    assert child(env, hook, *argv(env, "--changed", "replace")).returncode == 9
    assert at(env).read_bytes() == data and row_of(env)["sha256"] != sha(at(env))


@pytest.mark.parametrize("data", [EDITED, EDITED + b"longer"])
def test_r1_the_row_gets_what_the_copy_holds(shoot, read, data):
    """rc2 cleared the SHA-256: such a photo was never compared again."""
    cut(shoot, data)
    assert run(shoot) == 0 and read == [PHOTO] and "ROW MENDED" in log(shoot)
    now = row_of(shoot)
    assert (now["sha256"], now["size"]) == (sha(src(shoot)), len(data))
    code, said = restore(shoot)
    assert code == 0 and set(said.values()) == {"RESTORED"}
    held = catalog_bytes(shoot)
    assert run(shoot) == 0 and read == [PHOTO] and catalog_bytes(shoot) == held
    edit(src(shoot), data.swapcase())
    assert run(shoot) == 1


@pytest.mark.parametrize("stop", [False, True])
def test_r2_and_its_source_was_edited_since(shoot, stop):
    """More than 26 h ago, the date kept: the young row must not vouch for it, stopped or not."""
    cut(shoot)
    older_rows(shoot)
    edit(src(shoot), THIRD)
    carried_in(src(shoot), 30)
    if stop:
        hook = "sb._write_notes = lambda *a, **k: END()"
        assert child(shoot, hook, *argv(shoot)).returncode == 9
        assert row_of(shoot)["sha256"] == sha(at(shoot))
    for _night in range(2):
        assert run(shoot) == 1 and at(shoot).read_bytes() == EDITED
    assert restore(shoot)[0] == 0 and restored(shoot) == EDITED
    assert run(shoot, "--changed", "replace") == 0 and at(shoot).read_bytes() == THIRD
    assert kept(shoot) == sorted([OLD, EDITED])


def test_r3_past_the_limit(shoot, read, capsys):
    """Both dates moved, for more than is read in one run: no row loses anything."""
    assert run(shoot) == 0
    before = {name: row_of(shoot, name) for name in (PHOTO, TWIN)}
    for name in (PHOTO, TWIN):
        for path in (src(shoot, name), at(shoot, name)):
            os.utime(path, ns=(0, os.stat(path).st_mtime_ns + HOUR))
    capsys.readouterr()
    assert run(shoot, "--dry-run", "--check-gb", "1e-9") == 0
    assert row_count(capsys.readouterr().out, STALE) == "1"
    read.clear()
    assert run(shoot, "--check-gb", "1e-9") == 0 and len(read) == 1
    out = capsys.readouterr().out
    assert row_count(out, STALE) == "1" and "NOT READ YET" in log(shoot)
    assert "Reading 1 files of the source (0.0 GB, with the backup's copies of 1 of them) that" in out
    assert "a restore can refuse them until then" in out
    left = next(name for name in (PHOTO, TWIN) if name not in read)
    assert row_of(shoot, left) == before[left] and restore(shoot)[0] == 0
    assert run(shoot, "--check-gb", "1e-9") == 0 and len(read) == 2
    assert all(row_of(shoot, name)["sha256"] == before[name]["sha256"]
               and date_of(at(shoot, name)) == 1 for name in before)
    assert run(shoot) == 0 and len(read) == 2


def test_r3_another_size_past_the_limit(shoot, read, capsys):
    """The one state in which a SHA-256 goes unread: the size proves that its bytes are not there."""
    cut(shoot, EDITED + b"longer")
    real = sb._choose_reading
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sb, "_choose_reading", lambda items, limit, first=(): real([], limit))
        capsys.readouterr()
        assert run(shoot) == 0
    assert row_count(capsys.readouterr().out, "recorded without a SHA-256") == "1"
    assert row_of(shoot)["sha256"] is None and restore(shoot)[0] == 0


@pytest.mark.parametrize("which", ["source", "copy"])
@pytest.mark.parametrize("data", [EDITED, EDITED + b"longer"])
def test_r4_one_of_the_two_cannot_be_read(shoot, which, data):
    cut(shoot, data)
    before = row_of(shoot)
    with Held(src(shoot) if which == "source" else at(shoot), share=0):
        assert run(shoot, "--changed", "replace") == 1
    assert row_of(shoot) == before and at(shoot).read_bytes() == data and set_aside(shoot) == {PHOTO: [OLD]}
    assert run(shoot) == 0 and row_of(shoot)["sha256"] == sha(at(shoot))


def test_r5_a_disk_without_change_times(shoot, monkeypatch):
    """Nothing can be noted there: the row stays as it is, and every run says it again."""
    cut(shoot)
    edit(src(shoot), THIRD)
    monkeypatch.setattr(sb, "_folder_times", lambda folder: {})
    before = row_of(shoot)
    for _night in range(2):
        assert run(shoot) == 1 and row_of(shoot) == before
    assert run(shoot, "--changed", "replace") == 0 and at(shoot).read_bytes() == THIRD


def test_r6_a_tiff_copied_as_it_is(bk):
    path = write_tiff(bk, TIFF, 1)
    assert run_tiff(bk, "jxl", "--no-convert") == 0
    sql(bk, "UPDATE files SET sha256 = 'an older version', mtime_ns = mtime_ns - ?", 9 * HOUR)
    assert run_tiff(bk, "jxl", "--no-convert") == 0
    assert rows(bk)[rel_of(TIFF)][1:] == (path.stat().st_mtime_ns, sha(path))
    tiff_quiet(bk)
    assert run_tiff(bk, "jxl", "--no-convert") == 1


def test_r7_a_row_of_another_version_is_read_even_when_one_file_fits():
    items = [(1, "date", 9, 10), (2, "time", 8, 10), (3, "row", 1, 10)]
    assert [item[0] for item in sb._choose_reading(items, 1e-9)] == [3]
    assert len(sb._choose_reading(items, 0)) == 3


@pytest.mark.parametrize("held", [False, True])
def test_r8_the_capture_one_backup(capture, held, capsys):
    """Its databases keep their size: cut before the row, the new file must come back."""
    styles, dest, argv_ = capture
    path = styles / "a [1] 50%.costyle"
    assert c1.main(argv_) == 0
    copy = next(item for item in dest.rglob("*") if item.name == path.name)
    stamp = path.stat().st_mtime_ns + 700
    for one in (path, copy):
        one.write_bytes(b"STYLE")
        os.utime(one, ns=(stamp, stamp))

    def row():
        catalog = sb._Catalog(str(dest / c1.BACKUP_SUBFOLDER), create=False, readonly=True)
        try:
            return catalog.all_rows()[0]
        finally:
            catalog.close()
    before = row()
    if held:
        with Held(copy, share=0):
            capsys.readouterr()
            assert c1.main(argv_) == 1 and row() == before
        assert "copied 0, old copies kept in versions 0, failed 1," in capsys.readouterr().out     # rc3: -1
    assert c1.main(argv_) == 0
    assert (row().sha256, row().mtime_ns) == (sha(copy), stamp)
    assert c1.main(["--verify", str(dest)]) == 0


# ---- C: the copy is read before "the same bytes" -------------------------------------------------------
@pytest.mark.parametrize("state", ["damaged", "of an edit whose row was never written"])
def test_c4_a_new_date_and_a_copy_with_other_bytes(shoot, state, read, capsys):
    """rc2: "the same bytes; the backup takes the date", exit 0; the restore refused the photo."""
    assert run(shoot) == 0
    there = OTHER if state == "damaged" else EDITED
    edit(at(shoot), there, 0)
    put(shoot, PHOTO, OLD, 20)
    capsys.readouterr()
    assert run(shoot) == 0
    assert row_count(capsys.readouterr().out, "damaged in the backup: copied again") == "1"
    assert at(shoot).read_bytes() == OLD and date_of(at(shoot)) == 20
    assert set_aside(shoot) == {PHOTO: [there]} and "NEW DATE" not in log(shoot)
    assert restore(shoot)[0] == 0 and restored(shoot) == OLD
    read.clear()
    assert run(shoot) == 0 and read == []


def test_c4_the_copy_cannot_be_read(shoot):
    assert run(shoot) == 0
    before = row_of(shoot)
    put(shoot, PHOTO, OLD, 20)
    with Held(at(shoot), share=0):
        assert run(shoot, "--changed", "replace") == 1 and "NOT LOOKED AT" in log(shoot)
    assert row_of(shoot) == before and date_of(at(shoot)) == 0
    assert run(shoot) == 0 and date_of(at(shoot)) == 20 and set_aside(shoot) == {}


def test_c4_past_the_limit_nothing_is_said(shoot, capsys):
    """The first is always read; the copy counts: two files do not fit where two sources would."""
    assert run(shoot) == 0
    for name in (PHOTO, TWIN):
        edit(at(shoot, name), b"!" * at(shoot, name).stat().st_size, 0)
        put(shoot, name, src(shoot, name).read_bytes(), 20)
    assert run(shoot, "--check-gb", "0.0000070") == 0          # 3.0 + 2.7 KB, and once more for the copies
    done = [name for name in (PHOTO, TWIN) if at(shoot, name).read_bytes() == src(shoot, name).read_bytes()]
    assert len(done) == 1 and log(shoot).count("NOT READ YET") == 1 and "NEW DATE" not in log(shoot)
    assert run(shoot) == 0 and restore(shoot)[0] == 0


def test_c4_a_copy_that_was_read_already_is_not_read_twice(shoot, monkeypatch):
    assert run(shoot) == 0
    put(shoot, PHOTO, OLD, 5)
    os.utime(at(shoot), ns=(0, at(shoot).stat().st_mtime_ns + 9 * HOUR))
    seen, real = [], sb._sha256_file
    monkeypatch.setattr(sb, "_sha256_file", lambda path, *a: seen.append(str(path)) or real(path, *a))
    assert run(shoot) == 0 and date_of(at(shoot)) == 5
    assert len([path for path in seen if str(shoot.dest) in path and path.endswith(PHOTO)]) == 1


@pytest.mark.parametrize("name", [TIFF, GROUP2, JPEG])
def test_c4_the_jxl_of_a_file_with_a_new_date(bk, name):
    path = write_tiff(bk, name, 1)
    assert run_tiff(bk, "jxl") == 0
    rels, count = group_rels(bk, name), len(calls_of(bk, name))
    jxl = bk.dest / rels[-1]
    edit(jxl, jxl.read_bytes()[:-6] + b"??????", 0)
    stamp = path.stat().st_mtime_ns + 20 * HOUR
    os.utime(path, ns=(stamp, stamp))
    assert run_tiff(bk, "jxl") == 0 and len(calls_of(bk, name)) > count and "NEW DATE" not in log(bk)
    assert jxl.name in set_aside(bk)
    assert restore_tiff(bk)[0] == 0
    back = bk.out / rel_of(name)
    assert back.read_bytes() == path.read_bytes() and back.stat().st_mtime_ns == stamp


def test_c4_stopped_between_the_new_copy_and_its_row(shoot):
    assert run(shoot) == 0
    edit(at(shoot), OTHER, 0)
    put(shoot, PHOTO, OLD, 20)
    assert child(shoot, "sb._Catalog.upsert = lambda *a, **k: END()", *argv(shoot)).returncode == 9
    assert run(shoot) == 0 and at(shoot).read_bytes() == OLD and date_of(at(shoot)) == 20
    assert restore(shoot)[0] == 0 and set_aside(shoot) == {PHOTO: [OTHER]}


@pytest.fixture
def newer_twin(bk):
    """A TIFF kept as JXL, edited without a new date, its line plain for a while: the new version is
    a plain copy with the size and the date of the old JXL's source."""
    write_tiff(bk, TIFF, 1)
    assert run_tiff(bk, "jxl") == 0
    sql(bk, "UPDATE files SET copied_at = strftime('%Y-%m-%dT%H:%M:%S', copied_at, '-1 days')")
    bk.path = tiff_quiet(bk)
    assert run_tiff(bk, "copy", "--changed", "replace") == 0
    assert (bk.dest / rel_of(TIFF)).read_bytes() == bk.path.read_bytes() and group_rels(bk, TIFF)
    return bk


def back(bk):
    restore_tiff(bk)
    return (bk.out / rel_of(TIFF)).read_bytes()


@pytest.mark.parametrize("extra", [(), ("--no-convert",)])
def test_c4_the_jxl_beside_the_copy_is_of_an_older_version(newer_twin, extra):
    """Found by the random sequences: "the same bytes" as the copy, which then left for the old JXL."""
    bk = newer_twin
    stamp = bk.path.stat().st_mtime_ns + 9 * HOUR
    os.utime(bk.path, ns=(stamp, stamp))
    assert run_tiff(bk, "jxl", *extra) == 1 and back(bk) == bk.path.read_bytes()
    assert run_tiff(bk, "jxl", *extra, "--changed", "always") == 0 and back(bk) == bk.path.read_bytes()
    assert run_tiff(bk, "jxl", *extra) == 0


@pytest.mark.parametrize("why", ["past the limit", "held", "no change times", "read"])
def test_c4_a_jxl_retires_no_copy_of_another_version_unread(newer_twin, monkeypatch, why):
    bk = newer_twin
    if why == "no change times":
        monkeypatch.setattr(sb, "_folder_times", lambda folder: {})
    touch(bk.path)
    if why == "past the limit":
        first = write_tiff(bk, GROUP2, 1)
        assert run_tiff(bk, "jxl", "--check-gb", "0") == 1      # the edit is known now
        sql(bk, "DELETE FROM source_seen")
        touch(first)
    if why == "held":
        with Held(bk.path, share=0):
            assert run_tiff(bk, "jxl") == 1
    else:
        assert run_tiff(bk, "jxl", "--check-gb", "1e-9") == (why == "read")
    assert (bk.dest / rel_of(TIFF)).exists() and back(bk) == bk.path.read_bytes()


def test_c4_kept_twice_is_on_the_screen_until_a_new_date(newer_twin, monkeypatch, capsys):
    """A disk without change times: the two stay for ever, and only the log said so."""
    bk = newer_twin
    monkeypatch.setattr(sb, "_folder_times", lambda folder: {})
    for _night in range(2):
        capsys.readouterr()
        assert run_tiff(bk, "jxl") == 0
        out = capsys.readouterr().out
        assert row_count(out, TWICE) == "1" and "give the photo a new date" in out
    stamp = bk.path.stat().st_mtime_ns + 9 * HOUR
    os.utime(bk.path, ns=(stamp, stamp))
    assert run_tiff(bk, "jxl", "--changed", "always") == 0
    assert not (bk.dest / rel_of(TIFF)).exists() and back(bk) == bk.path.read_bytes()
    capsys.readouterr()
    assert run_tiff(bk, "jxl") == 0 and TWICE not in capsys.readouterr().out


def test_c4_the_one_edit_that_always_covers(bk):
    """docs/verifying.md: an older JXL waits beside the plain copy, the line is JXL again. Without an
    answer it is left; `always` makes the JXL of it, and both older versions are kept."""
    path = write_tiff(bk, TIFF, 1)
    assert run_tiff(bk, "jxl") == 0
    path.write_bytes(path.read_bytes() + b"second")
    stamp = path.stat().st_mtime_ns
    assert run_tiff(bk, "copy", "--changed", "always") == 0
    second = path.read_bytes()
    edit(path, second[:-6] + b"third!")
    assert path.stat().st_mtime_ns != stamp and group_rels(bk, TIFF)
    assert run_tiff(bk, "jxl") == 1 and (bk.dest / rel_of(TIFF)).read_bytes() == second
    assert run_tiff(bk, "jxl", "--changed", "always") == 0
    assert back(bk) == path.read_bytes() and second in [
        data for datas in set_aside(bk, "originals").values() for data in datas]


def test_c4_the_source_went_back_to_the_jxl(newer_twin):
    """Read, and it is the JXL's version: the copy leaves as before."""
    bk = newer_twin
    edit(bk.path, (CONTENT[TIFF][0].encode() if isinstance(CONTENT[TIFF][0], str) else CONTENT[TIFF][0]), 0)
    assert run_tiff(bk, "jxl") == 0 and not (bk.dest / rel_of(TIFF)).exists()
    assert back(bk) == bk.path.read_bytes() and set_aside(bk, "originals")
    assert run_tiff(bk, "jxl") == 0


# ---- W: a work disk that is short of room ---------------------------------------------------------------
Usage = collections.namedtuple("Usage", "total used free")


@pytest.fixture
def little_room(monkeypatch):
    """The work disk has `free` bytes; the backup's disk is asked as it is."""
    real, room = sb.shutil.disk_usage, {"free": 100 * 1024 * 1024}

    def usage(path):
        if sb.JXL_WORK_FOLDER in str(path) and room["free"] is not None:
            return Usage(10 ** 12, 10 ** 12 - room["free"], room["free"])
        return real(path)
    monkeypatch.setattr(sb.shutil, "disk_usage", usage)
    return room


def test_w7_short_of_room_is_no_night(bk, monkeypatch, capsys, little_room):
    """rc2 gave them up after two nights, exit 0: the small sample still went through."""
    write_tiff(bk, TIFF, 1)
    monkeypatch.setenv("FAKE_JXLPHOTO_FAIL", "exit")
    monkeypatch.setenv("FAKE_JXLPHOTO_ONLY", os.path.splitext(TIFF)[0])
    for _night in range(4):
        capsys.readouterr()
        assert run_tiff(bk, "jxl") == 1
        out = capsys.readouterr().out
        assert "WORK DISK SHORT OF ROOM: 1 file could not be converted: " in out and TIFF in out
        assert "short of room" in log(bk) and (bk.dest / rel_of(TIFF)).exists()
        assert "tried again in every run" in out and "runs in a row is not tried again" not in out
    little_room["free"] = None                      # room again: now it is the file's own failure
    assert run_tiff(bk, "jxl") == 1
    assert "runs in a row is not tried again\n" in capsys.readouterr().out
    assert [run_tiff(bk, "jxl") for _night in range(2)] == [1, 0]
    monkeypatch.delenv("FAKE_JXLPHOTO_FAIL")
    assert run_tiff(bk, "jxl", "--retry-conversions") == 0 and (bk.dest / rel_of(TIFF + ".jxl")).exists()


def test_w7_two_failures_of_two_kinds(bk, monkeypatch, capsys):
    """One for want of room, one the file's own: the two lines say who is tried again."""
    write_tiff(bk, TIFF, 1)
    write_tiff(bk, GROUP2, 1)
    monkeypatch.setenv("FAKE_JXLPHOTO_FAIL", "exit")
    left = ["short of room"]
    monkeypatch.setattr(sb, "_short_of_room", lambda *_args: left.pop() if left else None)
    assert run_tiff(bk, "jxl") == 1
    out = capsys.readouterr().out
    assert "2 copied as they are" in out and "SHORT OF ROOM: 1 file " in out
    assert "is not tried again, unless the work disk was short of room\n" in out


def test_w7_what_counts_as_short(monkeypatch, little_room, tmp_path):
    folder = str(tmp_path / sb.JXL_WORK_FOLDER)
    mb = 1024 * 1024
    for free, size, said, short in ((257 * mb, 0, "", False), (255 * mb, 0, "", True),
                                    (900 * mb, 400 * mb, "", True), (1100 * mb, 400 * mb, "", False),
                                    (10 ** 12, 1, "ABORTING RUN: No space left on E:", True)):
        little_room["free"] = free
        assert bool(sb._short_of_room(folder, size, said)) == short, (free, size, said)

    def fails(_path):
        raise OSError(5, "test")
    monkeypatch.setattr(sb.shutil, "disk_usage", fails)
    assert sb._short_of_room(folder, 1, "") is None


# ---- M: the mirror names them ----------------------------------------------------------------------------
def actions(env):
    path = sorted(env.logs.glob("*_actions.csv"), key=lambda item: item.stat().st_mtime_ns)[-1]
    with open(path, encoding="utf-8-sig", newline="") as handle:
        return {os.path.basename(row["rel"]): row for row in csv.DictReader(handle)}


def test_m8_the_mirror_names_the_edits_without_a_new_date(shoot, monkeypatch, capsys):
    assert mirror(shoot) == 0
    edit(src(shoot), EDITED)
    edit(src(shoot, SIDECAR), b"<xmp two/>")
    capsys.readouterr()
    assert mirror(shoot) == 1
    out = capsys.readouterr().out
    assert out.count(PHOTO) >= 2 and "the same date and size, other bytes" in out
    row = actions(shoot)[PHOTO]
    assert (row["action"], row["reason"]) == ("wait", "no_new_date") and "waits for a person" in row["note"]
    screen = []
    monkeypatch.setattr("builtins.input",
                        lambda prompt="": screen.append(capsys.readouterr().out) or "y")
    assert mirror(shoot, yes=False) == 0 and at(shoot).read_bytes() == EDITED
    assert any(PHOTO in text and "WITHOUT A NEW DATE" in text for text in screen)
    row = actions(shoot)[PHOTO]
    assert row["action"] == "replace" and "changed without a new date" in row["note"]


def test_m8_a_long_list_is_cut_as_in_the_main_question(shoot, monkeypatch, capsys):
    names = [f"N{index:02}.NEF" for index in range(25)]
    for name in names:
        put(shoot, name, name.encode() * 50)
    assert mirror(shoot) == 0
    for name in names:
        edit(src(shoot, name), name.lower().encode() * 50)
    capsys.readouterr()
    assert mirror(shoot) == 1
    out = capsys.readouterr().out
    box = out[out.index(" MIRROR (scoped)"):out.index("MIRROR DONE")]
    assert "... and 5 more" in box and sum(name in box for name in names) == 20
    assert {name for name, row in actions(shoot).items() if row["action"] == "wait"} == set(names)


def test_m8_the_mirror_with_jxl(bk, monkeypatch, capsys):
    import mirror_backup as mir
    argv_ = ["--source", str(bk.src), "--dest", str(bk.dest), "--base", str(bk.src), "--unexported", "copy",
             "--export-formats", "all", "--allow-mass-delete", "--tiff", "jxl"]
    write_tiff(bk, TIFF, 1)
    assert mir.main(argv_ + ["--yes"]) == 0
    tiff_quiet(bk)
    capsys.readouterr()
    assert mir.main(argv_ + ["--yes"]) == 1 and TIFF in capsys.readouterr().out
    assert actions(bk)[TIFF]["action"] == "wait"
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    assert mir.main(argv_) == 0
    assert "changed without a new date" in actions(bk)[TIFF + ".jxl"]["note"]
