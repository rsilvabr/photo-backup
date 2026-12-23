"""v0.14.1, round PB-3c (_AI_tools/photo-backup/261223_PB3c_report.md): the row a stopped run left of a copy
whose JXL is of ANOTHER version (L), what is read first (O), a row that a held source keeps (K), and what must
stay as it is when a library is found at another place (P)."""
import csv
import os
import shutil
import subprocess

import pytest

import mirror_backup as mir
import selective_backup as sb

from conftest import latest_log
from pb3a_kit import HOUR, PHOTO as RAW, Held, at, log, put, restore as restore_raw, rows as raw_rows, set_aside, shoot  # noqa: F401
from pb3a_kit import run as run_raw
from test_pb2a import (GROUP2, JPEG, KINDS, PHOTO, SHOOT, bk, execute, group_rels, key_of, rel_of, restore,  # noqa: F401
                       got, rows, run, stamps, verify, write)
from test_pb2b import Killed, clean, named
from test_pb3a_land import mirror as mirror_raw
from test_pb3b_quiet import edit

YES = ("--changed", "replace")


# ---- L: minor 10 --------------------------------------------------------------------------------------
def quiet_v2(bk, name):
    path = write(bk, name, 1)
    stamp, size = path.stat().st_mtime_ns, path.stat().st_size
    write(bk, name, 2)
    path.write_bytes(path.read_bytes()[:size].ljust(size, b"."))
    os.utime(path, ns=(stamp - 900, stamp - 900))
    return path


def another_version(bk, name, way="edit", when="its own rows written"):
    """The JXL took the place of a plain copy of another version, and the run was killed after that copy
    had left and before its row was gone from the disk's catalog. `back`: the JXL is the older of
    the two, and the source is that version again."""
    if way == "back":
        write(bk, name, 1)
        assert run(bk, "jxl") == 0
        write(bk, name, 2)
        assert run(bk, "copy", *YES) == 0
        write(bk, name, 1)
    else:
        write(bk, name, 1)
        assert run(bk, "copy") == 0
        write(bk, name, 2) if way == "edit" else quiet_v2(bk, name)
    real = sb._retire_replaced
    with pytest.MonkeyPatch.context() as patch:
        def retire(status, dest, stamp, catalog, *args, **kwargs):
            if when == "its own rows written":
                catalog.commit()
            patch.setattr(sb._Catalog, "commit", lambda self: None)
            real(status, dest, stamp, catalog, *args, **kwargs)
            raise Killed()
        patch.setattr(sb, "_retire_replaced", retire)
        with pytest.raises(Killed):
            run(bk, "jxl", *YES)
    sb._STOPPING.clear()
    assert rel_of(name) in rows(bk) and not (bk.dest / rel_of(name)).exists()
    return bk.src / rel_of(name)


def right(bk, name):
    assert rel_of(name) not in rows(bk)
    code, said, _detail = restore(bk)
    assert code == 0 and "OTHER_VERSION" not in str(said) and "MISSING" not in str(said), said
    assert (bk.out / rel_of(name)).read_bytes() == (bk.src / rel_of(name)).read_bytes()
    assert verify(bk) == 0 and verify(bk, kind="quick") == 0


@pytest.mark.parametrize("name", KINDS)
@pytest.mark.parametrize("way", ["edit", "quiet", "back"])
@pytest.mark.parametrize("when", ["its own rows written", "nothing written"])
def test_l_the_next_run_settles_it(bk, name, way, when, capsys):
    another_version(bk, name, way, when)
    capsys.readouterr()
    assert run(bk, "jxl") == 0
    assert "Catalog: 1 row of copies that left in a stopped run cleared" in capsys.readouterr().out
    assert "the older version is in" in latest_log(bk.logs)
    right(bk, name)
    before = rows(bk)
    assert run(bk, "jxl") == 0 and "ROW CLEARED" not in latest_log(bk.logs) and rows(bk) == before


def stored(bk, name):
    root = bk.dest / sb.CATALOG_FOLDER
    return [path for store in ("originals", "versions") for path in (root / store).rglob("*")
            if path.name == os.path.basename(name)]


@pytest.mark.parametrize("why", ["not in a store", "other bytes there", "another size there", "it cannot be read",
                                 "behind a junction", "in a folder that is no run's"])
