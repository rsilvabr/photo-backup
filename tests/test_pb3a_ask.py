"""v0.14.1, round PB-3a, commit 3: photos that changed on the source are asked about (plan
section 4; one test per row, A1 to A30). A run that ends with 0 left no photo in an older
version without a person having said so; no sound old copy is replaced without an answer; a
run without a person never waits for a key. The rows of the menu run the real menu with its
real children, each question answered when it comes."""
import json
import os
import re
import shutil
import subprocess
import sys

import pytest

import manifest_backup as mb
import photo_backup as menu
import selective_backup as sb

from conftest import latest_csv, row_count
from pb3a_kit import (PHOTO, SIDECAR, TWIN, Held, answering, argv, at, from_the_root,
                      has_row, log, put, read_config, restore, restored, rows, run, session,
                      set_aside, shoot, talk, write_config)  # noqa: F401
from test_pb2a import (GROUP2, JPEG, PHOTO as TIFF, bk, rel_of, run as run_tiff,
                       write as write_tiff)  # noqa: F401
from test_pb3a_land import denied, mirror
from test_pb3a_plain import no_row

OLD, NEW = b"photo one " * 300, b"photo two, longer " * 300
WAITS = "changed on the source, NOT copied"
REPLACE = "replace (changed; the old copy to versions\\)"
PROFILE = "kept as JXL with another profile: stay as they are"
COPY_NOW, USE = "Step 2/2 - copy now?", "Use these settings?"
SAVE, CHOOSE, REPLACE_IT = "Save these settings as a preset?", "Choose [1]", "Replace it?"


@pytest.fixture
def changed(shoot):
    """Backed up, then PHOTO changed on the source and a new photo came."""
    assert run(shoot) == 0
    put(shoot, PHOTO, NEW, 2)
    put(shoot, "NEW.NEF", b"a new photo")
    return shoot


@pytest.fixture
def by_menu(shoot):
    """The same, backed up as the menu does (a preset `night`, no answer stored)."""
    env = from_the_root(shoot)
    write_config(env, session(env), {"night": session(env, kind="backup")})
    assert talk(env, argv_=("--run-preset", "night"))[0] == 0
    put(env, PHOTO, NEW, 2)
    put(env, "NEW.NEF", b"a new photo")
    return env


def nothing_asked(monkeypatch):
    def asked(prompt=""):
        raise AssertionError(f"asked: {prompt}")
    monkeypatch.setattr("builtins.input", asked)


def old_kept(env):
    assert at(env).read_bytes() == OLD and set_aside(env) == {}
    assert at(env, "NEW.NEF").read_bytes() == b"a new photo"        # the new ones are copied


def replaced(env):
    assert at(env).read_bytes() == NEW and set_aside(env) == {PHOTO: [OLD]}
    assert at(env, "NEW.NEF").exists()


def odd_from(monkeypatch, number=0):
    monkeypatch.setattr(sb, "CHANGED_ODD_MIN", number)


# ---- A1 to A9 ------------------------------------------------------------------------------------------
def test_a01_nothing_changed(shoot, monkeypatch, capsys):
    assert run(shoot) == 0
    put(shoot, "NEW.NEF", b"a new photo")
    prompts = answering(monkeypatch, "y")
    capsys.readouterr()
    assert run(shoot, yes=False) == 0
    out = capsys.readouterr().out
    assert len(prompts) == 1 and prompts[0].startswith("Proceed?")
    assert row_count(out, WAITS) is None and row_count(out, REPLACE) == "0"
    assert not list(shoot.logs.glob("*_changed.csv"))


@pytest.mark.parametrize("answer", ["", "y"])
def test_a02_the_menu_and_a_yes(by_menu, answer):
    code, screen = talk(by_menu, (CHOOSE, "1"), (USE, "y"), (REPLACE_IT, answer),
                        (COPY_NOW, "y"), (SAVE, "n"), (CHOOSE, "0"))
    assert code == 0 and "Backup: done." in screen, screen
    assert "1 photo changed on the source since it was backed up" in screen
    assert "[Y/n, Enter = yes; list = all names; always / never = remember it]" in screen
    replaced(by_menu)
    assert not list(by_menu.root.glob("photo_backup_changed_*"))
    assert read_config(by_menu)["last"]["changed_answer"] == "ask"      # a y is for this run only


def test_a03_the_menu_and_a_no(by_menu):
    for _again in range(2):                                 # asked again next time
        code, screen = talk(by_menu, (CHOOSE, "1"), (USE, "y"), (REPLACE_IT, "n"),
                            (COPY_NOW, "y"), (SAVE, "n"), (CHOOSE, "0"))
        assert code == 0
        assert "Backup: done, but 1 changed photo keeps its old version." in screen, screen
        assert "Backup: done." not in screen
        assert "1 changed photo keeps its old version in the backup, as you chose." in screen
        old_kept(by_menu)


