"""v0.14.0-rc13, round PB-F (plan `_AI_tools/photo-backup/261219_PBF_plan.md`): the last
round before v0.14.0.

- m2: `_copy_as_is` commits the copy's row before the old JXL group's pages leave: a hard
  stop between two pages (K5) or after the last one (K6) leaves the copy in the committed
  catalog, and a restore made right after gives the TIFF back byte for byte.
- m5: `--no-convert` commits after a file with an old group (its test).
- m4: the docs' sentence about a kill, and "it" for one file in KEPT AS TIFF UNFINISHED.

jxl-photo is played by tests/fake_jxlphoto.py, serve mode and one call per file."""
import os
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

import restore_backup as rb
import selective_backup as sb

from conftest import argv_for, latest_log, make_tree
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
    """The restore right after the stop: the TIFF byte for byte (its copy RESTORED),
    MISSING_IN_BACKUP once, for the old group that had lost a page, exit 1."""
    code, rows = _restore(pb, log_dir)
    assert sha(pb.out / tiff_rel(name)) == sha(pb.src / tiff_rel(name)), rows
    assert (tiff_rel(name), "RESTORED") in rows, rows
    assert _missing(rows) == [tiff_rel(name)], rows
    assert code == 1


def verify(env, how="full"):
    return sb.main(argv_for(env.src / "2019", env.dest, env.src, "--unexported", "copy",
                            "--export-formats", "all", "--tiff", "jxl", "--verify", how))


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
    assert _missing(rows) == [tiff_rel(MULTI)] and code == 1, rows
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
