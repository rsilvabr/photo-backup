"""v0.14.2. What passed in silence until v0.14.1: a mirror line that took a shoot out because of its first
export (the state table of the mirror, one test per row), a listed folder that is gone, folders
no line covers, videos and chosen photos whose original stays out."""
import csv
import os
import shutil
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import latest_csv, latest_log, make_tree, snapshot

import manifest_backup as mb
import mirror_backup as mir
import photo_backup
import restore_backup
import selective_backup as sb

SHOOT = "2026/260412_阿蘇 [1] 5% off"
OTHER = "2026/260301_Rio"
WHEN = 1766000000 * 10 ** 9 + 123_456_700


@pytest.fixture(autouse=True)
def closed_console(monkeypatch):
    def closed(prompt=""):
        raise EOFError
    monkeypatch.setattr("builtins.input", closed)


def answers(monkeypatch, *replies):
    queue = [str(reply) for reply in replies]

    def fake(prompt=""):
        if not queue:
            raise EOFError
        return queue.pop(0)
    monkeypatch.setattr("builtins.input", fake)
    return queue


def dated(root, spec, hours=0):
    make_tree(root, spec)
    for rel in spec:
        os.utime(root / rel, ns=(WHEN + hours * 3600 * 10 ** 9,) * 2)


@pytest.fixture
def env(tmp_path, capsys):
    """2026 with a shoot of ten photos nobody exported from, and another of 60 files, so that
    what a test takes out stays under the limit of the line."""
    src = tmp_path / "SRC"
    dated(src, {f"{SHOOT}/DSC_{n:04d}.NEF": 1000 + n for n in range(1, 11)})
    dated(src, {f"{OTHER}/DSC_{n:04d}.NEF": 3000 + n for n in range(100, 160)})
    return SimpleNamespace(root=tmp_path, src=src, dest=tmp_path / "dest", logs=tmp_path / "logs",
                           capsys=capsys, man=tmp_path / "manifest.csv")


def manifest(env, *lines, modes=None):
    """`lines`: (folder below SRC, mode, originals, mirror)."""
    with open(env.man, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["Folder", "Mode", "Originals", "Mirror"])
        writer.writerows((env.src / folder, *rest) for folder, *rest in lines)


def mirror(env, *extra, how="--unattended"):
    env.capsys.readouterr()
    argv = ["--manifest", env.man, "--dest", env.dest, "--space-margin-gb", 0, *extra]
    code = mir.main([str(item) for item in argv + ([how] if how else [])])
    env.out = env.capsys.readouterr()
    env.text = " ".join(env.out.out.split())
    return code


def backup(env, *extra):
    env.capsys.readouterr()
    code = mb.main([str(item) for item in ("--manifest", env.man, "--dest", env.dest, "--yes",
                                           "--space-margin-gb", 0, *extra)])
    env.out = env.capsys.readouterr()
    env.text = " ".join(env.out.out.split())
    return code


def place(env):
    """The folder of the backup that stands for SRC."""
    return env.dest / os.path.splitdrive(str(env.src))[1].strip("\\")


def held(env, folder=SHOOT):
    """The files the backup has below `folder`."""
    root = place(env) / folder
    return {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}


def raws(*numbers):
    return {f"DSC_{n:04d}.NEF" for n in numbers}


def export(env, *numbers, shoot=SHOOT, name="{}_v1.jpg", folder="_EXPORT"):
    dated(env.src, {f"{shoot}/{folder}/{name.format(f'DSC_{n:04d}')}": 500 + n for n in numbers}, 48)


def notes(env):
    with sqlite3.connect(env.dest / sb.CATALOG_FOLDER / "catalog.sqlite") as conn:
        found = dict(conn.execute("SELECT key, how FROM came_as"))
    conn.close()
    return found


def sql(env, *statement):
    conn = sqlite3.connect(env.dest / sb.CATALOG_FOLDER / "catalog.sqlite")
    with conn:
        conn.execute(*statement)
    conn.close()


ALL = raws(*range(1, 11))
EXPORTS = {f"_EXPORT/DSC_{n:04d}_v1.jpg" for n in range(1, 4)}


# ---- 1: the state table of the mirror (report, rows 1 to 20) ---------------------------------
@pytest.mark.parametrize("mode", ["1+", "2+", "4+"])
@pytest.mark.parametrize("before", [mirror, backup])
def test_row1_the_first_exports_take_nothing_out(env, mode, before):
    dated(env.src, {f"{SHOOT}/DSC_0004.JPG": 90, f"{SHOOT}/clip.mov": 700})
    manifest(env, ("2026", mode, "", "selection"))
    assert before(env) == 0
    export(env, 1, 2, 3)
    source = snapshot(env.src)
    kept = {"1+": 9, "2+": 2, "4+": 2}[mode]
    for night in range(3):
        assert mirror(env) == 0
        assert held(env) == ALL | EXPORTS | {"DSC_0004.JPG", "clip.mov"}
        assert f"{kept} files (" in env.text and "STAY in the backup, in 1 shoot, although" in env.text
        assert "--follow" in env.text and "came along whole, exports came later" in env.text
        # in full once, then one sentence
        assert (str(env.src / SHOOT) in env.out.out) == (night == 0)
        assert ("the same as last time" in env.text) == (night > 0)
    assert snapshot(env.src) == source


@pytest.mark.parametrize("spec", [{}, {"Thumbs.db": 10}, {"Aso-001.jpg": 20}, {"DSC_0001_v1.png": 30}])
def test_row2_an_export_folder_that_chooses_nothing(env, spec):
    manifest(env, ("2026", "1+", "", "selection"))
    assert mirror(env) == 0
    (env.src / SHOOT / "_EXPORT").mkdir()
    dated(env.src / SHOOT / "_EXPORT", spec)
    assert mirror(env) == 0 and mirror(env) == 0
    assert held(env) >= ALL


def test_row3_a_photo_that_came_whole_stays_when_its_export_goes(env):
    manifest(env, ("2026", "1+", "", "selection"))
    assert mirror(env) == 0
    export(env, 1, 2, 3)
    assert mirror(env) == 0
    (env.src / SHOOT / "_EXPORT/DSC_0002_v1.jpg").unlink()
    assert mirror(env) == 0
    assert held(env) == ALL | EXPORTS - {"_EXPORT/DSC_0002_v1.jpg"}


def test_row4_a_subfolder_the_session_leaves_out(env):
    dated(env.src, {f"{SHOOT}/_OUTTAKES/DSC_0020.NEF": 77, f"{SHOOT}/JPG/DSC_0004.JPG": 78})
    manifest(env, ("2026", "1+", "", "selection"))
    assert mirror(env) == 0
    export(env, 1)
    dated(env.src, {f"{SHOOT}/JPG/_EXPORT/DSC_0099.jpg": 79})
    assert mirror(env) == 0 and mirror(env) == 0
    assert held(env) >= ALL | {"_OUTTAKES/DSC_0020.NEF", "JPG/DSC_0004.JPG"}


@pytest.mark.parametrize("mode", ["1", "1+"])
def test_row5_a_withdrawn_export_takes_its_photo_out(env, mode):
    """What the line is for: a shoot that came as a session."""
    export(env, 1, 2, 3)
    manifest(env, ("2026", mode, "", "selection"))
    assert mirror(env) == 0
    assert held(env) == raws(1, 2, 3) | EXPORTS
    (env.src / SHOOT / "_EXPORT/DSC_0002_v1.jpg").unlink()
    assert mirror(env) == 0
    assert held(env) == raws(1, 3) | {"_EXPORT/DSC_0001_v1.jpg", "_EXPORT/DSC_0003_v1.jpg"}


@pytest.mark.parametrize("mode", ["1", "2"])
@pytest.mark.parametrize("how", ["deleted", "emptied", "renamed exports", "folder renamed"])
def test_row6_the_last_export_gone(env, mode, how):
    """A folder deleted to export again: only the exports leave, the originals wait for a person."""
    export(env, 1, 2, 3)
    dated(env.src, {f"{SHOOT}/RAW SCANS/s{n}.dng": 40 + n for n in range(3)})
    dated(env.src, {f"{SHOOT}/CaptureOne/Settings1/DSC_0001.NEF.cos": 9})
    manifest(env, ("2026", mode, "", "selection"))
    assert mirror(env) == 0
    originals = held(env) - EXPORTS
    assert len(originals) == {"1": 3, "2": 10}[mode] + 4
    folder = env.src / SHOOT / "_EXPORT"
    if how == "deleted":
        shutil.rmtree(folder)
    elif how == "folder renamed":
        folder.rename(env.src / SHOOT / "Final")
    else:
        for path in list(folder.iterdir()):
            path.unlink() if how == "emptied" else path.rename(folder / path.name.replace("DSC", "Aso"))
    for _night in range(3):
        assert mirror(env) == 0
        assert held(env) >= originals
    if how == "deleted":
        assert held(env) == originals and "STAY in the backup, in 1 shoot, although" in env.text


