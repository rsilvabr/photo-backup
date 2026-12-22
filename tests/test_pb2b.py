"""Round PB-2b, the last one before v0.14.0 (plan 261222_PB2_plan.md, section 6, and the coder
report's state table of item 2b-4): the originals that come along with a JXL that is not the
whole photo, a restore with a jxl-photo older than the JXL's, the Capture One restore started
from a packaged program, and a row whose file left for good."""
import itertools
import os
import shutil

import pytest

import selective_backup as sb

from conftest import argv_for
from test_v05 import DERIVED, MASTER, jxl as jxl_bytes

HOSTILE = "250118_吾妻山公園_菜の花 [FINAL] 5% off"


# ---- 2b-1: a JXL made from a JPEG or a PNG that leaves part of it out (plan 6.1) ------------------
GAIN_MAP = "jxlphoto-leftout:picture:gain-map"
MOTION = "jxlphoto-leftout:picture:motion-photo"
COMMENT = "jxlphoto-leftout:metadata:comment"
UNKNOWN = "jxlphoto-leftout:xyz:abc"
N = "IMG_0014"


def _select(root, files, *extra, formats="jxl>tif>jpg", raw=True):
    """What a dry run plans of one photo's _EXPORT, and the stats."""
    if root.exists():
        shutil.rmtree(root)
    event = root / "D" / "2026" / HOSTILE
    event.mkdir(parents=True)
    if raw:
        (event / f"{N}.NEF").write_bytes(b"n" * 100)
    for rel, data in files.items():
        path = event / "_EXPORT" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else b"x" * data)
    args = sb._build_parser().parse_args(argv_for(
        root / "D" / "2026", root / "dest", root / "D", "--dry-run", "--export-formats", formats,
        *extra))
    planned = sb.plan(args)
    rels = {item.rel.replace("\\", "/").split("_EXPORT/", 1)[1]
            for item in planned.files if "_EXPORT" in item.rel}
    return rels, planned.stats


def _marked(*marks):
    return jxl_bytes(*MASTER, *marks)


SELECTION = {       # the plan's table 6.1, then its neighbours: (files, what comes)
    "picture + JPEG": ({f"JXL/{N}.jxl": _marked(GAIN_MAP), f"WEB/{N}.jpg": 900},
                       {f"JXL/{N}.jxl", f"WEB/{N}.jpg"}),
    "picture + PNG": ({f"JXL/{N}.jxl": _marked(MOTION), f"PNG/{N}.png": 900},
                      {f"JXL/{N}.jxl", f"PNG/{N}.png"}),
    "picture + TIFF + JPEG": ({f"JXL/{N}.jxl": _marked(GAIN_MAP), f"TIFF16/{N}.tif": 950,
                               f"WEB/{N}.jpg": 900},
                              {f"JXL/{N}.jxl", f"TIFF16/{N}.tif"}),
    "metadata + JPEG": ({f"JXL/{N}.jxl": _marked(COMMENT), f"WEB/{N}.jpg": 900},
                        {f"JXL/{N}.jxl"}),
    "no mark + JPEG": ({f"JXL/{N}.jxl": _marked(), f"WEB/{N}.jpg": 900}, {f"JXL/{N}.jxl"}),
    "a kind not known + JPEG": ({f"JXL/{N}.jxl": _marked(UNKNOWN), f"WEB/{N}.jpg": 900},
                                {f"JXL/{N}.jxl", f"WEB/{N}.jpg"}),
    "metadata and picture": ({f"JXL/{N}.jxl": _marked(COMMENT, GAIN_MAP), f"WEB/{N}.JPEG": 900},
                             {f"JXL/{N}.jxl", f"WEB/{N}.JPEG"}),
    "JPEG and PNG both": ({f"JXL/{N}.jxl": _marked(GAIN_MAP), f"WEB/{N}.jpg": 900,
                           f"WEB/{N}.PNG": 901, f"sRGB/{N}.jpeg": 902},
                          {f"JXL/{N}.jxl", f"WEB/{N}.jpg", f"WEB/{N}.PNG", f"sRGB/{N}.jpeg"}),
    "the second JXL is the marked one": (
        {f"JXL/{N}.jxl": _marked(), f"JXL/{N}_v2.jxl": _marked(GAIN_MAP), f"WEB/{N}.jpg": 900},
        {f"JXL/{N}.jxl", f"JXL/{N}_v2.jxl", f"WEB/{N}.jpg"}),
    "metadata + TIFF + JPEG (rc13's rule)": (
        {f"JXL/{N}.jxl": _marked(COMMENT), f"TIFF16/{N}.tif": 950, f"WEB/{N}.jpg": 900},
        {f"JXL/{N}.jxl", f"TIFF16/{N}.tif"}),
    "a HEIC stays out": ({f"JXL/{N}.jxl": _marked(GAIN_MAP), f"HEIC/{N}.heic": 900},
                         {f"JXL/{N}.jxl"}),
    "marks nobody can read (no box)": ({f"JXL/{N}.jxl": 2000, f"WEB/{N}.jpg": 900},
                                       {f"JXL/{N}.jxl"}),
}


