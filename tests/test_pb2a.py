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
WHEN = 1766000000 * 10 ** 9 + 234_567_800   # with a fraction, as real dates have (v0.14.1-rc3)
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
    when = WHEN + (hours if hours is not None else version) * HOUR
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


def third_version(bk, hour, name=PHOTO):
    """Another program: a third version in the source AND over the plain copy."""
    path = bk.src / rel_of(name)
    path.write_bytes(b"TIFF16 version three" * 50)
    os.utime(path, ns=(WHEN + hour * HOUR,) * 2)
    shutil.copy2(path, bk.dest / rel_of(name))
    return path


def came_back(bk, path, name=PHOTO):
    return (bk.out / rel_of(name)).read_bytes() == path.read_bytes()


def stamps(bk):
    """{name: copied_at} of the plain copies and the JXL."""
    return {rel.replace("\\", "/").rsplit("/", 1)[1]: when for rel, when in db(
        bk.dest, "SELECT rel, copied_at FROM files")}


@pytest.mark.parametrize("hours", [8, -10, 0])
@pytest.mark.parametrize("before", ["jxl last", "copy last"])
def test_r8_a_refreshed_copy_is_the_current_version(bk, monkeypatch, before, hours):
    """Another program writes over the plain copy while a JXL of another version waits:
    the row is of new bytes, recorded now, whatever the file's own date (`hours` against
    the JXL's source) and whatever was recorded last before. The old copied_at gave the
    old JXL back."""
    old, new = "2026-01-01T10:00:00", "2026-01-02T10:00:00"
    if before == "jxl last":
        jxl_newer(bk, monkeypatch)
    else:
        plain_newer(bk)
        old, new = new, old
    execute(bk, ("UPDATE files SET copied_at=? WHERE key=?", (old, key_of(PHOTO))),
            ("UPDATE files SET copied_at=? WHERE key=?", (new, key_of(PHOTO) + ".jxl")))
    path = third_version(bk, (2 if before == "jxl last" else 1) + hours)
    for _ in range(2):                              # and a second run changes nothing
        assert run(bk, "copy") == 0
        code, said, _detail = restore(bk)
        assert code == 1 and came_back(bk, path), said
        assert "OTHER_VERSION" in str(said)
    assert mirror(bk, "copy") == 0                  # the old JXL leaves, no pair is left
    assert not group_rels(bk, PHOTO)
    assert restore(bk)[0] == 0 and came_back(bk, path)


@pytest.mark.parametrize("hours", [8, -10, 0])
def test_r8_a_first_adoption_is_the_current_version(bk, hours):
    """The plain copy had no row at all (decision of 2026-12-22: recorded now; the plan
    said the later source date, which gave an old JXL back when an old file was put back)."""
    write(bk, PHOTO, 1)
    assert run(bk, "jxl") == 0
    execute(bk, ("UPDATE files SET copied_at='2026-01-02T10:00:00' WHERE key=?",
                 (key_of(PHOTO) + ".jxl",)))
    path = third_version(bk, 1 + hours)
    assert run(bk, "copy") == 0
    code, said, _detail = restore(bk)
    assert code == 1 and came_back(bk, path), said


def test_r8_an_adoption_without_a_jxl(bk):
    write(bk, PHOTO, 1)
    assert run(bk, "copy") == 0
    execute(bk, "UPDATE files SET copied_at='2026-01-02T10:00:00'")
    held = db(bk.dest, "SELECT * FROM files ORDER BY key")
    assert run(bk, "copy") == 0                     # the same file: its row is not touched
    assert db(bk.dest, "SELECT * FROM files ORDER BY key") == held
    path = third_version(bk, 9)
    assert run(bk, "copy") == 0
    refreshed = stamps(bk)
    assert refreshed[PHOTO] > "2026-01-02T10:00:00"
    assert refreshed["DSC_0001.NEF"] == "2026-01-02T10:00:00"
    execute(bk, ("UPDATE files SET copied_at='2026-01-03T10:00:00' WHERE key=?", (key_of(PHOTO),)))
    assert run(bk, "copy") == 0                     # recorded once, not every run
    assert stamps(bk)[PHOTO] == "2026-01-03T10:00:00"
    assert restore(bk)[0] == 0 and came_back(bk, path) and verify(bk, "copy") == 0


@pytest.mark.parametrize("hours", [8, -10, 0])
def test_r8_a_backup_whose_catalog_was_deleted(bk, hours):
    """An old JXL and the plain copy are both on the disk, and no row at all."""
    write(bk, PHOTO, 1)
    assert run(bk, "jxl") == 0
    path = third_version(bk, 1 + hours)
    for item in (bk.dest / sb.CATALOG_FOLDER).glob("catalog.sqlite*"):
        item.unlink()
    assert run(bk, "copy") == 0
    assert stamps(bk)[PHOTO]
    code, said, _detail = restore(bk)
    assert code == 0 and came_back(bk, path), said
    assert run(bk, "jxl") == 0 and run(bk, "jxl") == 0
    assert restore(bk)[0] == 0 and came_back(bk, path) and verify(bk) == 0


