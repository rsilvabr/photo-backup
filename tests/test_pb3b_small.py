"""v0.14.1, round PB-3b, the small ones (plan section 10): a junction inside the Capture One
backup, a TMP that is too long, a file that never converts, --move-orphans with a limit, what
jxl-photo said instead of its version."""
import os
import subprocess
import sys

import pytest

import captureone_backup as c1
import photo_backup as menu
import selective_backup as sb

from pb3a_kit import (PHOTO, answering, at, has_row, log, put, restore, run, shoot)  # noqa: F401
from test_pb2a import (PHOTO as TIFF, bk, calls_of, run as run_tiff, write as write_tiff)  # noqa: F401
from test_pb3a_ask import nothing_asked


# ---- R10 ---------------------------------------------------------------------------------------------
def junction(link, target):
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True,
                   stdin=subprocess.DEVNULL, capture_output=True)


@pytest.fixture
def capture(tmp_path, monkeypatch):
    """A made Capture One folder and its backup."""
    local = tmp_path / "AppData Local"
    styles = local / "CaptureOne" / "Styles50"
    styles.mkdir(parents=True)
    (styles / "a [1] 50%.costyle").write_bytes(b"style")
    for name, folder in (("PHOTOBACKUP_C1_LOCALAPPDATA", local),
                         ("PHOTOBACKUP_C1_INSTALL", tmp_path / "none"),
                         ("PHOTOBACKUP_C1_WINDOWS_COLOR", tmp_path / "none")):
        monkeypatch.setenv(name, str(folder))
    monkeypatch.setattr(c1, "_captureone_running", lambda: False)
    return styles, tmp_path / "dest", ["--dest", str(tmp_path / "dest"), "--yes", "--space-margin-gb", "0"]


def test_r10_a_junction_inside_the_capture_one_backup(capture, capsys):
    styles, dest, argv = capture
    assert c1.main(argv) == 0
    inside = next(path for path in dest.rglob("Styles50"))
    for path in inside.iterdir():
        path.unlink()
    inside.rmdir()
    junction(inside, styles)
    capsys.readouterr()
    for extra in ((), ("--dry-run",)):
        assert c1.main(argv + list(extra)) == 2
        assert "holds a link or junction" in capsys.readouterr().err
    assert (styles / "a [1] 50%.costyle").read_bytes() == b"style"
    os.rmdir(inside)
    assert c1.main(argv) == 0 and (inside / "a [1] 50%.costyle").exists()


def test_r10_a_dest_that_is_reached_through_a_junction(capture, tmp_path):
    _styles, dest, argv = capture
    (tmp_path / "real").mkdir()
    junction(dest, tmp_path / "real")
    assert c1.main(argv) == 0 and list((tmp_path / "real").rglob("*.costyle"))


# ---- minor 1 -----------------------------------------------------------------------------------------
@pytest.mark.parametrize("tmp, temp, bad", [(260, None, False), (261, None, True), (None, 261, True),
                                            (10, 300, False), (None, None, False)])
def test_minor1_the_length_of_tmp(monkeypatch, tmp, temp, bad):
    for name, length in (("TMP", tmp), ("TEMP", temp)):
        if length is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, "E:\\" + "t" * (length - 3))
    problem = sb._temp_problem()
    assert (problem is not None) == bad
    assert not bad or ("has 261 characters" in problem and "Set " in problem)


@pytest.mark.parametrize("program", ["photo_backup.py", "captureone_backup.py"])
def test_minor1_it_ends_with_words(tmp_path, program):
    env = {**os.environ, "TMP": str(tmp_path) + "\\" + "t" * (270 - len(str(tmp_path))),
           "PHOTOBACKUP_CONFIG": str(tmp_path / "menu.json"), "PHOTOBACKUP_LOG_DIR": str(tmp_path / "logs")}
    argv = [sys.executable, os.path.join(os.path.dirname(sb.__file__), program)]
    # started with the short one, as a shell that cannot hang itself: the variable is set inside
    code = ("import os, runpy, sys\n"
            f"os.environ['TMP'] = {env['TMP']!r}\nsys.argv = {argv[1:] + ['--dest', str(tmp_path)]!r}"
            f"{'[:1]' if program == 'photo_backup.py' else ''}\n"
            f"runpy.run_path({argv[1]!r}, run_name='__main__')")
    run_ = subprocess.run([sys.executable, "-c", code], stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, encoding="utf-8", timeout=60,
                          env={**env, "TMP": os.environ.get("TMP", str(tmp_path))})
    assert run_.returncode == 2 and "Nothing was started: the TMP variable has " in run_.stderr


