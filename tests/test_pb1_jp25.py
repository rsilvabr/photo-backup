"""v0.14.0-rc11, round PB-1 (plan 261218): JP-25 and the export selection.

A TIFF whose JXL would leave part of it out (jxl-photo 2.31.2's mark
`jxlphoto-leftout:<picture|metadata>:<what>`, or a serve answer's
`not_perfect`) is kept in the backup as the TIFF only, never as that JXL:
exit 0, counted, not converted again while the file, jxl-photo and the
profile stay the same. In an a>b>c export selection a `_jxlphoto-error.jxl`
is never the photo's JXL, and a master that leaves part of the picture out
brings its TIFF along. `dev` test versions in order, the minimum 2.31.2-dev2 (rc13: dev5).
jxl-photo is played by tests/fake_jxlphoto.py, which reads a real TIFF's tags."""
import hashlib
import json
import os
import shutil
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

import mirror_backup as mir
import restore_backup as rb
import selective_backup as sb

from conftest import argv_for, latest_log, make_tree, snapshot
from test_tiff_jxl import (FAKE, backed, closed_console, db, mirror_rel, under,  # noqa: F401
                           write_manifest)
from test_v05 import jxl as jxl_bytes, MASTER

numpy = pytest.importorskip("numpy")
tifffile = pytest.importorskip("tifffile")

HOSTILE = "190815_Film_伊豆沼_夏 [FINAL] 50%"
LAYERED = "a [1] 50%off.tif"
BIGTAG = "big tag.tif"
PLAIN = "plain.tif"
FOLDER = f"2019/{HOSTILE}"
SETTINGS = "jxl: d=0.05 scan=0 8bit=0 e=7"


def real_tiff(path, seed, extratags=()):
    """A small real TIFF (tifffile); `extratags` as tifffile takes them."""
    rng = numpy.random.default_rng(seed)
    path.parent.mkdir(parents=True, exist_ok=True)
    tifffile.imwrite(path, rng.integers(0, 255, (16, 24, 3), dtype=numpy.uint8),
                     photometric="rgb", extratags=list(extratags))
    return path


LAYERS = [(37724, 7, 4096, b"\x01" * 4096, False)]           # Photoshop layers
PRIVATE = [(51169, 7, 3000, b"\x02" * 3000, False)]          # a private tag, "oversized" here


@pytest.fixture(params=["serve", "single"])
def pb(request, tmp_path, monkeypatch):
    """A source in the hostile folder: a layered TIFF, a TIFF with a private tag
    bigger than the fake's limit (FAKE_JXLPHOTO_TAG_MAX = 1000), a plain TIFF and
    a RAW; the fake jxl-photo; serve mode or one call per file."""
    root = tmp_path / HOSTILE
    src = make_tree(root / "SRC", {f"{FOLDER}/DSC_0001.NEF": 1000,
                                   f"{FOLDER}/{PLAIN}": "TIFF16 plain " * 40})
    real_tiff(src / FOLDER / LAYERED, 1, LAYERS)
    real_tiff(src / FOLDER / BIGTAG, 2, PRIVATE)
    tool_dir = tmp_path / "jxl-photo"
    tool_dir.mkdir()
    tool = tool_dir / "jxl_photo.py"
    shutil.copy2(FAKE, tool)
    calls = tmp_path / "calls"
    monkeypatch.setattr(sb, "JXLPHOTO", str(tool))
    monkeypatch.setattr(sb, "JXL_WORKERS", 2)
    monkeypatch.setattr(sb, "JXLPHOTO_SERVE", request.param == "serve")
    monkeypatch.setenv("FAKE_JXLPHOTO_CALLS", str(calls))
    monkeypatch.setenv("FAKE_JXLPHOTO_TAG_MAX", "1000")
    for name in ("FAKE_JXLPHOTO_FAIL", "FAKE_JXLPHOTO_ONLY", "FAKE_JXLPHOTO_DECODE_FAIL",
                 "FAKE_JXLPHOTO_VERSION", "FAKE_JXLPHOTO_ENVS", "FAKE_JXLPHOTO_LEAK_TEMP",
                 "FAKE_JXLPHOTO_SLEEP", "FAKE_JXLPHOTO_NO_LEFTOUT", "FAKE_JXLPHOTO_SERVE"):
        monkeypatch.delenv(name, raising=False)
    sb._JXLPHOTO_VERSIONS.clear()
    return SimpleNamespace(root=root, src=src, dest=root / "dest", tool=tool, calls=calls,
                           out=root / "restored", mode=request.param)


