"""v0.14.1, round PB-3a, after the second opinion: a changed photo whose source is now EMPTY or
less than half of what the backup holds (table B of the coder's report, one test per row), and
what the question shows. The backup's copy may be the good one: no stored answer replaces it, a
person's yes covers what was on the screen, and there is always a way through."""
import os
import re

import pytest

import photo_backup as menu
import selective_backup as sb

from conftest import row_count
from pb3a_kit import (PHOTO, SIDECAR, TWIN, answering, at, from_the_root, log, put, read_config,
                      run, session, set_aside, shoot, talk, write_config)  # noqa: F401
from test_pb2a import (PHOTO as TIFF, bk, calls_of, data as tiff_data, rel_of, run as run_tiff,
                       write as write_tiff)  # noqa: F401
from test_pb3a_ask import CHOOSE, COPY_NOW, SAVE, USE, WAITS, nothing_asked, odd_from
from test_pb3a_land import mirror
from test_pb3a_plain import sql

OLD, TWIN_OLD, NEW = b"photo one " * 300, b"the twin " * 300, b"photo two, longer " * 300
SMALLER = "  of them now EMPTY or less than half of the backup's"
CASES = {"empty": b"", "far smaller": b"x" * 1499}


@pytest.fixture(params=list(CASES))
def damaged(shoot, request):
    """PHOTO is now empty (or far smaller) on the source; its twin changed as photos do."""
    assert run(shoot) == 0
    shoot.now = CASES[request.param]
    put(shoot, PHOTO, shoot.now, 2)
    put(shoot, TWIN, NEW, 2)
    return shoot


def kept(env):
    assert at(env).read_bytes() == OLD
    return at(env, TWIN).read_bytes() == NEW


# ---- B1 to B4 --------------------------------------------------------------------------------------
@pytest.mark.parametrize("typed", ["", "n", "y"])
def test_b01_b02_a_person_is_asked(damaged, monkeypatch, capsys, typed):
    """Both sizes on a line of its own, and Enter is no."""
    prompts = answering(monkeypatch, typed, "y")
    capsys.readouterr()
    assert run(damaged, yes=False) == 0
    out = capsys.readouterr().out
    now = "EMPTY" if not damaged.now else "1,499 bytes"
    assert f"now {now}, in the backup 3,000 bytes" in out
    assert "!! 1 of them is now" in out and "The backup's copy may be the good one:" in out
    assert "[y/N, Enter = no; list = all names]" in prompts[0]
    if typed == "y":
        assert at(damaged).read_bytes() == damaged.now and at(damaged, TWIN).read_bytes() == NEW
        assert set_aside(damaged) == {PHOTO: [OLD], TWIN: [TWIN_OLD]}
    else:
        assert not kept(damaged) and set_aside(damaged) == {} and "as you chose" in out


@pytest.mark.parametrize("size, far", [(0, True), (1499, True), (1500, False), (2999, False),
                                       (3000, False), (9000, False)])
def test_b03_half_is_not_less_than_half(shoot, monkeypatch, size, far):
    assert run(shoot) == 0
    put(shoot, PHOTO, b"z" * size, 2)
    nothing_asked(monkeypatch)
    assert run(shoot, "--changed", "replace") == int(far)
    assert at(shoot).read_bytes() == (OLD if far else b"z" * size)


def test_b04_unattended_nothing_stored(damaged, monkeypatch, capsys):
    nothing_asked(monkeypatch)
    capsys.readouterr()
    assert run(damaged) == 1
    out = capsys.readouterr().out
    assert not kept(damaged) and row_count(out, WAITS) == "2" and row_count(out, SMALLER.strip()) == "1"
    assert "NOT UP TO DATE: 2 changed photos" in out and "1 of them is now EMPTY or less" in out
    assert "NOW FAR SMALLER THAN THE BACKUP'S COPY" in log(damaged)


# ---- B5 to B8 --------------------------------------------------------------------------------------
@pytest.mark.parametrize("extra", [("--changed", "replace"), ("--update-changed",),
                                   ("--changed", "replace", "--allow-mass-change")])
def test_b05_no_stored_answer_covers_it(damaged, monkeypatch, capsys, extra):
    """What `always` sends, at night: the others are replaced, this one is left, named, with its
    sizes, and the line says how to let it through."""
    nothing_asked(monkeypatch)
    capsys.readouterr()
    assert run(damaged, *extra) == 1
    out = capsys.readouterr().out
    assert kept(damaged) and set_aside(damaged) == {TWIN: [TWIN_OLD]}
    assert "NOT REPLACED: 1 changed photo is now EMPTY or less than half" in out
    assert f"{PHOTO} (now " in out and "in the backup 3,000 bytes)" in out
    assert "or with --allow-smaller all." in out


