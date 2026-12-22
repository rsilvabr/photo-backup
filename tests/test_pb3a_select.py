"""v0.14.1, round PB-3a, commit 5: the selection (plan section 8; one test per row). In `a>b>c`
a JXL pushes the TIFF of its photo out only when it is known to stand for the photo (S1 to
S12), and an original of a kind this program does not know is an original (N1 to N6)."""
import itertools
import os
import random
import struct

import pytest

import manifest_backup as mb
import selective_backup as sb

from conftest import argv_for, latest_log, make_tree, row_count
from pb3a_kit import SHOOTS

SIGNATURE = b"\x00\x00\x00\x0cJXL \r\n\x87\n"
BARE = b"\xff\x0a a bare codestream"
SRC, DERIVED = "jxlphoto-src:x.tif jxlphoto-srcsum:0123456789abcdef", "jxlphoto-derived:x.jxl"
LEFTOUT = "jxlphoto-leftout:picture:gain-map"
MODES = os.path.join(os.path.dirname(sb.__file__), "backup_modes.csv")


def box(kind, data, large=False):
    if large:
        return struct.pack(">I4sQ", 1, kind, 16 + len(data)) + data
    return struct.pack(">I4s", 8 + len(data), kind) + data


def xmp(*marks):
    return b"<x:xmpmeta>" + " ".join(marks).encode() + b"</x:xmpmeta>"


def jxl(*marks, before=(), after=()):
    """A container: the XMP with `marks` (none: no XMP), more boxes, the picture, more boxes."""
    inner = box(b"xml ", xmp(*marks)) if marks else b""
    return SIGNATURE + inner + b"".join(before) + box(b"jxlc", b"\xff\x0a" + b"p" * 300) + b"".join(after)


COMPRESSED = box(b"brob", b"xml " + b"\x8b brotli")
MASTER, SMALL = jxl(SRC), jxl(DERIVED)
S_ROWS = {      # name: (the JXL of the photo, does its TIFF come along, how many are named)
    "S1 a whole master": ([MASTER], False, 0),
    "S1 a master and a small copy": ([MASTER, SMALL], False, 0),
    "S2 bare": ([BARE], False, 0),
    "S2 no XMP": ([jxl()], False, 0),
    "S2 another program's XMP": ([jxl("crs:Version")], False, 0),
    "S2 another program's XMP after the picture": (
        [jxl(after=[box(b"xml ", xmp("crs:Version"))])], False, 0),
    "S2 boxes with a 64-bit length": (
        [SIGNATURE + box(b"xml ", xmp(SRC), True) + box(b"jxlc", b"p" * 90, True)], False, 0),
    "S2 the last box to the end": (
        [SIGNATURE + struct.pack(">I4s", 0, b"jxlc") + b"p" * 500], False, 0),
    "S3 only a small copy": ([SMALL], True, 0),
    "S3 two small copies": ([SMALL, SMALL + b""], True, 0),
    "S3 its mark after the picture": ([jxl(after=[box(b"xml ", xmp(DERIVED))])], True, 0),
    "S5 a small copy and an unmarked JXL": ([SMALL, jxl()], False, 0),
    "S6 empty": ([b""], True, 1),
    "S6 not a JXL": ([b"\xff\xd8\xff a JPEG with a wrong name"], True, 1),
    "S6 empty beside a master": ([b"", MASTER], False, 1),
    "S6 the signature alone": ([SIGNATURE], True, 1),
    "S6 a signature and an ftyp": ([SIGNATURE + box(b"ftyp", b"jxl \0\0\0\0jxl ")], True, 1),
    "S6 no picture, with a master's XMP": ([SIGNATURE + box(b"xml ", xmp(SRC))], True, 1),
    "S7 cut": ([MASTER[:-100]], True, 1),
    "S7 cut between two parts of the picture": (
        [SIGNATURE + box(b"jxlp", b"\0\0\0\0" + b"p" * 90)], True, 1),
    "S1 a picture in parts": (
        [SIGNATURE + box(b"xml ", xmp(SRC)) + box(b"jxlp", b"\0\0\0\0" + b"p" * 90)
         + box(b"jxlp", b"\x80\0\0\1" + b"p" * 90)], False, 0),
    "S7 cut in a box's head": ([MASTER + b"\x00\x00"], True, 1),
    "S7 a cut master and its small copy": ([MASTER[:-100], SMALL], True, 1),
    "S8 compressed before the picture": ([jxl(before=[COMPRESSED])], True, 0),
    "S8 compressed after the picture": ([jxl(after=[COMPRESSED])], True, 0),
    "S8 past the limit": ([SIGNATURE + box(b"xml ", xmp(SRC) + b" " * (4 << 20))
                           + box(b"jxlc", b"p" * 90)], True, 0),
    "S9 marked leftout": ([jxl(SRC, LEFTOUT)], True, 0),
    "S9 marked leftout after the picture": ([jxl(after=[box(b"xml ", xmp(SRC, LEFTOUT))])], True, 0),
    "S11 both marks": ([jxl(SRC, DERIVED)], True, 0),
    "S12 a JPEG archive, XMP compressed": (
        [jxl(before=[box(b"jbrd", b"j" * 40), COMPRESSED])], False, 0),
}


