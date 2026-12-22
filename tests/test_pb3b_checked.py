"""v0.14.1, round PB-3b: what the check of round PB-3a found. K1 to K9: a file kept as JXL whose
newest sound version in the backup is its PLAIN copy; the minors after them."""
import contextlib
import os
import sqlite3

import pytest

import selective_backup as sb

from conftest import row_count
from pb3a_kit import (HOUR, PHOTO, SIDECAR, TWIN, answering, at, from_the_root, log, put, run, session,
                      set_aside, shoot, talk, write_config)  # noqa: F401
from test_pb2a import (GROUP2, JPEG, PHOTO as TIFF, bk, calls_of, data, group_rels, rel_of, restore,
                       got, run as run_tiff, write)  # noqa: F401
from test_pb3a_ask import CHOOSE, COPY_NOW, nothing_asked
from test_pb3b_quiet import catalog_bytes, edit, src

WAITS = "changed on the source, NOT copied"


def later(bk, seconds=60):
    """The rows that are there now were written `seconds` ago."""
    with contextlib.closing(sqlite3.connect(bk.dest / sb.CATALOG_FOLDER / "catalog.sqlite")) as conn, conn:
        conn.execute("UPDATE files SET copied_at = strftime('%Y-%m-%dT%H:%M:%S', copied_at, ?)",
                     (f"-{seconds} seconds",))


def new_source(bk, name, how):
    """The source after the backup: changed, or EMPTY."""
    path = write(bk, name, 2, hours=9)
    if how == "EMPTY":
        path.write_bytes(b"")
        os.utime(path, ns=(path.stat().st_atime_ns, 1766000000 * 10 ** 9 + 9 * HOUR))
    else:
        path.write_bytes(path.read_bytes() + b" and longer")
        os.utime(path, ns=(path.stat().st_atime_ns, 1766000000 * 10 ** 9 + 9 * HOUR))
    return path


@pytest.fixture
def newer_copy(bk):
    """Version 1 kept as JXL; the line was plain for a while: a newer PLAIN copy (version 2) beside it."""
    write(bk, TIFF, 1)
    assert run_tiff(bk, "jxl") == 0
    later(bk)
    write(bk, TIFF, 2)
    run_tiff(bk, "copy")
    bk.copy, bk.jxl = bk.dest / rel_of(TIFF), bk.dest / group_rels(bk, TIFF)[0]
    assert bk.copy.read_bytes() == data(TIFF, 2) and bk.jxl.exists()
    return bk


@pytest.mark.parametrize("source", ["changed", "EMPTY"])
@pytest.mark.parametrize("jxl", ["gone", "cut", "whole"])
def test_k1_a_sound_newer_copy_beside_a_damaged_jxl(newer_copy, monkeypatch, jxl, source, capsys):
    """(a) `broken` won over "changed": the only sound copy left without a question."""
    bk = newer_copy
    if jxl == "gone":
        bk.jxl.unlink()
    elif jxl == "cut":
        bk.jxl.write_bytes(bk.jxl.read_bytes()[:-20])
    path = new_source(bk, TIFF, source)
    nothing_asked(monkeypatch)
    capsys.readouterr()
    assert run_tiff(bk, "jxl") == 1 and bk.copy.read_bytes() == data(TIFF, 2)
    assert row_count(capsys.readouterr().out, WAITS) == "1"
    assert run_tiff(bk, "jxl", "--changed", "always") == (1 if source == "EMPTY" else 0)
    if source == "EMPTY":
        assert bk.copy.read_bytes() == data(TIFF, 2)
        restore(bk)
        assert got(bk, TIFF) == 2
    else:
        assert not bk.copy.exists() and data(TIFF, 2) in set_aside(bk, "originals")[TIFF]
        restore(bk)
        assert (bk.out / rel_of(TIFF)).read_bytes() == path.read_bytes()