@pytest.mark.parametrize("name", sorted(SELECTION))
@pytest.mark.parametrize("raw", [True, False], ids=["with its RAW", "a scan"])
def test_61_selection(tmp_path, name, raw):
    files, want = SELECTION[name]
    if not raw and f"JXL/{N}_v2.jxl" in files:
        pytest.skip("without an original each name is a photo of its own")
    rels, stats = _select(tmp_path / "s", files, raw=raw)
    assert rels == want
    along = [rel for rel in rels if not rel.endswith(".jxl")]
    assert stats.leftout_tiffs == len(along)
    assert stats.leftout_tiffs_bytes == sum(files[rel] for rel in along)
    assert len(rels) + stats.export_filtered == len(files)              # planned or counted, once


def test_61_two_photos_each_its_own(tmp_path):
    files = {f"JXL/{N}.jxl": _marked(GAIN_MAP), f"WEB/{N}.jpg": 900,
             "JXL/SCAN_0010.jxl": _marked(), "WEB/SCAN_0010.jpg": 901}
    rels, _stats = _select(tmp_path / "s", files)
    assert rels == set(files) - {"WEB/SCAN_0010.jpg"}


def test_61_the_other_selections_are_as_before(tmp_path):
    files = {f"JXL/{N}.jxl": _marked(GAIN_MAP), f"WEB/{N}.jpg": 900, f"PNG/{N}.png": 901}
    assert _select(tmp_path / "s", files, formats="jxl+png")[0] == {f"JXL/{N}.jxl", f"PNG/{N}.png"}
    assert _select(tmp_path / "s", files, formats="all")[0] == set(files)
    assert _select(tmp_path / "s", files, formats="jpg>jxl")[0] == {f"WEB/{N}.jpg"}
    # an excluded folder stays excluded, and a TIFF in it does not count as "the photo's TIFF"
    more = {**files, f"TIFF16/{N}.tif": 950}
    assert _select(tmp_path / "s", more, "--exclude-export-subfolders", "TIFF16")[0] == set(files)


def _rc13_selection(records):
    """_apply_formats of v0.14.0-rc13 for one photo and `jxl>tif>jpg`, written out: the rule the
    new one may only add to."""
    for group in ("jxl", "tif", "jpg"):
        selected = [rel for rel, _marks in records
                    if os.path.splitext(rel)[1] in sb.FORMAT_GROUPS[group]]
        if selected:
            if group == "jxl" and any(marks for _rel, marks in records):
                selected += [rel for rel, _marks in records if rel.endswith(".tif")]
            return set(selected)
    return set()


def test_61_property_the_new_selection_always_holds_rc13s(tmp_path):
    marks = {"none": (), "picture": (GAIN_MAP,), "metadata": (COMMENT,), "unknown": (UNKNOWN,),
             "both": (COMMENT, MOTION)}
    added = 0
    for first, second, tif, jpg, png in itertools.product(
            [None, *marks], [None, "none", "picture"], [False, True], [False, True],
            [False, True]):
        records = []
        if first is not None:
            records.append((f"JXL/{N}.jxl", marks[first]))
        if second is not None:
            records.append((f"JXL/{N}_v2.jxl", marks[second]))
        records += [(rel, ()) for rel, there in ((f"TIFF16/{N}.tif", tif), (f"WEB/{N}.jpg", jpg),
                                                 (f"PNG/{N}.png", png)) if there]
        if not records:
            continue
        files = {rel: _marked(*what) if rel.endswith(".jxl") else 900 for rel, what in records}
        rels, _stats = _select(tmp_path / "s", files)
        old = _rc13_selection(records)
        assert rels >= old, (first, second, tif, jpg, png)
        if rels != old:
            added += 1
            assert not tif and {first, second} & {"picture", "unknown", "both"}
            assert {rel for rel in rels - old} == {
                rel for rel, there in ((f"WEB/{N}.jpg", jpg), (f"PNG/{N}.png", png)) if there}
    assert added


def test_61_a_marked_derivative_alone_brings_the_jpeg(tmp_path):
    files = {f"sRGB/{N}.jxl": jxl_bytes(*DERIVED, GAIN_MAP), f"WEB/{N}.jpg": 900}
    assert _select(tmp_path / "s", files)[0] == set(files)


def test_61_a_real_run_copies_it_and_says_so(tmp_path, capsys):
    event = tmp_path / "D" / "2026" / HOSTILE
    for rel, data in {f"{N}.NEF": b"n" * 100, f"_EXPORT/JXL/{N}.jxl": _marked(GAIN_MAP),
                      f"_EXPORT/WEB/{N}.jpg": b"x" * 900}.items():
        path = event / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    dest = tmp_path / "バックアップ [x] 5%"
    assert sb.main(argv_for(tmp_path / "D" / "2026", dest, tmp_path / "D", "--yes")) == 0
    assert (dest / "2026" / HOSTILE / "_EXPORT" / "WEB" / f"{N}.jpg").read_bytes() == b"x" * 900
    out = capsys.readouterr().out
    assert "+ 1 TIFF, JPEG or PNG copied" in out and "a JXL that leaves part of it out" in out