@pytest.mark.parametrize("between", [None, backup, mirror])
def test_row6_new_names_and_then_one_more_export(env, between):
    """The exports got new names; a later one names its original again: the shoot chooses
    photos once more, and the ones chosen before are still not known to be withdrawn."""
    export(env, 1, 2, 3)
    manifest(env, ("2026", "1", "", "selection"))
    assert mirror(env) == 0
    for number, path in enumerate(list((env.src / SHOOT / "_EXPORT").iterdir())):
        path.rename(path.with_name(f"Aso-{number}.jpg"))
    if between is not None:
        assert between(env) == 0
    export(env, 7)
    for _night in range(2):
        assert mirror(env) == 0
        assert held(env) >= raws(1, 2, 3, 7)
    for number in range(3):                 # and when the renamed ones go too
        (env.src / SHOOT / f"_EXPORT/Aso-{number}.jpg").unlink()
    assert mirror(env) == 0 and held(env) >= raws(1, 2, 3, 7)


def test_an_export_leaves_for_a_better_format_as_ever(env):
    export(env, 1, 2)
    export(env, 1, name="Aso-{}.jpg")
    manifest(env, ("2026", "1", "", "selection"))
    assert mirror(env) == 0
    dated(env.src, {f"{SHOOT}/_EXPORT/DSC_0001_v1.jxl": b"\xff\x0a" + bytes(90)}, 60)
    assert mirror(env) == 0
    assert "_EXPORT/DSC_0001_v1.jpg" not in held(env) and "_EXPORT/DSC_0001_v1.jxl" in held(env)


def test_row7_whole_again_counts_as_whole(env):
    export(env, 1, 2, 3)
    manifest(env, ("2026", "1+", "", "selection"))
    assert mirror(env) == 0
    shutil.rmtree(env.src / SHOOT / "_EXPORT")
    assert mirror(env) == 0
    assert held(env) == ALL
    export(env, 5)
    assert mirror(env) == 0
    assert held(env) >= ALL


@pytest.mark.parametrize("line,left", [
    (("2026", "1", "", "selection"), set()), (("2026", "skip", "", "selection"), set()),
    (("2026", "jpeg-only", "", "selection"), {"DSC_0004.JPG"})])
def test_row8_what_a_person_lowers_leaves(env, line, left, monkeypatch):
    dated(env.src, {f"{SHOOT}/DSC_0004.JPG": 90})
    manifest(env, ("2026", "1+", "", "selection"))
    assert mirror(env) == 0
    manifest(env, line)
    assert mirror(env, "--allow-mass-delete") == 0
    assert held(env) == left
    assert "STAY" not in env.text


def lose_exports(env, how, shoot=SHOOT):
    folder = env.src / shoot / "_EXPORT"
    if how == "deleted":
        shutil.rmtree(folder)
    elif how == "folder renamed":
        folder.rename(env.src / shoot / "Final")
    else:
        for path in list(folder.iterdir()):
            path.unlink() if how == "emptied" else path.rename(folder / path.name.replace("DSC", "Aso"))


def as_if_by_an_older_version(env):
    """What v0.14.1 leaves: no note at all."""
    sql(env, "DROP TABLE IF EXISTS came_as")
    sql(env, "DELETE FROM meta WHERE k='came_at'")


@pytest.mark.parametrize("mode", ["1", "2"])
@pytest.mark.parametrize("how", ["deleted", "emptied", "new names", "folder renamed"])
@pytest.mark.parametrize("maker", ["old", "old, then nights", "new", "in turn", "lowered"])
def test_row6_matrix(env, mode, how, maker):
    """Every way to lose an export folder, for every maker of the backup; then one photo is exported
    again, and later one of the photos not chosen."""
    export(env, 1, 2, 3, 4, 5)
    manifest(env, ("2026", mode, "", "selection"))
    if maker == "lowered":
        shutil.rmtree(env.src / SHOOT / "_EXPORT")
        manifest(env, ("2026", mode + "+", "", "selection"))
        assert mirror(env, "--allow-mass-delete") == 0                             # whole
        export(env, 1, 2, 3, 4, 5)
        assert mirror(env, "--allow-mass-delete") == 0
        manifest(env, ("2026", mode, "", "selection"))
        assert mirror(env, "--allow-mass-delete") == 0
    assert mirror(env, "--allow-mass-delete") == 0
    if maker == "in turn":
        assert mirror(env, "--allow-mass-delete") == 0
        sql(env, "UPDATE meta SET v='2026-12-01T00:00:00' WHERE k='updated_at'")
    elif maker.startswith("old"):
        as_if_by_an_older_version(env)
    if maker == "old, then nights":
        assert mirror(env, "--allow-mass-delete") == 0 and mirror(env, "--allow-mass-delete") == 0
    originals = {name for name in held(env) if name.endswith(".NEF")}
    assert originals == (raws(1, 2, 3, 4, 5) if mode == "1" else ALL)
    lose_exports(env, how)
    for _night in range(2):
        assert mirror(env, "--allow-mass-delete") == 0 and held(env) >= originals
    export(env, 2)
    for _night in range(2):
        assert mirror(env, "--allow-mass-delete") == 0 and held(env) >= originals
    export(env, 9)
    assert mirror(env, "--allow-mass-delete") == 0 and held(env) >= originals


def test_row6_an_export_in_a_format_that_is_not_taken(env):
    export(env, 1, 2, 3)
    manifest(env, ("2026", "1", "", "selection"))
    assert mirror(env, "--allow-mass-delete") == 0
    path = env.src / SHOOT / "_EXPORT/DSC_0002_v1.jpg"
    path.rename(path.with_suffix(".png"))
    (env.src / SHOOT / "_EXPORT/DSC_0003_v1.jpg").unlink()
    assert mirror(env, "--allow-mass-delete") == 0 and mirror(env) == 0
    assert held(env) == raws(1, 2) | {"_EXPORT/DSC_0001_v1.jpg"}


def test_row6_one_of_two_export_folders(env):
    export(env, 1, 2, 3)
    export(env, 1, 8, folder="WEB_export")
    manifest(env, ("2026", "1", "", "selection"))
    assert mirror(env, "--allow-mass-delete") == 0
    shutil.rmtree(env.src / SHOOT / "_EXPORT")
    assert mirror(env, "--allow-mass-delete") == 0 and held(env) >= raws(1, 2, 3, 8)
    export(env, 2)
    assert mirror(env, "--allow-mass-delete") == 0 and held(env) >= raws(1, 2, 3, 8)


@pytest.mark.parametrize("version", ["v1", "v2"])
def test_row6_seen_halfway(env, version):
    """The folder deleted and the first photos exported again before the next night, under the
    old names or new ones."""
    export(env, 1, 2, 3, 4, 5)
    manifest(env, ("2026", "1", "", "selection"))
    assert mirror(env, "--allow-mass-delete") == 0
    shutil.rmtree(env.src / SHOOT / "_EXPORT")
    dated(env.src, {f"{SHOOT}/_EXPORT/DSC_{n:04d}_{version}.jpg": 700 + n for n in (1, 2)}, 90)
    assert mirror(env, "--allow-mass-delete") == 0 and mirror(env, "--allow-mass-delete") == 0
    assert held(env) >= raws(1, 2, 3, 4, 5)


@pytest.mark.parametrize("first,then", [(("2", ""), ("1", "")), (("2+", ""), ("1+", "")),
                                        (("2", "raw+jpeg"), ("2", "raw")), (("2+", "raw+jpeg"), ("2+", "raw")),
                                        (("4+", ""), ("2+", "")), (("6", ""), ("1+", ""))])