@pytest.mark.parametrize("case", ["no convert", "failed conversion", "left out"])
def test_r8_what_a_run_adopts_is_like_the_source(bk, monkeypatch, case):
    """The premise of "recorded now", for the callers that cut the .jxl off the name."""
    path = write(bk, PHOTO, 1)
    (bk.dest / SHOOT).mkdir(parents=True)
    shutil.copy2(path, bk.dest / rel_of(PHOTO))
    if case == "failed conversion":
        monkeypatch.setenv("FAKE_JXLPHOTO_FAIL", "exit")
    if case == "left out":
        monkeypatch.setenv("FAKE_JXLPHOTO_LEFT_OUT", PHOTO)
    seen = []
    real = sb._Catalog.adopt

    def adopt(self, planned, *args, **kwargs):
        source, there = os.stat(planned.src), os.stat(bk.dest / planned.rel)
        seen.append(os.path.basename(planned.rel))
        assert (there.st_size, there.st_mtime_ns) == (source.st_size, source.st_mtime_ns)
        return real(self, planned, *args, **kwargs)
    monkeypatch.setattr(sb._Catalog, "adopt", adopt)
    run(bk, "jxl", *(("--no-convert",) if case == "no convert" else ()))
    assert PHOTO in seen and stamps(bk)[PHOTO]


@pytest.mark.parametrize("kind", ["like the source", "right bytes, another date", "foreign bytes"])
def test_verify_full_records_a_file_without_a_row_only_with_proof(bk, kind):
    """Changed on purpose in v0.14.1 (option D): until then --verify full recorded ANY file
    without a row, and foreign bytes of the source's size came back from a restore."""
    write(bk, PHOTO, 1)
    assert run(bk, "copy") == 0
    execute(bk, ("DELETE FROM files WHERE key=?", (key_of(PHOTO),)))
    there = bk.dest / rel_of(PHOTO)
    if kind == "foreign bytes":
        there.write_bytes(b"#" * len(V1))
    if kind != "like the source":
        os.utime(there, ns=(1700000000 * 10 ** 9,) * 2)
    foreign = kind == "foreign bytes"
    assert verify(bk, "copy") == int(foreign)
    assert (f"{'DEST_DIFFERS' if foreign else 'HASH_FILLED'} {rel_of(PHOTO)}".replace("/", "\\")
            in latest_log(bk.logs))
    code, said, _detail = restore(bk)
    if foreign:
        assert rel_of(PHOTO) not in rows(bk)
        assert code == 1 and got(bk, PHOTO) is None and said[PHOTO] == ["UNRECORDED"]
        return
    size, mtime_ns, sha = rows(bk)[rel_of(PHOTO)]
    source = os.stat(bk.src / rel_of(PHOTO))
    assert (size, mtime_ns) == (source.st_size, sb._db_ns(source.st_mtime_ns))
    assert sha and stamps(bk)[PHOTO]
    assert code == 0 and got(bk, PHOTO) == 1 and said[PHOTO] == ["RESTORED"]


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


# ---- section 4.1: a JXL group and its rows, one replacement stopped at each point ------------------
def group_run(bk, monkeypatch, name, change, point, nth=0, how="hard"):
    """Kept as JXL a month ago; made again (another version of the source, or an older
    jxl-photo's: --reconvert-older), stopped at `point`."""
    write(bk, name, 1)
    if change == "older tool":
        monkeypatch.setenv("FAKE_JXLPHOTO_VERSION", "2.31.2")
        sb._JXLPHOTO_VERSIONS.clear()
    assert run(bk, "jxl") == 0
    monkeypatch.delenv("FAKE_JXLPHOTO_VERSION", raising=False)
    sb._JXLPHOTO_VERSIONS.clear()
    age_group(bk, name)
    old = group_rels(bk, name)
    if change == "changed":
        write(bk, name, 2)
        extra = ("--update-changed",)
    else:
        extra = ("--reconvert-older",)
    stop_run(bk, monkeypatch, point, name, "jxl", *extra, how=how, nth=nth)
    return old


def mended(bk, name, version, converted_again=1):
    """The next plain run mends (exit 0), the one after does nothing, the full verify and
    the restore are clean."""
    before = len(calls_of(bk, name))
    assert run(bk, "jxl") == 0
    log = latest_log(bk.logs)
    assert len(calls_of(bk, name)) - before == converted_again, log
    assert ("JXL DAMAGED OR MISSING" in log) == bool(converted_again), log
    assert run(bk, "jxl") == 0
    assert len(calls_of(bk, name)) - before == converted_again
    assert "JXL DAMAGED OR MISSING" not in latest_log(bk.logs)
    assert verify(bk) == 0
    code, said, _detail = restore(bk)
    assert code == 0 and got(bk, name) == version, said


def calls_of(bk, name):
    import json
    calls = [json.loads(path.read_text(encoding="utf-8")) for path in bk.calls.glob("*.json")]
    return [call for call in calls if call[0] in ("encode", "transcode") and len(call) > 1
            and os.path.basename(call[1]) == name and "--format" not in call]


CHANGES = [(name, change) for name in KINDS for change in ("changed", "older tool")
           if (name, change) != (JPEG, "older tool")]          # a JPEG is never made again


@pytest.mark.parametrize("name,change", CHANGES)
def test_g0_stopped_before_the_old_files_leave(bk, monkeypatch, name, change):
    """Temps only: nothing of the backup changed; the plain run finds it healthy."""
    write(bk, name, 1)
    monkeypatch.setenv("FAKE_JXLPHOTO_VERSION", "2.31.2")
    sb._JXLPHOTO_VERSIONS.clear()
    assert run(bk, "jxl") == 0
    monkeypatch.delenv("FAKE_JXLPHOTO_VERSION")
    sb._JXLPHOTO_VERSIONS.clear()
    age_group(bk, name)
    if change == "changed":
        write(bk, name, 2)
    real = sb._write_jxl_temp

    def killed(*args, **kwargs):
        real(*args, **kwargs)
        monkeypatch.setattr(sb._Catalog, "commit", lambda self: None)
        raise Killed()
    with monkeypatch.context() as patch:
        commit = sb._Catalog.commit
        patch.setattr(sb, "_write_jxl_temp", killed)
        with pytest.raises(Killed):
            run(bk, "jxl", "--update-changed" if change == "changed" else "--reconvert-older")
        monkeypatch.setattr(sb._Catalog, "commit", commit)
    code, said, _detail = restore(bk)
    assert code == 0 and got(bk, name) == 1, said
    before = len(calls_of(bk, name))
    assert run(bk, "jxl") == (1 if change == "changed" else 0)      # it waits for an answer
    assert "DAMAGED" not in latest_log(bk.logs) and len(calls_of(bk, name)) == before


