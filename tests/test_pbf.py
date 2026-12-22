"""v0.14.0-rc13, round PB-F (plan `_AI_tools/photo-backup/261219_PBF_plan.md`): the last
round before v0.14.0.

- m2: `_copy_as_is` commits the copy's row before the old JXL group's pages leave: a hard
  stop between two pages (K5) or after the last one (K6) leaves the copy in the committed
  catalog, and a restore made right after gives the TIFF back byte for byte.
- m5: `--no-convert` commits after a file with an old group (its test).
- m4: the docs' sentence about a kill, and "it" for one file in KEPT AS TIFF UNFINISHED.
- item 5 (JP-26): a file jxl-photo 2.31.2-dev5 leaves out on purpose (an original it copied
  beside a JXL) is copied as it is, exit 0, LEFT OUT BY JXL-PHOTO, not asked again; a single
  call asks for --summary-json to read it; a jxl-photo older than dev5, or any other shape,
  stays a failed conversion (fail closed).

jxl-photo is played by tests/fake_jxlphoto.py, serve mode and one call per file."""
import os
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

import restore_backup as rb
import selective_backup as sb

from conftest import argv_for, latest_log, make_tree, row_count
from test_pb1_jp25 import (BIGTAG, FOLDER, HOSTILE, LAYERED, PLAIN, Killed,  # noqa: F401
                           backed, backup, not_converted, pb, sha, tiff_rel, version)
from test_tiff_jxl import converted, newest_csv, under

ROOT = Path(__file__).resolve().parents[1]
OLDER = "2.31.2"            # a jxl-photo the minimum takes, older than the fake's own 9.9.9
MULTI = "multi [p2] 50%.tif"
MULTI3 = "multi [p3] 50%.tif"
NEXT = "z next [1].tif"


def _only(pb, *keep):
    """Leave in the source only the TIFFs named (and the RAW)."""
    for name in (LAYERED, BIGTAG, PLAIN):
        if name not in keep:
            (pb.src / FOLDER / name).unlink()


def _restore(pb, log_dir):
    """The restore right now: (exit code, [(rel, status)] of its CSV; a TIFF kept as JXL
    and its plain copy are two lines of the same rel)."""
    if pb.out.exists():
        shutil.rmtree(pb.out)
    code = rb.main(["--backup", str(pb.dest), "--to", str(pb.out), "--yes"])
    rows = [(row["rel"].replace("\\", "/"), row["status"])
            for row in newest_csv(log_dir, "restore")]
    return code, rows


def _missing(rows):
    return sorted(rel for rel, status in rows if status == "MISSING_IN_BACKUP")


def _jxl_rels(pb, name):
    """The rels of the JXL group of a TIFF in the catalog."""
    return sorted(key for key, row in converted(pb.dest).items()
                  if row[0].casefold() == tiff_rel(name).casefold())


def _flattened(pb, monkeypatch, *names):
    """Every TIFF named kept as a flattened JXL group by an older jxl-photo that
    writes no mark; then the fake is the current one again."""
    monkeypatch.setenv("FAKE_JXLPHOTO_NO_LEFTOUT", "1")
    version(monkeypatch, OLDER)
    assert backup(pb) == 0
    for name in names:
        assert tiff_rel(name) + ".jxl" in backed(pb.dest), name
    monkeypatch.delenv("FAKE_JXLPHOTO_NO_LEFTOUT")
    version(monkeypatch, "9.9.9")


def _kill_at(monkeypatch, name, page, after=False):
    """A hard kill in _copy_as_is of the TIFF `name` when the page `page` (0 = the first)
    of its old group is about to leave (`after`: once it has left): nothing more is
    committed. Returns the function that puts everything back."""
    real_retire, real_commit = sb._retire_file, sb._Catalog.commit
    seen = []

    def retire(dest, stamp, rel, *args, **kwargs):
        mine = os.path.basename(rel).casefold().startswith(os.path.splitext(name)[0].casefold())
        if mine and rel.casefold().endswith(".jxl"):
            seen.append(rel)
            if not after and len(seen) - 1 == page:
                monkeypatch.setattr(sb._Catalog, "commit", lambda self: None)
                raise Killed()
            result = real_retire(dest, stamp, rel, *args, **kwargs)
            if after and len(seen) - 1 == page:
                monkeypatch.setattr(sb._Catalog, "commit", lambda self: None)
                raise Killed()
            return result
        return real_retire(dest, stamp, rel, *args, **kwargs)
    monkeypatch.setattr(sb, "_retire_file", retire)

    def put_back():
        monkeypatch.setattr(sb, "_retire_file", real_retire)
        monkeypatch.setattr(sb._Catalog, "commit", real_commit)
    return put_back


def _copy_restores(pb, log_dir, name):
    """The restore right after the stop: the TIFF byte for byte (its copy RESTORED). The
    old group that had lost a page was made from the very same bytes: NOT_NEEDED, exit 0
    (rc14, PB-2a state R5; until rc13 MISSING_IN_BACKUP and exit 1 for a photo that came
    back whole)."""
    code, rows = _restore(pb, log_dir)
    assert sha(pb.out / tiff_rel(name)) == sha(pb.src / tiff_rel(name)), rows
    assert (tiff_rel(name), "RESTORED") in rows, rows
    assert not _missing(rows), rows
    assert [rel for rel, status in rows if status == "NOT_NEEDED"] == [tiff_rel(name) + ".jxl"]
    assert code == 0


def verify(env, how="full"):
    return sb.main(argv_for(env.src / "2019", env.dest, env.src, "--unexported", "copy",
                            "--export-formats", "all", "--tiff", "jxl", "--jpeg", "jxl",
                            "--verify", how))


def _mended(pb, log_dir, name):
    """Two plain runs and a full verify: the TIFF as it is, no JXL of it; the restore whole."""
    assert backup(pb) == 0
    assert backup(pb) == 0
    have = backed(pb.dest)
    assert tiff_rel(name) in have and not _jxl_rels(pb, name)
    assert not [rel for rel in have if rel.startswith(tiff_rel(os.path.splitext(name)[0]))
                and rel.endswith(".jxl")]
    assert verify(pb) == 0
    code, rows = _restore(pb, log_dir)
    assert code == 0, rows
    assert sha(pb.out / tiff_rel(name)) == sha(pb.src / tiff_rel(name))


# ---- m2: the copy's row before the old group's pages leave (plan 3.1, table C) ---------------------
def _layered_multipage(pb, name=MULTI, pages=2):
    make_tree(pb.src, {f"{FOLDER}/{name}":
                       f"TIFF16 multi PAGES={pages} LEFTOUT=picture:photoshop-layers " * 30})


@pytest.mark.parametrize("where", ["K5", "K6"])
def test_m2_a_kill_between_the_old_pages_restores_the_tiff(pb, monkeypatch, where,
                                                           photobackup_log_dir):
    """--reconvert-older keeps a layered 2-page TIFF whose flattened group an older
    jxl-photo made; a hard kill after its first old page left (K5) or after the last
    (K6). rc12: the copy's row was not committed, the restore gave nothing of the photo."""
    _only(pb)
    _layered_multipage(pb)
    _flattened(pb, monkeypatch, MULTI)
    pages = _jxl_rels(pb, MULTI)
    assert len(pages) == 2
    put_back = _kill_at(monkeypatch, MULTI, 0 if where == "K5" else 1, after=True)
    with pytest.raises(Killed):
        backup(pb, "--reconvert-older")
    put_back()
    _copy_restores(pb, photobackup_log_dir, MULTI)
    _mended(pb, photobackup_log_dir, MULTI)