def test_a04_always(by_menu):
    """Typed at the question, it is stored in the settings and in the preset that runs."""
    code, _screen = talk(by_menu, (CHOOSE, "3"), ("Run which preset", "1"),
                         (REPLACE_IT, "always"), (COPY_NOW, "y"), ("Run which preset", "0"),
                         (CHOOSE, "0"))
    assert code == 0
    replaced(by_menu)
    config = read_config(by_menu)
    for saved in (config["last"], config["presets"]["night"]):
        assert saved["changed_answer"] == "always" and saved["update_changed"] is False
    newer = NEW + b"again"
    put(by_menu, PHOTO, newer, 4)
    code, screen = talk(by_menu, (CHOOSE, "1"), (USE, "y"), (COPY_NOW, "y"), (SAVE, "n"),
                        (CHOOSE, "0"))
    assert code == 0 and "1 changed photo is replaced (remembered: always)." in screen, screen
    assert at(by_menu).read_bytes() == newer
    put(by_menu, PHOTO, NEW, 6)
    assert talk(by_menu, argv_=("--run-preset", "night"))[0] == 0
    assert at(by_menu).read_bytes() == NEW


def test_a05_never(by_menu):
    code, _screen = talk(by_menu, (CHOOSE, "3"), ("Run which preset", "1"), (REPLACE_IT, "never"),
                         (COPY_NOW, "y"), ("Run which preset", "0"), (CHOOSE, "0"))
    assert code == 0
    old_kept(by_menu)
    config = read_config(by_menu)
    assert config["presets"]["night"]["changed_answer"] == "never"
    assert config["presets"]["night"]["update_changed"] is False    # 0.14.0 reads a false (A9)
    code, screen = talk(by_menu, (CHOOSE, "1"), (USE, "y"), (COPY_NOW, "y"), (SAVE, "n"),
                        (CHOOSE, "0"))
    assert "(remembered: never)" in screen
    assert "Backup: done, but 1 changed photo keeps its old version." in screen
    code, screen = talk(by_menu, argv_=("--run-preset", "night"))
    assert code == 0 and "1 changed photo keeps its old version in the backup" in screen
    old_kept(by_menu)


def test_a06_list(by_menu):
    for index in range(60):
        put(by_menu, f"x{index:02}.NEF", b"one")
    assert talk(by_menu, argv_=("--run-preset", "night"))[0] == 1
    for index in range(60):
        put(by_menu, f"x{index:02}.NEF", b"two", 3)
    code, screen = talk(by_menu, (CHOOSE, "1"), (USE, "y"), ("Replace them?", "list"),
                        ("Replace them?", "what"), ("Replace them?", "n"), (COPY_NOW, "n"),
                        (CHOOSE, "0"))
    assert code == 0 and "61 photos changed on the source" in screen
    assert "... and 56 more" in screen and "... and 11 more" in screen
    path = re.search(r"All of them: (.*_changed\.csv)", screen).group(1)
    with open(path, encoding="utf-8-sig") as handle:
        assert len(handle.read().splitlines()) == 62
    assert "Answer y, n, list, always or never." in screen
    assert re.search(r"now 2025-12-1\d", screen) and "Nothing copied." in screen


@pytest.mark.parametrize("old_key", [False, None])
def test_a07_an_old_preset_without_an_answer_asks(by_menu, old_key):
    """`update_changed: false` was the default of a question, not a decision."""
    preset = {key: value for key, value in session(by_menu, kind="backup").items()}
    if old_key is not None:
        preset["update_changed"] = old_key
    write_config(by_menu, {}, {"night": preset})
    code, screen = talk(by_menu, argv_=("--run-preset", "night"))
    assert code == 1 and "NOT UP TO DATE: 1 changed photo was NOT copied" in screen     # A10
    old_kept(by_menu)
    code, screen = talk(by_menu, (CHOOSE, "3"), ("Run which preset", "1"), (REPLACE_IT, "y"),
                        (COPY_NOW, "y"), ("Run which preset", "0"), (CHOOSE, "0"))
    assert code == 0 and "When a photo changed: ask" in screen
    replaced(by_menu)


def test_a08_an_old_preset_with_yes_is_what_it_was(by_menu):
    preset = session(by_menu, kind="backup", update_changed=True)
    assert menu.build_argv(menu.session_from(preset), "copy") == [
        "--source", str(by_menu.source), "--dest", str(by_menu.dest), "--export-formats", "all",
        "--exclude-export-subfolders", "", "--unselected", "skip", "--unexported", "copy",
        "--no-c1-cache", "--no-derivatives", "--yes", "--update-changed"]
    write_config(by_menu, {}, {"night": preset})
    assert talk(by_menu, argv_=("--run-preset", "night"))[0] == 0
    replaced(by_menu)


def test_a09_what_v0140_reads_in_the_new_settings(monkeypatch):
    """0.14.0 asks `if session["update_changed"]`: only its own yes may be true there."""
    for choice in ("ask", "always", "never"):
        saved = {"update_changed": True}
        menu._store_changed_choice(saved, choice)
        assert saved["update_changed"] is False and menu._changed_choice(saved) == choice
    saved = {}
    menu._store_changed_choice(saved, "update")
    assert saved["update_changed"] is True and menu._changed_choice(saved) == "update"
    for value in ("never", "yes", 1, None, ["always"]):     # damaged, or typed by hand
        assert menu._changed_choice({"update_changed": value, "changed_answer": value}) == (
            "never" if value == "never" else "ask")