@pytest.mark.parametrize("how", ["hard", "ctrl"])
@pytest.mark.parametrize("name,change", CHANGES)
def test_g1_stopped_between_the_old_files_and_the_new_names(bk, monkeypatch, name, change, how):
    if how == "ctrl":
        # Ctrl+C waits for the names and the rows (_ctrl_c_after): only a signal is held
        real = sb._rename_no_clobber
        pressed = []

        def rename(source, target):
            if sb.CATALOG_FOLDER not in str(target) and not pressed:
                pressed.append(target)
                signal.raise_signal(signal.SIGINT)
            return real(source, target)
        write(bk, name, 1)
        assert run(bk, "jxl") == 0
        age_group(bk, name)
        write(bk, name, 2)
        with monkeypatch.context() as patch:
            patch.setattr(sb, "_rename_no_clobber", rename)
            assert run(bk, "jxl", "--update-changed") == 130
        sb._STOPPING.clear()
        assert pressed
        mended(bk, name, 2, converted_again=0)
        return
    group_run(bk, monkeypatch, name, change, "mid")
    assert not (bk.dest / (rel_of(name) + ".jxl")).exists()
    code, said, _detail = restore(bk)               # before the next run: named, exit 1
    assert code == 1 and said[name] == ["MISSING_IN_BACKUP"]
    mended(bk, name, 2 if change == "changed" else 1)


@pytest.mark.parametrize("name,change", CHANGES)
def test_g2_g3_stopped_after_the_new_names_before_their_rows(bk, monkeypatch, name, change):
    """The new files have the old ones' size here (G3): rc13 said "already the same"."""
    group_run(bk, monkeypatch, name, change, "named")
    for rel in group_rels(bk, name):
        assert os.stat(bk.dest / rel).st_size == rows(bk)[rel][0]      # only the date differs
    mended(bk, name, 2 if change == "changed" else 1,
           # the older jxl-photo's file is the new one's, byte for byte, in the fake: its
           # bytes are the row's, so it is no damage (its row takes the date)
           converted_again=1 if change == "changed" else 0)


@pytest.mark.parametrize("name", KINDS)
def test_g2_another_size(bk, monkeypatch, name):
    monkeypatch.setitem(CONTENT, name, (CONTENT[name][0], CONTENT[name][1] * 2))
    group_run(bk, monkeypatch, name, "changed", "named")
    mended(bk, name, 2)


@pytest.mark.parametrize("change", ["changed", "older tool"])
def test_g4_stopped_between_the_new_names_of_two_pages(bk, monkeypatch, change):
    old = group_run(bk, monkeypatch, GROUP2, change, "mid", nth=1)
    assert [(bk.dest / rel).exists() for rel in old] == [True, False]
    mended(bk, GROUP2, 2 if change == "changed" else 1)


@pytest.mark.parametrize("name,change", CHANGES)
def test_g5_stopped_once_the_group_is_placed(bk, monkeypatch, name, change):
    """Names and rows are on the disk together: a JPEG too, whose rows waited up to 2 s."""
    group_run(bk, monkeypatch, name, change, "placed")
    code, said, _detail = restore(bk)               # right after the stop
    assert code == 0 and got(bk, name) == (2 if change == "changed" else 1), said
    mended(bk, name, 2 if change == "changed" else 1, converted_again=0)


def test_g5_the_tiff_copy_is_still_there(bk, monkeypatch):
    """An old group AND a copy as it is (UNDO WAITS, then `jxl` again): the new group is
    committed, then a stop before the copy leaves: the restore pairs them; a run retires it."""
    plain_newer(bk)
    age_group(bk, PHOTO)
    stop_run(bk, monkeypatch, "placed", PHOTO, "jxl", "--update-changed")
    assert {rel_of(PHOTO), rel_of(PHOTO) + ".jxl"} <= backed(bk.dest)
    code, said, _detail = restore(bk)
    assert code == 0 and got(bk, PHOTO) == 2, said
    assert said[PHOTO] == ["RESTORED"] and said[PHOTO + ".jxl"] == ["NOT_NEEDED"]
    assert run(bk, "jxl") == 0
    assert rel_of(PHOTO) not in backed(bk.dest)
    assert restore(bk)[0] == 0 and got(bk, PHOTO) == 2


@pytest.mark.parametrize("page", [0, 1])
@pytest.mark.parametrize("name", KINDS)
def test_g6_a_jxl_deleted_by_hand_is_made_again(bk, capsys, name, page):
    write(bk, name, 1)
    assert run(bk, "jxl") == 0
    group = group_rels(bk, name)
    if page >= len(group):
        pytest.skip("one page")
    (bk.dest / group[page]).unlink()
    capsys.readouterr()
    assert run(bk, "jxl") == 0
    out, log = capsys.readouterr().out, latest_log(bk.logs)
    assert row_count(out, "JXL damaged or missing in the backup: made again") == "1", out
    assert row_count(out, "replace (changed; the old copy to versions\\)") == "0", out
    lost = group[page].replace("/", "\\")
    assert (f"JXL DAMAGED OR MISSING {rel_of(name)}.jxl: ".replace("/", "\\")
            + f"{lost} is not in the backup; made again") in log
    # the sound page of the old group went to versions, nothing was deleted
    assert under(bk.dest, "versions") == {rel for rel in group if rel != group[page]}
    mended(bk, name, 1, converted_again=0)


