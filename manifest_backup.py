#!/usr/bin/env python3
"""manifest_backup - back up each folder with its own mode, in a manifest.

A manifest lists the folders and the mode of each one. The modes table
(backup_modes.csv beside this script, or --modes) says, per mode, what to copy:
the exports and the originals of the exported photos, plus the unselected
originals, plus whole subfolders (AddFolders / AddWhole), the whole folder, or
nothing extra. Each manifest line also chooses how the originals of the photos
that were not exported are kept (Originals: raw, raw+jpeg, all).

The selection itself is made by selective_backup.py's _Planner, where the
safety rules live: this script reads the two tables, builds one planner per
manifest line and hands the result to selective_backup._run_backup, so the
copy, the catalog, the space check, the orphans and the confirmation are the
ones of a normal selective backup, and so is the short list of what it may delete
there (docs/safety.md). A file that a lower mode no longer selects only appears as a
`not_selected` orphan. The source is READ-ONLY. The optional Mirror column is read by
mirror_backup.py only; this script ignores it.

--analyze copies nothing: it prints how many bytes each mode would take in each
folder of the manifest, and writes <stamp>_analysis.csv next to the log.
--resume goes on with the plan the last real run saved, without reading the folders again.

    python manifest_backup.py --manifest backup_manifest.csv --dest H:\\BACKUP --dry-run
    python manifest_backup.py --manifest backup_manifest.csv --dest H:\\BACKUP
    python manifest_backup.py --manifest backup_manifest.csv --analyze
"""

import argparse
import copy
import csv
import dataclasses
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import selective_backup as sb

__version__ = "0.14.3"

# ---- Settings -------------------------------------------------------------------
MODES_FILE = "backup_modes.csv"     # next to this script; --modes reads another
DEFAULT_ORIGINALS = "raw"           # a manifest line with an empty Originals uses this
ORIGINALS_VALUES = {                # manifest Originals -> --unselected / FolderRules.originals
    "raw": "raw_or_jpeg",
    "raw+jpeg": "raw_jpeg",
    "all": "all",
}
ANALYSIS_ORIGINALS = ("raw", "raw+jpeg", "all")   # the --analyze columns
ONLY_GROUPS = {**sb.FORMAT_GROUPS,    # names usable in the Only column -> extensions
               "raw": sb.RAW_EXTENSIONS, "jpeg": sb.JPEG_EXTENSIONS}
MODE_COLUMNS = ("Mode", "Unselected", "AddFolders", "AddWhole", "Exclude", "Whole",
                "Description")
MODE_OPTIONAL_COLUMNS = ("Unexported", "Only", "Skip",   # a table written before them keeps working
                         "LeaveOut")                     # (without LeaveOut: selective_backup.SESSION_LEAVE_OUT)
MANIFEST_COLUMNS = ("Folder", "Mode", "Originals")
MANIFEST_OPTIONAL_COLUMNS = ("Mirror", "Tiff", "Jpeg")  # a manifest written before them keeps working
JPEG_VALUES = ("copy", "jxl")       # the Jpeg column: the JPEGs as they are, or kept as JXL (lossless)
DEFAULT_MIRROR = "disk"             # a manifest line with an empty Mirror: mirror_backup.py removes only what
                                    # is gone from the folder (this script reads the column and ignores it)
MIRROR_VALUES = ("disk", "selection")   # selection: mirror_backup.py also removes what the line no longer selects


class ManifestError(Exception):
    """A bad manifest or modes table: abort before any photo is read."""


@dataclasses.dataclass(frozen=True)
class Mode:
    name: str
    unselected: bool
    add_folders: tuple
    add_whole: tuple
    exclude: tuple
    whole: bool
    description: str = ""
    unexported: bool = False    # folders without an export are copied whole
    skip: bool = False          # this folder stays out of the backup
    only: tuple = ()            # lower-case extensions; every other file is left out
    leave_out: tuple = dataclasses.field(              # session subfolders left out (LeaveOut)
        default_factory=lambda: tuple(sb._split_names(sb.SESSION_LEAVE_OUT)))


@dataclasses.dataclass(frozen=True)
class ManifestRow:
    folder: str
    mode: str
    originals: str
    mirror: str = DEFAULT_MIRROR    # read by mirror_backup.py only
    tiff: str = "copy"              # "copy", or a selective_backup.TIFF_JXL_PROFILES name
    jpeg: str = "copy"              # "copy" or "jxl" (JPEG_VALUES)


def _drive_key(path):
    return os.path.splitdrive(os.path.abspath(path))[0].casefold()


