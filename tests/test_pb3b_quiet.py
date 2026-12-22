"""v0.14.1, round PB-3b: an edit that keeps size and date, and a new date alone. One test per
row of the table "A x C" (_AI_tools/photo-backup/261222_PB3b_coder_report.md): T what is compared,
W who answers, D the two processes and the limit, X with the states of 3a, J kept as JXL, M the
other programs. Real files, real NTFS change times."""
import csv
import os
import re
import shutil
import time

import pytest

import photo_backup as menu
import selective_backup as sb

from conftest import row_count
from pb3a_kit import (HOUR, PHOTO, SIDECAR, TWIN, answering, argv, at, child, date_of, from_the_root,
                      log, put, restore, restored, rows, run, session,
                      set_aside, shoot, talk, write_config)  # noqa: F401
from test_pb2a import (GROUP2, PHOTO as TIFF, bk, calls_of, data as tiff_data, group_rels, rel_of,
                       restore as restore_tiff, run as run_tiff, write as write_tiff)  # noqa: F401
from test_pb3a_ask import CHOOSE, COPY_NOW, nothing_asked, odd_from
from test_pb3a_land import mirror
from test_pb3a_plain import sql

OLD, EDITED, OTHER = b"photo one " * 300, b"PHOTO ONE " * 300, b"something " * 300
TWIN_OLD, TWIN_NEW = b"the twin " * 300, b"THE TWIN, longer " * 300
TOUCHED = "touched on the source, the same size and date, not read yet"
LATE = "a new date and the same size on the source, not read yet"
UNDATED = "of them changed without a new date"


BESIDE = 1_600                          # ns: ExifTool -P rounds the date it puts back (0.1 to 2.2
                                        # microseconds, measured with 13.59)


def edit(path, data, beside=BESIDE):
    """As ExifTool -P -overwrite_original_in_place: other bytes, the same size, the date put back."""
    before = os.stat(path)
    assert len(data) == before.st_size
    with open(path, "r+b") as handle:
        handle.write(data)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns - beside))
    assert os.stat(path).st_mtime_ns == before.st_mtime_ns - beside


def replace_it(path, data, beside=BESIDE):
    """As ExifTool -P: a new file takes the name, with the old date."""
    before, new = os.stat(path), path.with_name("new.tmp")
    new.write_bytes(data)
    os.utime(new, ns=(before.st_atime_ns, before.st_mtime_ns - beside))
    os.replace(new, path)


def touch(path):
    """The change time moves, the bytes stay (rights, the archive bit)."""
    time.sleep(0.03)
    mode = os.stat(path).st_mode
    os.chmod(path, 0o444)
    os.chmod(path, mode)


def src(env, name=PHOTO):
    return env.src / env.rel / name


def forget(env, days=None):
    """The catalog as 0.14.0 left it; `days`: its copies are so many days younger."""
    sql(env, "DELETE FROM source_seen")
    if days is not None:
        sql(env, "UPDATE files SET copied_at = strftime('%Y-%m-%dT%H:%M:%S', 'now', ?)",
            f"{days:+} days")


def notes(env):
    with sb._Catalog(str(env.dest), create=False, readonly=True).conn as conn:
        found = {key.rsplit("\\", 1)[-1]: row for key, *row in conn.execute(
            "SELECT * FROM source_seen")}
    conn.close()
    return found


@pytest.fixture
def read(monkeypatch):
    """The names of the source files that are read to be compared."""
    names, real = [], sb._source_now

    def source_now(planned):
        names.append(os.path.basename(planned.src))
        return real(planned)
    monkeypatch.setattr(sb, "_source_now", source_now)
    return names


def catalog_bytes(env):
    return (env.dest / sb.CATALOG_FOLDER / "catalog.sqlite").read_bytes()


# ---- T1 to T4 -------------------------------------------------------------------------------------
def test_t01_a_healthy_backup_reads_nothing_and_writes_nothing(shoot, read):
    assert run(shoot) == 0 and set(notes(shoot)) == {name.casefold() for name in (PHOTO, TWIN, SIDECAR)}
    before = catalog_bytes(shoot)
    for extra in ((), ("--dry-run",), ("--update-changed",)):
        assert run(shoot, *extra) == 0
    assert read == [] and catalog_bytes(shoot) == before


def test_t02_nothing_wrote_to_it_since_its_copy(shoot, read, capsys):
    """The first run after the update: noted, not read, said once."""
    assert run(shoot) == 0
    forget(shoot, days=3)
    capsys.readouterr()
    assert run(shoot, "--dry-run") == 0 and notes(shoot) == {}
    assert row_count(capsys.readouterr().out, "their change time noted, not read") == "3"
    assert run(shoot) == 0 and len(notes(shoot)) == 3 and read == []
    capsys.readouterr()
    before = catalog_bytes(shoot)
    assert run(shoot) == 0 and "change time noted" not in capsys.readouterr().out
    assert catalog_bytes(shoot) == before


def test_t02_c16_v0140_ran_in_between(shoot, read):
    """Its notes are of an older version: judged as if there were none."""
    assert run(shoot) == 0
    sql(shoot, "UPDATE source_seen SET sha256 = 'older', change_time = change_time - 1, before_time = NULL")
    sql(shoot, "UPDATE files SET copied_at = strftime('%Y-%m-%dT%H:%M:%S', 'now', '+3 days')")
    assert run(shoot) == 0 and read == [] and run(shoot) == 0


def test_t02_a_noted_file_with_an_older_change_time_is_read(shoot, read):
    """An older copy put back over it carries its old change time: not the one noted."""
    assert run(shoot) == 0
    sql(shoot, "UPDATE source_seen SET change_time = change_time + 1")
    sql(shoot, "UPDATE files SET copied_at = strftime('%Y-%m-%dT%H:%M:%S', 'now', '+3 days')")
    assert run(shoot) == 0 and sorted(read) == sorted([PHOTO, TWIN, SIDECAR])


@pytest.mark.parametrize("when", ["2025-01-01T00:00:00", "", "no date", None])
def test_t03_changed_later_than_its_copy_is_read(shoot, read, when):
    assert run(shoot) == 0
    forget(shoot)
    sql(shoot, "UPDATE files SET copied_at = ?", when)
    assert run(shoot) == 0 and sorted(read) == sorted([PHOTO, TWIN, SIDECAR])
    read.clear()
    assert run(shoot) == 0 and read == [] and len(notes(shoot)) == 3