def backup(env, *extra):
    return sb.main(argv_for(env.src / "2019", env.dest, env.src, "--yes", "--unexported", "copy",
                            "--export-formats", "all", "--tiff", "jxl", *extra))


def encoded(env, name):
    """How many encodes of the file `name` jxl-photo was asked for."""
    if not env.calls.exists():
        return 0
    count = 0
    for path in env.calls.glob("*.json"):
        call = json.loads(path.read_text(encoding="utf-8"))
        if call[0] == "encode" and call[1] != "--version" and os.path.basename(call[1]) == name:
            count += 1
    return count


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def not_converted(dest):
    return {rel.replace("\\", "/"): (tool, reason) for rel, tool, reason in db(
        dest, "SELECT rel, tool, reason FROM not_converted")}


def tiff_rel(name):
    return f"{FOLDER}/{name}"


def version(monkeypatch, text):
    monkeypatch.setenv("FAKE_JXLPHOTO_VERSION", text)
    sb._JXLPHOTO_VERSIONS.clear()


# ---- the conversion: the TIFF as it is, no JXL ------------------------------------------------
def test_a_layered_tiff_is_kept_as_the_tiff_only(pb, capsys, photobackup_log_dir):
    source_before = snapshot(pb.src)
    capsys.readouterr()
    assert backup(pb) == 0
    have = backed(pb.dest)
    assert tiff_rel(LAYERED) in have and tiff_rel(LAYERED) + ".jxl" not in have
    assert tiff_rel(BIGTAG) in have and tiff_rel(BIGTAG) + ".jxl" not in have   # metadata: (b)
    assert tiff_rel(PLAIN) + ".jxl" in have and tiff_rel(PLAIN) not in have      # as before
    assert sha(pb.dest / tiff_rel(LAYERED)) == sha(pb.src / tiff_rel(LAYERED))
    log = latest_log(photobackup_log_dir)
    assert (f"KEPT AS TIFF 2019\\{HOSTILE}\\{LAYERED}: its JXL would leave part of the picture "
            f"out (photoshop-layers; jxl-photo 9.9.9) (JP-25)") in log
    assert (f"KEPT AS TIFF 2019\\{HOSTILE}\\{BIGTAG}: its JXL would leave metadata out "
            f"(tifftag-51169; jxl-photo 9.9.9) (JP-25)") in log
    assert "CONVERT FAILED" not in log
    out = capsys.readouterr().out
    assert "TIFF kept as they are: 2" in out and "JP-25" in out
    assert "Kept as JXL: 1 converted (1 TIFF)" in out
    rows = not_converted(pb.dest)
    assert set(rows) == {tiff_rel(LAYERED), tiff_rel(BIGTAG)}
    assert all(reason.startswith("KEPT AS TIFF (JP-25): ") for _tool, reason in rows.values())
    assert not under(pb.dest, sb.ORIGINALS_FOLDER) and not under(pb.dest, "versions")
    assert snapshot(pb.src) == source_before
    # the restore gives the TIFF back byte for byte, the verify says OK
    assert rb.main(["--backup", str(pb.dest), "--to", str(pb.out), "--yes"]) == 0
    assert sha(pb.out / tiff_rel(LAYERED)) == sha(pb.src / tiff_rel(LAYERED))
    assert sha(pb.out / tiff_rel(BIGTAG)) == sha(pb.src / tiff_rel(BIGTAG))
    assert sb.main(argv_for(pb.src / "2019", pb.dest, pb.src, "--verify", "full", "--unexported",
                            "copy", "--export-formats", "all", "--tiff", "jxl")) == 0


def test_the_next_run_does_not_convert_it_again(pb, monkeypatch, capsys, photobackup_log_dir):
    assert backup(pb) == 0
    assert encoded(pb, LAYERED) == 1
    for give_up_after in (2, 0):        # 0 = a failure is tried for ever; JP-25 is no failure
        monkeypatch.setattr(sb, "CONVERT_GIVE_UP_AFTER", give_up_after)
        capsys.readouterr()
        assert backup(pb) == 0
        assert encoded(pb, LAYERED) == 1 and encoded(pb, BIGTAG) == 1
        log = latest_log(photobackup_log_dir)
        assert f"KEPT AS TIFF AGAIN 2019\\{HOSTILE}\\{LAYERED}:" in log
        assert "TIFF: kept as they are (JP-25)" in capsys.readouterr().out
    assert tiff_rel(LAYERED) + ".jxl" not in backed(pb.dest)