def test_b06_never_keeps_it_too(damaged, capsys):
    assert run(damaged, "--changed", "keep") == 0
    assert not kept(damaged) and "2 changed photos keep their old version" in capsys.readouterr().out


@pytest.mark.parametrize("word, through", [
    ("all", True), ("all*1", True), ("ALL*7", True), ("all*0", False), ("{rel}", True),
    ("{slashes}", True), ("{rel}*{size}", True), ("{rel}*77", False), ("another.NEF", False),
    ("none", None)])
def test_b07_the_way_through(damaged, monkeypatch, word, through):
    rel = f"{damaged.rel}/{PHOTO}"
    word = word.format(rel=rel.replace("/", "\\"), slashes=rel.upper(), size=len(damaged.now))
    nothing_asked(monkeypatch)
    assert run(damaged, "--changed", "replace", "--allow-smaller", word) == int(through is False)
    assert at(damaged).read_bytes() == (damaged.now if through else OLD)
    assert at(damaged, TWIN).read_bytes() == NEW


@pytest.mark.parametrize("word", ["all*x", "*5", "a.NEF*"])
def test_b07_a_word_that_is_none(damaged, word):
    assert run(damaged, "--allow-smaller", word) == 2


@pytest.mark.parametrize("flag", [("--update-changed",), ("--changed", "replace")])
@pytest.mark.parametrize("typed", ["", "y"])
def test_b08_a_person_who_gave_the_answer_on_the_command_line(damaged, monkeypatch, capsys, flag,
                                                              typed):
    """Asked about these alone: the others have their answer."""
    prompts = answering(monkeypatch, typed, "y")
    capsys.readouterr()
    assert run(damaged, *flag, yes=False) == 0
    out = capsys.readouterr().out
    assert len(prompts) == 2 and prompts[0].startswith("Replace it? [y/N") and TWIN not in \
        out[:out.index("This run")]
    assert "!! 1 changed photo is now" in out
    assert at(damaged, TWIN).read_bytes() == NEW
    assert at(damaged).read_bytes() == (damaged.now if typed else OLD)
    assert ("1 changed photo keeps its old version in the backup, as you chose." in out) == (not typed)


# ---- B9 to B12 -----------------------------------------------------------------------------------------
@pytest.mark.parametrize("typed, left", [("y", 5), ("all", 0), ("", 25)])
def test_b09_more_than_the_screen_shows(shoot, monkeypatch, capsys, typed, left):
    """A folder exported again in 8 bits: `y` covers the 20 that were shown, one word all."""
    names = [f"DSC_{index:04}.NEF" for index in range(25)]
    for name in names:
        put(shoot, name, OLD)
    assert run(shoot) == 0
    for name in names:
        put(shoot, name, b"8 bits " * 100, 2)
    prompts = answering(monkeypatch, typed, "y")
    capsys.readouterr()
    assert run(shoot, yes=False) == (1 if typed == "y" else 0)
    out = capsys.readouterr().out
    assert "all = also the 5 smaller ones not shown" in prompts[0] and "... and 5 more" in out
    assert "!! 25 of them are now less than half of what the backup holds." in out
    assert sum(at(shoot, name).read_bytes() == OLD for name in names) == left


@pytest.fixture
def by_menu(shoot):
    env = from_the_root(shoot)
    write_config(env, session(env), {"night": session(env, kind="backup", changed_answer="always")})
    assert talk(env, argv_=("--run-preset", "night"))[0] == 0
    return env


def test_b10_what_became_empty_after_the_question(by_menu):
    """Between the dry run and the copy: it was not on the screen, a yes does not cover it."""
    put(by_menu, TWIN, NEW, 2)
    photo = str(by_menu.src / by_menu.rel / PHOTO)
    hook = ("real = menu._changed_step\n"
            "def step(choice, report):\n"
            f"    open({photo!r}, 'wb').close()\n"
            "    return real(choice, report)\n"
            "menu._changed_step = step")
    _code, screen = talk(by_menu, (CHOOSE, "1"), (USE, "y"), ("Replace it?", "y"), (COPY_NOW, "y"),
                         (SAVE, "n"), (CHOOSE, "0"), hook=hook)
    assert kept(by_menu) and "NOT REPLACED: 1 changed photo is now EMPTY" in screen


