"""v0.14.1, round PB-3a, commit 4: files of the backup that no row knows (plan section 7; one
test per row). The restore names them (U1 to U13), and --verify full records only a file it
has proven to be the source's (V1 to V6)."""
import os
import shutil
import subprocess
from datetime import datetime, timedelta

import pytest

import selective_backup as sb

from conftest import snapshot
from pb3a_kit import (PHOTO, TWIN, argv, at, child, date_of, has_row, log, put, restore, restored,
                      rows, run, shoot)  # noqa: F401
from test_pb2a import (GROUP2, PHOTO as TIFF, bk, data as tiff_data, execute, got, group_rels,
                       key_of, rel_of, restore as restore_tiff, run as run_tiff,
                       write as write_tiff)  # noqa: F401
from test_pb3a_plain import no_row, sql

OLD = b"photo one " * 300
NAMED = "In the backup without a record: "


@pytest.fixture
def backup(shoot):
    assert run(shoot) == 0
    return shoot


def stray(env, rel, data=b"stray"):
    path = env.dest / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


# ---- U1 to U4 -----------------------------------------------------------------------------------
def test_u01_nothing_without_a_record(backup, capsys):
    capsys.readouterr()
    before = snapshot(backup.dest)
    assert restore(backup)[0] == 0
    out = capsys.readouterr().out
    assert "record" not in out and "UNRECORDED" not in out
    assert snapshot(backup.dest) == before


@pytest.mark.parametrize("how", ["dry run", "real"])
def test_u02_a_file_in_a_folder_that_has_rows(backup, capsys, how):
    """0.14.0: silent, exit 0. U13: a dry run says the same."""
    no_row(backup)
    capsys.readouterr()
    code, said = restore(backup, *(("--dry-run",) if how == "dry run" else ()))
    out = capsys.readouterr().out
    assert code == 1 and said[f"{backup.rel}/{PHOTO}"] == "UNRECORDED"
    assert NAMED + "1 file, NOT restored (UNRECORDED in the list)." in out
    assert f"UNRECORDED {backup.rel}/{PHOTO}: ".replace("/", "\\") in log(backup)
    assert restored(backup) is None
    if how == "real":
        assert restored(backup, TWIN) == b"the twin " * 300 and "UNRECORDED 1" in out
    assert run(backup) == 0 and restore(backup)[0] == 0         # what the words say to do
    assert restored(backup) == OLD


def test_u03_a_catalog_without_rows(shoot, capsys):
    """A run stopped hard before its first commit: 0.14.0 said "0 files", exit 0."""
    hook = "sb._Catalog.commit = lambda self, real=sb._Catalog.commit: (" \
           "END() if self.conn.execute('SELECT count(*) FROM files').fetchone()[0] else real(self))"
    assert child(shoot, hook, *argv(shoot)).returncode == 9
    capsys.readouterr()
    code, said = restore(shoot)
    assert code == 1 and set(said.values()) == {"UNRECORDED"} and len(said) == 3
    assert "Catalog:   0 files" in capsys.readouterr().out
    assert run(shoot) == 0 and restore(shoot)[0] == 0


def test_u04_a_whole_top_folder_without_any_row(backup, capsys):
    """Music on the same disk, a loose file in the root: one line, the exit code unchanged."""
    for index in range(3):
        stray(backup, f"Music/album [{index}]/song 1.mp3")
    stray(backup, "notes.txt")
    capsys.readouterr()
    code, said = restore(backup)
    out = capsys.readouterr().out
    assert code == 0 and "UNRECORDED" not in said.values()
    assert "NOT restored: (the root) (1 file), Music (3 files)" in out and NAMED not in out


# ---- U5 to U8 -----------------------------------------------------------------------------------
def test_u05_temp_files_only_in_the_log(backup, capsys):
    stray(backup, f"{backup.rel}/{PHOTO}{sb.TEMP_SUFFIX}")
    capsys.readouterr()
    assert restore(backup)[0] == 0
    assert "record" not in capsys.readouterr().out
    assert f"1 {sb.TEMP_SUFFIX} files of a run that was stopped" in log(backup)


def left_jxl(bk_, name, how):
    """The JXL of `name` is there without rows, its plain copy with one (`how`: recorded
    after the JXL was made, or before)."""
    write_tiff(bk_, name, 1)
    assert run_tiff(bk_, "jxl") == 0
    group = group_rels(bk_, name)
    kept = {rel: (bk_.dest / rel).read_bytes() for rel in group}
    shutil.rmtree(bk_.dest / "2019")
    execute(bk_, ("DELETE FROM files",), ("DELETE FROM converted",))
    assert run_tiff(bk_, "copy") == 0
    when = datetime.now() + timedelta(hours=-5 if how == "older" else 5)
    for rel, data in kept.items():
        (bk_.dest / rel).write_bytes(data)
        os.utime(bk_.dest / rel, (when.timestamp(),) * 2)
    return group