def test_m2_a_one_page_group_killed_after_its_page_left_restores_the_tiff(
        pb, monkeypatch, photobackup_log_dir):
    _only(pb, LAYERED)
    _flattened(pb, monkeypatch, LAYERED)
    pages = _jxl_rels(pb, LAYERED)
    put_back = _kill_at(monkeypatch, LAYERED, 0, after=True)
    with pytest.raises(Killed):
        backup(pb, "--reconvert-older")
    put_back()
    _copy_restores(pb, photobackup_log_dir, LAYERED)
    _mended(pb, photobackup_log_dir, LAYERED)


def test_m2_three_pages_killed_between_the_second_and_the_third(pb, monkeypatch,
                                                                photobackup_log_dir):
    _only(pb)
    _layered_multipage(pb, MULTI3, 3)
    _flattened(pb, monkeypatch, MULTI3)
    pages = _jxl_rels(pb, MULTI3)
    assert len(pages) == 3
    put_back = _kill_at(monkeypatch, MULTI3, 1, after=True)
    with pytest.raises(Killed):
        backup(pb, "--reconvert-older")
    put_back()
    _copy_restores(pb, photobackup_log_dir, MULTI3)
    _mended(pb, photobackup_log_dir, MULTI3)


def test_m2_the_copy_is_committed_before_the_first_page_leaves(pb, monkeypatch,
                                                               photobackup_log_dir):
    """K4: a hard kill right after the new commit, before the first page leaves. The
    restore of that state is m1 (PB-2: CONFLICT, maybe the flattened TIFF): not asserted.
    The catalog holds the copy's row and the whole old group; the next plain run mends."""
    _only(pb)
    _layered_multipage(pb)
    _flattened(pb, monkeypatch, MULTI)
    pages = _jxl_rels(pb, MULTI)
    put_back = _kill_at(monkeypatch, MULTI, 0)
    with pytest.raises(Killed):
        backup(pb, "--reconvert-older")
    put_back()
    rows = {rel.replace("\\", "/").casefold() for (rel,) in sb_rows(pb.dest)}
    assert tiff_rel(MULTI).casefold() in rows and set(pages) <= rows
    _mended(pb, photobackup_log_dir, MULTI)


def sb_rows(dest):
    connection = sqlite3.connect(str(Path(dest) / sb.CATALOG_FOLDER / "catalog.sqlite"))
    try:
        return connection.execute("SELECT rel FROM files").fetchall()
    finally:
        connection.close()


@pytest.mark.parametrize("where", ["K5", "K6"])
def test_m2_a_failed_conversion_of_a_changed_tiff_killed_between_pages(
        pb, monkeypatch, where, photobackup_log_dir):
    """The same for a changed TIFF whose conversion fails (--update-changed): its old
    2-page group leaves after the copy; killed between or after the pages."""
    _only(pb)
    make_tree(pb.src, {f"{FOLDER}/{MULTI}": "TIFF16 plain multi PAGES=2 " * 30})
    assert backup(pb) == 0
    pages = _jxl_rels(pb, MULTI)
    assert len(pages) == 2
    path = pb.src / FOLDER / MULTI
    path.write_bytes(path.read_bytes() + b" edited PAGES=2")
    monkeypatch.setenv("FAKE_JXLPHOTO_FAIL", "exit")
    put_back = _kill_at(monkeypatch, MULTI, 0 if where == "K5" else 1, after=True)
    with pytest.raises(Killed):
        backup(pb, "--update-changed")
    put_back()
    monkeypatch.delenv("FAKE_JXLPHOTO_FAIL")
    code, rows = _restore(pb, photobackup_log_dir)
    assert sha(pb.out / tiff_rel(MULTI)) == sha(path), rows
    # rc14 (PB-2a, state R5b): the old group is of the older version, part of it gone
    assert not _missing(rows) and code == 1, rows
    assert [rel for rel, status in rows if status == "OTHER_VERSION"] == [tiff_rel(MULTI) + ".jxl"]
    assert backup(pb, "--update-changed") == 0
    assert tiff_rel(MULTI) + ".jxl" in backed(pb.dest)
    code, rows = _restore(pb, photobackup_log_dir)
    assert code == 0, rows
    assert sha(pb.out / tiff_rel(MULTI)) == sha(path)


def test_m2_ctrl_c_between_the_pages_restores_the_tiff(pb, monkeypatch, photobackup_log_dir):
    """Ctrl+C instead of a hard stop, between the two pages: the run ends (130); what it
    committed restores the TIFF; the next plain run finishes."""
    _only(pb)
    _layered_multipage(pb)
    _flattened(pb, monkeypatch, MULTI)
    real = sb._retire_file
    seen = []

    def retire(dest, stamp, rel, *args, **kwargs):
        result = real(dest, stamp, rel, *args, **kwargs)
        if os.path.basename(rel).startswith("multi [p2]") and not seen:
            seen.append(rel)
            raise KeyboardInterrupt
        return result
    monkeypatch.setattr(sb, "_retire_file", retire)
    assert backup(pb, "--reconvert-older") in (1, 130)
    monkeypatch.setattr(sb, "_retire_file", real)
    code, rows = _restore(pb, photobackup_log_dir)
    assert sha(pb.out / tiff_rel(MULTI)) == sha(pb.src / tiff_rel(MULTI)), rows
    _mended(pb, photobackup_log_dir, MULTI)


def test_m2_an_old_page_in_use_between_the_pages(pb, monkeypatch, photobackup_log_dir):
    """The second old page cannot leave (in use): exit 1; the copy and its row are in
    the backup; the restore gives the TIFF back; a later run moves the page once free."""
    _only(pb)
    _layered_multipage(pb)
    _flattened(pb, monkeypatch, MULTI)
    real = sb._retire_file
    seen = []

    def retire(dest, stamp, rel, *args, **kwargs):
        if os.path.basename(rel).startswith("multi [p2]") and rel.endswith(".jxl"):
            seen.append(rel)
            if len(seen) == 2:
                raise PermissionError(13, "the file is in use (test)")
        return real(dest, stamp, rel, *args, **kwargs)
    monkeypatch.setattr(sb, "_retire_file", retire)
    assert backup(pb, "--reconvert-older") == 1
    monkeypatch.setattr(sb, "_retire_file", real)
    assert tiff_rel(MULTI) in backed(pb.dest)
    code, rows = _restore(pb, photobackup_log_dir)
    assert sha(pb.out / tiff_rel(MULTI)) == sha(pb.src / tiff_rel(MULTI)), rows
    _mended(pb, photobackup_log_dir, MULTI)