def test_it_is_tried_again_once_when_something_changed(pb, monkeypatch):
    assert backup(pb) == 0
    assert encoded(pb, LAYERED) == 1
    version(monkeypatch, "9.9.10")                          # another jxl-photo
    assert backup(pb) == 0
    assert backup(pb) == 0
    assert encoded(pb, LAYERED) == 2
    assert backup(pb, "--retry-conversions") == 0           # the owner asks
    assert encoded(pb, LAYERED) == 3
    profiles = dict(sb.TIFF_JXL_PROFILES, jxl2={"distance": 0.1, "scan_distance": 0,
                                                "eight_bit_distance": 0})
    monkeypatch.setattr(sb, "TIFF_JXL_PROFILES", profiles)  # another profile
    assert sb.main(argv_for(pb.src / "2019", pb.dest, pb.src, "--yes", "--unexported", "copy",
                            "--export-formats", "all", "--tiff", "jxl2")) == 0
    assert encoded(pb, LAYERED) == 4
    path = real_tiff(pb.src / FOLDER / LAYERED, 7, LAYERS)  # the file changed: the same size,
    stat = os.stat(path)        # so its date must be more than MTIME_TOLERANCE_S away (rc13: a
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10 * 10**9))   # fast run failed)
    assert sb.main(argv_for(pb.src / "2019", pb.dest, pb.src, "--yes", "--unexported", "copy",
                            "--export-formats", "all", "--tiff", "jxl2",
                            "--update-changed")) == 0
    assert sb.main(argv_for(pb.src / "2019", pb.dest, pb.src, "--yes", "--unexported", "copy",
                            "--export-formats", "all", "--tiff", "jxl2")) == 0
    assert encoded(pb, LAYERED) == 5
    assert sha(pb.dest / tiff_rel(LAYERED)) == sha(pb.src / tiff_rel(LAYERED))
    assert tiff_rel(LAYERED) + ".jxl" not in backed(pb.dest)


def test_a_copy_already_in_the_backup_stays_where_it_is(pb):
    assert backup(pb, "--no-convert") == 0
    copied = os.stat(pb.dest / tiff_rel(LAYERED))
    assert backup(pb) == 0
    after = os.stat(pb.dest / tiff_rel(LAYERED))
    assert (after.st_size, after.st_mtime_ns, after.st_ino) == (copied.st_size,
                                                               copied.st_mtime_ns, copied.st_ino)
    assert tiff_rel(LAYERED) not in under(pb.dest, sb.ORIGINALS_FOLDER)
    assert not [row for row in db(pb.dest, "SELECT source_rel FROM originals") if LAYERED in row[0]]
    assert tiff_rel(PLAIN) + ".jxl" in backed(pb.dest)      # its copy did go: a JXL replaced it
    assert tiff_rel(PLAIN) in under(pb.dest, sb.ORIGINALS_FOLDER)


def test_one_page_of_a_group_is_enough(pb, monkeypatch):
    make_tree(pb.src, {f"{FOLDER}/group.tif": "SCAN 01 PAGES=3 PAGE1_LEFTOUT=picture:subifd-images "
                                              * 20,
                       f"{FOLDER}/odd.tif": "TIFF16 odd LEFTOUT=xyz:abc " * 20})
    assert backup(pb) == 0
    have = backed(pb.dest)
    assert tiff_rel("group.tif") in have and tiff_rel("odd.tif") in have
    assert not [rel for rel in have if rel.startswith((tiff_rel("group"), tiff_rel("odd")))
                and rel.endswith(".jxl")]
    assert not db(pb.dest, "SELECT * FROM converted WHERE key LIKE '%group%' OR key LIKE '%odd%'")