@pytest.mark.parametrize("name", [TIFF, GROUP2])
def test_u06_an_older_jxl_a_stopped_run_left(bk, capsys, name):
    """Every page of it: the copy recorded later is what comes back; only the log says it."""
    group = left_jxl(bk, name, "older")
    code, said, _detail = restore_tiff(bk)
    assert code == 0 and got(bk, name) == 1 and "UNRECORDED" not in str(said)
    assert log(bk).count("UNRECORDED JXL ") == len(group) == (2 if name == GROUP2 else 1)


@pytest.mark.parametrize("why", ["newer", "its copy is gone", "no date"])
def test_u07_a_jxl_newer_than_the_recorded_copy(bk, why):
    group = left_jxl(bk, TIFF, "newer" if why == "newer" else "older")
    if why == "its copy is gone":
        (bk.dest / rel_of(TIFF)).unlink()
    elif why == "no date":
        execute(bk, ("UPDATE files SET copied_at=NULL",))
    code, said, _detail = restore_tiff(bk)
    assert code == 1 and said[os.path.basename(group[0])] == ["UNRECORDED"]


def test_u07_a_page_is_judged_by_its_mark(bk):
    """`a_page1.tif.jxl` can be the JXL of a photo named a_page1.tif: named, not left to the log."""
    write_tiff(bk, TIFF, 1)
    assert run_tiff(bk, "copy") == 0
    other = TIFF.replace(".tif", "_page1.tif.jxl")
    path = bk.dest / rel_of(other)
    path.write_bytes(b"\xff\x0a its own photo")
    os.utime(path, (1e9, 1e9))
    code, said, _detail = restore_tiff(bk)
    assert code == 1 and said[other] == ["UNRECORDED"]


def test_u08_a_copy_without_a_row_beside_its_recorded_jxl(bk, capsys):
    """0.14.0 gave the older version back, exit 0."""
    write_tiff(bk, TIFF, 1)
    assert run_tiff(bk, "jxl") == 0
    path = bk.dest / rel_of(TIFF)
    path.write_bytes(tiff_data(TIFF, 2))
    code, said, detail = restore_tiff(bk)
    assert code == 1 and got(bk, TIFF) == 1
    assert said[TIFF] == ["RESTORED_FROM_JXL", "UNRECORDED"]
    assert "MAY BE NEWER" in detail[TIFF, "UNRECORDED"]


# ---- U9 to U12 ----------------------------------------------------------------------------------
def test_u09_only_names_what_the_pattern_names(backup, capsys):
    no_row(backup)
    stray(backup, "2025/other/x.NEF")
    code, said = restore(backup, "--only", f"{backup.rel}/{TWIN}")
    assert code == 0 and "UNRECORDED" not in said.values()
    code, said = restore(backup, "--only", backup.rel)
    assert code == 1 and [rel for rel, status in said.items() if status == "UNRECORDED"] == [
        f"{backup.rel}/{PHOTO}"]
    capsys.readouterr()
    code, said = restore(backup, "--only", f"{backup.rel}/{PHOTO}")     # it alone
    assert code == 1 and list(said.values()) == ["UNRECORDED"]
    assert "matches nothing in the catalog" in capsys.readouterr().out


def test_u10_a_folder_that_cannot_be_listed(backup, monkeypatch, capsys):
    stray(backup, f"{backup.rel}/closed/x.NEF")
    real = os.scandir

    def closed(path=".", *args):
        if str(path).endswith("closed"):
            raise PermissionError(13, "access is denied (test)")
        return real(path, *args)
    monkeypatch.setattr(os, "scandir", closed)
    capsys.readouterr()
    code, _said = restore(backup)
    out = capsys.readouterr().out
    assert code == 1 and "NOT LISTED: " in out and "closed cannot be read" in out
    assert restored(backup) == OLD


def test_u11_links_are_named_and_not_followed(backup, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.NEF").write_bytes(b"x")
    link = backup.dest / backup.rel / "junction"
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], check=True,
                   capture_output=True)
    code, said = restore(backup)
    assert code == 1 and said[f"{backup.rel}/junction"] == "UNRECORDED"
    assert not any("secret" in rel for rel in said)
    os.rmdir(link)


def test_u12_what_is_no_photo_is_left_out(backup, capsys):
    for rel in ("_captureone/UserData/x.costyle", "$RECYCLE.BIN/x", "System Volume Information/x",
                f"{backup.rel}/desktop.ini", "2025/Thumbs.db", "desktop.ini",
                f"{sb.CATALOG_FOLDER}/versions/261222_010101/{backup.rel}/{PHOTO}"):
        stray(backup, rel)
    capsys.readouterr()
    assert restore(backup)[0] == 0
    assert "record" not in capsys.readouterr().out
    stray(backup, f"{backup.rel}/_captureone/x.NEF")            # only the backup's own, at the root
    assert restore(backup)[0] == 1


