"""v0.14.0-rc12, round PB-1b: the six minors of PB-1's last check
(`_AI_tools/photo-backup/261218_PB1_fixcheck_report.md`).

1. A serve answer's not_perfect entry that decides nothing (a metadata finding with
   no mark) is no longer dropped silently: `NOT PERFECT (report only)` in the log, one
   line per file, and a count in the summary. The JXL is kept, as in rc11.
3. A hard kill right after a TIFF set something aside (a kept TIFF whose old JXL left,
   a JXL that replaced a TIFF copy) no longer leaves a catalog that names a file gone
   from the tree (the restore said MISSING_IN_BACKUP): committed at once; what finished
   waits at most CONVERT_COMMIT_S for its rows even when the next file is slow.
4. `KEPT AS TIFF UNFINISHED` says nothing of a TIFF copy (a run stopped before the copy
   left none).
5. An error JXL with no original beside it meets the TIFF of its own name.
6. The checker's tests that stop at whichever kept TIFF comes first, or at the other
   one (`big tag.tif`), and every combination of one photo's exports.

jxl-photo is played by tests/fake_jxlphoto.py."""
import os
import shutil

import pytest

import restore_backup as rb
import selective_backup as sb

from conftest import argv_for, latest_log, make_tree
from test_pb1_jp25 import (BIGTAG, FOLDER, HOSTILE, LAYERED, PLAIN, Killed,  # noqa: F401
                           backed, backup, not_converted, pb, sha, tiff_rel, version)
from test_tiff_jxl import converted, restore_statuses, under
from test_v05 import MASTER, jxl as jxl_bytes


def _only(pb, *keep):
    """Leave in the source only the TIFFs named (and the RAW)."""
    for name in (LAYERED, BIGTAG, PLAIN):
        if name not in keep:
            (pb.src / FOLDER / name).unlink()


def _restored_whole(pb, log_dir, names):
    """The restore right now: exit 0, no MISSING_IN_BACKUP, each TIFF byte for byte."""
    if pb.out.exists():
        shutil.rmtree(pb.out)
    code = rb.main(["--backup", str(pb.dest), "--to", str(pb.out), "--yes"])
    statuses = restore_statuses(log_dir)
    assert "MISSING_IN_BACKUP" not in statuses.values(), statuses
    assert code == 0, statuses
    for name in names:
        assert sha(pb.out / tiff_rel(name)) == sha(pb.src / tiff_rel(name)), name


# ---- 1. a finding without a mark: logged and counted ------------------------------------------
def test_1_a_metadata_finding_without_a_mark_is_logged_and_counted(pb, capsys,
                                                                   photobackup_log_dir):
    make_tree(pb.src, {f"{FOLDER}/noted.tif": "TIFF16 noted NOTPERFECT=metadata_left_out " * 20,
                       f"{FOLDER}/noted marked.tif": "TIFF16 nm LEFTOUT=metadata:exif-blob "
                                                     "NOTPERFECT=metadata_left_out " * 20})
    capsys.readouterr()
    assert backup(pb) == 0
    have = backed(pb.dest)
    assert tiff_rel("noted.tif") + ".jxl" in have and tiff_rel("noted.tif") not in have
    assert tiff_rel("noted marked.tif") in have                     # a mark: kept as TIFF
    log = latest_log(photobackup_log_dir)
    out = capsys.readouterr().out
    line = (f"NOT PERFECT (report only) 2019\\{HOSTILE}\\noted.tif: metadata_left_out: "
            f"metadata_left_out (jxl-photo 9.9.9; no mark: the JXL is kept)")
    if pb.mode == "serve":
        assert line in log
        assert log.count("NOT PERFECT (report only)") == 1      # not the TIFF kept as it is
        assert "JXL kept with a note of jxl-photo: 1 (NOT PERFECT in the log)" in out
    else:           # one call per file has no answer to read: nothing to say
        assert "NOT PERFECT" not in log and "JXL kept with a note" not in out


def test_1_a_clean_answer_says_nothing(pb, capsys, photobackup_log_dir):
    capsys.readouterr()
    assert backup(pb) == 0
    assert "NOT PERFECT" not in latest_log(photobackup_log_dir)
    assert "JXL kept with a note" not in capsys.readouterr().out