def test_k2_the_source_is_the_copy_and_the_jxl_is_gone(newer_copy, monkeypatch):
    """Nothing changed: the JXL is made of the recorded bytes, no question."""
    newer_copy.jxl.unlink()
    nothing_asked(monkeypatch)
    assert run_tiff(newer_copy, "jxl") == 0 and newer_copy.jxl.exists() and not newer_copy.copy.exists()
    restore(newer_copy)
    assert got(newer_copy, TIFF) == 2


def test_k2_and_it_was_edited_without_a_new_date(newer_copy, monkeypatch):
    newer_copy.jxl.unlink()
    path = newer_copy.src / rel_of(TIFF)
    edit(path, data(TIFF, 2).upper())
    nothing_asked(monkeypatch)
    assert run_tiff(newer_copy, "jxl", "--update-changed") == 1
    assert newer_copy.copy.read_bytes() == data(TIFF, 2) and not newer_copy.jxl.exists()
    assert run_tiff(newer_copy, "jxl", "--changed", "replace") == 0 and newer_copy.jxl.exists()


def test_k3_the_source_went_back_to_the_jxls_version(newer_copy, monkeypatch):
    """The JXL is current, the copy is NEWER: it does not leave in silence."""
    write(newer_copy, TIFF, 1)
    nothing_asked(monkeypatch)
    assert run_tiff(newer_copy, "jxl") == 1 and newer_copy.copy.read_bytes() == data(TIFF, 2)
    assert run_tiff(newer_copy, "jxl", "--changed", "replace") == 0 and not newer_copy.copy.exists()
    assert set_aside(newer_copy, "originals") == {TIFF: [data(TIFF, 2)]}
    restore(newer_copy)
    assert got(newer_copy, TIFF) == 1


@pytest.fixture
def copy_only(bk):
    """A line kept as JXL whose file is there as it is (--no-convert; as JP-25 TIFFs for good)."""
    write(bk, TIFF, 1)
    assert run_tiff(bk, "jxl", "--no-convert") == 0
    later(bk)
    bk.copy = bk.dest / rel_of(TIFF)
    return bk


def redate(path, hours=99):
    os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + hours * HOUR))


@pytest.mark.parametrize("how", ["--no-convert", None])
def test_k4_only_its_date_was_changed(copy_only, monkeypatch, how):
    """(b) A cloned disk: read once, the date goes back; it counted as a new file."""
    bk = copy_only
    redate(bk.copy)
    nothing_asked(monkeypatch)
    extra = (how,) if how else ()
    assert run_tiff(bk, "jxl", "--dry-run", *extra) == 0
    assert run_tiff(bk, "jxl", *extra) == 0 and set_aside(bk) == {}
    if how:
        assert bk.copy.stat().st_mtime_ns == (bk.src / rel_of(TIFF)).stat().st_mtime_ns
        before = catalog_bytes(bk)
        assert run_tiff(bk, "jxl", *extra) == 0 and catalog_bytes(bk) == before
    restore(bk)
    assert got(bk, TIFF) == 1


@pytest.mark.parametrize("source", ["changed", "EMPTY"])
@pytest.mark.parametrize("how", ["--no-convert", None])
def test_k5_its_date_and_the_source_changed(copy_only, monkeypatch, source, how):
    bk = copy_only
    redate(bk.copy)
    new_source(bk, TIFF, source)
    nothing_asked(monkeypatch)
    extra = (how,) if how else ()
    assert run_tiff(bk, "jxl", *extra) == 1 and bk.copy.read_bytes() == data(TIFF, 1)
    assert not list(bk.dest.rglob("*.jxl"))
    restore(bk)
    assert got(bk, TIFF) == 1