def test_g6_the_whole_folder_is_gone(bk):
    write(bk, PHOTO, 1)
    assert run(bk, "jxl") == 0
    shutil.rmtree(bk.dest / "2019")
    assert run(bk, "jxl") == 0
    mended(bk, PHOTO, 1, converted_again=0)


def test_g7_the_limit_same_size_and_date(bk):
    """Not seen by a run (no JXL is read); --verify full finds it; deleted by hand, the
    next run makes it again (what the docs say to do)."""
    write(bk, PHOTO, 1)
    assert run(bk, "jxl") == 0
    damage(bk, rel_of(PHOTO) + ".jxl", "corrupt")
    assert run(bk, "jxl") == 0
    assert "DAMAGED" not in latest_log(bk.logs)
    assert verify(bk) == 1
    (bk.dest / (rel_of(PHOTO) + ".jxl")).unlink()
    mended(bk, PHOTO, 1)


def shift_dates(bk, *rels, days=400):
    for rel in rels:
        stat = os.stat(bk.dest / rel)
        os.utime(bk.dest / rel, ns=(stat.st_atime_ns, stat.st_mtime_ns - days * DAY))


def count_hashes(monkeypatch, dest):
    """Which JXL of the backup are read, from now on."""
    read = []
    real = sb._sha256_file

    def counted(path, *args, **kwargs):
        text = str(path)
        if text.casefold().endswith(".jxl") and str(dest) in text:
            read.append(os.path.basename(text))
        return real(path, *args, **kwargs)
    monkeypatch.setattr(sb, "_sha256_file", counted)
    return read


def test_g8_a_cloned_backup_is_read_once_and_nothing_is_made_again(bk, monkeypatch):
    for name in KINDS:
        write(bk, name, 1)
    assert run(bk, "jxl") == 0
    jxl = [rel for rel in rows(bk) if rel.endswith(".jxl")]
    assert len(jxl) == 4
    shift_dates(bk, *jxl)
    read = count_hashes(monkeypatch, bk.dest)
    before, tree = len(list(bk.calls.glob("*.json"))), snapshot(bk.dest / "2019")
    assert run(bk, "jxl", "--dry-run") == 0             # says it, writes nothing
    assert len(read) == 4
    assert any(abs(rows(bk)[rel][1] - os.stat(bk.dest / rel).st_mtime_ns) > DAY for rel in jxl)
    del read[:]
    assert run(bk, "jxl") == 0
    assert len(read) == 4 and "DAMAGED" not in latest_log(bk.logs)
    assert all(rows(bk)[rel][1] == os.stat(bk.dest / rel).st_mtime_ns for rel in jxl)
    del read[:]
    assert run(bk, "jxl") == 0
    assert read == []
    assert not [call for call in list(bk.calls.glob("*.json"))[before:]
                if "transcode" in call.read_text() and ".jpg" in call.read_text()]
    assert snapshot(bk.dest / "2019") == tree and not under(bk.dest, "versions")


def test_g8_a_cloned_page_beside_a_damaged_one(bk):
    """Two pages with other dates: the first holds its bytes, the second does not."""
    write(bk, GROUP2, 1)
    assert run(bk, "jxl") == 0
    first, second = group_rels(bk, GROUP2)
    damage(bk, second, "corrupt")
    shift_dates(bk, first, second)
    mended(bk, GROUP2, 1)


def test_g8_nothing_is_read_when_the_group_is_known_to_be_broken(bk, monkeypatch):
    write(bk, GROUP2, 1)
    assert run(bk, "jxl") == 0
    first, second = group_rels(bk, GROUP2)
    shift_dates(bk, first)
    (bk.dest / second).unlink()
    with monkeypatch.context() as patch:
        read = count_hashes(patch, bk.dest)
        assert run(bk, "jxl", "--dry-run") == 0
        assert read == []
    mended(bk, GROUP2, 1)


@pytest.mark.parametrize("where", ["stat", "read"])
def test_g9_a_jxl_that_cannot_be_asked_is_not_broken(bk, monkeypatch, where):
    """Access denied, a share that does not answer: left as it is and said; so is
    one with another date that cannot be read. Never made again."""
    write(bk, PHOTO, 1)
    assert run(bk, "jxl") == 0
    target = PHOTO + ".jxl"
    before, tree = len(calls_of(bk, PHOTO)), snapshot(bk.dest / "2019")
    with monkeypatch.context() as patch:
        if where == "stat":
            real_stat, real_list = os.stat, sb._list_dest_folder

            def denied(path, *args, **kwargs):
                if os.path.basename(str(path)) == target:
                    raise PermissionError(13, "access is denied (test)")
                return real_stat(path, *args, **kwargs)

            def listed(folder):
                found = real_list(folder)
                if found:
                    found.pop(target, None)
                return found
            patch.setattr(os, "stat", denied)
            patch.setattr(sb, "_list_dest_folder", listed)
        else:
            shift_dates(bk, rel_of(target))
            real_sha = sb._sha256_file

            def locked(path, *args, **kwargs):
                if os.path.basename(str(path)) == target:
                    raise PermissionError(13, "in use (test)")
                return real_sha(path, *args, **kwargs)
            patch.setattr(sb, "_sha256_file", locked)
        # v0.14.1: one that gives no answer is said (exit 1), and is not "changed"
        assert run(bk, "jxl") == 1
        log = latest_log(bk.logs)
        assert "DAMAGED" not in log and "SKIP CHANGED" not in log
        assert "NOT LOOKED AT" in log
    assert len(calls_of(bk, PHOTO)) == before
    assert set(snapshot(bk.dest / "2019")) == set(tree)
    mended(bk, PHOTO, 1, converted_again=0)