def test_the_serve_answer_alone_is_enough(pb, photobackup_log_dir):
    make_tree(pb.src, {f"{FOLDER}/told.tif": "TIFF16 told NOTPERFECT=picture_left_out " * 20})
    assert backup(pb) == 0
    have = backed(pb.dest)
    if pb.mode == "serve":
        assert tiff_rel("told.tif") in have and tiff_rel("told.tif") + ".jxl" not in have
        assert "KEPT AS TIFF" in latest_log(photobackup_log_dir)
    else:       # one call per file says no not_perfect: the mark decides (it has none)
        assert tiff_rel("told.tif") + ".jxl" in have


def test_a_metadata_finding_without_a_mark_changes_nothing(pb, photobackup_log_dir):
    """Fix pass, m1: a metadata_left_out entry in the serve answer with no mark
    (a finding of jxl-photo's last metadata check: for the report only) keeps
    the JXL, in serve mode as with one call per file."""
    make_tree(pb.src, {f"{FOLDER}/noted.tif": "TIFF16 noted NOTPERFECT=metadata_left_out " * 20})
    assert backup(pb) == 0
    have = backed(pb.dest)
    assert tiff_rel("noted.tif") + ".jxl" in have and tiff_rel("noted.tif") not in have
    assert "KEPT AS TIFF 2019\\" + HOSTILE + "\\noted.tif" not in latest_log(photobackup_log_dir)


class Killed(BaseException):
    """A hard kill: nothing after it runs, nothing more is committed."""


def _flattened_then_reconvert(pb, monkeypatch, stop):
    """A layered TIFF kept as a flattened JXL by a jxl-photo without the mark,
    then --reconvert-older stopped by `stop(rel)` when the old JXL is about to
    leave (after the TIFF copy is in place)."""
    monkeypatch.setenv("FAKE_JXLPHOTO_NO_LEFTOUT", "1")
    version(monkeypatch, "2.31.2")   # older than the fake's 9.9.9, taken by the minimum (rc13)
    assert backup(pb) == 0
    assert tiff_rel(LAYERED) + ".jxl" in backed(pb.dest)
    monkeypatch.delenv("FAKE_JXLPHOTO_NO_LEFTOUT")
    version(monkeypatch, "9.9.9")
    real = sb._retire_file

    def retire(dest, stamp, rel, *args, **kwargs):
        if rel.replace("\\", "/").endswith(LAYERED + ".jxl"):
            stop(rel)
        return real(dest, stamp, rel, *args, **kwargs)
    monkeypatch.setattr(sb, "_retire_file", retire)
    return lambda: monkeypatch.setattr(sb, "_retire_file", real)


def _the_tiff_stays_and_the_flattened_jxl_leaves(pb):
    have = backed(pb.dest)
    assert tiff_rel(LAYERED) in have and tiff_rel(LAYERED) + ".jxl" not in have
    assert sha(pb.dest / tiff_rel(LAYERED)) == sha(pb.src / tiff_rel(LAYERED))
    assert tiff_rel(LAYERED) not in under(pb.dest, sb.ORIGINALS_FOLDER)
    assert tiff_rel(LAYERED) + ".jxl" in under(pb.dest, "versions")
    assert not db(pb.dest, "SELECT key FROM converted WHERE key LIKE '%a [1]%'")


def test_a_hard_kill_before_the_old_jxl_leaves_is_finished_next_run(pb, monkeypatch,
                                                                     photobackup_log_dir):
    """Fix pass, B3: killed after the TIFF copy, before its row and the old
    JXL's move are committed. The JP-25 row was committed first: the next plain
    run finishes the job (the TIFF stays, the flattened JXL goes to versions)."""
    real_commit = sb._Catalog.commit

    def stop(rel):
        monkeypatch.setattr(sb._Catalog, "commit", lambda self: None)  # nothing more is written
        raise Killed()
    put_back = _flattened_then_reconvert(pb, monkeypatch, stop)
    with pytest.raises(Killed):
        backup(pb, "--reconvert-older")
    put_back()
    monkeypatch.setattr(sb._Catalog, "commit", real_commit)
    assert tiff_rel(LAYERED) + ".jxl" in backed(pb.dest)          # both are there now
    assert backup(pb) == 0                                         # a plain scheduled run
    assert "KEPT AS TIFF UNFINISHED" in latest_log(photobackup_log_dir)
    _the_tiff_stays_and_the_flattened_jxl_leaves(pb)
    assert backup(pb) == 0
    _the_tiff_stays_and_the_flattened_jxl_leaves(pb)