@pytest.mark.parametrize("typed, choice", [("", "ask"), ("always", "always"), ("never", "never"),
                                           ("n", "ask"), ("y", "always"), ("update", "update")])
def test_a09_the_settings_question(monkeypatch, typed, choice):
    answering(monkeypatch, "what", typed)
    assert menu.ask_changed_choice("ask") == choice


# ---- A10, A11: nobody there ----------------------------------------------------------------------------
@pytest.mark.parametrize("stdin", ["closed", "open"])
def test_a10_unattended_nothing_stored(changed, stdin):
    """0.14.0: exit 0, and nothing on the screen said it. An input that never comes (a console
    without a person) is never waited for."""
    here = os.path.dirname(sb.__file__)
    process = subprocess.Popen(
        [sys.executable, os.path.join(here, "selective_backup.py"), *argv(changed)],
        stdin=subprocess.PIPE if stdin == "open" else subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        env={**os.environ, "PHOTOBACKUP_LOG_DIR": str(changed.logs)})
    try:
        out = process.stdout.read().decode("utf-8", "replace")
        assert process.wait(60) == 1
    finally:
        process.kill()
        if process.stdin:
            process.stdin.close()
    old_kept(changed)
    assert row_count(out, WAITS) == "1" and row_count(out, REPLACE) == "0"
    assert ("NOT UP TO DATE: 1 changed photo was NOT copied: the backup holds its OLD version. "
            "Run it from the menu, or with --changed replace.") in out


def test_a10_the_log_and_the_list(changed, monkeypatch):
    nothing_asked(monkeypatch)
    assert run(changed) == 1
    rel = f"{changed.rel}/{PHOTO}".replace("/", "\\")
    assert re.search(re.escape(f"SKIP CHANGED {rel}: now ") + r"2025-12-1\d \d\d:\d\d:\d\d, 5,400 "
                     r"bytes, in the backup 2025-12-1\d \d\d:\d\d:\d\d, 3,000 bytes", log(changed))
    lines = latest_csv(changed.logs, "_changed.csv").splitlines()
    assert lines[0] == "what,rel,size_now,date_now,size_backup,date_backup,recorded,src,how"
    assert len(lines) == 2 and lines[1].startswith("waits,") and rel in lines[1]


@pytest.mark.parametrize("extra", [(), ("--changed", "replace"), ("--update-changed",)])
def test_a11_unattended_and_far_too_many(changed, monkeypatch, capsys, extra):
    """More than CHANGED_ODD_MIN and CHANGED_ODD_PERCENT: left, whatever was answered before."""
    odd_from(monkeypatch)
    nothing_asked(monkeypatch)
    capsys.readouterr()
    assert run(changed, *extra) == 1
    old_kept(changed)
    out = capsys.readouterr().out
    assert "MORE THAN USUAL: 1 of 2 photos changed. None was replaced" in out
    assert "If you exported or re-encoded them again" in out and "WRONG" not in out
    assert run(changed, *extra, "--allow-mass-change") == (0 if extra else 1)
    if extra:
        replaced(changed)


def test_a11_never_and_far_too_many(changed, monkeypatch, capsys):
    """Nothing is replaced, and it is not a 0: a library that a program rewrote is no "as you
    chose" (changed on purpose after the second opinion). --allow-mass-change: it is."""
    odd_from(monkeypatch)
    assert run(changed, "--changed", "keep") == 1
    old_kept(changed)
    out = capsys.readouterr().out
    assert "MORE THAN USUAL: 1 of 2 photos changed." in out and "as you chose" not in out
    assert "a real run asks" not in out
    assert run(changed, "--changed", "keep", "--allow-mass-change") == 0
    old_kept(changed)
    assert "as you chose" in capsys.readouterr().out


@pytest.mark.parametrize("photos, wanted", [(500, False), (501, True)])
def test_a11_the_limit(photos, wanted):
    """More than 500 AND more than 20 % of the files compared; new files and sidecars are none
    of them."""
    planned = [sb.PlannedFile("s", f"{index}.nef", 10, 0, "x") for index in range(photos)]
    statuses = [sb.FileStatus(item, "d", sb.ST_CHANGED, stored=(10, 5)) for item in planned]
    args = sb._build_parser().parse_args(["--source", "s", "--dest", "d"])
    assert sb._changed_facts(statuses, args).odd is wanted
    more = [sb.FileStatus(sb.PlannedFile("s", f"n{index}.xmp", 1, 0, "x"), "d", sb.ST_UP_TO_DATE)
            for index in range(5000)]
    more += [sb.FileStatus(item, "d", sb.ST_NEW) for item in planned * 9]
    assert sb._changed_facts(statuses + more, args).odd is wanted
    same = [sb.FileStatus(item, "d", sb.ST_UP_TO_DATE) for item in planned * 4]
    facts = sb._changed_facts(statuses + same, args)
    assert not facts.odd and facts.compared == photos * 5           # 20 % is not more than 20 %