def select(root, exports, beside=("DSC_0001.NEF",), extra=(), kind="hostile"):
    """({name: category} of what a dry run plans of one shoot, its Plan)."""
    shoot = root / "SRC" / SHOOTS[kind]
    make_tree(shoot, {**{name: 100 for name in beside},
                      **{f"_EXPORT/{name}": data for name, data in exports.items()}})
    args = sb._build_parser().parse_args(argv_for(
        root / "SRC" / "2025", root / "dest", root / "SRC", "--dry-run", *extra))
    planned = sb.plan(args)
    return {os.path.relpath(item.src, shoot).replace("\\", "/"): item.category
            for item in planned.files}, planned


def photo(jxls, others):
    """The exports of DSC_0001: its JXL in folders of their own, `others` by extension."""
    files = {f"{index}_JXL/DSC_0001_v{index}.jxl": data for index, data in enumerate(jxls)}
    files.update({f"{ext.upper()}/DSC_0001_v1.{ext}": 700 + index
                  for index, ext in enumerate(others)})
    return files


@pytest.mark.parametrize("kind", ["plain", "hostile"])
@pytest.mark.parametrize("name", list(S_ROWS))
def test_s01_to_s12_the_tiff(tmp_path, name, kind):
    jxls, along, named = S_ROWS[name]
    have, planned = select(tmp_path, photo(jxls, ["tif", "jpg"]), kind=kind)
    assert ("_EXPORT/TIF/DSC_0001_v1.tif" in have) == along
    assert "_EXPORT/JPG/DSC_0001_v1.jpg" not in have            # the photo has a TIFF
    assert planned.stats.leftout_tiffs == int(along) and planned.stats.jxl_damaged == named
    assert len([text for text in planned.warnings if text.startswith("JXL DAMAGED ")]) == named
    if name != "S1 a master and a small copy":                  # that one is left out, counted
        assert sum(rel.endswith(".jxl") for rel in have) == len(jxls)
    assert "DSC_0001.NEF" in have


@pytest.mark.parametrize("name", list(S_ROWS))
def test_s04_without_a_tiff_the_jpeg_and_the_png(tmp_path, name):
    jxls, along, _named = S_ROWS[name]
    have, _planned = select(tmp_path, photo(jxls, ["jpg", "png"]))
    assert {rel for rel in have if rel.endswith((".jpg", ".png"))} == (
        {"_EXPORT/JPG/DSC_0001_v1.jpg", "_EXPORT/PNG/DSC_0001_v1.png"} if along else set())


def test_s07_a_cut_master_does_not_push_its_small_copy_out(tmp_path):
    have, planned = select(tmp_path, photo([MASTER[:-100], SMALL], []))
    assert sum(rel.endswith(".jxl") for rel in have) == 2
    assert planned.stats.derivatives_skipped == 0
    have, planned = select(tmp_path / "2", photo([MASTER[:-100], SMALL, MASTER], []))
    assert sum(rel.endswith(".jxl") for rel in have) == 2 and planned.stats.derivatives_skipped == 1


