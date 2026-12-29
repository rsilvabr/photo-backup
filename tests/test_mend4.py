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


def locked(monkeypatch, *names):
    """The files of these names cannot be opened (another program holds them)."""
    real = sb._Elsewhere._of_file

    def of_file(self, there, *rest):
        if not names or there[0] in names:
            return os.path.normcase(there[1]), 0, 0, "", None, "[Errno 13] denied"
        return real(self, there, *rest)
    monkeypatch.setattr(sb._Elsewhere, "_of_file", of_file)


@pytest.mark.parametrize("dates", [hours, clock_longer])
@pytest.mark.parametrize("how", ["Aso", "names"])
def test_row13_what_cannot_be_read_keeps_the_copy(env, monkeypatch, dates, how):
    backed_up(env)
    dates(env)
    nights(env, 1)
    RENAMES[how](env)
    with monkeypatch.context() as held_now:
        locked(held_now)
        nights(env)
        assert not lost(env)
        log = latest_log(env.logs)
        assert "NOT READ" in log and "STAYS" in log and "a file that could be it cannot be read" in log
        assert "not at its place, not proven gone" in env.text
        assert "it is not proven that their photos are gone. Why: a file that could be it cannot be read" in env.text
    nights(env, 1)
    assert not lost(env) and "STAYS" not in latest_log(env.logs)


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
        old.setattr(sb, "_orphan_reason", lambda reason, *_args: reason)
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


# ---- what was not asked, could not be read or could not be told apart stays (the check of 29 December) ----
def whole_then_less(env, *shoots):
    """Everything came along whole, then the lines take only what is chosen; what is on the disk stays."""
    years = sorted({shoot[:4] for shoot in (SHOOT, *shoots)})
    for year in years:
        (env.src / year).mkdir(exist_ok=True)
    for mode in ("6", "1"):
        manifest(env, *((year, mode, "", "") for year in years))
        nights(env, 1)
        assert not lost(env)


@pytest.mark.parametrize("cameras", [2, 3])
@pytest.mark.parametrize("dates", [hours, clock, clock_longer])
def test_cameras_with_the_same_numbers_joined(env, dates, cameras):
    """The clock of one is set right, then all go into one folder; a name that is taken gets (2), (3)."""
    others = [f"2025/250310_Z{number}" for number in range(7, 6 + cameras)]
    for k, other in enumerate(others, 2):
        for n in range(1, 15):
            photo(env.src / other / f"DSC_{n:04d}.NEF", 200 * k + n)
        photo(env.src / other / "_EXPORT/DSC_0002_v1.jpg", 200 * k + 100)
    export(env, 1)
    whole_then_less(env)
    dates(env)
    to = env.src / "2025/250310_All"
    for shoot in (SHOOT, *others):
        for path in photos(env, shoot):
            new, k = to / path.name, 2
            while new.exists():
                new, k = to / f"{path.stem} ({k}){path.suffix}", k + 1
            to.mkdir(exist_ok=True)
            path.rename(new)
        shutil.rmtree(env.src / shoot)
    nights(env)
    assert not lost(env)


@pytest.mark.parametrize("ending", [".tif", ".jpg", ".heic", ".png", ".dng", ".mov"])
@pytest.mark.parametrize("longer", [40, 300_000])
def test_tags_written_in_and_new_names(env, ending, longer):
    """`longer`: previews made anew are far more than a date."""
    for n, path in enumerate(photos(env)):
        path.unlink()
    for n in range(1, 9):
        photo(env.src / SHOOT / f"IMG_{n:04d}{ending}", 300 + n)
    photo(env.src / SHOOT / "_EXPORT/x.jpg", 399)
    whole_then_less(env)
    for n in range(1, 9):
        path = env.src / SHOOT / f"IMG_{n:04d}{ending}"
        data = path.read_bytes()
        path.write_bytes(data[:20] + bytes([n]) * longer + data[20:])
        path.rename(env.src / SHOOT / f"Aso {9 - n}{ending}")
    nights(env)
    assert not lost(env)