def test_a11_the_limit_of_a_big_library(monkeypatch):
    """More than 5,000 are odd whatever their share: 20 % of 400,000 files are 80,000."""
    args = sb._build_parser().parse_args(["--source", "s", "--dest", "d"])

    def odd(changed, same):
        planned = [sb.PlannedFile("s", f"{index}.nef", 10, 0, "x") for index in range(changed + same)]
        return sb._changed_facts([sb.FileStatus(item, "d", sb.ST_CHANGED if index < changed
                                                else sb.ST_UP_TO_DATE, stored=(10, 5))
                                  for index, item in enumerate(planned)], args).odd
    assert not odd(5000, 45000) and odd(5001, 45000)
    monkeypatch.setattr(sb, "CHANGED_ODD_MANY", 10 ** 9)
    assert not odd(5001, 45000)


# ---- A12 to A16: the command line -----------------------------------------------------------------------
@pytest.mark.parametrize("answer, copies", [("", True), ("yes", True), ("no", False)])
def test_a12_a_person_at_the_command_line(changed, monkeypatch, capsys, answer, copies):
    """Asked before the summary, so that the summary and "Proceed?" show the real plan."""
    prompts = answering(monkeypatch, answer, "y")
    capsys.readouterr()
    assert run(changed, yes=False) == 0
    out = capsys.readouterr().out
    assert prompts[0].startswith("Replace it? [Y/n, Enter = yes; list = all names]")
    assert prompts[1].startswith("Proceed?") and len(prompts) == 2
    assert out.index("changed on the source since") < out.index("This run")
    assert row_count(out, REPLACE) == ("1" if copies else "0")
    assert row_count(out, WAITS) == (None if copies else "1")
    (replaced if copies else old_kept)(changed)
    assert ("as you chose" in out) != copies


def test_a13_no_answer_at_all(changed, monkeypatch, capsys):
    before = rows(changed)
    answering(monkeypatch)
    assert run(changed, yes=False) == 2
    assert "Aborted (no answer)" in log(changed) and rows(changed) == before
    assert not at(changed, "NEW.NEF").exists()


def test_a14_ctrl_c_at_the_question(changed, monkeypatch):
    def stopped(prompt=""):
        raise KeyboardInterrupt
    monkeypatch.setattr("builtins.input", stopped)
    assert run(changed, yes=False) == 2
    assert not at(changed, "NEW.NEF").exists() and at(changed).read_bytes() == OLD


def test_a14_ctrl_c_and_a_closed_input_in_the_menu(by_menu):
    hook = ("real = menu._changed_step\n"
            "def step(choice, report):\n"
            "    menu.ask = lambda *args: (_ for _ in ()).throw(KeyboardInterrupt())\n"
            "    return real(choice, report)\n"
            "menu._changed_step = step")
    code, screen = talk(by_menu, (CHOOSE, "1"), (USE, "y"), hook=hook)
    assert code == 130 and "Bye." in screen and "Copying" not in screen
    code, screen = talk(by_menu, (CHOOSE, "1"), (USE, "y"), (REPLACE_IT, None))
    assert code == 2 and "No more input" in screen and "Copying" not in screen
    assert not at(by_menu, "NEW.NEF").exists()


@pytest.mark.parametrize("extra", [(), ("--changed", "ask"), ("--changed", "keep"),
                                   ("--changed", "replace")])
def test_a15_a_dry_run_never_asks(changed, monkeypatch, capsys, extra):
    nothing_asked(monkeypatch)
    before = rows(changed)
    for yes in (True, False):
        capsys.readouterr()
        assert run(changed, "--dry-run", *extra, yes=yes) == 0
        out = capsys.readouterr().out
        assert row_count(out, WAITS) == (None if "replace" in extra else "1")
        assert ("a real run asks" in out) == (not extra or "ask" in extra)
        assert "NOT UP TO DATE" not in out
    assert rows(changed) == before and not at(changed, "NEW.NEF").exists()


def stopped_run(env, monkeypatch, *extra, answers=()):
    """A run that Ctrl+C stops at its first copy: its plan is saved."""
    with monkeypatch.context() as patch:
        if answers:
            answering(patch, *answers)
        patch.setattr(sb, "_stage_small_file",
                      lambda *args: (_ for _ in ()).throw(KeyboardInterrupt()))
        assert run(env, *extra, yes=not answers) == 130


@pytest.mark.parametrize("given, flags, wanted", [
    ("yes at the question", (), 0), ("no at the question", (), 0), ("nothing", (), 1),
    ("--changed replace", (), 0), ("--changed replace", ("--changed", "replace"), 0),
    ("--changed replace", ("--changed", "keep"), 2), ("nothing", ("--changed", "replace"), 2),
    ("nothing", ("--update-changed",), 2), ("far too many", (), 1)])