def test_l_without_the_old_bytes_the_row_stays(bk, why, tmp_path):
    """The row is then the only thing that says that such a version was ever there."""
    another_version(bk, PHOTO)
    copy, = stored(bk, PHOTO)
    run_folder = copy.parents[len(rel_of(PHOTO).split("/")) - 1]
    held, back = None, copy.read_bytes()
    if why == "not in a store":
        copy.unlink()
    elif why == "other bytes there":
        copy.write_bytes(back.swapcase())
    elif why == "another size there":
        copy.write_bytes(back + b".")
    elif why == "it cannot be read":
        held = Held(copy, share=0)
    elif why == "behind a junction":
        os.rename(run_folder, tmp_path / "away")
        subprocess.run(["cmd", "/c", "mklink", "/J", str(run_folder), str(tmp_path / "away")], check=True,
                       stdin=subprocess.DEVNULL, capture_output=True)
    else:
        os.rename(run_folder, run_folder.with_name("mine"))
    try:
        assert run(bk, "jxl") == 0
        assert "are not among the old copies the backup keeps" in latest_log(bk.logs)
        named(bk, PHOTO)
        assert (bk.out / rel_of(PHOTO)).read_bytes() == (bk.src / rel_of(PHOTO)).read_bytes()
    finally:
        if held:
            held.close()
        if why == "behind a junction":
            os.rmdir(run_folder)
            os.rename(tmp_path / "away", run_folder)
    if why in ("it cannot be read", "behind a junction"):
        assert run(bk, "jxl") == 0
        right(bk, PHOTO)


def test_l_the_old_copy_has_a_number_in_its_name(bk):
    another_version(bk, PHOTO)
    copy, = stored(bk, PHOTO)
    stem, ext = os.path.splitext(copy.name)
    os.rename(copy, copy.with_name(f"{stem} (2){ext}"))
    copy.write_bytes(b"another run's")
    assert run(bk, "jxl") == 0
    right(bk, PHOTO)


def test_l_the_source_is_not_the_one_of_the_jxl(bk):
    """Edited again and waiting: which version is the photo is not settled. After the yes it is."""
    path = another_version(bk, PHOTO)
    path.write_bytes(path.read_bytes() + b"third")
    assert run(bk, "jxl") == 1
    assert "not of the source as it is now" in latest_log(bk.logs) or "cannot be read" in latest_log(bk.logs)
    assert rel_of(PHOTO) in rows(bk)
    assert run(bk, "jxl", *YES) == 0
    right(bk, PHOTO)


def test_l_an_edit_without_a_new_date(bk):
    path = another_version(bk, PHOTO)
    edit(path, path.read_bytes()[:-1] + b"!")
    assert run(bk, "jxl") == 1 and rel_of(PHOTO) in rows(bk)
    assert run(bk, "jxl", *YES) == 0
    right(bk, PHOTO)


def test_l_the_source_is_held(bk):
    path = another_version(bk, PHOTO)
    with Held(path, share=0):
        run(bk, "jxl")
        assert rel_of(PHOTO) in rows(bk) and "ROW CLEARED" not in latest_log(bk.logs)
    assert run(bk, "jxl") == 0
    right(bk, PHOTO)


@pytest.mark.parametrize("name", [PHOTO, GROUP2])
def test_l_a_damaged_jxl_proves_nothing(bk, name):
    another_version(bk, name)
    jxl = bk.dest / group_rels(bk, name)[-1]
    edit(jxl, jxl.read_bytes()[:-6] + b"??????", 0)
    assert run(bk, "jxl") == 0
    assert rel_of(name) in rows(bk) and "does not hold the bytes the catalog recorded" in latest_log(bk.logs)


def test_l_what_only_reads_writes_nothing(bk):
    another_version(bk, PHOTO)
    before = rows(bk)
    assert run(bk, "jxl", "--dry-run") == 0 and verify(bk) == 1 and restore(bk)[0] == 1 and rows(bk) == before


def test_l_with_the_conversion_off_and_a_resume(bk):
    another_version(bk, PHOTO)
    assert run(bk, "jxl", "--no-convert") == 0
    right(bk, PHOTO)


def test_l_the_mirrors_trash_is_a_store_too(bk):
    another_version(bk, PHOTO)
    copy, = stored(bk, PHOTO)
    run_folder = copy.parents[len(rel_of(PHOTO).split("/")) - 1]
    folder = next(store.folder for store in mir.stores() if store.kind == "originals")
    (bk.dest / sb.CATALOG_FOLDER / folder).mkdir()
    os.rename(run_folder, bk.dest / sb.CATALOG_FOLDER / folder / run_folder.name)
    assert run(bk, "jxl") == 0
    right(bk, PHOTO)


