"""PB-1 checker: repros of the findings. Copy into the tests folder of a photo-backup
tree (a git archive of dafb64f) and run:
    python -m pytest tests/test_pb1_checker_repro.py -v
Each test FAILS on rc11 (dafb64f) and should pass after the fix."""
import os
import sqlite3

import pytest

import selective_backup as sb

from conftest import argv_for
from test_pb1_jp25 import (LAYERED, LEFTOUT_MASTER, backed, backup, pb, sha, tiff_rel,  # noqa: F401
                           version)
from test_tiff_jxl import under
from test_v05 import MASTER, jxl as jxl_bytes

EVENT = "G/2019/190815_Film_伊豆沼_夏 [FINAL] 50%"


def _plan(tmp_path, files, *extra):
    for rel, data in files.items():
        path = tmp_path / EVENT / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else b"x" * data)
    args = sb._build_parser().parse_args(argv_for(tmp_path / "G" / "2019", tmp_path / "d",
                                                  tmp_path, "--dry-run", *extra))
    planned = sb.plan(args)
    return {os.path.basename(item.src) for item in planned.files}, planned


# B1: an error JXL that is the photo's only export file: the photo is no longer
# "exported", and its RAW is left out of the backup (UNSELECTED = "skip").
# rc10 copied the NEF (and the error JXL).
def test_b1_the_raw_of_a_photo_whose_only_export_is_an_error_jxl_is_copied(tmp_path):
    names, planned = _plan(tmp_path, {
        "DSC_0009.NEF": 100,
        "_EXPORT/16B_JXL/DSC_0009_v1_jxlphoto-error.jxl": 500,
    }, "--export-formats", "jxl>tif>jpg")
    assert "DSC_0009.NEF" in names, (
        f"the photo's RAW is not planned: {sorted(names)}; "
        f"unselected skipped: {planned.stats.unselected_skipped}")


# B2: a master marked `metadata:` (a private tag over 64 MB: an Affinity document;
# DNG private data; content jxl-photo could not check) stands in for its TIFF:
# the TIFF -- and what the JXL left out -- is not in the backup. The conversion keeps
# the same TIFF (the owner's answer (b)).
@pytest.mark.parametrize("mark", ["metadata:tifftag-51169", "metadata:unchecked-content"])
def test_b2_a_master_that_leaves_metadata_of_a_tiff_out_brings_its_tiff(tmp_path, mark):
    names, _planned = _plan(tmp_path, {
        "DSC_0007.NEF": 100,
        "_EXPORT/16B_JXL/DSC_0007_v1.jxl": jxl_bytes(*MASTER, f"jxlphoto-leftout:{mark}"),
        "_EXPORT/TIFF16/DSC_0007_v1.tif": 704,
    }, "--export-formats", "jxl>tif>jpg")
    assert "DSC_0007_v1.tif" in names


# B3: --reconvert-older on a layered TIFF whose flattened JXL an older jxl-photo
# made; the run stops (Ctrl+C, or the old JXL cannot be moved) after the TIFF copy
# is in place and before the old JXL leaves. The next plain run takes the old JXL
# as current and moves the fresh TIFF copy to originals\ ("replaced by its JXL").
@pytest.mark.parametrize("how", ["ctrl_c", "retire_fails"])
def test_b3_an_interrupted_reconvert_never_demotes_the_kept_tiff(pb, monkeypatch, how):
    monkeypatch.setenv("FAKE_JXLPHOTO_NO_LEFTOUT", "1")      # an older jxl-photo: no mark
    version(monkeypatch, "2.31.2")   # older than the fake's 9.9.9, taken by the minimum (rc13)
    assert backup(pb) == 0
    assert tiff_rel(LAYERED) + ".jxl" in backed(pb.dest)
    monkeypatch.delenv("FAKE_JXLPHOTO_NO_LEFTOUT")
    version(monkeypatch, "9.9.9")
    inside = []
    real_keep, real_upsert, real_retire = sb._keep_as_tiff, sb._Catalog.upsert, sb._retire_file

    def keep(*args, **kwargs):
        inside.append(True)
        try:
            return real_keep(*args, **kwargs)
        finally:
            inside.pop()

    def upsert(self, *args, **kwargs):
        result = real_upsert(self, *args, **kwargs)
        # the layered TIFF's own copy (coder's fix pass: `big tag.tif` is kept as TIFF
        # too, and a stop at its copy first left the layered one unconverted -- the
        # state before the run, not a demotion; the order of serve mode varies)
        if inside and how == "ctrl_c" and os.path.basename(args[0].src) == LAYERED:
            raise KeyboardInterrupt
        return result

    def retire(dest, stamp, rel, *args, **kwargs):
        if inside and how == "retire_fails" and rel.casefold().endswith(".jxl"):
            raise PermissionError(13, "in use (test)")
        return real_retire(dest, stamp, rel, *args, **kwargs)
    monkeypatch.setattr(sb, "_keep_as_tiff", keep)
    monkeypatch.setattr(sb._Catalog, "upsert", upsert)
    monkeypatch.setattr(sb, "_retire_file", retire)
    assert backup(pb, "--reconvert-older") in (1, 130)
    monkeypatch.setattr(sb, "_keep_as_tiff", real_keep)
    monkeypatch.setattr(sb._Catalog, "upsert", real_upsert)
    monkeypatch.setattr(sb, "_retire_file", real_retire)
    assert backup(pb) in (0, 1)                               # the next scheduled run
    have = backed(pb.dest)
    assert tiff_rel(LAYERED) in have, (
        f"the layered TIFF left its place: originals {sorted(under(pb.dest, sb.ORIGINALS_FOLDER))}")
    assert sha(pb.dest / tiff_rel(LAYERED)) == sha(pb.src / tiff_rel(LAYERED))