def test_a16_a_resume_has_the_answer_of_its_plan(changed, monkeypatch, capsys, given, flags, wanted):
    if given.endswith("question"):
        stopped_run(changed, monkeypatch, answers=(given.split()[0], "y"))
    elif given == "nothing":
        stopped_run(changed, monkeypatch)
    elif given == "far too many":
        with monkeypatch.context() as patch:
            odd_from(patch)
            stopped_run(changed, patch, "--changed", "replace")
    else:
        stopped_run(changed, monkeypatch, *given.split())
    nothing_asked(monkeypatch)
    capsys.readouterr()
    assert run(changed, "--resume", *flags) == wanted
    said = capsys.readouterr()
    if wanted == 2:
        assert "--resume refused" in said.err and not at(changed, "NEW.NEF").exists()
    elif given.startswith(("yes", "--changed replace")):
        replaced(changed)
    else:
        old_kept(changed)
        assert {"no at the question": "as you chose", "nothing": "NOT UP TO DATE",
                "far too many": "MORE THAN USUAL"}[given] in said.out


def test_a16_a_plan_with_an_answer_that_is_none(changed):
    header = {"tool": sb._RESUME_TOOL, "format": sb._RESUME_FORMAT, "plan_id": "x", "kind": "x",
              "version": "x", "backup_id": "x", "started": "2026-01-01T00:00:00",
              "started_utc": "2026-01-01T00:00:00+00:00", "settings": {}, "extra": {},
              "options": {"changed": "yes"}, "sources": [["a", "b"]], "files": 1, "open": 1,
              "plan_errors": 0, "errors": []}
    assert "answer" in sb._plan_header_problem(header)
    header["options"]["changed"] = "keep"
    assert sb._plan_header_problem(header) is None


# ---- A17, A18 -------------------------------------------------------------------------------------------
def test_a17_the_mirror_replaces_as_ever(shoot, monkeypatch, capsys):
    assert mirror(shoot) == 0
    put(shoot, PHOTO, NEW, 2)
    odd_from(monkeypatch)
    nothing_asked(monkeypatch)
    capsys.readouterr()
    assert mirror(shoot) == 0
    out = capsys.readouterr().out
    assert row_count(out, WAITS) is None and row_count(out, REPLACE) == "1"
    assert "NOT UP TO DATE" not in out and at(shoot).read_bytes() == NEW
    assert not list(shoot.logs.glob("*_changed.csv"))


def test_a18_sidecars_update_themselves(shoot, monkeypatch, capsys):
    assert run(shoot) == 0
    put(shoot, SIDECAR, b"<xmp two/>", 2)
    nothing_asked(monkeypatch)
    capsys.readouterr()
    assert run(shoot, "--no-auto-update") == 1              # counted then, and they are "files"
    out = capsys.readouterr().out
    assert "NOT UP TO DATE: 1 changed file was NOT copied" in out
    assert run(shoot, "--changed", "keep") == 0             # the answer is about photos
    out = capsys.readouterr().out
    assert at(shoot, SIDECAR).read_bytes() == b"<xmp two/>" and "as you chose" not in out
    assert row_count(out, WAITS) is None and row_count(out, REPLACE) == "1"


# ---- A19 to A21: files kept as JXL ----------------------------------------------------------------------
@pytest.mark.parametrize("name", [TIFF, GROUP2, JPEG])
def test_a19_a_file_kept_as_jxl_whose_source_changed(bk, monkeypatch, capsys, name):
    write_tiff(bk, name, 1)
    assert run_tiff(bk, "jxl") == 0
    write_tiff(bk, name, 2)
    capsys.readouterr()
    assert run_tiff(bk, "jxl") == 1
    assert row_count(capsys.readouterr().out, WAITS) == "1"
    csv_ = latest_csv(bk.logs, "_changed.csv")
    assert name in csv_ and name + ".jxl" not in csv_
    assert run_tiff(bk, "jxl", "--changed", "replace") == 0
    assert run_tiff(bk, "jxl") == 0
    assert "CHANGED" not in latest_csv(bk.logs, "_plan.csv")


def test_a20_a_yes_does_not_reach_another_profile(bk, monkeypatch, capsys):
    """A "yes, replace my photo" never makes every TIFF again."""
    for name in (TIFF, GROUP2):
        write_tiff(bk, name, 1)
    assert run_tiff(bk, "jxl") == 0
    monkeypatch.setattr(sb, "TIFF_JXL_PROFILES",
                        {"jxl": {"distance": 0.1, "scan_distance": 0, "eight_bit_distance": 0}})
    calls = len(list(bk.calls.glob("*.json")))
    capsys.readouterr()
    assert run_tiff(bk, "jxl") == 0                         # its photo is current: exit 0
    out = capsys.readouterr().out
    assert row_count(out, PROFILE) == "2" and row_count(out, WAITS) is None
    write_tiff(bk, TIFF, 2)
    assert run_tiff(bk, "jxl", "--changed", "replace") == 0
    out = capsys.readouterr().out
    assert row_count(out, PROFILE) == "1" and row_count(out, REPLACE) == "1"
    made = [path.read_text(encoding="utf-8") for path in sorted(bk.calls.glob("*.json"))[calls:]]
    assert not any("multi" in text for text in made)
    assert run_tiff(bk, "jxl", "--update-changed") == 0     # that one makes them again
    assert row_count(capsys.readouterr().out, PROFILE) is None