# ---- 3. a hard kill right after a file set something aside -------------------------------------
def test_3_a_hard_kill_right_after_a_kept_tiff_restores_whole(pb, monkeypatch,
                                                              photobackup_log_dir):
    """The checker's case `kept`: --reconvert-older keeps the layered TIFF (its copy in
    place, the flattened JXL in versions\\), then a hard kill before the next periodic
    commit. rc11: the catalog still named the moved JXL, the restore said
    MISSING_IN_BACKUP (exit 1)."""
    monkeypatch.setenv("FAKE_JXLPHOTO_NO_LEFTOUT", "1")
    version(monkeypatch, "2.31.2")   # older than the fake's 9.9.9, taken by the minimum (rc13)
    assert backup(pb) == 0
    assert tiff_rel(LAYERED) + ".jxl" in backed(pb.dest)
    monkeypatch.delenv("FAKE_JXLPHOTO_NO_LEFTOUT")
    version(monkeypatch, "9.9.9")
    real_keep, real_commit = sb._keep_as_tiff, sb._Catalog.commit

    def keep(status, *args, **kwargs):
        result = real_keep(status, *args, **kwargs)
        if os.path.basename(status.planned.src) == LAYERED:
            monkeypatch.setattr(sb._Catalog, "commit", lambda self: None)   # nothing more
            raise Killed()
        return result
    monkeypatch.setattr(sb, "_keep_as_tiff", keep)
    with pytest.raises(Killed):
        backup(pb, "--reconvert-older")
    monkeypatch.setattr(sb, "_keep_as_tiff", real_keep)
    monkeypatch.setattr(sb._Catalog, "commit", real_commit)
    assert tiff_rel(LAYERED) + ".jxl" in under(pb.dest, "versions")
    _restored_whole(pb, photobackup_log_dir, (LAYERED, BIGTAG, PLAIN))
    assert backup(pb) == 0
    assert tiff_rel(LAYERED) in backed(pb.dest)
    assert tiff_rel(LAYERED) + ".jxl" not in backed(pb.dest)
    assert tiff_rel(LAYERED) not in under(pb.dest, sb.ORIGINALS_FOLDER)


def _kill_before_the_last_commit(monkeypatch):
    """No periodic commit during the conversions (CONVERT_COMMIT_S and the batch far
    away), and a hard kill when they end, before their last commit."""
    monkeypatch.setattr(sb, "CONVERT_COMMIT_S", 3600)
    monkeypatch.setattr(sb, "FLUSH_BATCH_FILES", 1000)
    real_record, real_commit = sb._record_not_converted, sb._Catalog.commit

    def record(*args, **kwargs):
        monkeypatch.setattr(sb._Catalog, "commit", lambda self: None)
        raise Killed()
    monkeypatch.setattr(sb, "_record_not_converted", record)

    def put_back():
        monkeypatch.setattr(sb, "_record_not_converted", real_record)
        monkeypatch.setattr(sb._Catalog, "commit", real_commit)
    return put_back


def test_3_a_hard_kill_after_a_jxl_replaced_a_tiff_copy_restores_whole(pb, monkeypatch,
                                                                       photobackup_log_dir):
    """The other place that finishes a file the same way: a JXL put in place, then the
    TIFF copy it replaces moved to originals\\. rc11 committed that only at the next
    periodic commit: killed before it, the catalog named the TIFF copy that had left."""
    _only(pb, PLAIN)
    assert backup(pb, "--no-convert") == 0              # a plain TIFF copy is there
    assert tiff_rel(PLAIN) in backed(pb.dest)
    put_back = _kill_before_the_last_commit(monkeypatch)
    with pytest.raises(Killed):
        backup(pb)
    put_back()
    assert tiff_rel(PLAIN) in under(pb.dest, sb.ORIGINALS_FOLDER)
    _restored_whole(pb, photobackup_log_dir, (PLAIN,))
    assert backup(pb) == 0
    assert tiff_rel(PLAIN) + ".jxl" in backed(pb.dest) and tiff_rel(PLAIN) not in backed(pb.dest)


def test_3_a_hard_kill_after_a_reconverted_tiff_restores_whole(pb, monkeypatch,
                                                               photobackup_log_dir):
    """A JXL of an older jxl-photo made again (--reconvert-older): the old group leaves
    as the new one takes its place; killed before the next periodic commit."""
    _only(pb, PLAIN)
    version(monkeypatch, "2.31.2")   # older than the fake's 9.9.9, taken by the minimum (rc13)
    assert backup(pb) == 0
    version(monkeypatch, "9.9.9")
    put_back = _kill_before_the_last_commit(monkeypatch)
    with pytest.raises(Killed):
        backup(pb, "--reconvert-older")
    put_back()
    _restored_whole(pb, photobackup_log_dir, (PLAIN,))
    assert {row[3] for row in converted(pb.dest).values()} == {"jxl-photo 9.9.9"}