# ---- m5: --no-convert commits after a file with an old group (plan 3.3) ----------------------------
def test_m5_no_convert_commits_after_a_changed_tiff_with_an_old_group(pb, monkeypatch,
                                                                      photobackup_log_dir):
    """A changed TIFF whose old group is in the backup, --no-convert --update-changed, a
    hard stop when the next file starts: the copy and the old group's leaving are on the
    disk (the clause `or status.old_outputs or status.replaces` of
    _copy_without_conversion; without it the restore says MISSING_IN_BACKUP)."""
    _only(pb, PLAIN)
    assert backup(pb) == 0
    assert tiff_rel(PLAIN) + ".jxl" in backed(pb.dest)
    path = pb.src / FOLDER / PLAIN
    path.write_bytes(path.read_bytes() + b" edited")
    make_tree(pb.src, {f"{FOLDER}/{NEXT}": "TIFF16 next " * 40})
    real_copy, real_commit = sb._copy_as_is, sb._Catalog.commit
    monkeypatch.setattr(sb, "FLUSH_BATCH_FILES", 1000)

    def copy_as_is(status, *args, **kwargs):
        if os.path.basename(status.planned.src) == NEXT:
            monkeypatch.setattr(sb._Catalog, "commit", lambda self: None)
            raise Killed()
        return real_copy(status, *args, **kwargs)
    monkeypatch.setattr(sb, "_copy_as_is", copy_as_is)
    with pytest.raises(Killed):
        backup(pb, "--no-convert", "--update-changed")
    monkeypatch.setattr(sb, "_copy_as_is", real_copy)
    monkeypatch.setattr(sb._Catalog, "commit", real_commit)
    assert tiff_rel(PLAIN) + ".jxl" in under(pb.dest, "versions")
    code, rows = _restore(pb, photobackup_log_dir)
    assert not _missing(rows) and code == 0, rows
    assert sha(pb.out / tiff_rel(PLAIN)) == sha(path)


def test_m5_no_convert_adopts_a_current_copy_and_the_old_group_leaves(pb, monkeypatch,
                                                                      photobackup_log_dir):
    """The adopt branch of _copy_as_is: the changed TIFF's copy is already in the backup
    (put there by hand: the same size and date), its old group leaves after the commit."""
    _only(pb, PLAIN)
    assert backup(pb) == 0
    path = pb.src / FOLDER / PLAIN
    path.write_bytes(path.read_bytes() + b" edited")
    shutil.copy2(path, pb.dest / tiff_rel(PLAIN))
    make_tree(pb.src, {f"{FOLDER}/{NEXT}": "TIFF16 next " * 40})
    real_copy, real_commit = sb._copy_as_is, sb._Catalog.commit

    def copy_as_is(status, *args, **kwargs):
        if os.path.basename(status.planned.src) == NEXT:
            monkeypatch.setattr(sb._Catalog, "commit", lambda self: None)
            raise Killed()
        return real_copy(status, *args, **kwargs)
    monkeypatch.setattr(sb, "_copy_as_is", copy_as_is)
    with pytest.raises(Killed):
        backup(pb, "--no-convert", "--update-changed")
    monkeypatch.setattr(sb, "_copy_as_is", real_copy)
    monkeypatch.setattr(sb._Catalog, "commit", real_commit)
    assert "KEPT 2019" in latest_log(photobackup_log_dir)
    code, rows = _restore(pb, photobackup_log_dir)
    assert not _missing(rows) and code == 0, rows
    assert sha(pb.out / tiff_rel(PLAIN)) == sha(path)


# ---- m4: the sentences (plan 3.2) ----------------------------------------------------------------
def test_m4_the_docs_say_what_a_kill_leaves():
    reruns = (ROOT / "docs" / "reruns_and_moves.md").read_text(encoding="utf-8")
    flat = " ".join(reruns.split())
    assert "a kill never leaves a catalog that names a file already moved" not in flat
    assert ("a kill **after** such a TIFF never leaves a catalog that names a file already "
            "moved") in flat
    assert "its copy is in the catalog before its old JXL starts to leave" in flat
    assert "The next backup run mends both." in flat
    agents = " ".join((ROOT / "AGENTS.md").read_text(encoding="utf-8").split())
    assert "a kill never leaves a committed catalog naming a file that has left" not in agents
    assert ("a kill **after a finished file** never leaves a committed catalog naming a file "
            "that has left") in agents
    limits = " ".join((ROOT / "docs" / "tiff_to_jxl.md").read_text(encoding="utf-8").split())
    assert "### Known limitation: a restore right after a stop inside one TIFF" in limits


def _unfinished_rows(pb, names):
    """A JP-25 row for each TIFF named, as a run stopped before its copy leaves it."""
    rows = converted(pb.dest)
    connection = sqlite3.connect(str(Path(pb.dest) / sb.CATALOG_FOLDER / "catalog.sqlite"))
    try:
        for name in names:
            rel = tiff_rel(name).replace("/", "\\")
            stat = os.stat(pb.src / FOLDER / name)
            settings = rows[(tiff_rel(name) + ".jxl").casefold()][4]
            connection.execute(
                "INSERT OR REPLACE INTO not_converted(key, rel, size, mtime_ns, tool, settings, "
                "reason, failures, last_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (rel.casefold(), rel, stat.st_size, sb._db_ns(stat.st_mtime_ns),
                 "jxl-photo 9.9.9", settings, sb._KEPT_AS_TIFF_REASON + "test (photoshop-layers)",
                 1, datetime.now().isoformat(timespec="seconds")))
        connection.commit()
    finally:
        connection.close()


@pytest.mark.parametrize("count", [1, 2])
def test_m4_unfinished_says_it_for_one_file_and_them_for_more(pb, monkeypatch, capsys, count):
    names = (LAYERED, BIGTAG)[:count]
    _only(pb, *names)
    _flattened(pb, monkeypatch, *names)
    _unfinished_rows(pb, names)
    capsys.readouterr()
    assert backup(pb, "--no-convert") == 0
    out = capsys.readouterr().out
    word = "it" if count == 1 else "them"
    assert (f"{count} TIFF kept as TIFF by an earlier run that stopped before it was finished: "
            f"no TIFF copy of {word} is set aside in this run (KEPT AS TIFF UNFINISHED in the "
            f"log)") in out, out


# ---- item 5: a file jxl-photo leaves out on purpose (JP-26, plan 3.5, table B) ---------------------
SENT_TIFF = "sent a [1] 50%off.tif"             # the original jxl-photo copied beside a JXL
SENT_JPEG = "sent c [1].jpeg"
SENT_TIFF_REL = f"{FOLDER}/JXL/{SENT_TIFF}"
SENT_JPEG_REL = f"{FOLDER}/JXLJ/{SENT_JPEG}"


def _sent(pb, monkeypatch):
    """The layered TIFF, the plain TIFF and two copies jxl-photo made earlier (a TIFF in
    JXL\\ and a JPEG in JXLJ\\), which the fake leaves out of the run on purpose."""
    _only(pb, LAYERED, PLAIN)
    make_tree(pb.src, {SENT_TIFF_REL: "TIFF16 a sent copy " * 40,
                       SENT_JPEG_REL: b"\xff\xd8a sent CMYK JPEG" * 30})
    monkeypatch.setenv("FAKE_JXLPHOTO_LEFT_OUT", "sent ")
    for name in ("FAKE_JXLPHOTO_LEFT_OUT_SILENT", "FAKE_JXLPHOTO_LEFT_OUT_AS"):
        monkeypatch.delenv(name, raising=False)


def run(pb, *extra):
    return backup(pb, "--jpeg", "jxl", *extra)


def asked(pb, name):
    """How many encodes or transcodes to JXL of the file `name` jxl-photo was asked for."""
    import json
    if not pb.calls.exists():
        return 0
    count = 0
    for path in pb.calls.glob("*.json"):
        call = json.loads(path.read_text(encoding="utf-8"))
        if (call[0] in ("encode", "transcode") and call[1] != "--version"
                and "--format" not in call and os.path.basename(call[1]) == name):
            count += 1
    return count