@pytest.mark.parametrize("profile, ending, noted, djxl", [
    ("Tiff", ".tif", True, False), ("Jpeg", ".jpg", True, False), ("Tiff", ".tif", False, False),
    ("Jpeg", ".jpg", False, False), ("Jpeg", ".jpg", False, True)])
def test_kept_as_jxl_tagged_and_renamed(env, profile, ending, noted, djxl, monkeypatch):
    """`noted`: a backup of this version knows what its photos looked like; of an older one, it rebuilds a JPEG with
    `djxl`, or cannot tell, and keeps them all."""
    fake = Path(__file__).with_name("fake_jxlphoto.py")
    if not noted:
        monkeypatch.setattr(sb, "_look_at_photo", lambda *_args: None)
    if djxl:
        monkeypatch.setattr(sb, "DJXL", str(Path(__file__).with_name("fake_djxl.py")))
        noted = True
    for path in photos(env):
        path.unlink()
    for n in range(1, 9):
        photo(env.src / SHOOT / f"IMG_{n:04d}{ending}", 300 + n)
        path = env.src / SHOOT / f"IMG_{n:04d}{ending}"
        if ending == ".jpg":
            path.write_bytes(b"\xff\xd8\xff" + path.read_bytes()[3:])
    photo(env.src / SHOOT / "_EXPORT/x.jpg", 399)
    for mode in ("6", "1"):
        with open(env.man, "w", encoding="utf-8", newline="") as handle:
            handle.write(f"Folder,Mode,Originals,Mirror,{profile}\n{env.src / '2025'},{mode},,,jxl\n")
        assert mirror(env, "--jxlphoto", fake) == 0, env.text
    copies = {name for name in held(env) if name.startswith("IMG_")}
    assert len(copies) == 8 and all(name.endswith(".jxl") for name in copies)
    (env.src / SHOOT / f"IMG_0008{ending}").unlink()
    for n in range(1, 8):
        path = env.src / SHOOT / f"IMG_{n:04d}{ending}"
        data = path.read_bytes()
        path.write_bytes(data[:20] + bytes([n]) * 40 + data[20:])
        path.rename(env.src / SHOOT / f"Aso {9 - n}{ending}")
    for _ in range(2):
        assert mirror(env, "--jxlphoto", fake) == 0, env.text
    left = copies - held(env)
    assert left == ({f"IMG_0008{ending}.jxl"} if noted else set())
    assert ("STAYS" in latest_log(env.logs)) != noted


def test_every_file_with_one_date_and_numbered_anew(env):
    """Scans of one size, dated by a program: the name, the size and the date of another one's copy."""
    for n in range(1, 11):
        photo(env.src / SHOOT / f"DSC_{n:04d}.NEF", n, 90_000)
    for path in photos(env):
        os.utime(path, ns=(WHEN, WHEN))
    export(env, 1)
    whole_then_less(env)
    for n in (5, 6):
        (env.src / SHOOT / f"DSC_{n:04d}.NEF").unlink()
    for n in range(7, 11):
        (env.src / SHOOT / f"DSC_{n:04d}.NEF").rename(env.src / SHOOT / f"DSC_{n - 2:04d}.NEF")
    nights(env)
    assert not lost(env)


def test_a_file_only_in_the_cloud_is_not_read(env, monkeypatch):
    """To read it would download it."""
    backed_up(env)
    clock_longer(env)
    nights(env, 1)
    new_names(env)
    real = os.stat

    class Online:
        def __init__(self, stat):
            self.stat = stat

        def __getattr__(self, name):
            value = getattr(self.stat, name)
            return value | 0x400000 if name == "st_file_attributes" else value

    def stat(path, *args, **kwargs):
        found = real(path, *args, **kwargs)
        return Online(found) if "Aso-0" in str(path) else found
    with monkeypatch.context() as cloud:
        cloud.setattr(os, "stat", stat)
        nights(env, 1)
        assert not lost(env) and "only in the cloud" in latest_log(env.logs)
    nights(env, 1)
    assert not lost(env)