@pytest.mark.parametrize("typed", ["", "y"])
def test_b10_the_menu_asks_also_after_always(by_menu, typed):
    put(by_menu, PHOTO, b"", 2)
    put(by_menu, TWIN, NEW, 2)
    code, screen = talk(by_menu, argv_=("--run-preset", "night"))
    assert code == 1 and kept(by_menu) and "NOT REPLACED: 1 changed photo" in screen
    code, screen = talk(by_menu, (CHOOSE, "3"), ("Run which preset", "1"), ("Replace it? [y/N", typed),
                        (COPY_NOW, "y"), ("Run which preset", "0"), (CHOOSE, "0"))
    assert "'night', last run " in screen and "1 changed photo waits for your answer." in screen
    assert at(by_menu).read_bytes() == (b"" if typed else OLD)
    assert ("Backup: done." in screen) == bool(typed)
    assert "last run" not in talk(by_menu, (CHOOSE, "0"))[1]            # answered


@pytest.mark.parametrize("big", [False, True])
def test_b10_emptied_after_the_listing(shoot, monkeypatch, big):
    """A run takes hours: a file that changed as photos do when it was listed, and is empty when
    it is read, replaces nothing, a batch or not."""
    assert run(shoot) == 0
    put(shoot, PHOTO, NEW, 2)
    monkeypatch.setattr(sb, "SMALL_FILE_KB", 0 if big else 1024)
    real = sb._copy_all

    def emptied(*args, **kwargs):
        put(shoot, PHOTO, b"", 3)
        return real(*args, **kwargs)
    monkeypatch.setattr(sb, "_copy_all", emptied)
    assert run(shoot, "--changed", "replace") == 1
    assert at(shoot).read_bytes() == OLD and set_aside(shoot) == {}
    assert "is now far smaller (EMPTY): the old copy stays" in log(shoot)


def test_b10_a_tiff_emptied_before_its_conversion(bk, monkeypatch):
    """Its conversion fails, and the empty file is not copied in place of the good JXL."""
    write_tiff(bk, TIFF, 1)
    assert run_tiff(bk, "jxl") == 0
    path = write_tiff(bk, TIFF, 2)
    real = sb._copy_all

    def emptied(*args, **kwargs):
        path.write_bytes(b"")
        return real(*args, **kwargs)
    monkeypatch.setattr(sb, "_copy_all", emptied)
    assert run_tiff(bk, "jxl", "--update-changed") == 1
    assert (bk.dest / rel_of(TIFF + ".jxl")).exists() and not (bk.dest / rel_of(TIFF)).exists()


def test_b11_0_days(damaged, monkeypatch, capsys):
    """Unattended nothing is deleted; a person types the number as for any other."""
    assert run(damaged, "--changed", "keep", "--versions-keep-days", "0") == 0
    put(damaged, TWIN, TWIN_OLD)
    assert run(damaged, "--changed", "replace", "--versions-keep-days", "0") == 1
    assert at(damaged).read_bytes() == OLD
    prompts = answering(monkeypatch, "y", "1", "y")
    capsys.readouterr()
    assert run(damaged, "--versions-keep-days", "0", yes=False) == 0
    assert prompts[1].startswith("To go on, type 1")
    assert at(damaged).read_bytes() == damaged.now and set_aside(damaged) == {}


def test_b12_far_too_many_and_smaller(damaged, monkeypatch, capsys):
    """The typed number is of all of them, the smaller ones said and shown above it."""
    odd_from(monkeypatch)
    assert run(damaged, "--changed", "replace") == 1 and not kept(damaged)
    answering(monkeypatch, "2", "y")
    capsys.readouterr()
    assert run(damaged, yes=False) == 0
    assert "!! 1 of them is now" in capsys.readouterr().out
    assert at(damaged).read_bytes() == damaged.now and at(damaged, TWIN).read_bytes() == NEW


# ---- B13 to B18: the neighbours ---------------------------------------------------------------------------
@pytest.mark.parametrize("extra", [(), ("--no-auto-update", "--changed", "replace")])
def test_b13_a_sidecar_gets_shorter_every_day(shoot, extra):
    put(shoot, SIDECAR, b"<xmp>" * 90)
    assert run(shoot) == 0
    put(shoot, SIDECAR, b"<x/>", 2)
    assert run(shoot, *extra) == 0 and at(shoot, SIDECAR).read_bytes() == b"<x/>"


def test_b14_a_file_kept_as_jxl(bk, capsys):
    write_tiff(bk, TIFF, 1)
    assert run_tiff(bk, "jxl") == 0
    path = write_tiff(bk, TIFF, 2)
    path.write_bytes(b"")
    before = len(calls_of(bk, TIFF))
    capsys.readouterr()
    assert run_tiff(bk, "jxl", "--update-changed") == 1
    out = capsys.readouterr().out
    assert "NOT REPLACED: 1 changed photo is now EMPTY" in out and TIFF + ".jxl (" not in out
    assert len(calls_of(bk, TIFF)) == before and (bk.dest / rel_of(TIFF + ".jxl")).exists()