@pytest.mark.parametrize("source", ["the same", "touched", "changed", "EMPTY"])
@pytest.mark.parametrize("damage", ["cut", "rotten"])
def test_k6_the_copy_is_damaged(copy_only, monkeypatch, damage, source):
    """Nothing sound to protect: made again -- not from an EMPTY source."""
    bk = copy_only
    bk.copy.write_bytes(data(TIFF, 1)[:-9] if damage == "cut" else data(TIFF, 1).upper())
    redate(bk.copy)
    held = bk.copy.read_bytes()
    if source == "touched":             # a new date and the recorded bytes: still damaged
        redate(bk.src / rel_of(TIFF), 5)
    elif source != "the same":
        new_source(bk, TIFF, source)
    nothing_asked(monkeypatch)
    if source == "EMPTY":
        assert run_tiff(bk, "jxl", "--changed", "always") == 1 and bk.copy.read_bytes() == held
        return
    assert run_tiff(bk, "jxl") == 0 and not bk.copy.exists()
    restore(bk)
    assert (bk.out / rel_of(TIFF)).read_bytes() == (bk.src / rel_of(TIFF)).read_bytes()


def test_k7_past_the_limit(copy_only, monkeypatch, capsys):
    bk = copy_only
    write(bk, GROUP2, 1)
    assert run_tiff(bk, "jxl", "--no-convert") == 0
    for name in (TIFF, GROUP2):
        redate(bk.dest / rel_of(name))
    nothing_asked(monkeypatch)
    capsys.readouterr()
    assert run_tiff(bk, "jxl", "--no-convert", "--check-gb", "1e-9") == 0
    assert row_count(capsys.readouterr().out, "another date in the backup, not read yet") == "1"
    assert run_tiff(bk, "jxl", "--no-convert") == 0 and set_aside(bk) == {}


@pytest.mark.parametrize("lost", [0, 1])
@pytest.mark.parametrize("extra", [(), ("--changed", "always")])
def test_k8_one_page_is_gone_and_the_source_is_empty(bk, monkeypatch, lost, extra):
    """(c) The page that is left went to versions\\, the empty file took its place."""
    write(bk, GROUP2, 1)
    assert run_tiff(bk, "jxl") == 0
    pages = [bk.dest / rel for rel in group_rels(bk, GROUP2)]
    pages[lost].unlink()
    new_source(bk, GROUP2, "EMPTY")
    nothing_asked(monkeypatch)
    assert run_tiff(bk, "jxl", *extra) == 1 and pages[1 - lost].exists()
    assert not (bk.dest / rel_of(GROUP2)).exists() and set_aside(bk) == {}
    assert run_tiff(bk, "jxl", "--changed", "keep") == 1        # damaged in both places


def test_k8_all_its_pages_are_gone(bk):
    """Nothing is there to protect: as a new file."""
    write(bk, GROUP2, 1)
    assert run_tiff(bk, "jxl") == 0
    for rel in group_rels(bk, GROUP2):
        (bk.dest / rel).unlink()
    new_source(bk, GROUP2, "changed")
    assert run_tiff(bk, "jxl") == 0


@pytest.mark.parametrize("answer", [(), ("--changed", "replace")])
def test_k9_touched_not_read_yet_and_converted(copy_only, monkeypatch, answer):
    """The limit is used up; the conversion reads the source anyway: other bytes than the
    recorded ones do not take the place of the copy."""
    bk = copy_only
    write(bk, JPEG, 1)
    assert run_tiff(bk, "jxl", "--no-convert") == 0
    for name in (TIFF, JPEG):
        path = bk.src / rel_of(name)
        edit(path, path.read_bytes().upper())
    monkeypatch.setattr(sb, "_choose_reading", lambda candidates, limit: [])
    copy, jpeg = bk.copy, bk.dest / rel_of(JPEG)
    code = run_tiff(bk, "jxl", *answer)
    if answer:
        assert code == 0 and not copy.exists() and not jpeg.exists()
        return
    assert code == 1 and copy.read_bytes() == data(TIFF, 1) and jpeg.read_bytes() == data(JPEG, 1)
    monkeypatch.undo()


# ---- the minors ------------------------------------------------------------------------------------
def test_minor1_the_source_is_the_older_one(shoot, monkeypatch, capsys):
    put(shoot, PHOTO, b"the newer version " * 200, 9)
    assert run(shoot) == 0
    put(shoot, PHOTO, b"the older one, not so short " * 100, 1)
    prompts = answering(monkeypatch, "", "y")
    capsys.readouterr()
    assert run(shoot, yes=False) == 0 and "Enter = no" in prompts[0]
    out = capsys.readouterr().out
    assert "It is OLDER on the source than in the backup, which then holds the NEWER version." in out
    assert "OLD version:" not in out and "OTHER version:" in out
    assert at(shoot).read_bytes().startswith(b"the newer")


