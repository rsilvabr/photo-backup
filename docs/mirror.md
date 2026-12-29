# The mirror (`mirror_backup.py`)

A normal backup does not follow the source: it asks about a photo that changed
there (a yes: copied again, the old copy to `versions\`), and a
file that is gone from the source stays in the backup as an orphan. The mirror
makes the backup **follow** the source: what changed is replaced, and what is
gone **leaves the backup** — first into a trash inside the backup, where it
stays `MIRROR_KEEP_DAYS` (30) days before it is deleted for good.

It is the one backup script of this project that removes from the backup what is
gone from the source, so it removes only what it wrote itself, only with proof,
and it always says what it is about to do before it does it.

```console
python mirror_backup.py --manifest backup_manifest.csv --dest "H:\BACKUP" --dry-run
python mirror_backup.py --manifest backup_manifest.csv --dest "H:\BACKUP"
python mirror_backup.py --dest "H:\BACKUP" --show-trash
```

From the menu: `[8] Mirror` ([menu.md](menu.md)).

## Lost a file? Getting it back

Read this first if a photo is missing and a mirror may have run since.

1. **Do not empty the trash.** What the mirror took out is in one of three
   folders of `H:\BACKUP\_photo_backup\`, 30 days in each unless you changed it:
   - `trash\`: files gone from the source, or no longer selected;
   - `trash_versions\`: the old copy of a photo that changed;
   - `trash_originals\`: a TIFF now kept as JXL.

   No run deletes them before their date (only `--empty-trash`, the space
   question below or a folder set to `0` days, each after you type a number).
   Two more places: a file the mirror did not write goes to `versions\`, and a
   JPEG now kept as JXL is in the backup as that JXL, which gives the same bytes
   back (step 4).
2. **Look at the trash:** `python photo_backup.py` → `[8] Mirror` → `[3] What
   is in the trash`, or `python mirror_backup.py --dest "H:\BACKUP"
   --show-trash`. It lists each run (when its files were taken out, until when
   they stay, how many), the folders they came from, and the folder of each run.
3. **Copy the file back** from the folder of its run, `<run>\` inside one of the
   three: the folders in it are the same as in the backup
   (`trash\<run>\2024\Trip\DSC_0001.NEF`). The
   list of every file of a run, with where it was and why it left, is
   `Logs\<run>_mirror_actions.csv` (`<run>` is the folder's name, the time the
   run started).
4. A file that is still in the backup (it did not leave) is restored as usual
   with `restore_backup.py` ([restoring.md](restoring.md)).

A file deleted from the source by mistake leaves the backup at the next mirror
(into `trash\`): from then on its `MIRROR_KEEP_DAYS` days count.

## What it does

Two modes:

- **Scoped** (the default): it touches only what the folders of this run
  cover. A backup that holds `A` and `B`, mirrored from a manifest that names
  only `A`: `A` is mirrored (new files copied, changed files replaced, files
  gone from `A` removed) and `B` is left exactly as it is.
- **Total** (`--total`): the backup becomes this run. Files that came from
  folders that are not in this run leave the backup too. It always needs a
  person who types the number of files, and it cannot run with `--unattended`. Before the
  question it says how many of these files have no other copy in the backup *(v0.14.2)*.

What is copied is decided exactly as by [`manifest_backup.py`](per_folder_modes.md)
(or by `selective_backup.py` with `--source`): the mirror only adds what leaves.

## The Mirror column

Each manifest line chooses what "gone" means, in an optional `Mirror` column
(`manifest_backup.py` reads it and ignores it):

```csv
Folder,Mode,Originals,Mirror
G:\2024,4,raw,
G:\2025,2,raw+jpeg,selection
```

| `Mirror` | What leaves the backup |
|---|---|
| `disk` (empty = this) | only what is gone from the folder on the disk. A file still in the folder stays in the backup, even if the line no longer selects it |
| `selection` | also what the line no longer selects: a lower mode, `Skip=yes`, `Only`, `Exclude`, a Capture One cache no longer copied, a photo whose export you withdrew. Not what only a first export, or the loss of the last one, took out ([what stays](#what-stays-although-its-line-no-longer-selects-it)) |

A file of a `disk` line that the line no longer selects shows as *kept: still
on the source (Mirror=disk)*. Without a manifest, `--mirror disk|selection`
chooses for the whole run (default `disk`).

## What stays although its line no longer selects it

*(v0.14.2)* In a `selection` line, **a rule you set may take copies out;
what only happened inside a shoot may not take out what had come along whole.**
A new shoot in a `+` mode is copied whole. Your first three exports make it a session,
and its other 77 photos are no longer selected: until v0.14.1 the next
mirror moved those 77 copies to the trash, unattended. Now they stay, and both boxes
name the shoot, the files and their size.

| What happened | Until v0.14.1 | Now |
|---|---|---|
| first exports in a shoot that had come whole | the other photos left | they stay |
| a photo of such a shoot is exported, and that export is withdrawn later | it left | it stays in a `+` line |
| **no export of the shoot names an original any more**: the folder deleted to export again, moved, emptied, or all its files renamed | the photos left | the exports leave, the originals stay, also while you export again one by one |
| an export is withdrawn, the others are there, and the shoot never came whole | its photo left | its photo leaves |
| the same, and an export there names no original (a new name? a `Contact sheet.jpg`?) | its photo left | its photo stays |
| a shoot renamed **and** exported from between two runs, also in a `disk` line | its other photos left as "gone" | they stay |
| photos that get **new file names** (a rename program, `(2)` when two shoots are joined) and are not selected under them, also in a `disk` line | left as "gone" | they stay: a file of the same size, ending (`.jpeg` counts as `.jpg`, `.tiff` as `.tif`) and exact date is on the disk, also when it has the old name of another photo now (numbered anew after some were deleted) |
| chosen photos moved into another shoot, away from their exports | left as "gone" | they stay |
| a RAW comes beside a photo that was JPEG only, or the RAW of a sidecar is moved away; an export is changed into a format that is not copied | the JPEG, the sidecar, the photo left | they stay |
| a lower mode, a smaller `Originals`, `Skip`, `Only`, `Exclude` | left | leave, also of a shoot that had come whole |
| rejects moved into a folder the session leaves out (`_OUTTAKES`) | left | leave; of a shoot that had come whole, they stay in a `+` line |

How it knows: every real run (backup, manifest, mirror) notes in the catalog how it took each
file, and whether it ever came with its whole shoot. A backup written by v0.14.1 or older has
no such note, and one an older version wrote to in between is not trusted: then a copy
stays in every case that could be one of these, *not known how it came*. A copy that stays is not updated
when its photo changes, as every copy that is not selected.

A photo under a new name with its old date is recognized by its size, ending and date alone; it is not read. Two different
photos can agree in all three. Then one copy too many stays, until the other
file is gone from the disk or is copied itself. The other way round, two frames of a burst with one size
**and** one exact date that are numbered anew, and not selected, cannot be told apart: a copy can leave for the trash.

**One case still sets a copy aside:** photos get new numbers, and an **exported** one now has the name another
photo had before. The exported photo takes that place in the backup, and the copy that was there, of
the other photo, goes to `trash_versions\` for its days, as with every changed photo (of 60 photos
numbered anew, 5 of them exported, it was 2; never more than were exported). To keep such a photo in the backup, export it, or give its folder a mode that
takes it (`2` or more).

The box shows the shoots in full, with the reason, when they are new. As long as nothing changes the next
nights say it in one sentence with the numbers; `_actions.csv` has every file
(`action` = `keep`).

**To let them leave** ("follow my choice"): name the shoot, or a folder above
several, and type the number of files:

```console
python mirror_backup.py --manifest backup_manifest.csv --dest "H:\BACKUP" --follow "G:\2026\260412_Aso"
```

From the menu: `[8] Mirror` → `[5]`. The rest of the mirror runs as ever. They go to the
trash, and from then on that shoot follows its exports. Never with `--unattended`
(exit 2); `--yes` does not answer it.

## How "gone" is proven

*(v0.14.3)* **A copy leaves as *gone from the source* only with a proof. What was not asked, could not be read, or cannot be
told apart stays, and the log says so** (`STAYS`, with the reason).

A name and a date prove nothing: you set the clock of a shoot right, then you rename the shoot, and neither is left. So,
before a copy leaves, the mirror asks every file that could be its photo: all files with its ending in the folders of the
manifest, and in the folders beside them that no line covers (a new year), unless the backup has a copy of that very file.
It compares the pictures, not the files: dates, tags or a preview that a program wrote into a photo do not matter.

| The files that were asked | Then the copy |
|---|---|
| one is the photo, wherever it lies and whatever it is called | stays (`NOT GONE` in the log, with the old and the new folder); a photo among your rejects or in a folder a line leaves out leaves as before |
| all said no | leaves |
| one could not be read (locked, no rights, only in the cloud), or a folder could not be listed, or a listed folder is not there tonight | stays until it can be read |
| the time ran out (`ASK_MINUTES`, 10 a run) | stays; the next run goes on where this one ended |
| one cannot be told from it: a blank picture, a sidecar without a mark of its photo, a photo that is kept as JXL since an earlier version | stays while that file is there without a copy of its own |

Each file is read once, and only a small part of it; what it said is kept in `_photo_backup\asked.sqlite`. You can delete that file:
then they are asked again. On a night when nothing is gone from its place, nothing is asked.

**What this does not cover**, in one line each:

- A photo into which a program wrote more than 64 KB before *and* behind the picture, and that also got a new name, is not known again.
- An edited picture (retouched, turned, saved anew) is another picture. It is known by its name where its neighbours went, or beside its RAW; with another name and place its copy, the older version, leaves. A RAW is never judged by its name.
- Of two versions of one picture (a scan and its retouched copy), the copies of both stay while one of them is there under a new name.
- A photo moved to a place that is neither in the manifest nor beside its folders is gone; so is one in a folder your lines skip or exclude, or behind a link inside your folders.
- When an exported photo takes the name another photo had, the copy of that name is replaced and goes to `trash_versions\` ([more](#what-stays-although-its-line-no-longer-selects-it)).
- A deleted JPEG or TIFF stays while a file of its name that has no copy lies in the folder its neighbours went to, or in one whose name contains the old one's (`Aso` and `Aso 2`).

## What leaves the backup and what never does

| Why the file is in the backup but not in the plan | Scoped | Total |
|---|---|---|
| gone from the source (proven: the folder above could be read, the file is not there, and [no other file can be it](#how-gone-is-proven)) | leaves | leaves |
| gone from its place, but it lies in another place of this run that is not selected, under its name or another, with its date *(v0.14.2)* or another *(v0.14.3)* | as the next row, for its new place | the same |
| no longer selected by its line | only in a `selection` line, and only when [a rule of yours or a withdrawn export](#what-stays-although-its-line-no-longer-selects-it) took it out | the same |
| of a manifest line whose folder is gone while its disk is there *(v0.14.2)* | **never** | **never** |
| not at its place, and [not proven gone](#how-gone-is-proven) *(v0.14.3)* | **never** | **never** |
| the source cannot be read (a drive not connected, access denied) | **never** | **never** |
| from a source that is not in this run (same folder names on another disk) | never | leaves |
| in a folder that is not in this run (the `B` above) | never | leaves |

And in every mode:

- **Only what the backup wrote leaves**: a file with a row in the catalog that
  still has that row's size and date. A file you put in the backup yourself,
  or that you changed there, never leaves; the summary counts it (*not written
  by the backup* / *changed in the backup by hand*). A file that already
  matched its source when a backup first saw it was adopted into the catalog
  then, and counts as written by the backup.
- **A changed file** is replaced. Its old copy goes to `trash_versions\` when the
  backup wrote it, and to `versions\` (as in a normal backup) when it did not.
  An old copy identical byte for byte to the new one is not kept. One that changed
  **without a new date** ([how it is seen](verifying.md#an-edit-that-keeps-size-and-date),
  *v0.14.1*) is replaced when you answer the box, which names it (20 names at most; all are in
  `_actions.csv`); `--unattended` or `--yes` leaves it, named, exit 1.
- **A JXL the manifest no longer wants** (the line's `Tiff` or `Jpeg` says copy
  now) leaves like the old copy of a changed file, to `trash_versions\` when the
  backup wrote it, only after the plain copy of the same file is in the backup
  and holds the bytes the JXL was made from (SHA-256). A JXL proven to be of an
  older version of the file (another size, or the bytes copied differ) leaves
  too, as an old version (`UNDONE (older version)`); without proof it stays
  (`UNDO SKIPPED` in the log). It is counted in the line's limit
  (`MIRROR_MAX_DELETE_PERCENT`) and shown in the box (*JXL replaced by the
  file*). With no trash (`MIRROR_VERSIONS_KEEP_DAYS = 0`) it frees no room for
  the copies: it leaves after them.
- **Never behind a link**: a file whose source is behind a link or junction
  the backup does not follow stays.
- **A line with read errors removes nothing** in that run (without a
  manifest, an error anywhere stops every removal). The other lines remove nothing as *gone* either: the photo
  may lie where the run could not read *(v0.14.3)*. The box names what could not be read, and since which day
  nothing leaves for being gone; as long as a folder can never be read, or a listed one is not there, nothing does.
- **Only what the summary showed**: right before removing, each source is
  asked again; a file whose reason changed stays, and one that appeared after
  the summary waits for the next run.
- A folder left empty by a removal is removed (`os.rmdir`); never a folder of
  `_photo_backup`.

## What you see before anything changes

The backup's usual summary comes first; the mirror's own box comes last, so it
is on the screen when the question is asked. Its first lines say what matters:

```
== mirror_backup 0.14.0-rc2 ====================================================
 MIRROR (scoped) - what changes in H:\BACKUP
 1,204 files (34.1 GB) will be removed from the backup: to the trash until
 2026-12-19. 37 files (2.0 GB) leave the backup, replaced by a newer form of the
 same file: to the trash until 2026-12-19.
================================================================================
                                                         files        size
  already the same                                     98,765      3.21 TB
  copy (new on the source)                              1,234      45.6 GB
  replace (changed on the source)                          39       2.1 GB
    old copy to the trash                                  37       2.0 GB
    old copy to versions\ (not written by the backup)      2     104.9 MB
  remove from the backup (to the trash)                 1,204      34.1 GB
    gone from the source                                1,000      30.0 GB
    no longer selected by its line                        204       4.1 GB
  keep (not removed)                                    5,120     210.4 GB
    still on the source (Mirror=disk)                   5,000     200.0 GB
    the source cannot be read                             100       9.0 GB
    changed in the backup by hand                          20       1.4 GB
  not written by the backup (never touched)                 3     102.4 MB

  Where the files to remove are (the folders with the most):
    2024\Viagem a Sao Luis\Dia 2                          250      12.0 GB

  Removed and replaced files can be copied back from these folders:
    H:\BACKUP\_photo_backup\trash\261119_221500   (until 2026-12-19)
    H:\BACKUP\_photo_backup\trash_versions\261119_221500   (until 2026-12-19)

  The list of every file and what happens to it:
    261119_221500_mirror_actions.csv
    in C:\photo-backup\Logs
================================================================================
Mirror now? copy 1,234, replace 39, remove 1,204 [y/N, Enter = no]
```

What leaves because a newer form of the same file takes its place (the old copy
of a changed file, a copy its JXL replaces, a JXL its plain copy replaces) is in
those first lines too, even when nothing is removed ("No file is removed for
being gone or unselected. 1 file (0.4 KB) leaves the backup, replaced by a newer
form of the same file: to the trash until ..."), and the trash folder is printed
whenever something goes there *(v0.14.0)*. A file left as it is by
`--adopt-by-hash` (read-only, the source's bytes) has its own row, *left as they
are*.

Anything that needs attention follows in its own lines marked `!!` (the trash
cannot be used, read errors, a line over the limit, a total mirror). After the
run, a box of the same shape says what **happened**, with the trash folder of
the run again. Every box carries the program and its version in its top border
(`== mirror_backup 0.14.0-rc2 ===`), as the summary's first line and the
console's title do. A run that stops says so in a box of its own:
`MIRROR STOPPED - nothing changed in H:\BACKUP`, why, and what to do.

## The trash

- **Where:** three folders under `<backup>\_photo_backup\` *(since 261126,
  keep-days)*, each with one folder per run (its name is the time the run
  started, `YYMMDD_HHMMSS`) and the same folders as the backup inside:
  `trash\` (`MIRROR_TRASH_FOLDER`) for what the mirror **removed** (gone from
  the source, no longer selected), `trash_versions\`
  (`MIRROR_TRASH_VERSIONS_FOLDER`) for the **old copies it replaced** (a changed
  file, a JXL undone or made again, the JXL of an older version) and
  `trash_originals\` (`MIRROR_TRASH_ORIGINALS_FOLDER`) for the **TIFF copies a
  JXL replaced** (each listed in the catalog's `originals` table). A JPEG copy
  its JXL gives back byte for byte is deleted, not kept. What the mirror did not
  write goes to `versions\`, as in a normal backup.
- **How long:** each folder its own days: `MIRROR_KEEP_DAYS`,
  `MIRROR_VERSIONS_KEEP_DAYS`, `MIRROR_ORIGINALS_KEEP_DAYS` (30 each), or
  `--keep-days`, `--versions-keep-days`, `--originals-keep-days` for one run (a
  whole number, `0` or `never`). The first real mirror on or after that day —
  the day the screen shows, at any hour *(v0.14.0-rc2)* — deletes the run's
  folder for good, also unattended. `never` keeps it until space is short. With
  `0` nothing goes to that folder: what leaves is deleted at once, and what is
  already in it is deleted too; both need the number of files typed in that run
  (`--unattended` stops, nothing changed), and never more files of a folder are
  deleted at once than were typed for it: anything more goes to that folder,
  and the next run asks for it.
- **`--show-trash` and `--empty-trash`** say "only when space is short" for a
  folder kept `never`, never a date. A catalog that another program holds while
  `--empty-trash` deletes stops it there: what was deleted is said, the rest
  stays (exit 1). The same while a mirror deletes its trash past its date:
  nothing more leaves the backup, the `MIRROR STOPPED` box says what was
  deleted (exit 1).
- **Look:** `--show-trash` (`[8]` → `[3]`): every run of the three folders,
  newest first, with its date, until when it stays, its files and where they
  came from. Changes nothing. The menu's `[9] Backup space` shows the three
  folders beside the normal backup's `versions\` and `originals\`
  ([reruns_and_moves.md](reruns_and_moves.md#what-the-backup-sets-aside-and-for-how-long)).
- **Empty it:** `--empty-trash` (`[8]` → `[4]`) deletes everything in the three
  folders, or with `--before YYYY-MM-DD` only what was taken out before that day,
  after you type the number of files. Never with `--unattended`.
- Only folders named like a run are ever deleted, each only by its real path:
  a folder of another name in the trash is listed and never touched, and a
  link or junction inside is left where it is (and is not an error of every
  later run, *v0.14.0-rc2*). If `_photo_backup`, a trash folder, `versions\` or
  `tools\` is itself a link or junction, the mirror changes nothing (exit 2),
  and so does any other link
  or junction inside the backup on the way to its files *(v0.14.0-rc2)*.
- **Ctrl+C** while files are removed or the trash is emptied still ends with
  the box (`MIRROR INTERRUPTED`) and the list of what was done to each file
  *(v0.14.0-rc2)*.

## Locks

- **The limit per line:** a line that would remove or replace more than
  `MIRROR_MAX_DELETE_PERCENT` (20) % of its files in the backup, and at least
  `MIRROR_MAX_DELETE_MIN` (5) files, changes nothing until a person types the
  number of files. A replaced file counts when its old copy is ours (it goes
  to the trash too); the edit files every edit rewrites
  (`AUTO_UPDATE_EXTENSIONS`: `.xmp`, `.cos`, ...) do not *(v0.14.0-rc2)*. The
  usual causes: the folder was deleted or moved on the source, another disk
  got the source's drive letter, the line's mode was lowered, or a program
  rewrote the files (ransomware encrypts them in place).
  `--allow-mass-delete` lets it through without the question (from the
  command line only; a preset never saves it).
- **Typing the number** is the confirmation of everything that cannot be
  undone or is unusual: the number of files changes every time, so it cannot
  be typed from habit, and reading it is reading how much is at stake. Enter,
  `y`, a wrong number or a closed console cancel, and nothing changes.
- **One run at a time:** a real run holds `_photo_backup\mirror.lock`; a
  second run (or a dry-run) stops while a live run holds it. The lock of a run
  that is not running any more (killed, the PC turned off) is taken over.

## When it does not fit

When the copy does not fit even after the trash past its date is deleted, the
mirror offers what could be deleted **for good** to make room: the chooser the
normal backup uses too *(261126, keep-days)*, with the mirror's three trash
folders as its options — for each folder that holds something, its oldest run
folders (when they are enough alone) and all of it, the one that deletes the
least first:

```
  !! NOT ENOUGH SPACE on H: - 312.4 GB missing.
     It fits if the mirror deletes these FOR GOOD (no way back):
       1) mirror trash: the oldest (2026-10-19 to 2026-11-02)  1,204 files  340.1 GB   free after 352.5 GB  <- recommended
       2) mirror trash: all of it                              3,410 files  812.0 GB   free after 824.4 GB
       3) mirror trash: TIFF originals: all of it                 12 files    9.0 GB   free after 21.4 GB  (not enough alone)
       Enter) cancel: nothing changes