def test_an_old_jxl_in_use_is_moved_by_a_later_run(pb, monkeypatch, photobackup_log_dir):
    """Fix pass, B3: the old JXL cannot be moved (in use): exit 1, both stay;
    a later plain run never puts the TIFF in originals\\, and moves the JXL once
    it is free."""
    def stop(rel):
        raise PermissionError(13, "the file is in use (test)")
    put_back = _flattened_then_reconvert(pb, monkeypatch, stop)
    assert backup(pb, "--reconvert-older") == 1
    assert {tiff_rel(LAYERED), tiff_rel(LAYERED) + ".jxl"} <= backed(pb.dest)
    assert backup(pb) == 1                                         # still in use: both stay
    assert {tiff_rel(LAYERED), tiff_rel(LAYERED) + ".jxl"} <= backed(pb.dest)
    assert tiff_rel(LAYERED) not in under(pb.dest, sb.ORIGINALS_FOLDER)
    put_back()
    assert backup(pb) == 0                                         # free again
    _the_tiff_stays_and_the_flattened_jxl_leaves(pb)


def test_without_jxl_photo_an_unfinished_tiff_is_not_retired(pb, monkeypatch):
    """Fix pass, B3: the same state and a run with --no-convert: nothing makes
    the TIFF copy leave; both stay until a run with jxl-photo finishes it."""
    def stop(rel):
        raise PermissionError(13, "the file is in use (test)")
    put_back = _flattened_then_reconvert(pb, monkeypatch, stop)
    assert backup(pb, "--reconvert-older") == 1
    put_back()
    assert backup(pb, "--no-convert") == 0
    assert {tiff_rel(LAYERED), tiff_rel(LAYERED) + ".jxl"} <= backed(pb.dest)
    assert tiff_rel(LAYERED) not in under(pb.dest, sb.ORIGINALS_FOLDER)
    assert backup(pb) == 0
    _the_tiff_stays_and_the_flattened_jxl_leaves(pb)


def test_reconvert_older_puts_the_tiff_in_before_the_old_jxl_leaves(pb, monkeypatch,
                                                                     photobackup_log_dir):
    monkeypatch.setenv("FAKE_JXLPHOTO_NO_LEFTOUT", "1")     # a jxl-photo that writes no mark
    version(monkeypatch, "2.31.2")   # older than the fake's 9.9.9, taken by the minimum (rc13)
    assert backup(pb) == 0
    assert tiff_rel(LAYERED) + ".jxl" in backed(pb.dest)    # flattened: what rc10 kept
    monkeypatch.delenv("FAKE_JXLPHOTO_NO_LEFTOUT")
    version(monkeypatch, "9.9.9")
    real_copy = sb._copy_file

    def failing_copy(planned, dst, *args, **kwargs):
        if os.path.basename(dst) == LAYERED:
            raise OSError(5, "the copy failed (test)")
        return real_copy(planned, dst, *args, **kwargs)
    monkeypatch.setattr(sb, "_copy_file", failing_copy)
    assert backup(pb, "--reconvert-older") == 1             # the copy failed: the old JXL stays
    have = backed(pb.dest)
    assert tiff_rel(LAYERED) + ".jxl" in have and tiff_rel(LAYERED) not in have
    monkeypatch.setattr(sb, "_copy_file", real_copy)
    assert backup(pb, "--reconvert-older") == 0
    have = backed(pb.dest)
    assert tiff_rel(LAYERED) in have and tiff_rel(LAYERED) + ".jxl" not in have
    assert tiff_rel(LAYERED) + ".jxl" in under(pb.dest, "versions")
    log = latest_log(photobackup_log_dir)
    assert log.index(f"COPY 2019\\{HOSTILE}\\{LAYERED}") < log.index(
        f"VERSION 2019\\{HOSTILE}\\{LAYERED}.jxl")
    assert sha(pb.dest / tiff_rel(LAYERED)) == sha(pb.src / tiff_rel(LAYERED))