def test_3_a_finished_file_waits_no_longer_than_convert_commit_s(pb, monkeypatch):
    """A TIFF placed while the next one takes long: its rows are on the disk within
    CONVERT_COMMIT_S, not only when the slow one ends (rc11: at the slow one's end)."""
    _only(pb)
    make_tree(pb.src, {f"{FOLDER}/a fast.tif": "TIFF16 fast " * 40,
                       f"{FOLDER}/b slow.tif": "TIFF16 slow " * 40})
    monkeypatch.setenv("FAKE_JXLPHOTO_SLEEP", "6")
    monkeypatch.setenv("FAKE_JXLPHOTO_SLEEP_ONLY", "slow")
    monkeypatch.setattr(sb, "CONVERT_COMMIT_S", 2)
    monkeypatch.setattr(sb, "FLUSH_BATCH_FILES", 1000)
    from test_convert_commit import committed_groups
    real = sb._place_group
    seen = {}

    def place(status, *args, **kwargs):
        seen[os.path.basename(status.planned.src)] = committed_groups(pb.dest)
        return real(status, *args, **kwargs)
    monkeypatch.setattr(sb, "_place_group", place)
    assert backup(pb) == 0
    assert seen == {"a fast.tif": 0, "b slow.tif": 1}, seen


# ---- 4. KEPT AS TIFF UNFINISHED: no claim about a copy ----------------------------------------
def _stopped_before_the_copy(pb, monkeypatch):
    """--reconvert-older killed right after the JP-25 row of the layered TIFF was
    committed, before its copy: no TIFF copy, the flattened JXL current."""
    monkeypatch.setenv("FAKE_JXLPHOTO_NO_LEFTOUT", "1")
    version(monkeypatch, "2.31.2")   # older than the fake's 9.9.9, taken by the minimum (rc13)
    assert backup(pb) == 0
    monkeypatch.delenv("FAKE_JXLPHOTO_NO_LEFTOUT")
    version(monkeypatch, "9.9.9")
    real_copy, real_commit = sb._copy_as_is, sb._Catalog.commit

    def copy_as_is(status, *args, **kwargs):
        if os.path.basename(status.planned.src) == LAYERED:
            monkeypatch.setattr(sb._Catalog, "commit", lambda self: None)
            raise Killed()
        return real_copy(status, *args, **kwargs)
    monkeypatch.setattr(sb, "_copy_as_is", copy_as_is)
    with pytest.raises(Killed):
        backup(pb, "--reconvert-older")
    monkeypatch.setattr(sb, "_copy_as_is", real_copy)
    monkeypatch.setattr(sb._Catalog, "commit", real_commit)
    have = backed(pb.dest)
    assert tiff_rel(LAYERED) not in have and tiff_rel(LAYERED) + ".jxl" in have
    assert tiff_rel(LAYERED) in not_converted(pb.dest)


def test_4_unfinished_without_a_copy_says_nothing_of_one(pb, monkeypatch, capsys,
                                                         photobackup_log_dir):
    _stopped_before_the_copy(pb, monkeypatch)
    capsys.readouterr()
    assert backup(pb, "--no-convert") == 0
    log = latest_log(photobackup_log_dir)
    out = capsys.readouterr().out
    assert (f"KEPT AS TIFF UNFINISHED 2019\\{HOSTILE}\\{LAYERED}: kept as TIFF (JP-25) by an "
            f"earlier run that stopped before it was finished; no TIFF copy of it is set aside "
            f"in this run") in log
    assert ("1 TIFF kept as TIFF by an earlier run that stopped before it was finished: no "
            "TIFF copy of it is set aside in this run (KEPT AS TIFF UNFINISHED in the log)"
            ) in out            # rc13 (m4 of PB-1b's check): "it" for one file
    assert "TIFF copy stays" not in out + log and "both stay" not in log
    assert tiff_rel(LAYERED) + ".jxl" in backed(pb.dest)          # nothing left
    capsys.readouterr()
    assert backup(pb) == 0                                         # with jxl-photo: finished
    log = latest_log(photobackup_log_dir)
    assert (f"KEPT AS TIFF UNFINISHED 2019\\{HOSTILE}\\{LAYERED}: kept as TIFF (JP-25) by an "
            f"earlier run that stopped before it was finished; made again in this run") in log
    assert ("1 TIFF kept as TIFF by an earlier run that stopped before it was finished: made "
            "again in this run (KEPT AS TIFF UNFINISHED in the log)") in capsys.readouterr().out
    have = backed(pb.dest)
    assert tiff_rel(LAYERED) in have and tiff_rel(LAYERED) + ".jxl" not in have
    assert sha(pb.dest / tiff_rel(LAYERED)) == sha(pb.src / tiff_rel(LAYERED))
    assert tiff_rel(LAYERED) not in under(pb.dest, sb.ORIGINALS_FOLDER)