def test_single_photos_moved_where_the_run_cannot_read(env, monkeypatch):
    """Their old folder is still there; the other line had the error."""
    photo(env.src / "2026/260101_X/DSC_0900.NEF", 90)
    backed_up(env, years=("2025", "2026"))
    for n in (6, 7, 8):
        (env.src / SHOOT / f"DSC_{n:04d}.NEF").rename(env.src / f"2026/260101_X/DSC_{n:04d}.NEF")
    scandir = os.scandir

    def refused(path):
        if "260101_X" in str(path):
            raise PermissionError(13, "denied", str(path))
        return scandir(path)
    with monkeypatch.context() as denied:
        denied.setattr(os, "scandir", refused)
        assert mirror(env) == 1
    assert not lost(env) and "a folder it may lie in cannot be read" in latest_log(env.logs)
    nights(env)
    assert not lost(env)


def test_a_listed_folder_is_gone_tonight(env):
    photo(env.src / "2026/260101_X/DSC_0900.NEF", 90)
    backed_up(env, years=("2025", "2026"))
    (env.src / SHOOT / "DSC_0006.NEF").rename(env.src / "2026/260101_X/DSC_0006.NEF")
    (env.src / "2026").rename(env.root / "away")
    assert mirror(env) == 1
    (env.root / "away").rename(env.src / "2026")
    assert not lost(env)


def test_time_ran_out_and_the_next_run_goes_on(env, monkeypatch):
    for n in range(1, 8):
        photo(env.src / f"2025/250601_Rio/DSC_{n + 700:04d}.NEF", 700 + n)
    export(env, 1, shoot=OTHER)
    whole_then_less(env)
    clock_longer(env)
    new_names(env)
    (env.src / OTHER / "DSC_0703.NEF").unlink()
    with monkeypatch.context() as short:
        short.setattr(sb, "ASK_MINUTES", 1e-15)
        nights(env)
        assert not lost(env)
        assert "the next run goes on" in latest_log(env.logs) and "not proven gone" in env.text
        assert "DSC_0703.NEF" in held(env, OTHER)
    nights(env, 1)
    assert not lost(env) and "DSC_0703.NEF" not in held(env, OTHER)


def test_what_a_file_said_is_remembered(env, monkeypatch):
    """Read once; thrown away or damaged, it is read again. A dry run writes nothing."""
    backed_up(env)
    hours(env)
    nights(env, 1)
    move(env, "2025/Aso")
    asked = env.dest / "_photo_backup" / sb.ASKED_FILE
    assert mirror(env, "--dry-run") == 0 and not asked.exists()
    nights(env, 1)
    assert asked.is_file()
    reads = []
    real = sb._sketch
    monkeypatch.setattr(sb, "_sketch", lambda size, *rest: reads.append(size) or real(size, *rest))
    nights(env, 1)
    assert not reads and not lost(env)
    path = env.src / "2025/Aso/DSC_0007.NEF"
    os.utime(path, ns=(WHEN, WHEN))
    nights(env, 1)
    assert len(reads) == 1 and not lost(env)
    asked.write_bytes(b"no database" * 1000)
    nights(env, 1)
    assert len(reads) > 8 and not lost(env)
    asked.unlink()
    nights(env, 1)
    assert not lost(env)