def test_ctrl_c_between_the_copy_and_the_row_is_mended_next_run(pb, monkeypatch):
    real = sb._Catalog.record_not_converted
    stopped = []

    def stop_once(self, *args, **kwargs):
        if not stopped:
            stopped.append(True)
            raise KeyboardInterrupt
        return real(self, *args, **kwargs)
    monkeypatch.setattr(sb._Catalog, "record_not_converted", stop_once)
    assert backup(pb) == 130
    monkeypatch.setattr(sb._Catalog, "record_not_converted", real)
    assert backup(pb) == 0
    assert backup(pb) == 0
    have = backed(pb.dest)
    assert tiff_rel(LAYERED) in have and tiff_rel(LAYERED) + ".jxl" not in have
    assert tiff_rel(BIGTAG) in have and tiff_rel(BIGTAG) + ".jxl" not in have
    assert set(not_converted(pb.dest)) == {tiff_rel(LAYERED), tiff_rel(BIGTAG)}
    assert encoded(pb, LAYERED) + encoded(pb, BIGTAG) <= 4      # the third run asked nothing


def test_the_mirror_does_the_same(pb, monkeypatch):
    monkeypatch.setattr(mir, "MIRROR_MAX_DELETE_PERCENT", 0)
    man = write_manifest(pb.root / "jxl.csv", (pb.src / "2019", "6", "", "", "jxl"))
    assert mir.main(["--manifest", str(man), "--dest", str(pb.dest), "--yes"]) == 0
    have = backed(pb.dest)
    layered = mirror_rel(pb, tiff_rel(LAYERED))
    assert layered in have and layered + ".jxl" not in have
    assert mirror_rel(pb, tiff_rel(PLAIN)) + ".jxl" in have
    assert mir.main(["--manifest", str(man), "--dest", str(pb.dest), "--yes"]) == 0
    assert encoded(pb, LAYERED) == 1
    assert layered in backed(pb.dest)


def test_a_resume_does_the_same(pb, monkeypatch):
    monkeypatch.setattr(sb, "SAVE_RESUME_PLAN", True)
    real = sb._keep_as_tiff
    stopped = []

    def stop_once(*args, **kwargs):
        if not stopped:
            stopped.append(True)
            raise KeyboardInterrupt
        return real(*args, **kwargs)
    monkeypatch.setattr(sb, "_keep_as_tiff", stop_once)
    assert backup(pb) == 130
    monkeypatch.setattr(sb, "_keep_as_tiff", real)
    assert backup(pb, "--resume") == 0
    have = backed(pb.dest)
    for name in (LAYERED, BIGTAG):
        assert tiff_rel(name) in have and tiff_rel(name) + ".jxl" not in have
    assert set(not_converted(pb.dest)) == {tiff_rel(LAYERED), tiff_rel(BIGTAG)}


def test_the_serve_answer_keeps_not_perfect(pb, tmp_path):
    """_JxlRun keeps a serve answer's not_perfect (for PB-2's report)."""
    if pb.mode != "serve":
        pytest.skip("a single call has no not_perfect")
    work = tmp_path / "w"
    out = work / "out"
    out.mkdir(parents=True)
    servers = sb._JxlServers(str(pb.tool), str(work))
    try:
        run = sb._jxlphoto_call(servers, str(pb.tool), sb._jxlphoto_encode_args(
            str(pb.src / FOLDER / LAYERED), str(out), sb.TIFF_JXL_PROFILES["jxl"]), 60)
        plain = sb._jxlphoto_call(servers, str(pb.tool), sb._jxlphoto_encode_args(
            str(pb.src / FOLDER / PLAIN), str(out), sb.TIFF_JXL_PROFILES["jxl"]), 60)
    finally:
        servers.close()
    assert run.returncode == 0
    assert [entry["class"] for entry in run.not_perfect] == ["picture_left_out"]
    assert plain.returncode == 0 and plain.not_perfect == []


# ---- the versions ---------------------------------------------------------------------------------
def test_dev_versions_in_order():
    key = sb._version_key
    assert (key("2.31.1") < key("2.31.2-dev1") < key("2.31.2-dev2") < key("2.31.2-dev10")
            < key("2.31.2_alpha1") < key("2.31.2-rc1") < key("2.31.2"))
    assert key("jxl-photo 2.31.2-dev2") == key("2.31.2-DEV2")
    assert key("2.31.2-weird") < key("2.31.2-dev1")             # no known kind: the oldest