@pytest.mark.parametrize("sheet", [False, True])
@pytest.mark.parametrize("whole_once", [False, True])
def test_row9_a_lower_mode_takes_out_what_it_says(env, first, then, sheet, whole_once):
    """... as a backup made afresh with the lower mode: also with an export that names no original."""
    dated(env.src, {f"{SHOOT}/DSC_{n:04d}.JPG": 90 + n for n in range(1, 11)})
    dated(env.src, {f"{SHOOT}/_OUTTAKES/DSC_0020.NEF": 77})
    manifest(env, ("2026", *first, "selection"))
    if whole_once:
        assert mirror(env) == 0
    export(env, 1, 2)
    if sheet:
        dated(env.src, {f"{SHOOT}/_EXPORT/Contact sheet.jpg": 33}, 48)
    assert mirror(env, "--allow-mass-delete") == 0
    def afresh():
        used, env.dest = env.dest, env.root / first[0] / then[0]
        shutil.rmtree(env.dest, ignore_errors=True)
        assert mirror(env) == 0
        found, env.dest = held(env), used
        return found
    waits = held(env) - afresh()                # out since the exports came, whatever the mode
    assert bool(waits) <= whole_once
    manifest(env, ("2026", *then, "selection"))
    assert mirror(env, "--allow-mass-delete") == 0
    assert held(env) == afresh() | waits


def test_row9_a_file_beside_that_came_or_went_is_no_lower_mode(env):
    """A RAW put beside a photo that was JPEG only; the RAW of a sidecar moved away."""
    export(env, 1)
    dated(env.src, {f"{SHOOT}/IMG_0001.JPG": 70, f"{SHOOT}/DSC_0005.xmp": 7})
    manifest(env, ("2026", "2", "", "selection"))
    assert mirror(env) == 0
    dated(env.src, {f"{SHOOT}/IMG_0001.NEF": 700})
    (env.src / SHOOT / "Best").mkdir()
    (env.src / SHOOT / "DSC_0005.NEF").rename(env.src / SHOOT / "Best/DSC_0005.NEF")
    for _night in range(2):
        assert mirror(env) == 0 and held(env) >= {"IMG_0001.JPG", "IMG_0001.NEF", "DSC_0005.xmp"}
    assert "a file beside it came or went" in env.text
    manifest(env, ("2026", "1", "", "selection"))
    assert mirror(env, "--allow-mass-delete") == 0 and "IMG_0001.JPG" not in held(env)


@pytest.mark.parametrize("high", ["2+", "6"])
def test_row9_a_lower_mode_after_the_exports(env, high):
    """Whole once, then taken by the width of its line: the person's change takes it out."""
    manifest(env, ("2026", high, "", "selection"))
    assert mirror(env) == 0
    export(env, 1, 2, 3)
    assert mirror(env) == 0 and held(env) == ALL | EXPORTS
    manifest(env, ("2026", "1+", "", "selection"))
    assert mirror(env, "--allow-mass-delete") == 0
    assert held(env) == raws(1, 2, 3) | EXPORTS


@pytest.mark.parametrize("first,then", [
    (("2026", "1+", "", "selection"), ("2026", "2+", "raw", "selection")),
    (("2026", "1+", "all", "selection"), ("2026", "1+", "raw", "selection")),
    (("2026", "6", "", "selection"), ("2026", "1+", "", "selection")),
    (("2026", "1+", "", "disk"), ("2026", "1+", "", "selection"))])
def test_row10_the_first_exports_and_a_change_of_the_manifest(env, first, then):
    dated(env.src, {f"{SHOOT}/DSC_0004.JPG": 90})
    manifest(env, first)
    assert mirror(env) == 0
    export(env, 1, 2, 3)
    manifest(env, then)
    assert mirror(env) == 0 and mirror(env) == 0
    assert held(env) == ALL | EXPORTS | {"DSC_0004.JPG"}


def test_row11_total_and_the_folders_outside(env, monkeypatch):
    dated(env.src, {"2025/a/DSC_0900.NEF": 5})
    manifest(env, ("2026", "1+", "", "selection"), ("2025", "1+", "", "selection"))
    assert mirror(env) == 0
    export(env, 1, 2, 3)
    manifest(env, ("2026", "1+", "", "selection"))
    answers(monkeypatch, 1)                 # the one file of 2025: the shoot's seven are not in it
    assert mirror(env, "--total", how="--yes") == 0
    assert held(env) == ALL | EXPORTS and held(env, "2025") == set()


@pytest.mark.parametrize("policy", ["selection", "disk"])
@pytest.mark.parametrize("name", ["2026/260412_阿蘇 [FINAL]", "2026/Done/x"])
def test_row13_renamed_and_exported_between_two_runs(env, policy, name):
    manifest(env, ("2026", "1+", "", policy))
    assert mirror(env) == 0
    (env.src / name).parent.mkdir(exist_ok=True)
    (env.src / SHOOT).rename(env.src / name)
    export(env, 1, 2, 3, shoot=name)
    for _night in range(3):
        assert mirror(env) == 0
        assert held(env) == raws(*range(4, 11)) and held(env, name) == raws(1, 2, 3) | EXPORTS
    shutil.rmtree(env.src / name / "_EXPORT")       # whole again: the copies follow, none is made anew
    assert mirror(env) == 0
    assert held(env) == set() and held(env, name) == ALL
    assert "copied 0 files" in env.text


def test_row13_the_normal_backup_does_not_call_them_gone(env):
    base = ["--source", env.src / "2026", "--base", env.src, "--dest", env.dest, "--unexported", "copy",
            "--yes", "--space-margin-gb", 0, "--move-orphans"]
    assert sb.main([str(item) for item in base]) == 0
    (env.src / SHOOT).rename(env.src / "2026/new")
    export(env, 1, 2, 3, shoot="2026/new")
    assert sb.main([str(item) for item in base]) == 0
    out = env.capsys.readouterr().out
    assert {path.name for path in (env.dest / SHOOT).iterdir()} == raws(*range(4, 11))
    assert not (env.dest / sb.CATALOG_FOLDER / sb.ORPHANS_FOLDER).exists()
    assert "renamed or moved on the source, not selected there" in out


def test_row14_a_renamed_shoot_keeps_its_note(env):
    manifest(env, ("2026", "1+", "", "selection"))
    assert mirror(env) == 0
    (env.src / SHOOT).rename(env.src / "2026/new")
    assert mirror(env) == 0 and held(env, "2026/new") == ALL
    export(env, 1, 2, 3, shoot="2026/new")
    assert mirror(env) == 0 and held(env, "2026/new") == ALL | EXPORTS


@pytest.mark.parametrize("mode", ["2", "2+"])
def test_row13_what_was_apart_before_the_shoot_got_its_name(env, mode):
    """Rejects of a `disk` line, in the backup since it had another mode: still on the disk."""
    dated(env.src, {f"{SHOOT}/_OUTTAKES/DSC_0020.NEF": 77})
    export(env, 1, 2)
    manifest(env, ("2026", "4", "", "disk"))
    assert mirror(env, "--allow-mass-delete") == 0
    manifest(env, ("2026", mode, "", "disk"))
    assert mirror(env) == 0 and "_OUTTAKES/DSC_0020.NEF" in held(env)
    (env.src / SHOOT).rename(env.src / "2026/new")
    for _night in range(2):
        assert mirror(env) == 0 and held(env) == {"_OUTTAKES/DSC_0020.NEF"}


@pytest.mark.parametrize("policy", ["selection", "disk"])
def test_row13_renamed_and_developed(env, policy):
    """The sidecars of a renamed shoot were saved again: other bytes, another date."""
    dated(env.src, {f"{SHOOT}/DSC_{n:04d}.xmp": 40 + n for n in range(1, 11)})
    manifest(env, ("2026", "1+", "", policy))
    assert mirror(env) == 0
    (env.src / SHOOT).rename(env.src / "2026/new")
    dated(env.src, {f"2026/new/DSC_{n:04d}.xmp": 80 + n for n in (4, 5)}, 30)
    export(env, 1, shoot="2026/new")
    for _night in range(2):
        assert mirror(env) == 0
        assert held(env) == {name for n in range(2, 11) for name in (f"DSC_{n:04d}.NEF", f"DSC_{n:04d}.xmp")}


@pytest.mark.parametrize("policy", ["selection", "disk"])
@pytest.mark.parametrize("when", ["with the exports", "a week later"])
def test_row13b_photos_get_new_names(env, policy, when):
    manifest(env, ("2026", "1+", "", policy))
    assert mirror(env) == 0
    if when == "a week later":
        export(env, 1, 2, 3)
        assert mirror(env) == 0 and mirror(env) == 0
        shutil.rmtree(env.src / SHOOT / "_EXPORT")
    for path in list((env.src / SHOOT).iterdir()):
        if path.is_file():
            path.rename(path.with_name(path.name.replace("DSC_", "260412_Aso_")))
    export(env, 1, 2, 3, name="260412_Aso_{}.jpg")
    for path in list((env.src / SHOOT / "_EXPORT").iterdir()):
        path.rename(path.with_name(path.name.replace("Aso_DSC_", "Aso_")))
    for _night in range(3):
        assert mirror(env) == 0
        assert held(env) >= raws(*range(4, 11))
    assert {f"260412_Aso_{n:04d}.NEF" for n in (1, 2, 3)} <= held(env)


