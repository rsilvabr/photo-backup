#!/usr/bin/env python3
"""selective_backup - selective backup of a photo archive.

For every folder that holds an export folder (any name containing the
configured marker, default: export), copy the exports plus the originals of
the exported photos (RAW, camera JPEG, NX Studio TIFF, sidecars), the
Capture One settings and the NX Studio NKSC_PARAM, mirroring the folder tree
on the destination. A later run can verify that the backup still matches.

The source is strictly READ-ONLY. On the destination only a short list is ever
deleted, each with proof or after a person typed the number of files (docs/safety.md):
old versions and TIFF originals past their days or chosen to make room, and a JPEG copy
whose JXL gives its very bytes back. A photo that changed on the source is asked about
(--changed); its old copy is MOVED to the versions folder first. Edit settings and
sidecars (AUTO_UPDATE_EXTENSIONS) are updated that way on every run.
"""

import sys

_MIN_PYTHON = (3, 12)
if sys.version_info[:2] < _MIN_PYTHON:
    sys.stderr.write(
        f"photo-backup needs Python {_MIN_PYTHON[0]}.{_MIN_PYTHON[1]} or newer; this is "
        f"Python {'.'.join(str(part) for part in sys.version_info[:3])} "
        f"({sys.executable}).\n")
    raise SystemExit(2)

import argparse
import bisect
import collections
import contextlib
import csv
import errno
import functools
import gzip
import hashlib
import io
import json
import math
import os
import queue
import re
import shutil
import signal
import sqlite3
import stat as stat_module
import struct
import subprocess
import tempfile
import threading
import time
import uuid
import zlib
from concurrent.futures import (FIRST_COMPLETED, ThreadPoolExecutor, TimeoutError as _FutureTimeout,
                                wait as _wait_futures)
from dataclasses import dataclass, field, replace as _replace_fields
from datetime import datetime, timedelta, timezone

__version__ = "0.14.3"

# ---- Export folders -------------------------------------------------------
EXPORT_NAME_CONTAINS = "export"     # a folder whose name contains this (any case) is an export folder
EXPORT_NAME_EXCLUDE = ""            # ';'-separated exact folder names (any case) that are NOT export folders
EXPORT_FORMATS = "jxl>tif>jpg"      # default --export-formats (see README: 'all', 'a>b>c' fallback, 'a+b' multiple)
EXCLUDE_EXPORT_SUBFOLDERS = ""      # ';'-separated folder names skipped INSIDE export folders (e.g. "JXL_mobile;WEB")
FORMAT_GROUPS = {                   # names usable in --export-formats -> extensions (lower case)
    "jxl": (".jxl",),
    "tif": (".tif", ".tiff"),
    "jpg": (".jpg", ".jpeg"),
    "png": (".png",),
    "heic": (".heic", ".heif", ".hif"),
    "psd": (".psd", ".psb"),
    "dng": (".dng",),
}

# ---- Originals beside the export folder ------------------------------------
RAW_EXTENSIONS = (".nef", ".nrw", ".cr2", ".cr3", ".crw", ".arw", ".srf", ".sr2",
                  ".raf", ".orf", ".rw2", ".dng", ".pef", ".srw", ".3fr", ".iiq",
                  ".x3f", ".erf", ".mrw", ".kdc", ".dcr",
                  ".rwl", ".rwz", ".fff", ".mos", ".gpr", ".arq", ".mef", ".cap", ".eip")
JPEG_EXTENSIONS = (".jpg", ".jpeg")
ANCHOR_EXTENSIONS = RAW_EXTENSIONS + (".jpg", ".jpeg", ".tif", ".tiff", ".png",
                                      ".heic", ".heif", ".hif", ".psd",
                                      ".jxl", ".psb", ".webp", ".avif",
                                      ".bmp")  # files whose stem can be a photo key
NOT_ORIGINALS = (".xmp", ".dop", ".pp3", ".txt", ".csv", ".db", ".ini", ".log",
                 ".json")           # never taken for the original of an exported photo. Any other file
                                    # beside the export folder is, when no kind above matches the export
SIDECAR_EXTENSIONS = (".xmp", ".dop", ".pp3")   # copied with an unselected RAW under --unselected raw
VIDEO_EXTENSIONS = (".mov", ".mp4", ".m4v", ".avi", ".mts", ".m2ts", ".mkv", ".3gp", ".mpg", ".mpeg",
                    ".wmv", ".webm", ".insv", ".braw", ".r3d", ".nev", ".crm", ".mxf")
                                    # named in the summary when one stays out of a folder with an export
NAME_SEPARATORS = "_-. ("           # a key must be followed by one of these in a longer name
UNSELECTED = "skip"                 # default --unselected: skip | raw | raw_or_jpeg | raw_jpeg | all

# ---- jxl-photo derivatives -------------------------------------------------------
COPY_JXLPHOTO_DERIVATIVES = False   # default for --derivatives: a JXL that jxl-photo derived from a
                                    # master (an sRGB/mobile copy) is skipped when that photo's master
                                    # is copied in the same run; it can be made again from the master
DERIVATIVE_TOKEN = "jxlphoto-derived:"   # XMP dc:Relation token of a jxl-photo derivative
MASTER_TOKEN = "jxlphoto-src:"           # ... and of a master (derivatives never carry it)
XMP_SCAN_LIMIT_MB = 4               # boxes read before the codestream at most, per JXL

# ---- Editor folders ---------------------------------------------------------
CAPTUREONE_FOLDER_NAMES = "CaptureOne"       # ';'-separated (any case)
CAPTUREONE_CACHE_NAMES = "Cache"             # ';'-separated subfolders of a Capture One folder skipped by default
COPY_CAPTUREONE_CACHE = False                # default for --c1-cache
NXSTUDIO_FOLDER_NAMES = "NKSC_PARAM"         # ';'-separated (any case); always copied whole

# ---- Folders without an export ----------------------------------------------
UNEXPORTED = "skip"                 # default --unexported: skip | copy

# ---- Inside sessions ----------------------------------------------------------
SESSION_LEAVE_OUT = "*"             # ';'-separated direct subfolders of a session (a folder with an export and
                                    # an original beside it) left out with all below them, "inside sessions";
                                    # '*' = every one that is not an export, Capture One or NKSC_PARAM folder.
                                    # manifest_backup.py's LeaveOut column replaces it per mode; a modes table
                                    # without that column uses it. Any other subfolder is judged alone.

# ---- Walk ---------------------------------------------------------------------
EXCLUDE_FOLDERS = ""                # ';'-separated folder names (any case) skipped anywhere
SYSTEM_SKIP_FOLDERS = "$RECYCLE.BIN;System Volume Information"

# ---- Copy and verify ------------------------------------------------------------
VERIFY_COPY = "hash"                # default --verify-copy: none | size | hash
ADOPT_BY_HASH = False               # default --adopt-by-hash: adopt a backup file that has no row only when its
                                    # bytes are the source's (both are read); same size, other date: adopted, its
                                    # date set to the source's (a backup made by another program)
CHANGED_ODD_MIN = 500               # backup: more changed photos than this, and more than CHANGED_ODD_PERCENT of
CHANGED_ODD_PERCENT = 20            # the files compared, are no normal day (a clock, a cloned disk, a program that
                                    # damaged or encrypted them): a person types their number, and a run without
                                    # one leaves them, whatever was answered before (--allow-mass-change)
CHANGED_ODD_MANY = 5000             # ... nor are more than this, whatever their share (in 400,000 files 20 % is
                                    # 80,000)
CHECK_MAX_GB = 50                   # backup: files whose date in the backup is not the one it recorded are read,
                                    # to tell a new date from a damaged file: at most this much a run
                                    # (--check-gb); the next runs go on; 0 = no limit. As much again of the source:
                                    # files that something wrote to or touched since their backup
CHECK_DRY_RUN_GB = 5                # ... in a dry run, which cannot remember what it read (but for the files with a
                                    # new date and the same size: they decide what is asked)
SPACE_MARGIN_GB = 20.0              # free space kept on the destination (default --space-margin-gb)
MTIME_TOLERANCE_S = 2.0             # FAT/exFAT store mtimes in 2 s steps
COPY_CHUNK_MB = 8
READ_AHEAD_MB = 512                 # backup: source data read ahead in RAM while the destination writes; 0 = one disk at a time
SMALL_FILE_KB = 102400              # backup: files below this are flushed to disk in batches
FLUSH_BATCH_FILES = 50              # backup: files per flush batch and per catalog commit; 1 = flush each file
FLUSH_THREADS = 8                   # backup: simultaneous flushes of a batch (measured on a USB HDD: 8 beat 1 and 32)
TEMP_SUFFIX = ".pbtmp"              # in-progress copy, next to its final name
DEST_CHECK_AFTER_ERRORS = 20        # backup: after this many failed copies in a row, test the destination
                                    # (write and remove a temp file in CATALOG_FOLDER); it fails = stop; 0 = never
CATALOG_FOLDER = "_photo_backup"    # under the destination: catalog.sqlite + versions\
ORIGINALS_FOLDER = "originals"      # under CATALOG_FOLDER: the TIFF copies a JXL replaced, one folder per run
VERSIONS_KEEP_DAYS = None           # days a run folder of versions\ (old copies of changed files, JXL undone or
                                    # made again) is kept; then the first real backup on or after that day
                                    # deletes it. None = never (offered only when space is short); 0 = not kept:
                                    # deleted at once, after the number of files is typed (with --yes the files
                                    # whose old copy would go are left as they are, exit 1).
ORIGINALS_KEEP_DAYS = None         # the same for originals\ (the TIFF copies a JXL replaced)
PROGRESS_EVERY_S = 5.0
PROGRESS_RECENT_S = 600.0           # the progress's "last 10 min": its speed and its ETA, beside the whole run's
                                    # (which reacts slowly: RAW to small JPEGs, an SMR disk slowing down); long
                                    # enough that 16 conversions finishing in bursts do not make it jump
AUTO_UPDATE = True                  # default: changed edit settings/sidecars are updated without --update-changed
AUTO_UPDATE_EXTENSIONS = (".xmp", ".dop", ".pp3", ".cos", ".comask", ".nksc")  # small files rewritten by every edit

DETECT_MOVES = True                 # default: a NEW file that is a moved/renamed catalogued file is moved inside the backup (--no-detect-moves)
ASK_MINUTES = 10                    # before a copy may leave for being gone, every file that could be its photo
                                    # is asked (read in part, once): at most so long in a run; what was not asked
                                    # stays, and the next run goes on; 0 = no limit
ORPHANS_FOLDER = "orphans"          # under CATALOG_FOLDER: where --move-orphans puts backup files whose source is gone
ASKED_FILE = "asked.sqlite"         # under CATALOG_FOLDER: what those files said; deleted, they are asked again
BACKUP_ID_FILE = "volume.json"      # under CATALOG_FOLDER: the identity of this backup (F2)
ORPHANS_MAX_PERCENT = 20            # --move-orphans: more than this % of the catalogued files, and at least
ORPHANS_MAX_MIN = 5                 # ORPHANS_MAX_MIN, is another disk at the letter more often than a clean-up: a
                                    # person types the number, --yes moves nothing (exit 1); 0 % = no limit
RESUME_FILE = "resume_plan.jsonl.gz"  # under CATALOG_FOLDER: the plan of the last real backup that left work,
                                    # for --resume (one file of ours, rewritten by each such run, bound to the
                                    # catalog; never under a source: the backup never is)
SAVE_RESUME_PLAN = True             # a real backup with something to copy or convert saves its plan there
                                    # first (5-10 MB for 426 000 files); False = never (--resume finds none)
RESUME_MAX_DAYS = 7                 # --resume refuses a saved plan older than this many days (counted from
                                    # the start of the run that made it); 0 = no resume at all
VERIFY_MAX_GB = 0.0                 # default --max-gb for --verify full: 0 = verify everything
VERIFY_PARALLEL = True              # --verify full: read the backup copy and the source at the same time when they
                                    # are on two drives (the time of the slower disk, not the sum); False = one
                                    # after the other (two partitions of ONE hard disk)
VERIFY_COMMIT_S = 30.0              # --verify full: the catalog is written at least this often, so a verify that
                                    # is interrupted keeps what it had checked
VERIFY_QUICK_USES_PLAN = True       # --verify quick: the size and date of a source file come from the listing the
                                    # plan has just made (as the backup itself decides UP_TO_DATE), not from one
                                    # more question per file (425 000 on a cold disk). False = ask for each one:
                                    # a file listed but whose own record is refused is then SOURCE_UNREADABLE
                                    # (a --verify full reads every file and says it either way)
SUMMARY_FOLDER_LINES = 25           # lines of the per-folder table in the summary (the CSV has all)
SUMMARY_INSIDE_NAMES = 5            # subfolder names shown under "inside sessions" (the _inside.csv has all)

# ---- TIFF and JPEG as JXL in the backup (jxl-photo) ---------------------------------------
JXLPHOTO = ""                       # jxl-photo's jxl_photo.py (or jxl-photo.exe): converts a TIFF or a JPEG to
                                    # JXL in the backup and back on restore; "" = no conversion (--jxlphoto)
JXLPHOTO_MIN_VERSION = "2.31.2"     # the oldest jxl-photo a backup runs (docs/jxlphoto_contract.md):
                                    # the release that passes the 26 items (JP-26 since 2.31.2-dev5,
                                    # JP-25 since dev2); its test versions refused; older = exit 2
JXLPHOTO_RESTORE_MIN_VERSION = "2.30.0"  # the oldest the restore runs to make a file back (the
                                    # decode and the JPEG rebuild did not change since): the
                                    # jxl-photo kept in an older backup still restores it
TIFF_JXL_PROFILES = {               # the manifest's Tiff column (or --tiff) names one; "copy" = the TIFF as is.
    "jxl": {"distance": 0.05,       # jxl-photo picks per TIFF: a film scan gets scan_distance, an 8-bit
            "scan_distance": 0,     # TIFF eight_bit_distance, any other TIFF distance (0 = lossless)
            "eight_bit_distance": 0},
}
TIFF_EXTENSIONS = (".tif", ".tiff") # what a profile converts (outside the export folders)
TIFF_JXL_EFFORT = 7                 # cjxl effort of the TIFF conversions
JPEG_JXL_EXTENSIONS = (".jpg", ".jpeg")  # what the Jpeg column's `jxl` (or --jpeg jxl) keeps as JXL: every one,
                                    # exports too -- a JPEG comes back byte for byte
JPEG_JXL_EFFORT = 5                 # cjxl effort of the JPEG transcodes: lossless at any effort; measured on
                                    # 60 real JPEGs, 3, 5 and 7 give the same size; 16 at a time 5 was 30% faster
                                    # than 7 (alone, the same; 9: 8x slower). A JPEG already kept as JXL is not
                                    # made again for it.
JXL_WORKERS = 0                     # files converted (and restored) at the same time, one jxl-photo or
                                    # djxl each; 0 = one per physical core (16 on a 16-core CPU: as fast as
                                    # 32, measured, with a third of the CPU left free)
JXL_TIFF_WORKERS = 0                # of them, TIFFs at the same time (a 45 MP TIFF takes a few GB of RAM
                                    # and cjxl uses every core); 0 = a quarter of the CPUs, at most one per
                                    # 4 GB of free RAM
DJXL = ""                           # libjxl's djxl: rebuilds a JPEG from its JXL for the proof and the
                                    # restore, 3x faster than through jxl-photo; "" = found on PATH,
                                    # "none" = always through jxl-photo
JXL_TIMEOUT_MIN = 30                # a conversion that takes longer is given up: the file is copied as is
JXLPHOTO_SERVE = True               # jxl-photo runs as one process per worker that converts file after
                                    # file (its --serve mode, 2.31.0-rc3 and newer; docs/jxlphoto_contract.md,
                                    # JP-23): Python, its imports and ExifTool start once per worker, not once
                                    # per file. False = one jxl-photo per file, as up to v0.14.0-rc6. A
                                    # jxl-photo without it (the restore runs 2.30.0 and newer) runs one per file
CONVERT_GIVE_UP_AFTER = 2           # a TIFF or JPEG jxl-photo could not convert in this many runs in a
                                    # row (the same file, jxl-photo and settings) stays the copy as it is,
                                    # not tried again: no longer a failure of the run ("not converted
                                    # again" in the summary). A changed file, another jxl-photo, other
                                    # settings or --retry-conversions try again; 0 = always try again
CONVERT_COMMIT_S = 2.0              # copies and conversions: the catalog is written after a JXL is put in place once
                                    # this many seconds passed since the last write (and every
                                    # FLUSH_BATCH_FILES files): a hard stop (taskkill /F, a power cut) loses
                                    # the rows of at most that much, which the next run makes again (it was
                                    # every 50 files: 45 TIFF made again on 27/11); 0 = after every file
JXL_WORK_DIR = ""                   # where the conversions run, each in a folder of its own, jxl-photo's
                                    # own temp files too: "" = the system's temp folder (an SSD on most
                                    # PCs). The backup's disk then gets each finished JXL from one writer,
                                    # in turn, verified. --work-dir sets it for one run (the menu
                                    # remembers one per computer: [4] Settings)
JXL_WORK_FOLDER = "pbconv"          # this tool's folder inside JXL_WORK_DIR: one folder per running backup
                                    # (one plain name; a run removes only folders that carry its mark)
KEEP_TOOLS_IN_BACKUP = True         # every real run keeps photo-backup (and JXLPHOTO's jxl-photo) in
                                    # <dest>\_photo_backup\tools\, one folder per version, never replaced
KEEP_TOOLS_EXTRA = ()               # more files or folders kept there (the .zip of photo-backup-exe and of
                                    # jxl-photo-exe): copied once each, never replaced
TOOLS_FOLDER = "tools"              # under CATALOG_FOLDER

# ---- Logs ---------------------------------------------------------------------------
LOG_DIR = os.environ.get("PHOTOBACKUP_LOG_DIR") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "Logs")
PLAN_CSV_UP_TO_DATE = False         # _plan.csv of a run that copies: also one line per UP_TO_DATE file (83 MB a
                                    # run on a 425 000-file backup). A --dry-run always lists every planned file
VERIFY_CSV_OK = False               # _verify.csv and the verify's _plan.csv: also one line per file that is OK

# ---- Categories ---------------------------------------------------------------------
CAT_EXPORT = "export"
CAT_SOURCE = "source"
CAT_UNSELECTED = "unselected"
CAT_CAPTURE_ONE = "capture_one"
CAT_NX_STUDIO = "nx_studio"
CAT_UNEXPORTED = "unexported"
CAT_ADDED = "added"
CAT_WHOLE = "whole"

ST_NEW = "NEW"
ST_CHANGED = "CHANGED"
ST_UP_TO_DATE = "UP_TO_DATE"
ST_MOVED = "MOVED"

# how a run takes a file (PlannedFile.came; _Came.how in the catalog table `came_as`): what decides
# whether a copy leaves a Mirror=selection line that no longer selects it (_Lines.why)
_CAME_WHOLE = "whole"               # its folder had no export: copied whole, by a line that does (`+`, Whole)
_CAME_LINE = "line"                 # by a Whole line, from a shoot that has an export
_CAME_SESSION = "session"           # by an export of its shoot, or with one that chose photos
_CAME_BLIND = "blind"               # with a shoot whose exports name no original (film scans)
_CAME_WIDE = "wide"                 # not exported: by the width of its line. With the width: "wide:raw_or_jpeg"
_CAME_ADDED = "added"               # by AddFolders / AddWhole of a folder with an export: "added:all"
_WIDTHS = ("skip", "raw", "raw_or_jpeg", "raw_jpeg", "all")     # --unselected, each more than the one before

SCHEMA_VERSION = "3"                # 2 (v0.14.0-rc2): the table of TIFFs kept as JXL ("converted");
                                    # 3 (v0.14.0-rc3): its kind (tiff / jpeg) and lossless columns


def _split_names(value):
    """Split a ';'-separated settings string into stripped, non-empty names."""
    return [part.strip() for part in str(value).split(";") if part.strip()]


def _fold_set(value):
    return {name.casefold() for name in _split_names(value)}


_SCRIPTS = ("selective_backup", "manifest_backup", "mirror_backup", "restore_backup",
            "captureone_backup", "photo_backup")


def _program_name(default="selective_backup"):
    """'mirror_backup 0.14.0-rc1': the script this process runs (the name it
    was started with, when it is one of this project's) and the version. It
    heads the summary, the console's title and the catalog's record of who
    created and last wrote it."""
    name = os.path.splitext(os.path.basename(sys.argv[0] or ""))[0] if sys.argv else ""
    return f"{name if name in _SCRIPTS else default} {__version__}"


# The commands of the Windows program (photo-backup-exe: one photo-backup.exe that
# runs these same scripts) for each script; the menu is the exe on its own.
_EXE_COMMANDS = {"photo_backup.py": "", "selective_backup.py": "backup",
                 "manifest_backup.py": "manifest", "restore_backup.py": "restore",
                 "captureone_backup.py": "captureone", "mirror_backup.py": "mirror"}


def _run_command(script):
    """How a person starts `script` on this computer, for the hints we print:
    `python photo_backup.py`, or in the Windows program `photo-backup.exe` and
    its command (`photo-backup.exe captureone`)."""
    if getattr(sys, "frozen", False):
        command = _EXE_COMMANDS.get(script, "")
        return f"{os.path.basename(sys.executable)} {command}".rstrip()
    return f"python {script}"


def _set_console_title(text):
    """Show `text` (a program and its version) in the console window's title and
    the taskbar. Windows only, and only on a real console; never an error."""
    if os.name != "nt":
        return
    try:
        if not sys.stdout.isatty():
            return
        import ctypes
        ctypes.windll.kernel32.SetConsoleTitleW(str(text))
    except (AttributeError, OSError, ValueError):
        pass


def _io(path):
    """Extended-length Windows path for every filesystem call."""
    path = os.path.abspath(path)
    if path.startswith("\\\\?\\"):
        return path
    if path.startswith("\\\\"):
        return "\\\\?\\UNC\\" + path[2:]
    return "\\\\?\\" + path


def _exists(path):
    return os.path.exists(_io(path))


SOURCE_PRESENT = "present"
SOURCE_MISSING = "missing"
SOURCE_UNREADABLE = "unreadable"


def _source_stat(path):
    """(state, stat) of a source file: SOURCE_PRESENT with its stat, or
    SOURCE_MISSING / SOURCE_UNREADABLE with None.
    MISSING needs positive proof: the system answered "does not exist" AND the
    nearest folder above that does exist could be listed. Any other error --
    access denied, a drive or share that does not answer, nothing above it
    that exists (a drive not connected) -- is UNREADABLE: a source that cannot
    be reached is never a source that is gone."""
    try:
        return SOURCE_PRESENT, os.stat(_io(path), follow_symlinks=False)
    except FileNotFoundError:
        pass
    except OSError:
        return SOURCE_UNREADABLE, None
    parent = os.path.abspath(path)
    while True:
        up = os.path.dirname(parent)
        if up == parent:
            return SOURCE_UNREADABLE, None
        parent = up
        try:
            # the folder itself, never what a link of that name leads to: a
            # junction whose target is not connected is then listed below and
            # fails -- unreadable, never "missing" (finding 3 of the rc1 review)
            os.stat(_io(parent), follow_symlinks=False)
        except FileNotFoundError:
            continue
        except OSError:
            return SOURCE_UNREADABLE, None
        try:
            with os.scandir(_io(parent)) as entries:
                next(entries, None)
        except OSError:
            return SOURCE_UNREADABLE, None
        return SOURCE_MISSING, None


def _source_state(path):
    """SOURCE_PRESENT, SOURCE_MISSING or SOURCE_UNREADABLE: see _source_stat."""
    return _source_stat(path)[0]


def _trailing_dot_folder(path):
    """The first part of `path` whose name ends in '.' or a space, or None.
    Windows drops that ending when it opens the path: the part is read as the
    folder without it, and what it really holds is never seen."""
    drive, rest = os.path.splitdrive(path)
    current = drive
    for part in rest.replace("/", "\\").split("\\"):
        if not part:
            current += "\\"
            continue
        current = os.path.join(current, part) if current else part
        if part not in (".", "..") and part[-1] in ". ":
            return current
    return None


def _duplicate_message(rel, kept, other):
    """The error of two planned files with one destination path (v0.12.0):
    true in both cases (S8 of the 261111 review)."""
    dotted = _trailing_dot_folder(kept) or _trailing_dot_folder(other)
    if dotted is not None:
        plain = dotted.rstrip(". ") or dotted
        return (f"ERROR duplicate destination {rel}: {dotted} ends with a dot or a space, "
                f"and Windows cannot read it apart from {plain}: what is in {dotted} is NOT "
                f"backed up (rename it); {rel} holds the file of {plain} "
                f"(read as {kept} and as {other})")
    return (f"ERROR duplicate destination {rel}: {kept} and {other} are two files with the "
            f"same destination path; only {kept} has a copy, {other} is NOT backed up")


def _under_sources(path, sources):
    """Whether `path` is under one of the (source, base) pairs of this run."""
    return any(_is_under(path, source) for source, _base in sources)


def _candidate_prefixes(stem):
    """Prefixes of `stem` that end right before a separator, shortest first,
    then `stem` itself. 'DSC_9360_ProPhoto-g22_v1' -> ['DSC', 'DSC_9360',
    'DSC_9360_ProPhoto', 'DSC_9360_ProPhoto-g22', 'DSC_9360_ProPhoto-g22_v1'].
    A prefix is never empty: '_DSC6489_x' -> ['_DSC6489', '_DSC6489_x']."""
    out = [stem[:i] for i in range(1, len(stem)) if stem[i] in NAME_SEPARATORS]
    out.append(stem)
    return out


def _folder_matches(name, patterns):
    """True when `name` matches one of `patterns`: case-insensitive, only '*'
    is a wildcard, every other character literal ('[FINAL]' is a name, not a
    character class)."""
    folded = name.casefold()
    for pattern in patterns:
        regex = re.escape(str(pattern).casefold()).replace(r"\*", ".*")
        if re.fullmatch(regex, folded):
            return True
    return False


def _original_kept(name, raw_stems, originals, all_sidecars, photo_stems=None):
    """Whether an original beside an export is copied under `originals`.
    raw_stems: casefolded stems of the RAW files of that folder. With
    all_sidecars every sidecar is kept; otherwise only the sidecars of a photo
    of the folder (photo_stems, default raw_stems). A JPEG is kept by raw_jpeg
    always and by raw_or_jpeg only when no RAW of the photo is beside it (the
    photo would otherwise have no copy). Any other photo file (a TIFF, PNG,
    HEIC or PSD of ANCHOR_EXTENSIONS) is kept by both under that same rule:
    a camera that wrote TIFF originals, a developed TIFF whose RAW is not
    there. "X (2).JPG" is another file, not a variant of X: only a RAW named
    "X (2)" pairs with it."""
    stem, ext = os.path.splitext(name)
    folded_ext = ext.casefold()
    if folded_ext in RAW_EXTENSIONS:
        return True
    if originals == "all":
        return True
    if folded_ext in SIDECAR_EXTENSIONS:
        if all_sidecars:
            return True
        stems = raw_stems if photo_stems is None else photo_stems
        return any(prefix.casefold() in stems for prefix in _candidate_prefixes(stem))
    if folded_ext in JPEG_EXTENSIONS and originals == "raw_jpeg":
        return True
    if folded_ext in ANCHOR_EXTENSIONS and originals in ("raw_or_jpeg", "raw_jpeg"):
        prefixes = [stem] if _DUP_COUNTER.search(stem) else _candidate_prefixes(stem)
        return not any(prefix.casefold() in raw_stems for prefix in prefixes)
    return False


_MERGED_NAME = re.compile(r"[-_ ](?:pano(?:rama)?|stitch(?:ed)?|merged?)(?![a-z])|-hdr(?![a-z])")
                                    # what follows the photo's name in one picture made of several
_DUP_COUNTER = re.compile(r" \(\d+\)")   # Windows' duplicate counter: "DSC_0001 (2)"
_DUP_KEY = re.compile(r"^(.*) \(\d+\)$")


# Kinds of ANCHOR_EXTENSIONS that v0.14.0 did not know. They are photos like the others, but
# they never decide what v0.14.0 decided without them: which original an export has (they are
# looked at second, _Planner._session) and whether a folder is a session (its subfolders would
# be left out): no mode copies less than before
_LATER_KINDS = frozenset({".rwl", ".rwz", ".fff", ".mos", ".gpr", ".arq", ".mef", ".cap", ".eip",
                          ".psb", ".webp", ".avif", ".bmp"})


def _may_be_original(folded_ext):
    """Whether a file of this kind beside an export folder can be the original of an export
    that matches no known kind (v0.14.1): anything but a sidecar, a text or a list."""
    return bool(folded_ext) and folded_ext not in NOT_ORIGINALS \
        and folded_ext not in SIDECAR_EXTENSIONS and folded_ext not in AUTO_UPDATE_EXTENSIONS


def _source_keys(selected_keys):
    """The keys whose originals are copied: the selected ones plus, for a key
    with a duplicate counter, the name without it. '0005 (2)' is often a
    rescan of the same film frame as '0005' (both were copied before v0.5.0);
    for two camera photos it only copies one original more -- never fewer."""
    keys = set(selected_keys)
    for key in selected_keys:
        match = _DUP_KEY.match(key)
        if match:
            keys.add(match.group(1))
    return keys


def _match_key(stem, anchors):
    """The photo key of an export stem: its shortest prefix that is an original
    beside the export, extended by a duplicate counter when that longer name is
    an original too ('DSC_0001 (2)_v1' -> 'dsc_0001 (2)', not 'dsc_0001',
    when both DSC_0001 and DSC_0001 (2) are there). None when nothing matches."""
    for prefix in _candidate_prefixes(stem):
        if prefix.casefold() in anchors:
            counter = _DUP_COUNTER.match(stem, len(prefix))
            if counter and stem[:counter.end()].casefold() in anchors:
                return stem[:counter.end()].casefold()
            return prefix.casefold()
    return None


_JXL_CONTAINER = b"\x00\x00\x00\x0cJXL \r\n\x87\n"


def _jxl_xmp(path):
    """The XMP box of a JXL container, as bytes, or None: a bare codestream, a
    compressed (brob) or missing XMP box, one past XMP_SCAN_LIMIT_MB, a read
    error."""
    limit = XMP_SCAN_LIMIT_MB * 1024 * 1024
    try:
        with open(_io(path), "rb") as handle:
            if handle.read(12) != _JXL_CONTAINER:
                return None
            pos = 12
            size = os.fstat(handle.fileno()).st_size
            while pos < min(size, limit):
                handle.seek(pos)
                header = handle.read(16)
                if len(header) < 8:
                    return None
                length, kind = struct.unpack(">I4s", header[:8])
                head = 8
                if length == 1:
                    if len(header) < 16:
                        return None
                    length = struct.unpack(">Q", header[8:16])[0]
                    head = 16
                elif length == 0:
                    length = size - pos
                if length < head or kind in (b"jxlc", b"jxlp"):
                    return None
                if kind == b"xml ":
                    if length > limit:
                        return None
                    handle.seek(pos + head)
                    return handle.read(length - head)
                pos += length
    except OSError:
        return None
    return None


def _jxl_role(path):
    """'derivative', 'master' or None for a .jxl, from the jxl-photo tokens in
    its XMP box. Only positive evidence counts: a bare codestream, a
    compressed (brob) or missing XMP box, both tokens, a read error -> None."""
    xmp = _jxl_xmp(path)
    if xmp is None:
        return None
    derived = DERIVATIVE_TOKEN.encode() in xmp
    master = MASTER_TOKEN.encode() in xmp
    if derived and not master:
        return "derivative"
    if master and not derived:
        return "master"
    return None


JXL_WHOLE = "whole"             # _jxl_state: it can stand for its photo
JXL_DERIVED = "derived"         # ... a copy made from a master (a small one, sRGB)
JXL_HIDDEN = "hidden"           # ... its XMP is there and cannot be read: what it says is not known
JXL_DAMAGED = "damaged"         # ... empty, no JXL, cut


def _jxl_state(path):
    """(state, why) of a .jxl that would take the place of its photo's TIFF in the backup
    (v0.14.1). Whole: a bare codestream (it has no place for a mark), no XMP (another
    program's), an XMP without our marks, a JPEG kept byte for byte (a `jbrd` box) whatever
    its XMP. Derived: jxl-photo says it was made from a master. Hidden: the XMP is compressed
    (cjxl on a JXL, ExifTool with -api Compress=1), larger than XMP_SCAN_LIMIT_MB, or says after
    the picture what it leaves out. Damaged: empty, not a JXL, a box that ends past the end of the file, no picture (or
    not the last part of it).
    Reads the heads of the boxes and the XMP."""
    limit = XMP_SCAN_LIMIT_MB * 1024 * 1024
    try:
        with open(_io(path), "rb") as handle:
            size = os.fstat(handle.fileno()).st_size
            head = handle.read(12)
            if not head:
                return JXL_DAMAGED, "it is empty"
            if head[:2] == b"\xff\x0a":
                return JXL_WHOLE, None
            if head != _JXL_CONTAINER:
                return JXL_DAMAGED, "it is not a JXL"
            pos, hidden, derived, archive, picture, last = 12, None, False, False, False, True
            while pos < size:
                handle.seek(pos)
                header = handle.read(20)
                if len(header) < 8:
                    return JXL_DAMAGED, "it is cut"
                length, kind = struct.unpack(">I4s", header[:8])
                start = 8
                if length == 1:
                    if len(header) < 16:
                        return JXL_DAMAGED, "it is cut"
                    length, start = struct.unpack(">Q", header[8:16])[0], 16
                elif length == 0:           # the last box: to the end of the file
                    length = size - pos
                if length < start or pos + length > size:
                    return JXL_DAMAGED, "it is cut: a part ends after the end of the file"
                # a picture in parts (jxlp): each has its number, the last one its highest bit
                if kind == b"jxlp":
                    part = header[start:start + 4]
                    picture, last = True, len(part) == 4 and bool(part[0] & 0x80)
                elif kind == b"jxlc":
                    picture = last = True
                archive = archive or kind == b"jbrd"
                if kind == b"brob" and header[start:start + 4] == b"xml ":
                    hidden = "its XMP is compressed"
                elif kind == b"xml ":
                    if length > limit:
                        hidden = "its XMP is larger than XMP_SCAN_LIMIT_MB"
                    else:
                        handle.seek(pos + start)
                        xmp = handle.read(length - start)
                        derived = derived or DERIVATIVE_TOKEN.encode() in xmp
                        if (picture or pos >= limit) and _LEFTOUT_TOKEN.encode() in xmp:
                            hidden = "its marks are where _jxl_xmp does not look"
                pos += length
    except OSError as exc:
        return JXL_DAMAGED, f"it cannot be read ({exc.strerror or exc})"
    if not picture:
        return JXL_DAMAGED, "there is no picture in it"
    if not last:
        return JXL_DAMAGED, "it is cut: the last part of the picture is not there"
    if derived:
        return JXL_DERIVED, "it is a copy made from a master"
    if hidden and not archive:
        return JXL_HIDDEN, hidden
    return JXL_WHOLE, None


_JXLPHOTO_TOKEN = re.compile(rb"jxlphoto-[a-z0-9]+:[^\s<>\"']*", re.IGNORECASE)


def _jxl_tokens(path):
    """{name: [values]} of the jxl-photo tokens ('jxlphoto-srcsum:ab12...') in
    a JXL's XMP box; {} when the box cannot be read. Names in lower case."""
    tokens = {}
    for match in _JXLPHOTO_TOKEN.finditer(_jxl_xmp(path) or b""):
        name, _, value = match.group().decode("utf-8", "replace").partition(":")
        tokens.setdefault(name.casefold(), []).append(value)
    return tokens


_LEFTOUT_TOKEN = "jxlphoto-leftout"     # JP-25: what a JXL does not hold of its source
_JXLPHOTO_LEFTOUT_SINCE = "2.31.2-dev2"     # ... the first jxl-photo that writes it
_LEFTOUT_CLASSES = {"picture_left_out": "picture"}     # ... and the class of a serve answer's
                                        # not_perfect that says it without a mark; a metadata
                                        # finding with no mark is for the report only (plan,
                                        # question 2), and a single call never sees it (m1)
_JXLPHOTO_ERROR_SUFFIX = "_jxlphoto-error.jxl"  # a JXL jxl-photo set aside: its pixels failed


def _leftout(values):
    """[(kind, what)] of `jxlphoto-leftout` values (JP-25: 'picture:photoshop-
    layers', 'metadata:tifftag-51169'): kind in lower case as written -- a kind
    that is neither 'picture' nor 'metadata' is kept as it is, and counts as
    picture (_leaves_picture_out)."""
    found = []
    for value in values or ():
        kind, _sep, what = str(value).partition(":")
        found.append((kind.casefold(), what))
    return found


def _leaves_picture_out(left_out):
    """Whether (kind, what) entries say part of the picture is left out: a
    `picture` entry, or one of a kind photo-backup does not know (it fails
    closed: JP-25)."""
    return any(kind != "metadata" for kind, _what in left_out)


def _leftout_text(left_out):
    """'photoshop-layers, tifftag-51169': what is left out, for a log line."""
    names = []
    for kind, what in left_out:
        name = what or kind or "content"
        if kind not in ("picture", "metadata"):
            name = f"{kind}:{what}"
        if name not in names:
            names.append(name)
    return ", ".join(names)


def _is_jxlphoto_error_name(name):
    """A JXL jxl-photo set aside because its pixels failed the check
    (`<name>_jxlphoto-error.jxl`): never the photo's JXL in a selection."""
    return os.path.basename(name).casefold().endswith(_JXLPHOTO_ERROR_SUFFIX)


def _jxlphoto_srcsum(sha256_hex):
    """The `jxlphoto-srcsum` jxl-photo writes into a JXL made from a file whose
    SHA-256 is `sha256_hex`: its content id of one source, the first 16 hex
    digits of the SHA-256 of that file's raw SHA-256 (jxl_photo_common.
    _file_content_id). A JXL that carries it was made from those very bytes."""
    return hashlib.sha256(bytes.fromhex(sha256_hex)).hexdigest()[:16]


def _parse_formats(spec):
    """Return (mode, groups); mode is 'all', 'fallback' (a>b>c) or 'multi' (a+b)."""
    text = spec.strip().casefold().replace(" ", "")
    if not text:
        raise ValueError("--export-formats is empty; valid groups: " + ", ".join(FORMAT_GROUPS))
    if text == "all":
        return ("all", ())
    if ">" in text and "+" in text:
        raise ValueError("--export-formats cannot mix '>' and '+'; valid groups: " + ", ".join(FORMAT_GROUPS))
    if ">" in text:
        mode, sep = "fallback", ">"
    else:
        mode, sep = "multi", "+"
    groups = text.split(sep)
    for group in groups:
        if not group or group not in FORMAT_GROUPS:
            raise ValueError(
                "--export-formats: unknown group "
                + repr(group) + "; valid groups: " + ", ".join(FORMAT_GROUPS))
    return (mode, tuple(groups))


def _gb(n):
    """'654.9 GB'; from 1,000 GB on '1.38 TB' (v0.14.0-rc4: easier to read)."""
    return f"{n / 1e12:.2f} TB" if n >= 1e12 else f"{n / 1e9:.1f} GB"


def _num(n):
    """'419,711': a count a person reads (v0.14.0-rc4)."""
    return f"{n:,}" if isinstance(n, int) else str(n)


SUMMARY_LABEL_WIDTH = 53                # the label column of the summary's tables


def _summary_row(label, files=None, size=None, rest=""):
    """A line of a summary table: label | files | size, then `rest`. `files` is
    a count or a short text ('2 folders')."""
    count = "" if files is None else (_num(files) if isinstance(files, int) else str(files))
    amount = "" if size is None else _gb(size)
    line = f"  {label:<{SUMMARY_LABEL_WIDTH}} {count:>9} {amount:>10}".rstrip()
    return f"{line}   {rest}" if rest else line


def _summary_header(title):
    return f"{title:<{SUMMARY_LABEL_WIDTH + 2}} {'files':>9} {'size':>10}"


def _hms(seconds):
    seconds = int(max(seconds, 0))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h{m:02d}m"


class _Speed:
    """The speed and the time left of a long run (copy, verify, conversion,
    restore): over the whole run and over the last PROGRESS_RECENT_S once that
    much has passed, each with its own ETA (v0.14.0-rc4; both ETAs since rc6:
    one ETA alone said 16 h, then 3 h, in a conversion that took 22 h -- the
    two side by side show when the pace is changing)."""

    def __init__(self):
        self.started = time.monotonic()
        self.samples = collections.deque([(self.started, 0)])   # (time, bytes done)

    def text(self, done_bytes, total_bytes):
        """'whole run 85 MB/s (ETA 2h10m), last 10 min 40 MB/s (ETA 3h05m)';
        ETA ? = nothing done (in the window)."""
        now = time.monotonic()
        self.samples.append((now, done_bytes))
        while len(self.samples) > 2 and self.samples[1][0] <= now - PROGRESS_RECENT_S:
            self.samples.popleft()          # the oldest kept is just outside the window
        left = max(total_bytes - done_bytes, 0)

        def pace(name, moved, seconds):
            rate = moved / seconds if seconds > 0 else 0
            return f"{name} {rate / 1e6:.0f} MB/s (ETA {_hms(left / rate) if rate > 0 else '?'})"

        text = pace("whole run", done_bytes, now - self.started)
        then, then_bytes = self.samples[0]
        if PROGRESS_RECENT_S > 0 and now - self.started >= PROGRESS_RECENT_S and now > then:
            text += ", " + pace(f"last {PROGRESS_RECENT_S / 60:g} min", done_bytes - then_bytes,
                                now - then)
        return text


def _stderr_is_console():
    try:
        return sys.stderr is not None and sys.stderr.isatty()
    except (AttributeError, ValueError, OSError):
        return False


class _Reading:
    """While a plan reads the sources -- a manifest of a whole archive lists
    over a million names, for minutes --, a line every PROGRESS_EVERY_S: the
    folders and files read so far, the time, the folder now; a manifest also
    says which line it reads. On a real console only (stderr a terminal: the
    menu, the Task Scheduler's window), never into a log, a pipe or a test."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.folders = self.files = 0
        self.started = self.said = time.monotonic()
        self.on = _stderr_is_console()

    def _say(self, text):
        print(text, file=sys.stderr, flush=True)

    def line(self, index, count, folder):
        if self.on:
            self._say(f"Reading [{index}/{count}] {folder}")

    def folder(self, path, files):
        self.folders += 1
        self.files += files
        now = time.monotonic()
        if self.on and now - self.said >= PROGRESS_EVERY_S:
            self.said = now
            elapsed = int(now - self.started)
            where = path if len(path) <= 70 else "..." + path[-67:]
            self._say(f"  read {_num(self.folders)} folders, {_num(self.files)} files "
                      f"({elapsed // 60}:{elapsed % 60:02d})  {where}")


_READING = _Reading()


def _read_chunks(handle):
    """The data of an open file, in chunks of COPY_CHUNK_MB at most. A read
    never asks for more than the file is known to still hold, plus one byte
    (the read that finds the end): Python allocates what is asked for, and
    COPY_CHUNK_MB for every 300-byte sidecar cost 2.5 ms a read. A file that
    grew while it was read is still read to its real end."""
    limit = max(1, int(COPY_CHUNK_MB * 1024 * 1024))
    try:
        left = os.fstat(handle.fileno()).st_size
    except OSError:
        left = None
    while True:
        chunk = handle.read(limit if left is None else min(limit, left + 1))
        if not chunk:
            return
        yield chunk
        if left is not None:
            left -= len(chunk)
            if left < 0:        # it grew: its size says nothing any more
                left = None


class _Cancelled(Exception):
    """A read on another thread was told to stop (the run is ending)."""


def _sha256_file(path, cancel=None):
    """sha256 of a file. `cancel` (a threading.Event) stops a read that runs
    on a thread of its own, between two chunks."""
    hasher = hashlib.sha256()
    with open(_io(path), "rb") as handle:
        for chunk in _read_chunks(handle):
            if cancel is not None and cancel.is_set():
                raise _Cancelled()
            hasher.update(chunk)
    return hasher.hexdigest()


_NS_MIN = -2 ** 63
_NS_MAX = 2 ** 63 - 1


def _db_ns(mtime_ns):
    """A file date as the catalog can hold it: SQLite integers are 64 bits,
    and a date after the year 2262 (a camera or a zip with a broken clock) does
    not fit. Stored at the limit, and compared the same way (_verify_row)."""
    return max(_NS_MIN, min(_NS_MAX, int(mtime_ns)))


def _csv_date(mtime_ns):
    """A file date for a CSV. Windows cannot convert a date before 1970
    (before Python 3.15) or after the year 3000 to local time: it is written
    in UTC then, and a date no calendar holds as its number -- one odd file
    must not stop the run."""
    try:
        return datetime.fromtimestamp(mtime_ns / 1e9).strftime("%Y-%m-%d %H:%M:%S")
    except (OSError, OverflowError, ValueError):
        pass
    try:
        moment = datetime(1970, 1, 1) + timedelta(microseconds=mtime_ns // 1000)
        return moment.strftime("%Y-%m-%d %H:%M:%S") + " UTC"
    except (OverflowError, ValueError):
        return f"mtime_ns {mtime_ns}"


@dataclass
class Stats:
    shoots: int = 0
    export_folders: int = 0
    export_excluded: int = 0
    export_excluded_bytes: int = 0
    export_filtered: int = 0
    export_filtered_bytes: int = 0
    unselected_skipped: int = 0
    unselected_skipped_bytes: int = 0
    inside_shoot_skipped: int = 0
    inside_shoot_skipped_bytes: int = 0
    c1_cache_skipped: int = 0
    c1_cache_skipped_bytes: int = 0
    c1_cache_links: int = 0             # Capture One cache folders that are junctions/links (not followed)
    derivatives_skipped: int = 0
    derivatives_skipped_bytes: int = 0
    manifest_skip_folders: int = 0
    manifest_skip_files: int = 0
    manifest_skip_bytes: int = 0
    only_filtered: int = 0
    only_filtered_bytes: int = 0
    skipped_links: int = 0
    scan_errors: int = 0
    add_filtered_skipped: int = 0       # inside an AddFolders folder, left out by its Originals filter
    add_filtered_skipped_bytes: int = 0
    mode_excluded: int = 0              # under a folder that matches the mode's Exclude
    mode_excluded_bytes: int = 0
    jxlphoto_error_skipped: int = 0     # an a>b>c selection: a JXL jxl-photo set aside
    jxlphoto_error_skipped_bytes: int = 0   # (`_jxlphoto-error.jxl`), never the photo's JXL (rc11)
    jxlphoto_error_copied: int = 0      # ... copied all the same: nothing else of its photo was
    jxlphoto_error_copied_bytes: int = 0    # chosen (planned, not a "Not copied" one)
    leftout_tiffs: int = 0              # ... a TIFF export (a JPEG or PNG when the photo has no
    leftout_tiffs_bytes: int = 0        # TIFF) copied with a JXL that leaves part of it out (JP-25)
                                        # or does not stand for the photo (v0.14.1); planned, not a
                                        # "Not copied" one
    jxl_damaged: int = 0                # ... of those JXL, the ones that are empty, cut or no JXL
    unknown_kinds: collections.Counter = field(default_factory=collections.Counter)
                                        # {extension: files} left out by an Originals filter because
                                        # this program does not know the kind (they are in
                                        # unselected_skipped or add_filtered_skipped, counted there)


@dataclass
class PlannedFile:
    src: str            # display path (no \\?\ prefix)
    rel: str            # relative to base, backslashes on Windows
    size: int
    mtime_ns: int
    category: str       # export | source | unselected | capture_one | nx_studio | unexported
    convert: str = None     # a TIFF_JXL_PROFILES name (a TIFF) or JPEG_CONVERT (a JPEG): kept as JXL,
                            # the rel ends in .tif.jxl / .jpg.jxl
    came: str = None        # how this plan takes it (_CAME_*); None = no planner of folders made it


@dataclass
class UnexportedFolder:
    path: str
    files: int
    nbytes: int
    c1_nbytes: int
    nx_nbytes: int
    c1_files: int = 0       # Capture One files without the cache (the cache is in Stats)
    nx_files: int = 0
    copied: bool = False    # copied whole (--unexported copy, or a + mode of the manifest)


@dataclass
class ChosenAlone:
    """Pictures of one shoot that a person seems to have chosen and whose original this plan
    leaves out (_Planner._look_for_chosen)."""
    session: str
    why: str                # names (exports whose name is no original's) | folder (a second folder of
                            # results) | merged (one picture of several photos)
    picks: list             # [(picture, [rels: any of them not in the backup = its original is out])]
    raw: bool               # a RAW lies beside the exports (film scans have none)


@dataclass
class Plan:
    files: list
    stats: Stats
    unexported_folders: list
    unmatched: list
    errors: list
    warnings: list
    sources: list
    links: list = field(default_factory=list)    # links/junctions not followed (paths)
    inside: list = field(default_factory=list)   # (session, subfolder, files, bytes) left out
    skipped_folders: list = field(default_factory=list)  # skipped by name, not listed (paths)
    cache_links: list = field(default_factory=list)  # Capture One cache folders that are links (paths)
    errors_not_listed: int = 0  # read errors counted but not in `errors` (a resume: past the lines its plan kept)
    sessions: dict = field(default_factory=dict)    # {folder with an export folder, normcased: 2 = its exports
                                # chose photos, 3 = and some of them name no original (renamed?),
                                # 1 = all of them name none, 0 = no file in them}
    unpicked: dict = field(default_factory=dict)    # {such a folder: the keys of the photos whose exports are all of
                                # a format this run does not take (PNG only, say): not withdrawn}
    chosen_alone: list = field(default_factory=list)    # [ChosenAlone]
    videos: list = field(default_factory=list)  # [(path, rel, size)] of VIDEO_EXTENSIONS left out of a folder with
                                # an export (counted among the unselected too); _run_backup takes out
                                # the ones the backup holds
    listed: dict = None         # the listing of every folder read, until _run_backup has asked it
    beside: list = field(default_factory=list)  # [(folder, files or None, "" or why)] beside the manifest's
                                # folders, covered by no line (manifest_backup.folders_beside)


@dataclass
class FileStatus:
    planned: PlannedFile
    dst: str
    status: str
    extra_keys: tuple = ()      # a TIFF kept as JXL: the other files of its group, and a TIFF copy
                                # that the JXL replaces -- planned too (never orphans)
    old_outputs: tuple = ()     # ... the rels of the JXL group that is there now (CHANGED)
    replaces: str = None        # ... the rel of a TIFF copy of it in the backup (ours, or the same
                                # size and date as the source TIFF), retired once the JXL is in place
    settings_only: bool = False # ... CHANGED only because the settings differ: the JXL group is
                                # whole and of this very file (--no-convert keeps it, rc5)
    given_up: bool = False      # ... kept as the copy as it is: jxl-photo could not convert it (rc6)
    undoes: tuple = ()          # a plain copy of a file whose JXL group is in the catalog (the manifest
                                # says copy now): the rels of that group, retired once the copy is there
    reconvert: bool = False     # a TIFF kept as JXL by an older jxl-photo, made again (--reconvert-older)
    adopt_sha256: str = None    # --adopt-by-hash: the SHA-256 both files have (no row yet)
    adopt_stat: tuple = None    # ... (source size, mtime_ns, atime_ns, backup size, mtime_ns) as read
    held: str = None            # ... why a CHANGED file is left as it is in this run (not copied):
                                # read-only, its bytes the source's (review 261126, S5)
    undo_older: bool = False    # `undoes` is the JXL group of ANOTHER version of the file (known while
                                # planning): it leaves as an old version, with --update-changed (SF1)
    from_original: str = None   # a plain TIFF copy that comes back from originals\ by a rename, not a
                                # copy: the stored_rel of its kept original, proven to be the source
                                # as it is now (rc9, round 2 of keep-days; _put_back_planned)
    kept_as_tiff: bool = False  # `given_up` because its JXL would leave part of the TIFF out (JP-25,
                                # rc11): the TIFF as it is IS its backup, not a failure
    left_out_by_jxlphoto: bool = False  # `given_up` because jxl-photo leaves the file out on
                                # purpose (JP-26, rc13): an original it copied beside a JXL
    as_is_current: bool = False # --no-convert: UP_TO_DATE as its copy as it is, whose row may be
                                # missing (a stopped run): adopted (rc14)
    broken: str = None          # a JXL group (rc14) or a plain copy (v0.14.1) whose files are not the
                                # ones its rows recorded: why, in words; CHANGED, made (copied) again
                                # without --update-changed: there is nothing sound to protect
    gone: tuple = ()            # ... the rels of its files that are not there (nothing to set aside)
    recheck: tuple = ()         # ... the rels whose size is their row's and whose date is not: read
                                # by _settle_groups, never judged by the date
    redate: tuple = ()          # ... (key, mtime_ns) of those that hold their row's bytes: the row
                                # takes the file's date in the write phase (_adopt_rows)
    unasked: str = None         # why its place in the backup cannot be asked: never taken for "not
                                # there" nor for "changed"; left as it is (`held` too), exit 1 (v0.14.1)
    unread: bool = False        # its date in the backup is not the recorded one, and it was not read in
                                # this run (CHECK_MAX_GB, a dry run): left as it is (`held` too)
    stored: tuple = None        # a changed photo: (size, mtime_ns) of the version the backup holds, or None
                                # when that is not known (_mark_changed)
    unrecorded: bool = False    # ... the backup never recorded it: another program's copy
    both_bad: str = None        # ... its source is empty or far smaller AND the backup's copy is not what
                                # was recorded (why): waits for an answer, exit 1 whatever is answered,
                                # until one of the two is good
    quiet: bool = False         # a changed photo whose size AND date are the recorded ones: other bytes
                                # (_quiet_edits, v0.14.1). No stored answer replaces its old copy
    differs: bool = False       # its source was read (now, or by a note): not the bytes of the backup, so a
                                # copy with its size and date is not current
    source_unread: bool = False # its source has a new date and the recorded size, and was not read in this
                                # run (CHECK_MAX_GB): left as it is (`held` too), exit 0
    by_copy: bool = False       # a file kept as JXL whose newest sound version in the backup is its plain
                                # copy (`replaces`), not its JXL: the copy's row is the recorded one
    copy_recheck: str = None    # ... that copy has its row's size and another date: read (_settle_copies)
    copy_dated: tuple = None    # ... and it was sound: (rel, its (size, date), the date it gets back,
                                # None or _source_now's), as `dated`
    expects: tuple = None       # ... its source was touched and not read: (SHA-256, change time). A JXL of
                                # other bytes does not take the copy's place (_convert_all)
    source_sha256: str = None   # what the source is known to hold now (a note)
    recorded_sha256: str = None     # `quiet`: what the catalog recorded of the backup's version; its note
                                # stays whatever becomes of the others (_Catalog.forget_notes)
    reread: tuple = None        # its row was of another version, and its copy was read now: what the row
                                # gets in the write phase (_adopt_rows): (SHA-256, size, mtime_ns)
    row_stays: bool = False     # ... and could not be, its source being held: the next run reads both
    follow: tuple = None        # its rows and its copy follow the source in the write phase (_follow_source):
                                # (key, rel of the plain copy or None, (its size, date), new date or None,
                                # new SHA-256 or None)
    dated: tuple = None         # a sound plain copy whose date somebody changed: (its (size, date) when
                                # it was read, the date it gets back, None or what a row without a
                                # SHA-256 gets: _source_now)


@dataclass
class VerifyResult:
    status: str
    rel: str
    source_path: str
    detail: str = ""
    new_hash: str = None
    dest_verified: bool = False
    seen: tuple = None          # (key, change time, SHA-256, the recorded one) of the source, read whole
                                # (source_seen)


# A relative path with a name that Windows rewrites when it opens it: one that
# ends in a dot or a space, or a device name (NUL, COM1, AUX.txt, ...). Wider
# than Windows' own rule on purpose: a match only sends _Planner._rel to relpath.
_REL_REWRITTEN = re.compile(
    r"[. ](?:\\|/|$)"
    r"|(?:^|\\|/)(?:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[0-9¹²³])"
    r"(?:[.: ][^\\/]*)?(?:\\|/|$)",
    re.IGNORECASE)


@dataclass(frozen=True)
class FolderRules:
    add_filtered: tuple = ()    # patterns: direct subfolders of a session, filtered by `originals`
    add_whole: tuple = ()       # patterns: direct subfolders of a session, copied whole
    exclude: tuple = ()         # patterns: never walked, at any depth (not the export,
                                # Capture One and NKSC_PARAM folders of a session)
    whole: bool = False         # the whole folder, session or not
    originals: str = "raw_or_jpeg"
    skip: bool = False          # this folder stays out: nothing planned, its size reported
    only: tuple = ()            # lower-case extensions: every other planned file is left out
    leave_out: tuple = field(default_factory=lambda: tuple(_split_names(SESSION_LEAVE_OUT)))
                                # patterns: direct subfolders of a session left out ("inside
                                # sessions"); any other one is judged alone (v0.13.0)
    tiff: str = None            # a TIFF_JXL_PROFILES name (or "copy"); None = the run's --tiff
    jpeg: str = None            # "jxl" or "copy"; None = the run's --jpeg


class _Planner:
    def __init__(self, args, list_cache=None, skip_paths=frozenset(), rules=None,
                 role_cache=None):
        self.args = args
        self.list_cache = list_cache
        self.skip_paths = frozenset(os.path.normcase(path) for path in skip_paths)
        self.rules = rules
        self.leave_out = (rules if rules is not None else FolderRules()).leave_out
        self.stats = Stats()
        self.errors = []
        self.warnings = []
        self.files = []
        self.seen = {}
        self.unexported = []
        self.unmatched = []
        self.sources = []
        self.links = []             # links/junctions not followed, each once
        self.cache_links = []       # ... of them, the Capture One cache folders (moved to another disk)
        self._links_seen = set()
        self.skipped_folders = []   # SYSTEM_SKIP_FOLDERS / --exclude-folders, each once (S4)
        self._skipped_seen = set()
        self.inside = {}            # session subfolder -> [session, subfolder, files, bytes]
        self.sessions = {}          # Plan.sessions
        self.chosen_alone = []
        self.videos = []
        self.unpicked = {}          # Plan.unpicked
        self._session_left = {}     # of the session just walked: {stem: (rel, mtime_ns)} of the photos left out
        self._rel_prefixes = {}     # base -> base + separator (_rel)
        self.role_cache = role_cache    # (path, size, mtime_ns) -> _jxl_role, shared by --analyze
        self._states = {}               # ... _jxl_state, of this planner alone without it
        self._damaged = set()           # the damaged JXL named already
        self.export_contains = args.export_name_contains.casefold()
        self.export_excludes = _fold_set(args.exclude_export_names)
        self.skip_folder_names = _fold_set(SYSTEM_SKIP_FOLDERS) | _fold_set(args.exclude_folders)
        self.c1_names = _fold_set(CAPTUREONE_FOLDER_NAMES)
        self.nx_names = _fold_set(NXSTUDIO_FOLDER_NAMES)
        self.cache_names = _fold_set(CAPTUREONE_CACHE_NAMES)
        self.excluded_subfolders = _fold_set(args.exclude_export_subfolders)
        self.copy_cache = bool(args.c1_cache)
        self.cache_skip_direct = frozenset() if self.copy_cache else frozenset(self.cache_names)
        self.unselected = args.unselected
        self.unexported_mode = args.unexported
        self.base = os.path.abspath(args.base) if args.base else None
        self.formats = _parse_formats(args.export_formats)
        self.copy_derivatives = bool(args.derivatives)
        self.tiff_profile = ((rules.tiff if rules is not None else None)
                             or getattr(args, "tiff", None) or "copy")
        self.tiff_extensions = {ext.casefold() for ext in TIFF_EXTENSIONS}
        self.jpeg_mode = ((rules.jpeg if rules is not None else None)
                          or getattr(args, "jpeg", None) or "copy")
        self.jpeg_extensions = {ext.casefold() for ext in JPEG_JXL_EXTENSIONS}

    def _drop_derivatives(self, chosen):
        """Remove the jxl-photo derivatives of a photo whose master is chosen
        too. Only photos with two or more chosen .jxl are read at all."""
        if self.copy_derivatives:
            return chosen
        jxl_by_key = {}
        for rec in chosen:
            if rec[1] == ".jxl" and not rec[0].startswith("?"):
                jxl_by_key.setdefault(rec[0], []).append(rec)
        dropped = set()
        for key, recs in jxl_by_key.items():
            if len(recs) < 2:
                continue
            roles = {id(rec): self._role(rec) for rec in recs}
            if "master" not in roles.values():
                continue
            # a master that is cut or empty stands for nothing: its small copy stays (v0.14.1)
            if all(self._state(rec)[0] == JXL_DAMAGED for rec in recs
                   if roles[id(rec)] == "master"):
                continue
            for rec in recs:
                if roles[id(rec)] == "derivative":
                    dropped.add(id(rec))
                    self.stats.derivatives_skipped += 1
                    self.stats.derivatives_skipped_bytes += rec[3]
        return [rec for rec in chosen if id(rec) not in dropped]

    def _left_out(self, rec):
        """[(kind, what)] a chosen .jxl says it leaves out of its source (JP-25,
        its `jxlphoto-leftout:` marks). Cached like _role. A JXL whose marks
        cannot be read says nothing: []."""
        def read():
            return _leftout(_jxl_tokens(rec[2]).get(_LEFTOUT_TOKEN, []))
        if self.role_cache is None:
            return read()
        key = ("leftout", os.path.normcase(rec[2]), rec[3], rec[4])
        if key not in self.role_cache:
            self.role_cache[key] = read()
        return self.role_cache[key]

    def _state(self, rec):
        """_jxl_state of a chosen .jxl, cached like _role; a damaged one is named, once."""
        key = ("state", os.path.normcase(rec[2]), rec[3], rec[4])
        cache = self.role_cache if self.role_cache is not None else self._states
        if key not in cache:
            cache[key] = _jxl_state(rec[2])
        state, why = cache[key]
        if state == JXL_DAMAGED and key not in self._damaged:
            self._damaged.add(key)
            self.stats.jxl_damaged += 1
            self.warnings.append(f"JXL DAMAGED {rec[2]}: {why}; it does not stand for its photo")
        return state, why

    def _originals_with_jxl(self, selected, rest):
        """rc11 (JP-25): the records of `rest` (the formats an a>b>c selection
        leaves out for this photo) that come along with its chosen JXL
        (`selected`). The TIFFs, for a mark of any kind (picture, metadata or
        one not known: the conversion keeps a TIFF for every one of them, the
        owner's answer (b); fix pass, B2). rc13 (PB-F, item 6): when any chosen JXL of the photo
        leaves part of its source out (any `jxlphoto-leftout:` mark), EVERY TIFF
        of the photo comes along -- the one jxl-photo made it from, an original
        it copied beside the JXL (`--on-imperfect complete`), a newer version of
        it -- one too many, never one too few; else none. (rc11/rc12 brought only
        the TIFF of the JXL's name in its folder when there was one: a newer
        version in TIFF16 stayed out unless a marked derivative was chosen too.)
        The marks are read up to the first JXL that has one. A TIFF beside a JXL
        WITHOUT a mark is not brought (A3b/H2 of the plan: telling an original
        jxl-photo copied from a TIFF converted in place needs its record).
        A photo with NO TIFF in `rest` (v0.14.0, PB-2b, the owner's answer): its
        JXL was made from a JPEG or a PNG, and when a chosen JXL leaves part of
        the PICTURE out (a gain map, a Motion Photo; or a kind not known), every
        JPEG and PNG of the photo comes along. A `metadata:` mark brings none:
        one comment segment would double every phone export.
        v0.14.1: they also come along unless one of the chosen JXL is KNOWN to stand
        for the photo (_jxl_state): a small copy whose master is gone, an empty or a cut
        file, one whose marks cannot be read push nothing out. Not known = one file too
        many."""
        tiffs = [rec for rec in rest if rec[1] in FORMAT_GROUPS["tif"]]
        others = [] if tiffs else [rec for rec in rest if rec[1] in FORMAT_GROUPS["jpg"]
                                   or rec[1] in FORMAT_GROUPS["png"]]
        jxls = [jxl for jxl in selected if jxl[1] == ".jxl"]
        if not (tiffs or others) or not jxls:
            return []
        says = bool if tiffs else _leaves_picture_out
        if (any(says(self._left_out(jxl)) for jxl in jxls)
                or not any([self._state(jxl)[0] == JXL_WHOLE for jxl in jxls])):
            return tiffs or others
        return []

    def _role(self, rec):
        """_jxl_role of a chosen record. --analyze plans every line once per
        mode and Originals: with `role_cache` a JXL is opened once, as long as
        its listing (size and date) is the same."""
        if self.role_cache is None:
            return _jxl_role(rec[2])
        key = (os.path.normcase(rec[2]), rec[3], rec[4])
        if key not in self.role_cache:
            self.role_cache[key] = _jxl_role(rec[2])
        return self.role_cache[key]

    def _is_export_name(self, name):
        folded = name.casefold()
        return self.export_contains in folded and folded not in self.export_excludes

    def _scan_dir(self, path):
        """(files, dirs, links) of one folder. Links and junctions are never
        followed; _list_dir counts them, once per planner, cache or not."""
        files = []
        dirs = []
        links = []
        try:
            with os.scandir(_io(path)) as entries:
                for entry in entries:
                    try:
                        if entry.is_symlink() or entry.is_junction():
                            links.append(os.path.join(path, entry.name))
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            dirs.append((entry.name, os.path.join(path, entry.name)))
                        elif entry.is_file(follow_symlinks=False):
                            stat = entry.stat(follow_symlinks=False)
                            files.append((entry.name, os.path.join(path, entry.name),
                                          stat.st_size, stat.st_mtime_ns))
                    except OSError as exc:
                        self.errors.append(f"ERROR scan {os.path.join(path, entry.name)}: {exc}")
                        self.stats.scan_errors += 1
        except OSError as exc:
            self.errors.append(f"ERROR scan {path}: {exc}")
            self.stats.scan_errors += 1
        files.sort(key=lambda item: item[0].casefold())
        dirs.sort(key=lambda item: item[0].casefold())
        links.sort(key=lambda item: item.casefold())
        return files, dirs, links

    def _list_dir(self, path):
        key = os.path.normcase(path)
        cached = self.list_cache.get(key) if self.list_cache is not None else None
        if cached is None:
            cached = self._scan_dir(path)
            _READING.folder(path, len(cached[0]))
            if self.list_cache is not None:
                self.list_cache[key] = cached
        files, dirs, links = cached
        for link in links:
            # counted here, not in _scan_dir: a listing shared with another
            # planner (the manifest) or read twice must not lose or double it
            link_key = os.path.normcase(link)
            if link_key in self._links_seen or link_key in self.skip_paths:
                continue
            self._links_seen.add(link_key)
            if self._is_cache_link(link):
                # the cache this run leaves out anyway, moved to another disk:
                # its own line, so that "links not followed" means a folder
                # that is NOT backed up (O2 of the 261112 sweep: 429 on G:)
                self.cache_links.append(link)
                self.stats.c1_cache_links += 1
                continue
            self.links.append(link)
            self.stats.skipped_links += 1
        if self.skip_paths:
            dirs = [item for item in dirs
                    if os.path.normcase(item[1]) not in self.skip_paths]
        # skipped by its name everywhere, also inside an AddFolders folder, an
        # export or a Capture One folder: every walk lists through here (R2)
        dirs = [item for item in dirs if not self._skipped_by_name(*item)]
        return files, dirs

    def _is_cache_link(self, link):
        """A link or junction that IS a Capture One cache folder (named in
        CAPTUREONE_CACHE_NAMES, right inside a Capture One folder) in a run
        that does not copy the cache. With --c1-cache it stays a plain link:
        what is behind it is not copied, and the summary says so."""
        return (not self.copy_cache
                and os.path.basename(link).casefold() in self.cache_names
                and os.path.basename(os.path.dirname(link)).casefold() in self.c1_names)

    def _skipped_by_name(self, name, dpath):
        """True for a folder of SYSTEM_SKIP_FOLDERS or --exclude-folders, at any
        depth and in every mode (_list_dir leaves it out). It is not listed at
        all (a System Volume Information cannot be read, and a folder may be
        excluded because it gives errors): its files are not counted one by
        one, the folder itself is named, once per planner."""
        if name.casefold() not in self.skip_folder_names:
            return False
        key = os.path.normcase(dpath)
        if key not in self._skipped_seen:
            self._skipped_seen.add(key)
            self.skipped_folders.append(dpath)
        return True

    def _rel(self, path, base):
        """`path` relative to `base`. Every listed path starts with its source,
        which is under the base: cutting that prefix gives what os.path.relpath
        gives, at a fraction of its cost (28% of the planning time). relpath
        also reads a name as Windows will open it -- 'Trip.' is 'Trip', which
        is how two folders with one destination are found (S8) -- so any name
        Windows rewrites, and a --base typed in another case, still go
        through it."""
        prefix = self._rel_prefixes.get(base)
        if prefix is None:
            prefix = self._rel_prefixes[base] = base.rstrip("\\/") + os.sep
        if path.startswith(prefix):
            rest = path[len(prefix):]
            if rest and not _REL_REWRITTEN.search(rest):
                return rest
        try:
            return os.path.relpath(path, base)
        except ValueError as exc:
            # A file named NUL is read by Windows as the device '\\.\NUL': it
            # cannot be opened by its name. One such file stopped the whole
            # plan with a traceback (T12 of the 261112 sweep); it is an error
            # of the plan now, and _add leaves it out.
            self.errors.append(f"ERROR name {path}: Windows opens this name as a device, "
                               f"not as a file ({exc}); NOT backed up (rename it)")
            self.stats.scan_errors += 1
            return None

    def _add(self, planned, came=None):
        if planned.rel is None:         # its name cannot be used (_rel said why)
            return
        planned.came = came
        ext = os.path.splitext(planned.src)[1].casefold()
        if (self.tiff_profile != "copy" and planned.category != CAT_EXPORT
                and ext in self.tiff_extensions
                and not any(self._is_export_name(part)
                            for part in planned.rel.replace("/", "\\").split("\\")[:-1])):
            # kept as JXL in the backup: the TIFF's own name, then .jxl (v0.14.0-rc2);
            # an export stays a TIFF, also one copied with its whole folder (mode 6)
            planned.rel = planned.rel + ".jxl"
            planned.convert = self.tiff_profile
        elif self.jpeg_mode == "jxl" and ext in self.jpeg_extensions:
            # a JPEG -- exports too: it comes back byte for byte (v0.14.0-rc3)
            planned.rel = planned.rel + ".jxl"
            planned.convert = JPEG_CONVERT
        key = planned.rel.casefold()
        if key in self.seen:
            kept = self.seen[key].src
            if os.path.normcase(kept) == os.path.normcase(planned.src):
                self.warnings.append(f"WARNING duplicate {planned.rel} (kept {kept})")
            else:
                self.errors.append(_duplicate_message(planned.rel, kept, planned.src))
            return
        self.seen[key] = planned
        self.files.append(planned)

    def _tree_usage(self, root):
        count = 0
        total = 0
        stack = [root]
        while stack:
            path = stack.pop()
            files, dirs = self._list_dir(path)
            for _, _, size, _ in files:
                count += 1
                total += size
            for _, dpath in dirs:
                stack.append(dpath)
        return count, total

    def _split_usage(self, root, skip_direct=frozenset()):
        """(files, bytes) under `root` without its direct subfolders named in
        `skip_direct`, then (files, bytes) of those subfolders."""
        count = total = skipped = skipped_bytes = 0
        stack = [(root, True)]
        while stack:
            path, top = stack.pop()
            files, dirs = self._list_dir(path)
            for _, _, size, _ in files:
                count += 1
                total += size
            for name, dpath in dirs:
                if top and name.casefold() in skip_direct:
                    files_in, bytes_in = self._tree_usage(dpath)
                    skipped += files_in
                    skipped_bytes += bytes_in
                    continue
                stack.append((dpath, False))
        return count, total, skipped, skipped_bytes

    def _excluded(self, name, dpath):
        """True when the folder matches the mode's Exclude: it is never walked,
        and what it holds is counted as excluded by the mode."""
        if self.rules is None or not _folder_matches(name, self.rules.exclude):
            return False
        count, nbytes = self._tree_usage(dpath)
        self.stats.mode_excluded += count
        self.stats.mode_excluded_bytes += nbytes
        return True

    def _add_tree(self, root, base, category, came, skip_direct=frozenset()):
        stack = [(root, True)]
        while stack:
            path, top = stack.pop()
            files, dirs = self._list_dir(path)
            for name, dpath in dirs:
                if self._excluded(name, dpath):
                    continue
                if top and name.casefold() in skip_direct:
                    count, nbytes = self._tree_usage(dpath)
                    self.stats.c1_cache_skipped += count
                    self.stats.c1_cache_skipped_bytes += nbytes
                    continue
                stack.append((dpath, False))
            for _, fpath, size, mtime_ns in files:
                self._add(PlannedFile(fpath, self._rel(fpath, base), size, mtime_ns, category), came)

    def _files_under(self, root):
        """(path, size, mtime_ns) of every file under `root`."""
        stack = [root]
        while stack:
            files, dirs = self._list_dir(stack.pop())
            for _, fpath, size, mtime_ns in files:
                yield fpath, size, mtime_ns
            stack.extend(dpath for _, dpath in dirs)

    def _filter_keeps(self, roots, originals):
        """What v0.12.0 copied of these export folders when their session is
        inside an AddFolders folder: its walk did not know they were exports and
        kept what the Originals filter keeps, folder by folder, plus the Capture
        One (without its cache) and NKSC_PARAM folders whole, leaving out the
        mode's Exclude. Normcased paths: the session copies them too (M1 of the
        261111 review), so adding a folder never copies less than v0.12.0."""
        keep = set()
        stack = [(root, False, False) for root in roots]    # path, inside Capture One, whole
        while stack:
            path, in_c1, whole = stack.pop()
            files, dirs = self._list_dir(path)
            raw_stems = {os.path.splitext(name)[0].casefold()
                         for name, _, _, _ in files
                         if os.path.splitext(name)[1].casefold() in RAW_EXTENSIONS}
            for name, fpath, _size, _mtime_ns in files:
                if whole or _original_kept(name, raw_stems, originals, all_sidecars=True):
                    keep.add(os.path.normcase(fpath))
            for name, dpath in dirs:
                folded = name.casefold()
                if self.rules is not None and _folder_matches(name, self.rules.exclude):
                    continue
                if in_c1 and folded in self.cache_names and not self.copy_cache:
                    continue                # the cache _collect_export skips (and counts)
                is_c1 = folded in self.c1_names
                stack.append((dpath, in_c1 or is_c1, whole or is_c1 or folded in self.nx_names))
        return keep

    def _collect_export(self, root, collected, keep=frozenset(), rescued=None):
        """Every file of an export folder into `collected`. A subfolder in
        --exclude-export-subfolders is counted, except its files in `keep`,
        which go to `rescued` (see _filter_keeps)."""
        stack = [(root, False)]
        while stack:
            path, in_c1 = stack.pop()
            files, dirs = self._list_dir(path)
            for name, dpath in dirs:
                folded = name.casefold()
                if folded in self.excluded_subfolders:
                    for fpath, size, mtime_ns in self._files_under(dpath):
                        if rescued is not None and os.path.normcase(fpath) in keep:
                            rescued.append((fpath, size, mtime_ns))
                        else:
                            self.stats.export_excluded += 1
                            self.stats.export_excluded_bytes += size
                    continue
                if in_c1 and folded in self.cache_names and not self.copy_cache:
                    count, nbytes = self._tree_usage(dpath)
                    self.stats.c1_cache_skipped += count
                    self.stats.c1_cache_skipped_bytes += nbytes
                    continue
                stack.append((dpath, in_c1 or folded in self.c1_names))
            for _, fpath, size, mtime_ns in files:
                collected.append((fpath, size, mtime_ns))

    def _stem_matches(self, stem, keys):
        for prefix in _candidate_prefixes(stem):
            if prefix.casefold() in keys:
                return True
        return False

    def _apply_formats(self, records):
        mode, groups = self.formats
        filtered = []
        if mode == "all":
            return list(records)
        if mode == "multi":
            extensions = set()
            for group in groups:
                extensions.update(FORMAT_GROUPS[group])
            chosen = [rec for rec in records if rec[1] in extensions]
            filtered = [rec for rec in records if rec[1] not in extensions]
        else:
            by_key = {}
            order = []
            set_aside = {}
            for rec in records:
                if rec[1] == ".jxl" and _is_jxlphoto_error_name(rec[2]):
                    # rc11: a JXL jxl-photo set aside (its pixels failed) is never
                    # the photo's JXL: its other formats are chosen without it
                    set_aside.setdefault(rec[0], []).append(rec)
                    continue
                if rec[0] not in by_key:
                    by_key[rec[0]] = []
                    order.append(rec[0])
                by_key[rec[0]].append(rec)
            chosen = []
            for key in order:
                group_records = by_key[key]
                for group in groups:
                    extensions = FORMAT_GROUPS[group]
                    selected = [rec for rec in group_records if rec[1] in extensions]
                    if selected:
                        rest = [rec for rec in group_records if rec[1] not in extensions]
                        along = self._originals_with_jxl(selected, rest) if rest else []
                        if along:
                            self.stats.leftout_tiffs += len(along)
                            self.stats.leftout_tiffs_bytes += sum(rec[3] for rec in along)
                            brought = {id(rec) for rec in along}
                            rest = [rec for rec in rest if id(rec) not in brought]
                        chosen.extend(selected)
                        chosen.extend(along)
                        filtered.extend(rest)
                        break
                else:
                    filtered.extend(group_records)
            chosen_keys = {rec[0] for rec in chosen}
            for key, errors in set_aside.items():
                if key.startswith("?"):
                    # no original beside the exports (a scan): its key is its own name,
                    # so `SCAN_0010_jxlphoto-error` is the photo of `SCAN_0010` (rc12,
                    # PB-1b item 5: it was copied next to that TIFF and counted as
                    # "nothing else of their photo")
                    own = "?" + os.path.basename(errors[0][2])[
                        :-len(_JXLPHOTO_ERROR_SUFFIX)].casefold()
                    if own in chosen_keys:
                        key = own
                if key in chosen_keys:      # another format of the photo is copied
                    self.stats.jxlphoto_error_skipped += len(errors)
                    self.stats.jxlphoto_error_skipped_bytes += sum(rec[3] for rec in errors)
                else:
                    # nothing else of the photo is chosen (fix pass, B1): the error
                    # JXL is copied, so the photo stays exported and its RAW goes
                    # with it -- one too many, never one too few (rc10 copied it)
                    chosen.extend(errors)
                    self.stats.jxlphoto_error_copied += len(errors)
                    self.stats.jxlphoto_error_copied_bytes += sum(rec[3] for rec in errors)
        self.stats.export_filtered += len(filtered)
        self.stats.export_filtered_bytes += sum(rec[3] for rec in filtered)
        return chosen

    def _unselected_kept(self, name, stem, folded_ext, raw_stems, photo_stems,
                         unselected_raw_stems):
        """Whether an original of a photo that was not exported is copied under --unselected."""
        if self.unselected == "raw":
            if folded_ext in RAW_EXTENSIONS:
                return True
            return (folded_ext in SIDECAR_EXTENSIONS
                    and any(prefix.casefold() in unselected_raw_stems
                            for prefix in _candidate_prefixes(stem)))
        if self.unselected in ("raw_or_jpeg", "raw_jpeg"):
            return _original_kept(name, raw_stems, self.unselected, all_sidecars=False,
                                  photo_stems=photo_stems)
        return self.unselected == "all"

    def _note_unknown(self, folded_ext, originals):
        """A file an Originals filter (not `skip`) leaves out only because its kind is not
        known here: named by kind in the summary, it may be a photo."""
        if (originals not in ("skip", "all") and _may_be_original(folded_ext)
                and folded_ext not in ANCHOR_EXTENSIONS):
            self.stats.unknown_kinds[folded_ext] += 1

    def _session(self, path, base, files, exports, c1_dirs, nx_dirs, added=None):
        """A folder with an export folder. `added`: the Originals filter of the
        AddFolders folder this session is in (None outside one). There, a file
        the session leaves out -- a loose file, or a file of its export folders
        (another format, a derivative, an excluded export subfolder) -- is still
        copied when that filter keeps it, as v0.12.0 did: a session inside an
        added folder never copies less than either rule."""
        self.stats.shoots += 1
        self.stats.export_folders += len(exports)
        anchors, others = set(), set()
        for name, _, _, _ in files:
            stem, ext = os.path.splitext(name)
            folded_ext = ext.casefold()
            if folded_ext in ANCHOR_EXTENSIONS and folded_ext not in _LATER_KINDS:
                anchors.add(stem.casefold())
            elif _may_be_original(folded_ext):
                others.add(stem.casefold())
        keep = (self._filter_keeps([dpath for _, dpath in exports], added)
                if added is not None else frozenset())
        rescued = []
        collected = []
        for _, dpath in exports:
            self._collect_export(dpath, collected, keep, rescued)
        records = []
        # an export that matches no known original is looked for among the other files beside
        # it (v0.14.1: a Leica .rwl, a video): that file is its original and is copied. The
        # export keeps the key of its own name, so the choice of formats does not change
        second_look = {}
        for fpath, size, mtime_ns in collected:
            stem, ext = os.path.splitext(os.path.basename(fpath))
            key = _match_key(stem, anchors)
            if key is None:
                key = "?" + stem.casefold()
                found = _match_key(stem, others)
                if found is None:
                    self.unmatched.append((path, fpath))
                else:
                    second_look[key] = found
            records.append((key, ext.casefold(), fpath, size, mtime_ns))
        formatted = self._apply_formats(records)
        chosen = self._drop_derivatives(formatted)
        if keep:
            chosen_ids = {id(rec) for rec in chosen}
            formatted_ids = {id(rec) for rec in formatted}
            for rec in records:
                if id(rec) in chosen_ids or os.path.normcase(rec[2]) not in keep:
                    continue
                # left out as an export, kept by the AddFolders filter: copied,
                # so it leaves the count that _apply_formats or _drop_derivatives made
                if id(rec) in formatted_ids:
                    self.stats.derivatives_skipped -= 1
                    self.stats.derivatives_skipped_bytes -= rec[3]
                elif (self.formats[0] == "fallback" and rec[1] == ".jxl"
                      and _is_jxlphoto_error_name(rec[2])):
                    self.stats.jxlphoto_error_skipped -= 1
                    self.stats.jxlphoto_error_skipped_bytes -= rec[3]
                else:
                    self.stats.export_filtered -= 1
                    self.stats.export_filtered_bytes -= rec[3]
                rescued.append((rec[2], rec[3], rec[4]))
        selected_keys = set()
        for key, _, _fpath, _size, _mtime_ns in chosen:
            if not key.startswith("?"):
                selected_keys.add(key)
            elif key in second_look:
                selected_keys.add(second_look[key])
        came = _CAME_SESSION if selected_keys else _CAME_BLIND
        nameless = any(rec[0].startswith("?") and rec[0] not in second_look
                       and rec[1] in ANCHOR_EXTENSIONS for rec in records)
        self.sessions[os.path.normcase(path)] = (
            (3 if nameless else 2) if selected_keys else 1 if collected else 0)
        unpicked = {rec[0] for rec in records if not rec[0].startswith("?")} - selected_keys
        if unpicked:
            self.unpicked[os.path.normcase(path)] = unpicked
        for _key, _, fpath, size, mtime_ns in chosen:
            self._add(PlannedFile(fpath, self._rel(fpath, base), size, mtime_ns, CAT_EXPORT), came)
        for fpath, size, mtime_ns in rescued:
            self._add(PlannedFile(fpath, self._rel(fpath, base), size, mtime_ns, CAT_ADDED),
                      f"{_CAME_ADDED}:{added}")
        taken = {id(rec) for rec in chosen}
        saved = {fpath for fpath, _size, _mtime_ns in rescued}
        for rec in records:
            if rec[1] in VIDEO_EXTENSIONS and id(rec) not in taken and rec[2] not in saved:
                self.videos.append((rec[2], self._rel(rec[2], base), rec[3]))
        selected_keys = _source_keys(selected_keys)
        unselected_raw_stems = set()
        raw_stems = set()
        photo_stems = set()
        for name, _, _, _ in files:
            stem, ext = os.path.splitext(name)
            if ext.casefold() in ANCHOR_EXTENSIONS:     # a JPEG, TIFF, PNG, HEIC or PSD photo
                photo_stems.add(stem.casefold())
            if ext.casefold() in RAW_EXTENSIONS:
                raw_stems.add(stem.casefold())
                if not self._stem_matches(stem, selected_keys):
                    unselected_raw_stems.add(stem.casefold())
        photo_stems |= raw_stems
        kept_stems, left = set(), []
        for name, fpath, size, mtime_ns in files:
            stem, ext = os.path.splitext(name)
            folded_ext = ext.casefold()
            if self._stem_matches(stem, selected_keys):
                self._add(PlannedFile(fpath, self._rel(fpath, base), size, mtime_ns, CAT_SOURCE), came)
                kept_stems.add(stem.casefold())
                continue
            if self._unselected_kept(name, stem, folded_ext, raw_stems, photo_stems,
                                     unselected_raw_stems):
                self._add(PlannedFile(fpath, self._rel(fpath, base), size, mtime_ns, CAT_UNSELECTED),
                          f"{_CAME_WIDE}:{self.unselected}")
                kept_stems.add(stem.casefold())
                continue
            if added is not None and _original_kept(name, raw_stems, added, all_sidecars=True):
                self._add(PlannedFile(fpath, self._rel(fpath, base), size, mtime_ns, CAT_ADDED),
                          f"{_CAME_ADDED}:{added}")
                kept_stems.add(stem.casefold())
                continue
            if folded_ext in ANCHOR_EXTENSIONS:
                left.append((stem.casefold(), fpath, mtime_ns))
            if folded_ext in VIDEO_EXTENSIONS:
                self.videos.append((fpath, self._rel(fpath, base), size))
            if added is not None:
                self._note_unknown(folded_ext, added)
                self.stats.add_filtered_skipped += 1
                self.stats.add_filtered_skipped_bytes += size
            else:
                self._note_unknown(folded_ext, self.unselected)
                self.stats.unselected_skipped += 1
                self.stats.unselected_skipped_bytes += size
        for _, dpath in c1_dirs:
            self._add_tree(dpath, base, CAT_CAPTURE_ONE, came, self.cache_skip_direct)
        for _, dpath in nx_dirs:
            self._add_tree(dpath, base, CAT_NX_STUDIO, came)
        self._session_left = {}
        for stem, fpath, mtime_ns in left:
            # a TIFF developed from a RAW that is copied is no photo left out
            if stem not in self._session_left and not self._stem_matches(stem, kept_stems):
                self._session_left[stem] = (self._rel(fpath, base), mtime_ns)
        if self._session_left:
            self._chosen_exports(path, [rec for rec in records if rec[0] not in second_look],
                                 anchors, bool(raw_stems))
        # A folder with no original beside its export (G:\2017 holding
        # 171230_Lightroom_Export, or a drive root) is not a shoot: its
        # subfolders must keep their own classification.
        return bool(anchors)

    def _chosen_exports(self, path, records, anchors, raw):
        """The exports of a session with photos left out that name none of its originals (new
        names), or that say they were made of several photos (a panorama) when the next photo
        is left out: their originals may be among the ones left out."""
        left = self._session_left
        order = sorted(anchors)
        everything = [rel for rel, _mtime_ns in left.values() if rel is not None]
        names, merged = {}, {}
        for key, ext, fpath, _size, _mtime_ns in records:
            stem = os.path.splitext(os.path.basename(fpath))[0].casefold()
            if ext not in ANCHOR_EXTENSIONS:
                continue
            if key.startswith("?"):
                names.setdefault(os.path.dirname(fpath), {}).setdefault(stem, fpath)
            elif _MERGED_NAME.search(stem, len(key)) and key not in merged:
                after = order[bisect.bisect_right(order, key):][:1]
                if after and after[0] in left:
                    merged[key] = (fpath, [left[after[0]][0]])
        if names and everything:
            # one photo has a file in several subfolders (16B_JXL, sRGB): the fullest one counts
            fullest = max(names.values(), key=len)
            self.chosen_alone.append(ChosenAlone(path, "names", [
                (fpath, everything) for _stem, fpath in sorted(fullest.items())], raw))
        if merged:
            self.chosen_alone.append(ChosenAlone(path, "merged", list(merged.values()), raw))

    def _look_for_chosen(self, path, folders):
        """Pictures in other subfolders of the session just walked (`Delivered`, `Web`) that have
        the name of a photo it leaves out: a second choice, seen only by its names. Not a
        folder whose pictures all have the moment of their original (the camera's own JPEG, put
        apart), nor one that holds RAW files or an export folder."""
        left = self._session_left
        if not left or self.list_cache is None:
            return
        picks = {}
        stack = list(folders)
        while stack:
            files, dirs = self._list_dir(stack.pop())
            if any(self._is_export_name(name) for name, _dpath in dirs):
                continue
            stack.extend(dpath for name, dpath in dirs if name.casefold() not in self.c1_names
                         and name.casefold() not in self.nx_names)
            found, later = {}, False
            for name, fpath, _size, mtime_ns in files:
                stem, ext = os.path.splitext(name)
                if ext.casefold() in RAW_EXTENSIONS:
                    found = {}
                    break
                key = _match_key(stem, left) if ext.casefold() in ANCHOR_EXTENSIONS else None
                if key is not None:
                    found.setdefault(key, fpath)
                    later = later or abs(mtime_ns - left[key][1]) > int(MTIME_TOLERANCE_S * 1e9)
            if later:
                for key, fpath in found.items():
                    picks.setdefault(key, (fpath, [left[key][0]]))
        if picks:
            self.chosen_alone.append(ChosenAlone(path, "folder", list(picks.values()), True))

    def _added_folder(self, path, base, files, c1_dirs, nx_dirs, inside, originals):
        """A folder without an export inside an AddFolders folder: its files
        go through the Originals filter, and what it leaves out is counted.
        Not inside a session (an added folder of a folder with no original
        beside its export), --unexported copy still copies it whole: adding it
        never copies less than walking it as a folder without an export."""
        if inside is None and self.unexported_mode == "copy":
            self._unexported_folder(path, base, files, c1_dirs, nx_dirs)
            return
        raw_stems = {os.path.splitext(name)[0].casefold()
                     for name, _, _, _ in files
                     if os.path.splitext(name)[1].casefold() in RAW_EXTENSIONS}
        for name, fpath, size, mtime_ns in files:
            if _original_kept(name, raw_stems, originals, all_sidecars=True):
                self._add(PlannedFile(fpath, self._rel(fpath, base), size, mtime_ns, CAT_ADDED),
                          f"{_CAME_ADDED}:{originals}")
            else:
                self._note_unknown(os.path.splitext(name)[1].casefold(), originals)
                self.stats.add_filtered_skipped += 1
                self.stats.add_filtered_skipped_bytes += size
        for _, dpath in c1_dirs:
            self._add_tree(dpath, base, CAT_ADDED, f"{_CAME_ADDED}:all", self.cache_skip_direct)
        for _, dpath in nx_dirs:
            self._add_tree(dpath, base, CAT_ADDED, f"{_CAME_ADDED}:all")

    def _inside_folder(self, inside, files, editor_dirs):
        """A folder inside a subfolder a session leaves out (LeaveOut), not
        copied: its files, and those of its Capture One and NKSC_PARAM folders,
        count as inside sessions, under that subfolder (_inside.csv)."""
        count = len(files)
        nbytes = sum(item[2] for item in files)
        for _, dpath in editor_dirs:
            files_in, bytes_in = self._tree_usage(dpath)
            count += files_in
            nbytes += bytes_in
        if not count:
            return
        self.stats.inside_shoot_skipped += count
        self.stats.inside_shoot_skipped_bytes += nbytes
        session, subfolder = inside
        entry = self.inside.setdefault(os.path.normcase(subfolder), [session, subfolder, 0, 0])
        entry[2] += count
        entry[3] += nbytes

    def _unexported_folder(self, path, base, files, c1_dirs, nx_dirs):
        """A folder without an export, not inside a session: listed, and copied
        with --unexported copy -- its Capture One and NKSC_PARAM folders too,
        also when it has no file of its own."""
        if not (files or c1_dirs or nx_dirs):
            return
        c1_files = c1_nbytes = cache_files = cache_bytes = 0
        for _, dpath in c1_dirs:
            count, nbytes, skipped, skipped_bytes = self._split_usage(dpath, self.cache_skip_direct)
            c1_files += count
            c1_nbytes += nbytes
            cache_files += skipped
            cache_bytes += skipped_bytes
        nx_files = nx_nbytes = 0
        for _, dpath in nx_dirs:
            count, nbytes = self._tree_usage(dpath)
            nx_files += count
            nx_nbytes += nbytes
        self.unexported.append(UnexportedFolder(
            path, len(files), sum(item[2] for item in files), c1_nbytes, nx_nbytes,
            c1_files, nx_files, self.unexported_mode == "copy"))
        if self.unexported_mode == "copy":
            for _, fpath, size, mtime_ns in files:
                self._add(PlannedFile(fpath, self._rel(fpath, base), size, mtime_ns,
                                      CAT_UNEXPORTED), _CAME_WHOLE)
            for _, dpath in c1_dirs:        # counts its cache itself
                self._add_tree(dpath, base, CAT_CAPTURE_ONE, _CAME_WHOLE, self.cache_skip_direct)
            for _, dpath in nx_dirs:
                self._add_tree(dpath, base, CAT_NX_STUDIO, _CAME_WHOLE)
        else:
            self.stats.c1_cache_skipped += cache_files
            self.stats.c1_cache_skipped_bytes += cache_bytes

    def _add_whole_row(self, root, base):
        """A line of whole folders. `came`: whether the shoot of a file has an export (its folder
        or one above it), for the day the line's mode is lowered."""
        stack = [(root, _CAME_WHOLE)]
        while stack:
            path, came = stack.pop()
            files, dirs = self._list_dir(path)
            if any(self._is_export_name(name) for name, _dpath in dirs):
                came = _CAME_LINE
            for name, dpath in dirs:
                folded = name.casefold()
                if self._excluded(name, dpath):
                    continue
                if folded in self.c1_names:
                    self._add_tree(dpath, base, CAT_WHOLE, came, self.cache_skip_direct)
                else:
                    stack.append((dpath, came))
            for _, fpath, size, mtime_ns in files:
                self._add(PlannedFile(fpath, self._rel(fpath, base), size, mtime_ns,
                                      CAT_WHOLE), came)

    def build(self):
        """Walk every source. A stack item is (path, base, inside, added):
        inside = (session, its direct subfolder) once the walk is inside a
        subfolder a session leaves out (None outside); added = the Originals
        filter once it is inside an AddFolders folder (None outside).

        A session leaves out only its direct subfolders that match `leave_out`
        (v0.13.0). Any other one keeps the `inside` of the session, as the
        subfolder of a folder with an export and no original beside it always
        did: judged alone, a session if it holds an export, a folder without an
        export if not -- copied whole with --unexported copy, listed if not."""
        stack = []
        whole = self.rules is not None and self.rules.whole
        for source in self.args.source:
            src = os.path.abspath(source)
            base = self.base
            if base is None:
                base = os.path.splitdrive(src)[0] + os.sep
            self.sources.append((src, base))
            if self.rules is not None and self.rules.skip:
                count, nbytes = self._tree_usage(src)
                self.stats.manifest_skip_folders += 1
                self.stats.manifest_skip_files += count
                self.stats.manifest_skip_bytes += nbytes
            elif whole:
                self._add_whole_row(src, base)
            else:
                stack.append((src, base, None, None))
        stack.reverse()
        while stack:
            path, base, inside, added = stack.pop()
            files, dirs = self._list_dir(path)
            exports = [(name, dpath) for name, dpath in dirs if self._is_export_name(name)]
            c1_dirs = [(name, dpath) for name, dpath in dirs if name.casefold() in self.c1_names]
            nx_dirs = [(name, dpath) for name, dpath in dirs if name.casefold() in self.nx_names]
            classified = {os.path.normcase(dpath) for _, dpath in exports + c1_dirs + nx_dirs}
            others = [(name, dpath) for name, dpath in dirs
                      if os.path.normcase(dpath) not in classified
                      and not self._excluded(name, dpath)]
            if exports:
                has_originals = self._session(path, base, files, exports, c1_dirs, nx_dirs, added)
                results = []
                for name, dpath in others:
                    left_out = has_originals and _folder_matches(name, self.leave_out)
                    child_inside = (path, dpath) if left_out else inside
                    if self.rules is not None and _folder_matches(name, self.rules.add_whole):
                        self._add_tree(dpath, base, CAT_ADDED, f"{_CAME_ADDED}:all", self.cache_skip_direct)
                    elif self.rules is not None and _folder_matches(name, self.rules.add_filtered):
                        stack.append((dpath, base, child_inside, self.rules.originals))
                    else:
                        stack.append((dpath, base, child_inside, added))
                        if not left_out or self.leave_out == ("*",):    # '*': nothing says rejects
                            results.append(dpath)
                self._look_for_chosen(path, results)
            elif added is not None:
                self._added_folder(path, base, files, c1_dirs, nx_dirs, inside, added)
                for _, dpath in others:
                    stack.append((dpath, base, inside, added))
            elif inside is not None:
                self._inside_folder(inside, files, c1_dirs + nx_dirs)
                for _, dpath in others:
                    stack.append((dpath, base, inside, None))
            else:
                self._unexported_folder(path, base, files, c1_dirs, nx_dirs)
                for _, dpath in others:
                    stack.append((dpath, base, None, None))
        if self.rules is not None and self.rules.only:
            self._apply_only()

    def inside_rows(self):
        """(session, subfolder name, files, bytes) of every session subfolder left out."""
        return [(session, os.path.basename(subfolder), count, nbytes)
                for session, subfolder, count, nbytes in self.inside.values()]

    def _apply_only(self):
        kept = []
        for item in self.files:
            if os.path.splitext(item.src)[1].casefold() in self.rules.only:
                kept.append(item)
            else:
                self.stats.only_filtered += 1
                self.stats.only_filtered_bytes += item.size
        self.files = kept


def plan(args):
    _READING.reset()
    listed = {}
    planner = _Planner(args, listed)
    planner.build()
    return Plan(
        files=planner.files,
        stats=planner.stats,
        unexported_folders=planner.unexported,
        unmatched=planner.unmatched,
        errors=planner.errors,
        warnings=planner.warnings,
        sources=list(planner.sources),
        links=list(planner.links),
        inside=planner.inside_rows(),
        skipped_folders=list(planner.skipped_folders),
        cache_links=list(planner.cache_links),
        sessions=planner.sessions,
        chosen_alone=planner.chosen_alone,
        videos=planner.videos,
        unpicked=planner.unpicked,
        listed=listed,
    )


def _is_under(path, root):
    folded_path = os.path.normcase(os.path.abspath(path)).rstrip("\\/")
    folded_root = os.path.normcase(os.path.abspath(root)).rstrip("\\/")
    if folded_path == folded_root:
        return True
    return folded_path.startswith(folded_root + os.sep)


def _real(path):
    """Where `path` really is: a junction, a symbolic link or a subst letter
    on the way is followed (os.path.realpath; a part that does not exist yet
    is kept as typed). Without the \\\\?\\ prefix, so that it compares with a
    typed path."""
    try:
        real = os.path.realpath(os.path.abspath(path))
    except (OSError, ValueError):
        return os.path.abspath(path)
    if real.startswith("\\\\?\\UNC\\"):
        return "\\\\" + real[len("\\\\?\\UNC\\"):]
    if real.startswith("\\\\?\\"):
        return real[len("\\\\?\\"):]
    return real


def _overlaps(first, second):
    """Whether one of two folders is inside the other (or both are one), as
    typed or where they really are: a destination reached through a junction
    or a subst letter that lands inside a source is caught too. For the safety
    checks only (destination x source, restore target x backup); _is_under
    stays for the paths of the catalog."""
    if _is_under(first, second) or _is_under(second, first):
        return True
    real_first, real_second = _real(first), _real(second)
    return _is_under(real_first, real_second) or _is_under(real_second, real_first)


def _unsafe_rel(rel):
    """Why a catalogued relative path would lead outside the backup, or None:
    empty, starting at a root, with a drive or a stream (':'), or with a '.'
    or '..' part. A path this tool plans never has one; only a damaged or a
    forged catalog does."""
    if not isinstance(rel, str):
        return "a path that is not text"
    if not rel.strip():
        return "an empty path"
    if ":" in rel:
        return "a drive or a stream (':')"
    if rel[0] in "\\/":
        return "a path that starts at a root"
    if any(part.rstrip(" ") in (".", "..") for part in re.split(r"[\\/]", rel)):
        return "a '.' or '..' part"
    return None


def _tiff_profile_errors():
    """What is wrong in TIFF_JXL_PROFILES, JXL_WORKERS or JXL_TIMEOUT_MIN."""
    errors = []
    if not isinstance(TIFF_JXL_PROFILES, dict):
        return ["TIFF_JXL_PROFILES must be a dict of profiles"]
    for name, profile in TIFF_JXL_PROFILES.items():
        if (not isinstance(name, str) or not name.strip()
                or name.casefold() in ("copy", JPEG_CONVERT)):
            errors.append(f"TIFF_JXL_PROFILES: {name!r} cannot be a profile name")
            continue
        for key in ("distance", "scan_distance", "eight_bit_distance"):
            value = profile.get(key) if isinstance(profile, dict) else None
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or value < 0):
                errors.append(f"TIFF_JXL_PROFILES[{name!r}][{key!r}] must be a number, "
                              f"0 or more (it is {value!r})")
    for name in ("JXL_WORKERS", "JXL_TIFF_WORKERS"):
        value = globals()[name]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            errors.append(f"{name} must be a whole number, 0 (automatic) or more (it is {value!r})")
    value = JXL_TIMEOUT_MIN
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        errors.append(f"JXL_TIMEOUT_MIN must be a whole number, 1 or more (it is {value!r})")
    if not isinstance(DJXL, str):
        errors.append(f"DJXL must be a path, \"\" or \"none\" (it is {DJXL!r})")
    for name in ("TIFF_JXL_EFFORT", "JPEG_JXL_EFFORT"):
        value = globals()[name]
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 10:
            errors.append(f"{name} must be a whole number from 1 to 10 (it is {value!r})")
    value = CONVERT_COMMIT_S
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value < 0):
        errors.append(f"CONVERT_COMMIT_S must be a number of seconds, 0 or more (it is {value!r})")
    return errors


def _validate_usage(args):
    errors = []
    try:
        _parse_formats(args.export_formats)
    except ValueError as exc:
        errors.append(str(exc))
    if args.verify and args.dry_run:
        errors.append("--verify cannot be combined with --dry-run")
    if args.verify and args.update_changed:
        errors.append("--verify cannot be combined with --update-changed")
    answer = getattr(args, "changed", None)
    if args.verify and answer:
        errors.append("--verify cannot be combined with --changed")
    for word in getattr(args, "allow_smaller", None) or ():
        try:
            _smaller_word(word)
        except ValueError as exc:
            errors.append(str(exc))
    try:
        args.allow_undated = _undated_names(getattr(args, "allow_undated", None)) or None
    except (OSError, ValueError) as exc:
        errors.append(f"--allow-undated: {exc}")
    if answer == "keep" and args.update_changed:
        errors.append("--changed keep cannot be combined with --update-changed: one leaves the "
                      "changed photos, the other replaces them")
    if args.verify and args.move_orphans:
        errors.append("--move-orphans cannot be combined with --verify")
    if getattr(args, "resume", False):
        if args.verify:
            errors.append("--resume cannot be combined with --verify")
        if args.move_orphans:
            errors.append("--resume cannot be combined with --move-orphans: a resume does not look "
                          "for orphans (a full run does)")
        if getattr(args, "adopt_by_hash", False):
            errors.append("--resume cannot be combined with --adopt-by-hash (ADOPT_BY_HASH): a run "
                          "that adopts by hash is not resumed; give --no-adopt-by-hash, or run in full")
        if RESUME_MAX_DAYS == 0:
            errors.append("--resume: RESUME_MAX_DAYS = 0 turns resuming off")
    if args.max_gb < 0:
        errors.append("--max-gb cannot be negative")
    elif not math.isfinite(args.max_gb):
        errors.append("--max-gb must be a number, 0 or more")
    # A margin that is not a number stopped the run with a traceback, and a
    # negative one turned "not enough space" into "fits" (T8 of the 261112 sweep)
    if not math.isfinite(args.space_margin_gb) or args.space_margin_gb < 0:
        errors.append("--space-margin-gb must be a number, 0 or more")
    check_gb = getattr(args, "check_gb", 0)
    if (isinstance(check_gb, bool) or not isinstance(check_gb, (int, float))
            or not math.isfinite(check_gb) or check_gb < 0):
        errors.append("--check-gb (CHECK_MAX_GB) must be a number, 0 or more")
    errors += _store_settings_errors()
    errors += _tiff_profile_errors()
    asks = [f"--tiff {args.tiff}"] if getattr(args, "tiff", "copy") != "copy" else []
    asks += ["--jpeg jxl"] if getattr(args, "jpeg", "copy") == "jxl" else []
    if getattr(args, "no_convert", False):
        asks = []                       # no jxl-photo, no djxl, no work folder needed
    if asks and not args.verify:
        problem = _jxlphoto_problem(getattr(args, "jxlphoto", None) or JXLPHOTO)
        if problem:
            errors.append(f"{' and '.join(asks)}: {problem}")
        elif getattr(args, "tiff", "copy") != "copy" and _djxl_on_path() is None:
            errors.append(f"--tiff {args.tiff}: {DJXL_MISSING}")
    sources = [os.path.abspath(source) for source in args.source]
    if asks and not args.verify:
        errors += _work_dir_errors(sources, os.path.abspath(args.dest),
                                   getattr(args, "work_dir", None))
    for source in sources:
        if not os.path.isdir(_io(source)):
            errors.append(f"source does not exist or is not a directory: {source}")
    dest = os.path.abspath(args.dest)
    explicit_base = os.path.abspath(args.base) if args.base else None
    for source in sources:
        base = explicit_base
        if base is None:
            base = os.path.splitdrive(source)[0] + os.sep
        if base and not _is_under(source, base):
            errors.append(f"source is outside --base: {source} (base {base})")
    for index, source in enumerate(sources):
        for other in sources[index + 1:]:
            if _is_under(source, other) or _is_under(other, source):
                errors.append(f"sources overlap: {source} and {other}")
    for source in sources:
        # also where the two really are: a junction or a subst letter that
        # leads the destination into a source (T4 of the 261112 sweep)
        if _overlaps(dest, source):
            errors.append(f"destination overlaps source: dest {dest}, source {source}"
                          + _really(dest, source))
    return errors


def _really(*paths):
    """' (really: ...)' for the paths a junction, a link or a subst letter
    leads somewhere else, '' when every one is where it says."""
    moved = [f"{path} -> {_real(path)}" for path in paths
             if os.path.normcase(_real(path)).rstrip("\\/")
             != os.path.normcase(os.path.abspath(path)).rstrip("\\/")]
    return f" (really: {'; '.join(moved)})" if moved else ""


def _status_of(planned, dst, size, mtime_ns):
    """UP_TO_DATE or CHANGED for a destination file of this size and date."""
    tolerance = int(MTIME_TOLERANCE_S * 1_000_000_000)
    if size == planned.size and abs(mtime_ns - planned.mtime_ns) <= tolerance:
        return FileStatus(planned, dst, ST_UP_TO_DATE)
    return FileStatus(planned, dst, ST_CHANGED)


def _unasked_status(planned, dst, why, extra_keys=(), old_outputs=(), replaces=None):
    """A file whose place in the backup gives no answer (denied, locked, a disk that fails):
    it may hold anything. Nothing is written there in this run, and the run says so."""
    return FileStatus(planned, dst, ST_CHANGED, extra_keys, old_outputs, replaces, held=why,
                      unasked=why)


def _file_status(planned, dest):
    dst = os.path.join(dest, planned.rel)
    try:
        stat = os.stat(_io(dst), follow_symlinks=False)
    except FileNotFoundError:
        return FileStatus(planned, dst, ST_NEW)
    except OSError as exc:
        return _unasked_status(planned, dst,
                               f"its place in the backup could not be looked at ({exc.strerror or exc})")
    return _status_of(planned, dst, stat.st_size, stat.st_mtime_ns)


def _same_as_row(planned, size, mtime_ns):
    """Whether the source is the one a row recorded, by size and date."""
    return (planned.size == size and abs(_db_ns(planned.mtime_ns) - mtime_ns)
            <= int(MTIME_TOLERANCE_S * 1_000_000_000))


def _plain_state(status, row, size, mtime_ns):
    """A plain copy (`size`, `mtime_ns`: the backup's file now) that is unlike its source:
    who changed? (v0.14.1; as JXL groups since rc14.) The source: CHANGED, it waits for
    an answer. The backup's file: it is not the one its row recorded. Another size:
    `broken`, copied again without a question (there is no sound old copy, whatever the
    source did). The size of its row and another date: its bytes decide (`recheck`,
    _settle_groups). Without a row nothing says whose the file is: CHANGED. A row without a
    SHA-256 is settled only while the source is still the recorded one: its bytes say it."""
    if status.status != ST_CHANGED or row is None:
        return status
    if size != row.size:
        return _replace_fields(status, broken=f"{row.rel} has {_num(size)} bytes, the catalog "
                                              f"recorded {_num(row.size)}")
    if (abs(_db_ns(mtime_ns) - row.mtime_ns) > int(MTIME_TOLERANCE_S * 1_000_000_000)
            and (row.sha256 or _same_as_row(status.planned, row.size, row.mtime_ns))):
        return _replace_fields(status, recheck=(row.rel,))
    return status


def _list_dest_folder(folder):
    """{name: (size, mtime_ns)} of the files of one destination folder, as its
    listing gives them; None when the folder does not exist (then nothing in
    it does). A folder that cannot be listed, or only in part, gives what was
    read: the caller asks the system for every name that is not there."""
    listed = {}
    try:
        with os.scandir(_io(folder)) as entries:
            for entry in entries:
                try:
                    if entry.is_file(follow_symlinks=False):
                        stat = entry.stat(follow_symlinks=False)
                        listed[entry.name] = (stat.st_size, stat.st_mtime_ns)
                except OSError:
                    continue
    except FileNotFoundError:
        return None
    except OSError:
        pass
    return listed


def _profile_settings(name):
    """'jxl: d=0.05 scan=0 8bit=0 e=7' (a TIFF), 'jpeg: lossless e=7' (a JPEG):
    what a file kept as JXL was made with; one made with other settings is made
    again."""
    if name == JPEG_CONVERT:
        return f"{JPEG_CONVERT}: lossless e={JPEG_JXL_EFFORT}"
    profile = TIFF_JXL_PROFILES[name]
    return (f"{name}: d={profile['distance']} scan={profile['scan_distance']} "
            f"8bit={profile['eight_bit_distance']} e={TIFF_JXL_EFFORT}")


def _listed_or_stat(path, listed):
    """(size, mtime_ns) of a destination file from its folder's listing (only
    a name it holds exactly), else from the system; None when it is not there
    or cannot be read."""
    if listed is not None:
        hit = listed.get(os.path.basename(path))
        if hit is not None:
            return hit
    try:
        stat = os.stat(_io(path), follow_symlinks=False)
    except OSError:
        return None
    return stat.st_size, stat.st_mtime_ns


def _group_file_state(path):
    """"gone" (proven, as for a source: the system says it does not exist and the
    nearest folder above can be listed -- a share that does not answer says "not
    found" too), "file" (a plain file is there) or "unknown" (it cannot be asked, or
    something else has its name) for one JXL of a group (rc14)."""
    state, stat = _source_stat(path)
    if state == SOURCE_MISSING:
        return "gone"
    if state == SOURCE_PRESENT and stat_module.S_ISREG(stat.st_mode):
        return "file"
    return "unknown"


def _convert_status(planned, dst, dest, listed, groups, catalog_rows, copy_is=None):
    """The state of a TIFF kept as JXL (planned.convert): from its JXL group in
    the catalog -- a JXL never has the TIFF's size, so no file of the planned
    name can say UP_TO_DATE by itself. A TIFF copy of it in the backup (ours,
    or the same size and date as the source TIFF: made by another program) is
    retired once the JXL is in place.

    rc14: a group whose files are not the ones its rows recorded -- a run stopped
    between the new names and their rows, a JXL deleted by hand -- is `broken`
    (why): it is made again without --update-changed, there is no sound old copy to
    protect. A file that is not there is `gone`; one of another size is not the
    row's; one of the row's size with another date is in `recheck`, and its bytes
    decide (_settle_groups). A file that cannot be asked breaks nothing: the group is
    left as it is in this run (`unasked`, v0.14.1), whatever its other files say."""
    # v0.14.1, after the check of round PB-3a: a plain copy of ours beside a group that is
    # broken, or older than the copy, is the newest sound version (`by_copy`): a source that is
    # unlike it is a changed photo and waits, whatever the group is. That copy is judged as any
    # plain copy (_plain_state): damaged by its size, or read when only its date is another
    # (`copy_recheck`; `copy_is`: what the reading said, "sound" or why not)
    tolerance = int(MTIME_TOLERANCE_S * 1_000_000_000)
    rows = catalog_rows or {}
    tiff_rel = planned.rel[:-len(".jxl")]
    source_key = tiff_rel.casefold()
    group = (groups or {}).get(source_key, [])
    extra = [item.key for item in group if item.key != planned.rel.casefold()]
    replaces = None
    copy_changed = False
    copy_recheck = copy_bad = None
    copy_row = rows.get(source_key)
    copy_stat = _listed_or_stat(os.path.join(dest, tiff_rel), listed)
    if copy_stat is not None and copy_is == "sound":
        copy_stat = copy_row.size, planned.mtime_ns if _same_as_row(planned, copy_row.size, copy_row.mtime_ns) \
            else copy_row.mtime_ns
    if copy_stat is not None:
        size, mtime_ns = copy_stat
        same_as_source = size == planned.size and abs(mtime_ns - planned.mtime_ns) <= tolerance
        ours = (copy_row is not None and size == copy_row.size
                and abs(_db_ns(mtime_ns) - copy_row.mtime_ns) <= tolerance)
        if same_as_source or ours:
            replaces = tiff_rel
            extra.append(source_key)
            # our copy as it is, of a source that changed since: a changed file,
            # which only --update-changed replaces (v0.14.0-rc6 review, S3)
            copy_changed = not same_as_source
        elif copy_row is not None:
            if copy_is is not None:
                copy_bad = copy_is
            elif size != copy_row.size:
                copy_bad = (f"{copy_row.rel} has {_num(size)} bytes, the catalog recorded "
                            f"{_num(copy_row.size)}")
            elif copy_row.sha256 or _same_as_row(planned, copy_row.size, copy_row.mtime_ns):
                copy_recheck = copy_row.rel
            else:                       # as a plain one: nothing to settle it with, it waits
                copy_changed = True
    ours_there = copy_row is not None and copy_stat is not None
    if not group:
        if copy_bad or copy_recheck or copy_changed:
            replaces = tiff_rel
            if source_key not in extra:
                extra.append(source_key)
        return FileStatus(planned, dst, ST_CHANGED if copy_changed or copy_bad else ST_NEW,
                          tuple(extra), (), replaces, broken=copy_bad, copy_recheck=copy_recheck,
                          by_copy=ours_there and copy_bad is None)
    first = group[0]
    outputs_ok = len(group) == first.pages
    broken, gone, recheck, unasked = None, [], [], None
    if len(group) < first.pages:
        broken = f"the catalog has {len(group)} of its {first.pages} JXL"
    for item in group:
        row = rows.get(item.key)
        if row is None:
            outputs_ok = False
            broken = broken or f"{item.key} has no row of its own in the catalog"
            continue
        path = os.path.join(dest, row.rel)
        found = _listed_or_stat(path, listed)
        if found is None or found[0] != row.size:
            outputs_ok = False
            state = _group_file_state(path)
            if state == "gone":
                gone.append(row.rel)
                broken = broken or f"{row.rel} is not in the backup"
            elif state == "file" and found is not None:
                broken = broken or (f"{row.rel} has {_num(found[0])} bytes, the catalog "
                                    f"recorded {_num(row.size)}")
            else:
                unasked = unasked or f"{row.rel} could not be looked at in the backup"
        elif row.sha256 and abs(_db_ns(found[1]) - row.mtime_ns) > tolerance:
            recheck.append(row.rel)
    same_source = (first.source_size == planned.size
                   and abs(first.source_mtime_ns - _db_ns(planned.mtime_ns)) <= tolerance)
    if planned.convert == JPEG_CONVERT:
        # every effort gives the JPEG back byte for byte: another JPEG_JXL_EFFORT
        # is no reason to make again what is in the backup
        same_settings = first.settings.startswith(f"{JPEG_CONVERT}: lossless")
    else:
        same_settings = first.settings == _profile_settings(planned.convert)
    recheck = () if broken else tuple(recheck)      # broken already: its bytes change nothing
    by_copy = False
    if ours_there and not unasked:
        made = max((str(rows[item.key].copied_at or "") for item in group if item.key in rows),
                   default="")
        newest = str(copy_row.copied_at or "") > made        # the copy was recorded after the JXL
        waits = copy_changed and (newest or broken is not None and not same_source)
        if waits or copy_recheck and (broken or newest):
            extra += [source_key] if source_key not in extra else []
            return FileStatus(planned, dst, ST_CHANGED, tuple(extra), tuple(
                rows[item.key].rel for item in group if item.key in rows), tiff_rel,
                gone=tuple(gone), by_copy=True, copy_recheck=copy_recheck,
                broken=broken if copy_recheck else None)
        if broken and copy_bad:         # both are damaged: the new JXL replaces the copy too
            replaces = tiff_rel
            extra += [source_key] if source_key not in extra else []
        by_copy = broken is not None and replaces is not None and not copy_changed and not copy_bad
    if outputs_ok and same_source and same_settings:
        return FileStatus(planned, dst, ST_UP_TO_DATE, tuple(extra), (), replaces,
                          recheck=recheck)
    old = tuple(rows[item.key].rel for item in group if item.key in rows)
    if unasked:
        return _unasked_status(planned, dst, unasked, tuple(extra), old, replaces)
    return FileStatus(planned, dst, ST_CHANGED, tuple(extra), old, replaces,
                      outputs_ok and same_source, broken=broken, gone=tuple(gone),
                      recheck=recheck, by_copy=by_copy)


def _settle_plain(status, row, digest, seen, source):
    """A plain copy that was read (`digest`; `seen`: its (size, date) before), with the size
    of its row and another date. `source`: (SHA-256, size, mtime_ns) of the source, read too when the
    row has no SHA-256."""
    planned = status.planned
    wanted = row.sha256 or source[0]
    if digest != wanted:
        return _replace_fields(status, recheck=(), broken=(
            f"{row.rel} does not hold the bytes the catalog recorded" if row.sha256 else
            f"{row.rel} does not hold the source's bytes, and the catalog has no SHA-256 of it"))
    if _same_as_row(planned, row.size, row.mtime_ns):       # sound: only its date was changed
        return _replace_fields(status, status=ST_UP_TO_DATE, recheck=(), dated=(
            seen, planned.mtime_ns, None if row.sha256 else source))
    # sound, of a source that changed since: it waits for an answer. Its own date comes back,
    # or every run would read it again
    return _replace_fields(status, recheck=(), dated=(seen, row.mtime_ns, None))


def _left_unread(status, groups, rows_by_key):
    """A file whose bytes would decide (`recheck`), in a run that does not read them. While the
    source is the recorded one nothing changed there: the file is left alone (`unread`,
    `held`), and nothing trusts it as current either. Else it is a changed file like any
    other: the old copy is kept, whatever it holds."""
    planned = status.planned
    if planned.convert:
        first = groups[planned.rel[:-len(".jxl")].casefold()][0]
        same = _same_as_row(planned, first.source_size, first.source_mtime_ns)
    else:
        row = rows_by_key[planned.rel.casefold()]
        same = _same_as_row(planned, row.size, row.mtime_ns)
    if not same:
        return _replace_fields(status, recheck=())
    return _replace_fields(status, status=ST_CHANGED, recheck=(), unread=True, settings_only=False,
                           held="another date in the backup, not read yet")


def _settle_groups(statuses, groups, rows_by_key, dest, log, limit_gb=0, dry_run=False,
                   asks=False):
    """The files of the backup whose dates are not their rows' (`recheck`: JXL groups, and
    plain copies since v0.14.1), settled by their bytes before anything trusts UP_TO_DATE
    (rc14). At most `limit_gb` are read in one run (0 = no limit; the first file always); a
    dry run reads the JXL, as since rc14 (at most CHECK_DRY_RUN_GB), and only counts the plain
    copies. The rest is left
    as it is and counted (_left_unread). A run stopped after a new
    JXL took its name and before its row was written leaves the new file with the old
    row, and two jxl-photo versions can give the same size: the date is the only sign.
    But a date alone never causes a conversion: a cloned or copied backup has other
    dates too. The row's SHA-256 = the file is the row's, which takes its date
    (`redate`, once) -- a plain copy gets the row's date back instead (`dated`); another =
    `broken`. A file that cannot be read says nothing: it is left as it is and said
    (`unasked`, exit 1). Reads only the backup, and the source of a plain copy whose row has
    no SHA-256; writes nothing."""
    def to_read(status):
        total = sum(rows_by_key[rel.casefold()].size for rel in status.recheck)
        if not status.planned.convert and not rows_by_key[status.recheck[0].casefold()].sha256:
            total *= 2                      # the source too
        return total

    statuses = _settle_copies(statuses, groups, rows_by_key, dest, log, limit_gb, dry_run)
    limit_gb = _check_limit(limit_gb, dry_run)
    chosen, total, left = set(), 0, 0
    for index, status in enumerate(statuses):
        if status.recheck:
            size = to_read(status)
            if (not (dry_run and not status.planned.convert)
                    and (not chosen or limit_gb <= 0 or total + size <= limit_gb * 1e9)):
                chosen.add(index)
                total += size
            else:
                left += 1
    if chosen:
        files = sum(len(statuses[index].recheck) for index in chosen)
        log.out(f"Reading {_num(files)} files of the backup whose date is not the catalog's "
                f"({_gb(total)}): with the same bytes nothing is made again or copied again"
                + (f"; {_num(left)} more in the next runs (CHECK_MAX_GB, --check-gb)" if left
                   else ""))
        speed, done, done_bytes, last_report = _Speed(), 0, 0, time.monotonic()
    result = []
    for index, status in enumerate(statuses):
        if status.recheck and index not in chosen:
            status = _left_unread(status, groups, rows_by_key)
            if status.unread:
                log.log(f"NOT READ YET {status.planned.rel}: its date in the backup is not the "
                        f"catalog's; left as it is")
        elif status.recheck:
            why, redate, unasked, plain = None, [], None, None
            for rel in status.recheck:
                row = rows_by_key[rel.casefold()]
                path = os.path.join(dest, rel)
                try:
                    info = os.stat(_io(path), follow_symlinks=False)
                    mtime_ns = info.st_mtime_ns
                    digest = _sha256_file(path)
                    if not status.planned.convert:
                        source = None if row.sha256 else _source_now(status.planned)
                        plain = _settle_plain(status, row, digest,
                                              (info.st_size, mtime_ns), source)
                    elif digest == row.sha256:
                        redate.append((row.key, _db_ns(mtime_ns)))
                    else:
                        why = f"{rel} does not hold the bytes the catalog recorded"
                except OSError as exc:
                    unasked = f"its date is not the catalog's, and it cannot be read ({exc})"
                done += 1
                done_bytes += row.size
                if time.monotonic() - last_report >= PROGRESS_EVERY_S:
                    print(f"[{done}/{files}] {_gb(done_bytes)}/{_gb(total)}  "
                          f"{speed.text(done_bytes, total)}")
                    last_report = time.monotonic()
                if why is not None:
                    break
            if plain is not None:
                status = plain
            elif unasked is not None:
                status = _replace_fields(status, status=ST_CHANGED, recheck=(), held=unasked,
                                         unasked=unasked, settings_only=False)
            elif why is None:
                status = _replace_fields(status, recheck=(), redate=tuple(redate))
            else:
                group = groups[status.planned.rel[:-len(".jxl")].casefold()]
                status = _replace_fields(
                    status, status=ST_CHANGED, recheck=(), broken=why, settings_only=False,
                    old_outputs=tuple(rows_by_key[item.key].rel for item in group
                                      if item.key in rows_by_key))
        if asks and status.broken and (not status.planned.convert or status.replaces
                                       or len(status.gone) < len(status.old_outputs)):
            status = _damaged_but_smaller(status, groups, rows_by_key, log)
        if status.broken and status.planned.convert:
            log.log(f"JXL DAMAGED OR MISSING {status.planned.rel}: {status.broken}; made again")
        elif status.broken:
            log.log(f"DAMAGED IN THE BACKUP {status.planned.rel}: {status.broken}; copied again, "
                    f"the damaged file is set aside")
        result.append(status)
    return result


def _check_limit(limit_gb, dry_run):
    return min(limit_gb, CHECK_DRY_RUN_GB) if dry_run and limit_gb > 0 else limit_gb


# ---- An edit that keeps size and date (v0.14.1) ------------------------------------------
# NTFS keeps a fourth date, the change time, which no program sets by habit: it moves when
# anything is written to the file (ExifTool -P, a date put back) -- and also when its rights,
# its attributes or its name change. So it says which sources to read; the SHA-256 decides.
# The catalog's `source_seen` holds what was learnt: "with this change time the source had
# these bytes". It is compared for "the same", never for "later": a copy made by Windows
# keeps the change time.
_CHANGE_TIME_ZONE_S = 26 * 3600     # `copied_at` is local time without its zone
_CHANGE_TIME_NONE_MIN = 100         # as many files, all with change time = write time: the disk has none
_TOUCHED_MIN = 1000                 # as many files touched within a day: one event, said in one sentence
_FILETIME_1970 = 116444736000000000


def _folder_times(folder):
    """{name: (size, mtime_ns, change time in 100 ns since 1601)} of one folder, from one
    question; {} where Windows does not answer."""
    if os.name != "nt":
        return {}
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                     wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    kernel32.GetFileInformationByHandleEx.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID,
                                                      wintypes.DWORD)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    # LIST_DIRECTORY, shared with everybody, OPEN_EXISTING, BACKUP_SEMANTICS
    handle = kernel32.CreateFileW(_io(folder), 0x1, 7, None, 3, 0x02000000, None)
    if handle is None or handle == wintypes.HANDLE(-1).value:
        return {}
    found, size = {}, 1 << 16
    buffer = ctypes.create_string_buffer(size)
    question = 11                       # FileIdBothDirectoryRestartInfo, then FileIdBothDirectoryInfo
    try:
        while kernel32.GetFileInformationByHandleEx(handle, question, buffer, size):
            question, raw, at = 10, buffer.raw, 0
            while True:
                (step, _index, _created, _read, written, changed, end, _allocated, _attributes,
                 length) = _DIRECTORY_ENTRY.unpack_from(raw, at)
                name = raw[at + 104:at + 104 + length].decode("utf-16-le", "surrogatepass")
                found[name] = (end, (written - _FILETIME_1970) * 100, changed)
                if not step:
                    break
                at += step
    finally:
        kernel32.CloseHandle(handle)
    return found


_DIRECTORY_ENTRY = struct.Struct("<IIqqqqqqII")


def _change_time(path):
    """The change time of one file, asked of the file (a full verify), or None."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                     wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    kernel32.GetFileInformationByHandleEx.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID,
                                                      wintypes.DWORD)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel32.CreateFileW(_io(path), 0x80, 7, None, 3, 0x02000000, None)    # READ_ATTRIBUTES
    if handle is None or handle == wintypes.HANDLE(-1).value:
        return None
    try:
        buffer = ctypes.create_string_buffer(40)        # FileBasicInfo
        if not kernel32.GetFileInformationByHandleEx(handle, 0, buffer, 40):
            return None
        return struct.unpack_from("<qqqq", buffer.raw)[3] or None
    finally:
        kernel32.CloseHandle(handle)


def _source_times(files):
    """{own key: change time} of the planned files, one listing per source folder: asked
    before any of their bytes is read, so a save in between costs one more reading and never
    hides an edit. A file that is not the planned one any more (size, date) is left out. {}
    when the disk has no change times: they are 0, or, over the network, every one is the
    write time (on a disk of this computer that only says that nobody set the dates)."""
    by_folder = collections.defaultdict(list)
    for planned in files:               # the planner's own paths: "\\" only, nothing to normalise
        folder, _, name = planned.src.rpartition("\\")
        by_folder[folder].append((name, planned))
    times, own, nothing = {}, False, (None, None, 0)
    for folder, these in by_folder.items():
        listed = _folder_times(folder + "\\")
        for name, planned in these:
            size, mtime_ns, changed = listed.get(name, nothing)
            if changed > 0 and size == planned.size and mtime_ns == planned.mtime_ns:
                rel = planned.rel
                times[(rel[:-len(".jxl")] if planned.convert else rel).casefold()] = changed
                own = own or changed != mtime_ns // 100 + _FILETIME_1970
    if not own and len(times) >= _CHANGE_TIME_NONE_MIN and _is_remote(files[0].src):
        return {}
    return times


def _is_remote(path):
    """Whether a path is on another computer: \\\\server\\share, or a letter of one."""
    def share(path):
        return path.startswith("\\\\?\\UNC\\") or (
            path.startswith("\\\\") and path[2:4] not in ("?\\", ".\\"))
    if share(path):
        return True
    path = _real(path)
    if share(path):
        return True
    if os.name != "nt":
        return False
    import ctypes
    return ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(os.path.splitdrive(path)[0] + "\\")) == 4


@dataclass
class _Recorded:
    """What the catalog recorded of the source of one planned file."""
    key: str
    size: int
    mtime_ns: int
    sha256: str
    copied_at: str
    rel: str                    # its plain copy in the backup, or None (kept as JXL)


def _recorded_source(status, groups, rows_by_key):
    """The _Recorded of a file whose copy in the backup is the recorded one, else None: a new
    file, one that is damaged, held, not asked or not read, another program's."""
    if (status.held or status.unasked or status.unread or status.from_original
            or status.broken and not status.by_copy):
        return None
    planned = status.planned
    key = _own_rel(planned).casefold()
    if planned.convert and not status.by_copy:
        group = groups.get(key)
        if group:
            row = rows_by_key.get(group[0].key)
            return _Recorded(key, group[0].source_size, group[0].source_mtime_ns,
                             group[0].source_sha256, row.copied_at if row else None, None)
        if not status.replaces:
            return None
    elif status.status == ST_NEW and not planned.convert:
        group = groups.get(key)         # its JXL, which this plain copy replaces
        row = rows_by_key.get(group[0].key) if group else None
        return _Recorded(key, group[0].source_size, group[0].source_mtime_ns, group[0].source_sha256,
                         row.copied_at, None) if row else None
    row = rows_by_key.get(key)
    return _Recorded(key, row.size, row.mtime_ns, row.sha256, row.copied_at, row.rel) if row else None


def _nothing_since(change_time, copied_at):
    """Whether nothing wrote to the source since it was copied. Not `verified_at`: a verify
    records it for a sound copy, whatever the source holds."""
    try:
        copied = datetime.fromisoformat(copied_at).timestamp()
    except (TypeError, ValueError, OSError, OverflowError):
        return False
    return (change_time - _FILETIME_1970) / 1e7 < copied - _CHANGE_TIME_ZONE_S


@dataclass
class _Quiet:
    """What _quiet_edits learnt."""
    notes: dict = field(default_factory=dict)   # {key: (change time, SHA-256, the recorded one)} for
                                # the catalog (note_source)
    noted: int = 0              # nothing wrote to them since their copy: not read
    waiting: list = field(default_factory=list)     # (planned, change time): touched, not read yet
    stale: list = field(default_factory=list)       # planned: the row is of another version, not read yet
    beside: list = field(default_factory=list)      # planned: a plain copy and a JXL of two versions, both stay
    no_hash: int = 0            # the catalog has nothing to compare them with
    no_time: int = 0            # the disk of the source has no change times
    touched: int = 0            # read, and their bytes are the recorded ones
    failed: int = 0             # touched, and could not be read
    read_bytes: int = 0
    seconds: float = 0.0


def _choose_reading(candidates, limit_gb, first=()):
    """The files to read: (index, what, change time, bytes) of `candidates`, the newest change
    first, at most `limit_gb` (0 = all; the first one always). The three kinds take turns by
    their bytes: neither 400,000 new dates nor 400,000 new rights nor as many rows of another
    date (an old catalog put back) hide the others' edits of today. A kind that has read as
    much as another gives way in this order: a row of another version, a new date, a touched
    file. `first`: the indexes that are read before the others of their kind (rows whose
    SHA-256 goes when they are not read: _Catalog.adopt)."""
    queues = {what: sorted((item for item in candidates if item[1] == what),
                           key=lambda item: (item[0] not in first, -item[2]))
              for what in ("row", "date", "time")}
    chosen, used, at = [], dict.fromkeys(queues, 0), dict.fromkeys(queues, 0)
    while True:
        open_ = [what for what, queue in queues.items() if at[what] < len(queue)]
        if not open_:
            return chosen
        what = min(open_, key=used.get)
        item = queues[what][at[what]]
        at[what] += 1
        if limit_gb <= 0 or not chosen or sum(used.values()) + item[3] <= limit_gb * 1e9:
            chosen.append(item)
            used[what] += item[3]


def _quiet_edits(statuses, groups, rows_by_key, notes, times, dest, log, args, always_replaces=False):
    """The files whose SIZE is the recorded one, settled by their source's bytes before
    anything is asked (v0.14.1; table "A x C" of _AI_tools/photo-backup/
    261222_PB3b_coder_report.md): one with the recorded date whose change time is not a noted
    one -- something wrote to it, or only touched it -- and one with a new date. The same
    bytes: noted, the rows and the copy take the date (`follow`), no question; the copy is read
    too before anything says so (v0.14.1-rc3). Other bytes: a changed photo (`quiet` when its
    date is the same). Also a file that is like its copy while its row is of another version (a
    run stopped between the two, both dates moved): both are read and the row gets what the copy
    holds (`reread`), never a guess. At most CHECK_MAX_GB are read, the rest is left and
    counted. `always_replaces` (the mirror): a new date past the limit is replaced as ever.
    Returns (statuses, _Quiet); reads, writes nothing (`rows_by_key` learns what was read)."""
    result, found = list(statuses), _Quiet()
    candidates, recorded, twins = [], {}, []
    for index, status in enumerate(statuses):
        planned = status.planned
        if status.status == ST_UP_TO_DATE and not planned.convert and not status.held:
            # nearly every file of nearly every run (T1): as its row and as the note
            key = planned.rel.casefold()
            row, known = rows_by_key.get(key), notes.get(key)
            if (known and row is not None and known[0] == (times.get(key), row.sha256)
                    and row.size == planned.size and row.mtime_ns == planned.mtime_ns):
                continue
        base = _recorded_source(status, groups, rows_by_key)
        if base is None:
            continue
        same_date = _same_as_row(planned, base.size, base.mtime_ns)
        if not same_date and base.sha256 and base.rel and (
                status.status == ST_UP_TO_DATE or status.status == ST_NEW and planned.convert):
            recorded[index] = base      # the copy is like the source, its row is not
            candidates.append((index, "row", times.get(base.key) or 0, 2 * planned.size))
            continue
        if planned.size != base.size:
            continue
        if planned.convert and base.rel is None and status.replaces and status.status == ST_UP_TO_DATE:
            copy = rows_by_key.get(base.key)
            if copy is not None and copy.sha256 and copy.sha256 != base.sha256:
                twins.append((index, base))     # its copy has the same size and date, and other bytes
        settled = status.status == ST_UP_TO_DATE or status.settings_only or status.status == ST_NEW
        if not base.sha256:
            found.no_hash += same_date and settled
            continue
        now = times.get(base.key)
        known = notes.get(base.key, ())
        said = next((sha256 for time_, sha256 in known if time_ == now), None)
        if not same_date:
            if (status.status == ST_CHANGED and not status.settings_only
                    and not _auto_updated(status, args)):
                if said is not None and said != base.sha256:    # read by an earlier run, waits
                    result[index] = _replace_fields(status, differs=True)
                    continue
                recorded[index] = base
                candidates.append((index, "date", now or 0, planned.size + sum(
                    rows_by_key[_key].size for _rel, _sha256, _key in _copies_to_read(
                        status, base, groups, rows_by_key))))
            continue
        if not now:
            found.no_time += 1
            continue
        if said is None and base.sha256 not in {sha256 for _time, sha256 in known} and _nothing_since(
                now, base.copied_at):
            said = base.sha256
            found.notes[base.key] = now, said, base.sha256
            found.noted += 1
        if status.status == ST_NEW and not planned.convert:     # copied anyway, or put back
            result[index] = _replace_fields(status, source_sha256=said)
        elif said is None:
            recorded[index] = base
            candidates.append((index, "time", now, planned.size))
        elif said != base.sha256:       # read by an earlier run, which left it
            # ... and found its copy sound. A copy that a JXL is to replace is looked at again: a
            # row that says other bytes than the copy holds is no edit
            if not (planned.convert and base.rel and _holds(os.path.join(dest, base.rel), said)):
                result[index] = _changed_quietly(status, base, groups, rows_by_key)
    limit_gb = getattr(args, "check_gb", CHECK_MAX_GB)
    first = {item[0] for item in candidates
             if item[1] == "row" and statuses[item[0]].planned.size != recorded[item[0]].size}
    chosen = _choose_reading([item for item in candidates if item[1] == "date"], limit_gb) + (
        _choose_reading([item for item in candidates if item[1] != "date"],
                        _check_limit(limit_gb, True), first)) if args.dry_run else (
        _choose_reading(candidates, limit_gb, first))
    if chosen:
        total = sum(item[3] for item in chosen)
        left = len(candidates) - len(chosen)
        both = sum(item[3] > statuses[item[0]].planned.size for item in chosen)     # its copy is read too
        log.out(f"Reading {_num(len(chosen))} files of the source ({_gb(total)}"
                + (f", with the backup's copies of {_num(both)} of them" if both else "") + ") that something wrote "
                "to or touched since their backup, with the same size: only other bytes are a change"
                + (f"; {_num(left)} more in the next runs (CHECK_MAX_GB, --check-gb)" if left else ""))
        speed, last_report, started = _Speed(), time.monotonic(), time.monotonic()
        for number, (index, what, now, size) in enumerate(chosen, 1):
            result[index] = (_settle_row if what == "row" else _settle_quiet)(
                result[index], recorded[index], what, now, groups, rows_by_key, dest, log, found)
            found.read_bytes += size
            if time.monotonic() - last_report >= PROGRESS_EVERY_S:
                print(f"[{number}/{len(chosen)}] {_gb(found.read_bytes)}/{_gb(total)}  "
                      f"{speed.text(found.read_bytes, total)}")
                last_report = time.monotonic()
        found.seconds = time.monotonic() - started
        log.log(f"TOUCHED ON THE SOURCE, THE SAME BYTES: {_num(found.touched)} files, noted")
    read = {item[0] for item in chosen}
    for index, what, now, _size in candidates:
        if index in read:
            continue
        status = result[index]
        if what == "row":
            if status.planned.size == recorded[index].size:
                found.stale.append(status.planned)
                log.log(f"NOT READ YET {_own_rel(status.planned)}: it is like its source, and its row in "
                        f"the catalog is of another date; left as it is")
            else:                       # _Catalog.adopt: the recorded bytes are not there
                found.no_hash += 1
        elif what == "time":
            found.waiting.append((status.planned, now))
            if status.planned.convert and status.replaces and recorded[index].rel:
                # its JXL is made from the source as it is now: only of the recorded bytes
                # does it take the place of the copy
                result[index] = _replace_fields(status, expects=(recorded[index].sha256, now))
        elif not always_replaces:
            result[index] = _replace_fields(status, source_unread=True, settings_only=False,
                                            held="a new date and the same size, not read yet")
            log.log(f"NOT READ YET {_own_rel(status.planned)}: a new date and the same size; left "
                    f"as it is")
    for index, base in twins:
        if (result[index].status == ST_UP_TO_DATE
                and found.notes.get(base.key, (0, None))[1] != base.sha256
                and (times.get(base.key), base.sha256) not in notes.get(base.key, ())):
            # nobody knows yet which of the two is the source's: the JXL retires no copy
            result[index] = _replace_fields(result[index], replaces=None)
            found.beside.append(result[index].planned)
            log.log(f"COPY KEPT BESIDE ITS JXL {_own_rel(result[index].planned)}: they are of two versions "
                    f"with the same size and date, and the source was not read")
    if found.waiting:
        log.log(f"TOUCHED ON THE SOURCE, NOT READ YET: {_num(len(found.waiting))} files; the newest: "
                + "; ".join(_own_rel(planned) for planned, _now in sorted(
                    found.waiting, key=lambda item: -item[1])[:20]))
    return result, found


def _holds(path, sha256):
    try:
        return _sha256_file(path) == sha256
    except OSError:
        return False


def _copies_to_read(status, base, groups, rows_by_key):
    """[(rel, SHA-256, key)] of the backup's files that hold a photo as `base` recorded it, but for
    those this run has read already (their date was not their row's): its plain copy, or the
    JXL of its group."""
    if base.rel is not None:
        return [] if status.dated or status.copy_dated else [(base.rel, base.sha256, base.key)]
    read = {key for key, _mtime_ns in status.redate}
    rows = [rows_by_key[item.key] for item in groups.get(base.key, ()) if item.key in rows_by_key]
    return [(row.rel, row.sha256, row.key) for row in rows if row.sha256 and row.key not in read]


def _settle_row(status, base, _what, now, groups, rows_by_key, dest, log, found):
    """A copy that is like its source by size and date, while its row recorded another version:
    both are read, and the row gets what the copy holds. The source has other bytes: an edit
    without a new date, as any other."""
    planned, rel = status.planned, base.rel
    path = os.path.join(dest, rel)
    try:
        digest = _source_now(planned)[0]
    except OSError as exc:
        found.failed += 1
        log.log(f"NOT READ {rel}: its row in the catalog is of another version, and the source cannot "
                f"be read ({exc}); left as it is")
        return _replace_fields(status, row_stays=True)
    try:
        info = os.stat(_io(path), follow_symlinks=False)
        there = _sha256_file(path)
    except OSError as exc:
        why = f"its row in the catalog is of another version, and it cannot be read ({exc})"
        return _replace_fields(status, status=ST_CHANGED, held=why, unasked=why, settings_only=False)
    holds = there, info.st_size, planned.mtime_ns if there == digest else info.st_mtime_ns
    rows_by_key[base.key] = _replace_fields(
        rows_by_key[base.key], sha256=there, size=info.st_size, mtime_ns=_db_ns(holds[2]),
        copied_at=datetime.now().isoformat(timespec="seconds"))
    if now:
        found.notes[base.key] = now, digest, there
    if now or there == digest:          # else nothing can be noted: the row stays, and the next
        status = _replace_fields(status, reread=holds)      # run asks again
    if there == digest:
        log.log(f"ROW MENDED {rel}: the backup holds the source's bytes; its row was of an older version")
        return status
    log.log(f"EDITED WITHOUT A NEW DATE {rel}: the backup's copy has the size and the date of the "
            f"source, and other bytes")
    return _changed_quietly(status, _replace_fields(base, sha256=there), groups, rows_by_key)


def _changed_quietly(status, base, groups, rows_by_key):
    planned = status.planned
    old = status.old_outputs
    if planned.convert:
        old = tuple(rows_by_key[item.key].rel for item in groups.get(_own_rel(planned).casefold(), ())
                    if item.key in rows_by_key)
    return _replace_fields(status, status=ST_CHANGED, settings_only=False, quiet=True, differs=True,
                           old_outputs=old, broken=None, recorded_sha256=base.sha256)


def _settle_quiet(status, base, what, now, groups, rows_by_key, dest, log, found):
    """One source that was chosen: read, compared with what the catalog recorded."""
    planned = status.planned
    rel = _own_rel(planned)
    try:
        digest = _source_now(planned)[0]
    except OSError as exc:
        if what == "date":              # an ordinary changed photo: its copy says the rest
            return status
        found.failed += 1
        log.log(f"NOT READ {rel}: something wrote to it or touched it since its backup, and it "
                f"cannot be read ({exc}); left as it is")
        return status
    if digest == base.sha256:
        if now:
            found.notes[base.key] = now, digest, base.sha256
        if what == "time":
            found.touched += 1
            return status
        damaged = None                  # nothing says "the same bytes" of a copy nobody read
        for copy, wanted, _key in _copies_to_read(status, base, groups, rows_by_key):
            try:
                there = _sha256_file(os.path.join(dest, copy))
            except OSError as exc:
                why = f"its source has a new date, and {copy} cannot be read ({exc})"
                return _replace_fields(status, status=ST_CHANGED, held=why, unasked=why,
                                       settings_only=False)
            if there != wanted:
                damaged = f"{copy} does not hold the bytes the catalog recorded"
                break
        if damaged:
            log.log(f"DAMAGED IN THE BACKUP {rel}: {damaged}; {'copied' if base.rel else 'made'} again, "
                    f"the damaged file is set aside")
            old = status.old_outputs if base.rel else tuple(
                rows_by_key[item.key].rel for item in groups[base.key] if item.key in rows_by_key)
            return _replace_fields(status, status=ST_CHANGED, settings_only=False, differs=True,
                                   dated=None, redate=(), broken=damaged, old_outputs=old)
        log.log(f"NEW DATE {rel}: the same bytes; the backup takes the date")
        old = _replace_fields(planned, mtime_ns=base.mtime_ns)
        seen = status.dated[0] if status.dated else (base.size, base.mtime_ns)
        if planned.convert:             # as if it still had its old date, until the rows follow
            again = _convert_status(old, status.dst, dest, None, groups, rows_by_key)
            group = groups.get(base.key)
            if (base.rel and group and group[0].source_sha256 != digest
                    and (again.status == ST_UP_TO_DATE or again.settings_only)):
                # it is the plain copy that holds these bytes; the JXL beside it, of the same size
                # and old date, is of the version before an edit that kept them: a changed photo
                # (v0.14.1-rc3: the newer copy left for the older JXL, exit 0)
                again = _replace_fields(again, status=ST_CHANGED, settings_only=False, differs=True,
                                        old_outputs=tuple(rows_by_key[item.key].rel for item in group
                                                          if item.key in rows_by_key))
            status = _replace_fields(again, recheck=(), redate=status.redate,
                                     copy_dated=status.copy_dated)
        else:
            status = _replace_fields(status, status=ST_UP_TO_DATE)
        return _replace_fields(status, planned=old, dated=None, follow=(
            base.key, base.rel, seen, planned.mtime_ns, None))
    if what == "date":
        if now:
            found.notes[base.key] = now, digest, base.sha256
        return _replace_fields(status, differs=True)
    if base.rel is not None:
        path = os.path.join(dest, base.rel)
        try:
            info = os.stat(_io(path), follow_symlinks=False)
            there = _sha256_file(path)
        except OSError as exc:
            why = f"its source was edited, and its copy cannot be read ({exc})"
            return _replace_fields(status, status=ST_CHANGED, held=why, unasked=why,
                                   settings_only=False)
        if there == digest:             # a run that was stopped before it wrote the row
            log.log(f"ROW MENDED {rel}: the backup holds the source's bytes; its row held the "
                    f"SHA-256 of an older version")
            found.notes[base.key] = now, digest, digest
            return _replace_fields(status, follow=(base.key, base.rel, (
                info.st_size, info.st_mtime_ns), None, digest))
        if there != base.sha256:
            log.log(f"DAMAGED IN THE BACKUP {rel}: it holds neither the bytes the catalog recorded "
                    f"nor the source's; copied again, the damaged file is set aside")
            return _replace_fields(status, status=ST_CHANGED, settings_only=False, differs=True,
                                   broken=f"{base.rel} does not hold the bytes the catalog recorded")
    found.notes[base.key] = now, digest, base.sha256
    log.log(f"EDITED WITHOUT A NEW DATE {rel}: the size and the date are the recorded ones, the bytes "
            f"are not")
    return _changed_quietly(status, base, groups, rows_by_key)


def _follow_source(statuses, catalog, dest, log):
    """The write phase of `follow`, after _adopt_rows: a source with a new date and the recorded
    bytes gives that date to its rows and to its copy; a row that held an older version's
    SHA-256 gets the right one. The rows first: a run that is stopped in between leaves a copy
    whose date is not its row's, which the next run reads and dates."""
    done = failed = 0
    these = [status for status in statuses if status.follow]
    for at in range(0, len(these), 500):
        batch = these[at:at + 500]
        for status in batch:
            key, rel, _seen, date, sha256 = status.follow
            catalog.follow_source(key, date, sha256, rel is not None)
        catalog.commit()
        for status in batch:
            key, rel, seen, date, _sha256 = status.follow
            if date is None:
                continue
            try:
                if rel is not None:
                    path = os.path.join(dest, rel)
                    info = os.stat(_io(path), follow_symlinks=False)
                    if info.st_size != seen[0] or abs(info.st_mtime_ns - seen[1]) > int(
                            MTIME_TOLERANCE_S * 1_000_000_000):
                        raise OSError(errno.EBUSY, "it changed since it was looked at", path)
                    _set_file_date(path, info.st_atime_ns, date)
                done += 1
                status.planned = _replace_fields(status.planned, mtime_ns=date)
            except OSError as exc:
                failed += 1
                catalog.follow_source(key, status.planned.mtime_ns, None, rel is not None)
                status.held = "its date in the backup could not be set"
                log.log(f"DATE NOT SET {_own_rel(status.planned)}: {exc}")
        catalog.commit()
    if done or failed:
        log.out(f"New dates of the source taken over: {_num(done)} files with the same bytes, nothing "
                f"copied" + (f"; {_num(failed)} could not be (DATE NOT SET in the log)" if failed else ""))


def _write_notes(catalog, notes, log):
    if not notes:
        return
    try:
        with _ctrl_c_after():
            for key, note in notes.items():
                catalog.note_source(key, *note)
            catalog.commit()
    except sqlite3.Error as exc:        # they only save reading
        log.log(f"WARNING the change times could not be noted ({exc}): the next run reads those files")


def _notes_of_copies(statuses, times, catalog, log, limit_gb, may_read=True):
    """{key: (change time, SHA-256, the same)} of the files this run copied or converted (what the
    catalog was given, never what was only planned). The change time of the listing before
    their bytes were read must still be theirs. One that moved is read again, within the
    limit: jxl-photo makes a hard link beside a file with `%` in its name, which moves it."""
    by_folder = collections.defaultdict(list)
    for status in statuses:
        key = _own_rel(status.planned).casefold()
        if key in catalog.recorded and key in times:
            by_folder[os.path.dirname(status.planned.src)].append((key, status.planned))
    notes, used = {}, 0
    for folder, these in by_folder.items():
        listed = _folder_times(folder)
        for key, planned in these:
            sha256, size, mtime_ns = catalog.recorded[key]
            there = listed.get(os.path.basename(planned.src))
            if there is None or there[0] != size or _db_ns(there[1]) != _db_ns(mtime_ns):
                continue
            if there[2] != times[key]:
                if not may_read or limit_gb > 0 and used and used + size > limit_gb * 1e9:
                    continue
                used += size
                try:
                    now = _replace_fields(planned, size=there[0], mtime_ns=there[1])
                    if _source_now(now)[0] != sha256:
                        continue
                except OSError:
                    continue
                log.log(f"TOUCHED {_own_rel(planned)} while it was backed up: the same bytes, noted")
            notes[key] = there[2], sha256, sha256
    return notes


def _touched_sentence(found, compared, limit_gb):
    """One sentence when one event touched most files: 400,000 to read are no 400,000 edits."""
    if len(found.waiting) < _TOUCHED_MIN or len(found.waiting) * 2 < compared:
        return None
    times = sorted(now for _planned, now in found.waiting)
    middle = times[len(times) // 2]
    near = [now for now in times if abs(now - middle) <= 12 * 3600 * 10 ** 7]
    if len(near) * 10 < len(times) * 8:
        return None
    nbytes = sum(planned.size for planned, _now in found.waiting)
    when = datetime.fromtimestamp((near[0] - _FILETIME_1970) / 1e7)
    hours = ""
    if found.read_bytes >= 1e8 and found.seconds > 0:
        hours = f" takes about {max(1, round(nbytes / (found.read_bytes / found.seconds) / 3600))} hours"
    runs = "" if limit_gb <= 0 else (f" {limit_gb:g} GB per run ("
                                     f"{_num(math.ceil(nbytes / (limit_gb * 1e9)))} runs), or once with "
                                     f"--check-gb 0")
    return (f"Something touched most files on {when:%Y-%m-%d} around {when:%H:%M} (rights or attributes, "
            f"not the photos; or another program copied them there). Reading them ({_gb(nbytes)})"
            f"{hours or ' takes a while'}:{runs or ' the next run'}.")


def _settle_copies(statuses, groups, rows_by_key, dest, log, limit_gb, dry_run):
    """The plain copies of files kept as JXL (JP-25, --no-convert, a line that was plain) whose
    date in the backup is not their row's (`copy_recheck`; a cloned disk): settled by their
    bytes, as any plain copy (v0.14.1, after the check of round PB-3a: they counted as new
    files, and a changed source replaced them without a question). Read within the same
    limit; a dry run only counts them. Sound: the date goes back (`copy_dated`) and the file
    is judged as if it had never moved."""
    result, used = list(statuses), 0
    for index, status in enumerate(statuses):
        if not status.copy_recheck:
            continue
        planned, rel = status.planned, status.copy_recheck
        row = rows_by_key[rel.casefold()]
        same = _same_as_row(planned, row.size, row.mtime_ns)
        size = row.size * (1 if row.sha256 else 2)
        if dry_run or limit_gb > 0 and used and used + size > limit_gb * 1e9:
            if same:
                log.log(f"NOT READ YET {rel}: its date in the backup is not the catalog's; left as "
                        f"it is")
                result[index] = _replace_fields(
                    status, status=ST_CHANGED, copy_recheck=None, broken=None, unread=True,
                    held="another date in the backup, not read yet")
            else:                       # the old copy is kept, whatever it holds
                result[index] = _replace_fields(status, status=ST_CHANGED, copy_recheck=None,
                                                broken=None)
            continue
        used += size
        path = os.path.join(dest, rel)
        try:
            info = os.stat(_io(path), follow_symlinks=False)
            digest = _sha256_file(path)
            source = None if row.sha256 else _source_now(planned)
        except OSError as exc:
            why = f"its date is not the catalog's, and it cannot be read ({exc})"
            result[index] = _replace_fields(status, status=ST_CHANGED, copy_recheck=None, broken=None,
                                            held=why, unasked=why)
            continue
        sound = digest == (row.sha256 or source[0])
        settled = _convert_status(planned, status.dst, dest, None, groups, rows_by_key,
                                  "sound" if sound else
                                  f"{rel} does not hold the bytes the catalog recorded")
        if sound:
            settled = _replace_fields(settled, copy_dated=(
                rel, (info.st_size, info.st_mtime_ns), planned.mtime_ns if same else row.mtime_ns,
                source))
        result[index] = settled
    return result


def _copy_there(status, dest):
    """(size, date) of the plain copy of a file kept as JXL, with the date it gets back."""
    there = _listed_or_stat(os.path.join(dest, status.replaces), None)
    return (there[0], status.copy_dated[2]) if there and status.copy_dated else there


def _damaged_but_smaller(status, groups, rows_by_key, log):
    """A copy that is damaged in the backup is copied again without a question -- not from a
    source that changed since and is now empty or far smaller: the damaged copy may be the
    best there is. It waits for an answer like any changed photo (v0.14.1)."""
    planned = status.planned
    key = _own_rel(planned).casefold()
    group = groups.get(key) if planned.convert and not status.by_copy else None
    row = rows_by_key.get(key)
    recorded = ((group[0].source_size, group[0].source_mtime_ns) if group
                else (row.size, row.mtime_ns) if row is not None else None)
    if (recorded is None or _same_as_row(planned, *recorded)
            or not _far_smaller(_replace_fields(status, stored=recorded))):
        return status
    log.log(f"DAMAGED IN THE BACKUP {_own_rel(planned)}: {status.broken}; its source is now far "
            f"smaller ({_size_words(planned.size)}): left as it is, it waits for an answer")
    return _replace_fields(status, broken=None, both_bad=status.broken)


def _source_now(planned):
    """(SHA-256, size, mtime_ns) of a source, read now: the planned file, unchanged while it was
    read, else an OSError."""
    before = os.stat(_io(planned.src), follow_symlinks=False)
    digest = _sha256_file(planned.src)
    after = os.stat(_io(planned.src), follow_symlinks=False)
    seen = (before.st_size, before.st_mtime_ns)
    if seen != (after.st_size, after.st_mtime_ns) or seen != (planned.size, planned.mtime_ns):
        raise OSError(errno.EBUSY, "the source changed while it was read", planned.src)
    return digest, before.st_size, before.st_mtime_ns


def _put_dates_back(statuses, args, dest, catalog, log):
    """The write phase of `dated` (v0.14.1): a plain copy whose bytes were read and are the
    recorded ones -- so it is ours, read-only or not -- gets its date back, when its size and
    date are still the ones it had then. One that this run replaces is left alone. A row
    without a SHA-256 gets the one both files were read with."""
    done = failed = 0
    for status in statuses:
        planned, path = status.planned, status.dst
        if status.copy_dated is not None:       # also of one that its JXL replaces in this run
            rel, seen, wanted, source = status.copy_dated
            planned, path = _replace_fields(planned, rel=rel, convert=None), os.path.join(dest, rel)
        elif status.dated is None or _will_copy(status, args):
            continue
        else:
            seen, wanted, source = status.dated     # (size, date), the date, None or _source_now's
        rel = planned.rel
        try:
            info = os.stat(_io(path), follow_symlinks=False)
            if (info.st_size, info.st_mtime_ns) != seen:
                raise OSError(errno.EBUSY, "it changed since it was read", path)
            if source:
                catalog.upsert(planned, *source)
            _set_file_date(path, info.st_atime_ns, wanted)
            done += 1
            log.log(f"DATE PUT BACK {rel}: its bytes are the recorded ones")
        except OSError as exc:
            failed += 1
            log.log(f"DATE NOT PUT BACK {rel}: {exc}")
    if done or failed:
        catalog.commit()
        log.out(f"Dates put back in the backup: {_num(done)} files (their bytes were read)"
                + (f"; {_num(failed)} could not be (DATE NOT PUT BACK in the log)" if failed
                   else ""))


# ---- Changed photos: what is said, what is asked (v0.14.1) -------------------------------
_CHANGED_SHOWN = 5              # names in the question itself, when they are more than ...
_CHANGED_SHOWN_ALL = 20         # ... this many; else all of them, and Enter may mean yes
_CHANGED_FOLDERS = 8            # lines of the counts by folder
_CHANGED_SILENT = "Until v0.14.1 changed photos waited in silence: some of these may be old."
_CHANGED_LISTED = 50            # ... after `list`; all of them are in _changed.csv
_CHANGED_REPORT = "photo-backup changed photos"     # the "tool" of --changed-report's file


@dataclass
class _Changed:
    """What a run knows about the photos that changed on the source."""
    photos: list                # their statuses (_changed_photos)
    compared: int               # the files that could have changed: not new, no sidecar
    odd: bool = False           # far too many (CHANGED_ODD_MIN, CHANGED_ODD_PERCENT)
    same_size: int = 0
    shift: str = ""             # nine in ten differ by the same time: "9 h 0 min later"
    csv: str = None
    small: list = field(default_factory=list)   # those that are now empty or far smaller
    quiet: list = field(default_factory=list)   # those that have other bytes and no new date
    older: list = field(default_factory=list)   # those whose source is OLDER than the backup's version
    silent: bool = False        # the catalog was last written by a version that said nothing of them

    @property
    def count(self):
        return len(self.photos)

    @property
    def nbytes(self):
        return sum(status.planned.size for status in self.photos)

    def noun(self, count=None):
        """`photos`, or `files` when some of them are sidecars (--no-auto-update)."""
        word = "file" if any(os.path.splitext(status.planned.rel)[1].casefold()
                             in AUTO_UPDATE_EXTENSIONS for status in self.photos) else "photo"
        return word if (self.count if count is None else count) == 1 else word + "s"


def _own_rel(planned):
    """The file's own name in the backup: without the .jxl of one kept as JXL."""
    return planned.rel[:-len(".jxl")] if planned.convert else planned.rel


def _size_words(size):
    if size == 0:
        return "EMPTY"
    if size < 1_000_000:
        return f"{_num(size)} bytes"
    return f"{size / 1e6:,.1f} MB" if size < 1e9 else _gb(size)


def _mark_changed(statuses, groups, rows_by_key, args):
    """The statuses with what is known of the backup's version of each changed photo
    (`stored`, `unrecorded`): from its row, its JXL group's source, else the file."""
    result = list(statuses)
    marked = {id(status) for status in _changed_photos(statuses, args)}
    for index, status in enumerate(statuses):
        if id(status) not in marked:
            continue
        key = _own_rel(status.planned).casefold()
        group = groups.get(key) if status.planned.convert else None
        row = rows_by_key.get(key)
        made = max((str(rows_by_key[item.key].copied_at or "") for item in group or ()
                    if item.key in rows_by_key), default="")
        if group and not (status.by_copy or row is not None and str(row.copied_at or "") > made):
            stored = group[0].source_size, group[0].source_mtime_ns
        elif row is not None:           # the newest of the two versions, when there are two
            stored = row.size, row.mtime_ns
        else:
            stored = _listed_or_stat(status.dst[:-len(".jxl")] if status.planned.convert
                                     else status.dst, None)
        result[index] = _replace_fields(status, stored=stored,
                                        unrecorded=not group and row is None)
    return result


def _changed_facts(statuses, args):
    photos = _changed_photos(statuses, args)
    if not photos:                      # nearly every run: no name is split for nothing
        return _Changed(photos, 0)
    compared = sum(1 for status in statuses if status.status != ST_NEW and os.path.splitext(
        status.planned.rel)[1].casefold() not in AUTO_UPDATE_EXTENSIONS)
    facts = _Changed(photos, compared)
    facts.odd = (len(photos) > CHANGED_ODD_MIN
                 and (len(photos) * 100 > CHANGED_ODD_PERCENT * max(compared, 1)
                      or len(photos) > CHANGED_ODD_MANY))
    facts.small = [status for status in photos if _far_smaller(status)]
    facts.quiet = [status for status in photos if status.quiet]
    facts.older = [status for status in photos if status.stored and not _far_smaller(status)
                   and status.stored[1] - _db_ns(status.planned.mtime_ns)
                   > int(MTIME_TOLERANCE_S * 1_000_000_000)]
    facts.same_size = sum(1 for status in photos if not status.differs
                          and status.stored and status.stored[0] == status.planned.size)
    minutes = collections.Counter(
        round((status.planned.mtime_ns - status.stored[1]) / 60e9)
        for status in photos if status.stored and not status.quiet)
    if minutes:
        shift, times = minutes.most_common(1)[0]
        if shift and times * 10 >= 9 * len(photos):
            hours, rest = divmod(abs(shift), 60)
            facts.shift = f"{_num(hours)} h {rest} min {'later' if shift > 0 else 'earlier'}"
    return facts


def _changed_dates(status):
    """"now 2026-12-20, in the backup 2026-12-04"; with the time when it is the same day, and
    the size when it is the same minute."""
    planned, stored = status.planned, status.stored
    now = _csv_date(planned.mtime_ns)
    if _far_smaller(status):
        return (f"now {_size_words(planned.size)}, in the backup {_size_words(stored[0])}"
                + (", DAMAGED there" if status.both_bad else ""))
    if status.quiet:
        return f"{now[:10]}, the same date and size, other bytes"
    if stored is None:
        return f"now {now[:10]}, in the backup: not known"
    then = _csv_date(stored[1])
    if now[:10] != then[:10]:
        return f"now {now[:10]}, in the backup {then[:10]}"
    if now[:16] != then[:16]:
        return f"now {now[:16]}, in the backup {then[:16]}"
    return f"now {_num(planned.size)} bytes, in the backup {_num(stored[0])}"


def _changed_names_lines(photos, most):
    lines = [f"    {_own_rel(status.planned):<48} {_changed_dates(status)}"
             for status in photos[:most]]
    if len(photos) > most:
        lines.append(f"    ... and {_num(len(photos) - most)} more")
    return lines


def _changed_folder_lines(photos):
    """How many in which folder, and of which kinds, most first: the three RAW of an old shoot
    are seen beside the 280 JXL of yesterday's. An export counts for the folder it is in."""
    folders = collections.defaultdict(collections.Counter)
    for status in photos:
        rel = _own_rel(status.planned)
        parts = os.path.dirname(rel).split("\\")
        cut = next((index for index, part in enumerate(parts)
                    if EXPORT_NAME_CONTAINS.casefold() in part.casefold()), len(parts))
        folders["\\".join(parts[:cut])][os.path.splitext(rel)[1] or "(no extension)"] += 1
    ordered = sorted(folders.items(), key=lambda item: (-sum(item[1].values()), item[0].casefold()))
    lines = []
    for folder, kinds in ordered[:_CHANGED_FOLDERS]:
        names = ", ".join(f"{ext} {_num(count)}" if len(kinds) > 1 else ext
                          for ext, count in kinds.most_common(4)) + (", ..." if len(kinds) > 4 else "")
        lines.append(f"  {_num(sum(kinds.values())):>9}  {folder or '(the root)'}  ({names})")
    rest = ordered[_CHANGED_FOLDERS:]
    if rest:
        lines.append(f"  {_num(sum(sum(kinds.values()) for _folder, kinds in rest)):>9}  in "
                     f"{_num(len(rest))} more folder{'' if len(rest) == 1 else 's'}")
    return lines


def _changed_alike(facts):
    """What nearly all of them have in common, in one sentence, or ''."""
    if facts.count < 2:
        return ""
    who = "All" if facts.same_size == facts.count else f"{_num(facts.same_size)}"
    said = []
    if facts.same_size * 10 >= 9 * facts.count:
        said.append(f"{who} have the same size: perhaps only their date is new.")
    if facts.shift:
        said.append(f"Nearly all are {facts.shift}.")
    return " ".join(said)


def _smaller_lines(facts, who=""):
    """The files that are now empty or far smaller, each with both sizes: a yes covers the ones
    that are on the screen."""
    if not facts.small:
        return []
    empty = sum(1 for status in facts.small if status.planned.size == 0)
    count, one = len(facts.small), len(facts.small) == 1
    what = ("EMPTY" if empty == count else "less than half of what the backup holds" if not empty
            else f"less than half of what the backup holds ({_num(empty)} of them EMPTY)")
    who = who or ("It" if facts.count == 1 else f"{_num(count)} of them")
    return ([f"!! {who} {'is' if one else 'are'} now {what}. The backup's "
             f"{'copy' if one else 'copies'} may be the good one{'' if one else 's'}:"]
            + _changed_names_lines(facts.small, _CHANGED_SHOWN_ALL))


def _undated_lines(facts, who=""):
    """The photos that changed without a new date, a group of its own: he knows his ExifTool
    day, and damage looks the same."""
    if not facts.quiet:
        return []
    count = len(facts.quiet)
    who = who or ("It" if facts.count == 1 else f"{_num(count)} of them")
    return ([f"!! {who} changed WITHOUT A NEW DATE: the same date and size, other bytes. An edit that "
             f"keeps the date does that (ExifTool -P), and damage does too:"]
            + _changed_names_lines(facts.quiet, _CHANGED_SHOWN_ALL))


def _older_lines(facts):
    """A source that was put back from an old copy, or the older of two disks that take turns."""
    if not facts.older:
        return []
    count, one = len(facts.older), len(facts.older) == 1
    who = "It" if facts.count == 1 else f"{_num(count)} of them"
    return ([f"!! {who} {'is' if one else 'are'} OLDER on the source than in the backup, which then holds "
             f"the NEWER version{'' if one else 's'}. Is it the right disk?"]
            + _changed_names_lines(facts.older, _CHANGED_SHOWN if facts.count > _CHANGED_SHOWN_ALL
                                   else _CHANGED_SHOWN_ALL))


def _smaller_shown(facts):
    """--allow-smaller words for the far smaller files the question showed."""
    return [f"{_own_rel(status.planned)}*{status.planned.size}"
            for status in facts.small[:_CHANGED_SHOWN_ALL]]


def _changed_lines(facts, days, room=""):
    """The text above the question. `days`: VERSIONS_KEEP_DAYS of this run; `room`: a
    sentence when a yes needs more space than there is."""
    count, one = _num(facts.count), facts.count == 1
    size = _gb(facts.nbytes)
    if facts.odd:
        percent = facts.count * 100 // max(facts.compared, 1)
        lines = [f"!! {count} of {_num(facts.compared)} {facts.noun(facts.compared)} changed ({percent} %). "
                 f"That is not a normal day."]
        if facts.silent:
            lines.append(f"   {_CHANGED_SILENT}")
        lines += _changed_folder_lines(facts.photos)
        alike = _changed_alike(facts)
        if alike:
            lines.append("   " + alike)
        lines += ["   Usual causes: you exported or re-encoded them again; the photos were copied or "
                  "restored to another",
                  "   disk; a clock or a time zone changed; a program touched every date. If you do "
                  "not know which, look at",
                  "   a few of them first. Saying no loses nothing."]
        lines += _smaller_lines(facts) + _undated_lines(facts) + _older_lines(facts)
        if days == 0:
            lines.append("   Their old versions would be DELETED (VERSIONS_KEEP_DAYS = 0).")
        return lines + ([f"   {room}"] if room else [])
    lines = [f"{count} {facts.noun()} changed on the source since {'it was' if one else 'they were'} "
             f"backed up ({size}).",
             f"The backup still holds {'its' if one else 'their'} "
             f"{'OTHER' if facts.older else 'OLD'} version:"]
    if facts.silent:
        lines.insert(1, _CHANGED_SILENT)
    folders = _changed_folder_lines(facts.photos)
    if len(folders) > 1 or facts.count > _CHANGED_SHOWN_ALL:
        lines += folders
    alike = _changed_alike(facts)
    if alike:
        lines.append(alike)
    lines += _smaller_lines(facts) + _undated_lines(facts) + _older_lines(facts)
    far = {id(status) for status in facts.small + facts.quiet + facts.older}
    others = [status for status in facts.photos if id(status) not in far]
    if others:
        lines += _changed_names_lines(others, _CHANGED_SHOWN_ALL if facts.count
                                      <= _CHANGED_SHOWN_ALL else _CHANGED_SHOWN)
    copied = "it is copied, and the old version" if one else "they are copied, and the old versions"
    if days == 0:
        lines.append(f"Yes: {copied} {'is' if one else 'are'} DELETED (VERSIONS_KEEP_DAYS = 0); "
                     f"you type {'its' if one else 'their'} number.")
    else:
        kept = ("until the disk is short of space" if days is None
                else f"for {_num(days)} day{'' if days == 1 else 's'}")
        lines.append(f"Yes: {copied} go{'es' if one else ''} to versions\\, kept {kept}.")
    lines.append(f"No:  the backup keeps the old version{'' if one else 's'}, and asks again next "
                 f"time.")
    return lines + ([room] if room else [])


def _guarded(facts, args):
    """The changed photos that no answer given for later covers, and that nothing on the
    command line lets through: a _Changed of these alone (far smaller, or without a new date)."""
    small = [status for status in facts.small if not _smaller_allowed(status, args)]
    quiet = [status for status in facts.quiet if not _undated_allowed(status, args)]
    return _Changed(small + quiet, facts.compared, small=small, quiet=quiet, csv=facts.csv)


def _guarded_question(facts, days):
    """The question about _guarded alone: the others have their answer already (`always`,
    --update-changed)."""
    one = facts.count == 1
    lines = _smaller_lines(facts, f"{_num(len(facts.small))} changed {facts.noun(len(facts.small))}")
    lines += _undated_lines(facts, f"{_num(len(facts.quiet))} {facts.noun(len(facts.quiet))}")
    lines.append(("Yes: " + ("it is" if one else "they are") + " copied all the same, and the "
                  + ("backup's copy" if one else "backup's copies"))
                 + (f" {'is' if one else 'are'} deleted (VERSIONS_KEEP_DAYS = 0)." if days == 0
                    else f" go{'es' if one else ''} to versions\\."))
    return lines


def _enter_means_yes(facts, days):
    """Enter replaces only what is on the screen, kept afterwards, and not suspicious."""
    return (not facts.odd and days != 0 and not facts.small and not facts.quiet and not facts.older
            and facts.count <= _CHANGED_SHOWN_ALL)


def _changed_prompt(count, nbytes, odd, enter_yes, remember=False, hidden=0):
    """The last line of the question; `remember`: the menu's, which stores always / never;
    `hidden`: how many far smaller files are not on the screen."""
    if odd:
        return (f"To replace them all ({_gb(nbytes)} are written again), type {count}. "
                f"Enter leaves them; new photos are copied")
    hint = "Y/n, Enter = yes" if enter_yes else "y/N, Enter = no"
    return (f"Replace {'it' if count == 1 else 'them'}? [{hint}; list = all names"
            + (f"; all = also the {_num(hidden)} smaller ones not shown" if hidden else "")
            + ("; always / never = remember it" if remember else "") + "]")


def _read_changed_answer(text, count, odd, enter_yes, remember=False, hidden=0):
    """What was typed: "replace", "all" (with `hidden`: the far smaller files that were not
    shown too), "keep", "list", (with `remember`) "always" / "never", or None = not
    understood. Far too many changes: only their number replaces them."""
    text = text.strip().casefold()
    if text in ("l", "list"):
        return "list"
    if odd:
        if re.sub(r"[\s.,]", "", text) == str(count):
            return "replace"
        return "keep" if text in ("", "n", "no", "nao", "não") else None
    if hidden and text == "all":
        return "all"
    if not text:
        return "replace" if enter_yes else "keep"
    if text in ("y", "yes", "s", "sim"):
        return "replace"
    if text in ("n", "no", "nao", "não"):
        return "keep"
    return text if remember and text in ("always", "never") else None


def _ask_changed(facts, args, log, only_guarded=False):
    """The question about the changed photos, on the console: ("replace" | "keep", the
    --allow-smaller words and the --allow-undated words that go with it), or None = no answer
    at all (a closed console, Ctrl+C): the run stops, nothing changed. `only_guarded`: `facts`
    are the _guarded ones."""
    days = getattr(args, "versions_keep_days", None)
    odd = facts.odd and not only_guarded
    enter_yes = not only_guarded and _enter_means_yes(facts, days)
    photos = facts.photos
    count, hidden = len(photos), max(0, len(facts.small) - _CHANGED_SHOWN_ALL)
    log.out("")
    for line in (_guarded_question if only_guarded else _changed_lines)(facts, days):
        log.out(line)
    while True:
        try:
            typed = input(_changed_prompt(count, sum(status.planned.size for status in photos), odd,
                                          enter_yes, hidden=hidden) + ": ")
        except (EOFError, KeyboardInterrupt) as exc:
            print("Aborted.")
            log.log("Aborted (no answer)" if isinstance(exc, EOFError) else "Aborted (interrupted)")
            return None
        answer = _read_changed_answer(typed, count, odd, enter_yes, hidden=hidden)
        if answer == "list":
            for line in _changed_names_lines(photos, _CHANGED_LISTED):
                print(line)
            print(f"All of them: {facts.csv}")
        elif answer is None:
            print(f"  Type {count} to replace them, or press Enter to leave them." if odd
                  else "  Answer y or n (or list).")
        else:
            log.log(f"CHANGED PHOTOS: the answer is {answer} ({count})")
            if answer == "keep":
                return "keep", ["none"], ["none"]
            return ("replace", ["all"] if answer == "all" or odd else _smaller_shown(facts), ["all"])


def _write_changed_csv(facts, args, log):
    facts.csv = log.csv(
        "_changed.csv", ["what", "rel", "size_now", "date_now", "size_backup", "date_backup",
                         "recorded", "src", "how"],
        [("replaced" if _will_copy(status, args) else "waits", _own_rel(status.planned),
          status.planned.size, _csv_date(status.planned.mtime_ns),
          status.stored[0] if status.stored else "",
          _csv_date(status.stored[1]) if status.stored else "",
          "no" if status.unrecorded else "yes", status.planned.src,
          "without a new date" if status.quiet else "")
         for status in facts.photos])


def _write_changed_report(path, log, **values):
    """--changed-report: what this run knows about the changed photos, as JSON, for the menu.
    Only into a new or an empty file, or over a report of ours: never over another file."""
    try:
        with contextlib.suppress(FileNotFoundError):
            if os.path.getsize(_io(path)):
                with open(_io(path), encoding="utf-8") as handle:
                    if json.load(handle).get("tool") != _CHANGED_REPORT:
                        raise ValueError("another program's file")
        with open(_io(path), "w", encoding="utf-8") as handle:
            json.dump({"tool": _CHANGED_REPORT, "version": __version__, **values}, handle)
    except (OSError, ValueError, AttributeError) as exc:
        log.log(f"WARNING --changed-report {path} was not written: {exc}")


def _changed_after(waiting, facts, args):
    """The line a run ends with when changed photos keep their old version, or None."""
    if not waiting:
        return None
    count, answer = _num(len(waiting)), getattr(args, "changed", None)
    one = len(waiting) == 1
    if answer == _CHANGED_ODD:
        total = max(facts.compared, len(waiting))
        return (f"MORE THAN USUAL: {count} of {_num(total)} {facts.noun(total)} "
                f"changed. None was replaced; the new ones were copied. If you exported or re-encoded "
                f"them again, run it from the menu and type their number. If not, look at them first.")
    undecided = _undecided(waiting, args)
    if not undecided:
        return (f"{count} changed {facts.noun(len(waiting))} keep{'s' if one else ''} "
                f"{'its' if one else 'their'} old version in the backup, as you chose.")
    count, one = _num(len(undecided)), len(undecided) == 1
    waiting = undecided
    far = [status for status in waiting if _far_smaller(status)]
    quiet = [status for status in waiting if status.quiet]
    answered = args.update_changed or answer in ("replace", "always")
    if len(quiet) == len(waiting) and answered:
        shown = "; ".join(_own_rel(status.planned) for status in quiet[:3])
        return (f"NOT REPLACED: {count} {facts.noun(len(waiting))} changed WITHOUT A NEW DATE (the same "
                f"date and size, other bytes: an edit that keeps the date, or damage), so the backup keeps "
                f"{'its copy' if one else 'its copies'}: {shown}"
                + (f"; and {_num(len(quiet) - 3)} more" if len(quiet) > 3 else "")
                + ". If that was you, run it from the menu, or with --changed replace.")
    if len(far) == len(waiting) and answered:
        shown = "; ".join(f"{_own_rel(status.planned)} ({_changed_dates(status)})" for status in far[:3])
        return (f"NOT REPLACED: {count} changed {facts.noun(len(waiting))} {'is' if one else 'are'} now "
                f"EMPTY or less than half of what the backup holds, so the backup keeps "
                f"{'its copy' if one else 'its copies'}: {shown}"
                + (f"; and {_num(len(far) - 3)} more" if len(far) > 3 else "")
                + f". If {'it is' if one else 'they are'} right, run it from the menu, or with "
                  f"--allow-smaller all.")
    return (f"NOT UP TO DATE: {count} changed {facts.noun(len(waiting))} "
            f"{'was' if one else 'were'} NOT copied: the backup holds {'its' if one else 'their'} "
            f"OLD version. Run it from the menu, or with --changed replace."
            + (f" {_num(len(far))} of them {'is' if len(far) == 1 else 'are'} now EMPTY or less than "
               f"half of what the backup holds (--allow-smaller)." if far else "")
            + (f" {_num(len(quiet))} of them changed without a new date." if quiet else ""))


def _undecided(waiting, args):
    """Those of `waiting` that nobody said no to: they are exit 1."""
    if getattr(args, "changed", None) == "keep":
        return []
    declined = {name: "none" in [str(word).casefold() for word in getattr(args, name, None) or ()]
                for name in ("allow_smaller", "allow_undated")}
    return [status for status in waiting
            if not (declined["allow_smaller"] and _far_smaller(status)
                    or declined["allow_undated"] and status.quiet)]


def _without_conversion(statuses, dest):
    """--no-convert (v0.14.0-rc5: a trip with a slow computer): nothing is
    converted, and nothing already kept as JXL is undone. A JXL group that is
    whole and made from this very file stays, even when the profile's settings
    changed since (UP_TO_DATE); a TIFF or JPEG whose copy in the backup is
    current, and that has no JXL, stays as that copy (UP_TO_DATE, and nothing
    retires it; `as_is_current`: its row may be missing, rc14); anything else --
    new, changed, a JXL group not whole -- stays
    NEW or CHANGED and _convert_all copies it as it is (_copy_as_is: an
    outdated JXL group goes to versions only after the new copy is there). A
    later run without --no-convert converts what this one copied."""
    tolerance = int(MTIME_TOLERANCE_S * 1_000_000_000)
    result = []
    for status in statuses:
        planned = status.planned
        if status.held:                 # left as it is in this run (not read, not asked)
            pass
        elif planned.convert and status.status == ST_CHANGED and status.settings_only:
            status = _replace_fields(status, status=ST_UP_TO_DATE, old_outputs=())
        elif planned.convert and status.status == ST_NEW and status.replaces:
            there = _copy_there(status, dest)
            if (there is not None and there[0] == planned.size
                    and abs(there[1] - planned.mtime_ns) <= tolerance):
                status = _replace_fields(status, status=ST_UP_TO_DATE, replaces=None,
                                         as_is_current=True)
        result.append(status)
    return result


def _not_converted_again(statuses, dest, rows, tool, retry=False):
    """A TIFF or JPEG that jxl-photo could not convert in CONVERT_GIVE_UP_AFTER
    runs in a row, and whose copy as it is in the backup is current, stays that
    copy: UP_TO_DATE and `given_up`, not tried again (v0.14.0-rc6: 19 old JPEGs
    cjxl cannot read made every run end with exit 1). Only for the very file
    (size and date), jxl-photo (`tool`) and settings that failed; `retry`
    (--retry-conversions), CONVERT_GIVE_UP_AFTER = 0 or an unknown jxl-photo
    (`tool` None) try every one again.

    rc11 (JP-25): a row of a TIFF kept as it is because its JXL would leave
    part of it out (`_kept_as_tiff_row`) is given up at once, whatever
    CONVERT_GIVE_UP_AFTER says (`kept_as_tiff`): the same file, jxl-photo
    and settings would give the same JXL. Another size or date, another
    jxl-photo, another profile or --retry-conversions try it again.

    rc13 (JP-26): so is a row of a file jxl-photo leaves out on purpose
    (`_left_out_row`, `left_out_by_jxlphoto`), by the same rules."""
    if retry or not rows or not tool:
        return statuses
    tolerance = int(MTIME_TOLERANCE_S * 1_000_000_000)
    result = []
    for status in statuses:
        planned = status.planned
        if planned.convert and status.status == ST_NEW and status.replaces:
            row = rows.get(status.replaces.casefold())
            kept = row is not None and _kept_as_tiff_row(row)
            left = row is not None and _left_out_row(row)
            if (row is None
                    or (not kept and not left and (CONVERT_GIVE_UP_AFTER <= 0
                                                   or row.failures < CONVERT_GIVE_UP_AFTER))
                    or row.tool != tool
                    or row.settings != _profile_settings(planned.convert)
                    or row.size != planned.size
                    or abs(row.mtime_ns - _db_ns(planned.mtime_ns)) > tolerance):
                result.append(status)       # the disk is asked only about a match (review N1)
                continue
            there = _copy_there(status, dest)
            if (there is not None and there[0] == planned.size
                    and abs(there[1] - planned.mtime_ns) <= tolerance):
                status = _replace_fields(status, status=ST_UP_TO_DATE, replaces=None,
                                         given_up=True, kept_as_tiff=kept,
                                         left_out_by_jxlphoto=left)
        result.append(status)
    return result


def _forget_gone_not_converted(not_converted, statuses, rows_by_key, catalog, log):
    """rc9 (N7 of the rc6 review): a `not_converted` row of a file this run
    does not plan (neither as itself nor as its JXL) whose source is proven gone
    -- its copy's files row names the source, and _source_state says missing
    (never on unreadable, never without that row) -- is deleted. Only a real
    run without errors in its plan calls this. Returns how many."""
    planned = {status.planned.rel.casefold() for status in statuses}
    forgotten = 0
    for key, row in not_converted.items():
        if key in planned or key + ".jxl" in planned:
            continue
        copy_row = rows_by_key.get(key)
        if copy_row is None or not copy_row.source_path:
            continue                    # no source known: no proof that it is gone
        if _source_state(copy_row.source_path) != SOURCE_MISSING:
            continue
        catalog.forget_not_converted(key)
        forgotten += 1
        log.log(f"NOT CONVERTED FORGOTTEN {row.rel}: its source is gone "
                f"({copy_row.source_path})")
    if forgotten:
        catalog.commit()
    return forgotten


def _undo_groups(statuses, groups, rows, log=None, planned_keys=None):
    """The manifest is the state the backup goes to (v0.14.0, 261126): a plain
    file planned for a TIFF or JPEG whose JXL group is in the catalog (`Jpeg` /
    `Tiff` say copy now) carries the rels of that group in `undoes`; the group
    leaves once the plain copy is in place (`_retire_undone`), never before.
    The group's keys are planned too: never orphans, whatever happens to the
    copy. `groups` = _converted_groups(converted), `rows` = {key: _Row}. A rel
    that is itself another planned file (a real file named like the JXL) is
    never retired.

    Only a group of the very bytes the plain copy holds leaves as the file's
    JXL (review 261126, S2). A group of ANOTHER version of the file is the old
    copy of a changed file (final review 261126, SF1): it leaves as an old
    version, only with --update-changed (_retire_undone). What is known here:
    the catalog has no SHA-256 of the group's source (no proof: `UNDO
    SKIPPED`, the group stays); the group's source has another size than the
    file, or an UP_TO_DATE copy's row (our copy of the source) has another
    SHA-256 (`undo_older`). The rest is proven after the copy. A group that
    stays keeps its keys planned. `planned_keys` (a resume): the rels of every
    planned file, casefolded, not only of `statuses`."""
    groups = groups or {}
    planned_keys = (planned_keys if planned_keys is not None
                    else {status.planned.rel.casefold() for status in statuses})
    result = []
    for status in statuses:
        planned = status.planned
        group = None if planned.convert else groups.get(planned.rel.casefold())
        if group and status.status in (ST_NEW, ST_CHANGED, ST_UP_TO_DATE):
            undoes = tuple(rows[item.key].rel for item in group
                           if item.key in rows and item.key not in planned_keys)
            why = None
            older = False
            if undoes:
                source_sha256 = group[0].source_sha256
                row = rows.get(planned.rel.casefold())
                if not source_sha256:
                    why = "the catalog has no SHA-256 of the file its JXL was made from"
                elif group[0].source_size != planned.size:
                    older = True        # another version of the file: an old copy (SF1)
                elif (status.status == ST_UP_TO_DATE and row is not None and row.sha256
                        and row.sha256 != source_sha256):
                    older = True
            if why is not None:
                if log is not None:
                    log.log(f"UNDO SKIPPED {planned.rel}: {why}; its JXL stays")
                undoes = ()
            if older and undoes:        # what that JXL is of, for _far_smaller
                status = _replace_fields(status, stored=(group[0].source_size,
                                                         group[0].source_mtime_ns))
            status = _replace_fields(status, undoes=undoes, undo_older=older, extra_keys=(
                status.extra_keys + tuple(item.key for item in group)))
        result.append(status)
    return result


def _undo_proof(status, copied, catalog):
    """(the SHA-256 the plain copy in the backup holds, why not known): the
    hash of the bytes this run copied (`copied`), else the one --adopt-by-hash
    read, else the copy's row, else the backup file read now. Never the source."""
    key = status.planned.rel.casefold()
    if copied.get(key):
        return copied[key], None
    if status.adopt_sha256:
        return status.adopt_sha256, None
    known = catalog.file_sha256(key)
    if known:
        return known, None
    try:
        return _sha256_file(status.dst), None
    except OSError as exc:
        return None, f"the copy in the backup cannot be read ({exc})"


def _originals_prefix():
    """The start of a stored_rel kept in the normal backup's originals\\ (never
    a mirror's trash folder), casefolded."""
    return (os.path.join(CATALOG_FOLDER, ORIGINALS_FOLDER) + os.sep).casefold()


def _kept_original_proof(path, size, mtime_ns, sha256, wanted, planned, read=True, dest=None,
                         stored_rel=None):
    """(the SHA-256 the kept original holds, why not) -- proof that the TIFF copy
    kept at `path` (its `originals` row: size, mtime_ns, sha256) IS the source
    as it is now (rc9, round 2 of keep-days): a plain file of the source's
    size, with the source's date (within MTIME_TOLERANCE_S: a rename keeps
    it), and the SHA-256 the JXL group was made from (`wanted`) -- the row's,
    else the file read here (`read`; False = not read: no proof). With `dest`
    and `stored_rel` (`path` = dest + stored_rel; the review of rc9, M1): no
    folder from the backup's root to it is a link, a junction or another
    reparse point (_dest_link), and its real path is the backup's real path +
    stored_rel -- a junction planted in originals\\ that leads into a source
    would make the SOURCE file "the kept file", and its rename would move it."""
    tolerance = int(MTIME_TOLERANCE_S * 1_000_000_000)
    if size != planned.size:
        return None, f"its size is {size}, the source's {planned.size}"
    if sha256 is not None and sha256 != wanted:
        return None, "its SHA-256 is not the one its JXL was made from"
    if dest is not None and stored_rel is not None:
        link = _dest_link(dest, os.path.dirname(stored_rel), {})
        if link is not None:
            return None, (f"it is not a plain file in the backup (a link or junction on the way "
                           f"to it: {link})")
        expected = os.path.join(_real(dest), stored_rel)
        real = _real(path)
        if os.path.normcase(real) != os.path.normcase(expected):
            return None, f"it is not a plain file in the backup (it leads to {real})"
    try:
        info = os.stat(_io(path), follow_symlinks=False)
    except OSError as exc:
        return None, f"it cannot be read ({exc.strerror or exc})"
    if not stat_module.S_ISREG(info.st_mode) or _is_reparse(path):
        return None, "it is not a plain file"
    if info.st_size != size:
        return None, f"it holds {info.st_size} bytes, its row {size}"
    if abs(info.st_mtime_ns - planned.mtime_ns) > tolerance:
        return None, "its date is not the source's"
    if abs(_db_ns(mtime_ns) - _db_ns(planned.mtime_ns)) > tolerance:
        return None, "its row's date is not the source's"
    if sha256 is None:
        if not read:
            return None, "its row has no SHA-256"
        try:
            sha256 = _sha256_file(path)
        except OSError as exc:
            return None, f"it cannot be read ({exc.strerror or exc})"
        if sha256 != wanted:
            return None, "its bytes are not the ones its JXL was made from"
    return sha256, None


def _put_back_planned(statuses, groups, originals, dest, log=None):
    """rc9 (round 2 of keep-days): a plain TIFF copy planned NEW because the
    manifest no longer keeps the TIFF as JXL (`undoes`, change A) comes back
    from the normal backup's originals\\ by a rename instead of a copy, when an
    `originals` row proves that its kept file IS the source as it is now: the
    source has the JXL group's size and date, and the kept file has them too
    and the group's SHA-256 (_kept_original_proof). Several: the newest. The
    status gets `from_original` (not copied; _put_back_originals renames it
    in the write phase, and copies it from the source after all when that
    fails). The mirror never comes here (it copies)."""
    if not originals:
        return statuses
    prefix = _originals_prefix()
    by_source = collections.defaultdict(list)
    for row in originals:
        stored_rel = str(row[0])
        if stored_rel.casefold().startswith(prefix):
            by_source[str(row[1]).casefold()].append(row)
    if not by_source:
        return statuses
    tolerance = int(MTIME_TOLERANCE_S * 1_000_000_000)
    result = []
    for status in statuses:
        planned = status.planned
        key = planned.rel.casefold()
        candidates = by_source.get(key)
        group = (groups or {}).get(key)
        if (candidates and group and status.undoes and not status.undo_older
                and status.status == ST_NEW and not planned.convert
                and (group[0].kind or _convert_kind(group[0].source_rel)) == "tiff"
                and group[0].source_sha256
                and group[0].source_size == planned.size
                and abs(_db_ns(group[0].source_mtime_ns) - _db_ns(planned.mtime_ns)) <= tolerance):
            why_not = []
            for stored_rel, _source_rel, size, mtime_ns, sha256, _stored_at in sorted(
                    candidates, key=lambda row: str(row[5] or ""), reverse=True):
                have, why = _kept_original_proof(os.path.join(dest, stored_rel), size, mtime_ns,
                                                 sha256, group[0].source_sha256, planned,
                                                 dest=dest, stored_rel=stored_rel)
                if why is None:
                    status = _replace_fields(status, from_original=stored_rel)
                    if log is not None:
                        log.log(f"PUT BACK PLANNED {planned.rel}: from {stored_rel} (its bytes "
                                f"and date are the source's)")
                    break
                why_not.append(f"{stored_rel}: {why}")
            else:
                if log is not None:
                    log.log(f"PUT BACK NOT POSSIBLE {planned.rel}: " + "; ".join(why_not)
                            + "; it is copied from the source")
        result.append(status)
    return result


def _clear_put_backs(statuses, dest, runs, log, why):
    """(statuses, the ones cleared): a planned put-back whose kept file lies in
    one of `runs` (_StoreRun: run folders this run deletes -- past their days,
    or chosen to make room) cannot be put back: the purge deletes it before
    the copy. It loses `from_original` and is copied from the source, counted
    as a copy in the space (review of rc9, S2)."""
    folders = [os.path.normcase(os.path.abspath(run.path)).rstrip("\\/") + os.sep
               for run in runs]
    if not folders:
        return statuses, []
    result, cleared = [], []
    for status in statuses:
        stored_rel = getattr(status, "from_original", None)
        if stored_rel:
            path = os.path.normcase(os.path.abspath(os.path.join(dest, stored_rel)))
            if any(path.startswith(folder) for folder in folders):
                status = _replace_fields(status, from_original=None)
                cleared.append(status)
                if log is not None:
                    log.log(f"PUT BACK NOT POSSIBLE {status.planned.rel}: its kept file "
                            f"{stored_rel} is in a run folder deleted in this run ({why}); it is "
                            f"copied from the source")
        result.append(status)
    return result, cleared


def _put_back_originals(statuses, dest, catalog, log, copied_keys, info):
    """rc9: the write phase of _put_back_planned, before the copy loop. Each
    status with `from_original`: its kept file is asked again (its row, size,
    date, and its SHA-256 always read) and the source too (the
    size and date planned), then RENAMED to its place in the backup's tree --
    the same volume, never a copy -- its files row written with that SHA-256,
    its `originals` row deleted, all in one commit that Ctrl+C waits for. The
    JXL group it undoes then leaves through _retire_undone (`copied_keys`
    gets the SHA-256: the proof). Any failure leaves the kept file where it is
    and the status is copied from the source in this run (`from_original`
    cleared in `statuses`, in place); log `PUT BACK FAILED`. Except a file
    that appeared at its place (seen here, or refused by the rename): it is
    never replaced -- the status is `held` for this run (not copied, its JXL
    stays), an error (`info["errors"]`, exit 1); the next run decides
    (review of rc9, S1)."""
    tolerance = int(MTIME_TOLERANCE_S * 1_000_000_000)
    appeared = "a file appeared at its place"
    for index, status in enumerate(statuses):
        stored_rel = getattr(status, "from_original", None)
        if not stored_rel:
            continue
        planned = status.planned
        key = planned.rel.casefold()
        why = None
        renamed = False
        try:
            row = catalog.original_row(stored_rel)
            wanted = catalog.converted_sha256(next(iter(
                rel.casefold() for rel in status.undoes), ""))
            if row is None:
                why = "its row in the catalog's originals table is gone"
            elif not wanted:
                why = "the catalog has no SHA-256 of the file its JXL was made from"
            else:
                _stored, _source_rel, size, mtime_ns, row_sha, _at = row
                if row_sha is not None and row_sha != wanted:
                    sha256, why = None, "its SHA-256 is not the one its JXL was made from"
                else:
                    # the kept file is always READ before the rename (as _apply_moves
                    # does): its digest, never its row's, goes to copied_keys and the
                    # files row (final review of rc9, SF-1)
                    sha256, why = _kept_original_proof(os.path.join(dest, stored_rel), size,
                                                       mtime_ns, None, wanted, planned,
                                                       dest=dest, stored_rel=stored_rel)
            if why is None:
                now = os.stat(_io(planned.src))
                if (now.st_size != planned.size
                        or abs(now.st_mtime_ns - planned.mtime_ns) > tolerance):
                    why = "the source changed since it was planned"
            if why is None and status.source_sha256 != wanted:
                # an edit that keeps size and date (v0.14.1): copied, not put back
                if status.source_sha256 or _source_now(planned)[0] != wanted:
                    why = "the source has other bytes, with the same size and date"
            if os.path.lexists(_io(status.dst)):
                why = appeared          # first, whatever else failed (final review, F7)
            if why is None:
                os.makedirs(_io(os.path.dirname(status.dst)), exist_ok=True)
                with _ctrl_c_after():       # the name and the rows go together
                    try:
                        _rename_no_clobber(os.path.join(dest, stored_rel), status.dst)
                    except FileExistsError:
                        why = appeared      # between the look and the rename
                    else:
                        renamed = True
                        catalog.upsert(planned, sha256, planned.size, planned.mtime_ns)
                        catalog.forget_original(stored_rel)
                        catalog.commit()
                if renamed:
                    copied_keys[key] = sha256
                    info["put_back"] = info.get("put_back", 0) + 1
                    info["put_back_bytes"] = info.get("put_back_bytes", 0) + planned.size
                    log.log(f"PUT BACK {planned.rel} (renamed from {stored_rel}, not copied)")
                    continue
        except OSError as exc:
            why = str(exc.strerror or exc)
        except sqlite3.Error as exc:
            if renamed:
                # the file is at its place, its rows not written: never copied over;
                # the next run adopts it by its size and date. The run stops here
                log.log(f"PUT BACK {planned.rel} (renamed from {stored_rel}), but the catalog "
                        f"could not be written ({exc})")
                raise
            why = f"the catalog could not be read ({exc})"
        if why == appeared:
            # never replaced (os.replace) by a copy from the source: left as it
            # is in this run, its kept original and its JXL with it
            log.log(f"PUT BACK FAILED {planned.rel}: {why}; it is left as it is, the next run "
                    f"decides (the kept original {stored_rel} and the JXL stay)")
            info["put_back_left"] = info.get("put_back_left", 0) + 1
            info["errors"] = info.get("errors", 0) + 1
            statuses[index] = _replace_fields(status, from_original=None, held=why)
            continue
        log.log(f"PUT BACK FAILED {planned.rel}: {why}; it is copied from the source")
        info["put_back_failed"] = info.get("put_back_failed", 0) + 1
        statuses[index] = _replace_fields(status, from_original=None)


def _retire_undone(statuses, copied_keys, dest, stamp, catalog, log, keep_old_file, info,
                   args):
    """After the copies: the JXL group of a file whose plain copy is in the
    backup (UP_TO_DATE, or recorded by this run: `copied_keys`, {key: the
    SHA-256 of the bytes copied}) leaves -- `keep_old_file` (versions\\, or the
    mirror's trash for what is ours) -- and its rows go with it, when the plain
    copy holds the bytes the group was made from: its SHA-256 is the group's
    `source_sha256` (_undo_proof; review 261126, S2). A group of ANOTHER
    version of the file (`undo_older`, or a SHA-256 of the source's bytes --
    copied by this run, adopted, or our row -- that differs) is the old copy of
    a changed file (final review 261126, SF1): with --update-changed, or when its
    photo itself is replaced in this run (_older_leaves, v0.14.1), it leaves
    as an old version (`UNDONE (older version)`), else it waits (`UNDO
    WAITS`). No proof -- no SHA-256 of the group's source, a copy that cannot
    be read, a file of another program with other bytes -- keeps the group
    (`UNDO SKIPPED`), its keys planned. A copy that failed or was not made (a
    CHANGED one without --update-changed) keeps the group. A group that cannot
    be moved stays from that file on (error, exit 1)."""
    keep_old_file = keep_old_file or _keep_old_file
    if not isinstance(copied_keys, dict):
        copied_keys = {key: None for key in copied_keys}
    info.setdefault("undo_waits", 0)
    info.setdefault("undone_older", 0)
    for status in statuses:
        if not status.undoes:
            continue
        key = status.planned.rel.casefold()
        if not (status.status == ST_UP_TO_DATE or key in copied_keys):
            continue
        wanted = next((sha for sha in (catalog.converted_sha256(rel.casefold())
                                       for rel in status.undoes) if sha), None)
        older = bool(status.undo_older)
        if not wanted:
            have, why = None, "the catalog has no SHA-256 of the file its JXL was made from"
        elif older:
            have, why = None, None
        else:
            have, why = _undo_proof(status, copied_keys, catalog)
            if why is None and have != wanted:
                # the bytes of the source (copied by this run, adopted by their
                # hash, or our row): the JXL is of another version of the file;
                # a file only read from the backup proves nothing of the source
                if copied_keys.get(key) or status.adopt_sha256 or catalog.file_sha256(key):
                    older = True
                else:
                    why = "the copy in the backup holds other bytes than its JXL was made from"
        if why is not None:
            log.log(f"UNDO SKIPPED {status.planned.rel}: {why}; its JXL stays")
            continue
        if older and not _older_leaves(status, args):
            info["undo_waits"] += 1
            log.log(f"UNDO WAITS {status.planned.rel}: the JXL is of an older version of the "
                    f"file; " + (f"the photo is now less than half of it: --update-changed with "
                                 f"--allow-smaller \"{status.planned.rel}\" sets it aside"
                                 if not _smaller_allowed(status, args) else
                                 "--update-changed sets it aside"))
            continue
        clean = True
        for rel in status.undoes:
            try:
                with _ctrl_c_after():       # the move and the row go together (N2)
                    _retire_file(dest, stamp, rel, catalog, log, keep_old_file)
            except OSError as exc:
                info["errors"] += 1
                log.log(f"ERROR retiring {rel}: {exc}")
                clean = False
                break
            info["undone"] += 1
            if older:
                info["undone_older"] += 1
                log.log(f"UNDONE (older version) {rel} (the plain copy {status.planned.rel} is "
                        f"of the file as it is now)")
            else:
                log.log(f"UNDONE {rel} (its plain copy {status.planned.rel} is in the backup)")
        if clean:
            catalog.forget_not_converted(key)
    catalog.commit()


def _reconvert_older(statuses, groups, tool, rows_by_key, log=None):
    """--reconvert-older: a TIFF kept as JXL by a jxl-photo OLDER than the one
    this run uses (`tool`, ordered by _version_key; review 261126, S1: a newer
    or the same jxl-photo is left alone) is made again. A group whose tool says
    no version counts as older (logged). It is UP_TO_DATE only by name, so it
    becomes CHANGED with `reconvert` (the owner's consent: no --update-changed)
    and its group as `old_outputs`; the old group leaves after the new one is
    in place (_place_group). When the new one cannot be made, the old group
    stays if it is still whole (_old_group_whole), else the TIFF is copied as
    it is. A JPEG is never made again (its JXL gives the same bytes back)."""
    current = _version_key(tool)
    result = []
    unknown = set()
    for status in statuses:
        planned = status.planned
        if (planned.convert and planned.convert != JPEG_CONVERT
                and status.status == ST_UP_TO_DATE):
            group = (groups or {}).get(planned.rel[:-len(".jxl")].casefold())
            if group:
                old_key = _version_key(group[0].tool)
                if old_key is None:
                    unknown.add(str(group[0].tool))
                if old_key is None or (current is not None and old_key < current):
                    old = tuple(rows_by_key[item.key].rel for item in group
                                if item.key in rows_by_key)
                    status = _replace_fields(status, status=ST_CHANGED, old_outputs=old,
                                             settings_only=True, reconvert=True)
        result.append(status)
    if unknown and log is not None:
        log.log(f"RECONVERT: JXL made by a jxl-photo that says no version "
                f"({', '.join(sorted(unknown))}): counted as older")
    return result


_S_IWRITE = 0o200                   # st_mode: the file is not read-only


def _adopt_by_hash(statuses, row_keys, dest, log, report=None):
    """--adopt-by-hash: a backup file with no catalog row (made by another
    program) that the plan finds the source's size (and date, or not) is
    adopted only when its bytes ARE the source's: both are read, SHA-256. Same
    bytes: UP_TO_DATE with `adopt_sha256` (its date is set to the source's in
    the write phase). Same size and date, other bytes: CHANGED. Anything that
    cannot be read, or changes while it is read, is left as it is. Reads only:
    the source and the backup are not written here. `report["refused"]`
    receives the statuses that were refused."""
    wanted = [index for index, status in enumerate(statuses)
              if not status.planned.convert and status.status in (ST_UP_TO_DATE, ST_CHANGED)
              and status.planned.rel.casefold() not in row_keys and not status.held]
    if not wanted:
        return statuses
    tolerance = int(MTIME_TOLERANCE_S * 1_000_000_000)
    result = list(statuses)
    last_report = time.monotonic()
    for number, index in enumerate(wanted, 1):
        now = time.monotonic()
        if now - last_report >= PROGRESS_EVERY_S:
            print(f"Checking files to adopt [{number}/{len(wanted)}] {statuses[index].planned.rel}",
                  flush=True)
            last_report = now
        status = statuses[index]
        planned = status.planned
        try:
            d0 = os.lstat(_io(status.dst))
            if (_is_reparse(status.dst) or (d0.st_mode & 0o170000) != 0o100000
                    or d0.st_size != planned.size):
                continue                                    # left as it is
            s0 = os.stat(_io(planned.src))
            if (s0.st_size != planned.size
                    or abs(s0.st_mtime_ns - planned.mtime_ns) > tolerance):
                log.log(f"ADOPT SKIPPED {planned.rel}: the source changed since it was planned")
                continue
            source_digest = _sha256_file(planned.src)
            s1 = os.stat(_io(planned.src))
            if (s0.st_size, s0.st_mtime_ns) != (s1.st_size, s1.st_mtime_ns):
                log.log(f"ADOPT SKIPPED {planned.rel}: the source changed while it was read")
                continue
            backup_digest = _sha256_file(status.dst)
            d1 = os.lstat(_io(status.dst))
            if (d0.st_size, d0.st_mtime_ns) != (d1.st_size, d1.st_mtime_ns):
                log.log(f"ADOPT SKIPPED {planned.rel}: the backup file changed while it was read")
                continue
        except OSError as exc:
            log.log(f"ADOPT SKIPPED {planned.rel}: {exc}")
            continue
        if (source_digest == backup_digest and not d0.st_mode & _S_IWRITE
                and abs(d0.st_mtime_ns - s0.st_mtime_ns) > tolerance):
            # read-only, and its date would have to change: never made writable
            # (review 261126, S5). Its bytes ARE the source's: it is left as it
            # is in this run -- not adopted, not replaced -- and that is no error
            result[index] = _replace_fields(
                status, held="read-only, the source's bytes with another date")
            log.log(f"ADOPT SKIPPED {planned.rel}: read-only (its date cannot be set; never made "
                    f"writable); the same bytes as the source: left as it is")
            if report is not None:
                report.setdefault("held", []).append(result[index])
        elif source_digest == backup_digest:
            result[index] = _replace_fields(
                status, status=ST_UP_TO_DATE, adopt_sha256=source_digest,
                adopt_stat=(s0.st_size, s0.st_mtime_ns, s0.st_atime_ns, d0.st_size,
                            d0.st_mtime_ns))
            log.log(f"ADOPT BY HASH {planned.rel}"
                    + (" (date set to the source's)" if status.status == ST_CHANGED else ""))
        elif status.status == ST_UP_TO_DATE:
            result[index] = _replace_fields(status, status=ST_CHANGED)
            log.log(f"ADOPT REFUSED {planned.rel}: same size and date as the source, other bytes")
            if report is not None:
                report.setdefault("refused", []).append(result[index])
    return result


def _apply_hash_adoptions(statuses, dest, catalog, log):
    """The write phase of --adopt-by-hash, in the one place a file that this
    backup did not write is touched: its date is set to the source's, when
    both were read, their SHA-256 is the same and neither changed since
    (re-stated here), and the file is not a link or read-only (never made
    writable). Its bytes are never written. A file that fails stays as it was,
    without a row, and CHANGED. Returns (adopted, errors, statuses)."""
    tolerance = int(MTIME_TOLERANCE_S * 1_000_000_000)
    adopted = errors = uncommitted = 0
    result = []
    for status in statuses:
        if status.adopt_sha256 is None:
            result.append(status)
            continue
        planned = status.planned
        stat0 = status.adopt_stat
        failure = held = None
        try:
            source = os.stat(_io(planned.src))
            backup = os.lstat(_io(status.dst))
            if ((source.st_size, source.st_mtime_ns) != tuple(stat0[:2])
                    or (backup.st_size, backup.st_mtime_ns) != tuple(stat0[3:5])
                    or _is_reparse(status.dst)):
                failure = f"ADOPT SKIPPED {planned.rel}: changed since it was read"
            else:
                if abs(backup.st_mtime_ns - stat0[1]) > tolerance:
                    if not backup.st_mode & _S_IWRITE:
                        # made read-only since it was read (a race: the plan
                        # leaves a read-only file out, _adopt_by_hash): it is
                        # not replaced in this run either (review 261126, S5)
                        held = "read-only, the source's bytes with another date"
                        raise PermissionError(f"{status.dst} is read-only (never made writable)")
                    os.utime(_io(status.dst), ns=(stat0[2], stat0[1]))
                catalog.upsert(planned, status.adopt_sha256, stat0[0], stat0[1])
        except OSError as exc:
            failure = f"ADOPT FAILED {planned.rel}: {exc}"
        if failure is not None:
            log.log(failure)
            errors += 1
            result.append(_replace_fields(status, status=ST_CHANGED, adopt_sha256=None,
                                          adopt_stat=None, held=held))
            continue
        adopted += 1
        uncommitted += 1
        result.append(status)
        if uncommitted >= max(FLUSH_BATCH_FILES, 1):
            catalog.commit()
            uncommitted = 0
    if adopted or errors:
        catalog.commit()
    return adopted, errors, result


def _file_statuses(files, dest, listings=None, groups=None, catalog_rows=None):
    """_file_status of every planned file, in the same order, with one listing
    per destination folder instead of one question per file (6 times faster on
    96 000 files, and no file record is read from a cold disk). The listing
    only answers for a name it holds exactly as planned: any other case -- a
    name stored in another case, a folder that could not be listed -- still
    asks the system, so a file that is there is never taken for a NEW one.
    `listings` (a dict), when given, receives {folder: what _list_dest_folder
    returned} for every destination folder listed: the mirror looks there for
    files this tool did not write without listing them again. A TIFF kept as
    JXL takes its state from its group (`groups`, from the catalog's
    converted rows, and `catalog_rows`: _convert_status); a plain copy that is unlike
    its source is compared with its row in `catalog_rows` (_plain_state) -- without
    them (a verify, captureone_backup.py) with the source only."""
    statuses = [None] * len(files)
    by_folder = {}
    root = dest if dest.endswith(("\\", "/")) else dest + "\\"
    for index, planned in enumerate(files):
        rel = planned.rel
        cut = rel.rfind("\\")
        if cut > 0 and "/" not in rel:      # a path of the plan: joined and split by hand (v0.14.1)
            dst = root + rel
            folder = root + rel[:cut]
        else:
            dst = os.path.join(dest, rel)
            folder = os.path.dirname(dst)
        by_folder.setdefault(folder, []).append((index, planned, dst))
    for folder, items in by_folder.items():
        listed = _list_dest_folder(folder)
        if listings is not None:
            listings[folder] = listed
        for index, planned, dst in items:
            if planned.convert:
                statuses[index] = _convert_status(planned, dst, dest, listed, groups,
                                                  catalog_rows)
                continue
            if listed is None:
                statuses[index] = FileStatus(planned, dst, ST_NEW)
                continue
            hit = listed.get(dst[dst.rfind("\\") + 1:])
            if hit == (planned.size, planned.mtime_ns):         # nearly every file
                statuses[index] = FileStatus(planned, dst, ST_UP_TO_DATE)
                continue
            row = catalog_rows.get(planned.rel.casefold()) if catalog_rows else None
            if hit is None:
                status = _file_status(planned, dest)
                if row is not None and status.status == ST_CHANGED and not status.unasked:
                    hit = _listed_or_stat(dst, None)
            else:
                status = _status_of(planned, dst, *hit)
            statuses[index] = status if hit is None else _plain_state(status, row, *hit)
    return statuses


def _reserved_rel_error(planned):
    """Why this plan cannot run, or None. A planned file whose path starts
    with CATALOG_FOLDER would land in the backup's own folder: the volume.json
    of a source that is itself a backup replaces the identity of this one
    (two disks with one backup ID), and its versions mix with ours."""
    reserved = CATALOG_FOLDER.casefold()
    for item in planned.files:
        first = item.rel.replace("/", "\\").split("\\", 1)[0]
        if first.casefold() == reserved:
            return (f"{item.src} would be copied into {CATALOG_FOLDER}, the backup's own "
                    f"folder on the destination (the source is itself a backup and --base "
                    f"is its root?). Choose a --base above it, so that its files land in "
                    f"a folder of their own.")
    return None


def _existing_ancestor(path):
    path = os.path.abspath(path)
    while True:
        if _exists(path):
            return path
        parent = os.path.dirname(path)
        if parent == path:
            return path
        path = parent


def _source_prefixes(planned):
    prefixes = []
    for source, base in planned.sources:
        relative = os.path.relpath(source, base).casefold().rstrip("\\/")
        prefixes.append("" if relative == "." else relative)
    return prefixes


def _volume_label(root):
    """The volume label of a drive root ('' on non-Windows or unnamed drives)."""
    if os.name != "nt":
        return ""
    import ctypes
    buffer = ctypes.create_unicode_buffer(261)
    ok = ctypes.windll.kernel32.GetVolumeInformationW(
        ctypes.c_wchar_p(root), buffer, 261, None, None, None, None, 0)
    return buffer.value if ok else ""


def read_backup_id(dest):
    """The backup_id recorded in <dest>/CATALOG_FOLDER/BACKUP_ID_FILE, or None."""
    path = os.path.join(os.path.abspath(dest), CATALOG_FOLDER, BACKUP_ID_FILE)
    try:
        with open(_io(path), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    value = data.get("backup_id") if isinstance(data, dict) else None
    return value if isinstance(value, str) else None


def _ensure_backup_id(dest, log):
    """Create the backup identity file on the first copy; return the id."""
    existing = read_backup_id(dest)
    if existing:
        return existing
    backup_id = uuid.uuid4().hex
    drive = os.path.splitdrive(os.path.abspath(dest))[0]
    data = {
        "backup_id": backup_id,
        "created": datetime.now().isoformat(timespec="seconds"),
        "label": _volume_label(drive + os.sep) if drive else "",
        "path": os.path.splitdrive(os.path.abspath(dest))[1].lstrip("\\/"),
    }
    folder = os.path.join(os.path.abspath(dest), CATALOG_FOLDER)
    target = os.path.join(folder, BACKUP_ID_FILE)
    tmp = target + TEMP_SUFFIX
    try:
        os.makedirs(_io(folder), exist_ok=True)
        with open(_io(tmp), "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)
        # Never over a file that is there: one that could not be read for a
        # moment (locked, half written) was replaced by a new identity, and
        # every preset of this backup refused it from then on (T17 of the
        # 261112 sweep).
        _rename_no_clobber(tmp, target)
    except FileExistsError:
        _remove_temp(tmp)
        log.log(f"WARNING {target} is there but could not be read: it is kept as it is "
                f"(the backup ID was not checked in this run)")
        return None
    except OSError as exc:
        _remove_temp(tmp)
        log.log(f"WARNING the backup ID could not be written ({exc}): {target}")
        return None
    log.log(f"Backup ID {backup_id} (new)")
    return backup_id


# The texts earlier versions wrote (SHA-256 of the file): one of those, byte for byte, is
# replaced by the text below; any other file of that name is somebody's own, and stays
_OLD_RESTORE_NOTES = frozenset({
    "602d53cb56432448e789935f54b746566294b1c973960a11bac37a8b699ce342",     # v0.14.0-rc2
    "44640d06e1f43bec3de909a21d821502652341af652de274892fe6b651797ea0"})    # -rc3 to v0.14.0
_RESTORE_NOTE = """\
photo-backup keeps here what is needed to restore this backup on another computer.
No folder here is ever replaced or deleted: each one is the version that wrote to this
backup.

- photo-backup <version>\\  the scripts (Python 3.12 or newer, standard library only):
    python photo_backup.py           ->  [5] Restore from a backup
    python restore_backup.py --backup <this backup's folder> --to <a folder>
  The Windows program, when it is kept here (photo-backup-exe ... .zip), needs no Python.

- TIFF and JPEG files kept as JXL in this backup are named like photo.tif.jxl and
  photo.jpg.jxl. The restore turns them back into photo.tif / photo.jpg (a JPEG byte for
  byte) through jxl-photo: the jxl-photo <version>\\ folder here (Python 3.12 with
  pip install numpy tifffile imagecodecs pillow
  and libjxl's cjxl/djxl and ExifTool), or jxl-photo-exe when it is kept here.
  restore_backup.py ... --convert-back lossless brings back only what is lossless;
  --convert-back none (no jxl-photo needed) gives the JXL files as they are.
"""


def _tool_files(folder, patterns, recursive=False):
    """[(name inside the tool folder, path)] of the files of `folder` that match
    `patterns` (and of docs\\*.md); every file below it with `recursive`.
    Links and junctions are never followed."""
    found = []
    if recursive:
        for current, dirs, names in os.walk(folder):
            dirs[:] = [name for name in dirs
                       if not os.path.islink(os.path.join(current, name))
                       and not os.path.isjunction(os.path.join(current, name))]
            for name in names:
                path = os.path.join(current, name)
                if not os.path.islink(path):
                    found.append((os.path.relpath(path, folder), path))
        return found
    import fnmatch
    for name in sorted(os.listdir(folder)):
        path = os.path.join(folder, name)
        if os.path.isfile(path) and any(fnmatch.fnmatch(name.casefold(), pattern.casefold())
                                        for pattern in patterns):
            found.append((name, path))
    docs = os.path.join(folder, "docs")
    if os.path.isdir(docs):
        for name in sorted(os.listdir(docs)):
            if name.casefold().endswith(".md") and os.path.isfile(os.path.join(docs, name)):
                found.append((os.path.join("docs", name), os.path.join(docs, name)))
    return found


def _keep_tool_folder(root, name, files, log):
    """Copy `files` into root\\name -- written as name.pbtmp and renamed at the
    end, so a folder with the final name is always whole. A folder that is
    there already is left as it is. True when it was written now."""
    final = os.path.join(root, name)
    if os.path.lexists(_io(final)):
        return False
    temp = final + TEMP_SUFFIX
    _remove_own_folder(temp)
    for inside, path in files:
        target = os.path.join(temp, inside)
        os.makedirs(_io(os.path.dirname(target)), exist_ok=True)
        shutil.copy2(_io(path), _io(target))
    os.rename(_io(temp), _io(final))
    log.log(f"TOOLS kept {name} ({len(files)} files)")
    return True


def _keep_tool_extra(root, path, log):
    """Keep one more file or folder (KEEP_TOOLS_EXTRA) in root under its own
    name; a name taken by something of another size gets ' (2)'. True when it
    was written now."""
    if os.path.isdir(_io(path)):
        return _keep_tool_folder(root, os.path.basename(path.rstrip("\\/")),
                                 _tool_files(path, (), recursive=True), log)
    size = os.stat(_io(path)).st_size
    stem, ext = os.path.splitext(os.path.basename(path))
    for counter in range(1, 100):
        name = f"{stem}{ext}" if counter == 1 else f"{stem} ({counter}){ext}"
        target = os.path.join(root, name)
        if os.path.lexists(_io(target)):
            if os.path.isfile(_io(target)) and os.stat(_io(target)).st_size == size:
                return False            # kept already
            continue
        temp = target + TEMP_SUFFIX
        _remove_temp(temp)
        shutil.copy2(_io(path), _io(temp))
        _rename_no_clobber(temp, target)
        log.log(f"TOOLS kept {name}")
        return True
    return False


def _keep_tools(dest, log, jxlphoto=""):
    """Keep the programs that restore this backup in it (KEEP_TOOLS_IN_BACKUP):
    photo-backup of this version, jxl-photo (when set) and KEEP_TOOLS_EXTRA, in
    <dest>\\CATALOG_FOLDER\\TOOLS_FOLDER, one folder per version, never replaced
    or deleted; a HOW TO RESTORE.txt says what to do with them. Lines to show;
    a problem is a warning, never the end of the backup."""
    if not KEEP_TOOLS_IN_BACKUP:
        return []
    root = os.path.join(dest, CATALOG_FOLDER, TOOLS_FOLDER)
    kept = []
    try:
        os.makedirs(_io(root), exist_ok=True)
        with os.scandir(_io(root)) as listing:      # an interrupted run's own temp copies
            for entry in listing:
                if entry.name.endswith(TEMP_SUFFIX):
                    path = os.path.join(root, entry.name)
                    if entry.is_dir(follow_symlinks=False):
                        _remove_own_folder(path)
                    else:
                        _remove_temp(path)
        here = os.path.dirname(os.path.abspath(__file__))
        own = _tool_files(here, ("*.py", "backup_modes.csv", "backup_manifest.example.csv",
                                 "README*.md", "LICENSE"))
        if _keep_tool_folder(root, f"photo-backup {__version__}", own, log):
            kept.append(f"photo-backup {__version__}")
        if jxlphoto and _jxlphoto_problem(jxlphoto) is None:
            folder = os.path.dirname(os.path.abspath(jxlphoto))
            files = (_tool_files(folder, ("*.py", "README*.md", "LICENSE"))
                     if jxlphoto.casefold().endswith(".py")
                     else _tool_files(folder, (), recursive=True))
            name = _jxlphoto_version(jxlphoto)
            if _keep_tool_folder(root, name, files, log):
                kept.append(name)
        for extra in KEEP_TOOLS_EXTRA:
            if extra and _keep_tool_extra(root, extra, log):
                kept.append(os.path.basename(str(extra).rstrip("\\/")))
        note = os.path.join(root, "HOW TO RESTORE.txt")
        there = os.path.lexists(_io(note))
        old = (there and _group_file_state(note) == "file"
               and _sha256_file(note) in _OLD_RESTORE_NOTES)
        if old or not there:
            with open(_io(note + TEMP_SUFFIX), "w", encoding="utf-8", newline="\r\n") as handle:
                handle.write(_RESTORE_NOTE)
            if old:
                os.replace(_io(note + TEMP_SUFFIX), _io(note))
            else:
                _rename_no_clobber(note + TEMP_SUFFIX, note)
    except OSError as exc:
        log.log(f"WARNING the tools were not all kept in {root}: {exc}")
        return [f"WARNING the tools were not all kept in the backup ({exc}): see the log"]
    if kept:
        return [f"Kept in the backup, to restore it anywhere: {', '.join(kept)} "
                f"({os.path.join(CATALOG_FOLDER, TOOLS_FOLDER)})"]
    return []


class _Catalog:
    def __init__(self, dest, create, readonly=False):
        self.dir = os.path.join(os.path.abspath(dest), CATALOG_FOLDER)
        self.path = os.path.join(self.dir, "catalog.sqlite")
        if (readonly or not create) and not _exists(self.path):
            raise FileNotFoundError(f"catalog does not exist: {self.path}")
        if create and not readonly:
            os.makedirs(_io(self.dir), exist_ok=True)
        self.conn = None
        self.scratch = None
        self.write_failed = None    # why a purge could not write it (_purge_store_run), or None
        self.writers = dict.fromkeys(("created_by", "created_at", "updated_by", "updated_at"), "")
        self._writer_recorded = True        # nothing to record until it is open to write
        self.came_known = True      # every run since the table came_as was written wrote it too: False
                                    # once a program that does not know it changed the catalog
        self._changes_at_open = 0
        self._first_copy = ""
        self.has_converted = False
        self.has_not_converted = False
        self.converted_columns = set()
        self.recorded = {}          # {key: (SHA-256, size, mtime_ns)} of the sources whose bytes
                                    # this run read and recorded (_notes_of_copies)
        database = self.path
        if readonly and _exists(self.path + "-journal"):
            # An interrupted commit left its journal: reading the catalog here
            # would roll it back INSIDE the backup. Read a private copy instead;
            # the next backup run, which may write, does the real rollback.
            self.scratch = tempfile.mkdtemp(prefix="photo_backup_catalog_")
            database = os.path.join(self.scratch, "catalog.sqlite")
            try:
                for suffix in ("", "-journal"):
                    shutil.copyfile(_io(self.path + suffix), _io(database + suffix))
            except OSError as exc:
                shutil.rmtree(self.scratch, ignore_errors=True)
                raise RuntimeError(f"cannot read catalog {self.path}: {exc}")
        try:
            self.conn = sqlite3.connect(_io(database))
            if readonly:
                try:
                    row = self.conn.execute(
                        "SELECT v FROM meta WHERE k='schema_version'").fetchone()
                except sqlite3.OperationalError as exc:
                    raise RuntimeError(f"not a photo-backup catalog: {self.path}") from exc
                if row is None:
                    raise RuntimeError(f"not a photo-backup catalog: {self.path}")
                if row[0] not in ("1", "2", SCHEMA_VERSION):    # 1: before the converted
                    raise RuntimeError(                          # table; 2: before its kind
                        f"catalog schema_version {row[0]} != {SCHEMA_VERSION}: {self.path}")
            else:
                self.conn.execute(
                    "CREATE TABLE IF NOT EXISTS files ("
                    "key TEXT PRIMARY KEY, rel TEXT NOT NULL, size INTEGER NOT NULL, "
                    "mtime_ns INTEGER NOT NULL, sha256 TEXT, source_path TEXT NOT NULL, "
                    "copied_at TEXT, verified_at TEXT)")
                self.conn.execute(
                    "CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)")
                row = self.conn.execute(
                    "SELECT v FROM meta WHERE k='schema_version'").fetchone()
                created_now = row is None
                if row is None or row[0] in ("1", "2"):
                    # new, or made before v0.14.0-rc2/rc3: the table of files kept
                    # as JXL comes in (or gains its kind and lossless columns), and
                    # the version that knows it (an older program refuses this
                    # catalog: it would take a JXL for a copy)
                    self.conn.execute(
                        "CREATE TABLE IF NOT EXISTS converted ("
                        "key TEXT PRIMARY KEY, source_key TEXT NOT NULL, "
                        "source_rel TEXT NOT NULL, source_size INTEGER NOT NULL, "
                        "source_mtime_ns INTEGER NOT NULL, source_sha256 TEXT NOT NULL, "
                        "page INTEGER NOT NULL, pages INTEGER NOT NULL, tool TEXT NOT NULL, "
                        "settings TEXT NOT NULL, kind TEXT, lossless INTEGER)")
                    columns = {info[1] for info in
                               self.conn.execute("PRAGMA table_info(converted)").fetchall()}
                    for column, kind in (("kind", "TEXT"), ("lossless", "INTEGER")):
                        if column not in columns:
                            self.conn.execute(f"ALTER TABLE converted ADD COLUMN {column} {kind}")
                    self.conn.execute(
                        "INSERT OR REPLACE INTO meta(k, v) VALUES('schema_version', ?)",
                        (SCHEMA_VERSION,))
                    self.conn.commit()
                elif row[0] != SCHEMA_VERSION:
                    raise RuntimeError(
                        f"catalog schema_version {row[0]} != {SCHEMA_VERSION}: {self.path}")
                # v0.14.0-rc6: the files jxl-photo could not convert (_not_converted_again).
                # No new schema version: an older program ignores the table and only tries
                # those conversions again
                self.conn.execute(
                    "CREATE TABLE IF NOT EXISTS not_converted ("
                    "key TEXT PRIMARY KEY, rel TEXT NOT NULL, size INTEGER NOT NULL, "
                    "mtime_ns INTEGER NOT NULL, tool TEXT NOT NULL, settings TEXT NOT NULL, "
                    "reason TEXT NOT NULL, failures INTEGER NOT NULL, last_at TEXT NOT NULL)")
                # 261126 (keep-days): the TIFF copies a JXL replaced, kept in a run folder of
                # originals\ (or the mirror's trash_originals\). No new schema version either:
                # an older program ignores the table. stored_rel = where the copy is now,
                # source_rel = the rel it had in the backup's tree
                self.conn.execute(
                    "CREATE TABLE IF NOT EXISTS originals ("
                    "key TEXT PRIMARY KEY, stored_rel TEXT NOT NULL, source_rel TEXT NOT NULL, "
                    "size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, sha256 TEXT, "
                    "stored_at TEXT NOT NULL)")
                # v0.14.1: "with this change time the source of `key` had these bytes", the last
                # two (two source disks that take turns). No new schema version: an older
                # program ignores the table
                self.conn.execute(
                    "CREATE TABLE IF NOT EXISTS source_seen ("
                    "key TEXT PRIMARY KEY, change_time INTEGER NOT NULL, sha256 TEXT NOT NULL, "
                    "before_time INTEGER, before_sha256 TEXT) WITHOUT ROWID")
                # after v0.14.1: how the last run took a file (_Came), by its own name (_own_rel).
                # No new schema version: an older program ignores the table, and what it did
                # meanwhile is seen by the date it left (came_notes)
                self.conn.execute(
                    "CREATE TABLE IF NOT EXISTS came_as ("
                    "key TEXT PRIMARY KEY, how TEXT NOT NULL) WITHOUT ROWID")
                self.conn.commit()
            # A damaged page can sit where a plain read of the table never
            # goes (an index): a verify said OK with it, and the next backup
            # died in the middle. Checked once, here, for every user.
            check = self.conn.execute("PRAGMA quick_check(1)").fetchone()
            if check is None or check[0] != "ok":
                found = " ".join(str(check[0]).split()) if check else "no answer"
                raise RuntimeError(
                    f"catalog is damaged ({found}): {self.path}. The copied files are not "
                    f"touched; see 'A damaged catalog' in the README.")
            # A valid database can still hold a path that leads out of the
            # backup ('..\\x'): the restore read and wrote outside, --move-orphans
            # would move a file of somewhere else (T13 of the 261112 sweep).
            unsafe = self._first_unsafe_rel()
            if unsafe is not None:
                raise RuntimeError(
                    f"catalog is damaged: the row {unsafe[0]!r} has {unsafe[1]}, which would "
                    f"lead outside the backup: {self.path}. Nothing was read or written "
                    f"through it; see 'A damaged catalog' in the README.")
            self.has_converted = self.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='converted'"
            ).fetchone() is not None
            self.has_not_converted = self.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='not_converted'"
            ).fetchone() is not None
            self.converted_columns = ({info[1] for info in self.conn.execute(
                "PRAGMA table_info(converted)").fetchall()} if self.has_converted else set())
            unsafe = self._first_unsafe_source_rel()
            if unsafe is not None:
                raise RuntimeError(
                    f"catalog is damaged: the TIFF {unsafe[0]!r} kept as JXL has {unsafe[1]}, "
                    f"which would lead outside the backup: {self.path}. Nothing was read or "
                    f"written through it; see 'A damaged catalog' in the README.")
            # who made it and who wrote it last, as they were before this run;
            # this run is recorded at its first commit that changes something
            self.writers = self._writers()
            self.came_known = (self.meta("came_at") or "") == self._written(
                self.writers["updated_by"], self.writers["updated_at"])
            self._writer_recorded = readonly
            self._first_copy = ""
            if not readonly and created_now:
                self._record_writer(created_now)
                self.conn.commit()
            elif not readonly and not self.writers["created_by"]:
                # made before v0.14.0: its first copy, read before this run adds any
                self._first_copy = self.conn.execute(
                    "SELECT min(copied_at) FROM files").fetchone()[0] or ""
            self._changes_at_open = self.conn.total_changes
        except sqlite3.Error as exc:
            self.close()
            raise RuntimeError(f"cannot open catalog {self.path}: {exc}")
        except RuntimeError:
            self.close()
            raise

    def _writers(self):
        """{created_by, created_at, updated_by, updated_at} as the catalog
        records them ('' for what it does not record)."""
        keys = ("created_by", "created_at", "updated_by", "updated_at")
        recorded = dict(self.conn.execute(
            "SELECT k, v FROM meta WHERE k IN (?, ?, ?, ?)", keys).fetchall())
        return {key: recorded.get(key) or "" for key in keys}

    @staticmethod
    def _written(program, when):
        return f"{program or ''} {when or ''}".strip()

    def _record_writer(self, created_now):
        """Record the program and version that made this catalog (once) and the
        last one that changed it (v0.14.0); the caller commits. A catalog made
        before this was recorded says so, with the date of its first copy."""
        self._writer_recorded = True
        now = datetime.now().isoformat(timespec="seconds")
        program = _program_name()
        values = {"updated_by": program, "updated_at": now}
        if self.came_known:
            values["came_at"] = self._written(program, now)
        if not self.writers["created_by"]:
            if created_now:
                values.update(created_by=program, created_at=now)
            else:
                values.update(created_by="an earlier version (before 0.14.0)",
                              created_at=self._first_copy)
        for key, value in values.items():
            self.conn.execute("INSERT OR REPLACE INTO meta(k, v) VALUES(?, ?)", (key, value))

    def writers_line(self):
        """'created by X on D; last written by Y on D', from what was recorded
        when it was opened (before this run), or '' when nothing was."""
        writers = self.writers
        parts = []
        if writers["created_by"]:
            parts.append(f"created by {writers['created_by']}"
                         + (f" on {writers['created_at']}" if writers["created_at"] else ""))
        if writers["updated_by"]:
            parts.append(f"last written by {writers['updated_by']}"
                         + (f" on {writers['updated_at']}" if writers["updated_at"] else ""))
        return "; ".join(parts)

    def _first_unsafe_rel(self):
        """(rel, why) of the first row whose path would lead outside the
        backup (_unsafe_rel), or None. SQLite picks the few candidates: a
        path with ':', starting at a root, or with a part that starts with a
        dot."""
        cursor = self.conn.execute(
            "SELECT rel FROM files WHERE typeof(rel) != 'text' OR trim(rel) = '' "
            "OR instr(rel, ':') > 0 OR substr(rel, 1, 1) IN ('\\', '/', '.') "
            "OR instr(rel, '\\.') > 0 OR instr(rel, '/.') > 0")
        for (rel,) in cursor:
            why = _unsafe_rel(rel)
            if why is not None:
                return rel, why
        # the TIFF copies kept in originals\ (261126): both paths are joined to the
        # backup's root by whatever reads them (round 2 renames them back)
        if self.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                             "AND name='originals'").fetchone() is not None:
            for stored_rel, source_rel in self.conn.execute(
                    "SELECT stored_rel, source_rel FROM originals"):
                for rel in (stored_rel, source_rel):
                    why = _unsafe_rel(rel)
                    if why is not None:
                        return rel, why
        return None

    def _first_unsafe_source_rel(self):
        """(source_rel, why) of the first TIFF kept as JXL whose name would
        lead outside the backup (the restore writes with it), or None."""
        if not self.has_converted:
            return None
        for (rel,) in self.conn.execute("SELECT source_rel FROM converted"):
            why = _unsafe_rel(rel)
            if why is not None:
                return rel, why
        return None

    def all_rows(self):
        cursor = self.conn.execute(
            "SELECT key, rel, size, mtime_ns, sha256, source_path, "
            "copied_at, verified_at FROM files")
        return [_Row(*row) for row in cursor.fetchall()]

    def converted_rows(self):
        """{key: _Converted} of the backup files that are a TIFF or a JPEG kept
        as JXL. A schema 2 catalog (v0.14.0-rc2) read as it is has no kind
        (taken from the source's extension) and no lossless flag (unknown)."""
        if not self.has_converted:
            return {}
        extra = ", ".join(column if column in self.converted_columns else "NULL"
                          for column in ("kind", "lossless"))
        cursor = self.conn.execute(
            "SELECT key, source_key, source_rel, source_size, source_mtime_ns, source_sha256, "
            f"page, pages, tool, settings, {extra} FROM converted")
        rows = {}
        for row in cursor.fetchall():
            item = _Converted(*row)
            if not item.kind:
                item.kind = _convert_kind(item.source_rel)
            rows[item.key] = item
        return rows

    def not_converted_rows(self):
        """{key: _NotConverted} of the files jxl-photo could not convert (rc6)."""
        if not self.has_not_converted:
            return {}
        cursor = self.conn.execute(
            "SELECT key, rel, size, mtime_ns, tool, settings, reason, failures, last_at "
            "FROM not_converted")
        return {row[0]: _NotConverted(*row) for row in cursor.fetchall()}

    def record_not_converted(self, rel, size, mtime_ns, tool, settings, reason):
        """A conversion that failed: one more run in a row for the same file
        (size, date), jxl-photo and settings, else the first."""
        if not self.has_not_converted:
            return
        key = rel.casefold()
        old = self.conn.execute(
            "SELECT size, mtime_ns, tool, settings, failures FROM not_converted WHERE key=?",
            (key,)).fetchone()
        tolerance = int(MTIME_TOLERANCE_S * 1_000_000_000)
        failures = 1
        if (old is not None and old[0] == size and abs(old[1] - _db_ns(mtime_ns)) <= tolerance
                and old[2] == tool and old[3] == settings):
            failures = old[4] + 1
        self.conn.execute(
            "INSERT OR REPLACE INTO not_converted(key, rel, size, mtime_ns, tool, settings, "
            "reason, failures, last_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (key, rel, size, _db_ns(mtime_ns), tool, settings, str(reason)[:1000], failures,
             datetime.now().isoformat(timespec="seconds")))

    def forget_not_converted(self, key):
        if self.has_not_converted:
            self.conn.execute("DELETE FROM not_converted WHERE key=?", (key,))

    def converted_source(self, key):
        """The source_key of the TIFF or JPEG whose JXL is the backup file
        `key`, or None (not a JXL of ours)."""
        if not self.has_converted:
            return None
        row = self.conn.execute("SELECT source_key FROM converted WHERE key=?",
                                (key,)).fetchone()
        return row[0] if row else None

    def converted_sha256(self, key):
        """The SHA-256 of the TIFF or JPEG whose JXL is the backup file `key`
        (its source when it was converted), or None."""
        if not self.has_converted:
            return None
        row = self.conn.execute("SELECT source_sha256 FROM converted WHERE key=?",
                                (key,)).fetchone()
        return row[0] if row else None

    def record_converted(self, converted):
        """Record one file of a TIFF's JXL group (its files row is upserted
        apart, with the JXL's own size, date and hash)."""
        self.conn.execute(
            "INSERT OR REPLACE INTO converted(key, source_key, source_rel, source_size, "
            "source_mtime_ns, source_sha256, page, pages, tool, settings, kind, lossless) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (converted.key, converted.source_key, converted.source_rel, converted.source_size,
             _db_ns(converted.source_mtime_ns), converted.source_sha256, converted.page,
             converted.pages, converted.tool, converted.settings, converted.kind,
             None if converted.lossless is None else int(bool(converted.lossless))))
        self.recorded[converted.source_key] = (converted.source_sha256, converted.source_size,
                                               converted.source_mtime_ns)
        self._notes_are_older(converted.source_key, converted.source_sha256)

    def has_file(self, key):
        """A files row with this key (review 261126, M1)."""
        return self.conn.execute("SELECT 1 FROM files WHERE key=?", (key,)).fetchone() is not None

    def file_sha256(self, key):
        """The SHA-256 a files row holds, or None (no row, or no hash)."""
        row = self.conn.execute("SELECT sha256 FROM files WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def file_row(self, key):
        """(size, mtime_ns, sha256) of a files row, or None."""
        row = self.conn.execute("SELECT size, mtime_ns, sha256 FROM files WHERE key=?",
                                (key,)).fetchone()
        return tuple(row) if row else None

    def _has_originals(self):
        return self.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                 "AND name='originals'").fetchone() is not None

    def record_original(self, stored_rel, source_rel, size, mtime_ns, sha256):
        """A TIFF copy its JXL replaced, now kept at `stored_rel` (under the
        backup's root) -- written in the same transaction as the move (261126)."""
        if not self._has_originals():
            return
        self.conn.execute(
            "INSERT OR REPLACE INTO originals(key, stored_rel, source_rel, size, mtime_ns, "
            "sha256, stored_at) VALUES(?, ?, ?, ?, ?, ?, ?)",
            (stored_rel.casefold(), stored_rel, source_rel, size, _db_ns(mtime_ns), sha256,
             datetime.now().isoformat(timespec="seconds")))

    def forget_original(self, stored_rel):
        if self._has_originals():
            self.conn.execute("DELETE FROM originals WHERE key=?", (stored_rel.casefold(),))

    def original_row(self, stored_rel):
        """(stored_rel, source_rel, size, mtime_ns, sha256, stored_at) of one
        kept TIFF original, or None."""
        if not self._has_originals():
            return None
        row = self.conn.execute(
            "SELECT stored_rel, source_rel, size, mtime_ns, sha256, stored_at FROM originals "
            "WHERE key=?", (stored_rel.casefold(),)).fetchone()
        return tuple(row) if row else None

    def originals_rows(self):
        """[(stored_rel, source_rel, size, mtime_ns, sha256, stored_at)], or []."""
        if not self._has_originals():
            return []
        return [tuple(row) for row in self.conn.execute(
            "SELECT stored_rel, source_rel, size, mtime_ns, sha256, stored_at FROM originals")]

    def delete(self, key):
        self.conn.execute("DELETE FROM files WHERE key=?", (key,))
        if self.has_converted:
            self.conn.execute("DELETE FROM converted WHERE key=?", (key,))

    def came_notes(self):
        """{key: _Came} of the files the runs took. When an older program has written the catalog
        since, only "came along whole" and "held" still count (a wrong one keeps a copy, never the
        reverse): how it took a file, and what it found whole, it did not say."""
        if self.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                             "AND name='came_as'").fetchone() is None:
            return {}
        notes = {}
        for key, text in self.conn.execute("SELECT key, how FROM came_as"):
            parts = str(text).split("|")
            if len(parts) != 3:
                continue                # not known
            how, once, held = parts
            if not self.came_known:
                how, once = "", once if once == _CAME_WHOLE else _NOT_KNOWN
            if how or held or once == _CAME_WHOLE:
                notes[key] = _Came(how, once, bool(held))
        return notes

    def write_came(self, notes, before):
        """The table says `notes`; `before`: what came_notes gave when this run began."""
        if not self.came_known:
            self.conn.execute("DELETE FROM came_as")
            before = {}
            self.came_known = True
            self.set_meta("came_at", self._written(self.meta("updated_by"), self.meta("updated_at")))
        self.conn.executemany("INSERT OR REPLACE INTO came_as(key, how) VALUES(?, ?)",
                              [(key, f"{note.how}|{note.once}|{'held' if note.held else ''}")
                               for key, note in notes.items() if before.get(key) != note])
        self.conn.executemany("DELETE FROM came_as WHERE key=?",
                              [(key,) for key in before if key not in notes])

    def forget_came(self, keys):
        """The files of these keys left the backup: what comes back one day is a new file."""
        self.conn.executemany("DELETE FROM came_as WHERE key=?", [(key,) for key in keys])

    def _has_notes(self):
        return self.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                 "AND name='source_seen'").fetchone() is not None

    def source_notes(self):
        """{key: ((change time, SHA-256), ...)}, or {} (v0.14.1; _quiet_edits)."""
        if not self._has_notes():
            return {}
        return {key: ((time_, sha256),) if before is None else ((time_, sha256),
                                                                (before, before_sha256))
                for key, time_, sha256, before, before_sha256 in self.conn.execute(
                    "SELECT key, change_time, sha256, before_time, before_sha256 FROM source_seen")}

    def _notes_of(self, key):
        """[(change time, SHA-256), ...] of one file, the newest first."""
        old = self.conn.execute("SELECT change_time, sha256, before_time, before_sha256 "
                                "FROM source_seen WHERE key=?", (key,)).fetchone()
        return [] if old is None else [note for note in (tuple(old[:2]), tuple(old[2:]))
                                       if note[0] is not None]

    def note_source(self, key, change_time, sha256, recorded=None):
        """Two notes a file: this one, and the last other one. `recorded`: the SHA-256 the
        catalog has of the backup's version. A note of these bytes is never pushed out by one of
        other bytes: without any, _quiet_edits believes the file untouched when its change time
        is older than its copy, and an edit it had seen already would be gone (v0.14.1-rc3). When
        there was none, one without a time (0, which no file has) stands for it."""
        old = self._notes_of(key)
        others = [note for note in old if note[0] != change_time]
        same = [note for note in others if note[1] == recorded]
        if recorded is not None and sha256 != recorded:
            before = same[0] if same else (0, recorded)
        else:
            others = [note for note in same + others if note[0]]
            before = others[0] if others else None
        new = [(change_time, sha256)] + ([before] if before else [])
        if new != old:
            self.conn.execute("INSERT OR REPLACE INTO source_seen VALUES(?, ?, ?, ?, ?)",
                              (key,) + new[0] + (before or (None, None)))

    def _notes_are_older(self, key, sha256):
        """A new version is recorded: when every note is of other bytes, one without a time says
        so (note_source), in the transaction of the row. The run notes the change time when it
        ends; one that is cut before leaves a source that the next run reads, not one that its
        young copied_at vouches for. A file without notes stays without (a cut first backup is
        not read again)."""
        old = self._notes_of(key)
        if old and not any(note[1] == sha256 for note in old):
            self.conn.execute("INSERT OR REPLACE INTO source_seen VALUES(?, 0, ?, ?, ?)",
                              (key, sha256) + old[0])

    def forget_notes(self, key, recorded=None):
        """The notes of a file go, but for the one of the `recorded` bytes (note_source)."""
        if recorded is None:
            self.conn.execute("DELETE FROM source_seen WHERE key=?", (key,))
            return
        kept = next((note for note in self._notes_of(key) if note[1] == recorded), (0, recorded))
        self.conn.execute("INSERT OR REPLACE INTO source_seen VALUES(?, ?, ?, NULL, NULL)",
                          (key,) + kept)

    def follow_source(self, key, mtime_ns, sha256, plain):
        """The rows of a file whose source has a new date and the recorded bytes
        (`mtime_ns`), or whose copy holds the source's bytes and whose row did not say so
        (`sha256`). `plain`: its copy is a file of its own, else its JXL group."""
        if sha256 is not None:
            self.conn.execute("UPDATE files SET sha256=?, copied_at=?, verified_at=NULL WHERE key=?",
                              (sha256, datetime.now().isoformat(timespec="seconds"), key))
        if mtime_ns is None:
            return
        if plain:
            self.set_mtime(key, mtime_ns)
            if self.has_not_converted:
                self.conn.execute("UPDATE not_converted SET mtime_ns=? WHERE key=?",
                                  (_db_ns(mtime_ns), key))
        elif self.has_converted:
            self.conn.execute("UPDATE converted SET source_mtime_ns=? WHERE source_key=?",
                              (_db_ns(mtime_ns), key))

    def saved_rows(self, key):
        """The files and converted rows of one backup file as they are, for put_rows
        (v0.14.1: a file that leaves for a moment and comes back)."""
        tables = ["files"] + (["converted"] if self.has_converted else [])
        return [(table, self.conn.execute(f"SELECT * FROM {table} WHERE key=?", (key,)).fetchall())
                for table in tables]

    def put_rows(self, saved):
        for table, rows in saved:
            for row in rows:
                self.conn.execute(f"INSERT OR REPLACE INTO {table} "
                                  f"VALUES({', '.join('?' * len(row))})", tuple(row))

    def adopt(self, planned):
        """Record an up-to-date destination file that nobody read. The SHA-256 and the
        copied_at of a row say what was read (v0.14.1-rc3): they are cleared here only when
        the file has another SIZE than the row, so that the bytes the row recorded are proven
        not to be there. A date alone proves nothing (ExifTool -P puts it back some microseconds
        beside): the row stays as it is, its date too, and _quiet_edits reads the file -- a
        cleared SHA-256 hid the edit for ever.

        A new or refreshed row gets the date of now as its copied_at (rc14): the
        file has the source's size and date, so this is the version the backup
        records last, whatever its own date (restore_backup._recorded_last). The
        date of the row's older bytes, or none, let an older JXL win. So does a row
        that has no SHA-256 and another date. A row that is right is not touched."""
        self.conn.execute(
            "INSERT INTO files"
            "(key, rel, size, mtime_ns, sha256, source_path, copied_at, verified_at) "
            "VALUES(?, ?, ?, ?, NULL, ?, ?, NULL) "
            "ON CONFLICT(key) DO UPDATE SET rel=excluded.rel, size=excluded.size, "
            "mtime_ns=excluded.mtime_ns, source_path=excluded.source_path, "
            "copied_at=excluded.copied_at, sha256=NULL, verified_at=NULL "
            "WHERE files.size != excluded.size OR files.sha256 IS NULL "
            "AND abs(files.mtime_ns - excluded.mtime_ns) > ?",
            (planned.rel.casefold(), planned.rel, planned.size, _db_ns(planned.mtime_ns),
             planned.src, datetime.now().isoformat(timespec="seconds"),
             int(MTIME_TOLERANCE_S * 1_000_000_000)))

    def upsert(self, planned, sha256, size=None, mtime_ns=None):
        """Record a copy. `size`/`mtime_ns` are the source's stat taken AT
        COPY TIME; the planned values are only a fallback (a file edited
        between planning and copying is copied as it is now). The row of a
        file copied again loses its verified_at: that date was of the old
        bytes, and these have never been read back by a verify."""
        size = planned.size if size is None else size
        mtime_ns = planned.mtime_ns if mtime_ns is None else mtime_ns
        now = datetime.now().isoformat(timespec="seconds")
        self.recorded[planned.rel.casefold()] = sha256, size, mtime_ns
        self.conn.execute(
            "INSERT INTO files"
            "(key, rel, size, mtime_ns, sha256, source_path, copied_at, verified_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, NULL) "
            "ON CONFLICT(key) DO UPDATE SET rel=excluded.rel, size=excluded.size, "
            "mtime_ns=excluded.mtime_ns, sha256=excluded.sha256, "
            "source_path=excluded.source_path, copied_at=excluded.copied_at, "
            "verified_at=NULL",
            (planned.rel.casefold(), planned.rel, size, _db_ns(mtime_ns),
             sha256, planned.src, now))
        self._notes_are_older(planned.rel.casefold(), sha256)

    def set_mtime(self, key, mtime_ns):
        """The date of a backup file proven to hold its row's bytes (rc14)."""
        self.conn.execute("UPDATE files SET mtime_ns=? WHERE key=?", (_db_ns(mtime_ns), key))

    def set_verified(self, key, when):
        self.conn.execute("UPDATE files SET verified_at=? WHERE key=?", (when, key))

    def set_hash_verified(self, key, sha256, when, copied_at=None):
        """`copied_at`: when these bytes were copied, if the row does not know it."""
        self.conn.execute("UPDATE files SET sha256=?, verified_at=?, copied_at=coalesce(?, copied_at) "
                          "WHERE key=?", (sha256, when, copied_at, key))

    def commit(self):
        """Commit. The first commit that changed something also records this
        program as the last one that wrote the catalog (v0.14.0): a run that
        changes nothing leaves the catalog as it was, byte for byte."""
        if not self._writer_recorded and self.conn.total_changes > self._changes_at_open:
            self._record_writer(created_now=False)
        self.conn.commit()

    def meta(self, key):
        """The value of one row of the meta table, or None."""
        row = self.conn.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key, value):
        """One row of the meta table (the caller commits)."""
        self.conn.execute("INSERT OR REPLACE INTO meta(k, v) VALUES(?, ?)", (key, value))

    def close(self):
        try:
            if self.conn is not None:
                self.conn.close()
        except sqlite3.Error:
            pass
        if self.scratch is not None:
            shutil.rmtree(self.scratch, ignore_errors=True)
            self.scratch = None


@dataclass
class _Row:
    key: str
    rel: str
    size: int
    mtime_ns: int
    sha256: str
    source_path: str
    copied_at: str = None
    verified_at: str = None
    came: object = None     # how the last run took it (_Came, came_notes); None = not known


JPEG_CONVERT = "jpeg"                # PlannedFile.convert of a JPEG kept as JXL (no TIFF profile has it)


def _convert_kind(source_rel):
    """'jpeg' or 'tiff': what a file kept as JXL was, by its source's extension."""
    ext = os.path.splitext(str(source_rel))[1].casefold()
    return "jpeg" if ext in {item.casefold() for item in JPEG_JXL_EXTENSIONS} else "tiff"


@dataclass
class _Converted:
    """One file of a TIFF or a JPEG kept as JXL (catalog table `converted`,
    v0.14.0-rc2; kind and lossless since rc3)."""
    key: str                # the JXL's own key (= files.key)
    source_key: str         # the TIFF's rel, casefolded: groups the pages
    source_rel: str         # the TIFF's rel as written: the name the restore gives back
    source_size: int
    source_mtime_ns: int
    source_sha256: str
    page: int               # 0 = the main file
    pages: int              # how many JXL the TIFF became
    tool: str               # "jxl-photo 2.30.2"
    settings: str           # "jxl: d=0.05 scan=0 8bit=0 e=7", "jpeg: lossless e=7"
    kind: str = None        # "tiff" or "jpeg"
    lossless: object = None     # 1 = the original comes back exactly (a JPEG: its bytes;
                                # a TIFF: its pixels), 0 = lossy, None = not known


@dataclass
class _NotConverted:
    """A TIFF or JPEG jxl-photo could not convert (catalog table `not_converted`,
    v0.14.0-rc6): how many runs in a row, for this size, date, jxl-photo and settings."""
    key: str
    rel: str
    size: int
    mtime_ns: int
    tool: str
    settings: str
    reason: str
    failures: int
    last_at: str


def _converted_groups(converted):
    """{source_key: [_Converted, ...] by page} of the catalog's TIFFs kept as JXL."""
    groups = {}
    for item in converted.values():
        groups.setdefault(item.source_key, []).append(item)
    for items in groups.values():
        items.sort(key=lambda item: (item.page, item.key))
    return groups


def _log_clock():
    """The time written at the start of each log line (tests patch it)."""
    return datetime.now()


# what `_Logger.log` puts before a line, and the line it writes when the day
# changes: `_strip_log_times` takes both away (tests read the messages)
_LOG_TIME = re.compile(r"^(?:\d{4}-\d{2}-\d{2} )?\d{2}:\d{2}:\d{2} ")
_LOG_DAY = re.compile(r"^--- \d{4}-\d{2}-\d{2} ---$")


def _strip_log_times(text):
    """A log's text as the messages were written: without the time at the
    start of each line and without the `--- date ---` lines."""
    return "\n".join(_LOG_TIME.sub("", line, count=1)
                     for line in text.split("\n") if not _LOG_DAY.match(line))


class _Logger:
    def __init__(self, prefix):
        os.makedirs(_io(LOG_DIR), exist_ok=True)
        candidate = prefix
        counter = 1
        while _exists(candidate + ".log"):
            counter += 1
            candidate = f"{prefix}_{counter}"
        self.prefix = candidate
        self.path = candidate + ".log"
        self.handle = open(_io(self.path), "a", encoding="utf-8")
        self.day = None

    def log(self, message):
        """Every line in the file starts with the time (rc9, N8 of the rc6
        review: a 22 h run's log must say where the time went); the first line
        with the date too, and a line `--- YYYY-MM-DD ---` when the day changes.
        The console never shows it (`out` prints the message as it is)."""
        now = _log_clock()
        day = now.date()
        lines = []
        if self.day is None:
            first = f"{now:%Y-%m-%d %H:%M:%S} "
        else:
            first = f"{now:%H:%M:%S} "
            if day != self.day:
                lines.append(f"--- {day:%Y-%m-%d} ---")
        self.day = day
        time_text = f"{now:%H:%M:%S} "
        for index, line in enumerate(str(message).split("\n")):
            lines.append((first if index == 0 else time_text) + line)
        self.handle.write("\n".join(lines) + "\n")
        self.handle.flush()

    def out(self, message):
        print(message)
        self.log(message)

    def csv(self, suffix, header, rows):
        path = self.prefix + suffix
        with open(_io(path), "w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.writer(handle)
            writer.writerow(header)
            writer.writerows(rows)
        return path

    def close(self):
        try:
            self.handle.close()
        except OSError:
            pass


def _rename_no_clobber(src, dst):
    """Rename that never replaces: FileExistsError when `dst` is there
    (Windows' rename refuses it; elsewhere a hard link does)."""
    if os.name == "nt":
        os.rename(_io(src), _io(dst))
    else:
        os.link(_io(src), _io(dst))
        os.remove(_io(src))


_RENAME_TRIES_S = 1.5               # how long a rename that another program refuses is tried again


def _patiently(act, src, dst):
    """act(src, dst), a rename: tried again for _RENAME_TRIES_S while another program
    (a virus scanner, an indexer, a viewer) holds one of the two files; most let go within
    a second (v0.14.1). A name that is taken is no such case: FileExistsError at once."""
    until = time.monotonic() + _RENAME_TRIES_S
    while True:
        try:
            return act(src, dst)
        except PermissionError:
            if time.monotonic() >= until:
                raise
            time.sleep(0.1)


def _place_seen(path):
    """(size, mtime_ns, file id) of the file at `path` now, or None when there is none.
    Any other answer raises: "cannot be asked" is never "not there"."""
    try:
        info = os.stat(_io(path), follow_symlinks=False)
    except FileNotFoundError:
        return None
    return info.st_size, info.st_mtime_ns, info.st_ino


def _make_replaceable(path):
    """Windows refuses to replace a read-only file: it is made writable. Returns what puts
    the attribute back (when the replacing fails)."""
    mode = os.stat(_io(path), follow_symlinks=False).st_mode
    if mode & 0o200:
        return lambda: None
    os.chmod(_io(path), mode | 0o200)
    return lambda: os.chmod(_io(path), mode)


@dataclass
class _OldCopy:
    """What a `before_final` did with the file whose name a new copy is about to take
    (v0.14.1). `left`: it is not there any more, the name is empty, and nothing that
    appears there meanwhile is replaced; else it is still there, and the new file takes
    its place in one step (os.replace: there is no moment without either). `undo`: run
    when the new file could not take the name after all."""
    left: bool = True
    undo: object = None


def _moved_aside(used, dst, rel, log):
    """The _OldCopy of the backup file `rel` (at `dst`) moved to `used`: its undo gives it
    its name back."""
    def put_back():
        try:
            _patiently(_rename_no_clobber, used, dst)
        except OSError as exc:
            log.log(f"ERROR PUT BACK {rel}: its new copy could not take the name, and the old one "
                    f"could not take it back ({exc}): it is in {used}")
            return
        log.log(f"PUT BACK {rel}: its new copy could not take the name; the old one has it again")
    return _OldCopy(True, put_back)


def _move_aside(src, target):
    """Move `src` to `target` -- or to 'name (2).ext', 'name (3).ext', ...
    when that name is taken: a file already there is never replaced (two runs
    started in the same second share the stamp of versions\\ and orphans\\,
    T16 of the 261112 sweep). Returns the path used."""
    stem, ext = os.path.splitext(target)
    candidate = target
    for counter in range(2, 10000):
        try:
            _patiently(_rename_no_clobber, src, candidate)
            return candidate
        except FileExistsError:
            candidate = f"{stem} ({counter}){ext}"
    raise FileExistsError(f"no free name next to {target}")


def _move_file_to_versions(dest, stamp, rel, log):
    """Move the backup file at `rel` into the versions folder of this run.
    Returns where it is now."""
    return _move_file_to_store(dest, stamp, rel, log, _VERSIONS_FOLDER, "VERSION")


def _move_file_to_store(dest, stamp, rel, log, folder, word):
    """Move the backup file at `rel` into <CATALOG_FOLDER>\\<folder>\\<stamp>\\<rel>
    (a name taken there: ' (2)', never replaced). Returns where it is now."""
    target = os.path.join(dest, CATALOG_FOLDER, folder, stamp, rel)
    os.makedirs(_io(os.path.dirname(target)), exist_ok=True)
    used = _move_aside(os.path.join(dest, rel), target)
    log.log(f"{word} {rel}"
            + ("" if used == target else f" (kept as {os.path.basename(used)})"))
    return used


def _delete_backup_file(path):
    """Delete one file of the backup for good (Windows refuses a read-only
    one: made writable first). Only for what the keep-days rules allow."""
    try:
        os.remove(_io(path))
    except PermissionError:
        os.chmod(_io(path), os.stat(_io(path)).st_mode | 0o200)
        os.remove(_io(path))


def _move_to_versions(dest, stamp, status, log):
    rel = status.planned.rel
    return _moved_aside(_move_file_to_versions(dest, stamp, rel, log), status.dst, rel, log)


def _handle_old_copy(dest, stamp, status, log, keep_old=None):
    """The destination's old copy of a CHANGED file. It keeps its name until
    the returned callback runs, right before the new file takes that name: a
    copy that fails, or a crash before that, leaves the old copy where it was.
    A different size proves different content: the callback moves it to the
    versions folder. With the same size the callback compares it with the hash
    of the bytes really copied: only a new file identical byte for byte leaves
    the old one out of the versions folder (Capture One rewrites every .cos it
    opens, new date, same bytes). The new file is copied either way.
    `keep_old(dest, stamp, status, log)` keeps an old copy that differs
    (default: the versions folder; the mirror passes its trash) and returns its
    _OldCopy; so does the callback. A file at that place that is not the one read
    here any more (its size, date or id: v0.14.1) is never "the same bytes": it is
    kept too. None there any more: the name is empty."""
    seen = _place_seen(status.dst)
    same_size = seen is not None and seen[0] == status.planned.size
    old_sha256 = _sha256_file(status.dst) if same_size else None

    def before_final(new_sha256):
        now = _place_seen(status.dst)
        if now is None:
            return _OldCopy()
        if old_sha256 is None or new_sha256 != old_sha256 or now != seen:
            return (keep_old or _move_to_versions)(dest, stamp, status, log)
        read_only_again = _make_replaceable(status.dst)
        log.log(f"IDENTICAL {status.planned.rel} (old copy not kept in versions)")
        return _OldCopy(False, read_only_again)

    return before_final


# ---- What the backup sets aside, and for how long (261126, topic keep-days) -----------
# Three kinds leave the backup's tree: `versions` (the old copy of a changed file, a
# JXL group undone or made again, the JXL of an older version), `originals` (a TIFF
# copy its JXL replaced) and, in the mirror only, `removed` (gone from the source).
# Each has a folder per run (<CATALOG_FOLDER>\<store>\<stamp>\<rel>) and its days.
_VERSIONS_FOLDER = "versions"           # under CATALOG_FOLDER (its name never changed)
_STAMP_NAME = re.compile(r"[0-9]{6}_[0-9]{6}")    # a run folder: the stamp of the run, YYMMDD_HHMMSS
_KEEP_SETTING = {"versions": "VERSIONS_KEEP_DAYS", "originals": "ORIGINALS_KEEP_DAYS"}
_NEVER = "never"


def _keep_days_arg(text):
    """The value of a --*-keep-days option: a whole number of days, 0 or more,
    or `never` (None). Anything else is refused (argparse: exit 2)."""
    value = str(text).strip()
    if value.casefold() == _NEVER:
        return None
    if value and value.isascii() and value.isdigit():
        return int(value)
    raise argparse.ArgumentTypeError(
        f"must be a whole number of days, 0 or more, or {_NEVER} (not {text!r})")


def _keep_days_text(days):
    """What a *_KEEP_DAYS value is on a command line: N, or `never`."""
    return _NEVER if days is None else str(days)


def _keep_days_problem(name, value):
    """Why a *_KEEP_DAYS setting cannot be used, or None (None = never)."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return (f"{name} must be a whole number of days, 0 or more, or None (never) "
                f"(it is {value!r})")
    return None


def _plain_name_problem(name, value, reserved):
    """Why a folder setting under CATALOG_FOLDER is not one plain name of its
    own, or None."""
    text = value.strip() if isinstance(value, str) else ""
    if (not text or text != value or text in (".", "..")
            or any(char in text for char in "\\/:%") or text.casefold() in reserved):
        return (f"{name} must be one plain name, not one of the backup's other folders "
                f"or files, not {value!r}")
    return None


def _reserved_names(resume=True):
    """The names under CATALOG_FOLDER that are taken: what a store folder can
    never be called. `resume=False`: without RESUME_FILE's own two (what
    RESUME_FILE itself can never be called)."""
    names = {_VERSIONS_FOLDER, ORPHANS_FOLDER.casefold(), TOOLS_FOLDER.casefold(),
             BACKUP_ID_FILE.casefold(), _OLD_WORK_FOLDER.casefold(), "catalog.sqlite",
             "catalog.sqlite-journal"}
    if resume and isinstance(RESUME_FILE, str):     # a wrong setting gives its own message
        names |= {RESUME_FILE.casefold(), (RESUME_FILE + TEMP_SUFFIX).casefold()}
    return names


def _store_settings_errors():
    """The keep-days settings, ORIGINALS_FOLDER and the resume settings of
    this script: refused before anything is read (exit 2)."""
    mirror_folders = {str(store.folder).casefold() for store in _mirror_stores()}
    errors = [problem for problem in (
        _keep_days_problem("VERSIONS_KEEP_DAYS", VERSIONS_KEEP_DAYS),
        _keep_days_problem("ORIGINALS_KEEP_DAYS", ORIGINALS_KEEP_DAYS),
        _plain_name_problem("ORIGINALS_FOLDER", ORIGINALS_FOLDER,
                            _reserved_names() | mirror_folders),
        _plain_name_problem("RESUME_FILE", RESUME_FILE,
                            _reserved_names(resume=False) | mirror_folders
                            | {str(ORIGINALS_FOLDER).casefold()}))
        if problem]
    if not isinstance(SAVE_RESUME_PLAN, bool):
        errors.append(f"SAVE_RESUME_PLAN must be True or False (it is {SAVE_RESUME_PLAN!r})")
    if (isinstance(RESUME_MAX_DAYS, bool) or not isinstance(RESUME_MAX_DAYS, int)
            or RESUME_MAX_DAYS < 0):
        errors.append(f"RESUME_MAX_DAYS must be a whole number of days, 0 or more "
                      f"(it is {RESUME_MAX_DAYS!r})")
    return errors


@dataclass
class _Store:
    kind: str           # versions | originals | removed
    label: str          # what the screen calls it
    folder: str         # its name under CATALOG_FOLDER
    days: object        # whole days, or None (never)
    owner: str          # "backup" or "mirror": the runs that delete in it


def _backup_stores(args=None):
    """The normal backup's stores, with this run's days (its options, else
    the settings)."""
    versions = getattr(args, "versions_keep_days", VERSIONS_KEEP_DAYS) if args else VERSIONS_KEEP_DAYS
    originals = (getattr(args, "originals_keep_days", ORIGINALS_KEEP_DAYS) if args
                 else ORIGINALS_KEEP_DAYS)
    return [_Store("versions", "old versions", _VERSIONS_FOLDER, versions, "backup"),
            _Store("originals", "TIFF originals", ORIGINALS_FOLDER, originals, "backup")]


def _mirror_stores():
    """The mirror's stores as mirror_backup.py names them, with its settings
    (the normal backup lists them -- the same disk -- and never deletes in
    them); [] when that script cannot be read."""
    try:
        import mirror_backup
        return list(mirror_backup.stores())
    except Exception:
        return []


@dataclass
class _StoreRun:
    name: str           # the stamp of the run that filled it: YYMMDD_HHMMSS
    path: str
    when: datetime
    files: int = 0
    nbytes: int = 0
    links: int = 0      # links/junctions inside: never followed, never removed
    folders: object = None      # collections.Counter: where (the folder of a file) -> files
    folder_bytes: object = None


@dataclass
class _StoreScan:
    store: _Store
    runs: list          # _StoreRun, oldest first
    foreign: list       # paths in the store that no run made (never touched)
    problem: str        # why it cannot be used, or None
    owned: bool         # this run deletes in it (by age, or when space is short)
    exists: bool = False


def _store_root(dest, folder):
    return os.path.join(dest, CATALOG_FOLDER, folder)


def _store_problem(dest, folder):
    """Why the backup's own folder or one of its stores cannot be used, or
    None. Each must be where it says, by its real path: a junction planted
    there would lead a move or a delete into another place -- a source even."""
    real_dest = _real(dest)
    for rel in (CATALOG_FOLDER, os.path.join(CATALOG_FOLDER, folder)):
        path = os.path.join(dest, rel)
        try:
            present = os.path.lexists(_io(path))
        except (OSError, ValueError):
            present = False
        if not present:
            continue
        real = _real(path)
        expected = os.path.join(real_dest, rel)
        if os.path.normcase(real).rstrip("\\/") != os.path.normcase(expected).rstrip("\\/"):
            return f"{path} leads somewhere else ({real}): it is not used"
    return None


def _scan_tree(root):
    """([(path relative to root, size)], [links], problems) of a folder:
    links and junctions are never followed."""
    files, links, problems = [], [], 0
    stack = [root]
    while stack:
        folder = stack.pop()
        try:
            with os.scandir(_io(folder)) as listing:
                entries = list(listing)
        except OSError:
            problems += 1
            continue
        for entry in entries:
            path = os.path.join(folder, entry.name)
            try:
                if entry.is_symlink() or entry.is_junction():
                    links.append(path)
                elif entry.is_dir(follow_symlinks=False):
                    stack.append(path)
                else:
                    files.append((os.path.relpath(path, root),
                                  entry.stat(follow_symlinks=False).st_size))
            except OSError:
                problems += 1
    return files, links, problems


def _store_group(rel):
    """The folder of a file in a run folder (a table cuts it in the middle)."""
    return os.path.dirname(rel.replace("/", "\\")) or "(the backup's own root)"


def _store_runs(dest, folder):
    """(runs, foreign, problem): the run folders of a store, oldest first;
    the paths in it that no run made (never touched); why it cannot be read.
    A run folder is named like a stamp (YYMMDD_HHMMSS) and nothing else: two
    runs of one second share it (_move_aside names a FILE ' (2)', never a run
    folder)."""
    root = _store_root(dest, folder)
    runs, foreign = [], []
    try:
        with os.scandir(_io(root)) as listing:
            entries = list(listing)
    except FileNotFoundError:
        return runs, foreign, None
    except OSError as exc:
        return runs, foreign, f"{root} cannot be read ({exc.strerror or exc})"
    for entry in entries:
        path = os.path.join(root, entry.name)
        when = None
        try:
            plain = (not (entry.is_symlink() or entry.is_junction())
                     and entry.is_dir(follow_symlinks=False))
        except OSError:
            plain = False
        if plain and _STAMP_NAME.fullmatch(entry.name):
            try:
                when = datetime.strptime(entry.name, "%y%m%d_%H%M%S")
            except ValueError:
                when = None
        if when is None:
            foreign.append(path)
            continue
        files, links, _problems = _scan_tree(path)
        folders = collections.Counter()
        folder_bytes = collections.Counter()
        for rel, size in files:
            folders[_store_group(rel)] += 1
            folder_bytes[_store_group(rel)] += size
        runs.append(_StoreRun(entry.name, path, when, len(files),
                              sum(size for _rel, size in files), len(links), folders,
                              folder_bytes))
    runs.sort(key=lambda run: (run.when, run.name))
    return runs, foreign, None


def _scan_stores(dest, owned, others=()):
    """One _StoreScan per store: the ones this run owns, then the others it
    only shows (the same disk)."""
    scans = []
    for stores, is_owned in ((owned, True), (others, False)):
        for store in stores:
            problem = _store_problem(dest, store.folder)
            runs, foreign = [], []
            exists = False
            if problem is None:
                runs, foreign, problem = _store_runs(dest, store.folder)
                try:
                    exists = os.path.isdir(_io(_store_root(dest, store.folder)))
                except (OSError, ValueError):
                    exists = False
            else:
                exists = True
            scans.append(_StoreScan(store, runs, foreign, problem, is_owned, exists))
    return scans


def _expired_runs(scan, now=None):
    """The run folders of a store past its days, by their DAY (the first run
    on or after that day deletes them, at any hour); none for `never`."""
    days = scan.store.days
    if scan.problem or days is None:
        return []
    today = (now or datetime.now()).date()
    return [run for run in scan.runs if (today - run.when.date()).days >= days]


def _leave_deletes(statuses, args, kinds, log):
    """0 days and nobody there (v0.14.1, after the check of round PB-3a): the files whose old
    copy would have to be deleted (`kinds`: the stores of 0 days) are left as they are, each
    named, and the rest of the run goes on: a changed photo must not keep the new ones out
    of the backup. Returns (statuses, their names)."""
    result, left = [], []
    why = "its old copy would have to be deleted (0 days), and that needs a person"
    for status in statuses:
        replaced = ("originals" if status.planned.convert != JPEG_CONVERT else "versions") \
            if status.planned.convert and status.replaces else None
        rest = len(status.old_outputs) > len(status.gone)
        if _will_copy(status, args) and (
                "versions" in kinds and (status.status == ST_CHANGED and not status.planned.convert
                                         or status.planned.convert and rest) or replaced in kinds):
            status = _replace_fields(status, held=why)
        elif status.status == ST_UP_TO_DATE and replaced in kinds:
            status = _replace_fields(status, replaces=None)     # the JXL is there; its copy stays too
        elif status.undoes and "versions" in kinds and _plain_copy_coming(status, args) and (
                not status.undo_older or _older_leaves(status, args)):
            status = _replace_fields(status, undoes=())         # the plain copy comes; its JXL stays
        else:
            result.append(status)
            continue
        left.append(_own_rel(status.planned))
        log.log(f"LEFT (0 DAYS) {left[-1]}: {why}")
        result.append(status)
    return result, left


def _zero_day_runs(scan, expired=None):
    """The run folders of a store that go only because their days are 0 --
    what is already kept there, deleted at the next run: never without the
    typed number (SF1 of the review 261126). Empty ones need nobody."""
    runs = _expired_runs(scan) if expired is None else expired
    if scan.store.days != 0:
        return []
    return [run for run in runs if run.files]


def _expiry_text(run, days, at_next="at the next run"):
    """When a run folder is deleted, in words."""
    if days is None:
        return "only when space is short"
    until = run.when + timedelta(days=days)
    left = (until.date() - datetime.now().date()).days
    if days == 0 or left <= 0:
        return at_next
    return f"{until:%Y-%m-%d} (in {left} day{'s' if left != 1 else ''})"


def _days_text(days):
    if days is None:
        return "never"
    if days == 0:
        return "0 (at once)"
    return f"{days} day{'s' if days != 1 else ''}"


def _purge_store_run(run, dest, folder, log, catalog=None):
    """Delete one run folder of a store for good: (files, bytes, problems).
    Only what is inside that run's folder, by its real path; a link or
    junction inside is left where it is and never followed. The `originals`
    row of each file deleted goes with it (`catalog`). A catalog that cannot
    be written (locked by another program) stops the deletion there: what was
    deleted is counted, the rest stays, `catalog.write_failed` says why and
    the callers delete no further run folder (SF6 of the review 261126)."""
    expected = os.path.join(_real(dest), CATALOG_FOLDER, folder, run.name)
    real = _real(run.path)
    if (not _STAMP_NAME.fullmatch(run.name)
            or os.path.normcase(real).rstrip("\\/") != os.path.normcase(expected).rstrip("\\/")):
        log.log(f"ERROR {folder} {run.path}: it leads somewhere else ({real}); not touched")
        return 0, 0, 1
    if catalog is not None and getattr(catalog, "write_failed", None):
        log.log(f"NOT PURGED {folder} {run.path}: the catalog could not be written")
        return 0, 0, 0
    counts = [0, 0, 0]
    stopped = []

    def purge(path_folder):
        try:
            with os.scandir(_io(path_folder)) as listing:
                entries = list(listing)
        except OSError as exc:
            log.log(f"ERROR {folder} {path_folder}: {exc}")
            counts[2] += 1
            return
        for entry in entries:
            if stopped:
                return
            path = os.path.join(path_folder, entry.name)
            try:
                if entry.is_symlink() or entry.is_junction():
                    # left where it is, never followed; not a problem of each
                    # later run either (finding 8 of the rc1 review)
                    log.log(f"LINK left in {folder}: {path} (never followed)")
                elif entry.is_dir(follow_symlinks=False):
                    purge(path)
                    if stopped:
                        return
                    try:
                        os.rmdir(_io(path))
                    except OSError:
                        pass
                else:
                    size = entry.stat(follow_symlinks=False).st_size
                    # the file and its `originals` row go together: Ctrl+C waits
                    # for both (rc9, 3b: a row of a deleted file was left)
                    with _ctrl_c_after():
                        _delete_backup_file(path)
                        counts[0] += 1
                        counts[1] += size
                        if catalog is not None:
                            try:
                                catalog.forget_original(os.path.relpath(path, dest))
                            except sqlite3.Error as exc:
                                catalog.write_failed = str(exc)
                                log.log(f"ERROR {folder}: the catalog could not be written "
                                        f"({exc}) after deleting {path}; the deletion stops "
                                        f"there, the rest stays")
                                counts[2] += 1
                                stopped.append(True)
                                return
            except OSError as exc:
                log.log(f"ERROR {folder} {path}: {exc}")
                counts[2] += 1

    purge(run.path)
    try:
        os.rmdir(_io(run.path))
    except OSError:
        pass
    log.log(f"PURGED {os.path.join(CATALOG_FOLDER, folder, run.name)}: {counts[0]} files / "
            f"{_gb(counts[1])}" + (f", {counts[2]} problems" if counts[2] else ""))
    return tuple(counts)


def _typed_confirmation(lines, count, log):
    """True only when the person types `count` (dots, commas and spaces are
    ignored): a number that changes every time cannot be typed from habit, and
    reading it is reading how much is at stake. Anything else -- Enter, 'y',
    a closed console -- is a no."""
    for line in lines:
        print(line)
    try:
        answer = input(f"To go on, type {count} and press Enter (anything else cancels): ")
    except (EOFError, KeyboardInterrupt):
        print()
        answer = ""
    ok = count > 0 and re.sub(r"[\s.,]", "", answer) == str(count)
    log.log(f"CONFIRMATION {'given' if ok else 'refused'} ({count} files): "
            + " ".join(line.strip() for line in lines if line.strip()))
    return ok


def _set_aside_counts(statuses, args, dest=None):
    """{kind: files} this run would set aside (at most: an old copy found
    identical to the new one stays nowhere; a JPEG copy proven by its JXL is
    deleted): the old copies of changed files, the JXL groups undone or made
    again, the TIFF copies a JXL replaces. A JXL that is not there is not counted
    (rc14): of a group made again it is known (`gone`), of one undone the disk is
    asked when `dest` is given (else counted)."""
    counts = collections.Counter()
    for status in statuses:
        copying = _will_copy(status, args)
        if status.status == ST_CHANGED and copying and not status.planned.convert:
            counts["versions"] += 1
        if status.planned.convert and copying:
            counts["versions"] += len(status.old_outputs) - len(status.gone)
        if status.undoes and _plain_copy_coming(status, args):
            if not status.undo_older or _older_leaves(status, args):
                counts["versions"] += sum(
                    1 for rel in status.undoes if dest is None
                    or _group_file_state(os.path.join(dest, rel)) != "gone")
        if status.planned.convert and status.replaces and (
                status.status == ST_UP_TO_DATE or copying):
            counts["originals" if status.planned.convert != JPEG_CONVERT else "versions"] += 1
    return counts


def _next_deletion_text(runs, days, dry_run=False):
    """When the first of these run folders is deleted, in words."""
    at_next = "at the next real run" if dry_run else "at this run"
    if days is None:
        return "only when space is short"
    if not runs:
        return "at once (0 days)" if days == 0 else "-"
    if days == 0:
        # a run folder stamped after today (a clock that was ahead) is never
        # deleted by age: not "now" (N2 of the final review 261126)
        today = datetime.now().date()
        if not any(run.when.date() <= today for run in runs):
            return "not yet: dated after today"
        return f"{at_next}, after the typed number of files"
    return _expiry_text(min(runs, key=lambda run: run.when), days, at_next)


def _store_line_text(scan, dry_run=False):
    """One row of the space block: label | files | size | kept | next deletion."""
    store = scan.store
    files = sum(run.files for run in scan.runs)
    nbytes = sum(run.nbytes for run in scan.runs)
    label = _room_label(scan)
    if scan.problem:
        return [f"    {label:<30}{_num(files):>9}{_gb(nbytes):>11}   {_days_text(store.days):<14} "
                f"CANNOT BE USED: {scan.problem}"]
    nxt = _next_deletion_text(scan.runs, store.days, dry_run)
    return [f"    {label:<30}{_num(files):>9}{_gb(nbytes):>11}   {_days_text(store.days):<14} {nxt}"]


def _space_block_lines(dest, free, needed, margin, scans, dry_run=False, owner="backup"):
    """The block next to the Space line of every run (261126): what the
    backup holds set aside, how long, and what deleting each would free."""
    shown = [scan for scan in scans if scan.exists]
    if not shown:
        return []
    drive = os.path.splitdrive(dest)[0] or dest
    lines = ["", f"Space on {drive}   free {_gb(free)}   this run needs {_gb(needed)}   "
                 f"margin {_gb(margin)}",
             f"  {'set aside in the backup':<32}{'files':>9}{'size':>11}   {'kept':<14} next deletion"]
    for scan in shown:
        lines += _store_line_text(scan, dry_run)
    expiring = [(scan, run) for scan in shown if scan.owned for run in _expired_runs(scan)]
    if expiring:
        by_store = collections.OrderedDict()
        for scan, run in expiring:
            by_store.setdefault(_room_label(scan), []).append(run)
        parts = []
        for label, runs in by_store.items():
            days = sorted({_day_text(run.when) for run in runs})
            count = sum(run.files for run in runs)
            parts.append(f"{_num(count)} file{'' if count == 1 else 's'} "
                         f"({_gb(sum(run.nbytes for run in runs))}) of {label} (taken out on "
                         f"{days[0] if len(days) == 1 else days[0] + ' to ' + days[-1]})")
        lines.append(f"  expire in this run{' (not in a dry-run)' if dry_run else ''}: "
                     + "; ".join(parts))
    with_content = [scan for scan in shown if any(run.nbytes or run.files for run in scan.runs)]
    if with_content:
        parts = [f"{_room_label(scan)} {_gb(free + sum(run.nbytes for run in scan.runs))}"
                 for scan in with_content]
        total = free + sum(run.nbytes for scan in with_content for run in scan.runs)
        lines.append("  free after deleting: " + " · ".join(parts) + f" · all {_gb(total)}")
    return lines


def _day_text(moment):
    return moment.strftime("%Y-%m-%d")


@dataclass
class _RoomOption:
    label: str
    scan: object
    runs: list
    files: int
    nbytes: int
    enough: bool


def _room_options(scans, missing):
    """What could be deleted for good to make room, the least first: for each
    store this run owns that holds something (its runs that do not expire
    anyway), its oldest run folders enough for what is missing (when that store
    alone can cover it), and all of it."""
    options = []
    for scan in scans:
        if not scan.owned or scan.problem:
            continue
        expired = {run.name for run in _expired_runs(scan)}
        runs = [run for run in scan.runs if run.name not in expired]
        if not runs or not sum(run.nbytes + run.files for run in runs):
            continue
        label = _room_label(scan)
        oldest, total = [], 0
        for run in runs:
            oldest.append(run)
            total += run.nbytes
            if total >= missing:
                break
        if total >= missing and len(oldest) < len(runs):
            first, last = _day_text(oldest[0].when), _day_text(oldest[-1].when)
            days = first if first == last else f"{first} to {last}"
            options.append(_RoomOption(f"{label}: the oldest ({days})", scan, oldest,
                                       sum(run.files for run in oldest), total, True))
        whole = sum(run.nbytes for run in runs)
        options.append(_RoomOption(f"{label}: all of it", scan, runs,
                                   sum(run.files for run in runs), whole, whole >= missing))
    options.sort(key=lambda option: (option.nbytes, option.files))
    return options


def _room_label(scan):
    if scan.store.owner == "mirror":
        return "mirror trash" if scan.store.kind == "removed" else f"mirror trash: {scan.store.label}"
    return scan.store.label


def _room_lines(options, missing, free, drive, who="the backup"):
    lines = ["", f"  !! NOT ENOUGH SPACE on {drive} - {_gb(missing)} missing."]
    if not options:
        lines.append("     Nothing is set aside in the backup that could make room.")
        return lines
    lines.append(f"     It fits if {who} deletes these FOR GOOD (no way back):")
    recommended = next((index for index, option in enumerate(options, 1) if option.enough), None)
    for index, option in enumerate(options, 1):
        mark = ("  <- recommended" if index == recommended
                else "" if option.enough else "  (not enough alone)")
        lines.append(f"       {index}) {option.label:<44}{_num(option.files):>9} files"
                     f"{_gb(option.nbytes):>10}   free after {_gb(free + option.nbytes)}{mark}")
    lines.append("       Enter) cancel: nothing changes")
    return lines


def _choose_room(options, missing, log):
    """Ask which options to delete for good (several: "1 3"; two of one store:
    the larger), then the typed number of files. Returns the chosen options,
    or (None, why) when nothing is to be deleted."""
    try:
        answer = input('Choose one or more (e.g. "1 3"), Enter = cancel: ')
    except (EOFError, KeyboardInterrupt):
        print()
        answer = ""
    tokens = answer.split()
    if not tokens:
        return None, "nothing was chosen to make room"
    if not all(token.isascii() and token.isdigit() and 1 <= int(token) <= len(options)
               for token in tokens):
        return None, f"{answer.strip()!r} is not a list of the numbers shown"
    chosen = {}
    for token in tokens:
        option = options[int(token) - 1]
        key = (option.scan.store.owner, option.scan.store.folder)
        if key not in chosen or option.nbytes > chosen[key].nbytes:
            chosen[key] = option            # two options of one store: the larger wins
    picked = list(chosen.values())
    files = sum(option.files for option in picked)
    nbytes = sum(option.nbytes for option in picked)
    if nbytes < missing:
        return None, (f"what was chosen frees {_gb(nbytes)}, and {_gb(missing)} is missing: "
                      f"nothing was deleted")
    names = "; ".join(f"{option.label} ({_num(option.files)} files, {_gb(option.nbytes)})"
                      for option in picked)
    sentence = (f"Everything in: {names} will be deleted and can NOT be recovered later. "
                f"Are you sure?")
    lines = ["", "!! DELETE FOR GOOD"] + [f" {line}" for line in _wrap_text(sentence, 78)]
    if not _typed_confirmation(lines, files, log):
        return None, "deleting for good to make room was not confirmed"
    log.log(f"FREE SPACE chosen: {names}")
    return picked, None


def _wrap_text(text, width):
    import textwrap
    return textwrap.wrap(text, width=width, break_long_words=False, break_on_hyphens=False)


class _SourceRead:
    """One source file, read once and hashed as it is read. `digest` and
    `stat0` are set when the iteration ends; a file that changed meanwhile
    raises instead of ending."""

    def __init__(self, planned):
        self.planned = planned
        self.digest = None
        self.stat0 = None

    def __iter__(self):
        stat0 = os.stat(_io(self.planned.src), follow_symlinks=False)
        hasher = hashlib.sha256()
        with open(_io(self.planned.src), "rb") as handle:
            for chunk in _read_chunks(handle):
                hasher.update(chunk)
                yield chunk
        stat1 = os.stat(_io(self.planned.src), follow_symlinks=False)
        if (stat1.st_size, stat1.st_mtime_ns) != (stat0.st_size, stat0.st_mtime_ns):
            raise RuntimeError("source changed during copy")
        self.digest = hasher.hexdigest()
        self.stat0 = stat0

    def drain(self):
        """Nothing is queued for a file read directly."""


class _StreamedSource:
    """A file's chunks coming out of _ReadAhead, in the order they were read."""

    def __init__(self, read_ahead, planned):
        self._read_ahead = read_ahead
        self.planned = planned
        self.digest = None
        self.stat0 = None
        self._finished = False

    def _next_item(self):
        """The next queued item of this file; marks the file finished at its last."""
        item = self._read_ahead.take()
        if item[0] != "chunk":
            self._finished = True
        return item

    def __iter__(self):
        while not self._finished:
            item = self._next_item()
            if item[0] == "chunk":
                yield item[1]
            elif item[0] == "error":
                raise item[1]
            elif item[1] is not self.planned:
                raise RuntimeError("read-ahead out of step with the copy")
            else:
                self.digest, self.stat0 = item[2], item[3]

    def drain(self):
        """Discard what is left of this file, so the next one starts at its own data."""
        while not self._finished:
            self._next_item()


class _ReadAhead:
    """Reads the source files on a thread of its own, up to `capacity` bytes
    ahead, so the source disk works while the destination disk is busy. The
    files come out in the order of `planned_files`: take exactly one
    next_source() per file and drain() it."""

    def __init__(self, planned_files, capacity):
        self._planned_files = planned_files
        self._capacity = capacity
        self._items = collections.deque()
        self._bytes = 0
        self._stopping = False
        self._condition = threading.Condition()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _put(self, item, size=0):
        with self._condition:
            while (not self._stopping and self._bytes
                   and self._bytes + size > self._capacity):
                self._condition.wait(0.2)
            if self._stopping:
                return False
            self._items.append((item, size))
            self._bytes += size
            self._condition.notify_all()
            return True

    def _run(self):
        for planned in self._planned_files:
            source = _SourceRead(planned)
            try:
                for chunk in source:
                    if not self._put(("chunk", chunk), len(chunk)):
                        return
            except Exception as exc:
                if not self._put(("error", exc)):
                    return
                continue
            if not self._put(("end", planned, source.digest, source.stat0)):
                return

    def next_source(self, planned):
        return _StreamedSource(self, planned)

    def take(self):
        with self._condition:
            # A timed wait: Ctrl+C reaches a wait on Windows only when it ends.
            while not self._items:
                if not self._thread.is_alive():
                    return ("error", RuntimeError("the read-ahead thread stopped"))
                self._condition.wait(0.2)
            item, size = self._items.popleft()
            self._bytes -= size
            self._condition.notify_all()
            return item

    def close(self):
        with self._condition:
            self._stopping = True
            self._condition.notify_all()
        self._thread.join(5)


def _delete_temp(tmp):
    """Remove one of our own temp files. The copied attributes can make a temp
    read-only, and a crash can leave that temp behind: Windows refuses to
    remove it until it is writable again."""
    try:
        os.remove(_io(tmp))
    except PermissionError:
        os.chmod(_io(tmp), os.stat(_io(tmp)).st_mode | 0o200)
        os.remove(_io(tmp))


def _remove_temp(tmp):
    try:
        if _exists(tmp):
            _delete_temp(tmp)
    except OSError:
        pass


def _remove_temps(temps, log):
    """Our own temp files after a Ctrl+C: one that another program holds for a moment (a
    virus scanner that has just seen it) is tried again, _RENAME_TRIES_S for all of them
    together; one that stays is named (the next run writes over it)."""
    until = time.monotonic() + _RENAME_TRIES_S
    left = list(temps)
    while True:
        for tmp in left:
            _remove_temp(tmp)
        left = [tmp for tmp in left if _exists(tmp)]
        if not left or time.monotonic() >= until:
            break
        time.sleep(0.1)
    for tmp in left:
        log.log(f"TEMP FILE LEFT {tmp}: another program holds it; the next run writes over it")


def _dest_accepts_writes(dest):
    """None when the destination still takes a write, else why not. Writes one
    file of our own (TEMP_SUFFIX, inside CATALOG_FOLDER), waits until it is on
    the disk and removes it: the only file this test ever touches."""
    probe = os.path.join(os.path.abspath(dest), CATALOG_FOLDER,
                         f"dest_check_{os.getpid()}{TEMP_SUFFIX}")
    try:
        os.makedirs(_io(os.path.dirname(probe)), exist_ok=True)
        with open(_io(probe), "wb") as handle:
            handle.write(b"photo-backup destination check")
            handle.flush()
            os.fsync(handle.fileno())
        os.remove(_io(probe))
    except OSError as exc:
        _remove_temp(probe)
        return exc.strerror or str(exc)
    return None


def _write_temp(planned, tmp, source, flush):
    """Write `source` to the temp file; `flush` waits until it is on the disk."""
    if _exists(tmp):
        _delete_temp(tmp)
    with open(_io(tmp), "xb") as handle:
        for chunk in source:
            handle.write(chunk)
        if flush:
            handle.flush()
            os.fsync(handle.fileno())


def _flush_temp(tmp):
    """Wait until a temp file written without `flush` is on the disk. Must run
    before _finish_temp: the copied attributes can make the file read-only."""
    with open(_io(tmp), "r+b") as handle:
        os.fsync(handle.fileno())


def _flush_error(tmp):
    """_flush_temp for a thread pool: the error comes back as a value."""
    try:
        _flush_temp(tmp)
    except Exception as exc:
        return exc
    return None


class _PlaceTaken(FileExistsError):
    """A file appeared at a place that was empty (v0.14.1): another program's, or the copy
    of a second run. It stays as it is."""


def _finish_temp(planned, tmp, dst, verify, digest, stat0, expected_sha256=None, no_clobber=False,
                 before_final=None, mtime_ns=None, landed=None):
    """Verify a temp file already on the disk, then give it its final name (_land_temp).
    before_final(digest) runs last, right before that name is given: what it did
    with the file that has the name (_OldCopy; None = it is there, replace it).
    `mtime_ns`: the date these bytes are known to have (the restore: the
    catalog's, when the backup's disk could only keep it rounded).
    `landed(digest, size, mtime_ns)`: the row, written with the name."""
    if expected_sha256 is not None and digest != expected_sha256:
        raise RuntimeError("content differs from the catalog sha256 (backup copy corrupt?)")
    shutil.copystat(_io(planned.src), _io(tmp))
    # The dates of the bytes really copied (stat0), not of the source as it is
    # now: a file edited after it was read keeps its old date here, so the next
    # run sees it as CHANGED instead of trusting old bytes under a new date.
    os.utime(_io(tmp), ns=(stat0.st_atime_ns,
                           stat0.st_mtime_ns if mtime_ns is None else mtime_ns))
    if verify == "size":
        if os.stat(_io(tmp)).st_size != stat0.st_size:
            raise RuntimeError("size mismatch after copy")
    elif verify == "hash":
        if _sha256_file(tmp) != digest:
            raise RuntimeError("hash mismatch after copy")
    return _land_temp(tmp, dst, (digest, stat0.st_size, stat0.st_mtime_ns), no_clobber,
                      before_final, landed)


def _land_temp(tmp, dst, result, no_clobber=False, before_final=None, landed=None):
    """The last step of a copy (v0.14.1), some milliseconds: the old copy leaves
    (`before_final`), the new file takes the name, its row is written (`landed`). The three go
    together: Ctrl+C waits for them (_ctrl_c_after), so a stop never leaves a finished
    file without its row. Before the old copy leaves, the temp file is renamed onto itself:
    Windows refuses that while another program holds it in a way that would refuse the real
    rename too, so such a file is met while the old copy still has its name (up to
    _RENAME_TRIES_S of tries; Ctrl+C works there). A last rename that fails all the same gives
    the old copy its name back. A name that is empty -- there was no file (`no_clobber`), or
    the old copy has just left -- is taken only while it is empty (_PlaceTaken)."""
    if before_final is not None:
        try:
            _patiently(os.rename, _io(tmp), _io(tmp))
        except PermissionError:
            raise
        except OSError:                 # a file system that cannot: nothing learned
            pass
    with _ctrl_c_after():
        old = before_final(result[0]) if before_final is not None else None
        empty = no_clobber or (isinstance(old, _OldCopy) and old.left)
        try:
            if empty:
                # Atomic "only if absent": Windows' rename refuses an existing
                # target; elsewhere a hard link does (rename would overwrite).
                _patiently(_rename_no_clobber, tmp, dst)
            else:
                _patiently(os.replace, _io(tmp), _io(dst))
        except BaseException as exc:
            if isinstance(old, _OldCopy) and old.undo is not None:
                with contextlib.suppress(OSError, sqlite3.Error):   # `exc` says why it failed
                    old.undo()
            if empty and isinstance(exc, FileExistsError):
                raise _PlaceTaken(exc.errno, "a file appeared at its place during the run; that "
                                             "file stays as it is", dst) from exc
            raise
        if landed is not None:
            landed(*result)
    return result


def _copy_file(planned, dst, verify, expected_sha256=None, no_clobber=False, source=None,
               before_final=None, mtime_ns=None, landed=None):
    """Copy to a temp file next to `dst`, verify, then move it into place.
    no_clobber: a `dst` that exists at that last step is never replaced
    (FileExistsError, nothing written) -- the restore's rule. `source`: where
    the data comes from (default: read the file here). `mtime_ns`, `landed`: see
    _finish_temp."""
    tmp = dst + TEMP_SUFFIX
    os.makedirs(_io(os.path.dirname(dst)), exist_ok=True)
    source = _SourceRead(planned) if source is None else source
    try:
        _write_temp(planned, tmp, source, True)
        return _finish_temp(planned, tmp, dst, verify, source.digest, source.stat0,
                            expected_sha256, no_clobber, before_final, mtime_ns, landed)
    except BaseException:
        _remove_temp(tmp)
        raise


@dataclass
class _PendingCopy:
    """A small file written to its temp name, waiting for its batch's flush."""
    status: object
    tmp: str
    source: object
    before_final: object = None


def _checked_old_copy(status, source, before_final, args):
    """`before_final` after _refuse_shrunk of the bytes that were really read."""
    def checked(new_sha256):
        _refuse_shrunk(status, source.stat0.st_size, args)
        return before_final(new_sha256)
    return checked


def _stage_small_file(status, source, before_final=None):
    """Write a small file to its temp name without waiting for the disk."""
    tmp = status.dst + TEMP_SUFFIX
    os.makedirs(_io(os.path.dirname(status.dst)), exist_ok=True)
    try:
        _write_temp(status.planned, tmp, source, False)
    except BaseException:
        _remove_temp(tmp)
        raise
    return _PendingCopy(status, tmp, source, before_final)


def _auto_updated(status, args):
    """A changed edit-settings/sidecar file that is updated without --update-changed."""
    return (status.status == ST_CHANGED and args.auto_update
            and os.path.splitext(status.planned.rel)[1].casefold() in AUTO_UPDATE_EXTENSIONS)


def _plain_copy_coming(status, args):
    """Whether the plain copy of a file will be in the backup after this run:
    there already, copied, or put back from originals\\ (rc9)."""
    return (status.status == ST_UP_TO_DATE or _will_copy(status, args)
            or bool(getattr(status, "from_original", None)))


def _will_copy(status, args):
    if status.status == ST_UP_TO_DATE:  # nearly every file, asked several times a run
        return False
    if getattr(status, "held", None):
        return False                    # left as it is in this run (S5 of the review 261126)
    if getattr(status, "from_original", None):
        return False                    # renamed back from originals\, not copied (rc9)
    if status.status == ST_NEW:
        return True
    if status.status == ST_CHANGED and getattr(status, "reconvert", False):
        return True                     # --reconvert-older is the owner's consent
    if status.status == ST_CHANGED and getattr(status, "broken", None):
        return True                     # gone, or not its row's: nothing sound to protect
    return status.status == ST_CHANGED and (_answered_yes(status, args)
                                            or _auto_updated(status, args))


# args.changed: the answer about the photos that changed on the source (v0.14.1). None =
# nobody said; "odd" is never given: far too many changed, and no person was there
# ("always": as "replace", for the photos with a new date only: what the menu sends for an
# answer that was given for later)
CHANGED_ANSWERS = ("ask", "replace", "always", "keep")
_CHANGED_ODD = "odd"


def _answered_yes(status, args):
    """Whether a CHANGED file may be replaced in this run. `--changed replace` (what a "yes"
    means) covers what changed on the source, and nothing else: a JXL whose photo is the same
    and only the profile differs (`settings_only`) is made again by --update-changed alone,
    and a "yes, replace my 12 photos" never makes thousands of TIFFs again. A "no", or far
    too many changes with nobody there, holds against --update-changed too."""
    if status.settings_only:
        return args.update_changed
    answer = getattr(args, "changed", None)
    if (answer in ("keep", _CHANGED_ODD) or not _smaller_allowed(status, args)
            or not _undated_allowed(status, args)):
        return False
    return args.update_changed or answer in ("replace", "always")


def _undated_allowed(status, args):
    """A photo that changed without a new date (`quiet`) is what damage looks like too: only
    a person who saw it, or `--changed replace` on the command line, replaces its old copy;
    no answer that was given for later. `args.undated_ok`: "all", the keys that are covered, or
    None = no such rule (the mirror)."""
    allowed = getattr(args, "undated_ok", None)
    return (not status.quiet or allowed is None or allowed == "all"
            or getattr(args, "changed", None) == "replace"
            or _own_rel(status.planned).casefold() in allowed)


def _undated_ok(words):
    words = [str(word).replace("/", "\\").strip().casefold() for word in words or ()]
    return "all" if "all" in words else {word for word in words if word != "none"}


def _undated_names(words):
    """--allow-undated as given: @FILE = the names in it, one a line (OSError, ValueError)."""
    names = []
    for word in words or ():
        if str(word).startswith("@"):
            with open(_io(word[1:]), encoding="utf-8") as handle:
                names += [line.strip("\r\n") for line in handle if line.strip()]
        else:
            names.append(word)
    return names


def _far_smaller(status):
    """Whether the source of a changed photo is now empty, or less than half of what the
    backup holds: a crash, a full disk or a failed write leaves such files, and the backup's
    copy is then the good one. Also a TIFF exported again in 8 bits or cropped: it costs one
    more word. Never a sidecar: an edit makes them shorter every day."""
    if not status.stored or os.path.splitext(
            status.planned.rel)[1].casefold() in AUTO_UPDATE_EXTENSIONS:
        return False
    return status.planned.size * 2 < status.stored[0]


def _smaller_allowed(status, args):
    """No stored answer and no option covers a far smaller file, only a person who saw it or
    --allow-smaller. `args.small_ok`: "all", the keys that are covered, or None = no such rule
    (the mirror: it always replaces, through its trash)."""
    allowed = getattr(args, "small_ok", None)
    return (allowed is None or allowed == "all" or not _far_smaller(status)
            or _own_rel(status.planned).casefold() in allowed)


def _refuse_shrunk(status, size, args):
    """Right before a file replaces its old version: the source may have been emptied since it
    was listed (a copy takes hours). `size`: of the bytes that were read. Nobody saw that:
    the old copy stays, an error, and the next run asks."""
    if (getattr(args, "small_ok", None) in (None, "all") or not status.stored or status.broken
            or size >= status.planned.size or _auto_updated(status, args)):
        return
    if _far_smaller(_replace_fields(status, planned=_replace_fields(status.planned, size=size))):
        raise OSError(errno.EBUSY, f"the source changed during the run and is now far smaller "
                                   f"({_size_words(size)}): the old copy stays")


def _smaller_word(text):
    """(what, number or None) of one --allow-smaller: `all`, `all*N` (while they are at most N),
    `none`, a path of the backup, or PATH*BYTES (only while it has this size: what the menu
    gives for the files that were on the screen). No file name holds a `*`."""
    what, star, number = str(text).replace("/", "\\").strip().casefold().rpartition("*")
    if not star:
        return number, None
    if not what or not (number.isascii() and number.isdigit()):
        raise ValueError(f"--allow-smaller {text}: all, all*N, none, a path of the backup, or PATH*BYTES")
    return what, int(number)


def _small_ones(statuses, facts):
    """The far smaller photos an --allow-smaller word may name: those of the question, and those
    that are in the backup as they are now while an older JXL of them, more than twice their
    size, still waits."""
    return facts.small + [status for status in statuses if status.undo_older and _far_smaller(status)
                          and status.status != ST_CHANGED]


def _small_ok(words, small):
    """args.small_ok for the far smaller files of this run (`small`; also a photo whose older
    JXL waits: _small_ones)."""
    allowed = set()
    sizes = {_own_rel(status.planned).casefold(): status.planned.size for status in small}
    for what, number in map(_smaller_word, words or ()):
        if what == "all" and (number is None or len(small) <= number):
            return "all"
        if what in sizes and number in (None, sizes[what]):
            allowed.add(what)
    return allowed


def _older_leaves(status, args):
    """Whether an older JXL (`undo_older`) of this file leaves in this run: with
    --update-changed, or with its own photo, which this run replaces."""
    if not _smaller_allowed(status, args):
        return False
    return args.update_changed or (status.status == ST_CHANGED and _will_copy(status, args)
                                   and _answered_yes(status, args))


def _changed_photos(statuses, args):
    """The files whose SOURCE changed since they were backed up: what the question, the
    rows, the log, the CSV, the menu's report and the exit code are about -- one list for all
    of them (v0.14.1). Not one that is damaged in the backup, cannot be asked or read, is
    held, waits only because its profile differs, or updates itself (a sidecar)."""
    return [status for status in statuses
            if status.status == ST_CHANGED and not status.held and not status.broken
            and not status.unasked and not status.settings_only and not status.reconvert
            and not status.from_original and not _auto_updated(status, args)]


def _waiting(statuses, args):
    """Those of _changed_photos that this run leaves: the backup keeps their old version."""
    return [status for status in _changed_photos(statuses, args) if not _will_copy(status, args)]


def _adopt_rows(catalog, statuses, rows_by_key=None, notes=None):
    """`rows_by_key`: the rows as they were read: one that is right already asks nothing.
    `notes`: of _quiet_edits; that of a row written here (`reread`) goes with it, or a run
    stopped in between would leave a young copied_at that vouches for an edited source."""
    rows_by_key = rows_by_key or {}
    for status in statuses:
        if status.reread:               # its copy was read: the row says what it holds
            planned, key = status.planned, _own_rel(status.planned).casefold()
            catalog.upsert(_replace_fields(planned, rel=_own_rel(planned), convert=None), *status.reread)
            if key in (notes or {}):
                catalog.note_source(key, *notes[key])
            if status.differs:          # a source with other bytes was not recorded
                catalog.recorded.pop(key, None)
            continue
        if status.row_stays:
            continue
        if status.status == ST_UP_TO_DATE and not status.planned.convert and not status.redate:
            row = rows_by_key.get(status.planned.rel.casefold())
            if row is not None and _same_as_row(status.planned, row.size, row.mtime_ns):
                continue
        # a TIFF kept as JXL is in the catalog already, as its group; a file
        # adopted by its hash has its row (with the hash) already
        if (status.status == ST_UP_TO_DATE and not status.planned.convert
                and status.adopt_sha256 is None):
            catalog.adopt(status.planned)
        elif (status.status == ST_UP_TO_DATE and status.planned.convert
              and (status.given_up or status.as_is_current)):
            # rc13: a TIFF or JPEG given up (_not_converted_again: a failure, JP-25, JP-26)
            # is its copy as it is, found current at its name. A run killed after that copy
            # took its name and before its files row was committed (the not_converted row
            # of JP-25/26 is committed first) left it without a row: no restore, no verify
            # knew it. Adopted here (a row that is there already is left as it is).
            # rc14: so is a copy that --no-convert keeps (`as_is_current`), whose row a
            # kill lost with up to FLUSH_BATCH_FILES - 1 others
            planned = status.planned
            catalog.adopt(PlannedFile(planned.src, planned.rel[:-len(".jxl")], planned.size,
                                      planned.mtime_ns, planned.category))
        for key, mtime_ns in status.redate:
            catalog.set_mtime(key, mtime_ns)    # a copied backup: read once, not every run
    catalog.commit()


def _proven_absent(path, listings):
    """Whether a backup file is not there, with proof: the system says "not found" AND
    its own folder was listed and does not hold the name. Denied, locked, a folder that
    is missing or cannot be listed, a disk that does not answer: False -- not known is
    never absent. `listings` ({folder: its names, casefolded, or None}) keeps the
    listings of one look."""
    try:
        os.lstat(_io(path))
        return False
    except FileNotFoundError:
        pass
    except OSError:
        return False
    folder, name = os.path.split(path)
    if folder not in listings:
        try:
            with os.scandir(_io(folder)) as entries:
                listings[folder] = {entry.name.casefold() for entry in entries}
        except OSError:
            listings[folder] = None
    return listings[folder] is not None and name.casefold() not in listings[folder]


def _group_lacks(group, rows, sha256, dest):
    """Why the JXL `group` ([_Converted] of one file) does not prove that it holds the
    bytes of `sha256`, or None = it does: made from those very bytes and whole in the
    backup now -- every page with both its rows, every file there and READ, its SHA-256
    its row's. A TIFF: also made by a jxl-photo that marks what a JXL leaves out (JP-25:
    an older one could have dropped its layers in silence)."""
    if not sha256:
        return "the catalog has no SHA-256 of it"
    if not group:
        return "the catalog has no JXL of it"
    if (sorted(item.page for item in group) != list(range(len(group)))
            or any(item.pages != len(group) for item in group)):
        return "its JXL has not all its pages"
    if any(item.source_sha256 != sha256 for item in group):
        return "its JXL was made from other bytes"
    if group[0].kind != JPEG_CONVERT:
        keys = [_version_key(item.tool) for item in group]
        if any(key is None or key < _version_key(_JXLPHOTO_LEFTOUT_SINCE) for key in keys):
            return (f"its JXL is of {group[0].tool}, which does not say what a JXL leaves out "
                    f"(--reconvert-older makes it again)")
    for item in group:
        row = rows.get(item.key)
        if row is None or not row.sha256:
            return f"{item.key} has no row, or no SHA-256, of its own in the catalog"
        path = os.path.join(dest, row.rel)
        try:
            info = os.lstat(_io(path))
            if (not stat_module.S_ISREG(info.st_mode) or info.st_size != row.size
                    or _sha256_file(path) != row.sha256):
                return f"{row.rel} does not hold the bytes the catalog recorded"
        except OSError as exc:
            return f"{row.rel} cannot be read ({exc.strerror or exc})"
    return None


def _clear_moved_rows(orphans, statuses, rows_by_key, converted, dest, catalog, log, limit_gb):
    """The old row of a file that had moved in a run stopped the hard way, before the catalog
    was written (v0.14.1): in the backup at its new place (its source moved, _apply_moves), or in
    orphans\\ (--move-orphans). The photo is there, and every restore ended with exit 1 because
    of that row. It is deleted only with proof: its source is gone (`source_missing`, of a source of
    this run), its file is gone (_group_file_state), and a file of the same name and size holds
    its very bytes (read here, at most `limit_gb`; or a planned file's row says the same
    SHA-256). That file's row gets the SHA-256. A row without a SHA-256 recorded no bytes: it
    stays, as every other one."""
    left = [row for reason, row in orphans if reason == "source_missing" and row.sha256
            and row.key not in converted]
    if not left:
        return 0
    here = collections.defaultdict(list)
    for status in statuses:
        if status.status == ST_UP_TO_DATE and not status.planned.convert and not status.held:
            here[(os.path.basename(status.planned.rel).casefold(), status.planned.size)].append(status)
    kept_root = os.path.join(dest, CATALOG_FOLDER, ORPHANS_FOLDER)
    try:
        with os.scandir(_io(kept_root)) as entries:
            runs = [entry.name for entry in entries
                    if entry.is_dir(follow_symlinks=False) and not _is_reparse(entry.path)]
    except OSError:
        runs = []
    cleared, used = 0, 0
    for row in left:
        matches = here.get((os.path.basename(row.rel).casefold(), row.size), ())
        if not (matches or runs) or _group_file_state(os.path.join(dest, row.rel)) != "gone":
            continue
        places = [(status.dst, status) for status in matches] + [
            (os.path.join(kept_root, run, row.rel), None) for run in runs]
        for place, status in places:
            key = status.planned.rel.casefold() if status is not None else None
            known = rows_by_key.get(key).sha256 if key in rows_by_key else None
            if known is not None and known != row.sha256:
                continue
            if known is None:
                if limit_gb > 0 and used and used + row.size > limit_gb * 1e9:
                    continue
                try:
                    if os.stat(_io(place), follow_symlinks=False).st_size != row.size:
                        continue
                    used += row.size
                    if _sha256_file(place) != row.sha256:
                        continue
                except OSError:
                    continue
                if key is not None:
                    # the copy was read, its source was not: the row says when these bytes were
                    # copied, or _nothing_since would vouch for a source nobody looked at
                    # (v0.14.1-rc3). Beside a JXL of its own the row stays the one recorded last
                    # (the restore's choice), and a note without a time says "read the source"
                    older = any(item.source_key == key for item in converted.values())
                    catalog.set_hash_verified(key, row.sha256, datetime.now().isoformat(
                        timespec="seconds"), None if older else row.copied_at)
                    if older or not row.copied_at:
                        catalog.forget_notes(key, row.sha256)
            catalog.delete(row.key)
            cleared += 1
            log.log(f"ROW CLEARED {row.rel}: its file had moved in a run that was stopped; "
                    f"{os.path.relpath(place, dest)} holds the same bytes (SHA-256 checked)")
            break
    if cleared:
        catalog.commit()
        log.out(f"Catalog: {_num(cleared)} row{'' if cleared == 1 else 's'} of files that had moved in a "
                f"stopped run cleared: they are at their new place (ROW CLEARED in the log)")
    return cleared


def _left_rows(statuses, rows_by_key):
    """The statuses of the files kept as JXL whose plain copy has a row in the catalog
    and was not seen in the backup while planning: what _clear_left_rows asks about.
    None in a backup that no hard stop touched."""
    return [status for status in statuses
            if status.planned.convert and status.replaces is None and not status.given_up
            and not status.as_is_current
            and status.planned.rel[:-len(".jxl")].casefold() in rows_by_key]


def _kept_in_a_store(rel, size, sha256, dest):
    """Where the bytes of `sha256` are kept that the backup file `rel` held: a file of that
    name in a run folder of versions\\, originals\\ or the mirror's trash (also as "name (2)"),
    read here; None when there is none. Nothing is looked at through a link."""
    stem, ext = os.path.splitext(os.path.basename(rel))
    names = re.compile(re.escape(stem) + r"( \([0-9]+\))?" + re.escape(ext), re.IGNORECASE)
    for store in _backup_stores() + _mirror_stores():
        root = os.path.join(dest, CATALOG_FOLDER, store.folder)
        if _store_problem(dest, store.folder):
            continue
        for run in _names_in(root):
            folder_rel = os.path.relpath(os.path.join(root, run, os.path.dirname(rel)), dest)
            if not _STAMP_NAME.fullmatch(run) or _dest_link(dest, folder_rel, {}) is not None:
                continue
            for name in _names_in(os.path.join(dest, folder_rel)):
                path = os.path.join(dest, folder_rel, name)
                if not names.fullmatch(name):
                    continue
                try:
                    info = os.lstat(_io(path))
                    if (stat_module.S_ISREG(info.st_mode) and not _is_reparse(path)
                            and info.st_size == size and _sha256_file(path) == sha256):
                        return os.path.relpath(path, dest)
                except OSError:
                    continue
    return None


def _names_in(folder):
    try:
        return sorted(os.listdir(_io(folder)))
    except OSError:
        return []


def _replaced_by_another(status, row, group, rows, dest):
    """(where the copy is kept, None) or (None, why not): the proof that lets the row go of a
    plain copy whose JXL is of ANOTHER version (v0.14.1: a run killed after the copy had left
    for its store and before the catalog was written; every restore ended with 1 from then
    on). The JXL is whole and holds the source as it is now, which is read; the bytes the row
    recorded are kept in a store of this backup, and are read there."""
    wanted = group[0].source_sha256 if group else None
    why = _group_lacks(group, rows, wanted, dest)
    if why is not None:
        return None, why
    try:
        if _source_now(status.planned)[0] != wanted:
            return None, "its JXL is of another version, and not of the source as it is now"
    except OSError as exc:
        return None, f"its JXL is of another version, and the source cannot be read ({exc})"
    kept = _kept_in_a_store(row.rel, row.size, row.sha256, dest)
    return kept, None if kept else ("its JXL is of another version, and the bytes the catalog "
                                    "recorded are not among the old copies the backup keeps")


def _clear_left_rows(left, planned_keys, dest, catalog, log, last=False):
    """v0.14.0 (PB-2b): the row of a copy that its JXL replaced, whose file left in a run
    that was stopped (a window closed in the middle of a migration) before the catalog
    was written. The photo is right -- the JXL gives the row's very bytes back -- but
    that row made every restore and --verify end with exit 1, for ever. It is deleted
    only when nothing can be lost by it: the file is absent with proof (_proven_absent)
    and the catalog's JXL group of this name holds the bytes the row recorded
    (_group_lacks: the SHA-256 of both), or, when the JXL is of another version, that JXL is
    the source's and the row's bytes are kept in a store (_replaced_by_another). A row without
    a SHA-256 recorded no bytes: it stays. So does every other one, named as before. Never a
    file, only the row.
    `left` = _left_rows; the ones that stay are returned (asked again after the copy:
    this run may make their JXL; `last`: that second time, which logs why)."""
    listings, absent, stay = {}, [], []
    for status in left:
        path = os.path.join(dest, status.planned.rel[:-len(".jxl")])
        (absent if _proven_absent(path, listings) else stay).append(status)
    if not absent:
        return stay
    rows = {row.key: row for row in catalog.all_rows()}     # as they are now, not when planned
    groups = _converted_groups(catalog.converted_rows())
    not_converted = catalog.not_converted_rows()
    cleared, last_report = 0, time.monotonic()
    for number, status in enumerate(absent, 1):
        key = status.planned.rel[:-len(".jxl")].casefold()
        row = rows.get(key)
        if row is None or key in planned_keys:
            continue
        if time.monotonic() - last_report >= PROGRESS_EVERY_S:
            print(f"Checking rows a stopped run left [{number}/{len(absent)}] {row.rel}")
            last_report = time.monotonic()
        kept = not_converted.get(key)           # JP-25, JP-26: the file itself is its backup
        group, store = groups.get(key), None
        if kept is not None and (_kept_as_tiff_row(kept) or _left_out_row(kept)):
            why = "it is a file kept as it is, not as its JXL"
        elif group and row.sha256 and any(item.source_sha256 != row.sha256 for item in group):
            store, why = _replaced_by_another(status, row, group, rows, dest)
        else:
            why = _group_lacks(group, rows, row.sha256, dest)
        if why is not None:
            stay.append(status)
            if last:
                log.log(f"ROW KEPT {row.rel}: its file is not in the backup, and {why}")
            continue
        catalog.delete(key)
        cleared += 1
        log.log(f"ROW CLEARED {row.rel}: its file left in a run that was stopped; its JXL "
                + (f"holds the same bytes ({status.planned.rel}, SHA-256 checked)" if store is None else
                   f"is of the source as it is now, and the older version is in {store} (SHA-256 checked)"))
    if cleared:
        catalog.commit()
        log.out(f"Catalog: {_num(cleared)} row{'' if cleared == 1 else 's'} of copies that left "
                f"in a stopped run cleared: their JXL took their place (ROW CLEARED in the log)")
    return stay


def _find_move_candidates(statuses, rows, dest, sources=None):
    """NEW statuses whose name+size match a catalogued backup file whose source
    is gone. Returns {id(status): (status, [row, ...])} — confirmed by hash
    later. (The plan wrote {id(status): [row, ...]}; the status object travels
    with its rows because _apply_moves receives only this mapping.) "Gone" is
    the orphans' proof: under a source of this run (`sources`) and
    SOURCE_MISSING; a source that cannot be read is never moved away from."""
    planned_keys = {status.planned.rel.casefold() for status in statuses}
    index = {}
    for row in rows:
        if row.key in planned_keys:
            continue
        index.setdefault((os.path.basename(row.rel).casefold(), row.size), []).append(row)
    candidates = {}
    for status in statuses:
        if status.status != ST_NEW or status.planned.convert:    # a JXL is made, not moved
            continue
        if getattr(status, "from_original", None):      # put back from originals\ (rc9)
            continue
        matches = index.get((os.path.basename(status.planned.rel).casefold(),
                             status.planned.size))
        if not matches:
            continue
        accepted = []
        for row in matches:
            if sources is not None and not _under_sources(row.source_path, sources):
                continue
            if _source_state(row.source_path) != SOURCE_MISSING:
                continue
            old = os.path.join(dest, row.rel)
            try:
                if os.stat(_io(old), follow_symlinks=False).st_size != row.size:
                    continue
            except OSError:
                continue
            accepted.append(row)
        if accepted:
            candidates[id(status)] = (status, accepted)
    return candidates


_REPARSE_POINT = 0x400              # FILE_ATTRIBUTE_REPARSE_POINT: a link, a junction, ...


def _is_reparse(path):
    """Whether `path` itself is a link, a junction or another reparse point
    (a path that cannot be asked counts as one: fail closed)."""
    try:
        info = os.lstat(_io(path))
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return (bool(getattr(info, "st_file_attributes", 0) & _REPARSE_POINT)
            or (info.st_mode & 0o170000) == 0o120000)


def _dest_link(dest, folder_rel, cache):
    """The folder on the way from `dest` to `folder_rel` (a folder of the
    backup) that is a link, a junction or another reparse point, or None.
    The backup never writes, moves or deletes through one: it could lead into
    a source (finding 1 of the rc1 review). `cache`: {folded path: state}."""
    path = dest
    for part in folder_rel.replace("/", "\\").split("\\"):
        if not part:
            continue
        path = os.path.join(path, part)
        key = os.path.normcase(path)
        state = cache.get(key)
        if state is None:
            if not os.path.lexists(_io(path)):
                state = "absent"
            else:
                state = "link" if _is_reparse(path) else "folder"
            cache[key] = state
        if state == "absent":
            return None             # nothing below it exists yet
        if state == "link":
            return path
    return None


def _first_dest_link(dest, rels):
    """The first link or junction inside the backup on the way to one of
    `rels` (backup files), or None. One question per folder."""
    cache = {}
    seen = set()
    for rel in rels:
        folder = rel.replace("/", "\\").rpartition("\\")[0]
        key = folder.casefold()
        if not folder or key in seen:
            continue
        seen.add(key)
        found = _dest_link(dest, folder, cache)
        if found is not None:
            return found
    return None


def _prune_empty_parents(path, stop, log):
    """Remove the folders left empty by one of our own moves, from `path` up to
    (not including) `stop`. This is the only place a folder is removed outside
    CATALOG_FOLDER — never a file (the run folders past their days, inside it, are
    _purge_store_run's). It stops at the first folder that is not empty."""
    stop = os.path.abspath(stop)
    catalog_dir = os.path.join(stop, CATALOG_FOLDER)
    current = os.path.abspath(path)
    while True:
        if os.path.normcase(current) == os.path.normcase(stop):
            return
        if _is_under(current, catalog_dir):
            return
        parent = os.path.dirname(current)
        if parent == current:
            return
        if _is_reparse(current):
            # os.rmdir takes a junction away even when what it leads to is
            # not empty (finding 4 of the rc1 review): never
            return
        try:
            os.rmdir(_io(current))
        except OSError:
            return
        log.log(f"RMDIR {os.path.relpath(current, stop)}")
        current = parent


def _set_file_date(path, atime_ns, mtime_ns):
    """The date of one of our own files in the backup. Windows refuses it for a read-only
    file (a copy of a read-only photo is one): made writable for that moment."""
    read_only_again = _make_replaceable(path)
    try:
        os.utime(_io(path), ns=(atime_ns, mtime_ns))
    finally:
        read_only_again()


def _apply_moves(candidates, dest, catalog, log):
    """Move each confirmed candidate inside the backup; returns
    (moved, moved_bytes, move_errors, interrupted)."""
    moved = 0
    moved_bytes = 0
    move_errors = 0
    interrupted = False
    now = datetime.now().isoformat(timespec="seconds")
    for status, rows in candidates.values():
        try:
            # the date of the bytes that are read (PRF-05): asked before, and again after.
            # A photo saved meanwhile is no move: it is copied (v0.14.1)
            stat0 = os.stat(_io(status.planned.src), follow_symlinks=False)
            sha_src = _sha256_file(status.planned.src)
            stat1 = os.stat(_io(status.planned.src), follow_symlinks=False)
            if (stat0.st_size, stat0.st_mtime_ns) != (stat1.st_size, stat1.st_mtime_ns):
                log.log(f"MOVE REJECTED {status.planned.rel}: the source changed while it was "
                        f"read; copied")
                continue
            chosen = None
            for row in rows:
                old = os.path.join(dest, row.rel)
                try:
                    sha_old = _sha256_file(old)
                except OSError:
                    continue
                if sha_old != sha_src:
                    continue
                if row.sha256 is not None and row.sha256 != sha_old:
                    continue
                chosen = row
                break
            if chosen is None:
                log.log(f"MOVE REJECTED {status.planned.rel}: content differs")
                continue
            new = status.dst
            if _exists(new):
                move_errors += 1
                log.log(f"ERROR MOVE {status.planned.rel}: destination exists")
                continue
            old = os.path.join(dest, chosen.rel)
            old_dir = os.path.dirname(old)
            os.makedirs(_io(os.path.dirname(new)), exist_ok=True)
            with _ctrl_c_after():       # the name, the date and the rows go together
                # never over a file that appeared there since the check above
                _patiently(_rename_no_clobber, old, new)
                try:
                    _set_file_date(new, stat0.st_atime_ns, stat0.st_mtime_ns)
                except OSError:         # not moved after all: it is copied
                    _rename_no_clobber(new, old)
                    raise
                catalog.delete(chosen.key)
                catalog.upsert(status.planned, sha_src, stat0.st_size, stat0.st_mtime_ns)
                catalog.set_verified(status.planned.rel.casefold(), now)
                status.status = ST_MOVED
            moved += 1
            moved_bytes += stat0.st_size
            log.log(f"MOVE {chosen.rel} -> {status.planned.rel}")
            _prune_empty_parents(old_dir, dest, log)
            if moved % 50 == 0:
                catalog.commit()
        except KeyboardInterrupt:
            _say_stopping(log)
            _whatever_is_pressed(catalog.commit)
            return moved, moved_bytes, move_errors, True
        except Exception as exc:
            move_errors += 1
            log.log(f"ERROR MOVE {status.planned.rel}: {exc}")
    if _whatever_is_pressed(catalog.commit):
        _say_stopping(log)
        interrupted = True
    return moved, moved_bytes, move_errors, interrupted


ORPHAN_REASONS = {SOURCE_PRESENT: "not_selected", SOURCE_MISSING: "source_missing",
                  SOURCE_UNREADABLE: "source_unreadable"}


_NOT_KNOWN = "?"
_Came = collections.namedtuple("_Came", "how once held")
# how: how the last run took the file (_CAME_*, "" = not known); once: _CAME_WHOLE when it ever came along
# with its whole folder, _NOT_KNOWN when an older version put it there, "" when it never did; held: its
# shoot lost its exports, and it waits for a person. In a line that copies whole folders `once`
# decides, in the others `how`: one word for both is how the originals of a lost export folder left
_NO_NOTE = _Came("", _NOT_KNOWN, False)

# why a copy is not selected any more (_Lines.why). The first three let it leave a Mirror=selection line
_OUT_BARRED = "barred"      # a rule a person set never takes it: Skip, Only, Exclude, a folder skipped by name
_OUT_NARROWER = "narrower"  # the line takes less than it did: a lower mode, Originals, a changed table
_OUT_WITHDRAWN = "withdrawn"    # its export was withdrawn and the others are there; an export: another format
_OUT_WHOLE = "whole"        # it had come along whole, the exports came later
_OUT_LOST = "lost"          # no export of its shoot names an original any more, or all of them are new ones
_OUT_NAMELESS = "nameless"  # its export is gone, and an export there names no original: a new name?
_OUT_FORMAT = "format"      # its export is there, in a format this run does not take
_OUT_BESIDE = "beside"      # its line takes as much as before: a file beside it came or went (a RAW beside a JPEG,
                            # the RAW of a sidecar)
_OUT_UNKNOWN = "unknown"    # an older version put it there; one of the last three, perhaps
_OUT_LATE = "late"          # its line takes everything: it was not there when the folders were read
_OUT_HOLDS = (_OUT_LOST, _OUT_NAMELESS, _OUT_FORMAT)    # noted (_Came.held): a later export of another photo changes nothing


class _Lines:
    """The lines of this run (args.line_rules, or the sources with this run's options) and what the plan
    saw in their folders: enough to say why a file is not selected."""

    def __init__(self, args, planned, rows=(), orphans=(), renamed=None, candidates=None,
                 converted=None):
        lines = getattr(args, "line_rules", None)
        if lines is None:
            rules = FolderRules()
            lines = [(source, _line_rules(rules, args.unselected, args.unexported == "copy"))
                     for source in args.source]
        self.lines = {self.fold(folder): (index, rules) for index, (folder, rules) in enumerate(lines)}
        self.names = _Planner(args)
        self.sessions = {self.fold(folder): level for folder, level in planned.sessions.items()}
        self.unpicked = {self.fold(folder): keys for folder, keys in planned.unpicked.items()}
        self.left_out = {self.fold(os.path.join(session, name))
                         for session, name, _count, _nbytes in planned.inside}
        self.rows, self.orphans, self.renamed = rows, orphans, renamed or {}
        self.converted, self.files = converted or {}, planned.files
        self.moved = {row.key: status.planned.src for status, matches in (candidates or {}).values()
                      for row in matches}
        self._remade = None

    @staticmethod
    def fold(path):
        return os.path.normcase(os.path.abspath(path)).rstrip("\\/")

    def place(self, path):
        """(index of its line or None, rules, the line's folder, the folders below it) of a source path."""
        folder, parts = os.path.dirname(self.fold(path)), []
        while True:
            line = self.lines.get(folder.rstrip("\\/"))
            if line is not None:
                return line[0], line[1], folder, parts[::-1]
            above, name = os.path.split(folder)
            if above == folder:
                return None, None, "", []
            parts.append(name)
            folder = above

    def shoot_parts(self, parts):
        """How many of `parts` lead to the folder whose export folder decides about the file: all of
        them, or those before the first export, Capture One or NKSC_PARAM folder."""
        for index, name in enumerate(parts):
            if (self.names._is_export_name(name) or name in self.names.c1_names
                    or name in self.names.nx_names):
                return index
        return len(parts)

    def is_export(self, parts):
        index = self.shoot_parts(parts)
        return index < len(parts) and self.names._is_export_name(parts[index])

    def put_apart(self, path, before):
        """Whether the file went from `before` into a folder its session leaves out (LeaveOut), as rejects
        do. One that was in a folder of that name already did not: its shoot got another name."""
        _index, _rules, folder, parts = self.place(path)
        was_in = self.fold(before).split(os.sep)[:-1]
        return any(os.path.join(folder, *parts[:count + 1]) in self.left_out and name not in was_in
                   for count, name in enumerate(parts))

    def shoot_of(self, path):
        """The folder to name for a file: the nearest one above it with exports, else its shoot's."""
        _index, rules, folder, parts = self.place(path)
        end = self.shoot_parts(parts)
        for index, name in enumerate(parts[:end]):      # RAW SCANS of a shoot is that shoot
            if _folder_matches(name, rules.add_whole) or _folder_matches(name, rules.add_filtered):
                end = index
                break
        shoot = named = os.path.join(folder, *parts[:end])
        while named not in self.sessions and len(named) > len(folder):
            named = os.path.dirname(named)
        return named if named in self.sessions else shoot

    def barred(self, path):
        """Whether the line's own rules never take this file, whatever its shoot looks like."""
        _index, rules, _folder, parts = self.place(path)
        names = self.names
        if rules.skip or (rules.only and os.path.splitext(path)[1].casefold() not in rules.only):
            return True
        for index, name in enumerate(parts):
            if name in names.skip_folder_names:
                return True
            if (name in names.cache_names and index and parts[index - 1] in names.c1_names
                    and not names.copy_cache):
                return True
            if _folder_matches(name, rules.exclude) and (rules.whole or not (
                    names._is_export_name(name) or name in names.c1_names or name in names.nx_names)):
                return True
        return False

    def _exports_of(self, path):
        """(its shoot's folder, its own folder) of a file in an export folder, else None."""
        _index, rules, folder, parts = self.place(path)
        if rules is None or not self.is_export(parts):
            return None
        return os.path.join(folder, *parts[:self.shoot_parts(parts)]), os.path.join(folder, *parts)

    def remade(self, path):
        """Whether a folder of exports in the shoot of `path` has lost everything the backup has of it: deleted
        to export again, moved, or all names new. Seen halfway, what is in it now, or in the shoot's
        other export folders, is no choice against the photos that were in it. A file of the same
        name with another size or date is a new export, not the one the backup has."""
        if self._remade is None:
            here, gone = set(), {}
            reasons = {row.key: reason for reason, row in self.orphans}
            taken = {os.path.normcase(item.src): (item.size, item.mtime_ns) for item in self.files}
            tolerance = int(MTIME_TOLERANCE_S * 1_000_000_000)

            def is_that_one(row, now):
                _name, size, mtime_ns = _source_facts(row, self.converted)
                there = taken.get(os.path.normcase(now))
                if there is None:
                    stat = _source_stat(now)[1]
                    there = (stat.st_size, stat.st_mtime_ns) if stat is not None else (None, 0)
                return there[0] == size and abs(_db_ns(there[1]) - mtime_ns) <= tolerance
            for row in self.rows:
                found = (self._exports_of(row.source_path)
                         if self.names.export_contains in row.key else None)
                if found is None:
                    continue
                now = (self.moved.get(row.key) or self.renamed.get(row.key)
                       or (None if reasons.get(row.key) == "source_missing" else row.source_path))
                if now is not None and self._exports_of(now) is not None and is_that_one(row, now):
                    here.add(found[1])
                else:
                    gone[found[1]] = found[0]
            self._remade = {shoot for exports, shoot in gone.items() if exports not in here}
        _index, _rules, folder, parts = self.place(path)
        return os.path.join(folder, *parts[:self.shoot_parts(parts)]) in self._remade

    def why(self, note, path, before=None):
        """Why the file at `path`, in the backup and on the disk, is not selected (_OUT_*). `before`: the
        place the backup has it from, when that is another one."""
        renamed = before is not None
        _index, rules, folder, parts = self.place(path)
        how, once, held = note or _NO_NOTE
        kind, _, width = how.partition(":")
        if self.barred(path):
            return _OUT_BARRED
        if rules.whole:
            return _OUT_LATE
        if held:
            return _OUT_LOST
        if renamed and rules.plus and once:
            return _OUT_WHOLE if once == _CAME_WHOLE else _OUT_UNKNOWN
        # what the person changed: the line took it by itself, and takes less now
        adds = [(os.path.join(folder, *parts[:index]) in self.sessions,
                 "all" if _folder_matches(name, rules.add_whole) else rules.originals)
                for index, name in enumerate(parts)
                if _folder_matches(name, rules.add_whole) or _folder_matches(name, rules.add_filtered)]
        if kind == _CAME_LINE or kind == _CAME_WIDE and _narrower(rules.width, width):
            return _OUT_NARROWER
        if kind == _CAME_ADDED and (not adds or all(_narrower(now, width) for _session, now in adds)):
            return _OUT_NARROWER
        if rules.plus and once:
            return _OUT_WHOLE if once == _CAME_WHOLE else _OUT_UNKNOWN
        if kind == _CAME_WHOLE:         # by a line that took whole folders
            return _OUT_NARROWER
        if self.is_export(parts) or renamed and self.put_apart(path, before):
            return _OUT_WITHDRAWN
        if renamed and kind != _CAME_WIDE:      # what the exports of its new folder choose says nothing of
            return _OUT_LOST if kind else _OUT_UNKNOWN      # the ones that had chosen it (two shoots joined)
        shoot = os.path.join(folder, *parts[:self.shoot_parts(parts)])
        level = self.sessions.get(shoot, -1)        # -1: no export folder there now
        if kind == _CAME_WIDE:
            return _OUT_LOST if level < 0 else _OUT_BESIDE
        if kind == _CAME_ADDED:
            return _OUT_WITHDRAWN if any(session for session, _now in adds) else _OUT_LOST
        if kind == _CAME_BLIND:
            return _OUT_LOST if level < 1 else _OUT_WITHDRAWN
        if level < 2 or self.remade(path):
            return _OUT_LOST if kind else _OUT_UNKNOWN
        stem = os.path.splitext(os.path.basename(path))[0]
        if self.names._stem_matches(stem, self.unpicked.get(shoot, ())):
            return _OUT_FORMAT
        if level == 3:
            return _OUT_NAMELESS if kind else _OUT_UNKNOWN
        return _OUT_WITHDRAWN


def _narrower(now, before):
    """Whether one of _WIDTHS takes less than another (one that is not known: no)."""
    return now in _WIDTHS and before in _WIDTHS and _WIDTHS.index(now) < _WIDTHS.index(before)


@dataclass(frozen=True)
class _LineRules:
    """What a line takes, for _Lines.why: its FolderRules, the width it takes photos in that were
    not exported (--unselected), and whether a folder without an export is copied whole (`plus`)."""
    skip: bool
    only: tuple
    exclude: tuple
    whole: bool
    originals: str
    add_filtered: tuple
    add_whole: tuple
    width: str
    plus: bool


def _line_rules(rules, unselected, plus):
    return _LineRules(rules.skip, rules.only, rules.exclude, rules.whole, rules.originals,
                      rules.add_filtered, rules.add_whole, unselected, plus)


def _came_now(old, there, raw, followed=False):
    """The note of a file that this run takes as `raw` (PlannedFile.came). `old`: its note (_Came or
    None); `there`: the backup had it before this run; `followed`: a person said that the choice
    counts in its shoot from now on."""
    if raw == _CAME_WHOLE:
        return _Came(raw, _CAME_WHOLE, False)
    if followed or not there:
        return _Came(raw, "", False)
    return _Came(raw, old.once if old is not None else _NOT_KNOWN, False)


def _note_came(catalog, statuses, candidates, rows_by_key, converted, before, orphans=(),
               renamed=None, lines=None, follows=None):
    """Write how this run takes every file (table came_as), before the first copy: a run that
    stops has said it too. A renamed photo takes its note along (`candidates`). One that is not
    taken any more (`orphans`) keeps its note, held when its shoot lost its exports. Notes of
    files that are neither planned nor in the backup go."""
    def own(key):
        return converted[key].source_key if key in converted else key
    kept = {own(key) for key in rows_by_key}
    notes = {key: note for key, note in before.items() if key in kept}
    for reason, row in orphans:
        if reason not in ("not_selected", "renamed"):
            continue
        path = renamed[row.key] if reason == "renamed" else row.source_path
        rules = lines.place(path)[1]
        if rules is None or follows is not None and follows(path, row.source_path):
            continue
        why = lines.why(row.came, path, row.source_path if reason == "renamed" else None)
        if why in _OUT_HOLDS or why == _OUT_UNKNOWN and not rules.plus:
            notes[own(row.key)] = (row.came or _NO_NOTE)._replace(held=True)
    for status in statuses:
        planned = status.planned
        if planned.came is None:
            continue
        key = _own_rel(planned).casefold()
        there = key in kept or status.status != ST_NEW
        old = before.get(key) if there else None
        moved = candidates.get(id(status))
        if moved is not None:           # the most careful of its rows' notes
            once = {(row.came or _NO_NOTE).once for row in moved[1]}
            there, old = True, _Came("", next(word for word in (_CAME_WHOLE, _NOT_KNOWN, "")
                                              if word in once), False)
        notes[key] = _came_now(old, there, planned.came, follows is not None and follows(planned.src))
    catalog.write_came(notes, before)
    catalog.commit()


def _source_facts(row, converted):
    """(name, folded, size, date) that the source of a backup file had: of its JXL, the TIFF or JPEG."""
    source = converted.get(row.key)
    name, size, mtime_ns = ((source.source_rel, source.source_size, source.source_mtime_ns)
                            if source is not None else (row.rel, row.size, row.mtime_ns))
    return os.path.basename(name).casefold(), size, mtime_ns


_NAME_DATE_NS = 100_000             # a photo under another name: its date to a tenth of a millisecond (a program
                                    # that puts a date back leaves it some microseconds beside)


def _one_ending(folded):
    """The ending of a folded name, `.jpeg` as `.jpg` and `.tiff` as `.tif`: rename programs even them out."""
    ending = os.path.splitext(folded)[1]
    return {".jpeg": ".jpg", ".tiff": ".tif"}.get(ending, ending)


_SKETCH_BLOCK = 64 * 1024           # a photo is known by marks from four blocks of this size (_sketch)
_SKETCH_MARKS = 48                  # ... at least about so many
_SKETCH_FEW = 6                     # fewer marks than this: black, white or empty, nothing to know it by
_SKETCH_TINY = 16 * 1024            # a file without marks that is no larger is no photo: other bytes, another file
_SKETCH_SETTINGS = 8 * 1024 * 1024  # a sidecar is read whole up to this size
_SKETCH_PIECE = re.compile(rb"(?=([\x5a\xa5\x33\xcc].{24}))", re.DOTALL)
_SKETCH_PIECE_FEW = re.compile(rb"(?=(\x5a.{24}))", re.DOTALL)
_SETTINGS_ID = re.compile(rb"(?<![0-9A-Za-z-])[0-9A-Fa-f][0-9A-Fa-f-]{18,}[0-9A-Fa-f](?![0-9A-Za-z-])")
_ASK_WORKERS = 8                    # files read at a time
_ASK_AT_ONCE = 128
_ASK_KEEP_S = 5.0                   # what was asked is written down at least this often
_ASK_COMMON = 20                    # a mark that more photos than this have in common tells nothing
_IN_THE_CLOUD = 0x1000 | 0x40000 | 0x400000     # OFFLINE, RECALL_ON_OPEN, RECALL_ON_DATA_ACCESS: to read is to download

_FILE_NOT_READ = "a file that could be it cannot be read"

_Sketch = collections.namedtuple("_Sketch", "kind digest marks")
# kind: "p" a picture (or any other file), "i" a sidecar with ids of its photo in it, "t" one without;
# digest: of the whole file when it was read whole, else b""; marks: a frozenset of numbers


def _sketch(size, read, settings=False):
    """What a photo is known by, wherever it lies and whatever a program wrote into it: marks of its picture. Taken
    at the same distance from the beginning and from the end of the file, and by what stands there, so
    that dates, tags or a preview put in or taken out before or behind the picture change few of them."""
    if settings and size <= _SKETCH_SETTINGS:
        data = read(0, size + 1)
        digest = hashlib.blake2b(data, digest_size=8).digest()
        if b"\0" not in data[:4096]:
            ids = frozenset(zlib.crc32(found.lower()) for found in _SETTINGS_ID.findall(data)
                            if len(set(found)) > 4)
            return _Sketch("i" if ids else "t", digest, ids)
        return _Sketch("p", digest, _marks([data[size // 8:]]))
    if size <= 4 * _SKETCH_BLOCK:
        data = read(0, size + 1)
        return _Sketch("p", hashlib.blake2b(data, digest_size=8).digest(), _marks([data[size // 8:]]))
    far = 1 << ((size // 2).bit_length() - 1)
    return _Sketch("p", b"", _marks([read(at, _SKETCH_BLOCK) for near in (far, far // 2)
                                     for at in (near, size - near)]))


def _marks(blocks):
    many = sum(map(len, blocks)) > 4 * _SKETCH_TINY
    pieces = {piece for block in blocks for piece in (_SKETCH_PIECE_FEW if many else _SKETCH_PIECE).findall(block)
              if len(set(piece)) >= 8}
    marks, step = {zlib.crc32(piece) for piece in pieces}, 1
    while len(marks) >= 2 * _SKETCH_MARKS:      # one of two, by the mark itself: the same ones in every file
        step *= 2
        marks = {mark for mark in marks if mark % step == 0}
    return frozenset(marks)


def _same_sketch(kind, least, shared):
    """Whether of two files, the one with fewer marks with `least`, one holds the picture of the other: True;
    False: another picture; None: that cannot be told."""
    if kind != "p":
        return True if 2 * shared >= least else None
    if least < _SKETCH_FEW:
        return None if shared else False
    if shared < 3:
        return False
    return True if 5 * shared >= least else None if 16 * shared >= least else False


def _picture_size(path):
    """{width, height} of a TIFF, a JPEG or a JXL (as a set: a turned one is the same picture), or None."""
    try:
        with open(_io(path), "rb") as handle:
            head = handle.read(65536)
            if head[:12] == _JXL_CONTAINER:
                at = 12
                while at + 16 <= len(head):
                    length, kind = struct.unpack_from(">I4s", head, at)
                    start = 16 if length == 1 else 8
                    length = struct.unpack_from(">Q", head, at + 8)[0] if length == 1 else length
                    if kind in (b"jxlc", b"jxlp"):
                        return _jxl_size(head[at + start + (4 if kind == b"jxlp" else 0):][:32])
                    if length < start:
                        return None
                    if at + length + 16 > len(head):
                        handle.seek(at + length)
                        head, at = handle.read(65536), 0
                    else:
                        at += length
                return None
            if head[:2] == b"\xff\x0a":
                return _jxl_size(head[:32])
            if head[:3] == b"\xff\xd8\xff":
                handle.seek(0)
                head, at = handle.read(4 << 20), 2
                while at + 9 < len(head) and head[at] == 0xff:
                    if head[at + 1] in range(0xc0, 0xd0) and head[at + 1] not in (0xc4, 0xc8, 0xcc):
                        return set(struct.unpack_from(">HH", head, at + 5))
                    at += 2 + struct.unpack_from(">H", head, at + 2)[0]
                return None
            order = {b"II": "<", b"MM": ">"}.get(head[:2])
            magic = struct.unpack_from(order + "H", head, 2)[0] if order else 0
            if magic not in (42, 43):
                return None
            big = magic == 43
            handle.seek(struct.unpack_from(order + ("Q" if big else "I"), head, 8 if big else 4)[0])
            data = handle.read(65536)
            count = struct.unpack_from(order + ("Q" if big else "H"), data)[0]
            found = {}
            for index in range(min(count, 2000)):
                at = (8 + 20 * index) if big else (2 + 12 * index)
                tag, kind = struct.unpack_from(order + "HH", data, at)
                if tag in (256, 257) and kind in (3, 4):
                    found[tag] = struct.unpack_from(order + ("H" if kind == 3 else "I"), data,
                                                    at + (12 if big else 8))[0]
            return set(found.values()) if len(found) == 2 else None
    except (OSError, struct.error, IndexError):
        return None


def _jxl_size(data):
    """The size in the head of a JXL codestream (18181-1, SizeHeader), or None."""
    if data[:2] != b"\xff\x0a" or len(data) < 16:
        return None
    bits = int.from_bytes(data[2:], "little")

    def take(count):
        nonlocal bits
        value, bits = bits & ((1 << count) - 1), bits >> count
        return value

    def side(small):
        return (take(5) + 1) * 8 if small else take((9, 13, 18, 30)[take(2)]) + 1
    small = take(1)
    height = side(small)
    ratio = take(3)
    if not ratio:
        return {side(small), height}
    up, down = ((1, 1), (12, 10), (4, 3), (3, 2), (16, 9), (5, 4), (2, 1))[ratio - 1]
    return {height * up // down, height}


def _reader(handle):
    def read(at, count):
        handle.seek(at)
        return handle.read(count)
    return read


class _Answers:
    """What the files said that were asked whether they are a photo that is gone (_Elsewhere): asked.sqlite in the
    backup's own folder, so that a file that did not change -- its size, date and file number -- is read once.
    Only a memory: without it, or with one that cannot be read or written, everything is asked again."""

    def __init__(self, dest, write):
        self.conn, self.write, self.files, self.copies = None, write, {}, {}
        self.dest, self.path = dest, os.path.join(dest, CATALOG_FOLDER, ASKED_FILE)
        self.began = time.monotonic()
        self._open(False)

    def _open(self, write):
        """For reading, or (`write`) made where it is not there. Never through a link."""
        self.close()
        with contextlib.suppress(OSError, ValueError, sqlite3.Error):
            if not _exists(self.path if not write else os.path.dirname(self.path)) or (
                    _store_problem(self.dest, ASKED_FILE) is not None):
                return
            for again in (False, True):
                conn = sqlite3.connect(self.path, timeout=5)
                try:
                    if write:
                        conn.execute("CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, size INTEGER, "
                                     "mtime INTEGER, number TEXT, said BLOB) WITHOUT ROWID")
                        conn.execute("CREATE TABLE IF NOT EXISTS copies(name TEXT PRIMARY KEY, said BLOB) "
                                     "WITHOUT ROWID")
                    else:
                        conn.execute("PRAGMA query_only=1")
                    conn.execute("SELECT path, size, mtime, number, said FROM files LIMIT 1").fetchone()
                    conn.execute("SELECT name, said FROM copies LIMIT 1").fetchone()
                    self.conn = conn
                    return
                except sqlite3.OperationalError:        # another program holds it
                    conn.close()
                    return
                except sqlite3.DatabaseError:           # damaged: made anew
                    conn.close()
                    if again or not write:
                        return
                    os.remove(_io(self.path))

    def close(self):
        if self.conn is not None:
            with contextlib.suppress(sqlite3.Error):
                self.conn.close()
            self.conn = None

    @staticmethod
    def pack(sketch):
        return sketch.kind.encode() + sketch.digest.ljust(8, b"\0") + (b"\1" if sketch.digest else b"\0") + b"".join(
            mark.to_bytes(4, "little") for mark in sketch.marks)

    @staticmethod
    def unpack(said):
        if said is None or len(said) < 10 or len(said) % 4 != 2:
            return None
        return _Sketch(said[:1].decode("ascii", "replace"), said[1:9] if said[9] else b"",
                       frozenset(value[0] for value in struct.iter_unpack("<I", said[10:])))

    def _ask(self, table, name, wanted):
        found = {}
        if self.conn is not None:
            with contextlib.suppress(sqlite3.Error):
                for at in range(0, len(wanted), 500):
                    some = wanted[at:at + 500]
                    found.update((row[0], row[1:]) for row in self.conn.execute(
                        f"SELECT * FROM {table} WHERE {name} IN ({','.join('?' * len(some))})", some))
        return found

    def of_files(self, paths):
        """{path: (size, date, file number, what it said)}"""
        return self._ask("files", "path", paths)

    def of_copies(self, names):
        return {name: self.unpack(row[0]) for name, row in self._ask("copies", "name", names).items()}

    def keep(self, now=False):
        """Written once the run goes on (`now`), or when the asking takes long: a run that then stops has changed
        nothing else in the backup, and the next one goes on where it ended."""
        if not self.write or not (self.files or self.copies) or (
                not now and time.monotonic() - self.began < _ASK_KEEP_S):
            return
        self._open(True)
        if self.conn is not None:
            with contextlib.suppress(sqlite3.Error):
                self.conn.executemany("INSERT OR REPLACE INTO files VALUES(?, ?, ?, ?, ?)",
                                      [(path, *row) for path, row in self.files.items()])
                self.conn.executemany("INSERT OR REPLACE INTO copies VALUES(?, ?)", list(self.copies.items()))
                self.conn.commit()
                self.files, self.copies = {}, {}
                self.began = time.monotonic()


class _Proof(dict):
    """{row.key: "" when its photo is proven gone, else why it is not} (_Elsewhere), and what the files said."""
    answers = None

    def keep(self):
        if self.answers is not None:
            self.answers.keep(now=True)
            self.answers.close()


def _look_at_photo(path, conversion, looks):
    """What a photo that is kept as JXL looks like, for the night it is not at its place any more: its copy has
    other bytes. `looks`: {name: ...} of _Answers.copies. Only a note: whatever fails here changes nothing."""
    with contextlib.suppress(OSError, ValueError), open(_io(path), "rb") as handle:
        stat = os.fstat(handle.fileno())
        if (stat.st_size, stat.st_mtime_ns) == (conversion.source_size, conversion.source_mtime_ns):
            looks["p" + conversion.source_sha256] = _Answers.pack(_sketch(stat.st_size, _reader(handle)))


def _keep_looks(dest, looks):
    if looks:
        answers = _Answers(dest, True)
        answers.copies.update(looks)
        answers.keep(now=True)
        answers.close()
        looks.clear()


class _Asked:
    """One photo (or sidecar) that is not at its place: the rows of its copy, and what was found out."""
    __slots__ = ("folded", "path", "row", "rows", "shape", "size", "sketch", "state", "why")

    def __init__(self, rows, facts):
        self.rows, self.row = rows, rows[0]
        self.folded, self.size, _date = facts
        self.sketch = self.shape = None
        self.state = self.path = self.why = None
        # state: None nothing found yet; "there" its photo lies at `path`; "apart" ... among rejects, or
        # where no line takes it; "coming" ... at a place this run copies from; "likely" the same picture lies at
        # such a place, but it may be another version of it (retouched), and its own file elsewhere;
        # "doubt" cannot be told (`why`)

    @property
    def open(self):
        return self.state in (None, "apart", "likely")


class _Elsewhere:
    """Whether a photo is gone, or lies elsewhere under another name and date (v0.14.3). A copy may leave the
    backup only with a positive proof: every file of the run's folders, and of those beside them that no line
    covers, that could be its photo was asked for its bytes and said no. Those are all files of its
    ending that have no copy of their own (`own`: the same place, size and date) or have its size.
    **What was not asked, could not be read, or cannot be told apart keeps the copy, and the log says so**:
    `proof` ({row.key: "", or why not}) is what _find_orphans looks at, the one gate before the mirror's trash and orphans\\. Names and
    places only say who is asked first, and may keep a copy; they never let one go."""

    def __init__(self, rows, every_row, converted, taken, coming, own, is_poor, args, log):
        self.converted, self.own, self.taken, self.coming = converted, own, taken, coming
        self.holds = {}                         # {place on the source: {SHA-256: [the copies from there]}}
        for row in every_row:
            sha256 = self._sha256(row)
            if sha256:
                self.holds.setdefault(os.path.normcase(row.source_path), {}).setdefault(sha256, []).append(row.rel)
        self.is_poor, self.dest, self.log, self.args = is_poor, os.path.abspath(args.dest), log, args
        self.settings = {ext.casefold() for ext in (*SIDECAR_EXTENSIONS, *AUTO_UPDATE_EXTENSIONS)}
        self.raws = {ext.casefold() for ext in RAW_EXTENSIONS}
        self.answers = _Answers(self.dest, not args.dry_run)
        self.started = self.said = time.monotonic()
        self.until = self.started + ASK_MINUTES * 60 if ASK_MINUTES > 0 else float("inf")
        self.count, self.late, self.gone_folders = 0, False, {}
        self.unread, self.blind = {}, []        # {ending: [paths that could not be asked]}; [folders not listed]
        self.found, self.proof, self.groups = {}, {}, {}
        groups = {}
        for row in rows:                        # the pages of a TIFF kept as JXL are one photo
            groups.setdefault(converted[row.key].source_key if row.key in converted else row.key, []).append(row)
        for group in groups.values():
            group.sort(key=lambda row: converted[row.key].page if row.key in converted else 0)
        self.asked = [_Asked(group, _source_facts(group[0], converted)) for group in groups.values()]
        self.of_stem = {}                       # {place without its ending: the rows of photos from there}
        stems = {os.path.splitext(os.path.normcase(item.row.source_path))[0] for item in self.asked
                 if self.is_settings(item)}
        for row in every_row if stems else ():
            stem, ending = os.path.splitext(os.path.normcase(row.source_path))
            if stem in stems and ending not in self.settings:
                self.of_stem.setdefault(stem, []).append(row.key)

    def is_settings(self, item):
        return os.path.splitext(item.folded)[1] in self.settings

    def is_gone(self, folder):
        """Whether a folder itself is proven not to be there any more."""
        if folder not in self.gone_folders:
            self.gone_folders[folder] = _source_state(folder) == SOURCE_MISSING
        return self.gone_folders[folder]

    # -- the bytes -----------------------------------------------------------------------------
    def _of_file(self, there, settings, known):
        """(path folded, size, date, number, sketch or None, why not) of a file on the source."""
        path = there[1]
        key = os.path.normcase(path)
        try:
            stat = os.stat(_io(path), follow_symlinks=False)
            facts = stat.st_size, stat.st_mtime_ns, f"{stat.st_dev:x}:{stat.st_ino:x}"
            if known is not None and known[:3] == (facts[0], _db_ns(facts[1]), facts[2]):
                sketch = _Answers.unpack(known[3])
                if sketch is not None:
                    return key, *facts, sketch, ""
            if getattr(stat, "st_file_attributes", 0) & _IN_THE_CLOUD:
                return key, *facts, None, "it is not on this disk, only in the cloud"
            with open(_io(path), "rb") as handle:
                sketch = _sketch(facts[0], _reader(handle), settings)
                after = os.fstat(handle.fileno())
            if (after.st_size, after.st_mtime_ns) != facts[:2]:
                return key, *facts, None, "it changed while it was read"
            return key, *facts, sketch, ""
        except (OSError, ValueError) as exc:
            return key, 0, 0, "", None, str(exc)

    def _sha256(self, row):
        """Of the photo that a copy was made from."""
        return self.converted[row.key].source_sha256 if row.key in self.converted else row.sha256

    def _copy_name(self, item):
        row = item.row
        return ("s" if self.is_settings(item) else "p") + (
            self._sha256(row) or f"{row.key}|{row.size}|{row.mtime_ns}|{row.copied_at}")

    def _of_copy(self, item):
        """(sketch or None, why not) of a copy in the backup."""
        row, copy = item.row, os.path.join(self.dest, item.row.rel)
        try:
            if row.key in self.converted:
                if self.converted[row.key].kind != "jpeg" or _djxl_path() is None:
                    return None, ""             # a JXL has other bytes than its photo
                data = _rebuild_jpeg(copy, "", "", _jxl_timeout_s())
                return _sketch(len(data), lambda at, count: data[at:at + count]), ""
            with open(_io(copy), "rb") as handle:
                return _sketch(os.fstat(handle.fileno()).st_size, _reader(handle), self.is_settings(item)), ""
        except _ConvertFailed:
            return None, ""
        except (OSError, ValueError) as exc:
            if _group_file_state(copy) == "gone":
                return None, "gone"             # the backup has no copy that could leave
            return None, f"its copy cannot be read: {exc}"

    def _tell(self):
        if time.monotonic() - self.said >= PROGRESS_EVERY_S:
            print(f"Looking for photos that are not at their place any more: {_num(self.count)} files asked")
            self.said = time.monotonic()
        self.late = self.late or time.monotonic() >= self.until
        return self.late

    def _look_at_copies(self, items, pool):
        names = {id(item): self._copy_name(item) for item in items}
        known = self.answers.of_copies(sorted(set(names.values())))
        left = []
        for item in items:
            item.sketch = known.get(names[id(item)])
            if item.sketch is None:
                left.append(item)
        for at in range(0, len(left), _ASK_AT_ONCE):
            some = left[at:at + _ASK_AT_ONCE]
            if self._tell():
                for item in left[at:]:
                    item.state, item.why = "doubt", self._no_time()
                break
            for item, (sketch, why) in zip(some, pool.map(self._of_copy, some)):
                item.sketch = sketch
                if sketch is not None:
                    self.answers.copies[names[id(item)]] = _Answers.pack(sketch)
                elif why == "gone":
                    item.state = "coming"
                elif why:
                    item.state, item.why = "doubt", why
            self.answers.keep()

    @staticmethod
    def _no_time():
        return "not all files could be asked in this run's time (ASK_MINUTES): the next run goes on"

    # -- one round of questions -----------------------------------------------------------------
    def _ask(self, items, files, pool):
        """Ask `files` ([(name, path, size, date)], of the endings of `items`) whether they are one of the photos."""
        items = [item for item in items if item.open]
        endings = {_one_ending(item.folded) for item in items}
        files = [there for there in files if _one_ending(there[0].casefold()) in endings]
        if not items or not files:
            return
        common = collections.Counter(mark for sketch in {item.sketch for item in items if item.sketch}
                                     for mark in sketch.marks)
        index, whole, plain, blank, unknown = {}, {}, {}, {}, {}
        for item in items:
            ending, sketch = _one_ending(item.folded), item.sketch
            if sketch is None:
                unknown.setdefault(ending, []).append(item)
                continue
            if sketch.digest:
                whole.setdefault((ending, item.size, sketch.digest), []).append(item)
            marks = [mark for mark in sketch.marks if common[mark] <= _ASK_COMMON]
            if len(marks) < _SKETCH_FEW:
                marks = sketch.marks
            if sketch.kind != "p":
                plain.setdefault(ending, []).append(item)
            elif len(marks) < _SKETCH_FEW:
                blank.setdefault(ending, []).append(item)
            for mark in marks:
                index.setdefault((ending, mark), []).append((item, len(marks)))
        order = {}
        for item in items:
            order[_even_name(item.folded)] = order[item.size] = 0
            order[os.path.dirname(os.path.normcase(item.row.source_path))] = 1

        def first(there):
            folder = os.path.dirname(os.path.normcase(there[1]))
            return (order.get(_even_name(there[0].casefold()), 2) + order.get(there[2], 2),
                    min(order.get(folder, 3), order.get(os.path.dirname(folder), 3)), there[1])
        files = sorted(files, key=first)
        for at in range(0, len(files), _ASK_AT_ONCE):
            some = files[at:at + _ASK_AT_ONCE]
            if not any(item.open for item in items) or self._tell():
                break
            known = self.answers.of_files([os.path.normcase(there[1]) for there in some])
            jobs = [(there, os.path.splitext(there[0])[1].casefold() in self.settings,
                     known.get(os.path.normcase(there[1]))) for there in some]
            answers = pool.map(lambda job: self._of_file(*job), jobs)
            for there, (key, size, date, number, sketch, why) in zip(some, answers):
                self.count += 1
                ending = _one_ending(there[0].casefold())
                if sketch is None:
                    self.unread.setdefault(ending, []).append(there[1])
                    self.log.log(f"NOT READ {there[1]}: {why}; whether it is a photo that is gone from its place is "
                                 f"not known")
                    continue
                if known.get(key) is None or known[key][:3] != (size, _db_ns(date), number):
                    self.answers.files[key] = size, _db_ns(date), number, _Answers.pack(sketch)
                there = (*there[:2], size, date)
                same = whole.get((ending, size, sketch.digest), ()) if sketch.digest else ()
                for item in same:
                    self._is(item, there, key, "the same bytes")
                hits = {}
                for mark in sketch.marks:
                    for item, many in index.get((ending, mark), ()):
                        hits[id(item)] = item, many, hits[id(item)][2] + 1 if id(item) in hits else 1
                for item, many, shared in hits.values():
                    answer = item.sketch.kind == sketch.kind and _same_sketch(
                        sketch.kind, min(many, len(sketch.marks)), shared)
                    if answer:
                        self._is(item, there, key, "the same picture" if sketch.kind == "p" else "the same ids")
                    elif answer is None:
                        self._perhaps(item, there, "part of it is the same")
                if sketch.kind != "p":
                    for item in plain.get(ending, ()):
                        if item.open and "t" in (item.sketch.kind, sketch.kind) and (
                                not self._of_another_photo(item, there)):
                            self._perhaps(item, there, "a sidecar says nothing of its photo")
                elif 2 * len(sketch.marks) < _SKETCH_MARKS:     # as good as nothing in it, but for tags
                    for item in blank.get(ending, ()):
                        if item.open:
                            self._blank(item, there, key, sketch)
                for item in unknown.get(ending, ()):
                    if item.open:
                        self._kept_as_jxl(item, there, key)
            self.answers.keep()

    def _is(self, item, there, key, why):
        if not item.open:
            return
        copies = self.holds.get(key, {}).get(self._sha256(item.row), ())
        in_backup = any(_group_file_state(os.path.join(self.dest, rel)) == "file" for rel in copies)
        if copies and not in_backup and key not in self.coming:
            why += "; its copy from there is not in the backup"
        if key in self.coming or in_backup:
            if why in ("the same bytes", "beside its photo"):
                item.state, item.path, item.why = "coming", there[1], why   # or the backup has it from there too
            elif item.state is None:
                item.state, item.path, item.why = "likely", there[1], why
        elif self.is_poor(there[1], item.row):
            if item.state in (None, "likely"):
                item.state, item.path, item.why = "apart", there[1], why
        else:
            item.state, item.path, item.why = "there", there[1], why

    def _perhaps(self, item, there, why):
        if item.open and os.path.normcase(there[1]) not in self.coming:
            item.state, item.path, item.why = "doubt", there[1], why

    def _blank(self, item, there, key, sketch):
        """A picture with nothing in it (a blank scan), and another one."""
        same = there[2] == item.size
        if same and not sketch.digest:
            try:
                sha256 = self.converted[item.row.key].source_sha256 if item.row.key in self.converted else (
                    item.row.sha256 or _sha256_file(os.path.join(self.dest, item.row.rel)))
                if _sha256_file(there[1]) == sha256:
                    self._is(item, there, key, "the same bytes")
            except OSError:
                pass
        if item.open and min(item.size, there[2]) > _SKETCH_TINY:
            self._perhaps(item, there, "there is nothing in the picture to know it by")

    def _kept_as_jxl(self, item, there, key):
        """The copy is a JXL, and what its photo looked like was not noted when it was made."""
        kept = self.converted.get(item.row.key)
        if kept is None:
            return
        try:
            if there[2] == item.size and kept.source_sha256 and _sha256_file(there[1]) == kept.source_sha256:
                self._is(item, there, key, "the same bytes")
                return
        except OSError:
            self._perhaps(item, there, "it cannot be read")
            return
        if item.shape is None:
            item.shape = _picture_size(os.path.join(self.dest, item.row.rel)) or set()
        shape = _picture_size(there[1])
        if not item.shape or not shape or item.shape == shape:
            self._perhaps(item, there, "its copy is a JXL, and the pictures have one size")

    # -- sidecars ------------------------------------------------------------------------------
    def _photo_of(self, item, states):
        """Where the photo of a sidecar is: a path, "" when it is at its place or proven gone, None: not known."""
        stem = os.path.splitext(os.path.normcase(item.row.source_path))[0]
        rows = self.of_stem.get(stem, ())
        answers = [states.get(key, ("here", None)) for key in rows]
        paths = [path for state, path in answers if path]
        if paths:
            return paths[0]
        return "" if answers and all(state in ("here", None) for state, _path in answers) else None

    def _of_another_photo(self, item, there):
        """Whether a sidecar lies beside a photo of its own name, and the one that is looked for belongs to
        another photo: one that is at its place, or gone."""
        return self.photo_at.get(id(item)) == "" and os.path.splitext(os.path.normcase(there[1]))[0] in self.with_photo

    def _sidecars(self, items, files, pool):
        states = {row.key: (item.state, item.path) for item in self.asked for row in item.rows
                  if not self.is_settings(item)}
        self.photo_at = {}
        for item in items:
            path = self.photo_at[id(item)] = self._photo_of(item, states)
            if path:                            # it went along with its photo
                beside = os.path.splitext(path)[0] + os.path.splitext(item.row.source_path)[1]
                key = os.path.normcase(beside)
                there = self.by_path.get(key)
                if there is not None:
                    self._is(item, there, key, "beside its photo")
        self._ask(items, files, pool)

    # -- all of it ------------------------------------------------------------------------------
    def run(self, listed, beside, guessed, blind):
        """`listed`: the listing of the run's folders; `beside`: Plan.beside; `guessed`: {row.key: a file of its name
        in the folder its neighbours went to}; `blind`: [what of the run's folders could not be listed]."""
        items = [item for item in self.asked]
        self.blind.extend(blind)
        with ThreadPoolExecutor(max_workers=_ASK_WORKERS) as pool:
            self._look_at_copies(items, pool)
            self._round(items, listed, pool)
            if beside and any(item.open for item in items):
                self._round(items, self._outside(beside), pool)
        self.answers.close()
        for item in items:
            self._decide(item)
        self._by_name(items, listed, guessed)
        self._say(items)

    def _round(self, items, listed, pool):
        endings = {}
        for item in items:
            if item.open:
                endings.setdefault(_one_ending(item.folded), set()).add(item.size)
        photos, sidecars = {}, {}
        self.by_path, self.with_photo = {}, set()
        for files, *_rest in listed.values():
            for there in files:
                folded = there[0].casefold()
                ending = _one_ending(folded)
                settings = os.path.splitext(folded)[1] in self.settings
                if not settings and self.of_stem:
                    self.with_photo.add(os.path.splitext(os.path.normcase(there[1]))[0])
                if ending not in endings:
                    continue
                key = os.path.normcase(there[1])
                # a file with a copy of its own is no other photo; one of the same size may be, under a name
                # that another one had (numbered anew, and every file with one date): it is asked
                if (key not in self.coming and there[2] not in endings[ending] and (
                        key in self.taken or self.own(key, there[2], _db_ns(there[3])))):
                    continue
                (sidecars if settings else photos).setdefault(key, there)
        self.by_path = sidecars
        both = {True: [], False: []}
        for item in items:
            both[self.is_settings(item)].append(item)
        # first what this run copies anyway: a photo found there needs no other file
        self._ask(both[False], [there for key, there in photos.items() if key in self.coming], pool)
        self._ask(both[False], [there for key, there in photos.items() if key not in self.coming], pool)
        if both[True]:
            self._sidecars(both[True], list(sidecars.values()), pool)

    def _outside(self, beside):
        """{folder: (files, ...)} of the folders beside the listed ones that no line covers (a new year)."""
        listed = {}
        stack = [folder for folder, _files, _note in beside]
        seen = set()
        while stack:
            path = stack.pop()
            files = []
            if self._tell():
                self.blind.append(path)
                break
            try:
                with os.scandir(_io(path)) as entries:
                    for entry in entries:
                        place = os.path.join(path, entry.name)
                        if entry.is_symlink() or entry.is_junction():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(place)
                        else:
                            stat = entry.stat(follow_symlinks=False)
                            files.append((entry.name, place, stat.st_size, stat.st_mtime_ns))
            except OSError as exc:
                self.log.log(f"NOT READ {path}: {exc}; what is gone from its place may lie there")
                self.blind.append(path)
            key = os.path.normcase(path)
            if key in seen:
                continue
            seen.add(key)
            listed[key] = files, (), ()
        return listed

    def _decide(self, item):
        """The answer for one photo. `proof` is "" only when nothing was left open."""
        ending = _one_ending(item.folded)
        if item.state == "there" or item.state == "apart" and not (     # only when nothing was left to ask
                self.late or self.unread.get(ending) or self.blind):
            why = None
            for row in item.rows:
                self.found[row.key] = item.path
            self._group(item, item.path, item.why)
        elif item.state == "coming":
            why = ""
        elif item.state == "doubt":
            why = item.why + (f": {item.path}" if item.path else "")
        elif self.late:
            why = self._no_time()
        elif self.unread.get(ending):
            why = f"{_FILE_NOT_READ}: {self.unread[ending][0]}"
        elif self.blind:
            why = f"a folder it may lie in cannot be read: {self.blind[0]}"
        else:
            why = ""
        if why is not None:
            for row in item.rows:
                self.proof[row.key] = why

    def _group(self, item, path, why):
        name, now = os.path.basename(item.row.source_path), os.path.basename(path)
        self.groups.setdefault((os.path.dirname(item.row.source_path), os.path.dirname(path), why), []).append(
            name if name.casefold() == now.casefold() else f"{name} = {now}")

    def _by_name(self, items, listed, guessed):
        """A photo that was saved anew (a JPEG or TIFF edited or turned, not a RAW) has other bytes: it is known by its
        name in the folder its neighbours went to, beside a photo it lay beside before, or in a folder that has the
        old one's name within its own. This only keeps a copy."""
        went, beside = {}, {}
        for item in items:
            path = item.path if item.state == "there" else None
            if path and not self.is_settings(item):
                beside.setdefault(os.path.splitext(os.path.normcase(item.row.source_path))[0],
                                  os.path.splitext(path)[0])
                went.setdefault(os.path.dirname(os.path.normcase(item.row.source_path)), set()).add(
                    os.path.normcase(os.path.dirname(path)))
        for row_folder, folders in list(went.items()):      # with a folder went those below it
            for item in items:
                folder = os.path.dirname(os.path.normcase(item.row.source_path))
                if folder.startswith(row_folder + os.sep) and self.is_gone(row_folder):
                    went.setdefault(folder, set()).update(to + folder[len(row_folder):] for to in folders)
        above = {}
        for place in listed:
            above.setdefault(os.path.dirname(place), []).append(place)
        for item in items:
            ending = os.path.splitext(item.folded)[1]
            if ending in self.raws or self.proof.get(item.row.key) != "" or item.state is not None:
                continue
            folder = os.path.dirname(os.path.normcase(item.row.source_path))
            places = set(went.get(folder, ()))
            if not places and self.is_gone(folder):
                places.update(self._alike(folder, above))
            asked = [(place, item.folded) for place in sorted(places)]
            stem = beside.get(os.path.splitext(os.path.normcase(item.row.source_path))[0])
            if stem:
                asked.insert(0, (os.path.normcase(os.path.dirname(stem)), os.path.basename(stem).casefold() + ending))
            if item.row.key in guessed:
                path = guessed[item.row.key]
                asked.insert(0, (os.path.normcase(os.path.dirname(path)), os.path.basename(path).casefold()))
            for place, name in asked:
                there = next((there for there in listed.get(place, ((),))[0] if there[0].casefold() == name), None)
                key = os.path.normcase(there[1]) if there is not None else None
                if key and key not in self.taken and not self.own(key) and not self.is_poor(there[1], item.row):
                    for row in item.rows:
                        self.found[row.key] = there[1]
                        self.proof.pop(row.key, None)
                    self._group(item, there[1], "the same name, other bytes: edited?")
                    break

    def _alike(self, folder, above):
        """The folders that may be `folder`, which is gone, under a name that contains its own: `250310_A` as
        `250310_A FINAL`, also with the folders below it."""
        top, below = folder, ""
        while self.is_gone(os.path.dirname(top)) and os.path.dirname(top) != top:
            top, below = os.path.dirname(top), os.sep + os.path.basename(top) + below
        name = re.sub(r"[\W_]+", "", os.path.basename(top))
        for place in above.get(os.path.dirname(top), ()):
            other = re.sub(r"[\W_]+", "", os.path.basename(place))
            short, long = sorted((name, other), key=len)
            at = long.find(short)
            if len(short) >= 3 and at >= 0 and not (short[-1].isdigit() and long[at + len(short):][:1].isdigit()) and (
                    not (short[0].isdigit() and long[:at][-1:].isdigit())):
                yield place + below

    def _say(self, items):
        for (old, new, why), names in self.groups.items():
            self.log.log(f"NOT GONE {old}: {_num(len(names))} files lie in {new} now ({why}): "
                         + "; ".join(names[:5]) + (" ..." if len(names) > 5 else ""))
        open_ = {}
        for item in items:
            why = self.proof.get(item.row.key)
            if why:
                open_.setdefault((os.path.dirname(item.row.source_path), why), []).append(
                    os.path.basename(item.row.source_path))
        for (old, why), names in open_.items():
            self.log.log(f"STAYS {old}: {_num(len(names))} files are not at their place, and whether they are gone is "
                         f"not proven ({why}): " + "; ".join(names[:5]) + (" ..." if len(names) > 5 else ""))
        if self.count:
            self.log.log(f"ASKED {_num(self.count)} files whether they are photos that are gone from their place: "
                         f"{time.monotonic() - self.started:.1f} s")


def _even_name(folded):
    """A folded name with its ending written one way (_one_ending)."""
    return os.path.splitext(folded)[0] + _one_ending(folded)


def _not_listed(planned, args):
    """What of the run's folders could not be listed: a photo that is gone from its place may lie there."""
    return [error.partition("ERROR scan ")[2] for error in planned.errors if error.startswith("ERROR scan ")] + list(
        getattr(args, "gone_lines", None) or ())


def _renamed_places(rows, converted, planned, every_row, statuses, args, log=None, asked=None,
                    proof=None):
    """{row.key: path}: the backup files whose source is gone from its place while the photo lies
    elsewhere in this run's folders, where this run does not take it: a file of the same name, size and
    date (a shoot renamed and exported from: its other photos), or one of the same size, ending and
    exact date under a name of its own (a rename program, `(2)` when shoots are joined); a file that was
    changed too, by its name in the folder the others of its folder went to. Not a
    file the backup has a copy of (`every_row`): two pictures of one burst can be of one size
    and date. A copy of ANOTHER photo under that name is none (numbered anew after some were
    deleted). A wrong match keeps a copy until that file is gone or copied itself. `planned.listed`
    is dropped here: 0.5 GB for 1.2 M files. A place this run takes is a copy or a move, but not
    when its photo changed and waits for an answer: what lies there now is in the backup only
    under its old name. Of two places, one among the rejects of another shoot, or that no line takes,
    counts only when there is no other. What none of this tells is asked for its bytes (`log`: _Elsewhere;
    `asked`, a set, gets the keys found that way; `proof`, a dict, {row.key: "" when it is proven gone, else why
    it is not}: without that no copy leaves)."""
    named, alike = {}, {}
    for row in rows:
        folded, size, mtime_ns = _source_facts(row, converted)
        named.setdefault((folded, size), []).append((row, mtime_ns))
        alike.setdefault((size, _one_ending(folded), mtime_ns // _NAME_DATE_NS), []).append(
            (row, mtime_ns))
    listed, planned.listed = planned.listed, None
    found, other_name = {}, {}
    poor, poor_name = set(), set()      # the keys whose place is such a one
    if named and listed:
        sizes = {size for _name, size in named}
        taken = {os.path.normcase(item.src) for item in planned.files}
        taken.difference_update(os.path.normcase(status.planned.src) for status in statuses
                                if status.held or status.unasked
                                or status.status == ST_CHANGED and not _will_copy(status, args))
        # other bytes than the copy of that name, whatever their size and date say: they were read, or differ
        others = {os.path.normcase(status.planned.src) for status in statuses
                  if status.status == ST_CHANGED and not status.settings_only}
        held = {}
        for row in every_row:
            held.setdefault(os.path.normcase(row.source_path), []).append(_source_facts(row, converted)[1:])
        lines = _Lines(args, planned)

        def is_poor(path, row):
            return lines.place(path)[1] is not None and (
                lines.barred(path) or lines.put_apart(path, row.source_path))

        def note(places, poor_ones, row, path):
            if row.key not in places:
                places[row.key] = path
                if is_poor(path, row):
                    poor_ones.add(row.key)
            elif not is_poor(path, row):
                places[row.key] = path
                poor_ones.discard(row.key)
        tolerance = int(MTIME_TOLERANCE_S * 1_000_000_000)
        for files, _dirs, _links in listed.values():
            for name, path, size, mtime_ns in files:
                if size not in sizes:
                    continue
                folded, date = name.casefold(), _db_ns(mtime_ns)
                same = [row for row, row_date in named.get((folded, size), ())
                        if (row.key not in found or row.key in poor) and abs(date - row_date) <= tolerance]
                ending, slot = _one_ending(folded), date // _NAME_DATE_NS
                near = [row for step in (-1, 0, 1)
                        for row, row_date in alike.get((size, ending, slot + step), ())
                        if (row.key not in other_name or row.key in poor_name)
                        and abs(date - row_date) <= _NAME_DATE_NS]
                if not (same or near) or os.path.normcase(path) in taken:
                    continue
                for row in same:
                    note(found, poor, row, path)
                if near and (os.path.normcase(path) in others or not any(
                        held_size == size and abs(held_date - date) <= _NAME_DATE_NS
                        for held_size, held_date in held.get(os.path.normcase(path), ()))):
                    for row in near:
                        note(other_name, poor_name, row, path)
        # a file that changed as well (a sidecar, saved again) is known by the folder the others went to
        went, guessed = {}, {}
        for row in rows:
            if row.key in found:
                went.setdefault(os.path.dirname(row.source_path), set()).add(os.path.dirname(found[row.key]))
        for row in rows:
            for folder in () if row.key in found else went.get(os.path.dirname(row.source_path), ()):
                name = os.path.basename(row.source_path).casefold()
                for other, path, _size, _mtime_ns in listed.get(os.path.normcase(folder), ((),))[0]:
                    if other.casefold() == name and os.path.normcase(path) not in taken:
                        found[row.key] = path
                        guessed[row.key] = path     # only by its name: it is asked too
    better = {key: other_name[key] for key in poor if key in other_name and key not in poor_name}
    places = {**other_name, **found, **better}
    if named and listed and log is not None:
        def own(path, size=None, date=None):
            """Whether the backup has a copy of this very file (without a size: any copy from this place)."""
            copies = held.get(path, ())
            return bool(copies) if size is None else path not in others and any(
                held_size == size and abs(held_date - date) <= _NAME_DATE_NS for held_size, held_date in copies)
        for key in guessed:
            del places[key]
        apart = {row.key for row in rows if row.key in places and is_poor(places[row.key], row)}
        ask = [row for row in rows if row.key not in places or row.key in apart]
        if ask:
            coming = {os.path.normcase(status.planned.src) for status in statuses
                      if status.status in (ST_NEW, ST_CHANGED) and _will_copy(status, args)}
            elsewhere = _Elsewhere(ask, every_row, converted, taken, coming, own, is_poor, args, log)
            elsewhere.run(listed, planned.beside, guessed, _not_listed(planned, args))
            for row in ask:
                if row.key in elsewhere.found:
                    places[row.key] = elsewhere.found[row.key]
                elif elsewhere.proof.get(row.key):
                    places.pop(row.key, None)       # seen among rejects, and perhaps elsewhere as well
            if asked is not None:
                asked.update(elsewhere.found)
            if proof is not None:
                proof.update(elsewhere.proof)
                proof.answers = elsewhere.answers
    if listed is not None:
        listed.clear()
    return places


def _gone_prefixes(args):
    """Where the backup keeps the listed folders that are gone (args.gone_lines, of
    manifest_backup): nothing of it is touched."""
    return [os.path.splitdrive(folder)[1].strip("\\/").casefold()
            for folder in getattr(args, "gone_lines", None) or ()]


def _gone_lines_text(folders, rows=(), waiting=(), sources=()):
    """The sentence about the manifest's folders that are not there: what the backup has of them
    (`rows`) and the photos found under another name (`waiting`, _wait_for_the_manifest). Once the line is
    out, their copies are moved only when another line (`sources`: the folders of this run) covers
    the place they came from; else the backup no longer looks there, and copies them again."""
    one = len(folders) == 1
    text = (f"LISTED FOLDER{'' if one else 'S'} GONE: {'; '.join(folders)}. The disk is there, the "
            f"folder{' is' if one else 's are'} not: renamed or moved? The other lines go on. Nothing of "
            f"{'its' if one else 'their'} backup is touched"
            + (f" ({_num(len(rows))} files, {_gb(sum(row.size for row in rows))})" if rows else "") + ". ")
    if waiting:
        text += (f"{_num(len(waiting))} of its files lie under another line now, as in "
                 f"{os.path.dirname(waiting[0][0].planned.src)}: they are in the backup under the old name, and "
                 f"are NOT copied a second time. ")
        again = [status for status, row in waiting if not _under_sources(row.source_path, sources)]
        if len(again) < len(waiting):
            text += ("Put the new name in the manifest, or take the line out: the next run then moves "
                     + ("these copies" if not again else f"{_num(len(waiting) - len(again))} of these copies")
                     + " inside the backup, where it can, instead of copying them. ")
        if again:
            text += (f"{'These' if len(again) == len(waiting) else 'The other'} {_num(len(again))} files "
                     f"({_gb(sum(status.planned.size for status in again))}) are copied again under the new name "
                     f"when you take the line of the old name out, because no larger line covers the old "
                     f"place; the old copy stays until a total mirror. To copy nothing twice, give the "
                     f"folder its old name back. ")
        return text.rstrip()
    return text + ("Put the new name in the manifest, or take the line out. A folder under a new name is copied "
                   "again whole, unless a larger line covers its old place.")


def _wait_for_the_manifest(statuses, rows, gone, dest, converted):
    """(the statuses to go on with, [(status, row)] of the ones that wait): new files that the backup holds already
    under a listed folder that is gone (`gone`, _gone_prefixes): the same name, size and date, the copy
    there with its row's size. A shoot with a line of its own that was renamed inside another line
    would be copied again, unattended, although its copy is only moved once the manifest is right."""
    held = {}
    for row in rows:
        if gone and _key_under_prefixes(row.key, gone):
            name, size, mtime_ns = _source_facts(row, converted)
            held.setdefault((name, size), []).append((row, mtime_ns))
    if not held:
        return statuses, []
    tolerance = int(MTIME_TOLERANCE_S * 1_000_000_000)

    def there(status):
        planned = status.planned
        if status.status != ST_NEW:
            return None
        for row, mtime_ns in held.get((os.path.basename(planned.src).casefold(), planned.size), ()):
            with contextlib.suppress(OSError):
                if (abs(mtime_ns - _db_ns(planned.mtime_ns)) <= tolerance and os.stat(
                        _io(os.path.join(dest, row.rel)), follow_symlinks=False).st_size == row.size):
                    return row
        return None
    waiting = [(status, row) for status, row in ((status, there(status)) for status in statuses)
               if row is not None]
    ids = {id(status) for status, _row in waiting}
    return [status for status in statuses if id(status) not in ids], waiting


def _left_behind(rows, prefixes, gone):
    """[(folder on the source, [rows])]: what the backup holds of folders that are in no line of this
    manifest any more and are gone from the disk (a year that got a new name). Proven gone; a
    folder that is there and only not listed is none, nor one of a disk that is not there."""
    tops, found = {}, {}
    for row in rows:
        if _key_under_prefixes(row.key, prefixes) or _key_under_prefixes(row.key, gone):
            continue
        folder = os.path.dirname(row.source_path)
        if folder not in tops:
            top, there = None, folder
            while os.path.dirname(there) != there and not os.path.isdir(_io(there)):
                top, there = there, os.path.dirname(there)
            tops[folder] = top if top is not None and _source_state(top) == SOURCE_MISSING else None
        if tops[folder] is not None:
            found.setdefault(tops[folder], []).append(row)
    return sorted(found.items(), key=lambda item: -sum(row.size for row in item[1]))


def _only_copies(rows, statuses, converted):
    """The backup files among `rows` that this run's plan does not take from any place (the same name,
    size and date): taken out, the backup has no other copy of them."""
    tolerance = int(MTIME_TOLERANCE_S * 1_000_000_000)
    planned = {}
    for status in statuses if rows else ():
        planned.setdefault((os.path.basename(status.planned.src).casefold(), status.planned.size),
                           []).append(_db_ns(status.planned.mtime_ns))
    found = []
    for row in rows:
        name, size, mtime_ns = _source_facts(row, converted)
        if not any(abs(date - mtime_ns) <= tolerance for date in planned.get((name, size), ())):
            found.append(row)
    return found


def _left_behind_text(behind, statuses, args, converted):
    """What a person needs to know of a listed folder that got a new name, before anything is copied:
    how much is copied again, what stays, and how it goes. "" when there is none."""
    if not behind:
        return []
    tolerance = int(MTIME_TOLERANCE_S * 1_000_000_000)
    index = {}
    for number, (_folder, rows) in enumerate(behind):
        for row in rows:
            name, size, mtime_ns = _source_facts(row, converted)
            index.setdefault((name, size), []).append((mtime_ns, number))
    again = {}
    for status in statuses:
        if status.status != ST_NEW or not _will_copy(status, args):
            continue
        for mtime_ns, number in index.get((os.path.basename(status.planned.src).casefold(),
                                           status.planned.size), ()):
            if abs(mtime_ns - _db_ns(status.planned.mtime_ns)) <= tolerance:
                again.setdefault(number, []).append(status)
                break
    lines = []
    for number, (folder, rows) in enumerate(behind[:_BEHIND_SHOWN]):
        size = f"{_num(len(rows))} files, {_gb(sum(row.size for row in rows))}"
        alone = _only_copies(rows, statuses, converted)
        if number in again:
            same = again[number]
            lines.append(f"COPIED AGAIN: {_num(len(same))} files, {_gb(sum(s.planned.size for s in same))}, as in "
                         f"{os.path.dirname(same[0].planned.src)}: the backup has them already as {folder}, "
                         f"which is gone from the source. To copy nothing twice, answer no and give the "
                         f"folder its old name back.")
        lines.append(f"IN NO LINE ANY MORE: {folder} is gone from the source and from the manifest; its "
                     f"copy stays in the backup ({size})"
                     + (f"; {_num(len(alone))} of them have no other copy here: these photos are not selected "
                        f"anywhere else" if alone else "") + ".")
    if len(behind) > _BEHIND_SHOWN:
        rest = [row for _folder, rows in behind[_BEHIND_SHOWN:] for row in rows]
        lines.append(f"... and {_num(len(behind) - _BEHIND_SHOWN)} more folders in no line any more "
                     f"({_num(len(rest))} files, {_gb(sum(row.size for row in rest))}).")
    lines.append("To take such a copy out: a total mirror (menu: [8] -> [2]; mirror_backup.py --total). It takes "
                 "out everything that is in no line, shows the folders and asks for the number of files.")
    return lines


_BEHIND_SHOWN = 5


def _said_key(what, args):
    """The catalog's meta row that remembers what was said last, for these sources."""
    scope = "\n".join(sorted(os.path.normcase(os.path.abspath(source)) for source in args.source))
    return f"said_{what}_{hashlib.sha256(scope.encode('utf-8', 'surrogatepass')).hexdigest()[:12]}"


def _said_now(counts):
    """{short name of a shoot: count}, as the catalog remembers it."""
    return {hashlib.sha256(str(name).casefold().encode("utf-8", "surrogatepass")).hexdigest()[:10]: count
            for name, count in counts.items()}


def _not_said_yet(counts, before):
    """The shoots of `counts` that are new, or have another number, since `before` was said."""
    before = before if isinstance(before, dict) else {}
    return [name for name, count in counts.items()
            if not _said_now({name: count}).items() <= before.items()]


def _read_said(catalog, what, args):
    try:
        return json.loads(catalog.meta(_said_key(what, args)) or "{}")
    except ValueError:
        return {}


def _write_blind(catalog, args, not_listed):
    """Since which day the runs over these sources could not list every folder, so that nothing leaves the backup
    for being gone; forgotten by the first one that could. A run in which nothing changed writes nothing."""
    before = _read_said(catalog, "blind", args)
    if bool(before) != bool(not_listed):
        key = _said_key("blind", args)
        if not_listed:
            catalog.set_meta(key, json.dumps({"since": f"{datetime.now():%Y-%m-%d}"}))
        else:
            catalog.conn.execute("DELETE FROM meta WHERE k=?", (key,))
        catalog.commit()


def _write_said(catalog, what, args, counts):
    text = json.dumps(_said_now(counts), sort_keys=True) if counts else None
    if text != catalog.meta(_said_key(what, args)):
        if text is None:
            catalog.conn.execute("DELETE FROM meta WHERE k=?", (_said_key(what, args),))
        else:
            catalog.set_meta(_said_key(what, args), text)
        catalog.commit()


def _orphan_reason(reason, row, renamed, proof):
    """The one gate before the mirror's trash and orphans\\ (v0.14.3): a source that is not at its place is
    `source_missing` only when it is proven that its photo lies nowhere else (`proof`, _Elsewhere); `renamed` when
    it was found; else `unproven`: not asked, not readable, not to be told apart. That copy stays. `proof` is None
    in a plain backup, which takes nothing out and asks nothing."""
    if reason != "source_missing":
        return reason
    if row.key in renamed:
        return "renamed"
    return reason if proof is None or proof.get(row.key) == "" else "unproven"


def _find_orphans(rows, statuses, prefixes, used_keys, sources=None, states=None, renamed=None,
                  gone=(), proof=None):
    """Catalogued files under the verified prefixes that are neither planned
    now nor consumed by a move. Returns [(reason, row), ...]. A row whose
    source is not under a source of this run (`sources`: another disk that
    shares the folder names) is other_source; only a source proven gone
    (_source_state) is source_missing -- the one --move-orphans moves.
    `states` (a dict) keeps the answer of _source_state per row, for a second
    list of the same run that moves nothing. The other files of a TIFF kept
    as JXL, and a TIFF copy its JXL replaces, count as planned (extra_keys).
    `renamed` (_renamed_places): one that is gone from its place and lies at another one
    that this run does not take is `renamed`, not gone, as long as it is there. `gone`
    (_gone_prefixes): the backup of a listed folder that is not there is `line_gone`. `proof`: _orphan_reason."""
    planned_keys = {status.planned.rel.casefold() for status in statuses}
    planned_keys.update(key for status in statuses for key in status.extra_keys)
    orphans = []
    for row in rows:
        if not _key_under_prefixes(row.key, prefixes):
            continue
        if row.key in planned_keys or row.key in used_keys:
            continue
        if gone and _key_under_prefixes(row.key, gone):
            reason = "line_gone"
        elif sources is not None and not _under_sources(row.source_path, sources):
            reason = "other_source"
        else:
            state = states.get(row.source_path) if states is not None else None
            if state is None:
                state = _source_state(row.source_path)
                if states is not None:
                    states[row.source_path] = state
            reason = ORPHAN_REASONS[state]
            if renamed is not None:
                reason = _orphan_reason(reason, row, renamed, proof)
                if reason == "renamed" and _source_state(renamed[row.key]) != SOURCE_PRESENT:
                    reason = "unproven"         # it was there a moment ago
        orphans.append((reason, row))
    return orphans


def _too_many_orphans(gone, rows):
    return (ORPHANS_MAX_PERCENT > 0 and gone >= max(ORPHANS_MAX_MIN, 1)
            and gone * 100 > ORPHANS_MAX_PERCENT * max(rows, 1))


def _move_orphans(dest, stamp, orphans, catalog, log, info=None):
    """Move source_missing orphans into CATALOG_FOLDER/ORPHANS_FOLDER/<stamp>;
    never a not_selected one. A row whose file is not there goes only with proof that it
    is not (v0.14.1): one that cannot be asked keeps its row, and is an error of the run,
    as one that cannot be moved (`info["errors"]`)."""
    info = {} if info is None else info
    info.setdefault("errors", 0)
    target_root = os.path.join(dest, CATALOG_FOLDER, ORPHANS_FOLDER, stamp)
    try:
        return _move_each_orphan(dest, target_root, orphans, catalog, log, info)
    finally:                    # after a Ctrl+C too: the rows of the files that have moved
        if _whatever_is_pressed(catalog.commit):
            raise KeyboardInterrupt


def _move_each_orphan(dest, target_root, orphans, catalog, log, info):
    moved = 0
    for reason, row in orphans:
        if reason != "source_missing":
            continue
        src = os.path.join(dest, row.rel)
        try:
            if _exists(src):
                target = os.path.join(target_root, row.rel)
                os.makedirs(_io(os.path.dirname(target)), exist_ok=True)
                with _ctrl_c_after():       # the move and the row go together
                    used = _move_aside(src, target)
                    catalog.delete(row.key)
                    log.log(f"ORPHAN {row.rel}"
                            + ("" if used == target else f" (kept as {os.path.basename(used)})"))
                    moved += 1
                _prune_empty_parents(os.path.dirname(src), dest, log)
            elif _group_file_state(src) == "gone":
                catalog.delete(row.key)
                log.log(f"ORPHAN (missing) {row.rel}")
            else:
                info["errors"] += 1
                log.log(f"ERROR ORPHAN {row.rel}: it could not be looked at in the backup; left as it "
                        f"is, with its row")
        except OSError as exc:
            info["errors"] += 1
            log.log(f"ERROR ORPHAN {row.rel}: {exc}; left as it is")
    return moved


def _folder_rows(to_copy):
    """(folder, files, bytes) of what will be copied, grouped by top folder:
    the first rel segment, or the first two when everything shares one."""
    firsts = {status.planned.rel.split("\\")[0] for status in to_copy}
    depth = 2 if len(firsts) == 1 and to_copy else 1
    groups = {}
    for status in to_copy:
        parts = status.planned.rel.split("\\")[:-1]
        folder = "\\".join(parts[:depth]) if parts else ""
        count, nbytes = groups.get(folder, (0, 0))
        groups[folder] = (count + 1, nbytes + status.planned.size)
    return sorted((folder, count, nbytes) for folder, (count, nbytes) in groups.items())


def _folder_summary_lines(folder_rows):
    """The 'to copy by folder' table lines (capped) and how many went to the CSV."""
    lines = []
    cumulative = 0
    width = min(40, max([12] + [len(folder) for folder, _count, _nbytes in folder_rows]))
    for folder, _count, nbytes in folder_rows:
        cumulative += nbytes
        lines.append(f"    {folder:<{width}}{_gb(nbytes):>12}   ({_gb(cumulative)})")
    more = max(0, len(lines) - SUMMARY_FOLDER_LINES)
    return lines[:SUMMARY_FOLDER_LINES], more


def _inside_name_lines(inside):
    """The session subfolders left out, grouped by name, the biggest first:
    a folder that is not an outtake stands out next to _OUTTAKES."""
    groups = {}
    for _session, name, count, nbytes in inside:
        entry = groups.setdefault(name.casefold(), [name, 0, 0])
        entry[1] += count
        entry[2] += nbytes
    biggest = sorted(groups.values(), key=lambda item: (-item[2], item[0].casefold()))
    biggest = biggest[:SUMMARY_INSIDE_NAMES]
    return [_summary_row(f"    {name}", count, nbytes) for name, count, nbytes in biggest]


def _orphan_csv_rows(orphans):
    return [(reason, row.rel, row.size, row.source_path, row.copied_at)
            for reason, row in orphans]


# ---- TIFF kept as JXL (jxl-photo) ------------------------------------------------------------
class _ConvertFailed(Exception):
    """A TIFF or JPEG that could not be kept as JXL: it is copied as it is
    instead. `counts`: whether the failure may say something about the file
    itself, towards CONVERT_GIVE_UP_AFTER -- never a file that cannot be read
    or changed meanwhile, never a converter that could not be started
    (v0.14.0-rc6 review, M2), never one that met a work disk short of room
    (`no_room`, v0.14.1-rc3)."""

    def __init__(self, message, counts=True, no_room=False):
        super().__init__(message)
        self.counts = counts and not no_room
        self.no_room = no_room


@dataclass
class _Conversion:
    source_size: int
    source_mtime_ns: int
    source_sha256: str
    work: str               # the conversion's own folder (under JXL_WORK_FOLDER)
    files: list             # [(name, path, size, mtime_ns, sha256, page)], page 0 first
    kind: str = "tiff"      # "tiff" or "jpeg"
    lossless: object = None     # 1 / 0 / None (see _Converted)
    seconds: dict = field(default_factory=dict)  # the worker's time: "read" (the source's
                                # SHA-256), "convert" (jxl-photo), "proof" (the JPEG rebuilt,
                                # a TIFF's marks), for the TIMING line (v0.14.0-rc6 review, P0)
    left_out: list = None   # JP-25 (rc11): [(kind, what)] the JXL would leave out of its TIFF
                            # (its marks, or the serve answer's not_perfect): the TIFF is kept
                            # as it is and no JXL is placed (`files` then has no hashes)
    notes: list = None      # rc12 (PB-1b, item 1): [(class, reason)] of the serve answer's
                            # not_perfect entries that decided nothing (no mark says them: a
                            # metadata finding of the last check): the JXL is kept, and they
                            # are logged (NOT PERFECT) and counted, for the owner to see
    jxlphoto_left_out: str = None   # rc13 (JP-26): why jxl-photo left the file out on purpose
                            # (an original it copied beside a JXL): no JXL (`files` empty); the
                            # file is copied as it is (_keep_left_out), not a failure


def _tiff_lossless(profile, tokens):
    """Whether a TIFF's JXL is lossless: the distance its class got (jxl-photo's
    marks, JP-17: jxlphoto-scan -> scan_distance, jxlphoto-origin:tiff8 ->
    eight_bit_distance, else distance) is 0. Without the marks: 1 when the
    profile's three distances are 0, 0 when none is, None (not known) else."""
    distances = (profile["distance"], profile["scan_distance"], profile["eight_bit_distance"])
    if tokens.get("jxlphoto-scan"):
        return int(profile["scan_distance"] == 0)
    origin = [value.casefold() for value in tokens.get("jxlphoto-origin", [])]
    if origin == ["tiff8"]:
        return int(profile["eight_bit_distance"] == 0)
    if origin == ["tiff16"]:
        return int(profile["distance"] == 0)
    if all(value == 0 for value in distances):
        return 1
    if all(value > 0 for value in distances):
        return 0
    return None


def _group_lossless(values):
    """The `lossless` of a TIFF's JXL group from its pages' (rc9, N4 of the rc6
    review): 1 only when EVERY page is lossless, 0 when any page is lossy,
    None (not known) else -- never a lossy page under a lossless flag."""
    values = list(values)
    if any(value == 0 for value in values):
        return 0
    if values and all(value == 1 for value in values):
        return 1
    return None


_TEST_KINDS = {"dev": 0, "alpha": 1, "a": 1, "beta": 2, "b": 2, "rc": 3}
_TEST_SUFFIX = re.compile(r"^[-_.]?(dev|alpha|a|beta|b|rc)\.?(\d+)", re.IGNORECASE)


def _version_key(text):
    """(major, minor, patch, final, kind, number) of the first X.Y.Z in `text`,
    or None. A test version of X.Y.Z (2.30.0-rc1, 2.17.0_beta1) comes before
    X.Y.Z itself: it may not hold what X.Y.Z holds. Test versions of one number
    go dev < alpha < beta < rc, then by their own number (2.31.2-dev1 <
    2.31.2-dev2 < 2.31.2; 2.31.0_beta4 < 2.31.0-rc1 < 2.31.0-rc3 < 2.31.0;
    v0.14.0-rc7: before, any suffix's number counted, and beta4 passed for
    rc3; v0.14.0-rc11: `dev` -- before, every devN was the oldest of its
    X.Y.Z, so dev1 passed for dev2). A suffix that is none of them is older
    than all of them: the conservative answer."""
    match = re.search(r"(\d+)\.(\d+)\.(\d+)(\S*)", str(text or ""))
    if not match:
        return None
    major, minor, patch, rest = match.groups()
    numbers = (int(major), int(minor), int(patch))
    if not rest:
        return numbers + (1, 0, 0)
    suffix = _TEST_SUFFIX.match(rest)
    if not suffix:
        return numbers + (0, -1, 0)
    return numbers + (0, _TEST_KINDS[suffix.group(1).casefold()], int(suffix.group(2)))


def _temp_problem():
    """Why this process may not start another one, or None: with a TMP of 261 characters or
    more (TEMP counts when there is no TMP) Windows leaves the new process suspended for
    ever, without a word (260 passes; measured on build 26300)."""
    name = next((name for name in ("TMP", "TEMP") if os.environ.get(name)), None)
    length = len(os.environ[name]) if name else 0
    if os.name != "nt" or length <= 260:
        return None
    return (f"the {name} variable has {length} characters, and Windows hangs every program that is "
            f"started with more than 260. Set {name} to a shorter folder (in this window: set "
            f"{name}=C:\\Temp), then run again")


def _jxlphoto_problem(path, minimum=None):
    """Why `path` cannot run jxl-photo, or None: also a jxl-photo that does not
    say its version, or one older than `minimum` (JXLPHOTO_MIN_VERSION; the
    restore gives JXLPHOTO_RESTORE_MIN_VERSION) -- the contract,
    docs/jxlphoto_contract.md, JP-1. Runs `encode --version` once per path."""
    minimum = minimum or JXLPHOTO_MIN_VERSION
    if not path:
        return "JXLPHOTO is not set (the path of jxl-photo's jxl_photo.py or jxl-photo.exe)"
    if not path.casefold().endswith((".py", ".exe")):
        return f"JXLPHOTO must be jxl-photo's jxl_photo.py or jxl-photo.exe, not {path}"
    if not os.path.isfile(_io(path)):
        return f"jxl-photo not found: {path}"
    problem = _temp_problem()
    if problem:
        return problem
    version = _jxlphoto_version(path)
    key = _version_key(version)
    if key is None:
        said = _JXLPHOTO_SAID.get(path)
        return (f"{path} did not say its version (`encode --version`, JP-1 of "
                f"docs/jxlphoto_contract.md): "
                + (f"it said: {said}" if said else f"is it jxl-photo {minimum} or newer?"))
    if key < _version_key(minimum):
        return (f"{version} is older than {minimum}, the first that keeps "
                f"photo-backup's contract (docs/jxlphoto_contract.md): update jxl-photo")
    return None


def _jxlphoto_command(path):
    """The command that runs jxl-photo: the script with this Python (-B: no
    __pycache__ beside it -- the restore may run the copy kept in a backup,
    which it never writes to), or the exe."""
    if path.casefold().endswith(".py"):
        return [sys.executable, "-B", path]
    return [path]


# jxl-photo's commands are scripts beside jxl_photo.py, which only hands them
# on (its _BACKEND_COMMANDS; docs/jxlphoto_contract.md, JP-19).
_JXLPHOTO_BACKENDS = {"encode": "jxl_tiff_encoder", "decode": "jxl_tiff_decoder",
                      "transcode": "jxl_jpeg_transcoder"}
# Runs one of them as __main__ through Python's import system: its bytecode is
# kept (in _jxlphoto_env's PYTHONPYCACHEPREFIX), never compiled again. Nothing
# of the current folder is importable.
_JXLPHOTO_BOOT = ("import os, runpy, sys\n"
                  "folder, module = sys.argv[1], sys.argv[2]\n"
                  "sys.path[:] = [folder] + [p for p in sys.path if p not in ('', '.', os.getcwd())]\n"
                  "sys.argv = [os.path.join(folder, module + '.py')] + sys.argv[3:]\n"
                  "runpy.run_module(module, run_name='__main__', alter_sys=True)\n")


def _jxlphoto_argv(path, arguments):
    """The whole command line of one jxl-photo command (v0.14.0-rc4). A script
    whose command has its own script beside it (JP-19) runs that one as a
    module: Python reads its bytecode from this tool's cache instead of
    compiling jxl_photo.py and the backend again (19,000 lines, 0.4 s of CPU)
    at every start, which photo-backup makes once per photo. Anything else --
    the exe, an older layout, the fake of the tests -- as before."""
    module = _JXLPHOTO_BACKENDS.get(arguments[0]) if arguments else None
    if module and path.casefold().endswith(".py"):
        folder = os.path.dirname(os.path.abspath(path))
        if os.path.isfile(_io(os.path.join(folder, module + ".py"))):
            return [sys.executable, "-c", _JXLPHOTO_BOOT, folder, module] + list(arguments[1:])
    return _jxlphoto_command(path) + list(arguments)


def _jxlphoto_env(log_dir=None, temp_dir=None):
    """jxl-photo's environment: its log goes to `log_dir` (a conversion's own
    folder, which keeps it only when the conversion failed: _keep_jxlphoto_log)
    or to this tool's log folder -- never beside the copy kept in a backup --,
    no update check (no network from a backup), UTF-8 output, and no settings
    overlay (JXLPHOTO_SETTINGS set empty, JP-21): a .jxl_script_settings.json
    beside jxl-photo or in the user's folder is made for its own presets (a
    TEMP_DIR on another disk, its tags), and a backup runs jxl-photo's own
    defaults, the ones the contract test checks. Its bytecode goes to this
    tool's cache, `pycache` in the log folder (PYTHONPYCACHEPREFIX): every
    Python started with it reads and writes there and never a __pycache__
    beside a script -- the restore may run the copy kept in a backup, which it
    never writes to. `temp_dir` (a conversion's own folder, v0.14.0-rc5): its
    temp files (exiftool's argument files, a decode's fallback PNG) go there
    through TMPDIR, TEMP and TMP -- jxl-photo's TEMP_DIR is unset without
    the overlay, so Python's tempfile reads them --, never to the system's
    temp folder when the work folder is somewhere else (--work-dir), and
    they go away with the conversion's folder."""
    env = dict(os.environ)
    if temp_dir:
        for name in ("TMPDIR", "TEMP", "TMP"):
            env[name] = temp_dir
    env["JXLPHOTO_LOG_DIR"] = log_dir or os.path.join(os.path.abspath(LOG_DIR), "jxl-photo")
    env["JXLPHOTO_SETTINGS"] = ""
    env["JXLPHOTO_NO_UPDATE_CHECK"] = "1"
    env.pop("PYTHONDONTWRITEBYTECODE", None)
    env["PYTHONPYCACHEPREFIX"] = os.path.join(os.path.abspath(LOG_DIR), "pycache")
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _jxlphoto_encode_args(tiff, folder, profile):
    """The encode command photo-backup gives jxl-photo (docs/jxlphoto_contract.md,
    JP-2): one TIFF into a folder of its own, the profile's three distances, and
    --verify-roundtrip: since jxl-photo 2.31.0-rc1 every page is decoded and
    compared with its TIFF page before it takes its name, and a page that fails
    or cannot be checked is an error with no JXL (JP-20; it needs djxl on PATH).
    Up to 2.30.x the flag checked nothing here."""
    return ["encode", tiff, folder, "--mode", "0",
            "--distance", str(profile["distance"]),
            "--scan-distance", str(profile["scan_distance"]),
            "--eight-bit-distance", str(profile["eight_bit_distance"]),
            "--effort", str(TIFF_JXL_EFFORT), "--workers", "1", "--verify-roundtrip"]


def _free_ram_gb():
    """The RAM free now, in GB (Windows), or None when it cannot be asked."""
    if os.name != "nt":
        return None
    try:
        import ctypes

        class _Status(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong),
                        ("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong),
                        ("page_total", ctypes.c_ulonglong), ("page_free", ctypes.c_ulonglong),
                        ("virtual_total", ctypes.c_ulonglong), ("virtual_free", ctypes.c_ulonglong),
                        ("extended", ctypes.c_ulonglong)]
        status = _Status()
        status.length = ctypes.sizeof(_Status)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return None
        return status.free / 1e9
    except (OSError, AttributeError, ValueError):
        return None


def _physical_cores():
    """The CPU's physical cores (Windows: GetLogicalProcessorInformationEx), or
    None when they cannot be counted."""
    if os.name != "nt":
        return None
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        relation_core = 0                   # RelationProcessorCore
        size = ctypes.c_ulong(0)
        kernel32.GetLogicalProcessorInformationEx(relation_core, None, ctypes.byref(size))
        if not size.value:
            return None
        buffer = ctypes.create_string_buffer(size.value)
        if not kernel32.GetLogicalProcessorInformationEx(relation_core, buffer,
                                                         ctypes.byref(size)):
            return None
        count = offset = 0
        while offset + 8 <= size.value:     # SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX
            relationship, entry = struct.unpack_from("<iI", buffer, offset)
            if entry <= 0:
                break
            count += relationship == relation_core
            offset += entry
        return count or None
    except (OSError, AttributeError, ValueError, struct.error):
        return None


def _jxl_workers():
    """How many files are converted at the same time: JXL_WORKERS, or (0) one
    per physical core -- measured 2026-11-19 on 16 cores: 12 to 32 at a time
    give the same speed, and 16 leaves a third of the CPU free and half the
    writers --, one per logical CPU where the cores cannot be counted."""
    if JXL_WORKERS > 0:
        return JXL_WORKERS
    return max(1, _physical_cores() or os.cpu_count() or 1)


def _jxl_tiff_workers():
    """How many of them may be TIFFs: JXL_TIFF_WORKERS, or (0) a quarter of the
    CPUs, at most one per 4 GB of free RAM, at least one."""
    if JXL_TIFF_WORKERS > 0:
        return JXL_TIFF_WORKERS
    count = max(1, (os.cpu_count() or 1) // 4)
    free = _free_ram_gb()
    if free:
        count = min(count, max(1, int(free // 4)))
    return count


DJXL_MISSING = ("djxl is not on PATH: jxl-photo needs it to check every page of a TIFF it "
                "converts (docs/jxlphoto_contract.md, JP-20)")


def _djxl_on_path():
    """The djxl jxl-photo itself finds (on PATH, the one it checks the pages of
    an encode with: JP-20), or None. Not DJXL: that setting is photo-backup's
    own choice for the JPEG proof."""
    return shutil.which("djxl")


def _work_folder_name_problem():
    """Why JXL_WORK_FOLDER is not one plain folder name, or None: with "" or
    ".." the folders a run sweeps would be another folder's (rc4 review)."""
    name = JXL_WORK_FOLDER
    if (not isinstance(name, str) or not name.strip() or name.strip(" .") == ""
            or any(char in name for char in "\\/:%")):
        return (f"JXL_WORK_FOLDER must be one plain folder name (not empty, no \\, /, : or %), "
                f"not {name!r}")
    return None


# Windows hangs a program whose TMP is a path of 261 characters or more (TEMP counts only
# when there is no TMP) when it starts a program of its own (measured on build 26300: jxl-photo's
# first djxl stays suspended until the timeout; v0.14.0-rc6 review, M1).
# jxl-photo's temp folder is kept under this many characters.
_JXL_TEMP_MAX_CHARS = 240
_WORK_TEMP_EXTRA = 20       # <work folder>\<process number>\<index>\temp, past the work folder


def _work_parent(work_dir=None):
    """Where the conversions' folders are: `work_dir` (--work-dir; None =
    JXL_WORK_DIR), "" = the system's temp folder, + JXL_WORK_FOLDER."""
    base = JXL_WORK_DIR if work_dir is None else work_dir
    return os.path.join(os.path.abspath(base or tempfile.gettempdir()), JXL_WORK_FOLDER)


def _work_dir_errors(sources, dest, work_dir=None):
    """Why the conversions cannot run in their work folder, or []: a plain
    JXL_WORK_FOLDER, a work folder (`work_dir`: --work-dir, None = JXL_WORK_DIR;
    "" = the system's temp folder) that exists, outside every source
    (read-only) and outside the backup -- the default one too: a source that
    holds the system's temp folder needs the work folder somewhere else. A '%'
    in the work folder's path is refused too (JP-22): jxl-photo keeps its temp
    files there and ExifTool reads a '%' in a file name as a format code."""
    problem = _work_folder_name_problem()
    if problem:
        return [problem]
    base_setting = JXL_WORK_DIR if work_dir is None else work_dir
    who = "JXL_WORK_DIR" if work_dir is None or work_dir == JXL_WORK_DIR else "--work-dir"
    work = _work_parent(work_dir)
    where = "" if base_setting else " (the system's temp folder)"
    errors = [f"{who} overlaps a source: the conversions would run in {work}{where}, "
              f"inside or above {source}{_really(work, source)}; set {who} elsewhere"
              for source in sources if _overlaps(work, source)]
    if _overlaps(work, dest):
        errors.append(f"{who} overlaps the destination: the conversions would run in "
                      f"{work}{where}, inside or above {dest}{_really(work, dest)}")
    if "%" in work:
        hint = who if base_setting else "--work-dir (or JXL_WORK_DIR)"
        errors.append(f"{who} has a '%' in its path: the conversions would run in {work}{where}, "
                      f"and jxl-photo keeps its temp files there -- ExifTool reads a '%' in a file "
                      f"name as a format code (JP-22); set {hint} to a folder without '%'")
    if len(work) + _WORK_TEMP_EXTRA >= _JXL_TEMP_MAX_CHARS:
        hint = who if base_setting else "--work-dir (or JXL_WORK_DIR)"
        errors.append(f"{who} is too deep: the conversions would run in {work}{where}, and "
                      f"jxl-photo's temp folders there would be about "
                      f"{len(work) + _WORK_TEMP_EXTRA} characters long -- Windows hangs a program "
                      f"whose temp folder has 260 or more; set {hint} to a shorter folder")
    base = os.path.dirname(work)
    if not os.path.isdir(_io(base)):
        errors.append(f"{who} does not exist or is not a folder: {base}")
    return errors


_DJXL_FOUND = {}


def _djxl_path():
    """libjxl's djxl for rebuilding a JPEG (DJXL; "" = on PATH), or None:
    then jxl-photo rebuilds it (slower, the same bytes)."""
    if DJXL.strip().casefold() == "none":
        return None
    if DJXL.strip():
        return DJXL if os.path.isfile(_io(DJXL)) else None
    if "path" not in _DJXL_FOUND:
        _DJXL_FOUND["path"] = shutil.which("djxl")
    return _DJXL_FOUND["path"]


def _rebuild_jpeg(jxl, jxlphoto, folder, timeout_s, data=None, log_dir=None, temp_dir=None,
                  servers=None):
    """The bytes of the JPEG rebuilt from `jxl` (a JPEG kept as JXL): libjxl's
    djxl reading the JXL from stdin and writing the JPEG to stdout (JP-18: no
    path is ever given to it, no file is written), else jxl-photo into
    `folder` (JP-16; its log in `log_dir` and its temp files in `temp_dir`,
    see _jxlphoto_env; a job of `servers` when given, _jxlphoto_call). Raises
    _ConvertFailed."""
    djxl = _djxl_path()
    if djxl is not None:
        if data is None:                # `data`: the JXL's bytes, read already
            with open(_io(jxl), "rb") as handle:
                data = handle.read()
        command = ([sys.executable, "-B", djxl] if djxl.casefold().endswith(".py") else [djxl])
        try:
            run = _run_converter(command + ["-", "-", "--output_format", "jpeg",
                                            "--num_threads=1"], timeout_s, data=data)
        except subprocess.TimeoutExpired:
            raise _ConvertFailed(f"djxl took more than {timeout_s // 60} min")
        except OSError as exc:
            raise _ConvertFailed(f"djxl could not be started: {exc}", counts=False)
        if run.returncode != 0 or not run.stdout:
            said = _tail(run.stderr.decode("utf-8", "replace"))
            raise _ConvertFailed(f"djxl could not rebuild the JPEG (exit {run.returncode}, "
                                 f"JP-18): {said}")
        return run.stdout
    os.makedirs(_io(folder), exist_ok=True)
    try:
        run = _jxlphoto_call(servers, jxlphoto, _jxlphoto_rebuild_args(jxl, folder), timeout_s,
                             log_dir, temp_dir)
    except subprocess.TimeoutExpired:
        raise _ConvertFailed(f"jxl-photo took more than {timeout_s // 60} min")
    except OSError as exc:
        raise _ConvertFailed(f"jxl-photo could not be started: {exc}", counts=False)
    with os.scandir(_io(folder)) as listing:
        made = [entry.name for entry in listing if entry.is_file(follow_symlinks=False)
                and entry.name.casefold().endswith((".jpg", ".jpeg"))]
    if run.returncode != 0 or len(made) != 1:
        raise _ConvertFailed(f"the JPEG could not be rebuilt from its JXL (exit "
                             f"{run.returncode}, {len(made)} JPEG, JP-16)")
    with open(_io(os.path.join(folder, made[0])), "rb") as handle:
        return handle.read()


def _jxlphoto_transcode_args(jpeg, folder):
    """The command that keeps a JPEG as JXL (JP-15): jxl-photo's lossless JPEG
    transcode, never a lossy route (--force-transcode)."""
    return ["transcode", jpeg, folder, "--mode", "0", "--workers", "1",
            "--effort", str(JPEG_JXL_EFFORT), "--force-transcode"]


def _jxlphoto_rebuild_args(jxl, folder):
    """The command that rebuilds a JPEG from its JXL (JP-16): the same bytes."""
    return ["transcode", jxl, folder, "--mode", "0", "--workers", "1", "--format", "jpeg"]


def _jxlphoto_decode_args(folder, out):
    """The decode command the restore gives jxl-photo (JP-10): the JXL files of
    one TIFF in `folder`, back as one TIFF in `out`, with the pages and bit
    depths the TIFF had and no preview page of jxl-photo's own."""
    return ["decode", folder, out, "--mode", "0", "--workers", "1",
            "--depth-policy", "preserve_original", "--no-preview"]


# ---- Stopping with Ctrl+C (v0.14.0-rc5) -----------------------------------------------------------
# The converters running now (jxl-photo, djxl): Ctrl+C ends them, with what
# they started, instead of waiting for work whose result would be thrown away.
_CONVERTERS = set()
_CONVERTERS_LOCK = threading.Lock()
_STOPPING = threading.Event()       # Ctrl+C: no converter starts, the running ones end

STOP_SAYING = ("Ctrl+C: stopping at a safe point -- a few seconds (Ctrl+C again: at once; "
               "the next run cleans up)...")
STOPPED_SAYING = ("Stopped (Ctrl+C). What was copied is in the backup and in its catalog; the next "
                  "run goes on from where this one stopped. Nothing is being written now: the disk "
                  "can be removed.")


def _start_output():
    """Every script's first step: each line goes out when it is printed, also
    into a pipe or a file (a scheduled run's log, another program reading it):
    block by block, a progress line or a stop could wait minutes to be seen
    (v0.14.0-rc5). Into a pipe or a file Python wrote the system's code page,
    where ～ and Japanese names became '?': there it now writes UTF-8, unless
    PYTHONIOENCODING says otherwise (v0.14.0-rc6). A character that cannot be
    written is replaced, never an error."""
    for stream in (sys.stdout, sys.stderr):
        options = {"errors": "replace", "line_buffering": True}
        try:
            if not stream.isatty() and not os.environ.get("PYTHONIOENCODING"):
                options["encoding"] = "utf-8"
        except (AttributeError, OSError, ValueError):
            pass
        try:
            stream.reconfigure(**options)
        except (AttributeError, OSError, ValueError):
            pass


def _tell(text):
    """A line for the person waiting, at once; a console that is gone (its
    window closed) never stops what is being finished."""
    try:
        print(text, flush=True)
    except (OSError, ValueError):
        pass


def _say_stopping(log=None):
    """The first thing Ctrl+C prints, at once, and only once per run: a stop
    that takes a moment must never look like a program that hangs."""
    if not _STOPPING.is_set():
        _STOPPING.set()
        _tell(STOP_SAYING)
        if log is not None:
            log.log("INTERRUPTED (Ctrl+C): stopping at a safe point")


def _kill_tree(process):
    """End a converter and what it started (jxl-photo runs cjxl, djxl and
    exiftool): taskkill /T on Windows, else the process itself."""
    if process.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        process.kill()
    except OSError:
        pass


def _stop_converters():
    """Ctrl+C: no converter starts any more and every running one ends now.
    How many were running."""
    with _CONVERTERS_LOCK:
        _STOPPING.set()
        running = list(_CONVERTERS)
    for process in running:
        _kill_tree(process)
    return len(running)


def _run_converter(argv, timeout_s, env=None, data=None):
    """subprocess.run(argv, capture_output=True, timeout=timeout_s) for a
    converter, known to _stop_converters while it runs. A timeout ends it with
    what it started (subprocess.run ended only the converter itself). `data`:
    bytes for its stdin, and bytes come out; without it stdin is closed and the
    output is text (UTF-8). After Ctrl+C a converter does not start (OSError)."""
    if _STOPPING.is_set():
        raise OSError("not started: the run is stopping (Ctrl+C)")
    text = {"text": True, "encoding": "utf-8", "errors": "replace"} if data is None else {}
    process = subprocess.Popen(argv, stdin=subprocess.DEVNULL if data is None else subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, **text)
    with _CONVERTERS_LOCK:
        _CONVERTERS.add(process)
        stopping = _STOPPING.is_set()
    try:
        if stopping:                    # Ctrl+C came while it started
            _kill_tree(process)
        try:
            stdout, stderr = process.communicate(data, timeout=timeout_s)
        except BaseException:
            _kill_tree(process)
            process.communicate()
            raise
    finally:
        with _CONVERTERS_LOCK:
            _CONVERTERS.discard(process)
    return subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)


def _wait_ending(futures, what):
    """After Ctrl+C: wait until `futures` are done (their converters were
    ended, so it is short), saying so every PROGRESS_EVERY_S. A second Ctrl+C
    stops the waiting: False."""
    started = said = time.monotonic()
    try:
        while True:
            running = [future for future in futures if not future.done()]
            if not running:
                return True
            _wait_futures(running, timeout=0.5)     # Ctrl+C reaches a wait only when it ends
            now = time.monotonic()
            if now - said >= PROGRESS_EVERY_S:
                _tell(f"  still stopping: {_num(len(running))} {what} ending "
                      f"({_hms(now - started)}; Ctrl+C again: at once)")
                said = now
    except KeyboardInterrupt:
        return False


@contextlib.contextmanager
def _ctrl_c_after():
    """A few steps that go together (a group's names and its catalog rows):
    Ctrl+C pressed meanwhile is raised when they are done. On the main thread
    only (the one Ctrl+C reaches); elsewhere nothing changes."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    pressed = []
    try:
        before = signal.signal(signal.SIGINT, lambda signum, frame: pressed.append(signum))
    except (ValueError, OSError):
        yield
        return
    if before is None:                  # a handler not set from Python: Python's own then
        before = signal.default_int_handler
    try:
        yield
    except BaseException as exc:
        signal.signal(signal.SIGINT, before)
        if pressed and not isinstance(exc, KeyboardInterrupt):
            raise KeyboardInterrupt from exc
        raise
    signal.signal(signal.SIGINT, before)
    if pressed:
        raise KeyboardInterrupt


def _whatever_is_pressed(act):
    """Steps that must be done now (the rows of what has moved already): `act` runs once and
    whole, however often and whenever Ctrl+C is pressed (v0.14.1). Whether it was: the
    caller stops then, or is stopping already."""
    done = pressed = False
    while not done:
        try:
            with _ctrl_c_after():       # a key pressed right before the steps are held skips
                act()                   # them: once more then
                done = True
        except KeyboardInterrupt:
            pressed = True
    return pressed


def _run_jxlphoto(path, arguments, timeout_s, log_dir=None, temp_dir=None):
    """Run jxl-photo with `arguments`; the CompletedProcess (OSError and
    subprocess.TimeoutExpired go to the caller). `log_dir`, `temp_dir`: see
    _jxlphoto_env. Ctrl+C ends it (_run_converter)."""
    return _run_converter(_jxlphoto_argv(path, arguments), timeout_s,
                          env=_jxlphoto_env(log_dir, temp_dir))


_JXLPHOTO_VERSIONS = {}
_JXLPHOTO_SAID = {}         # {path: the last line it printed instead of its version}: a missing Python package


def _jxlphoto_version(path):
    """'jxl-photo 2.30.2' from the encoder's own --version; 'jxl-photo ?' when
    it does not answer."""
    if path not in _JXLPHOTO_VERSIONS:
        text = ""
        try:
            run = _run_jxlphoto(path, ["encode", "--version"], 120)
            text = (run.stdout or run.stderr or "").strip().splitlines()
            _JXLPHOTO_SAID[path] = _tail(run.stderr or run.stdout, 1)[:300]
            text = text[0].strip() if text else ""
        except (OSError, subprocess.SubprocessError) as exc:
            _JXLPHOTO_SAID[path] = str(exc)[:300]
            text = ""
        match = re.search(r"(\d+\.\d+\.\d+\S*)", text)
        _JXLPHOTO_VERSIONS[path] = f"jxl-photo {match.group(1)}" if match else "jxl-photo ?"
    return _JXLPHOTO_VERSIONS[path]


def _tail(text, lines=4):
    kept = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    return " | ".join(kept[-lines:])


_JXLPHOTO_ERROR = re.compile(r"^(?:\d\d:\d\d:\d\d \| )?ERROR\b(?: \| |:\s*)?")


_JXLPHOTO_LOG_LINE = re.compile(r"^\d\d:\d\d:\d\d \| ")             # a line of jxl-photo's log
_JXLPHOTO_USAGE_ERROR = re.compile(r"^[\w.-]+\.(?:py|exe): error: ")  # argparse's refusal (JP-22)
_JXLPHOTO_RULE = re.compile(r"^-{10,}$")                            # the line of dashes that ends a list
_JXLPHOTO_SAID_CHARS = 600                                          # at most, in CONVERT FAILED


def _jxlphoto_said(run):
    """What jxl-photo's output says about a failure: its first two ERROR lines,
    each with the lines under it that carry no time (up to the dashes that end
    a run's list of files) -- cjxl's own message: the
    ERROR line keeps only its end, at times the end of cjxl's banner -- without
    the time; else the error argparse printed (a refused temp folder, JP-22:
    no ERROR line then); else its last lines. Never the WARNING recap a run
    with errors ends with (jxl-photo 2.31.0-rc3), nor the line --summary-json
    prints (rc13: 600 characters of JSON). At most _JXLPHOTO_SAID_CHARS."""
    text = (run.stdout or "") + "\n" + (run.stderr or "")
    text = "\n".join(line for line in text.splitlines()
                     if not line.strip().startswith("##JXLSUM##"))
    records, current = [], None
    for line in text.splitlines():
        stripped = line.strip()
        if _JXLPHOTO_ERROR.match(stripped):
            current = [_JXLPHOTO_ERROR.sub("", stripped, count=1)]
            records.append(current)
        elif (current is not None and stripped and not _JXLPHOTO_LOG_LINE.match(stripped)
              and not _JXLPHOTO_RULE.match(stripped)):
            current.append(stripped)
        else:
            current = None
    said = [" / ".join(part for part in record[:4] if part) for record in records]
    said = [item for item in said if item]
    if said:
        result = " | ".join(said[:2])
    else:
        usage = [line.strip() for line in text.splitlines()
                 if _JXLPHOTO_USAGE_ERROR.match(line.strip())]
        result = usage[-1] if usage else _tail(text)
    return _cap_said(result)


# ---- jxl-photo's serve mode (v0.14.0-rc7, JP-23) -------------------------------------------------
_JXLPHOTO_SERVE_SINCE = "2.31.0-rc3"    # the first jxl-photo with --serve (JP-23)
_SERVE_PROTOCOL = 1                     # the "serve" number its first line says
_SERVE_START_S = 120                    # it says it serves within this, or it is not used
_SERVE_END_S = 30                       # it ends within this once its stdin is closed, or is ended
_SERVE_JOBS_MAX = 2000                  # a process that ran this many files is ended; the next file
                                        # starts a new one (whatever one could keep, it keeps for a while)


def _serve_wanted(tool):
    """Whether jxl-photo `tool` ('jxl-photo 2.31.0-rc3', _jxlphoto_version)
    runs in serve mode: JXLPHOTO_SERVE, and a version that has it."""
    key = _version_key(tool)
    return bool(JXLPHOTO_SERVE and key is not None
                and key >= _version_key(_JXLPHOTO_SERVE_SINCE))


def _jxl_timeout_s():
    """JXL_TIMEOUT_MIN in seconds (at least one minute)."""
    return max(JXL_TIMEOUT_MIN, 1) * 60


def _cap_said(text):
    """What jxl-photo said about a failure, at most _JXLPHOTO_SAID_CHARS."""
    text = str(text or "").strip()
    if len(text) > _JXLPHOTO_SAID_CHARS:
        text = text[:_JXLPHOTO_SAID_CHARS - 3] + "..."
    return text


@dataclass
class _JxlRun:
    """What one jxl-photo command did: its exit code and what it said about a
    failure (_jxlphoto_said of a single call, the answer's error of a job).
    `not_perfect` (rc11): a serve answer's list of what did not become a
    perfect JXL ([{file, class, reason, output, action, retry}], jxl-photo
    2.31.2), only when it is a list of objects; None from a single call.
    `summary` (rc13, JP-26): the same list from a single call's
    `--summary-json` line (_jxlphoto_summary), only when it was asked for
    (`summary=True`) and is a list of objects; read only for JP-26."""
    returncode: int
    said: str
    not_perfect: list = None
    summary: list = None


class _ServeUnavailable(Exception):
    """jxl-photo's serve process could not start or does not speak the protocol:
    the run goes on with one jxl-photo per file."""


class _ServeLost(Exception):
    """The job could not be handed to the serve process (it had ended): nothing
    of the job was done."""


class _JxlServer:
    """One jxl-photo serve process (JP-23), used by one thread at a time: it
    converts file after file, so Python, its imports and ExifTool start once."""

    def __init__(self, jxlphoto, command, options, folder, log_dir=None):
        self.jxlphoto, self.command, self.options = jxlphoto, command, list(options)
        self.folder = folder            # its own folder: temp\ (its TEMP), stderr.txt
        self.log_dir = log_dir or os.path.join(folder, "log")   # its JXLPHOTO_LOG_DIR
        self.process = None
        self.lines = queue.SimpleQueue()    # its stdout lines (bytes); None: it ended
        self.jobs = 0
        self.log_file = None
        self.reader = None

    def _stderr_text(self):
        try:
            with open(_io(os.path.join(self.folder, "stderr.txt")), "rb") as handle:
                return _tail(handle.read().decode("utf-8", "replace"))
        except OSError:
            return ""

    def _next(self, timeout):
        return self.lines.get(timeout=timeout)

    def _read_lines(self):
        try:
            for line in self.process.stdout:
                self.lines.put(line)
        except (OSError, ValueError):
            pass
        finally:
            self.lines.put(None)

    def _unregister(self):
        with _CONVERTERS_LOCK:
            _CONVERTERS.discard(self.process)

    def start(self):
        """Start it and read its first line. Raises OSError (could not be
        started, or the run is stopping) and _ServeUnavailable."""
        if _STOPPING.is_set():
            raise OSError("not started: the run is stopping (Ctrl+C)")
        temp = os.path.join(self.folder, "temp")
        os.makedirs(_io(temp))
        os.makedirs(_io(self.log_dir), exist_ok=True)
        stderr = open(_io(os.path.join(self.folder, "stderr.txt")), "wb")
        try:
            self.process = subprocess.Popen(
                _jxlphoto_argv(self.jxlphoto, [self.command, "--serve", *self.options]),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr,
                env=_jxlphoto_env(self.log_dir, temp))
        finally:
            stderr.close()
        with _CONVERTERS_LOCK:
            _CONVERTERS.add(self.process)
            stopping = _STOPPING.is_set()
        if stopping:                    # Ctrl+C came while it started
            _kill_tree(self.process)
        self.reader = threading.Thread(target=self._read_lines, name="jxl-photo serve",
                                       daemon=True)
        self.reader.start()
        try:
            line = self._next(_SERVE_START_S)
        except queue.Empty:
            self.kill()
            raise _ServeUnavailable(f"it did not say it serves within {_SERVE_START_S} s")
        if line is None:
            try:                        # never a wait without an end: its stdout may have
                code = self.process.wait(5)     # failed while it still waits for jobs
            except subprocess.TimeoutExpired:
                code = None
            self.kill()
            if _STOPPING.is_set():      # ended by Ctrl+C: not a jxl-photo that cannot serve
                raise OSError("not started: the run is stopping (Ctrl+C)")
            tail = self._stderr_text()
            raise _ServeUnavailable(f"it ended before it said it serves (exit {code})"
                                    + (f": {tail}" if tail else ""))
        try:
            first = json.loads(line.decode("utf-8", "replace"))
        except ValueError:
            first = None
        script = (os.path.splitext(os.path.basename(str(first.get("script") or "")))[0].casefold()
                  if isinstance(first, dict) else "")
        if (not isinstance(first, dict) or first.get("serve") != _SERVE_PROTOCOL
                or script != _JXLPHOTO_BACKENDS[self.command].casefold()):
            self.kill()
            raise _ServeUnavailable(f"its first line is not the serve protocol {_SERVE_PROTOCOL} "
                                    f"of {self.command}: {line[:200]!r}")
        self.log_file = self._find_log()

    def _find_log(self):
        """Its log: <log_dir>\\<backend>\\..._<pid>.log, or None."""
        folder = os.path.join(self.log_dir, _JXLPHOTO_BACKENDS[self.command])
        pid = self.process.pid
        found = []
        try:
            with os.scandir(_io(folder)) as listing:
                for entry in listing:
                    stem, extension = os.path.splitext(entry.name)
                    if extension.casefold() != ".log":
                        continue
                    if stem.endswith(f"_{pid}"):
                        rank = 0
                    elif f"_{pid}_" in stem:
                        rank = 1
                    else:
                        continue
                    try:
                        found.append((rank, -entry.stat().st_mtime_ns, entry.name))
                    except OSError:
                        continue
        except OSError:
            return None
        return os.path.join(folder, min(found)[2]) if found else None

    def alive(self):
        return self.process is not None and self.process.poll() is None

    def _log_size(self):
        try:
            return os.path.getsize(_io(self.log_file)) if self.log_file else 0
        except OSError:
            return 0

    def _keep_log(self, start, folder, job_id):
        """The log's lines of the job (from `start` to its end) and, once the
        process has ended, what it wrote on stderr, into `folder`."""
        if not folder or not self.log_file:
            return
        try:
            with open(_io(self.log_file), "rb") as handle:
                handle.seek(start)
                data = handle.read()
            if self.process.poll() is not None:
                with open(_io(os.path.join(self.folder, "stderr.txt")), "rb") as handle:
                    err = handle.read()
                if err:
                    data += b"\n--- stderr ---\n" + err
            os.makedirs(_io(folder), exist_ok=True)
            number = 0
            while True:
                name = (f"jxl-photo serve job {job_id}" + (f" ({number})" if number else "")
                        + ".log")
                try:
                    with open(_io(os.path.join(folder, name)), "xb") as handle:
                        handle.write(data)
                    break
                except FileExistsError:
                    number += 1
        except OSError:
            pass

    def run(self, source, output, timeout_s, keep_log_in=None):
        """One file: _JxlRun. Raises _ServeLost (the process had ended: nothing
        was done), subprocess.TimeoutExpired, OSError (the run is stopping) and
        _ConvertFailed (it ended without answering, or answered something else).
        A job that failed ends its process: whatever it left half done never
        reaches another file."""
        if _STOPPING.is_set():
            raise OSError("not started: the run is stopping (Ctrl+C)")
        if not self.alive():
            raise _ServeLost()
        self.jobs += 1
        job_id = str(self.jobs)
        start = self._log_size()
        job = json.dumps({"id": job_id, "input": source, "output": output}, ensure_ascii=True)
        try:
            self.process.stdin.write((job + "\n").encode("ascii"))
            self.process.stdin.flush()
        except (OSError, ValueError):
            raise _ServeLost()
        try:
            line = self._next(timeout_s)
        except queue.Empty:
            self.kill()
            self._keep_log(start, keep_log_in, job_id)
            raise subprocess.TimeoutExpired(self.command, timeout_s)
        if line is None:
            try:
                code = self.process.wait(5)
            except subprocess.TimeoutExpired:
                self.kill()
                code = None
            self._keep_log(start, keep_log_in, job_id)
            tail = self._stderr_text()
            self.kill()
            raise _ConvertFailed(f"jxl-photo's serve process ended without answering (exit {code}, "
                                 f"JP-23)" + (f": {tail}" if tail else ""))
        try:
            answer = json.loads(line.decode("utf-8", "replace"))
        except ValueError:
            answer = None
        if not (isinstance(answer, dict) and answer.get("id") == job_id
                and isinstance(answer.get("exit"), int) and not isinstance(answer.get("exit"), bool)
                and isinstance(answer.get("error"), str)):
            self.kill()
            raise _ConvertFailed("jxl-photo's serve process answered something else than its "
                                 f"file (JP-23): {line[:200]!r}", counts=False)
        not_perfect = answer.get("not_perfect")
        if not (isinstance(not_perfect, list)
                and all(isinstance(item, dict) for item in not_perfect)):
            not_perfect = None          # missing or not the shape: ignored (JP-25)
        result = _JxlRun(answer["exit"], _cap_said(answer["error"]), not_perfect)
        if result.returncode != 0:
            self._keep_log(start, keep_log_in, job_id)
            self.close()
        elif self.jobs >= _SERVE_JOBS_MAX:
            self.close()
        return result

    def close_input(self):
        try:
            if self.process is not None and self.process.stdin is not None:
                self.process.stdin.close()
        except (OSError, ValueError):
            pass

    def finish(self, wait_s=None):
        """Wait for it to end (it does when its stdin is closed); still there
        after `wait_s`: ended."""
        if self.process is None:
            return
        try:
            self.process.wait(_SERVE_END_S if wait_s is None else wait_s)
        except subprocess.TimeoutExpired:
            self.kill()
        finally:
            self._unregister()
        if self.reader is not None:
            self.reader.join(5)

    def close(self):
        self.close_input()
        self.finish()

    def kill(self):
        if self.process is None:
            return
        _kill_tree(self.process)
        try:
            self.process.wait(10)
        except (OSError, subprocess.SubprocessError):
            pass
        self._unregister()

    def release(self):
        """Once it has ended: its reader thread, its pipe and its own folder
        (temp files, stderr.txt, and in a backup its log -- a failed job's part
        is kept before). A long run starts a process every _SERVE_JOBS_MAX files
        and one after each failed file: each kept a pipe and a folder until the
        run's end."""
        if self.process is not None and self.process.poll() is None:
            return                      # still running: nothing of it is released
        if self.reader is not None:
            self.reader.join(5)
        try:
            if self.process is not None and self.process.stdout is not None:
                self.process.stdout.close()
        except (OSError, ValueError):
            pass
        _remove_own_folder(self.folder)


class _JxlServers:
    """The serve processes of one run (JP-23): one per worker thread and command
    line, started at its first file, ended by close(). `root`: each one's folder
    goes there (s1, s2, ...); `log_dir`: where their logs go (None: in each one's
    folder -- the backup keeps a failed job's part only; the restore gives
    LOG_DIR\\jxl-photo)."""

    def __init__(self, jxlphoto, root, log_dir=None):
        self.jxlphoto, self.root, self.log_dir = jxlphoto, root, log_dir
        self.local = threading.local()
        self.lock = threading.Lock()
        self.started = []           # the processes not ended yet (an ended one is
                                    # forgotten at once: _forget), for close()
        self.count = 0
        self.unavailable = None     # why serve is not used any more: one call per file

    def _forget(self, server):
        """A process that has ended: no longer one of this run's, its pipe,
        thread and folder released at once."""
        with self.lock:
            if server in self.started:
                self.started.remove(server)
        server.release()

    def _start(self, command, options):
        with self.lock:
            self.count += 1
            number = self.count
            server = _JxlServer(self.jxlphoto, command, options,
                                os.path.join(self.root, f"s{number}"), self.log_dir)
            self.started.append(server)
        try:
            server.start()
        except _ServeUnavailable as exc:
            with self.lock:
                self.unavailable = self.unavailable or str(exc)
            self._forget(server)
            raise
        except BaseException:
            server.kill()
            self._forget(server)
            raise
        return server

    def run(self, arguments, timeout_s, keep_log_in=None):
        """One command line, as a single call takes it: _JxlRun (see
        _JxlServer.run). Raises _ServeUnavailable when serve is not used."""
        mine = self.local.__dict__.setdefault("servers", {})
        if self.unavailable:
            for server in list(mine.values()):     # this thread's: idle from now on
                server.close()
                self._forget(server)
            mine.clear()
            raise _ServeUnavailable(self.unavailable)
        command, source, output = arguments[0], arguments[1], arguments[2]
        options = tuple(arguments[3:])
        key = (command, options)
        for _attempt in range(2):
            server = mine.pop(key, None)
            if server is not None and not server.alive():
                self._forget(server)
                server = None
            if server is None:
                server = self._start(command, options)
            mine[key] = server
            try:
                return server.run(source, output, timeout_s, keep_log_in)
            except _ServeLost:
                server.kill()
            finally:
                if not server.alive():  # ended: a failed file, killed, or its last file
                    mine.pop(key, None)
                    self._forget(server)
        raise _ConvertFailed("jxl-photo's serve process could not take the file (JP-23)",
                             counts=False)

    def close(self):
        """End every process: all their inputs are closed first, so they end together."""
        with self.lock:
            servers = list(self.started)
        for server in servers:
            server.close_input()
        for server in servers:
            server.finish()
        for server in servers:
            self._forget(server)


def _jxlphoto_call(servers, jxlphoto, arguments, timeout_s, log_dir=None, temp_dir=None,
                   summary=False):
    """One jxl-photo command line (`arguments`, as a single call takes it): a job
    of this run's serve processes (`servers`, JP-23) when there are and they work,
    else one call (`log_dir`, `temp_dir`: see _jxlphoto_env; `temp_dir` is made
    here, only then). _JxlRun. Raises subprocess.TimeoutExpired, OSError (could
    not be started) and _ConvertFailed (a serve process that ended or answered
    something else). `log_dir` also gets a failed job's part of its serve
    process's log. `summary` (rc13, JP-26; the encode and the transcode to JXL
    only): a single call adds `--summary-json` and its run carries the line's
    `not_perfect` (_JxlRun.summary); a serve job is never changed (its answer
    has `not_perfect` already)."""
    if servers is not None:
        try:
            return servers.run(arguments, timeout_s, keep_log_in=log_dir)
        except _ServeUnavailable:
            pass
    if temp_dir:
        os.makedirs(_io(temp_dir), exist_ok=True)
    if summary:
        arguments = [*arguments, "--summary-json"]
    run = _run_jxlphoto(jxlphoto, arguments, timeout_s, log_dir, temp_dir)
    return _JxlRun(run.returncode, _jxlphoto_said(run),
                   summary=_jxlphoto_summary(run) if summary else None)


_JXLPHOTO_SUMMARY_PREFIX = "##JXLSUM## "    # the line --summary-json prints on stdout (JP-26)


def _jxlphoto_summary(run):
    """The `not_perfect` list of a single call's `--summary-json` line (the last
    stdout line that starts with _JXLPHOTO_SUMMARY_PREFIX), only when it is a
    list of objects; None for anything else. Never raises (rc13, JP-26)."""
    try:
        lines = [line.strip() for line in str(run.stdout or "").splitlines()
                 if line.strip().startswith(_JXLPHOTO_SUMMARY_PREFIX.strip())]
        if not lines:
            return None
        data = json.loads(lines[-1][len(_JXLPHOTO_SUMMARY_PREFIX.strip()):].strip())
        found = data.get("not_perfect") if isinstance(data, dict) else None
        if isinstance(found, list) and all(isinstance(item, dict) for item in found):
            return found
    except Exception:                   # any shape at all: no answer, never a traceback
        pass
    return None


_JXLPHOTO_LEFT_OUT_SINCE = "2.31.2-dev5"    # the first jxl-photo that says a file it leaves out
                                            # on purpose (JP-26)
_JXLPHOTO_LEFT_OUT_ACTION = "left out of the run"   # its not_perfect entry's `action` (JP-26)
_JXLPHOTO_LEFT_OUT_CLASS = "safety_gate"            # ... and `class`


def _left_out_on_purpose(run, source, jxlphoto):
    """JP-26 (rc13): why jxl-photo left `source` out of this run on purpose -- an
    original it copied beside a JXL earlier (`--on-imperfect complete`), which its
    record names --, or None. Only a jxl-photo of _JXLPHOTO_LEFT_OUT_SINCE or newer
    (its version first: an unknown one says nothing); the entries of the serve
    answer (`run.not_perfect`), else of a single call's --summary-json
    (`run.summary`); one with `class` exactly _JXLPHOTO_LEFT_OUT_CLASS, `action`
    exactly _JXLPHOTO_LEFT_OUT_ACTION (spaces normalized) and `file` the input it
    was given (normcase, abspath). Anything else is no proof: None (the caller
    then judges the run as before: no JXL is a failure)."""
    key = _version_key(_jxlphoto_version(jxlphoto))
    if key is None or key < _version_key(_JXLPHOTO_LEFT_OUT_SINCE):
        return None
    entries = run.not_perfect if isinstance(run.not_perfect, list) else run.summary
    if not isinstance(entries, list):
        return None
    try:
        want = os.path.normcase(os.path.abspath(source))
    except (TypeError, ValueError):
        return None
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("class") != _JXLPHOTO_LEFT_OUT_CLASS:
            continue
        if " ".join(str(entry.get("action") or "").split()) != _JXLPHOTO_LEFT_OUT_ACTION:
            continue
        named = entry.get("file")
        if not isinstance(named, str) or not named.strip():
            continue
        try:
            if os.path.normcase(os.path.abspath(named)) != want:
                continue
        except (TypeError, ValueError):
            continue
        reason = _cap_said(" ".join(str(entry.get("reason") or "").split()))
        return reason or "an original it copied beside a JXL"
    return None


def _convert_one(status, work_root, stamp, index, jxlphoto, flush=True, servers=None):
    """Keep one TIFF or JPEG as JXL with jxl-photo, in a folder of its own
    (work_root\\<index>, with jxl-photo's log of this call inside), and prove
    what came out (on a worker thread: no catalog here). Raises _ConvertFailed,
    after keeping jxl-photo's log of the call in LOG_DIR. `flush`: wait until
    each JXL is on the disk (it takes its final name by a rename)."""
    work = os.path.join(work_root, str(index))
    try:
        if status.planned.convert == JPEG_CONVERT:
            return _transcode_one(status, work, jxlphoto, flush, servers)
        return _encode_one(status, work, jxlphoto, flush, servers)
    except _ConvertFailed as exc:
        if _STOPPING.is_set():          # ended by Ctrl+C: not a failure, no log to keep
            raise
        room = _short_of_room(work_root, status.planned.size, str(exc))     # before the log leaves
        kept = _keep_jxlphoto_log(work, stamp, index, status.planned.src)
        if kept or room:
            raise _ConvertFailed(str(exc) + (f"; {room}" if room else "")
                                 + (f"; jxl-photo's log: {kept}" if kept else ""),
                                 exc.counts, bool(room)) from None
        raise


def _short_of_room(work_root, size, said):
    """Why a conversion that has just failed may have met a full work disk, or None: jxl-photo
    says so, or there is less room left than a conversion takes. Measured with jxl-photo 2.31.2
    (24 MP, 16 bits, one and two pages): at its peak less than the file's own size, so twice
    that and 256 MB is asked for. Such a failure says nothing about the file: a disk that was
    nearly full for two nights gave every TIFF up, while the small sample still went through
    (_works_here; v0.14.1-rc3)."""
    try:
        free = shutil.disk_usage(_io(work_root)).free
    except OSError:
        return None
    if free < 2 * size + 256 * 1024 * 1024 or "no space left" in said.casefold():
        return f"the work disk is short of room ({_gb(free)} free in {work_root})"
    return None


def _keep_jxlphoto_log(work, stamp, index, src):
    """The jxl-photo log of a failed conversion, copied out of its work folder
    (which goes away) into LOG_DIR\\jxl-photo: the path of the first, or None.
    A conversion that worked leaves none: one log per photo was 140,000 files
    in a backup of the whole archive."""
    found = []
    for dirpath, _dirs, names in os.walk(_io(os.path.join(work, "log"))):
        found += sorted(os.path.join(dirpath, name) for name in names
                        if name.casefold().endswith(".log"))
    if not found:
        return None
    folder = os.path.join(os.path.abspath(LOG_DIR), "jxl-photo")
    kept = None
    for number, path in enumerate(found):
        target = os.path.join(folder, f"{stamp}_{index}_{os.path.basename(src)}"
                                      + (f"_{number}" if number else "") + ".log")
        try:
            os.makedirs(_io(folder), exist_ok=True)
            shutil.copyfile(path, _io(target))
        except OSError:
            continue
        kept = kept or target
    return kept


def _left_out_conversion(left, names, source, stat0, source_sha, work, kind, seconds):
    """JP-26 (rc13): jxl-photo said it left `source` out of the run on purpose
    (`left`, _left_out_on_purpose). With no JXL written: the conversion that says
    so (`jxlphoto_left_out`; the file is then copied as it is, _keep_left_out).
    A JXL written as well is no answer anyone can trust: a failure (copied as it
    is, exit 1). The file must be the same as when it was read (JP-8)."""
    if names:
        raise _ConvertFailed("jxl-photo wrote a JXL and said it left the file out (JP-26)")
    try:
        stat1 = os.stat(_io(source), follow_symlinks=False)
    except OSError as exc:
        raise _ConvertFailed(f"the file cannot be read any more: {exc}", counts=False)
    if (stat1.st_size, stat1.st_mtime_ns) != (stat0.st_size, stat0.st_mtime_ns):
        raise _ConvertFailed("the file changed while it was converted (JP-8)", counts=False)
    return _Conversion(stat0.st_size, stat0.st_mtime_ns, source_sha, work, [], kind=kind,
                       seconds=seconds, jxlphoto_left_out=left)


def _transcode_one(status, work, jxlphoto, flush=True, servers=None):
    """A JPEG: jxl-photo's lossless transcode (JP-15), then the JPEG rebuilt
    from that JXL (JP-16) must have the SHA-256 this run took of the JPEG --
    the same bytes, proven before the JXL counts --, and the JPEG must be the
    same at the end (JP-8). A JPEG jxl-photo leaves out on purpose (JP-26,
    rc13) comes back with `jxlphoto_left_out` and no JXL (_left_out_conversion)."""
    planned = status.planned
    jpeg = planned.src
    started = time.monotonic()
    try:
        stat0 = os.stat(_io(jpeg), follow_symlinks=False)
        source_sha = _sha256_file(jpeg)
    except OSError as exc:
        raise _ConvertFailed(f"the JPEG cannot be read: {exc}", counts=False)
    read = time.monotonic()
    rebuilt = os.path.join(work, "rebuilt")             # jxl-photo's rebuild, without djxl
    os.makedirs(_io(work))
    temp = os.path.join(work, "temp")       # a single call's own (made by _jxlphoto_call)
    timeout_s = _jxl_timeout_s()
    try:
        run = _jxlphoto_call(servers, jxlphoto, _jxlphoto_transcode_args(jpeg, work), timeout_s,
                             os.path.join(work, "log"), temp, summary=True)
    except subprocess.TimeoutExpired:
        raise _ConvertFailed(f"jxl-photo took more than {JXL_TIMEOUT_MIN} min")
    except OSError as exc:
        raise _ConvertFailed(f"jxl-photo could not be started: {exc}", counts=False)
    said = run.said
    if run.returncode != 0:
        raise _ConvertFailed(f"jxl-photo stopped with exit {run.returncode} (JP-15): {said}")
    with os.scandir(_io(work)) as listing:
        names = sorted(entry.name for entry in listing
                       if entry.is_file(follow_symlinks=False)
                       and entry.name.casefold().endswith(".jxl"))
    left = _left_out_on_purpose(run, jpeg, jxlphoto)       # JP-26 (rc13)
    if left is not None:
        return _left_out_conversion(left, names, jpeg, stat0, source_sha, work, "jpeg",
                                    {"read": read - started, "convert": time.monotonic() - read})
    if len(names) != 1:
        raise _ConvertFailed(f"jxl-photo wrote {len(names)} JXL for one JPEG (JP-15)"
                             + (f": {said}" if said else ""))
    jxl = os.path.join(work, names[0])
    converted = time.monotonic()
    rebuilt_jpeg = _rebuild_jpeg(jxl, jxlphoto, rebuilt, timeout_s,
                                 log_dir=os.path.join(work, "log"), temp_dir=temp,
                                 servers=servers)
    proven = time.monotonic()
    if hashlib.sha256(rebuilt_jpeg).hexdigest() != source_sha:
        item = "JP-18" if _djxl_path() is not None else "JP-16"      # who rebuilt it
        raise _ConvertFailed(f"the JPEG rebuilt from its JXL is not the same bytes ({item})")
    try:
        stat1 = os.stat(_io(jpeg), follow_symlinks=False)
    except OSError as exc:
        raise _ConvertFailed(f"the JPEG cannot be read any more: {exc}", counts=False)
    if (stat1.st_size, stat1.st_mtime_ns) != (stat0.st_size, stat0.st_mtime_ns):
        raise _ConvertFailed("the JPEG changed while it was converted (JP-8)", counts=False)
    if flush:
        _flush_temp(jxl)
    stat = os.stat(_io(jxl))
    return _Conversion(stat0.st_size, stat0.st_mtime_ns, source_sha, work,
                       [(names[0], jxl, stat.st_size, stat.st_mtime_ns, _sha256_file(jxl), 0)],
                       kind="jpeg", lossless=1,
                       seconds={"read": read - started, "convert": converted - read,
                                "proof": proven - converted})


def _encode_one(status, work, jxlphoto, flush=True, servers=None):
    """A TIFF: jxl-photo checked every page against the TIFF (JP-20: else it
    exits with an error), every JXL must carry the jxlphoto-srcsum of the bytes
    this run hashed, a group must be whole, and the TIFF must be the same at
    the end. Then (JP-25, rc11): a JXL that leaves anything of its TIFF out --
    a `jxlphoto-leftout:` mark on any page, or a serve answer whose
    not_perfect says picture_left_out -- is no backup of the TIFF: the
    conversion comes back with `left_out`, and the TIFF is kept as it is
    (_keep_as_tiff). A metadata_left_out entry without a mark (a finding of
    jxl-photo's last metadata check) changes nothing: serve and one call per
    file decide the same (fix pass, m1); it comes back in `notes`, for the
    log and the summary (rc12, PB-1b item 1). A TIFF jxl-photo leaves out on
    purpose (JP-26, rc13: an original it copied beside a JXL) comes back with
    `jxlphoto_left_out` and no JXL (_left_out_conversion)."""
    planned = status.planned
    tiff = planned.src
    started = time.monotonic()
    try:
        stat0 = os.stat(_io(tiff), follow_symlinks=False)
        source_sha = _sha256_file(tiff)
    except OSError as exc:
        raise _ConvertFailed(f"the TIFF cannot be read: {exc}", counts=False)
    read = time.monotonic()
    os.makedirs(_io(work))
    temp = os.path.join(work, "temp")       # a single call's own (made by _jxlphoto_call)
    profile = TIFF_JXL_PROFILES[planned.convert]
    command = _jxlphoto_encode_args(tiff, work, profile)
    try:
        run = _jxlphoto_call(servers, jxlphoto, command, _jxl_timeout_s(),
                             os.path.join(work, "log"), temp, summary=True)
    except subprocess.TimeoutExpired:
        raise _ConvertFailed(f"jxl-photo took more than {JXL_TIMEOUT_MIN} min")
    except OSError as exc:
        raise _ConvertFailed(f"jxl-photo could not be started: {exc}", counts=False)
    said = run.said
    if run.returncode != 0:
        item = "JP-20" if "round-trip verification" in said else "JP-2"
        raise _ConvertFailed(f"jxl-photo stopped with exit {run.returncode} ({item}): {said}")
    converted = time.monotonic()
    with os.scandir(_io(work)) as listing:
        names = sorted(entry.name for entry in listing
                       if entry.is_file(follow_symlinks=False)
                       and entry.name.casefold().endswith(".jxl"))
    left = _left_out_on_purpose(run, tiff, jxlphoto)       # JP-26 (rc13)
    if left is not None:
        return _left_out_conversion(left, names, tiff, stat0, source_sha, work, "tiff",
                                    {"read": read - started, "convert": converted - read})
    if not names:
        raise _ConvertFailed("jxl-photo wrote no JXL (JP-3)" + (f": {said}" if said else ""))
    want = _jxlphoto_srcsum(source_sha)
    stem = os.path.splitext(os.path.basename(tiff))[0].casefold()
    files = []
    page_lossless = []
    left_out = []
    for name in names:
        path = os.path.join(work, name)
        tokens = _jxl_tokens(path)
        page_lossless.append(_tiff_lossless(profile, tokens))
        left_out += _leftout(tokens.get(_LEFTOUT_TOKEN, []))
        if want not in [value.casefold() for value in tokens.get("jxlphoto-srcsum", [])]:
            raise _ConvertFailed(f"{name} does not say it was made from these bytes "
                                 f"(jxlphoto-srcsum, JP-4/JP-5)")
        pages = tokens.get("jxlphoto-pages", [])
        if len(names) > 1 and not pages:
            raise _ConvertFailed(f"{len(names)} JXL without a group mark (jxlphoto-pages, JP-6)")
        if pages and any(value != str(len(names)) for value in pages):
            raise _ConvertFailed(f"the group is not whole: {len(names)} JXL, "
                                 f"jxlphoto-pages:{pages[0]} (JP-6)")
        page_token = tokens.get("jxlphoto-page", [])
        if page_token and page_token[0].isdigit():
            page = int(page_token[0])
        else:
            page = 0 if name[:-4].casefold() == stem else None
        files.append([name, path, 0, 0, None, page])
    try:
        stat1 = os.stat(_io(tiff), follow_symlinks=False)
    except OSError as exc:
        raise _ConvertFailed(f"the TIFF cannot be read any more: {exc}", counts=False)
    if (stat1.st_size, stat1.st_mtime_ns) != (stat0.st_size, stat0.st_mtime_ns):
        raise _ConvertFailed("the TIFF changed while it was converted (JP-8)", counts=False)
    for entry in run.not_perfect or ():       # either one saying it is enough (JP-25)
        kind = _LEFTOUT_CLASSES.get(str(entry.get("class", "")).casefold())
        if kind and not any(have == kind for have, _what in left_out):
            left_out.append((kind, re.sub(r"[^a-z0-9]+", "-",
                                          str(entry.get("reason") or "").casefold()).strip("-")))
    if left_out:
        return _Conversion(stat0.st_size, stat0.st_mtime_ns, source_sha, work,
                           [tuple(item) for item in files], kind="tiff", left_out=left_out,
                           seconds={"read": read - started, "convert": converted - read,
                                    "proof": time.monotonic() - converted})
    # no mark and no picture_left_out: what the answer still names decided nothing, but
    # it is not dropped silently (PB-1b, item 1): the caller logs it once the JXL is placed
    notes = list(dict.fromkeys(                 # each finding once
        (" ".join(str(entry.get("class") or "?").split()),
         " ".join(str(entry.get("reason") or "").split())[:_JXLPHOTO_SAID_CHARS])
        for entry in run.not_perfect or ())) or None
    taken = {item[5] for item in files if item[5] is not None}
    spare = (number for number in range(len(files)) if number not in taken)
    for item in files:
        if item[5] is None:
            item[5] = next(spare)
        if flush:
            _flush_temp(item[1])
        stat = os.stat(_io(item[1]))
        item[2], item[3] = stat.st_size, stat.st_mtime_ns
        item[4] = _sha256_file(item[1])
    files.sort(key=lambda item: (item[5], item[0].casefold()))
    lossless = _group_lossless(page_lossless)
    return _Conversion(stat0.st_size, stat0.st_mtime_ns, source_sha, work,
                       [tuple(item) for item in files], kind="tiff", lossless=lossless,
                       seconds={"read": read - started, "convert": converted - read,
                                "proof": time.monotonic() - converted}, notes=notes)


class _SetAside:
    """Where a file that leaves the backup's tree goes in a normal backup
    (261126, keep-days), by its kind: `versions` -> versions\\<stamp>\\<rel>,
    `originals` (a TIFF copy its JXL replaced) -> originals\\<stamp>\\<rel>,
    `jpeg_proven` (a JPEG copy whose JXL gives its very bytes back) ->
    deleted. A kind in `at_once` ({kind: files}: its *_KEEP_DAYS is 0, and a
    person typed the number of files) is deleted instead of kept -- at most
    that many files of the kind: the typed number is an upper bound, the rest
    is moved (MF1/SF3 of the final review 261126). Called as keep_old_file:
    returns (where the file went or None, the kind of store). `replacing` (v0.14.1): a
    new file is about to take this very name -- one that would be deleted is only made
    ready and stays until that file replaces it in one step."""

    def __init__(self, at_once=None):
        self.left = collections.Counter(dict(at_once or {}))
        self.deleted = collections.Counter()

    def __call__(self, dest, stamp, rel, log, kind="versions", why=None, replacing=False):
        path = os.path.join(dest, rel)
        if kind == "jpeg_proven":
            _delete_backup_file(path)
            log.log(f"DELETED (its JXL gives these bytes back) {rel}")
            self.deleted[kind] += 1
            return None, None
        if kind != "originals":
            kind = "versions"
        if self.left[kind] > 0:
            if replacing:
                return self._replaced(path, rel, log, kind), None
            self.left[kind] -= 1
            _delete_backup_file(path)
            log.log(f"DELETED ({_KEEP_SETTING[kind]} = 0) {rel}")
            self.deleted[kind] += 1
            return None, None
        if kind == "originals":
            return _move_file_to_store(dest, stamp, rel, log, ORIGINALS_FOLDER,
                                       "ORIGINAL"), "originals"
        return _move_file_to_versions(dest, stamp, rel, log), "versions"

    def _replaced(self, path, rel, log, kind):
        """A file of `kind` that the typed number covers and a new file replaces in one
        step (os.replace): the photo is never without a copy, however the run ends."""
        read_only_again = _make_replaceable(path)
        self.left[kind] -= 1
        self.deleted[kind] += 1
        log.log(f"DELETED ({_KEEP_SETTING[kind]} = 0) {rel}")

        def undo():
            self.left[kind] += 1
            self.deleted[kind] -= 1
            log.log(f"NOT DELETED {rel}: its new copy could not take the name; the old one stays")
            read_only_again()
        return _OldCopy(False, undo)

    def old_copy(self, dest, stamp, status, log):
        """_copy_all's old_copy: _handle_old_copy, its old copy kept (or, with 0 days,
        replaced in one step) as a `versions` file. A file that is not the one seen here
        any more is moved, never deleted: nobody typed a number for it."""
        seen = _place_seen(status.dst)

        def keep(dest_, stamp_, status_, log_):
            if self.left["versions"] > 0 and _place_seen(status_.dst) == seen:
                return self._replaced(status_.dst, status_.planned.rel, log_, "versions")
            return _move_to_versions(dest_, stamp_, status_, log_)
        return _handle_old_copy(dest, stamp, status, log, keep_old=keep)


def _keep_old_file(dest, stamp, rel, log, kind="versions", why=None, replacing=False):
    """The default home of a backup file a JXL (or a plain copy) replaces:
    versions\\, or originals\\ for a TIFF copy its JXL replaced (the mirror
    passes its own: its trash for what is ours)."""
    return _SetAside()(dest, stamp, rel, log, kind, why, replacing)


def _retire_file(dest, stamp, rel, catalog, log, keep_old_file, kind="versions", why=None,
                 replacing=False):
    """Move the backup file at `rel` aside (keep_old_file, by its `kind`) and
    drop its row. A TIFF copy kept in an originals store gets its row in the
    catalog's `originals` table, in the same transaction (261126). `why`: what
    takes its place when it is not what the kind says (rc9: the file copied as
    it is, its conversion failed or off), handed to keep_old_file for its log.
    `replacing` (v0.14.1): a new file takes this very name now (_copy_as_is): returns
    the _OldCopy, whose undo gives back the name and the rows."""
    path = os.path.join(dest, rel)
    saved = catalog.saved_rows(rel.casefold()) if replacing else None
    old = _OldCopy()
    if os.path.lexists(_io(path)):
        known = None
        if kind == "originals":
            known = catalog.file_row(rel.casefold())
            if known is None:
                try:
                    info = os.stat(_io(path))
                    known = (info.st_size, info.st_mtime_ns, None)
                except OSError:
                    known = None
        extra = {} if why is None else {"why": why}
        if replacing:
            extra["replacing"] = True
        result = keep_old_file(dest, stamp, rel, log, kind=kind, **extra)
        used, stored = result if isinstance(result, tuple) else (result, None)
        if isinstance(used, _OldCopy):      # still there: the new file replaces it
            old, used = used, None
        elif used:
            old = _moved_aside(used, path, rel, log)
        if stored == "originals" and used and known is not None:
            catalog.record_original(os.path.relpath(used, dest), rel, *known)
    catalog.delete(rel.casefold())
    if not replacing:
        return None
    first_undo = old.undo

    def undo():
        if first_undo is not None:
            first_undo()
        if os.path.lexists(_io(path)):      # it has its name again: its rows too
            catalog.put_rows(saved)
            if used and stored == "originals":
                catalog.forget_original(os.path.relpath(used, dest))
    return _OldCopy(old.left, undo)


def _retire_replaced(status, dest, stamp, catalog, log, keep_old_file):
    """The copy in the backup a JXL replaces (`status.replaces`), once the JXL
    is in place: a TIFF copy is kept as a TIFF original (originals\\); a JPEG
    copy is deleted when its bytes are the ones the JXL gives back (the file
    itself read, = the group's source_sha256: proven when the JXL was made;
    its row's SHA-256 alone is not enough, and a row that says other bytes is
    no proof either -- SF5 of the review 261126), else kept as an old version
    (no proof). Returns the kind."""
    rel = status.replaces
    if status.planned.convert != JPEG_CONVERT:
        _retire_file(dest, stamp, rel, catalog, log, keep_old_file, "originals")
        return "originals"
    kind = "versions"
    wanted = catalog.converted_sha256(status.planned.rel.casefold())
    if wanted:
        row_sha256 = catalog.file_sha256(rel.casefold())
        try:
            have = _sha256_file(os.path.join(dest, rel))
        except OSError:
            have = None
        if have == wanted and (not row_sha256 or row_sha256 == wanted):
            kind = "jpeg_proven"
    _retire_file(dest, stamp, rel, catalog, log, keep_old_file, kind)
    return kind


def _old_group_whole(status, dest, catalog):
    """--reconvert-older, after the new group failed: is every file of the old
    group (`status.old_outputs`) still in the backup, with its files row and
    its converted row of this very TIFF? The same connection sees what
    _place_group retired before it failed (review 261126, M1). Anything else
    -- a page gone, a row gone, a name that cannot be asked, a group whose files
    are not its rows' (`broken`, rc14) -- is False: the TIFF is then copied as it
    is."""
    if not status.old_outputs or status.broken:
        return False
    source_key = status.planned.rel[:-len(".jxl")].casefold()
    try:
        for rel in status.old_outputs:
            key = rel.casefold()
            if not os.path.lexists(_io(os.path.join(dest, rel))):
                return False
            if catalog.converted_source(key) != source_key or not catalog.has_file(key):
                return False
    except (OSError, sqlite3.Error):
        return False
    return True


def _write_jxl_temp(path, target, size, mtime_ns, sha256, verify):
    """One JXL of a finished conversion, copied from its work folder (another
    disk) to a temp file next to `target`: written, on the disk, its date the
    one recorded, then checked (`verify`, as --verify-copy: by default read back
    and compared with the SHA-256 taken in the work folder). Returns the temp's
    path; its final name is the caller's to give."""
    tmp = target + TEMP_SUFFIX
    try:
        if _exists(tmp):
            _delete_temp(tmp)
        with open(_io(path), "rb") as reader, open(_io(tmp), "xb") as writer:
            for chunk in _read_chunks(reader):
                writer.write(chunk)
            writer.flush()
            os.fsync(writer.fileno())
        os.utime(_io(tmp), ns=(mtime_ns, mtime_ns))
        if verify in ("size", "hash") and os.stat(_io(tmp)).st_size != size:
            raise OSError(f"size mismatch after copy: {target}")
        if verify == "hash" and _sha256_file(tmp) != sha256:
            raise OSError(f"hash mismatch after copy: {target}")
        return tmp
    except BaseException:
        _remove_temp(tmp)
        raise


def _place_group(status, conversion, dest, stamp, catalog, log, keep_old_file, tool,
                 copy=False, verify="hash", taken=None, timing=None):
    """On the main thread -- the one writer of the backup's disk: the JXL (or
    the group of a multipage TIFF) takes its place beside where the TIFF or JPEG
    would be (each name with the source's extension before .jxl) and the
    catalog learns it, with its kind and whether it is lossless. `copy` (the
    work folder is on another disk, v0.14.0-rc4): every file of the group is
    first written next to its final name and checked (_write_jxl_temp), and
    only then does an old group leave and do the names change; else each is
    renamed from its work folder. A copy it replaces is retired by the caller,
    after this. A page whose name is another file's -- planned in this run
    (`taken`: their rels, casefolded) or a JXL of another source in the
    catalog -- is refused, OSError, before anything is written: two files
    never share a name in the backup (v0.14.0-rc6 review, S1). `timing` (a
    dict): seconds spent writing the copies, added to "write". When it takes the
    place of an old group, the catalog is committed here (rc14): a stop later in the
    run never leaves new names under old rows. A stop inside (between the old files
    and the commit) does: the next run finds the group `broken` and makes it again."""
    planned = status.planned
    ext = os.path.splitext(planned.src)[1]
    tiff_rel = planned.rel[:-len(".jxl")]
    folder_rel = os.path.dirname(planned.rel)
    final = []
    for name, path, size, mtime_ns, sha256, page in conversion.files:
        file_name = name[:-len(".jxl")] + ext + ".jxl"
        rel = os.path.join(folder_rel, file_name) if folder_rel else file_name
        final.append((rel, path, size, mtime_ns, sha256, page))
    own = planned.rel.casefold()
    for rel, _path, _size, _mtime_ns, _sha256, page in final:
        key = rel.casefold()
        if key == own:
            continue
        other = catalog.converted_source(key)
        if (taken and key in taken) or (other is not None and other != tiff_rel.casefold()):
            raise OSError(f"page {page} would take the name of another file of the backup: "
                          f"{rel}")
    os.makedirs(_io(os.path.dirname(os.path.join(dest, planned.rel))), exist_ok=True)
    staged = []                                 # (where the bytes are now, final rel)
    try:
        started = time.monotonic()
        for rel, path, size, mtime_ns, sha256, _page in final:
            if copy:
                staged.append((_write_jxl_temp(path, os.path.join(dest, rel), size, mtime_ns,
                                               sha256, verify), rel))
            else:
                staged.append((path, rel))
        if timing is not None:
            timing["write"] = timing.get("write", 0.0) + time.monotonic() - started
        # From here the group's names and its rows go together: Ctrl+C waits
        # for them (milliseconds), so a stop never leaves a JXL without its row
        # (v0.14.0-rc5)
        if status.old_outputs:
            for source, _rel in staged:     # held by another program: met while the old group
                try:                        # is still there (_land_temp's rule, v0.14.1)
                    _patiently(os.rename, _io(source), _io(source))
                except PermissionError:
                    raise
                except OSError:
                    pass
        with _ctrl_c_after():
            for old_rel in status.old_outputs:
                _retire_file(dest, stamp, old_rel, catalog, log, keep_old_file)
            for source, rel in staged:
                target = os.path.join(dest, rel)
                if os.path.lexists(_io(target)):     # a file of another program in the way
                    _retire_file(dest, stamp, rel, catalog, log, keep_old_file)
                _patiently(_rename_no_clobber, source, target)
            settings = _profile_settings(planned.convert)
            for rel, _path, size, mtime_ns, sha256, page in final:
                catalog.upsert(PlannedFile(planned.src, rel, size, mtime_ns, planned.category),
                               sha256, size, mtime_ns)
                catalog.record_converted(_Converted(
                    rel.casefold(), tiff_rel.casefold(), tiff_rel, conversion.source_size,
                    conversion.source_mtime_ns, conversion.source_sha256, page, len(final), tool,
                    settings, conversion.kind, conversion.lossless))
            if status.old_outputs:
                catalog.commit()
            log.log(f"CONVERTED {tiff_rel} -> {len(final)} JXL, "
                    f"{_gb(conversion.source_size)} -> {_gb(sum(item[2] for item in final))}")
    except BaseException:
        if copy:
            for source, _rel in staged:         # a temp of ours that has no final name yet
                _remove_temp(source)
        raise


def _copy_as_is(status, dest, stamp, catalog, log, keep_old_file, args,
                why="the conversion failed"):
    """A conversion that failed (or --no-convert, `why`): the TIFF or JPEG is
    backed up as it is, under its own name (nothing is left without a copy);
    the next run tries again (until CONVERT_GIVE_UP_AFTER runs in a row failed
    it: _not_converted_again). Returns the bytes copied (0: the copy there was
    current)."""
    planned = status.planned
    tiff_rel = planned.rel[:-len(".jxl")]
    copy = PlannedFile(planned.src, tiff_rel, planned.size, planned.mtime_ns, planned.category)
    dst = os.path.join(dest, tiff_rel)
    _refuse_shrunk(status, os.stat(_io(planned.src), follow_symlinks=False).st_size, args)
    there = _listed_or_stat(dst, None)
    tolerance = int(MTIME_TOLERANCE_S * 1_000_000_000)
    if (there is not None and there[0] == planned.size and not status.differs
            and abs(there[1] - planned.mtime_ns) <= tolerance):
        if not status.row_stays:        # its row is of another version and could not be compared:
            catalog.adopt(copy)         # the next run does it (_settle_row)
        log.log(f"KEPT {tiff_rel} as it is ({why}; the copy there is current)")
        size = 0
    else:
        in_the_way = there is not None or os.path.lexists(_io(dst))
        at_first = _place_seen(dst)
        # the copy a JXL would replace (`replaces`) leaves as the kind it was
        # counted as and shown, whether or not the conversion happened: a TIFF
        # one is a TIFF original (SF3 of the final review 261126)
        old_kind = ("originals" if status.replaces and planned.convert != JPEG_CONVERT
                    and status.replaces.casefold() == tiff_rel.casefold() else "versions")

        def retire_old(_new_sha256):
            # the old copy keeps its name until the new one is written, on the
            # disk and checked: the last step before the final name (v0.12.0's
            # rule; v0.14.0-rc6 review, M3: it left first, and a copy that then
            # failed left no file and no row under that name)
            # another file than the one that was there at the beginning is never deleted
            keep = keep_old_file if _place_seen(dst) == at_first else _keep_old_file
            return _retire_file(dest, stamp, tiff_rel, catalog, log, keep, old_kind,
                                why=f"its new copy, copied as it is ({why}; no JXL made)",
                                replacing=True)

        def record(digest, size, mtime_ns):
            catalog.upsert(copy, digest, size, mtime_ns)
            log.log(f"COPY {tiff_rel} (as it is: {why})")

        # the old copy, the new name and the rows go together (v0.14.1); a place that was
        # empty stays another program's when a file appears there
        _digest, size, _mtime_ns = _copy_file(copy, dst, args.verify_copy,
                                              before_final=retire_old if in_the_way else None,
                                              no_clobber=not in_the_way, landed=record)
    if status.old_outputs:
        # rc13 (m2 of PB-1b's check): the copy's row is on the disk before the first
        # page of the old group leaves: a kill between two pages leaves the copy in
        # the committed catalog, and a restore made right after gives it back
        with _ctrl_c_after():
            catalog.commit()
    # the JXL of an older version of this TIFF: the old copy of a changed file,
    # retired only now that the new bytes are in the backup
    for old_rel in status.old_outputs:
        with _ctrl_c_after():           # the move and the row go together (PB-2b, 7.1)
            _retire_file(dest, stamp, old_rel, catalog, log, keep_old_file,
                         why=f"the file copied as it is ({why}; no JXL made)")
    return size


_KEPT_AS_TIFF_REASON = "KEPT AS TIFF (JP-25): "  # a not_converted row's reason: given up at once


def _kept_as_tiff_row(row):
    """Whether a `not_converted` row is of a TIFF kept as it is because its
    JXL would leave part of it out (JP-25, rc11), not of a failure."""
    return str(row.reason or "").startswith(_KEPT_AS_TIFF_REASON)


def _keep_as_tiff(status, conversion, dest, stamp, catalog, log, keep_old_file, args, tool,
                  info):
    """JP-25 (rc11): the TIFF whose JXL would leave part of it out (picture
    content, or, the TIFF being the source, metadata: the owner's answer (b))
    is backed up as it is, by the route of a failed conversion (_copy_as_is:
    a current copy there stays where it is; the JXL of an older jxl-photo,
    --reconvert-older, leaves only after the copy is in place), and no JXL of
    it is placed. Not a failure: exit 0. Its `not_converted` row says so, so
    the next run does not convert it again (_not_converted_again) while the
    file, jxl-photo and settings are the same. Raises what _copy_as_is
    raises.

    Fix pass, B3: the row is written and committed BEFORE anything changes in
    the backup, so a run stopped after the copy and before an old JXL group
    left (Ctrl+C, a kill, the old JXL in use) leaves the decision on the disk:
    the next run finishes it (_finish_kept_as_tiff) instead of taking the old
    group for current and the TIFF copy for one its JXL replaced. When the run
    stops before the TIFF copy is in place, the row goes again."""
    planned = status.planned
    rel = planned.rel[:-len(".jxl")]
    left_out = conversion.left_out
    why = ("its JXL would leave part of the picture out" if _leaves_picture_out(left_out)
           else "its JXL would leave metadata out")
    what = _leftout_text(left_out)
    log.log(f"KEPT AS TIFF {rel}: {why} ({what}; {tool}) (JP-25)")
    _keep_with_row(status, dest, stamp, catalog, log, keep_old_file, args, tool,
                   f"{_KEPT_AS_TIFF_REASON}{why} ({what})", f"{why}, JP-25")
    info["kept_as_tiff"] = info.get("kept_as_tiff", 0) + 1
    info["bytes_kept_as_tiff"] = info.get("bytes_kept_as_tiff", 0) + planned.size


def _keep_with_row(status, dest, stamp, catalog, log, keep_old_file, args, tool, reason, why):
    """The core of _keep_as_tiff (JP-25) and _keep_left_out (JP-26): the
    `not_converted` row (`reason`) written and committed before anything changes in
    the backup, the file copied as it is (_copy_as_is, `why`), the row dropped again
    when the run stops before a current copy is there, and a commit at the end."""
    planned = status.planned
    rel = planned.rel[:-len(".jxl")]
    with _ctrl_c_after():
        catalog.record_not_converted(rel, planned.size, planned.mtime_ns, tool,
                                     _profile_settings(planned.convert), reason)
        catalog.commit()
    try:
        _copy_as_is(status, dest, stamp, catalog, log, keep_old_file, args, why=why)
    except BaseException:
        there = _listed_or_stat(os.path.join(dest, rel), None)
        tolerance = int(MTIME_TOLERANCE_S * 1_000_000_000)
        if not (there is not None and there[0] == planned.size
                and abs(there[1] - planned.mtime_ns) <= tolerance):
            with _ctrl_c_after():           # no current copy: the decision is not done
                catalog.forget_not_converted(rel.casefold())
        raise
    # the copy's row and an old JXL's move go to the disk now, not at the next periodic
    # commit: a kill before it left a catalog that names a JXL already in versions\
    # (MISSING_IN_BACKUP in the restore; rc12, PB-1b item 3). Kept files are few.
    with _ctrl_c_after():
        catalog.commit()


_LEFT_OUT_REASON = "LEFT OUT BY JXL-PHOTO (JP-26): "    # a not_converted row's reason: not asked
                                                        # again (rc13)


def _left_out_row(row):
    """Whether a `not_converted` row is of a file jxl-photo leaves out on purpose
    (JP-26, rc13), not of a failure."""
    return str(row.reason or "").startswith(_LEFT_OUT_REASON)


def _keep_left_out(status, conversion, dest, stamp, catalog, log, keep_old_file, args, tool,
                   info):
    """JP-26 (rc13): a TIFF or JPEG that jxl-photo leaves out of the run on purpose
    (an original it copied beside a JXL earlier, `--on-imperfect complete`, which its
    record names) is backed up as it is, by the route of JP-25 (_keep_with_row: the
    row first, the copy, an old JXL group leaving only after it). Never "nothing
    copied": the copy may hold what nothing else holds. Not a failure: exit 0, never
    counted towards CONVERT_GIVE_UP_AFTER, and no proof that jxl-photo converts here
    (it ran no cjxl). The next runs do not ask again while the file, jxl-photo and
    the profile stay the same (_not_converted_again). Raises what _copy_as_is raises."""
    planned = status.planned
    rel = planned.rel[:-len(".jxl")]
    reason = conversion.jxlphoto_left_out
    log.log(f"LEFT OUT BY JXL-PHOTO {rel}: jxl-photo leaves it out on purpose: {reason} "
            f"({tool}, JP-26); copied as it is")
    _keep_with_row(status, dest, stamp, catalog, log, keep_old_file, args, tool,
                   f"{_LEFT_OUT_REASON}{reason}", "jxl-photo leaves it out on purpose, JP-26")
    info["left_out"] = info.get("left_out", 0) + 1
    info["bytes_left_out"] = info.get("bytes_left_out", 0) + planned.size


def _finish_kept_as_tiff(statuses, groups, rows_by_key, not_converted, dest, convert, log=None):
    """Fix pass, B3: a TIFF whose `not_converted` row says JP-25 kept it as
    it is (_kept_as_tiff_row; the same size, date and settings as the file
    now) while a JXL group of it is still in the catalog: a run stopped after
    the TIFF copy and before the old group (an older jxl-photo's, flattened:
    --reconvert-older) left. The old group is never taken for current, and
    the TIFF copy never for one its JXL replaced (it would go to originals\
    and the flattened JXL would stay). `convert` (jxl-photo can run): the file
    is made again as by --reconvert-older (CHANGED, `reconvert`, the group as
    `old_outputs`): the conversion says JP-25 again and the old group leaves
    once the TIFF copy is in place (or, should the new jxl-photo convert it
    whole, the new group replaces both). Else nothing retires the TIFF copy
    in this run (`replaces` dropped). The log says nothing of the TIFF copy:
    a run stopped before it (cases row/tmp) left none yet (rc12, PB-1b 4).
    rc13: a JP-26 row (_left_out_row: jxl-photo left the TIFF out on purpose) is
    finished the same way (`LEFT OUT BY JXL-PHOTO UNFINISHED` in the log)."""
    if not not_converted or not groups:
        return statuses
    tolerance = int(MTIME_TOLERANCE_S * 1_000_000_000)
    result = []
    unfinished = [0, 0]                 # made again, left as they are
    words = []                          # the log words used, for the summary line
    for status in statuses:
        planned = status.planned
        if (planned.convert and planned.convert != JPEG_CONVERT and not status.reconvert
                and not status.quiet and not status.source_unread
                and status.status in (ST_UP_TO_DATE, ST_CHANGED)):
            tiff_rel = planned.rel[:-len(".jxl")]
            group = groups.get(tiff_rel.casefold())
            row = not_converted.get(tiff_rel.casefold())
            if (group and row is not None and (_kept_as_tiff_row(row) or _left_out_row(row))
                    and row.size == planned.size
                    and abs(row.mtime_ns - _db_ns(planned.mtime_ns)) <= tolerance
                    and row.settings == _profile_settings(planned.convert)):
                old = status.old_outputs or tuple(rows_by_key[item.key].rel for item in group
                                                  if item.key in rows_by_key)
                # rc12 (PB-1b item 4): no claim about the TIFF copy -- a run stopped
                # before the copy (its row committed first) left none yet
                if convert and old:
                    status = _replace_fields(status, status=ST_CHANGED, old_outputs=old,
                                             settings_only=status.status == ST_UP_TO_DATE,
                                             reconvert=True)
                    what = "made again in this run"
                    unfinished[0] += 1
                else:
                    status = _replace_fields(status, replaces=None)
                    what = "no TIFF copy of it is set aside in this run"
                    unfinished[1] += 1
                if _left_out_row(row):
                    word, kind = "LEFT OUT BY JXL-PHOTO UNFINISHED", "left out by jxl-photo (JP-26)"
                else:
                    word, kind = "KEPT AS TIFF UNFINISHED", "kept as TIFF (JP-25)"
                if word not in words:
                    words.append(word)
                if log is not None:
                    log.log(f"{word} {tiff_rel}: {kind} by an earlier run that stopped before "
                            f"it was finished; {what}")
        result.append(status)
    if any(unfinished) and log is not None:
        said = [(count, text) for count, text in zip(unfinished, (
            "made again in this run",
            f"no TIFF copy of {'it' if unfinished[1] == 1 else 'them'} is set aside in this "
            f"run")) if count]
        log.out(f"{_num(sum(unfinished))} TIFF kept as TIFF by an earlier run that stopped "
                f"before it was finished: "
                + ("; ".join(f"{_num(count)} {text}" for count, text in said)
                   if len(said) > 1 else said[0][1])
                + f" ({', '.join(sorted(words))} in the log)")
    return result


def _copy_without_conversion(todo, args, dest, stamp, catalog, log, keep_old_file, info):
    """--no-convert: every TIFF or JPEG that would be converted is copied as it
    is, on the main thread (no jxl-photo, no work folder). Not a failure: the
    owner's choice for this run. Returns True when interrupted (Ctrl+C)."""
    total, started = len(todo), time.monotonic()
    last_report = started
    total_bytes, done_bytes = sum(status.planned.size for status in todo), 0
    speed = _Speed()
    log.out(f"Conversion off (--no-convert): {_num(total)} TIFF/JPEG copied as they are "
            f"({_gb(total_bytes)}); the JXL already in the backup stay")
    interrupted = False
    committed = started
    try:
        for finished, status in enumerate(todo, 1):
            rel = status.planned.rel[:-len(".jxl")]
            try:
                info["bytes_as_is"] += _copy_as_is(status, dest, stamp, catalog, log,
                                                   keep_old_file, args, "conversion off")
                info["as_is"] += 1
            except (OSError, sqlite3.Error) as exc:
                info["errors"] += 1
                log.log(f"ERROR {rel}: {exc}")
            # an old JXL group (or copy) set aside: on the disk at once, as in
            # _convert_all (rc12, PB-1b item 3); any other copy's row within
            # CONVERT_COMMIT_S (rc14)
            if (finished % max(FLUSH_BATCH_FILES, 1) == 0
                    or status.old_outputs or status.replaces
                    or time.monotonic() - committed >= CONVERT_COMMIT_S):
                with _ctrl_c_after():
                    catalog.commit()
                committed = time.monotonic()
            done_bytes += status.planned.size
            now = time.monotonic()
            if now - last_report >= PROGRESS_EVERY_S or finished == total:
                print(f"[{finished}/{total}] as they are (conversion off): "
                      f"{_gb(info['bytes_as_is'])}  {speed.text(done_bytes, total_bytes)}",
                      flush=True)
                last_report = now
    except KeyboardInterrupt:
        interrupted = True
        _say_stopping(log)
        log.log("INTERRUPTED while copying with the conversion off")
    finally:
        with _ctrl_c_after():
            catalog.commit()
    return interrupted


def _remove_own_folder(path):
    """Remove one of this tool's own working folders (a conversion's, a temp
    copy of the tools): never a link, never anything outside it."""
    if (os.path.lexists(_io(path)) and not os.path.islink(_io(path))
            and not os.path.isjunction(_io(path))):
        shutil.rmtree(_io(path), ignore_errors=True)


def _pid_alive(pid):
    """Whether a process with this number runs now. Anything that cannot be
    told counts as running (its folder then waits for a later run)."""
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.restype = ctypes.c_void_p
            kernel32.OpenProcess.argtypes = (ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong)
            kernel32.GetExitCodeProcess.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong))
            kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
            handle = kernel32.OpenProcess(0x1000, False, pid)     # QUERY_LIMITED_INFORMATION
            if not handle:
                return ctypes.get_last_error() != 87              # INVALID_PARAMETER: no such process
            try:
                code = ctypes.c_ulong()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return True
                return code.value == 259                          # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except (OSError, AttributeError, ValueError):
            return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


_WORK_MARK = "photo-backup work folder.txt"   # in each run's work folder: the proof it is ours
_OLD_WORK_FOLDER = "converting"     # under CATALOG_FOLDER: where rc2 and rc3 converted


def _ours_to_sweep(folder):
    """A run's work folder that may be removed: named by a process number,
    holding our mark, and not a link."""
    name = os.path.basename(folder)
    return (name.isdigit() and os.path.isfile(_io(os.path.join(folder, _WORK_MARK)))
            and not os.path.islink(_io(folder)) and not os.path.isjunction(_io(folder)))


def _remove_work_root(root):
    """A run's work folder, at its end or a later run's sweep: everything in it
    first, our mark and the folder last. What cannot go yet (a file a
    converter ended by Ctrl+C still held) keeps the mark, so a later run
    removes the rest (_ours_to_sweep) -- never a folder left unmarked for good
    (v0.14.0-rc5)."""
    if (not os.path.isdir(_io(root)) or os.path.islink(_io(root))
            or os.path.isjunction(_io(root))):
        return
    try:
        with os.scandir(_io(root)) as listing:
            entries = [entry.name for entry in listing if entry.name != _WORK_MARK]
    except OSError:
        return
    for name in entries:
        path = os.path.join(root, name)
        if os.path.isdir(_io(path)) and not os.path.islink(_io(path)):
            _remove_own_folder(path)
        else:
            _remove_temp(path)
    try:
        if os.listdir(_io(root)) in ([], [_WORK_MARK]):
            _remove_temp(os.path.join(root, _WORK_MARK))
            os.rmdir(_io(root))
    except OSError:
        pass


def _remove_empty_work_parent(root):
    """At the end of a run: JXL_WORK_FOLDER itself, once nothing is left in it
    (v0.14.0-rc6: an empty `pbconv` stayed in the work folder after every run).
    os.rmdir only -- a folder that holds anything, another running backup's
    folder, stays --, and never a link."""
    parent = os.path.dirname(root)
    if os.path.basename(parent) != JXL_WORK_FOLDER:
        return
    if os.path.islink(_io(parent)) or os.path.isjunction(_io(parent)):
        return
    try:
        os.rmdir(_io(parent))
    except OSError:
        pass


def _work_root(work_dir=None):
    """This run's own folder for the conversions, made empty: `work_dir`
    (--work-dir; None = JXL_WORK_DIR; "" = the system's temp
    folder)\\JXL_WORK_FOLDER\\<process number>, with our mark in it. The
    folders there of backups that no longer run (a crash, a power cut) are
    removed first -- only a folder named by a process number that carries our
    mark, and only when no process has that number now. Raises OSError when
    the folder cannot be made (the caller then copies every file as it is)."""
    problem = _work_folder_name_problem()
    if problem:
        raise OSError(problem)
    parent = _work_parent(work_dir)
    if "%" in parent:
        raise OSError(f"the work folder {parent} has a '%' in its path (JP-22)")
    if len(parent) + _WORK_TEMP_EXTRA >= _JXL_TEMP_MAX_CHARS:
        raise OSError(f"the work folder {parent} is too deep for jxl-photo's temp folders")
    try:
        with os.scandir(_io(parent)) as listing:
            for entry in listing:
                folder = os.path.join(parent, entry.name)
                if (entry.name.isdigit() and int(entry.name) != os.getpid()
                        and _ours_to_sweep(folder) and not _pid_alive(int(entry.name))):
                    _remove_work_root(folder)
    except OSError:
        pass
    root = os.path.join(parent, str(os.getpid()))
    if os.path.lexists(_io(root)):          # left by a run that had this number before
        if not _ours_to_sweep(root):
            raise OSError(f"{root} is there and is not a work folder of photo-backup")
        _remove_work_root(root)
    for attempt in range(3):
        try:
            os.makedirs(_io(root))
            break
        except FileNotFoundError:           # another run removed the empty JXL_WORK_FOLDER meanwhile
            if attempt == 2:
                raise
    with open(_io(os.path.join(root, _WORK_MARK)), "w", encoding="utf-8") as handle:
        handle.write(f"photo-backup {__version__}, process {os.getpid()}, "
                     f"{datetime.now().isoformat(timespec='seconds')}: the conversions of one "
                     f"backup; removed when it ends, or by a later run when it died.\n")
    return root


def _cross_device(exc):
    """Whether an OSError of a rename says the two names are on different
    volumes (EXDEV; Windows' ERROR_NOT_SAME_DEVICE, 17)."""
    return (getattr(exc, "winerror", None) == 17
            or getattr(exc, "errno", None) == errno.EXDEV)


def _jxl_copy_needed(work_root, dest):
    """Whether a finished JXL goes from the work folder to the backup by a copy
    (another volume: the system's temp folder) or by a rename. The volume, not
    the letter: a disk mounted in a folder of C: is another volume."""
    try:
        return os.stat(_io(work_root)).st_dev != os.stat(_io(dest)).st_dev
    except OSError:
        return not _same_drive(work_root, dest)


_SAMPLE_JPEG = (
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDABALDA4MChAODQ4SERATGCgaGBYWGDEjJR0oOjM9PDkzODdASFxOQERXRTc4UG1RV19i"
    "Z2hnPk1xeXBkeFxlZ2P/wAALCAAIAAgBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAABP/EABgQAAIDAAAAAAAAAAAAAAAAAAAEBiEy"
    "/9oACAEBAAA/ABx5DNH/2Q==")


def _sample_file(folder, kind):
    """A small sound JPEG or TIFF for _works_here."""
    if kind == "jpeg":
        import base64
        data, name = base64.b64decode(_SAMPLE_JPEG), "sample.jpg"
    else:                               # 8 x 8, RGB, 16 bits, no compression
        pixels = b"".join(struct.pack("<3H", x * 8000, y * 8000, 30000) for y in range(8) for x in range(8))
        tags = [(256, 3, 1, 8), (257, 3, 1, 8), (258, 3, 3, 134), (259, 3, 1, 1), (262, 3, 1, 2),
                (273, 4, 1, 140), (277, 3, 1, 3), (278, 3, 1, 8), (279, 4, 1, len(pixels)), (284, 3, 1, 1)]
        data = (b"II*\0" + struct.pack("<IH", 8, len(tags))
                + b"".join(struct.pack("<HHII", *tag) for tag in tags) + struct.pack("<I", 0)
                + struct.pack("<3H", 16, 16, 16) + pixels)
        name = "sample.tif"
    path = os.path.join(folder, name)
    with open(_io(path), "wb") as handle:
        handle.write(data)
    return path


def _works_here(kind, convert, jxlphoto):
    """Whether jxl-photo, cjxl and djxl convert a small sound file of this kind here and now
    (v0.14.1): then a run in which only files failed, every time the same, says something
    about those files. Its own folder in the work folder, removed."""
    folder = None
    try:
        os.makedirs(_io(_work_parent()), exist_ok=True)
        folder = tempfile.mkdtemp(prefix="sample_", dir=_work_parent())
        path = _sample_file(folder, kind)
        info = os.stat(_io(path))
        planned = PlannedFile(path, os.path.basename(path) + ".jxl", info.st_size, info.st_mtime_ns,
                              "sample", convert=convert)
        conversion = _convert_one(FileStatus(planned, path + ".jxl", ST_NEW), folder,
                                  f"{datetime.now():%y%m%d_%H%M%S}", 0, jxlphoto, flush=False)
        return bool(conversion.files) or bool(conversion.left_out)
    except (_ConvertFailed, OSError, ValueError):
        return False
    finally:
        if folder is not None:
            shutil.rmtree(_io(folder), ignore_errors=True)


def _record_not_converted(failures, info, catalog, log, tool, jxlphoto=None):
    """The failures of this run that may say something about their file
    (`failures`: [(status, why)]), towards CONVERT_GIVE_UP_AFTER -- only for a
    kind (JPEG, TIFF) of which this run converted at least one: proof that
    jxl-photo, cjxl and djxl work here, so the failure is the file's. Two runs
    with a broken tool (cjxl gone, the work disk full) gave up every file
    (v0.14.0-rc6 review, M2). When none worked because only such files are left, a small
    sample of the kind is converted as the proof (v0.14.1): else a Motion Photo is tried,
    and ends the run with 1, for ever."""
    for kind in ("jpeg", "tiff"):
        these = [(status, why) for status, why in failures
                 if (status.planned.convert == JPEG_CONVERT) == (kind == "jpeg")]
        if not these:
            continue
        # a TIFF kept as it is by JP-25 was converted too: jxl-photo works here (rc11)
        if (not info.get(kind) and not (kind == "tiff" and info.get("kept_as_tiff"))
                and not (jxlphoto and CONVERT_GIVE_UP_AFTER > 0 and not _STOPPING.is_set()
                         and _works_here(kind, these[0][0].planned.convert, jxlphoto))):
            log.log(f"NOT COUNTED: {_num(len(these))} {kind.upper()} conversions failed and none "
                    f"worked in this run, so they are not counted towards CONVERT_GIVE_UP_AFTER")
            continue
        for status, why in these:
            rel = status.planned.rel[:-len(".jxl")]
            try:
                catalog.record_not_converted(rel, status.planned.size, status.planned.mtime_ns,
                                             tool, _profile_settings(status.planned.convert), why)
            except sqlite3.Error as exc:
                info["errors"] += 1
                log.log(f"ERROR recording that {rel} could not be converted: {exc}")


def _timing_line(timing, files, wall):
    """Where the time of the conversions went (v0.14.0-rc6 review, P0): the
    writer -- the main thread, the one writer of the backup's disk -- and the
    sums of the workers' time."""
    return (f"TIMING conversions: {_num(files)} files in {_hms(wall)}; the writer: waiting for "
            f"a conversion {timing['wait']:.0f} s, putting the JXL in place "
            f"{timing['place']:.0f} s (writing the copies {timing['write']:.0f} s), old copies "
            f"aside {timing['retire']:.0f} s, copies as they are {timing['as_is']:.0f} s, work "
            f"folders removed {timing['clean']:.0f} s, the catalog written "
            f"{timing['commit']:.0f} s ({_num(int(timing['commits']))} times); the workers (sum): reading the sources "
            f"{timing['read']:.0f} s, jxl-photo {timing['convert']:.0f} s, proof "
            f"{timing['proof']:.0f} s")


def _convert_all(args, statuses, dest, stamp, catalog, log, keep_old_file=None, info=None,
                 planned_keys=None):
    """The TIFFs and JPEGs kept as JXL: jxl-photo converts each in a folder of
    its own in this run's work folder (_work_root: --work-dir, else
    JXL_WORK_DIR, by default the system's temp folder), JPEGs _jxl_workers() at a time and
    TIFFs _jxl_tiff_workers(); the main thread -- the one writer of the backup's
    disk -- puts each proven group in place, in turn, and records it
    (v0.14.0-rc4: before, every worker wrote on the backup's disk at once, the
    worst load for an SMR drive). Each pool runs at most twice its size ahead of
    that writer, so the work folder holds a few GB at most, however slow the
    backup's disk is. A file that cannot be converted is copied as it is.
    The catalog is written after a placed group once CONVERT_COMMIT_S passed
    since the last write, and every FLUSH_BATCH_FILES files. `planned_keys` (a
    resume): the rels of every planned file, casefolded, not only of `statuses`.
    Returns True when interrupted (Ctrl+C)."""
    info = {} if info is None else info
    for name in ("converted", "failed", "retired", "retired_deleted", "bytes_in", "bytes_out",
                 "errors", "as_is", "bytes_as_is", "kept_as_tiff",
                 "bytes_kept_as_tiff", "not_perfect", "left_out", "bytes_left_out"):
        info.setdefault(name, 0)
    keep_old_file = keep_old_file or _keep_old_file
    todo = [status for status in statuses
            if status.planned.convert and _will_copy(status, args)]
    retire_only = [status for status in statuses
                   if status.planned.convert and status.replaces
                   and status.status == ST_UP_TO_DATE]
    for status in retire_only:          # the JXL is there: only the old TIFF copy goes
        try:
            with _ctrl_c_after():       # the move (or delete) and the rows go together
                kind = _retire_replaced(status, dest, stamp, catalog, log, keep_old_file)
            info["retired"] += 1
            info["retired_deleted"] += kind == "jpeg_proven"
        except OSError as exc:
            info["errors"] += 1
            log.log(f"ERROR retiring {status.replaces}: {exc}")
    catalog.commit()
    if not todo:
        return False
    if getattr(args, "no_convert", False):
        return _copy_without_conversion(todo, args, dest, stamp, catalog, log, keep_old_file,
                                        info)
    jxlphoto = getattr(args, "jxlphoto", None) or JXLPHOTO
    problem = _jxlphoto_problem(jxlphoto)
    tool = _jxlphoto_version(jxlphoto) if problem is None else "jxl-photo ?"
    workers, tiff_workers = _jxl_workers(), _jxl_tiff_workers()
    total = len(todo)
    kinds = collections.Counter("JPEG" if status.planned.convert == JPEG_CONVERT else "TIFF"
                                for status in todo)
    pace = []
    if kinds.get("JPEG"):
        pace.append(f"{workers} JPEG" + (" (djxl proves)" if _djxl_path() else ""))
    if kinds.get("TIFF"):
        pace.append(f"{min(workers, tiff_workers)} TIFF")
    serving = problem is None and _serve_wanted(tool)
    log.out(f"Converting to JXL: {', '.join(f'{_num(count)} {kind}' for kind, count in sorted(kinds.items()))} "
            f"({tool}{', serve mode' if serving else ''}; {' and '.join(pace)} at a time; "
            f"{_gb(sum(status.planned.size for status in todo))})")
    started = time.monotonic()
    progress = {"finished": 0, "bytes": 0, "last_report": started, "committed": started,
                "dirty": False}
    total_bytes = sum(status.planned.size for status in todo)
    speed = _Speed()
    interrupted = False
    # where rc2 and rc3 converted, inside the backup: what an interrupted run left
    _remove_own_folder(os.path.join(dest, CATALOG_FOLDER, _OLD_WORK_FOLDER))
    work_root, copy = None, False
    servers = None
    try:
        work_root = _work_root(getattr(args, "work_dir", None))
        copy = _jxl_copy_needed(work_root, dest)
        if problem is None and serving:
            servers = _JxlServers(jxlphoto, work_root)
        log.log(f"Work folder of the conversions: {work_root} (each finished JXL "
                f"{'copied into the backup and checked' if copy else 'renamed into the backup'})")
    except OSError as exc:
        problem = problem or f"the conversions' work folder cannot be made: {exc}"
        log.log(f"ERROR {problem}")
    # JPEGs are light: one per core. A TIFF takes GB of RAM and cjxl's threads:
    # a pool of its own, smaller (JXL_TIFF_WORKERS). Each pool gets work only
    # while fewer than twice its size wait for the writer: [pool, files not
    # started, how many ahead at most, how many ahead now].
    jpeg_pool = ThreadPoolExecutor(max_workers=workers)
    tiff_pool = ThreadPoolExecutor(max_workers=min(workers, tiff_workers))
    queues = [[jpeg_pool, collections.deque(), 2 * workers, 0],
              [tiff_pool, collections.deque(), 2 * min(workers, tiff_workers), 0]]
    for index, status in enumerate(todo):
        queues[0 if status.planned.convert == JPEG_CONVERT else 1][1].append((index, status))
    pending = {}
    planned_keys = (planned_keys if planned_keys is not None
                    else {status.planned.rel.casefold() for status in statuses})   # S1
    failures = []       # (status, why): what may count towards CONVERT_GIVE_UP_AFTER (M2)
    timing = collections.Counter()      # seconds, for the TIMING line (P0)
    serve_said = []                     # JXL-PHOTO SERVE NOT USED is said once
    looks = {}                          # what the photos kept as JXL look like (_look_at_photo)

    def submit_more():
        for queue in queues:
            while queue[1] and queue[3] < queue[2]:
                index, status = queue[1].popleft()
                future = queue[0].submit(_convert_one, status, work_root, stamp, index,
                                         jxlphoto, not copy, servers)
                pending[future] = (index, status, queue)
                queue[3] += 1

    def place(status, conversion):
        """_place_group by this run's route. A rename the system refuses as
        "another device" (two volumes with one serial number: a cloned disk,
        which `st_dev` takes for one) sends this group, and every one after it,
        the copy route (rc9, N3 of the rc6 review): said once."""
        nonlocal copy
        _refuse_shrunk(status, conversion.source_size, args)
        if status.expects and conversion.source_sha256 != status.expects[0] and not (
                getattr(args, "changed", None) == "replace"):
            catalog.note_source(_own_rel(status.planned).casefold(), status.expects[1],
                                conversion.source_sha256, status.expects[0])    # the next run asks
            raise OSError(errno.EBUSY, "the source was edited without a new date: its copy stays, "
                                       "and the next run asks about it", status.planned.src)
        try:
            _place_group(status, conversion, dest, stamp, catalog, log, keep_old_file,
                         tool, copy, args.verify_copy, planned_keys, timing)
        except OSError as exc:
            if copy or not _cross_device(exc):
                raise
            copy = True
            log.out(f"The work folder and the backup are on different volumes after all (the "
                    f"system said: {exc.strerror or exc}); every JXL from now on is copied into "
                    f"the backup and checked")
            _place_group(status, conversion, dest, stamp, catalog, log, keep_old_file,
                         tool, copy, args.verify_copy, planned_keys, timing)

    def finish(index, status, future):
        conversion, why = None, problem
        if servers is not None and servers.unavailable and not serve_said:
            serve_said.append(True)
            log.out(f"JXL-PHOTO SERVE NOT USED: {servers.unavailable}; one jxl-photo per file "
                    f"from now on")
        recordable = short = False
        kept = None                     # JP-25: a JXL that would leave part of its TIFF out
        left = None                     # JP-26: a file jxl-photo leaves out on purpose (rc13)
        if future is not None:
            try:
                conversion = future.result()
            except _ConvertFailed as exc:
                why = str(exc)
                recordable = exc.counts and not _STOPPING.is_set()
                short = exc.no_room and not _STOPPING.is_set()
                if short:
                    info.setdefault("no_room", []).append(status.planned.rel[:-len(".jxl")])
            except Exception as exc:
                why = f"{type(exc).__name__}: {exc}"
        if conversion is not None and conversion.jxlphoto_left_out:
            left, conversion = conversion, None
            for name, seconds in left.seconds.items():
                timing[name] += seconds
        if conversion is not None and conversion.left_out:
            kept, conversion = conversion, None
            for name, seconds in kept.seconds.items():
                timing[name] += seconds
        if conversion is not None:
            for name, seconds in conversion.seconds.items():
                timing[name] += seconds
            placing = time.monotonic()
            try:
                place(status, conversion)
                info["converted"] += 1
                info[conversion.kind] = info.get(conversion.kind, 0) + 1
                info["bytes_in"] += conversion.source_size
                info["bytes_out"] += sum(item[2] for item in conversion.files)
                _look_at_photo(status.planned.src, conversion, looks)
                if len(looks) >= 200:
                    _keep_looks(dest, looks)
                catalog.forget_not_converted(status.planned.rel[:-len(".jxl")].casefold())
                if conversion.notes:
                    # what jxl-photo's answer named without a mark decided nothing, but
                    # the JXL in the backup has it: one line per file, and a count
                    # (rc12, PB-1b item 1; PB-2's report comes later)
                    info["not_perfect"] += 1
                    log.log(f"NOT PERFECT (report only) {status.planned.rel[:-len('.jxl')]}: "
                            + "; ".join(f"{np_class}: {reason}" if reason else np_class
                                        for np_class, reason in conversion.notes)
                            + f" ({tool}; no mark: the JXL is kept)")
            except OSError as exc:
                why = f"the JXL could not be put in place: {exc}"
                conversion = None
                recordable = False
            timing["place"] += time.monotonic() - placing
        if conversion is not None and status.replaces:
            # the JXL is in the backup and in the catalog: only now does the
            # TIFF copy it replaces leave (a failure here is an error of its
            # own, never a failed conversion)
            retiring = time.monotonic()
            try:
                with _ctrl_c_after():
                    kind = _retire_replaced(status, dest, stamp, catalog, log, keep_old_file)
                info["retired"] += 1
                info["retired_deleted"] += kind == "jpeg_proven"
            except OSError as exc:
                info["errors"] += 1
                log.log(f"ERROR retiring {status.replaces}: {exc}")
            timing["retire"] += time.monotonic() - retiring
        if left is not None:
            # JP-26: the file as it is is its backup, by JP-25's route; never a failure
            copying = time.monotonic()
            try:
                _keep_left_out(status, left, dest, stamp, catalog, log, keep_old_file, args,
                               tool, info)
            except Exception as exc:
                info["errors"] += 1
                log.log(f"ERROR {status.planned.rel[:-len('.jxl')]}: {exc}")
            timing["as_is"] += time.monotonic() - copying
        elif kept is not None:
            # the TIFF as it is is its backup; an old JXL (--reconvert-older) leaves
            # only once that copy is in place (_copy_as_is)
            copying = time.monotonic()
            try:
                _keep_as_tiff(status, kept, dest, stamp, catalog, log, keep_old_file, args,
                              tool, info)
            except Exception as exc:
                info["errors"] += 1
                log.log(f"ERROR {status.planned.rel[:-len('.jxl')]}: {exc}")
            timing["as_is"] += time.monotonic() - copying
        elif conversion is None and status.reconvert and _old_group_whole(status, dest, catalog):
            # --reconvert-older: the JXL made by the older jxl-photo is still whole
            # in the backup, with its rows (the failure came before any of it
            # left): it stays; nothing is copied as it is, nothing is retired
            info["errors"] += 1
            info["reconvert_failed"] = info.get("reconvert_failed", 0) + 1
            log.log(f"RECONVERT FAILED {status.planned.rel[:-len('.jxl')]}: {why}; the JXL "
                    f"made by the older jxl-photo stays")
        elif conversion is None:
            if status.reconvert:
                # the old group (or part of it) had already left when the new one
                # failed (review 261126, M1): the TIFF is copied as it is, as for
                # any failed conversion, and what is left of the old group follows
                # it once that copy is in place (_copy_as_is)
                info["errors"] += 1
                info["reconvert_as_is"] = info.get("reconvert_as_is", 0) + 1
                log.log(f"RECONVERT FAILED {status.planned.rel[:-len('.jxl')]}: {why}; the old "
                        f"JXL had already left: the TIFF is copied as it is")
            else:
                info["failed"] += 1
                info["failed_short"] = info.get("failed_short", 0) + short
                log.log(f"CONVERT FAILED {status.planned.rel[:-len('.jxl')]}: {why}")
            if recordable:              # written at the end, with proof (M2)
                failures.append((status, why))
            copying = time.monotonic()
            try:
                _copy_as_is(status, dest, stamp, catalog, log, keep_old_file, args)
            except Exception as exc:
                info["errors"] += 1
                log.log(f"ERROR {status.planned.rel[:-len('.jxl')]}: {exc}")
            timing["as_is"] += time.monotonic() - copying
        if future is not None:                  # its folder, whatever happened
            cleaning = time.monotonic()
            _remove_own_folder(os.path.join(work_root, str(index)))
            timing["clean"] += time.monotonic() - cleaning
        progress["finished"] += 1
        finished = progress["finished"]
        # every placed group is on the disk with its row within CONVERT_COMMIT_S: a hard
        # stop loses at most that much (rc10; every 50 files lost 45 groups on 27/11). A
        # TIFF that set something aside (an old JXL group, the TIFF copy its JXL replaced)
        # is committed at once: until then the catalog names a file that has left, and a
        # kill would make the restore say MISSING_IN_BACKUP (rc12, PB-1b item 3; TIFFs
        # take seconds each, so this costs nothing; JPEGs keep the cadence)
        asked = time.monotonic()
        moved = (status.planned.convert != JPEG_CONVERT
                 and bool(status.old_outputs or status.replaces))
        if (moved or finished % max(FLUSH_BATCH_FILES, 1) == 0
                or asked - progress["committed"] >= CONVERT_COMMIT_S):
            catalog.commit()
            progress["committed"] = time.monotonic()
            progress["dirty"] = False
            timing["commit"] += progress["committed"] - asked
            timing["commits"] += 1
        else:
            progress["dirty"] = True
        progress["bytes"] += status.planned.size     # converted or kept as it is
        now = time.monotonic()
        if now - progress["last_report"] >= PROGRESS_EVERY_S or finished == total:
            as_is = info["failed"] + info["kept_as_tiff"] + info["left_out"]
            print(f"[{finished}/{total}] to JXL: {_gb(info['bytes_in'])} -> "
                  f"{_gb(info['bytes_out'])}, {as_is} kept as they are  "
                  f"{speed.text(progress['bytes'], total_bytes)}")
            progress["last_report"] = now

    ended = False
    try:
        if problem is None:
            submit_more()
            while pending:
                # a timed wait: Ctrl+C reaches a wait on Windows only when it ends
                asked = time.monotonic()
                done, _waiting = _wait_futures(list(pending), timeout=0.5,
                                               return_when=FIRST_COMPLETED)
                timing["wait"] += time.monotonic() - asked
                for future in sorted(done, key=lambda item: pending[item][0]):
                    index, status, queue = pending.pop(future)
                    queue[3] -= 1
                    finish(index, status, future)
                asked = time.monotonic()
                if progress["dirty"] and asked - progress["committed"] >= CONVERT_COMMIT_S:
                    # the next file may be minutes away (a big TIFF): what finished
                    # waits no longer than CONVERT_COMMIT_S for its rows (rc12, PB-1b 3)
                    catalog.commit()
                    progress["committed"] = time.monotonic()
                    progress["dirty"] = False
                    timing["commit"] += progress["committed"] - asked
                    timing["commits"] += 1
                submit_more()
        else:
            for index, status in enumerate(todo):
                finish(index, status, None)
        ended = True
    except KeyboardInterrupt:
        interrupted = True
        _say_stopping(log)
        log.log("INTERRUPTED while converting to JXL")
    finally:
        _keep_looks(dest, looks)
        if ended:
            for pool in (jpeg_pool, tiff_pool):
                pool.shutdown(wait=True, cancel_futures=True)
        else:
            # Ctrl+C (or an error): the conversions running now are ended, not
            # waited for -- their result would be thrown away (v0.14.0-rc5)
            _stop_converters()
            for pool in (jpeg_pool, tiff_pool):
                pool.shutdown(wait=False, cancel_futures=True)
            _wait_ending(list(pending), "conversions")
        if servers is not None:         # open logs and ExifTools hold files in the work folder
            servers.close()
        with _ctrl_c_after():
            _record_not_converted(failures, info, catalog, log, tool, jxlphoto)
            catalog.commit()
        if work_root is not None:
            _remove_work_root(work_root)
            _remove_empty_work_parent(work_root)
    if work_root is not None and progress["finished"]:
        log.log(_timing_line(timing, progress["finished"], time.monotonic() - started))
        if servers is not None and servers.count:
            log.log(f"jxl-photo serve: {servers.count} processes for "
                    f"{_num(progress['finished'])} files")
    return interrupted


def _copy_all(args, statuses, dest, stamp, catalog, log, stop_info=None, old_copy=None,
              keep_old_file=None, convert_info=None, planned_keys=None):
    """Copy what the plan says. `stop_info` (a dict) receives why the copy
    stopped early and what was left, when the destination stopped taking
    writes: after DEST_CHECK_AFTER_ERRORS failed copies in a row the
    destination is tested, and a test that fails stops the reading too (B16).
    A catalog that can no longer be written (sqlite3.Error) is a destination
    that stopped taking writes too: nothing more is tried, and `unrecorded`
    says how many copies have their final name but no row (R1).
    `old_copy(dest, stamp, status, log)` decides what happens to the old copy
    of a CHANGED file (default: _handle_old_copy; the mirror passes its own).
    The TIFFs kept as JXL go through _convert_all after the copies
    (`keep_old_file`, `convert_info`). A plain TIFF copy put back from
    originals\\ (rc9) is renamed first (_put_back_originals); one that cannot be
    is copied from the source with the rest."""
    copied_keys = {}                    # the plain copies this run recorded: their SHA-256
                                        # (_retire_undone's proof, review 261126 S2)
    if convert_info is None:
        convert_info = {}
    if any(getattr(status, "from_original", None) for status in statuses):
        try:
            _put_back_originals(statuses, dest, catalog, log, copied_keys, convert_info)
        except KeyboardInterrupt:
            _say_stopping(log)
            _tell("Interrupted while putting TIFF back from originals\\")
            log.log("INTERRUPTED while putting TIFF back from originals")
            return 0, 0, 0, True
    to_copy = [status for status in statuses
               if _will_copy(status, args) and not status.planned.convert]
    total_bytes = sum(status.planned.size for status in to_copy)
    done = 0
    done_bytes = 0
    error_count = 0
    in_a_row = 0
    uncommitted = 0
    unrecorded = 0
    catalog_error = None
    started = time.monotonic()
    last_report = started
    last_said = (0, 0)
    speed = _Speed()
    log.log(f"Copying {_num(len(to_copy))} files / {_gb(total_bytes)}")
    pending = []
    read_ahead = None
    if READ_AHEAD_MB > 0 and to_copy:
        read_ahead = _ReadAhead([status.planned for status in to_copy],
                                READ_AHEAD_MB * 1024 * 1024)
    flush_pool = ThreadPoolExecutor(max_workers=max(FLUSH_THREADS, 1))
    committed = time.monotonic()

    def catalog_failed(exc):
        """The rows not committed yet are lost with the transaction: those
        copies keep their final names, and the next run adopts them by their
        size and date (_adopt_rows)."""
        nonlocal catalog_error, unrecorded, uncommitted
        if catalog_error is None:
            catalog_error = str(exc) or type(exc).__name__
            log.log(f"CATALOG NOT WRITTEN ({catalog_error}): the copy stops")
        unrecorded += uncommitted
        uncommitted = 0

    def commit():
        nonlocal uncommitted, committed
        if catalog_error is not None:
            return
        try:
            catalog.commit()
        except sqlite3.Error as exc:
            catalog_failed(exc)
            return
        uncommitted = 0
        committed = time.monotonic()

    def record(status, sha256, size, mtime_ns):
        nonlocal done, done_bytes, uncommitted, in_a_row, unrecorded
        copied_keys[status.planned.rel.casefold()] = sha256
        done += 1
        done_bytes += status.planned.size
        in_a_row = 0
        log.log(f"COPY {status.planned.rel}")
        if catalog_error is not None:
            unrecorded += 1
            return
        try:
            catalog.upsert(status.planned, sha256, size, mtime_ns)
        except sqlite3.Error as exc:
            unrecorded += 1
            catalog_failed(exc)
            return
        uncommitted += 1

    def failed(status, exc):
        nonlocal error_count, in_a_row
        error_count += 1
        in_a_row += 1
        log.log(f"ERROR {status.planned.rel}: {exc}")

    def finish_pending():
        """Flush the waiting temp files together. Only a file already on the
        disk gets its final name, and only then does the catalog list it: a
        crash must not leave a garbage file that looks like a finished copy."""
        try:
            flush_errors = list(flush_pool.map(_flush_error, [item.tmp for item in pending]))
        except RuntimeError as exc:
            # Ctrl+C while the pool starts a thread: Python itself can lose it behind
            # "release unlocked lock" (v0.14.1)
            if isinstance(exc.__context__, KeyboardInterrupt):
                raise KeyboardInterrupt from exc
            raise
        for flush_error in flush_errors:
            item = pending[0]
            try:
                if catalog_error is not None:
                    raise OSError(f"not finished: the catalog cannot be written ({catalog_error})")
                if flush_error is not None:
                    raise flush_error
                _finish_temp(
                    item.status.planned, item.tmp, item.status.dst, args.verify_copy,
                    item.source.digest, item.source.stat0, before_final=item.before_final,
                    no_clobber=item.status.status == ST_NEW,
                    landed=functools.partial(record, item.status))
            except Exception as exc:
                _remove_temp(item.tmp)
                failed(item.status, exc)
            pending.pop(0)
        commit()

    stopped = None
    try:
        for index, status in enumerate(to_copy):
            source = read_ahead.next_source(status.planned) if read_ahead else _SourceRead(status.planned)
            try:
                before_final = None
                if status.status == ST_CHANGED:
                    before_final = _checked_old_copy(
                        status, source, (old_copy or _handle_old_copy)(dest, stamp, status, log), args)
                if FLUSH_BATCH_FILES > 1 and status.planned.size < SMALL_FILE_KB * 1024:
                    pending.append(_stage_small_file(status, source, before_final))
                    in_a_row = 0            # the destination took this write
                    if len(pending) >= FLUSH_BATCH_FILES:
                        finish_pending()
                else:
                    _copy_file(status.planned, status.dst, args.verify_copy, source=source,
                               before_final=before_final, no_clobber=status.status == ST_NEW,
                               landed=functools.partial(record, status))
            except Exception as exc:
                failed(status, exc)
            source.drain()
            # by files and by time (v0.14.1): with 100 MB files a hard stop left all but the
            # last write's without their row
            if uncommitted >= max(FLUSH_BATCH_FILES, 1) or (
                    uncommitted and time.monotonic() - committed >= CONVERT_COMMIT_S):
                commit()
            if catalog_error is not None:
                stopped = (f"the catalog could not be written: {catalog_error}", None,
                           to_copy[index + 1:])
                break
            now = time.monotonic()
            if to_copy and now - last_report >= PROGRESS_EVERY_S:
                if (done, done_bytes) == last_said and pending:
                    # small files are counted when their batch is on the disk:
                    # say that instead of the same line again (PENDENCIAS, 16/11)
                    print(f"  writing a batch of {_num(len(pending))} small files "
                          f"({_gb(sum(item.status.planned.size for item in pending))}) "
                          f"to the disk...")
                else:
                    print(f"[{done}/{len(to_copy)}] {_gb(done_bytes)}/{_gb(total_bytes)}  "
                          f"{speed.text(done_bytes, total_bytes)}")
                last_said = (done, done_bytes)
                last_report = now
            if DEST_CHECK_AFTER_ERRORS > 0 and in_a_row >= DEST_CHECK_AFTER_ERRORS:
                reason = _dest_accepts_writes(dest)
                log.log(f"DEST CHECK after {in_a_row} failed copies in a row: "
                        + ("the destination takes writes, going on" if reason is None
                           else f"FAILED ({reason})"))
                if reason is not None:
                    stopped = (reason, in_a_row, to_copy[index + 1:])
                    break
                in_a_row = 0
        finish_pending()
        if stopped is None and catalog_error is None:
            if convert_info is None:
                convert_info = {}
            for name in ("undone", "errors"):
                convert_info.setdefault(name, 0)
            _retire_undone(statuses, copied_keys, dest, stamp, catalog, log,
                           keep_old_file or _keep_old_file, convert_info, args)
            if _convert_all(args, statuses, dest, stamp, catalog, log, keep_old_file,
                            convert_info, planned_keys):
                raise KeyboardInterrupt
        if stopped is None and catalog_error is not None:
            # the last commit failed: every file was tried, none is left
            stopped = (f"the catalog could not be written: {catalog_error}", None, [])
        if stopped is not None:
            reason, failures, left = stopped
            log.log(f"STOPPED: {_num(len(left))} files not attempted")
            if unrecorded:
                log.log(f"CATALOG: {_num(unrecorded)} copied files have no row "
                        f"({catalog_error})")
            if stop_info is not None:
                stop_info.update(reason=reason, failures=failures, left=len(left),
                                 left_bytes=sum(item.planned.size for item in left),
                                 unrecorded=unrecorded)
    except KeyboardInterrupt:
        _say_stopping(log)
        def clean_up():
            # the flush threads hold their temp files open, and Windows refuses to remove
            # a file that is held: they end first (v0.14.1: up to 8 .pbtmp stayed)
            flush_pool.shutdown(wait=True, cancel_futures=True)
            _remove_temps([item.tmp for item in pending], log)
            commit()
        _whatever_is_pressed(clean_up)
        _tell(f"Interrupted: {done} copied, {error_count} errors")
        log.log(f"INTERRUPTED after {done} copied, {error_count} errors")
        return done, done_bytes, error_count, True
    finally:
        if read_ahead is not None:
            read_ahead.close()
        flush_pool.shutdown(wait=True)
    return done, done_bytes, error_count, False


_CATEGORY_LABELS = {
    CAT_EXPORT: "exports",
    CAT_SOURCE: "originals of the exported photos",
    CAT_ADDED: "files of added folders (AddFolders)",
    CAT_WHOLE: "whole folders (AddWhole, Whole)",
    CAT_CAPTURE_ONE: "Capture One settings",
    CAT_NX_STUDIO: "NX Studio settings (NKSC_PARAM)",
    CAT_UNSELECTED: "unselected originals (--unselected)",
    CAT_UNEXPORTED: "folders not exported yet, copied whole",
}


def _summary_lines(args, planned, statuses, needed, free, margin, fits, log_paths,
                   dest_error=None, extra_lines=(), freed=0, catalog_note="", orphan_lines=(),
                   lists=(), space_block=(), replace_label=None, resume_text=None,
                   real_run_asks=False):
    """The summary a person reads before the question (v0.14.0-rc4, PENDENCIAS
    of 16/11: tables of label | files | size, one fact per line, counts with
    separators, TB from 1,000 GB on, the lists named once at the end, the space
    last). `extra_lines`: more rows of "This run"; `orphan_lines`: rows of the
    orphans' block; `lists`: (file name, what it holds) of the CSVs;
    `space_block`: what is set aside in the backup (261126), after the Space
    line; `replace_label`: the label of the changed files' row; `resume_text`:
    (head, block) of a --resume (_resume_summary), instead of the sessions'
    line and the "Not copied" block (rc10)."""
    new = [status for status in statuses if status.status == ST_NEW
           and not getattr(status, "from_original", None)]     # put back: a row of its own
    changed = [status for status in statuses if status.status == ST_CHANGED
               and not getattr(status, "held", None)       # a held one has its own row
               and not getattr(status, "broken", None)]    # so has a broken JXL group (rc14)
    broken = [status for status in statuses if getattr(status, "broken", None)]
    auto = [status for status in changed if _auto_updated(status, args)]
    up_to_date = [status for status in statuses if status.status == ST_UP_TO_DATE]
    sources = [os.path.abspath(source) for source in args.source]
    if len(sources) <= 3:
        source_text = ", ".join(sources)
    else:
        source_text = (f"{_num(len(sources))} folders: {sources[0]}, {sources[1]}, ... "
                       f"{sources[-1]}")
    lines = [_program_name()]
    bases = {base for _, base in planned.sources}
    suffix = f"   (base {', '.join(sorted(bases))})" if bases else ""
    dest = os.path.abspath(args.dest)
    catalog_path = os.path.join(dest, CATALOG_FOLDER, "catalog.sqlite")
    if not _exists(catalog_path):
        id_note = f"   NEW BACKUP (no {CATALOG_FOLDER} here yet)"
    else:
        backup_id = read_backup_id(dest)
        id_note = (f"   backup ID {backup_id[:8]}" if backup_id
                   else "   backup ID (none yet; created on the next copy)")
    lines.append(f"Destination:  {dest}{suffix}{id_note}")
    if catalog_note:
        lines.append(f"              catalog {catalog_note}")
    lines.append(f"Sources:      {source_text}")
    if resume_text is not None:
        lines.append(resume_text[0])
    else:
        lines.append(f"Sessions: {_num(planned.stats.shoots)}   "
                     f"export folders: {_num(planned.stats.export_folders)}   "
                     f"export formats: {args.export_formats}")
    lines.append("")
    lines.append(_summary_header("This run"))
    lines.append(_summary_row("copy (new)", len(new), sum(s.planned.size for s in new)))
    to_copy = [status for status in statuses if _will_copy(status, args)]
    for category, label in _CATEGORY_LABELS.items():
        selected = [status for status in to_copy if status.planned.category == category]
        if selected:
            lines.append(_summary_row(f"  {label}", len(selected),
                                      sum(s.planned.size for s in selected)))
    replaced = [status for status in changed if _will_copy(status, args)]
    lines.append(_summary_row(
        replace_label or "replace (changed; the old copy to versions\\)", len(replaced),
        sum(s.planned.size for s in replaced) if replaced else None,
        f"{_num(len(auto))} of them edit settings/sidecars, updated by themselves" if auto
        else ""))
    waiting = _waiting(statuses, args)
    if waiting:
        lines.append(_summary_row(
            "changed on the source, NOT copied", len(waiting),
            sum(s.planned.size for s in waiting), "the backup keeps their OLD version"
            + ("; a real run asks" if real_run_asks else "")))
        far = [status for status in waiting if _far_smaller(status)]
        if far:
            lines.append(_summary_row("  of them now EMPTY or less than half of the backup's",
                                      len(far), sum(s.planned.size for s in far),
                                      "no stored answer replaces them (--allow-smaller)"))
        undated = [status for status in waiting if status.quiet]
        if undated:
            lines.append(_summary_row("  of them changed without a new date", len(undated),
                                      sum(s.planned.size for s in undated),
                                      "no stored answer replaces them (--allow-undated)"))
        strangers = [status for status in waiting if status.unrecorded]
        if strangers:
            lines.append(_summary_row("  of them never recorded by this backup", len(strangers),
                                      sum(s.planned.size for s in strangers),
                                      "another program's copies"))
    profile = [status for status in changed if status.settings_only
               and not _will_copy(status, args)]
    if profile:
        lines.append(_summary_row("kept as JXL with another profile: stay as they are",
                                  len(profile), sum(s.planned.size for s in profile),
                                  "--update-changed makes them again"))
    plain_broken = [status for status in broken if not status.planned.convert]
    broken = [status for status in broken if status.planned.convert]
    if plain_broken:
        lines.append(_summary_row(
            "damaged in the backup: copied again", len(plain_broken),
            sum(s.planned.size for s in plain_broken),
            "the damaged file is set aside (DAMAGED IN THE BACKUP in the log)"))
    unread = [status for status in statuses if status.unread]
    if unread:
        lines.append(_summary_row(
            "another date in the backup, not read yet", len(unread),
            sum(s.planned.size for s in unread),
            "left as they are; " + ("a real run reads them" if args.dry_run
                                    else "the next runs read them")))
    late = [status for status in statuses if status.source_unread]
    if late:
        lines.append(_summary_row(
            "a new date and the same size on the source, not read yet", len(late),
            sum(s.planned.size for s in late),
            "left as they are; " + ("a real run reads them" if args.dry_run
                                    else "the next runs read them")))
    if broken:
        lines.append(_summary_row(
            "JXL damaged or missing in the backup: made again", len(broken),
            sum(s.planned.size for s in broken),
            "copied as they are (--no-convert)" if getattr(args, "no_convert", False)
            else "JXL DAMAGED OR MISSING in the log"))
    unasked = [status for status in statuses if status.unasked]
    if unasked:
        lines.append(_summary_row("could not be looked at in the backup: left as they are",
                                  len(unasked), None, "access denied, or held: NOT LOOKED AT in the log"))
    lines.append(_summary_row("already the same", len(up_to_date)))
    lines.extend(extra_lines)
    if orphan_lines:
        lines.append("")
        lines.append(_summary_header("In the backup, not on the source (orphans)"))
        lines.extend(orphan_lines)
    if resume_text is not None:
        lines.extend(resume_text[1])
    else:
        lines.extend(_not_copied_lines(planned))
    if lists:
        folder = os.path.normpath(os.path.dirname(log_paths["log"]))
        lines.append("")
        lines.append(f"The lists, in {folder}:")
        width = max(len(name) for name, _what in lists)
        lines.extend(f"  {name:<{width}}   {what}" for name, what in lists)
    lines.append("")
    if planned.errors:
        lines.append(f"Errors: {_num(len(planned.errors) + planned.errors_not_listed)} "
                     f"folders/files could not be read (NOT backed up) -> {log_paths['log']}")
    if dest_error:
        lines.append(f"Space: need {_gb(needed)}, destination not available ({dest_error})")
    else:
        freed_note = f" + {_gb(freed)} freed by this run" if freed else ""
        lines.append(f"Space: need {_gb(needed)}, free {_gb(free)}{freed_note}, "
                     f"margin {_gb(margin)} -> " + ("fits" if fits else "DOES NOT FIT"))
    lines.extend(space_block)
    return lines


_BESIDE_SHOWN = 10                  # Plan.beside: folders named on the screen


def _chosen_alone_text(planned, held, log, before):
    """(the sentence about pictures that look chosen while the backup holds no original of them
    (Plan.chosen_alone) or "", {shoot: how many}); writes their list. `held`: the keys of what the
    backup has. A shoot whose left-out originals are all in the backup (they came along whole)
    is none of them. In full only for what was not said the last time (`before`, _read_said)."""
    shoots, listed, no_raw = collections.Counter(), [], set()
    whys = {"names": "exported under a name that is no original's",
            "folder": "in a second folder, named like a photo that is left out",
            "merged": "made of several photos; the next one is left out"}
    for item in planned.chosen_alone:
        for picture, rels in item.picks:
            if all(rel is None or rel.casefold() in held or rel.casefold() + ".jxl" in held
                   for rel in rels):
                continue
            shoots[item.session] += 1
            listed.append((item.session, picture, whys[item.why]))
            if not item.raw:
                no_raw.add(item.session)
    if not shoots:
        return "", shoots
    path = log.csv("_chosen_alone.csv", ["shoot", "picture", "why"], listed)
    fresh = _not_said_yet(shoots, before)
    count = sum(shoots.values())
    text = (f"CHOSEN, WITHOUT THEIR ORIGINAL: {_num(count)} picture{'' if count == 1 else 's'} in "
            f"{_num(len(shoots))} shoot{'' if len(shoots) == 1 else 's'}")
    todo = (" To back their originals up, give the shoot a line of its own in the manifest with the mode 2, "
            "which takes every photo, or export under a name that begins with the photo's.")
    if not fresh:
        return f"{text}, the same as last time.{todo} The list: {path}", shoots
    worst = sorted(fresh, key=lambda name: -shoots[name])[:5]
    text += (" seem to have been chosen (exported under a new name, put in a second folder, or made of several "
             "photos), and this run finds no original of them to back up: "
             + "; ".join(f"{session} ({_num(shoots[session])})" for session in worst)
             + (f"; and {_num(len(fresh) - 5)} more shoots" if len(fresh) > 5 else "")
             + (f"; {_num(len(shoots) - len(fresh))} as last time" if len(fresh) < len(shoots) else "") + ".")
    if no_raw:
        text += (f" In {_num(len(no_raw))} of these shoots no RAW lies beside the exports: scans of film "
                 f"that got new names look the same.")
    return f"{text}{todo} The list: {path}", shoots


def _not_copied_lines(planned):
    """The "Not copied" block of the summary (what the plan left out)."""
    lines = []
    lines.append("")
    lines.append(_summary_header("Not copied"))
    lines.append(_summary_row("export files filtered (formats / excluded subfolders)",
                              planned.stats.export_filtered + planned.stats.export_excluded,
                              planned.stats.export_filtered_bytes
                              + planned.stats.export_excluded_bytes))
    lines.append(_summary_row("unselected originals", planned.stats.unselected_skipped,
                              planned.stats.unselected_skipped_bytes))
    if planned.stats.unknown_kinds:
        kinds = sorted(planned.stats.unknown_kinds.items(), key=lambda item: (-item[1], item[0]))
        lines.append("    of kinds this program does not know: "
                     + ", ".join(f"{_num(count)} {ext}" for ext, count in kinds[:10])
                     + (f", and {len(kinds) - 10} more kinds" if len(kinds) > 10 else ""))
    if planned.videos:
        kinds = collections.Counter(os.path.splitext(path)[1].casefold()
                                    for path, _rel, _size in planned.videos)
        count = len(planned.videos)
        lines.append(f"    videos in folders with an export, in no backup: {_num(count)} "
                     f"file{'' if count == 1 else 's'}, {_gb(sum(size for _path, _rel, size in planned.videos))} ("
                     + ", ".join(f"{_num(number)} {ext}" for ext, number in sorted(
                         kinds.items(), key=lambda item: (-item[1], item[0])))
                     + "); VIDEO NOT SELECTED in the log")
    lines.append(_summary_row("Capture One cache", None, planned.stats.c1_cache_skipped_bytes))
    if planned.cache_links:
        lines.append(f"    + {_num(len(planned.cache_links))} cache folders that are links to "
                     f"another place (not followed)")
    if planned.stats.add_filtered_skipped:
        lines.append(_summary_row("left out inside added folders (Originals filter)",
                                  planned.stats.add_filtered_skipped,
                                  planned.stats.add_filtered_skipped_bytes))
    if planned.stats.mode_excluded:
        lines.append(_summary_row("excluded by the mode (Exclude)", planned.stats.mode_excluded,
                                  planned.stats.mode_excluded_bytes))
    if planned.stats.jxlphoto_error_skipped:
        lines.append(_summary_row("JXL set aside by jxl-photo (_jxlphoto-error.jxl)",
                                  planned.stats.jxlphoto_error_skipped,
                                  planned.stats.jxlphoto_error_skipped_bytes,
                                  "never the photo's JXL: another format of it is copied"))
    if planned.stats.jxlphoto_error_copied:
        lines.append(f"    + {_num(planned.stats.jxlphoto_error_copied)} JXL set aside by "
                     f"jxl-photo copied, {_gb(planned.stats.jxlphoto_error_copied_bytes)}: "
                     f"nothing else of their photo is in the export folders")
    if planned.stats.leftout_tiffs:
        lines.append(f"    + {_num(planned.stats.leftout_tiffs)} TIFF, JPEG or PNG "
                     f"copied, {_gb(planned.stats.leftout_tiffs_bytes)}: kept with a JXL that "
                     f"leaves part of it out (JP-25) or does not stand for the whole photo (a small "
                     f"copy, a damaged file, marks that cannot be read)")
    if planned.stats.jxl_damaged:
        lines.append(f"    + {_num(planned.stats.jxl_damaged)} JXL that are empty or damaged "
                     f"(JXL DAMAGED in the log)")
    if planned.stats.derivatives_skipped:
        lines.append(_summary_row("jxl-photo derivatives (their master is copied)",
                                  planned.stats.derivatives_skipped,
                                  planned.stats.derivatives_skipped_bytes,
                                  "--derivatives copies them"))
    if planned.stats.manifest_skip_folders:
        lines.append(_summary_row("folders the manifest leaves out (Skip)",
                                  planned.stats.manifest_skip_files,
                                  planned.stats.manifest_skip_bytes,
                                  f"in {_num(planned.stats.manifest_skip_folders)} folders"))
    if planned.stats.only_filtered:
        lines.append(_summary_row("left out by a mode's Only filter", planned.stats.only_filtered,
                                  planned.stats.only_filtered_bytes))
    lines.append(_summary_row("inside sessions (subfolders the mode leaves out)",
                              planned.stats.inside_shoot_skipped,
                              planned.stats.inside_shoot_skipped_bytes))
    lines.extend(_inside_name_lines(planned.inside))
    not_copied = [folder for folder in planned.unexported_folders if not folder.copied]
    unexported_bytes = sum(folder.nbytes + folder.c1_nbytes + folder.nx_nbytes
                           for folder in not_copied)
    lines.append(_summary_row("folders without export", f"{_num(len(not_copied))} folders",
                              unexported_bytes))
    sessions = {session for session, _ in planned.unmatched}
    lines.append(_summary_row("exports without a matching original", len(planned.unmatched),
                              None, f"in {_num(len(sessions))} sessions"))
    if planned.beside:
        count = len(planned.beside)
        lines.append(_summary_row("folders beside the listed ones, in no line",
                                  f"{_num(count)} folder{'' if count == 1 else 's'}", None,
                                  "NOT backed up: add a line, or one with the mode skip"))
        for folder, files, note in planned.beside[:_BESIDE_SHOWN]:
            lines.append(f"    {folder}   "
                         + (f"{_num(files)} file{'' if files == 1 else 's'}" if files is not None else "")
                         + note)
        if count > _BESIDE_SHOWN:
            lines.append(f"    ... {_num(count - _BESIDE_SHOWN)} more (NOT IN THE MANIFEST in the log)")
    if planned.links:
        lines.append(_summary_row("links/junctions not followed", len(planned.links), None,
                                  "listed in the log"))
    if planned.skipped_folders:
        lines.append(_summary_row("folders skipped by name (system / --exclude-folders)",
                                  f"{_num(len(planned.skipped_folders))} folders", None,
                                  "listed in the log"))
    return lines


# ---- Pause and resume (v0.14.0-rc10) ------------------------------------------------------
# A normal real run that leaves work saves its plan in the backup right before the
# copy (_save_plan); --resume goes on with it without listing the sources again
# (_resume_load). The catalog and the destination say what is done: the plan only
# says what the run that made it meant to do, and every file is checked again.
_RESUME_TOOL = "photo-backup resume plan"      # the header's "tool": the proof a file is a plan of ours
_RESUME_FORMAT = 1
_RESUME_KEY_OPTIONS = ("source", "base", "export_formats", "exclude_export_subfolders",
                       "export_name_contains", "exclude_export_names", "unselected", "unexported",
                       "c1_cache", "derivatives", "exclude_folders", "tiff", "jpeg",
                       "update_changed", "changed", "allow_smaller", "allow_undated", "auto_update",
                       "no_convert", "retry_conversions",
                       "reconvert_older", "adopt_by_hash")
_RESUME_FREE_SETTINGS = frozenset({
    "SPACE_MARGIN_GB", "COPY_CHUNK_MB", "READ_AHEAD_MB", "SMALL_FILE_KB", "FLUSH_BATCH_FILES",
    "FLUSH_THREADS", "DEST_CHECK_AFTER_ERRORS", "VERSIONS_KEEP_DAYS", "ORIGINALS_KEEP_DAYS",
    "PROGRESS_EVERY_S", "PROGRESS_RECENT_S", "VERIFY_COPY", "VERIFY_MAX_GB", "VERIFY_PARALLEL",
    "VERIFY_COMMIT_S", "VERIFY_QUICK_USES_PLAN", "SUMMARY_FOLDER_LINES", "SUMMARY_INSIDE_NAMES",
    "JXLPHOTO", "JXLPHOTO_RESTORE_MIN_VERSION", "JXL_WORKERS", "JXL_TIFF_WORKERS", "DJXL",
    "ORPHANS_MAX_PERCENT", "ORPHANS_MAX_MIN", "CHECK_MAX_GB", "CHECK_DRY_RUN_GB", "CHANGED_ODD_MIN", "CHANGED_ODD_PERCENT",
    "CHANGED_ODD_MANY", "JXL_TIMEOUT_MIN", "JXLPHOTO_SERVE", "JXL_WORK_DIR", "JXL_WORK_FOLDER",
    "KEEP_TOOLS_IN_BACKUP", "KEEP_TOOLS_EXTRA", "LOG_DIR", "PLAN_CSV_UP_TO_DATE",
    "VERIFY_CSV_OK", "CONVERT_COMMIT_S", "RESUME_MAX_DAYS", "SAVE_RESUME_PLAN"})
_SETTING_NAME = re.compile(r"[A-Z][A-Z0-9_]*")
_SETTING_TYPES = (str, int, float, bool, type(None), tuple, list, dict, set, frozenset)
_RESUME_NOTHING = "NOTHING"     # _resume_mismatch: the plan was finished (not a mismatch)
_RESUME_ERROR_LINES = 100       # the plan's read errors kept as text in its header (all are counted)
_RESUME_ERROR_CHARS = 1000      # ... each cut at this length (the header stays far below 1 MB)


class _PlanRefused(Exception):
    """A --resume that cannot go on: the message says why (exit 2, nothing changed)."""


def _canonical_text(value):
    """One text for a value, the same in every process: JSON with sorted keys
    (a set sorted), else its repr."""
    def sets(item):
        if isinstance(item, (set, frozenset)):
            return sorted(item, key=repr)
        raise TypeError(f"not JSON: {type(item).__name__}")
    try:
        return json.dumps(value, sort_keys=True, default=sets)
    except (TypeError, ValueError):
        return repr(value)


def _plan_settings(module):
    """{name: canonical text} of every UPPER_CASE setting of `module` that can
    change what a run plans: everything but _RESUME_FREE_SETTINGS (deny by
    default -- a setting added later is compared until someone frees it)."""
    return {name: _canonical_text(value) for name, value in sorted(vars(module).items())
            if _SETTING_NAME.fullmatch(name) and name not in _RESUME_FREE_SETTINGS
            and isinstance(value, _SETTING_TYPES)}


def _plan_options(args):
    """{option: value} of the options that change what a run plans
    (_RESUME_KEY_OPTIONS): a resume must have the plan's."""
    options = {}
    for name in _RESUME_KEY_OPTIONS:
        if name == "source":
            options[name] = [os.path.abspath(source)
                             for source in (getattr(args, "source", None) or [])]
        elif name == "base":
            options[name] = (os.path.abspath(args.base) if getattr(args, "base", None)
                             else None)
        else:
            options[name] = getattr(args, name, None)
    return options


def _option_flag(name):
    """The command-line flag of an option of _RESUME_KEY_OPTIONS."""
    return {"source": "--source", "auto_update": "--no-auto-update",
            "adopt_by_hash": "--adopt-by-hash"}.get(name, "--" + name.replace("_", "-"))


def _resume_open(status):
    """Whether the plan leaves work for this file: saved with its PlannedFile
    (else only its rel)."""
    return (status.status != ST_UP_TO_DATE or bool(status.undoes) or bool(status.replaces)
            or bool(getattr(status, "from_original", None))
            or bool(getattr(status, "reconvert", False)))


def _resume_now():
    """Now, for the age of a saved plan (tests patch it; a naive value is
    local time)."""
    return datetime.now(timezone.utc)


def _as_utc(moment):
    """`moment` in UTC; a naive one is local time."""
    return moment.astimezone(timezone.utc)


def _plan_path(dest):
    return os.path.join(os.path.abspath(dest), CATALOG_FOLDER, RESUME_FILE)


def _plan_kind(plan_extra):
    """The script whose plan it is: selective_backup or manifest_backup."""
    return (plan_extra or {}).get("kind", "selective_backup")


def _read_plan_header(path):
    """The first line of a saved plan as a dict, or None for anything that is
    not one (a file of another program, damaged, unreadable)."""
    try:
        with open(_io(path), "rb") as raw:
            with gzip.GzipFile(fileobj=raw) as packed:
                return json.loads(packed.readline(1 << 20))
    except Exception:
        return None


def _save_plan(dest, catalog, statuses, planned, args, plan_extra, run_started, log):
    """Save this run's plan for --resume (CATALOG_FOLDER\\RESUME_FILE) and bind
    it to the catalog (meta resume_plan, resume_plan_sha256). Written as a
    temp file, fsynced, its SHA-256 read back, then put in place -- only over a
    file whose header says it is a plan of ours, never through a link. Returns
    the plan id, or None (a WARNING: the run goes on, a stop then needs a full
    run)."""
    open_statuses = [status for status in statuses if _resume_open(status)]
    if not open_statuses:
        log.log("RESUME PLAN not saved: this run leaves nothing to do")
        return None
    problem = _store_problem(dest, RESUME_FILE)
    if problem:
        log.out(f"WARNING the plan for --resume is not saved: {problem}")
        return None
    backup_id = read_backup_id(dest)
    if backup_id is None:
        log.out("WARNING the plan for --resume is not saved: the backup ID cannot be read")
        return None
    path = _plan_path(dest)
    if os.path.lexists(_io(path)):
        old = _read_plan_header(path)
        if not isinstance(old, dict) or old.get("tool") != _RESUME_TOOL:
            log.out(f"WARNING {path} is not a plan photo-backup saved: it is left as it is, and "
                    f"this run's plan is not saved (move that file away to have one)")
            return None
    started = time.monotonic()
    plan_id = f"{run_started:%y%m%d_%H%M%S}-{uuid.uuid4().hex[:8]}"
    open_bytes = sum(status.planned.size for status in open_statuses)
    header = {
        "tool": _RESUME_TOOL, "format": _RESUME_FORMAT, "plan_id": plan_id,
        "kind": _plan_kind(plan_extra), "version": __version__, "backup_id": backup_id,
        "dest": os.path.abspath(dest), "started": run_started.isoformat(timespec="seconds"),
        # the age of the plan is counted in UTC: a clock put back for the
        # winter does not make it "later than now" (N4 of the review)
        "started_utc": _as_utc(run_started).isoformat(timespec="seconds"),
        "saved": datetime.now().isoformat(timespec="seconds"), "log": log.path,
        "options": _plan_options(args), "settings": _plan_settings(sys.modules[__name__]),
        "extra": {key: value for key, value in (plan_extra or {}).items() if key != "kind"},
        "sources": [[source, base] for source, base in planned.sources],
        # what the plan could not read: a resume says it again and exits 1, as
        # the run that planned did (M1 of the review)
        "plan_errors": len(planned.errors),
        "errors": [str(error)[:_RESUME_ERROR_CHARS]
                   for error in planned.errors[:_RESUME_ERROR_LINES]],
        "files": len(statuses), "open": len(open_statuses), "open_bytes": open_bytes,
    }
    trailer = {"end": True, "files": len(statuses), "open": len(open_statuses)}
    tmp = path + TEMP_SUFFIX
    try:
        held = os.lstat(_io(tmp))
    except FileNotFoundError:
        held = None
    except OSError as exc:
        log.out(f"WARNING the plan for --resume is not saved: {tmp} cannot be asked ({exc})")
        return None
    if held is not None and (not stat_module.S_ISREG(held.st_mode)
                             or getattr(held, "st_file_attributes", 0) & _REPARSE_POINT):
        # a link, a junction or a folder at our temp name is not ours: never
        # deleted, and nothing is written through it (N1 of the review)
        log.out(f"WARNING the plan for --resume is not saved: {tmp} is not a temp file of "
                f"ours (a link, a junction or a folder); it is left as it is")
        return None
    made = False
    try:
        if held is not None:
            _delete_temp(tmp)       # a plain file: our temp of a run that stopped
        with open(_io(tmp), "xb") as raw:
            made = True
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as packed:
                def write(item):
                    packed.write((json.dumps(item, separators=(",", ":")) + "\n")
                                 .encode("ascii"))
                write(header)
                for status in statuses:
                    item = status.planned
                    if _resume_open(status):
                        write(["o", item.src, item.rel, item.size, item.mtime_ns,
                               item.category, item.convert])
                    else:
                        write(["c", item.rel])
                write(trailer)
            raw.flush()
            os.fsync(raw.fileno())
        sha256 = _sha256_file(tmp)
        size = os.path.getsize(_io(tmp))
        os.replace(_io(tmp), _io(path))
    except BaseException as exc:
        if made:                    # only the temp this run created
            _remove_temp(tmp)
        if isinstance(exc, OSError):
            log.out(f"WARNING the plan for --resume could not be saved ({exc}): a stop now "
                    f"needs a full run")
            return None
        raise
    try:
        with _ctrl_c_after():
            catalog.set_meta("resume_plan", plan_id)
            catalog.set_meta("resume_plan_sha256", sha256)
            catalog.commit()
    except sqlite3.Error as exc:
        log.out(f"WARNING the plan for --resume is saved but not recorded in the catalog "
                f"({exc}): --resume will refuse it")
        return None
    log.log(f"RESUME PLAN saved {path}: {_num(len(statuses))} files, "
            f"{_num(len(open_statuses))} left to do ({_gb(open_bytes)}), {size / 1e6:.1f} MB "
            f"in {time.monotonic() - started:.1f} s (plan {plan_id})")
    return plan_id


def _damaged(path, line, why):
    return _PlanRefused(f"The saved plan {path} is damaged (line {line}: {why}). Nothing was "
                        f"changed. Run the backup without --resume: it reads the sources again "
                        f"and saves a new plan.")


def _read_saved_plan(dest):
    """(header, open PlannedFiles, the rels of the closed ones, SHA-256 of the
    file, its path). Proves the file is a whole plan of ours: its header, every
    entry's shape and type, every rel safe and once, every src under the plan's
    sources, the trailer's counts. Raises _PlanRefused."""
    problem = _store_problem(dest, RESUME_FILE)
    if problem:
        raise _PlanRefused(f"--resume refused: {problem}. Nothing was changed.")
    path = _plan_path(dest)
    try:
        present = os.path.lexists(_io(path))
    except (OSError, ValueError):
        present = False
    if not present:
        raise _PlanRefused(f"No saved plan for this backup: {path} is not there. A real run "
                           f"without --resume saves one when it has something to copy or "
                           f"convert (since v0.14.0-rc10). Nothing was changed.")
    unreadable = ("The saved plan {path} cannot be read ({name}: {exc}). Nothing was changed. "
                  "Run the backup without --resume: it reads the sources again and saves a "
                  "new plan.")
    try:
        with open(_io(path), "rb") as handle:
            data = handle.read()
    except OSError as exc:
        raise _PlanRefused(unreadable.format(path=path, name=type(exc).__name__, exc=exc))
    sha256 = hashlib.sha256(data).hexdigest()
    profiles = TIFF_JXL_PROFILES if isinstance(TIFF_JXL_PROFILES, dict) else {}
    open_files, closed_rels, seen = [], [], set()
    header, trailer = None, None
    number = 0
    try:
        text = io.TextIOWrapper(gzip.GzipFile(fileobj=io.BytesIO(data)), encoding="ascii")
        for number, line in enumerate(text, 1):
            if trailer is not None:
                raise _damaged(path, number, "a line after the end")
            item = json.loads(line)
            if number == 1:
                header = item
                why = _plan_header_problem(header)
                if why:
                    raise _damaged(path, number, f"the header {why}")
                sources = [source for source, _base in header["sources"]]
                continue
            if isinstance(item, dict):
                if (item.get("end") is not True or type(item.get("files")) is not int
                        or type(item.get("open")) is not int):
                    raise _damaged(path, number, "an entry that is not one")
                trailer = item
                continue
            why = _plan_entry_problem(item, sources, profiles)
            if why:
                raise _damaged(path, number, why)
            rel = item[1] if item[0] == "c" else item[2]
            key = rel.casefold()
            if key in seen:
                raise _damaged(path, number, f"the path {rel!r} twice")
            seen.add(key)
            if item[0] == "c":
                closed_rels.append(rel)
            else:
                open_files.append(PlannedFile(item[1], item[2], item[3], item[4], item[5],
                                              item[6]))
    except _PlanRefused:
        raise
    except Exception as exc:
        # gzip, JSON, a value of the wrong type, a nesting too deep: any file
        # that is not a plan of ours is a refusal, never a traceback (S2)
        raise _PlanRefused(unreadable.format(path=path, name=type(exc).__name__, exc=exc))
    if header is None:
        raise _damaged(path, 1, "no header")
    if trailer is None:
        raise _damaged(path, number, "no end (the file was cut)")
    files = len(open_files) + len(closed_rels)
    if (trailer["files"] != files or trailer["open"] != len(open_files)
            or header["files"] != files or header["open"] != len(open_files)):
        raise _damaged(path, number, f"the counts ({trailer['files']} files, {trailer['open']} "
                                     f"open) are not the entries ({files}, {len(open_files)})")
    return header, open_files, closed_rels, sha256, path


def _plan_header_problem(header):
    """Why the first line of a saved plan is not its header, or None."""
    if not isinstance(header, dict):
        return "is not one"
    if header.get("tool") != _RESUME_TOOL:
        return "is not of photo-backup"
    if header.get("format") != _RESUME_FORMAT or type(header.get("format")) is not int:
        return f"has format {header.get('format')!r}, not {_RESUME_FORMAT}"
    for key in ("plan_id", "kind", "version", "backup_id", "started"):
        if not isinstance(header.get(key), str) or not header.get(key):
            return f"has no {key}"
    try:
        started = datetime.fromisoformat(header["started"])
        started_utc = datetime.fromisoformat(header["started_utc"])
    except (KeyError, TypeError, ValueError):
        return "has no time it started"
    if started.tzinfo is not None or started_utc.utcoffset() != timedelta(0):
        return "has no time it started"         # local time without a zone; UTC with its own
    for key in ("options", "settings", "extra"):
        if not isinstance(header.get(key), dict):
            return f"has no {key}"
    if header["options"].get("changed") not in (None, "replace", "always", "keep", _CHANGED_ODD):
        return "has an answer about changed photos that is none"
    words = header["options"].get("allow_undated")
    if words is not None and (not isinstance(words, list)
                              or not all(isinstance(word, str) for word in words)):
        return "has an answer about photos without a new date that is none"
    words = header["options"].get("allow_smaller")
    try:
        if words is not None and (not isinstance(words, list) or not all(
                isinstance(word, str) and _smaller_word(word) for word in words)):
            return "has an answer about smaller photos that is none"
    except ValueError:
        return "has an answer about smaller photos that is none"
    sources = header.get("sources")
    if (not isinstance(sources, list) or not sources
            or any(not isinstance(pair, list) or len(pair) != 2
                   or not all(isinstance(part, str) and part and "\0" not in part
                              for part in pair)
                   for pair in sources)):
        return "has no sources"
    for key in ("files", "open", "plan_errors"):
        if type(header.get(key)) is not int or header[key] < 0:
            return f"has no count of {key}"
    errors = header.get("errors")
    if (not isinstance(errors, list) or not all(isinstance(text, str) for text in errors)
            or len(errors) > header["plan_errors"] or len(errors) > _RESUME_ERROR_LINES
            or (header["plan_errors"] > 0) != bool(errors)):
        return "has no list of its read errors"
    return None


def _plan_entry_problem(item, sources, profiles):
    """Why a line of a saved plan is not an entry of it, or None."""
    if not isinstance(item, list) or not item:
        return "an entry that is not one"
    if item[0] == "c":
        if len(item) != 2 or not isinstance(item[1], str) or "\0" in item[1]:
            return "an entry that is not one"
        why = _unsafe_rel(item[1])
        return f"the path {item[1]!r} has {why}" if why else None
    if item[0] != "o" or len(item) != 7:
        return "an entry that is not one"
    _kind, src, rel, size, mtime_ns, category, convert = item
    # every value its type first: a list or a dict is no key of a dict (S2),
    # a NUL is no path Windows opens
    if (not isinstance(src, str) or not src or not isinstance(rel, str)
            or "\0" in src or "\0" in rel):
        return "an entry that is not one"
    if type(size) is not int or type(mtime_ns) is not int or size < 0:
        return "an entry that is not one"
    why = _unsafe_rel(rel)
    if why:
        return f"the path {rel!r} has {why}"
    if not isinstance(category, str) or category not in _CATEGORY_LABELS:
        return f"the category {category!r}"
    if convert is not None:
        if not isinstance(convert, str) or (convert != JPEG_CONVERT and convert not in profiles):
            return f"the conversion {convert!r}"
        if not rel.casefold().endswith(".jxl"):
            return f"a conversion whose path {rel!r} is no .jxl"
    if not any(_is_under(src, source) for source in sources):
        return f"the source file {src!r} is under none of the plan's sources"
    return None


def _catalog_resume_meta(dest):
    """The catalog's resume rows: {resume_plan, resume_plan_sha256,
    resume_done, resume_done_at} (None for a row it does not have). Read only."""
    keys = ("resume_plan", "resume_plan_sha256", "resume_done", "resume_done_at")
    try:
        catalog = _Catalog(dest, create=False, readonly=True)
    except FileNotFoundError:
        raise _PlanRefused(f"--resume refused: there is no backup catalog at {dest}. Nothing "
                           f"was changed.")
    except RuntimeError as exc:
        raise _PlanRefused(str(exc))
    try:
        return {key: catalog.meta(key) for key in keys}
    except sqlite3.Error as exc:
        raise _PlanRefused(f"cannot read catalog {catalog.path}: {exc}")
    finally:
        catalog.close()


def _resume_mismatch(header, sha256, meta, args, dest, plan_extra):
    """Why the saved plan is not this run's to go on with, or None, or
    _RESUME_NOTHING when it was finished. In this order: kind, backup ID, the
    catalog's binding, used, version, age, --adopt-by-hash, the manifest's
    identity, the options, the settings."""
    kind = _plan_kind(plan_extra)
    started = datetime.fromisoformat(header["started"])
    if header["kind"] != kind:
        return (f"the saved plan was made by {header['kind']}.py, not {kind}.py: resume it "
                f"with {header['kind']}.py --resume")
    found = read_backup_id(dest)
    if found != header["backup_id"]:
        return (f"the saved plan is of the backup {header['backup_id'][:8]}, and this "
                f"destination holds {found[:8] if found else 'no backup ID'}")
    if meta.get("resume_plan") != header["plan_id"] or meta.get("resume_plan_sha256") != sha256:
        return (f"the saved plan (of {started:%Y-%m-%d %H:%M}) is not the one this backup's "
                f"catalog recorded last: a later run saved another, or the file was changed "
                f"or copied here")
    if meta.get("resume_done") == header["plan_id"]:
        return _RESUME_NOTHING
    if header["version"] != __version__:
        return f"the saved plan was made by version {header['version']}; this is {__version__}"
    # in UTC: a clock put back an hour for the winter is no "later than now" (N4)
    age = _as_utc(_resume_now()) - datetime.fromisoformat(header["started_utc"])
    if age > timedelta(days=RESUME_MAX_DAYS):
        return (f"the saved plan is from {started:%Y-%m-%d %H:%M}, older than "
                f"RESUME_MAX_DAYS = {RESUME_MAX_DAYS} days")
    if age < -timedelta(minutes=5):
        return "the saved plan's time is later than now (the clock changed?)"
    if header["options"].get("adopt_by_hash"):
        return ("the plan was made with --adopt-by-hash: such a run is not resumed (its "
                "adoptions read both files in the run that plans)")
    saved_extra = header["extra"]
    now_extra = {key: value for key, value in (plan_extra or {}).items() if key != "kind"}
    reasons = []
    for key in sorted((set(saved_extra) | set(now_extra)) - {"kind", "manifest"}):
        saved, now = saved_extra.get(key), now_extra.get(key)
        if key == "manifest_settings":
            names = _changed_names(saved if isinstance(saved, dict) else {},
                                   now if isinstance(now, dict) else {})
            if names:
                reasons.append("settings of manifest_backup.py changed: " + names)
        elif _canonical_text(saved) != _canonical_text(now):
            if key == "manifest_sha256":
                reasons.append(f"the manifest changed since the plan "
                               f"({now_extra.get('manifest', saved_extra.get('manifest', ''))})")
            elif key == "modes_sha256":
                reasons.append("the modes table changed since the plan")
            else:
                reasons.append(f"{key} differs")
    if reasons:
        return "; ".join(reasons)
    current = _plan_options(args)
    differ = [f"{_option_flag(name)}: the plan {header['options'].get(name)!r}, now "
              f"{current[name]!r}" for name in _RESUME_KEY_OPTIONS
              if _canonical_text(header["options"].get(name)) != _canonical_text(current[name])]
    if differ:
        return "; ".join(differ)
    names = _changed_names(header["settings"], _plan_settings(sys.modules[__name__]))
    if names:
        return "settings of selective_backup.py changed: " + names
    return None


def _changed_names(saved, now):
    """The names whose text differs, is missing or is new, sorted: at most 8,
    then 'and N more'; '' when none."""
    names = sorted(name for name in set(saved) | set(now) if saved.get(name) != now.get(name))
    if len(names) > 8:
        return ", ".join(names[:8]) + f" and {len(names) - 8} more"
    return ", ".join(names)


@dataclass
class _Resume:
    header: dict
    path: str
    sha256: str
    plan: Plan
    all_keys: set
    left: list          # (PlannedFile, why): changed or gone since the plan
    started: datetime
    open_count: int
    open_bytes: int


def _resume_load(args, dest, plan_extra, log):
    """The saved plan this --resume goes on with, checked: the file
    (_read_saved_plan), the catalog's binding and everything that must be the
    plan's (_resume_mismatch), then each open file's source
    (_resume_source_check). Raises _PlanRefused (exit 2, nothing changed)."""
    if RESUME_MAX_DAYS == 0:
        raise _PlanRefused("--resume refused: RESUME_MAX_DAYS = 0 turns resuming off. Nothing "
                           "was changed.")
    began = time.monotonic()
    header, open_files, closed_rels, sha256, path = _read_saved_plan(dest)
    read_at = time.monotonic()
    meta = _catalog_resume_meta(dest)
    catalog_at = time.monotonic()
    started = datetime.fromisoformat(header["started"])
    if args.changed is None:            # the answer that was given to the run that planned
        args.changed = header["options"].get("changed")
    if not getattr(args, "allow_smaller", None):
        args.allow_smaller = header["options"].get("allow_smaller")
    if not getattr(args, "allow_undated", None):
        args.allow_undated = header["options"].get("allow_undated")
    why = _resume_mismatch(header, sha256, meta, args, dest, plan_extra)
    if why == _RESUME_NOTHING:
        raise _PlanRefused(f"Nothing to resume: the plan of {started:%Y-%m-%d %H:%M} was "
                           f"finished ({meta.get('resume_done_at') or 'by a later run'}). "
                           f"Nothing was changed. A run without --resume looks for new and "
                           f"changed files.")
    if why:
        raise _PlanRefused(f"--resume refused: {why}. Nothing was changed. Run the backup "
                           f"without --resume: it reads the sources again and saves a new plan.")
    saved_dest = header.get("dest")
    if (isinstance(saved_dest, str)
            and os.path.normcase(saved_dest) != os.path.normcase(os.path.abspath(dest))):
        log.log(f"RESUME the plan was saved for {saved_dest}; the backup is now at {dest} "
                f"(the same backup ID)")
    checking = time.monotonic()
    kept, left = _resume_source_check(open_files, log,
                                      [source for source, _base in header["sources"]])
    sources_at = time.monotonic()
    all_keys = ({item.rel.casefold() for item in open_files}
                | {rel.casefold() for rel in closed_rels})
    # what the run that planned could not read is still not backed up: said
    # again, counted in the summary, exit 1 as that run (M1 of the review)
    errors = list(header["errors"])
    if errors:
        more = header["plan_errors"] - len(errors)
        log.log(f"RESUME the run that saved this plan could not read "
                f"{_num(header['plan_errors'])} folders/files: they are NOT backed up until "
                f"a full run reads them (its log: {header.get('log')})"
                + (f"; the first {_num(len(errors))} below, and {_num(more)} more in its log"
                   if more else ""))
    plan = Plan(files=kept, stats=Stats(), unexported_folders=[], unmatched=[], errors=errors,
                warnings=[], sources=[tuple(pair) for pair in header["sources"]],
                errors_not_listed=header["plan_errors"] - len(errors))
    log.log(f"RESUME the plan {header['plan_id']} of {header['started']} ({path}): "
            f"{_num(header['files'])} files, {_num(header['open'])} left to do; read in "
            f"{read_at - began:.1f} s, catalog {catalog_at - read_at:.1f} s, sources "
            f"{sources_at - checking:.1f} s ({_num(len(left))} left for the next full run)")
    return _Resume(header=header, path=path, sha256=sha256, plan=plan, all_keys=all_keys,
                   left=left, started=started, open_count=len(open_files),
                   open_bytes=sum(item.size for item in open_files))


def _resume_source_check(files, log, sources=None):
    """(kept, left): each open file of a saved plan whose source still has the
    plan's size and date -- from one listing of its folder (the planner's own
    evidence), `os.lstat` on a miss -- and the others, with why (changed, gone,
    unreadable, a link now, its folder gone or behind a link now): left for the
    next full run. `sources`: the plan's source folders; a folder between one
    and the file that is a link or a junction now is not read through (the
    planner never follows one; N5 of the review). Never opens a source file,
    never writes."""
    kept, left = [], []
    by_folder = collections.defaultdict(list)
    for planned in files:
        by_folder[os.path.dirname(planned.src)].append(planned)
    links = {}                          # folded folder -> "absent" | "link" | "folder"
    for folder, these in by_folder.items():
        link = _source_folder_link(folder, sources or [], links)
        listed = None if link else _list_dest_folder(folder)
        for planned in these:
            why = None
            if link:
                why = f"behind a link or junction now ({link})"
            elif listed is None:
                why = "its folder is gone from the source"
            else:
                hit = listed.get(os.path.basename(planned.src))
                if hit is None:
                    try:
                        stat = os.lstat(_io(planned.src))
                    except FileNotFoundError:
                        why = "gone from the source"
                    except OSError as exc:
                        why = f"cannot be read ({exc.strerror or exc})"
                    else:
                        if (getattr(stat, "st_file_attributes", 0) & _REPARSE_POINT
                                or stat_module.S_ISLNK(stat.st_mode)):
                            why = "a link or junction now"
                        elif not stat_module.S_ISREG(stat.st_mode):
                            why = "not a file now"
                        else:
                            hit = (stat.st_size, stat.st_mtime_ns)
                if why is None and hit != (planned.size, planned.mtime_ns):
                    why = "changed since the plan"
            if why is None:
                kept.append(planned)
            else:
                left.append((planned, why))
                log.log(f"RESUME LEFT {planned.rel}: {why}")
    return kept, left


def _source_folder_link(folder, sources, cache):
    """The folder between the deepest of `sources` that holds `folder` and
    `folder` itself (both included below the source) that is a link, a junction
    or another reparse point now, or None. The source as typed is followed, as
    the planner does. One lstat per folder (`cache`)."""
    roots = [root for root in sources if _is_under(folder, root)]
    if not roots:
        return None
    root = os.path.abspath(max(roots, key=lambda root: len(os.path.abspath(root))))
    rel = os.path.relpath(os.path.abspath(folder), root)
    if rel == os.curdir:
        return None
    return _dest_link(root, rel, cache)


def _resume_bound(catalog, resume):
    """Why the catalog (open to write) no longer binds the plan this resume
    checked -- another run in between --, or None."""
    plan_id = resume.header["plan_id"]
    if (catalog.meta("resume_plan") != plan_id
            or catalog.meta("resume_plan_sha256") != resume.sha256
            or catalog.meta("resume_done") == plan_id):
        return "the backup's catalog changed since the plan was checked (another run of this backup?)"
    return None


def _mark_plan_done(catalog, log, plan_id=None):
    """A run that finished its copy: the plan it saved or resumed (`plan_id`)
    is used (a --resume of it says there is nothing to resume). True when this
    run marked it. Only that plan, and only while the catalog still records it:
    a run of another scope, or one that saved no plan, knows nothing of what
    another run's plan left (S1 of the review: it said "finished" of a plan
    whose TIFF were never made). A plan left pending costs a resume that finds
    little to do; every file is proven again there."""
    pending = catalog.meta("resume_plan")
    if plan_id and pending == plan_id and catalog.meta("resume_done") != pending:
        with _ctrl_c_after():
            catalog.set_meta("resume_done", pending)
            catalog.set_meta("resume_done_at", datetime.now().isoformat(timespec="seconds"))
            catalog.commit()
        log.log(f"RESUME PLAN {pending} done: a --resume of it says there is nothing to resume")
        return True
    return False


def _resume_summary(resume):
    """(head, block) of the summary of a resume: the line instead of the
    sessions' and the block instead of "Not copied"."""
    head = (f"Resume:       the plan of {resume.started:%Y-%m-%d %H:%M} "
            f"({_num(resume.open_count)} files it left to do); the sources were not listed again")
    block = ["", _summary_header("From the saved plan"),
             _summary_row("left to do when it was saved", resume.open_count, resume.open_bytes),
             _summary_row("left for the next full run: changed or gone since", len(resume.left),
                          sum(planned.size for planned, _why in resume.left),
                          "RESUME LEFT in the log" if resume.left else "")]
    if resume.header["plan_errors"]:
        block.append(_summary_row("read errors when it was planned (NOT backed up)",
                                  resume.header["plan_errors"], None, "see Errors below"))
    block += ["  A full run (without --resume) is still needed for new files, orphans, moves",
              "  and what is set aside past its days."]
    return head, block


def _resume_hint(kind):
    return ("To go on later without reading the sources again: the same command with --resume"
            + (" (menu: [7] Manifest -> [4] Continue the last backup)"
               if kind == "manifest_backup" else "") + ".")


def _run_backup(args, log, stamp, plan_fn=None, mirror=None, plan_extra=None):
    """Plan, summarise, check the space, ask, then copy. `mirror` (a
    mirror_backup.MirrorJob) makes it a mirror: the job reviews what would
    leave the backup, prints its own block after the summary, may free space
    after a typed confirmation, confirms, removes before the copy and decides
    the old copy of each changed file. None = a normal backup, unchanged.

    `args.resume` (rc10): the plan the last real run saved (`_resume_load`)
    instead of `plan_fn`; what needs a fresh listing or deletes is not done
    (see the resume section). A normal real run saves its plan before the copy
    (`_save_plan`); a run that finishes its copy marks the plan it saved or
    resumed used (`_mark_plan_done`; never another run's, never the mirror).
    `plan_extra`: what the caller adds to the plan's
    identity (manifest_backup: its kind, the manifest's and modes' SHA-256, its
    settings)."""
    _STOPPING.clear()                   # a run starts with no Ctrl+C pressed
    dest = os.path.abspath(args.dest)
    run_started = datetime.now()
    timing_started = time.monotonic()
    resuming = bool(getattr(args, "resume", False))
    # --changed ask: a person is there although --yes was given (the menu, which asked
    # "copy now?" itself). The answer itself is not known yet
    asked_to_ask = getattr(args, "changed", None) == "ask"
    if asked_to_ask or not hasattr(args, "changed"):
        args.changed = None
    kind = _plan_kind(plan_extra)
    if resuming and mirror is not None:
        message = ("--resume: the mirror never resumes (it removes files only after a review "
                   "of a fresh listing). Nothing was changed.")
        print(message, file=sys.stderr)
        log.log(f"ERROR {message}")
        return 2
    if args.expect_backup_id:
        found = read_backup_id(dest)
        if found != args.expect_backup_id:
            print(f"Destination {dest} is not the expected backup "
                  f"(expected {args.expect_backup_id}, found {found or 'no backup here'})",
                  file=sys.stderr)
            log.log("ERROR expected backup ID does not match")
            return 2
    resume = None
    if resuming:
        try:
            resume = _resume_load(args, dest, plan_extra, log)
        except _PlanRefused as exc:
            print(str(exc), file=sys.stderr)
            log.log(f"ERROR {exc}")
            return 2
        planned = resume.plan
    else:
        planned = (plan_fn or plan)(args)
    planned_at = time.monotonic()
    for error in planned.errors:
        log.log(error)
    for warning in planned.warnings:
        log.log(warning)
    for link in planned.links:
        log.log(f"LINK not followed {link}")
    for link in planned.cache_links:
        log.log(f"CACHE LINK not followed {link}")
    for folder in planned.skipped_folders:
        log.log(f"SKIPPED FOLDER {folder}")
    reserved = _reserved_rel_error(planned)
    if reserved:
        print(reserved, file=sys.stderr)
        log.log(f"ERROR {reserved}")
        return 2
    rows = []
    converted = {}
    not_converted = {}
    originals = []
    notes = {}
    came = {}
    said = {"chosen": {}, "stays": {}, "blind": {}}
    candidates = {}
    try:
        read_only_catalog = _Catalog(dest, create=False, readonly=True)
    except FileNotFoundError:           # no backup here yet
        read_only_catalog = None
    except RuntimeError as exc:
        # A catalog that is there and cannot be read -- damaged, or not ours --
        # stops the dry-run too: the copy would stop on it after the question.
        print(str(exc), file=sys.stderr)
        log.log(f"ERROR {exc}")
        return 2
    catalog_note, silent_before = "", False
    if read_only_catalog is not None:
        catalog_note = read_only_catalog.writers_line()
        wrote = _version_key(read_only_catalog.writers["updated_by"])
        silent_before = wrote is None or wrote[:3] < (0, 14, 1)
        if catalog_note:
            log.log(f"catalog: {catalog_note}")
        try:
            rows = read_only_catalog.all_rows()
            converted = read_only_catalog.converted_rows()
            not_converted = read_only_catalog.not_converted_rows()
            originals = read_only_catalog.originals_rows()
            notes = read_only_catalog.source_notes()
            came = read_only_catalog.came_notes()
            said = {what: _read_said(read_only_catalog, what, args) for what in ("chosen", "stays", "blind")}
        except sqlite3.Error as exc:
            message = f"cannot read catalog {read_only_catalog.path}: {exc}"
            print(message, file=sys.stderr)
            log.log(f"ERROR {message}")
            return 2
        finally:
            read_only_catalog.close()
    catalog_at = time.monotonic()
    # the state of every planned file (a TIFF kept as JXL: from its group, which
    # only the catalog knows -- so the catalog is read first)
    listings = {} if mirror is not None else None
    groups = _converted_groups(converted)
    rows_by_key = {row.key: row for row in rows}
    for row in rows:
        row.came = came.get(converted[row.key].source_key if row.key in converted else row.key)
    gone_lines = list(getattr(args, "gone_lines", None) or ())
    gone_prefixes = _gone_prefixes(args)
    statuses = _file_statuses(planned.files, dest, listings, groups, rows_by_key)
    statuses, waiting_names = _wait_for_the_manifest(statuses, rows, gone_prefixes, dest, converted)
    # a JXL that is not the one its row recorded is known before any step below
    # trusts UP_TO_DATE (rc14)
    statuses = _settle_groups(statuses, groups, rows_by_key, dest, log,
                              getattr(args, "check_gb", CHECK_MAX_GB), args.dry_run,
                              asks=mirror is None)      # the mirror always replaces
    # the source's files with the recorded size: the change time says which of them to read
    # (v0.14.1), before anything below trusts UP_TO_DATE or asks about them
    times = _source_times(planned.files)
    statuses, quiet = _quiet_edits(statuses, groups, rows_by_key, notes, times, dest, log, args,
                                   always_replaces=mirror is not None)
    if mirror is not None and args.yes:     # nobody there: no old copy leaves for such a one
        statuses = [_replace_fields(status, held="changed without a new date: it waits for a person")
                    if status.quiet and not _auto_updated(status, args) else status
                    for status in statuses]
    # the manifest is the state: a plain copy planned for a file whose JXL group
    # is in the catalog takes that group away once it is in place (261126)
    statuses = _undo_groups(statuses, groups, rows_by_key, log,
                            planned_keys=resume.all_keys if resume is not None else None)
    if mirror is None and resume is None:
        # rc9: such a plain TIFF copy comes back from originals\ by a rename when
        # the TIFF kept there is the source as it is now (the mirror copies)
        statuses = _put_back_planned(statuses, groups, originals, dest, log)
    if getattr(args, "no_convert", False):
        statuses = _without_conversion(statuses, dest)
    can_convert = False
    if not getattr(args, "no_convert", False) and any(s.planned.convert for s in statuses):
        jxlphoto = getattr(args, "jxlphoto", None) or JXLPHOTO
        problem = (_jxlphoto_problem(jxlphoto) if jxlphoto
                   else "no jxl-photo is named (JXLPHOTO, --jxlphoto)")
        tool = _jxlphoto_version(jxlphoto) if jxlphoto and problem is None else None
        can_convert = tool is not None
        if getattr(args, "reconvert_older", False):
            if tool is None:
                message = (f"--reconvert-older: jxl-photo cannot be used ({problem}); "
                           f"nothing was changed")
                print(message, file=sys.stderr)
                log.log(f"ERROR {message}")
                return 2
            statuses = _reconvert_older(statuses, groups, tool, rows_by_key, log)
            again = [status for status in statuses if status.reconvert]
            if again:
                found = sorted({str(groups[status.planned.rel[:-len(".jxl")].casefold()][0].tool)
                                for status in again})
                log.log(f"RECONVERT {len(again)} TIFF made by an older jxl-photo than {tool} "
                        f"(versions found: {', '.join(found)})")
        statuses = _not_converted_again(statuses, dest, not_converted, tool,
                                        getattr(args, "retry_conversions", False))
        for status in statuses:
            if status.given_up:
                rel = status.planned.rel[:-len(".jxl")]
                row = not_converted[rel.casefold()]
                if status.kept_as_tiff:
                    log.log(f"KEPT AS TIFF AGAIN {rel}: {row.reason[len(_KEPT_AS_TIFF_REASON):]}"
                            f" ({row.tool}, JP-25); not converted again")
                    continue
                if status.left_out_by_jxlphoto:
                    log.log(f"LEFT OUT BY JXL-PHOTO AGAIN {rel}: "
                            f"{row.reason[len(_LEFT_OUT_REASON):]} ({row.tool}, JP-26); not "
                            f"asked again")
                    continue
                log.log(f"NOT CONVERTED AGAIN {rel}: jxl-photo could not convert it in "
                        f"{row.failures} runs in a row ({row.tool}); last: {row.reason}")
    # a JP-25 decision a stopped run left half done is finished, never undone (fix pass, B3)
    statuses = _finish_kept_as_tiff(statuses, groups, rows_by_key, not_converted, dest,
                                    can_convert, log)
    adopt_report = {}
    if getattr(args, "adopt_by_hash", False):
        statuses = _adopt_by_hash(statuses, set(rows_by_key), dest, log, adopt_report)
    # the photos that changed on the source (v0.14.1): a person answers before the summary,
    # so that the summary and "Proceed?" show the real plan. The mirror always replaces, and
    # asks in its own box; a resume has its plan's answer
    changed, real_run_asks = _Changed([], 0), False
    if mirror is None:
        statuses = _mark_changed(statuses, groups, rows_by_key, args)
        changed = _changed_facts(statuses, args)
        changed.odd = changed.odd and resume is None
        changed.silent = silent_before and resume is None
        small_ones = _small_ones(statuses, changed)
        args.small_ok = _small_ok(getattr(args, "allow_smaller", None), small_ones)
        args.undated_ok = _undated_ok(getattr(args, "allow_undated", None))
        if changed.photos:
            _write_changed_csv(changed, args, log)
        person = (not args.yes or asked_to_ask) and not args.dry_run and resume is None
        odd = changed.odd and not getattr(args, "allow_mass_change", False)
        answer = None
        if odd and args.changed == "keep":
            args.changed = _CHANGED_ODD     # still kept, and said aloud, exit 1: a stored
                                            # `never` must not cover a library that was rewritten
        elif (odd or changed.photos and args.changed is None) and not (
                args.update_changed and not odd):
            if person:
                answer = _ask_changed(changed, args, log)
                if answer is None:
                    return 2
            else:
                real_run_asks = args.dry_run
                args.changed = _CHANGED_ODD if odd else args.changed
        elif person and args.changed != "keep" and _undecided(_guarded(changed, args).photos, args):
            # `always`, --changed replace and --update-changed cover the others
            answer = _ask_changed(_guarded(changed, args), args, log, only_guarded=True)
            if answer is None:
                return 2
            answer = (args.changed,) + answer[1:]
        if answer is not None:
            args.changed = answer[0]
            args.allow_smaller = list(getattr(args, "allow_smaller", None) or ()) + answer[1] or None
            args.allow_undated = list(getattr(args, "allow_undated", None) or ()) + answer[2]
            args.small_ok = _small_ok(args.allow_smaller, small_ones)
            args.undated_ok = _undated_ok(args.allow_undated)
        if changed.photos:              # with what happens to each of them now
            _write_changed_csv(changed, args, log)
    status_at = time.monotonic()
    to_copy = [status for status in statuses if _will_copy(status, args)]
    needed =sum(status.planned.size for status in to_copy)
    dest_error = None
    try:
        free = shutil.disk_usage(_io(_existing_ancestor(dest))).free
    except OSError as exc:      # drive not connected / not mounted
        free = 0
        dest_error = exc.strerror or str(exc)
    margin = int(float(args.space_margin_gb) * 1e9)
    # nothing to copy always fits: a full disk must not stop the removals of a
    # mirror (finding 9 of the rc1 review), nor a run with nothing new
    fits = dest_error is None and (needed == 0 or needed <= free - margin)
    log_paths = {
        "log": log.path,
        "plan": log.prefix + "_plan.csv",
        "unexported": log.prefix + "_unexported.csv",
        "unmatched": log.prefix + "_unmatched.csv",
        "orphans_csv": log.prefix + "_orphans.csv",
        "by_folder_csv": log.prefix + "_by_folder.csv",
        "inside": log.prefix + "_inside.csv",
    }
    link = _first_dest_link(dest, [item.rel for item in planned.files] + [row.rel for row in rows])
    if link is not None:
        message = (f"The backup holds a link or junction: {link} (it leads to {_real(link)}). "
                   f"The backup never writes, moves or deletes through one -- it could lead into "
                   f"a source. Take it out of the backup, then run again.")
        print(message, file=sys.stderr)
        log.log(f"ERROR {message}")
        if mirror is not None:
            mirror._stop(f"the backup holds a link or junction: {link}",
                         "take that link or junction out of the backup (the backup never "
                         "writes one), then run the mirror again")
        return 2
    links_at = time.monotonic()
    # what the backup holds set aside, for how long (261126, keep-days): the
    # stores this run owns (it deletes in them by age, or when space is short)
    # and the others it only shows -- the same disk
    listing_started = time.monotonic()
    own_stores = mirror.stores() if mirror is not None else _backup_stores(args)
    other_stores = _backup_stores(None) if mirror is not None else _mirror_stores()
    scans = _scan_stores(dest, own_stores, other_stores) if dest_error is None else []
    log.log(f"SET ASIDE: the folders listed in {time.monotonic() - listing_started:.1f} s "
            f"({_num(sum(run.files for scan in scans for run in scan.runs))} files)")
    owned_scans = [scan for scan in scans if scan.owned]
    # a resume never deletes what is set aside: nothing expires in it (rc10)
    expired = ([] if resume is not None
               else [(scan, run) for scan in owned_scans for run in _expired_runs(scan)])
    at_once = {}
    left_zero, kept_zero = [], 0        # 0 days and nobody there: left, files (_leave_deletes)
    zero_runs = []              # (scan, run) already kept in a store of 0 days: typed (SF1)
    if mirror is None:
        # a put-back whose kept file expires in this run is deleted before the
        # copy: it is a copy from the source, and its bytes are needed (S2)
        statuses, cleared = _clear_put_backs(statuses, dest, [run for _scan, run in expired], log,
                                             "past its days")
        if cleared:
            to_copy = [status for status in statuses if _will_copy(status, args)]
            needed = sum(status.planned.size for status in to_copy)
        counts = _set_aside_counts(statuses, args, dest if any(
            scan.store.kind == "versions" and scan.store.days == 0 for scan in owned_scans)
            else None)
        # a resume: what leaves goes to its store even with 0 days (the next full
        # run deletes it after the typed number), and nothing kept there is deleted
        at_once = ({} if resume is not None else
                   {scan.store.kind: counts[scan.store.kind] for scan in owned_scans
                    if scan.store.days == 0 and counts.get(scan.store.kind)})
        zero_runs = ([] if resume is not None else
                     [(scan, run) for scan in owned_scans
                      for run in _zero_day_runs(scan, [run for scan_, run in expired
                                                       if scan_ is scan])])
        if args.yes and (at_once or zero_runs):
            statuses, left_zero = _leave_deletes(statuses, args, set(at_once), log)
            kept_zero = sum(run.files for _scan, run in zero_runs)
            gone_later = {id(run) for _scan, run in zero_runs}
            expired = [(scan, run) for scan, run in expired if id(run) not in gone_later]
            at_once, zero_runs = {}, []
            to_copy = [status for status in statuses if _will_copy(status, args)]
            needed = sum(status.planned.size for status in to_copy)
        # a normal backup frees what expires in this run before it copies
        freed_by_age = sum(run.nbytes for _scan, run in expired)
        fits = dest_error is None and (needed == 0 or needed <= free + freed_by_age - margin)
    if rows and args.detect_moves and resume is None:
        candidates = _find_move_candidates(
            statuses, [row for row in rows if not _key_under_prefixes(row.key, gone_prefixes)],
            dest, planned.sources)
    prefixes = _source_prefixes(planned)
    tentative_used = set()
    for _status, matches in candidates.values():
        tentative_used.update(row.key for row in matches)
    # The orphans are looked for twice (for the summary, and again after the
    # moves). Without --move-orphans the second list only rewrites the CSV: it
    # reuses the answers of the first, one question per orphan instead of two.
    # With --move-orphans every source is asked again, right before the copy.
    orphan_states = {}
    renamed, asked_places = {}, set()
    proof = _Proof() if mirror is not None or args.move_orphans else None
    tentative_orphans = (_find_orphans(rows, statuses, prefixes, tentative_used, planned.sources,
                                       orphan_states, gone=gone_prefixes)
                         if rows and resume is None else [])
    renamed = _renamed_places([row for reason, row in tentative_orphans
                               if reason == "source_missing"], converted, planned, rows, statuses, args,
                              log if proof is not None else None, asked_places, proof)
    tentative_orphans = [(_orphan_reason(reason, row, renamed, proof), row) for reason, row in tentative_orphans]
    extra_lines = []
    lists = [(os.path.basename(log_paths["plan"]), "every planned file and what happens to it")]
    gone_again = [status for status in statuses if status.status == ST_NEW
                  and not status.planned.convert and not status.from_original
                  and status.planned.rel.casefold() in rows_by_key]
    if gone_again:
        extra_lines.append(_summary_row(
            "recorded before, gone from the backup: copied again", len(gone_again),
            sum(status.planned.size for status in gone_again), "included in the new ones"))
    for count, nbytes, label, note in (
            (len(quiet.waiting), sum(item.size for item, _now in quiet.waiting),
             "touched on the source, the same size and date, not read yet",
             "an edit that keeps the date would be among them; "
             + ("a real run reads more" if args.dry_run else "the next runs read them")),
            (quiet.failed, None, "touched on the source, and cannot be read", "NOT READ in the log"),
            (quiet.noted, None, "their change time noted, not read",
             "nothing wrote to them since their backup"),
            (len(quiet.stale), sum(item.size for item in quiet.stale),
             "like the source, their record of another date, not read yet",
             "a real run reads more" if args.dry_run
             else "the next runs read them; a restore can refuse them until then"),
            (len(quiet.beside), sum(item.size for item in quiet.beside),
             "kept twice, as JXL and as it is: two versions",
             "the source was not read; if this line stays, give the photo a new date"),
            (quiet.no_hash, None, "recorded without a SHA-256",
             "an edit that keeps size and date is not seen; --verify full fills it"),
            (0 if times else quiet.no_time, None, "from a disk without change times",
             "an edit that keeps size and date is not seen; --verify full sees it")):
        if count:
            extra_lines.append(_summary_row(label, count, nbytes, note))
    touched = _touched_sentence(quiet, len(statuses), getattr(args, "check_gb", CHECK_MAX_GB))
    if touched:
        extra_lines += [f"    {line}" for line in _wrap_text(touched, 92)]
    if left_zero:
        extra_lines.append(_summary_row("0 days: left, their old copy would be deleted", len(left_zero),
                                        None, "a person types the number (LEFT (0 DAYS) in the log)"))
    possible = [status for status, _matches in candidates.values()]
    if possible:
        extra_lines.append(_summary_row(
            "possible moves (each checked by its hash first)", len(possible),
            sum(status.planned.size for status in possible),
            "same name and size as a backup file whose source is gone"))
    converts = [status for status in statuses if status.planned.convert]
    for kind, label, matches in (
            ("TIFF", None, lambda status: status.planned.convert != JPEG_CONVERT),
            ("JPEG", "lossless: the same bytes back", lambda status:
             status.planned.convert == JPEG_CONVERT)):
        these = [status for status in converts if matches(status)]
        if not these:
            continue
        settings = label or "; ".join(_profile_settings(name)
                                      for name in sorted({status.planned.convert
                                                          for status in these}))
        to_make = [status for status in these if _will_copy(status, args)]
        same = [status for status in these
                if status.status == ST_UP_TO_DATE and not status.given_up]
        given = [status for status in these if status.given_up and not status.kept_as_tiff
                 and not status.left_out_by_jxlphoto]
        kept_tiff = [status for status in these if status.kept_as_tiff]
        left_out = [status for status in these if status.left_out_by_jxlphoto]
        if getattr(args, "no_convert", False):
            extra_lines.append(_summary_row(f"{kind}: copied as they are (conversion off)",
                                            len(to_make),
                                            sum(status.planned.size for status in to_make),
                                            "--no-convert: no JXL made"))
            extra_lines.append(_summary_row(f"{kind}: already in the backup (JXL or not)",
                                            len(same)))
            continue
        extra_lines.append(_summary_row(f"{kind} kept as JXL: to convert", len(to_make),
                                        sum(status.planned.size for status in to_make),
                                        settings))
        extra_lines.append(_summary_row(f"{kind} kept as JXL: already in the backup", len(same)))
        again = [status for status in these if status.reconvert]
        if again:
            extra_lines.append(_summary_row(
                f"{kind} kept as JXL: made again (--reconvert-older)", len(again),
                sum(status.planned.size for status in again),
                "made by an older jxl-photo; included above"))
        if given:
            extra_lines.append(_summary_row(
                f"{kind}: not converted again", len(given),
                sum(status.planned.size for status in given),
                f"jxl-photo could not in {CONVERT_GIVE_UP_AFTER} runs; --retry-conversions "
                f"(menu: [4] Settings) tries again"))
        if kept_tiff:
            extra_lines.append(_summary_row(
                f"{kind}: kept as they are (JP-25)", len(kept_tiff),
                sum(status.planned.size for status in kept_tiff),
                "their JXL would leave part of them out; tried again when the file, "
                "jxl-photo or the profile changes"))
        if left_out:
            extra_lines.append(_summary_row(
                f"{kind}: left out by jxl-photo (JP-26)", len(left_out),
                sum(status.planned.size for status in left_out),
                "originals it copied beside a JXL, kept as they are; asked again when the "
                "file, jxl-photo or the profile changes"))
    # the copies that do leave in this run: of a JXL already there, or of a file
    # this run converts -- a changed one waits for --update-changed (rc6 review, S3)
    retire = [status for status in converts if status.replaces
              and (status.status == ST_UP_TO_DATE or _will_copy(status, args))]
    retire_tiff = [status for status in retire if status.planned.convert != JPEG_CONVERT]
    retire_jpeg = [status for status in retire if status.planned.convert == JPEG_CONVERT]
    versions_where = ("the mirror's trash" if mirror is not None
                      else "deleted at once" if "versions" in at_once else "versions\\")
    if retire_tiff:
        where = ("the mirror's trash" if mirror is not None
                 else "deleted at once" if "originals" in at_once
                 else f"{ORIGINALS_FOLDER}\\")
        extra_lines.append(_summary_row(f"copies their JXL replaces (to {where})",
                                        len(retire_tiff)))
    if retire_jpeg:
        extra_lines.append(_summary_row(
            "JPEG copies their JXL replaces", len(retire_jpeg), None,
            f"deleted when their JXL gives the same bytes back (else to {versions_where})"))
    # rc9: their plain TIFF copy comes back from originals\ by a rename
    put_back = [status for status in statuses if getattr(status, "from_original", None)]
    if put_back:
        extra_lines.append(_summary_row(
            f"TIFF put back from {ORIGINALS_FOLDER}\\ (renamed, not copied)", len(put_back),
            sum(status.planned.size for status in put_back), "the source's very bytes"))
    # the JXL groups the manifest no longer wants, whose plain copy will be there
    undoing = [status for status in statuses if status.undoes and not status.undo_older
               and _plain_copy_coming(status, args)]
    if undoing:
        extra_lines.append(_summary_row(
            f"JXL replaced by their plain copy (to {versions_where})",
            sum(len(status.undoes) for status in undoing),
            sum(rows_by_key[key].size for status in undoing for key in
                (rel.casefold() for rel in status.undoes) if key in rows_by_key)))
    # ... and those of an older version of the file: old copies (SF1)
    all_older = [status for status in statuses if status.undoes and status.undo_older
                 and _plain_copy_coming(status, args)]
    for leaves, label in ((True, f"JXL of an older version (to {versions_where})"),
                          (False, "JXL of an older version: waits for --update-changed"),
                          (None, "JXL of a photo now under half: waits (--allow-smaller)")):
        older = [status for status in all_older if leaves == (
            True if _older_leaves(status, args) else None if not _smaller_allowed(status, args)
            else False)]
        if older:
            extra_lines.append(_summary_row(
                label, sum(len(status.undoes) for status in older),
                sum(rows_by_key[key].size for status in older for key in
                    (rel.casefold() for rel in status.undoes) if key in rows_by_key)))
    if getattr(args, "adopt_by_hash", False):
        adopting = [status for status in statuses if status.adopt_sha256 is not None]
        dated = [status for status in adopting
                 if abs(status.adopt_stat[4] - status.adopt_stat[1])
                 > int(MTIME_TOLERANCE_S * 1_000_000_000)]
        extra_lines.append(_summary_row(
            "adopted by their bytes (no row; same as the source)", len(adopting),
            sum(status.planned.size for status in adopting),
            f"{_num(len(dated))} of them get the source's date"))
        refused = adopt_report.get("refused", [])
        if refused:
            extra_lines.append(_summary_row(
                "same size and date as the source, other bytes", len(refused),
                sum(status.planned.size for status in refused), "CHANGED"))
        held = adopt_report.get("held", [])
        if held:
            extra_lines.append(_summary_row(
                "the source's bytes, read-only: left as they are", len(held),
                sum(status.planned.size for status in held), "never made writable"))
    folder_rows = _folder_rows(to_copy)
    if len(folder_rows) >= 2:
        extra_lines.append("  to copy by folder (cumulative):")
        folder_lines, more = _folder_summary_lines(folder_rows)
        extra_lines.extend(folder_lines)
        if more:
            extra_lines.append(f"    ... {_num(more)} more folders (in the list below)")
            lists.append((os.path.basename(log_paths["by_folder_csv"]),
                          "what is copied, folder by folder"))
    gone = [row for reason, row in tentative_orphans if reason == "source_missing"]
    unselected = [row for reason, row in tentative_orphans if reason == "not_selected"]
    unreadable = [row for reason, row in tentative_orphans if reason == "source_unreadable"]
    elsewhere = [row for reason, row in tentative_orphans if reason == "other_source"]
    orphan_lines = []
    if rows and resume is None:
        orphan_lines.append(_summary_row("source gone", len(gone), sum(row.size for row in gone)))
        orphan_lines.append(_summary_row("no longer selected", len(unselected),
                                         sum(row.size for row in unselected)))
        if unreadable:
            orphan_lines.append(_summary_row("source cannot be read (never counted as gone)",
                                             len(unreadable),
                                             sum(row.size for row in unreadable)))
        if elsewhere:
            orphan_lines.append(_summary_row("from a source this run does not name",
                                             len(elsewhere), sum(row.size for row in elsewhere)))
        if renamed:
            orphan_lines.append(_summary_row(
                "renamed or moved on the source, not selected there", len(renamed),
                sum(rows_by_key[key].size for key in renamed), "not gone: never moved to orphans\\"))
        unproven = [row for reason, row in tentative_orphans if reason == "unproven"]
        if unproven:
            orphan_lines.append(_summary_row("not at their place, not proven gone", len(unproven),
                                             sum(row.size for row in unproven), "they stay: STAYS in the log"))
        line_gone = [row for reason, row in tentative_orphans if reason == "line_gone"]
        if line_gone:
            orphan_lines.append(_summary_row("of a listed folder that is gone: not touched",
                                             len(line_gone), sum(row.size for row in line_gone)))
        if tentative_orphans:
            lists.append((os.path.basename(log_paths["orphans_csv"]), "the orphans"))
    if changed.csv:
        lists.append((os.path.basename(changed.csv), "the photos that changed on the source"))
    if planned.inside:
        lists.append((os.path.basename(log_paths["inside"]),
                      "the subfolders left out inside sessions"))
    if any(not folder.copied for folder in planned.unexported_folders):
        lists.append((os.path.basename(log_paths["unexported"]), "the folders without export"))
    if planned.unmatched:
        lists.append((os.path.basename(log_paths["unmatched"]),
                      "the exports without a matching original"))
    # what the backup has under another name (a shoot renamed since) is in the backup
    base_of = {source: base for source, base in planned.sources}
    held_keys = set(rows_by_key)
    for path in renamed.values():
        base = next((base for source, base in base_of.items() if _is_under(path, source)), None)
        if base is not None:
            held_keys.add(os.path.relpath(path, base).casefold())
    chosen_text, chosen_now = _chosen_alone_text(planned, held_keys, log, said["chosen"])
    planned.videos = [item for item in planned.videos
                      if item[1] is None or item[1].casefold() not in held_keys]
    for path, _rel, _size in planned.videos:
        log.log(f"VIDEO NOT SELECTED {path}")
    takes = _Lines(args, planned, rows, tentative_orphans, renamed, candidates, converted) if resume is None else None
    gone_text = (_gone_lines_text(gone_lines, [row for row in rows if _key_under_prefixes(
        row.key, gone_prefixes)], waiting_names, planned.sources) if gone_lines else "")
    for status, _row in waiting_names:
        log.log(f"WAITS FOR THE MANIFEST {status.planned.src}: in the backup under a listed folder that is "
                f"gone; not copied a second time")
    behind_lines = (_left_behind_text(_left_behind(rows, prefixes, gone_prefixes), statuses, args, converted)
                    if resume is None and getattr(args, "line_rules", None) is not None else [])
    lists.append((os.path.basename(log_paths["log"]),
                  "the log: links, folders skipped by name, errors"))
    freed = 0 if mirror is not None else freed_by_age
    mirror_lines = []
    if mirror is not None:
        mirror.renamed, mirror.gone_prefixes, mirror.takes = renamed, gone_prefixes, takes
        mirror.asked_places, mirror.proof = asked_places, proof
        mirror.not_listed, mirror.blind_since = _not_listed(planned, args), said["blind"].get("since")
        mirror.said, mirror.notices, mirror.converted = said["stays"], behind_lines, converted
        mirror_lines, freed = mirror.review(planned, statuses, rows, prefixes, tentative_orphans,
                                            tentative_used, listings, dest, log, possible,
                                            store_scans=owned_scans)
        fits = dest_error is None and (needed == 0 or needed <= free + freed - margin)
    space_block = (_space_block_lines(dest, free, needed, margin, scans, args.dry_run)
                   if dest_error is None else [])
    replace_label = ("replace (changed; the old copy deleted at once: VERSIONS_KEEP_DAYS = 0)"
                     if "versions" in at_once else None)
    orphans_blocked = (f"nothing moved: {_num(len(planned.errors))} errors in the plan of this "
                       f"run (a source that cannot be read is not one that is gone)")
    if args.move_orphans and args.dry_run:
        if planned.errors:
            orphan_lines.append(f"  --move-orphans: {orphans_blocked}")
        else:
            orphan_lines.append(
                f"  --move-orphans: {_num(len(gone))} files would be moved to "
                f"{os.path.join(dest, CATALOG_FOLDER, ORPHANS_FOLDER, stamp)}")
    left_csv = None
    if resume is not None and resume.left:
        left_csv = log.csv("_resume_left.csv", ["why", "size", "mtime", "src", "rel"],
                           [(why, item.size, _csv_date(item.mtime_ns), item.src, item.rel)
                            for item, why in resume.left])
        lists.insert(len(lists) - 1, (os.path.basename(left_csv),
                                      "the files left for the next full run (changed or gone "
                                      "since the plan)"))
    log.log(f"TIMING before the copy: "
            f"{'the saved plan and its sources checked' if resume is not None else 'the plan (the sources listed)'} "
            f"{planned_at - timing_started:.0f} s, the catalog read {catalog_at - planned_at:.0f} s, "
            f"the backup's state {status_at - catalog_at:.0f} s, the link check "
            f"{links_at - status_at:.0f} s, the rest {time.monotonic() - links_at:.0f} s")
    for line in _summary_lines(args, planned, statuses, needed, free, margin, fits, log_paths,
                               dest_error, extra_lines, freed, catalog_note, orphan_lines,
                               lists, space_block, replace_label,
                               resume_text=_resume_summary(resume) if resume is not None
                               else None, real_run_asks=real_run_asks):
        log.out(line)
    if mirror is None:
        for line in behind_lines:
            log.out(line)
    # the mirror's own block comes last: it is what is on the screen when the
    # question is asked
    for line in mirror_lines:
        log.out(line)
    read_errors = 1 if planned.errors or gone_lines else 0
    if args.dry_run:
        for line in (chosen_text, gone_text):
            if line:
                log.out(line)
    # A dry-run lists every planned file. A run that copies lists what it will
    # change: the UP_TO_DATE lines of a nightly run were 83 MB of "nothing".
    listed = [status for status in statuses
              if args.dry_run or PLAN_CSV_UP_TO_DATE or status.status != ST_UP_TO_DATE]
    log.csv("_plan.csv", ["action", "category", "size", "mtime", "src", "rel"],
            [("NOT_LOOKED_AT" if status.unasked else "NOT_READ" if status.unread or status.source_unread
              else status.status,
              status.planned.category,
              status.planned.size,
              _csv_date(status.planned.mtime_ns), status.planned.src,
              # a file not converted again is in the backup as it is, without .jxl (N5)
              status.planned.rel[:-len(".jxl")] if status.given_up else status.planned.rel)
             for status in listed])
    if len(listed) != len(statuses):
        log.log(f"_plan.csv: {_num(len(statuses) - len(listed))} UP_TO_DATE files not listed "
                f"(PLAN_CSV_UP_TO_DATE; a --dry-run lists every file)")
    if resume is None:                  # a resume did not list: it knows none of these
        log.csv("_unexported.csv", ["folder", "files", "bytes", "c1_bytes", "nx_bytes", "copied"],
                [(folder.path, folder.files, folder.nbytes, folder.c1_nbytes, folder.nx_nbytes,
                  "yes" if folder.copied else "no")
                 for folder in planned.unexported_folders])
        log.csv("_unmatched.csv", ["session", "export_file"],
                [(session, path) for session, path in planned.unmatched])
        log.csv("_inside.csv", ["session", "subfolder", "files", "bytes"], planned.inside)
    cumulative = 0
    by_folder_csv = []
    for folder, count, nbytes in folder_rows:
        cumulative += nbytes
        by_folder_csv.append((folder, count, nbytes, cumulative))
    log.csv("_by_folder.csv", ["folder", "files", "bytes", "cumulative_bytes"],
            by_folder_csv)
    if resume is None:
        log.csv("_orphans.csv", ["reason", "rel", "size", "source_path", "copied_at"],
                _orphan_csv_rows(tentative_orphans))
    for status in statuses:
        if status.unasked:
            log.log(f"NOT LOOKED AT {status.planned.rel}: {status.unasked}; left as it is")
        elif (status.status == ST_CHANGED and not status.unread and not status.source_unread
              and not _will_copy(status, args)):
            stored = status.stored
            log.log(f"SKIP CHANGED {status.planned.rel}"
                    + (f": now {_csv_date(status.planned.mtime_ns)}, {_num(status.planned.size)} "
                       f"bytes, in the backup {_csv_date(stored[1])}, {_num(stored[0])} bytes"
                       if stored else "")
                    + ("; NOW FAR SMALLER THAN THE BACKUP'S COPY" if _far_smaller(status) else "")
                    + ("; CHANGED WITHOUT A NEW DATE" if status.quiet else ""))
    report_path = getattr(args, "changed_report", None)
    if report_path and mirror is None and args.dry_run:
        # for the menu, which asks before "copy now?": everything its question says
        waits = sum(status.planned.size for status in _waiting(statuses, args))
        days = getattr(args, "versions_keep_days", None)
        room = free + freed - margin
        fits_with = needed + waits <= room
        guarded = _guarded(changed, args)
        no_room = "" if fits_with or dest_error else (
            f"!! NO ROOM for {'it' if changed.count == 1 else 'them'}: "
            f"{_gb(needed + waits)} would be copied, and {_gb(max(room, 0))} are free beyond the "
            f"margin. If they are replaced, the copy stops before the first byte.")
        _write_changed_report(
            report_path, log, count=changed.count, waiting=len(_waiting(statuses, args)),
            bytes=changed.nbytes, odd=changed.odd, same_size=changed.same_size,
            shift=changed.shift, noun=changed.noun(), days=days, needed=needed,
            needed_with=needed + waits, fits_with=fits_with, csv=changed.csv,
            enter_yes=_enter_means_yes(changed, days) and fits_with,
            lines=_changed_lines(changed, days, no_room) if changed.photos else [],
            gone_lines=gone_lines, read_errors=len(planned.errors),
            small=len(changed.small), small_shown=_smaller_shown(changed),
            undated=[_own_rel(status.planned) for status in changed.quiet],
            guarded=guarded.count, guarded_bytes=guarded.nbytes,
            guarded_lines=_guarded_question(guarded, days) if guarded.photos else [],
            guarded_names=_changed_names_lines(guarded.photos, _CHANGED_LISTED),
            room=[no_room] if no_room else [],
            names=_changed_names_lines(changed.photos, _CHANGED_LISTED))
    if dest_error:
        message = f"Destination not available: {dest} ({dest_error})"
        if args.dry_run:
            print(f"WARNING: {message} - space not checked")
            log.log(f"WARNING: {message}")
            return read_errors
        print(message, file=sys.stderr)
        log.log(message)
        return 2
    room_runs = []                      # (_StoreScan, _StoreRun) a person chose to delete
    if not fits:
        freed_note = f" + {_gb(freed)} freed by this run" if freed else ""
        message = (f"Not enough space: need {_gb(needed)}, free {_gb(free)}{freed_note}, "
                   f"margin {_gb(margin)}")
        # The count stays closed (B15): a possible move is only confirmed by
        # hash later, so it is counted as a copy; the message says how much.
        moves_note = ""
        if possible:
            moves_note = (f"; {_gb(sum(status.planned.size for status in possible))} of it "
                          f"may be files moved inside the backup (possible moves, confirmed "
                          f"by hash when copying), which would need no new space")
        message += moves_note
        # room on demand (261126): what this run owns set aside in the backup,
        # deleted for good only by a person who chose it and typed the number
        missing = needed - (free + freed - margin)
        drive = os.path.splitdrive(dest)[0] or dest
        options = [] if resume is not None else _room_options(owned_scans, missing)
        for line in _room_lines(options, missing, free + freed, drive,
                                "the mirror" if mirror is not None else "the backup"):
            log.out(line)
        if options:
            path = log.csv("_free_space.csv", ["option", "run_folder", "taken_out", "files",
                                               "size"],
                           [(f"{index}) {option.label}", run.path, _day_text(run.when), run.files,
                             run.nbytes)
                            for index, option in enumerate(options, 1) for run in option.runs])
            log.out(f"     What each option deletes: {os.path.basename(path)}")
            log.out(f"       in {os.path.dirname(path)}")
        if args.dry_run:
            print(f"WARNING: would not fit ({_gb(needed)} needed, {_gb(free)} free{freed_note}, "
                  f"{_gb(margin)} margin{moves_note})")
            log.log("WARNING: would not fit")
            return read_errors
        can_ask = (not mirror.unattended) if mirror is not None else not args.yes
        held = "; ".join(f"{_room_label(scan)} {_gb(sum(run.nbytes for run in scan.runs))}"
                         for scan in owned_scans if scan.runs)
        why = todo = None
        if not options and resume is not None:
            why = (f"there is not enough space on {drive} ({_gb(missing)} missing), and a resume "
                   f"never deletes what is set aside")
            todo = ("run the backup without --resume (it can delete what is set aside past its "
                    "days, or what you choose), or make room on " + drive)
        elif not options:
            why = (f"there is not enough space on {drive} ({_gb(missing)} missing), and nothing "
                   f"set aside in the backup can make room")
            todo = f"make room on {drive} or choose a smaller mode"
        elif not can_ask:
            why = (f"there is not enough space on {drive} ({_gb(missing)} missing), and nothing "
                   f"is deleted for good without a person at the console (set aside: {held})")
            todo = ("run the mirror by hand (photo_backup.py -> [8] Mirror) and choose what to "
                    "delete for good, or empty the trash ([8] -> [4], or --empty-trash)"
                    if mirror is not None else
                    "run the backup by hand (without --yes) and choose what to delete for good; "
                    "the menu's [9] Backup space (or --space-report) shows what is set aside")
        else:
            picked, why = _choose_room(options, missing, log)
            if picked:
                room_runs = [(option.scan, run) for option in picked for run in option.runs]
                if mirror is None:
                    # a planned put-back in what was chosen is deleted with it:
                    # copied from the source, its bytes are needed again (S2);
                    # still not enough = nothing is deleted
                    statuses, cleared = _clear_put_backs(
                        statuses, dest, [run for _scan, run in room_runs], log,
                        "chosen to make room")
                    if cleared:
                        to_copy = [status for status in statuses if _will_copy(status, args)]
                        needed = sum(status.planned.size for status in to_copy)
                        chosen = sum(run.nbytes for _scan, run in room_runs)
                        if needed > free + freed + chosen - margin:
                            room_runs = []
                            why = (f"what was chosen holds {_num(len(cleared))} TIFF this run "
                                   f"would have put back from {ORIGINALS_FOLDER}\\ (renamed, not "
                                   f"copied); deleted with it, they are copied from the source, "
                                   f"so this run needs {_gb(needed)} and what was chosen no "
                                   f"longer makes room; nothing was deleted")
                            todo = "choose more as well, or make room another way, then run again"
            else:
                todo = "make room another way, then run again"
        if why is not None:
            print(message, file=sys.stderr)
            log.log(message)
            log.out(f"Not enough space: {why}. What to do: {todo}.")
            if mirror is not None:
                mirror._stop(why, todo)
            return 2
        if mirror is not None:
            mirror.purge_runs = [(scan.store.folder, run) for scan, run in room_runs]
    # a store of this run that leads somewhere else (a link, a junction) is
    # never written, moved into or deleted in (the mirror's review stops it)
    # -- and so is every other folder of CATALOG_FOLDER this run writes into:
    # orphans\ (--move-orphans), tools\ (KEEP_TOOLS_IN_BACKUP); the mirror
    # checks its own in its review (SF1 of the final review 261126)
    store_stop = None
    if mirror is None and dest_error is None:
        written = [scan.store.folder for scan in owned_scans]
        if args.move_orphans:
            written.append(ORPHANS_FOLDER)
        if KEEP_TOOLS_IN_BACKUP:
            written.append(TOOLS_FOLDER)
        if SAVE_RESUME_PLAN and resume is None:
            written.append(RESUME_FILE)
        store_stop = next((problem for problem in (_store_problem(dest, folder)
                                                   for folder in written) if problem), None)
    # 0 days: what this run sets aside (at most: at_once) and what is already
    # kept in such a store (zero_runs) are deleted only after the typed
    # number; --yes stops (SF1 of the review 261126)
    at_once_lines = []
    zero_files = sum(run.files for _scan, run in zero_runs)
    typed_total = sum(at_once.values()) + zero_files
    zero_kinds = list(at_once) + [kind for kind in dict.fromkeys(scan.store.kind
                                                                 for scan, _run in zero_runs)
                                  if kind not in at_once]
    if typed_total:
        names = " and ".join(f"{_KEEP_SETTING[kind]} = 0" for kind in zero_kinds)
        parts = []
        if at_once:
            parts.append(f"Up to {_num(sum(at_once.values()))} files that leave the backup's "
                         f"tree in this run (old copies of changed files, JXL replaced, TIFF "
                         f"copies a JXL replaced) are DELETED at once, not kept.")
        if zero_runs:
            folders = " and ".join(dict.fromkeys(
                f"{os.path.join(CATALOG_FOLDER, scan.store.folder)}\\" for scan, _run in zero_runs))
            days = sorted(_day_text(run.when) for _scan, run in zero_runs)
            parts.append(f"The {_num(zero_files)} file{'' if zero_files == 1 else 's'} already "
                         f"kept in {folders} (taken out "
                         f"{days[0] if len(days) == 1 else 'from ' + days[0] + ' to ' + days[-1]})"
                         f" are DELETED now.")
        at_once_lines = ["", f"!! NOT KEPT: {names}"] + [f" {line}" for line in _wrap_text(
            " ".join(parts) + " They can NOT be recovered later.", 78)]
    if args.dry_run:
        if store_stop:
            print(f"WARNING: {store_stop}; a real run stops")
        if typed_total:
            log.out(f"A real run asks you to type the number of files deleted at once "
                    f"({_num(typed_total)} files"
                    + (f", {_num(zero_files)} of them already kept" if zero_files else "")
                    + "); with --yes those files are left as they are, exit 1.")
        log.log("dry run: nothing copied")
        return read_errors
    if store_stop:
        # the plan file is a file, the stores are folders (N2 of the review)
        what = ("file" if store_stop.startswith(_plan_path(dest) + " ") else "folder")
        message = f"{store_stop}. Make it a plain {what} again (or move it away), then run again."
        print(message, file=sys.stderr)
        log.log(f"ERROR {message}")
        return 2
    if mirror is not None and not mirror.confirm():
        return 2
    if typed_total:
        total = typed_total
        if not _typed_confirmation(at_once_lines, total, log):
            print("Aborted.")
            log.log("Aborted: deleting at once was not confirmed")
            return 2
    may_move = "as ever"                # --move-orphans: "typed", "refused", "nobody" when too many
    if args.move_orphans and _too_many_orphans(len(gone), len(rows)):
        share = (f"{_num(len(gone))} of the {_num(len(rows))} files of the backup have no source any more "
                 f"(--move-orphans)")
        may_move = "nobody"
        if args.yes:
            log.out(f"--move-orphans: {share}: too many to move without a person who types their "
                    f"number (ORPHANS_MAX_PERCENT). None is moved; the copy goes on. Is it the right "
                    f"disk?")
        elif _typed_confirmation(["", f"!! {share}.", " Is it the right disk, with everything on it? They would "
                                  f"leave the backup's folders for {ORPHANS_FOLDER}\\."], len(gone), log):
            may_move = "typed"
        else:
            may_move = "refused"
    if not args.yes:
        try:
            answer = input("Proceed? [y/N, Enter = no] " if mirror is None
                           else mirror.proceed_prompt())
        except EOFError:
            print("Aborted.")
            log.log("Aborted (no answer)")
            return 2
        except KeyboardInterrupt:
            print("Aborted.")
            log.log("Aborted (interrupted)")
            return 2
        if answer.strip().casefold() not in ("y", "yes"):
            print("Aborted.")
            log.log("Aborted by the user")
            if mirror is not None:
                mirror._stop("the answer was no", "nothing to do: run the mirror again when "
                                                   "you want it")
            return 2
    try:
        catalog = _Catalog(dest, create=True)
    except (RuntimeError, FileNotFoundError) as exc:
        print(str(exc), file=sys.stderr)
        log.log(f"ERROR {exc}")
        return 2
    except OSError as exc:      # an invalid name ("E:\x|y"), a drive that went away
        message = f"Destination not available: {dest} ({exc.strerror or exc})"
        print(message, file=sys.stderr)
        log.log(f"ERROR {message}")
        return 2
    done = done_bytes = error_count = 0
    moved = moved_bytes = move_errors = 0
    interrupted = False
    too_many_orphans = False            # --move-orphans moved nothing: exit 1 (v0.14.1)
    plan_id = None                      # the plan this run saved for --resume (rc10)
    plan_finished = False               # ... and whether this run used one up
    stop_info = {}
    mirror_problems = False
    convert_info = {}
    adopt_errors = 0
    purge_problems = 0
    keeper = _SetAside(at_once) if mirror is None else None
    unasked = sum(1 for status in statuses if status.unasked)       # exit 1 (v0.14.1)
    # the fit counted on what this run deletes before it copies (expired run
    # folders, what a person chose, the mirror's removals): the disk is asked
    # again after deleting, and the run stops before the first byte when that
    # did not free enough (MF2 of the review 261126)
    fit_counted_on_deleting = bool(room_runs) or (needed > 0 and needed > free - margin)
    try:
        if resume is not None:
            # the plan is still the catalog's, asked on the connection that writes
            # (another run of this backup between the check and now = stop)
            unbound = _resume_bound(catalog, resume)
            if unbound:
                # the catalog was opened to write (a journal rolled back, the
                # writer recorded): nothing was copied, moved or deleted (N3)
                message = (f"--resume refused: {unbound}. Nothing was copied. Run the backup "
                           f"without --resume: it reads the sources again and saves a new plan.")
                print(message, file=sys.stderr)
                log.log(f"ERROR {message}")
                return 2
        if mirror is None and (expired or room_runs):
            # 261126: the run folders of versions\ and originals\ past their
            # days, and what a person chose to delete to make room -- right
            # after the question, before the first copy
            purged = [0, 0]
            seen = set()
            try:
                for scan, run in expired + room_runs:
                    if run.path in seen:
                        continue
                    if catalog.write_failed:
                        break               # the rest stays (SF6)
                    seen.add(run.path)
                    files, nbytes, problems = _purge_store_run(run, dest, scan.store.folder, log,
                                                               catalog)
                    purged[0] += files
                    purged[1] += nbytes
                    purge_problems += problems
            except KeyboardInterrupt:
                with _ctrl_c_after():
                    catalog.commit()
                log.log("INTERRUPTED while deleting what was set aside")
                interrupted = True
                return 130
            deleted_line = (f"Set aside in the backup, deleted for good: {_num(purged[0])} files "
                            f"({_gb(purged[1])})"
                            + (f"; {_num(purge_problems)} problems (see the log)"
                               if purge_problems else ""))
            if catalog.write_failed:
                try:
                    catalog.commit()
                except sqlite3.Error:
                    pass
                log.out(deleted_line)
                log.out(f"ERROR the catalog could not be written ({catalog.write_failed}): the "
                        f"deletion stopped, the rest stays; nothing was copied. Run again when no "
                        f"other program holds {catalog.path}.")
                return 1
            catalog.commit()
            log.out(deleted_line)
        if mirror is None and fit_counted_on_deleting and not _fits_now(dest, needed, margin, log):
            return 2
        _ensure_backup_id(dest, log)
        for line in _keep_tools(dest, log, getattr(args, "jxlphoto", None) or JXLPHOTO):
            log.out(line)
        adopted_by_hash, adopt_errors, statuses = _apply_hash_adoptions(
            statuses, dest, catalog, log)
        if adopted_by_hash or adopt_errors:
            log.out(f"Adopted by their bytes: {_num(adopted_by_hash)} files"
                    + (f"; {_num(adopt_errors)} could not be (ADOPT FAILED / ADOPT SKIPPED in "
                       f"the log)" if adopt_errors else ""))
        _put_dates_back(statuses, args, dest, catalog, log)
        _adopt_rows(catalog, statuses, rows_by_key, quiet.notes)
        _follow_source(statuses, catalog, dest, log)
        # what was learnt of the sources. A photo that is replaced now loses the notes of its
        # new bytes first: a stop between its new copy and its row must be read by the next run,
        # not asked about. The note of the recorded bytes stays: the copy may fail
        for status in statuses:
            if status.quiet and _will_copy(status, args):
                key = _own_rel(status.planned).casefold()
                quiet.notes.pop(key, None)
                catalog.forget_notes(key, status.recorded_sha256)
        catalog.commit()
        if proof is not None:
            proof.keep()
        if resume is None:              # the run that planned has said it
            _note_came(catalog, statuses, candidates, rows_by_key, converted, came, tentative_orphans,
                       renamed, takes, mirror.follows if mirror is not None else None)
        _write_notes(catalog, quiet.notes, log)
        # the rows a stopped run left without a file: here for a JXL that is there
        # already, after the copy for one this run makes (PB-2b)
        left_rows = _left_rows(statuses, rows_by_key)
        if mirror is None and resume is None:   # the mirror drops such rows itself
            _clear_moved_rows(tentative_orphans, statuses, rows_by_key, converted, dest, catalog, log,
                              getattr(args, "check_gb", CHECK_MAX_GB))
        if left_rows:
            planned_keys = (resume.all_keys if resume is not None
                            else {status.planned.rel.casefold() for status in statuses})
            try:
                left_rows = _clear_left_rows(left_rows, planned_keys, dest, catalog, log)
            except KeyboardInterrupt:       # nothing was copied; what was not written stays
                _say_stopping(log)
                log.log("INTERRUPTED while checking the rows a stopped run left")
                interrupted = True
                return 130
        if candidates:
            moved, moved_bytes, move_errors, interrupted = _apply_moves(
                candidates, dest, catalog, log)
        if interrupted:
            return 130
        # --move-orphans and the mirror ask every source again, right now
        fresh = args.move_orphans or mirror is not None
        if resume is None:
            orphans = _find_orphans(catalog.all_rows(), statuses, prefixes, set(),
                                    planned.sources, None if fresh else orphan_states, renamed,
                                    gone_prefixes, proof)
            log.csv("_orphans.csv", ["reason", "rel", "size", "source_path", "copied_at"],
                    _orphan_csv_rows(orphans))
        else:
            orphans = []                # a resume does not look for orphans (a full run does)
        if mirror is not None:
            mirror.remove(dest, stamp, catalog, orphans, log)
            if mirror.interrupted:
                # what was removed before Ctrl+C, and where it is (finding 6)
                mirror.finish(log, 0, 0, adopt_errors + move_errors, interrupted=True)
                return 130
            failed = getattr(mirror, "catalog_failed", None)
            if failed:
                # its purge met a catalog it cannot write: nothing more left
                # the backup; the box says what did (SF2 of the final review)
                why = f"the catalog could not be written ({failed})"
                todo = f"run the mirror again when no other program holds {catalog.path}"
                if mirror.changed_something:
                    mirror.finish(log, 0, 0, adopt_errors + move_errors, stopped=why, todo=todo)
                else:
                    mirror._stop(why, todo)
                return 2
            # what the copy itself frees later (a replaced copy deleted at once)
            # is not on the disk yet: only that is still counted
            later = mirror.freed_during_copy() if hasattr(mirror, "freed_during_copy") else 0
            if fit_counted_on_deleting and not _fits_now(dest, needed - later, margin, log):
                why = "there is still not enough space after deleting what was set aside"
                todo = "make room another way, then run the mirror again"
                if mirror.changed_something:
                    # files left the backup before it stopped: the box says
                    # what and where they are (SF2 of the review 261126)
                    mirror.finish(log, 0, 0, adopt_errors + move_errors, stopped=why)
                else:
                    mirror._stop(why, todo)
                return 2
        if mirror is None and resume is None and SAVE_RESUME_PLAN:
            # the statuses are final and the backup ID exists: what this run
            # leaves to do, for a --resume after a stop (rc10)
            try:
                plan_id = _save_plan(dest, catalog, statuses, planned, args, plan_extra,
                                     run_started, log)
            except KeyboardInterrupt:
                _say_stopping(log)
                log.log("INTERRUPTED while saving the plan for --resume")
                interrupted = True
                return 130
        if mirror is not None:
            old_copy, keep_old_file = mirror.old_copy, mirror.keep_old_file
        else:
            old_copy = keeper.old_copy if "versions" in at_once else None
            keep_old_file = keeper
        done, done_bytes, error_count, interrupted = _copy_all(
            args, statuses, dest, stamp, catalog, log, stop_info, old_copy, keep_old_file,
            convert_info, planned_keys=resume.all_keys if resume is not None else None)
        if catalog.recorded and not stop_info:
            try:
                _write_notes(catalog, _notes_of_copies(
                    statuses, times, catalog, log, getattr(args, "check_gb", CHECK_MAX_GB),
                    may_read=not interrupted), log)
            except KeyboardInterrupt:       # the next run reads them
                _say_stopping(log)
                log.log("INTERRUPTED while noting the change times")
                interrupted = True
        if (not interrupted and not planned.errors and not stop_info and not_converted
                and resume is None and not gone_lines):
            # rc9 (N7 of the rc6 review): the conversion failures of a file that is
            # not planned and whose source is proven gone are forgotten
            _forget_gone_not_converted(not_converted, statuses, rows_by_key, catalog, log)
        if left_rows and not interrupted and not stop_info:
            try:
                _clear_left_rows(left_rows, planned_keys, dest, catalog, log, last=True)
            except KeyboardInterrupt:       # the next run does it
                _say_stopping(log)
                log.log("INTERRUPTED while checking the rows a stopped run left")
                interrupted = True
        own_plan = resume.header["plan_id"] if resume is not None else plan_id
        if not interrupted and not stop_info and own_plan:
            # the copy finished: the plan this run saved or went on with is
            # used up -- never another run's (S1 of the review)
            plan_finished = _mark_plan_done(catalog, log, own_plan)
        log.log(f"moved {moved} files / {_gb(moved_bytes)}")
        log.out(f"copied {done} files / {_gb(done_bytes)}; {error_count} errors")
        if any(convert_info.get(name) for name in ("converted", "failed", "retired")):
            made = ", ".join(f"{_num(convert_info[kind])} {kind.upper()}"
                             for kind in ("tiff", "jpeg") if convert_info.get(kind))
            log.out(f"Kept as JXL: {_num(convert_info['converted'])} converted"
                    + (f" ({made})" if made else "")
                    + f", {_gb(convert_info['bytes_in'])} -> {_gb(convert_info['bytes_out'])}")
            if convert_info["retired"]:
                deleted = convert_info.get("retired_deleted", 0)
                kept = convert_info["retired"] - deleted
                parts = []
                if kept:
                    parts.append(f"{_num(kept)} to "
                                 + ("the trash" if mirror is not None else
                                    f"{ORIGINALS_FOLDER} (a TIFF) or versions (a JPEG)"))
                if deleted:
                    parts.append(f"{_num(deleted)} JPEG deleted: their JXL gives the same "
                                 f"bytes back")
                log.out(f"  {_num(convert_info['retired'])} copies in the backup replaced by "
                        f"their JXL ({'; '.join(parts)})")
            if convert_info["failed"]:
                short = convert_info.get("failed_short", 0)
                log.out(f"  {_num(convert_info['failed'])} copied as they are: the conversion "
                        f"failed (CONVERT FAILED in the log)"
                        + (f"; one that fails in {CONVERT_GIVE_UP_AFTER} runs in a row is not "
                           f"tried again" + (", unless the work disk was short of room" if short else "")
                           if CONVERT_GIVE_UP_AFTER > 0 and convert_info["failed"] > short else ""))
        no_room = convert_info.get("no_room") or []
        if no_room:
            log.out(f"WORK DISK SHORT OF ROOM: {_num(len(no_room))} file"
                    f"{'' if len(no_room) == 1 else 's'} could not be converted: " + "; ".join(no_room[:3])
                    + (f"; and {_num(len(no_room) - 3)} more (CONVERT FAILED in the log)"
                       if len(no_room) > 3 else "")
                    + ". Make room there, or name another folder (JXL_WORK_DIR, --work-dir): they are "
                      "tried again in every run")
        if convert_info.get("undone"):
            older = convert_info.get("undone_older", 0)
            log.out(f"  {_num(convert_info['undone'])} JXL in the backup replaced by their plain "
                    f"copy (to {'the trash' if mirror is not None else 'versions'})"
                    + (f"; {_num(older)} of them of an older version of the file" if older else ""))
        if (convert_info.get("put_back") or convert_info.get("put_back_failed")
                or convert_info.get("put_back_left")):
            log.out(f"  {_num(convert_info.get('put_back', 0))} TIFF put back from "
                    f"{ORIGINALS_FOLDER}\\ ({_gb(convert_info.get('put_back_bytes', 0))}; renamed, "
                    f"not copied)"
                    + (f"; {_num(convert_info['put_back_failed'])} copied from the source "
                       f"instead (PUT BACK FAILED in the log)"
                       if convert_info.get("put_back_failed") else "")
                    + (f"; ERROR: {_num(convert_info['put_back_left'])} left as they are: a file "
                       f"appeared at their place, never replaced (PUT BACK FAILED in the log)"
                       if convert_info.get("put_back_left") else ""))
        if convert_info.get("undo_waits"):
            log.out(f"  {_num(convert_info['undo_waits'])} JXL of an older version of their file "
                    f"stay: UNDO WAITS in the log names what sets each aside (--update-changed)")
        if convert_info.get("reconvert_failed"):
            log.out(f"  {_num(convert_info['reconvert_failed'])} TIFF could not be made again "
                    f"(RECONVERT FAILED in the log): their JXL stays as it was")
        if convert_info.get("reconvert_as_is"):
            log.out(f"  {_num(convert_info['reconvert_as_is'])} TIFF could not be made again "
                    f"after their old JXL had left: copied as it is (RECONVERT FAILED in the "
                    f"log); the next run converts it again")
        if convert_info.get("kept_as_tiff"):
            log.out(f"TIFF kept as they are: {_num(convert_info['kept_as_tiff'])} "
                    f"({_gb(convert_info['bytes_kept_as_tiff'])}): their JXL would leave part "
                    f"of them out (KEPT AS TIFF in the log, JP-25); not converted again while "
                    f"the file, jxl-photo and the profile stay the same")
        if convert_info.get("left_out"):
            log.out(f"Left out by jxl-photo: {_num(convert_info['left_out'])} "
                    f"({_gb(convert_info['bytes_left_out'])}): originals it copied beside a JXL, "
                    f"copied as they are (LEFT OUT BY JXL-PHOTO in the log, JP-26); not asked "
                    f"again while the file, jxl-photo and the profile stay the same")
        if convert_info.get("not_perfect"):
            log.out(f"JXL kept with a note of jxl-photo: {_num(convert_info['not_perfect'])} "
                    f"(NOT PERFECT in the log): its answer named something without a mark in "
                    f"the JXL, such as a metadata finding of its last check; for the report "
                    f"only, the JXL is kept")
        if convert_info.get("as_is"):
            log.out(f"Conversion off: {_num(convert_info['as_is'])} TIFF/JPEG kept as they are "
                    f"({_gb(convert_info['bytes_as_is'])} copied); a run without --no-convert "
                    f"converts them")
        if resume is not None:
            if resume.left:
                log.out(f"Left for the next full run: {_num(len(resume.left))} files changed or "
                        f"gone since the plan (RESUME LEFT in the log, "
                        f"{os.path.basename(left_csv)})")
            if plan_finished:
                log.out(f"Resume: the plan of {resume.started:%Y-%m-%d %H:%M} is done. A full "
                        f"run (without --resume) looks for new files, orphans and moves.")
        if error_count or move_errors:
            log.out(f"ERRORS: {_num(error_count + move_errors)} files were NOT copied -> {log.path}")
        if unasked:
            log.out(f"NOT BACKED UP: {_num(unasked)} files: their place in the backup could not be "
                    f"looked at (access denied, or held; NOT LOOKED AT in the log); nothing was written "
                    f"there")
        if stop_info:
            why = stop_info["reason"]
            if stop_info["failures"] is not None:
                why += f"; tested after {_num(stop_info['failures'])} failed copies in a row"
            log.out(f"STOPPED: the destination no longer takes writes "
                    f"({why}): {_num(stop_info['left'])} files / "
                    f"{_gb(stop_info['left_bytes'])} were left to copy and not read")
            if stop_info.get("unrecorded"):
                log.out(f"CATALOG: {_num(stop_info['unrecorded'])} copied files have no row "
                        f"in the catalog (it could not be written); they keep their final "
                        f"names and the next run adopts them by their size and date")
            if plan_id or resume is not None:
                log.out(_resume_hint(kind))
        if not interrupted and resume is None:
            if chosen_text:
                log.out(chosen_text)
            _write_said(catalog, "chosen", args, chosen_now)
            _write_blind(catalog, args, _not_listed(planned, args))
            if mirror is not None:
                mirror.blind_since = mirror.blind_since or f"{datetime.now():%Y-%m-%d}"
                _write_said(catalog, "stays", args, mirror.stay_counts())
        if gone_lines:
            log.out(gone_text)
        if mirror is not None:
            mirror.convert_info = convert_info
            # every error that makes the exit 1 is in its box (review 261126, S5)
            mirror_problems = mirror.finish(log, done, done_bytes,
                                            error_count + adopt_errors + move_errors + unasked,
                                            interrupted)
        if interrupted:
            return 130
        left_changed = _waiting(statuses, args) if mirror is None else []
        if left_changed:
            log.out(_changed_after(left_changed, changed, args))
        if left_zero:
            log.out(f"NOT REPLACED (0 days): {_num(len(left_zero))} "
                    f"file{'' if len(left_zero) == 1 else 's'} as they are: an old copy would have to be "
                    f"deleted, and that needs a person who types the number (run it from the menu, or set "
                    f"VERSIONS_KEEP_DAYS / ORIGINALS_KEEP_DAYS): " + "; ".join(left_zero[:3])
                    + (f"; and {_num(len(left_zero) - 3)} more (LEFT (0 DAYS) in the log)"
                       if len(left_zero) > 3 else ""))
        if kept_zero:
            log.out(f"Not deleted: {_num(kept_zero)} files already set aside in the backup, whose days are "
                    f"0 now: that needs a person who types the number")
        both_bad = [status for status in left_changed if status.both_bad]
        if both_bad:
            log.out(f"DAMAGED IN BOTH PLACES: {_num(len(both_bad))} "
                    f"{changed.noun(len(both_bad))}: the source is empty or far smaller, and the "
                    f"backup's copy is not what was recorded. Look for a good one (versions\\, another "
                    f"backup): " + "; ".join(_own_rel(status.planned) for status in both_bad[:3])
                    + (f"; and {_num(len(both_bad) - 3)} more" if len(both_bad) > 3 else ""))
        now_gone = sum(1 for reason, _row in orphans if reason == "source_missing")
        if args.move_orphans and stop_info:
            log.out("--move-orphans: nothing moved: the destination no longer takes writes")
        elif args.move_orphans and planned.errors:
            log.out(f"--move-orphans: {orphans_blocked}")
        elif args.move_orphans and may_move == "refused":
            log.out("--move-orphans: nothing moved: their number was not typed")
        elif args.move_orphans and _too_many_orphans(now_gone, len(rows)) and (
                may_move != "typed" or now_gone > len(gone)):
            too_many_orphans = True
            log.out(f"--move-orphans: NOTHING MOVED: {_num(now_gone)} of the {_num(len(rows))} files of the "
                    f"backup have no source any more; run it with a person there")
        elif args.move_orphans:
            orphan_info = {}
            try:
                moved_orphans = _move_orphans(dest, stamp, orphans, catalog, log, orphan_info)
            except KeyboardInterrupt:
                _say_stopping(log)
                log.log("INTERRUPTED while moving orphans")
                interrupted = True
                return 130
            if orphan_info["errors"]:
                move_errors += orphan_info["errors"]
                log.out(f"--move-orphans: {_num(orphan_info['errors'])} files could not be looked at "
                        f"or moved: they stay (ERROR ORPHAN in the log)")
            log.log(f"moved {moved_orphans} orphans to "
                    f"{os.path.join(dest, CATALOG_FOLDER, ORPHANS_FOLDER, stamp)}")
    except sqlite3.Error as exc:
        # outside the copy itself (_copy_all has its own): recording the files
        # already there, the moves, the orphans
        log.out(f"ERROR the catalog could not be read or written ({exc}): {catalog.path}")
        if (mirror is not None and not done and getattr(mirror, "changed_something", False)
                and not getattr(mirror, "finished", True)):
            # files left the backup before it stopped: the mirror's box says
            # what and where (SF2 of the final review 261126)
            mirror.finish(log, 0, 0, adopt_errors + move_errors,
                          stopped=f"the catalog could not be read or written ({exc})",
                          todo=f"run the mirror again when no other program holds "
                               f"{catalog.path}")
        return 1 if done or moved else 2
    finally:
        catalog.close()
        if interrupted or (mirror is not None and getattr(mirror, "interrupted", False)):
            # only now, with the catalog closed: the disk may go (v0.14.0-rc5)
            log.log("STOPPED by Ctrl+C")
            if plan_id or resume is not None:
                # before it: "the disk can be removed" stays the last line (S3)
                _tell(_resume_hint(kind))
            _tell(STOPPED_SAYING)
    problems = bool(error_count or move_errors or adopt_errors or planned.errors or stop_info
                    or mirror_problems or convert_info.get("failed")
                    or convert_info.get("errors") or purge_problems or unasked
                    or any(status.both_bad for status in left_changed) or quiet.failed
                    or too_many_orphans or kept_zero)
    undecided = len(_undecided(left_changed, args)) + len(left_zero)
    if mirror is not None:              # unattended: they wait for a person (held)
        undecided = sum(1 for status in statuses if status.quiet and status.held)
    if report_path and mirror is None:
        _write_changed_report(report_path, log, count=changed.count, waiting=len(left_changed),
                              noun=changed.noun(undecided or len(left_changed)),
                              problems=problems, gone_lines=gone_lines,
                              undecided=undecided)
    # exit 0 = no photo of the plan is in the backup in an older version, unless a person said
    # so (now, or with an answer the menu keeps)
    return 1 if problems or undecided or gone_lines else 0


def _space_report(args):
    """--space-report (261126): what the backup at --dest holds set aside --
    old versions, TIFF originals, the mirror's trash --, run folder by run
    folder, when each is deleted and what deleting it would free. Reads only
    the destination: no source, no plan, no catalog; nothing is opened for
    writing there (the log is in LOG_DIR). Exit 0; 1 when a folder cannot be
    read; 2 when the destination is not there."""
    dest = os.path.abspath(args.dest)
    stamp = time.strftime("%y%m%d_%H%M%S")
    try:
        log = _Logger(os.path.join(LOG_DIR, f"{stamp}_space"))
    except OSError as exc:
        print(f"cannot write the log directory {LOG_DIR}: {exc}", file=sys.stderr)
        return 2
    try:
        log.log("selective_backup " + __version__ + " --space-report")
        if not os.path.isdir(_io(dest)):
            log.out(f"Not a folder that exists: {dest}")
            return 2
        try:
            free = shutil.disk_usage(_io(dest)).free
        except OSError as exc:
            log.out(f"Destination not available: {dest} ({exc.strerror or exc})")
            return 2
        started = time.monotonic()
        scans = _scan_stores(dest, _backup_stores(args), _mirror_stores())
        log.log(f"SET ASIDE: the folders listed in {time.monotonic() - started:.1f} s")
        drive = os.path.splitdrive(dest)[0] or dest
        lines = [_program_name(), f"Backup space of {dest} (read only: nothing is changed)",
                 f"Free now on {drive} {_gb(free)}", ""]
        problems = 0
        total_all = 0
        after = []
        for scan in scans:
            store = scan.store
            who = "backup" if store.owner == "backup" else "mirror"
            label = _room_label(scan)
            root = _store_root(dest, store.folder)
            lines.append(f"{label}  ({root})   kept: {_days_text(store.days)}"
                         + ("" if store.owner == "backup" else "   (the mirror deletes it)"))
            if scan.problem:
                problems += 1
                lines.append(f"  CANNOT BE READ: {scan.problem}")
                lines.append("")
                continue
            if not scan.runs:
                lines.append("  (empty)" if scan.exists else "  (none yet)")
            else:
                lines.append(f"  {'taken out on':<21}{'deleted on':<32}{'days left':>10}"
                             f"{'files':>10}{'size':>11}")
                expired = {run.name for run in _expired_runs(scan)}
                days = store.days
                for run in scan.runs:
                    if days is None:
                        until, left = "only when space is short", ""
                    else:
                        day = run.when + timedelta(days=days)
                        left_days = (day.date() - datetime.now().date()).days
                        until = f"{day:%Y-%m-%d}"
                        left = str(max(left_days, 0))
                        if run.name in expired:
                            until += (f" (expires at the next {who} run"
                                      + (", typed" if days == 0 else "") + ")")
                    lines.append(f"  {run.when:%Y-%m-%d %H:%M:%S}  {until:<32}{left:>10}"
                                 f"{_num(run.files):>10}{_gb(run.nbytes):>11}")
                files = sum(run.files for run in scan.runs)
                nbytes = sum(run.nbytes for run in scan.runs)
                total_all += nbytes
                lines.append(f"  {'total':<63}{_num(files):>10}{_gb(nbytes):>11}")
                lines.append(f"  free after deleting it: {_gb(free + nbytes)}")
                after.append(f"{label} {_gb(free + nbytes)}")
            for path in scan.foreign[:SUMMARY_INSIDE_NAMES]:
                lines.append(f"  not made by a run (never touched): {path}")
            lines.append("")
        lines.append("Free after deleting: " + (" · ".join(after + [f"all {_gb(free + total_all)}"])
                                                if after else "nothing is set aside"))
        for line in lines:
            log.out(line)
        return 1 if problems else 0
    finally:
        log.close()


def _fits_now(dest, needed, margin, log):
    """After deleting what the fit counted on (expired run folders, what a
    person chose to make room, the mirror's removals): the free space asked
    again. Still not enough: said, and the run stops before the first byte
    (no second question; MF2 of the review 261126)."""
    try:
        free = shutil.disk_usage(_io(_existing_ancestor(dest))).free
    except OSError as exc:
        log.out(f"Destination not available: {dest} ({exc.strerror or exc})")
        return False
    if needed <= free - margin:
        return True
    log.out(f"Still not enough space after deleting what was set aside: need {_gb(needed)}, "
            f"free {_gb(free)}, margin {_gb(margin)}. Nothing was copied.")
    return False


@dataclass
class _VerifyJob:
    row: _Row
    in_catalog: bool
    dest_size: int = None       # from the listing of its folder (quick verify); None = ask
    source_listed: tuple = None     # (size, mtime_ns) of the source from the plan's listing
                                    # (quick verify, VERIFY_QUICK_USES_PLAN); None = ask
    converted: object = None    # a _Converted: this file is a TIFF kept as JXL
    unrecorded: object = None   # its PlannedFile: in the backup without a row (v0.14.1)


def _same_drive(first, second):
    """Whether two paths are on one drive letter (or one share)."""
    return (os.path.splitdrive(os.path.abspath(first))[0].casefold()
            == os.path.splitdrive(os.path.abspath(second))[0].casefold())


def _hash_or_error(path, cancel=None):
    """(sha256, None) of a file, or (None, the error) when it cannot be read:
    a file that gives a read error is a result of the verify, not its end."""
    try:
        if cancel is None:
            return _sha256_file(path), None
        return _sha256_file(path, cancel), None
    except (OSError, _Cancelled) as exc:
        return None, exc


class _CopyReader:
    """Reads backup copies on a thread of its own, so that --verify full reads
    the copy and its source at the same time: two disks, the time of the
    slower one instead of the sum (hashlib releases the GIL). One file at a
    time; the results are used on the main thread, where the catalog lives."""

    def __init__(self):
        self.cancel = threading.Event()
        self._pool = ThreadPoolExecutor(max_workers=1)

    def parallel(self, copy, source):
        """Two files of one disk are read one after the other: together, its
        head would only travel between them."""
        return VERIFY_PARALLEL and not _same_drive(copy, source)

    def start(self, path):
        """Start reading `path`; the returned function waits for its
        (sha256, error). A timed wait: Ctrl+C reaches a wait on Windows only
        when it ends."""
        future = self._pool.submit(_hash_or_error, path, self.cancel)

        def result():
            while True:
                try:
                    return future.result(timeout=0.2)
                except _FutureTimeout:
                    continue
        return result

    def close(self):
        self.cancel.set()
        self._pool.shutdown(wait=True)


def _dest_available(dest):
    """Whether the backup still answers: its catalog file can be seen. A copy
    that is "missing" on a drive that went away is not a missing copy."""
    try:
        os.stat(_io(os.path.join(os.path.abspath(dest), CATALOG_FOLDER, "catalog.sqlite")))
    except OSError:
        return False
    return True


def _error_text(exc):
    return getattr(exc, "strerror", None) or str(exc) or type(exc).__name__


def _verify_row(job, dest, deep, reader=None):
    """Check one catalogued file. A file that cannot be read -- the copy or
    the source -- is a status (DEST_UNREADABLE, SOURCE_UNREADABLE), never an
    exception: a read error is what a failing disk shows first. `reader` (a
    _CopyReader) reads the copy while this thread reads the source."""
    row = job.row
    dst = os.path.join(dest, row.rel)
    dest_size = job.dest_size
    if dest_size is None:
        try:
            dest_size = os.stat(_io(dst), follow_symlinks=False).st_size
        except FileNotFoundError:
            return VerifyResult("DEST_MISSING", row.rel, row.source_path,
                                "destination file missing")
        except OSError as exc:
            return VerifyResult("DEST_UNREADABLE", row.rel, row.source_path,
                                f"backup copy cannot be read: {_error_text(exc)}")
    if dest_size != row.size:
        return VerifyResult("DEST_SIZE", row.rel, row.source_path,
                            f"destination size {dest_size} != {row.size}")
    if not deep and job.source_listed is not None:
        # the plan listed this very file seconds ago (VERIFY_QUICK_USES_PLAN)
        state = SOURCE_PRESENT
        source_size, source_mtime_ns = job.source_listed
    else:
        state, source_stat = _source_stat(row.source_path)
        source_size = source_stat.st_size if source_stat is not None else None
        source_mtime_ns = source_stat.st_mtime_ns if source_stat is not None else None
    tolerance = int(MTIME_TOLERANCE_S * 1_000_000_000)
    # a TIFF kept as JXL: the source is the TIFF the conversion recorded, the
    # copy is the JXL with its own size and hash
    conv = job.converted
    source_want = ((conv.source_size, conv.source_mtime_ns, conv.source_sha256)
                   if conv is not None else (row.size, row.mtime_ns, row.sha256))
    source_same = (state == SOURCE_PRESENT and source_size == source_want[0]
                   and abs(_db_ns(source_mtime_ns) - source_want[1]) <= tolerance)
    # The backup copy is judged BEFORE the source: when the original is gone
    # or changed, the copy may be the only one left, and its health matters
    # most. A copy with a catalog hash is always read; one without is read
    # only to be compared with a source that still has the row's size and date.
    hash_dst = hash_src = dest_error = source_error = None
    # before a byte of it is read (v0.14.1): what the next backup compares (_quiet_edits)
    changed = _change_time(row.source_path) if deep and source_same else None
    if deep and (row.sha256 or source_same):
        if source_same and reader is not None and reader.parallel(dst, row.source_path):
            waiting = reader.start(dst)
            hash_src, source_error = _hash_or_error(row.source_path)
            hash_dst, dest_error = waiting()
        else:
            hash_dst, dest_error = _hash_or_error(dst)
            copy_bad = dest_error is not None or bool(row.sha256 and hash_dst != row.sha256)
            if source_same and not copy_bad:
                hash_src, source_error = _hash_or_error(row.source_path)
    if dest_error is not None:
        return VerifyResult("DEST_UNREADABLE", row.rel, row.source_path,
                            f"backup copy cannot be read: {_error_text(dest_error)}")
    dest_verified = False
    if deep and row.sha256:
        if hash_dst != row.sha256:
            return VerifyResult("DEST_CORRUPT", row.rel, row.source_path,
                                "destination sha256 differs from the catalog")
        dest_verified = True
        if conv is not None and conv.kind != "jpeg":
            # a JPEG's JXL carries no marks (they would break its rebuilding):
            # it was proven byte for byte when it was made
            sums = [value.casefold()
                    for value in _jxl_tokens(dst).get("jxlphoto-srcsum", [])]
            if _jxlphoto_srcsum(conv.source_sha256) not in sums:
                return VerifyResult("DEST_NOT_FROM_SOURCE", row.rel, row.source_path,
                                    "the JXL does not say it was made from the TIFF the "
                                    "catalog recorded (jxlphoto-srcsum, JP-5)")
    copy_note = "; backup copy hash verified" if dest_verified else ""
    if state == SOURCE_MISSING:
        return VerifyResult("SOURCE_MISSING", row.rel, row.source_path,
                            "source file missing" + copy_note, dest_verified=dest_verified)
    if state == SOURCE_UNREADABLE:
        return VerifyResult("SOURCE_UNREADABLE", row.rel, row.source_path,
                            "source cannot be read (not proof that it is gone)" + copy_note,
                            dest_verified=dest_verified)
    if not source_same:
        return VerifyResult("SOURCE_CHANGED", row.rel, row.source_path,
                            "source size/mtime differ from the catalog" + copy_note,
                            dest_verified=dest_verified)
    if not deep:
        return VerifyResult("OK", row.rel, row.source_path, "")
    if source_error is not None:
        return VerifyResult("SOURCE_UNREADABLE", row.rel, row.source_path,
                            f"source cannot be read: {_error_text(source_error)}" + copy_note,
                            dest_verified=dest_verified)
    if row.sha256:
        seen = (conv.source_key if conv is not None else row.key, changed, hash_src,
                source_want[2]) if changed else None
        if hash_src != source_want[2]:
            return VerifyResult("SOURCE_CORRUPT_SUSPECT", row.rel, row.source_path,
                                "source sha256 differs from the catalog with same size/mtime",
                                dest_verified=dest_verified, seen=seen)
        return VerifyResult("OK", row.rel, row.source_path, "", dest_verified=dest_verified, seen=seen)
    if hash_src == hash_dst:
        return VerifyResult("HASH_FILLED", row.rel, row.source_path,
                            "hash recorded", new_hash=hash_dst, dest_verified=True,
                            seen=(row.key, changed, hash_src, hash_src) if changed else None)
    return VerifyResult("DEST_DIFFERS", row.rel, row.source_path,
                        "destination differs from the source (no catalog hash)")


def _key_under_prefixes(key, prefixes):
    for prefix in prefixes:
        if prefix == "" or key == prefix or key.startswith(prefix + "\\"):
            return True
    return False


def _list_dest_sizes(jobs, dest):
    """Quick verify: the size of every job's copy that a listing of its folder
    answers (see _file_statuses); the others are asked one by one."""
    by_folder = {}
    for job in jobs:
        dst = os.path.join(dest, job.row.rel)
        by_folder.setdefault(os.path.dirname(dst), []).append((job, os.path.basename(dst)))
    for folder, items in by_folder.items():
        listed = _list_dest_folder(folder)
        if not listed:
            continue
        for job, name in items:
            hit = listed.get(name)
            if hit is not None:
                job.dest_size = hit[0]


def _listed_sources(jobs, planned_files):
    """Quick verify (VERIFY_QUICK_USES_PLAN): the size and date the plan's own
    listing gave for each job's source, when the plan holds that very file
    (same path) -- one question less per file. A row whose source the plan
    does not hold is still asked (_source_stat: missing needs proof)."""
    by_key = {planned_file.rel.casefold(): planned_file for planned_file in planned_files}
    for job in jobs:
        planned_file = by_key.get(job.row.key)
        if (planned_file is not None
                and os.path.normcase(planned_file.src) == os.path.normcase(job.row.source_path)):
            job.source_listed = (planned_file.size, planned_file.mtime_ns)


def _found_elsewhere(jobs, planned_files):
    """A library under another letter or folder (v0.14.1): the catalog keeps the place a file was
    copied from, on purpose (_find_orphans, the mirror), and every one was SOURCE_MISSING here.
    A file that is not at that place, and that this run's plan finds elsewhere for the same
    name in the backup, is checked there: its size, date and bytes decide, as ever. One the
    plan does not select any more (a RAW whose export was deleted) is looked for under the
    same folders, by its name in the backup; in more than one of them: left as it is. The
    place in the catalog is not written. Returns how many."""
    places, bases = {}, set()
    for item in planned_files:
        rel = _own_rel(item)
        places[rel.casefold()] = item.src
        if os.path.normcase(item.src).endswith(os.sep + os.path.normcase(rel)):
            bases.add(os.path.normcase(item.src[:-len(rel)]))
    count = 0
    for job in jobs:
        name = job.converted.source_key if job.converted is not None else job.row.rel
        src = places.get(name.casefold())
        if src is None and _source_state(job.row.source_path) != SOURCE_PRESENT:
            found = [path for path in (os.path.join(base, os.path.normpath(name)) for base in bases)
                     if _source_state(path) == SOURCE_PRESENT]
            src = found[0] if len(found) == 1 else None
        if (src is not None and os.path.normcase(src) != os.path.normcase(job.row.source_path)
                and _source_state(job.row.source_path) != SOURCE_PRESENT):
            job.row = _replace_fields(job.row, source_path=src)
            count += 1
    return count


def _run_verify(args, log, plan_fn=None):
    dest = os.path.abspath(args.dest)
    if not os.path.isdir(_io(dest)):
        print(f"destination does not exist: {dest}", file=sys.stderr)
        return 2
    if args.expect_backup_id:
        found = read_backup_id(dest)
        if found != args.expect_backup_id:
            print(f"Destination {dest} is not the expected backup "
                  f"(expected {args.expect_backup_id}, found {found or 'no backup here'})",
                  file=sys.stderr)
            log.log("ERROR expected backup ID does not match")
            return 2
    try:
        catalog = _Catalog(dest, create=False)
    except (RuntimeError, FileNotFoundError) as exc:
        print(str(exc), file=sys.stderr)
        log.log(f"ERROR {exc}")
        return 2
    deep = args.verify == "full"
    if not deep and args.max_gb > 0:
        log.log("max-gb ignored (quick verify)")
    reader = _CopyReader() if deep and VERIFY_PARALLEL else None
    try:
        return _verify_catalog(args, log, plan_fn, dest, catalog, deep, reader)
    except sqlite3.Error as exc:
        message = f"cannot read catalog {catalog.path}: {exc}"
        print(message, file=sys.stderr)
        log.log(f"ERROR {message}")
        return 2
    finally:
        if reader is not None:
            reader.close()
        catalog.close()


def _verify_catalog(args, log, plan_fn, dest, catalog, deep, reader):
    """The verify itself (catalog open). What it has checked is written to
    the catalog every VERIFY_COMMIT_S, in one short transaction, and its
    summary and _verify.csv are written also when it is interrupted: hours of
    reading are never lost to a Ctrl+C or to a task that ran out of time."""
    good = {"OK", "HASH_FILLED"}
    planned = (plan_fn or plan)(args)
    for error in planned.errors:
        log.log(error)
    for warning in planned.warnings:
        log.log(warning)
    for link in planned.links:
        log.log(f"LINK not followed {link}")
    for link in planned.cache_links:
        log.log(f"CACHE LINK not followed {link}")
    for folder in planned.skipped_folders:
        log.log(f"SKIPPED FOLDER {folder}")
    reserved = _reserved_rel_error(planned)
    if reserved:
        print(reserved, file=sys.stderr)
        log.log(f"ERROR {reserved}")
        return 2
    rows = {row.key: row for row in catalog.all_rows()}
    converted = catalog.converted_rows()
    db_keys = set(rows)
    prefixes = _source_prefixes(planned)
    checked = set()
    results = []
    planned_jobs = []
    catalog_jobs = []
    planned.listed = None
    uncatalogued = [planned_file for planned_file in planned.files
                    if planned_file.rel.casefold() not in rows]
    for status in _file_statuses(uncatalogued, dest):
        planned_file = status.planned
        key = planned_file.rel.casefold()
        if key in checked:
            continue
        if planned_file.convert and planned_file.rel[:-len(".jxl")].casefold() in rows:
            checked.add(key)        # its conversion failed: the TIFF copy is checked below
            continue
        if status.status == ST_NEW:
            results.append(VerifyResult("NOT_BACKED_UP", planned_file.rel, planned_file.src,
                                        "no destination file and no catalog row"))
            checked.add(key)
            continue
        row = _Row(key, planned_file.rel, planned_file.size, _db_ns(planned_file.mtime_ns),
                   None, planned_file.src)
        # nobody knows whose file it is: it gets its row only once both were read and are the
        # same (v0.14.1; before, any file of the source's size got one, and a restore gave
        # another program's file back as the photo)
        rows[key] = row
        planned_jobs.append(_VerifyJob(row, False, converted=converted.get(key),
                                       unrecorded=planned_file))
        checked.add(key)
    outside = []
    for key, row in rows.items():
        if key in checked:
            continue
        if not _key_under_prefixes(key, prefixes):
            outside.append(row)
            continue
        catalog_jobs.append(_VerifyJob(row, key in db_keys, converted=converted.get(key)))
        checked.add(key)
    elsewhere = _found_elsewhere(catalog_jobs, planned.files)
    if elsewhere:
        log.out(f"{_num(elsewhere)} files are not where the catalog says they were copied from; this run "
                f"found them at another place (a new drive letter or folder) and checks them there")
    budget = args.max_gb * 1e9 if deep and args.max_gb > 0 else None
    if budget is not None:
        catalog_jobs.sort(key=lambda job: (job.row.verified_at is not None,
                                           job.row.verified_at or "",
                                           job.row.copied_at or ""))
    if not deep:
        _list_dest_sizes(planned_jobs + catalog_jobs, dest)
        if VERIFY_QUICK_USES_PLAN:
            _listed_sources(planned_jobs + catalog_jobs, planned.files)
    catalog_bytes = sum(job.row.size for job in catalog_jobs)
    total_bytes = 0
    if deep:
        total_bytes = sum(job.row.size for job in planned_jobs) + (
            catalog_bytes if budget is None else min(catalog_bytes, budget))
    job_count = len(results) + len(planned_jobs) + len(catalog_jobs)
    done_bytes = 0
    started = time.monotonic()
    last_report = started
    last_write = started
    speed = _Speed()
    now = datetime.now().isoformat(timespec="seconds")
    marks = []              # (key, new hash or None, the PlannedFile of a file that gets its
                            # row now, or None): verified, not yet in the catalog
    seen = []               # (key, change time, SHA-256, the recorded one) of the sources that were read
    catalog_error = None
    stopped = False         # the destination went away: nothing after it was checked

    def write_marks():
        """Record what was verified since the last write. The transaction is
        open only for this moment: a backup started meanwhile is not locked
        out for the hours a full verify takes."""
        nonlocal catalog_error, last_write
        last_write = time.monotonic()
        if catalog_error is not None or not (marks or seen):
            return
        try:
            for note in seen:
                catalog.note_source(*note)
            seen.clear()
            for key, new_hash, unrecorded in marks:
                if unrecorded is not None:
                    catalog.upsert(unrecorded, new_hash)
                    catalog.set_verified(key, now)
                elif new_hash is not None:
                    catalog.set_hash_verified(key, new_hash, now)
                else:
                    catalog.set_verified(key, now)
            catalog.commit()
        except sqlite3.Error as exc:
            catalog_error = str(exc) or type(exc).__name__
            log.log(f"CATALOG NOT WRITTEN ({catalog_error})")
        marks.clear()

    def verify_one(job):
        """Verify one row; True when it got a verified_at (it leaves the
        front of the rolling queue)."""
        nonlocal done_bytes, last_report, stopped
        result = _verify_row(job, dest, deep, reader)
        if result.status in ("DEST_MISSING", "DEST_UNREADABLE") and not _dest_available(dest):
            stopped = True
            return False
        results.append(result)
        if result.status != "OK":
            log.log(f"{result.status} {result.rel}"
                    + (f": {result.detail}" if result.detail else ""))
        if deep:
            done_bytes += job.row.size
            if time.monotonic() - last_report >= PROGRESS_EVERY_S:
                print(f"[{len(results)}/{job_count}] {_gb(done_bytes)}/{_gb(total_bytes)}  "
                      f"{speed.text(done_bytes, total_bytes)}")
                last_report = time.monotonic()
        verified = (result.status in ("HASH_FILLED", "OK") or result.dest_verified)
        # Only a full verify reads the files: a quick one never records
        # verified_at, or it would reset the --max-gb queue (B23).
        if result.seen is not None and (job.in_catalog or result.status == "HASH_FILLED"):
            seen.append(result.seen)
        filled = result.status == "HASH_FILLED"
        if deep and verified and (job.in_catalog or job.unrecorded is not None and filled):
            marks.append((job.row.key, result.new_hash if filled else None, job.unrecorded))
            if time.monotonic() - last_write >= VERIFY_COMMIT_S:
                write_marks()
        return verified

    checked_jobs = []
    deferred = []
    interrupted = False
    try:
        for job in planned_jobs:
            verify_one(job)
            if stopped:
                break
        used = 0
        for index, job in enumerate(catalog_jobs):
            if stopped:
                break
            if budget is not None and used and used + job.row.size > budget:
                deferred = catalog_jobs[index:]
                break
            checked_jobs.append(job)
            # A row that stays without verified_at (DEST_CORRUPT, DEST_MISSING,
            # ...) is checked again every run and keeps the exit code 1; its
            # size goes back to the --max-gb budget, so it can never hold the
            # rest of the backup back from being verified.
            if verify_one(job):
                used += job.row.size
    except KeyboardInterrupt:
        interrupted = True
        _tell("Ctrl+C: stopping -- what was checked is recorded and listed (a few seconds)...")
    write_marks()
    counts = {}
    for result in results:
        counts[result.status] = counts.get(result.status, 0) + 1
    summary = f"Verify {args.verify}: {_num(len(results))} files  " + "  ".join(
        f"{status} {_num(counts[status])}" for status in sorted(counts))
    log.out(summary)
    if interrupted or stopped:
        why = ("INTERRUPTED" if interrupted else
               f"STOPPED: the destination is not available any more ({dest})")
        log.out(f"{why}: {_num(job_count - len(results))} of {_num(job_count)} files were "
                f"not checked; what was checked is recorded")
    if budget is not None:
        log.out(f"Rolling verify: checked {_num(len(checked_jobs))} files / "
                f"{_gb(sum(job.row.size for job in checked_jobs))}, "
                f"deferred {_num(len(deferred))} files / "
                f"{_gb(sum(job.row.size for job in deferred))} "
                f"(oldest verification first; the next run continues; "
                f"a row with a problem does not count against --max-gb)")
    if outside:
        log.out(f"{_num(len(outside))} files / {_gb(sum(row.size for row in outside))} "
                f"of the catalog are outside these sources: not checked")
    if planned.errors:
        log.out(f"Errors: {_num(len(planned.errors))} folders/files could not be read -> {log.path}")
    gone_lines = getattr(args, "gone_lines", None)
    if gone_lines:
        log.out(_gone_lines_text(gone_lines))
    if catalog_error is not None:
        log.out(f"CATALOG: the dates of this verification could not be recorded "
                f"({catalog_error})")
    listed = [result for result in results if VERIFY_CSV_OK or result.status != "OK"]
    log.csv("_verify.csv", ["status", "rel", "source_path", "detail"],
            [(result.status, result.rel, result.source_path, result.detail)
             for result in listed])
    if len(listed) != len(results):
        log.log(f"_verify.csv: {_num(len(results) - len(listed))} OK files not listed "
                f"(VERIFY_CSV_OK)")
    status_by_rel = {result.rel: result.status for result in results}
    plan_rows = []
    for planned_file in planned.files:
        status = status_by_rel.get(planned_file.rel, "")
        if VERIFY_CSV_OK or status not in ("OK", ""):
            plan_rows.append((status, planned_file.category, planned_file.size,
                              _csv_date(planned_file.mtime_ns), planned_file.src,
                              planned_file.rel))
    log.csv("_plan.csv", ["action", "category", "size", "mtime", "src", "rel"], plan_rows)
    if interrupted:
        print("Interrupted.", file=sys.stderr)
        log.log("Interrupted.")
        return 130
    bad = [result for result in results if result.status not in good]
    return 1 if bad or planned.errors or stopped or catalog_error is not None or gone_lines else 0


def _build_parser():
    parser = argparse.ArgumentParser(
        prog="selective_backup.py",
        description="Selective backup of a photo archive (source is read-only).")
    parser.add_argument("--source", action="append", default=None, metavar="PATH",
                        help="folder to back up (repeatable; required but with --space-report)")
    parser.add_argument("--dest", required=True, metavar="PATH",
                        help="destination root")
    parser.add_argument("--base", default=None, metavar="PATH",
                        help="base for the relative layout (default: drive root of each source)")
    parser.add_argument("--export-formats", default=EXPORT_FORMATS, metavar="SPEC",
                        help="all, a>b>c fallback, or a+b multiple (default: %(default)s)")
    parser.add_argument("--exclude-export-subfolders", default=EXCLUDE_EXPORT_SUBFOLDERS,
                        metavar="NAMES", help="';'-separated subfolders skipped inside export folders")
    parser.add_argument("--export-name-contains", default=EXPORT_NAME_CONTAINS, metavar="TEXT",
                        help="a folder whose name contains this (any case) is an export folder")
    parser.add_argument("--exclude-export-names", default=EXPORT_NAME_EXCLUDE, metavar="NAMES",
                        help="';'-separated exact folder names that are not export folders")
    parser.add_argument("--unselected",
                        choices=("skip", "raw", "raw_or_jpeg", "raw_jpeg", "all"),
                        default=UNSELECTED,
                        help="originals of photos that were not exported (default: %(default)s)")
    parser.add_argument("--unexported", choices=("skip", "copy"), default=UNEXPORTED,
                        help="folders without an export (default: %(default)s)")
    parser.add_argument("--c1-cache", action="store_true", default=COPY_CAPTUREONE_CACHE,
                        help="also copy the Capture One Cache folders")
    parser.add_argument("--no-c1-cache", dest="c1_cache", action="store_false",
                        default=COPY_CAPTUREONE_CACHE,
                        help="do not copy the Capture One Cache folders "
                             "(default: COPY_CAPTUREONE_CACHE)")
    parser.add_argument("--derivatives", action="store_true", default=COPY_JXLPHOTO_DERIVATIVES,
                        help="also copy the JXLs jxl-photo derived from a master that is copied "
                             "(sRGB/mobile copies; skipped by default, the master remakes them)")
    parser.add_argument("--no-derivatives", dest="derivatives", action="store_false",
                        default=COPY_JXLPHOTO_DERIVATIVES,
                        help="skip those JXLs (default: COPY_JXLPHOTO_DERIVATIVES)")
    parser.add_argument("--exclude-folders", default=EXCLUDE_FOLDERS, metavar="NAMES",
                        help="';'-separated folder names skipped anywhere")
    parser.add_argument("--verify-copy", choices=("none", "size", "hash"), default=VERIFY_COPY,
                        help="verification of each copy (default: %(default)s)")
    parser.add_argument("--update-changed", action="store_true",
                        help="replace every changed file, the old copy to versions\\; also makes "
                             "again a JXL of another profile, and sets older JXL aside (more than "
                             "--changed replace)")
    parser.add_argument("--changed", choices=CHANGED_ANSWERS, default=None,
                        help="the photos that changed on the source since they were backed up: "
                             "replace = copy them, the old versions go to versions\\; keep = the "
                             "backup keeps the old versions (exit 0); ask = ask, also with --yes. "
                             "Not given: a person is asked; with --yes they stay, are named, and "
                             "the exit code is 1")
    parser.add_argument("--allow-mass-change", action="store_true",
                        help="replace the changed photos also when they are far more than usual "
                             "(CHANGED_ODD_MIN, CHANGED_ODD_PERCENT, CHANGED_ODD_MANY), without "
                             "typing their number")
    parser.add_argument("--allow-smaller", action="append", default=None, metavar="WHAT",
                        help="a changed photo that is now EMPTY or less than half of what the "
                             "backup holds is left, whatever is answered for the others, until a "
                             "person sees it. This lets it through: a path of the backup "
                             "(repeatable), all, all*N (while they are at most N), or none = keep "
                             "the backup's copies, exit 0")
    parser.add_argument("--changed-report", default=None, metavar="FILE",
                        help="write what this run knows about the changed photos to this file "
                             "(JSON; for the menu)")
    parser.add_argument("--no-auto-update", dest="auto_update", action="store_false",
                        default=AUTO_UPDATE,
                        help="do not update changed edit settings/sidecars "
                             "(AUTO_UPDATE_EXTENSIONS) without --update-changed")
    parser.add_argument("--no-detect-moves", dest="detect_moves", action="store_false",
                        default=DETECT_MOVES,
                        help="copy a moved/renamed file again instead of moving its backup copy")
    parser.add_argument("--move-orphans", action="store_true",
                        help="move backup files whose source is gone into the orphans folder")
    parser.add_argument("--tiff", choices=("copy",) + tuple(TIFF_JXL_PROFILES), default="copy",
                        help="TIFFs outside the export folders: copy them as they are, or keep "
                             "them as JXL with this profile of TIFF_JXL_PROFILES (jxl-photo)")
    parser.add_argument("--jpeg", choices=("copy", "jxl"), default="copy",
                        help="JPEGs (exports too): copy them as they are, or keep them as JXL "
                             "-- jxl-photo's lossless transcode, the same bytes back on restore")
    parser.add_argument("--jxlphoto", default=JXLPHOTO, metavar="PATH",
                        help="jxl-photo's jxl_photo.py or jxl-photo.exe, for --tiff and --jpeg "
                             "(default: JXLPHOTO)")
    parser.add_argument("--work-dir", default=JXL_WORK_DIR, metavar="PATH",
                        help="where the conversions of --tiff and --jpeg run, each in a folder "
                             "of its own (default: JXL_WORK_DIR; empty = the system's temp folder)")
    parser.add_argument("--no-convert", action="store_true",
                        help="the conversion off for this run (a slow computer, a trip): a "
                             "TIFF or JPEG of --tiff/--jpeg that is new or changed is copied as "
                             "it is; the JXL already in the backup stay, unless their file "
                             "changed. A later run without it converts what this one copied")
    parser.add_argument("--retry-conversions", action="store_true",
                        help="try again the TIFFs and JPEGs jxl-photo could not convert in "
                             "CONVERT_GIVE_UP_AFTER runs in a row (after a new libjxl, say)")
    parser.add_argument("--reconvert-older", action="store_true",
                        help="make again every TIFF kept as JXL whose JXL was made by an older "
                             "jxl-photo than the one this run uses (a version it cannot read "
                             "counts as older; a newer or the same one is left alone); the old "
                             "JXL goes to versions (a mirror: its trash). One run; a JPEG's JXL "
                             "is never made again (the same bytes come back). Not with "
                             "--no-convert")
    parser.add_argument("--adopt-by-hash", action=argparse.BooleanOptionalAction,
                        default=ADOPT_BY_HASH,
                        help="a backup file with no catalog row (made by another program) is "
                             "adopted only when its bytes are the source's (both are read); "
                             "the same size with another date is adopted too, its date set to "
                             "the source's (default: ADOPT_BY_HASH)")
    parser.add_argument("--expect-backup-id", default=None, metavar="ID",
                        help="abort unless the destination holds this backup ID")
    parser.add_argument("--space-margin-gb", type=float, default=SPACE_MARGIN_GB, metavar="N",
                        help="free space kept on the destination (default: %(default)s)")
    parser.add_argument("--allow-undated", action="append", default=None, metavar="WHAT",
                        help="a photo that changed without a new date (the same date and size, "
                             "other bytes) is left by --update-changed and --changed always until "
                             "a person sees it. This lets it through: a path of the backup "
                             "(repeatable), @FILE (paths, one a line), all, or none = keep the "
                             "backup's copies, exit 0")
    parser.add_argument("--check-gb", type=float, default=CHECK_MAX_GB, metavar="N",
                        help="read at most N GB a run of the backup's files whose date is not the "
                             "one it recorded, and N GB of the source's files that something wrote "
                             "to or touched since their backup, with the same size: only other "
                             "bytes are a change; 0 = no limit (default: CHECK_MAX_GB)")
    parser.add_argument("--versions-keep-days", type=_keep_days_arg, default=VERSIONS_KEEP_DAYS,
                        metavar="N|never",
                        help="days a run folder of versions\\ is kept, then deleted by the next "
                             "real run; 0 = not kept (deleted at once, the number of files is "
                             "typed); never = only when space is short (default: "
                             "VERSIONS_KEEP_DAYS)")
    parser.add_argument("--originals-keep-days", type=_keep_days_arg,
                        default=ORIGINALS_KEEP_DAYS, metavar="N|never",
                        help="the same for originals\\, the TIFF copies a JXL replaced "
                             "(default: ORIGINALS_KEEP_DAYS)")
    parser.add_argument("--space-report", action="store_true",
                        help="with --dest only: what the backup holds set aside (old versions, "
                             "TIFF originals, the mirror's trash), when each is deleted and what "
                             "deleting it would free; reads only the destination")
    parser.add_argument("--resume", action="store_true",
                        help="go on with the plan the last real run of this backup saved "
                             "(RESUME_FILE), without listing the sources again: only the copies "
                             "and conversions it left, each file checked first. The other options "
                             "must be the plan's; no orphans, moves or deletions (a full run does "
                             "them); refused, exit 2, when the plan does not match")
    parser.add_argument("--dry-run", action="store_true",
                        help="plan and log, copy nothing")
    parser.add_argument("--verify", choices=("quick", "full"), default=None,
                        help="verify an existing backup (no copy)")
    parser.add_argument("--max-gb", type=float, default=VERIFY_MAX_GB, metavar="N",
                        help="with --verify full: verify at most N GB, oldest verification "
                             "first (default: %(default)s = everything)")
    parser.add_argument("--yes", action="store_true",
                        help="do not ask for confirmation")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def main(argv=None):
    _start_output()
    _STOPPING.clear()
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
        if args.reconvert_older and args.no_convert:
            parser.error("--reconvert-older cannot be combined with --no-convert")
        if args.space_report and (args.source or args.verify or args.dry_run or args.resume):
            parser.error("--space-report takes only --dest (it reads the destination, nothing "
                         "else)")
        if not args.space_report and not args.source:
            parser.error("the following arguments are required: --source")
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        return int(code) if isinstance(code, int) else 2
    if args.space_report:
        errors = _store_settings_errors()
        if errors:
            for error in errors:
                print(error, file=sys.stderr)
            return 2
        return _space_report(args)
    errors = _validate_usage(args)
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 2
    stamp = time.strftime("%y%m%d_%H%M%S")
    kind = "verify" if args.verify else "backup"
    _set_console_title(_program_name())
    try:
        log = _Logger(os.path.join(LOG_DIR, f"{stamp}_{kind}"))
    except OSError as exc:
        print(f"cannot write the log directory {LOG_DIR}: {exc}", file=sys.stderr)
        return 2
    try:
        command = sys.argv if argv is None else ["selective_backup.py"] + [str(a) for a in argv]
        log.log("selective_backup " + __version__)
        log.log("command: " + " ".join(command))
        log.log("settings: " + ", ".join(f"{key}={value}" for key, value in sorted(vars(args).items())))
        try:
            if args.verify:
                return _run_verify(args, log)
            return _run_backup(args, log, stamp)
        except KeyboardInterrupt:
            print("Interrupted.", file=sys.stderr)
            log.log("Interrupted.")
            return 130
    finally:
        log.close()


if __name__ == "__main__":
    sys.exit(main())