# ---- 5. an error JXL without an original beside it ----------------------------------------------
EVENT = f"G/2019/{HOSTILE}"


def _plan(tmp_path, files):
    for rel, data in files.items():
        path = tmp_path / EVENT / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else b"x" * data)
    args = sb._build_parser().parse_args(argv_for(tmp_path / "G" / "2019", tmp_path / "d",
                                                  tmp_path, "--dry-run",
                                                  "--export-formats", "jxl>tif>jpg"))
    planned = sb.plan(args)
    return {os.path.basename(item.src) for item in planned.files}, planned.stats


def test_5_an_error_jxl_without_an_original_meets_its_tiff(tmp_path):
    """The checker's test_b1_no_original_beside_the_exports, with the right count: the
    error JXL of SCAN_0010 is set aside (its TIFF is copied); the one of SCAN_0011, which
    has nothing else, is copied."""
    names, stats = _plan(tmp_path, {"_EXPORT/16B_JXL/SCAN_0010_jxlphoto-error.jxl": 500,
                                    "_EXPORT/TIFF16/SCAN_0010.tif": 700,
                                    "_EXPORT/16B_JXL/SCAN_0011_jxlphoto-error.jxl": 300})
    assert "SCAN_0010.tif" in names and "SCAN_0010_jxlphoto-error.jxl" not in names
    assert "SCAN_0011_jxlphoto-error.jxl" in names
    assert (stats.jxlphoto_error_skipped, stats.jxlphoto_error_skipped_bytes) == (1, 500)
    assert (stats.jxlphoto_error_copied, stats.jxlphoto_error_copied_bytes) == (1, 300)


# ---- 6. the checker's tests (261218_PB1_fixcheck_scripts/test_pb1_fixcheck.py) ------------------
def _stopped_reconvert_then_plain(pb, monkeypatch, which):
    """Two TIFFs kept as flattened JXL by a jxl-photo without the mark; then
    --reconvert-older stopped by Ctrl+C at the catalog write of the kept TIFF `which`
    (None: whichever comes first), then two plain runs. Returns where it stopped."""
    monkeypatch.setenv("FAKE_JXLPHOTO_NO_LEFTOUT", "1")      # an older jxl-photo: no mark
    version(monkeypatch, "2.31.2")   # older than the fake's 9.9.9, taken by the minimum (rc13)
    assert backup(pb) == 0
    assert {tiff_rel(LAYERED) + ".jxl", tiff_rel(BIGTAG) + ".jxl"} <= backed(pb.dest)
    monkeypatch.delenv("FAKE_JXLPHOTO_NO_LEFTOUT")
    version(monkeypatch, "9.9.9")
    inside = []
    stopped = []
    real_keep, real_upsert = sb._keep_as_tiff, sb._Catalog.upsert

    def keep(*args, **kwargs):
        inside.append(True)
        try:
            return real_keep(*args, **kwargs)
        finally:
            inside.pop()

    def upsert(self, *args, **kwargs):
        result = real_upsert(self, *args, **kwargs)
        name = os.path.basename(args[0].src)
        if inside and not stopped and (which is None or name == which):
            stopped.append(name)
            raise KeyboardInterrupt
        return result
    monkeypatch.setattr(sb, "_keep_as_tiff", keep)
    monkeypatch.setattr(sb._Catalog, "upsert", upsert)
    assert backup(pb, "--reconvert-older") == 130
    monkeypatch.setattr(sb, "_keep_as_tiff", real_keep)
    monkeypatch.setattr(sb._Catalog, "upsert", real_upsert)
    assert backup(pb) == 0                                    # the next scheduled run
    assert backup(pb) == 0
    return stopped