def test_row13b_two_shoots_joined(env):
    dated(env.src, {f"2026/b/DSC_{n:04d}.NEF": 2000 + n for n in range(1, 6)}, 5)
    manifest(env, ("2026", "1+", "", "disk"))
    assert mirror(env) == 0
    for path in list((env.src / "2026/b").iterdir()):
        path.rename(env.src / SHOOT / f"{path.stem} (2).NEF")
    export(env, 1)
    assert mirror(env) == 0 and mirror(env) == 0
    assert held(env, "2026/b") == raws(2, 3, 4, 5)          # the first is chosen under its new name
    assert held(env) >= ALL


@pytest.mark.parametrize("policy", ["selection", "disk"])
def test_row13_photos_moved_away_from_their_exports(env, policy):
    """Chosen by exports from the start; the photos go into another shoot that has its own."""
    export(env, 1, 2, 3)
    export(env, 100, 101, shoot=OTHER)
    manifest(env, ("2026", "1+", "", policy))
    assert mirror(env) == 0 and held(env) == raws(1, 2, 3) | EXPORTS
    for path in list((env.src / SHOOT).glob("*.NEF")):
        path.rename(env.src / OTHER / path.name)
    for _night in range(3):
        assert mirror(env) == 0 and held(env) == raws(1, 2, 3) | EXPORTS


def test_row13b_a_twin_the_backup_has_is_no_new_name(env):
    """Two pictures of a burst, uncompressed: one size, one date. The one that is deleted leaves."""
    for n in (1, 2):
        (env.src / SHOOT / f"DSC_{n:04d}.NEF").write_bytes(b"%d" % n * 1001)
        os.utime(env.src / SHOOT / f"DSC_{n:04d}.NEF", ns=(WHEN, WHEN))
    manifest(env, ("2026", "1+", "", "selection"))
    assert mirror(env) == 0
    export(env, 5)
    assert mirror(env) == 0
    (env.src / SHOOT / "DSC_0002.NEF").unlink()
    assert mirror(env) == 0
    assert held(env) == ALL - raws(2) | {"_EXPORT/DSC_0005_v1.jpg"}


@pytest.mark.parametrize("policy", ["selection", "disk"])
def test_row15_rejects_put_apart_leave_as_ever(env, policy):
    export(env, 1, 2, 3)
    manifest(env, ("2026", "2", "", policy))
    assert mirror(env) == 0 and held(env) == ALL | EXPORTS
    (env.src / SHOOT / "_OUTTAKES").mkdir()
    for n in (8, 9):
        (env.src / SHOOT / f"DSC_{n:04d}.NEF").rename(env.src / SHOOT / f"_OUTTAKES/DSC_{n:04d}.NEF")
    assert mirror(env) == 0
    assert held(env) == ALL - raws(8, 9) | EXPORTS


@pytest.mark.parametrize("old", ["no table", "wrote in between"])
def test_row16_an_older_version_does_not_say(env, old):
    export(env, 1, 2, 3)
    manifest(env, ("2026", "2+", "", "selection"))
    assert mirror(env) == 0 and held(env) == ALL | EXPORTS
    if old == "no table":
        sql(env, "DROP TABLE came_as")
        sql(env, "DELETE FROM meta WHERE k='came_at'")
    else:                                   # a program that does not know the table changed the catalog
        sql(env, "UPDATE came_as SET how='session||'")
        sql(env, "UPDATE meta SET v='2026-12-01T00:00:00' WHERE k='updated_at'")
    manifest(env, ("2026", "1+", "", "selection"))
    for _night in range(2):
        assert mirror(env) == 0
        assert held(env) == ALL | EXPORTS
        assert "not known how it came (older version)" in env.text


def test_row17_not_known_in_a_line_without_the_plus(env):
    export(env, 1, 2, 3)
    manifest(env, ("2026", "2", "", "selection"))
    assert mirror(env) == 0
    sql(env, "DROP TABLE came_as")
    manifest(env, ("2026", "1", "", "selection"))
    assert mirror(env, "--allow-mass-delete") == 0
    assert held(env) == raws(1, 2, 3) | EXPORTS


def test_row18_not_known_and_no_export_there(env):
    export(env, 1, 2, 3)
    manifest(env, ("2026", "1", "", "selection"))
    assert mirror(env) == 0
    sql(env, "DROP TABLE came_as")
    sql(env, "DELETE FROM meta WHERE k='came_at'")
    shutil.rmtree(env.src / SHOOT / "_EXPORT")
    assert mirror(env) == 0 and mirror(env) == 0
    assert held(env) == raws(1, 2, 3)


def test_a_line_of_folders_without_the_plus_and_the_plain_mirror(tmp_path, env, monkeypatch):
    """--source: the same rules, from the options."""
    def run(*extra):
        return mir.main([str(item) for item in (
            "--source", env.src / "2026", "--base", env.src, "--dest", env.dest, "--mirror",
            "selection", "--space-margin-gb", 0, "--unattended", *extra)])
    assert run("--unexported", "copy") == 0
    export(env, 1, 2, 3)
    assert run("--unexported", "copy") == 0
    names = {path.name for path in (env.dest / SHOOT).rglob("*.NEF")}
    assert names == ALL
    assert run("--allow-mass-delete") == 0                      # --unexported copy taken away: a person's
    assert {path.name for path in (env.dest / SHOOT).rglob("*.NEF")} == raws(1, 2, 3)


def test_a_wide_exclude_is_a_persons(env):
    dated(env.src, {f"{SHOOT}/Backup/DSC_0050.NEF": 9})
    modes = env.root / "modes.csv"
    text = Path(mb.__file__).with_name(mb.MODES_FILE).read_text(encoding="utf-8")
    manifest(env, ("2026", "1+", "", "selection"))
    assert mirror(env) == 0
    export(env, 1)
    modes.write_text(text.replace("1+,no,,RAW SCANS*;RAW TIFF*;RAW GAMMA*,,", "1+,no,,RAW SCANS*,Back*,"),
                     encoding="utf-8")
    assert mirror(env, "--modes", modes) == 0
    assert held(env) == ALL | {"_EXPORT/DSC_0001_v1.jpg"}


# ---- a person says "follow my choice" -----------------------------------------------------------
def test_follow_lets_one_shoot_go_with_the_typed_number(env, monkeypatch):
    second = "2026/260500_Second"
    dated(env.src, {f"{second}/DSC_{n:04d}.NEF": 2000 + n for n in range(1, 6)})
    manifest(env, ("2026", "1+", "", "selection"))
    assert mirror(env) == 0
    export(env, 1, 2, 3)
    export(env, 1, shoot=second)
    assert mirror(env) == 0
    before = snapshot(env.dest)
    shoot = env.src / SHOOT
    assert mirror(env, "--follow", shoot) == 2                      # never unattended
    assert "cannot run with --unattended" in env.out.err
    assert mirror(env, "--follow", shoot, how="--yes") == 2         # nobody types
    answers(monkeypatch, 6)
    assert mirror(env, "--follow", shoot, how="--yes") == 2         # a wrong number
    assert snapshot(env.dest) == before
    answers(monkeypatch, 7)
    assert mirror(env, "--follow", shoot, how="--yes") == 0
    assert held(env) == raws(1, 2, 3) | EXPORTS
    trash = env.dest / sb.CATALOG_FOLDER / mir.MIRROR_TRASH_FOLDER
    assert {path.name for path in trash.rglob("*.NEF")} == raws(*range(4, 11))
    assert len(held(env, second)) == 6              # only the shoot that was named
    (env.src / SHOOT / "_EXPORT/DSC_0002_v1.jpg").unlink()
    assert mirror(env) == 0                         # from now on it follows the choice
    assert held(env) == raws(1, 3) | {"_EXPORT/DSC_0001_v1.jpg", "_EXPORT/DSC_0003_v1.jpg"}
    assert len(held(env, second)) == 6