def test_t03_a_verify_date_is_no_proof(shoot, read, capsys):
    """A verify records `verified_at` for a sound copy whose source has other bytes."""
    assert run(shoot) == 0
    forget(shoot)
    sql(shoot, "UPDATE files SET verified_at = '2099-01-01T00:00:00'")
    edit(src(shoot), EDITED)
    assert run(shoot) == 1 and PHOTO in read


def test_t04_touched_the_same_bytes(shoot, read, capsys):
    assert run(shoot) == 0
    touch(src(shoot))
    capsys.readouterr()
    assert run(shoot) == 0 and read == [PHOTO]
    out = capsys.readouterr().out
    assert "Reading 1 files of the source" in out and "changed" not in out[out.index("Space:"):]
    before = catalog_bytes(shoot)
    assert run(shoot) == 0 and read == [PHOTO] and catalog_bytes(shoot) == before
    assert set_aside(shoot) == {}


# ---- T5 to T7 -------------------------------------------------------------------------------------
@pytest.mark.parametrize("way", [edit, replace_it])
def test_t05_other_bytes(shoot, way, monkeypatch, read, capsys):
    """Nobody there: left, named, exit 1. The next run knows it without reading, and so does
    the dry run; a person says yes."""
    assert run(shoot) == 0
    way(src(shoot), EDITED)
    nothing_asked(monkeypatch)
    capsys.readouterr()
    assert run(shoot) == 1 and read == [PHOTO]
    out = capsys.readouterr().out
    assert row_count(out, UNDATED) == "1" and "1 of them changed without a new date" in out
    assert "CHANGED WITHOUT A NEW DATE" in log(shoot) and at(shoot).read_bytes() == OLD
    assert notes(shoot)[PHOTO.casefold()][1] == sb._sha256_file(src(shoot))
    read.clear()
    assert run(shoot, "--dry-run") == 0 and run(shoot) == 1 and read == []
    prompts = answering(monkeypatch, "y", "y")
    capsys.readouterr()
    assert run(shoot, yes=False) == 0 and "[y/N, Enter = no" in prompts[0]
    assert "!! It changed WITHOUT A NEW DATE: the same date and size, other bytes." in \
        capsys.readouterr().out
    assert at(shoot).read_bytes() == EDITED and set_aside(shoot) == {PHOTO: [OLD]}
    code, _said = restore(shoot)
    assert code == 0 and restored(shoot) == EDITED
    read.clear()
    before = catalog_bytes(shoot)
    assert run(shoot) == 0 and read == [] and catalog_bytes(shoot) == before
    assert run(shoot, "--verify", "full") == 0


def test_t06_the_backup_has_the_new_bytes_already(shoot, read, capsys):
    """Killed between the new file and its row: 0.14.0's restore refused the right photo."""
    assert run(shoot) == 0
    edit(src(shoot), EDITED)
    edit(at(shoot), EDITED)
    assert restore(shoot)[0] == 1
    before = os.stat(at(shoot))
    assert run(shoot) == 0 and "COPY " not in log(shoot) and "ROW MENDED" in log(shoot)
    assert os.stat(at(shoot)).st_mtime_ns == before.st_mtime_ns and set_aside(shoot) == {}
    assert restore(shoot)[0] == 0 and restored(shoot) == EDITED
    read.clear()
    assert run(shoot) == 0 and read == []


def test_t07_the_backups_file_is_neither(shoot):
    assert run(shoot) == 0
    edit(src(shoot), EDITED)
    edit(at(shoot), OTHER)
    assert run(shoot) == 0
    assert at(shoot).read_bytes() == EDITED and set_aside(shoot) == {PHOTO: [OTHER]}
    assert "neither the bytes the catalog recorded" in log(shoot)
    assert restore(shoot)[0] == 0 and restored(shoot) == EDITED


def test_t07_the_backups_file_cannot_be_read(shoot, monkeypatch):
    assert run(shoot) == 0
    edit(src(shoot), EDITED)
    real = sb._sha256_file

    def denied(path, *args):
        if str(shoot.dest) in str(path) and str(path).endswith(PHOTO):
            raise PermissionError(13, "access is denied (test)")
        return real(path, *args)
    monkeypatch.setattr(sb, "_sha256_file", denied)
    assert run(shoot, "--changed", "replace") == 1
    assert at(shoot).read_bytes() == OLD and "NOT LOOKED AT" in log(shoot)