def test_l_a_file_kept_as_it_is_keeps_its_row(bk):
    """JP-25: the TIFF itself is its backup. A JXL of another version beside its row proves nothing."""
    another_version(bk, PHOTO)
    stat = os.stat(bk.src / rel_of(PHOTO))
    rel = rel_of(PHOTO).replace("/", "\\")
    execute(bk, ("INSERT INTO not_converted(key, rel, size, mtime_ns, tool, settings, reason, failures, last_at) "
                 "VALUES(?, ?, ?, ?, 'jxl-photo 9.9.9', ?, ?, 1, 'x')",
                 (rel.casefold(), rel, stat.st_size, stat.st_mtime_ns, sb._profile_settings("jxl"),
                  sb._KEPT_AS_TIFF_REASON + "photoshop-layers")))
    assert run(bk, "jxl", "--no-convert") == 0
    named(bk, PHOTO)


# ---- O: minor 2 ----------------------------------------------------------------------------------------
def test_o_the_three_kinds_take_turns():
    items = [(index, "row", 900 - index, 10) for index in range(9)]
    items += [(100 + index, "date", 500 - index, 10) for index in range(9)]
    items += [(200 + index, "time", 100 - index, 10) for index in range(9)]
    first = [item[0] for item in sb._choose_reading(items, 61e-9)]
    assert first == [0, 100, 200, 1, 101, 201]
    assert [item[0] for item in sb._choose_reading(items, 1e-9)] == [0]
    assert len(sb._choose_reading(items, 0)) == 27
    # what loses its SHA-256 when it is not read goes before the others of its kind, not before all
    assert [item[0] for item in sb._choose_reading(items, 41e-9, {7, 8})] == [7, 100, 200, 8]


def test_o_todays_edit_is_asked_about_the_first_night(shoot, capsys):
    """The dates of the source and of the backup moved together; rc3 read these rows before all."""
    names = [f"R{index:02}.NEF" for index in range(8)]
    for name in names:
        put(shoot, name, name.encode() * 3000)
    assert run_raw(shoot) == 0
    for name in names:
        for where in (None, shoot.dest):
            put(shoot, name, name.encode() * 3000, 1, where)
    put(shoot, RAW, at(shoot).read_bytes().swapcase(), 5)
    size = len(names[0]) * 3000 * 2
    assert run_raw(shoot, "--check-gb", str(3 * size / 1e9)) == 1       # room for three of the eight rows
    assert "SKIP CHANGED" in log(shoot) and log(shoot).count("NOT READ YET") >= 5
    for _night in range(8):
        run_raw(shoot, *YES, "--check-gb", str(3 * size / 1e9))
    assert "NOT READ YET" not in log(shoot) and restore_raw(shoot)[0] == 0


# ---- K: minor 1 ----------------------------------------------------------------------------------------
def test_k_a_held_source_keeps_the_row(bk):
    """A row of another size, its copy like the source, the line JXL: the conversion fails on the held
    source, and "the copy there is current" cleared the SHA-256 nobody had read against."""
    path = write(bk, PHOTO, 1)
    assert run(bk, "copy") == 0
    execute(bk, ("UPDATE files SET size = size + 7, sha256 = 'an older version' WHERE key=?", (key_of(PHOTO),)))
    before, when = rows(bk)[rel_of(PHOTO)], stamps(bk)[PHOTO]
    with Held(path, share=0):
        assert run(bk, "jxl") == 1
    assert rows(bk)[rel_of(PHOTO)] == before and stamps(bk)[PHOTO] == when
    assert (bk.dest / rel_of(PHOTO)).read_bytes() == path.read_bytes()
    edit(path, path.read_bytes()[:-1] + b"!")
    assert run(bk, "jxl") == 1                          # it was converted without the question
    assert run(bk, "jxl", *YES) == 0
    clean_ = restore(bk)
    assert clean_[0] == 0 and (bk.out / rel_of(PHOTO)).read_bytes() == path.read_bytes()


# ---- P: minor 8, the library at a new place ------------------------------------------------------------
ELSEWHERE = " files are not where the catalog says they were copied from"


def moved_library(env, gone=True):
    """`gone`: the old place is not there any more; else both are (a clone)."""
    new = env.root / "ANOTHER PLACE"
    if gone:
        env.src.rename(new)
    else:
        shutil.copytree(env.src, new)
    env.old, env.src = env.src, new
    return new


@pytest.mark.parametrize("kind", ["quick", "full"])
@pytest.mark.parametrize("old", ["gone", "its disk is not connected"])
@pytest.mark.parametrize("backup_between", [True, False])
def test_p_verify_checks_the_files_where_they_are_now(shoot, monkeypatch, capsys, kind, old, backup_between):
    assert run_raw(shoot) == 0
    moved_library(shoot)
    if old != "gone":
        real = sb._source_stat
        monkeypatch.setattr(sb, "_source_stat", lambda path: (
            (sb.SOURCE_UNREADABLE, None) if str(path).startswith(str(shoot.old)) else real(path)))
    if backup_between:
        assert run_raw(shoot) == 0
    before = raw_rows(shoot, "rel, size, mtime_ns, sha256, copied_at, source_path")
    capsys.readouterr()
    assert run_raw(shoot, "--verify", kind) == 0
    assert "3" + ELSEWHERE in capsys.readouterr().out
    assert raw_rows(shoot, "rel, size, mtime_ns, sha256, copied_at, source_path") == before