def _win(rel):
    return rel.replace("/", "\\")


def test_jp26_a_file_left_out_on_purpose_is_copied_as_it_is_exit_0(pb, monkeypatch, capsys,
                                                                   photobackup_log_dir):
    _sent(pb, monkeypatch)
    capsys.readouterr()
    assert run(pb) == 0
    log = latest_log(photobackup_log_dir)
    out = capsys.readouterr().out
    have = backed(pb.dest)
    for rel in (SENT_TIFF_REL, SENT_JPEG_REL):
        assert rel in have and rel + ".jxl" not in have, rel
        assert sha(pb.dest / rel) == sha(pb.src / rel)
        assert (f"LEFT OUT BY JXL-PHOTO {_win(rel)}: jxl-photo leaves it out on purpose: this "
                f"toolkit copied the original of ") in log
        assert f"; give it another name (jxl-photo 9.9.9, JP-26); copied as it is" not in log
        assert f"COPY {_win(rel)} (as it is: jxl-photo leaves it out on purpose, JP-26)" in log
    assert "another name (jxl-photo 9.9.9, JP-26); copied as it is" in log
    assert "CONVERT FAILED" not in log
    assert f"KEPT AS TIFF {_win(tiff_rel(LAYERED))}" in log          # JP-25 beside it
    assert tiff_rel(PLAIN) + ".jxl" in have
    rows = not_converted(pb.dest)
    for rel in (SENT_TIFF_REL, SENT_JPEG_REL):
        assert rows[rel][1].startswith(sb._LEFT_OUT_REASON + "this toolkit copied"), rows
    assert ("Left out by jxl-photo: 2 (0.0 GB): originals it copied beside a JXL, copied as they "
            "are (LEFT OUT BY JXL-PHOTO in the log, JP-26); not asked again while the file, "
            "jxl-photo and the profile stay the same") in out
    assert "TIFF kept as they are: 1" in out
    assert "copied as they are: the conversion failed" not in out
    last = [line for line in out.splitlines() if " to JXL: " in line][-1]
    assert "3 kept as they are" in last, last       # the layered TIFF + the two left out
    # the second run: jxl-photo is not asked about them
    first = asked(pb, SENT_TIFF), asked(pb, SENT_JPEG)
    assert first == (1, 1)
    capsys.readouterr()
    assert run(pb) == 0
    log = latest_log(photobackup_log_dir)
    out = capsys.readouterr().out
    assert (asked(pb, SENT_TIFF), asked(pb, SENT_JPEG)) == first
    for rel in (SENT_TIFF_REL, SENT_JPEG_REL):
        assert f"LEFT OUT BY JXL-PHOTO AGAIN {_win(rel)}: this toolkit copied" in log
        assert "(jxl-photo 9.9.9, JP-26); not asked again" in log
    assert row_count(out, "TIFF: left out by jxl-photo (JP-26)") == "1"
    assert row_count(out, "JPEG: left out by jxl-photo (JP-26)") == "1"
    assert row_count(out, "TIFF: kept as they are (JP-25)") == "1"
    assert "not converted again" not in out


@pytest.mark.parametrize("change", ["version", "file", "profile", "retry"])
def test_jp26_asked_again_once_when_something_changes(pb, monkeypatch, change):
    _sent(pb, monkeypatch)
    assert run(pb) == 0
    assert run(pb) == 0
    assert (asked(pb, SENT_TIFF), asked(pb, SENT_JPEG)) == (1, 1)
    extra = ()
    if change == "version":
        version(monkeypatch, "9.9.10")
    elif change == "file":
        for rel in (SENT_TIFF_REL, SENT_JPEG_REL):
            path = pb.src / rel
            path.write_bytes(path.read_bytes() + b" saved again")
        extra = ("--update-changed",)       # our copy of a changed file waits for it
    elif change == "profile":
        monkeypatch.setattr(sb, "TIFF_JXL_EFFORT", sb.TIFF_JXL_EFFORT + 1)
        monkeypatch.setattr(sb, "JPEG_JXL_EFFORT", sb.JPEG_JXL_EFFORT + 1)
    else:
        extra = ("--retry-conversions",)
    assert run(pb, *extra) == 0
    assert (asked(pb, SENT_TIFF), asked(pb, SENT_JPEG)) == (2, 2)
    assert run(pb) == 0                                   # recorded again: not asked
    assert (asked(pb, SENT_TIFF), asked(pb, SENT_JPEG)) == (2, 2)
    for rel in (SENT_TIFF_REL, SENT_JPEG_REL):
        assert sha(pb.dest / rel) == sha(pb.src / rel)


@pytest.mark.parametrize("entry", [False, True])
def test_jp26_the_version_gate_decides_not_the_entry(pb, monkeypatch, capsys, entry,
                                                     photobackup_log_dir):
    """A jxl-photo older than 2.31.2-dev5 (the minimum lowered, as a test does): without
    the entry (dev3/dev4 say only an INFO line) and even with it, the file is a failed
    conversion as in rc12: copied as it is, exit 1."""
    _sent(pb, monkeypatch)
    monkeypatch.setattr(sb, "JXLPHOTO_MIN_VERSION", "2.31.2-dev2")
    version(monkeypatch, "2.31.2-dev4")
    if not entry:
        monkeypatch.setenv("FAKE_JXLPHOTO_LEFT_OUT_SILENT", "1")
    capsys.readouterr()
    assert run(pb) == 1
    log = latest_log(photobackup_log_dir)
    assert f"CONVERT FAILED {_win(SENT_TIFF_REL)}: jxl-photo wrote no JXL (JP-3)" in log
    assert f"CONVERT FAILED {_win(SENT_JPEG_REL)}: jxl-photo wrote 0 JXL for one JPEG (JP-15)" in log
    assert "LEFT OUT BY JXL-PHOTO" not in log
    assert "##JXLSUM##" not in log
    for rel in (SENT_TIFF_REL, SENT_JPEG_REL):
        assert sha(pb.dest / rel) == sha(pb.src / rel)
    assert "Left out by jxl-photo" not in capsys.readouterr().out


@pytest.mark.parametrize("how", ["file", "action", "jxl"])
def test_jp26_any_other_shape_fails_closed(pb, monkeypatch, how, photobackup_log_dir):
    _sent(pb, monkeypatch)
    monkeypatch.setenv("FAKE_JXLPHOTO_LEFT_OUT_AS", how)
    assert run(pb) == 1
    log = latest_log(photobackup_log_dir)
    if how == "jxl":
        for rel in (SENT_TIFF_REL, SENT_JPEG_REL):
            assert (f"CONVERT FAILED {_win(rel)}: jxl-photo wrote a JXL and said it left the file "
                    f"out (JP-26)") in log
    else:
        assert f"CONVERT FAILED {_win(SENT_TIFF_REL)}: jxl-photo wrote no JXL (JP-3)" in log
        assert (f"CONVERT FAILED {_win(SENT_JPEG_REL)}: jxl-photo wrote 0 JXL for one JPEG "
                f"(JP-15)") in log
    assert "LEFT OUT BY JXL-PHOTO" not in log
    have = backed(pb.dest)
    for rel in (SENT_TIFF_REL, SENT_JPEG_REL):
        assert rel in have and rel + ".jxl" not in have
        assert sha(pb.dest / rel) == sha(pb.src / rel)
    assert not [rel for rel, (tool, reason) in not_converted(pb.dest).items()
                if reason.startswith(sb._LEFT_OUT_REASON)]