@pytest.mark.parametrize("tags", [0, 40, 3000])
def test_blank_scans_cannot_be_told_apart(env, tags):
    """Nothing but black: tags written in, a new name. The deleted one stays too, named; one with a picture leaves."""
    for n in range(1, 7):
        path = env.src / SHOOT / f"scan{n}.tif"
        photo(path, 500 + n, 300_000)
        if n < 5:
            path.write_bytes(path.read_bytes()[:300] + bytes(300_000 + n))
    export(env, 1)
    whole_then_less(env)
    (env.src / SHOOT / "scan4.tif").unlink()
    (env.src / SHOOT / "scan6.tif").unlink()
    for n in (1, 2, 3, 5):
        path = env.src / SHOOT / f"scan{n}.tif"
        path.write_bytes(path.read_bytes() + random.Random(n).randbytes(tags))
        os.utime(path, ns=(WHEN + n * HOUR,) * 2)
        path.rename(env.src / SHOOT / f"Aso {n}.tif")
    nights(env)
    assert {name for name in held(env) if name.startswith("scan")} == {f"scan{n}.tif" for n in range(1, 6)}
    assert "nothing in the picture to know it by" in latest_log(env.logs)


def test_a_retouched_copy_does_not_hide_its_own(env):
    """Uncompressed scans and their retouched versions, of one size and alike but for a corner."""
    for n in range(1, 5):
        photo(env.src / SHOOT / f"scan{n}.tif", 500 + n, 300_000)
        data = (env.src / SHOOT / f"scan{n}.tif").read_bytes()
        edited = env.src / SHOOT / f"scan{n}_edit.tif"
        edited.write_bytes(f"<{600 + n:06d}>".encode() + data[8:200_000] + bytes(range(200)) * 20 + data[204_000:])
        os.utime(edited, ns=(WHEN + n * HOUR,) * 2)
    export(env, 1)
    whole_then_less(env)
    for n in range(1, 5):
        (env.src / SHOOT / f"scan{n}.tif").unlink()
        path = env.src / SHOOT / f"scan{n}_edit.tif"
        os.utime(path, ns=(WHEN + 9 * n * HOUR,) * 2)
        path.rename(env.src / SHOOT / f"Aso {n}.tif")
    nights(env)
    assert not lost(env)


def scans(env, count=5):
    """Scans and their retouched versions: one size, alike but for a corner."""
    for n in range(1, count):
        photo(env.src / SHOOT / f"scan{n}.tif", 500 + n, 300_000)
        data = (env.src / SHOOT / f"scan{n}.tif").read_bytes()
        edited = env.src / SHOOT / f"scan{n}_edit.tif"
        edited.write_bytes(f"<{600 + n:06d}>".encode() + data[8:200_000] + bytes(range(200)) * 20 + data[204_000:])
        os.utime(edited, ns=(WHEN + n * HOUR,) * 2)
    export(env, 1)
    whole_then_less(env)


# ---- the second look of 29 December ------------------------------------------------------------
def test_a_version_that_is_copied_does_not_end_the_search(env):
    """The plain scans are chosen under their new names, the retouched ones are not."""
    scans(env)
    hours(env)
    for n in range(1, 5):
        (env.src / SHOOT / f"scan{n}.tif").rename(env.src / SHOOT / f"Aso{n}.tif")
        (env.src / SHOOT / f"scan{n}_edit.tif").rename(env.src / SHOOT / f"Best {n}.tif")
        photo(env.src / SHOOT / f"_EXPORT/Aso{n}.jpg", 700 + n)
    nights(env)
    assert not lost(env)


def test_one_big_profile_in_every_jpeg(env):
    """More of the file than the picture is the same in all of them."""
    profile = random.Random(99).randbytes(550_000)
    for n in range(1, 11):
        path = env.src / SHOOT / f"IMG_{n:04d}.jpg"
        photo(path, 500 + n, 600_000 + 991 * n)
        data = path.read_bytes()
        path.write_bytes(data[:8] + profile + data[8:])
        os.utime(path, ns=(WHEN + n * HOUR,) * 2)
    photo(env.src / SHOOT / "_EXPORT/x.tif", 599)
    whole_then_less(env)
    hours(env)
    for n in range(1, 11):
        (env.src / SHOOT / f"IMG_{n:04d}.jpg").rename(env.src / SHOOT / f"Aso-{n:03d}.jpg")
    for n in (1, 2):
        photo(env.src / SHOOT / f"_EXPORT/Aso-{n:03d}_v1.jpg", 700 + n)
    nights(env)
    assert not lost(env)


