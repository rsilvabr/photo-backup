# Re-runs, changed files, moves and orphans

What a second backup to the same destination does: which files it copies
again, where the old copies go, what happens to a renamed folder, and what
happens to a backup file whose original is gone.

## Re-runs, changed files and the versions folder

On every run, each planned file is compared against the destination:

- missing → `NEW`, copied.
- same size and mtime (within `MTIME_TOLERANCE_S`) → `UP_TO_DATE`. If the
  catalog has no row for it (the file was copied by another tool, such as
  FreeFileSync or Explorer), a row with
  `sha256 = NULL` is added; `--verify full` fills the hash later. A row whose
  size/mtime no longer match is refreshed the same way.
- otherwise → `CHANGED`, and the catalog says who changed *(v0.14.1)*:
  - **the source**: you are asked ([the menu's question](menu.md#when-photos-changed);
    the command line asks the same). Yes (`--changed replace`): the old copy is moved to
    `<dest>\_photo_backup\versions\<YYMMDD_HHMMSS>\<rel>` and the new file is copied. No
    (`--changed keep`): the backup keeps the old version. In a run without a person
    (`--yes`) and without an answer it stays, the summary counts it under *changed on
    the source, NOT copied*, `SKIP CHANGED <file>` and `_changed.csv` name it, and the
    exit code is 1.
  - **the backup's file**, which is not the one that was copied (cut, other bytes):
    *damaged in the backup*. It is copied again without a question, and the damaged file goes
    to `versions\`.
  - **only the date of the backup's file** (a backup disk cloned by a program that does not
    keep dates): it is read, and with the recorded bytes it gets its date back. At most
    `CHECK_MAX_GB` (50) a run; the rest is left as it is, counted, and read by the next
    runs.
  - **no record** (another program's copy, unlike the source): asked about, with a line of
    its own.
  - **it could not be looked at** (access denied, a share that does not answer): nothing is
    written there, `NOT LOOKED AT` in the log, exit 1.
- **`--update-changed`** replaces all that changed too, and more: a JXL of another
  profile is made again, and an older JXL beside a current copy is set aside.
- **Now EMPTY, or less than half of what the backup holds:** the backup's copy may be the
  good one. No stored answer and no option above replaces it: a person is asked, and a run
  without one leaves it, named, exit 1. To let it through: the menu, or `--allow-smaller`
  (`all`, or its path in the backup); `--allow-smaller none` keeps the backup's copies
  with exit 0. Not for sidecars. When the backup's copy is damaged too, it is not mended from
  such a source: `DAMAGED IN BOTH PLACES`, exit 1 until one of the two is good.
- **Far too many** changed photos (more than `CHANGED_ODD_MIN`, and more than
  `CHANGED_ODD_PERCENT` % of the files compared or more than `CHANGED_ODD_MANY`): a person
  types their number, and a run without one leaves them, exit 1, whatever was answered
  before (`--allow-mass-change`).
- **A new date and the same size** *(v0.14.1)*: the source is read before anything is
  asked, and its copy too. The same bytes (a time zone, a restored library): the catalog and the
  copy take the date, nothing is copied, no question. A copy that holds other bytes than were
  recorded is damaged: copied again, as above. More than `CHECK_MAX_GB` (50) a run waits for the
  next ones, counted, exit 0; the source and the copy both count, so many new dates take twice
  the nights their photos alone would.
- **An edit that keeps the size and the date** is seen on an NTFS disk, and asked about by
  itself, also after `always` and with `--update-changed` (`--allow-undated` lets it through)
  ([how, and the one exception](verifying.md#an-edit-that-keeps-size-and-date)).
- **Same bytes, new date.** Capture One rewrites every `.cos` of a folder it
  opens, without changing them. Such a file is still copied, but when the bytes
  copied are identical to the old copy, the old copy is not kept in the versions
  folder (the log says `IDENTICAL`). A different file is always kept.
- **Edit settings and sidecars are updated automatically.** Every edit in
  NX Studio or Capture One rewrites the `.xmp`, `.cos`, `.comask`, `.nksc`
  (`AUTO_UPDATE_EXTENSIONS`). A changed file with one of those extensions is
  updated without a question: the old copy goes to the
  versions folder, the new one is copied. `--no-auto-update` (or `AUTO_UPDATE = False`)
  turns this off.

The catalog `<dest>\_photo_backup\catalog.sqlite` is created on the first real
copy and remembers the size, mtime and sha256 of every copied file — the size
and mtime the source had at the moment it was copied (a file saved by your
editor while the backup runs is recorded as copied, not as planned).

## Pause and resume a long run

*(v0.14.0-rc10)* A long run can be stopped and continued later without reading
the sources again.

- **Pause**: Ctrl+C, as always (a safe point in seconds). A closed window,
  `taskkill /F` or a power cut also leave a run that can be continued.
- **Go on**: the same command with `--resume`:

  ```console
  python manifest_backup.py --manifest backup_manifest.csv --dest "H:\BACKUP" --resume
  ```

  The same for `selective_backup.py`; in the menu, `[7] Manifest` →
  `[4] Continue the last backup`. The sources are not listed again (on a
  426,000-file manifest: 7 min 40 s saved).
- **What is saved**: every real run with something to copy or convert saves its
  plan, right before copying, in `_photo_backup\resume_plan.jsonl.gz`
  (`RESUME_FILE`; `SAVE_RESUME_PLAN = False` turns it off; about 5-10 MB for
  426,000 files, estimated from a synthetic plan): the options, the settings, the
  fingerprint of the manifest and of the modes table, the backup ID, the version,
  what the run could not read, and per file what was planned with the source's
  size and date. The catalog records which plan is the last one. The run that
  saved it, or a resume of it, marks it used when its copy finishes; any other
  run (another scope, the mirror) leaves it as it is.
- **What a resume does**: only the copies and conversions that plan left. Each
  file's source is checked first: the same size and date as planned, else it is
  left for the next full run (`RESUME LEFT` in the log, `_resume_left.csv`; not an
  error); a source folder that became a link or a junction since is not read
  through. What is done is read from the backup and its catalog, never from the
  saved plan. Everything else works as in a normal run: old copies to `versions\`,
  the JXL proofs, the space check, the question. Folders or files the run that
  saved the plan could not read are said again (`Errors:` in the summary, exit 1,
  as that run): they are not backed up until a full run reads them.
- **What it never does**: list the sources, look for new files, orphans or moves,
  put a TIFF back from `originals\`, adopt by hash, delete anything set aside
  (run folders past their days, room on demand, `0` days: what leaves goes to its
  folder, and the next full run deletes it). A full run is still needed for those.
  The mirror never resumes, and leaves the plan as it is.

**When it refuses** (exit 2, nothing changed; the message says why). What to do,
every time: run without `--resume` (it reads the sources again and saves a new
plan).

| reason | |
|---|---|
| no saved plan | a run before rc10, `SAVE_RESUME_PLAN = False`, or a run that left nothing to do |
| nothing to resume | the plan was finished (by the run that saved it, or a resume of it) |
| not the plan the catalog recorded last, or damaged | a later run saved another; the file was changed, cut or copied here |
| another backup | the backup ID is not the plan's |
| another version | the plan was made by another version of photo-backup |
| too old | older than `RESUME_MAX_DAYS` days (default 7; `0` = no resume at all) |
| made by the other script | resume a manifest run with `manifest_backup.py`, a plain one with `selective_backup.py` |
| another manifest or modes table | their bytes changed since the plan |
| other options | each one named. The options that change the plan must be the same; `--jxlphoto`, `--work-dir`, `--verify-copy`, `--space-margin-gb`, the keep-days and `--yes` may differ. The answer about changed photos is the plan's: it need not be given again, and another one is refused *(v0.14.1)* |
| other settings | each one named. How fast and where (`JXL_WORKERS`, `JXL_TIFF_WORKERS`, `JXL_WORK_DIR`, ...) may differ: pause, give the computer back with fewer workers, go on |
| made with `--adopt-by-hash` | such a run is not resumed |
| with `--move-orphans`, `--verify` or `--analyze` | a resume does none of them |

**After a hard stop.** During the conversions the catalog is written after a JXL
is put in place once `CONVERT_COMMIT_S` seconds (2) passed since the last write: a
JXL put in place in those last seconds may have no row; the next run (full or
resume) sets it aside in `versions\` and makes it again *(rc10; it was every 50
files: 45 TIFF were made again on 27/11)*. A single conversion that takes longer
has no write in between, and nothing to lose. Since rc12 what finished waits no
longer than that for its rows even while a big TIFF is still being converted,
and a TIFF that set something aside (its old JXL, the TIFF copy its JXL
replaced) is written at once: a kill **after** such a TIFF never leaves a
catalog that names a file already moved (the restore said `MISSING_IN_BACKUP`
until the next run). *(v0.14.0-rc13)* Inside one TIFF copied as it is (kept as
TIFF, left out by jxl-photo, a failed conversion), its copy is in the catalog
before its old JXL starts to leave. A kill in the middle of that TIFF can still
leave both in the catalog: since rc14 a restore made before the next backup run
gives the TIFF back and says `NOT_NEEDED` or `OTHER_VERSION` for the old JXL
([restoring](restoring.md#one-file-in-the-backup-twice)). A kill while a new JXL
takes the place of the old one can leave that one file `MISSING_IN_BACKUP` or
`CORRUPT_IN_BACKUP` until the next run, which makes it again without
`--update-changed` ([how](tiff_to_jxl.md#a-jxl-missing-or-damaged-in-the-backup)).
The next backup run mends both. With `--no-convert` the catalog is written every
`CONVERT_COMMIT_S` seconds too, and the next run records any copy left without
its row *(rc14)*.

*(v0.14.0)* The other way round, a hard stop while plain copies become JXL (a window
closed in the middle of a long migration) leaves up to `CONVERT_COMMIT_S` seconds
of copies that have left with their rows still in the catalog. The next run makes
their JXL again and takes those rows out (`ROW CLEARED` in the log, a `Catalog:`
line on the screen); until v0.14.0 they stayed, and every restore and `--verify`
ended with exit 1 although the photos were right. Only the row goes, never a file,
and only with proof: the copy is not there (its folder was listed), and its JXL
was read, is whole and was made from the very bytes the row recorded. Any other row
without a file stays, is named as before, and the log says why (`ROW KEPT`): the
source changed before the next run, the row never had a SHA-256 (a copy adopted
and never verified: run `--verify full` once before a big migration), a JXL that is
damaged or cannot be read, a TIFF's JXL made by a jxl-photo older than 2.31.2-dev2
(`--reconvert-older` makes it again). The row of a file no longer planned stays
too, without a `ROW KEPT` line. Ctrl+C leaves none of this:
stop a migration with it, not by closing the window.

**Plain copies.** Their rows are written every `FLUSH_BATCH_FILES` (50) files: a
hard stop leaves the last ones without a row (Ctrl+C none, *v0.14.1*). The
next run records them; before it, a restore names them and leaves them out
([after a stopped run](restoring.md#after-a-stopped-run)).

## What the backup sets aside, and for how long

What leaves the backup's tree is one of three kinds. Each has a folder per run
(`<dest>\_photo_backup\<folder>\<YYMMDD_HHMMSS>\<rel>`) and its own number of
days, separately for the normal backup and the mirror:

| kind | what | normal backup: folder / setting | mirror: folder / setting |
|---|---|---|---|
| old versions | the old copy of a changed file; a JXL group undone or made again (`--reconvert-older`); the JXL of an older version of a file | `versions\` / `VERSIONS_KEEP_DAYS` (`--versions-keep-days`) | `trash_versions\` / `MIRROR_VERSIONS_KEEP_DAYS` |
| TIFF originals | a TIFF copy its JXL replaced | `ORIGINALS_FOLDER` (`originals\`) / `ORIGINALS_KEEP_DAYS` (`--originals-keep-days`) | `trash_originals\` / `MIRROR_ORIGINALS_KEEP_DAYS` |
| removed | (mirror only) a file gone from the source, no longer selected, ... | — (the normal backup never removes those: [orphans](#orphans)) | `trash\` / `MIRROR_KEEP_DAYS` |

- **A whole number N**: kept N days. The first real run (a dry-run, `--verify`
  or `--analyze` never deletes) on or after the day *taken out + N* deletes that
  run folder, right after the question and before the first copy. Each run
  deletes only in the folders it owns: the normal backup in `versions\` and
  `originals\`, the mirror in its three trash folders. The day *taken out* is
  the run folder's name, written with the computer's clock: a run made while
  the clock was behind (a dead CMOS battery, no time sync) names its folder in
  the past, and once the clock is right that folder goes that many days early.
  It cannot be told apart (the folder's own dates come from the same clock):
  keep the clock right, or use `never`.
- **`never`** (`None` in the script): never deleted by age; only offered when
  space is short. The default of the normal backup: it keeps everything, as
  before. The mirror keeps its 30 days.
- **`0`**: not kept at all: what leaves the backup's tree is deleted at once,
  and the run folders already kept in that folder are deleted at the next run.
  Both need the number of files typed in that run; `--yes` (the normal backup)
  or `--unattended` (the mirror) stops instead (exit 2, nothing changed). The
  number is an upper bound: never more files of a kind are deleted than were
  typed for it; anything more is kept in its folder, and the next run asks for
  it. The menu's own copy steps run with `--yes`: they stop too.
  Capture One rewrites its settings files at each edit: with old versions at 0
  almost every run asks, and every preset stops.
- TIFF copies a JXL replaced before v0.14.0-rc9 were set aside in `versions\`
  and follow `VERSIONS_KEEP_DAYS`. The old copy (as it is) of a TIFF whose
  source changed goes to `originals\` whether the new version is converted or
  copied as it is (the conversion off or failed): where the summary counted it.
- Anything else is refused before anything is read (exit 2).
- A copy the mirror did not write (no row, not adoptable) always goes to the
  normal backup's `versions\`, never to a trash folder.
- **A JPEG copy its JXL replaced** is deleted, but only when the file itself,
  read, holds the bytes its JXL gives back (the JXL's `source_sha256`, proven when
  it was made) and its row does not say other bytes: the log says `DELETED (its
  JXL gives these bytes back)`. Without that proof (a file that cannot be read,
  other bytes) it is kept as an old version.
- The catalog's table `originals` lists each TIFF copy kept in `originals\` (or
  the mirror's `trash_originals\`): where it is, the name it had, its size, date
  and SHA-256. Its row goes when the file is deleted. *(v0.14.0-rc9)* A TIFF
  original is used again with proof (the row, the file's size and date, the
  SHA-256 the JXL was made from): the restore gives it back as it is instead of
  decoding the JXL (`RESTORED_ORIGINAL`), and when the manifest goes back to
  `Tiff` = copy the normal backup renames it back to its place instead of
  copying the TIFF again (`PUT BACK` in the log; a rename that fails, or no
  proof: copied from the source). The mirror still copies
  ([details](tiff_to_jxl.md#going-back-from-jxl-to-tiff-the-kept-original-is-renamed-back-v0140-rc9)).
- Only folders named like a stamp are deleted, by their real path, never through
  a link or junction; a store that is a link stops a real run (exit 2), and so
  does `orphans\` with `--move-orphans` or `tools\` (the programs kept in the
  backup), before the first byte.
- When the space check counted on what expires (or what a person chose), the
  disk is asked again after deleting it: a run folder that could not be deleted
  (a file held by another program) leaves too little room, and the run stops
  before the first copy (exit 2, `Still not enough space after deleting what was
  set aside`).
- A catalog that cannot be written while deleting (another program holds it)
  stops the deletion there: what was deleted is said, the rest stays (exit 1).

**Every run shows the space block** next to its `Space:` line: one row per
folder that exists (the normal backup lists the mirror's trash too: the same
disk), its files, size, how long it is kept and its next deletion, what expires
in this run, and how much would be free after deleting each.
`selective_backup.py --space-report --dest X` (the menu's **[9] Backup space**)
prints the same in full, run folder by run folder, and reads only the
destination.

**When the run does not fit**, a person at the console (not `--yes`, not
`--unattended`) is offered what this run owns that is set aside: per folder its
oldest run folders (when they are enough) and all of it, the smallest first,
with "free after". Several can be chosen (`1 3`; two of one folder: the larger
wins), then the number of files is typed. The run deletes them before the first
copy, asks the disk again, and stops (exit 2) if it still does not fit. A
dry-run only shows the options; `--yes` or `--unattended` stops, naming what is
set aside. The list of what each option deletes is `<stamp>_free_space.csv`.

## Moved and renamed folders

When you rename a session (`250129_Flores` → `250129_Flores [FINAL]`), every
file appears at a new relative path and looks `NEW`. Instead of copying
everything again and leaving the old copy behind, the tool:

1. looks for a catalogued backup file with the same file name and size whose
   **source is gone** (`possible moves: N files` in the summary — a dry-run
   writes nothing);
2. before moving anything, hashes the new source file and the old backup copy
   and compares them with the SHA-256 recorded at copy time: only a full match
   moves (`MOVE old\path -> new\path`);
3. moves it into the new place, updates the catalog and removes the folders
   that the move left empty — up to (not including) the destination root.
   Moves like this one (`--move-orphans` and the mirror's removals too) are the
   **only** case where the tool removes a folder outside `_photo_backup`, and
   only an empty one; anything that does not match is
   copied as new (`MOVE REJECTED ...: content differs`).

`--no-detect-moves` turns the whole detection off (everything is copied
again), and `DETECT_MOVES = False` does the same by default.

The space check still counts a possible move as a copy: it is only confirmed
by hash during the run. When that makes the backup not fit, the message says
how much of what is needed may be moves *(v0.12.1)*: `Not enough space: need
..., free ..., margin ...; 120.0 GB of it may be files moved inside the backup
(possible moves, ...)`. Make room, or use `--no-detect-moves` knowing that
everything is then copied again.

## A backup made by another program

A folder half copied by FreeFileSync, or by hand, holds files this backup did not write:
no catalog row. Today a file there with the source's size and date is adopted (a row
without a hash, `--verify full` fills it); the same size with another date is a
changed file (left as it is; with `--update-changed` moved to `versions\` and
copied again).

`--adopt-by-hash` (or `ADOPT_BY_HASH = True` at the top of `selective_backup.py`) asks
for proof instead: for every such file the source and the backup file are both read
and their SHA-256 compared (the cost: twice the size of those files, read once per
run; the menu's dry-run reads them too, so a menu backup reads them twice before it
copies anything).

- Same bytes: adopted, its row has the hash. When its date was another, the backup
  sets it to the source's (the file's bytes are never written), so it is current.
- Same bytes, another date, and the file is read-only: left as it is in that run —
  not adopted, not replaced (not even with `--update-changed` or by the mirror),
  never made writable; `ADOPT SKIPPED ...: read-only` in the log, a row *the
  source's bytes, read-only: left as they are* in the summary, and no error.
  Clear its read-only attribute to let the next run adopt it.
- Same size and date as the source, other bytes: a changed file (`ADOPT REFUSED`).
  Nothing remembers it: a later run without the option adopts it by its size and
  date, as before.
- Anything unreadable, a link, or a file that changed while it was read: left as it
  is, without a row (`ADOPT SKIPPED`). A file that changed between the reading and
  the write (or was made read-only meanwhile) is left without a row too (`ADOPT
  SKIPPED` / `ADOPT FAILED`): an error, exit 1.
- A dry-run does the reading too and says in the summary what would be adopted.

## Orphans

A backup file whose source no longer exists is an **orphan** (an original you
deleted after it was exported). Every run writes `<log>_orphans.csv` with the
reason for each:

- `source_missing` — the original is gone (proven: see below);
- `not_selected` — the original still exists, but the current selection does
  not include it any more (for example you changed `--export-formats`);
- `renamed` *(v0.14.2)* — it is gone from its place, but lies elsewhere in the folders of this run, not
  selected there: the same name, size and date (a shoot renamed and exported from between two runs), or
  the same size, ending and exact date under a new name, or its bytes under another name and date
  *(v0.14.3, [how](mirror.md#how-gone-is-proven))*: not gone, never moved to `orphans\`. Also when
  the photo now has a name the backup knows from another one, and waits there for an answer as changed;
- `unproven` *(v0.14.3)* — it is not at its place, and it is [not proven](mirror.md#how-gone-is-proven) that its
  photo is gone: not every file that could be it was asked, one could not be read, or cannot be told from it.
  Never moved to `orphans\`; the log says why (`STAYS`);
- `line_gone` *(v0.14.2)* — of a manifest line whose folder is not there: not touched;
- `source_unreadable` *(v0.12.1)* — the original could not be checked (access
  denied, a drive that is not connected): not proof that it is gone;
- `other_source` *(v0.12.1)* — the file came from a source that is not given in
  this run (two drives with the same folder names backed up to one
  destination): not checked.

"Gone" needs proof: the system answered "does not exist" and the nearest
folder above that does exist could be listed. The move detection above uses
the same proof. The proof is by **path**: another disk mounted on the same
letter, with the same folders, passes it — after changing the source disk,
look at a dry-run before using `--move-orphans`. And the catalog keeps the
source path a file had when it was copied: if the source moves to another
letter or folder, what is deleted there later shows as `other_source` and is
never moved by `--move-orphans`.

More than 20 % of the backup's files (and at least 5) are another disk at the letter more
often than a clean-up: `--move-orphans` then asks you to type their number, and with
`--yes` moves none, exit 1 (`ORPHANS_MAX_PERCENT`, *v0.14.1*). The restore says how many
files are in `orphans\`.

Orphans are only reported by default. `--move-orphans` (real copies only)
moves the `source_missing` ones to
`<dest>\_photo_backup\orphans\<YYMMDD_HHMMSS>\<rel>`, removes their catalog
rows and cleans the folders the move left empty; `not_selected` files are
never touched, and neither are the other reasons. A run with an error in its
plan (a folder or file that could not be read, two files with one destination
path) moves no orphan at all, and says so: `--move-orphans: nothing moved: N
errors in the plan of this run`. Since the old
copy is only moved inside the backup, the space does not shrink until you
delete the orphans folder yourself — that is outside this tool's scope.

To make the backup follow the source instead (what is gone leaves the backup,
through a 30-day trash), see [the mirror](mirror.md).
