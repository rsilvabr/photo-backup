"""What passed in silence until v0.14.1: a mirror line that took a shoot out because of its first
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
    for _night in range(3):
        assert mirror(env) == 0
        assert held(env) == ALL | EXPORTS | {"DSC_0004.JPG", "clip.mov"}
    assert snapshot(env.src) == source
    kept = {"1+": 9, "2+": 2, "4+": 2}[mode]
    assert f"{kept} files (" in env.text and "STAY in the backup although" in env.text
    assert str(env.src / SHOOT) in env.out.out and "--follow" in env.text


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
        assert held(env) == originals and "STAY in the backup although" in env.text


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
        sql(env, "UPDATE came_as SET how='session'")
        sql(env, "UPDATE meta SET v='2026-12-01T00:00:00' WHERE k='updated_at'")
    manifest(env, ("2026", "1+", "", "selection"))
    for _night in range(2):
        assert mirror(env) == 0
        assert held(env) == ALL | EXPORTS
        assert "not known how it came (an older version)" in env.text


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
    assert set(notes(env).values()) == {"whole"} and len(notes(env)) == 70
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
    assert "videos in folders with an export, not selected: 3 files" in env.text
    assert "(2 .mp4, 1 .mov)" in env.text
    assert "a.MOV" not in held(env) and "DSC_0001.MOV" in held(env)
    log = latest_log(env.logs)
    assert log.count("VIDEO NOT SELECTED " + str(env.src)) == 3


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