def test_follow_a_whole_year_and_a_shoot_not_exported_stays(env, monkeypatch):
    manifest(env, ("2026", "1+", "", "selection"))
    assert mirror(env) == 0
    export(env, 1, 2, 3)
    answers(monkeypatch, 7)
    assert mirror(env, "--follow", str(env.src / "2026") + "\\", how="--yes") == 0
    assert held(env) == raws(1, 2, 3) | EXPORTS and len(held(env, OTHER)) == 60
    export(env, 100, shoot=OTHER)
    assert mirror(env) == 0 and len(held(env, OTHER)) == 61


def test_follow_nothing_there_and_a_dry_run(env):
    manifest(env, ("2026", "1+", "", "selection"))
    assert mirror(env) == 0
    assert mirror(env, "--follow", env.src / SHOOT, "--dry-run", how=None) == 0
    assert "--follow: the backup keeps nothing under that folder" in env.text
    export(env, 1, 2, 3)
    before = snapshot(env.dest)
    assert mirror(env, "--follow", env.src / SHOOT, "--dry-run", how=None) == 0
    assert "7 files (7.0 KB) will be removed" in env.text and snapshot(env.dest) == before


def test_follow_from_the_menu(env, monkeypatch):
    seen = []
    monkeypatch.setattr(photo_backup, "run_mirror", lambda argv: seen.append(argv) or 2)
    monkeypatch.setattr(photo_backup, "save_config", lambda config: None)
    replies = iter(["5", str(env.src / SHOOT), str(env.man), str(env.dest), "n", "0"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(replies))
    photo_backup.mirror_menu({"last": {}, "presets": {}})
    assert seen[0][-2:] == ["--follow", str(env.src / SHOOT)]


# ---- the note itself ------------------------------------------------------------------------------
def test_the_note_is_written_once_and_only_by_a_real_run(env):
    manifest(env, ("2026", "1+", "", "selection"))
    assert backup(env, "--dry-run") == 0 and not env.dest.exists()
    assert backup(env) == 0
    assert set(notes(env).values()) == {"whole|whole|"} and len(notes(env)) == 70
    catalog = env.dest / sb.CATALOG_FOLDER / "catalog.sqlite"
    before = catalog.read_bytes()
    assert backup(env) == 0
    assert catalog.read_bytes() == before
    shutil.rmtree(env.src / OTHER)
    export(env, 1)
    assert mirror(env, "--allow-mass-delete") == 0 and mirror(env) == 0
    assert len(notes(env)) == 11                # the notes of what has left go


def test_a_jpeg_kept_as_jxl_has_one_note(env, monkeypatch):
    """The note is by the photo's own name: turning the Jpeg column on does not lose it."""
    fake = Path(__file__).with_name("fake_jxlphoto.py")
    with open(env.man, "w", encoding="utf-8", newline="") as handle:
        handle.write(f"Folder,Mode,Originals,Mirror,Jpeg\n{env.src / '2026'},1+,,selection,jxl\n")
    dated(env.src, {f"{SHOOT}/IMG_{n:04d}.JPG": b"\xff\xd8\xff" + bytes(200 + n) for n in range(3)})
    assert mirror(env, "--jxlphoto", fake) == 0
    whole = held(env)
    assert "IMG_0001.JPG.jxl" in whole
    export(env, 1)
    assert mirror(env, "--jxlphoto", fake) == 0 and mirror(env, "--jxlphoto", fake) == 0
    assert held(env) >= whole


def test_what_stays_comes_back(env):
    manifest(env, ("2026", "1+", "", "selection"))
    assert mirror(env) == 0
    export(env, 1, 2, 3)
    assert mirror(env) == 0
    out = env.root / "back"
    assert restore_backup.main(["--backup", str(env.dest), "--to", str(out), "--yes"]) == 0
    assert {path.name for path in out.rglob("*.NEF")} >= ALL


# ---- 2: a listed folder that is gone --------------------------------------------------------------
@pytest.mark.parametrize("nested", [False, True])
def test_a_listed_folder_that_is_gone(env, nested, monkeypatch):
    lines = [("2025", "1+", "", "selection"), (SHOOT, "1+", "", "selection")]
    if nested:
        lines.append(("2026", "1+", "", "selection"))
    dated(env.src, {"2025/a/DSC_0900.NEF": 5})
    manifest(env, *lines)
    assert mirror(env) == 0
    (env.src / SHOOT).rename(env.src / "2026/260412_New")
    dated(env.src, {"2025/a/DSC_0901.NEF": 6})
    for run in (mirror, backup):
        assert run(env) == 1
        assert held(env) == ALL and "DSC_0901.NEF" in {Path(rel).name for rel in held(env, "2025")}
        said = env.out.out
        assert said.count("LISTED FOLDER GONE") >= 2 and str(env.src / SHOOT) in said
        first, last = said.index("LISTED FOLDER GONE"), said.rindex("LISTED FOLDER GONE")
        assert first < said.index("Sources:") < last
    monkeypatch.setattr("builtins.input", lambda prompt="": pytest.fail(prompt))
    assert mirror(env, "--total", how="--yes") == 1
    assert held(env) == ALL
    assert mirror(env, "--dry-run", how=None) == 1
    assert backup(env, "--verify", "quick") == 1 and "LISTED FOLDER GONE" in env.text
    assert mb.main(["--manifest", str(env.man), "--analyze"]) == 1


def test_a_missing_disk_and_a_manifest_with_nothing_left_stop(env, monkeypatch):
    manifest(env, ("2026", "1+", "", "selection"), (SHOOT, "1+", "", ""))
    assert mirror(env) == 0
    before = snapshot(env.dest)
    (env.src / "2026").rename(env.src / "2026b")
    assert mirror(env) == 2 and "folder does not exist" in env.out.err
    assert backup(env) == 2
    (env.src / "2026b").rename(env.src / "2026")
    (env.src / SHOOT).rename(env.src / "2026/x")
    monkeypatch.setattr(sb, "_source_state", lambda path: sb.SOURCE_UNREADABLE)
    assert mirror(env) == 2                                 # not proven: as a disk that is not there
    assert snapshot(env.dest) == before


def test_a_shoot_with_its_own_line_waits_for_the_manifest(env):
    """Renamed inside another line: not copied a second time, unattended; moved once the manifest is right."""
    manifest(env, ("2026", "1+", "", "selection"), (SHOOT, "4+", "", "selection"))
    assert mirror(env) == 0
    (env.src / SHOOT).rename(env.src / "2026/new")
    dated(env.src, {"2026/new/DSC_0099.NEF": 9})
    for run in (mirror, backup):
        assert run(env) == 1
        assert held(env) == ALL and held(env, "2026/new") == raws(99)
        assert "10 of its files lie under another line now" in env.text and "NOT copied a second time" in env.text
    assert "WAITS FOR THE MANIFEST" in latest_log(env.logs)
    manifest(env, ("2026", "1+", "", "selection"), ("2026/new", "4+", "", "selection"))
    assert mirror(env) == 0 and "copied 0 files" in env.text
    assert held(env) == set() and held(env, "2026/new") == ALL | raws(99)


def test_a_year_under_a_new_name_says_what_it_costs(env, monkeypatch):
    dated(env.src, {f"2025/a/DSC_{n:04d}.NEF": 100 + n for n in range(5)})
    manifest(env, ("2026", "1+", "", "selection"), ("2025", "1+", "", "selection"))
    assert mirror(env) == 0
    (env.src / "2025").rename(env.src / "2025 Japan")
    assert mirror(env) == 1 and "Nothing of its backup is touched (5 files" in env.text
    manifest(env, ("2026", "1+", "", "selection"), ("2025 Japan", "1+", "", "selection"))
    for run in (backup, mirror):
        assert run(env, "--dry-run", **({"how": None} if run is mirror else {})) == 0
        assert "COPIED AGAIN: 5 files" in env.text and str(env.src / "2025") in env.out.out.replace("\n  ", " ")
    assert mirror(env) == 0 and len(held(env, "2025 Japan")) == len(held(env, "2025")) == 5
    for run in (mirror, backup):                            # named in every run until it is out
        assert run(env) == 0
        assert "COPIED AGAIN" not in env.text and "IN NO LINE ANY MORE" in env.text and "--total" in env.text
    assert "no other copy" not in env.text.casefold()
    answers(monkeypatch, 5)
    assert mirror(env, "--total", how="--yes") == 0
    assert held(env, "2025") == set() and "NO OTHER COPY" not in env.text
    assert mirror(env) == 0 and "IN NO LINE ANY MORE" not in env.text


def test_a_total_mirror_says_what_has_no_other_copy(env):
    """The other photos of a shoot that came whole stay under the old name of the year only."""
    dated(env.src, {f"2025/a/DSC_{n:04d}.NEF": 100 + n for n in range(1, 6)})
    manifest(env, ("2026", "1+", "", "selection"), ("2025", "1+", "", "selection"))
    assert mirror(env) == 0
    export(env, 1, 2, shoot="2025/a")
    assert mirror(env) == 0 and len(held(env, "2025")) == 7
    (env.src / "2025").rename(env.src / "2025 Japan")
    manifest(env, ("2026", "1+", "", "selection"), ("2025 Japan", "1+", "", "selection"))
    assert mirror(env) == 0 and "3 of them have no other copy here" in env.text
    before = snapshot(env.dest)
    assert mirror(env, "--total", how="--yes") == 2         # nobody types
    assert "3 files of them have NO OTHER COPY in this backup" in env.text
    assert snapshot(env.dest) == before


def test_a_folder_that_is_only_not_listed_is_not_named_as_left(env):
    dated(env.src, {"2025/a/DSC_0900.NEF": 5})
    manifest(env, ("2026", "1+", "", "selection"), ("2025", "1+", "", "selection"))
    assert mirror(env) == 0
    manifest(env, ("2026", "1+", "", "selection"))
    assert mirror(env) == 0 and "IN NO LINE ANY MORE" not in env.text


@pytest.mark.parametrize("answer", ["", "n"])
def test_the_menu_has_its_own_words_for_a_folder_that_is_gone(env, monkeypatch, capsys, answer):
    lines = [("2026", "1+", "", ""), ("2025", "1+", "", "")]
    dated(env.src, {"2025/a/DSC_0900.NEF": 5})
    manifest(env, *lines)
    assert backup(env) == 0
    shutil.rmtree(env.src / "2025")
    dated(env.src, {f"{SHOOT}/DSC_0050.NEF": 50})
    monkeypatch.setattr(photo_backup, "run_manifest", lambda argv: mb.main(
        argv + ["--space-margin-gb", "0"]))
    monkeypatch.setattr(photo_backup, "save_config", lambda config: None)
    replies = iter([str(env.man), str(env.dest), "2", "n", "", answer, "", "", ""])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(replies))
    photo_backup.manifest_flow({"last": {}, "presets": {}})
    out = capsys.readouterr().out
    assert "could not be read" not in out
    assert "A folder of the manifest is not there" in out and str(env.src / "2025") in out
    assert "finished with problems" not in out
    assert ("DSC_0050.NEF" in held(env)) == (answer == "")          # Enter = yes: nothing is lost by it


