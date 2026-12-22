"""v0.14.1, round PB-3a, commit 2: a plain copy that is not the one its row recorded (plan
section 6; rows P1 to P11, P13; P5 is in test_pb3a_land.py). Who changed, the source or the
backup's file? A damaged copy is copied again without a question, a new date alone is put
back, and a sound old copy of a changed photo waits."""
import contextlib
import os
import sqlite3
import sys

import pytest

import mirror_backup as mir
import selective_backup as sb

from conftest import row_count, snapshot
from pb3a_kit import (PHOTO, SIDECAR, TWIN, WHEN, at, date_of, log, put, restore, restored,
                      rows, run, set_aside, shoot)  # noqa: F401
from test_pb2a import (GROUP2, PHOTO as TIFF, bk, data as tiff_data, mirror as mirror_tiff, rel_of,
                       rows as tiff_rows, run as run_tiff, shift_dates,
                       write as write_tiff)  # noqa: F401
from test_pb3a_land import denied, mirror

OLD, NEW = b"photo one " * 300, b"photo NEW " * 300                 # the same size on purpose
BAD, CUT = b"BAD bytes " * 300, b"cut"
DAMAGED = "damaged in the backup: copied again"
UNREAD = "another date in the backup, not read yet"
CHANGED = "replace (changed; the old copy to versions\\)"


@pytest.fixture
def backup(shoot):
    assert run(shoot) == 0
    return shoot


def in_backup(env, data, hours, name=PHOTO):
    return put(env, name, data, hours, env.dest)


def sql(env, text, *values):
    with contextlib.closing(sqlite3.connect(
            env.dest / sb.CATALOG_FOLDER / "catalog.sqlite")) as conn:
        conn.execute(text, values)
        conn.commit()


def no_hash(env, name=PHOTO):
    sql(env, "UPDATE files SET sha256=NULL WHERE key LIKE ?", "%" + name.casefold())


def no_row(env, name=PHOTO):
    sql(env, "DELETE FROM files WHERE key LIKE ?", "%" + name.casefold())


def reads(monkeypatch):
    """The paths that are hashed from here on (the plan file of --resume left out)."""
    real, paths = sb._sha256_file, []

    def counted(path, *args, **kwargs):
        if sb.RESUME_FILE not in str(path):
            paths.append(str(path))
        return real(path, *args, **kwargs)
    monkeypatch.setattr(sb, "_sha256_file", counted)
    return paths


def healthy(env, monkeypatch, data=OLD, hours=0):
    """The backup holds `data`; a restore gives it back; a run reads and writes nothing."""
    assert at(env).read_bytes() == data and date_of(at(env)) == hours
    code, said = restore(env)
    assert code == 0 and restored(env) == data, said
    before = rows(env, "rel, size, mtime_ns, sha256, copied_at, verified_at")
    with monkeypatch.context() as patch:
        read = reads(patch)
        assert run(env) == 0
        assert read == []
    assert rows(env, "rel, size, mtime_ns, sha256, copied_at, verified_at") == before


# ---- P1, P2, P4 ----------------------------------------------------------------------------------
def test_p01_a_healthy_backup_is_neither_read_nor_written(backup, monkeypatch):
    path = backup.dest / sb.CATALOG_FOLDER / "catalog.sqlite"
    before = path.read_bytes()
    healthy(backup, monkeypatch)
    assert path.read_bytes() == before


@pytest.mark.parametrize("row", ["none", "of another date"])
def test_p02_a_copy_like_its_source_is_adopted(backup, monkeypatch, row):
    if row == "none":
        no_row(backup)
    else:
        put(backup, PHOTO, NEW, 3)
        in_backup(backup, NEW, 3)
    read = reads(monkeypatch)
    assert run(backup) == 0
    # v0.14.1-rc3: a SHA-256 is cleared only by a reading: a row of another date is read, both files
    size, stamp, sha256 = rows(backup)[f"{backup.rel}/{PHOTO}"]
    assert len(read) == (0 if row == "none" else 2)
    assert (size, stamp) == (len(OLD if row == "none" else NEW), at(backup).stat().st_mtime_ns)
    assert sha256 == (None if row == "none" else sb._sha256_file(at(backup)))


def test_p04_a_copy_that_is_gone_is_copied_and_said(backup, monkeypatch, capsys):
    at(backup).unlink()
    capsys.readouterr()
    assert run(backup) == 0
    out = capsys.readouterr().out
    assert row_count(out, "recorded before, gone from the backup: copied again") == "1"
    healthy(backup, monkeypatch)