def test_a21_an_older_jxl_beside_a_current_copy(bk, monkeypatch, capsys):
    """Own row, never asked about; it goes when its own photo is replaced, with the answer."""
    write_tiff(bk, TIFF, 1)
    assert run_tiff(bk, "jxl") == 0
    write_tiff(bk, TIFF, 2)
    nothing_asked(monkeypatch)
    capsys.readouterr()
    assert run_tiff(bk, "copy") == 0                        # new as a plain copy
    for extra in ((), ("--changed", "replace")):
        assert run_tiff(bk, "copy", *extra) == 0
        out = capsys.readouterr().out
        assert row_count(out, "JXL of an older version: waits for --update-changed") == "1"
        assert row_count(out, WAITS) is None
        assert (bk.dest / rel_of(TIFF + ".jxl")).exists()
    path = write_tiff(bk, TIFF, 2, hours=9)
    path.write_bytes(b"a third version" * 80)
    assert run_tiff(bk, "copy") == 1
    assert (bk.dest / rel_of(TIFF + ".jxl")).exists()
    assert run_tiff(bk, "copy", "--changed", "replace") == 0
    assert not (bk.dest / rel_of(TIFF + ".jxl")).exists()
    assert (bk.dest / rel_of(TIFF)).read_bytes() == b"a third version" * 80


# ---- A22 to A25: what is not counted, and what is ---------------------------------------------------------
def test_a22_what_is_damaged_is_mended_without_a_question(shoot, monkeypatch, capsys):
    assert run(shoot) == 0
    put(shoot, PHOTO, b"cut", 5, shoot.dest)
    prompts = answering(monkeypatch, "y")
    assert run(shoot, yes=False) == 0
    assert len(prompts) == 1 and prompts[0].startswith("Proceed?")
    assert row_count(capsys.readouterr().out, WAITS) is None
    assert at(shoot).read_bytes() == OLD
    put(shoot, PHOTO, b"cut", 5, shoot.dest)                # and with a stored "never"
    assert run(shoot, "--changed", "keep") == 0 and at(shoot).read_bytes() == OLD


def test_a23_held_read_only_is_not_counted(shoot, monkeypatch, capsys):
    assert run(shoot) == 0
    no_row(shoot)
    os.chmod(put(shoot, PHOTO, OLD, 5, shoot.dest), 0o444)
    capsys.readouterr()
    assert run(shoot, "--adopt-by-hash", "--changed", "replace") == 0
    out = capsys.readouterr().out
    assert row_count(out, "the source's bytes, read-only: left as they are") == "1"
    assert row_count(out, WAITS) is None and set_aside(shoot) == {}
    os.chmod(at(shoot), 0o666)


def test_a24_a_place_that_cannot_be_asked_is_not_counted(shoot, monkeypatch, capsys):
    assert run(shoot) == 0
    put(shoot, PHOTO, NEW, 2)
    with monkeypatch.context() as patch:
        denied(patch, PHOTO)
        prompts = answering(patch, "y")
        assert run(shoot, yes=False) == 1
        assert len(prompts) == 1
    assert row_count(capsys.readouterr().out, WAITS) is None and at(shoot).read_bytes() == OLD


def test_a25_another_programs_copy(shoot, capsys):
    assert run(shoot) == 0
    no_row(shoot)
    put(shoot, PHOTO, b"another program's", 5, shoot.dest)
    put(shoot, TWIN, NEW, 2)
    capsys.readouterr()
    assert run(shoot) == 1
    out = capsys.readouterr().out
    assert row_count(out, WAITS) == "2"
    assert row_count(out, "of them never recorded by this backup") == "1"
    assert run(shoot, "--changed", "replace") == 0
    assert set_aside(shoot) == {PHOTO: [b"another program's"], TWIN: [b"the twin " * 300]}


# ---- A26 to A30 -----------------------------------------------------------------------------------------
@pytest.mark.parametrize("answer", ["y", "n"])
def test_a26_more_changed_between_dry_run_and_copy(by_menu, answer):
    twin = str(by_menu.src / by_menu.rel / TWIN)
    hook = ("real = menu._changed_step\n"
            "def step(choice, report):\n"
            f"    open({twin!r}, 'wb').write(b'changed meanwhile' * 200)\n"
            "    return real(choice, report)\n"
            "menu._changed_step = step")
    code, screen = talk(by_menu, (CHOOSE, "1"), (USE, "y"), (REPLACE_IT, answer),
                        (COPY_NOW, "y"), (SAVE, "n"), (CHOOSE, "0"), hook=hook)
    assert code == 0
    if answer == "y":
        assert "Backup: done." in screen and at(by_menu, TWIN).read_bytes() == b"changed meanwhile" * 200
    else:
        assert "2 changed photos keep their old version" in screen
        old_kept(by_menu)


def test_a26_a_yes_does_not_cover_what_became_far_too_many(changed, monkeypatch, capsys):
    """The copy step of the menu: --yes --changed replace, and more than the limit now."""
    odd_from(monkeypatch)
    assert run(changed, "--changed", "replace") == 1
    assert "MORE THAN USUAL" in capsys.readouterr().out
    old_kept(changed)


