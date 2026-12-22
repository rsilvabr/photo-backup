"""v0.14.1, round PB-3a, commit 6: the program's own sentences."""
import hashlib
import os
import re

import pytest

import selective_backup as sb

from pb3a_kit import run, shoot  # noqa: F401

OLD_NOTE = "an earlier text of ours\r\n"


def note(env):
    return env.dest / sb.CATALOG_FOLDER / sb.TOOLS_FOLDER / "HOW TO RESTORE.txt"


@pytest.mark.parametrize("there", ["none", "an earlier one of ours", "somebody's own"])
def test_how_to_restore_is_renewed_only_when_it_is_ours(shoot, monkeypatch, there):
    """It did not say that jxl-photo needs numpy, tifffile, imagecodecs and pillow."""
    monkeypatch.setattr(sb, "KEEP_TOOLS_IN_BACKUP", True)
    monkeypatch.setattr(sb, "_OLD_RESTORE_NOTES", sb._OLD_RESTORE_NOTES | {
        hashlib.sha256(OLD_NOTE.encode()).hexdigest()})
    path = note(shoot)
    if there != "none":
        path.parent.mkdir(parents=True)
        path.write_bytes(OLD_NOTE.encode() + (b"" if "ours" in there else b"my own words"))
    for _again in range(2):
        assert run(shoot) == 0
        text = path.read_bytes().decode("utf-8")
        if there == "somebody's own":
            assert text.endswith("my own words")
        else:
            assert "pip install numpy tifffile imagecodecs pillow" in text and "\r\n" in text
    assert not list(path.parent.glob("*" + sb.TEMP_SUFFIX))


def test_the_texts_v0140_wrote_are_known():
    """The hash is of the file as v0.14.0 wrote it: the text below, with Windows' line ends."""
    text = sb._RESTORE_NOTE.replace(
        "(Python 3.12 with\n  pip install numpy tifffile imagecodecs pillow\n  and libjxl's "
        "cjxl/djxl and ExifTool)", "(Python 3.12, libjxl's\n  cjxl/djxl and ExifTool)").replace(
        "No folder here is ever replaced or deleted: each one is the version that wrote to this\n"
        "backup.\n", "Nothing in this folder is ever replaced or deleted: each folder is the "
        "version that\nwrote to this backup.\n")
    assert hashlib.sha256(text.replace("\n", "\r\n").encode()).hexdigest() in sb._OLD_RESTORE_NOTES


def test_no_script_says_that_nothing_is_ever_deleted():
    """The normal backup deletes a short list (safety.md): the first lines say so."""
    folder = os.path.dirname(sb.__file__)
    for name in ("selective_backup.py", "manifest_backup.py", "photo_backup.py", "mirror_backup.py"):
        with open(os.path.join(folder, name), encoding="utf-8") as handle:
            head = handle.read(3000).split('"""')[1]
        assert not re.search(r"[Nn]othing\s+on\s+the\s+destination\s+is\s+ever\s+deleted", head), name
        assert "nothing deleted but by the mirror" not in " ".join(head.split()), name
