"""v0.14.3. A photo whose dates were changed and that then got another name, folder or year is not gone: one test for each
row of the state table. The photos have contents of their own, as real ones do."""
import csv
import os
import random
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import latest_csv, latest_log, snapshot
from test_mend import closed_console, manifest, mirror, place, sql  # noqa: F401
from test_mend import held as held_below

import mirror_backup as mir
import selective_backup as sb

SHOOT = "2025/250310_阿蘇 [1] 5% off"
OTHER = "2025/250601_Rio"
WHEN = 1766000000 * 10 ** 9 + 123_456_700
HOUR = 3600 * 10 ** 9
POLICIES = ["", "disk", "selection"]


def photo(path, uid, size=None):
    """A head of its own (its dates), then a picture no other photo has."""
    data = random.Random(uid)
    size = size or (400 + uid if path.suffix in (".xmp", ".cos") else 70_000 + 97 * uid)
    path.parent.mkdir(parents=True, exist_ok=True)
    head = f"<{uid:06d}>DATE".encode() + data.randbytes(8) + b"\0" * 300
    path.write_bytes((head + data.randbytes(size))[:size])
    os.utime(path, ns=(WHEN + uid * 60 * 10 ** 9,) * 2)


@pytest.fixture
def env(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(mir, "MIRROR_MAX_DELETE_PERCENT", 0)
    src = tmp_path / "SRC"
    for n in range(1, 11):
        photo(src / SHOOT / f"DSC_{n:04d}.NEF", n)
    photo(src / SHOOT / "DSC_0002.xmp", 20)
    photo(src / SHOOT / "Day 2/DSC_0050.NEF", 21)
    for n in range(30, 40):
        photo(src / OTHER / f"IMG_{n:04d}.NEF", n)
    return SimpleNamespace(root=tmp_path, src=src, dest=tmp_path / "dest", logs=tmp_path / "logs", capsys=capsys,
                           man=tmp_path / "manifest.csv")


def held(env, folder=SHOOT):
    return held_below(env, folder)


def ids(root):
    """{id: path below root} of every photo below a folder."""
    found = {}
    for path in root.rglob("*"):
        if path.is_file() and "_photo_backup" not in path.parts:
            found[path.read_bytes()[:8]] = path.relative_to(root).as_posix()
    return found


def actions(env):
    return list(csv.DictReader(latest_csv(env.logs, "_actions.csv").splitlines()))


def lost(env):
    """The photos of the source that have no copy."""
    return sorted(path for uid, path in ids(env.src).items() if uid not in ids(place(env)))


def nights(env, count=2):
    source = snapshot(env.src)
    for _ in range(count):
        assert mirror(env) == 0, env.text
    assert snapshot(env.src) == source


def export(env, *numbers, shoot=SHOOT):
    for n in numbers:
        photo(env.src / shoot / f"_EXPORT/DSC_{n:04d}_v1.jpg", 100 + n)


def backed_up(env, policy="", mode="1+", years=("2025",)):
    """The shoot came whole, then three photos were chosen."""
    manifest(env, *((year, mode, "", policy) for year in years))
    nights(env, 1)
    export(env, 1, 2, 3)
    nights(env, 1)
    assert not lost(env)


def photos(env, shoot=SHOOT):
    return sorted(path for path in (env.src / shoot).rglob("*") if path.is_file() and "_EXPORT" not in path.parts)


def hours(env, by=-1, shoot=SHOOT):
    for path in photos(env, shoot):
        os.utime(path, ns=(path.stat().st_mtime_ns + by * HOUR,) * 2)


def clock(env, longer=0, shoot=SHOOT):
    """A program sets the clock right inside the photos: other bytes in the head, a new date of the file."""
    for n, path in enumerate(photos(env, shoot)):
        if path.suffix == ".NEF":
            data = path.read_bytes()
            at = data.index(b"DATE") + 4
            path.write_bytes(data[:at] + bytes([n + 1] * 8) + b"\1" * longer + data[at + 8:])
            os.utime(path, ns=(WHEN + 10 ** 6 * HOUR // 1000 + n,) * 2)


def zones(env):
    hours(env, 9)


def touched(env):
    for n, path in enumerate(photos(env)):
        os.utime(path, ns=(WHEN + 1000 * HOUR + n * 10 ** 7,) * 2)


def clock_longer(env):
    clock(env, 57)


DATES = [hours, zones, touched, clock, clock_longer]


def move(env, new, old=SHOOT):
    (env.src / new).parent.mkdir(parents=True, exist_ok=True)
    (env.src / old).rename(env.src / new)


def new_names(env, shoot=SHOOT):
    for n, path in enumerate(sorted((env.src / shoot).glob("*.NEF")), 1):
        for each in (path, *path.parent.glob(f"_EXPORT/{path.stem}*"), *path.parent.glob(f"{path.stem}.xmp")):
            each.rename(each.with_name(each.name.replace(path.stem, f"Aso-{n:03d}")))


def split(env):
    (env.src / "2025/Part").mkdir()
    for path in photos(env)[::2]:
        path.rename(env.src / "2025/Part" / path.name)


def joined(env):
    for n in (1, 5, 6):
        photo(env.src / OTHER / f"DSC_{n:04d}.NEF", 60 + n)
    assert mirror(env) == 0
    export(env, 1, shoot=OTHER)
    assert mirror(env) == 0
    for path in photos(env):
        to = env.src / OTHER / path.name
        path.rename(to if not to.exists() else to.with_name(f"{path.stem} (2){path.suffix}"))
    shutil.rmtree(env.src / SHOOT)


def subfolder(env):
    (env.src / SHOOT / "Day 2").rename(env.src / SHOOT / "Second day")


def into_a_subfolder(env):
    for path in sorted((env.src / SHOOT).glob("*.*")):
        if path.is_file():
            (path.parent / "RAW").mkdir(exist_ok=True)
            path.rename(path.parent / "RAW" / path.name)


RENAMES = {
    "FINAL": lambda env: move(env, SHOOT + " FINAL"), "Aso": lambda env: move(env, "2025/Aso"),
    "year": lambda env: move(env, "2026/" + SHOOT[5:]), "year Aso": lambda env: move(env, "2026/Aso"),
    "split": split, "joined": joined, "subfolder": subfolder, "into": into_a_subfolder, "names": new_names,
    "one": lambda env: (env.src / SHOOT / "DSC_0007.NEF").rename(env.src / SHOOT / "Best.NEF"),
    "names FINAL": lambda env: (new_names(env), move(env, SHOOT + " FINAL")),
    "names Aso": lambda env: (new_names(env), move(env, "2025/Aso")),
}


@pytest.mark.parametrize("between", [False, True])
@pytest.mark.parametrize("how", RENAMES)
@pytest.mark.parametrize("dates", DATES)
def test_rows2_to_9_other_dates_and_then_another_name(env, dates, how, between):
    policy = POLICIES[(len(how) + between) % 3]
    (env.src / "2026").mkdir()
    photo(env.src / "2026/260101_X/DSC_0900.NEF", 90)
    backed_up(env, policy, years=("2025", "2026"))
    dates(env)
    if between:
        nights(env, 1)
    RENAMES[how](env)
    nights(env)
    assert not lost(env)


@pytest.mark.parametrize("policy", POLICIES)
def test_row2_as_it_was_found(env, policy):
    """v0.14.2 took the photos nobody chose to the trash, exit 0. Nothing is copied a second time."""
    backed_up(env, policy)
    hours(env)
    nights(env, 1)
    move(env, SHOOT + " FINAL")
    nights(env, 1)
    log = latest_log(env.logs)
    assert not lost(env) and "NOT GONE" in log and "COPIED " not in log
    assert not list((env.dest / "_photo_backup").rglob("*.NEF"))
    kept = [row for row in actions(env) if row["action"] == "keep"]
    assert len(kept) == 7 and {row["reason"] for row in kept} == {"renamed"}


@pytest.mark.parametrize("policy", ["disk", "selection"])
def test_row3_only_the_chosen_ones(env, policy):
    """A line without the +: the chosen photos' copies are moved along."""
    export(env, 1, 2, 3)
    manifest(env, ("2025", "1", "", policy), ("2026", "1", "", policy))
    (env.src / "2026").mkdir()
    nights(env, 1)
    names = set(ids(place(env)))
    hours(env)
    move(env, "2026/Aso")
    nights(env)
    assert set(ids(place(env))) == names and held(env, SHOOT) == set()


@pytest.mark.parametrize("dates", [None, hours, clock_longer])
def test_row4_a_year_that_is_in_no_line(env, dates):
    backed_up(env)
    everything = set(ids(place(env)))
    if dates:
        dates(env)
    move(env, "2026/Aso")
    nights(env)
    assert everything <= set(ids(place(env)))
    assert {row["note"] for row in actions(env)} == {"its place now is under no line of this run"}
    shutil.rmtree(env.src / "2026")
    nights(env, 1)
    assert held(env) == set()


def test_row4_a_new_year_that_cannot_be_read(env, monkeypatch):
    backed_up(env)
    move(env, "2026/Aso")
    scandir = os.scandir

    def refused(path):
        if "Aso" in str(path):
            raise PermissionError(13, "denied", str(path))
        return scandir(path)
    with monkeypatch.context() as denied:           # (undo() would take the tests' log folder away too)
        denied.setattr(os, "scandir", refused)
        assert mirror(env) == 0
    assert not lost(env) and "NOT READ" in latest_log(env.logs)


@pytest.mark.parametrize("policy", POLICIES)
def test_row5_renamed_twice_and_back(env, policy):
    backed_up(env, policy)
    hours(env)
    nights(env, 1)
    move(env, SHOOT + " FINAL")
    nights(env, 1)
    move(env, "2025/Trip", SHOOT + " FINAL")
    nights(env)
    assert not lost(env)
    hours(env, 5, "2025/Trip")
    move(env, SHOOT, "2025/Trip")
    nights(env)
    assert not lost(env)


def test_row7_new_numbers_on_old_names(env):
    """All of one size, as uncompressed photos are."""
    for n in range(1, 11):
        photo(env.src / SHOOT / f"DSC_{n:04d}.NEF", n, 90_000)
    backed_up(env)
    hours(env)
    nights(env, 1)
    for n in (5, 6):
        (env.src / SHOOT / f"DSC_{n:04d}.NEF").unlink()
    for n in range(7, 11):
        (env.src / SHOOT / f"DSC_{n:04d}.NEF").rename(env.src / SHOOT / f"DSC_{n - 2:04d}.NEF")
    nights(env)
    assert not lost(env)
    assert len([uid for uid in ids(place(env)) if uid in {f"<{n:06d}>".encode() for n in (5, 6)}]) == 2, (
        "their names are those of other photos on the disk: the mirror leaves a copy at its place alone")


@pytest.mark.parametrize("how", ["FINAL", "names", "one", "year"])
def test_row10_dates_of_two_seconds(env, how):
    """The backup lies on exFAT, or the photos come from there."""
    (env.src / "2026").mkdir()
    manifest(env, ("2025", "1+", "", ""), ("2026", "1+", "", ""))
    nights(env, 1)
    export(env, 1, 2, 3)

    def two_seconds(root):
        for path in root.rglob("*.*"):
            if path.is_file() and "_photo_backup" not in path.parts:
                os.utime(path, ns=(-(-path.stat().st_mtime_ns // (2 * 10 ** 9)) * 2 * 10 ** 9,) * 2)
    for root in (place(env), env.src):
        two_seconds(root)
        nights(env, 1)
    hours(env)
    RENAMES[how](env)
    two_seconds(place(env))
    nights(env)
    assert not lost(env)


@pytest.mark.parametrize("dates", [None, hours, clock, clock_longer])
@pytest.mark.parametrize("how", ["", "FINAL", "Aso", "names", "joined", "year"])
def test_row11_what_is_deleted_leaves_the_first_night(env, dates, how):
    (env.src / "2026").mkdir()
    for n in range(1, 11):          # one size: only the bytes tell them apart
        photo(env.src / SHOOT / f"DSC_{n:04d}.NEF", n, 90_000)
    backed_up(env, "disk", years=("2025", "2026"))
    if dates:
        dates(env)
        nights(env, 1)
    (env.src / SHOOT / "DSC_0008.NEF").unlink()
    if how:
        RENAMES[how](env)
    assert mirror(env) == 0
    assert not lost(env) and b"<000008>" not in ids(place(env))


def test_row11_deleted_from_a_shoot_joined_with_one_of_its_names(env):
    """The other shoot has photos of the same names, never copied: they do not stand for what was deleted."""
    for n in range(1, 11):
        photo(env.src / OTHER / f"DSC_{n:04d}.NEF", 200 + n)
    export(env, 1, shoot=OTHER)
    manifest(env, ("2025", "1+", "", ""))
    nights(env, 1)
    export(env, 1, 2, 3)
    nights(env, 1)
    hours(env)
    for n in range(4, 8):
        (env.src / SHOOT / f"DSC_{n:04d}.NEF").rename(env.src / OTHER / f"DSC_{n:04d} (2).NEF")
    for n in range(8, 11):
        (env.src / SHOOT / f"DSC_{n:04d}.NEF").unlink()
    nights(env)
    assert {name for name in held(env) if name.startswith("DSC") and name.endswith("NEF")} == {
        f"DSC_{n:04d}.NEF" for n in range(1, 8)}


@pytest.mark.parametrize("size", [None, 90_000])
def test_row12_a_deleted_shoot_and_others_with_its_names(env, size):
    """Never chosen, never copied, and the same file names: the numbers of a camera come round."""
    for shoot, first in (("2025/A", 200), ("2025/B", 300), ("2025/Roll 1", 400), ("2025/Roll 12", 500)):
        for n in range(1, 9):
            photo(env.src / shoot / f"DSC_{n:04d}.NEF", first + n, size)
        export(env, 1, shoot=shoot)
    manifest(env, ("2025", "2", "all", ""))
    assert mirror(env) == 0
    manifest(env, ("2025", "1", "", ""))
    for shoot in ("2025/B", "2025/Roll 12"):        # these copies are of other shoots
        shutil.rmtree(place(env) / shoot)
    with_copies = {"2025/A", "2025/Roll 1"}
    for shoot in ("B", "Roll 12"):
        sql(env, "DELETE FROM files WHERE rel LIKE ?", (f"%\\{shoot}\\%",))
    for shoot in with_copies:
        shutil.rmtree(env.src / shoot)
    nights(env)         # a new file of its name and size could be the chosen one, moved: it leaves the night after
    assert not any(held(env, shoot) for shoot in with_copies)


def test_row13_what_cannot_be_read_keeps_the_copy(env, monkeypatch):
    backed_up(env)
    hours(env)
    nights(env, 1)
    move(env, "2025/Aso")
    read = sb._Elsewhere._read, sb._Elsewhere._same_picture

    def refused(*_args):
        raise PermissionError(13, "denied")
    monkeypatch.setattr(sb._Elsewhere, "_same_picture", refused)
    nights(env, 1)
    assert not lost(env) and "NOT READ" in latest_log(env.logs) and "its bytes do not tell" in latest_log(
        env.logs)
    monkeypatch.setattr(sb._Elsewhere, "_same_picture", read[1])
    nights(env, 1)
    assert not lost(env)


def test_row14_rejects_leave_as_ever(env):
    export(env, 1, 2, 3)
    manifest(env, ("2025", "2", "all", "selection"))
    nights(env, 1)
    hours(env)
    (env.src / SHOOT / "_OUTTAKES").mkdir()
    (env.src / SHOOT / "DSC_0008.NEF").rename(env.src / SHOOT / "_OUTTAKES/DSC_0008.NEF")
    nights(env, 1)
    assert "DSC_0008.NEF" not in held(env)


def test_row15_another_line_could_not_be_read(env, monkeypatch):
    (env.src / "2026/260101_X").mkdir(parents=True)
    backed_up(env, years=("2025", "2026"))
    move(env, "2026/Aso")
    scandir = os.scandir

    def refused(path):
        if "Aso" in str(path):
            raise PermissionError(13, "denied", str(path))
        return scandir(path)
    with monkeypatch.context() as denied:           # (undo() would take the tests' log folder away too)
        denied.setattr(os, "scandir", refused)
        assert mirror(env) == 1
    assert not lost(env)
    nights(env)
    assert not lost(env)


def test_row16_nothing_is_read_where_nothing_is_gone(env, monkeypatch):
    backed_up(env)
    monkeypatch.setattr(sb, "_Elsewhere", None)
    nights(env)
    move(env, SHOOT + " FINAL")             # and a name alone needs no reading
    nights(env)
    assert not lost(env) and "ASKED" not in latest_log(env.logs)


def test_row12_a_sidecar_leads_nowhere(env):
    """The same settings lie beside photos of the same names in many shoots."""
    for shoot, first in ((SHOOT, 1), ("2025/Never chosen", 300)):
        for n in range(1, 11):
            if first > 1:
                photo(env.src / shoot / f"DSC_{n:04d}.NEF", first + n)
            photo(env.src / shoot / f"DSC_{n:04d}.xmp", 777)
    export(env, 1, shoot="2025/Never chosen")
    manifest(env, ("2025", "1+", "", ""))
    nights(env, 1)
    export(env, 1, 2, 3)
    nights(env, 1)
    hours(env, 2, "2025/Never chosen")
    shutil.rmtree(env.src / SHOOT)
    nights(env)
    assert not [name for name in held(env) if name.endswith(".NEF")]


def moved_inside(env, folder, numbers):
    (env.src / SHOOT / folder).mkdir()
    for n in numbers:
        (env.src / SHOOT / f"DSC_{n:04d}.NEF").rename(env.src / SHOOT / folder / f"DSC_{n:04d}.NEF")


@pytest.mark.parametrize("dates_first", [True, False])
@pytest.mark.parametrize("mode", ["1", "1+"])
@pytest.mark.parametrize("policy", ["disk", "selection"])
@pytest.mark.parametrize("folder, numbers", [("_Rejected", range(5, 11)), ("Day 1", range(1, 8)), ("_OUTTAKES", (5, 6))])
def test_row17_moved_inside_the_shoot(env, folder, numbers, policy, mode, dates_first):
    """Some photos go into a folder of the shoot, before or after the dates are changed. In a line without the + it
    had come whole through a wider one."""
    backed_up(env, policy)
    if mode == "1":
        manifest(env, ("2025", "1", "", "disk"))
        policy = "disk"
    for step in (0, 1):
        if (step == 0) == dates_first:
            hours(env)
        else:
            moved_inside(env, folder, numbers)
        nights(env)
    if mode == "1+" or folder != "_OUTTAKES":       # rejects of a line without the + leave, as ever
        assert not lost(env)


@pytest.mark.parametrize("dates_first", [True, False])
@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize("new", ["2026/" + SHOOT[5:], "2026/Aso"])
def test_row18_into_a_year_that_is_newly_listed(env, policy, dates_first, new):
    backed_up(env, policy)
    if dates_first:
        hours(env)
        nights(env, 1)
    move(env, new)
    manifest(env, ("2025", "1+", "", policy), ("2026", "1+", "", policy))
    nights(env)
    if not dates_first:
        hours(env, shoot=new)
        nights(env)
    assert not lost(env)


@pytest.mark.parametrize("dates", [hours, clock_longer])
@pytest.mark.parametrize("listed", [True, False])
def test_row9_everything_at_once_and_the_empty_folder_stays(env, dates, listed):
    """Written into, new names, moved in among another shoot of another year: the old folder is there, empty."""
    for n in range(1, 6):
        photo(env.src / f"2026/Trip/DSC_{n:04d}.NEF", 300 + n)
    export(env, 1, shoot="2026/Trip")
    manifest(env, *((year, "1+", "", "") for year in ("2025", "2026")[:1 + listed]))
    nights(env, 1)
    export(env, 1, 2, 3)
    nights(env, 1)
    copies = set(ids(place(env)))
    dates(env)
    nights(env, 1)
    new_names(env)
    for path in photos(env):
        path.rename(env.src / "2026/Trip" / path.name)
    nights(env)
    assert copies <= set(ids(place(env))) | {f"<{n:06d}>".encode() for n in (101, 102, 103)}


def test_row19_moved_out_and_back(env):
    """To a new year in no line: the copies wait there. To any other place: gone, and what comes back is a new shoot."""
    backed_up(env)
    hours(env)
    move(env, "2026/Aso")
    nights(env)
    move(env, SHOOT + " FINAL", "2026/Aso")
    nights(env)
    assert not lost(env)
    move(env, "../Elsewhere/Aso", SHOOT + " FINAL")
    nights(env, 1)
    assert held(env) == set()
    move(env, SHOOT, "../Elsewhere/Aso")
    nights(env)
    assert {f"DSC_{n:04d}.NEF" for n in (1, 2, 3)} <= held(env)


@pytest.mark.parametrize("dates", [hours, clock_longer])
def test_move_orphans_asks_too(env, dates):
    def run():
        assert sb.main(["--source", str(env.src / "2025"), "--dest", str(env.dest), "--base", str(env.src), "--yes",
                        "--unexported", "copy", "--move-orphans", "--space-margin-gb", "0"]) == 0
    run()
    export(env, 1, 2, 3)
    run()
    dates(env)
    move(env, "2025/Aso")
    (env.src / "2025/Aso/DSC_0008.NEF").unlink()
    run()
    run()
    apart = [path.name for path in (env.dest / "_photo_backup").rglob("*.NEF") if "orphans" in path.parts]
    # the chosen ones a program wrote into are copied new: their old versions go
    assert set(apart) == {"DSC_0008.NEF"} | ({f"DSC_{n:04d}.NEF" for n in (1, 2, 3)} if dates is clock_longer else set())


@pytest.mark.parametrize("dates", [hours, clock, clock_longer])
@pytest.mark.parametrize("how", ["FINAL", "Aso", "year"])
def test_photos_kept_as_jxl(env, dates, how, monkeypatch):
    """Their copy has other bytes than they: the catalog's SHA-256 of the JPEG tells, or their names and sizes."""
    fake = Path(__file__).with_name("fake_jxlphoto.py")
    for old in list((env.src / SHOOT).rglob("*.*")):
        if old.is_file():
            old.unlink()
    monkeypatch.setitem(globals(), "photos", lambda env, shoot=SHOOT: sorted((env.src / shoot).glob("*.JPG")))

    def picture(shoot, n, uid):
        path = env.src / shoot / f"IMG_{n:04d}.JPG"
        photo(path, uid, 80_000 + (uid if dates is clock else 0))
        data = path.read_bytes()
        path.write_bytes(b"\xff\xd8\xff" + data[3:])
        os.utime(path, ns=(WHEN + uid * 60 * 10 ** 9,) * 2)

    def run(count=1):
        for _ in range(count):
            assert mirror(env, "--jxlphoto", fake) == 0, env.text
    (env.src / "2026").mkdir()
    for n in range(1, 9):
        picture(SHOOT, n, 700 + n)
        picture("2025/Other", n, 800 + n)          # the same names and sizes, never copied
    export(env, 1, shoot="2025/Other")
    with open(env.man, "w", encoding="utf-8", newline="") as handle:
        handle.write(f"Folder,Mode,Originals,Mirror,Jpeg\n{env.src / '2025'},1+,,,jxl\n{env.src / '2026'},1+,,,jxl\n")
    run()
    photo(env.src / SHOOT / "_EXPORT/IMG_0001_v1.jpg", 101)
    run()
    copies = {name for name in held(env) if name.endswith(".JPG.jxl")}
    assert len(copies) == 8, (held(env), latest_log(env.logs)[-3000:])
    for path in photos(env):
        data = path.read_bytes()
        if dates is not hours:
            path.write_bytes(data[:40] + b"\1" * (57 if dates is clock_longer else 8) + data[40 + 8 * (dates is clock):])
        os.utime(path, ns=(path.stat().st_mtime_ns + 5 * HOUR,) * 2)
    run()
    (env.src / SHOOT / "IMG_0008.JPG").unlink()
    RENAMES[how](env)
    run(2)
    assert {name for name in held(env)} >= copies - {"IMG_0001.JPG.jxl", "IMG_0008.JPG.jxl"}
    assert "IMG_0008.JPG.jxl" not in held(env)


def test_what_an_earlier_version_took_out_can_be_put_back(env, monkeypatch):
    """docs/whats_new.md: from the trash to the shoot's name of today; the mirror leaves it there."""
    backed_up(env)
    hours(env)
    move(env, SHOOT + " FINAL")
    with monkeypatch.context() as old:
        old.setattr(sb._Elsewhere, "search", lambda *_args: None)
        old.setattr(sb._Elsewhere, "outside", lambda *_args: None)
        nights(env, 1)
    assert len(lost(env)) == 7
    trash = next((env.dest / "_photo_backup/trash").iterdir())
    for path in list(trash.rglob("*.NEF")):
        shutil.copy2(path, place(env) / (SHOOT + " FINAL") / path.name)
    nights(env)
    assert not lost(env)
    export(env, 8, shoot=SHOOT + " FINAL")
    nights(env)
    assert not lost(env)


def test_a_piece_is_found_where_a_program_moved_it(tmp_path):
    asker = SimpleNamespace(pieces={})
    data = random.Random(5).randbytes(400_000)
    (tmp_path / "copy").write_bytes(data)

    def same(other):
        (tmp_path / "file").write_bytes(other)
        return sb._Elsewhere._same_picture(asker, "k", str(tmp_path / "copy"), len(data), str(tmp_path / "file"),
                                           len(other))
    assert same(data) and same(data[:50] + b"\0" * 60_000 + data[50:]) and same(data[60_000:])
    assert same(data + b"\0" * 9_000_000) and same(b"\0" * 9_000_000 + data)
    assert same(data[:210_000] + b"\0" * 190_000)       # half of the picture painted over
    assert same(random.Random(6).randbytes(400_000)) is False
    asker.pieces.clear()
    (tmp_path / "copy").write_bytes(bytes(400_000))
    assert same(bytes(400_000)) is None                 # black: that tells nothing