def test_s06_a_jxl_that_cannot_be_read(tmp_path, monkeypatch):
    real = open

    def closed(path, *args, **kwargs):
        if str(path).endswith("DSC_0001_v0.jxl"):
            raise PermissionError(13, "in use (test)")
        return real(path, *args, **kwargs)
    monkeypatch.setattr("builtins.open", closed)
    have, planned = select(tmp_path, photo([MASTER], ["tif"]))
    assert "_EXPORT/TIF/DSC_0001_v1.tif" in have and "cannot be read" in planned.warnings[0]


def test_s10_a_jxl_jxlphoto_set_aside_has_its_own_rule(tmp_path):
    have, planned = select(tmp_path, {"J/DSC_0001_v1_jxlphoto-error.jxl": b"",
                                      "TIF/DSC_0001_v1.tif": 700})
    assert set(have) == {"DSC_0001.NEF", "_EXPORT/TIF/DSC_0001_v1.tif"}
    assert planned.stats.jxl_damaged == 0


def test_s_the_row_and_the_log(tmp_path, capsys):
    shoot = tmp_path / "SRC" / SHOOTS["hostile"]
    make_tree(shoot, {"DSC_0001.NEF": 100, "_EXPORT/J/DSC_0001_v1.jxl": b"",
                      "_EXPORT/T/DSC_0001_v1.tif": 700, "DSC_0002.NEF": 100,
                      "_EXPORT/J/DSC_0002_v1.jxl": MASTER, "_EXPORT/T/DSC_0002_v1.tif": 700})
    assert sb.main(argv_for(tmp_path / "SRC" / "2025", tmp_path / "dest", tmp_path / "SRC",
                            "--yes")) == 0
    out = capsys.readouterr().out
    assert "+ 1 TIFF, JPEG or PNG copied" in out
    assert "does not stand for the whole photo (a small copy, a damaged file, marks" in out
    assert "+ 1 JXL that are empty or damaged (JXL DAMAGED in the log)" in out
    assert "JXL DAMAGED " in latest_log(tmp_path / "logs")


def test_s_other_formats_and_the_analysis_cache(tmp_path):
    """A `+` selection and `all` ask nothing; planners that share a cache count the same."""
    files = photo([b""], ["tif"])
    for formats in ("all", "jxl+jpg"):
        _have, planned = select(tmp_path / formats[:3], files, extra=("--export-formats", formats))
        assert planned.stats.leftout_tiffs == planned.stats.jxl_damaged == 0
    shoot = tmp_path / "all" / "SRC" / "2025"
    args = sb._build_parser().parse_args(argv_for(shoot, tmp_path / "dest", shoot, "--dry-run"))
    cache = {}
    for _again in range(2):
        planner = sb._Planner(args, role_cache=cache)
        planner.build()
        assert planner.stats.jxl_damaged == planner.stats.leftout_tiffs == 1


# ---- N1 to N6: the kinds --------------------------------------------------------------------------------
def test_n1_a_known_original_brings_everything_of_its_name(tmp_path):
    have, planned = select(tmp_path, {"DSC_0001_v1.jpg": 700},
                           ("DSC_0001.NEF", "DSC_0001.mov", "DSC_0001.xmp", "DSC_0002.mov"))
    assert {"DSC_0001.NEF", "DSC_0001.mov", "DSC_0001.xmp"} <= set(have)
    assert "DSC_0002.mov" not in have and not planned.unmatched


@pytest.mark.parametrize("ext", [".rwl", ".psb", ".mov", ".on1", ".affinity", ".RWL", ".webp"])
def test_n2_an_only_original_of_another_kind(tmp_path, ext):
    """0.14.0: the export alone, exit 0, its original only in _unmatched.csv."""
    have, planned = select(tmp_path, {"L1_v1.jpg": 700, "L2_v1.jpg": 700},
                           (f"L1{ext}", "L1.xmp", f"L9{ext}"))
    assert have.get(f"L1{ext}") == sb.CAT_SOURCE and "L1.xmp" in have
    assert f"L9{ext}" not in have
    assert [os.path.basename(path) for _session, path in planned.unmatched] == ["L2_v1.jpg"]