# ---- 3: folders no line covers --------------------------------------------------------------------
def beside(env, *folders, root=False, monkeypatch=None):
    found = mb.folders_beside([str(env.src / name) for name in folders], str(env.dest))
    return {Path(path).name: files for path, files, _note in found}


def test_a_new_year_is_named_and_not_copied(env):
    dated(env.src, {"2027/a/DSC_0001.NEF": 5, "2027/b/DSC_0002.NEF": 6, "Lightroom/x.lrcat": 9})
    manifest(env, ("2026", "1+", "", "selection"))
    for run in (backup, mirror):
        assert run(env) == 0
        assert f"{env.src / '2027'} 2 files" in env.text and "Lightroom" not in env.text
        assert not (place(env) / "2027").exists()
    assert "NOT IN THE MANIFEST" in latest_log(env.logs)


def test_which_folders_beside_are_named(env, monkeypatch):
    dated(env.src, {"2025/a.NEF": 5, "2027 Japan/a.NEF": 5, "Travel/a.NEF": 5, "Fotos 1/a.NEF": 5,
                    "Fotos 2/a.NEF": 5, "$RECYCLE.BIN/a": 1})
    (env.src / "2024").mkdir()                              # empty: nothing to name
    assert beside(env, "2026") == {"2025": 1, "2027 Japan": 1}
    assert beside(env, "Fotos 1") == {"Fotos 2": 1}
    both = {"2027 Japan": 1, "Travel": 1, "Fotos 1": 1, "Fotos 2": 1}
    assert mb.folders_beside([str(env.src / "2025"), str(env.src / "2026")], str(env.dest),
                             {"$recycle.bin"}) == [(str(env.src / name), 1, "") for name in
                                                   sorted(both, key=str.casefold)]
    assert beside(env, "2025", "2026", "Travel", "2027 Japan", "Fotos 1", "Fotos 2",
                  "$RECYCLE.BIN") == {}
    assert beside(env, SHOOT) == {"260301_Rio": 60}
    assert beside(env, SHOOT, "2026") == {"2025": 1, "2027 Japan": 1}      # 2026 is covered


# ---- 4: videos ------------------------------------------------------------------------------------
@pytest.mark.parametrize("mode", ["1", "2+"])
def test_videos_of_an_exported_shoot_are_named(env, mode):
    dated(env.src, {f"{SHOOT}/a.MOV": 2000, f"{SHOOT}/b.mp4": 3000, f"{SHOOT}/_EXPORT/cut.mp4": 1000,
                    f"{SHOOT}/DSC_0001.MOV": 9, f"{OTHER}/c.mov": 7})
    export(env, 1)
    manifest(env, ("2026", mode, "", "selection"))
    assert backup(env) == 0
    assert "videos in folders with an export, in no backup: 3 files" in env.text
    assert "(2 .mp4, 1 .mov)" in env.text
    assert "a.MOV" not in held(env) and "DSC_0001.MOV" in held(env)
    log = latest_log(env.logs)
    assert log.count("VIDEO NOT SELECTED " + str(env.src)) == 3


def test_videos_the_backup_holds_are_not_named(env):
    dated(env.src, {f"{SHOOT}/a.MOV": 2000, f"{OTHER}/c.mov": 7})
    manifest(env, ("2026", "1+", "", "selection"))
    assert mirror(env) == 0
    export(env, 1)
    assert mirror(env) == 0 and "a.MOV" in held(env) and "videos in folders" not in env.text
    dated(env.src, {f"{SHOOT}/new.MOV": 3})
    assert mirror(env) == 0 and "in no backup: 1 file," in env.text


# ---- 5: chosen photos without their original --------------------------------------------------------
def chosen(env):
    return list(csv.DictReader(latest_csv(env.logs, "_chosen_alone.csv").splitlines()))


def test_exports_with_new_names(env):
    export(env, 1, 2, 3, name="Aso-{}.jpg")
    dated(env.src, {f"{SHOOT}/_EXPORT/16B/Aso-DSC_0001.jxl": 9})
    manifest(env, ("2026", "1+", "", ""))
    assert backup(env) == 0
    assert "CHOSEN, WITHOUT THEIR ORIGINAL: 3 pictures in 1 shoot" in env.text
    assert f"{env.src / SHOOT} (3)" in env.text and "scans of film" not in env.text
    assert len(chosen(env)) == 3
    assert backup(env, "--dry-run") == 0 and "CHOSEN, WITHOUT" in env.text
    manifest(env, ("2026", "2", "", ""))                    # every original comes along: nothing to say
    assert backup(env) == 0 and "CHOSEN, WITHOUT" not in env.text


def test_new_names_in_a_shoot_that_came_whole_are_no_loss(env):
    manifest(env, ("2026", "1+", "", "selection"))
    assert mirror(env) == 0
    export(env, 1, 2, 3, name="Aso-{}.jpg")
    assert mirror(env) == 0 and "CHOSEN, WITHOUT" not in env.text
    assert held(env) >= ALL


def test_what_was_said_is_said_in_one_line(env):
    second = "2026/260500_Second"
    dated(env.src, {f"{second}/DSC_{n:04d}.NEF": 2000 + n for n in range(1, 6)})
    manifest(env, ("2026", "1+", "", "selection"))
    assert mirror(env) == 0
    export(env, 1, 2, 3)
    later = "2026/260600_Later"
    dated(env.src, {f"{later}/DSC_{n:04d}.NEF": 4000 + n for n in range(1, 6)})
    export(env, 1, 2, shoot=later, name="Rio-{}.jpg")
    assert mirror(env, "--dry-run", how=None) == 0          # a dry run says it in full, and is no night
    for night in range(2):
        assert mirror(env) == 0
        chosen_line, = (line for line in env.out.out.splitlines() if line.startswith("CHOSEN, WITHOUT"))
        assert "2 pictures in 1 shoot" in chosen_line and "mode 2" in chosen_line and ".csv" in chosen_line
        assert (str(env.src / later) + " (2)" in chosen_line) == (night == 0)
        assert ("the same as last time" in chosen_line) == (night == 1)
    export(env, 1, shoot=second)                            # another shoot: only that one is new
    assert mirror(env) == 0
    assert "1 of these shoots as last time; new:" in env.text
    assert str(env.src / second) in env.out.out and str(env.src / SHOOT) not in env.out.out
    catalog = env.dest / sb.CATALOG_FOLDER / "catalog.sqlite"
    assert mirror(env) == 0
    before = catalog.read_bytes()
    assert mirror(env) == 0 and catalog.read_bytes() == before