def test_g9_not_found_without_proof_is_not_gone(bk, monkeypatch):
    """A share that went away says "not found" (WinError 53 and 67 are ENOENT in Python):
    only a folder above that can be listed proves that a file is not there."""
    path = str(bk.root / "dest" / "x.tif.jxl")
    bk.dest.mkdir(parents=True)
    assert sb._group_file_state(path) == "gone"
    real = os.scandir

    def lost(folder=".", *args):
        raise OSError(53, "the network path was not found (test)")
    monkeypatch.setattr(os, "scandir", lost)
    assert sb._group_file_state(path) == "unknown"
    monkeypatch.setattr(os, "scandir", real)
    (bk.dest / "x.tif.jxl").mkdir()                 # a folder has its name: nothing to judge
    assert sb._group_file_state(path) == "unknown"


def test_g10_a_healthy_backup_reads_no_jxl_and_writes_nothing(bk, monkeypatch):
    for name in KINDS:
        write(bk, name, 1)
    assert run(bk, "jxl") == 0
    assert run(bk, "jxl") == 0
    read = count_hashes(monkeypatch, bk.dest)
    held = rows(bk)
    changes = []
    real = sb._Catalog.commit

    def commit(self):
        changes.append(self.conn.total_changes)
        return real(self)
    monkeypatch.setattr(sb._Catalog, "commit", commit)
    monkeypatch.setattr(sb, "SAVE_RESUME_PLAN", False)
    assert run(bk, "jxl") == 0
    assert read == [] and changes and set(changes) == {changes[0]}
    assert rows(bk) == held


def test_g10_a_migration_commits_as_often_as_before(bk, monkeypatch):
    """`replaces` alone (plain copies becoming JXL) keeps the cadence: no commit per file."""
    make_tree(bk.src, {f"{SHOOT}/m{index:03}.jpg": b"\xff\xd8 jpeg %d" % index * 9
                       for index in range(60)})
    assert run(bk, "copy") == 0
    monkeypatch.setattr(sb, "CONVERT_COMMIT_S", 3600)
    commits = []
    real = sb._Catalog.commit
    placed = []
    real_place = sb._place_group

    def place(*args, **kwargs):
        placed.append(True)
        before = len(commits)
        real_place(*args, **kwargs)
        assert len(commits) == before
    monkeypatch.setattr(sb, "_place_group", place)
    monkeypatch.setattr(sb._Catalog, "commit",
                        lambda self: (commits.append(True), real(self))[1])
    assert run(bk, "jxl") == 0
    assert len(placed) == 60


# ---- section 4.1, second table: each broken state and its neighbours -------------------------------
BREAKS = ["gone", "size", "bytes"]


def broken(bk, name, how, page=0):
    """A group that is not its rows': a file gone, of another size, or of its size with
    another date and other bytes. Returns its rels."""
    write(bk, name, 1)
    assert run(bk, "jxl") == 0
    age_group(bk, name)
    group = group_rels(bk, name)
    path = bk.dest / group[page]
    if how == "gone":
        path.unlink()
    elif how == "size":
        path.write_bytes(path.read_bytes() + b"more")
    else:
        damage(bk, group[page], "corrupt")
        os.utime(path)
    return group


@pytest.mark.parametrize("how", BREAKS)
@pytest.mark.parametrize("name", KINDS)
@pytest.mark.parametrize("source", ["same", "changed"])
def test_n1_made_again_whatever_the_source_without_update_changed(bk, name, how, source):
    broken(bk, name, how)
    if source == "changed":
        write(bk, name, 2)
    mended(bk, name, 2 if source == "changed" else 1)


@pytest.mark.parametrize("how", BREAKS)
@pytest.mark.parametrize("page", [0, 1])
def test_n2_one_page_of_two_and_a_changed_source(bk, how, page):
    group = broken(bk, GROUP2, how, page)
    write(bk, GROUP2, 2)
    mended(bk, GROUP2, 2)
    kept = under(bk.dest, "versions")
    assert group[1 - page] in kept                      # the sound page
    assert (group[page] in kept) == (how != "gone")     # and what was at the other name


@pytest.mark.parametrize("how", BREAKS)
@pytest.mark.parametrize("name", KINDS)
def test_n3_no_convert_copies_it_as_it_is_then_the_rest_leaves(bk, capsys, name, how):
    group = broken(bk, name, how)
    capsys.readouterr()
    assert run(bk, "jxl", "--no-convert") == 0
    assert "copied as they are (--no-convert)" in capsys.readouterr().out
    assert rel_of(name) in backed(bk.dest) and not group_rels(bk, name)
    assert not set(group) & backed(bk.dest)
    code, said, _detail = restore(bk)
    assert code == 0 and got(bk, name) == 1, said
    mended_plain = len(calls_of(bk, name))
    assert run(bk, "jxl") == 0                          # a run with it converts
    assert len(calls_of(bk, name)) == mended_plain + 1 and verify(bk) == 0


