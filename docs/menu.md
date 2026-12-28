# The interactive menu (`photo_backup.py`)

The easiest way to use photo-backup. The menu never copies anything itself:
it runs `selective_backup.py`, `manifest_backup.py`, `mirror_backup.py`,
`restore_backup.py` or `captureone_backup.py` with the options you confirmed,
so every [safety guarantee](safety.md) holds either way.

```console
python photo_backup.py
```

```
== Menu ==
  [1] Back up (dry-run first, then copy)
  [2] Verify a backup
  [3] Presets
  [4] Settings
  [5] Restore from a backup
  [6] Capture One only (back up, restore, force, undo)
  [7] Manifest (each folder with its own mode)
  [8] Mirror (the backup follows a manifest; removes what is gone, through a trash)
  [9] Backup space (what is set aside, when it is deleted)
  [0] Exit
```

- **[1] Back up** asks for the folders to back up, the destination (it lists the connected drives with their free space), the export formats, the subfolders to skip and the other options (every `--unselected` value the backend accepts; whether to copy the Capture One cache, the jxl-photo derivatives and Capture One's own files) — then runs a **dry-run** with those choices. **"Changed photos (ask / always / never)"** says what happens when a photo changed on the source: `ask` (the default) shows them and asks each time ([below](#when-photos-changed)). The command line it runs always names each choice, also a "no" (`--no-c1-cache`, `--no-derivatives`), so a default changed at the top of `selective_backup.py` never turns what the menu showed into something else. You read what would be copied, what would not, and whether it fits; only then it asks **"copy now?"**. If some folders could not be read, it says so and asks again before copying the rest.
- Your choices are remembered: the next time, it shows them and asks **"Use these settings?"** — Enter, and the dry-run starts.
- **[2] Verify** runs `--verify quick` or `--verify full` on a backup. With `full` it also asks **"Max GB to verify in this run (0 = everything)"** — see [Rolling verify](verifying.md#rolling-verify). Its question "Also verify Capture One's own files?" is remembered apart from the backup's: a "no" here does not turn off the Capture One step of the next backup.
- **[3] Presets**: after a backup the menu offers to save its settings (and the backup's ID) under a name. A preset runs from the menu (dry-run first) or unattended; if the drive letter changed, the menu finds the backup by its ID ([backup ID](verifying.md#which-disk-is-this-backup-id)).
- **[4] Settings** shows where the remembered choices live (`~/.photo_backup_config.json`, or `$PHOTOBACKUP_CONFIG`) and the defaults of `selective_backup.py`, with those of the TIFFs kept as JXL (`JXLPHOTO`, `TIFF_JXL_PROFILES`, `JXL_WORK_DIR`, `KEEP_TOOLS_IN_BACKUP`, `KEEP_TOOLS_EXTRA`; [tiff_to_jxl.md](tiff_to_jxl.md), *v0.14.0-rc2*). The menu reads those defaults from `selective_backup.py` itself: edit the top of that file and the menu follows. **"Set where jxl-photo is"** *(v0.14.0-rc4)* remembers your jxl-photo (`jxl_photo.py` or `jxl-photo.exe`, checked first: [the contract](jxlphoto_contract.md)) in that same file, and the menu gives it (`--jxlphoto`) to every backup, mirror and restore it runs — no path of yours inside the scripts; `-` forgets it. **"Set where the conversions run"** *(v0.14.0-rc5)* remembers, for this computer, a folder that exists (say `E:\TEMP`, to spare the system's SSD): every backup and mirror it runs converts there (`--work-dir`), jxl-photo's own temp files included; `-` forgets it (then `JXL_WORK_DIR`, by default the system's temp folder). **"Turn the conversion off on this computer"** *(v0.14.0-rc5)*: for a slow computer (a trip), every backup and mirror the menu runs gets `--no-convert` — the JXL already in the backup stay, a new or changed TIFF or JPEG is copied as it is, and a backup with the conversion on makes it JXL later ([the conversion off](tiff_to_jxl.md#the-conversion-off-a-trip-with-a-slow-computer)); while it is off, the menu's first screen says so; the same question turns it back on. **"Try them again in the next backup"** *(v0.14.0-rc6)*: the files jxl-photo could not convert in `CONVERT_GIVE_UP_AFTER` backups in a row are kept as they are and not tried again ([a file jxl-photo cannot convert](tiff_to_jxl.md#a-file-jxl-photo-cannot-convert)); after a new jxl-photo or libjxl, this asks the next backup, manifest or mirror the menu runs to try them again (`--retry-conversions`, its dry-run too). A file beside the menu's own file holds the request (`.retry-conversions`), and it goes once a backup has really run (exit 0 or 1). **"Make again the TIFF JXL made by an older jxl-photo (next backup only)"** *(v0.14.0)*: the same kind of request (a file `.reconvert-older`, taken by the next backup, manifest or mirror the menu runs, `--reconvert-older`; its dry-run too; never with the conversion off), for after a new jxl-photo: the TIFF JXL of an older jxl-photo are made again ([a new jxl-photo](tiff_to_jxl.md#a-new-jxl-photo)). Neither request is given to, nor spent by, a verify, a manifest's analysis or the mirror's trash commands (show, empty) *(v0.14.0)*; a backup that keeps no TIFF as JXL (`Tiff` = copy) still spends them, with nothing to do. The same screen shows `ADOPT_BY_HASH` with the other defaults ([a backup made by another program](reruns_and_moves.md#a-backup-made-by-another-program)).
- **[5] Restore** lists the backup's top folders, asks what to restore and where to (the original places or another folder), runs a dry-run and then restores after a yes. When the backup keeps TIFFs or JPEGs as JXL, it says how many (and how many TIFF are lossy) and asks what they become: all back to TIFF / JPEG, only the lossless ones, or every one as JXL (`--convert-back`, [the table](tiff_to_jxl.md#restoring); *v0.14.0-rc3*). Files that sit loose above the listed folders (directly in the year) have a line of their own, `(files directly in 2025)`, which restores those files only *(v0.13.1)*. See [restoring.md](restoring.md).
- **[6] Capture One only** backs up just Capture One to a folder you choose, restores from one, force-restores and undoes the last force restore; see [Capture One's own files](captureone.md).
- **[7] Manifest** asks for a manifest and a destination and offers `[1] Analyze only` (how many bytes each mode would take in each folder), `[2] Back up` or `[3] Verify` (the backup against what the manifest selects); see [Per-folder modes](per_folder_modes.md). `[2] Back up` does what `[1]` does: it asks whether to back up Capture One's own files too and what to do with changed photos (ask / always / never; the answers are remembered for the next manifest run), then runs a dry-run with those answers — the Capture One step too — and the copy after a yes. `[3] Verify` asks quick or full, with `full` the "Max GB" (default `VERIFY_MAX_GB` of `selective_backup.py`), and verifies `_captureone` too when the backup has one. `[4] Continue the last backup` *(v0.14.0-rc10)* asks nothing *(v0.14.1: the saved plan has the answer about changed photos)* and runs the manifest once with `--resume`, without a dry-run: the backup shows what the saved plan left and asks before it goes on ([pause and resume](reruns_and_moves.md#pause-and-resume-a-long-run)).
- **[8] Mirror** runs [`mirror_backup.py`](mirror.md): `[1] Mirror` asks for the manifest and the backup, then runs the mirror once: its box, last on the screen, says how many files will leave the backup and until when they stay in the trash, and right below it the mirror asks **"Mirror now? copy N, replace N, remove N [y/N, Enter = no]"** — the default is **no**: Enter changes nothing. The numbers are those of the run that changes the backup *(v0.14.0-rc2; in rc1 the menu asked after a dry-run and then ran the mirror with `--yes`, so what changed in between was not asked about)*. When something needs it (a line over the limit, not enough space), the mirror asks you to type the number of files. After a mirror it offers to save it as a preset. `[2] Total mirror` also removes what came from folders not in the manifest (never as a preset). `[3] What is in the trash` lists what the mirror took out, until when it stays and how to get a file back ([Lost a file?](mirror.md#lost-a-file-getting-it-back)); `[4] Empty the trash` deletes it for good, everything or only what was taken out before a day, after the typed number. When a folder of the manifest is not there, `[7]` and `[8]` name it and go on with the others. `[5] Follow my choice in a shoot` *(not yet released)* runs the mirror and lets the copies leave that [stayed](mirror.md#what-stays-although-its-line-no-longer-selects-it) when a shoot was exported from, after the typed number.
- **[9] Backup space** *(261126, keep-days)* asks for the backup and runs `selective_backup.py --space-report --dest <it>`: what the backup holds set aside — old versions (`versions\`), TIFF originals (`originals\`), the mirror's three trash folders —, run folder by run folder, when each is deleted and how much deleting it would free. It only reads the backup. See [what the backup sets aside](reruns_and_moves.md#what-the-backup-sets-aside-and-for-how-long).
- **[4] Settings: how long what is set aside is kept** *(261126)*: a small table, kind | backup | mirror, with the days this computer runs (its own choice, else the script's setting: `VERSIONS_KEEP_DAYS`, `ORIGINALS_KEEP_DAYS`, `MIRROR_KEEP_DAYS`, `MIRROR_VERSIONS_KEEP_DAYS`, `MIRROR_ORIGINALS_KEEP_DAYS`). Each can be changed for this computer: a whole number of days, `never` (only when space is short), `0` (not kept: the menu warns that what leaves the backup from then on is deleted at once and the files already kept in that folder are deleted at the next run, each only after you type the number of files; a run with `--yes` — the menu's own copy step and its presets — or an unattended one stops instead, exit 2, nothing changed; Capture One rewrites its settings files at each edit, so with old versions at 0 almost every run asks and presets stop) or `-` (the script's setting again). The menu gives the five values to every backup, manifest and mirror run it starts (`--versions-keep-days`, `--originals-keep-days`, `--keep-days`), read from the scripts when this computer has none; never to a verify or an analysis.

> **Tip:** The value shown in `[brackets]` is the default — just press Enter to accept it.

## When photos changed

*(v0.14.1)* When photos changed on the source since they were backed up, the menu asks
after the dry-run and before "copy now?":

```
283 photos changed on the source since they were backed up (61.0 GB).
The backup still holds their OLD version:
        280  2026\261220_Shoot  (.jxl)
          3  2019\190304_Trip  (.NEF)
!! 1 of them is now EMPTY. The backup's copy may be the good one:
    2019\190304_Trip\DSC_0412.NEF                    now EMPTY, in the backup 45.2 MB
    ... (the first names)
Yes: they are copied, and the old versions go to versions\, kept until the disk is short of space.
No:  the backup keeps the old versions, and asks again next time.
Replace them? [y/N, Enter = no; list = all names; always / never = remember it]
```

- `y` and `n` are for this run. **`always` and `never` are remembered**, in your settings or in
  the preset that is running, also for unattended runs. Change it at *Changed photos* in the
  settings of a backup (a `y` there means `always`; `update` is `--update-changed`, which does more).
- **Enter is yes only when every name is on the screen** (20 or fewer) and nothing is suspicious. It
  is **no** when a photo is now empty or far smaller, when the old versions would be deleted
  (`VERSIONS_KEEP_DAYS = 0`; the backup then asks for their number too), or without room for the new ones.
- With `VERSIONS_KEEP_DAYS = 0` an unattended run deletes nothing: it copies the new photos and leaves
  the changed ones for you, named, result 1, also after `always`.
- **The source is the OLDER one** (another disk, or put back from an old copy): a line of its own, and
  Enter is no. The newer version is the backup's.
- **Now EMPTY, or less than half of what the backup holds:** a crash or a full disk leaves such
  files, and then the backup has the good one. A TIFF that you cropped or exported again in 8 bits
  looks the same: then type `y`. A yes covers those on the screen (`all` when there are more than 20). They are asked about
  after `always` too, and an unattended run leaves them, named, with result 1.
- **Changed WITHOUT A NEW DATE** (the same date and size, other bytes): your ExifTool with `-P`, or
  damage. A group of its own; Enter is no. Asked about after `always` too, and left, named, with
  result 1 when nobody is there. The copy step reads more files than the dry-run: one it finds
  itself waits for the next run's question
  ([more, and the one exception](verifying.md#an-edit-that-keeps-size-and-date)).
- **Far too many** (more than `CHANGED_ODD_MIN`, and more than `CHANGED_ODD_PERCENT` % of the files
  compared or more than `CHANGED_ODD_MANY`) is no normal day, unless you exported or re-encoded them
  again: you type their number to replace them, also after `always`. Enter leaves them.
- The first screen of the menu names each preset whose last run left photos without an answer.
- Not in the question: sidecars and edit settings (they update themselves), a copy that is damaged in
  the backup (copied again by itself), a JXL of another profile (`--update-changed` makes it again).
- **A preset or settings of v0.14.0** that said *no* to "Replace originals/exports that changed":
  that was the default of a question, so it means *ask*. A *yes* stays what it was (`--update-changed`).

## Unattended runs (Task Scheduler)

```console
python photo_backup.py --list-presets
python photo_backup.py --run-preset "NIGHTLY"
```

`--run-preset` runs a saved preset without questions and without the dry-run step; `selective_backup.py` still refuses to start when the destination drive is missing or too full (exit 2). For the Task Scheduler, run it through `cmd /c`: the window closes when the run ends, and the task's **Last Run Result** is the backup's own exit code (see [Exit codes](commands_and_settings.md#exit-codes)); what happened is in the log and the CSVs of `Logs\`.

**Changed photos in a nightly run** *(v0.14.1)*: it never asks. The new photos are copied; the changed ones are replaced (`always`; not those that are now empty or far smaller, or changed without a new date), kept (`never`, result `0`; `1` when they are far too many), or, when nobody answered yet, left, named and listed in `_changed.csv`, with result `1` (`0x1` in the Task Scheduler; an `&&` or `if errorlevel 1` after it takes the other way). Run the preset once from the menu and type `always` or `never`. The first run after the update can show a big number: all that waited in silence before.

```
Program:   cmd
Arguments: /c python photo_backup.py --run-preset "NIGHTLY"
Start in:  C:\path\to\photo-backup
```

Not `cmd /k`: the window would stay open after the run, the task would stay "Running" until someone closes it — and by default Windows does not start a task while it is still running, so the next night's backup would not run at all. The result the Task Scheduler shows would then be the closed window's, not the backup's.

A **mirror preset** (saved from `[8] Mirror`) runs its manifest with `mirror_backup.py --unattended`: it never asks anything, never deletes from the trash before its date, and stops with exit 2, changing nothing, when something would need a typed number — a line over the limit, not enough space ([unattended runs of the mirror](mirror.md#unattended-runs)). A total mirror is never a preset.

## Run it after jxl-photo

The smooth nightly order is: [jxl-photo](https://github.com/rsilvabr/jxl-photo)
converts the new TIFF exports into JXL
masters, then photo-backup runs and picks up those masters the same night
(`jxl>tif>jpg` finds the JXL first). One `.cmd` chains both:

```bat
@echo off
cd /d C:\path\to\jxl-photo
py jxl_photo.py --run-preset "SYNC PHOTOS"
cd /d C:\path\to\photo-backup
py photo_backup.py --run-preset "NIGHTLY"
```

In the Task Scheduler, run that `.cmd` through `cmd /c`, never `cmd /k`
([why](#unattended-runs-task-scheduler)); the result is in `Logs\`. Nothing
here edits your existing scheduled tasks.

## Settings of the menu

The menu, `photo_backup.py`, has its own settings at its top *(listed
since v0.13.2)*. It reads every backup default from `selective_backup.py`
instead of repeating it:

| Constant | Default | Meaning |
|---|---|---|
| `CONFIG_PATH` | `$PHOTOBACKUP_CONFIG` or `%USERPROFILE%\.photo_backup_config.json` | the remembered choices and the presets |
| `BACKEND`, `RESTORE`, `CAPTUREONE`, `MANIFEST_BACKEND`, `MIRROR_BACKEND` | the scripts next to it | what the menu runs |
| `COPY_CAPTUREONE_SETTINGS` | `True` | every backup and verify of the menu also keeps (and checks) Capture One's own files |
| `VERIFY_MODE` | `quick` | the verify mode the menu offers first: `quick` or `full` |
| `MAX_ONLY_CHARS` | `20000` | `[5] Restore`: the most `--only` text one command may carry (Windows takes about 32 000 characters); a longer choice asks for the folder above *(v0.13.1)* |
| `FORMAT_ALTERNATIVES` | four specs | the export formats offered next to `EXPORT_FORMATS`, with what each one means |
| `UNSELECTED_TEXT` | one line per value | how the menu explains each `--unselected` value |