def test_a_second_folder_of_results(env):
    export(env, 1)
    dated(env.src, {f"{SHOOT}/Delivered/web/DSC_{n:04d}.jpg": n for n in (1, 2, 3, 4)}, hours=50)
    manifest(env, ("2026", "1+", "", ""))
    assert backup(env) == 0
    assert "CHOSEN, WITHOUT THEIR ORIGINAL: 3 pictures" in env.text
    assert {Path(row["picture"]).name for row in chosen(env)} == {f"DSC_{n:04d}.jpg" for n in (2, 3, 4)}


def test_the_cameras_own_jpeg_in_a_folder_is_no_choice(env):
    export(env, 1)
    dated(env.src, {f"{SHOOT}/JPG/DSC_{n:04d}.JPG": n for n in range(1, 11)})
    dated(env.src, {f"{SHOOT}/_OUTTAKES/DSC_0003.jpg": 5}, hours=70)
    manifest(env, ("2026", "1+", "", ""))
    assert backup(env) == 0 and "CHOSEN, WITHOUT" not in env.text


def test_a_panorama(env):
    export(env, 2, name="{}-Pano-Edit.jpg")
    manifest(env, ("2026", "1+", "", ""))
    assert backup(env) == 0
    assert "CHOSEN, WITHOUT THEIR ORIGINAL: 1 picture in 1 shoot" in env.text
    export(env, 3, 4)
    assert backup(env) == 0 and "CHOSEN, WITHOUT" not in env.text


def test_film_scans_are_worded_apart(env):
    film = "2026/film"
    dated(env.src, {f"{film}/0000{n}.tif": n for n in range(10, 14)})
    dated(env.src, {f"{film}/_EXPORT/Roll3_{n}.jpg": n for n in range(3)})
    dated(env.src, {"2026/only_exports/_EXPORT/Roll4_1.jpg": 5})        # no scan beside: nothing to find
    manifest(env, ("2026", "1", "", ""))
    assert backup(env) == 0
    assert "3 pictures in 1 shoot" in env.text
    assert "In 1 of these shoots no RAW lies beside the exports: scans of film" in env.text


# ---- v0.14.2: new names that fall on old names -----------------------------------------------
def content(env, *numbers):
    """The photos of SHOOT under a content of their own, so that a copy can be told by its bytes."""
    for n in numbers:
        path = env.src / SHOOT / f"DSC_{n:04d}.NEF"
        path.write_bytes(b"<%04d>" % n + bytes(1000 + n))
        os.utime(path, ns=(WHEN + n * 60 * 10 ** 9,) * 2)


def bytes_of(root, folder=SHOOT):
    return {path.read_bytes() for path in (root / folder).rglob("*") if path.is_file()}


def number_anew(env, name="DSC_{:04d}{}", ending=None, start=1):
    """The photos of SHOOT get new numbers without gaps, their exports go along."""
    folder, steps = env.src / SHOOT, []
    for number, path in enumerate(sorted(p for p in folder.iterdir() if p.is_file()), start):
        new = name.format(number, "")
        for item in [path, *(folder / "_EXPORT").glob(path.stem + "_v1.*")]:
            aside = item.with_name("~" + item.name)
            item.rename(aside)
            to = item.name.replace(path.stem, new)
            steps.append((aside, item.with_name(new + (ending or path.suffix) if item == path else to)))
    for aside, to in steps:
        aside.rename(to)


def left_alone(env):
    """The photos on the disk (by their bytes) that the backup has no copy of."""
    return {data[:6] for data in bytes_of(env.src) - bytes_of(place(env))}


@pytest.mark.parametrize("policy", ["selection", "disk"])
def test_numbered_anew_on_names_the_backup_knows(env, policy):
    """80 photos came whole, 5 were exported; 20 are deleted and the others numbered anew. What lay under
    a name that is gone now stays, though the backup has a copy of another photo under the new one."""
    content(env, *range(1, 81))
    dated(env.src, {f"{OTHER}/more_{n:04d}.NEF": 3000 + n for n in range(300)})
    manifest(env, ("2026", "1+", "", policy))
    assert mirror(env) == 0
    export(env, 10, 30, 45, 60, 78)
    assert mirror(env) == 0
    for n in range(3, 81, 4):
        (env.src / SHOOT / f"DSC_{n:04d}.NEF").unlink()
    number_anew(env)
    source = snapshot(env.src)
    for _night in range(3):
        assert mirror(env) == 0
        # not kept: the old copy under a name that an exported photo has now
        lost = left_alone(env)
        assert len(lost) == 2
        assert lost <= {path.read_bytes()[:6] for path in
                        (env.dest / sb.CATALOG_FOLDER / "trash_versions").rglob("*.NEF")}
    assert snapshot(env.src) == source


@pytest.mark.parametrize("policy", ["selection", "disk"])
@pytest.mark.parametrize("old,new", [(".jpeg", ".jpg"), (".JPEG", ".jpg"), (".tiff", ".tif"), (".jpg", ".JPEG"),
                                     (".NEF", ".nef")])
@pytest.mark.parametrize("name", ["DSC_{:04d}{}", "Aso_{:04d}{}"])
def test_an_ending_written_another_way(env, policy, old, new, name):
    content(env, *range(1, 11))
    for path in list((env.src / SHOOT).iterdir()):
        path.rename(path.with_suffix(old))
    manifest(env, ("2026", "1+", "", policy))
    assert mirror(env) == 0
    export(env, 4)
    assert mirror(env) == 0
    number_anew(env, name, new)
    for _night in range(2):
        assert mirror(env, "--allow-mass-delete") == 0 and left_alone(env) == set()


@pytest.mark.parametrize("policy", ["selection", "disk"])
@pytest.mark.parametrize("case", ["one up", "twice in a row", "folder too", "with the first exports", "backwards",
                                  "a copy beside", "empty files"])
def test_new_names_and_something_else(env, policy, case):
    """The neighbours of the two: nothing that is on the disk is left without a copy."""
    content(env, *range(1, 11))
    if case == "a copy beside":                             # the same bytes twice
        shutil.copy2(env.src / SHOOT / "DSC_0009.NEF", env.src / SHOOT / "DSC_0009 copy.NEF")
    if case == "empty files":
        for n in (2, 9):
            (env.src / SHOOT / f"DSC_{n:04d}.NEF").write_bytes(b"")
            os.utime(env.src / SHOOT / f"DSC_{n:04d}.NEF", ns=(WHEN + n * 10 ** 9,) * 2)
    manifest(env, ("2026", "1+", "", policy))
    assert mirror(env) == 0
    if case != "with the first exports":
        # of the first photo: nothing takes the name of a photo that is still wanted
        export(env, 1)
        assert mirror(env) == 0
    if case == "one up":
        number_anew(env, start=2)
    elif case == "backwards":
        for path in sorted((env.src / SHOOT).glob("*.NEF")):
            path.rename(path.with_name(f"~{11 - int(path.stem[-4:]):04d}.NEF"))
        for path in list((env.src / SHOOT).glob("~*.NEF")):
            path.rename(path.with_name(f"DSC_{path.stem[1:]}.NEF"))
        (env.src / SHOOT / "_EXPORT/DSC_0001_v1.jpg").rename(env.src / SHOOT / "_EXPORT/DSC_0010_v1.jpg")
    else:
        (env.src / SHOOT / "DSC_0003.NEF").unlink()
        number_anew(env)
        if case == "twice in a row":
            assert mirror(env, "--allow-mass-delete") == 0
            (env.src / SHOOT / "DSC_0002.NEF").unlink()
            number_anew(env, start=4)
        elif case == "with the first exports":
            export(env, 1)
        elif case == "folder too":
            (env.src / SHOOT).rename(env.src / "2026/new")
    before = bytes_of(place(env))
    for _night in range(2):
        assert mirror(env, "--allow-mass-delete") == 0
        there = bytes_of(place(env), "2026")
        lost = {data for data in bytes_of(env.src, "2026") & before if data not in there}
        # a photo whose old name an exported one has now: replaced, its copy in trash_versions
        stored = {path.read_bytes() for path in (env.dest / sb.CATALOG_FOLDER).rglob("trash_versions/**/*.NEF")}
        assert lost <= stored and len(lost) <= 1
        if case == "empty files":
            assert sum(path.stat().st_size == 0 for path in (place(env) / SHOOT).glob("*.NEF")) == 2