# ---- P6 to P8: the source is the recorded one ----------------------------------------------------------
@pytest.mark.parametrize("hours", [0, 5])
@pytest.mark.parametrize("read_only", [False, True])
def test_p06_a_cut_copy_is_copied_again(backup, monkeypatch, capsys, hours, read_only):
    """0.14.0: "replace 1", nothing copied, exit 0, for ever; the restore gave nothing."""
    path = in_backup(backup, CUT, hours)
    if read_only:
        os.chmod(path, 0o444)
    capsys.readouterr()
    assert run(backup, "--dry-run") == 0
    assert row_count(capsys.readouterr().out, DAMAGED) == "1"
    assert run(backup) == 0
    out = capsys.readouterr().out
    assert row_count(out, DAMAGED) == "1" and row_count(out, CHANGED) == "0"
    assert "DAMAGED IN THE BACKUP " in log(backup) and "SKIP CHANGED" not in log(backup)
    assert set_aside(backup) == {PHOTO: [CUT]}
    healthy(backup, monkeypatch)


@pytest.mark.parametrize("read_only", [False, True])
def test_p07_a_new_date_alone_is_put_back(backup, monkeypatch, capsys, read_only):
    """A cloned backup: read once, no question, nothing copied."""
    path = in_backup(backup, OLD, 5)
    if read_only:
        os.chmod(path, 0o444)
    with monkeypatch.context() as patch:
        read = reads(patch)
        capsys.readouterr()
        assert run(backup, "--dry-run") == 0                # counts, reads nothing
        assert read == [] and row_count(capsys.readouterr().out, UNREAD) == "1"
        assert run(backup) == 0
        assert [os.path.basename(item) for item in read] == [PHOTO]
    out = capsys.readouterr().out
    assert row_count(out, CHANGED) == "0" and "copied 0 files" in out
    assert bool(os.stat(path).st_mode & 0o200) != read_only
    assert "DATE PUT BACK " in log(backup) and set_aside(backup) == {}
    healthy(backup, monkeypatch)


def test_p07_the_date_cannot_be_put_back(backup, monkeypatch):
    in_backup(backup, OLD, 5)
    with monkeypatch.context() as patch:
        real = os.utime

        def refused(path, *args, **kwargs):
            if str(path).endswith(PHOTO):
                raise PermissionError(13, "in use (test)")
            return real(path, *args, **kwargs)
        patch.setattr(os, "utime", refused)
        assert run(backup) == 0
    assert "DATE NOT PUT BACK " in log(backup) and at(backup).read_bytes() == OLD
    assert run(backup) == 0
    healthy(backup, monkeypatch)


def test_p07_it_changed_after_it_was_read(backup, monkeypatch):
    """Written to between the reading and the write phase: its date is not touched."""
    in_backup(backup, OLD, 5)
    real = sb._ensure_backup_id

    def then_changed(*args):
        in_backup(backup, BAD, 6)
        return real(*args)
    with monkeypatch.context() as patch:
        patch.setattr(sb, "_ensure_backup_id", then_changed)
        assert run(backup) == 0
    assert "DATE NOT PUT BACK " in log(backup)
    assert at(backup).read_bytes() == BAD and date_of(at(backup)) == 6
    assert run(backup) == 0                                 # the next run sees what it is
    assert set_aside(backup) == {PHOTO: [BAD]}
    healthy(backup, monkeypatch)


def test_p07b_other_bytes_of_the_same_size(backup, monkeypatch, capsys):
    in_backup(backup, BAD, 5)
    capsys.readouterr()
    assert run(backup) == 0
    assert "copied 1 files" in capsys.readouterr().out
    assert set_aside(backup) == {PHOTO: [BAD]}
    healthy(backup, monkeypatch)


@pytest.mark.parametrize("bytes_", ["the source's", "others"])
def test_p08_a_row_without_a_hash(backup, monkeypatch, bytes_):
    """Both files are read. It also mends what 0.14.0's verify recorded wrongly (K1)."""
    no_hash(backup)
    in_backup(backup, OLD if bytes_ == "the source's" else BAD, 5)
    assert run(backup) == 0
    assert rows(backup)[f"{backup.rel}/{PHOTO}"][2] == sb._sha256_file(
        str(backup.src / backup.rel / PHOTO))
    assert set_aside(backup) == ({} if bytes_ == "the source's" else {PHOTO: [BAD]})
    healthy(backup, monkeypatch)


