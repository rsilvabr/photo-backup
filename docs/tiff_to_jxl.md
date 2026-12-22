# TIFF and JPEG kept as JXL in the backup (v0.14.0-rc2, JPEG since rc3)

A developed TIFF beside its RAW (NX Studio, DxO, Photoshop) and a film scan are
the biggest files of an archive: about 218 MB for one 45 MP photo. JPEGs are
the most numerous: camera JPEGs, lab scans, exports. On the computer they stay
as they are — Capture One edits the TIFF, everything opens a JPEG. In the
backup they can be JPEG XL: [jxl-photo](https://github.com/rsilvabr/jxl-photo)
converts each one, photo-backup proves what came out, and the restore gives the
original format back, under the file's own name, with its pages and its date.

```
G:\2025\250301_Birds\                        H:\BACKUP\2025\250301_Birds\
  DSC_0101.NEF                         ->      DSC_0101.NEF
  DSC_0101.JPG            (9.4 MB)     ->      DSC_0101.JPG.jxl                 (7.6 MB, the same bytes back)
  DSC_0101_NXstudio.TIF   (218 MB)     ->      DSC_0101_NXstudio.TIF.jxl        (34 MB)
                                               DSC_0101_NXstudio_page1.TIF.jxl  (its thumbnail page)
  _EXPORT\DSC_0101_v1.jpg              ->      _EXPORT\DSC_0101_v1.jpg.jxl
G:\2020\200501_Film12\                       H:\BACKUP\2020\200501_Film12\
  scan_001.tif            (23.5 MB)    ->      scan_001.tif.jxl                 (14.3 MB, lossless)
```

Measured on real files of the archive (2026-11-19, jxl-photo 2.30.2, the
profile `jxl` below, 4 conversions at a time):

| File | How | Size in the backup | Back from the restore |
|---|---|---:|---|
| JPEG: camera, lab scans, exports (146 files, 1.38 GB) | lossless transcode | 80.8% | the same bytes (SHA-256), every one |
| TIFF from NX Studio, 16-bit, 45 MP (2 pages) | distance 0.05 | 15.5% | same pages and date; mean difference 0.07%, the largest single pixel 6.5% |
| TIFF film scan, 16-bit, 41 MP | distance 0 (lossless) | 71% | the same pixels |
| TIFF film scan, 8-bit (SilverFast) | distance 0 (lossless) | 59% | the same pixels |

Speed *(v0.14.0-rc4; a 16-core Ryzen 9 5950X, NVMe)*: those 146 JPEG and 10
TIFF (1.8 GB) are kept as JXL in 32 s (rc3: 71 s) and come back in 13 s (rc3:
116 s). A JPEG costs one jxl-photo run (the transcode, about 0.5 s) and its
proof by djxl (0.17 s); one runs per physical core (`JXL_WORKERS`). The
conversions run in the system's temp folder (an SSD on most computers), and
one writer gives the backup's disk each finished JXL in turn — an SMR disk
takes that far better than many files written at once.

**A JPEG comes back byte for byte**: the JXL keeps what rebuilds the JPEG file
exactly, metadata included, and photo-backup checks that before it keeps the
JXL. **A TIFF comes back with the same pixels** when its distance is 0, never
the same bytes (the restore writes a new TIFF file: its SHA-256 differs from
the original's), and close to them at a distance above 0.

## Turning it on

1. Tell photo-backup where jxl-photo is: `JXLPHOTO` at the top of
   `selective_backup.py` (`jxl_photo.py` of a jxl-photo folder, or
   `jxl-photo.exe`), or `--jxlphoto PATH` on the command line. It must be
   jxl-photo 2.31.2 or newer (`JXLPHOTO_MIN_VERSION`; its test versions are
   refused, see [the contract](jxlphoto_contract.md#the-minimum-version)), and a TIFF needs libjxl's `djxl` on PATH (jxl-photo
   checks the pages with it; without it a `Tiff` profile is refused, exit 2).
   A TIFF kept as JXL by a jxl-photo before 2.31.0-rc3 could, rarely, lack its
   EXIF or its XMP (#686: an antivirus holding a temp file at that very
   moment), and one kept by 2.31.0-rc5 has the wrong orientation in the JXL
   of each page after the first (#713; the TIFF a restore makes is right);
   jxl-photo's docs/known_issues.md says how to tell. Its pixels are
   not affected.
   What photo-backup needs from jxl-photo is [its contract](jxlphoto_contract.md),
   checked by a test you can run against any jxl-photo.
2. Choose per manifest line, in the optional columns `Tiff` and `Jpeg`
   ([per_folder_modes.md](per_folder_modes.md)). `Tiff`: `copy` (empty: the
   TIFF as it is) or the name of a profile of `TIFF_JXL_PROFILES`. `Jpeg`:
   `copy` (empty) or `jxl`:

   ```csv
   Folder,Mode,Originals,Mirror,Tiff,Jpeg
   G:\2025,6,,selection,jxl,jxl
   G:\2019,3+,raw,,copy,jxl
   ```

   Without a manifest: `selective_backup.py --tiff jxl --jpeg jxl` (or
   `mirror_backup.py --source ... --tiff jxl --jpeg jxl`).

A TIFF profile names three distances; jxl-photo decides which one each TIFF
gets:

```python
TIFF_JXL_PROFILES = {
    "jxl": {"distance": 0.05,         # any other TIFF (a developed 16-bit TIFF)
            "scan_distance": 0,       # a film scan (jxl-photo knows a scanner's TIFF)
            "eight_bit_distance": 0}, # an 8-bit TIFF: lossless is already small
}
```

0 is lossless. Add profiles of your own (`"jxl-archive": {...}`) and name them
in the `Tiff` column; a line can use one profile and another line another. A
JPEG has no profile: its transcode is always lossless.

**Which files.** With a profile, every `.tif` / `.tiff` (`TIFF_EXTENSIONS`) of
the line except an export: a TIFF in a folder whose name contains
`EXPORT_NAME_CONTAINS` stays a TIFF, also in a mode that copies the whole
folder (a TIFF export is a delivery, and a distance above 0 would change it).
With `Jpeg=jxl`, every `.jpg` / `.jpeg` (`JPEG_JXL_EXTENSIONS`) of the line,
**exports too**: a JPEG comes back byte for byte, so nothing of the delivery
changes.

**The name in the backup** is the file's own name plus `.jxl` (`photo.tif.jxl`,
`photo.jpg.jxl`; the other pages of a multipage TIFF `photo_page1.tif.jxl`,
...): `photo.tif`, `photo.tiff` and `photo.jpg` never meet, a `photo.jxl` that
is already a photo of yours is never confused with them, and Capture One's
settings (`photo.tif.cos`) still say which photo it is.

## How a JXL is trusted

jxl-photo converts each file in a folder of its own, outside the backup: in
`JXL_WORK_DIR` (by default the system's temp folder; `--work-dir` for one run,
and the menu remembers one per computer, *v0.14.0-rc5*), `pbconv\<process
number>\` (`JXL_WORK_FOLDER`). jxl-photo's own temp files go into that folder
too (*rc5*), so a work folder on another disk spares the system's SSD
completely. photo-backup keeps the result only with proof, and then one writer
copies it into the backup, each file read back and checked against its SHA-256
(`--verify-copy`) before it takes its name.

**A TIFF**:

- jxl-photo ended without an error and wrote at least one JXL;
- **jxl-photo decoded every page and compared it with that page of the TIFF
  before the page took its name** (`--verify-roundtrip`, jxl-photo 2.31.0-rc1
  or newer: [JP-20](jxlphoto_contract.md#jp-20--every-page-is-checked-before-it-takes-its-name)):
  a lossless page decodes to the same pixels; a lossy one holds the same image
  — its brightness and a PSNR of at least 32 dB up to distance 0.1 (25 dB up
  to 0.25, 22 dB up to 0.5, 20 dB above) catch a black or scrambled encode, not a
  small loss (real NX Studio TIFFs at distance 0.05 measured 45 to 68 dB). A page that fails, or cannot be checked, fails the whole TIFF;
- every JXL says it was made from the very bytes this run read: its
  `jxlphoto-srcsum` mark is the SHA-256 of the TIFF, taken by photo-backup
  before the conversion;
- a multipage TIFF came back whole (`jxlphoto-pages` = the number of files);
- the TIFF has the same size and date at the end of the conversion.

**A JPEG** (jxl-photo's lossless transcode, `--force-transcode`: never a lossy
route):

- jxl-photo ended without an error and wrote one JXL;
- **the JPEG rebuilt from that JXL (by libjxl's djxl, or by jxl-photo) has the
  SHA-256 photo-backup took of the JPEG before** — the same bytes, proven before
  the JXL counts (the JXL of a JPEG carries no marks: they would break that
  rebuilding);
- the JPEG has the same size and date at the end.

Then the JXL files go into the backup — every file of a group written next to
its final name and checked first, then the names (should a name fail to change,
the next run moves the pages already renamed aside and makes the group again)
— and the catalog records each one (its own size, date and SHA-256) and
the file it came from (size, date, SHA-256, page, pages, its kind, whether it
is lossless, jxl-photo's version and the settings). A TIFF is lossless when
the distance its class got is 0 (jxl-photo marks a scan and an 8-bit TIFF:
[JP-17](jxlphoto_contract.md#jp-17--the-tiff-class-marks)).

**Anything else copies the file as it is**, under its own name: jxl-photo
missing or failing, a page that fails its check, a mark that does not match, a
group not whole, a JPEG that does not come back byte for byte (a CMYK JPEG
cannot be transcoded), a file that changed while it was converted,
`JXL_TIMEOUT_MIN` passed, a JXL that could not be written into the backup. The
log says `CONVERT FAILED <file>: <why> (JP-n)` — for an error of jxl-photo, its
own ERROR line and the path of jxl-photo's log of that conversion, kept in
`Logs\jxl-photo\` (a conversion that worked keeps no log) —, the summary counts
it, and the run exits 1. Nothing is left without a copy; the next run tries
again and, once it works, that copy leaves (below).

## A file jxl-photo cannot convert

*(v0.14.0-rc6)* Some files never convert: a JPEG cjxl cannot read losslessly
(an old camera's, a CMYK one, one with too much tail data), a `._DSC0001.JPG`
that macOS left (a resource file, not a JPEG). On a run that first meets one,
the log says `CONVERT FAILED <file>: <cjxl's own reason>`, the file is copied
as it is and the run exits 1, as above. The catalog (table `not_converted`)
counts the runs in a row that failed it, for that size and date, that
jxl-photo and those settings.

A failure counts only with proof that it is the file's, not the computer's:
- only in a run that converted at least one other file of its kind (a JPEG for
  a JPEG, a TIFF for a TIFF): jxl-photo, cjxl and djxl work there. A run where
  every conversion fails (cjxl gone from PATH, the work disk full) counts
  nothing; the log says `NOT COUNTED: N JPEG conversions failed and none worked`.
  When only files that never convert are left, a small sample of the kind is converted
  as the proof *(v0.14.1)*: after two runs the file stays the copy it is, and the run
  ends with 0. Most Motion Photos (more than about 4 MB of video) and 4:1:1 JPEGs are
  such files;
- never while **the work disk is short of room** *(v0.14.1)*: jxl-photo says so, or less than twice
  the file's size and 256 MB are free there when it fails. The file is copied as it is, named
  (`WORK DISK SHORT OF ROOM`) and tried again in every run, exit 1 each time, until there is
  room;
- never a failure that says nothing of the file: a source that cannot be read
  or that changed while it was converted, a converter that could not be
  started, Ctrl+C, a work folder that cannot be made, a JXL that could not be
  put in place.

After `CONVERT_GIVE_UP_AFTER` such runs (default 2) it is **not tried again**:
the copy as it is stays, the log says `NOT CONVERTED AGAIN <file>`, the summary
has a row `JPEG: not converted again` (or `TIFF`), and the run no longer fails
because of it (exit 0). What tries again: the file edited (new size or date),
another jxl-photo, other settings, `--retry-conversions` (after a new libjxl,
say; in the menu: `[4] Settings` → "Try them again in the next backup"),
`CONVERT_GIVE_UP_AFTER = 0`. When a conversion works, its row goes and the copy
as it is leaves as above.

Its source edited later is a **changed file**, as any other original: you are asked
([how](reruns_and_moves.md#re-runs-changed-files-and-the-versions-folder); the mirror
replaces it always). The old copy
keeps its name until the new one is on the disk, then goes to `originals\` (a
TIFF, converted or not; a JPEG: `versions\`; the mirror: its trash).

## A TIFF whose JXL would leave part of it out

*(v0.14.0-rc11, [JP-25](jxlphoto_contract.md#jp-25--a-jxl-says-what-it-leaves-out))*
A TIFF can hold more than one picture: Photoshop's layers (tag 37724), images
in SubIFDs, pages a JXL cannot carry. jxl-photo 2.31.2 still converts it — the
JXL holds the picture you see, flattened — and says what it left out: a mark
in the JXL itself, `jxlphoto-leftout:picture:photoshop-layers`, and the same
in its answer to photo-backup. Before rc11 the backup kept that JXL alone and
the restore gave back a TIFF without the layers, saying OK.

Now **the TIFF is kept as it is, and no JXL of it**:

```
G:\2019\190815_Film\DSC_0002_Photoshop.tif  (layers)  ->  H:\BACKUP\2019\190815_Film\DSC_0002_Photoshop.tif
```

- The conversion runs as always, with every proof; then photo-backup reads the
  marks of every page (and, in serve mode, the answer's `not_perfect`: a
  `picture_left_out` entry is enough even without a mark; a metadata finding
  with no mark is for the report only, so one call per file and serve mode
  decide the same: the JXL is kept, and since v0.14.0-rc12 the log says
  `NOT PERFECT (report only) <file>: <class>: <reason>` and the summary counts
  them, `JXL kept with a note of jxl-photo: N`). A `picture` mark, or a kind of mark it does not know, keeps
  the TIFF. So does a `metadata` mark: from a TIFF it is a private tag or
  Photoshop's resources over 64 MB, DNG private data or content jxl-photo
  could not check — in a backup that may be the working file itself.
- The TIFF is copied as it is, by the same route as a failed conversion (a
  current copy already in the backup stays where it is; it never goes to
  `originals\`). The log says `KEPT AS TIFF <file>: its JXL would leave part
  of the picture out (photoshop-layers; jxl-photo 2.31.2) (JP-25)` (or
  `... would leave metadata out`), the summary `TIFF kept as they are: N`.
  **Not a failure: exit 0.**
- **It is not converted again** on the next runs while the file, jxl-photo and
  the profile stay the same (the catalog's `not_converted` table says why;
  `CONVERT_GIVE_UP_AFTER` plays no part): `KEPT AS TIFF AGAIN` in the log, a
  row `TIFF: kept as they are (JP-25)` in the summary. An edited file, another
  jxl-photo, another profile or `--retry-conversions` try it once more.
- With `--reconvert-older`, a layered TIFF whose JXL an older jxl-photo made
  (without the mark) is converted again, the mark appears, the TIFF is copied
  as it is, and only then does the old JXL go to `versions\` (the mirror: its
  trash). A copy that fails leaves the old JXL where it is (exit 1). The
  decision is in the catalog before anything moves: a run stopped after it
  (before the copy, or between the copy and the move: Ctrl+C, a kill, the old
  JXL in use) is finished by the next run, even a plain one (`KEPT AS TIFF
  UNFINISHED` in the log): the TIFF is converted again, its copy goes in (or
  stays, when it is there), and only then does the old JXL leave; never the
  TIFF to `originals\`. Without jxl-photo (`--no-convert`) no TIFF copy of it
  is set aside in that run. The catalog is written
  right after each such TIFF, so a kill just after it leaves nothing for the
  restore to miss *(v0.14.0-rc12)*.
- The restore, the verify and the mirror see an ordinary TIFF copy.
- In the export selection, a jxl-photo master that leaves part of its TIFF out
  (any mark) never stands in for that TIFF, and every TIFF of that photo comes
  along *(v0.14.0-rc13)* ([how_it_selects.md](how_it_selects.md#export-formats)).

A TIFF already kept as JXL by an older jxl-photo is not looked at again by
itself: `--reconvert-older` does it (every TIFF of an older jxl-photo, once).

### Known limitation: a restore right after a stop inside one TIFF

*(v0.14.0-rc14)* Two states are left after a hard stop (`taskkill /F`, a window
closed, a power cut), until the next backup run:

- **While a new JXL takes the place of an old one**: the old one has left and the
  new one is not recorded yet. A restore made **before the next backup run** says
  `MISSING_IN_BACKUP` or `CORRUPT_IN_BACKUP` for that one file, exit 1; it never
  hides it, and the old JXL is in `versions\` (the mirror: its trash). The next run
  makes the JXL again ([below](#a-jxl-missing-or-damaged-in-the-backup)).
- **While plain copies become JXL**: the copies of the last seconds have left (a
  JPEG copy is deleted, a TIFF copy is in `originals\`) and their JXL are there
  without a row. Before the next run a restore says `MISSING_IN_BACKUP` for each,
  exit 1. The next run makes those JXL again, and *(v0.14.0)* takes the old rows
  out ([how](reruns_and_moves.md#pause-and-resume-a-long-run)).

So: run the backup once more, then restore. Ctrl+C does not stop there: it waits
for the file and writes the catalog.

The same when the JXL is of **another version** than the plain copy it took the place of (the
photo was edited, then its line turned to JXL) *(v0.14.1)*: the next run takes the old row out
once it has read that the JXL is of the photo as it is now, and that the old copy is in
`originals\` or `versions\` (the mirror: its trash). Without that proof the row stays: the backup
says 0 and a restore gives the right photo, but every restore and `--verify full` name the old
row (`OTHER_VERSION` or `MISSING_IN_BACKUP`) and exit 1. That is so when those folders keep
nothing (`0` days), and for a JPEG that was edited between the stop and the next run: its copy had
been deleted, because its first JXL, now in `versions\`, gives the same bytes back.

What rc13 listed here is mended: a file that is in the backup as itself and as
JXL comes back right ([restoring](restoring.md#one-file-in-the-backup-twice)).

## A file jxl-photo leaves out on purpose

*(v0.14.0-rc13, [JP-26](jxlphoto_contract.md#jp-26--a-file-left-out-on-purpose-says-so))*
With `--on-imperfect complete`, jxl-photo copies the original of an imperfect
JXL (a layered TIFF, a CMYK JPEG) beside it and keeps a record of it. Given
that copy alone, jxl-photo 2.31.2-dev5 and newer leaves it out on purpose (it
is not a photo of its own while its photo is still there) and says so. This
happens only when such a copy is in a folder the backup converts (a TIFF
outside any export folder with a `Tiff` profile, a JPEG with `Jpeg = jxl`).

- The copy is backed up **as it is**, by the same route as a TIFF kept as TIFF
  (it may hold what nothing else holds). The log says `LEFT OUT BY JXL-PHOTO
  <file>: jxl-photo leaves it out on purpose: <its reason> (jxl-photo ...,
  JP-26); copied as it is`, the summary `Left out by jxl-photo: N`. **Not a
  failure: exit 0.**
- **It is not asked again** while the file, jxl-photo and the profile stay the
  same: `LEFT OUT BY JXL-PHOTO AGAIN` in the log, a row `TIFF: left out by
  jxl-photo (JP-26)` (or `JPEG`) in the summary. An edited file, another
  jxl-photo, another profile or `--retry-conversions` ask once more.
- In serve mode the answer says it; one call per file asks jxl-photo for its
  `--summary-json` line to read the same thing. Anything else than exactly that
  answer (an older jxl-photo, another file named, a JXL written as well) stays a
  failed conversion: `CONVERT FAILED`, copied as it is, exit 1, as in rc12.

## How the conversions run: serve mode

*(v0.14.0-rc7)* jxl-photo 2.31.0-rc3 can run as a server: one process
converts file after file, so Python, its imports and ExifTool start once per
worker instead of once per photo. Measured on 16 cores and an NVMe disk, with
the CPU as the limit: 160 JPEGs of 24 MP 9.5 % faster (jxl-photo's own time
per JPEG 1.03 s instead of 1.28 s), 32 TIFFs of 6 MP 9 % faster and their
restore 34 % faster; a big TIFF that is its process's only file gains nothing.
When the backup's disk is the limit (a hard disk taking each JXL from the one
writer), the CPU it saves changes nothing. photo-backup starts
one process per worker and kind of conversion when its first file comes, hands
it each file and reads each answer ([JP-23](jxlphoto_contract.md#jp-23--serve-mode-one-process-file-after-file));
every proof is the same as with one process per file. The log's opening line
says `serve mode`, and its end `jxl-photo serve: N processes for M files`.

- **A failed file ends its process.** Whatever it left half done never
  reaches another file: the next file starts a new process. The failed file's
  part of the process's log is kept in `Logs\jxl-photo` as before (only
  that file's lines, not the whole process's log); a process that dies also
  keeps what it wrote on stderr there.
- **A process that ran 2000 files** (`_SERVE_JOBS_MAX`) is ended and the next
  file starts a new one.
- **A process that cannot serve** (it does not start, or does not say the
  protocol) is `JXL-PHOTO SERVE NOT USED: <why>` in the log, once, and the run
  goes on with one jxl-photo per file. A process that ends or answers
  something else for a file is `CONVERT FAILED ... (JP-23)` for that file; it
  does not count towards `CONVERT_GIVE_UP_AFTER` when the answer was wrong.
- **Each process has a folder of its own** in the run's work folder
  (`<work>\<pid>\s1`, `s2`, ...) for its temp files and its log; it goes
  as soon as the process ends (a failed file's part of the log is kept
  first). Ctrl+C ends every process with what it started.
- `JXLPHOTO_SERVE = False` (top of `selective_backup.py`) gives one jxl-photo
  per file, as v0.14.0-rc6 did. A jxl-photo older than 2.31.0-rc3 (the restore
  accepts 2.30.0) is run that way too.
- The restore runs the same way for the TIFFs (and the JPEGs without djxl): one
  decode process per worker, with its temp folder in the system's temp folder
  (`pbrestore_serve_...`, removed after) and its logs in `Logs\jxl-photo`
  ([restoring.md](restoring.md)).

## A second run

- **Nothing changed**: the JXL is up to date (`N up to date` in the summary),
  nothing is converted again.
- **After a hard stop** *(v0.14.0-rc10)*: during the conversions the catalog is
  written after a JXL is put in place once `CONVERT_COMMIT_S` seconds (2) passed
  since the last write: a JXL put in place in
  those last seconds of a run killed (`taskkill /F`, a power cut) may have no
  row; the next run (full or `--resume`) sets it aside in `versions\` and makes
  it again. It was every 50 files: 45 TIFF were made again on 27/11
  ([pause and resume](reruns_and_moves.md#pause-and-resume-a-long-run)). Since
  rc12 a TIFF that set something aside (its old JXL, the TIFF copy its JXL
  replaced, a TIFF kept as it is) is written at once, and nothing finished
  waits longer than `CONVERT_COMMIT_S` while a big TIFF is still converted.
- **The file was edited**: CHANGED, asked about as any changed photo, under its own
  name. With a yes (always in the mirror) it is converted again; the old JXL goes
  to `versions\` (the mirror: to its trash).
- **Another profile** (or other distances, or another `TIFF_JXL_EFFORT`): the photo is
  the same, so it is not asked about: the JXL stays, counted in a row of its own
  *(v0.14.1)*, and `--update-changed` (the mirror: always) makes it again. The catalog keeps the settings each
  JXL was made with. Another `JPEG_JXL_EFFORT` is not a change: every effort
  gives the same JPEG back, so a JPEG already kept as JXL stays as it is.
- **A JXL missing or damaged in the backup**: made again (below).

### A JXL missing or damaged in the backup

*(v0.14.0-rc14)* The JXL files of a TIFF or a JPEG must be the ones the catalog
recorded. When one of them is not there, has another size, or has another date
and other bytes, the next run makes them all again from the source, **without
`--update-changed`**: there is no sound copy to protect. That is what a hard stop
in the middle of a replacement leaves, and a JXL deleted by hand.

- The log says `JXL DAMAGED OR MISSING <file>: <why>; made again`, the summary
  counts it in its own row. What is still there goes to `versions\` (the mirror: a
  sound page to its trash, where it does not count in `MIRROR_MAX_DELETE_PERCENT`;
  a JXL with other bytes than its row's to `versions\`, as any file it did not
  write).
- If the conversion fails, or with `--no-convert`, the TIFF or JPEG is copied as
  it is.
- A JXL whose bytes are right and only its date is another (a backup copied to a
  new disk by a program that does not keep dates) is read once, its date goes to
  the catalog, and nothing is made again.
- A file that could not be looked at (access denied, a share that does not answer) is
  not damaged: it is left as it is, `NOT LOOKED AT` in the log, exit 1 *(v0.14.1)*.
- **The limit**: a JXL with other bytes and the same size and date is not seen by
  a normal run, which reads no JXL. `--verify full` finds it; delete that JXL and
  run the backup: it is made again.

## A new jxl-photo

A TIFF kept as JXL stays as it is when jxl-photo is updated: the catalog
remembers which jxl-photo made each JXL (`jxl-photo 2.30.0`), and a run with
another one does not touch it. To make them again with the new one, once:

- `--reconvert-older` (`selective_backup.py`, `manifest_backup.py`,
  `mirror_backup.py`), or the menu's **[4] Settings**, "Make again the TIFF JXL
  made by an older jxl-photo (next backup only)" (a file beside the menu's own
  file asks for it; it goes once a backup has really run, exit 0 or 1 — never a
  dry-run, a verify, an analysis or the mirror's trash commands; a backup whose
  manifest keeps no TIFF as JXL, `Tiff` = copy, takes it too, with nothing to make
  again).
- Every TIFF whose group in the catalog was made by a jxl-photo OLDER than the one
  this run uses is converted again (test versions come before their release:
  2.31.0-rc3 < 2.31.0). A group made by the same or a newer jxl-photo is left
  alone; one whose jxl-photo says no version counts as older (a `RECONVERT` line
  in the log names it). The new group is made and proven first; only then does the
  old one leave, to `versions\` (a mirror: its trash).
- A TIFF that cannot be made again: when the failure came before the old JXL
  left (jxl-photo failed, its proof failed), the old JXL stays as it was
  (`RECONVERT FAILED ...: the JXL made by the older jxl-photo stays`, exit 1) and
  nothing is copied as it is. When it came after the old JXL (or part of it) had
  left — the new one could not take its name, say a file held open by an
  antivirus — the TIFF is copied as it is, as for any failed conversion, and what
  is left of the old JXL follows it to `versions\` (`RECONVERT FAILED ...: the old
  JXL had already left: the TIFF is copied as it is`, exit 1); the next run
  converts it again. If the copy as it is fails too (a disk that stopped
  taking writes), the TIFF has no copy in the backup's tree until the next run:
  the old JXL is in `versions\` (a mirror: its trash), or deleted when that folder
  keeps nothing (`VERSIONS_KEEP_DAYS = 0`; a mirror: `MIRROR_VERSIONS_KEEP_DAYS = 0`).
- The TIFF is converted **as it is now**. One that was edited without a new date and not read yet
  (more than `CHECK_MAX_GB` was touched) goes into the new JXL without a question; so it does when
  `--update-changed` makes a JXL of another profile again. The old JXL, of the version before the edit, is in
  `versions\` (a mirror: its trash).
- A JPEG's JXL is never made again: it gives the same bytes back, whoever made it.
- A jxl-photo this program refuses (older than the minimum, or one that does not say
  its version) is exit 2 before anything is written. Not with `--no-convert`.
- The summary says how many (`TIFF kept as JXL: made again (--reconvert-older)`, already
  counted in "to convert"), and the log has one `RECONVERT` line with the versions found.
- In a mirror each old JXL counts in its line's `MIRROR_MAX_DELETE_PERCENT`: a line
  with many TIFFs asks for the number of files to be typed, and an unattended mirror
  stops (exit 2, the menu's request stays for the next run).

The reverse also happens by itself: when the manifest's `Tiff` or `Jpeg` column says
`copy` for a file whose JXL is in the backup, the plain copy is made and the JXL
leaves (`versions\`, a mirror: its trash) only after that copy is in place and only
with proof that it is the same file: the SHA-256 of the plain copy (the bytes this
run copied, its row's, or the backup file read) must be the one the JXL was made from
(`UNDONE` in the log). A JXL proven to be of an older version of the file (its
source had another size, or the bytes of the source -- copied by this run, adopted,
or our row -- differ) is the old copy of a changed file: with `--update-changed` (the
mirror: always), or when its photo is replaced, it goes to `versions\` as an old version
(`UNDONE (older version)`), else it waits (`UNDO WAITS`, which names what sets it aside: a
photo that is now under half of it needs `--allow-smaller` too; the summary: *JXL of an older version: waits for
--update-changed*). A copy that failed, a changed copy that waits for
an answer, or a plain copy of another program with other bytes (no proof of
which one is current) keeps the JXL (`UNDO SKIPPED` in the log; its JXL is never an
orphan). While both are there, the restore gives the version recorded last and says
`OTHER_VERSION` for the other one ([how](restoring.md#one-file-in-the-backup-twice)).

### Going back from JXL to TIFF: the kept original is renamed back (v0.14.0-rc9)

When that plain copy is a TIFF whose own copy is still kept in `originals\` (the TIFF
copy its JXL replaced), the backup does not copy it from the source again: it
**renames** the kept file back to its place in the backup's tree (the same disk:
no bytes written) — only with proof that it IS the source as it is now: the
catalog's `originals` row, the file there with the source's size and date, and its
SHA-256 (the row's; a row without one: the file is read) the one the JXL was made
from, while the source still has the size and date of the file the JXL was made
from. The summary has a row *TIFF put back from originals\ (renamed, not copied)*
and the log one `PUT BACK` line per file; the file gets its row (with that SHA-256),
its `originals` row goes, and then the JXL leaves as above (`UNDONE`). Several kept
copies with proof: the newest. Anything else — no proof (`PUT BACK NOT POSSIBLE`), or
a rename that fails (`PUT BACK FAILED`: the kept file stays where it is, with its
row) — copies the TIFF from the source in the same run, as before. A dry-run says it
and changes nothing. **The mirror does not do this yet**: it copies the TIFF from
the source, and its `trash_originals\` keeps its days.

Three more cases are no proof or no put-back:

- **A link or junction on the way** to the kept file (any folder from the backup's
  root down to it), or a kept file whose real path is not its place in the backup:
  `PUT BACK NOT POSSIBLE ... it is not a plain file in the backup`, copied from the
  source. A junction there could lead into a source, and the rename would then move
  the source's own file into the backup.
- **Its run folder is deleted in this run** (past `ORIGINALS_KEEP_DAYS`, or chosen
  to make room when space is short): `PUT BACK NOT POSSIBLE ... deleted in this
  run`, copied from the source and counted as a copy in the space. When what was
  chosen to make room no longer fits because of that, the run stops before
  deleting anything (exit 2).
- **A file appeared at the TIFF's place** after the plan: it is never replaced.
  `PUT BACK FAILED ... a file appeared at its place; it is left as it is`, an error
  (exit 1); the kept original and the JXL stay, and the next run decides (that file
  is then a changed copy, as any other).

The kept file is always read before the rename, and the JXL leaves (to `versions\`)
only on the SHA-256 of what was read: a kept file damaged in the backup is not put
back, the TIFF is copied from the source instead. A file at the TIFF's place is
never replaced, whatever else failed.

## The conversion off: a trip with a slow computer

`--no-convert` (*v0.14.0-rc5*; in the menu, `[4] Settings` → "Turn the
conversion off on this computer", which the menu then shows on its first
screen) keeps your manifest as it is (`Tiff=jxl`, `Jpeg=jxl`) and converts
nothing in this run: no jxl-photo, no djxl, no work folder needed.

- **A JXL already in the backup stays** while its TIFF or JPEG did not
  change, even when the profile's settings did (that waits for a run with the
  conversion on).
- **A new TIFF or JPEG is copied as it is**, under its own name, as a failed
  conversion would be — but this is not a failure: exit 0, and the summary
  says `TIFF: copied as they are (conversion off)`.
- **A changed one** (with `--update-changed`, or in the mirror): the new
  TIFF or JPEG is copied as it is, and only then does its outdated JXL go to
  `versions\` (the mirror: to its trash).
- **A second run with it** finds those copies current and leaves them, and
  records in the catalog any copy that a hard stop left without its row
  *(v0.14.0-rc14)*.
- **Back home, a run with the conversion on** converts what was copied as it
  is, and the copy goes to `originals\` (the mirror: its `trash_originals\`; a
  JPEG copy is deleted when its JXL gives its bytes back) once its JXL is
  in place — the same as [a backup that already holds the TIFF](#a-backup-that-already-holds-the-tiff-or-the-jpeg).

## A backup that already holds the TIFF or the JPEG

When a line gets a profile (or `Jpeg=jxl`), the copies already in the backup
are replaced: the JXL is written first, recorded, and only then the old copy
leaves *(261126, keep-days)*:

- **a TIFF copy** is a *TIFF original*: to `originals\<run>\` (`ORIGINALS_FOLDER`,
  kept `ORIGINALS_KEEP_DAYS`, by default never) in a normal backup, to
  `trash_originals\<run>\` (`MIRROR_ORIGINALS_KEEP_DAYS`) in a mirror; each is
  listed in the catalog's `originals` table (where it is now, the name it had, its
  size, date and SHA-256), and its row goes when the file is deleted. TIFF copies
  a JXL replaced before v0.14.0-rc9 were set aside in `versions\` and follow
  `VERSIONS_KEEP_DAYS`;
- **a JPEG copy** is deleted when the file itself, read, holds the bytes its JXL
  gives back (the JXL's `source_sha256`, proven when the JXL was made) and its row
  does not say other bytes: `DELETED (its JXL gives these bytes back)` in the log.
  Without that proof it is kept as an old version (`versions\`, the mirror's
  `trash_versions\`).

How long each is kept, and how to see it: [what the backup sets
aside](reruns_and_moves.md#what-the-backup-sets-aside-and-for-how-long). The
replacement holds for a copy this tool wrote and for one another program wrote with the
source's size and date (FreeFileSync, robocopy): the same files a run adopts as
its own. A file in the backup that differs from the source is not a copy of it
and is left where it is.

The summary says how many before the question: `copies their JXL replaces (to
originals\)` for the TIFF and `JPEG copies their JXL replaces` for the JPEG.

## Moving from FreeFileSync to the mirror

FreeFileSync and a backup with JXL do not mix: FreeFileSync would copy the
TIFFs and JPEGs back (the source has them) and, mirroring, delete the JXL (the
source has no JXL). To keep them as JXL in a backup FreeFileSync made, let
photo-backup's mirror take that backup over instead: a manifest line with mode
`6` (the whole folder), `Mirror`, `Tiff=jxl` and `Jpeg=jxl`
([mirror.md](mirror.md)). Its first run:

- adopts every file FreeFileSync copied with the source's size and date —
  nothing is copied again;
- converts the TIFFs and JPEGs and moves FreeFileSync's TIFF copies to the
  mirror's `trash_originals\` (`MIRROR_ORIGINALS_KEEP_DAYS` days, then deleted);
  its JPEG copies, whose JXL gives their very bytes back, are deleted;
- leaves anything FreeFileSync copied that is not in the plan (a Capture One
  `Cache`, say) where it is: not written by the backup, never removed.

From then on, do not point FreeFileSync at that backup again.

## Restoring

`restore_backup.py` (or the menu's `[5] Restore`, which asks) gives each file
back in the format you choose ([restoring.md](restoring.md)):

| `--convert-back` | A JPEG | A lossless TIFF | A lossy TIFF | A TIFF whose original is kept (rc9) |
|---|---|---|---|---|
| `all` (default) | the JPEG, byte for byte | the TIFF, the same pixels | the TIFF, close to the original | **the original TIFF, byte for byte** (`RESTORED_ORIGINAL`) |
| `lossless` | the JPEG, byte for byte | the TIFF, the same pixels | **stays JXL** (`photo.tif.jxl`) | **the original TIFF, byte for byte** (`RESTORED_ORIGINAL`) |
| `none` (or `--keep-jxl`) | stays JXL | stays JXL | stays JXL | stays JXL |

`lossless` brings back only what comes back exactly; a lossy TIFF stays the
JXL it is in the backup (a TIFF made from it would be bigger, never better).
A file the catalog cannot tell (a backup made by rc2) counts as lossy there.
A multipage TIFF is lossless only when every page is *(v0.14.0-rc9; before, its
first page decided)*.

**A TIFF whose original is kept** *(v0.14.0-rc9)*: when the TIFF copy its JXL
replaced is still in `originals\` and proves to be the TIFF the JXL was made
from (the catalog's `originals` row, the file there with its size, its SHA-256 the
JXL's source: the row's, else read first; several: the newest), the restore
copies that file (its SHA-256 checked again) instead of decoding: the exact
bytes, no jxl-photo needed, `RESTORED_ORIGINAL`. No proof, or a copy that turns
out other bytes (`ORIGINAL NOT USED` in the log): the JXL is decoded as before —
except a lossy TIFF with `--convert-back lossless`, which is never decoded: its JXL
is restored as it is (`RESTORED_AS_JXL`), as for any lossy TIFF in that mode.
The restore only reads the backup, as always. Groups made before rc9 keep their
first page's `lossless` flag on every page.

How each one comes back: a JPEG is rebuilt by libjxl's djxl straight from
the backup's JXL (read once and checked against its catalog SHA-256, never
written there; [JP-18](jxlphoto_contract.md#jp-18--djxl-gives-the-jpeg-back-from-its-jxl))
and checked against the SHA-256 of the original JPEG: the same bytes,
`RESTORED`; a rebuild that differs is an `ERROR (JP-18)` and nothing is
written. Without djxl (`DJXL`), the restore copies the JXL next to the target
and jxl-photo rebuilds it there (`transcode --format jpeg`, JP-16). A TIFF's
JXL files are copied next to the target the same way (each one checked
against its catalog SHA-256) and decoded by jxl-photo (`decode --mode 0
--depth-policy preserve_original --no-preview`: its own pages and bit depths,
no preview page added): `RESTORED_FROM_JXL`. Since jxl-photo 2.31.0-rc3 a
TIFF's EXIF goes into its JXL and back by value: the restored TIFF has the
master's EXIF exactly (an f/2.83 stays f/2.83). A JXL kept as it is:
`RESTORED_AS_JXL`. Every file gets the original's date and never replaces a
file that is there.

- **Do not write metadata into a `photo.jpg.jxl`** (ExifTool, a tagging program):
  the JPEG may no longer come back byte for byte.
- jxl-photo comes from `--jxlphoto` / `JXLPHOTO`; when that is empty or not
  found, the restore uses the newest one kept in the backup (below) and says
  so. The restore runs a jxl-photo from 2.30.0 on
  (`JXLPHOTO_RESTORE_MIN_VERSION`): the one an older backup keeps still
  brings its files back.
- Never one older than the jxl-photo that made a TIFF's JXL *(v0.14.0)*: when
  `JXLPHOTO` is older, the restore uses the newest one kept in the backup, and
  says so; when that one is older too, those TIFFs are `NEEDS_JXLPHOTO`, with the
  version they need. A JPEG asks for no version: its bytes are proven.
- No jxl-photo at all: `NEEDS_JXLPHOTO` for those files (the others are
  restored), exit 1. `--convert-back none` restores the JXL files as they are.
- `--only` takes the file's own name (`2025\shoot\photo.tif`) or a JXL's.
- Several at a time (v0.14.0-rc4): `JXL_WORKERS` JPEGs and `JXL_TIFF_WORKERS`
  TIFFs come back together while the plain copies go on in order; the CSV
  keeps the order of the catalog. `--convert-back none` is a plain copy.

## Verify

A `--verify` checks a JXL as it checks any copy (its size; `full`: its
SHA-256), and its source against the TIFF or JPEG the catalog recorded (size and
date; `full`: its SHA-256). For a TIFF, `full` also reads the JXL's mark: a JXL that
does not say it came from that TIFF is `DEST_NOT_FROM_SOURCE`
([verifying.md](verifying.md)). A JPEG's JXL has no mark to read: it was proven
byte for byte when it was made.

## Space

The space check counts each file to convert at its full size (the JXL is
smaller: the room is there for the worst case). `manifest_backup.py --analyze`
adds the columns `tiff_to_jxl_bytes` and `jpeg_to_jxl_bytes`: how much of each
line is TIFF or JPEG that it would keep as JXL. The work folder
(`JXL_WORK_DIR`) holds only the files in flight — each pool runs at most twice
its size ahead of the writer —: a few GB, however slow the backup's disk is.

## The programs kept in the backup

With `KEEP_TOOLS_IN_BACKUP` (on), every real run keeps in
`<backup>\_photo_backup\tools\` (`TOOLS_FOLDER`) what a restore on another
computer needs:

- `photo-backup <version>\` — the scripts of the version that wrote to the
  backup, `backup_modes.csv`, the README and `docs\` (never your manifest);
- `jxl-photo <version>\` — the folder of `JXLPHOTO` (its `.py` files and docs;
  for `jxl-photo.exe`, its whole folder);
- each file or folder of `KEEP_TOOLS_EXTRA` (the `.zip` of photo-backup-exe
  and jxl-photo-exe, say), under its own name;
- `HOW TO RESTORE.txt`, which says what to run.

Each folder is written as `<name>.pbtmp` and renamed when whole. Nothing there
is ever replaced or deleted: a new version gets a folder of its own, and a
`KEEP_TOOLS_EXTRA` file whose name is taken by another size gets ` (2)`. A
problem here is a warning, never the end of the backup.

On the other computer, jxl-photo needs Python 3.12 with its packages (`pip install
tifffile numpy pillow imagecodecs`), libjxl's `cjxl` / `djxl` and ExifTool.
Without the packages a restore says that jxl-photo `did not say its version`, and
its TIFFs are `NEEDS_JXLPHOTO` (a JPEG needs only `djxl`). Or give
`--jxlphoto` a `jxl-photo.exe` (jxl-photo-exe), which brings all of this.

## Options and settings

| Option | Script | Meaning |
|---|---|---|
| `--tiff copy\|PROFILE` | `selective_backup.py`, `mirror_backup.py --source` | the TIFFs of this run: copied as they are (default) or kept as JXL with a profile |
| `--jpeg copy\|jxl` | `selective_backup.py`, `mirror_backup.py --source` | the JPEGs of this run: copied as they are (default) or kept as JXL, byte for byte |
| `--jxlphoto PATH` | every script but the menu | jxl-photo's `jxl_photo.py` or `jxl-photo.exe` (default `JXLPHOTO`) |
| `--retry-conversions` | `selective_backup.py`, `manifest_backup.py`, `mirror_backup.py` | try again the TIFFs and JPEGs jxl-photo could not convert in `CONVERT_GIVE_UP_AFTER` runs in a row ([above](#a-file-jxl-photo-cannot-convert)) *(v0.14.0-rc6)* |
| `--reconvert-older` | `selective_backup.py`, `manifest_backup.py`, `mirror_backup.py` | make again every TIFF whose JXL was made by an older jxl-photo ([a new jxl-photo](#a-new-jxl-photo)) *(v0.14.0)* |
| `--no-convert` | `selective_backup.py`, `manifest_backup.py`, `mirror_backup.py` | the conversion off for this run: what would be converted is copied as it is, the JXL already there stay ([above](#the-conversion-off-a-trip-with-a-slow-computer)); the menu passes it when the conversion is off on this computer *(v0.14.0-rc5)* |
| `--work-dir PATH` | `selective_backup.py`, `manifest_backup.py`, `mirror_backup.py` | where this run's conversions run (default `JXL_WORK_DIR`; empty = the system's temp folder), checked as that setting is; the menu gives the one it remembers *(v0.14.0-rc5)* |
| `--convert-back all\|lossless\|none` | `restore_backup.py` | which files kept as JXL come back in their own format (above) |
| `--keep-jxl` | `restore_backup.py` | the same as `--convert-back none` |

At the top of `selective_backup.py`:

| Setting | Default | Meaning |
|---|---|---|
| `JXLPHOTO` | `""` | jxl-photo's `jxl_photo.py` or `jxl-photo.exe`; `""` = no conversion (a line that asks for one is refused, exit 2) |
| `JXLPHOTO_MIN_VERSION` | `"2.31.2"` | the oldest jxl-photo a backup runs ([the contract](jxlphoto_contract.md); the release: its test versions are refused); an older one, or one that does not say its version, is refused (exit 2) |
| `JXLPHOTO_RESTORE_MIN_VERSION` | `"2.30.0"` | the oldest the restore runs to bring a file back (the decode and the JPEG rebuild did not change since): the jxl-photo kept in an older backup still restores it |
| `TIFF_JXL_PROFILES` | `{"jxl": ...}` | the profiles the `Tiff` column (or `--tiff`) names: `distance`, `scan_distance`, `eight_bit_distance` (0 = lossless); no profile may be called `jpeg` |
| `TIFF_EXTENSIONS` | `(".tif", ".tiff")` | what a profile converts (never in an export folder) |
| `TIFF_JXL_EFFORT` | `7` | jxl-photo's `--effort` for a TIFF (1 to 10) |
| `JPEG_JXL_EXTENSIONS` | `(".jpg", ".jpeg")` | what `Jpeg=jxl` (or `--jpeg jxl`) keeps as JXL, exports too |
| `JPEG_JXL_EFFORT` | `5` | jxl-photo's `--effort` for a JPEG (1 to 10; lossless at any effort). Measured on 60 real JPEGs: 3, 5 and 7 give the same size; 16 at a time, 5 was 30% faster than 7 (one at a time, the same); 9 is 8× slower. Changing it never converts a JPEG again |
| `JXL_WORKERS` | `0` | files converted at the same time (one jxl-photo each); `0` = one per physical core (on a 16-core CPU, 16 were as fast as 32 and left a third of the CPU free), one per logical CPU where the cores cannot be counted |
| `JXL_TIFF_WORKERS` | `0` | of those, TIFFs at the same time (a TIFF takes GBs of memory); `0` = a quarter of the logical CPUs, at most one per 4 GB of free memory |
| `DJXL` | `""` | libjxl's `djxl`, which proves and restores a JPEG ([JP-18](jxlphoto_contract.md#jp-18--djxl-gives-the-jpeg-back-from-its-jxl)); `""` = the one on PATH; `"none"` = always through jxl-photo (JP-16) |
| `JXL_TIMEOUT_MIN` | `30` | a conversion longer than this is given up: the file is copied as it is |
| `JXLPHOTO_SERVE` | `True` | one jxl-photo process per worker converts file after file (its `--serve` mode, 2.31.0-rc3 and newer; [above](#how-the-conversions-run-serve-mode)); `False` = one per file, as up to rc6 *(rc7)* |
| `CONVERT_GIVE_UP_AFTER` | `2` | a TIFF or JPEG jxl-photo could not convert in this many runs in a row (same file, jxl-photo and settings) stays the copy as it is, not tried again and not a failure; `0` = always try again ([above](#a-file-jxl-photo-cannot-convert)) |
| `CONVERT_COMMIT_S` | `2.0` | the catalog is written after a JXL is put in place once this many seconds passed since the last write (and every `FLUSH_BATCH_FILES` files); `0` = after every file *(v0.14.0-rc10; [after a hard stop](#a-second-run))* |
| `JXL_WORK_DIR` | `""` | where the conversions run, each in a folder of its own, jxl-photo's temp files too; `""` = the system's temp folder (an SSD on most computers). `--work-dir` sets it for one run, and the menu remembers one per computer (`[4] Settings`). The work folder is never inside or above a source or the backup (refused, exit 2: a source that holds the temp folder needs another `JXL_WORK_DIR`). On another volume than the backup, each JXL is copied into it and checked; on the same one, renamed (a rename the system refuses as "another device" — two disks with one serial number, a cloned disk — sends that JXL and the rest of the run the copy way, said once, *rc9*). A path with a `%` in it is refused (exit 2, before anything is read): ExifTool reads a `%` in a file name as a format code, and jxl-photo keeps its temp files there ([JP-22](jxlphoto_contract.md#jp-22--the-temp-folder-never-has-a-)). So is a work folder so deep that jxl-photo's temp folders in it would be 240 characters or more (about 220 for the folder itself): Windows hangs a program whose temp folder has 261 or more when it starts another one *(rc6)* |
| `JXL_WORK_FOLDER` | `"pbconv"` | photo-backup's folder inside `JXL_WORK_DIR` (one plain name): one folder per running backup, named by its process number and holding a mark file, removed at the end; a later run removes the marked ones of a backup that no longer runs |
| `KEEP_TOOLS_IN_BACKUP` | `True` | keep photo-backup, jxl-photo and `KEEP_TOOLS_EXTRA` in the backup |
| `KEEP_TOOLS_EXTRA` | `()` | more files or folders kept there |
| `TOOLS_FOLDER` | `"tools"` | where, under `_photo_backup` |

The manifest's `Jpeg` column accepts the words of `JPEG_VALUES`
(`manifest_backup.py`). jxl-photo runs with its log in the conversion's own
folder (kept in photo-backup's `Logs\jxl-photo\` only when the conversion
failed: a backup of a whole archive would leave one per photo; the restore's
go there directly), its temp files in that folder too (`TMPDIR`, `TEMP` and
`TMP` point there, *v0.14.0-rc5*; the restore's in its own folder next to the
target), removed with it, with its own defaults and not the settings overlay of its
presets (`JXLPHOTO_SETTINGS` empty:
[JP-21](jxlphoto_contract.md#jp-21--an-empty-jxlphoto_settings-turns-the-settings-overlay-off)),
without its update check, and without writing anything next to itself: its
compiled Python is kept in `Logs\pycache\` (rebuilt by itself when it is gone
or jxl-photo changes), so it starts in 0.08 s instead of 0.3 to 0.5 s
([JP-19](jxlphoto_contract.md#jp-19--each-command-is-a-script-beside-jxl_photopy)).