def test_jp26_summary_json_only_on_a_single_encode_or_transcode(pb, monkeypatch, tmp_path,
                                                                 photobackup_log_dir):
    """A single call adds --summary-json to the encode and the transcode to JXL only;
    never to the JPEG rebuild, the restore's decode, or a serve process's options."""
    import json
    _sent(pb, monkeypatch)
    pids = tmp_path / "serve pids"
    monkeypatch.setenv("FAKE_JXLPHOTO_SERVE_PIDS", str(pids))
    monkeypatch.setattr(sb, "DJXL", "")                   # the rebuild by jxl-photo itself
    monkeypatch.setattr(sb, "_djxl_path", lambda: None)
    make_tree(pb.src, {f"{FOLDER}/b plain.jpg": b"\xff\xd8a plain JPEG" * 30})
    assert run(pb) == 0
    calls = [json.loads(path.read_text(encoding="utf-8")) for path in pb.calls.glob("*.json")]
    calls = [call for call in calls if call[1] != "--version"]
    made = [call for call in calls if call[0] in ("encode", "transcode") and "--format" not in call]
    rebuilt = [call for call in calls if "--format" in call]
    assert made and rebuilt
    if pb.mode == "single":
        assert all(call[-1] == "--summary-json" for call in made), made
    else:
        assert not any("--summary-json" in call for call in made), made
        options = [json.loads(path.read_text(encoding="utf-8")) for path in pids.glob("*.json")]
        assert options and not any("--summary-json" in item["options"] for item in options)
    assert not any("--summary-json" in call for call in rebuilt), rebuilt
    shutil.rmtree(pb.calls)
    code, rows = _restore(pb, photobackup_log_dir)
    assert code == 0, rows
    decodes = [json.loads(path.read_text(encoding="utf-8")) for path in pb.calls.glob("*.json")]
    decodes = [call for call in decodes if call[0] == "decode"]
    assert decodes and not any("--summary-json" in call for call in decodes)


def test_jp26_what_jxlphoto_said_never_holds_the_summary_line(pb, monkeypatch,
                                                             photobackup_log_dir):
    from types import SimpleNamespace
    said = sb._jxlphoto_said(SimpleNamespace(
        stdout="12:00:01 | ERROR | [1/1] ERROR | x.tif | cjxl failed\n"
               '##JXLSUM## {"not_perfect": [], "errors": 1}\n', stderr=""))
    assert said == "[1/1] ERROR | x.tif | cjxl failed"
    said = sb._jxlphoto_said(SimpleNamespace(
        stdout='12:00:01 | INFO | Done\n##JXLSUM## {"not_perfect": []}\n', stderr=""))
    assert "JXLSUM" not in said and "Done" in said
    # a single call that fails with --summary-json: the CONVERT FAILED line has no JSON
    _sent(pb, monkeypatch)
    monkeypatch.setenv("FAKE_JXLPHOTO_FAIL", "exit")
    monkeypatch.setenv("FAKE_JXLPHOTO_ONLY", PLAIN)
    assert run(pb) == 1
    log = latest_log(photobackup_log_dir)
    assert f"CONVERT FAILED {_win(tiff_rel(PLAIN))}: jxl-photo stopped with exit 1 (JP-2)" in log
    assert "##JXLSUM##" not in log and '"not_perfect"' not in log


def test_jp26_the_summary_line_is_read_only_when_it_has_the_shape():
    from types import SimpleNamespace

    def summary(stdout):
        return sb._jxlphoto_summary(SimpleNamespace(stdout=stdout, stderr=""))
    entry = {"file": "x", "class": "safety_gate", "action": "left out of the run"}
    assert summary('##JXLSUM## {"not_perfect": [%s]}' % __import__("json").dumps(entry)) == [entry]
    assert summary('##JXLSUM## {"not_perfect": [1]}') is None
    assert summary('##JXLSUM## {"not_perfect": "x"}') is None
    assert summary("##JXLSUM## [1, 2]") is None
    assert summary("##JXLSUM## {not json") is None
    assert summary("no line at all") is None
    assert summary(None) is None
    assert summary('##JXLSUM## {"not_perfect": []}\n##JXLSUM## {"not_perfect": [%s]}'
                   % __import__("json").dumps(entry)) == [entry]       # the last line


def _run(not_perfect=None, summary=None):
    return sb._JxlRun(0, "", not_perfect, summary)


def test_jp26_left_out_on_purpose_reads_only_the_exact_entry(pb, monkeypatch, tmp_path):
    source = str(tmp_path / "伊豆沼 [x] 5%" / "a [1] 50%off.tif")
    good = {"file": source, "class": "safety_gate", "action": "left out of the run",
            "reason": "an original   it copied"}
    tool = str(pb.tool)
    assert sb._left_out_on_purpose(_run([good]), source, tool) == "an original it copied"
    assert sb._left_out_on_purpose(_run(None, [good]), source, tool) == "an original it copied"
    assert sb._left_out_on_purpose(_run([], [good]), source, tool) is None   # the serve answer
    assert sb._left_out_on_purpose(_run([dict(good, file=source.upper())]), source, tool) == (
        "an original it copied")                                            # normcase
    assert sb._left_out_on_purpose(_run([dict(good, action=" left  out of the run ")]),
                                   source, tool) == "an original it copied"
    assert sb._left_out_on_purpose(_run([dict(good, reason="")]), source, tool)
    for bad in (dict(good, file=source + "x"), dict(good, file=""), dict(good, file=None),
                dict(good, file=5), dict(good, **{"class": "Safety_Gate"}),
                dict(good, action="left out"), dict(good, action=None), "a string"):
        assert sb._left_out_on_purpose(_run([bad]), source, tool) is None, bad
    version(monkeypatch, "2.31.2-dev4")
    assert sb._left_out_on_purpose(_run([good]), source, tool) is None
    version(monkeypatch, "none")
    assert sb._left_out_on_purpose(_run([good]), source, tool) is None
    version(monkeypatch, "2.31.2-dev5")
    assert sb._left_out_on_purpose(_run([good]), source, tool) == "an original it copied"


def test_jp26_no_convert_copies_it_with_no_row_and_no_jxlphoto(pb, monkeypatch,
                                                               photobackup_log_dir):
    _sent(pb, monkeypatch)
    assert run(pb, "--no-convert") == 0
    assert (asked(pb, SENT_TIFF), asked(pb, SENT_JPEG)) == (0, 0)
    for rel in (SENT_TIFF_REL, SENT_JPEG_REL):
        assert sha(pb.dest / rel) == sha(pb.src / rel)
    assert not not_converted(pb.dest)
    assert "LEFT OUT BY JXL-PHOTO" not in latest_log(photobackup_log_dir)


def _sent_group_then_reconvert(pb, monkeypatch):
    """The sent TIFF kept as JXL by an older jxl-photo (it did not leave it out yet)."""
    _sent(pb, monkeypatch)
    monkeypatch.delenv("FAKE_JXLPHOTO_LEFT_OUT")
    version(monkeypatch, OLDER)
    assert run(pb) == 0
    assert SENT_TIFF_REL + ".jxl" in backed(pb.dest)
    version(monkeypatch, "9.9.9")
    monkeypatch.setenv("FAKE_JXLPHOTO_LEFT_OUT", "sent ")