@pytest.mark.parametrize("state", ["changed", "damaged", "sidecar"])
def test_minor2_3_0_days_and_nobody_there(shoot, monkeypatch, capsys, state):
    """The new photos are copied, what would have to be deleted is left, exit 1. It ended with 2,
    every night, and nothing was copied."""
    assert run(shoot) == 0
    old = at(shoot).read_bytes()
    if state == "changed":
        put(shoot, PHOTO, b"photo two, longer " * 300, 2)
    elif state == "damaged":
        put(shoot, PHOTO, b"cut", 5, shoot.dest)
    else:
        put(shoot, SIDECAR, b"<xmp two, longer/>", 2)
    put(shoot, "NEW.NEF", b"new")
    nothing_asked(monkeypatch)
    capsys.readouterr()
    extra = ("--versions-keep-days", "0", "--changed", "always")
    assert run(shoot, *extra) == 1 and at(shoot, "NEW.NEF").exists() and set_aside(shoot) == {}
    out = capsys.readouterr().out
    name = SIDECAR if state == "sidecar" else PHOTO
    assert "NOT REPLACED (0 days): 1 file as they are" in out and name in out
    assert "LEFT (0 DAYS)" in log(shoot)
    assert at(shoot).read_bytes() == (b"cut" if state == "damaged" else old)
    prompts = answering(monkeypatch, "1", "y")
    assert run(shoot, *extra, yes=False) == 0 and prompts[0].startswith("To go on, type 1")
    assert at(shoot, name).read_bytes() == src(shoot, name).read_bytes() and set_aside(shoot) == {}


def test_minor2_3_what_is_kept_already_is_not_deleted_by_the_night(shoot, monkeypatch, capsys):
    assert run(shoot) == 0
    put(shoot, PHOTO, b"photo two, longer " * 300, 2)
    assert run(shoot, "--changed", "always") == 0 and set_aside(shoot)
    put(shoot, "NEW.NEF", b"new")
    capsys.readouterr()
    assert run(shoot, "--versions-keep-days", "0") == 1 and set_aside(shoot)
    assert at(shoot, "NEW.NEF").exists() and "Not deleted: 1 files already" in capsys.readouterr().out


def test_minor2_a_line_that_becomes_jxl_waits_whole(bk):
    """ORIGINALS_KEEP_DAYS = 0: the TIFF copy would be deleted once its JXL is there."""
    write(bk, TIFF, 1)
    assert run_tiff(bk, "copy") == 0
    assert run_tiff(bk, "jxl", "--originals-keep-days", "0") == 1
    assert (bk.dest / rel_of(TIFF)).exists() and calls_of(bk, TIFF) == []


def test_minor2_the_menu_says_so(shoot):
    env = from_the_root(shoot)
    write_config(env, session(env), {"night": session(env, kind="backup")}, versions_keep_days="0")
    assert talk(env, argv_=("--run-preset", "night"))[0] == 0
    put(env, TWIN, b"THE TWIN, longer " * 300, 2)
    _code, screen = talk(env, (CHOOSE, "3"), ("Run which preset", "1"), ("Replace it?", "always"),
                         (COPY_NOW, "y"), ("type 1", "1"), ("Proceed?", "y"), ("Run which preset", "0"),
                         (CHOOSE, "0"))
    assert "you still type their number" in screen and "leaves the changed ones for you" in screen
    put(env, TWIN, b"the twin, once more " * 300, 3)
    code, screen = talk(env, argv_=("--run-preset", "night"))
    assert code == 1 and "NOT REPLACED (0 days)" in screen
    assert "1 changed photo waits for your answer" in talk(env, (CHOOSE, "0"))[1]