def _read_csv(path, columns, optional=()):
    """[(line, DictReader row), ...] with the comment lines (first field starting
    with '#') removed. A missing file or column is a ManifestError, and so is a
    column that is neither required nor `optional`: a header typed wrong
    ('Unexported ' with a space) would otherwise be ignored and its column read
    as empty."""
    try:
        with open(sb._io(path), newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            if reader.fieldnames is None:
                raise ManifestError(f"{path}: empty file")
            missing = [column for column in columns if column not in reader.fieldnames]
            if missing:
                raise ManifestError(
                    f"{path}: missing column(s): {', '.join(missing)}")
            known = set(columns) | set(optional)
            unknown = [column for column in reader.fieldnames if column not in known]
            if any(not str(column).strip() for column in unknown):
                raise ManifestError(
                    f"{path}: the header has an empty column name: there is probably an "
                    f"extra comma at the end of the lines (an empty cell left in Excel); "
                    f"remove it (known columns: {', '.join(columns + tuple(optional))})")
            if unknown:
                raise ManifestError(
                    f"{path}: unknown column(s): {', '.join(repr(c) for c in unknown)} "
                    f"(known: {', '.join(columns + tuple(optional))})")
            rows = []
            first_name = reader.fieldnames[0]
            for line, row in enumerate(reader, 2):
                first = row.get(first_name) or ""
                if str(first).startswith("#"):
                    continue
                extra = [value for value in (row.get(None) or []) if str(value).strip()]
                if extra:
                    raise ManifestError(f"{path} line {line}: more values than columns: "
                                        + ", ".join(repr(value) for value in extra))
                rows.append((line, row))
            return rows
    except ManifestError:
        raise
    except FileNotFoundError:
        raise ManifestError(f"file not found: {path}")
    except UnicodeDecodeError:
        raise ManifestError(f"{path}: not UTF-8 (in Excel, save as 'CSV UTF-8')")
    except csv.Error as exc:
        raise ManifestError(f"{path}: not a valid CSV: {exc}")
    except OSError as exc:
        raise ManifestError(f"cannot read {path}: {exc}")


def _yes_no(row, column, path, line):
    value = str(row.get(column) or "").strip().casefold()
    if value == "yes":
        return True
    if value == "no":
        return False
    raise ManifestError(f"{path} line {line}: {column} must be yes or no, not "
                        f"{row.get(column)!r}")


def _only_extensions(value, path, line):
    """The Only column: group names of ONLY_GROUPS and/or .extensions."""
    extensions = []
    for token in sb._split_names(value):
        folded = token.casefold()
        if folded.startswith(".") and len(folded) > 1:
            extensions.append(folded)
        elif folded in ONLY_GROUPS:
            extensions.extend(ONLY_GROUPS[folded])
        else:
            raise ManifestError(f"{path} line {line}: Only: unknown {token!r} (use "
                                + ", ".join(ONLY_GROUPS) + " or .ext)")
    return tuple(extensions)


def read_modes(path):
    """The modes table: {mode name: Mode}, in file order."""
    modes = {}
    for line, row in _read_csv(path, MODE_COLUMNS, MODE_OPTIONAL_COLUMNS):
        name = str(row.get("Mode") or "").strip()
        if not name:
            raise ManifestError(f"{path} line {line}: empty Mode")
        if name in modes:
            raise ManifestError(f"{path} line {line}: mode {name!r} repeated")
        unselected = _yes_no(row, "Unselected", path, line)
        whole = _yes_no(row, "Whole", path, line)
        add_folders = tuple(sb._split_names(row.get("AddFolders") or ""))
        add_whole = tuple(sb._split_names(row.get("AddWhole") or ""))
        exclude = tuple(sb._split_names(row.get("Exclude") or ""))
        # an optional column: a table written before it existed keeps working
        unexported = (_yes_no(row, "Unexported", path, line)
                      if str(row.get("Unexported") or "").strip() else False)
        if whole and (add_folders or add_whole or unexported):
            raise ManifestError(f"{path} line {line}: Whole=yes cannot be combined "
                                f"with AddFolders, AddWhole or Unexported")
        only = _only_extensions(row.get("Only") or "", path, line)
        skip = (_yes_no(row, "Skip", path, line)
                if str(row.get("Skip") or "").strip() else False)
        if skip and (unselected or whole or add_folders or add_whole or unexported or only):
            raise ManifestError(f"{path} line {line}: Skip=yes cannot be combined with "
                                f"anything that copies files")
        if "LeaveOut" in row:       # the column is there; an empty cell leaves nothing out
            leave_out = tuple(sb._split_names(row.get("LeaveOut") or ""))
        else:                       # a table written before it: as v0.12.1 (every subfolder)
            leave_out = tuple(sb._split_names(sb.SESSION_LEAVE_OUT))
        if "LeaveOut" in row and leave_out and (whole or skip):
            raise ManifestError(f"{path} line {line}: LeaveOut cannot be combined with "
                                f"{'Whole=yes' if whole else 'Skip=yes'}: that mode walks "
                                f"no session (leave LeaveOut empty)")
        modes[name] = Mode(name, unselected, add_folders, add_whole, exclude, whole,
                           str(row.get("Description") or "").strip(), unexported, skip, only,
                           leave_out)
    return modes


def read_manifest(path, modes, gone=None):
    """The manifest lines, each checked before any photo is read. `gone` (a list): the
    folder of a line that is not there while its disk is -- the system says so and the folder
    above can be listed -- goes in it, and the other lines stay; else such a line is an error,
    as a disk that is not there always is, and as a manifest whose folders are all gone."""
    rows = []
    missing = []
    seen = set()
    drives = set()
    for line, row in _read_csv(path, MANIFEST_COLUMNS, MANIFEST_OPTIONAL_COLUMNS):
        folder = str(row.get("Folder") or "").strip()
        mode = str(row.get("Mode") or "").strip()
        originals = str(row.get("Originals") or "").strip().casefold() or DEFAULT_ORIGINALS
        mirror = str(row.get("Mirror") or "").strip().casefold() or DEFAULT_MIRROR
        tiff = str(row.get("Tiff") or "").strip() or "copy"
        profiles = {name.casefold(): name for name in sb.TIFF_JXL_PROFILES}
        if tiff.casefold() != "copy" and tiff.casefold() not in profiles:
            raise ManifestError(f"{path} line {line}: Tiff must be copy or a profile of "
                                f"TIFF_JXL_PROFILES ({', '.join(sb.TIFF_JXL_PROFILES)}), "
                                f"not {tiff!r}")
        tiff = "copy" if tiff.casefold() == "copy" else profiles[tiff.casefold()]
        jpeg = str(row.get("Jpeg") or "").strip().casefold() or "copy"
        if jpeg not in JPEG_VALUES:
            raise ManifestError(f"{path} line {line}: Jpeg must be {' or '.join(JPEG_VALUES)}, "
                                f"not {jpeg!r}")
        if not folder:
            raise ManifestError(f"{path} line {line}: empty Folder")
        if mode not in modes:
            raise ManifestError(f"{path} line {line}: unknown mode {mode!r}")
        if originals not in ORIGINALS_VALUES:
            raise ManifestError(f"{path} line {line}: Originals must be one of "
                                + ", ".join(ORIGINALS_VALUES)
                                + f", not {originals!r}")
        if mirror not in MIRROR_VALUES:
            raise ManifestError(f"{path} line {line}: Mirror must be one of "
                                + ", ".join(MIRROR_VALUES)
                                + f", not {row.get('Mirror')!r}")
        folder = os.path.abspath(folder)
        lost = not os.path.isdir(sb._io(folder))
        if lost and (gone is None or sb._source_state(folder) != sb.SOURCE_MISSING):
            raise ManifestError(f"{path} line {line}: folder does not exist: {folder}")
        key = os.path.normcase(folder)
        if key in seen:
            raise ManifestError(f"{path} line {line}: folder repeated: {folder}")
        seen.add(key)
        drives.add(_drive_key(folder))
        if lost:
            missing.append((line, folder))
            continue
        rows.append(ManifestRow(folder, mode, originals, mirror, tiff, jpeg))
    if missing and not rows:
        raise ManifestError(f"{path} line {missing[0][0]}: folder does not exist: {missing[0][1]}"
                            + (f" (nor any other of its {len(missing)} folders)"
                               if len(missing) > 1 else ""))
    if not rows:
        raise ManifestError(f"{path}: no manifest lines")
    if len(drives) > 1:
        raise ManifestError(f"{path}: folders on more than one drive: "
                            + ", ".join(sorted(drives)))
    contains = sb.EXPORT_NAME_CONTAINS.casefold()
    not_exports = sb._fold_set(sb.EXPORT_NAME_EXCLUDE)
    for row in rows:
        name = os.path.basename(row.folder).casefold()
        if (contains in name and name not in not_exports
                and any(other is not row and sb._is_under(row.folder, other.folder)
                        for other in rows)):
            raise ManifestError(f"{path}: {row.folder} is an export folder below another "
                                f"line: that line would no longer see its session's "
                                f"export and would lose the originals. List the session "
                                f"folder instead.")
    if gone is not None:
        gone.extend(folder for _line, folder in missing)
    return rows


_BESIDE_COUNT_MAX = 100_000         # files counted in a folder no line covers; then "more than"


def _count_files(folder):
    """(files, note) of a folder no line covers: links are not followed, what cannot be read is said."""
    count, note, stack = 0, "", [folder]
    while stack:
        try:
            with os.scandir(sb._io(stack.pop())) as entries:
                for entry in entries:
                    if entry.is_symlink() or entry.is_junction():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
                    else:
                        count += 1
        except OSError:
            note = " (not all of it could be read)"
        if count > _BESIDE_COUNT_MAX:
            return _BESIDE_COUNT_MAX, " or more"
    return count, note


def _name_shape(name):
    """What makes two folder names of one kind: `2028` as `2027`, `260412_Aso` as `260301_Rio`
    (as many digits at the beginning), `Photos 2028` as `Photos 2027` (alike but for the digits)."""
    digits = re.match(r"[0-9]+", name)
    if digits:
        return len(digits.group())
    return re.sub(r"[0-9]", "#", name.casefold()) if re.search(r"[0-9]", name) else None


def folders_beside(folders, dest, skip_names=frozenset()):
    """[(folder, files or None, note)]: folders beside the listed ones that no line covers and
    that hold a file (a year begun since the manifest was written). Named: one whose name is of
    the kind of a listed folder beside it (_name_shape), anywhere; and every other one when
    two or more folders of that place are listed -- but not at the root of a drive or a share,
    which holds everything else too. The backup itself and folders skipped by name are none."""
    def above(folder):
        while os.path.dirname(folder) != folder:
            folder = os.path.dirname(folder)
            yield folder
    written = {os.path.normcase(os.path.abspath(folder)): os.path.abspath(folder) for folder in folders}
    listed = set(written)
    holds_one = {parent for folder in listed for parent in above(folder)}
    places = {}                         # {place: [as it is written, the shape of each listed folder in it]}
    for folder in sorted(listed):
        if os.path.dirname(folder) != folder and not any(parent in listed for parent in above(folder)):
            places.setdefault(os.path.dirname(folder), [os.path.dirname(written[folder])]).append(
                _name_shape(os.path.basename(folder)))
    found = []
    for parent, *shapes in places.values():
        root = os.path.dirname(parent) == parent
        try:
            with os.scandir(sb._io(parent)) as entries:
                beside = [(entry.name, entry.is_symlink() or entry.is_junction())
                          for entry in entries if entry.is_dir() or entry.is_junction()]
        except OSError:
            continue                    # the listed folders say what cannot be read
        for name, link in sorted(beside, key=lambda item: item[0].casefold()):
            path = os.path.join(parent, name)
            key = os.path.normcase(path)
            if (name.casefold() in skip_names or key in listed or key in holds_one
                    or sb._is_under(dest, path) or sb._is_under(path, dest)):
                continue
            shape = _name_shape(name)
            if not (shape is not None and shape in shapes) and (root or len(shapes) < 2):
                continue
            if link:
                found.append((path, None, "a link to another place, not looked into"))
                continue
            files, note = _count_files(path)
            if files or note:
                found.append((path, files, note))
    return found


def _with_what_no_line_covers(plan, rows, gone, args, log):
    """The joined plan with the folders beside the listed ones (folders_beside), named in the log."""
    skip = sb._fold_set(sb.SYSTEM_SKIP_FOLDERS) | sb._fold_set(args.exclude_folders)
    plan.beside = folders_beside([row.folder for row in rows] + list(gone), os.path.abspath(args.dest),
                                 skip)
    for folder, files, note in plan.beside:
        log.log(f"NOT IN THE MANIFEST {folder}: {'' if files is None else f'{files} files'}{note}")
    return plan


def _row_unselected(mode, originals):
    return ORIGINALS_VALUES[originals] if mode.unselected else "skip"


def _row_rules(mode, originals, tiff="copy", jpeg="copy"):
    return sb.FolderRules(add_filtered=mode.add_folders, add_whole=mode.add_whole,
                          exclude=mode.exclude, whole=mode.whole,
                          originals=ORIGINALS_VALUES[originals],
                          skip=mode.skip, only=mode.only, leave_out=mode.leave_out,
                          tiff=tiff, jpeg=jpeg)


def _line_rules(rows, modes):
    """[(folder, selective_backup._LineRules)]: what each line takes, for the note of a shoot that lost its
    exports and for the mirror (args.line_rules)."""
    return [(row.folder, sb._line_rules(_row_rules(modes[row.mode], row.originals),
                                        _row_unselected(modes[row.mode], row.originals),
                                        modes[row.mode].unexported)) for row in rows]


def _tiff_rows_errors(rows, jxlphoto, dest=None, work_dir=None):
    """Why the manifest's TIFFs or JPEGs kept as JXL cannot be made, or []:
    jxl-photo, djxl for a TIFF (JP-20), the work folder (`work_dir`:
    --work-dir, None = JXL_WORK_DIR) outside every line and the destination."""
    using = [row for row in rows if row.tiff != "copy" or row.jpeg != "copy"]
    if not using:
        return []
    errors = list(sb._tiff_profile_errors())
    problem = sb._jxlphoto_problem(jxlphoto)
    if problem:
        errors.append(f"{len(using)} manifest line(s) keep TIFF or JPEG as JXL (Tiff, Jpeg "
                      f"columns): {problem}")
    else:
        tiffs = [row for row in rows if row.tiff != "copy"]
        if tiffs and sb._djxl_on_path() is None:
            errors.append(f"{len(tiffs)} manifest line(s) keep TIFF as JXL (Tiff column): "
                          f"{sb.DJXL_MISSING}")
    if dest is not None:
        errors += sb._work_dir_errors([os.path.abspath(row.folder) for row in rows],
                                      os.path.abspath(dest), work_dir)
    return errors


def _jxl_bytes(files, jpeg):
    """The bytes of the planned TIFFs (jpeg=False) or JPEGs (jpeg=True) that a
    line keeps as JXL, at their own size."""
    return sum(item.size for item in files
               if item.convert and (item.convert == sb.JPEG_CONVERT) == jpeg)


def _skip_paths_for(folder, rows):
    """The other manifest folders below this one: this line plans its own."""
    key = os.path.normcase(folder)
    return [other.folder for other in rows
            if os.path.normcase(other.folder) != key
            and sb._is_under(other.folder, folder)]


def _row_args(args, folder, unselected, unexported=False):
    row_args = copy.copy(args)
    row_args.source = [folder]
    row_args.base = None
    row_args.unselected = unselected
    if unexported:
        row_args.unexported = "copy"
    return row_args


def _plan_row(row, rows, modes, args, list_cache, originals=None, mode=None, role_cache=None):
    mode = modes[row.mode] if mode is None else mode
    originals = row.originals if originals is None else originals
    planner = sb._Planner(_row_args(args, row.folder, _row_unselected(mode, originals),
                                    mode.unexported),
                          list_cache, _skip_paths_for(row.folder, rows),
                          _row_rules(mode, originals, row.tiff, row.jpeg), role_cache)
    planner.build()
    return planner


def _plan_rows(rows, modes, args, list_cache, on_row=None):
    """One _Planner per manifest line, everything joined in one sb.Plan.
    `on_row(row, planner)`, when given, is called once per line right after
    its planner ran (the mirror keeps the read errors of each line)."""
    files = []
    unexported_folders = []
    unmatched = []
    errors = []
    warnings = []
    sources = []
    links = []
    inside = []
    skipped_folders = []
    cache_links = []
    sessions = {}
    chosen_alone = []
    videos = []
    unpicked = {}
    stats = sb.Stats()
    sb._READING.reset()
    for index, row in enumerate(rows, 1):
        sb._READING.line(index, len(rows), row.folder)
        planner = _plan_row(row, rows, modes, args, list_cache)
        if on_row is not None:
            on_row(row, planner)
        files.extend(planner.files)
        unexported_folders.extend(planner.unexported)
        unmatched.extend(planner.unmatched)
        errors.extend(planner.errors)
        warnings.extend(planner.warnings)
        sources.extend(planner.sources)
        links.extend(planner.links)
        inside.extend(planner.inside_rows())
        skipped_folders.extend(planner.skipped_folders)
        cache_links.extend(planner.cache_links)
        sessions.update(planner.sessions)
        chosen_alone.extend(planner.chosen_alone)
        videos.extend(planner.videos)
        unpicked.update(planner.unpicked)
        for field in dataclasses.fields(sb.Stats):
            setattr(stats, field.name,
                    getattr(stats, field.name) + getattr(planner.stats, field.name))
    return sb.Plan(files=files, stats=stats, unexported_folders=unexported_folders,
                   unmatched=unmatched, errors=errors, warnings=warnings,
                   sources=sources, links=links, inside=inside,
                   skipped_folders=skipped_folders, cache_links=cache_links,
                   sessions=sessions, chosen_alone=chosen_alone, videos=videos,
                   unpicked=unpicked, listed=list_cache)


def _backend_args(parsed, rows, dest):
    """The args selective_backup.py's own code expects. Every choice is passed
    explicitly; --unselected skip is only the neutral value, since each row's
    planner receives the mode's own value."""
    argv = []
    for row in rows:
        argv += ["--source", row.folder]
    work_dir = getattr(parsed, "work_dir", None)
    argv += ["--dest", dest,
             "--jxlphoto", getattr(parsed, "jxlphoto", None) or "",
             "--work-dir", sb.JXL_WORK_DIR if work_dir is None else work_dir,
             "--unselected", "skip",
             "--export-formats", parsed.export_formats,
             "--verify-copy", parsed.verify_copy,
             "--space-margin-gb", str(parsed.space_margin_gb),
             "--check-gb", str(getattr(parsed, "check_gb", sb.CHECK_MAX_GB)),
             "--versions-keep-days", sb._keep_days_text(
                 getattr(parsed, "versions_keep_days", sb.VERSIONS_KEEP_DAYS)),
             "--originals-keep-days", sb._keep_days_text(
                 getattr(parsed, "originals_keep_days", sb.ORIGINALS_KEEP_DAYS))]
    if parsed.update_changed:
        argv.append("--update-changed")
    if getattr(parsed, "changed", None):    # the mirror's args have none of these three
        argv += ["--changed", parsed.changed]
    if getattr(parsed, "allow_mass_change", False):
        argv.append("--allow-mass-change")
    for word in getattr(parsed, "allow_smaller", None) or ():
        argv += ["--allow-smaller", word]
    for word in getattr(parsed, "allow_undated", None) or ():
        argv += ["--allow-undated", word]
    if getattr(parsed, "changed_report", None):
        argv += ["--changed-report", parsed.changed_report]
    if getattr(parsed, "no_convert", False):
        argv.append("--no-convert")
    if getattr(parsed, "retry_conversions", False):
        argv.append("--retry-conversions")
    if getattr(parsed, "reconvert_older", False):
        argv.append("--reconvert-older")
    argv.append("--adopt-by-hash" if getattr(parsed, "adopt_by_hash", sb.ADOPT_BY_HASH)
                else "--no-adopt-by-hash")
    if not parsed.auto_update:
        argv.append("--no-auto-update")
    if parsed.expect_backup_id:
        argv += ["--expect-backup-id", parsed.expect_backup_id]
    if parsed.dry_run:
        argv.append("--dry-run")
    if parsed.yes:
        argv.append("--yes")
    if getattr(parsed, "resume", False):    # the mirror's args have none
        argv.append("--resume")
    if parsed.verify:
        argv += ["--verify", parsed.verify, "--max-gb", str(parsed.max_gb)]
    return sb._build_parser().parse_args(argv)


def _validate_rows(args, rows):
    """sb._validate_usage, minus the row-vs-row overlap: the manifest may nest a
    folder inside another (the most specific line wins) and every line is
    already checked to exist and to be unique. Only the top-level rows go to
    the check; they cover every nested one for the destination-overlap rule."""
    top = [row.folder for row in rows
           if not any(other is not row and sb._is_under(row.folder, other.folder)
                      for other in rows)]
    check = copy.copy(args)
    check.source = top
    return sb._validate_usage(check)


def _command_line(argv):
    if argv is None:
        return sys.argv
    return ["manifest_backup.py"] + [str(item) for item in argv]


def _new_log(stamp, kind):
    try:
        return sb._Logger(os.path.join(sb.LOG_DIR, f"{stamp}_{kind}"))
    except OSError as exc:
        print(f"cannot write the log directory {sb.LOG_DIR}: {exc}", file=sys.stderr)
        return None


def _plan_extra(parsed):
    """What makes a saved plan this manifest's (selective_backup's resume section): the
    kind, the SHA-256 of the manifest's and the modes table's bytes, this script's settings."""
    return {"kind": "manifest_backup",
            "manifest": os.path.abspath(parsed.manifest),
            "manifest_sha256": sb._sha256_file(os.path.abspath(parsed.manifest)),
            "modes_sha256": sb._sha256_file(os.path.abspath(parsed.modes)),
            "manifest_settings": sb._plan_settings(sys.modules[__name__])}


def _run(parsed, rows, modes, stamp, argv, gone=()):
    backend_args = _backend_args(parsed, rows, os.path.abspath(parsed.dest))
    backend_args.gone_lines = list(gone)
    backend_args.line_rules = _line_rules(rows, modes)
    log = _new_log(stamp, "manifest_verify" if parsed.verify else "manifest")
    if log is None:
        return 2
    try:
        command = _command_line(argv)
        log.log("manifest_backup " + __version__)
        log.log("command: " + " ".join(command))
        log.log("settings: " + ", ".join(
            f"{key}={value}" for key, value in sorted(vars(parsed).items())))
        log.log("manifest: " + os.path.abspath(parsed.manifest))
        log.log("modes: " + os.path.abspath(parsed.modes))
        for row in rows:
            log.log(f"row {row.folder} mode {row.mode} originals {row.originals} "
                    f"tiff {row.tiff} jpeg {row.jpeg}")
        if gone:
            log.out(sb._gone_lines_text(gone))
        list_cache = {}

        def plan_fn(plan_args):
            # the listing of the whole source (0.5 GB for 1.2 M files) goes with the plan
            # (Plan.listed): _run_backup drops it before the copy
            return _with_what_no_line_covers(_plan_rows(rows, modes, plan_args, list_cache),
                                             rows, gone, plan_args, log)

        try:
            if parsed.verify:
                return sb._run_verify(backend_args, log, plan_fn=plan_fn)
            try:
                plan_extra = _plan_extra(parsed)
            except OSError as exc:
                print(f"cannot read {exc.filename}: {exc}", file=sys.stderr)
                log.log(f"ERROR cannot read {exc.filename}: {exc}")
                return 2
            return sb._run_backup(backend_args, log, stamp, plan_fn=plan_fn,
                                  plan_extra=plan_extra)
        except KeyboardInterrupt:       # while planning (the copy handles its own)
            print("Interrupted.", file=sys.stderr)
            log.log("Interrupted.")
            return 130
    finally:
        log.close()


def _analysis_counts(row, rows, modes, args, list_cache, mode, errors, role_cache=None):
    """{originals: (files, bytes)} for one mode of one manifest line, through
    the same _Planner the copy uses. A mode that has no unselected originals
    and no AddFolders does not depend on Originals: it is planned once. What
    could not be read goes to `errors` (a folder is scanned once: the cache
    reports it to the first planner only). `role_cache`: a JXL read to tell a
    master from a derivative is read once, not once per mode and Originals."""
    if mode.unselected or mode.add_folders:
        counts = {}
        for originals in ANALYSIS_ORIGINALS:
            planner = _plan_row(row, rows, modes, args, list_cache,
                                originals=originals, mode=mode, role_cache=role_cache)
            errors.extend(planner.errors)
            counts[originals] = (len(planner.files),
                                 sum(item.size for item in planner.files),
                                 _jxl_bytes(planner.files, False), _jxl_bytes(planner.files, True))
        return counts
    planner = _plan_row(row, rows, modes, args, list_cache,
                        originals=ANALYSIS_ORIGINALS[0], mode=mode, role_cache=role_cache)
    errors.extend(planner.errors)
    count = (len(planner.files), sum(item.size for item in planner.files),
             _jxl_bytes(planner.files, False), _jxl_bytes(planner.files, True))
    return {originals: count for originals in ANALYSIS_ORIGINALS}


def _analyze(parsed, rows, modes, stamp, argv, gone=()):
    log = _new_log(stamp, "analysis")
    if log is None:
        return 2
    try:
        command = _command_line(argv)
        log.log("manifest_backup " + __version__)
        log.log("command: " + " ".join(command))
        log.log("settings: " + ", ".join(
            f"{key}={value}" for key, value in sorted(vars(parsed).items())))
        log.log("manifest: " + os.path.abspath(parsed.manifest))
        log.log("modes: " + os.path.abspath(parsed.modes))
        try:
            if gone:
                log.out(sb._gone_lines_text(gone))
            rc = _analyze_rows(parsed, rows, modes, stamp, log)
            if gone:
                log.out(sb._gone_lines_text(gone))
            return 1 if gone else rc
        except KeyboardInterrupt:
            print("Interrupted.", file=sys.stderr)
            log.log("Interrupted.")
            return 130
    finally:
        log.close()


def _analyze_rows(parsed, rows, modes, stamp, log):
    """The --analyze loop (log already open)."""
    backend_args = _backend_args(parsed, rows, os.getcwd())
    list_cache = {}
    role_cache = {}
    errors = []
    results = []
    total_files = 0
    total_bytes = 0
    started = time.monotonic()
    for index, row in enumerate(rows, 1):
        log.out(f"[{index}/{len(rows)}] {row.folder}  "
                f"({sb._hms(time.monotonic() - started)})")
        line_rows = []
        for mode in modes.values():
            counts = _analysis_counts(row, rows, modes, backend_args, list_cache, mode, errors,
                                      role_cache)
            for originals in ANALYSIS_ORIGINALS:
                files, nbytes, tiff_jxl, jpeg_jxl = counts[originals]
                chosen = mode.name == row.mode and originals == row.originals
                line_rows.append((row.folder, mode.name, originals, files, nbytes,
                                  "yes" if chosen else "", tiff_jxl, jpeg_jxl))
                if chosen:
                    total_files += files
                    total_bytes += nbytes
        log.out(f"    {'mode':<6} {'originals':<10} {'files':>10} {'bytes':>12}")
        for _folder, mode_name, originals, files, nbytes, chosen, tiff_jxl, jpeg_jxl in line_rows:
            mark = "  <- chosen" if chosen else ""
            kept = [f"{sb._gb(size)} of {kind}" for kind, size in (("TIFF", tiff_jxl),
                                                                   ("JPEG", jpeg_jxl)) if size]
            if chosen and kept:
                mark += f" (of it {' and '.join(kept)} kept as JXL: the backup is smaller)"
            log.out(f"    {mode_name:<6} {originals:<10} {sb._num(files):>10} "
                    f"{sb._gb(nbytes):>12}{mark}")
        results.extend(line_rows)
    path = os.path.join(sb.LOG_DIR, f"{stamp}_analysis.csv")
    os.makedirs(sb._io(sb.LOG_DIR), exist_ok=True)
    with open(sb._io(path), "w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(["folder", "mode", "originals", "files", "bytes", "chosen",
                         "tiff_to_jxl_bytes", "jpeg_to_jxl_bytes"])
        writer.writerows(results)
    log.out(f"Total (the mode chosen in each line): {sb._num(total_files)} files / "
            f"{sb._gb(total_bytes)}")
    log.out(f"Analysis: {path}")
    for error in errors:
        log.log(error)
    if errors:
        log.out(f"Errors: {sb._num(len(errors))} folders/files could not be read: "
                f"the numbers above are partial -> {log.path}")
        return 1
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog="manifest_backup.py",
        description="Back up each folder of a manifest with its own mode "
                    "(the source is read-only).")
    parser.add_argument("--manifest", required=True, metavar="PATH",
                        help="CSV with the folders: Folder,Mode,Originals")
    parser.add_argument("--dest", default=None, metavar="PATH",
                        help="destination root (required unless --analyze)")
    parser.add_argument("--modes",
                        default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                             MODES_FILE),
                        metavar="PATH",
                        help="modes table (default: %(default)s)")
    parser.add_argument("--analyze", action="store_true",
                        help="print how many bytes each mode would take in each folder; "
                             "copy nothing and write no destination")
    parser.add_argument("--dry-run", action="store_true",
                        help="plan and log, copy nothing")
    parser.add_argument("--yes", action="store_true",
                        help="do not ask for confirmation")
    parser.add_argument("--resume", action="store_true",
                        help="go on with the plan the last real manifest run saved in the "
                             "backup, without reading the folders again: only the copies and "
                             "conversions it left; the manifest, the modes and the other "
                             "options must be the plan's; no orphans, moves or deletions; "
                             "refused, exit 2, when the plan does not match")
    parser.add_argument("--update-changed", action="store_true",
                        help="replace every changed file, the old copy to versions\\; also makes "
                             "again a JXL of another profile, and sets older JXL aside (more than "
                             "--changed replace)")
    parser.add_argument("--changed", choices=sb.CHANGED_ANSWERS, default=None,
                        help="the photos that changed on the source since they were backed up: "
                             "replace, keep (exit 0) or ask (also with --yes). Not given: a "
                             "person is asked; with --yes they stay, are named, and the exit "
                             "code is 1")
    parser.add_argument("--allow-mass-change", action="store_true",
                        help="replace the changed photos also when they are far more than usual, "
                             "without typing their number")
    parser.add_argument("--allow-smaller", action="append", default=None, metavar="WHAT",
                        help="let a changed photo through that is now EMPTY or less than half of "
                             "what the backup holds: a path of the backup (repeatable), all, all*N, "
                             "or none = keep the backup's copies, exit 0")
    parser.add_argument("--allow-undated", action="append", default=None, metavar="WHAT",
                        help="let a photo through that changed without a new date (the same date and "
                             "size, other bytes): a path of the backup (repeatable), @FILE (paths, one "
                             "a line), all, or none = keep the backup's copies, exit 0")
    parser.add_argument("--changed-report", default=None, metavar="FILE",
                        help="write what this run knows about the changed photos to this file "
                             "(JSON; for the menu)")
    parser.add_argument("--no-auto-update", dest="auto_update", action="store_false",
                        default=sb.AUTO_UPDATE,
                        help="do not update changed edit settings/sidecars "
                             "(AUTO_UPDATE_EXTENSIONS) without --update-changed")
    parser.add_argument("--verify-copy", choices=("none", "size", "hash"),
                        default=sb.VERIFY_COPY,
                        help="verification of each copy (default: %(default)s)")
    parser.add_argument("--space-margin-gb", type=float, default=sb.SPACE_MARGIN_GB,
                        metavar="N",
                        help="free space kept on the destination (default: %(default)s)")
    parser.add_argument("--check-gb", type=float, default=sb.CHECK_MAX_GB, metavar="N",
                        help="read at most N GB a run of the files whose date in the backup is "
                             "not the one it recorded; 0 = no limit (default: CHECK_MAX_GB)")
    parser.add_argument("--export-formats", default=sb.EXPORT_FORMATS, metavar="SPEC",
                        help="all, a>b>c fallback, or a+b multiple (default: %(default)s)")
    parser.add_argument("--versions-keep-days", type=sb._keep_days_arg,
                        default=sb.VERSIONS_KEEP_DAYS, metavar="N|never",
                        help="days a run folder of versions\\ is kept; 0 = not kept (typed); "
                             "never = only when space is short (default: VERSIONS_KEEP_DAYS)")
    parser.add_argument("--originals-keep-days", type=sb._keep_days_arg,
                        default=sb.ORIGINALS_KEEP_DAYS, metavar="N|never",
                        help="the same for originals\\, the TIFF copies a JXL replaced "
                             "(default: ORIGINALS_KEEP_DAYS)")
    parser.add_argument("--expect-backup-id", default=None, metavar="ID",
                        help="abort unless the destination holds this backup ID")
    parser.add_argument("--jxlphoto", default=sb.JXLPHOTO, metavar="PATH",
                        help="jxl-photo's jxl_photo.py or jxl-photo.exe, for the lines whose "
                             "Tiff column keeps TIFF as JXL (default: JXLPHOTO)")
    parser.add_argument("--work-dir", default=sb.JXL_WORK_DIR, metavar="PATH",
                        help="where the conversions run, each in a folder of its own "
                             "(default: JXL_WORK_DIR; empty = the system's temp folder)")
    parser.add_argument("--no-convert", action="store_true",
                        help="the conversion off for this run: what the Tiff and Jpeg columns "
                             "would convert is copied as it is; the JXL already in the backup "
                             "stay, unless their file changed")
    parser.add_argument("--retry-conversions", action="store_true",
                        help="try again the TIFFs and JPEGs jxl-photo could not convert in "
                             "CONVERT_GIVE_UP_AFTER runs in a row (after a new libjxl, say)")
    parser.add_argument("--reconvert-older", action="store_true",
                        help="make again every TIFF kept as JXL whose JXL was made by an older "
                             "jxl-photo; the old JXL goes to versions. One run; not with "
                             "--no-convert")
    parser.add_argument("--adopt-by-hash", action=argparse.BooleanOptionalAction,
                        default=sb.ADOPT_BY_HASH,
                        help="adopt a backup file that has no row only when its bytes are the "
                             "source's (both are read); the same size with another date is "
                             "adopted, its date set to the source's (default: ADOPT_BY_HASH)")
    parser.add_argument("--verify", choices=("quick", "full"), default=None,
                        help="verify the backup against what the manifest selects (no copy)")
    parser.add_argument("--max-gb", type=float, default=sb.VERIFY_MAX_GB, metavar="N",
                        help="with --verify full: verify at most N GB, oldest verification "
                             "first (default: %(default)s = everything)")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def main(argv=None):
    sb._start_output()          # ～ paths on a cp1252 console; each line out at once
    sb._STOPPING.clear()
    sb._set_console_title(sb._program_name("manifest_backup"))
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
        if args.reconvert_older and args.no_convert:
            parser.error("--reconvert-older cannot be combined with --no-convert")
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        return int(code) if isinstance(code, int) else 2
    if not args.analyze and not args.dest:
        print("--dest is required unless --analyze is given", file=sys.stderr)
        return 2
    if args.analyze and args.verify:
        print("--verify cannot be combined with --analyze", file=sys.stderr)
        return 2
    if args.analyze and args.resume:
        print("--resume cannot be combined with --analyze", file=sys.stderr)
        return 2
    setting_errors = sb._store_settings_errors()
    if setting_errors:
        for error in setting_errors:
            print(error, file=sys.stderr)
        return 2
    gone = []
    try:
        modes = read_modes(args.modes)
        rows = read_manifest(args.manifest, modes, gone)
    except ManifestError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    stamp = time.strftime("%y%m%d_%H%M%S")
    if args.analyze:
        try:
            sb._parse_formats(args.export_formats)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        return _analyze(args, rows, modes, stamp, argv, gone)
    backend_args = _backend_args(args, rows, os.path.abspath(args.dest))
    errors = _validate_rows(backend_args, rows)
    if not args.verify and not args.no_convert:
        errors += _tiff_rows_errors(rows, args.jxlphoto, args.dest, args.work_dir)
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 2
    return _run(args, rows, modes, stamp, argv, gone)


if __name__ == "__main__":
    sys.exit(main())
