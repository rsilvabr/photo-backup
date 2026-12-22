"""v0.14.1, round PB-3b: the row of a file that had moved in a run stopped the hard way (table MV
of the coder's report), and the catalog written by time for big files."""
import os
import shutil

import pytest

import selective_backup as sb

from pb3a_kit import (PHOTO, argv, child, has_row, log, put, restore, rows, run, shoot)  # noqa: F401
from test_pb3a_plain import sql

OLD = b"photo one " * 300
KILL = "real = sb._Catalog.upsert\nsb._Catalog.upsert = lambda *a, **k: (real(*a, **k), END())"


@pytest.fixture
def moved(shoot):
    """PHOTO went to another folder on the source; the run that moved it in the backup was killed
    before the catalog was written."""
    assert run(shoot) == 0
    away = shoot.src / shoot.rel / "sub"
    away.mkdir()
    os.rename(shoot.src / shoot.rel / PHOTO, away / PHOTO)
    assert child(shoot, KILL, *argv(shoot)).returncode == 9
    shoot.new = shoot.dest / shoot.rel / "sub" / PHOTO
    assert shoot.new.read_bytes() == OLD and has_row(shoot) and restore(shoot)[0] == 1
    return shoot


def sha(env, name):
    return rows(env)[f"{env.rel}/{name}"][2]


def test_mv1_the_next_run_clears_it(moved, capsys):
    capsys.readouterr()
    assert run(moved) == 0 and not has_row(moved) and sha(moved, f"sub/{PHOTO}")
    assert "ROW CLEARED" in log(moved) and "1 row of files that had moved" in capsys.readouterr().out
    assert restore(moved)[0] == 0 and run(moved, "--verify", "full") == 0
    assert run(moved) == 0 and "ROW CLEARED" not in log(moved)


def test_mv2_other_bytes_at_the_new_place(moved):
    moved.new.write_bytes(OLD.upper())
    stamp = (moved.src / moved.rel / "sub" / PHOTO).stat().st_mtime_ns
    os.utime(moved.new, ns=(stamp, stamp))
    run(moved)
    assert has_row(moved) and restore(moved)[0] == 1


def test_mv3_a_row_without_a_hash_stays(moved):
    sql(moved, "UPDATE files SET sha256 = NULL")
    run(moved)
    assert has_row(moved)


def test_mv2_the_row_of_the_new_place_says_other_bytes(moved):
    """Not read here: its row is enough to know that it is not the same photo."""
    key = f"{moved.rel}/sub/{PHOTO}".replace("/", "\\")
    file = moved.new.stat()
    sql(moved, "INSERT INTO files SELECT ?, ?, ?, ?, ?, ?, copied_at, NULL FROM files LIMIT 1",
        key.casefold(), key, file.st_size, file.st_mtime_ns, "0" * 64,
        str(moved.src / moved.rel / "sub" / PHOTO))
    run(moved)
    assert has_row(moved) and "ROW CLEARED" not in log(moved)


@pytest.mark.parametrize("filled", [False, True])
def test_mv4_mv5_the_new_place_has_a_row_already(moved, filled):
    """As a run of 0.14.0 adopted it, and with the SHA-256 a verify filled in."""
    key = f"{moved.rel}/sub/{PHOTO}".replace("/", "\\")
    file = moved.new.stat()
    sql(moved, "INSERT INTO files SELECT ?, ?, ?, ?, ?, ?, copied_at, NULL FROM files LIMIT 1",
        key.casefold(), key, file.st_size, file.st_mtime_ns, sb._sha256_file(moved.new) if filled
        else None, str(moved.src / moved.rel / "sub" / PHOTO))
    assert run(moved) == 0 and not has_row(moved) and restore(moved)[0] == 0


def test_mv6_its_old_place_cannot_be_asked(moved, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(sb, "_group_file_state", lambda path: "unknown")
        run(moved)
    assert has_row(moved)
    assert run(moved) == 0 and not has_row(moved)


@pytest.mark.parametrize("why", ["it is back", "it cannot be asked"])
def test_mv7_its_source_is_not_gone(moved, monkeypatch, why):
    if why == "it is back":
        put(moved, PHOTO, OLD)
    else:
        real = sb._source_state
        monkeypatch.setattr(sb, "_source_state", lambda path: (
            sb.SOURCE_UNREADABLE if os.path.dirname(path).endswith(moved.rel.split("/")[-1])
            and path.endswith(PHOTO) else real(path)))
    run(moved)
    assert has_row(moved) and not any("ROW CLEARED" in line for line in log(moved).splitlines())


@pytest.mark.parametrize("kept", [True, False])
def test_mv8_killed_while_orphans_were_moved(shoot, kept):
    assert run(shoot) == 0
    os.remove(shoot.src / shoot.rel / PHOTO)
    hook = "sb._Catalog.delete = lambda *a, **k: END()"
    assert child(shoot, hook, *argv(shoot, "--move-orphans")).returncode == 9
    store = shoot.dest / sb.CATALOG_FOLDER / "orphans"
    assert len([path for path in store.rglob("*") if path.is_file()]) == 1
    if not kept:
        shutil.rmtree(sb._io(str(store)))
    assert run(shoot) == 0 and has_row(shoot) == (not kept)
    assert restore(shoot)[0] == int(not kept)


def test_an_orphan_that_is_there_keeps_its_row(shoot):
    assert run(shoot) == 0
    os.remove(shoot.src / shoot.rel / PHOTO)
    assert run(shoot) == 0 and has_row(shoot) and restore(shoot)[0] == 0


@pytest.mark.parametrize("seconds, rows_", [(0, 5), (10 ** 6, 0)])
def test_big_files_have_their_rows_by_time(shoot, seconds, rows_):
    """Killed before the 6th of 8: the files before it are recorded."""
    for index in range(8):
        put(shoot, f"BIG_{index}.NEF", b"%d" % index * 3000)
    hook = ("sb.SMALL_FILE_KB = 0\n"
            f"sb.CONVERT_COMMIT_S = {seconds}\n"
            "real, count = sb._copy_file, []\n"
            "def copy(*a, **k):\n    count.append(1)\n    return END() if len(count) == 6 else real(*a, **k)\n"
            "sb._copy_file = copy")
    assert child(shoot, hook, *argv(shoot)).returncode == 9
    assert len(rows(shoot)) == rows_