@pytest.mark.parametrize("damage", [b"cut", b"BAD bytes " * 300])
def test_b15_damaged_in_the_backup_and_empty_on_the_source(shoot, monkeypatch, damage):
    """A damaged copy is mended without a question -- not with an empty file: what is left of the
    photo may be there."""
    assert run(shoot) == 0
    put(shoot, PHOTO, damage, 9, shoot.dest)
    put(shoot, PHOTO, b"", 2)
    nothing_asked(monkeypatch)
    assert run(shoot, "--changed", "replace") == 1
    assert at(shoot).read_bytes() == damage and set_aside(shoot) == {}
    assert "it waits for an answer" in log(shoot)
    assert run(shoot, "--changed", "replace", "--allow-smaller", "all") == 0
    assert at(shoot).read_bytes() == b"" and set_aside(shoot) == {PHOTO: [damage]}


@pytest.mark.parametrize("extra", [("--changed", "keep"), ("--changed", "replace", "--allow-smaller",
                                                           "none"), ("--changed", "keep", "--dry-run")])
def test_b15_a_no_is_no_0_when_both_are_damaged(shoot, capsys, extra):
    """Found by random sequences: "keep the backup's copy" ended with 0 over a damaged copy."""
    assert run(shoot) == 0
    put(shoot, PHOTO, b"BAD bytes " * 300, 9, shoot.dest)
    put(shoot, PHOTO, b"", 2)
    capsys.readouterr()
    code, out = run(shoot, *extra), capsys.readouterr().out
    assert at(shoot).read_bytes() == b"BAD bytes " * 300
    if "--dry-run" not in extra:
        assert code == 1 and "DAMAGED IN BOTH PLACES: 1 photo:" in out
        put(shoot, PHOTO, OLD, 4)                       # he found a good one
        assert run(shoot, "--changed", "replace") == 0 and at(shoot).read_bytes() == OLD


def test_b15_a_copy_that_is_gone(shoot):
    """Nothing is there to protect: the empty file is copied like any new one."""
    assert run(shoot) == 0
    at(shoot).unlink()
    put(shoot, PHOTO, b"", 2)
    assert run(shoot) == 0 and at(shoot).read_bytes() == b""


def test_b16_the_older_jxl_beside_an_empty_copy_stays(bk):
    """The manifest says `copy` now, and the TIFF is empty: its JXL is the good version."""
    write_tiff(bk, TIFF, 1)
    assert run_tiff(bk, "jxl") == 0
    path = write_tiff(bk, TIFF, 2)
    path.write_bytes(b"")
    run_tiff(bk, "copy", "--update-changed")
    assert (bk.dest / rel_of(TIFF + ".jxl")).exists()
    run_tiff(bk, "copy", "--update-changed", "--allow-smaller", "all")
    assert not (bk.dest / rel_of(TIFF + ".jxl")).exists()
    assert tiff_data(TIFF, 1)


@pytest.mark.parametrize("answers, wanted", [(("y", "y"), 0), (("n", "y"), 0), ((), 1)])
def test_b17_a_resume_has_what_was_said(damaged, monkeypatch, capsys, answers, wanted):
    with monkeypatch.context() as patch:
        if answers:
            answering(patch, *answers)
        patch.setattr(sb, "_copy_all", lambda *args, **kwargs: (_ for _ in ()).throw(KeyboardInterrupt()))
        run(damaged, *(() if answers else ("--changed", "replace")), yes=not answers)
    nothing_asked(monkeypatch)
    assert run(damaged, "--resume") == wanted
    assert at(damaged).read_bytes() == (damaged.now if answers[:1] == ("y",) else OLD)


def test_b17_a_plan_with_a_word_that_is_none():
    header = {"tool": sb._RESUME_TOOL, "format": sb._RESUME_FORMAT, "plan_id": "x", "kind": "x",
              "version": "x", "backup_id": "x", "started": "2026-01-01T00:00:00",
              "started_utc": "2026-01-01T00:00:00+00:00", "settings": {}, "extra": {},
              "sources": [["a", "b"]], "files": 1, "open": 1, "plan_errors": 0, "errors": []}
    for words, good in ((None, True), (["all"], True), (["a\\b.NEF*5"], True), ("all", False),
                        ([5], False), (["*"], False)):
        header["options"] = {"allow_smaller": words}
        assert (sb._plan_header_problem(header) is None) == good, words