def test_minor4_an_older_jxl_of_a_photo_now_under_half(bk, capsys):
    """One truth: --update-changed does not set it aside, and what does is named."""
    write(bk, TIFF, 1)
    assert run_tiff(bk, "jxl") == 0
    jxl = bk.dest / group_rels(bk, TIFF)[0]
    later(bk)
    path = write(bk, TIFF, 2)
    path.write_bytes(b"small")
    run_tiff(bk, "copy")
    capsys.readouterr()
    assert run_tiff(bk, "copy", "--update-changed") == 0 and jxl.exists()
    out, said = capsys.readouterr().out, log(bk)
    assert row_count(out, "JXL of a photo now under half: waits (--allow-smaller)") == "1"
    word = said[said.index('--allow-smaller "') + len('--allow-smaller "'):].split('"')[0]
    assert run_tiff(bk, "copy", "--update-changed", "--allow-smaller", word) == 0 and not jxl.exists()


def test_minor5_the_question_is_about_the_newest_copy(newer_copy, monkeypatch, capsys):
    """Less than half of the copy, more than half of the older JXL's source, or the reverse."""
    path = newer_copy.src / rel_of(TIFF)
    path.write_bytes(data(TIFF, 2) * 5)
    os.utime(path, ns=(0, 1766000000 * 10 ** 9 + 5 * HOUR))
    assert run_tiff(newer_copy, "copy", "--changed", "replace") == 0
    path.write_bytes(data(TIFF, 2) * 2)
    os.utime(path, ns=(0, 1766000000 * 10 ** 9 + 7 * HOUR))
    capsys.readouterr()
    for profile in ("copy", "jxl"):
        assert run_tiff(newer_copy, profile, "--changed", "always") == 1
        assert "now EMPTY or less than half" in capsys.readouterr().out
    assert newer_copy.copy.read_bytes() == data(TIFF, 2) * 5


def test_minor7_one_photo(shoot):
    env = from_the_root(shoot)
    write_config(env, session(env, changed_answer="always"))
    from test_pb3a_ask import SAVE, USE
    assert talk(env, (CHOOSE, "1"), (USE, "y"), (COPY_NOW, "y"), (SAVE, "n"), (CHOOSE, "0"))[0] == 0
    put(env, PHOTO, b"photo two, longer " * 300, 2)
    screen = talk(env, (CHOOSE, "1"), (USE, "y"), (COPY_NOW, "y"), (SAVE, "n"), (CHOOSE, "0"))[1]
    assert "1 changed photo is replaced (remembered: always)." in screen


def test_minor9_a_file_that_appears_at_the_copys_place(bk, monkeypatch):
    """0 days, --no-convert: another program's file was deleted with the old copy."""
    write(bk, TIFF, 1)
    assert run_tiff(bk, "jxl", "--no-convert") == 0
    new_source(bk, TIFF, "changed")
    copy = bk.dest / rel_of(TIFF)
    real = sb._write_temp

    def then(planned, tmp, *args):
        real(planned, tmp, *args)
        if tmp.startswith(str(copy)):
            copy.write_bytes(b"somebody's file")
    monkeypatch.setattr(sb, "_write_temp", then)
    keeper = sb._SetAside({"versions": 9, "originals": 9})
    monkeypatch.setattr(sb, "_SetAside", lambda at_once=None, real=sb._SetAside: (
        keeper if at_once is not None else real()))
    assert run_tiff(bk, "jxl", "--no-convert", "--changed", "replace") == 0
    kept = {**set_aside(bk), **set_aside(bk, "originals")}
    assert [b"somebody's file"] in kept.values()


def test_minor10_nothing_changed_nothing_counted(monkeypatch):
    planned = sb.PlannedFile("s", "a.nef", 1, 0, "x")
    args = sb._build_parser().parse_args(["--source", "s", "--dest", "d"])
    facts = sb._changed_facts([sb.FileStatus(planned, "d", sb.ST_UP_TO_DATE)], args)
    assert facts.count == 0 and not facts.odd