def _every_reached_tiff_is_kept(pb):
    """Each kept TIFF the stopped run reached (it has its JP-25 row) is in place with
    the source's bytes, has no current JXL and is not in originals\\; one it did not
    reach is still its old JXL (the state before the run)."""
    have = backed(pb.dest)
    rows = not_converted(pb.dest)
    originals = under(pb.dest, sb.ORIGINALS_FOLDER)
    reached = 0
    for name in (LAYERED, BIGTAG):
        assert tiff_rel(name) not in originals, f"{name} went to originals"
        if tiff_rel(name) in rows:
            reached += 1
            assert tiff_rel(name) in have, f"{name}: its TIFF copy is not in place"
            assert tiff_rel(name) + ".jxl" not in have, f"{name}: the flattened JXL is current"
            assert sha(pb.dest / tiff_rel(name)) == sha(pb.src / tiff_rel(name))
        else:
            assert tiff_rel(name) + ".jxl" in have          # not reached: as before the run
    assert reached >= 1


@pytest.mark.parametrize("attempt", range(3))
def test_6_ctrl_c_at_the_first_kept_tiff_whichever_it_is(pb, monkeypatch, attempt):
    _stopped_reconvert_then_plain(pb, monkeypatch, None)
    _every_reached_tiff_is_kept(pb)


def test_6_ctrl_c_at_the_metadata_kept_tiff(pb, monkeypatch):
    assert _stopped_reconvert_then_plain(pb, monkeypatch, BIGTAG) == [BIGTAG]
    _every_reached_tiff_is_kept(pb)
    assert tiff_rel(BIGTAG) in not_converted(pb.dest)


def test_6_ctrl_c_any_then_reconvert_older_again_keeps_both(pb, monkeypatch):
    """After the stop and the plain runs, one more --reconvert-older reaches the TIFF
    the stopped run did not: both kept, nothing in originals."""
    _stopped_reconvert_then_plain(pb, monkeypatch, None)
    assert backup(pb, "--reconvert-older") == 0
    have = backed(pb.dest)
    for name in (LAYERED, BIGTAG):
        assert tiff_rel(name) in have and tiff_rel(name) + ".jxl" not in have
        assert tiff_rel(name) not in under(pb.dest, sb.ORIGINALS_FOLDER)


# B1 + B2 together: every combination of the export files of one photo, jxl>tif>jpg.
# Nothing of the photo may be missing: its RAW whenever it has any export file; its TIFF
# when no unmarked JXL stands in for it; the error JXL when nothing else is there.
KINDS = ("error", "marked_pic", "marked_meta", "plain_jxl", "tif", "jpg")


@pytest.mark.parametrize("mask", range(1, 1 << len(KINDS)))
def test_6_b1_b2_every_combination(tmp_path, mask):
    have = [kind for bit, kind in enumerate(KINDS) if mask >> bit & 1]
    files = {"DSC_0001.NEF": b"r" * 100}
    if "error" in have:
        files["_EXPORT/16B_JXL/DSC_0001_v1_jxlphoto-error.jxl"] = b"e" * 300
    if "marked_pic" in have:
        files["_EXPORT/16B_JXL/DSC_0001_v1.jxl"] = jxl_bytes(
            *MASTER, "jxlphoto-leftout:picture:photoshop-layers")
    if "marked_meta" in have:
        files["_EXPORT/16B_JXL/DSC_0001_v2.jxl"] = jxl_bytes(
            *MASTER, "jxlphoto-leftout:metadata:tifftag-51169")
    if "plain_jxl" in have:
        files["_EXPORT/16B_JXL/DSC_0001_v3.jxl"] = jxl_bytes(*MASTER)
    if "tif" in have:
        files["_EXPORT/TIFF16/DSC_0001_v1.tif"] = b"t" * 700
    if "jpg" in have:
        files["_EXPORT/WEB/DSC_0001_v1.jpg"] = b"j" * 200
    names, stats = _plan(tmp_path, files)
    assert "DSC_0001.NEF" in names, (have, names)
    jxls = {"marked_pic", "marked_meta", "plain_jxl"} & set(have)
    if "tif" in have and (not jxls or jxls & {"marked_pic", "marked_meta"}):
        assert "DSC_0001_v1.tif" in names, (have, names)
    if have == ["error"]:
        assert "DSC_0001_v1_jxlphoto-error.jxl" in names
    if "error" in have and len(have) > 1:
        assert "DSC_0001_v1_jxlphoto-error.jxl" not in names, (have, names)
    assert (len(names) + stats.jxlphoto_error_skipped + stats.export_filtered
            == len(files)), (have, names)
