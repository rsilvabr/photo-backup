"""v0.14.0-rc14, round PB-2a (plan `_AI_tools/photo-backup/261222_PB2_plan.md`, sections 3 to
5): what a backup says after a stop, and what a restore gives back.

- R (section 3.1): one file recorded twice, as its plain copy and as its JXL group. The
  restore gives the right one back (the exact bytes; of two versions, the one recorded
  last) and names the other: NOT_NEEDED (exit 0) or OTHER_VERSION (exit 1).
- G and N (section 4.1): a JXL group whose files are not the ones its rows recorded is made
  again by the next plain run, without --update-changed; a sound one never is.
- A (section 5): a copy that --no-convert made has its row after the next run.

jxl-photo is played by tests/fake_jxlphoto.py (decode gives the source's own bytes back, so
a test sees WHICH version came back). A hard kill = nothing committed after it."""
import contextlib
import csv
import io
import os
import re
import shutil
import signal
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import mirror_backup as mir
import restore_backup as rb
import selective_backup as sb

from conftest import argv_for, latest_log, make_tree, row_count, snapshot
from test_pb1_jp25 import Killed
from test_tiff_jxl import FAKE, backed, converted, db, newest_csv, under

SHOOT = "2019/190815_Film_伊豆沼_夏 [FINAL] 50%"
PHOTO = "a [1] 50%.tif"
GROUP2 = "multi [p2].tif"
JPEG = "b [2] 50%.jpg"
V1, V2 = "TIFF16 version one " * 40, "TIFF16 version two " * 40        # the same length
CONTENT = {PHOTO: (V1, V2),
           GROUP2: ("PAGES=2 " + V1, "PAGES=2 " + V2),
           JPEG: (b"\xff\xd8 jpeg version one" * 30, b"\xff\xd8 jpeg version two" * 30)}
KINDS = [PHOTO, GROUP2, JPEG]
HOUR = 3600 * 10 ** 9
DAY = 24 * HOUR


