"""Round PB-2b, the last one before v0.14.0 (plan 261222_PB2_plan.md, section 6, and the coder
report's state table of item 2b-4): the originals that come along with a JXL that is not the
whole photo, a restore with a jxl-photo older than the JXL's, the Capture One restore started
from a packaged program, and a row whose file left for good."""
import ctypes
import itertools
import os
import shutil
import sqlite3
from pathlib import Path

import pytest

import captureone_backup as c1
import selective_backup as sb

from conftest import argv_for, latest_log, snapshot
from test_captureone import ICC, backup as c1_backup, machine, rels  # noqa: F401
from test_captureone import restore as c1_restore
from test_pb1_jp25 import Killed
from test_pb2a import (GROUP2, JPEG, KINDS, PHOTO, SHOOT, bk, damage, execute, got,  # noqa: F401
                       group_rels, jxl_newer, key_of, mirror, plain_newer, rel_of, restore, rows,
                       run, verify, write)
from test_tiff_jxl import FAKE, backed
from test_v05 import DERIVED, MASTER, jxl as jxl_bytes

REAL_PACKAGE_NAME = c1._package_name        # conftest answers "no package" for every test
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
    "marks nobody can read (no box)": ({f"JXL/{N}.jxl": b"\xff\x0a" + b"x" * 1998, f"WEB/{N}.jpg": 900},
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


# ---- 2b-2: a restore never decodes with a jxl-photo older than the one that made the JXL (6.2) -----
def program(folder, number):
    """A fake jxl-photo that says it is `number`, whatever the environment says."""
    folder.mkdir(parents=True, exist_ok=True)
    text = Path(FAKE).read_text(encoding="utf-8")
    line = 'VERSION = os.environ.get("FAKE_JXLPHOTO_VERSION", "9.9.9")'
    assert line in text
    path = folder / "jxl_photo.py"
    path.write_text(text.replace(line, f'VERSION = "{number}"'), encoding="utf-8")
    sb._JXLPHOTO_VERSIONS.clear()
    return str(path)


def kept(bk, number):  # noqa: F811
    """The same, kept in the backup's tools folder."""
    return program(bk.dest / sb.CATALOG_FOLDER / sb.TOOLS_FOLDER / f"jxl-photo {number}", number)


def made_with(bk, name, number):  # noqa: F811
    """The catalog says that jxl-photo made this file's JXL."""
    execute(bk, ("UPDATE converted SET tool=? WHERE source_key=?",
                 (f"jxl-photo {number}" if number else "jxl-photo ?", key_of(name))))


@pytest.fixture
def two_tiffs(bk):  # noqa: F811
    for name in KINDS:
        write(bk, name, 1)
    assert run(bk, "jxl") == 0
    made_with(bk, PHOTO, "2.31.2")
    made_with(bk, GROUP2, "2.31.1")
    made_with(bk, JPEG, "2.31.5")           # never asks for its version: its bytes are proven
    return bk


@pytest.mark.parametrize("own, in_backup, back, line", [
    ("2.31.2", None, {PHOTO, GROUP2, JPEG}, "by jxl-photo 2.31.2, JXLPHOTO:"),
    ("2.32.0", "2.31.2", {PHOTO, GROUP2, JPEG}, "by jxl-photo 2.32.0, JXLPHOTO:"),
    ("2.31.1", "2.31.2", {PHOTO, GROUP2, JPEG},
     "by jxl-photo 2.31.2, kept in the backup, newer than JXLPHOTO's jxl-photo 2.31.1:"),
    ("2.31.2-dev5", "2.31.2", {PHOTO, GROUP2, JPEG}, "by jxl-photo 2.31.2, kept in the backup,"),
    (None, "2.31.2", {PHOTO, GROUP2, JPEG}, "by jxl-photo 2.31.2, kept in the backup:"),
    ("2.31.1", None, {GROUP2, JPEG}, "by jxl-photo 2.31.1, JXLPHOTO:"),
    ("2.31.1", "2.31.0", {GROUP2, JPEG}, "by jxl-photo 2.31.1, JXLPHOTO:"),
    ("2.31.0", "2.31.1", {GROUP2, JPEG}, "by jxl-photo 2.31.1, kept in the backup,"),
    ("2.30.0", None, {JPEG}, "by jxl-photo 2.30.0, JXLPHOTO:"),
    ("2.29.0", "2.31.2", {PHOTO, GROUP2, JPEG}, "by jxl-photo 2.31.2, kept in the backup:"),
    (None, "2.31.1", {GROUP2, JPEG}, "by jxl-photo 2.31.1, kept in the backup:"),
    (None, None, set(), "jxl-photo is needed"),
])
def test_62_which_jxlphoto_decodes(two_tiffs, tmp_path, monkeypatch, capsys, own, in_backup, back,
                                   line):
    bk = two_tiffs  # noqa: F811
    monkeypatch.setattr(sb, "JXLPHOTO", program(tmp_path / "own", own) if own else "")
    if in_backup:
        kept(bk, in_backup)
    sb._JXLPHOTO_VERSIONS.clear()
    before = snapshot(bk.dest)
    capsys.readouterr()
    code, said, detail = restore(bk)
    out = capsys.readouterr().out
    assert snapshot(bk.dest) == before
    assert code == (0 if len(back) == 3 else 1)
    assert line in out
    for name in KINDS:
        if name in back:
            assert got(bk, name) == 1 and said[name][0].startswith("RESTORED"), (name, said)
            continue
        assert got(bk, name) is None and said[name] == ["NEEDS_JXLPHOTO"], (name, said)
        if own or in_backup:                # too old: the version is named
            assert "2.31.2" in detail[name, "NEEDS_JXLPHOTO"] or name == GROUP2
    if back != set(KINDS):
        assert f"NEEDS_JXLPHOTO: {3 - len(back)} TIFF" in out
        assert "--convert-back none, which needs no jxl-photo" in out
        if own or in_backup:
            assert "jxl-photo 2.31.2 or newer" in out


def test_62_the_newest_kept_one_is_the_release_not_its_test_version(two_tiffs, monkeypatch, capsys):
    bk = two_tiffs  # noqa: F811
    monkeypatch.setattr(sb, "JXLPHOTO", "")
    for number in ("2.31.2-dev5", "2.31.2", "2.31.2-rc1", "2.9.9"):
        kept(bk, number)
    assert restore(bk)[0] == 0
    assert "by jxl-photo 2.31.2, kept in the backup:" in capsys.readouterr().out


def test_62_a_tool_without_a_version_asks_for_nothing(two_tiffs, tmp_path, monkeypatch):
    bk = two_tiffs  # noqa: F811
    for name in (PHOTO, GROUP2):
        made_with(bk, name, None)
    monkeypatch.setattr(sb, "JXLPHOTO", program(tmp_path / "own", "2.30.0"))
    kept(bk, "2.31.2")
    code, said, _detail = restore(bk)
    assert code == 0 and got(bk, PHOTO) == got(bk, GROUP2) == 1
    assert "by jxl-photo 2.30.0, JXLPHOTO" in latest_log(bk.logs)


def test_62_only_what_is_decoded_now_counts(two_tiffs, tmp_path, monkeypatch):
    """--only another file, or a target that is there: no newer jxl-photo is asked for."""
    bk = two_tiffs  # noqa: F811
    monkeypatch.setattr(sb, "JXLPHOTO", program(tmp_path / "own", "2.31.1"))
    kept(bk, "2.31.2")
    assert restore(bk, "--only", rel_of(GROUP2))[0] == 0
    assert "by jxl-photo 2.31.1, JXLPHOTO" in latest_log(bk.logs)
    assert restore(bk, "--only", rel_of(PHOTO))[0] == 0
    assert "by jxl-photo 2.31.2, kept in the backup" in latest_log(bk.logs)
    code, said, _detail = restore(bk, keep=True)        # PHOTO is there already
    assert code == 0 and said[PHOTO] == ["ALREADY_THERE"]
    assert "by jxl-photo 2.31.1, JXLPHOTO" in latest_log(bk.logs)


def test_62_convert_back_none_needs_none(two_tiffs, monkeypatch, tmp_path):
    bk = two_tiffs  # noqa: F811
    monkeypatch.setattr(sb, "JXLPHOTO", program(tmp_path / "own", "2.30.0"))
    code, said, _detail = restore(bk, "--convert-back", "none")
    assert code == 0 and "NEEDS_JXLPHOTO" not in str(said)
    assert said[PHOTO + ".jxl"] == ["RESTORED_AS_JXL"]


def test_62_a_dry_run_says_it(two_tiffs, monkeypatch, tmp_path, capsys):
    bk = two_tiffs  # noqa: F811
    monkeypatch.setattr(sb, "JXLPHOTO", program(tmp_path / "own", "2.31.1"))
    code, said, _detail = restore(bk, "--dry-run")
    assert code == 1 and said[PHOTO] == ["NEEDS_JXLPHOTO"] and said[GROUP2] == ["RESTORE"]
    kept(bk, "2.31.2")
    assert restore(bk, "--dry-run")[0] == 0


def test_62_the_jxl_that_is_not_needed_asks_for_nothing(bk, monkeypatch, tmp_path):  # noqa: F811
    """A second choice (its plain copy comes back) does not decide which jxl-photo runs."""
    write(bk, GROUP2, 1)
    plain_newer(bk)
    made_with(bk, PHOTO, "2.31.2")
    write(bk, PHOTO, 2)
    execute(bk, ("UPDATE converted SET tool='jxl-photo 2.31.1' WHERE source_key=?",
                 (key_of(GROUP2),)))
    monkeypatch.setattr(sb, "JXLPHOTO", program(tmp_path / "own", "2.31.1"))
    kept(bk, "2.31.2")
    code, said, _detail = restore(bk)
    assert code == 1 and got(bk, PHOTO) == 2 and said[PHOTO + ".jxl"] == ["OTHER_VERSION"]
    assert "kept in the backup, newer" not in latest_log(bk.logs)
    # ... but when that copy is damaged, the JXL is decoded by one that is new enough
    damage(bk, rel_of(PHOTO), "corrupt")
    code, said, _detail = restore(bk)
    assert code == 1 and got(bk, PHOTO) == 1
    assert sorted(said[PHOTO]) == ["CORRUPT_IN_BACKUP", "RESTORED_FROM_JXL"]
    shutil.rmtree(bk.dest / sb.CATALOG_FOLDER / sb.TOOLS_FOLDER)
    code, said, detail = restore(bk)
    assert code == 1 and got(bk, PHOTO) is None
    assert sorted(said[PHOTO]) == ["CORRUPT_IN_BACKUP", "NEEDS_JXLPHOTO"]
    assert "2.31.2" in detail[PHOTO, "NEEDS_JXLPHOTO"]


def test_62_a_kept_original_that_is_no_proof(bk, monkeypatch, tmp_path):  # noqa: F811
    """Its JXL is decoded after all: by a jxl-photo that is new enough, or not at all."""
    write(bk, PHOTO, 1)
    assert run(bk, "copy") == 0
    assert run(bk, "jxl") == 0
    made_with(bk, PHOTO, "2.31.2")
    monkeypatch.setattr(sb, "JXLPHOTO", program(tmp_path / "own", "2.31.1"))
    assert restore(bk)[1][PHOTO] == ["RESTORED_ORIGINAL"]           # nothing is decoded
    stored = next(path for path in (bk.dest / sb.CATALOG_FOLDER / sb.ORIGINALS_FOLDER).rglob("*")
                  if path.name == PHOTO)
    data = stored.read_bytes()
    stamp = stored.stat().st_mtime_ns
    stored.write_bytes(b"x" + data[1:])
    os.utime(stored, ns=(stamp, stamp))
    code, said, detail = restore(bk)
    assert code == 1 and got(bk, PHOTO) is None and said[PHOTO] == ["NEEDS_JXLPHOTO"]
    assert "2.31.2" in detail[PHOTO, "NEEDS_JXLPHOTO"]
    kept(bk, "2.31.2")
    code, said, _detail = restore(bk)
    assert code == 0 and got(bk, PHOTO) == 1 and said[PHOTO] == ["RESTORED_FROM_JXL"]


def test_62_the_newer_version_needs_a_newer_jxlphoto(bk, monkeypatch, tmp_path):  # noqa: F811
    """Two versions, the newer one a JXL no jxl-photo here decodes: as in table 3.1, R6, the
    older one comes back, both are named, exit 1."""
    jxl_newer(bk, monkeypatch)
    made_with(bk, PHOTO, "2.31.2")
    monkeypatch.setattr(sb, "JXLPHOTO", program(tmp_path / "own", "2.31.1"))
    code, said, detail = restore(bk)
    assert code == 1 and got(bk, PHOTO) == 1
    assert sorted(said[PHOTO]) == ["NEEDS_JXLPHOTO", "RESTORED"]
    assert "AN OLDER VERSION of the file" in detail[PHOTO, "RESTORED"]
    kept(bk, "2.31.2")
    code, said, _detail = restore(bk)
    assert code == 1 and got(bk, PHOTO) == 2 and said[PHOTO].count("RESTORED_FROM_JXL") == 1


def test_62_serve_mode_too(two_tiffs, monkeypatch, tmp_path):
    bk = two_tiffs  # noqa: F811
    monkeypatch.setattr(sb, "JXLPHOTO_SERVE", True)
    monkeypatch.setattr(sb, "JXLPHOTO", program(tmp_path / "own", "2.31.1"))
    kept(bk, "2.31.2")
    assert restore(bk)[0] == 0
    assert [got(bk, name) for name in KINDS] == [1, 1, 1]


# ---- 2b-3: a Capture One restore started from a packaged program (6.3) ----------------------------
PACKAGE = "PythonSoftwareFoundation.Python.3.12_3.12.2800.0_x64__qbz5n2kfra8p0"


@pytest.fixture
def packaged(machine, monkeypatch):  # noqa: F811
    """A backup, a place to restore into that lost a file, and a process in a package."""
    assert c1_backup(machine) == 0
    (machine["user"] / "Color Profiles" / ICC).unlink()
    monkeypatch.setattr(c1, "_package_name", lambda: PACKAGE)
    return machine


def _store(machine, name, package="Claude_1.0.0.0_x64__pzs8sxrjxfjjc"):  # noqa: F811
    folder = machine["appdata"] / "Packages" / package / "LocalCache" / "Local" / name
    folder.mkdir(parents=True)
    return folder


@pytest.mark.parametrize("extra", [(), ("--force",), ("--force", "--force-installed"),
                                   ("--also", "Preferences")])
def test_63_a_restore_inside_a_package_is_refused(packaged, capsys, extra):
    before = snapshot(packaged["root"])
    capsys.readouterr()
    assert c1_restore(packaged, *extra) == 2
    assert snapshot(packaged["root"]) == before
    said = capsys.readouterr().err
    assert PACKAGE in said and "normal terminal" in said and "Nothing changed" in said
    assert str(packaged["backup"] / c1.RESTORE_SCRIPT) in said


def test_63_the_undo_inside_a_package_is_refused(machine, monkeypatch, capsys):  # noqa: F811
    assert c1_backup(machine) == 0
    (machine["user"] / "Color Profiles" / ICC).write_bytes(b"other")
    assert c1_restore(machine, "--force") == 0
    monkeypatch.setattr(c1, "_package_name", lambda: PACKAGE)
    before = snapshot(machine["root"])
    capsys.readouterr()
    assert c1.main(["--revert-last", "--yes"]) == 2
    assert snapshot(machine["root"]) == before
    assert PACKAGE in capsys.readouterr().err
    assert c1.main(["--revert-last", "--dry-run"]) == 0
    monkeypatch.setattr(c1, "_package_name", lambda: None)
    assert c1.main(["--revert-last", "--yes"]) == 0
    assert (machine["user"] / "Color Profiles" / ICC).read_bytes() == b"other"


def test_63_to_a_folder_and_a_dry_run_still_work_there(packaged):
    out = packaged["dest"].parent / "out [1] 50%"
    _store(packaged, "CaptureOne")
    assert c1_restore(packaged, "--to", str(out)) == 0      # not a real place: nothing to warn of
    assert f"UserData/Color Profiles/{ICC}" in rels(out)
    assert c1_restore(packaged, "--dry-run") == 0
    assert c1_backup(packaged) == 0
    assert c1.main(["--verify", str(packaged["dest"])]) == 0


@pytest.mark.parametrize("name", ["CaptureOne", "Capture_One"])
@pytest.mark.parametrize("extra", [(), ("--force",)])
def test_63_a_private_copy_is_named_after_a_restore(packaged, monkeypatch, capsys, name, extra):
    monkeypatch.setattr(c1, "_package_name", lambda: None)
    store = _store(packaged, name)
    (store / "Styles50").mkdir()
    capsys.readouterr()
    assert c1_restore(packaged, *extra) == 1
    out = capsys.readouterr().out
    assert "WARNING" in out and str(store) in out
    assert (packaged["user"] / "Color Profiles" / ICC).stat().st_size == 500    # it is restored
    assert (store / "Styles50").is_dir()                                        # only looked at
    # again, with nothing left to restore: still said
    assert c1_restore(packaged, *extra) == 1
    shutil.rmtree(store)
    assert c1_restore(packaged, *extra) == 0


def test_63_a_private_copy_is_named_after_an_undo(machine, capsys):  # noqa: F811
    assert c1_backup(machine) == 0
    (machine["user"] / "Color Profiles" / ICC).write_bytes(b"other")
    assert c1_restore(machine, "--force") == 0
    store = _store(machine, "CaptureOne")
    capsys.readouterr()
    assert c1.main(["--revert-last", "--yes"]) == 1
    assert str(store) in capsys.readouterr().out
    assert (machine["user"] / "Color Profiles" / ICC).read_bytes() == b"other"


def test_63_other_packages_and_files_are_not_a_private_copy(machine):  # noqa: F811
    assert c1_backup(machine) == 0
    _store(machine, "CaptureOne Helper")
    (_store(machine, "x", "Other_1").parent / "CaptureOne").write_bytes(b"a file")
    (machine["appdata"] / "Packages" / "a file").write_bytes(b"x")
    assert c1_restore(machine) == 0


def test_63_what_windows_answers(monkeypatch):
    def windows(first, second=0):
        def ask(length, name):
            if name is None:
                length._obj.value = len(PACKAGE) + 1 if first == 122 else 0
                return first
            if second == 0:
                name.value = PACKAGE
            return second
        kernel32 = type("K", (), {"GetCurrentPackageFullName": staticmethod(ask)})
        monkeypatch.setattr(ctypes, "windll", type("W", (), {"kernel32": kernel32}))
        return REAL_PACKAGE_NAME()
    if os.name != "nt":
        pytest.skip("Windows only")
    assert windows(15700) is None               # APPMODEL_ERROR_NO_PACKAGE
    assert windows(122) == PACKAGE
    assert windows(122, second=87) is None and windows(5) is None
    monkeypatch.setattr(ctypes, "windll", type("W", (), {"kernel32": object()}))
    assert REAL_PACKAGE_NAME() is None          # a Windows without packages
    monkeypatch.undo()
    assert REAL_PACKAGE_NAME() is None or isinstance(REAL_PACKAGE_NAME(), str)


# ---- 2b-4: a row whose file left for good (the state table of the coder's report, S1-S22) ----------
def left(bk, monkeypatch, name=JPEG, where="after", version=1):  # noqa: F811
    """A plain copy becoming JXL, stopped hard once the copy has left (`before`: when it is
    about to) and before the catalog is written: its row has no file, the JXL no rows."""
    write(bk, name, version)
    assert run(bk, "copy") == 0
    assert rows(bk)[rel_of(name)][2]
    real = sb._retire_replaced
    done = []

    def retire(status, *args, **kwargs):
        if os.path.basename(status.planned.src) != name:
            return real(status, *args, **kwargs)
        if where == "after":
            real(status, *args, **kwargs)
        done.append(True)
        patch.setattr(sb._Catalog, "commit", lambda self: None)
        raise Killed()
    with monkeypatch.context() as patch:
        patch.setattr(sb, "_retire_replaced", retire)
        with pytest.raises(Killed):
            run(bk, "jxl")
    assert done
    sb._STOPPING.clear()
    assert (rel_of(name) in backed(bk.dest)) == (where == "before")
    assert rel_of(name) in rows(bk) and not group_rels(bk, name)


def rc14_run(bk, monkeypatch, how="jxl", *extra):  # noqa: F811
    """A run that clears no row, as rc13 and rc14: the JXL is there and the row stays."""
    with monkeypatch.context() as patch:
        patch.setattr(sb, "_clear_left_rows", lambda *_args, **_kwargs: [])
        code = run(bk, how, *extra)
    assert rel_of(JPEG) in rows(bk) or rel_of(PHOTO) in rows(bk) or rel_of(GROUP2) in rows(bk)
    return code


def clean(bk, name, version=1):  # noqa: F811
    """No row of the copy, and a restore and both verifies end with exit 0."""
    assert rel_of(name) not in rows(bk)
    code, said, _detail = restore(bk)
    assert code == 0 and got(bk, name) == version, said
    assert name + ".jxl" not in said and "MISSING" not in str(said)
    assert verify(bk) == 0 and verify(bk, kind="quick") == 0


def named(bk, name):  # noqa: F811
    """The row stays, and the restore names it as before (exit 1)."""
    assert rel_of(name) in rows(bk) and rel_of(name) not in backed(bk.dest)
    assert "ROW CLEARED" not in latest_log(bk.logs)
    code, said, _detail = restore(bk)
    assert code == 1 and {"MISSING_IN_BACKUP", "OTHER_VERSION"} & set(sum(said.values(), [])), said
    assert verify(bk) == 1


@pytest.mark.parametrize("name", KINDS)
def test_s1_one_plain_run_after_the_stop(bk, monkeypatch, capsys, name):  # noqa: F811
    left(bk, monkeypatch, name)
    capsys.readouterr()
    assert run(bk, "jxl") == 0
    assert "Catalog: 1 row of copies that left in a stopped run cleared" in capsys.readouterr().out
    assert "ROW CLEARED" in latest_log(bk.logs)
    clean(bk, name)
    before, tree = rows(bk), snapshot(bk.dest / "2019")
    assert run(bk, "jxl") == 0                          # nothing more to do or to say
    assert "ROW CLEARED" not in latest_log(bk.logs) and rows(bk) == before
    assert snapshot(bk.dest / "2019") == tree


def test_s1_many_at_once(bk, monkeypatch):  # noqa: F811
    names = [f"m{index:02} [1] 50%.jpg" for index in range(12)]
    for index, name in enumerate(names):
        (bk.src / SHOOT / name).write_bytes(b"\xff\xd8 jpeg %d" % index * 9)
    monkeypatch.setattr(sb, "CONVERT_COMMIT_S", 3600)
    left(bk, monkeypatch)
    assert run(bk, "jxl") == 0
    assert not {rel_of(name) for name in names} & set(rows(bk))
    clean(bk, JPEG)


@pytest.mark.parametrize("name", KINDS)
def test_s2_a_row_an_older_version_left(bk, monkeypatch, name):  # noqa: F811
    left(bk, monkeypatch, name)
    assert rc14_run(bk, monkeypatch) == 0
    named(bk, name)
    assert run(bk, "jxl") == 0
    assert "ROW CLEARED" in latest_log(bk.logs)
    clean(bk, name)


@pytest.mark.parametrize("name", KINDS)
def test_s3_the_source_changed_and_waits(bk, monkeypatch, name):  # noqa: F811
    left(bk, monkeypatch, name)
    assert rc14_run(bk, monkeypatch) == 0
    write(bk, name, 2)
    assert run(bk, "jxl") == 1
    assert "SKIP CHANGED" in latest_log(bk.logs)
    assert rel_of(name) not in rows(bk)
    code, _said, _detail = restore(bk)
    assert code == 0 and got(bk, name) == 1             # the version the backup holds


@pytest.mark.parametrize("name", KINDS)
def test_s4_the_source_changed_and_the_run_updates_it(bk, monkeypatch, name):  # noqa: F811
    left(bk, monkeypatch, name)
    assert rc14_run(bk, monkeypatch) == 0
    write(bk, name, 2)
    assert run(bk, "jxl", "--update-changed") == 0
    clean(bk, name, 2)


@pytest.mark.parametrize("name", KINDS)
def test_s5_the_source_changed_before_the_next_run(bk, monkeypatch, name):  # noqa: F811
    """No recorded JXL holds the row's bytes. Since v0.14.1 a TIFF's row goes, with the TIFF itself
    in originals\\ as the proof. The JPEG copy was deleted when its JXL gave its bytes back, and only that
    JXL is in versions\\: its row stays, and the restore names it."""
    left(bk, monkeypatch, name)
    write(bk, name, 2)
    if name != JPEG:
        assert run(bk, "jxl") == 0
        clean(bk, name, 2)
        return
    for _again in range(2):
        assert run(bk, "jxl") == 0
        assert "are not among the old copies the backup keeps" in latest_log(bk.logs)     # ROW KEPT: why
        named(bk, name)
        assert got(bk, name) == 2


def test_s6_the_source_is_gone(bk, monkeypatch):  # noqa: F811
    left(bk, monkeypatch)
    assert rc14_run(bk, monkeypatch) == 0
    (bk.src / rel_of(JPEG)).unlink()
    assert run(bk, "jxl") == 0
    assert rel_of(JPEG) in rows(bk) and "ROW CLEARED" not in latest_log(bk.logs)


def test_s6_the_file_is_not_planned(bk, monkeypatch):  # noqa: F811
    left(bk, monkeypatch)
    assert rc14_run(bk, monkeypatch) == 0
    before = rows(bk)
    assert sb.main(argv_for(bk.src / "2019", bk.dest, bk.src, "--yes", "--jpeg", "jxl",
                            "--unexported", "skip")) == 0
    assert rows(bk) == before


@pytest.mark.parametrize("held", ["the row's bytes", "other bytes"])
def test_s7_the_file_is_there(bk, monkeypatch, held):  # noqa: F811
    left(bk, monkeypatch)
    assert rc14_run(bk, monkeypatch) == 0
    path = bk.dest / rel_of(JPEG)
    path.write_bytes((bk.src / rel_of(JPEG)).read_bytes() if held != "other bytes" else b"other")
    assert run(bk, "jxl") == 0
    assert "ROW CLEARED" not in latest_log(bk.logs)
    assert (rel_of(JPEG) in rows(bk)) and path.exists()


@pytest.mark.parametrize("where", ["the file is denied", "the folder is denied",
                                   "the folder still lists it", "the folder does not answer"])
@pytest.mark.parametrize("first", [True, False], ids=["before the copy", "after the copy"])
def test_s8_not_known_is_never_absent(bk, monkeypatch, where, first):  # noqa: F811
    left(bk, monkeypatch)
    if first:
        assert rc14_run(bk, monkeypatch) == 0
    path = str(bk.dest / rel_of(JPEG))
    real_absent, real_lstat, real_scandir = sb._proven_absent, os.lstat, os.scandir

    def same(asked, wanted):
        return os.path.normcase(str(asked).replace("\\\\?\\", "")) == os.path.normcase(wanted)

    def lstat(asked, *args, **kwargs):
        if same(asked, path) and where == "the file is denied":
            raise PermissionError(13, "access is denied (test)")
        return real_lstat(asked, *args, **kwargs)

    class Listing(list):
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    def scandir(asked="."):
        if same(asked, os.path.dirname(path)):
            if where == "the folder is denied":
                raise PermissionError(5, "access is denied (test)")
            if where == "the folder does not answer":
                raise FileNotFoundError(2, "the network path was not found (test)")
            if where == "the folder still lists it":        # a delete another program holds back
                with real_scandir(asked) as entries:
                    fake = type("Entry", (), {"name": JPEG.upper()})()
                    return Listing([*entries, fake])
        return real_scandir(asked)
    asked = []

    def absent(target, listings):
        asked.append(target)
        with monkeypatch.context() as patch:
            patch.setattr(os, "lstat", lstat)
            patch.setattr(os, "scandir", scandir)
            return real_absent(target, listings)
    with monkeypatch.context() as patch:
        patch.setattr(sb, "_proven_absent", absent)
        assert run(bk, "jxl") == 0
    assert len(asked) == 2                                  # both looks
    named(bk, JPEG)
    assert run(bk, "jxl") == 0                              # it answers again
    clean(bk, JPEG)


@pytest.mark.parametrize("how", ["missing", "corrupt", "no answer", "locked", "no row"])
@pytest.mark.parametrize("page", [0, 1])
def test_s9_the_group_is_not_whole(bk, monkeypatch, how, page):  # noqa: F811
    """What proves nothing at the moment it is asked. (A page that is gone or damaged is made
    again by the run itself; here the look comes right after it went.)"""
    left(bk, monkeypatch, GROUP2)
    assert rc14_run(bk, monkeypatch) == 0
    rel = group_rels(bk, GROUP2)[page]
    real, real_sha = sb._clear_left_rows, sb._sha256_file

    def sha(path, *args, **kwargs):
        if os.path.basename(str(path)) == os.path.basename(rel):
            raise PermissionError(13, "in use (test)")
        return real_sha(path, *args, **kwargs)

    looks = []

    def clear(*args, **kwargs):
        looks.append(True)
        with monkeypatch.context() as patch:
            if how in ("missing", "corrupt", "no row") and len(looks) == 2:
                pass                                    # done before the first look
            elif how == "locked":
                patch.setattr(sb, "_sha256_file", sha)
            elif how == "no answer":
                away = bk.dest / (rel + ".away")
                (bk.dest / rel).rename(away)
                try:
                    return real(*args, **kwargs)
                finally:
                    away.rename(bk.dest / rel)
            elif how == "no row":
                catalog = args[3]
                catalog.conn.execute("DELETE FROM files WHERE key=?",
                                     (rel.replace("/", "\\").casefold(),))
            else:
                damage(bk, rel, how)
            return real(*args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(sb, "_clear_left_rows", clear)
        run(bk, "jxl")
    assert len(looks) == 2 and rel_of(GROUP2) in rows(bk)
    assert "ROW CLEARED" not in latest_log(bk.logs) and "ROW KEPT" in latest_log(bk.logs)
    for _again in range(3):         # damage with its size and date kept: only its bytes tell
        assert run(bk, "jxl") == 0
    if how == "corrupt":
        named(bk, GROUP2)           # until a full verify finds it and it is made again (G7)
        (bk.dest / rel).unlink()
        assert run(bk, "jxl") == 0
    clean(bk, GROUP2)


@pytest.mark.parametrize("name", KINDS)
def test_s10_other_bytes(bk, monkeypatch, name):  # noqa: F811
    left(bk, monkeypatch, name)
    execute(bk, ("UPDATE files SET sha256=? WHERE key=?", ("0" * 64, key_of(name))))
    assert run(bk, "jxl") == 0
    named(bk, name)


def test_s11_a_row_without_a_hash_stays(bk, monkeypatch):  # noqa: F811
    left(bk, monkeypatch)
    execute(bk, ("UPDATE files SET sha256=NULL WHERE key=?", (key_of(JPEG),)))
    assert run(bk, "jxl") == 0
    named(bk, JPEG)
    # the way out: its plain copy once more, then JXL again
    assert run(bk, "copy") == 0
    assert run(bk, "jxl") == 0
    clean(bk, JPEG)


@pytest.mark.parametrize("tool, name, cleared", [
    ("2.31.1", PHOTO, False), (None, PHOTO, False), ("2.31.2-dev1", GROUP2, False),
    ("2.31.2-dev2", PHOTO, True), ("2.31.1", JPEG, True)])
def test_s12_a_jxl_that_could_not_say_what_it_leaves_out(bk, monkeypatch, tool, name,  # noqa: F811
                                                         cleared):
    left(bk, monkeypatch, name)
    assert rc14_run(bk, monkeypatch) == 0
    made_with(bk, name, tool)
    assert run(bk, "jxl") == 0
    assert (rel_of(name) not in rows(bk)) == cleared
    if not cleared:
        named(bk, name)
        assert run(bk, "jxl", "--reconvert-older") == 0
    clean(bk, name)


@pytest.mark.parametrize("reason", [sb._KEPT_AS_TIFF_REASON, sb._LEFT_OUT_REASON])
def test_s13_a_file_kept_as_it_is(bk, monkeypatch, reason):  # noqa: F811
    """JP-25, JP-26: the TIFF itself is the backup, an old JXL of it is not the whole photo."""
    left(bk, monkeypatch, PHOTO)
    assert rc14_run(bk, monkeypatch) == 0
    stat = os.stat(bk.src / rel_of(PHOTO))
    rel = rel_of(PHOTO).replace("/", "\\")
    execute(bk, ("INSERT INTO not_converted(key, rel, size, mtime_ns, tool, settings, reason, "
                 "failures, last_at) VALUES(?, ?, ?, ?, 'jxl-photo 9.9.9', ?, ?, 1, 'x')",
                 (rel.casefold(), rel, stat.st_size, stat.st_mtime_ns,
                  sb._profile_settings("jxl"), reason + "photoshop-layers")))
    assert run(bk, "jxl", "--no-convert") == 0
    named(bk, PHOTO)


@pytest.mark.parametrize("how", ["no convert", "it fails", "copy now"])
@pytest.mark.parametrize("rc14", [False, True])
def test_s14_s15_the_file_itself_is_copied_again(bk, monkeypatch, how, rc14):  # noqa: F811
    left(bk, monkeypatch)
    if rc14 and how != "copy now":
        pytest.skip("its JXL is there: nothing is copied")
    if rc14:
        assert rc14_run(bk, monkeypatch) == 0
    if how == "it fails":
        monkeypatch.setenv("FAKE_JXLPHOTO_FAIL", "exit")
    code = run(bk, "copy" if how == "copy now" else "jxl",
               *(["--no-convert"] if how == "no convert" else []))
    assert code == (1 if how == "it fails" else 0)
    assert "ROW CLEARED" not in latest_log(bk.logs)
    assert rows(bk)[rel_of(JPEG)][2] and rel_of(JPEG) in backed(bk.dest)
    code, said, _detail = restore(bk)
    assert code == 0 and got(bk, JPEG) == 1, said


@pytest.mark.parametrize("name", KINDS)
def test_s16_stopped_before_the_copy_leaves(bk, monkeypatch, name):  # noqa: F811
    left(bk, monkeypatch, name, where="before")
    assert run(bk, "jxl") == 0
    assert "ROW CLEARED" not in latest_log(bk.logs)
    clean(bk, name)


@pytest.mark.parametrize("name", KINDS)
def test_s18_a_resume(bk, monkeypatch, name):  # noqa: F811
    left(bk, monkeypatch, name)
    assert run(bk, "jxl", "--resume") == 0
    assert "ROW CLEARED" in latest_log(bk.logs)
    clean(bk, name)


@pytest.mark.parametrize("rc14", [False, True])
@pytest.mark.parametrize("name", KINDS)
def test_s19_the_mirror(bk, monkeypatch, capsys, name, rc14):  # noqa: F811
    left(bk, monkeypatch, name)
    if rc14:
        assert rc14_run(bk, monkeypatch) == 0
    assert mirror(bk) == 0, capsys.readouterr().out
    clean(bk, name)


@pytest.mark.parametrize("rc14", [False, True])
def test_s20_what_only_reads_writes_nothing(bk, monkeypatch, rc14):  # noqa: F811
    left(bk, monkeypatch)
    if rc14:
        assert rc14_run(bk, monkeypatch) == 0
    held = rows(bk)
    tree = {rel: what for rel, what in snapshot(bk.dest).items() if "catalog" not in rel}
    assert run(bk, "jxl", "--dry-run") == 0
    assert verify(bk) == 1
    assert restore(bk)[0] == 1
    assert restore(bk, "--dry-run")[0] == 1
    assert rows(bk) == held
    assert {rel: what for rel, what in snapshot(bk.dest).items() if "catalog" not in rel} == tree


@pytest.mark.parametrize("look", [0, 1])
def test_s21_ctrl_c_while_it_looks(bk, monkeypatch, look):  # noqa: F811
    left(bk, monkeypatch)
    real, asked = sb._clear_left_rows, []

    def clear(*args, **kwargs):
        asked.append(True)
        if len(asked) == look + 1:
            raise KeyboardInterrupt
        return real(*args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(sb, "_clear_left_rows", clear)
        assert run(bk, "jxl") == 130
    assert rel_of(JPEG) in rows(bk)
    assert run(bk, "jxl") == 0
    clean(bk, JPEG)


def test_s21_a_catalog_that_cannot_be_written(bk, monkeypatch):  # noqa: F811
    left(bk, monkeypatch)
    assert rc14_run(bk, monkeypatch) == 0
    held = rows(bk)

    def locked(self, key):
        raise sqlite3.OperationalError("database is locked (test)")
    with monkeypatch.context() as patch:
        patch.setattr(sb._Catalog, "delete", locked)
        assert run(bk, "jxl") == 2
    assert rows(bk) == held
    assert run(bk, "jxl") == 0
    clean(bk, JPEG)


def test_s22_the_library_moved_to_another_drive_letter(bk, monkeypatch):  # noqa: F811
    left(bk, monkeypatch)
    execute(bk, ("UPDATE files SET source_path=? WHERE key=?",
                 ("Q:\\" + rel_of(JPEG).replace("/", "\\"), key_of(JPEG))))
    assert run(bk, "jxl") == 0
    clean(bk, JPEG)


def test_s_a_name_that_is_another_planned_file(bk, monkeypatch):  # noqa: F811
    left(bk, monkeypatch)
    assert rc14_run(bk, monkeypatch) == 0
    catalog = sb._Catalog(str(bk.dest), create=True)
    try:
        item = sb.PlannedFile(str(bk.src / rel_of(JPEG)), rel_of(JPEG).replace("/", "\\") + ".jxl",
                              1, 1, "unexported", sb.JPEG_CONVERT)
        status = sb.FileStatus(item, "", sb.ST_UP_TO_DATE)
        log = type("Log", (), {"log": lambda *_a: None, "out": lambda *_a: None})()
        sb._clear_left_rows([status], {key_of(JPEG)}, str(bk.dest), catalog, log)
        assert catalog.has_file(key_of(JPEG))
        assert sb._clear_left_rows([status], set(), str(bk.dest), catalog, log) == []
        assert not catalog.has_file(key_of(JPEG))
    finally:
        catalog.close()


def test_s_a_healthy_backup_is_never_asked(bk, monkeypatch):  # noqa: F811
    """No row without its file: no listing, no JXL read, no commit more."""
    for name in KINDS:
        write(bk, name, 1)
    assert run(bk, "copy") == 0
    monkeypatch.setattr(sb, "_proven_absent", lambda *_args: pytest.fail("asked"))
    assert run(bk, "jxl") == 0                          # a migration
    assert run(bk, "jxl") == 0
    assert run(bk, "jxl", "--no-convert") == 0
    assert run(bk, "copy") == 0