def test_minor1_a_conversion_is_refused_a_plain_copy_is_not(bk, shoot, monkeypatch, capsys):
    write_tiff(bk, TIFF, 1)
    with monkeypatch.context() as patch:
        patch.setenv("TMP", "E:\\" + "t" * 300)
        assert run_tiff(bk, "jxl") == 2 and "has 303 characters" in capsys.readouterr().err
        assert run(shoot) == 0
    assert run_tiff(bk, "jxl") == 0


# ---- minor 2 -----------------------------------------------------------------------------------------
def test_minor2_only_the_file_that_never_converts_is_left(bk, monkeypatch, capsys):
    """Two runs with exit 1, then it is given up: nothing else is left to convert, and the sample
    says that jxl-photo works."""
    write_tiff(bk, TIFF, 1)
    monkeypatch.setenv("FAKE_JXLPHOTO_FAIL", "exit")
    monkeypatch.setenv("FAKE_JXLPHOTO_ONLY", TIFF)
    codes = [run_tiff(bk, "jxl") for _run in range(3)]
    assert codes == [1, 1, 0]
    count = len(calls_of(bk, TIFF))
    assert run_tiff(bk, "jxl") == 0 and len(calls_of(bk, TIFF)) == count


def test_minor2_a_broken_jxlphoto_gives_up_nothing(bk, monkeypatch):
    write_tiff(bk, TIFF, 1)
    monkeypatch.setenv("FAKE_JXLPHOTO_FAIL", "exit")
    assert [run_tiff(bk, "jxl") for _run in range(3)] == [1, 1, 1]
    monkeypatch.delenv("FAKE_JXLPHOTO_FAIL")
    assert run_tiff(bk, "jxl") == 0 and calls_of(bk, TIFF)


@pytest.mark.parametrize("kind", ["jpeg", "tiff"])
def test_minor2_the_samples_are_sound(tmp_path, kind):
    pil = pytest.importorskip("PIL.Image")
    with pil.open(sb._sample_file(str(tmp_path), kind)) if kind == "jpeg" else open(
            sb._sample_file(str(tmp_path), kind), "rb") as handle:
        if kind == "jpeg":
            handle.load()
            assert handle.size == (8, 8)
        else:
            assert handle.read(4) == b"II*\0"


# ---- minor 5 -----------------------------------------------------------------------------------------
@pytest.fixture
def many_gone(shoot):
    names = [f"DSC_{index:04}.NEF" for index in range(12)]
    for name in names:
        put(shoot, name, name.encode() * 50)
    assert run(shoot) == 0
    for name in names[:6]:
        os.remove(shoot.src / shoot.rel / name)
    shoot.gone = names[:6]
    return shoot


def orphans(env):
    folder = env.dest / sb.CATALOG_FOLDER / "orphans"
    return len([path for path in folder.rglob("*") if path.is_file()]) if folder.exists() else 0


def test_minor5_unattended_moves_nothing(many_gone, monkeypatch, capsys):
    nothing_asked(monkeypatch)
    put(many_gone, "NEW.NEF", b"new")
    assert run(many_gone, "--move-orphans") == 1
    out = capsys.readouterr().out
    assert "6 of the 15 files of the backup have no source any more" in out and "NOTHING MOVED" in out
    assert orphans(many_gone) == 0 and at(many_gone, "NEW.NEF").exists()
    assert run(many_gone) == 0


@pytest.mark.parametrize("typed, moved", [("6", 6), ("y", 0), ("", 0)])
def test_minor5_a_person_types_the_number(many_gone, monkeypatch, capsys, typed, moved):
    answering(monkeypatch, typed, "y")
    assert run(many_gone, "--move-orphans", yes=False) == 0 and orphans(many_gone) == moved
    if moved:
        capsys.readouterr()
        assert restore(many_gone)[0] == 0
        assert "Not restored: 6 files whose source was gone" in capsys.readouterr().out


@pytest.mark.parametrize("percent, minimum, moved", [(50, 5, 6), (20, 7, 6), (0, 5, 6), (20, 5, 0)])
def test_minor5_the_limit(many_gone, monkeypatch, percent, minimum, moved):
    monkeypatch.setattr(sb, "ORPHANS_MAX_PERCENT", percent)
    monkeypatch.setattr(sb, "ORPHANS_MAX_MIN", minimum)
    assert run(many_gone, "--move-orphans") == int(not moved) and orphans(many_gone) == moved


# ---- what jxl-photo said ----------------------------------------------------------------------------------
def test_a_missing_python_package_is_named(tmp_path, monkeypatch):
    tool = tmp_path / "jxl_photo.py"
    tool.write_text("import a_package_that_is_not_there\n", encoding="utf-8")
    monkeypatch.setattr(sb, "_JXLPHOTO_VERSIONS", {})
    problem = sb._jxlphoto_problem(str(tool))
    assert "did not say its version" in problem
    assert "it said: ModuleNotFoundError: No module named 'a_package_that_is_not_there'" in problem
    assert menu.__version__ == sb.__version__