def test_a27_a_yes_needs_more_space_than_there_is(changed, monkeypatch, capsys):
    path = changed.root / "report.json"
    free = 1000                                             # the new photo fits, the changed not
    real = shutil.disk_usage
    monkeypatch.setattr(shutil, "disk_usage", lambda where: real(where)._replace(free=free))
    assert run(changed, "--dry-run", "--space-margin-gb", "0", "--changed-report", str(path)) == 0
    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["fits_with"] is False and report["enter_yes"] is False
    assert report["needed"] == 11 and report["needed_with"] == 11 + len(NEW)
    assert any("NO ROOM" in line for line in report["lines"])
    assert run(changed, "--space-margin-gb", "0", "--changed", "replace") == 2
    assert not at(changed, "NEW.NEF").exists() and at(changed).read_bytes() == OLD


def test_a28_a_yes_with_0_days(by_menu):
    """The old versions are deleted: Enter is no, and the program asks for their number itself."""
    config = read_config(by_menu)
    write_config(by_menu, config["last"], versions_keep_days="0")
    code, screen = talk(by_menu, (CHOOSE, "1"), (USE, "y"), ("[y/N, Enter = no; ", ""),
                        (COPY_NOW, "y"), (SAVE, "n"), (CHOOSE, "0"))
    assert "DELETED (VERSIONS_KEEP_DAYS = 0)" in screen
    old_kept(by_menu)
    code, screen = talk(by_menu, (CHOOSE, "1"), (USE, "y"), (REPLACE_IT, "y"), (COPY_NOW, "y"),
                        ("To go on, type 1", "1"), ("Proceed?", "y"), (SAVE, "n"), (CHOOSE, "0"))
    assert code == 0 and "Backup: done." in screen, screen
    assert at(by_menu).read_bytes() == NEW and set_aside(by_menu) == {}


@pytest.mark.parametrize("fault", ["missing", "damaged"])
def test_a29_the_report_is_missing_or_damaged(by_menu, fault):
    """The menu asks nothing, and the program asks."""
    hook = ("menu._report_option = lambda path: []" if fault == "missing" else
            "real = menu._read_report\n"
            "def damaged(path, *keys):\n"
            "    open(path, 'w').write('{\"tool\": 1')\n"
            "    return real(path, *keys)\n"
            "menu._read_report = damaged")
    code, screen = talk(by_menu, (CHOOSE, "1"), (USE, "y"), (COPY_NOW, "y"),
                        ("Replace it? [Y/n, Enter = yes; list = all names]", "y"), (SAVE, "n"),
                        (CHOOSE, "0"), hook=hook)
    assert code == 0 and "Backup: done." in screen, screen
    replaced(by_menu)


def test_a30_a_big_change_that_is_wanted(tmp_path):
    """A shoot of 501 exported again, that folder alone: the number is typed once."""
    from types import SimpleNamespace
    env = from_the_root(SimpleNamespace(root=tmp_path, src=tmp_path / "SRC", dest=tmp_path / "dest",
                                        rel="2025/day", logs=tmp_path / "logs"))
    names = [f"DSC_{index:04}.NEF" for index in range(501)]
    for name in names:
        put(env, name, b"one")
    write_config(env, session(env), {"night": session(env, kind="backup",
                                                      changed_answer="always")})
    assert talk(env, argv_=("--run-preset", "night"))[0] == 0
    for name in names:
        put(env, name, b"two", 9)
    code, screen = talk(env, argv_=("--run-preset", "night"))
    assert code == 1 and "MORE THAN USUAL: 501 of 501 photos changed." in screen
    code, screen = talk(env, (CHOOSE, "1"), (USE, "y"), ("type 501.", ""), (COPY_NOW, "y"),
                        (SAVE, "n"), (CHOOSE, "0"))
    assert "501 of 501 photos changed (100 %)" in screen
    assert "Nearly all are 9 h 0 min later." in screen
    assert "same size" not in screen        # PB-3b: read, and their bytes are other ones
    assert "Backup: done, but 501 changed photos keep their old version." in screen
    assert at(env, names[0]).read_bytes() == b"one"
    code, screen = talk(env, (CHOOSE, "1"), (USE, "y"), ("type 501.", "yes"), ("type 501.", "501"),
                        (COPY_NOW, "y"), (SAVE, "n"), (CHOOSE, "0"))
    assert code == 0 and "Backup: done." in screen
    assert all(at(env, name).read_bytes() == b"two" for name in names)
    assert len(set_aside(env)) == 501


# ---- options, the manifest, the report --------------------------------------------------------------------
@pytest.mark.parametrize("extra", [("--changed", "keep", "--update-changed"),
                                   ("--verify", "quick", "--changed", "replace"),
                                   ("--changed", "odd")])
def test_options_that_contradict_each_other(shoot, extra):
    assert run(shoot, *extra, yes=False) == 2


