"""mobile_backup.py 0.1.5 (round PB-3b): a new name never replaces a file, its own file is judged
by size and date, exiftool gets its list on its input."""
import base64
import json
import os
import shutil
import subprocess
import sys

import pytest

import mobile_backup as mb
import selective_backup as sb
from conftest import make_tree
from test_sweep3_mobile import (ALBUM, album_dir, last_log, mirror, mobile_log_dir,  # noqa: F401
                                no_dates, run, state_files)

HOUR = 3600 * 10 ** 9
WHEN = 1766000000 * 10 ** 9


@pytest.fixture
def phone(tmp_path, monkeypatch):
    """Two photos in a source folder, not mirrored yet."""
    monkeypatch.setattr(mb, "read_shot_times", no_dates)
    src, dest = tmp_path / "SRC", tmp_path / "phone"
    make_tree(src, {ALBUM + "a [1].jxl": b"photo a", ALBUM + "b.jxl": b"photo b"})
    for name in ("a [1].jxl", "b.jxl"):
        os.utime(src / ALBUM / name, ns=(WHEN, WHEN))
    dest.mkdir()
    return src, dest


def own(dest, src, name):
    return next(path for path in album_dir(dest, src).iterdir() if path.name.endswith(name))


# ---- a file that appears at a new name ------------------------------------------------------------------
def test_a_file_that_appears_at_a_new_name_stays(phone, monkeypatch, tmp_path):
    src, dest = phone
    real = mb.shutil.copyfileobj

    def appears(reader, writer, *args):
        real(reader, writer, *args)
        target = writer.name.replace("\\\\?\\", "")[:-len(mb.TEMP_SUFFIX)]
        if target.endswith("b.jxl") and not os.path.exists(target):
            with open(target, "wb") as handle:
                handle.write(b"somebody's")
    with monkeypatch.context() as patch:
        patch.setattr(mb.shutil, "copyfileobj", appears)
        assert run(src, dest) == 1
    assert own(dest, src, "b.jxl").read_bytes() == b"somebody's"
    assert "a file is in the way" in last_log(tmp_path)
    assert [name for name in mirror(dest) if name.endswith(mb.TEMP_SUFFIX)] == []
    assert run(src, dest) == 1 and own(dest, src, "b.jxl").read_bytes() == b"somebody's"


def test_its_own_old_copy_is_replaced(phone):
    src, dest = phone
    assert run(src, dest) == 0
    (src / ALBUM / "b.jxl").write_bytes(b"photo b, longer")
    assert run(src, dest) == 0 and own(dest, src, "b.jxl").read_bytes() == b"photo b, longer"


# ---- size and date ------------------------------------------------------------------------------------------
def spoil(dest, src, hours=5, data=b"EDITED!"):
    """b.jxl edited in the mirror, the same size."""
    path = own(dest, src, "b.jxl")
    path.write_bytes(data)
    os.utime(path, ns=(WHEN + hours * HOUR, WHEN + hours * HOUR))
    return path


def test_a_file_edited_in_the_mirror_is_not_deleted(phone, tmp_path):
    src, dest = phone
    assert run(src, dest) == 0
    path = spoil(dest, src)
    os.remove(src / ALBUM / "b.jxl")
    run(src, dest)
    assert path.read_bytes() == b"EDITED!"


def test_a_file_edited_in_the_mirror_is_not_replaced(phone):
    src, dest = phone
    assert run(src, dest) == 0
    path = spoil(dest, src)
    (src / ALBUM / "b.jxl").write_bytes(b"photo b, longer")
    assert run(src, dest) == 1 and path.read_bytes() == b"EDITED!"


def test_a_mirror_copied_to_another_card(phone, tmp_path):
    """New dates, the same bytes: still ours, and the dates come back."""
    src, dest = phone
    assert run(src, dest) == 0
    path = spoil(dest, src, data=b"photo b")
    assert run(src, dest) == 0 and os.stat(path).st_mtime_ns == WHEN
    assert "DATE PUT BACK" in last_log(tmp_path)
    os.remove(src / ALBUM / "b.jxl")
    make_tree(src, {ALBUM + f"new{index}.jxl": 9 for index in range(3)})
    assert run(src, dest) == 0 and not path.exists()


@pytest.mark.parametrize("off, ours", [(0, True), (2, True), (3600, True), (3601, True), (3, False),
                                       (7200, False)])
def test_how_far_a_date_may_be_off(tmp_path, off, ours):
    path = tmp_path / "x"
    path.write_bytes(b"1234")
    for sign in (1, -1):
        stamp = WHEN + sign * off * 10 ** 9
        os.utime(path, ns=(stamp, stamp))
        rec = {"size": 4, "mtime_ns": WHEN}
        assert mb._is_ours(str(path), rec, str(path), None) == (ours, False)
    assert mb._is_ours(str(path), {"size": 5, "mtime_ns": WHEN}, "s", None) == (False, False)
    assert mb._is_ours(str(path), {"size": 4}, "s", None) == (False, False)
    assert mb._is_ours(str(tmp_path / "none"), rec, "s", None) == (False, False)


# ---- exiftool -------------------------------------------------------------------------------------------------
JPEG = base64.b64decode(sb._SAMPLE_JPEG)


@pytest.mark.skipif(shutil.which("exiftool") is None, reason="no exiftool")
@pytest.mark.parametrize("console", [True, False])
def test_the_real_exiftool_in_a_japanese_temp_folder(tmp_path, monkeypatch, console):
    temp = tmp_path / "一時 フォルダ"
    temp.mkdir()
    photo = tmp_path / "伊豆沼 [1] 100%.jpg"
    photo.write_bytes(JPEG)
    made = tmp_path / "made.jpg"
    made.write_bytes(JPEG)
    subprocess.run(["exiftool", "-q", "-overwrite_original", "-DateTimeOriginal=2025:01:02 03:04:05",
                    str(made)], check=True, stdin=subprocess.DEVNULL)
    photo.write_bytes(made.read_bytes())
    code = ("import json, sys\n"
            f"sys.path.insert(0, {os.path.dirname(mb.__file__)!r})\nimport mobile_backup as mb\n"
            f"print(json.dumps(mb.read_shot_times([{str(photo)!r}])))")
    done = subprocess.run([sys.executable, "-c", code], stdin=subprocess.DEVNULL, capture_output=True,
                          env={**os.environ, "TMP": str(temp), "TEMP": str(temp),
                               "PYTHONIOENCODING": "utf-8"},
                          creationflags=0 if console else subprocess.CREATE_NO_WINDOW)
    assert json.loads(done.stdout.decode("utf-8"))[str(photo)] == "2025:01:02 03:04:05.000000"
    assert os.listdir(temp) == []


def test_the_state_keeps_what_it_was(phone):
    src, dest = phone
    assert run(src, dest) == 0
    assert all(set(rec) >= {"dest", "size", "mtime_ns"} for rec in state_files(dest).values())
    assert run(src, dest) == 0