def test_p08_the_source_cannot_be_read(backup, monkeypatch, capsys):
    no_hash(backup)
    in_backup(backup, OLD, 5)
    real = sb._sha256_file

    def locked(path, *args, **kwargs):
        if str(path) == str(backup.src / backup.rel / PHOTO):
            raise PermissionError(13, "in use (test)")
        return real(path, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(sb, "_sha256_file", locked)
        assert run(backup, "--update-changed") == 1
    assert "NOT LOOKED AT " in log(backup) and at(backup).read_bytes() == OLD
    assert date_of(at(backup)) == 5 and set_aside(backup) == {}


def test_p07_a_copy_that_cannot_be_read_is_said(backup, monkeypatch, capsys):
    """PB-2a, minor 7, for a plain copy: another date, and it cannot be read."""
    in_backup(backup, BAD, 5)
    real = sb._sha256_file

    def locked(path, *args, **kwargs):
        if str(path) == str(at(backup)):
            raise PermissionError(13, "in use (test)")
        return real(path, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(sb, "_sha256_file", locked)
        capsys.readouterr()
        assert run(backup, "--update-changed") == 1
    out = capsys.readouterr().out
    assert row_count(out, "could not be looked at in the backup: left as they are") == "1"
    assert at(backup).read_bytes() == BAD


# ---- P9 to P11: the source changed too, or there is no row ----------------------------------------------
@pytest.mark.parametrize("state", ["P9", "P9d", "P10b", "P11"])
def test_p09_p10b_p11_a_sound_or_unknown_copy_waits(backup, monkeypatch, state):
    old = OLD
    if state == "P9":
        put(backup, PHOTO, NEW, 2)
    elif state == "P9d":
        put(backup, PHOTO, OLD, 2)
    elif state == "P10b":
        put(backup, PHOTO, NEW, 2)
        in_backup(backup, OLD, 5)
    else:
        no_row(backup)
        old = CUT
        in_backup(backup, CUT, 5)
    read = reads(monkeypatch)
    run(backup)
    assert at(backup).read_bytes() == old and set_aside(backup) == {}
    assert "DAMAGED" not in log(backup)
    assert ("SKIP CHANGED " in log(backup)) == (state != "P9d")         # PB-3b: a new date alone
    if state == "P9d":
        assert date_of(at(backup)) == 2
    assert len(read) == {"P9": 1, "P9d": 2, "P10b": 2, "P11": 0}[state]
    if state == "P10b":                     # its own date is back: not read again every night
        assert date_of(at(backup)) == 0
        del read[:]
        run(backup)
        assert read == []
    assert run(backup, "--update-changed") == 0
    assert at(backup).read_bytes() == (backup.src / backup.rel / PHOTO).read_bytes()
    assert set_aside(backup) == ({} if state == "P9d" else {PHOTO: [old]})


@pytest.mark.parametrize("damage", [CUT, BAD])
def test_p10_the_source_changed_and_the_copy_is_damaged(backup, monkeypatch, damage):
    """There is nothing sound to protect: no question."""
    put(backup, PHOTO, NEW, 2)
    in_backup(backup, damage, 5)
    assert run(backup) == 0
    assert set_aside(backup) == {PHOTO: [damage]}
    healthy(backup, monkeypatch, NEW, 2)


def test_p13_bad_bytes_with_the_right_size_and_date(backup, monkeypatch):
    """The limit, written in verifying.md: only a full verify sees it; deleted by hand, the
    next run copies it again."""
    in_backup(backup, BAD, 0)
    assert run(backup) == 0 and at(backup).read_bytes() == BAD
    assert run(backup, "--verify", "full", yes=False) == 1
    at(backup).unlink()
    assert run(backup) == 0
    healthy(backup, monkeypatch)


# ---- how much is read -------------------------------------------------------------------------------
@pytest.mark.parametrize("extra", [(), ("--update-changed",)])
def test_p_limit_the_rest_waits_for_the_next_runs(backup, monkeypatch, capsys, extra):
    """The first one is always read; what is not read is neither replaced nor called current."""
    names = (PHOTO, SIDECAR, TWIN)
    for name in names:
        in_backup(backup, at(backup, name).read_bytes(), 5, name)
    read, dates = reads(monkeypatch), []
    for left in (2, 1, 0):
        del read[:]
        capsys.readouterr()
        assert run(backup, "--check-gb", "0.000000001", *extra) == 0
        out = capsys.readouterr().out
        assert row_count(out, UNREAD) == (str(left) if left else None)
        assert len(read) == 1 and "copied 0 files" in out
        dates.append(sum(date_of(at(backup, name)) == 0 for name in names))
        assert log(backup).count("NOT READ YET ") == left and "SKIP CHANGED" not in log(backup)
    assert dates == [1, 2, 3] and set_aside(backup) == {}
    del read[:]
    assert run(backup, "--check-gb", "0") == 0 and read == []


@pytest.mark.parametrize("value", ["-1", "nan", "inf"])
def test_p_limit_a_bad_number_is_refused(backup, value):
    assert run(backup, "--check-gb", value) == 2


def test_p_an_unread_changed_photo_is_a_changed_photo(backup):
    """The source changed too: an answer covers it, the old copy is kept whatever it holds."""
    put(backup, PHOTO, NEW, 2)
    in_backup(backup, OLD, 5)
    in_backup(backup, b"the twin " * 300, 5, TWIN)
    assert run(backup, "--check-gb", "0.000000001", "--update-changed") == 0
    assert at(backup).read_bytes() == NEW and set_aside(backup) == {PHOTO: [OLD]}


def test_p_an_unread_jxl_is_trusted_by_nothing(bk, monkeypatch, capsys):
    """A JXL with another date that this run does not read: its TIFF copy stays, it is not made
    again, and no count calls it current; the next run reads it."""
    write_tiff(bk, TIFF, 1)
    write_tiff(bk, GROUP2, 1)
    assert run_tiff(bk, "jxl") == 0
    jxl = [rel for rel in tiff_rows(bk) if rel.endswith(".jxl")]
    shift_dates(bk, *jxl)
    copy = bk.dest / rel_of(TIFF)
    copy.write_bytes(tiff_data(TIFF, 1))
    os.utime(copy, ns=((bk.src / rel_of(TIFF)).stat().st_mtime_ns,) * 2)
    before = snapshot(bk.dest / "2019")
    capsys.readouterr()
    real = sb._settle_groups
    with monkeypatch.context() as patch:            # nothing is read: the limit is used up
        patch.setattr(sb, "_settle_groups", lambda statuses, groups, rows_, *args, **kwargs: [
            sb._left_unread(status, groups, rows_) if status.recheck else status
            for status in statuses])
        assert run_tiff(bk, "jxl", "--update-changed", "--reconvert-older") == 0
    assert row_count(capsys.readouterr().out, UNREAD) == "2"
    assert snapshot(bk.dest / "2019") == before and real is sb._settle_groups
    assert run_tiff(bk, "jxl") == 0
    assert not copy.exists() and row_count(capsys.readouterr().out, UNREAD) is None


# ---- the mirror ----------------------------------------------------------------------------------------
@pytest.mark.parametrize("state", ["cut", "a new date"])
def test_p_in_the_mirror(shoot, monkeypatch, capsys, state):
    """Damaged: mended, never counted for the 20 % limit. A new date alone: put back."""
    for index in range(8):
        put(shoot, f"more_{index}.NEF", b"%d" % index * 900)
    assert mirror(shoot) == 0
    names = [PHOTO, TWIN] + [f"more_{index}.NEF" for index in range(8)]
    for name in names:
        in_backup(shoot, CUT if state == "cut" else at(shoot, name).read_bytes(), 5, name)
    monkeypatch.setattr(sys, "argv", ["mirror_backup.py"])
    capsys.readouterr()
    code = mir.main(["--source", str(shoot.src / "2025"), "--dest", str(shoot.dest), "--base",
                     str(shoot.src), "--unexported", "copy", "--export-formats", "all",
                     "--unattended"])
    out = capsys.readouterr().out
    assert code == 0, out
    assert "CHECK" not in out
    assert all(at(shoot, name).read_bytes() == (shoot.src / shoot.rel / name).read_bytes()
               and date_of(at(shoot, name)) == 0 for name in names)
    assert len(set_aside(shoot)) == (10 if state == "cut" else 0)
    assert set_aside(shoot, mir.MIRROR_TRASH_VERSIONS_FOLDER) == {}


def test_p_the_mirror_says_nothing_of_a_jxl_it_leaves(bk, monkeypatch, capsys):
    """A JXL it could not ask, with a TIFF copy beside it: neither leaves, and the box does not
    count the copy."""
    write_tiff(bk, TIFF, 1)
    assert mirror_tiff(bk) == 0
    copy = bk.dest / rel_of(TIFF)
    copy.write_bytes(tiff_data(TIFF, 1))
    os.utime(copy, ns=((bk.src / rel_of(TIFF)).stat().st_mtime_ns,) * 2)
    with monkeypatch.context() as patch:
        denied(patch, TIFF + ".jxl")
        assert mirror_tiff(bk) == 1
    assert copy.exists()
    with open(sorted(bk.logs.glob("*_actions.csv"))[-1], encoding="utf-8-sig") as handle:
        assert "retire" not in handle.read()
    assert mirror_tiff(bk) == 0 and not copy.exists()


# ---- another program's file at the name ------------------------------------------------------------------
def test_p_a_strangers_read_only_file_is_never_touched(backup):
    """No row: not ours. Its date and its attribute stay, also with --adopt-by-hash."""
    no_row(backup)
    os.chmod(in_backup(backup, OLD, 5), 0o444)
    run(backup, "--adopt-by-hash")
    assert date_of(at(backup)) == 5 and not os.stat(at(backup)).st_mode & 0o200
    os.chmod(at(backup), 0o666)


def test_p_the_dates_of_fat_are_no_new_dates(backup, monkeypatch):
    """A disk that keeps dates in steps of 2 seconds: nothing is read."""
    path = at(backup)
    os.utime(path, ns=(WHEN, WHEN + 1_900_000_000))
    read = reads(monkeypatch)
    assert run(backup) == 0 and read == []