def test_jp26_reconvert_older_puts_the_copy_in_then_the_old_group_leaves(
        pb, monkeypatch, photobackup_log_dir):
    _sent_group_then_reconvert(pb, monkeypatch)
    assert run(pb, "--reconvert-older") == 0
    have = backed(pb.dest)
    assert SENT_TIFF_REL in have and SENT_TIFF_REL + ".jxl" not in have
    assert SENT_TIFF_REL + ".jxl" in under(pb.dest, "versions")
    assert SENT_TIFF_REL not in under(pb.dest, sb.ORIGINALS_FOLDER)
    log = latest_log(photobackup_log_dir)
    assert log.index(f"COPY {_win(SENT_TIFF_REL)} (as it is") < log.index(
        f"VERSION {_win(SENT_TIFF_REL)}.jxl")
    assert run(pb) == 0
    assert asked(pb, SENT_TIFF) == 2                     # the old one, the reconvert; not again


def test_jp26_reconvert_older_stopped_before_the_old_group_left_is_finished(
        pb, monkeypatch, capsys, photobackup_log_dir):
    _sent_group_then_reconvert(pb, monkeypatch)
    put_back = _kill_at(monkeypatch, SENT_TIFF, 0)
    with pytest.raises(Killed):
        run(pb, "--reconvert-older")
    put_back()
    assert {SENT_TIFF_REL, SENT_TIFF_REL + ".jxl"} <= backed(pb.dest)
    capsys.readouterr()
    assert run(pb) == 0                                   # a plain scheduled run
    log = latest_log(photobackup_log_dir)
    assert (f"LEFT OUT BY JXL-PHOTO UNFINISHED {_win(SENT_TIFF_REL)}: left out by jxl-photo "
            f"(JP-26) by an earlier run that stopped before it was finished; made again in this "
            f"run") in log
    assert ("1 TIFF kept as TIFF by an earlier run that stopped before it was finished: made "
            "again in this run (LEFT OUT BY JXL-PHOTO UNFINISHED in the log)"
            ) in capsys.readouterr().out
    have = backed(pb.dest)
    assert SENT_TIFF_REL in have and SENT_TIFF_REL + ".jxl" not in have
    assert SENT_TIFF_REL not in under(pb.dest, sb.ORIGINALS_FOLDER)
    assert sha(pb.dest / SENT_TIFF_REL) == sha(pb.src / SENT_TIFF_REL)
    assert run(pb) == 0
    assert verify(pb) == 0, [r for r in newest_csv(photobackup_log_dir, "verify") if r["status"] != "OK"]


def test_jp26_the_mirror_does_the_same(pb, monkeypatch):
    import csv
    import mirror_backup as mir
    from test_tiff_jxl import mirror_rel
    _sent(pb, monkeypatch)
    monkeypatch.setattr(mir, "MIRROR_MAX_DELETE_PERCENT", 0)
    man = pb.root / "jxl.csv"
    with open(man, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["Folder", "Mode", "Originals", "Mirror", "Tiff", "Jpeg"])
        writer.writerow([pb.src / "2019", "6", "", "", "jxl", "jxl"])
    assert mir.main(["--manifest", str(man), "--dest", str(pb.dest), "--yes"]) == 0
    have = backed(pb.dest)
    for rel in (SENT_TIFF_REL, SENT_JPEG_REL):
        assert mirror_rel(pb, rel) in have and mirror_rel(pb, rel) + ".jxl" not in have
    assert mir.main(["--manifest", str(man), "--dest", str(pb.dest), "--yes"]) == 0
    assert (asked(pb, SENT_TIFF), asked(pb, SENT_JPEG)) == (1, 1)


def test_jp26_a_resume_does_the_same(pb, monkeypatch):
    _sent(pb, monkeypatch)
    monkeypatch.setattr(sb, "SAVE_RESUME_PLAN", True)
    real = sb._keep_left_out
    stopped = []

    def stop_once(*args, **kwargs):
        if not stopped:
            stopped.append(True)
            raise KeyboardInterrupt
        return real(*args, **kwargs)
    monkeypatch.setattr(sb, "_keep_left_out", stop_once)
    assert run(pb) == 130
    monkeypatch.setattr(sb, "_keep_left_out", real)
    assert run(pb, "--resume") == 0
    have = backed(pb.dest)
    for rel in (SENT_TIFF_REL, SENT_JPEG_REL):
        assert rel in have and rel + ".jxl" not in have
        assert sha(pb.dest / rel) == sha(pb.src / rel)
    rows = not_converted(pb.dest)
    assert all(rows[rel][1].startswith(sb._LEFT_OUT_REASON)
               for rel in (SENT_TIFF_REL, SENT_JPEG_REL))


# ---- item 6: every TIFF of a photo whose chosen JXL is marked (plan 3.6, table A) -----------------
from test_v05 import DERIVED, MASTER, jxl as jxl_bytes                     # noqa: E402

MARK = "jxlphoto-leftout:picture:photoshop-layers"
P = "DSC_0003_ProPhoto-g22_v1"          # the owner's export names
V1, V2 = 7001, 7002                     # two versions of the TIFF (the sizes tell them apart)
SELECT_EVENT = f"D/2026/{HOSTILE}"


def _marked():
    return jxl_bytes(*MASTER, MARK)


def _perfect():
    return jxl_bytes(*MASTER)