@pytest.mark.parametrize("what, status", [("edited, a new date", "SOURCE_CHANGED"), ("deleted", "SOURCE_MISSING"),
                                          ("edited, the date kept", "SOURCE_CORRUPT_SUSPECT")])
def test_p_what_is_wrong_at_the_new_place_is_still_named(shoot, what, status):
    assert run_raw(shoot) == 0
    path = moved_library(shoot) / shoot.rel / RAW
    if what == "deleted":
        os.remove(path)
    elif what == "edited, a new date":
        put(shoot, RAW, b"other", 5)
    else:
        edit(path, path.read_bytes().swapcase())
    assert run_raw(shoot, "--verify", "full") == 1
    with open(sorted(shoot.logs.glob("*_verify.csv"))[-1], encoding="utf-8-sig", newline="") as handle:
        assert {os.path.basename(row["rel"]): row["status"] for row in csv.DictReader(handle)} == {RAW: status}


def test_p_a_clone_the_old_place_counts_while_it_is_there(shoot, capsys):
    assert run_raw(shoot) == 0
    moved_library(shoot, gone=False)
    put(shoot, RAW, b"other", 5)                    # only the clone's
    capsys.readouterr()
    assert run_raw(shoot, "--verify", "full") == 0 and ELSEWHERE not in capsys.readouterr().out


@pytest.mark.parametrize("what, status", [("there", None), ("damaged", "SOURCE_CORRUPT_SUSPECT"),
                                          ("deleted", "SOURCE_MISSING")])
@pytest.mark.parametrize("old_there", [False, True])
def test_p_a_photo_the_plan_does_not_select_any_more(shoot, what, status, old_there):
    """A RAW whose export was deleted: still in the backup, still verified, also after the move."""
    for number in "78":                     # with exports there, only their originals are selected
        put(shoot, f"DSC_{number}.NEF", number.encode() * 500, 1)
        put(shoot, f"_EXPORT/DSC_{number}.jpg", number.encode() * 300, 1)
    assert run_raw(shoot) == 0 and at(shoot, "DSC_7.NEF").exists()
    os.remove(shoot.src / shoot.rel / "_EXPORT" / "DSC_7.jpg")
    path = moved_library(shoot, gone=not old_there) / shoot.rel / "DSC_7.NEF"
    if what == "deleted":
        os.remove(path)
    elif what == "damaged":
        edit(path, b"9" * 500)
    # the export is gone from the library: named, as where the library was
    assert run_raw(shoot, "--verify", "full") == 1
    with open(sorted(shoot.logs.glob("*_verify.csv"))[-1], encoding="utf-8-sig", newline="") as handle:
        said = {os.path.basename(row["rel"]): row["status"] for row in csv.DictReader(handle)}
    assert said.pop("DSC_7.jpg") == "SOURCE_MISSING"
    assert said == ({"DSC_7.NEF": status} if status and not old_there else {})


@pytest.mark.parametrize("name", [PHOTO, GROUP2, JPEG])
def test_p_files_kept_as_jxl(bk, name):
    write(bk, name, 1)
    assert run(bk, "jxl") == 0
    bk.src = bk.src.rename(bk.src.with_name("ANOTHER PLACE"))
    assert run(bk, "jxl") == 0 and verify(bk) == 0 and verify(bk, kind="quick") == 0


@pytest.mark.parametrize("who", ["--move-orphans", "the mirror"])
def test_p_a_library_at_a_new_place_takes_nothing_out(shoot, who):
    """docs/reruns_and_moves.md: the catalog keeps the place a file was copied from, so what is deleted
    at the new place later stays in the backup. Renewing the place would send it to orphans\\ or to the trash."""
    go = (lambda *a: run_raw(shoot, *a)) if who == "--move-orphans" else (lambda *a: mirror_raw(shoot, *a))
    assert go() == 0
    shoot.src = shoot.src.rename(shoot.root / "ANOTHER PLACE")
    assert go() == 0
    os.remove(shoot.src / shoot.rel / RAW)
    assert go(*(("--move-orphans",) if who == "--move-orphans" else ())) == 0
    assert at(shoot).exists() and f"{shoot.rel}/{RAW}" in raw_rows(shoot)