@pytest.mark.parametrize("dates", [None, hours])
def test_a_version_among_the_rejects_does_not_hide_the_other(env, dates):
    """The plain scans go into the shoot's own _OUTTAKES, the retouched ones get new names."""
    scans(env)
    if dates:
        dates(env)
    (env.src / SHOOT / "_OUTTAKES").mkdir()
    for n in range(1, 5):
        (env.src / SHOOT / f"scan{n}.tif").rename(env.src / SHOOT / f"_OUTTAKES/scan{n}.tif")
        (env.src / SHOOT / f"scan{n}_edit.tif").rename(env.src / SHOOT / f"Best {n}.tif")
    nights(env)
    assert not [path for path in lost(env) if "Best" in path]


@pytest.mark.parametrize("dates", [None, hours])
@pytest.mark.parametrize("readable", [True, False])
def test_a_second_file_among_the_rejects_does_not_hide_the_photo(env, monkeypatch, dates, readable):
    backed_up(env)
    manifest(env, ("2025", "1", "", ""))
    if dates:
        dates(env)
    (env.src / SHOOT / "_OUTTAKES").mkdir()
    for n in range(5, 9):
        path = env.src / SHOOT / f"DSC_{n:04d}.NEF"
        shutil.copy2(path, env.src / SHOOT / "_OUTTAKES" / path.name)
        if not readable:            # and no date tells it either
            os.utime(path, ns=(WHEN - n * HOUR,) * 2)
        path.rename(env.src / SHOOT / f"Trip {n}.NEF")
    with monkeypatch.context() as held_now:
        if not readable:
            locked(held_now, *(f"Trip {n}.NEF" for n in range(5, 9)))
        nights(env)
        assert {f"DSC_{n:04d}.NEF" for n in range(5, 9)} <= held(env)
    nights(env)
    assert {f"DSC_{n:04d}.NEF" for n in range(5, 9)} <= held(env)