def test_n2_the_folder_does_not_become_a_session(tmp_path):
    """Its subfolders keep their own judgement: a session would leave them out."""
    for ext in (".mov", ".rwl", ".psb"):
        shoot = tmp_path / ext / "SRC" / "2025"
        make_tree(shoot, {f"L1{ext}": 100, "_EXPORT/L1_v1.jpg": 700, "another day/x.NEF": 5})
        args = sb._build_parser().parse_args(argv_for(
            shoot, tmp_path / "dest", shoot, "--dry-run", "--unexported", "copy"))
        planned = sb.plan(args)
        names = {os.path.basename(item.src) for item in planned.files}
        assert names == {f"L1{ext}", "L1_v1.jpg", "x.NEF"} and planned.stats.inside_shoot_skipped == 0


def test_n2_the_choice_of_formats_stays(tmp_path):
    """Two exports of one unknown original were two photos of their own in 0.14.0: both stay."""
    have, _planned = select(tmp_path, {"L1_v1.jxl": BARE, "L1_v2.tif": 700}, ("L1.mov",))
    assert set(have) == {"L1.mov", "_EXPORT/L1_v1.jxl", "_EXPORT/L1_v2.tif"}


@pytest.mark.parametrize("ext", sb.NOT_ORIGINALS + (".cos",))
def test_n3_a_sidecar_or_a_text_is_no_original(tmp_path, ext):
    have, planned = select(tmp_path, {"L1_v1.jpg": 700}, (f"L1{ext}",))
    assert set(have) == {"_EXPORT/L1_v1.jpg"} and len(planned.unmatched) == 1


NEW_RAW = (".rwl", ".rwz", ".fff", ".mos", ".gpr", ".arq", ".mef", ".cap", ".eip")
NEW_PHOTO = (".psb", ".webp", ".avif", ".bmp")


@pytest.mark.parametrize("unselected", ["raw", "raw_or_jpeg", "raw_jpeg"])
@pytest.mark.parametrize("ext", NEW_RAW + NEW_PHOTO)
def test_n4_n5_not_exported(tmp_path, ext, unselected):
    have, planned = select(tmp_path, {"DSC_0001_v1.jpg": 700},
                           ("DSC_0001.NEF", f"L5{ext}", "L5.xmp", f"DSC_0007{ext}", "DSC_0007.NEF"),
                           ("--unselected", unselected))
    if ext in NEW_RAW:
        assert {f"L5{ext}", "L5.xmp", f"DSC_0007{ext}"} <= set(have)
    else:                               # as a PSD: when no RAW of its name is beside it
        assert (f"L5{ext}" in have) == (unselected != "raw")
        assert f"DSC_0007{ext}" not in have
    assert not planned.stats.unknown_kinds


def test_n4_the_jpeg_of_a_leica_raw_stays_out_now(tmp_path):
    """The one case that copies less: the JPEG beside a .rwl is the JPEG of a RAW."""
    have, _planned = select(tmp_path, {"DSC_0001_v1.jpg": 700},
                            ("DSC_0001.NEF", "L5.rwl", "L5.jpg"), ("--unselected", "raw_or_jpeg"))
    assert "L5.rwl" in have and "L5.jpg" not in have


