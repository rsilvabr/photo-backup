# What's new, in short

The short notes of each recent release, newest first; the README keeps the
current one. Every release in detail: [version_history.md](version_history.md).

## v0.14.3

2026-12-29. A mirror keeps the copy of a photo whose date and name both changed. The release after [v0.14.2](#v0142): a backup made with it is used as it is.

- **Dates changed, then a new name: not gone any more**, in every mirror line and with `--move-orphans`. A clock set right by an hour, a time zone, a program that writes into the photos; then the shoot is renamed, moved to another year, split or joined, or its photos get new names. [How "gone" is proven](mirror.md#how-gone-is-proven)
- **A shoot moved to a year that is in no line yet** (`2027` beside `2026`) keeps its copies too, until you put the year in the manifest.
- **A copy leaves only with a proof.** What was not asked, could not be read, or cannot be told apart stays, and the log says so. Files are asked for at most 10 minutes a run (`ASK_MINUTES`); the next run goes on.
- **What you deleted leaves as before**, also in a renamed shoot: the first night, or when every file that could be it was asked.

[Everything in detail](version_history.md#v0143)

### If you use the mirror

v0.14.0 to v0.14.2 could move good copies to the trash, and end as if all was well, when both of these had happened to a shoot: its dates were changed, and it (or its photos) got another name, folder or year. The same when a shoot was moved to a year that the manifest did not list yet, also with its old dates. Your photos on the source were never touched. Plain backups without `--move-orphans` took nothing out.

1. **Look into the trash**: menu `[8]` → `[3]`, or `python mirror_backup.py --dest "H:\BACKUP" --show-trash`. It keeps 30 days, unless you changed that. Look for a shoot you renamed or moved.
2. **Update first, then put the copies back**: copy the files from `_photo_backup\trash\<run>\...` into the folder of the shoot in the backup, under the name it has today. The mirror never removes files put there by hand, but the backup has no record of them, and [the restore leaves them out](restoring.md#files-without-a-record) and names them. [Where the trash is](mirror.md#lost-a-file-getting-it-back)
3. **Then let the backup record them**: add a line for that shoot alone to the manifest, with mode `6` (the whole folder), and run it once. If your line says `Mirror=selection`, say so in the new line too and leave it there: without it the copies leave again. Step 3 also works without step 2, at any time: it copies the shoot again from the source.

With `--move-orphans` the copies are in `_photo_backup\orphans\`; nothing deletes them.

## v0.14.2

2026-12-28. A shoot that is exported from or renamed keeps its copies in a mirror. The release after [v0.14.1](#v0141): a backup made with it is used as it is.

- **A first export no longer takes the rest of the shoot out of a mirror** (`Mirror=selection`), nor does an export folder that is deleted, emptied or renamed. What stays is named with its size; `--follow <shoot>` lets it go. [What stays](mirror.md#what-stays-although-its-line-no-longer-selects-it)
- **Photos and shoots with new names are not "gone"**, in any mirror line and with `--move-orphans`: also numbered anew, also `.jpeg` to `.jpg`.
- **A manifest folder that is gone no longer stops the run** when its disk is there: the other lines go on, its backup is not touched, exit 1. [How](per_folder_modes.md#lines-inside-other-lines)
- **What stays out is named**: a folder beside the listed ones that no line covers, the videos of a shoot with exports, chosen photos without their original.

[Everything in detail](version_history.md#v0142)

### If you use the mirror (v0.14.2)

v0.14.0 and v0.14.1 could move copies of a shoot you had exported from or renamed to the trash. They are there for 30 days: [how to get them back](mirror.md#lost-a-file-getting-it-back). Plain backups without `--move-orphans` took nothing out.

## v0.14.1

2026-12-23. What the backup says is what it did, and a photo that changed is asked about, not passed over. The release after [v0.14.0](#v0140): a backup made with it is used as it is. Needs jxl-photo 2.31.2 for TIFF and JPEG kept as JXL (unchanged).

- **A photo that changed on the source is asked about.** The menu shows how many changed and asks whether to replace them (`always` and `never` are remembered); the old copies go to `versions\`. Before, they were counted under `replace` and not copied, and the run ended with "done". [How](menu.md#when-photos-changed)
- **A run without a person copies the new photos, leaves the changed ones, names them and exits 1**, until you answer `always` or `never` once.
- **An edit that keeps size and date is seen** (`exiftool -P`), on NTFS disks. The menu asks about it separately: other bytes under the same date can be damage too. [How, and what is still not seen](verifying.md#an-edit-that-keeps-size-and-date)
- **A photo that is now EMPTY, or less than half of what the backup holds, is never replaced by a stored answer**, and far too many changed photos at once (a cloned disk, a program that encrypted them) wait for you to type their number.
- **A new date alone is no change**: the photo is read, and with the same bytes nothing is copied.
- **A copy that is damaged in the backup is copied again by itself**, the damaged file kept in `versions\`. [How](reruns_and_moves.md#re-runs-changed-files-and-the-versions-folder)
- **The restore names every file of the backup that has no record**, such as those of a run stopped by a power cut. Ctrl+C leaves none any more. [How](restoring.md#files-without-a-record)
- **More kinds of originals** (`.rwl .rwz .fff .mos .gpr .arq .mef .cap .eip`, `.psb .webp .avif .bmp`), and a JXL takes its TIFF's place only when it stands for the whole photo. [How](how_it_selects.md#export-formats)
- **A file that never converts no longer ends every run with 1**; one that failed because the work disk was short of room is tried again every time.
- **A library that moved to another drive letter** is verified there, instead of `SOURCE_MISSING` for every photo. [How](verifying.md#the-library-under-another-letter)
- `mobile_backup.py` 0.1.5: a new copy never takes the name of a file that appeared there.

[Everything in detail](version_history.md#v0141)

### The first run after the update

- **It can show a big number of changed photos**: all that waited in silence until now. Do a dry-run first. A nightly task that never got an answer ends with `0x1` until you give one.
- **Edits made with `exiftool -P` before the update are not found by themselves**: one `--verify full` names them (`DEST_DIFFERS`); give those photos a new date and back up again. [How](verifying.md#an-edit-that-keeps-size-and-date)
- The backup may grow: more TIFFs and more originals come along (the dry-run says how many).
- If you keep `.fff` scans with their TIFFs, look at the dry-run: `.fff` is a RAW now, and with `Originals=raw` the TIFF beside it stays out.
- A plan saved by v0.14.0 for `--resume` is refused: run the backup in full.

## v0.14.0

2026-12-22. The stable release after [v0.13.2](#v0132): the mirror, TIFF and JPEG kept as JPEG XL in the backup, and a long backup that can pause. Needs jxl-photo 2.31.2 for TIFF and JPEG kept as JXL. Everything of v0.13.2 holds, and a backup made with it is used as it is.

- **The mirror** (`mirror_backup.py`): the backup follows a manifest — what changed is replaced, what is gone leaves the backup through a 30-day trash. It removes only what it wrote itself, with proof. [mirror.md](mirror.md)
- **TIFF and JPEG as JPEG XL in the backup**: a manifest line's `Tiff` and `Jpeg` columns keep them as JXL through jxl-photo. A JXL counts only with proof that it came from those very bytes: a JPEG comes back byte for byte, every TIFF page is checked. A TIFF whose JXL would leave part of it out (Photoshop layers, pages) stays a TIFF. The restore gives every file back under its own name. [tiff_to_jxl.md](tiff_to_jxl.md)
- **Pause and resume** (`--resume`): Ctrl+C stops in seconds; the same command with `--resume` goes on without reading the sources again. After a power cut or a closed window, the next run puts the backup and its catalog in order. [How](reruns_and_moves.md#pause-and-resume-a-long-run)
- **The backup follows the manifest**: a line set back to `copy` gets its plain copies back; what is set aside is kept as long as you say (`VERSIONS_KEEP_DAYS`, `ORIGINALS_KEEP_DAYS`), and when space is short you choose what to delete.
- **The export selection reads what jxl-photo says** (`jxl>tif>jpg`): a JXL it marks as not the whole photo never takes the place of what it was made from. Every TIFF of such a photo comes along, or its JPEG and PNG when it has no TIFF (a phone photo whose JXL has no HDR gain map or Motion Photo). [How](how_it_selects.md#export-formats)
- **The Capture One restore checks where it writes**: a program of the Microsoft Store has a private copy of `%LOCALAPPDATA%` that Capture One never sees; the restore refuses to run there and says what to do. [How](captureone.md#what-a-restore-brings-back)
- **Easier to follow**: the summary in tables, a time on every log line, both paces with their ETA.

### Backups made with a test version

A backup made with v0.14.0-rc9 or rc10 keeps a layered TIFF as a flattened JXL until one run with `--reconvert-older` (menu: `[4] Settings`), which makes it a TIFF again.

### Upgrading

Update the scripts (or the Windows program) and point `[4] Settings` at jxl-photo 2.31.2. A backup made with v0.13.2 is used as it is.

## v0.14.0-rc14 (test version)

2026-12-22. After a stop, the backup and the restore say what is really there. Needs jxl-photo 2.31.2-dev5 (unchanged). Everything of rc13 and below holds.

- **A photo that is in the backup twice, as itself and as JXL, comes back right**: the restore gives the exact copy, or the version recorded last when the two are different, and names the other one (`NOT_NEEDED`, `OTHER_VERSION`). Before, the older JXL could be the one that came back. [How](restoring.md#one-file-in-the-backup-twice)
- **A JXL that is missing or damaged in the backup is made again by the next run**, without `--update-changed`, also when the run before was stopped in the middle of replacing it. Before, the run said "already the same" or waited. [How](tiff_to_jxl.md#a-jxl-missing-or-damaged-in-the-backup)
- **`--no-convert` records every copy**: after a hard stop, the next run writes the rows the stop lost, so a restore and `--verify` know every file.

## v0.14.0-rc13 (test version)

2026-12-19. Ready for the release: the last fixes before v0.14.0. Needs jxl-photo 2.31.2-dev5. Everything of rc12 and below holds.

- **Every TIFF of a photo whose JXL leaves something out comes along** (`jxl>tif>jpg`): also a newer version beside an older original jxl-photo copied next to the JXL. Before, only the TIFF beside the JXL came, unless an sRGB or mobile copy was there too. [How](how_it_selects.md#export-formats)
- **A file jxl-photo leaves out on purpose is not a failure**: jxl-photo 2.31.2-dev5 says when the file it was given is an original it copied beside a JXL (`--on-imperfect complete`); the backup copies it as it is, exit 0 (`LEFT OUT BY JXL-PHOTO` in the log), and does not ask again while the file, jxl-photo and the profile stay the same. Before: `CONVERT FAILED`, exit 1. [JP-26](jxlphoto_contract.md#jp-26--a-file-left-out-on-purpose-says-so)
- **A hard stop in the middle of a TIFF**: its copy is in the catalog before its old JXL starts to leave, so a restore made right after gives the TIFF back. [How](reruns_and_moves.md#pause-and-resume-a-long-run)
- **A TIFF kept as TIFF gets its row back after a hard stop** (so does a file left out by jxl-photo): stopped right after the copy took its name in the backup and before its row was written, it stayed a copy the next runs did not record (`--verify full` said `NOT_BACKED_UP`, a restore did not give it back); now the next run records it. The copies `--no-convert` makes: since rc14.
- **jxl-photo 2.31.2-dev5 is the minimum** (the release v0.14.0 needs 2.31.2); the contract has 26 items.

## v0.14.0-rc12 (test version)

2026-12-18. Small fixes after the check of rc11. Needs jxl-photo 2.31.2-dev2 (unchanged). Everything of rc11 and below holds.

- **A note of jxl-photo is no longer dropped**: when jxl-photo's answer names something that has no mark in the JXL (a metadata finding of its last check), the JXL is kept as in rc11, and now the log says `NOT PERFECT (report only)` for that file and the summary counts them (`JXL kept with a note of jxl-photo: N`). [How](tiff_to_jxl.md#a-tiff-whose-jxl-would-leave-part-of-it-out)
- **A hard stop right after a TIFF is finished leaves nothing for the restore to miss**: the catalog is written at once after a TIFF that set something aside (its old JXL, or the TIFF copy its JXL replaced), and what finished waits at most `CONVERT_COMMIT_S` for its rows, also while a big TIFF is still being converted. Before, a kill at that moment made the restore say `MISSING_IN_BACKUP` until the next backup run.
- **Smaller fixes**: `KEPT AS TIFF UNFINISHED` no longer says that a TIFF copy stays when the stopped run had not made it yet; the `_jxlphoto-error.jxl` of a scan with no original beside it is set aside when the TIFF of its name is copied (it was copied too); the rc11 note below says which backups `--reconvert-older` makes again.

## v0.14.0-rc11 (test version)

2026-12-18. A layered TIFF stays a TIFF in the backup, and a JXL that is not the whole photo no longer takes its TIFF's place in the export selection. Needs jxl-photo 2.31.2-dev2 (the release v0.14.0 will need 2.31.2). Everything of rc10 and below holds.

- **A TIFF whose JXL would leave part of it out is kept as the TIFF** ([JP-25](jxlphoto_contract.md#jp-25--a-jxl-says-what-it-leaves-out)): jxl-photo 2.31.2 says in the JXL what it could not hold (Photoshop layers, SubIFD images, pages; or a private tag of 64 MB and more). The backup then keeps the TIFF as it is and no JXL of it, exit 0, `KEPT AS TIFF` in the log and a line in the summary; it is not converted again until the file, jxl-photo or the profile changes. Before, it kept the flattened JXL alone and the restore gave back a TIFF without its layers. **A backup made with rc9 or rc10 keeps its layered TIFFs as that flattened JXL** until one run with `--reconvert-older` (menu: `[4] Settings`) makes them again: the layered ones then become TIFF. That run makes again only a JXL of a jxl-photo older than its own: a backup whose JXL were made by jxl-photo 2.31.2-dev2 itself stays as it is with 2.31.2-dev2, and is made again by the first `--reconvert-older` with 2.31.2. [How](tiff_to_jxl.md#a-tiff-whose-jxl-would-leave-part-of-it-out)
- **The export selection reads what jxl-photo says** (`jxl>tif>jpg`): a `_jxlphoto-error.jxl` (a JXL jxl-photo set aside) is never the photo's JXL: the TIFF is copied instead and it is counted (when the photo has nothing else, it is copied, and the RAW with it). A master that leaves part of its TIFF out (any `jxlphoto-leftout:` mark) brings that TIFF along. [How](how_it_selects.md#export-formats)
- **jxl-photo 2.31.2-dev2 is the minimum**: `2.31.2-dev1` and older are refused (exit 2). Development versions are in order by their number now (`dev` < `alpha` < `beta` < `rc`); before, every `devN` counted the same. The restore's minimum stays 2.30.0. The contract has a new item, JP-25: jxl-photo 2.31.2-dev2 holds 25 of 25.

## v0.14.0-rc10 (test version)

2026-11-27. A long backup can be paused and continued without reading the sources again. Needs jxl-photo 2.31.0 (unchanged). Everything of rc9 and below holds.

- **Pause and resume** (`--resume`): Ctrl+C stops a long run as before; the same command with `--resume` goes on with the plan that run saved in the backup, without listing the sources again (7 min 40 s saved on a 426,000-file manifest). It finishes only the copies and conversions the plan left, each file checked against its source and the backup first; no orphans, moves or deletions, and a plan that does not match is refused (exit 2, nothing changed). Menu: `[7] Manifest` → `[4] Continue the last backup`. [How](reruns_and_moves.md#pause-and-resume-a-long-run)
- **A hard stop redoes almost nothing**: during the conversions the catalog is written every `CONVERT_COMMIT_S` seconds (2) instead of every 50 files; a run killed with `taskkill /F` had to make 45 TIFF again.

## v0.14.0-rc9 (test version)

2026-11-27. The backup goes to the state the manifest asks for, keeps what it sets aside for as long as you say, and uses the TIFF originals it keeps. Needs jxl-photo 2.31.0 (unchanged). Everything of rc8 and below holds.

- **The manifest is the state** (converge): a TIFF or JPEG whose line goes back to `copy` gets its plain copy, and only then, with proof that it holds the same bytes, its JXL leaves (`UNDONE`; no proof: it stays). `--reconvert-older` makes again, once, the TIFF JXL of an older jxl-photo (menu: `[4] Settings`). `--adopt-by-hash` (`ADOPT_BY_HASH`) takes over a backup another program made, file by file, only when both files' bytes are the same. [How](tiff_to_jxl.md#a-new-jxl-photo)
- **What the backup sets aside, and for how long** (keep-days): old versions, TIFF originals a JXL replaced (`originals\`, listed in the catalog) and the mirror's removed files, each with its own days for the backup and the mirror (`VERSIONS_KEEP_DAYS`, `ORIGINALS_KEEP_DAYS`, `MIRROR_*_KEEP_DAYS`: a number, `0` = at once after you type the number of files, `never`). A space block in every run, `--space-report` (menu: `[9] Backup space`), and when space is short you choose what to delete and type the number of files. [How](reruns_and_moves.md#what-the-backup-sets-aside-and-for-how-long)
- **A TIFF original kept in the backup is used**: the restore gives it back as it is instead of decoding its JXL (`RESTORED_ORIGINAL`, no jxl-photo needed), and when the manifest goes back to `Tiff` = copy the backup renames it back to its place instead of copying the TIFF again (`PUT BACK`) — each only with proof that it is the very file the JXL was made from. The mirror still copies. [How](tiff_to_jxl.md#going-back-from-jxl-to-tiff-the-kept-original-is-renamed-back-v0140-rc9)
- **Every log line has its time** (the first one its date too): a long run's log says where the time went. The console is unchanged.
- **Smaller fixes**: a multipage TIFF is lossless only when every page is (before, its first page decided, and `--convert-back lossless` could decode a lossy page as lossless); a rename refused as "another device" (a cloned disk with the same serial number) sends the JXL the copy way instead of copying every TIFF as it is; the failures recorded for a file whose source is gone are forgotten; the mirror's log says "copied as it is" when no JXL took an old copy's place; Ctrl+C while a kept file is deleted no longer leaves its row behind.
- **Python older than 3.12 stops at once with a message (exit 2)**; tested on 3.12, 3.13, 3.14 and 3.15.

## v0.14.0-rc8 (test version)

2026-11-23. jxl-photo 2.31.0, the release. Everything of rc7 and below holds.

- **jxl-photo 2.31.0 is the new minimum** for a backup (point `[4] Settings` at it): its test versions are refused now. They kept the contract, but 2.31.0-rc5 wrote the wrong orientation into the JXL of every page after the first of a multipage TIFF (jxl-photo #713; the TIFF a restore makes is right, jxl-photo's known_issues.md lists the files), and up to rc7 a restore whose ICC profile could not be read gave a TIFF without it and said OK (now an ERROR, the JXL kept). The restore's minimum stays 2.30.0.
- **A new contract item, JP-24**: since 2.31.0-rc4 jxl-photo refuses a temp folder of 261 characters or more itself (exit 2), a second guard behind photo-backup's own (under 240). [JP-24](jxlphoto_contract.md#jp-24--a-temp-folder-of-261-characters-or-more-is-refused)
- **The contract test leaves this computer's ICC cache alone**: every jxl-photo it runs gets a throwaway `APPDATA` (jxl-photo keeps its ICC test results in `%APPDATA%\jxl-photo\icc-cache`). jxl-photo 2.31.0: 24 of 24 items.

## v0.14.0-rc7 (test version)

2026-11-22. jxl-photo's `--serve` mode: one jxl-photo process per worker converts file after file, instead of one process per file. Needs jxl-photo 2.31.0-rc3 (unchanged). Everything of rc6 and below holds.

- **Serve mode** ([JP-23](jxlphoto_contract.md#jp-23--serve-mode-one-process-file-after-file)): Python, its imports and ExifTool start once per worker, not once per photo. Measured with the CPU as the limit (16 cores, NVMe): JPEGs about 9 % faster, TIFFs 9 %, a restore of many TIFFs 34 %; nothing changes when a hard disk is the limit. A failed file ends its process (the next starts a new one) and keeps its part of the log; a process that cannot serve is `JXL-PHOTO SERVE NOT USED` and the run goes on with one jxl-photo per file. `JXLPHOTO_SERVE = False` gives the old way. The restore does the same for its TIFFs. [How](tiff_to_jxl.md#how-the-conversions-run-serve-mode)
- **Test versions are compared by kind**: `2.31.0_beta4` is older than `2.31.0-rc1` (alpha < beta < rc, then their number); before, any suffix's number counted.
- **A JPEG restored by djxl makes no work folder**: four folder operations less per JPEG on the target's disk.
- The contract has a new item, JP-23 (the serve mode), and its test: jxl-photo 2.31.0-rc3 23 of 23, rc1 and rc2 20 of 23 (the minimum does not move).
- **From the review before release**, each with a test that fails without it: a serve process whose output ends is never waited for without an end; a Ctrl+C while a process starts is not taken for a jxl-photo that cannot serve; a process that ended leaves nothing behind until the run's end (a long run starts one every 2000 files and one after each failed file); once serve is given up no process waits idle; the restore of a JPEG removes only the file it made.

## v0.14.0-rc6 (test version)

2026-11-22. jxl-photo 2.31.0-rc3, a backup that stops failing on the same files
every night, and a failed conversion that says why. Needs jxl-photo 2.31.0-rc3.
Everything of rc5 to rc1 below holds.

- **jxl-photo 2.31.0-rc3, and the `%`**: it is the new minimum (test versions of one number are now compared by their own number, so 2.31.0-rc1 and -rc2 are refused: point `[4] Settings` at a 2.31.0-rc3). An ExifTool step that cannot open its file is an error there: before, a TIFF's JXL could, rarely, lose its EXIF or its XMP and still be OK (jxl-photo's known issue #686). It refuses a temp folder with a `%` (ExifTool reads a `%` in a file name as a format code), so a work folder with a `%` is refused before anything is read (exit 2, [JP-22](jxlphoto_contract.md#jp-22--the-temp-folder-never-has-a-)), and a restore into a folder with a `%` gives jxl-photo a temp folder of its own in the system's temp folder.
- **A file that never converts is not tried on every run**: a JPEG cjxl cannot read (19 old ones in a real archive made every run end with exit 1) or a `._` file of macOS fails the first runs as before (`CONVERT FAILED`, copied as it is), then, after `CONVERT_GIVE_UP_AFTER` runs in a row (default 2), stays the copy as it is: `NOT CONVERTED AGAIN` in the log, a row `JPEG: not converted again` in the summary, exit 0. A changed file, another jxl-photo, other settings or `--retry-conversions` try again ([tiff_to_jxl.md](tiff_to_jxl.md#a-file-jxl-photo-cannot-convert)).
- **A failed conversion says cjxl's reason**: `CONVERT FAILED` now holds the lines under jxl-photo's ERROR line (`Error while decoding the JPEG image ...`, `Try using --allow_jpeg_reconstruction 0`), not only the end of cjxl's banner.
- **Both paces, each with its ETA**: `whole run 13 MB/s (ETA 5h05m), last 10 min 11 MB/s (ETA 4h50m)` in the copy, the conversion, the full verify and the restore; when they disagree, the pace is changing (`PROGRESS_RECENT_S` is 10 minutes).
- **A log in a file keeps the names**: output into a file or a pipe is UTF-8, so `～` and Japanese folder names are no longer `?` in a scheduled run's log.
- **No empty `pbconv` left** in the work folder after a run.
- **A restored TIFF has its master's EXIF exactly** (jxl-photo 2.31.0-rc3 copies the EXIF by value: an f/2.83 stays f/2.83).
- **The log says where the conversion time went**: one `TIMING conversions:` line at the end — the writer (waiting, putting each JXL in place, old copies aside) and the workers' sums (reading the sources, jxl-photo, the proof). The next long run on a hard disk says which disk holds it back.
- **From an independent review before release** (each with a test that fails without it):
  - a restore into a deep folder no longer waits 30 minutes per TIFF: Windows hangs a program whose temp folder has 260 characters when it starts another one, so jxl-photo's temp folder is kept under 240 (beside a deep target it goes to the system's temp folder; a work folder that deep is refused, exit 2);
  - two runs with a broken tool (cjxl gone from PATH, the work disk full) no longer give up every file: a failure counts only in a run that converted another file of its kind, and never one that says nothing of the file (unreadable, changed meanwhile, the converter not started);
  - a copy as it is keeps its name until the new copy as it is is on the disk (before, it left first, and a copy that then failed left nothing under that name);
  - a source edited after its copy as it is was made is a changed file: only `--update-changed` (or the mirror) replaces it, and the summary counts it there;
  - a page of a multipage TIFF never takes the name of another TIFF of the folder (`x_page1.tif.jxl`); that TIFF is copied as it is (exit 1) instead of the two pushing each other into `versions\` on every run;
  - the menu can ask the next backup to try the failed conversions again (`[4] Settings`);
  - a restore of many files kept as JXL no longer spends minutes of CPU looking at every waiting file for each new one.

## v0.14.0-rc5 (test version)

2026-11-20. A summary you read at a glance, the conversions where you want
them, and the conversion off for a trip. Needs jxl-photo 2.31.0-rc1, as rc4. Everything of rc4, rc3, rc2 and rc1
below holds.

- **The summary in tables**: "This run", "In the backup, not on the source (orphans)" and "Not copied" are tables of files and sizes, one fact per line (the categories to copy each on a row with a plain name; the orphans by reason); counts with thousands separators and sizes in TB from 1,000 GB on, everywhere; up to three sources by name, else how many and the first and last; the CSVs and the log named once, at the end, with what each holds and their folder; `Space` stays the last line, right above the question.
- **Ctrl+C stops in seconds, and says so**: at once `Ctrl+C: stopping at a safe point...`; the conversions running are ended (with the cjxl and exiftool jxl-photo started) instead of waited for, a group's names and catalog rows go together, the catalog is written, and only then `Stopped (Ctrl+C) ... the disk can be removed`. A longer stop says `still stopping: ...` every few seconds; a second Ctrl+C stops waiting (the next run cleans up). The restore does the same. Every line now reaches a pipe or a file as it is printed (a scheduled run's log no longer lags minutes behind).
- **The conversions where you want them**: `--work-dir` says where this run converts (default `JXL_WORK_DIR`: the system's temp folder), checked as that setting is, and the menu remembers one per computer (`[4] Settings` → "Set where the conversions run") — a work folder on another disk spares the system's SSD. jxl-photo's own temp files now go into each conversion's folder too (before, into the system's temp folder whatever `JXL_WORK_DIR` said) and leave with it; the restore's, into its own folder next to the target.
- **The conversion off, for a trip with a slow computer**: `--no-convert` (or `[4] Settings` → "Turn the conversion off on this computer", which the menu's first screen then shows) keeps the manifest as it is and converts nothing: the JXL already in the backup stay, a new or changed TIFF or JPEG is copied as it is (not a failure; an outdated JXL to `versions\` after the copy), no jxl-photo needed. Back home, a run with the conversion on makes them JXL.

## v0.14.0-rc4 (test version)

2026-11-20. Faster, every TIFF page checked, and the conversions out of the
backup. Needs jxl-photo 2.31.0-rc1. Everything of rc3, rc2 and rc1 below holds.

- **Every page of a TIFF is checked**: jxl-photo 2.31.0-rc1 decodes each page it converts and compares it with the TIFF's before the page counts — the same pixels for a lossless page, the same image for a lossy one ([JP-20](jxlphoto_contract.md#jp-20--every-page-is-checked-before-it-takes-its-name)). Up to jxl-photo 2.30.x photo-backup asked for that check and nothing was checked. It is now the minimum (`JXLPHOTO_MIN_VERSION`), and a `Tiff` profile needs libjxl's `djxl` on PATH (refused before reading without it, exit 2).
- **Twice as fast, and the restore nine times**: 146 JPEG and 10 TIFF were kept as JXL in 32 s (rc3: 71 s) and came back in 13 s (rc3: 116 s). JPEGs and TIFFs convert in two pools at once; a JPEG is proven and restored by libjxl's djxl straight from memory (`DJXL`, [JP-18](jxlphoto_contract.md#jp-18--djxl-gives-the-jpeg-back-from-its-jxl)); jxl-photo starts from its kept bytecode in 0.08 s instead of 0.3–0.5 s ([JP-19](jxlphoto_contract.md#jp-19--each-command-is-a-script-beside-jxl_photopy)); a JPEG is transcoded at effort 5 (`JPEG_JXL_EFFORT`: as small as 7, 30% faster).
- **The conversions run outside the backup**: in the system's temp folder (`JXL_WORK_DIR`; never in a source or the backup), and one writer copies each finished JXL into the backup, read back and checked before it takes its name — a slow or SMR disk gets one file at a time instead of dozens. The temp folder holds a few GB at most, however slow the disk.
- **One conversion per physical core** (`JXL_WORKERS = 0`): as fast as one per logical CPU on a 16-core CPU, with a third of the CPU left free.
- **A failed conversion says why**: `CONVERT FAILED` shows jxl-photo's own error line (a page that failed its check: `(JP-20)`) and keeps jxl-photo's log of that conversion in `Logs\jxl-photo\`; a conversion that worked keeps none (one per photo was 140,000 files in a backup of a whole archive).
- **jxl-photo's own defaults**: a backup and a restore turn jxl-photo's settings overlay off (the one made for its presets: another temp disk, its tags), [JP-21](jxlphoto_contract.md#jp-21--an-empty-jxlphoto_settings-turns-the-settings-overlay-off).
- **An older backup still comes back**: the restore runs any jxl-photo from 2.30.0 on (`JXLPHOTO_RESTORE_MIN_VERSION`), so the copy an older backup keeps still restores it.
- **The menu remembers jxl-photo**: `[4] Settings` → "Set where jxl-photo is" (checked first, kept in the menu's own file) and every backup, mirror and restore it runs gets it — no path of yours inside the scripts.
- **Easier to follow**: every yes/no question says what Enter does (`[y/N, Enter = no]`); a dry-run says which manifest line it reads and, every few seconds, how many folders and files it has read (on a console); the copy's and the full verify's progress line shows the speed of the last 2 minutes beside the average, its ETA follows the recent one (`PROGRESS_RECENT_S`), and it says when a batch of small files is being written instead of repeating itself.
- **Scheduled runs**: the Task Scheduler line is now `cmd /c` ([menu.md](menu.md#unattended-runs-task-scheduler)): with `cmd /k` the window stayed open, the task stayed "Running" and the next night's backup did not run. In the Windows program the hints say `photo-backup.exe ...`.
- The contract with jxl-photo has 21 items; settings: `JXL_WORK_DIR`, `JXL_TIFF_WORKERS`, `DJXL` and `JXLPHOTO_RESTORE_MIN_VERSION` are new, `JXL_WORK_FOLDER` is now photo-backup's folder inside `JXL_WORK_DIR` (`pbconv`).

## v0.14.0-rc3 (test version)

2026-11-19. JPEG kept as JXL, the restore's choice of formats, and the contract
with jxl-photo. Everything of rc2 and rc1 below holds.

- **JPEG kept as JXL, byte for byte**: a manifest line's new `Jpeg` column (or `--jpeg jxl`) keeps every JPEG of the line as JXL — exports too — by jxl-photo's lossless transcode. The JXL counts only after jxl-photo rebuilt the JPEG from it and the rebuilt file had the original's SHA-256; anything else (a CMYK JPEG) is copied as it is. Measured: 146 real JPEGs took 81% of their size ([tiff_to_jxl.md](tiff_to_jxl.md)).
- **The restore chooses the formats**: `--convert-back all` (default: TIFF and JPEG back; a JPEG byte for byte), `lossless` (every JPEG and the lossless TIFFs back; a lossy TIFF stays JXL) or `none` (every one as JXL; `--keep-jxl` still works). The menu asks when the backup holds such files. New outcome `RESTORED_AS_JXL`.
- **The contract with jxl-photo (仕様書)**: [jxlphoto_contract.md](jxlphoto_contract.md) says, item by item (JP-1 to JP-17), what jxl-photo must keep doing for photo-backup, where each item lives in both programs and what breaks; `tests/test_jxlphoto_contract.py` checks a real jxl-photo against it. photo-backup refuses a jxl-photo older than 2.30.0 (`JXLPHOTO_MIN_VERSION`), measured by running that test on jxl-photo's own versions; every failure message names its item (`CONVERT FAILED ...: ... (JP-5)`).
- The catalog's table of files kept as JXL knows their kind and whether they are lossless (schema 3; a catalog of rc2 is upgraded when written). `TIFF_JXL_WORKERS`, `TIFF_JXL_TIMEOUT_MIN` and `TIFF_JXL_FOLDER` are now `JXL_WORKERS`, `JXL_TIMEOUT_MIN` and `JXL_WORK_FOLDER` (they serve JPEG too).
- The README says how photo-backup and jxl-photo make a backup smaller, in four steps.

## v0.14.0-rc2 (test version)

2026-11-19. TIFF kept as JXL in the backup, and the fixes of an independent
review of rc1. Everything of rc1 below holds.

- **TIFF on the computer, JPEG XL in the backup**: a manifest line's new `Tiff` column (or `--tiff`) names a profile of `TIFF_JXL_PROFILES`, and jxl-photo converts that line's TIFFs — a developed TIFF beside its RAW, a film scan; never an export. Each JXL is kept only with proof that it came from those very bytes; anything else copies the TIFF as it is. Measured: a 218 MB NX Studio TIFF took 34 MB at distance 0.05; film scans, lossless, 59 to 71% and the same pixels back ([tiff_to_jxl.md](tiff_to_jxl.md)).
- **The restore gives the TIFF back** under its own name, with its pages and its date (`RESTORED_FROM_JXL`); `--keep-jxl` gives the JXL as it is. A verify checks each JXL against the TIFF it came from (`DEST_NOT_FROM_SOURCE`).
- **A TIFF copy already in the backup becomes JXL**: the JXL first, then the TIFF copy leaves (to `versions\`; in the mirror, to its trash) — also one FreeFileSync made, which lets the mirror take over a FreeFileSync backup.
- **The programs that restore a backup are kept in it**: `_photo_backup\tools\` holds photo-backup and jxl-photo of each version that wrote there, plus what `KEEP_TOOLS_EXTRA` names, and `HOW TO RESTORE.txt`.
- **Fixes from the rc1 review**: a junction inside the backup that leads into a source could let the mirror move or delete source files — now every run refuses a link inside the backup (exit 2); the mirror's limit counts replaced files too (a program that rewrites every file in place); a junction whose target is not connected is "cannot be read", never "gone"; a junction is never removed as an empty folder; the menu runs the mirror once and the mirror asks with the real numbers (rc1 confirmed a dry-run, then ran with `--yes`); Ctrl+C while removing keeps the box and the list; a run with nothing to copy needs no space; the trash goes on the day it shows; the smallest "make room" option comes first; an old copy that cannot be read is never replaced; a superscript digit no longer stops the space question with a traceback.
- A photo kept only as JXL is a photo (`.jxl` in `ANCHOR_EXTENSIONS`): `Originals=raw` keeps it when it has no RAW.

## v0.14.0-rc1 (test version)

2026-11-19. The mirror, for testing before v0.14.0.

- **`mirror_backup.py`, the mirror**: the backup follows a manifest — what changed is replaced, what is gone leaves the backup, first into a trash for `MIRROR_KEEP_DAYS` (30) days. It removes only what it wrote itself, with proof, and a person types the number of files for anything unusual ([mirror.md](mirror.md)).
- **A screen made to be read in a hurry**: the verdict first ("N files will be removed: to the trash until ..."), the mirror's box last, right above the question, and where to copy a file back from. `[8] Mirror` in the menu, with "What is in the trash".
- **The version on the screen and in the backup**: each program shows its name and version (the summary's first line, the mirror's boxes, the console's title), and the catalog records which version created it and which one last changed it.
- The manifest has an optional `Mirror` column (`disk` / `selection`); `manifest_backup.py` reads it and ignores it.
- The README shows a photo developed in another program first — a TIFF from NX Studio, a denoised DNG from DxO — and how the final photo, the intermediate and the RAW all come along (nothing changed in the selection: checked on a real session, and now a test).

## v0.13.2

2026-11-12. Fixes from a third bug sweep: most of them close edge cases where
an unusual input could get around a written safety rule. Nothing to do when
upgrading.

- A Capture One cache folder that is a junction to another disk now has its own words on the cache line of the summary, so "links/junctions not followed" names only what is really not in the backup.
- `--verify quick` takes the planned originals from the plan's own listing instead of asking the disk once more per file (`VERIFY_QUICK_USES_PLAN`).
- A destination reached through a junction or a `subst` letter can no longer land inside a source, nor a restore target inside the backup.
- `restore_backup.py --to ""` and `--only ""` are refused (they restored into the current folder / selected everything); a `--space-margin-gb` of `nan`, `inf` or below 0 is refused; a file named `NUL` is an error of the plan instead of a traceback.
- Nothing in the versions or orphans folder is ever replaced (a taken name gets ` (2)`), the backup ID file is never rewritten, and a catalog row that leads outside the backup stops every run as a damaged catalog does.
- `captureone_backup.py --revert-last` trusts a journal line only where Capture One keeps that part, and refuses an empty `old_` folder instead of undoing the force before it.
- `mobile_backup.py` 0.1.4: one run at a time; a run that would empty the mirror changes nothing without `--allow-mass-delete`; junctions are not followed.

833 tests, plus real checks on the archive (a dry-run of all of `G:` and a
scratch copy on `E:`, hostile paths). [Technical notes](version_history.md#v0132).

## v0.13.1

2026-11-11. Fixes and speed from a second bug sweep, most of them for a long `--verify full`. A file that cannot be read — the backup copy or the original — no longer ends the verify with a traceback: it is `DEST_UNREADABLE` or `SOURCE_UNREADABLE` and the run goes on. What a verify has checked is written to the catalog every 30 s and survives a Ctrl+C, which still prints the summary and writes `_verify.csv`. The backup copy and its original are read at the same time when they are on two drives, and a small file is read with a block of its own size (5 000 small files: copy 26 s → 10.5 s, verify full 20 s → 2.1 s). A damaged catalog stops every run with a message instead of an `OK`; a file dated before 1970 or after the year 3000 no longer stops the backup; a backup copied with its own root as `--base` is refused; the menu's dry-run carries "replace what changed", and `[5] Restore` no longer restores a whole year for its loose files. `_plan.csv` of a run that copies and `_verify.csv` list what changed or is wrong, not every file (settings bring the full lists back). `captureone_backup.py`: junctions are reported, the double-click restore is written from everything the backup holds, a read-only file no longer breaks the undo. `mobile_backup.py` 0.1.3: a photo exported again during a run no longer leaves its album skipped. [Technical notes](version_history.md#v0131).

## v0.13.0

2026-11-11. A session leaves out only the subfolders its mode names. The modes table has a new column, `LeaveOut` (`_OUTTAKES*` in the shipped modes); any other subfolder of a session — scans, a "Selected" folder, the photos of another event put beside the export — is judged alone: a session if it holds an export, a folder without an export if not, copied whole in a `+` mode and listed in `_unexported.csv` in the others. **Copies more on purpose** in the `+` modes; no mode copies less. A modes table of your own without the column keeps the v0.12.1 behaviour, and so does `selective_backup.py` on its own. [Technical notes](version_history.md#v0130).

## v0.12.1 and v0.12.0

**v0.12.1** fixed a first bug sweep (nothing left out without a count, a bigger mode never copies less, a source that cannot be read is not a source that is gone), and **v0.12.0** made sure a file never counts as saved when the right content cannot be restored. [Technical notes](version_history.md#v0121).

## At a glance

| Version | Date | What it added |
|---------|------|---------------|
| **v0.14.0** | 2026-12-22 | The mirror; TIFF and JPEG kept as JPEG XL in the backup, with proof; pause and resume; the backup follows the manifest; the export selection reads what jxl-photo says |
| v0.13.2 | 2026-11-12 | Third bug sweep: junctions and `subst` letters can no longer lead a backup into a source or a restore into the backup; a `--revert-last` that trusts only Capture One's places; nothing in versions or orphans replaced; a quicker `--verify quick`; `mobile_backup.py` 0.1.4 (one run at a time, no mass delete) |
| v0.13.1 | 2026-11-11 | Second bug sweep: a verify that survives unreadable files and Ctrl+C and reads both disks at once; small files read faster; a damaged catalog and odd file dates handled; shorter CSVs |
| v0.13.0 | 2026-11-11 | A session leaves out only the subfolders its mode names (`LeaveOut`, `_OUTTAKES*`); any other one is judged alone, copied whole in a `+` mode |
| v0.12.1 | 2026-11-11 | Bug sweep: nothing left out without a count, a bigger mode never copies less, an unreadable source is not a source that is gone, the rolling verify keeps turning; `Originals=raw` keeps TIFF/PNG/HEIC/PSD-only photos; `[7] Manifest` does what `[1]` does |
| v0.12.0 | 2026-11-10 | A file never counts as saved when the right content cannot be restored: eight fixes; `manifest_backup.py --verify` |
| v0.11.0 | 2026-11-10 | A manifest line can leave a folder out or keep only one type of file in it |
| v0.10.0 | 2026-11-10 | Modes `1+` to `5+`: a folder not exported yet is copied whole |
| v0.9.0 | 2026-11-09 | Per-folder backup modes from a manifest, with `--analyze` to see the size of each mode first |
| v0.8.1 | 2026-11-09 | The versions folder no longer keeps an old copy identical to the new one |
| v0.8.0 | 2026-11-09 | Faster backups: read-ahead while the destination writes, small files flushed in batches |
| v0.7.0 | 2026-11-08 | Capture One alone to a folder you choose; force restore that keeps the old files, and undo |
| v0.6.0 | 2026-11-08 | Keeps Capture One's own profiles, styles and settings; double-click restore for a new computer |
| v0.5.0 | 2026-11-08 | Leaves out the sRGB/resized JXL copies jxl-photo made from a master that is backed up; `DSC_0001 (2)` treated as its own photo |
| v0.4.0 | 2026-11-08 | Renamed folders moved instead of copied again; orphans listed; a backup ID per disk; verify in slices; `restore_backup.py` |
| v0.3.0 | 2026-10-07 | The interactive menu (dry-run first, then the copy after a yes) and unattended presets |
| v0.2.0 | 2026-10-07 | First release: exported photos with their originals and edits, SHA-256 catalog, verify, space check |