def test_u_a_file_that_waits_for_an_answer_is_named(backup):
    """P11: another program's file at the photo's name."""
    no_row(backup)
    put(backup, PHOTO, b"another program's", 5, backup.dest)
    assert run(backup) == 1
    code, said = restore(backup)
    assert code == 1 and said[f"{backup.rel}/{PHOTO}"] == "UNRECORDED"


def test_u_a_restore_that_is_stopped_lists_them_too(backup, monkeypatch):
    no_row(backup)

    def stopped(*args, **kwargs):
        raise KeyboardInterrupt
    monkeypatch.setattr(sb, "_copy_file", stopped)
    code, said = restore(backup)
    assert code == 130 and said[f"{backup.rel}/{PHOTO}"] == "UNRECORDED"


# ---- V1 to V6: --verify full -------------------------------------------------------------------------
def verify(env, kind="full"):
    return run(env, "--verify", kind, yes=False)


@pytest.mark.parametrize("hours", [0, 5])
def test_v01_v02_the_sources_bytes_get_a_row(backup, hours):
    no_row(backup)
    put(backup, PHOTO, OLD, hours, backup.dest)
    before = datetime.now() - timedelta(seconds=2)
    assert verify(backup) == 0
    assert f"HASH_FILLED {backup.rel}/{PHOTO}".replace("/", "\\") in log(backup)
    size, mtime_ns, sha, copied, verified = rows(
        backup, "rel, size, mtime_ns, sha256, copied_at, verified_at")[f"{backup.rel}/{PHOTO}"]
    assert size == len(OLD) and sha == sb._sha256_file(str(at(backup)))
    assert mtime_ns == (backup.src / backup.rel / PHOTO).stat().st_mtime_ns and verified
    assert datetime.fromisoformat(copied) >= before
    assert run(backup) == 0 and date_of(at(backup)) == 0        # the next run: its date back (P7)
    assert restore(backup)[0] == 0 and restored(backup) == OLD


@pytest.mark.parametrize("data", [b"X" * len(OLD), b"cut"])
def test_v03_v04_other_bytes_get_no_row(backup, data):
    """0.14.0 wrote a row, and a restore handed another program's file out as the photo."""
    no_row(backup)
    put(backup, PHOTO, data, 0, backup.dest)
    assert verify(backup) == 1
    assert not has_row(backup)
    code, said = restore(backup)
    assert code == 1 and said[f"{backup.rel}/{PHOTO}"] == "UNRECORDED"
    assert restored(backup) is None


def test_v04_a_planned_jxl_name(bk):
    """The plan wants x.tif.jxl; the backup holds an older x.tif: no row that fits nothing."""
    write_tiff(bk, TIFF, 1)
    assert run_tiff(bk, "copy") == 0
    write_tiff(bk, TIFF, 2)
    code = sb.main(["--source", str(bk.src / "2019"), "--dest", str(bk.dest), "--base", str(bk.src),
                    "--unexported", "copy", "--export-formats", "all", "--tiff", "jxl",
                    "--verify", "full"])
    from test_pb2a import rows as tiff_rows
    assert code == 1 and rel_of(TIFF + ".jxl") not in tiff_rows(bk)
    execute(bk, ("DELETE FROM files WHERE key=?", (key_of(TIFF),)))
    (bk.dest / rel_of(TIFF + ".jxl")).write_bytes(b"\xff\x0a a JXL of nobody")
    assert sb.main(["--source", str(bk.src / "2019"), "--dest", str(bk.dest), "--base",
                    str(bk.src), "--unexported", "copy", "--export-formats", "all", "--tiff",
                    "jxl", "--verify", "full"]) == 1
    assert not [rel for rel in tiff_rows(bk) if TIFF in rel]


@pytest.mark.parametrize("which", ["source", "copy", "stopped"])
def test_v05_what_cannot_be_read_gets_no_row(backup, monkeypatch, which):
    no_row(backup)
    real = sb._sha256_file
    root = str(backup.src if which == "source" else backup.dest)

    def refused(path, *args, **kwargs):
        if str(path).startswith(root) and str(path).endswith(PHOTO):
            if which == "stopped":
                raise KeyboardInterrupt
            raise PermissionError(13, "in use (test)")
        return real(path, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(sb, "_sha256_file", refused)
        assert verify(backup) == (130 if which == "stopped" else 1)
    assert not has_row(backup)
    assert verify(backup) == 0 and has_row(backup)


def test_v06_a_quick_verify_writes_nothing(backup):
    no_row(backup)
    before = rows(backup)
    verify(backup, "quick")
    assert rows(backup) == before


def test_v_the_row_0140_wrote_for_a_stranger_is_mended(backup):
    """K1: its verify recorded any file of the source's size, without a hash. The next plain run
    reads both, and copies the photo again (P8)."""
    put(backup, PHOTO, b"X" * len(OLD), 5, backup.dest)
    sql(backup, "UPDATE files SET sha256=NULL, copied_at=NULL WHERE key LIKE ?",
        "%" + PHOTO.casefold())
    assert run(backup) == 0
    assert at(backup).read_bytes() == OLD and restore(backup)[0] == 0