def test_the_manifest_has_the_same_answers(changed, monkeypatch, capsys, tmp_path):
    manifest = tmp_path / "manifest.csv"
    modes = os.path.join(os.path.dirname(sb.__file__), "backup_modes.csv")
    source = changed.src / "2025"
    manifest.write_text(f'Folder,Mode,Originals\n"{source}",6,all\n', encoding="utf-8")

    def by_manifest(*extra):
        return mb.main(["--manifest", str(manifest), "--modes", modes, "--dest",
                        str(changed.root / "dest2"), *extra])
    env = from_the_root(changed)
    env.dest = changed.root / "dest2"
    assert by_manifest("--yes") == 0
    newer = NEW + b"!"
    put(env, PHOTO, newer, 6)
    put(env, "NEW2.NEF", b"2")
    assert by_manifest("--yes") == 1 and at(env).read_bytes() == NEW and at(env, "NEW2.NEF").exists()
    assert by_manifest("--yes", "--changed", "keep") == 0 and at(env).read_bytes() == NEW
    path = tmp_path / "report.json"
    assert by_manifest("--dry-run", "--changed-report", str(path)) == 0
    assert json.loads(path.read_text(encoding="utf-8"))["count"] == 1
    odd_from(monkeypatch)
    assert by_manifest("--yes", "--changed", "replace") == 1 and at(env).read_bytes() == NEW
    assert by_manifest("--yes", "--changed", "replace", "--allow-mass-change") == 0
    assert at(env).read_bytes() == newer


def test_the_menu_asks_for_a_manifest_too(shoot):
    env = from_the_root(shoot)
    manifest = env.root / "manifest.csv"
    manifest.write_text(f'Folder,Mode,Originals\n"{env.source}",6,all\n', encoding="utf-8")
    write_config(env, last_manifest=str(manifest), last_manifest_dest=str(env.dest))
    head = [(CHOOSE, "7"), ("Manifest file", ""), ("Backup destination folder", ""),
            ("Choose [2]", ""), ("Also back up Capture One", "n"), ("Changed photos (ask", "")]
    assert talk(env, *head, (COPY_NOW, "y"), (CHOOSE, "0"))[0] == 0
    put(env, PHOTO, NEW, 2)
    put(env, "NEW.NEF", b"a new photo")
    code, screen = talk(env, *head, (REPLACE_IT, "never"), (COPY_NOW, "y"), (CHOOSE, "0"))
    assert "Manifest backup: done, but 1 changed photo keeps its old version." in screen, screen
    config = read_config(env)
    assert config["last_manifest_changed_answer"] == "never"
    assert config["last_manifest_update_changed"] is False
    code, screen = talk(env, *head[:-1], ("Changed photos (ask / always / never) [never]", "always"),
                        (COPY_NOW, "y"), (CHOOSE, "0"))
    assert "Manifest backup: done." in screen, screen
    replaced(env)


def test_the_menu_continues_a_plan_without_a_question(shoot):
    """[7] -> [4]: the saved plan has the answer (0.14.0 asked for it again)."""
    env = from_the_root(shoot)
    manifest = env.root / "manifest.csv"
    manifest.write_text(f'Folder,Mode,Originals\n"{env.source}",6,all\n', encoding="utf-8")
    write_config(env, last_manifest=str(manifest), last_manifest_dest=str(env.dest))
    here = os.path.dirname(sb.__file__)
    code = (f"import sys\nsys.path.insert(0, {here!r})\nimport selective_backup as sb\n"
            f"import manifest_backup as mb\ndef stop(*args):\n    raise KeyboardInterrupt\n"
            f"sb._stage_small_file = stop\n"
            f"sys.exit(mb.main(['--manifest', {str(manifest)!r}, '--dest', {str(env.dest)!r}, "
            f"'--jxlphoto', '', '--yes', '--update-changed']))")
    done = subprocess.run([sys.executable, "-c", code], stdin=subprocess.DEVNULL,
                          capture_output=True, env={**os.environ,
                                                    "PHOTOBACKUP_LOG_DIR": str(env.logs)})
    assert done.returncode == 130, done.stdout.decode("utf-8", "replace")
    _code, screen = talk(env, (CHOOSE, "7"), ("Manifest file", ""),
                         ("Backup destination folder", ""), ("Choose [2]", "4"),
                         ("Proceed?", "y"), (CHOOSE, "0"))
    assert "Continue: done." in screen, screen
    assert at(env).read_bytes() == OLD


def test_the_report_never_replaces_another_file(changed):
    photo = changed.src / changed.rel / TWIN
    before = photo.read_bytes()
    assert run(changed, "--dry-run", "--changed-report", str(photo)) == 0
    assert photo.read_bytes() == before and "was not written" in log(changed)


def test_an_answer_is_not_waited_for_when_nothing_changed_on_a_held_disk(shoot, monkeypatch):
    """The neighbour of A24: another date, and the file is held: said, never asked about."""
    assert run(shoot) == 0
    put(shoot, PHOTO, OLD, 5, shoot.dest)
    nothing_asked(monkeypatch)
    with Held(at(shoot), share=0):
        assert run(shoot, "--changed", "replace") == 1
    assert has_row(shoot) and at(shoot).read_bytes() == OLD
    assert run(shoot) == 0
    assert restore(shoot)[0] == 0 and restored(shoot) == OLD