def test_the_minimum_refuses_dev4(pb, monkeypatch, capsys):
    """rc13: the minimum is 2.31.2-dev5, the first that passes JP-26 (dev4 says nothing of
    a file it leaves out on purpose); the release v0.14.0 says 2.31.2 (the guard test in
    tests/test_pbf.py)."""
    if sb.JXLPHOTO_MIN_VERSION == "2.31.2":     # since v0.14.0, in its later test versions too
        pytest.skip("the release's minimum is 2.31.2: test_pbf's guard test checks it")
    assert sb.JXLPHOTO_MIN_VERSION == "2.31.2-dev5"
    version(monkeypatch, "2.31.2-dev4")                         # says no JP-26 entry
    assert backup(pb) == 2
    assert "jxl-photo 2.31.2-dev4 is older than 2.31.2-dev5" in capsys.readouterr().err
    assert not pb.dest.exists() or not backed(pb.dest)
    version(monkeypatch, "2.31.1")
    assert backup(pb) == 2
    version(monkeypatch, "2.31.2-dev5")
    assert backup(pb) == 0
    assert sb.JXLPHOTO_RESTORE_MIN_VERSION == "2.30.0"          # the restore's: unchanged


# ---- the export selection (idea 1) -----------------------------------------------------------------
EVENT = f"G/2019/{HOSTILE}"


def select(tmp_path, files, *extra):
    for rel, data in files.items():
        path = tmp_path / EVENT / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else b"x" * data)
    dest = tmp_path / "バックアップ [x] 5%"
    code = sb.main(argv_for(tmp_path / "G" / "2019", dest, tmp_path, "--yes", *extra))
    have = {path.relative_to(dest / "G" / "2019" / HOSTILE).as_posix()
            for path in dest.rglob("*") if path.is_file() and sb.CATALOG_FOLDER not in path.parts}
    return code, have


LEFTOUT_MASTER = MASTER + ("jxlphoto-leftout:picture:photoshop-layers",)


def test_an_error_jxl_never_stands_in_for_its_tiff(tmp_path, capsys):
    code, have = select(tmp_path, {
        "DSC_0003.NEF": 100,
        "_EXPORT/16B_JXL/DSC_0003_v1_jxlphoto-error.jxl": 500,
        "_EXPORT/TIFF16/DSC_0003_v1.tif": 700,
        "a [1] 50%off.NEF": 100,
        "_EXPORT/16B_JXL/a [1] 50%off_jxlphoto-error.jxl": 300,
        "_EXPORT/WEB/a [1] 50%off.jpg": 200,
    })
    assert code == 0
    assert "_EXPORT/TIFF16/DSC_0003_v1.tif" in have
    assert "_EXPORT/WEB/a [1] 50%off.jpg" in have               # the next format down
    assert not [rel for rel in have if rel.endswith("_jxlphoto-error.jxl")]
    out = capsys.readouterr().out
    assert "JXL set aside by jxl-photo (_jxlphoto-error.jxl)" in out
    line = next(line for line in out.splitlines() if "JXL set aside by jxl-photo" in line)
    assert " 2 " in line


def test_an_error_jxl_alone_keeps_its_photo_exported(tmp_path, capsys):
    """Fix pass, B1: a photo whose only export file is an error JXL stays
    exported (its RAW and sidecar are copied, as rc10 did) and the error JXL is
    copied: nothing else of the photo is in the export folders."""
    code, have = select(tmp_path, {
        "DSC_0009.NEF": 100,
        "DSC_0009.xmp": 10,
        "_EXPORT/16B_JXL/DSC_0009_v1_jxlphoto-error.jxl": 500,
        "DSC_0010.NEF": 100,
        "_EXPORT/16B_JXL/DSC_0010_v1_jxlphoto-error.jxl": 501,
        "_EXPORT/WEB/DSC_0010_v1.jpg": 200,
    })
    assert code == 0
    assert {"DSC_0009.NEF", "DSC_0009.xmp", "_EXPORT/16B_JXL/DSC_0009_v1_jxlphoto-error.jxl",
            "DSC_0010.NEF", "_EXPORT/WEB/DSC_0010_v1.jpg"} <= have
    assert "_EXPORT/16B_JXL/DSC_0010_v1_jxlphoto-error.jxl" not in have
    out = capsys.readouterr().out
    assert "+ 1 JXL set aside by jxl-photo copied" in out
    line = next(line for line in out.splitlines()
                if "JXL set aside by jxl-photo (_jxlphoto-error.jxl)" in line)
    assert " 1 " in line and "another format of it is copied" in line