def test_bursts_with_one_date_culled_and_numbered_anew(env):
    """What a file said counts for that file only: another one with its name, size and date is another one."""
    for n in range(1, 11):
        (env.src / SHOOT / f"DSC_{n:04d}.NEF").unlink()
    for n in range(1, 25):
        photo(env.src / SHOOT / f"DSC_{n:04d}.NEF", 500 + n, 300_000)
    photo(env.src / SHOOT / "_EXPORT/none.jpg", 599)
    whole_then_less(env)

    def number():
        files = sorted((env.src / SHOOT).glob("*.NEF"))
        for n, path in enumerate(files, 1):
            path.rename(path.with_name(f"~{n:03d}.NEF"))
        for path in sorted((env.src / SHOOT).glob("~*.NEF")):
            path.rename(path.with_name(f"Aso-{path.stem[1:]}.NEF"))
    for n, path in enumerate(sorted((env.src / SHOOT).glob("*.NEF"))):
        data = path.read_bytes()
        path.write_bytes(data[:20] + b"\1" * 40 + data[20:])
        os.utime(path, ns=(WHEN + n // 3 * HOUR,) * 2)
    number()
    nights(env, 1)
    assert not lost(env)
    for n, path in enumerate(sorted((env.src / SHOOT).glob("*.NEF"))):
        if n % 3 < 2:
            path.unlink()
    number()
    nights(env)
    assert not lost(env)


@pytest.mark.parametrize("policy", ["disk", "selection"])
@pytest.mark.parametrize("by_hand", [True, False])
def test_the_steps_of_whats_new(env, monkeypatch, policy, by_hand):
    """Step 3 as it is written: a line of its own for the shoot, mode 6; it stays there in a selection line."""
    backed_up(env, policy)
    hours(env)
    move(env, SHOOT + " FINAL")
    with monkeypatch.context() as old:
        old.setattr(sb, "_orphan_reason", lambda reason, *_args: reason)
        nights(env, 1)
    assert len(lost(env)) == 7
    if by_hand:
        trash = next((env.dest / "_photo_backup/trash").iterdir())
        for path in list(trash.rglob("*.NEF")):
            shutil.copy2(path, place(env) / (SHOOT + " FINAL") / path.name)
    others = held(env, OTHER)
    lines = [("2025", "1+", "", policy), (SHOOT + " FINAL", "6", "", policy)]
    manifest(env, *lines)
    nights(env, 1)
    assert not lost(env)
    if policy == "disk":
        manifest(env, lines[0])
    nights(env, 3)
    assert not lost(env) and held(env, OTHER) == others
    catalogued = sb._Catalog(str(env.dest), create=False, readonly=True)
    try:
        assert len([row for row in catalogued.all_rows() if " FINAL" in row.rel and row.rel.endswith(".NEF")]) >= 10
    finally:
        catalogued.close()


def test_the_screen_names_what_could_not_be_read_and_since_when(env, monkeypatch):
    photo(env.src / "2026/260101_X/DSC_0900.NEF", 90)
    backed_up(env, years=("2025", "2026"))
    (env.src / SHOOT / "DSC_0008.NEF").unlink()
    scandir, today = os.scandir, sb.datetime

    def refused(path):
        if "260101_X" in str(path):
            raise PermissionError(13, "denied", str(path))
        return scandir(path)

    def on(day):
        class Day(today):
            @classmethod
            def now(cls, tz=None):
                return today(2027, 1, day, 22, 0, 0, tzinfo=tz)
        return Day
    with monkeypatch.context() as denied:
        denied.setattr(os, "scandir", refused)
        for day in (3, 4, 6):
            denied.setattr(sb, "datetime", on(day))
            assert mirror(env) == 1
            assert "NOTHING WAS TAKEN OUT FOR BEING GONE" in env.text and "260101_X" in env.text
            assert env.text.count("since 2027-01-03") >= 1 and "these lines remove nothing" not in env.text
        assert "DSC_0008.NEF" in held(env)
    nights(env, 1)
    assert "NOTHING WAS TAKEN OUT" not in env.text and "DSC_0008.NEF" not in held(env)
    (env.src / "2026").rename(env.root / "away")
    assert mirror(env) == 1
    assert "NOTHING WAS TAKEN OUT FOR BEING GONE" in env.text and "since 2027-01-03" not in env.text


@pytest.mark.parametrize("there", [True, False])
def test_the_other_copy_must_be_in_the_backup(env, there):
    """A photo twice on the disk, both copied; one copy was deleted in the backup by hand, then the other's file."""
    (env.src / OTHER).mkdir(exist_ok=True)
    for n in range(5, 9):
        shutil.copy2(env.src / SHOOT / f"DSC_{n:04d}.NEF", env.src / OTHER / f"DSC_{n:04d}.NEF")
    export(env, 1)
    photo(env.src / OTHER / "_EXPORT/z.jpg", 599)
    whole_then_less(env)
    for n in range(5, 9):
        (env.src / SHOOT / f"DSC_{n:04d}.NEF").unlink()
        if not there:
            (place(env) / OTHER / f"DSC_{n:04d}.NEF").unlink()
        os.utime(env.src / OTHER / f"DSC_{n:04d}.NEF", ns=(WHEN + n * HOUR,) * 2)
    nights(env)
    assert not lost(env)
    copies = {f"DSC_{n:04d}.NEF" for n in range(5, 9)}
    assert copies & held(env) == (set() if there else copies)
    assert ("its copy from there is not in the backup" in latest_log(env.logs)) != there


def test_the_screen_names_a_file_that_holds_the_others_back(env, monkeypatch):
    photo(env.src / OTHER / "Broken.NEF", 98)
    export(env, 1)
    whole_then_less(env)
    clock(env, shoot=OTHER)
    (env.src / SHOOT / "DSC_0008.NEF").unlink()
    with monkeypatch.context() as held_now:
        locked(held_now, "Broken.NEF")
        for _ in range(2):
            nights(env, 1)
            assert "Broken.NEF cannot be read: until it can, no .NEF leaves for being gone" in env.text
        assert "DSC_0008.NEF" in held(env)
    nights(env, 1)
    assert "cannot be read" not in env.text and "DSC_0008.NEF" not in held(env)


def test_a_plain_backup_asks_nothing(env):
    """It takes nothing out: only the mirror and --move-orphans need a proof."""
    from test_mend import backup
    backed_up(env)
    clock_longer(env)
    move(env, "2025/Aso")
    assert backup(env, "--changed", "replace") == 0
    assert "ASKED" not in latest_log(env.logs) and "STAYS" not in latest_log(env.logs)
    nights(env)
    assert not lost(env)


def test_an_edited_sidecar_goes_along_with_its_photo(env):
    ids = 'xmpMM:DocumentID="xmp.did:{0:08x}-1111-4222-8333-{0:012x}" xmpMM:InstanceID="xmp.iid:{1:08x}-1111-4222-8333-{1:012x}"'
    for n in range(1, 11):
        path = env.src / SHOOT / f"DSC_{n:04d}.xmp"
        path.write_text(f"<{800 + n:06d}> <x:xmpmeta>" + ids.format(n * 7919, n) + " Rating=3 </x:xmpmeta>" * 9, "utf-8")
        os.utime(path, ns=(WHEN + n * HOUR,) * 2)
    export(env, 1)
    whole_then_less(env)
    for n in range(1, 11):
        path = env.src / SHOOT / f"DSC_{n:04d}.xmp"
        path.write_text(path.read_text("utf-8").replace("Rating=3", "Rating=5 Label=Red").replace(
            "xmp.iid", "stEvt xmp.iid:0a0a0a0a-1111-4222-8333-0a0a0a0a0a0a xmp.iid"), "utf-8")
        (env.src / "2025/Else").mkdir(exist_ok=True)
        path.rename(env.src / f"2025/Else/Trip{n}.xmp")
    nights(env)
    assert not lost(env)
    (env.src / "2025/Else/Trip4.xmp").unlink()
    nights(env)
    assert len(lost(env)) == 0 and "DSC_0004.xmp" not in held(env) and "DSC_0005.xmp" in held(env)


def test_a_photo_is_known_whatever_a_program_put_before_or_behind_it():
    data = random.Random(5).randbytes(900_000)

    def look(data):
        return sb._sketch(len(data), lambda at, count: data[at:at + count])

    def same(one, other):
        one, other = look(one), look(other)
        return sb._same_sketch("p", min(len(one.marks), len(other.marks)), len(one.marks & other.marks))
    for before, behind in ((0, 0), (57, 0), (60_000, 0), (0, 60_000), (300_000, 0), (0, 300_000), (40, 40), (3000, 900)):
        assert same(data, b"\1" * before + data + b"\2" * behind), (before, behind)
        assert same(data[:9000], b"\1" * (before % 200) + data[:9000] + b"\2" * (behind % 200))
    for size in (9000, 200_000, 262_144, 262_145, 300_000, 900_000):
        assert same(data[:size], random.Random(6).randbytes(size)) is False
        assert same(data[:size], b"\1" * 40 + data[:size]), size
    assert len(look(bytes(900_000)).marks) < sb._SKETCH_FEW         # black: nothing to know it by
    assert sb._Answers.unpack(sb._Answers.pack(look(data))) == look(data)
    assert sb._Answers.unpack(b"p") is None