@pytest.fixture
def bk(tmp_path, monkeypatch):
    root = tmp_path / "190815 [FINAL] 50%"
    src = make_tree(root / "SRC", {f"{SHOOT}/DSC_0001.NEF": 900,
                                   f"{SHOOT}/DSC_0002.NEF": 901})
    tool = tmp_path / "jxl-photo" / "jxl_photo.py"
    tool.parent.mkdir()
    shutil.copy2(FAKE, tool)
    monkeypatch.setattr(sb, "JXLPHOTO", str(tool))
    monkeypatch.setattr(sb, "JXL_WORKERS", 2)
    monkeypatch.setattr(sb, "JXLPHOTO_SERVE", False)
    for name in [name for name in os.environ if name.startswith("FAKE_JXLPHOTO_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("FAKE_JXLPHOTO_CALLS", str(tmp_path / "calls"))
    sb._JXLPHOTO_VERSIONS.clear()
    return SimpleNamespace(root=root, src=src, dest=root / "dest", out=root / "restored",
                           calls=tmp_path / "calls", logs=tmp_path / "logs")


# ---- helpers ---------------------------------------------------------------------------------------
def rel_of(name):
    return f"{SHOOT}/{name}"


def write(bk, name, version, hours=None):
    """The source file in version 1 or 2; v2 is an hour newer (or `hours`)."""
    content = CONTENT[name][version - 1]
    path = make_tree(bk.src, {rel_of(name): content}) / rel_of(name)
    when = 1766000000 * 10 ** 9 + (hours if hours is not None else version) * HOUR
    os.utime(path, ns=(when, when))
    return path


def data(name, version):
    content = CONTENT[name][version - 1]
    return content.encode() if isinstance(content, str) else content


def run(bk, how, *extra):
    """A real run: `how` = what a TIFF and a JPEG become (jxl | copy)."""
    profile = {"jxl": ("--tiff", "jxl", "--jpeg", "jxl"), "copy": ()}[how]
    return sb.main(argv_for(bk.src / "2019", bk.dest, bk.src, "--yes", "--unexported", "copy",
                            "--export-formats", "all", *profile, *extra))


def verify(bk, how="jxl", kind="full"):
    profile = {"jxl": ("--tiff", "jxl", "--jpeg", "jxl"), "copy": ()}[how]
    return sb.main(argv_for(bk.src / "2019", bk.dest, bk.src, "--unexported", "copy",
                            "--export-formats", "all", *profile, "--verify", kind))


def restore(bk, *extra, keep=False, to=True):
    """(exit code, {own name in the backup or of the file: status}, {...: detail})."""
    if bk.out.exists() and not keep:
        shutil.rmtree(bk.out)
    code = rb.main(["--backup", str(bk.dest), "--yes", *(("--to", str(bk.out)) if to else ()),
                    *(str(item) for item in extra)])
    said, detail = {}, {}
    for row in newest_csv(bk.logs, "restore"):
        name = row["rel"].replace("\\", "/").rsplit("/", 1)[1]
        said.setdefault(name, []).append(row["status"])
        detail[name, row["status"]] = row["detail"]
    return code, said, detail


def got(bk, name):
    """Which version of the file the restore put at its name: 1, 2, other bytes, None."""
    path = bk.out / rel_of(name)
    if not path.exists():
        return None
    held = path.read_bytes()
    return next((version for version in (1, 2) if data(name, version) == held), "other")


def execute(bk, *statements):
    connection = sqlite3.connect(str(bk.dest / sb.CATALOG_FOLDER / "catalog.sqlite"))
    try:
        for statement in statements:
            connection.execute(*(statement if isinstance(statement, tuple) else (statement,)))
        connection.commit()
    finally:
        connection.close()


def key_of(name):
    return rel_of(name).replace("/", "\\").casefold()


def rows(bk):
    return {rel.replace("\\", "/"): (size, mtime_ns, sha) for rel, size, mtime_ns, sha in db(
        bk.dest, "SELECT rel, size, mtime_ns, sha256 FROM files")}


def group_rels(bk, name):
    """The rels of the JXL group of a file, by page."""
    found = [(page, rel) for rel, (source, page, *_rest) in converted(bk.dest).items()
             if source.casefold() == rel_of(name).casefold()]
    names = {rel.casefold(): rel for rel in rows(bk)}
    return [names[rel] for _page, rel in sorted(found)]


def age_group(bk, name, days=30):
    """The JXL of a file made `days` ago, as in real use (the date check cannot see
    one that is less than 2 s older)."""
    for rel in group_rels(bk, name):
        path = bk.dest / rel
        when = os.stat(path).st_mtime_ns - days * DAY
        os.utime(path, ns=(when, when))
        execute(bk, ("UPDATE files SET mtime_ns=? WHERE key=?",
                     (when, rel.replace("/", "\\").casefold())))


@contextlib.contextmanager
def stopped(monkeypatch, point, name, how="hard", nth=0):
    """A stop at `point` of the file `name`, hard (Killed: nothing is committed after it)
    or Ctrl+C:
      mid      _place_group: the old files left, before the nth new name
      named    _place_group: every new name given, no row written
      placed   _place_group returned
      undo     before _retire_undone; undoing: in it, after the nth old page left
      k4       _copy_as_is: before the nth old page leaves
      copied   _copy_as_is returned"""
    state = {"in": False, "seen": 0, "done": False}
    with monkeypatch.context() as patch:
        def stop():
            if state["done"]:
                return
            state["done"] = True
            if how == "ctrl":
                raise KeyboardInterrupt
            patch.setattr(sb._Catalog, "commit", lambda self: None)
            raise Killed()

        def wrap(where, after=None):
            real = getattr(sb, where)

            def wrapped(status, *args, **kwargs):
                state["in"] = os.path.basename(status.planned.src) == name
                try:
                    result = real(status, *args, **kwargs)
                    if state["in"] and after:
                        stop()
                    return result
                finally:
                    state["in"] = False
            patch.setattr(sb, where, wrapped)

        def nth_call(owner, attribute, matches, after=False):
            real = getattr(owner, attribute)

            def called(*args, **kwargs):
                if not state["in"] or not matches(*args):
                    return real(*args, **kwargs)
                state["seen"] += 1
                if not after and state["seen"] == nth + 1:
                    stop()
                result = real(*args, **kwargs)
                if after and state["seen"] == nth + 1:
                    stop()
                return result
            patch.setattr(owner, attribute, called)

        if point in ("mid", "named", "placed"):
            wrap("_place_group", after=point == "placed")
        if point == "mid":
            nth_call(sb, "_rename_no_clobber",
                     lambda _src, target: sb.CATALOG_FOLDER not in str(target))
        if point == "named":
            nth_call(sb._Catalog, "upsert", lambda *_args: True)
        if point in ("k4", "copied"):
            wrap("_copy_as_is", after=point == "copied")
        if point == "k4":
            nth_call(sb, "_retire_file", lambda _d, _s, rel, *_a: rel.casefold().endswith(".jxl"))
        if point in ("undo", "undoing"):
            real_undone = sb._retire_undone

            def undone(*args, **kwargs):
                if point == "undo":
                    stop()
                state["in"] = True
                return real_undone(*args, **kwargs)
            patch.setattr(sb, "_retire_undone", undone)
            if point == "undoing":
                nth_call(sb, "_retire_file", lambda *_args: True, after=True)
        yield state
    sb._STOPPING.clear()


def stop_run(bk, monkeypatch, point, name, how_to, *extra, how="hard", nth=0):
    with stopped(monkeypatch, point, name, how, nth) as state:
        if how == "ctrl":
            assert run(bk, how_to, *extra) in (1, 130)
        else:
            with pytest.raises(Killed):
                run(bk, how_to, *extra)
    assert state["done"], point


def twice_same(bk, monkeypatch, name=PHOTO, how="hard"):
    """R2: kept as JXL, `copy` now, stopped after the copy and before the JXL leaves."""
    write(bk, name, 1)
    assert run(bk, "jxl") == 0
    stop_run(bk, monkeypatch, "undo", name, "copy", how=how)
    assert {rel_of(name), *group_rels(bk, name)} <= backed(bk.dest)


def plain_newer(bk, name=PHOTO):
    """R3 without any stop: kept as JXL, changed, `copy` now, no --update-changed."""
    write(bk, name, 1)
    assert run(bk, "jxl") == 0
    write(bk, name, 2)
    assert run(bk, "copy") == 0
    assert "UNDO WAITS" in latest_log(bk.logs)
    assert {rel_of(name), rel_of(name) + ".jxl"} <= backed(bk.dest)


def jxl_newer(bk, monkeypatch, name=PHOTO):
    """R4: a plain copy, the file changed and converted while its old copy is held."""
    write(bk, name, 1)
    assert run(bk, "copy") == 0
    write(bk, name, 2)
    real = sb._retire_file

    def held(dest, stamp, rel, *args, **kwargs):
        if rel.replace("\\", "/") == rel_of(name):
            raise PermissionError(13, "the file is in use (test)")
        return real(dest, stamp, rel, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(sb, "_retire_file", held)
        assert run(bk, "jxl", "--update-changed") == 1
    assert "ERROR retiring" in latest_log(bk.logs)
    assert {rel_of(name), rel_of(name) + ".jxl"} <= backed(bk.dest)


# ---- section 3.1: one file, two records ------------------------------------------------------------
@pytest.mark.parametrize("name", KINDS)
@pytest.mark.parametrize("how", ["hard", "ctrl"])
def test_r2_the_same_file_twice_gives_the_plain_copy(bk, monkeypatch, capsys, name, how):
    twice_same(bk, monkeypatch, name, how)
    monkeypatch.setenv("FAKE_JXLPHOTO_DECODE_FAIL", "1")        # nothing is decoded at all
    capsys.readouterr()
    code, said, _detail = restore(bk)
    out = capsys.readouterr().out
    assert code == 0 and got(bk, name) == 1, said
    assert said[name] == ["RESTORED"] and said[name + ".jxl"] == ["NOT_NEEDED"]
    assert "In the backup twice, as a plain copy and as JXL: 1 file " in out
    monkeypatch.delenv("FAKE_JXLPHOTO_DECODE_FAIL")
    assert run(bk, "copy") == 0                                 # the next run finishes
    assert not group_rels(bk, name) and verify(bk, "copy") == 0


def test_r2_an_old_jxl_that_could_not_leave(bk, monkeypatch):
    """`ERROR retiring`: the run ends with exit 1, both stay; the exact copy comes back."""
    write(bk, PHOTO, 1)
    assert run(bk, "jxl") == 0
    with monkeypatch.context() as patch:
        def held(*_args, **_kwargs):
            raise PermissionError(13, "the file is in use (test)")
        patch.setattr(sb, "_retire_file", held)
        assert run(bk, "copy") == 1
    code, said, _detail = restore(bk)
    assert code == 0 and got(bk, PHOTO) == 1 and said[PHOTO + ".jxl"] == ["NOT_NEEDED"]


@pytest.mark.parametrize("name", KINDS)
def test_r3_a_changed_file_whose_older_jxl_waits(bk, name):
    """No stop at all: the most common one. rc13 gave the OLD version, by luck of the order."""
    plain_newer(bk, name)
    for _ in range(3):
        code, said, detail = restore(bk)
        assert got(bk, name) == 2 and code == 1, said
        assert said[name] == ["RESTORED"] and said[name + ".jxl"] == ["OTHER_VERSION"]
    assert "older version" in detail[name + ".jxl", "OTHER_VERSION"]
    # what the line says gives the other one, in another folder
    only = re.search(r'--only "([^"]+)"', detail[name + ".jxl", "OTHER_VERSION"]).group(1)
    code, said, _detail = restore(bk, "--only", only)
    assert code == 0 and got(bk, name) == 1, said


def test_r3_a_failed_conversion_stopped_before_the_old_jxl_leaves(bk, monkeypatch):
    write(bk, PHOTO, 1)
    assert run(bk, "jxl") == 0
    write(bk, PHOTO, 2)
    monkeypatch.setenv("FAKE_JXLPHOTO_FAIL", "exit")
    stop_run(bk, monkeypatch, "k4", PHOTO, "jxl", "--update-changed")
    code, said, _detail = restore(bk)
    assert code == 1 and got(bk, PHOTO) == 2 and said[PHOTO + ".jxl"] == ["OTHER_VERSION"]


def test_r3_recorded_last_wins_over_a_later_source_date(bk):
    """A file put back from an older copy has an older date and is the current one."""
    write(bk, PHOTO, 1, hours=50)
    assert run(bk, "jxl") == 0
    write(bk, PHOTO, 2, hours=1)
    assert run(bk, "copy") == 0
    execute(bk, ("UPDATE files SET copied_at='2026-01-01T10:00:00' WHERE key=?",
                 (key_of(PHOTO) + ".jxl",)),
            ("UPDATE files SET copied_at='2026-01-02T10:00:00' WHERE key=?", (key_of(PHOTO),)))
    code, _said, _detail = restore(bk)
    assert code == 1 and got(bk, PHOTO) == 2


@pytest.mark.parametrize("name", KINDS)
def test_r4_a_changed_file_converted_while_its_old_copy_was_held(bk, monkeypatch, capsys, name):
    """The trap: "always the plain copy" gives the older version here."""
    jxl_newer(bk, monkeypatch, name)
    capsys.readouterr()
    for _ in range(3):
        code, said, detail = restore(bk)
        assert code == 1 and got(bk, name) == 2, said
        assert sorted(said[name]) == sorted(
            ["OTHER_VERSION", "RESTORED" if name == JPEG else "RESTORED_FROM_JXL"])
    assert "In the backup in two versions: 1 file " in capsys.readouterr().out
    text = detail[name, "OTHER_VERSION"]
    assert name + ".jxl, was restored" in text
    # the plain copy shares its name with its JXL: what the line says does give it
    only = re.search(r'--only "([^"]+)" --convert-back none', text).group(1)
    code, said, _detail = restore(bk, "--only", only, "--convert-back", "none")
    assert code == 0 and got(bk, name) == 1, said


@pytest.mark.parametrize("nth", [0, 1])
def test_r5_a_jxl_group_that_lost_pages_is_not_needed(bk, monkeypatch, nth):
    """A kill inside _retire_undone, after the first page or after both (K5 and K6 of a
    file copied as it is: the test_m2_* tests of test_pbf.py)."""
    write(bk, GROUP2, 1)
    assert run(bk, "jxl") == 0
    stop_run(bk, monkeypatch, "undoing", GROUP2, "copy", nth=nth)
    code, said, _detail = restore(bk)
    assert code == 0 and got(bk, GROUP2) == 1, said
    assert said[GROUP2 + ".jxl"] == ["NOT_NEEDED"]
    assert "MISSING_IN_BACKUP" not in str(said)


@pytest.mark.parametrize("nth", [1, 2])
def test_r5b_an_older_group_that_lost_pages_is_another_version(bk, monkeypatch, nth):
    write(bk, GROUP2, 1)
    assert run(bk, "jxl") == 0
    write(bk, GROUP2, 2)
    monkeypatch.setenv("FAKE_JXLPHOTO_FAIL", "exit")
    if nth == 1:
        stop_run(bk, monkeypatch, "k4", GROUP2, "jxl", "--update-changed", nth=1)
    else:
        stop_run(bk, monkeypatch, "undoing", GROUP2, "copy", "--update-changed", nth=1)
    code, said, detail = restore(bk)
    assert code == 1 and got(bk, GROUP2) == 2, said
    text = detail[GROUP2 + ".jxl", "OTHER_VERSION"]
    assert "versions" in text and "--only" not in text


def damage(bk, rel, how):
    path = bk.dest / rel
    if how == "missing":
        path.unlink()
        return
    stat = os.stat(path)
    held = bytearray(path.read_bytes())
    held[-5] ^= 0xFF
    path.write_bytes(held)
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))


@pytest.mark.parametrize("how", ["missing", "corrupt"])
def test_r6_the_plain_copy_is_no_good_the_jxl_comes_back(bk, monkeypatch, how):
    twice_same(bk, monkeypatch)
    damage(bk, rel_of(PHOTO), how)
    code, said, detail = restore(bk)
    assert code == 1 and got(bk, PHOTO) == 1, said
    status = "MISSING_IN_BACKUP" if how == "missing" else "CORRUPT_IN_BACKUP"
    assert sorted(said[PHOTO]) == sorted([status, "RESTORED_FROM_JXL"])     # both are named
    assert "NOT_NEEDED" not in str(said)
    if how == "corrupt":
        assert f"the same file, instead of {rel_of(PHOTO)}".replace("/", "\\") in detail[
            PHOTO, "RESTORED_FROM_JXL"]


@pytest.mark.parametrize("how", ["missing", "corrupt"])
def test_r6_the_newer_one_is_no_good_the_older_one_comes_back_and_says_so(bk, how):
    plain_newer(bk)
    damage(bk, rel_of(PHOTO), how)
    code, said, detail = restore(bk)
    assert code == 1 and got(bk, PHOTO) == 1, said
    assert "older" in " ".join(detail.values()).casefold()


def test_r6_a_group_that_fails_after_the_last_plain_file(bk, monkeypatch):
    """The first choice is a JXL (R4) that fails on its worker thread when the list of
    plain files is long over: its second choice still comes."""
    jxl_newer(bk, monkeypatch)
    monkeypatch.setenv("FAKE_JXLPHOTO_DECODE_FAIL", "1")
    monkeypatch.setenv("FAKE_JXLPHOTO_SLEEP", "1")
    code, said, detail = restore(bk)
    assert code == 1 and got(bk, PHOTO) == 1, said
    assert sorted(said[PHOTO]) == ["ERROR", "RESTORED"]
    assert "AN OLDER VERSION of the file, instead of" in detail[PHOTO, "RESTORED"]


def test_r6_both_are_no_good(bk, monkeypatch):
    twice_same(bk, monkeypatch)
    damage(bk, rel_of(PHOTO), "corrupt")
    damage(bk, rel_of(PHOTO) + ".jxl", "missing")
    code, said, _detail = restore(bk)
    assert code == 1 and got(bk, PHOTO) is None
    assert sorted(said[PHOTO]) == ["CORRUPT_IN_BACKUP", "MISSING_IN_BACKUP"]


@pytest.mark.parametrize("state", ["same", "plain newer", "jxl newer"])
def test_r7_a_copy_without_a_hash_is_read(bk, monkeypatch, state):
    if state == "same":
        twice_same(bk, monkeypatch)
    elif state == "plain newer":
        plain_newer(bk)
    else:
        jxl_newer(bk, monkeypatch)
    execute(bk, ("UPDATE files SET sha256=NULL WHERE key=?", (key_of(PHOTO),)))
    code, said, _detail = restore(bk)
    assert code == (0 if state == "same" else 1), said
    assert got(bk, PHOTO) == (1 if state == "same" else 2)
    names = said[PHOTO] + said.get(PHOTO + ".jxl", [])
    assert ("NOT_NEEDED" if state == "same" else "OTHER_VERSION") in names


@pytest.mark.parametrize("state", ["plain newer", "jxl newer"])
def test_r8_no_hash_and_no_date_of_its_own_the_later_source_date(bk, monkeypatch, state):
    """An adopted copy (another program's): only the two source dates are left."""
    if state == "plain newer":
        plain_newer(bk)
    else:
        jxl_newer(bk, monkeypatch)
    execute(bk, ("UPDATE files SET sha256=NULL, copied_at=NULL WHERE key=?", (key_of(PHOTO),)))
    code, said, _detail = restore(bk)
    assert code == 1 and got(bk, PHOTO) == 2, said


def test_r9_a_file_at_the_target_is_never_overwritten(bk, monkeypatch):
    twice_same(bk, monkeypatch)
    assert restore(bk)[0] == 0
    code, said, _detail = restore(bk, keep=True)                # a second restore
    assert code == 0 and said[PHOTO] == ["ALREADY_THERE"]
    assert said[PHOTO + ".jxl"] == ["NOT_NEEDED"]
    (bk.out / rel_of(PHOTO)).write_bytes(b"somebody's own work")
    code, said, _detail = restore(bk, keep=True)
    assert code == 1 and said[PHOTO] == ["CONFLICT", "CONFLICT"]
    assert (bk.out / rel_of(PHOTO)).read_bytes() == b"somebody's own work"
    code, said, _detail = restore(bk, "--to-original", to=False)
    assert code == 0 and said[PHOTO] == ["ALREADY_THERE"]


def test_r10_only_names_the_pair_or_the_jxl_alone(bk):
    plain_newer(bk)
    rel = rel_of(PHOTO).replace("/", "\\")
    code, said, _detail = restore(bk, "--only", rel)
    assert code == 1 and got(bk, PHOTO) == 2
    assert said == {PHOTO: ["RESTORED"], PHOTO + ".jxl": ["OTHER_VERSION"]}
    code, said, _detail = restore(bk, "--only", rel + ".jxl")
    assert code == 0 and got(bk, PHOTO) == 1
    assert said == {PHOTO: ["RESTORED_FROM_JXL"]}


@pytest.mark.parametrize("how", ["none", "lossless"])
def test_r11_kept_as_jxl_both_come_back_each_under_its_name(bk, how):
    plain_newer(bk)                         # d=0.05: a lossy group
    code, said, _detail = restore(bk, "--convert-back", how)
    assert code == 0 and got(bk, PHOTO) == 2, said
    assert said[PHOTO] == ["RESTORED"] and said[PHOTO + ".jxl"] == ["RESTORED_AS_JXL"]
    assert (bk.out / (rel_of(PHOTO) + ".jxl")).exists()


def test_r12_a_group_with_a_proven_original(bk, monkeypatch):
    """The JXL replaced a TIFF copy earlier (kept in originals\\): used only when the group
    is the one that comes back."""
    write(bk, PHOTO, 1)
    assert run(bk, "copy") == 0
    assert run(bk, "jxl") == 0
    assert rel_of(PHOTO) in under(bk.dest, sb.ORIGINALS_FOLDER)
    write(bk, PHOTO, 2)
    assert run(bk, "copy") == 0             # R3
    monkeypatch.setenv("FAKE_JXLPHOTO_DECODE_FAIL", "1")
    code, said, _detail = restore(bk)
    assert code == 1 and got(bk, PHOTO) == 2
    assert said[PHOTO + ".jxl"] == ["OTHER_VERSION"] and "RESTORED_ORIGINAL" not in str(said)
    damage(bk, rel_of(PHOTO), "corrupt")
    code, said, _detail = restore(bk)
    assert code == 1 and got(bk, PHOTO) == 1
    assert sorted(said[PHOTO]) == ["CORRUPT_IN_BACKUP", "RESTORED_ORIGINAL"]


def test_r12_the_same_file_and_its_original(bk, monkeypatch):
    twice_same(bk, monkeypatch)
    # its original kept in originals\ too (put back by hand: a run would have used it)
    kept = f"{sb.CATALOG_FOLDER}/{sb.ORIGINALS_FOLDER}/261201_101010/{rel_of(PHOTO)}"
    path = make_tree(bk.dest, {kept: V1}) / kept
    sha = sb._sha256_file(str(path))
    execute(bk, ("INSERT INTO originals(key, stored_rel, source_rel, size, mtime_ns, sha256, "
                 "stored_at) VALUES(?, ?, ?, ?, ?, ?, '2026-12-01T10:10:10')",
                 (kept.replace("/", "\\").casefold(), kept.replace("/", "\\"),
                  rel_of(PHOTO).replace("/", "\\"), len(V1), os.stat(path).st_mtime_ns, sha)))
    code, said, _detail = restore(bk)
    assert code == 0 and said[PHOTO] == ["RESTORED"] and said[PHOTO + ".jxl"] == ["NOT_NEEDED"]


@pytest.mark.parametrize("state", ["same", "plain newer"])
def test_r13_no_jxlphoto_on_the_computer(bk, monkeypatch, state):
    if state == "same":
        twice_same(bk, monkeypatch)
    else:
        plain_newer(bk)
    monkeypatch.setattr(sb, "JXLPHOTO", "")
    shutil.rmtree(bk.dest / sb.CATALOG_FOLDER / "tools", ignore_errors=True)    # nor its copy
    sb._JXLPHOTO_VERSIONS.clear()
    only = rel_of(PHOTO).replace("/", "\\")
    code, said, _detail = restore(bk, "--only", only)
    assert code == (0 if state == "same" else 1), said
    assert got(bk, PHOTO) == (1 if state == "same" else 2)
    assert "NEEDS_JXLPHOTO" not in str(said)


def test_r14_a_target_inside_the_backup_is_refused_for_both(bk, monkeypatch, capsys):
    twice_same(bk, monkeypatch)
    inside = str(bk.dest / "2019" / PHOTO)
    execute(bk, ("UPDATE files SET source_path=? WHERE key IN (?, ?)",
                 (inside, key_of(PHOTO), key_of(PHOTO) + ".jxl")))
    before = snapshot(bk.dest)
    capsys.readouterr()
    code, said, _detail = restore(bk, "--to-original", "--only",
                                  rel_of(PHOTO).replace("/", "\\"), to=False)
    assert "In the backup twice" not in capsys.readouterr().out
    assert code == 1 and said[PHOTO] == ["REFUSED", "REFUSED"]
    assert snapshot(bk.dest) == before


def test_r_the_counts_and_the_space_are_of_what_is_written(bk, monkeypatch, capsys):
    twice_same(bk, monkeypatch)
    capsys.readouterr()
    code, _said, _detail = restore(bk, "--dry-run")
    out = capsys.readouterr().out
    assert code == 0 and "selected 3" in out, out               # the photo and the two RAW
    assert "RESTORE 3 / " in out
    rows_ = {row["rel"].replace("\\", "/"): row["status"] for row in newest_csv(bk.logs, "restore")}
    assert rows_[rel_of(PHOTO) + ".jxl"] == "NOT_NEEDED" and not bk.out.exists()


def test_r_a_dry_run_says_what_the_real_one_will(bk):
    plain_newer(bk)
    code, said, _detail = restore(bk, "--dry-run")
    assert code == 1 and said[PHOTO + ".jxl"] == ["OTHER_VERSION"] and not bk.out.exists()


def test_r_ctrl_c_while_a_second_choice_waits(bk, monkeypatch, capsys):
    """Ctrl+C on the item after a first choice that failed: exit 130, what came back is
    in the list, nothing half made, the backup only read; the next restore is whole."""
    twice_same(bk, monkeypatch)
    before = snapshot(bk.dest)
    damage(bk, rel_of(PHOTO), "corrupt")
    real = rb._run_group
    calls = []

    def pressed(group, *args, **kwargs):
        calls.append(group.rel)
        time.sleep(0.3)                 # the main thread waits for it by now
        signal.raise_signal(signal.SIGINT)
        return real(group, *args, **kwargs)
    monkeypatch.setattr(rb, "_run_group", pressed)
    code, said, _detail = restore(bk)
    assert code == 130 and calls
    assert said[PHOTO][0] == "CORRUPT_IN_BACKUP"
    assert not [path for path in bk.out.rglob("*") if ".restoring_" in path.name]
    monkeypatch.setattr(rb, "_run_group", real)
    sb._STOPPING.clear()
    code, _said, _detail = restore(bk)
    assert code == 1 and got(bk, PHOTO) == 1
    assert set(snapshot(bk.dest)) == set(before)