def test_n6_other_kinds_are_named(tmp_path, capsys):
    beside = ("DSC_0001.NEF", "a.mov", "b.MOV", "c.on1", "d.xmp", "e.txt", "f.psd", "noext")
    shoot = tmp_path / "SRC" / SHOOTS["hostile"]
    make_tree(shoot, {**{name: 100 for name in beside}, "_EXPORT/DSC_0001_v1.jpg": 700})
    line = "of kinds this program does not know: 2 .mov, 1 .on1"
    for unselected, said in (("raw_or_jpeg", True), ("raw", True), ("skip", False), ("all", False)):
        capsys.readouterr()
        assert sb.main(argv_for(tmp_path / "SRC" / "2025", tmp_path / "dest", tmp_path / "SRC",
                                "--dry-run", "--unselected", unselected)) == 0
        out = capsys.readouterr().out
        assert (line in out) == said, unselected
        if unselected == "raw_or_jpeg":
            assert row_count(out, "unselected originals") == "6"        # counted there, once
    manifest = tmp_path / "manifest.csv"
    manifest.write_text(f'Folder,Mode,Originals\n"{shoot}",2,raw\n', encoding="utf-8")
    capsys.readouterr()
    assert mb.main(["--manifest", str(manifest), "--modes", MODES, "--dest",
                    str(tmp_path / "dest2"), "--dry-run"]) == 0
    assert line in capsys.readouterr().out


# ---- never less than 0.14.0 -------------------------------------------------------------------------------
def as_v0140(monkeypatch):
    """The three rules of this commit off: what 0.14.0 selected."""
    monkeypatch.setattr(sb, "RAW_EXTENSIONS", tuple(
        ext for ext in sb.RAW_EXTENSIONS if ext not in sb._LATER_KINDS))
    monkeypatch.setattr(sb, "ANCHOR_EXTENSIONS", tuple(
        ext for ext in sb.ANCHOR_EXTENSIONS if ext not in sb._LATER_KINDS))
    monkeypatch.setattr(sb, "_may_be_original", lambda ext: False)
    monkeypatch.setattr(sb, "_jxl_state", lambda path: (sb.JXL_WHOLE, None))


@pytest.mark.parametrize("seed", range(12))
def test_property_no_mode_copies_less_than_v0140(tmp_path, monkeypatch, seed):
    """Random folders, every shipped mode and Originals. The exception is N4's: a photo file
    beside a RAW of a kind that is new."""
    chance = random.Random(seed)
    kinds = [".NEF", ".jpg", ".rwl", ".psb", ".mov", ".xmp", ".tif", ".fff", ".bmp", ".txt", ".jxl"]
    jxls = [MASTER, SMALL, b"", BARE, MASTER[:-90], jxl(before=[COMPRESSED]), jxl(SRC, LEFTOUT)]
    root = tmp_path / "2025"
    spec = {}
    for folder in ("a", "a/_OUTTAKES", "a/other", "b", "b/deep"):
        for number in range(5):
            for kind in chance.sample(kinds, 3):
                spec[f"{folder}/P{number}{kind}"] = BARE if kind == ".jxl" else 50 + number
        if chance.random() < 0.8:
            for number, version, kind in itertools.product(range(4), ("", "_v2"),
                                                           (".jxl", ".tif", ".jpg", ".png")):
                if chance.random() < 0.45:
                    spec[f"{folder}/_EXPORT/{kind[1:]}/P{number}{version}{kind}"] = (
                        chance.choice(jxls) if kind == ".jxl" else 90)
    make_tree(root, spec)
    modes = mb.read_modes(MODES)
    args = sb._build_parser().parse_args(argv_for(root, tmp_path / "dest", tmp_path, "--dry-run"))

    def plans():
        found = {}
        for mode, originals in itertools.product(modes, ("raw", "raw+jpeg", "all")):
            row = mb.ManifestRow(str(root), mode, originals)
            planner = mb._plan_row(row, [row], modes, args, {})
            found[mode, originals] = {os.path.relpath(item.src, root) for item in planner.files}
        return found
    now = plans()
    with monkeypatch.context() as patch:
        as_v0140(patch)
        before = plans()
    grew = False
    for key, old in before.items():
        for rel in old - now[key]:
            stem = os.path.splitext(rel)[0]
            assert key[1] != "all" and any(
                (root / (stem + ext)).exists() for ext in (".rwl", ".fff")), (key, rel)
        grew = grew or bool(now[key] - old)
    assert grew
