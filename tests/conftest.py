import hashlib
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import captureone_backup  # noqa: E402
import selective_backup  # noqa: E402


@pytest.fixture(autouse=True)
def photobackup_log_dir(tmp_path, monkeypatch):
    log_dir = tmp_path / "logs"
    monkeypatch.setenv("PHOTOBACKUP_LOG_DIR", str(log_dir))
    monkeypatch.setattr(selective_backup, "LOG_DIR", str(log_dir))
    # the tools kept in a backup (v0.14.0-rc2) would add files to every
    # destination a test compares; the tests of that feature turn it on
    monkeypatch.setattr(selective_backup, "KEEP_TOOLS_IN_BACKUP", False)
    # SAVE_RESUME_PLAN (v0.14.0-rc10) stays as shipped (True): every real run of
    # the suite saves its plan for --resume, as the owner's runs do
    # the fake jxl-photo's files are no JXL a real djxl can read: the JPEG
    # rebuild goes through the fake jxl-photo unless a test names a fake djxl
    monkeypatch.setattr(selective_backup, "DJXL", "none")
    # jxl-photo 2.31 needs djxl on PATH for a TIFF (JP-20): the fake does not,
    # and no test depends on what this computer has installed
    monkeypatch.setattr(selective_backup, "_djxl_on_path", lambda: "djxl")
    # the conversions run in a temp folder of the test, and reach the backup by
    # a copy, as they do on a real computer (the system's temp folder on another
    # drive); tests of the rename route say so
    (tmp_path / "work").mkdir(exist_ok=True)
    monkeypatch.setattr(selective_backup, "JXL_WORK_DIR", str(tmp_path / "work"))
    monkeypatch.setattr(selective_backup, "_jxl_copy_needed", lambda work_root, dest: True)
    log_dir.mkdir(parents=True, exist_ok=True)
    # a Ctrl+C a test pressed (v0.14.0-rc5) never reaches the next test
    selective_backup._STOPPING.clear()
    # No test may ever read the real Capture One folders of this computer.
    empty = tmp_path / "no_capture_one"
    empty.mkdir(exist_ok=True)
    monkeypatch.setenv("PHOTOBACKUP_C1_LOCALAPPDATA", str(empty))
    monkeypatch.setenv("PHOTOBACKUP_C1_INSTALL", str(empty / "install"))
    monkeypatch.setenv("PHOTOBACKUP_C1_WINDOWS_COLOR", str(empty / "color"))
    # whatever Python runs the tests (the Microsoft Store's is a Windows package,
    # where a Capture One restore refuses to run): the tests of that say so
    monkeypatch.setattr(captureone_backup, "_package_name", lambda: None)
    return log_dir