@pytest.mark.parametrize("how", BREAKS)
def test_n3_no_convert_and_another_profile_too(bk, monkeypatch, how):
    """--no-convert keeps a sound JXL made with other settings; never a bad one."""
    group = broken(bk, PHOTO, how)
    monkeypatch.setattr(sb, "TIFF_JXL_EFFORT", 5)
    assert run(bk, "jxl", "--no-convert") == 0
    assert rel_of(PHOTO) in backed(bk.dest) and not set(group) & backed(bk.dest)
    code, said, _detail = restore(bk)
    assert code == 0 and got(bk, PHOTO) == 1, said


@pytest.mark.parametrize("how", BREAKS)
@pytest.mark.parametrize("name", [PHOTO, GROUP2])
def test_n4_reconvert_older_makes_it_again(bk, monkeypatch, name, how):
    monkeypatch.setenv("FAKE_JXLPHOTO_VERSION", "2.31.2")
    sb._JXLPHOTO_VERSIONS.clear()
    broken(bk, name, how)
    monkeypatch.delenv("FAKE_JXLPHOTO_VERSION")
    sb._JXLPHOTO_VERSIONS.clear()
    assert run(bk, "jxl", "--reconvert-older") == 0
    assert len(calls_of(bk, name)) == 2
    mended(bk, name, 1, converted_again=0)


@pytest.mark.parametrize("point", ["mid", "named"])
@pytest.mark.parametrize("name", KINDS)
def test_n4_resume_makes_it_again(bk, monkeypatch, name, point):
    monkeypatch.setitem(CONTENT, name, (CONTENT[name][0], CONTENT[name][1] * 2))
    group_run(bk, monkeypatch, name, "changed", point)
    assert run(bk, "jxl", "--update-changed", "--resume") == 0
    assert "JXL DAMAGED OR MISSING" in latest_log(bk.logs)
    mended(bk, name, 2, converted_again=0)


@pytest.mark.parametrize("how", BREAKS)
@pytest.mark.parametrize("name", KINDS)
@pytest.mark.parametrize("extra", [(), ("--reconvert-older",)])
def test_n5_its_conversion_fails_it_is_copied_as_it_is(bk, monkeypatch, name, how, extra):
    """Never `RECONVERT FAILED ... the JXL stays`: that would keep the bad one."""
    group = broken(bk, name, how)
    monkeypatch.setenv("FAKE_JXLPHOTO_FAIL", "exit")
    assert run(bk, "jxl", *extra) == 1
    log = latest_log(bk.logs)
    assert "CONVERT FAILED" in log and "stays" not in log, log
    assert rel_of(name) in backed(bk.dest) and not set(group) & backed(bk.dest)
    code, said, _detail = restore(bk)
    assert code == 0 and got(bk, name) == 1, said
    monkeypatch.delenv("FAKE_JXLPHOTO_FAIL")
    assert run(bk, "jxl") == 0
    mended(bk, name, 1, converted_again=0)


def test_n5_the_old_group_of_a_broken_status_is_never_whole(bk):
    """The guard itself: every file and row there (its bytes are not), `broken` = False."""
    group = broken(bk, PHOTO, "bytes")
    planned = sb.PlannedFile(str(bk.src / rel_of(PHOTO)), rel_of(PHOTO).replace("/", "\\") + ".jxl",
                             1, 1, "x", "jxl")
    status = sb.FileStatus(planned, "", sb.ST_CHANGED, old_outputs=tuple(
        rel.replace("/", "\\") for rel in group), reconvert=True)
    catalog = sb._Catalog(str(bk.dest), create=False)
    try:
        assert sb._old_group_whole(status, str(bk.dest), catalog)
        status.broken = "its bytes are not the row's"
        assert not sb._old_group_whole(status, str(bk.dest), catalog)
    finally:
        catalog.close()


@pytest.mark.parametrize("reason", ["_KEPT_AS_TIFF_REASON", "_LEFT_OUT_REASON"])
@pytest.mark.parametrize("how", BREAKS)
@pytest.mark.parametrize("converts", [True, False])
def test_n6_a_jp25_or_jp26_row_with_a_broken_group(bk, monkeypatch, how, reason, converts):
    """A TIFF kept as it is (JP-25) or left out (JP-26) whose old group is still there and
    broken: the TIFF's copy, then the group leaves; with --no-convert too."""
    group = broken(bk, PHOTO, how)
    stat = os.stat(bk.src / rel_of(PHOTO))
    settings = converted(bk.dest)[(rel_of(PHOTO) + ".jxl").casefold()][4]
    execute(bk, ("INSERT INTO not_converted(key, rel, size, mtime_ns, tool, settings, reason, "
                 "failures, last_at) VALUES(?, ?, ?, ?, 'jxl-photo 9.9.9', ?, ?, 1, '2026-12-01')",
                 (key_of(PHOTO), rel_of(PHOTO).replace("/", "\\"), stat.st_size, stat.st_mtime_ns,
                  settings, getattr(sb, reason) + "test")))
    if converts:            # jxl-photo says it again
        monkeypatch.setenv("FAKE_JXLPHOTO_LEFT_OUT", PHOTO)
        assert run(bk, "jxl") == 0
    else:
        assert run(bk, "jxl", "--no-convert") == 0
    assert rel_of(PHOTO) in backed(bk.dest) and not set(group) & backed(bk.dest)
    code, said, _detail = restore(bk)
    assert code == 0 and got(bk, PHOTO) == 1, said