# ---- T8 to T11: the limit, a new date -----------------------------------------------------------------
def many(env, count, size=2_000_000):
    names = [f"M{index:02}.NEF" for index in range(count)]
    for name in names:
        put(env, name, name.encode() * (size // 7))
    return names


def test_t08_past_the_limit_the_newest_first(shoot, read, capsys):
    names = many(shoot, 6)
    assert run(shoot) == 0
    for name in names:
        touch(src(shoot, name))
    capsys.readouterr()
    assert run(shoot, "--check-gb", "0.004") == 0
    out = capsys.readouterr().out
    assert read == names[:-3:-1] and row_count(out, TOUCHED) == "4"
    assert "NOT READ YET: 4 files; the newest: " in log(shoot)
    edit(src(shoot, names[0]), b"!" * os.path.getsize(src(shoot, names[0])))
    assert run(shoot, "--check-gb", "0.004") == 1 and read[2] == names[0]     # today's edit first
    for _night in range(3):
        run(shoot, "--check-gb", "0.004")
    assert run(shoot, "--changed", "replace", "--check-gb", "0") == 0 and len(set(read)) == 6


@pytest.mark.parametrize("extra", [(), ("--changed", "keep"), ("--update-changed",)])
def test_t09_a_new_date_alone_is_no_question(shoot, monkeypatch, read, extra, capsys):
    """A time zone, a restore: the rows and the copy take the date, nothing is copied."""
    assert run(shoot) == 0
    sql(shoot, "UPDATE files SET verified_at = '2026-01-01T00:00:00'")
    put(shoot, PHOTO, OLD, 5)
    nothing_asked(monkeypatch)
    capsys.readouterr()
    assert run(shoot, *extra) == 0 and read == [PHOTO]
    out = capsys.readouterr().out
    assert "New dates of the source taken over: 1 files" in out and "copied 0 files" in out
    assert date_of(at(shoot)) == 5 and set_aside(shoot) == {}
    row = rows(shoot, "rel, mtime_ns, sha256, verified_at")[f"{shoot.rel}/{PHOTO}"]
    assert row[0] == os.stat(src(shoot)).st_mtime_ns and row[1] and row[2] == "2026-01-01T00:00:00"
    before = catalog_bytes(shoot)
    assert run(shoot) == 0 and read == [PHOTO] and catalog_bytes(shoot) == before
    assert restore(shoot)[0] == 0 and date_of(shoot.out / shoot.rel / PHOTO) == 5


def test_t09_a_new_date_and_other_bytes(shoot, monkeypatch, capsys):
    """An ordinary changed photo; a stored `always` replaces it."""
    assert run(shoot) == 0
    put(shoot, PHOTO, EDITED, 5)
    capsys.readouterr()
    assert run(shoot) == 1 and UNDATED not in capsys.readouterr().out
    assert run(shoot, "--changed", "always") == 0 and at(shoot).read_bytes() == EDITED


def test_t09_a_waiting_one_is_read_once(shoot, read, monkeypatch, capsys):
    assert run(shoot) == 0
    put(shoot, PHOTO, EDITED, 5)
    put(shoot, TWIN, TWIN_OLD.upper(), 5)
    assert [run(shoot) for _night in range(3)] == [1, 1, 1] and sorted(read) == sorted([PHOTO, TWIN])
    answering(monkeypatch, "n", "y")
    capsys.readouterr()
    assert run(shoot, yes=False) == 0 and len(read) == 2
    assert "perhaps only their date is new" not in capsys.readouterr().out      # they were read
    put(shoot, PHOTO, EDITED.lower(), 5)            # and edited once more
    assert run(shoot, "--changed", "replace") == 0 and at(shoot).read_bytes() == EDITED.lower()


def test_t09_a_read_only_copy_takes_the_date(shoot):
    os.chmod(src(shoot), 0o444)
    assert run(shoot) == 0
    put(shoot, PHOTO, OLD, 5)
    assert run(shoot) == 0 and date_of(at(shoot)) == 5
    assert not os.access(at(shoot), os.W_OK)
    os.chmod(at(shoot), 0o666)


def test_t09_the_date_of_the_copy_cannot_be_set(shoot, monkeypatch, capsys):
    assert run(shoot) == 0
    put(shoot, PHOTO, OLD, 5)
    with monkeypatch.context() as patch:
        patch.setattr(sb, "_set_file_date", lambda *_args: (_ for _ in ()).throw(
            PermissionError(13, "held (test)")))
        assert run(shoot) == 0
    assert "DATE NOT SET" in log(shoot) and date_of(at(shoot)) == 0
    row = rows(shoot)[f"{shoot.rel}/{PHOTO}"]
    assert row[2] is not None and abs(row[1] - os.stat(at(shoot)).st_mtime_ns) < 10 ** 9
    assert restore(shoot)[0] == 0
    assert run(shoot) == 0 and date_of(at(shoot)) == 5


def test_t09_the_copy_changed_since_it_was_looked_at(shoot, monkeypatch):
    """Somebody writes into the backup meanwhile: that file does not get the source's date."""
    assert run(shoot) == 0
    put(shoot, PHOTO, OLD, 5)
    real = sb._adopt_rows

    def adopt(*args):
        put(shoot, PHOTO, OTHER, 7, shoot.dest)
        return real(*args)
    with monkeypatch.context() as patch:
        patch.setattr(sb, "_adopt_rows", adopt)
        assert run(shoot) == 0
    assert date_of(at(shoot)) == 7 and "DATE NOT SET" in log(shoot)
    assert run(shoot) == 0 and at(shoot).read_bytes() == OLD and set_aside(shoot) == {PHOTO: [OTHER]}


def test_t09_stopped_between_the_row_and_the_date(shoot):
    assert run(shoot) == 0
    put(shoot, PHOTO, OLD, 5)
    assert child(shoot, "sb._set_file_date = lambda *a: END()", *argv(shoot)).returncode == 9
    assert run(shoot) == 0 and date_of(at(shoot)) == 5 and set_aside(shoot) == {}
    assert rows(shoot)[f"{shoot.rel}/{PHOTO}"][2] and restore(shoot)[0] == 0


@pytest.mark.parametrize("extra", [(), ("--changed", "replace"), ("--update-changed",)])
def test_t10_a_new_date_past_the_limit(shoot, monkeypatch, read, extra, capsys):
    """Never in the question, never replaced by a yes, exit 0, counted. Two of the four fit: the
    source of each is read, and its copy (v0.14.1-rc3)."""
    names = many(shoot, 4)
    assert run(shoot) == 0
    for index, name in enumerate(names):
        put(shoot, name, src(shoot, name).read_bytes(), 5)
    nothing_asked(monkeypatch)
    capsys.readouterr()
    assert run(shoot, "--check-gb", "0.008", *extra) == 0 and len(read) == 2
    out = capsys.readouterr().out
    assert row_count(out, LATE) == "2" and set_aside(shoot) == {}
    assert sorted(line.rsplit("\\", 1)[1].split(":")[0] for line in log(shoot).splitlines()
                  if "NOT READ YET" in line) == sorted(set(names) - set(read))
    assert run(shoot, "--check-gb", "0.008", *extra) == 0 and len(read) == 4
    assert all(date_of(at(shoot, name)) == 5 for name in names)
    capsys.readouterr()
    assert run(shoot) == 0 and LATE not in capsys.readouterr().out


def test_t11_another_size_is_not_read(shoot, read):
    assert run(shoot) == 0
    put(shoot, PHOTO, b"photo two, longer " * 300, 5)
    assert run(shoot) == 1 and read == []


# ---- T12 to T16 -----------------------------------------------------------------------------------
def test_t12_t13_a_row_without_a_hash(shoot, read, capsys):
    assert run(shoot) == 0
    sql(shoot, "UPDATE files SET sha256 = NULL")
    edit(src(shoot), EDITED)
    put(shoot, TWIN, TWIN_OLD, 5)
    capsys.readouterr()
    assert run(shoot) == 1 and read == []
    out = capsys.readouterr().out
    assert row_count(out, "recorded without a SHA-256") == "2" and "1 changed photo was NOT" in out


@pytest.mark.parametrize("how", ["none", "zero", "all are the write time", "the listing fails"])
def test_t14_a_disk_without_change_times(shoot, monkeypatch, how, read, capsys):
    """As 0.14.0, and said. A new date is still settled by the bytes."""
    if how == "all are the write time":
        monkeypatch.setattr(sb, "_CHANGE_TIME_NONE_MIN", 3)
        monkeypatch.setattr(sb, "_is_remote", lambda path: True)
    real = sb._folder_times

    def times(folder):
        return {} if how in ("none", "the listing fails") else {
            name: (size, mtime, 0 if how == "zero" else mtime // 100 + sb._FILETIME_1970)
            for name, (size, mtime, _changed) in real(folder).items()}
    monkeypatch.setattr(sb, "_folder_times", times)
    assert run(shoot) == 0 and notes(shoot) == {}
    edit(src(shoot), EDITED)
    put(shoot, TWIN, TWIN_OLD, 5)
    capsys.readouterr()
    assert run(shoot) == 0 and read == [TWIN] and date_of(at(shoot, TWIN)) == 5
    assert row_count(capsys.readouterr().out, "from a disk without change times") == "2"


def test_t14_files_nobody_ever_dated(shoot, monkeypatch, tmp_path):
    """Found by the speed test: a program that writes and leaves the dates alone gives every
    file its write time as its change time, on a disk that has them."""
    names = [f"E{index}.NEF" for index in range(4)]
    for name in names:
        put(shoot, name, name.encode() * 500)
        src(shoot, name).write_bytes(name.encode() * 500)
    monkeypatch.setattr(sb, "_CHANGE_TIME_NONE_MIN", 1)
    monkeypatch.setattr(sb, "_folder_times", lambda folder, real=sb._folder_times: {
        name: (size, mtime, mtime // 100 + sb._FILETIME_1970)
        for name, (size, mtime, _changed) in real(folder).items()})
    assert run(shoot) == 0 and len(notes(shoot)) == 7
    assert not sb._is_remote(str(tmp_path)) and sb._is_remote(r"\\server\share\x")


def test_t14_a_real_disk_has_them(shoot, monkeypatch):
    """Also when the files are many and only one of them has a time of its own."""
    assert run(shoot) == 0
    monkeypatch.setattr(sb, "_CHANGE_TIME_NONE_MIN", 1)
    edit(src(shoot), EDITED)
    assert run(shoot) == 1


def test_t14_a_folder_that_is_not_there():
    assert sb._folder_times(r"E:\TEMP\no such folder %d") == {}


@pytest.mark.parametrize("dated", [False, True])
def test_t15_a_source_that_cannot_be_read(shoot, monkeypatch, dated, capsys):
    assert run(shoot) == 0
    edit(src(shoot), EDITED)
    if dated:
        put(shoot, PHOTO, EDITED, 5)

    def denied(planned):
        raise PermissionError(13, "access is denied (test)")
    with monkeypatch.context() as patch:
        patch.setattr(sb, "_source_now", denied)
        assert run(shoot) == 1
        assert ("NOT READ " in log(shoot)) == (not dated) and at(shoot).read_bytes() == OLD
    assert run(shoot, "--changed", "replace") == 0 and at(shoot).read_bytes() == EDITED


@pytest.mark.parametrize("extra", [(), ("--changed", "keep")])
def test_t16_a_sidecar_updates_itself(shoot, monkeypatch, extra):
    assert run(shoot) == 0
    edit(src(shoot, SIDECAR), b"<xmp two/>")
    nothing_asked(monkeypatch)
    if extra:
        assert run(shoot, "--no-auto-update") == 1
    assert run(shoot, *extra) == 0
    assert at(shoot, SIDECAR).read_bytes() == b"<xmp two/>"


# ---- W: who answers ---------------------------------------------------------------------------------
@pytest.fixture
def two(shoot):
    """PHOTO edited without a new date, TWIN changed as photos do."""
    assert run(shoot) == 0
    edit(src(shoot), EDITED)
    put(shoot, TWIN, TWIN_NEW, 2)
    return shoot


def state(env):
    return at(env).read_bytes() == EDITED, at(env, TWIN).read_bytes() == TWIN_NEW


@pytest.mark.parametrize("extra, code, wanted", [
    ((), 1, (False, False)),
    (("--changed", "always"), 1, (False, True)),
    (("--update-changed",), 1, (False, True)),
    (("--changed", "replace"), 0, (True, True)),
    (("--changed", "keep"), 0, (False, False)),
    (("--changed", "always", "--allow-undated", "all"), 0, (True, True)),
    (("--update-changed", "--allow-undated", "{rel}"), 0, (True, True)),
    (("--changed", "always", "--allow-undated", "another.NEF"), 1, (False, True)),
    (("--changed", "always", "--allow-undated", "none"), 0, (False, True)),
    (("--update-changed", "--allow-undated", "none"), 0, (False, True)),
    (("--allow-undated", "all"), 1, (False, False))])
def test_w_nobody_there(two, monkeypatch, capsys, extra, code, wanted):
    nothing_asked(monkeypatch)
    capsys.readouterr()
    extra = [item.format(rel=f"{two.rel}/{PHOTO}".upper()) if "{rel}" in item else item
             for item in extra]
    assert run(two, *extra) == code and state(two) == wanted
    out = capsys.readouterr().out
    if code and wanted[1]:
        assert "NOT REPLACED: 1 photo changed WITHOUT A NEW DATE" in out and PHOTO in out
        assert "or with --changed replace." in out


@pytest.mark.parametrize("typed, wanted", [("", (False, False)), ("n", (False, False)),
                                           ("y", (True, True))])
def test_w_a_person_is_asked_about_both(two, monkeypatch, capsys, typed, wanted):
    prompts = answering(monkeypatch, typed, "y")
    capsys.readouterr()
    assert run(two, yes=False) == 0 and state(two) == wanted
    assert "Enter = no" in prompts[0] and "have the same size" not in capsys.readouterr().out


@pytest.mark.parametrize("flag", [("--changed", "always"), ("--update-changed",)])
@pytest.mark.parametrize("typed", ["", "y"])
def test_w_a_remembered_answer_asks_about_it_alone(two, monkeypatch, capsys, flag, typed):
    prompts = answering(monkeypatch, typed, "y")
    capsys.readouterr()
    assert run(two, *flag, yes=False) == 0 and state(two) == (typed == "y", True)
    assert len(prompts) == 2 and prompts[0].startswith("Replace it? [y/N")
    assert "!! 1 photo changed WITHOUT A NEW DATE" in capsys.readouterr().out


def test_w_together_with_an_empty_one(two, monkeypatch, capsys):
    """The two kinds no answer given for later covers, in one question."""
    put(two, TWIN, b"", 2)
    prompts = answering(monkeypatch, "y", "y")
    assert run(two, "--changed", "always", yes=False) == 0 and prompts[0].startswith("Replace them?")
    assert at(two).read_bytes() == EDITED and at(two, TWIN).read_bytes() == b""


@pytest.mark.parametrize("extra", [("--changed", "replace"), ("--changed", "keep")])
def test_w_far_too_many(two, monkeypatch, capsys, extra):
    odd_from(monkeypatch)
    assert run(two, *extra) == 1 and state(two) == (False, False)
    answering(monkeypatch, "2", "y")
    assert run(two, yes=False) == 0 and state(two) == (True, True)


def test_w_the_list_says_how(two):
    run(two)
    with open(sorted(two.logs.glob("*_changed.csv"))[-1], encoding="utf-8-sig", newline="") as handle:
        assert {os.path.basename(row["rel"]): row["how"] for row in csv.DictReader(handle)} == {
            PHOTO: "without a new date", TWIN: ""}


# ---- D: the menu, the dry run, the limit -------------------------------------------------------------
def test_d1_what_a_dry_run_reads(shoot, monkeypatch, read, capsys):
    """Its own small sum for what was touched; the files with a new date up to the whole one."""
    names = many(shoot, 6)
    assert run(shoot) == 0
    monkeypatch.setattr(sb, "CHECK_DRY_RUN_GB", 0.002)
    for name in names[:3]:
        touch(src(shoot, name))
    for name in names[3:]:
        put(shoot, name, src(shoot, name).read_bytes(), 5)
    before = catalog_bytes(shoot)
    capsys.readouterr()
    assert run(shoot, "--dry-run") == 0 and sorted(read) == names[2:]
    assert row_count(capsys.readouterr().out, TOUCHED) == "2" and catalog_bytes(shoot) == before
    read.clear()
    assert run(shoot, "--dry-run", "--check-gb", "0") == 0 and len(read) == 6


def test_d1_the_backups_jxl_in_a_dry_run(bk, monkeypatch, capsys):
    from test_pb2a import shift_dates
    for name in (TIFF, GROUP2):
        write_tiff(bk, name, 1)
    assert run_tiff(bk, "jxl") == 0
    monkeypatch.setattr(sb, "CHECK_DRY_RUN_GB", 1e-9)
    shift_dates(bk, *group_rels(bk, TIFF), *group_rels(bk, GROUP2))
    capsys.readouterr()
    assert run_tiff(bk, "jxl", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "Reading 1 files of the backup" in out
    assert row_count(out, "another date in the backup, not read yet") == "1"


@pytest.fixture
def by_menu(shoot):
    env = from_the_root(shoot)
    write_config(env, session(env), {"night": session(env, kind="backup", changed_answer="always")})
    assert talk(env, argv_=("--run-preset", "night"))[0] == 0
    return env


MENU_RUN = ((CHOOSE, "3"), ("Run which preset", "1"))
MENU_END = ((COPY_NOW, "y"), ("Run which preset", "0"), (CHOOSE, "0"))


@pytest.mark.parametrize("typed", ["", "y"])
def test_d3_the_night_finds_it_the_menu_asks_once(by_menu, typed):
    env = by_menu
    edit(src(env), EDITED)
    put(env, TWIN, TWIN_NEW, 2)
    code, screen = talk(env, argv_=("--run-preset", "night"))
    assert code == 1 and "NOT REPLACED: 1 photo changed WITHOUT A NEW DATE" in screen
    assert state(env) == (False, True)
    code, screen = talk(env, *MENU_RUN, ("Replace it? [y/N", typed), *MENU_END)
    assert "1 changed photo waits for your answer" in screen and "Reading" not in screen
    assert state(env) == (typed == "y", True) and set_aside(env)[TWIN] == [TWIN_OLD]
    assert ("Backup: done." in screen) == bool(typed)


def test_d3_what_the_copy_step_finds_nobody_has_seen(by_menu):
    """The dry run read less: the yes covers what it asked about, the rest waits one run."""
    env = by_menu
    for name, data in ((PHOTO, EDITED), (TWIN, TWIN_OLD.upper())):
        edit(src(env, name), data)
    hook = "import selective_backup\n"
    small = ("real = menu.run_backend\n"
             "def run_backend(argv, *a, **k):\n"
             "    return real(argv + (['--check-gb', '0.000001'] if '--dry-run' in argv else []), *a, **k)\n"
             "menu.run_backend = run_backend")
    code, screen = talk(env, *MENU_RUN, ("Replace it? [y/N", "y"), *MENU_END, hook=hook + small)
    assert at(env, TWIN).read_bytes() == TWIN_OLD.upper() and at(env).read_bytes() == OLD
    assert "NOT REPLACED: 1 photo changed WITHOUT A NEW DATE" in screen
    code, screen = talk(env, *MENU_RUN, ("Replace it? [y/N", "y"), *MENU_END, hook=hook + small)
    assert at(env).read_bytes() == EDITED and "Backup: done." in screen


def test_d4_the_names_go_by_a_file_that_is_removed():
    flags = menu._saw_flags(["all"], ["伊豆沼\\a [1].NEF", "b.NEF"])
    path = flags[-1][1:]
    assert flags[:3] == ["--allow-smaller", "all", "--allow-undated"]
    assert sb._undated_names([flags[-1], "c"]) == ["伊豆沼\\a [1].NEF", "b.NEF", "c"]
    menu._remove_seen_files()
    assert not os.path.exists(path) and menu._saw_flags(["none"], None)[-1] == "none"


def test_d4_a_file_that_is_not_there(shoot):
    assert run(shoot, "--allow-undated", "@" + str(shoot.root / "nothing")) == 2
    assert not shoot.dest.exists()


def test_d5_the_two_kinds_take_turns():
    items = [(index, "date", 1000 - index, 10 ** 9) for index in range(50)]
    items += [(100 + index, "time", 500 - index, 10 ** 9) for index in range(50)]
    chosen = [item[0] for item in sb._choose_reading(items, 6)]
    assert sorted(chosen) == [0, 1, 2, 100, 101, 102]
    assert len(sb._choose_reading(items, 0)) == 100
    assert [item[0] for item in sb._choose_reading(items[:1] + [(7, "time", 1, 10 ** 12)], 5)] == [0]
    assert sb._choose_reading([], 5) == []


def test_d6_one_event_touched_them_all(monkeypatch):
    at_ = 134_000_000_000_000_000
    planned = sb.PlannedFile("s", "a.nef", 75 * 10 ** 8, 0, "x")

    def said(count, compared, spread=10 ** 7, limit=50):
        found = sb._Quiet(waiting=[(planned, at_ + index * spread) for index in range(count)],
                          read_bytes=5 * 10 ** 10, seconds=500.0)
        return sb._touched_sentence(found, compared, limit)
    text = said(4000, 5000)
    assert re.search(r"Something touched most files on 20\d\d-\d\d-\d\d around \d\d:\d\d", text)
    assert "takes about 83 hours: 50 GB per run (600 runs), or once with --check-gb 0." in text
    assert said(900, 1000) is None and said(1500, 5000) is None
    assert said(4000, 5000, spread=864 * 10 ** 9) is None              # a day apart each


def test_d6_on_the_screen(shoot, monkeypatch, capsys):
    names = many(shoot, 5)
    assert run(shoot) == 0
    monkeypatch.setattr(sb, "_TOUCHED_MIN", 3)
    for name in names:
        touch(src(shoot, name))
    capsys.readouterr()
    assert run(shoot, "--check-gb", "0.002") == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "Something touched most files on 20" in out and "0.002 GB per run (4 runs)" in out


# ---- X: with the states of 3a -------------------------------------------------------------------------
def test_x2_a_copy_with_another_date_that_is_not_read(shoot, read):
    assert run(shoot) == 0
    edit(src(shoot), EDITED)
    os.utime(at(shoot), ns=(sb._db_ns(1), at(shoot).stat().st_mtime_ns + 9 * HOUR))
    assert run(shoot, "--dry-run") == 0 and read == []
    assert run(shoot, "--changed", "replace") == 0                      # P7 first, then T5
    assert at(shoot).read_bytes() == EDITED and set_aside(shoot) == {PHOTO: [OLD]}


def test_x3_both_dates_are_new(shoot):
    assert run(shoot) == 0
    put(shoot, PHOTO, OLD, 5)
    os.utime(at(shoot), ns=(0, at(shoot).stat().st_mtime_ns + 9 * HOUR))
    assert run(shoot) == 0 and date_of(at(shoot)) == 5 and set_aside(shoot) == {}
    assert rows(shoot)[f"{shoot.rel}/{PHOTO}"][2]


@pytest.mark.parametrize("known", [False, True])
def test_x5_killed_before_the_row(shoot, monkeypatch, known, read):
    """With its note left there, the next run would ask about a photo that is right."""
    assert run(shoot) == 0
    edit(src(shoot), EDITED)
    if known:
        assert run(shoot) == 1
    hook = ("real = sb._Catalog.upsert\n"
            "sb._Catalog.upsert = lambda *a, **k: END()")
    assert child(shoot, hook, *argv(shoot, "--changed", "replace")).returncode == 9
    assert at(shoot).read_bytes() == EDITED
    nothing_asked(monkeypatch)
    assert run(shoot) == 0 and restore(shoot)[0] == 0 and restored(shoot) == EDITED


def test_x6_the_copy_fails(shoot, monkeypatch):
    assert run(shoot) == 0
    edit(src(shoot), EDITED)
    with monkeypatch.context() as patch:
        patch.setattr(sb, "_land_temp", lambda *a, **k: (_ for _ in ()).throw(OSError(5, "test")))
        assert run(shoot, "--changed", "replace") == 1
    assert at(shoot).read_bytes() == OLD
    assert run(shoot) == 1 and run(shoot, "--changed", "replace") == 0


def test_x7_written_while_the_run_copies(shoot, monkeypatch, read):
    """Copied, then edited before the run ended: not noted as seen."""
    real = sb._copy_all

    def copy_all(*args, **kwargs):
        done = real(*args, **kwargs)
        edit(src(shoot), EDITED)
        return done
    with monkeypatch.context() as patch:
        patch.setattr(sb, "_copy_all", copy_all)
        assert run(shoot) == 0
    assert PHOTO.casefold() not in notes(shoot)
    assert run(shoot) == 1


def test_x8_its_change_time_moved_while_it_was_backed_up(shoot, monkeypatch, read):
    """jxl-photo's hard link beside a name with `%`: the second run reads nothing."""
    real = sb._copy_all

    def copy_all(*args, **kwargs):
        done = real(*args, **kwargs)
        link = src(shoot).with_name("beside.link")
        os.link(src(shoot), link)
        os.remove(link)
        touch(src(shoot))
        return done
    with monkeypatch.context() as patch:
        patch.setattr(sb, "_copy_all", copy_all)
        assert run(shoot) == 0
    assert read == [PHOTO]
    assert run(shoot) == 0 and read == [PHOTO]


@pytest.mark.parametrize("why", ["it cannot be read", "past the limit", "Ctrl+C"])
def test_x8_nothing_is_noted_that_was_not_read(shoot, monkeypatch, why):
    """The change time moved and the file was not read again: no note, the next run reads it."""
    real = sb._copy_all

    def copy_all(*args, **kwargs):
        done = real(*args, **kwargs)
        for name in (PHOTO, TWIN):
            touch(src(shoot, name))
        return done if why != "Ctrl+C" else done[:3] + (True,)
    with monkeypatch.context() as patch:
        patch.setattr(sb, "_copy_all", copy_all)
        if why == "it cannot be read":
            patch.setattr(sb, "_source_now", lambda planned: (_ for _ in ()).throw(OSError(5, "test")))
        run(shoot, *(("--check-gb", "1e-9") if why == "past the limit" else ()))
    left = {name for name in (PHOTO, TWIN) if name.casefold() not in notes(shoot)}
    assert len(left) == (1 if why == "past the limit" else 2) and SIDECAR.casefold() in notes(shoot)


def test_x8_the_source_went_away_after_its_copy(shoot, monkeypatch):
    real = sb._copy_all

    def copy_all(*args, **kwargs):
        done = real(*args, **kwargs)
        os.remove(src(shoot))
        return done
    monkeypatch.setattr(sb, "_copy_all", copy_all)
    assert run(shoot) == 0 and set(notes(shoot)) == {TWIN.casefold(), SIDECAR.casefold()}


def test_x_ctrl_c_keeps_the_notes_of_what_was_copied(shoot, monkeypatch, read):
    real = sb._copy_all

    def copy_all(*args, **kwargs):
        return real(*args, **kwargs)[:3] + (True,)
    with monkeypatch.context() as patch:
        patch.setattr(sb, "_copy_all", copy_all)
        assert run(shoot) == 130
    assert len(notes(shoot)) == 3 and run(shoot) == 0 and read == []


def test_x_two_disks_that_take_turns(shoot, read):
    """Two notes a file: the second disk is read once, not every time."""
    assert run(shoot) == 0
    first, second = shoot.src / "2025", shoot.root / "second"
    shutil.copytree(first, second)
    for name in (PHOTO, TWIN, SIDECAR):     # as a program that reads and writes copies them
        path = second / shoot.rel[5:] / name
        path.write_bytes(path.read_bytes())
        os.utime(path, ns=(0, src(shoot, name).stat().st_mtime_ns))

    def swap():
        os.rename(first, shoot.root / "away")
        os.rename(second, first)
        os.rename(shoot.root / "away", second)
    for turn in range(4):
        swap()
        assert run(shoot) == 0
    assert len(read) == 3


# ---- J: kept as JXL -----------------------------------------------------------------------------------
def tiff_quiet(bk, version=2, hours=None):
    """The TIFF of another version with the size and the date of the first."""
    path = bk.src / rel_of(TIFF)
    before = os.stat(path)
    text = tiff_data(TIFF, version)
    path.write_bytes(text[:before.st_size].ljust(before.st_size, b"."))
    stamp = before.st_mtime_ns if hours is None else before.st_mtime_ns + hours * HOUR
    os.utime(path, ns=(stamp, stamp))
    return path


def test_j1_an_edit_without_a_new_date(bk, capsys):
    path = write_tiff(bk, TIFF, 1)
    assert run_tiff(bk, "jxl") == 0
    before, rels = catalog_bytes(bk), group_rels(bk, TIFF)
    assert run_tiff(bk, "jxl") == 0 and catalog_bytes(bk) == before
    tiff_quiet(bk)
    count = len(calls_of(bk, TIFF))
    capsys.readouterr()
    assert run_tiff(bk, "jxl", "--update-changed") == 1 and len(calls_of(bk, TIFF)) == count
    assert "NOT REPLACED: 1 photo changed WITHOUT A NEW DATE" in capsys.readouterr().out
    assert run_tiff(bk, "jxl", "--changed", "replace") == 0 and len(calls_of(bk, TIFF)) == count + 1
    assert group_rels(bk, TIFF) == rels and set_aside(bk)
    restore_tiff(bk)
    assert (bk.out / rel_of(TIFF)).read_bytes() == path.read_bytes()
    before = catalog_bytes(bk)
    assert run_tiff(bk, "jxl") == 0 and catalog_bytes(bk) == before


def test_j1_an_edit_that_has_a_page_less(bk):
    """The JXL of the page that is gone leaves with the others: the old group is known whole."""
    path = write_tiff(bk, GROUP2, 1)
    assert run_tiff(bk, "jxl") == 0
    pages = group_rels(bk, GROUP2)
    edit(path, path.read_bytes().replace(b"PAGES=2", b"PAGES=1"))
    assert run_tiff(bk, "jxl", "--changed", "replace") == 0
    left = group_rels(bk, GROUP2)
    assert len(pages) == 2 and len(left) == 1
    assert [rel for rel in pages if (bk.dest / rel).exists()] == left
    restore_tiff(bk)
    assert (bk.out / rel_of(GROUP2)).read_bytes() == path.read_bytes()


@pytest.mark.parametrize("how", ["jxl", "copy"])
def test_j2_a_new_date_alone(bk, how, capsys):
    path = write_tiff(bk, TIFF, 1)
    assert run_tiff(bk, how) == 0
    count = len(calls_of(bk, TIFF))
    stamp = os.stat(path).st_mtime_ns + 5 * HOUR
    os.utime(path, ns=(stamp, stamp))
    assert run_tiff(bk, how) == 0 and len(calls_of(bk, TIFF)) == count and set_aside(bk) == {}
    restore_tiff(bk)
    assert os.stat(bk.out / rel_of(TIFF)).st_mtime_ns == stamp
    before = catalog_bytes(bk)
    assert run_tiff(bk, how) == 0 and catalog_bytes(bk) == before


def test_j3_kept_as_it_is_with_conversion_off(bk):
    """No JXL: compared with the copy's row, and a yes copies it although the copy there has the
    same size and date."""
    write_tiff(bk, TIFF, 1)
    assert run_tiff(bk, "jxl", "--no-convert") == 0
    old = (bk.dest / rel_of(TIFF)).read_bytes()
    path = tiff_quiet(bk)
    assert run_tiff(bk, "jxl", "--no-convert") == 1
    assert run_tiff(bk, "jxl", "--no-convert", "--changed", "replace") == 0
    assert (bk.dest / rel_of(TIFF)).read_bytes() == path.read_bytes() != old
    assert run_tiff(bk, "jxl", "--no-convert") == 0


def test_j3_a_new_date_with_conversion_off(bk):
    path = write_tiff(bk, TIFF, 1)
    assert run_tiff(bk, "jxl", "--no-convert") == 0
    stamp = os.stat(path).st_mtime_ns + 5 * HOUR
    os.utime(path, ns=(stamp, stamp))
    assert run_tiff(bk, "jxl", "--no-convert") == 0 and set_aside(bk) == {}
    assert os.stat(bk.dest / rel_of(TIFF)).st_mtime_ns == stamp
    before = catalog_bytes(bk)
    assert run_tiff(bk, "jxl", "--no-convert") == 0 and catalog_bytes(bk) == before


def test_j3_its_copy_is_gone(bk):
    """A row without a file: nothing there to compare with, it is converted as a new one."""
    write_tiff(bk, TIFF, 1)
    assert run_tiff(bk, "jxl", "--no-convert") == 0
    os.remove(bk.dest / rel_of(TIFF))
    tiff_quiet(bk)
    assert run_tiff(bk, "jxl") == 0 and (bk.dest / rel_of(TIFF + ".jxl")).exists()


def test_j3_a_new_date_and_its_conversion_fails(bk, monkeypatch):
    """The copy took the date already: it is current, not copied once more."""
    path = write_tiff(bk, TIFF, 1)
    assert run_tiff(bk, "jxl", "--no-convert") == 0
    stamp = os.stat(path).st_mtime_ns + 5 * HOUR
    os.utime(path, ns=(stamp, stamp))
    monkeypatch.setenv("FAKE_JXLPHOTO_FAIL", "exit")
    assert run_tiff(bk, "jxl") == 1 and set_aside(bk) == {} and set_aside(bk, "originals") == {}
    assert (bk.dest / rel_of(TIFF)).stat().st_mtime_ns == stamp


@pytest.mark.parametrize("known", [True, False])
def test_j5_a_kept_tiff_is_not_put_back_over_an_edit(bk, known):
    """The TIFF in originals\\ is the version before the edit: the source is copied."""
    write_tiff(bk, TIFF, 1)
    assert run_tiff(bk, "copy") == 0 and run_tiff(bk, "jxl") == 0
    assert set_aside(bk, "originals")
    path = tiff_quiet(bk)
    if known:
        run_tiff(bk, "jxl")
    run_tiff(bk, "copy", "--changed", "replace")
    assert (bk.dest / rel_of(TIFF)).read_bytes() == path.read_bytes()
    assert run_tiff(bk, "copy", "--changed", "replace") == 0


def test_j5_put_back_without_reading_when_it_is_known(bk, read, capsys):
    write_tiff(bk, TIFF, 1)
    assert run_tiff(bk, "copy") == 0 and run_tiff(bk, "jxl") == 0
    capsys.readouterr()
    assert run_tiff(bk, "copy") == 0 and read == []
    assert "1 TIFF put back" in capsys.readouterr().out


def test_j6_the_copy_waits_and_its_old_jxl_too(bk):
    write_tiff(bk, TIFF, 1)
    assert run_tiff(bk, "jxl") == 0
    jxl = bk.dest / rel_of(TIFF + ".jxl")
    kept = jxl.read_bytes()
    assert run_tiff(bk, "copy") == 0 and not jxl.exists()
    tiff_quiet(bk)
    assert run_tiff(bk, "copy", "--update-changed") == 1
    assert kept and (bk.dest / rel_of(TIFF)).read_bytes() == tiff_data(TIFF, 1)


# ---- M: the other programs ------------------------------------------------------------------------------
def test_m1_the_mirror(shoot, monkeypatch, capsys, read):
    assert mirror(shoot) == 0
    before = catalog_bytes(shoot)
    assert mirror(shoot) == 0 and catalog_bytes(shoot) == before
    edit(src(shoot), EDITED)
    put(shoot, TWIN, TWIN_OLD, 5)
    capsys.readouterr()
    assert mirror(shoot) == 1 and at(shoot).read_bytes() == OLD and date_of(at(shoot, TWIN)) == 5
    out = capsys.readouterr().out
    assert "left: changed without a new date  " in out
    assert "1 photo changed WITHOUT A NEW DATE and was left" in " ".join(out.split())
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    assert mirror(shoot, yes=False) == 0 and at(shoot).read_bytes() == EDITED
    assert "of them WITHOUT A NEW DATE (other bytes)" in capsys.readouterr().out


def test_m1_the_mirror_and_a_new_date_past_the_limit(shoot):
    """It always replaces what changed: as ever."""
    names = many(shoot, 3)
    assert mirror(shoot) == 0
    for name in names:
        put(shoot, name, src(shoot, name).read_bytes(), 5)
    assert mirror(shoot, "--check-gb", "0.002") == 0
    assert all(date_of(at(shoot, name)) == 5 for name in names)


def test_m2_the_manifest(shoot):
    import manifest_backup as mb
    manifest = shoot.root / "m.csv"
    with open(manifest, "w", encoding="utf-8-sig", newline="") as handle:
        handle.write(f"Folder,Mode,Originals\n{shoot.src / shoot.rel},2+,all\n")
    argv_ = ["--manifest", str(manifest), "--dest", str(shoot.dest), "--yes"]
    assert mb.main(argv_) == 0
    where = next(path for path in shoot.dest.rglob("*") if path.name == PHOTO)
    edit(src(shoot), EDITED)
    assert mb.main(argv_ + ["--changed", "always"]) == 1 and where.read_bytes() == OLD
    assert mb.main(argv_ + ["--changed", "always", "--allow-undated", "all"]) == 0
    assert where.read_bytes() == EDITED


@pytest.mark.parametrize("answer, wanted, code", [
    (("--changed", "replace"), EDITED, 0), (("--changed", "always", "--allow-undated", "all"), EDITED, 0),
    (("--changed", "always"), OLD, 1), (("--changed", "keep"), OLD, 0)])
def test_m4_a_resume_judges_it_again(two, monkeypatch, answer, wanted, code):
    with monkeypatch.context() as patch:
        patch.setattr(sb, "_copy_all", lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt()))
        run(two, *answer)
    nothing_asked(monkeypatch)
    assert run(two, "--resume") == code and at(two).read_bytes() == wanted


def test_m4_a_plan_with_words_that_are_none():
    header = {"tool": sb._RESUME_TOOL, "format": sb._RESUME_FORMAT, "plan_id": "x", "kind": "x",
              "version": "x", "backup_id": "x", "started": "2026-01-01T00:00:00",
              "started_utc": "2026-01-01T00:00:00+00:00", "settings": {}, "extra": {},
              "sources": [["a", "b"]], "files": 1, "open": 1, "plan_errors": 0, "errors": []}
    for words, good in ((None, True), (["all"], True), ("all", False), ([5], False)):
        header["options"] = {"allow_undated": words, "changed": "always"}
        assert (sb._plan_header_problem(header) is None) == good, words


def test_m5_a_full_verify_notes_what_it_read(shoot, read):
    assert run(shoot) == 0
    forget(shoot)
    edit(src(shoot), EDITED)
    assert run(shoot, "--verify", "quick") == 0 and notes(shoot) == {}
    assert run(shoot, "--verify", "full") == 1 and len(notes(shoot)) == 3
    assert run(shoot) == 1 and read == []
    assert run(shoot, "--changed", "replace") == 0 and at(shoot).read_bytes() == EDITED


def test_m7_a_moved_file_is_noted(shoot, read):
    assert run(shoot) == 0
    (src(shoot).parent / "sub").mkdir()
    os.rename(src(shoot), src(shoot).parent / "sub" / PHOTO)
    assert run(shoot) == 0 and "MOVE " in log(shoot)
    assert run(shoot) == 0 and read == []


def test_two_notes_and_no_more(shoot):
    assert run(shoot) == 0
    catalog = sb._Catalog(str(shoot.dest), create=True)
    for time_ in (1, 2, 3):
        catalog.note_source("k", time_, f"h{time_}")
    catalog.note_source("k", 3, "again")
    assert catalog.source_notes()["k"] == ((3, "again"), (2, "h2"))
    catalog.forget_notes("k")
    assert "k" not in catalog.source_notes()
    catalog.close()


def test_the_listing_agrees_with_the_system(shoot):
    for name in (PHOTO, TWIN, SIDECAR):
        size, mtime_ns, changed = sb._folder_times(str(src(shoot).parent))[name]
        info = os.stat(src(shoot, name))
        assert (size, mtime_ns) == (info.st_size, info.st_mtime_ns) and changed > sb._FILETIME_1970


def test_it_works_with_a_thousand_names(tmp_path):
    for index in range(1000):
        (tmp_path / f"a long name to fill the buffer several times {index:04} 伊豆沼.NEF").touch()
    assert len(sb._folder_times(str(tmp_path))) >= 1000