def make_tree(root, spec):
    root = Path(root)
    for rel, content in spec.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, int):
            name = path.name.encode("utf-8")
            data = (name * (content // len(name) + 1))[:content]
        elif isinstance(content, str):
            data = content.encode("utf-8")
        else:
            data = bytes(content)
        path.write_bytes(data)
    return root


def real_jxl(root):
    """The made .jxl files of a tree begin as a JXL does (a bare codestream, no mark): since
    v0.14.1 a file that is none does not stand for its photo. Sizes stay."""
    for path in Path(root).rglob("*.jxl"):
        with open(path, "r+b") as handle:
            handle.write(b"\xff\x0a")
    return root


def snapshot(root):
    root = Path(root)
    result = {}
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            path = Path(dirpath) / name
            stat = path.stat()
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            result[str(path.relative_to(root))] = (stat.st_size, stat.st_mtime_ns, digest)
    return result


def argv_for(source, dest, base, *extra):
    argv = ["--source", str(source), "--dest", str(dest), "--base", str(base)]
    argv.extend(str(item) for item in extra)
    return argv


def parse_args(source, dest, base, *extra):
    return selective_backup._build_parser().parse_args(argv_for(source, dest, base, *extra))


def planned_rels(planned):
    return {item.rel.replace("\\", "/"): item.category for item in planned.files}


def dest_files(dest):
    dest = Path(dest)
    result = set()
    for dirpath, _dirnames, filenames in os.walk(dest):
        for name in filenames:
            result.add(str((Path(dirpath) / name).relative_to(dest)).replace("\\", "/"))
    return result


def row_count(text, label):
    """The count column of the summary's row that starts with `label` (the
    tables of v0.14.0-rc4: label | files | size): '4', '2 folders', or None."""
    import re
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(label):
            match = re.match(r"\s+([\d,]+(?: folders)?)", stripped[len(label):])
            if match:
                return match.group(1)
    return None


def latest_log_raw(log_dir):
    """The newest run log as it is on the disk: every line starts with its
    time (rc9, N8)."""
    files = sorted(Path(log_dir).glob("*.log"), key=lambda path: path.stat().st_mtime_ns)
    assert files, f"no log file in {log_dir}"
    return files[-1].read_text(encoding="utf-8")


def log_messages(text):
    """A log's text without the time before each line (rc9, N8): the one
    helper every test that reads a run log goes through."""
    strip = getattr(selective_backup, "_strip_log_times", None)    # (a log without times: as it is)
    return strip(text) if strip else text


def latest_log(log_dir):
    """The newest run log's messages (the times taken away: `log_messages`)."""
    return log_messages(latest_log_raw(log_dir))


def latest_csv(log_dir, suffix):
    files = sorted(Path(log_dir).glob("*" + suffix), key=lambda path: path.stat().st_mtime_ns)
    assert files, f"no {suffix} in {log_dir}"
    return files[-1].read_text(encoding="utf-8-sig")


BASE_TREE = {
    "G/2025/shoot/_DSC6489.NEF": 120,
    "G/2025/shoot/_DSC6489.JPG": 110,
    "G/2025/shoot/_DSC6489.xmp": 40,
    "G/2025/shoot/_DSC6491.NEF": 121,
    "G/2025/shoot/_DSC6491.JPG": 111,
    "G/2025/shoot/_DSC6491.xmp": 41,
    "G/2025/shoot/_DSC6491_NXstudio.xmp": 42,
    "G/2025/shoot/_DSC6495.NEF": 122,
    "G/2025/shoot/_DSC6495.JPG": 112,
    "G/2025/shoot/_DSC6495.xmp": 43,
    "G/2025/shoot/DSC_9360.NEF": 130,
    "G/2025/shoot/DSC_9360.xmp": 44,
    "G/2025/shoot/DSC_936.NEF": 131,
    "G/2025/shoot/DSC0001.NEF": 140,
    "G/2025/shoot/DSC0001_Nxstudio_v1.tiff": 141,
    "G/2025/shoot/_EXPORT/16B_JXL/_DSC6489_ProPhoto-g22_v1.jxl": 200,
    "G/2025/shoot/_EXPORT/16B_JXL/_DSC6491_NXstudio_ProPhoto-g22_v1.jxl": 201,
    "G/2025/shoot/_EXPORT/16B_JXL/DSC_9360_ProPhoto-g22_v1.jxl": 202,
    "G/2025/shoot/_EXPORT/JXL_mobile/_DSC6489_sRGB_v1.jxl": 203,
    "G/2025/shoot/_EXPORT/sRGB/_DSC6489_sRGB_v1.jpg": 210,
    "G/2025/shoot/_EXPORT/sRGB/DSC0001_Nxstudio_v1_sRGB.jpg": 211,
    "G/2025/shoot/_EXPORT/CHECK/_DSC6491_v1_CHECK.jpg": 212,
    "G/2025/shoot/_EXPORT/WEB/000037.jpg": 213,
    "G/2025/shoot/_EXPORT/WEB/notes.txt": 30,
    "G/2025/shoot/CaptureOne/Cache/Proxies/a.cop": 300,
    "G/2025/shoot/CaptureOne/Settings166/_DSC6489.NEF.cos": 301,
    "G/2025/shoot/NKSC_PARAM/_DSC6491.NEF.nksc": 400,
    "G/2025/shoot/_OUTTAKES/_DSC6490.NEF": 500,
    "G/2025/shoot/_OUTTAKES/CaptureOne/Settings166/x.cos": 501,
    "G/2025/shoot/OLD_TIFFs/old.tif": 502,
    "G/2025/plain/IMG_0001.JPG": 600,
    "G/2025/plain/CaptureOne/Cache/c.cop": 601,
    "G/2025/plain/CaptureOne/Settings166/s.cos": 602,
    "G/2025/legacy/1. Selected/Lightroom_Export/IMG_3132.jpg": 700,
    "G/2025/legacy/1. Selected/IMG_3132.CR2": 701,
    "G/2025/legacy/IMG_3132.CR2": 702,
    "G/2025/legacy/IMG_9999.CR2": 703,
}


def build_base_tree(root):
    return make_tree(root, BASE_TREE)