@pytest.mark.parametrize("how", BREAKS)
@pytest.mark.parametrize("name", KINDS)
def test_n7_copy_now_the_plain_copy_first(bk, name, how):
    """`Tiff`/`Jpeg` = copy with a broken group: the copy, then the group; a JXL that is
    not there only loses its row."""
    group = broken(bk, name, how)
    assert run(bk, "copy") == 0
    assert rel_of(name) in backed(bk.dest) and not group_rels(bk, name)
    kept = under(bk.dest, "versions")
    assert (group[0] in kept) == (how != "gone")
    code, said, _detail = restore(bk)
    assert code == 0 and got(bk, name) == 1, said


@pytest.mark.parametrize("name", KINDS)
@pytest.mark.parametrize("how_to", ["jxl", "copy"])
def test_n8_zero_days_does_not_count_a_file_that_is_not_there(bk, monkeypatch, capsys, name,
                                                              how_to):
    """VERSIONS_KEEP_DAYS = 0 and a scheduled --yes: "1 file would be deleted at once"
    stopped every run for a file that does not exist."""
    group = broken(bk, name, "gone")
    for rel in group[1:]:
        (bk.dest / rel).unlink()
    monkeypatch.setattr(sb, "VERSIONS_KEEP_DAYS", 0)
    capsys.readouterr()
    assert run(bk, how_to) == 0, capsys.readouterr().err
    code, said, _detail = restore(bk)
    assert code == 0 and got(bk, name) == 1, said


def test_n8_zero_days_counts_the_sound_page(bk, monkeypatch, capsys):
    broken(bk, GROUP2, "gone")
    monkeypatch.setattr(sb, "VERSIONS_KEEP_DAYS", 0)
    sound = [rel for rel in group_rels(bk, GROUP2) if (bk.dest / rel).exists()]
    capsys.readouterr()
    assert run(bk, "jxl") == 1                          # one real file: it is left for a person
    assert "NOT REPLACED (0 days): 1 file as they are" in capsys.readouterr().out
    assert len(sound) == 1 and (bk.dest / sound[0]).exists()


def mirror(bk, how="jxl"):
    profile = {"jxl": ("--tiff", "jxl", "--jpeg", "jxl"), "copy": ()}[how]
    return mir.main([*argv_for(bk.src / "2019", bk.dest, bk.src), "--unattended",
                     "--export-formats", "all", "--unexported", "copy", *profile])


def actions(bk):
    files = sorted(bk.logs.glob("*_actions.csv"), key=lambda path: path.stat().st_mtime_ns)
    return list(csv.DictReader(io.StringIO(files[-1].read_text(encoding="utf-8-sig"))))


@pytest.mark.parametrize("how", BREAKS)
@pytest.mark.parametrize("name", KINDS)
def test_n9_the_mirror_makes_it_again_outside_its_limit(bk, monkeypatch, capsys, name, how):
    group = broken(bk, name, how)
    monkeypatch.setattr(mir, "MIRROR_MAX_DELETE_PERCENT", 1)
    monkeypatch.setattr(mir, "MIRROR_MAX_DELETE_MIN", 1)
    capsys.readouterr()
    assert mirror(bk) == 0, capsys.readouterr().out
    if how == "gone":                   # nothing leaves: no line in the list of what does
        assert not [row for row in actions(bk) if row["rel"].replace("\\", "/") == group[0]
                    and row["action"] in ("replace", "versions")]
    assert "JXL damaged or missing in the backup: made again" in capsys.readouterr().out
    assert (bk.dest / group[0]).exists()
    mended(bk, name, 1, converted_again=0)


def test_n9_the_mirrors_limit_with_the_second_page_broken(bk, monkeypatch, capsys):
    """The first page is ours and sound: it leaves because the group is mended, not because
    the source changed: not in the limit."""
    broken(bk, GROUP2, "gone", page=1)
    monkeypatch.setattr(mir, "MIRROR_MAX_DELETE_PERCENT", 1)
    monkeypatch.setattr(mir, "MIRROR_MAX_DELETE_MIN", 1)
    assert mirror(bk) == 0, capsys.readouterr().out
    assert [(row["action"], row["reason"]) for row in actions(bk)
            if GROUP2 in row["rel"]] == [("replace", "broken")]


@pytest.mark.parametrize("how_to", ["jxl", "copy"])
def test_n9_the_mirror_with_zero_days_and_nothing_there(bk, monkeypatch, capsys, how_to):
    group = broken(bk, GROUP2, "gone")
    (bk.dest / group[1]).unlink()
    monkeypatch.setattr(mir, "MIRROR_VERSIONS_KEEP_DAYS", 0)
    monkeypatch.setattr(mir, "MIRROR_MAX_DELETE_PERCENT", 1)
    monkeypatch.setattr(mir, "MIRROR_MAX_DELETE_MIN", 1)
    assert mirror(bk, how_to) == 0, capsys.readouterr()
    code, said, _detail = restore(bk)
    assert code == 0 and got(bk, GROUP2) == 1, said


@pytest.mark.parametrize("how", BREAKS)
@pytest.mark.parametrize("name", KINDS)
def test_n10_a_dry_run_says_it_and_writes_nothing(bk, capsys, name, how):
    broken(bk, name, how)
    before = snapshot(bk.dest)
    capsys.readouterr()
    assert run(bk, "jxl", "--dry-run") == 0
    out = capsys.readouterr().out
    assert row_count(out, "JXL damaged or missing in the backup: made again") == "1", out
    assert snapshot(bk.dest) == before