@pytest.mark.parametrize("mode,step", [("1+", 10 ** 8), ("1+", 0), ("2", 0)])
def test_a_photo_that_waits_under_its_new_name_keeps_its_old_copy(env, mode, step):
    """A burst of one size, numbered anew: the exported photo has the name of another one with the same size and
    nearly the same date, or the very same. The mirror asks about that, nobody is there: its copy under the old name stays."""
    for n in range(1, 11):
        path = env.src / SHOOT / f"DSC_{n:04d}.NEF"
        path.write_bytes(b"<%04d>" % n + bytes(2000))
        os.utime(path, ns=(WHEN + n * step,) * 2)
    export(env, 100, shoot=OTHER)
    if mode == "2":
        export(env, 10)
    manifest(env, ("2026", mode, "", "disk"))
    assert mirror(env) == 0
    if mode != "2":
        export(env, 10)
    assert mirror(env) == 0
    (env.src / SHOOT / "DSC_0003.NEF").unlink()
    number_anew(env)
    for _night in range(2):
        assert mirror(env) == 1 and "DSC_0010.NEF" in held(env)
        assert left_alone(env) == set()


@pytest.mark.parametrize("answer,left", [("keep", True), ("replace", False)])
def test_move_orphans_and_a_photo_that_waits(env, answer, left):
    """The plain backup: the photo that has the new name was not copied, so its old copy is no orphan."""
    content(env, *range(1, 11))
    argv = [str(item) for item in ("--source", env.src / "2026", "--dest", env.dest, "--base", env.src, "--unexported",
                                   "copy", "--yes", "--space-margin-gb", 0, "--move-orphans")]
    root = env.dest / "2026" / Path(SHOOT).name
    assert sb.main(argv) == 0
    export(env, 10)
    assert sb.main(argv) == 0 and len(list(root.glob("*.NEF"))) == 10
    (env.src / SHOOT / "DSC_0003.NEF").unlink()
    number_anew(env)
    assert sb.main(argv + ["--changed", answer]) == 0
    assert (root / "DSC_0010.NEF").is_file() == left
    assert b"<0010>" in {path.read_bytes()[:6] for path in root.glob("*.NEF")}


def test_a_copy_among_the_rejects_of_another_shoot_is_not_its_new_place(env):
    """The same bytes twice, one of them in `_OUTTAKES` of a shoot that comes first; the other gets a
    new name. And a real reject, put apart in its own shoot, leaves as ever."""
    content(env, *range(1, 11))
    export(env, 1, 2, 3)
    dated(env.src, {"2026/1st/DSC_0500.NEF": 5, "2026/1st/_EXPORT/DSC_0500.jpg": 6})
    (env.src / "2026/1st/_OUTTAKES").mkdir()
    shutil.copy2(env.src / SHOOT / "DSC_0002.NEF", env.src / "2026/1st/_OUTTAKES/DSC_0002.NEF")
    manifest(env, ("2026", "1", "", "selection"))
    assert mirror(env) == 0 and held(env) == raws(1, 2, 3) | EXPORTS
    shutil.rmtree(env.src / SHOOT / "_EXPORT")
    (env.src / SHOOT / "_OUTTAKES").mkdir()
    (env.src / SHOOT / "DSC_0003.NEF").rename(env.src / SHOOT / "_OUTTAKES/DSC_0003.NEF")
    (env.src / SHOOT / "DSC_0002.NEF").rename(env.src / SHOOT / "Aso_0002.NEF")
    export(env, 1)
    for _night in range(2):
        assert mirror(env) == 0
        assert held(env) == raws(1, 2) | {"_EXPORT/DSC_0001_v1.jpg"}


def test_deleted_withdrawn_and_put_apart_leave_after_new_numbers(env):
    """A name that is taken again keeps nothing by itself: what is gone from the disk leaves."""
    content(env, *range(1, 11))
    export(env, 1, 2, 3, 4)
    manifest(env, ("2026", "1", "", "selection"))
    assert mirror(env) == 0 and held(env) >= raws(1, 2, 3, 4)
    (env.src / SHOOT / "DSC_0004.NEF").unlink()             # deleted, with its export
    (env.src / SHOOT / "_EXPORT/DSC_0004_v1.jpg").unlink()
    (env.src / SHOOT / "_EXPORT/DSC_0003_v1.jpg").unlink()  # withdrawn
    (env.src / SHOOT / "_OUTTAKES").mkdir()                 # put apart
    (env.src / SHOOT / "DSC_0002.NEF").rename(env.src / SHOOT / "_OUTTAKES/DSC_0002.NEF")
    (env.src / SHOOT / "_EXPORT/DSC_0002_v1.jpg").unlink()
    number_anew(env)                                        # other photos have the names 2 to 4 now
    assert mirror(env, "--allow-mass-delete") == 0
    assert held(env) == raws(1) | {"_EXPORT/DSC_0001_v1.jpg"}


# ---- v0.14.2: a listed folder that is gone, and what its sentence promises -------------------
def test_both_names_of_a_year_in_the_manifest(env):
    """No larger line covers the old place: the run says that the next one copies again, and it does."""
    dated(env.src, {f"2025/a/DSC_{n:04d}.NEF": 100 + n for n in range(5)})
    manifest(env, ("2026", "1+", "", "selection"), ("2025", "1+", "", "selection"))
    assert mirror(env) == 0
    (env.src / "2025").rename(env.src / "2025 Japan")
    manifest(env, ("2026", "1+", "", "selection"), ("2025", "1+", "", "selection"),
             ("2025 Japan", "1+", "", "selection"))
    for run in (mirror, backup):
        assert run(env) == 1 and held(env, "2025 Japan") == set()
        assert "These 5 files (" in env.text and "are copied again under the new name" in env.text
        assert "give the folder its old name back" in env.text
        assert "then moves" not in env.text
    manifest(env, ("2026", "1+", "", "selection"), ("2025 Japan", "1+", "", "selection"))
    assert mirror(env) == 0 and "copied 5 files" in env.text
    assert len(held(env, "2025")) == len(held(env, "2025 Japan")) == 5


def test_a_year_and_a_shoot_gone_at_once_each_with_its_own_words(env):
    dated(env.src, {f"2025/a/DSC_{n:04d}.NEF": 100 + n for n in range(5)})
    lines = ("2026", "1+", "", "selection"), (SHOOT, "4+", "", "selection")
    manifest(env, *lines, ("2025", "1+", "", "selection"))
    assert mirror(env) == 0
    (env.src / "2025").rename(env.src / "2025 Japan")
    (env.src / SHOOT).rename(env.src / "2026/new")
    manifest(env, *lines, ("2025", "1+", "", "selection"), ("2025 Japan", "1+", "", "selection"))
    assert mirror(env) == 1
    assert "the next run then moves 10 of these copies inside the backup" in env.text
    assert "The other 5 files (" in env.text and "are copied again under the new name" in env.text
    manifest(env, lines[0], ("2025 Japan", "1+", "", "selection"))
    assert mirror(env) == 0 and "copied 5 files" in env.text
    assert held(env, "2026/new") == ALL and held(env) == set()


# ---- v0.14.2: the older program in between ---------------------------------------------------
@pytest.mark.parametrize("program", ["mirror_backup 0.14.1", "manifest_backup 0.14.1", "selective_backup 0.14.0"])
def test_the_older_program_in_the_same_second_is_told_by_its_version(env, program):
    manifest(env, ("2026", "1+", "", "selection"))
    assert mirror(env) == 0

    def known():
        catalog = sb._Catalog(str(env.dest), create=False, readonly=True)
        try:
            return catalog.came_known
        finally:
            catalog.close()
    assert known()
    sql(env, "UPDATE meta SET v=? WHERE k='updated_by'", (program,))         # the time stays
    assert not known()
    dated(env.src, {f"{SHOOT}/DSC_0050.NEF": 50})
    assert mirror(env) == 0 and known()


def test_one_version_everywhere():
    import captureone_backup
    assert {module.__version__ for module in (sb, mb, mir, photo_backup, restore_backup, captureone_backup)} == {
        "0.14.3"}