```

Several can be chosen (`1 3`; two of one folder: the larger wins); then you type
the number of files. The run deletes them before the first copy, asks the disk
again, and stops when it still does not fit — no second question. The disk is
asked again after the removals whenever the space check counted on what was to
be deleted (the trash past its date too): a run folder that could not be deleted
never lets the copy start on a full disk. When files had already left the backup
by then, the mirror's box (`MIRROR STOPPED`) says what left and the trash folder
it is in (exit 1: something changed); else the STOP box (exit 2). *What
this run removes, without the trash* is no longer an option: `--keep-days 0`
does that, after its own typed number. A run with nothing to copy never asks: it
needs no space *(v0.14.0-rc2)*. Unattended, the mirror stops instead and names
what is set aside. `_free_space.csv` lists the run folders of every option.

## Unattended runs

A listed folder that is gone (renamed, moved) while its disk is there no longer stops the run
*(v0.14.2)*: the other lines go on, it is named at the start and at the end, nothing of its
backup is touched, exit 1. A disk that is not there stops it, as before.

`--unattended` (what a preset of the menu uses) never asks anything. What would
need a typed number stops the run with exit 2, nothing changed: a line over the
limit, not enough space, a trash folder with `0` days that would delete
something, `--empty-trash`. `--total` and `--follow` cannot run unattended.
`--yes` alone only skips the "Mirror now?" question; a number that needs typing
is still asked at the console. A preset made from `[8] Mirror` runs the scoped
mirror of its manifest with `--unattended` ([menu.md](menu.md#unattended-runs-task-scheduler)).

## Options

There is no `--resume`: the mirror decides what leaves from a fresh listing
([pause and resume](reruns_and_moves.md#pause-and-resume-a-long-run) is for the
backup); a mirror run leaves the backup's saved plan as it is (a resume after it
proves every file again and finds little to do).

| Option | Description |
|---|---|
| `--manifest PATH` | the manifest (`Folder,Mode,Originals,Mirror,Tiff,Jpeg`; `Tiff` and `Jpeg` keep that line's TIFFs and JPEGs as JXL, [tiff_to_jxl.md](tiff_to_jxl.md)) |
| `--source PATH` | without a manifest: a folder to mirror (repeatable). Every selection option of `selective_backup.py` works too (`--unselected`, `--unexported`, `--c1-cache`, `--exclude-folders`, ...) |
| `--dest PATH` | the backup; required |
| `--modes PATH` | the modes table (default `backup_modes.csv` beside the scripts) |
| `--base PATH` | with `--source`: the base of the layout (default: the drive root) |
| `--mirror {disk,selection}` | with `--source`: what "gone" means for the whole run (default `disk`) |
| `--total` | also remove what came from folders that are not in this run (typed confirmation) |
| `--follow FOLDER` | let the copies leave that [stayed](#what-stays-although-its-line-no-longer-selects-it) in this shoot, or in every shoot below this folder (repeatable; typed confirmation) *(v0.14.2)* |
| `--allow-mass-delete` | let a line remove or replace more than `MIRROR_MAX_DELETE_PERCENT` of its files without typing the number |
| `--keep-days N\|never` | days what the mirror removes stays in `trash\` (default `MIRROR_KEEP_DAYS`); `0` = deleted at once, typed |
| `--versions-keep-days N\|never` | the same for `trash_versions\` (default `MIRROR_VERSIONS_KEEP_DAYS`) |
| `--originals-keep-days N\|never` | the same for `trash_originals\` (default `MIRROR_ORIGINALS_KEEP_DAYS`) |
| `--jxlphoto PATH` | jxl-photo's `jxl_photo.py` or `jxl-photo.exe`, for the lines that keep TIFF or JPEG as JXL (default `JXLPHOTO`) *(v0.14.0-rc2)* |
| `--retry-conversions` | try again what jxl-photo could not convert in `CONVERT_GIVE_UP_AFTER` runs in a row *(v0.14.0-rc6; [a file jxl-photo cannot convert](tiff_to_jxl.md#a-file-jxl-photo-cannot-convert))* |
| `--reconvert-older` | make again every TIFF kept as JXL whose JXL was made by an older jxl-photo; the old JXL goes to the trash (each counts in its line's limit). One run; not with `--no-convert` ([a new jxl-photo](tiff_to_jxl.md#a-new-jxl-photo)) |
| `--adopt-by-hash` \| `--no-adopt-by-hash` | adopt a backup file that has no row only when its bytes are the source's (both are read); the same size with another date is adopted, its date set to the source's (default `ADOPT_BY_HASH`; [a backup made by another program](reruns_and_moves.md#a-backup-made-by-another-program)) |
| `--no-convert` | the conversion off for this run: what would be converted is copied as it is; the JXL already in the backup stay, unless their file changed *(v0.14.0-rc5; [the conversion off](tiff_to_jxl.md#the-conversion-off-a-trip-with-a-slow-computer))* |
| `--work-dir PATH` | where the conversions run (default `JXL_WORK_DIR`; empty = the system's temp folder) *(v0.14.0-rc5)* |
| `--unattended` | nobody at the console: never ask; what needs a typed number stops the run (implies `--yes`) |
| `--show-trash` | list what is in the trash of `--dest` and how to get it back; changes nothing |
| `--empty-trash` | delete the trash of `--dest` for good, after the typed number of files |
| `--before YYYY-MM-DD` | with `--empty-trash`: only what was taken out before that day |
| `--dry-run` | show what would happen; change nothing |
| `--yes` | do not ask "Mirror now?" (a number that needs typing is still asked) |
| `--export-formats SPEC` | as in `manifest_backup.py` (default from `selective_backup.py`) |
| `--verify-copy {none,size,hash}` | verification of each copy (default from `selective_backup.py`) |
| `--space-margin-gb N` | free space kept on the backup's drive (default from `selective_backup.py`) |
| `--expect-backup-id ID` | stop (exit 2) unless the destination holds this backup ID |
| `--version`, `--help` | the version, the usage |

There is no `--move-orphans` and no `--verify`: verify the mirror's backup with
`manifest_backup.py --verify` (or `selective_backup.py --verify`), as any
other ([verifying.md](verifying.md)).

## Settings

At the top of `mirror_backup.py`:

| Constant | Default | Meaning |
|---|---|---|
| `MIRROR_KEEP_DAYS` | `30` | days a removed file stays in `trash\`; `0` = no trash (deleted at once, typed); `None` = never by age |
| `MIRROR_VERSIONS_KEEP_DAYS` | `30` | the same for the old copies it replaced, in `trash_versions\` |
| `MIRROR_ORIGINALS_KEEP_DAYS` | `30` | the same for the TIFF copies a JXL replaced, in `trash_originals\` |
| `MIRROR_MAX_DELETE_PERCENT` | `20` | the limit per line, in % of its files in the backup; `0` = no limit |
| `MIRROR_MAX_DELETE_MIN` | `5` | ... and the fewest files that can trip it |
| `MIRROR_TRASH_FOLDER` | `trash` | the folder of what it removed, under `_photo_backup` |
| `MIRROR_TRASH_VERSIONS_FOLDER` | `trash_versions` | the folder of the old copies it replaced |
| `MIRROR_TRASH_ORIGINALS_FOLDER` | `trash_originals` | the folder of the TIFF copies a JXL replaced |
| `MIRROR_LOCK_FILE` | `mirror.lock` | the lock of a running mirror, under `_photo_backup` |
| `MIRROR_SUMMARY_LINES` | `10` | lines per table on the screen (the CSV has all) |

The manifest's `Mirror` column: `DEFAULT_MIRROR` and `MIRROR_VALUES` in
`manifest_backup.py` ([per_folder_modes.md](per_folder_modes.md#settings)).

## Logs, CSVs and exit codes

In `Logs\`, next to the backup's usual CSVs (`<stamp>_mirror_plan.csv`, ...):

- `<stamp>_mirror_actions.csv` — one line per file the mirror looked at:
  `action` (`remove`, `drop_row` = already missing from the backup, only its
  record goes, `keep`, `replace`, `versions`, `stray` = not written by the
  backup, `trash_purge`, `trash_foreign`, `wait` = changed without a new date, left for a
  person), `reason`, `line`, `rel`, `size`,
  `source_path`, `note` and `result` (written before the run as `planned`,
  rewritten at the end with what happened).
- `<stamp>_mirror_free_space.csv` — when it does not fit: the run folders of
  every option (`option`, `run_folder`, `taken_out`, `files`, `size`).
- The log names each step: `MIRROR TRASH <rel>`, `MIRROR DELETED <rel>`,
  `MIRROR TRASH old copy <rel>`, `MIRROR REPLACED <rel>`, `MIRROR ROW DROPPED
  <rel>`, `MIRROR KEPT <rel>: <why>`, `PURGED _photo_backup\<folder>\<run>`,
  `CONFIRMATION given|refused`, `FREE SPACE chosen`, `LOCK taken over`.
- `--show-trash` and `--empty-trash` write `<stamp>_mirror_trash.log`.

| Exit code | Meaning |
|---|---|
| `0` | done |
| `1` | done, with problems: a copy or a removal failed, a line could not be read (it removed nothing), a listed folder is gone, the trash could not be fully deleted |
| `2` | stopped before changing anything: a usage error, the lock, the limit, a total mirror not confirmed, not enough space, a cancelled question, a damaged catalog, the wrong backup, a Python older than 3.12 |
| `130` | interrupted (Ctrl+C) |