@pytest.mark.parametrize("name", KINDS)
def test_n11_a_catalog_that_lost_a_row(bk, name):
    """Rows fewer than `pages`, or a JXL without its files row: broken."""
    write(bk, name, 1)
    assert run(bk, "jxl") == 0
    last = group_rels(bk, name)[-1].replace("/", "\\").casefold()
    execute(bk, ("DELETE FROM files WHERE key=?", (last,)))
    mended(bk, name, 1)
    if name == GROUP2:
        execute(bk, ("DELETE FROM files WHERE key=?", (last,)),
                ("DELETE FROM converted WHERE key=?", (last,)))
        mended(bk, name, 1)


def test_i5_a_sound_old_jxl_still_waits_for_update_changed(bk):
    """The rule that must not move: a changed source and a whole group = SKIP CHANGED."""
    for name in KINDS:
        write(bk, name, 1)
    assert run(bk, "jxl") == 0
    for name in KINDS:
        write(bk, name, 2)
    tree = snapshot(bk.dest / "2019")
    shift_dates(bk, *[rel for rel in rows(bk) if rel.endswith(".jxl")])     # a clone, too
    assert run(bk, "jxl") == 1
    log = latest_log(bk.logs)
    assert log.count("SKIP CHANGED") == 3 and "DAMAGED" not in log
    assert {rel: item[2] for rel, item in snapshot(bk.dest / "2019").items()} == {
        rel: item[2] for rel, item in tree.items()}


def test_a_commit_that_fails_while_a_group_takes_its_place(bk, monkeypatch):
    """The catalog locked at the new commit of _place_group: the run stops and says so;
    the next plain run mends."""
    write(bk, PHOTO, 1)
    assert run(bk, "jxl") == 0
    age_group(bk, PHOTO)
    write(bk, PHOTO, 2)
    state = {"in": False}
    real_place, real_commit = sb._place_group, sb._Catalog.commit

    def place(*args, **kwargs):
        state["in"] = True
        return real_place(*args, **kwargs)

    def commit(self):
        if state["in"]:
            raise sqlite3.OperationalError("database is locked")
        return real_commit(self)
    with monkeypatch.context() as patch:
        patch.setattr(sb, "_place_group", place)
        patch.setattr(sb._Catalog, "commit", commit)
        assert run(bk, "jxl", "--update-changed") in (1, 2)
    assert "database is locked" in latest_log(bk.logs)
    mended(bk, PHOTO, 2)


# ---- section 5: --no-convert and the missing rows ------------------------------------------------
def copies_without_rows(bk, monkeypatch, count=6):
    """--no-convert killed after `count` - 1 copies, none of them committed."""
    names = [f"n{index}.{'tif' if index % 2 else 'jpg'}" for index in range(count)]
    make_tree(bk.src, {f"{SHOOT}/{name}": f"no convert {name} " * 20 for name in names})
    monkeypatch.setattr(sb, "CONVERT_COMMIT_S", 3600)
    stop_run(bk, monkeypatch, "copied", names[-2], "jxl", "--no-convert")
    lost = [name for name in names if rel_of(name) in backed(bk.dest)
            and rel_of(name) not in rows(bk)]
    assert len(lost) >= count - 1
    return names


def whole(bk, names):
    code, said, _detail = restore(bk)
    assert code == 0, said
    for name in names:
        assert (bk.out / rel_of(name)).read_bytes() == (bk.src / rel_of(name)).read_bytes()


def test_t20_the_next_run_gives_every_copy_its_row(bk, monkeypatch):
    names = copies_without_rows(bk, monkeypatch)
    assert run(bk, "jxl", "--no-convert") == 0
    assert {rel_of(name) for name in names} <= set(rows(bk))
    whole(bk, names)
    assert verify(bk) == 0


def test_t21_the_next_run_converts(bk, monkeypatch):
    names = copies_without_rows(bk, monkeypatch)
    assert run(bk, "jxl") == 0
    assert {rel_of(name) + ".jxl" for name in names} <= set(rows(bk))
    whole(bk, names)


def test_t22_the_next_run_is_a_resume(bk, monkeypatch):
    names = copies_without_rows(bk, monkeypatch)
    assert run(bk, "jxl", "--no-convert", "--resume") == 0
    assert {rel_of(name) for name in names} <= set(rows(bk))
    whole(bk, names)


def test_t23_another_programs_copy_is_adopted(bk):
    assert run(bk, "jxl", "--no-convert") == 0
    path = write(bk, PHOTO, 1)
    shutil.copy2(path, bk.dest / rel_of(PHOTO))
    assert run(bk, "jxl", "--no-convert") == 0
    assert rows(bk)[rel_of(PHOTO)][2] is None           # adopted: no hash, as any other file
    whole(bk, [PHOTO])


def test_t24_a_row_that_is_there_keeps_its_hash(bk):
    write(bk, PHOTO, 1)
    assert run(bk, "jxl", "--no-convert") == 0
    before = rows(bk)
    assert before[rel_of(PHOTO)][2]
    assert run(bk, "jxl", "--no-convert") == 0
    assert rows(bk) == before


def test_t25_the_rows_go_to_the_disk_every_two_seconds(bk, monkeypatch):
    """CONVERT_COMMIT_S = 0: every copy's row is committed at once, a kill loses none."""
    names = [f"n{index}.tif" for index in range(4)]
    make_tree(bk.src, {f"{SHOOT}/{name}": f"no convert {name} " * 20 for name in names})
    monkeypatch.setattr(sb, "CONVERT_COMMIT_S", 0)
    stop_run(bk, monkeypatch, "copied", names[-1], "jxl", "--no-convert")
    assert {rel_of(name) for name in names[:-1]} <= set(rows(bk))