def test_b18_the_mirror_replaces_as_ever(shoot):
    assert mirror(shoot) == 0
    put(shoot, PHOTO, b"", 2)
    assert mirror(shoot) == 0 and at(shoot).read_bytes() == b""


# ---- what the question shows ------------------------------------------------------------------------------
@pytest.mark.parametrize("count, enter", [(20, "[Y/n, Enter = yes"), (21, "[y/N, Enter = no")])
def test_q_enter_covers_only_what_is_on_the_screen(shoot, monkeypatch, capsys, count, enter):
    names = [f"DSC_{index:04}.NEF" for index in range(count)]
    for name in names:
        put(shoot, name, OLD)
    assert run(shoot) == 0
    for name in names:
        put(shoot, name, OLD, 1)
    sql(shoot, "UPDATE files SET sha256 = NULL")        # nothing to compare them with (PB-3b)
    prompts = answering(monkeypatch, "n", "y")
    capsys.readouterr()
    assert run(shoot, yes=False) == 0
    out = capsys.readouterr().out
    question = out[:out.index("This run")]
    assert enter in prompts[0]
    assert sum(name in question for name in names) == (20 if count == 20 else 5)
    assert "All have the same size: perhaps only their date is new. Nearly all are 1 h 0 min " \
           "later." in question
    assert ("(.NEF)" in question) == (count == 21)


def test_q_the_counts_by_folder_and_kind(shoot, monkeypatch, capsys):
    """Three RAW of an old shoot beside the export of yesterday's."""
    for index in range(30):
        put(shoot, f"_EXPORT/16B_JXL/E{index:02}.jxl", b"\xff\x0a one")
    old = [f"../190304_Trip/T{index}.NEF" for index in range(3)]
    for name in old:
        put(shoot, name, OLD)
    assert run(shoot) == 0
    for index in range(30):
        put(shoot, f"_EXPORT/16B_JXL/E{index:02}.jxl", b"\xff\x0a two, longer", 1)
    for name in old:
        put(shoot, name, NEW, 30)
    answering(monkeypatch, "n", "y")
    capsys.readouterr()
    run(shoot, yes=False)
    out = capsys.readouterr().out
    lines = [line for line in out[:out.index("This run")].splitlines() if re.match(r"  +\d+  ", line)]
    assert [line.split()[0] for line in lines] == ["30", "3"]
    assert lines[0].endswith("(.jxl)") and "_EXPORT" not in lines[0]
    assert "190304_Trip" in lines[1] and lines[1].endswith("(.NEF)")


@pytest.mark.parametrize("wrote, said", [("selective_backup 0.14.0", True), ("", True),
                                         ("selective_backup 0.14.1-rc1", False)])
def test_q_the_first_run_after_the_update(shoot, monkeypatch, capsys, wrote, said):
    assert run(shoot) == 0
    sql(shoot, "UPDATE meta SET v=? WHERE k='updated_by'", wrote)
    put(shoot, PHOTO, NEW, 2)
    for again in (said, False):         # said once: this version writes the catalog then
        answering(monkeypatch, "n", "y")
        put(shoot, f"new {again}.NEF", b"new")
        capsys.readouterr()
        run(shoot, yes=False)
        assert ("Until v0.14.1 changed photos waited in silence" in capsys.readouterr().out) == again


def test_q_always_says_what_it_means(shoot):
    env = from_the_root(shoot)
    write_config(env, session(env), {"night": session(env, kind="backup")})
    assert talk(env, argv_=("--run-preset", "night"))[0] == 0
    put(env, TWIN, NEW, 2)
    assert talk(env, argv_=("--run-preset", "night"))[0] == 1
    assert read_config(env)["presets"]["night"]["last_run"]["left"] == 1
    _code, screen = talk(env, (CHOOSE, "3"), ("Run which preset", "1"), ("Replace it?", "always"),
                         (COPY_NOW, "y"), ("Run which preset", "0"), (CHOOSE, "0"))
    assert "'night', last run " in screen and "1 changed photo waits for your answer" in screen
    assert ("Remembered: from now on changed photos are replaced without a question, also in "
            "unattended runs. Change it in the settings") in screen
    assert read_config(env)["presets"]["night"]["last_run"]["left"] == 0


def test_q_a_strange_last_run_never_stops_the_menu():
    for last in (None, 5, {}, {"left": "3"}, {"left": True}, {"left": 2}):
        lines = menu._last_run_lines({"presets": {"x": {"last_run": last}, "y": 7}})
        assert len(lines) == (last == {"left": 2})
    assert os.path.basename(menu.BACKEND) == "selective_backup.py"