# state: (the files of the photo's _EXPORT, the TIFFs rc13 selects, the TIFFs rc12 selected
# without a marked derivative: the planner's sel_states_rc12.txt). The RAW is always there.
TABLE_A = {
    "A0": ({f"TIFF16/{P}.tif": V1, f"16B_JXL/{P}.jxl": _marked()},
           {f"TIFF16/{P}.tif"}, {f"TIFF16/{P}.tif"}),
    "A1": ({f"TIFF16/{P}.tif": V1, f"16B_JXL/{P}.tif": V1, f"16B_JXL/{P}.jxl": _marked()},
           {f"TIFF16/{P}.tif", f"16B_JXL/{P}.tif"}, {f"16B_JXL/{P}.tif"}),
    "A2": ({f"TIFF16/{P}.tif": V1, f"16B_JXL/{P}.tif": V1 + 8, f"16B_JXL/{P}.jxl": _marked()},
           {f"TIFF16/{P}.tif", f"16B_JXL/{P}.tif"}, {f"16B_JXL/{P}.tif"}),
    "A3": ({f"TIFF16/{P}.tif": V2, f"16B_JXL/{P}.tif": V1, f"16B_JXL/{P}.jxl": _marked()},
           {f"TIFF16/{P}.tif", f"16B_JXL/{P}.tif"}, {f"16B_JXL/{P}.tif"}),
    "A3s": ({f"TIFF16/{P}.tif": V2 + 50, f"16B_JXL/{P}.tif": V1,
             f"16B_JXL/{P}.jxl": jxl_bytes(*MASTER, MARK, size=2100)},
            {f"TIFF16/{P}.tif", f"16B_JXL/{P}.tif"}, {f"16B_JXL/{P}.tif"}),
    "A3b": ({f"TIFF16/{P}.tif": V2, f"16B_JXL/{P}.tif": V1, f"16B_JXL/{P}.jxl": _perfect()},
            set(), set()),                       # the limit, as rc12 (plan question 2)
    "A5": ({f"16B_JXL/{P}.tif": V1, f"16B_JXL/{P}.jxl": _marked()},
           {f"16B_JXL/{P}.tif"}, {f"16B_JXL/{P}.tif"}),
    "A6": ({f"16B_JXL/{P}.tif": V1}, {f"16B_JXL/{P}.tif"}, {f"16B_JXL/{P}.tif"}),
    "H1": ({f"TIFF16/{P}.tif": V2, f"16B_JXL/{P}.tif": V1, f"16B_JXL/{P}.jxl": _marked()},
           {f"TIFF16/{P}.tif", f"16B_JXL/{P}.tif"}, {f"16B_JXL/{P}.tif"}),
    "H2": ({f"16B_JXL/{P}.tif": V1, f"16B_JXL/{P}.jxl": _perfect()}, set(), set()),   # limit
    "H4": ({f"16B_JXL/{P}.tif": V1 + 99, f"16B_JXL/{P}.jxl": _marked()},
           {f"16B_JXL/{P}.tif"}, {f"16B_JXL/{P}.tif"}),
    "H6": ({f"TIFF16/{P}.tif": V2, f"16B_JXL/{P} original.tif": V1,
            f"16B_JXL/{P}.jxl": _marked()},
           {f"TIFF16/{P}.tif", f"16B_JXL/{P} original.tif"},
           {f"TIFF16/{P}.tif", f"16B_JXL/{P} original.tif"}),
    "MV1": ({"TIFF16/DSC_0003_ProPhoto-g22_v1.tif": V1, "TIFF16/DSC_0003_ProPhoto-g22_v2.tif": 7100,
             "16B_JXL/DSC_0003_ProPhoto-g22_v1.jxl": _marked(),
             "16B_JXL/DSC_0003_ProPhoto-g22_v2.jxl": _perfect()},
            {"TIFF16/DSC_0003_ProPhoto-g22_v1.tif", "TIFF16/DSC_0003_ProPhoto-g22_v2.tif"},
            {"TIFF16/DSC_0003_ProPhoto-g22_v1.tif", "TIFF16/DSC_0003_ProPhoto-g22_v2.tif"}),
    "MV2": ({"TIFF16/DSC_0003_ProPhoto-g22_v1.tif": V1, "TIFF16/DSC_0003_ProPhoto-g22_v2.tif": 7100,
             "16B_JXL/DSC_0003_ProPhoto-g22_v1.tif": V1,
             "16B_JXL/DSC_0003_ProPhoto-g22_v1.jxl": _marked(),
             "16B_JXL/DSC_0003_ProPhoto-g22_v2.jxl": _perfect()},
            {"TIFF16/DSC_0003_ProPhoto-g22_v1.tif", "TIFF16/DSC_0003_ProPhoto-g22_v2.tif",
             "16B_JXL/DSC_0003_ProPhoto-g22_v1.tif"},
            {"16B_JXL/DSC_0003_ProPhoto-g22_v1.tif"}),
    "IN": ({f"TIFF16/{P}.tif": V1, f"TIFF16/{P}.jxl": _perfect()}, set(), set()),
}
D_NAME = "DSC_0003_sRGB_v1"


def _select(tmp_path, files, *extra, raw=True):
    """The TIFFs (and every rel) a jxl>tif>jpg dry run plans of the photo's _EXPORT, and
    the stats; nothing is copied."""
    root = tmp_path / "sel"
    if root.exists():
        shutil.rmtree(root)
    event = root / SELECT_EVENT
    event.mkdir(parents=True)
    if raw:
        (event / "DSC_0003.NEF").write_bytes(b"n" * 100)
    for rel, data in files.items():
        path = event / "_EXPORT" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else b"x" * data)
    args = sb._build_parser().parse_args(argv_for(root / "D" / "2026", root / "dest", root / "D",
                                                  "--dry-run", "--export-formats", "jxl>tif>jpg",
                                                  *extra))
    planned = sb.plan(args)
    rels = {item.rel.replace("\\", "/").split("_EXPORT/", 1)[1]
            for item in planned.files if "_EXPORT" in item.rel}
    return {rel for rel in rels if rel.casefold().endswith((".tif", ".tiff"))}, rels, planned


def _with_derivative(files):
    """The marked sRGB derivative (the owner's full pipeline), when the master is marked."""
    if any(rel.startswith("16B_JXL/") and rel.endswith(".jxl") and MARK.encode() in data
           for rel, data in files.items() if isinstance(data, bytes)):
        return {**files, f"sRGB/{D_NAME}.jxl": jxl_bytes(*DERIVED, MARK)}
    return None


@pytest.mark.parametrize("state", sorted(TABLE_A))
def test_item6_table_a(tmp_path, state):
    files, want, rc12 = TABLE_A[state]
    tiffs, rels, planned = _select(tmp_path, files)
    assert tiffs == want, (state, tiffs)
    assert tiffs >= rc12, (state, "rc13 selects a superset of rc12", tiffs, rc12)
    assert "DSC_0003.NEF" in {os.path.basename(item.rel) for item in planned.files}
    stats = planned.stats
    assert len(rels) + stats.export_filtered + stats.jxlphoto_error_skipped + \
        stats.derivatives_skipped == len(files), (state, rels)      # planned or counted
    full = _with_derivative(files)
    if full is not None:
        tiffs, rels, planned = _select(tmp_path, full)
        assert tiffs == want, (state, "with the marked derivative", tiffs)
        tiffs, rels, planned = _select(tmp_path, full, "--exclude-export-subfolders", "sRGB")
        assert tiffs == want, (state, "the derivatives' folder excluded", tiffs)