def test_a_master_that_leaves_the_picture_out_brings_its_tiff(tmp_path, capsys):
    code, have = select(tmp_path, {
        "DSC_0004.NEF": 100,
        "_EXPORT/16B_JXL/DSC_0004_v1.jxl": jxl_bytes(*LEFTOUT_MASTER),
        "_EXPORT/TIFF16/DSC_0004_v1.tif": 700,
        "_EXPORT/WEB/DSC_0004_v1.jpg": 200,
        # the TIFF beside its JXL (what round 127 puts there): since rc13 every TIFF of the
        # photo comes along (PB-F item 6; rc11/rc12: only the one beside its JXL)
        "DSC_0005.NEF": 100,
        "_EXPORT/16B_JXL/DSC_0005_v1.jxl": jxl_bytes(*LEFTOUT_MASTER),
        "_EXPORT/16B_JXL/DSC_0005_v1.tif": 701,
        "_EXPORT/TIFF16/DSC_0005_v1.tif": 702,
        # a mark of a kind not known counts as picture
        "DSC_0006.NEF": 100,
        "_EXPORT/16B_JXL/DSC_0006_v1.jxl": jxl_bytes(*MASTER, "jxlphoto-leftout:xyz:abc"),
        "_EXPORT/TIFF16/DSC_0006_v1.tif": 703,
        # metadata only (fix pass, B2): the TIFF comes along too, as the conversion
        # keeps it (the owner's answer (b)); no mark: the JXL stands in, as before
        "DSC_0007.NEF": 100,
        "_EXPORT/16B_JXL/DSC_0007_v1.jxl": jxl_bytes(*MASTER,
                                                     "jxlphoto-leftout:metadata:tifftag-51169"),
        "_EXPORT/TIFF16/DSC_0007_v1.tif": 704,
        "DSC_0008.NEF": 100,
        "_EXPORT/16B_JXL/DSC_0008_v1.jxl": jxl_bytes(*MASTER),
        "_EXPORT/TIFF16/DSC_0008_v1.tif": 705,
    })
    assert code == 0
    assert {"_EXPORT/TIFF16/DSC_0004_v1.tif", "_EXPORT/16B_JXL/DSC_0005_v1.tif",
            "_EXPORT/TIFF16/DSC_0005_v1.tif",
            "_EXPORT/TIFF16/DSC_0006_v1.tif", "_EXPORT/TIFF16/DSC_0007_v1.tif"} <= have
    assert "_EXPORT/WEB/DSC_0004_v1.jpg" not in have            # only TIFFs come along
    assert "_EXPORT/TIFF16/DSC_0008_v1.tif" not in have
    assert {f"_EXPORT/16B_JXL/DSC_000{n}_v1.jxl" for n in range(4, 9)} <= have
    out = capsys.readouterr().out
    assert "+ 5 TIFF, JPEG or PNG copied" in out and "a JXL that leaves part of it out" in out


def test_every_listed_file_is_still_planned_or_counted(tmp_path):
    """The rule of v0.12.1: an error JXL leaves the plan counted; a TIFF that
    comes along leaves the "filtered" count."""
    files = {
        "DSC_0003.NEF": 100,
        "_EXPORT/16B_JXL/DSC_0003_v1_jxlphoto-error.jxl": 500,
        "_EXPORT/TIFF16/DSC_0003_v1.tif": 700,
        "DSC_0004.NEF": 100,
        "_EXPORT/16B_JXL/DSC_0004_v1.jxl": jxl_bytes(*LEFTOUT_MASTER),
        "_EXPORT/TIFF16/DSC_0004_v1.tif": 701,
        "_EXPORT/WEB/DSC_0004_v1.jpg": 200,
    }
    for rel, data in files.items():
        path = tmp_path / EVENT / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else b"x" * data)
    args = sb._build_parser().parse_args(argv_for(tmp_path / "G" / "2019", tmp_path / "d",
                                                  tmp_path, "--dry-run"))
    planned = sb.plan(args)
    stats = planned.stats
    assert (stats.jxlphoto_error_skipped, stats.jxlphoto_error_skipped_bytes) == (1, 500)
    assert (stats.leftout_tiffs, stats.leftout_tiffs_bytes) == (1, 701)
    assert (stats.export_filtered, stats.export_filtered_bytes) == (1, 200)     # the JPEG
    assert len(planned.files) + stats.jxlphoto_error_skipped + stats.export_filtered == len(files)