NEIGHBOURS = {
    # two photos, each with its copy beside its marked JXL: each brings its own, not the other's
    "two photos": ({"TIFF16/DSC_0003_v1.tif": V1, "16B_JXL/DSC_0003_v1.tif": V1,
                    "16B_JXL/DSC_0003_v1.jxl": _marked(),
                    "TIFF16/DSC_0004_v1.tif": V2, "16B_JXL/DSC_0004_v1.tif": V2,
                    "16B_JXL/DSC_0004_v1.jxl": _perfect()},
                   {"TIFF16/DSC_0003_v1.tif", "16B_JXL/DSC_0003_v1.tif"}),
    # a name that only starts like the other (v1 / v10): one photo key, both versions come
    "v1 and v10": ({"TIFF16/DSC_0003_v1.tif": V1, "16B_JXL/DSC_0003_v10.tif": V2,
                    "16B_JXL/DSC_0003_v1.jxl": _marked()},
                   {"TIFF16/DSC_0003_v1.tif", "16B_JXL/DSC_0003_v10.tif"}),
    ".TIF and .tiff": ({"TIFF16/DSC_0003_v1.TIF": V1, "16B_JXL/DSC_0003_v1.tiff": V1,
                        "16B_JXL/DSC_0003_v1.jxl": _marked()},
                       {"TIFF16/DSC_0003_v1.TIF", "16B_JXL/DSC_0003_v1.tiff"}),
    # the marked derivative alone (no master chosen): it is the chosen JXL, it is marked
    "marked derivative alone": ({"TIFF16/DSC_0003_v1.tif": V1,
                                 f"sRGB/{D_NAME}.jxl": jxl_bytes(*DERIVED, MARK)},
                                {"TIFF16/DSC_0003_v1.tif"}),
    # an error JXL beside the marked master: never the photo's format; the TIFFs come along
    "error JXL and a marked master": ({"TIFF16/DSC_0003_v1.tif": V1,
                                       "16B_JXL/DSC_0003_v1_jxlphoto-error.jxl": 300,
                                       "16B_JXL/DSC_0003_v2.jxl": _marked()},
                                      {"TIFF16/DSC_0003_v1.tif"}),
    "a counter (2)": ({"TIFF16/DSC_0003_v1 (2).tif": V1, "16B_JXL/DSC_0003_v1 (2).tif": V1,
                       "16B_JXL/DSC_0003_v1 (2).jxl": _marked()},
                      {"TIFF16/DSC_0003_v1 (2).tif", "16B_JXL/DSC_0003_v1 (2).tif"}),
    "metadata mark only": ({"TIFF16/DSC_0003_v1.tif": V2, "16B_JXL/DSC_0003_v1.tif": V1,
                            "16B_JXL/DSC_0003_v1.jxl": jxl_bytes(
                                *MASTER, "jxlphoto-leftout:metadata:tifftag-51169")},
                           {"TIFF16/DSC_0003_v1.tif", "16B_JXL/DSC_0003_v1.tif"}),
    "no mark, no TIFF beside": ({"TIFF16/DSC_0003_v1.tif": V1,
                                 "16B_JXL/DSC_0003_v1.jxl": _perfect()}, set()),
}


@pytest.mark.parametrize("name", sorted(NEIGHBOURS))
def test_item6_neighbours(tmp_path, name):
    files, want = NEIGHBOURS[name]
    tiffs, _rels, _planned = _select(tmp_path, files)
    assert tiffs == want, (name, tiffs)


def test_item6_a_scan_without_its_raw_brings_both(tmp_path):
    files = {"TIFF16/SCAN_0010.tif": V2, "16B_JXL/SCAN_0010.tif": V1,
             "16B_JXL/SCAN_0010.jxl": _marked()}
    tiffs, _rels, _planned = _select(tmp_path, files, raw=False)
    assert tiffs == {"TIFF16/SCAN_0010.tif", "16B_JXL/SCAN_0010.tif"}


def test_item6_a_tiff_in_an_excluded_subfolder_stays_out(tmp_path):
    files = {"TIFF16/DSC_0003_v1.tif": V2, "16B_JXL/DSC_0003_v1.tif": V1,
             "16B_JXL/DSC_0003_v1.jxl": _marked()}
    tiffs, _rels, planned = _select(tmp_path, files, "--exclude-export-subfolders", "TIFF16")
    assert tiffs == {"16B_JXL/DSC_0003_v1.tif"}


def test_item6_the_summary_counts_every_tiff_that_comes_along(tmp_path, capsys):
    files, want, _rc12 = TABLE_A["A3"]
    root = tmp_path / "sel"
    event = root / SELECT_EVENT
    for rel, data in {"DSC_0003.NEF": 100, **{f"_EXPORT/{k}": v for k, v in files.items()}}.items():
        path = event / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else b"x" * data)
    dest = tmp_path / "バックアップ [x] 5%"
    capsys.readouterr()
    assert sb.main(argv_for(root / "D" / "2026", dest, root / "D", "--yes")) == 0
    out = capsys.readouterr().out
    assert "+ 2 TIFF, JPEG or PNG copied" in out and "a JXL that leaves part of it out" in out
    have = backed(dest)
    for rel in want:
        assert f"2026/{HOSTILE}/_EXPORT/{rel}" in have, rel


@pytest.mark.parametrize("extra", [("--export-formats", "jxl+tif"), ("--unselected", "raw")])
def test_item6_other_modes(tmp_path, extra):
    """A `+` selection takes every TIFF anyway (the rule is a>b>c only); `--unselected raw`
    changes nothing about the export files."""
    files, want, _rc12 = TABLE_A["A3"]
    tiffs, _rels, _planned = _select(tmp_path, files, *extra)
    assert tiffs == want


# ---- item 4: the versions (plan 3.4) -----------------------------------------------------------------
def test_item4_the_release_step_cannot_forget_the_minimum():
    """A test version (-rc) needs jxl-photo 2.31.2-dev5 or newer (the first that passes the
    26 items); the release v0.14.0 needs 2.31.2 itself (AGENTS.md: changed after the contract
    test passes on jxl-photo's tag v2.31.2)."""
    key = sb._version_key
    if "-rc" in sb.__version__:
        assert key(sb.JXLPHOTO_MIN_VERSION) >= key("2.31.2-dev5"), sb.JXLPHOTO_MIN_VERSION
    else:
        assert sb.JXLPHOTO_MIN_VERSION == "2.31.2", (sb.__version__, sb.JXLPHOTO_MIN_VERSION)
    assert sb._JXLPHOTO_LEFT_OUT_SINCE == "2.31.2-dev5"
    assert key(sb._JXLPHOTO_LEFT_OUT_SINCE) <= key(sb.JXLPHOTO_MIN_VERSION)
    assert sb.JXLPHOTO_RESTORE_MIN_VERSION == "2.30.0"


# ---- found while attacking item 5 (rule 3): a copy at its name without its files row ---------------
@pytest.mark.parametrize("kind", ["JP-25", "JP-26"])
def test_a_kill_after_the_copy_took_its_name_before_its_row_is_mended(pb, monkeypatch, kind,
                                                                      photobackup_log_dir):
    """A fresh backup killed inside _keep_as_tiff / _keep_left_out after the copy took its
    final name and before its files row was committed (the not_converted row was committed
    first). The next runs give it up at once (KEPT AS TIFF AGAIN / LEFT OUT BY JXL-PHOTO
    AGAIN): rc12/rc13 before the fix never wrote its files row, so the restore did not give
    it back and --verify full said NOT_BACKED_UP. Now the given-up copy is adopted."""
    if kind == "JP-25":
        _only(pb, LAYERED)
        name, rel = LAYERED, tiff_rel(LAYERED)
    else:
        _sent(pb, monkeypatch)
        for other in (LAYERED, PLAIN):
            (pb.src / FOLDER / other).unlink()
        name, rel = SENT_TIFF, SENT_TIFF_REL
    real_upsert, real_commit = sb._Catalog.upsert, sb._Catalog.commit

    def upsert(self, planned, *args, **kwargs):
        if os.path.basename(planned.rel) == name:
            monkeypatch.setattr(sb._Catalog, "commit", lambda self: None)
            raise Killed()
        return real_upsert(self, planned, *args, **kwargs)
    monkeypatch.setattr(sb._Catalog, "upsert", upsert)
    with pytest.raises(Killed):
        run(pb)
    monkeypatch.setattr(sb._Catalog, "upsert", real_upsert)
    monkeypatch.setattr(sb._Catalog, "commit", real_commit)
    assert rel in backed(pb.dest) and rel in not_converted(pb.dest)
    assert run(pb) == 0
    assert run(pb) == 0
    assert verify(pb) == 0
    code, rows = _restore(pb, photobackup_log_dir)
    assert code == 0 and (rel, "RESTORED") in rows, rows
    assert sha(pb.out / rel) == sha(pb.src / rel)
