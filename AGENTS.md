# photo-backup — agent notes

A selective backup of a photo archive: for every folder that holds an export
folder (`_EXPORT`, `Lightroom_Export`, ... — any name containing "export"),
copy the exports plus the originals of the exported photos (RAW, camera JPEG,
NX Studio TIFF, sidecars), the Capture One settings and the NX Studio
`NKSC_PARAM`, mirroring the folder tree on the destination. A later run can
verify that the backup still matches.

## Scripts
Same layout as the sibling `jxl-photo`: `photo_backup.py` is the entry point
(the menu), each job is a standalone backend script that also works on its own
from the command line. A future job (e.g. a full mirror) is a new
`<job>_backup.py` run by the menu — never folded into `selective_backup.py`.

- `selective_backup.py` — the backend: planner, copy, catalog, verify. Every
  safety rule below lives here. Since v0.14.0-rc2 it also keeps a TIFF as JXL
  (`docs/tiff_to_jxl.md`): `_Planner._add` gives a TIFF of a line with a
  profile (`FolderRules.tiff` / `--tiff`; never under an export-named folder)
  the rel `<name>.tif.jxl` and `convert`; `_convert_status` judges it from its
  group (catalog schema 2, table `converted`: one row per JXL, with the
  TIFF's size/date/SHA-256, page, pages, tool, settings); `_copy_all` leaves
  it out of the copy loop and `_convert_all` runs jxl-photo
  (`_convert_one`, a thread each: a JPEG pool of `_jxl_workers()` — one per
  physical core, `_physical_cores` — and a TIFF pool of `_jxl_tiff_workers()`,
  v0.14.0-rc4; a JPEG's proof is libjxl's djxl from stdin, `_rebuild_jpeg`,
  JP-18, jxl-photo when `DJXL` finds none). Since rc4 the conversions run in
  `_work_root(work_dir)` — `--work-dir` (rc5; `None` = `JXL_WORK_DIR`, ""
  = the system's temp folder; the menu remembers one per computer, `work_dir`
  in its config, and `_run_child` passes it to the backup scripts) +
  `JXL_WORK_FOLDER\<pid>` with `_WORK_MARK` in it; each conversion's folder
  holds a `temp` folder (made by `_jxlphoto_call`) that `_jxlphoto_env(log_dir,
  temp_dir)` gives jxl-photo as TMPDIR/TEMP/TMP (rc5: its own temp files never
  reach the system's temp folder); `--no-convert` (rc5; the menu's
  `no_convert` per computer) turns the conversion off for a run:
  `_without_conversion` keeps a whole JXL group of an unchanged file
  (`FileStatus.settings_only`) and a current copy as they are, and
  `_copy_without_conversion` copies the rest with `_copy_as_is` (not a
  failure, no jxl-photo, no work folder); never inside or above a
  source or the backup, the default too (`_work_dir_errors`, which also
  refuses a `JXL_WORK_FOLDER` that is not one plain name); a dead run's folder
  removed only when it carries the mark (`_ours_to_sweep`, `_pid_alive`); a
  work folder that cannot be made is a `problem` (every file copied as it is);
  rc2/rc3's `_photo_backup\converting` is removed (`_OLD_WORK_FOLDER`) — and
  each pool runs at most twice its size ahead of the writer (`submit_more`).
  The main thread is the one writer of the backup's disk: `_place_group` puts
  each proven group in place — by a copy when the work folder is on another
  volume (`_jxl_copy_needed`: `st_dev`, not the letter; every file to
  `<final>.pbtmp`, fsync, read back against its SHA-256 by `_write_jxl_temp`,
  THEN the old group leaves and the names change; a rename that fails midway
  leaves the pages already renamed without a row, which the next run moves
  aside), else by a rename —, then a TIFF copy it replaces is retired
  (`replaces` → `keep_old_file`: versions, or the mirror's own); a failure is
  `_copy_as_is`. A plain copy planned for a file whose JXL group is in the
  catalog (`Jpeg`/`Tiff` = copy now) carries `undoes`: the group leaves
  (keep_old_file) only after that copy is in place AND its SHA-256 is the
  group's `source_sha256` (`_undo_groups` decides what is known while
  planning, `_retire_undone` / `_undo_proof` after the copy: the digest this
  run copied, `adopt_sha256`, the row's, else the backup file read; never the
  source); no proof = `UNDO SKIPPED`, the group stays, its keys planned (review
  261126, S2). A group proven to be of ANOTHER version of the file
  (`FileStatus.undo_older`: another size, or an UP_TO_DATE row's other hash;
  after the copy, the source's bytes -- copied, adopted or our row -- differ; a
  file only read from the backup proves nothing) is an old copy: with
  `--update-changed` (the mirror: always) it leaves as `versions`
  (`UNDONE (older version)`), else `UNDO WAITS` (final review 261126, SF1). `--reconvert-older` (`_reconvert_older`, `FileStatus.reconvert`)
  makes again the TIFF JXL of an OLDER jxl-photo (`_version_key`; no version =
  older, logged; newer or equal: left alone, S1); a new group that fails keeps
  the old one only while `_old_group_whole` (every file and row still there),
  else `_copy_as_is` (M1). `--adopt-by-hash` / `ADOPT_BY_HASH` (`_adopt_by_hash`,
  `_apply_hash_adoptions`, `FileStatus.adopt_sha256`) adopts a backup file
  without a row only with proof of its bytes; a read-only one whose date would
  have to change gets `FileStatus.held` (`_will_copy` False: not adopted, not
  replaced, no error; S5). **v0.14.0-rc9 (plan `AI_tools/261127_Claude_plan_rc9.md`):**
  such a plain TIFF copy (`undoes`, NEW, not `undo_older`) whose kept original in
  the normal backup's `originals\` proves to be the source as it is now
  (`_put_back_planned` / `_kept_original_proof`: the `originals` row, a plain file
  with the source's size and date, SHA-256 = the group's `source_sha256`; the
  source with the group's size and date; the newest) gets
  `FileStatus.from_original` (`_will_copy` False; `_plain_copy_coming` True) and
  is RENAMED back in `_copy_all` before the copy loop (`_put_back_originals`:
  asked again, rename + files row + `originals` row deleted + commit under
  `_ctrl_c_after`, its SHA-256 into `copied_keys` so `_retire_undone` retires
  the JXL); any failure leaves the kept file and copies from the source
  (`PUT BACK FAILED`). Never in the mirror. The write phase always READS the
  kept file (its digest, never the row's, goes to `copied_keys` and the files
  row) and a file at the TIFF's place is looked for first, whatever else failed
  (final review of rc9, SF-1/F7, `tests/test_rc9_final.py`). From the review of rc9
  (`AI_tools/261127_Opus_review_rc9.md`, `test_m1_*`/`test_s1_*`/`test_s2_*`/`test_s3_*`
  in `tests/test_rc9.py`): `_kept_original_proof(..., dest=, stored_rel=)` is no
  proof when a folder from the backup root to the kept file is a reparse point
  (`_dest_link`) or its `_real` path is not `_real(dest)` + stored_rel (M1: a
  junction into a source would make the rename MOVE a source file); a file that
  appeared at the TIFF's place (seen, or `FileExistsError` from the rename) is
  never replaced: the status gets `held`, `info["errors"]` (exit 1),
  `put_back_left` (S1); `_clear_put_backs` drops `from_original` of a put-back
  whose run folder this run deletes (expired, before the fit; chosen in the room
  chooser, then `needed` again: still not enough = exit 2 before deleting) (S2).
  `_Logger.log` writes `HH:MM:SS `
  before every line (the first with the date, `--- date ---` when the day
  changes; `_log_clock`, `_strip_log_times`; tests read logs through
  `conftest.latest_log`, which strips it). A multipage TIFF's `lossless` is
  `_group_lossless` of its pages. A rename refused as another device
  (`_cross_device`) switches `_convert_all` to the copy route for the rest of
  the run. `_forget_gone_not_converted` deletes `not_converted` rows of an
  unplanned file whose copy's source is proven gone (real run, no plan
  errors). `keep_old_file(..., why=)` (last, optional): what took the place
  when no JXL did (`_copy_as_is`). `_keep_tools` keeps photo-backup, jxl-photo
  and `KEEP_TOOLS_EXTRA` in `_photo_backup\tools` on every real run. jxl-photo
  always runs through `_run_jxlphoto` (`_jxlphoto_env`: `JXLPHOTO_LOG_DIR` =
  the conversion's own folder, its log copied to our `Logs\jxl-photo` by
  `_keep_jxlphoto_log` only when it failed, the restore's straight there;
  `JXLPHOTO_SETTINGS` empty = no settings overlay, JP-21;
  `JXLPHOTO_NO_UPDATE_CHECK`; `PYTHONPYCACHEPREFIX` = our `Logs\pycache`:
  never a `__pycache__` beside jxl-photo, JP-12); `_jxlphoto_said` puts
  jxl-photo's ERROR lines (else its last lines) in `CONVERT FAILED`; since rc4
  `_jxlphoto_argv` runs a command's own script as a module (`_JXLPHOTO_BOOT`,
  JP-19: its bytecode is kept, a start is 0.08 s instead of 0.3-0.5 s) and
  `jxl_photo.py` with `-B` only when that script is not there. **What
  photo-backup needs from jxl-photo is a contract,
  `docs/jxlphoto_contract.md` (仕様書, JP-1 to JP-26):**
  the two command lines live once, in `_jxlphoto_encode_args` and
  `_jxlphoto_decode_args`; `_jxlphoto_problem` refuses a jxl-photo older than
  `JXLPHOTO_MIN_VERSION` (2.31.2 since the release v0.14.0, after the contract test gave 26 of
  26 on jxl-photo's tag v2.31.2; 2.31.2-dev5 in rc13/rc14, JP-26; 2.31.2-dev2 in rc11/rc12, JP-25;
  `test_item4_the_release_step_cannot_forget_the_minimum` holds it there; 2.31.0 from rc8 to
  rc10: the release, its test versions refused; 2.31.0-rc3 refuses a `%` temp folder, JP-22; 2.31.0-rc1
  was the first that checks every page it encodes, JP-20; the restore passes its own `JXLPHOTO_RESTORE_MIN_VERSION`,
  2.30.0, so a backup comes back with the jxl-photo it keeps) or one that
  does not say its version; a `Tiff` profile without djxl on PATH
  (`_djxl_on_path`) is refused before reading, exit 2; each failure message
  names its item (`(JP-5)`). Asking jxl-photo something new = a new item in
  that page, a test in the contract test, its number in the message, and
  `JXLPHOTO_MIN_VERSION` raised to the first jxl-photo that passes (measured
  by running `tests/test_jxlphoto_contract.py` on jxl-photo's tags). The
  contract test runs only with `PHOTOBACKUP_JXLPHOTO` set (a real jxl-photo;
  numpy + tifffile; djxl on PATH). **v0.14.0-rc6:** `_work_dir_errors` refuses
  a `%` in the work folder's path (`_work_folder_name_problem` and `_work_root`
  too: JP-22, ExifTool reads a `%` in a file name as a format code);
  `_jxlphoto_said` adds the continuation lines under an ERROR line (cjxl's own
  message; no time) or argparse's `error:` line, at most
  `_JXLPHOTO_SAID_CHARS`, never the WARNING recap; a TIFF or JPEG that
  jxl-photo could not convert in `CONVERT_GIVE_UP_AFTER` runs in a row (catalog
  table `not_converted`, no new schema version; `_Catalog.record_not_converted`
  / `forget_not_converted`; same size, date, jxl-photo and settings) stays its
  copy as it is: `_not_converted_again` (`FileStatus.given_up`, `NOT CONVERTED
  AGAIN`, not a failure; `--retry-conversions` in the three scripts turns it
  off); `_remove_empty_work_parent` removes the empty `JXL_WORK_FOLDER` itself
  (`os.rmdir`, never a link); `_start_output` writes UTF-8 into a pipe or a
  file (unless `PYTHONIOENCODING` is set), and every script uses it. From the
  review before rc6 (`AI_tools/261122_Fable_review_rc6.md`,
  `tests/test_rc6_review.py`): a failure counts towards `CONVERT_GIVE_UP_AFTER`
  only with proof it is the file's — `_ConvertFailed.counts` (False: a source
  that cannot be read or changed meanwhile, a converter not started) and
  `_record_not_converted` at the end of `_convert_all`, only for a kind (JPEG,
  TIFF) this run converted at least one of (`NOT COUNTED` else); jxl-photo's
  temp folder stays under `_JXL_TEMP_MAX_CHARS` (240: Windows hangs a program
  whose TMP is 261+ characters when it starts a child) — `_work_dir_errors`
  / `_work_root` refuse a work folder that deep, the restore takes its own
  temp folder beside a deep target (since jxl-photo 2.31.0-rc4 jxl-photo
  refuses a TMP of 261+ itself, exit 2: contract item JP-24, a second guard
  that does not move the minimum); `_copy_as_is` retires the old copy in
  `before_final`, never before the copy; `_place_group(..., taken=)` refuses a
  page whose name is another planned file's or another source's JXL
  (`_Catalog.converted_source`); `_convert_status` makes our copy as it is of
  a changed source `ST_CHANGED` (with `replaces`; the mirror's review skips it
  in its changed loop, its "retire" item covers it); `_convert_all` logs one
  `TIMING conversions:` line (`_Conversion.seconds`, `_place_group(...,
  timing=)`).
  **v0.14.0-rc7 (jxl-photo's `--serve`, JP-23):** `JXLPHOTO_SERVE` (setting;
  `_serve_wanted(tool)`: the setting and `_JXLPHOTO_SERVE_SINCE`, 2.31.0-rc3)
  makes `_convert_all` build one `_JxlServers(jxlphoto, work_root)`: one
  `_JxlServer` (a process `<command> --serve <options>`, its folder
  `<work>\s<n>` with `temp\` and `stderr.txt`, jobs as JSON lines, one
  answer per job) per worker thread and command line (`threading.local`),
  started at the thread's first file; every conversion goes through
  `_jxlphoto_call(servers, ...)` -> `_JxlRun(returncode, said)` (a job's
  `error` is capped by `_cap_said`; without servers, or after
  `_ServeUnavailable`, one `_run_jxlphoto` per file as rc6). **A failed job
  ends its process** (`_JxlServer.run` closes it; the next file starts a new
  one), as does `_SERVE_JOBS_MAX` jobs; a timeout, a death or a wrong answer
  kills it (`_ConvertFailed`, `counts=False` for a wrong answer, JP-23); a
  failed job's part of the process's log goes to the conversion's `log\`
  (`_keep_log`), so `_keep_jxlphoto_log` keeps it as before; a process that
  does not start or speak the protocol sets `servers.unavailable`
  (`JXL-PHOTO SERVE NOT USED`, once; the rest runs one call per file; each
  thread closes its own processes at its next file) -- but not one ended by
  Ctrl+C while it started (`OSError`, stopping). A process that has ended is
  forgotten at once (`_JxlServers._forget` -> `_JxlServer.release`: its reader
  joined, its pipe closed, its folder removed): a long run starts one every
  `_SERVE_JOBS_MAX` files and one after each failed file (review before rc7,
  `AI_tools/261122_Claude_review_rc7.md`, `test_r1`-`test_r5`).
  `servers.close()` runs in `_convert_all`'s `finally`, before
  `_remove_work_root`; every process is in `_CONVERTERS`, so Ctrl+C ends them.
  `_jxl_timeout_s()` is the one place JXL_TIMEOUT_MIN becomes seconds (tests
  patch it). `_version_key` orders test versions dev < alpha < beta < rc
  (`dev` since rc11), then by their number (`2.31.0_beta4` < `2.31.0-rc1`,
  `2.31.2-dev1` < `2.31.2-dev2`; an unknown suffix is older than all). `_conversion_temp` is gone (a single call's temp folder is made in
  `_jxlphoto_call`). The fake (`tests/fake_jxlphoto.py`) has a serve mode and
  knobs (`FAKE_JXLPHOTO_SERVE`, `FAKE_JXLPHOTO_SERVE_PIDS`); a test of one
  call's own shape pins `JXLPHOTO_SERVE = False`, its serve counterpart is in
  `tests/test_rc7_serve.py`.
  **v0.14.0-rc10 (plan `AI_tools/261127_Opus_plan_resume.md`): pause and resume.** A normal real
  run that leaves work saves its plan right before `_copy_all` (`_save_plan`, `SAVE_RESUME_PLAN`):
  `CATALOG_FOLDER\RESUME_FILE`, gzip JSON lines — a header (kind, version, backup ID,
  `_plan_options`, `_plan_settings`: every UPPER_CASE global but `_RESUME_FREE_SETTINGS`,
  `plan_extra`: the manifest's and modes' SHA-256), one line per planned file (`o` + the
  PlannedFile when `_resume_open`, else `c` + its rel), a trailer — bound to the catalog by the
  `meta` rows `resume_plan` / `resume_plan_sha256`; a run that finishes its copy sets
  `resume_done` only for the plan it saved or resumed (`_mark_plan_done(..., plan_id)`; never the
  mirror, never another scope's plan: review of rc10, S1). `--resume`
  (`selective_backup.py`, `manifest_backup.py`; never the mirror) loads it instead of `plan_fn`
  (`_resume_load`: `_read_saved_plan` — any exception while parsing, a value of the wrong type,
  a NUL = `_PlanRefused`, never a traceback (S2) —, `_resume_mismatch` — the age from the
  header's `started_utc` (N4) —, `_resume_source_check` — one listing per source folder,
  `os.lstat` on a miss, a folder below a source that is a reparse point now is not read through
  (`_source_folder_link`, N5); changed, gone or unreadable = `RESUME LEFT`, not an error). The
  saved plan's read errors (header `plan_errors` + the first `_RESUME_ERROR_LINES` as `errors`)
  become the resumed plan's `errors` (+ `Plan.errors_not_listed`): the summary's `Errors:`,
  exit 1, as the run that planned (M1). The resume hint goes BEFORE `STOPPED_SAYING` (S3). A
  link, junction or folder at the plan's temp name is never deleted: the plan is not saved (N1).
  A resume computes every open file's status again (`_file_statuses` on that subset), passes
  `planned_keys` (every saved rel) to `_undo_groups` and `_convert_all`, re-asks the binding on
  the write connection (`_resume_bound`) and leaves out what needs a fresh listing or deletes:
  put-back, moves, orphans (`--move-orphans` refused), expired / room / 0-day deletions
  (`_SetAside({})`), `--adopt-by-hash` (refused), `_forget_gone_not_converted`. `_convert_all`
  commits after a placed group once `CONVERT_COMMIT_S` passed (the hard kill of 26–27/11 lost the
  rows of 45 groups with the every-50 cadence). `_run_backup` logs one `TIMING before the copy:`
  line.
  **v0.14.0-rc11 (round PB-1, plan `_AI_tools/photo-backup/261218_photo_backup_plan.md`): JP-25
  and the export selection.** `_encode_one`, after every other proof, collects the
  `jxlphoto-leftout:<kind>:<what>` marks of every page (`_leftout`) and the serve answer's
  `not_perfect` class `picture_left_out` (`_JxlRun.not_perfect`, kept only when it is a list
  of objects; a single call has none; a `metadata_left_out` entry without a mark is for the
  report only, fix pass m1): any of them returns the
  `_Conversion` with `left_out`, and `_convert_all`'s `finish` hands it to `_keep_as_tiff`
  instead of `_place_group`: `KEPT AS TIFF ... (JP-25)` + `_copy_as_is` (a current copy is
  adopted, never retired; `--reconvert-older`'s old group leaves only after the copy) + a
  `not_converted` row whose reason starts with `_KEPT_AS_TIFF_REASON`, written AND committed
  before the copy (fix pass B3; dropped again when the run stops before a current copy is
  there); `_finish_kept_as_tiff` (after `_not_converted_again`) turns a TIFF with such a row
  whose old JXL group is still in the catalog into a `reconvert` (or, without jxl-photo,
  drops its `replaces`): never the TIFF to originals\ for a flattened JXL; not a failure (exit 0;
  `info["kept_as_tiff"]`, and it counts as a TIFF converted for `_record_not_converted`).
  `_not_converted_again` gives such a row up at once (`FileStatus.kept_as_tiff`, `KEPT AS TIFF
  AGAIN`), whatever `CONVERT_GIVE_UP_AFTER` says; size/date, tool, settings or
  `--retry-conversions` try again. Any mark kind counts from a TIFF: `picture` or unknown
  (`_leaves_picture_out`, fail closed) and `metadata` (the owner's answer (b)). In
  `_apply_formats` (a>b>c only) a `*_jxlphoto-error.jxl` (`_is_jxlphoto_error_name`) is never a
  format of the photo (`Stats.jxlphoto_error_skipped`, a "Not copied" row) -- unless nothing
  else of the photo is chosen: then it is copied and the photo stays exported
  (`Stats.jxlphoto_error_copied`; fix pass B1: else its RAW was left out); a chosen JXL with
  any `jxlphoto-leftout:` mark (`_Planner._left_out`, cached in `role_cache`; fix
  pass B2) brings the TIFF of its name in its folder, else every TIFF of the photo
  (`_originals_with_jxl`, `Stats.leftout_tiffs`, planned; since rc13, PB-F item 6: every TIFF of
  the photo whenever any chosen JXL is marked, none else -- a TIFF beside an UNMARKED JXL stays
  out, the A3b/H2 limit written in `docs/how_it_selects.md`). The fake reads a real TIFF's tags
  (37724 picture, 50740 metadata, a private tag over `FAKE_JXLPHOTO_TAG_MAX`) and
  `LEFTOUT=` / `PAGE<n>_LEFTOUT=` / `NOTPERFECT=` in synthetic bytes; `FAKE_JXLPHOTO_NO_LEFTOUT`
  plays a jxl-photo without the mark; its serve answer has one `not_perfect` entry per finding.
  Tests: `tests/test_pb1_jp25.py`, `tests/test_pb1_checker_repro.py` (the checker's repros).
  **v0.14.0-rc12 (round PB-1b, the six minors of PB-1's check):** a placed TIFF JXL whose
  serve answer still names entries (`_Conversion.notes`: no mark, no `picture_left_out`) logs
  `NOT PERFECT (report only) <rel>: <class>: <reason>` once per file and counts it
  (`info["not_perfect"]`, summary `JXL kept with a note of jxl-photo`); `_keep_as_tiff` commits
  at its end, `_convert_all`'s `finish` commits at once after a TIFF with `old_outputs` or
  `replaces` (JPEGs keep the cadence), its wait loop commits what finished once
  `CONVERT_COMMIT_S` passed (`progress["dirty"]`: the next file may be a slow TIFF), and
  `_copy_without_conversion` commits after a file with `old_outputs`/`replaces`: a kill **after
  a finished file** never leaves a committed catalog naming a file that has left (the restore's
  MISSING_IN_BACKUP); inside one file `_copy_as_is` commits the copy's row before the old
  group's pages leave (rc13, m2): a kill there leaves the copy AND the old group's rows (rc14:
  the restore pairs them); the next run mends;
  `KEPT AS TIFF UNFINISHED` makes no claim about a TIFF copy; in `_apply_formats` an error JXL
  with an unmatched key (`?<stem>`) meets the chosen key of its name without
  `_jxlphoto-error`. Tests: `tests/test_pb1b.py` (with the checker's stops at either kept TIFF
  and every combination of one photo's exports).
  **v0.14.0-rc14 (round PB-2a, plan `_AI_tools/photo-backup/261222_PB2_plan.md`, its tables
  3.1, 4.1 and 5 are the spec; tests `tests/test_pb2a.py`, one per row).** (m1) the restore:
  `_pair_versions` pairs a plain copy with a JXL group that would land at the same target:
  same bytes (`source_sha256`; a row without a hash is read) -> the copy, `NOT_NEEDED`; two
  versions -> `_recorded_last` (`copied_at`, then the source's date, then the copy;
  `_Catalog.adopt` writes `copied_at` = now for a new or refreshed row, since what a run
  adopts is like the source; `--verify full` adopts unlike files too, so without a date),
  `OTHER_VERSION`, exit 1; a first choice that fails gives way to the second (`settle`), both
  named. Never "always the plain copy": a changed TIFF converted while its old copy was held
  open is newer as JXL. (m3) `_settle_groups`: a group whose files are not its rows' (gone with
  proof, `_group_file_state`; another size; another date AND other bytes) is `broken`: made
  again without `--update-changed`, never "the old JXL stays" (`_old_group_whole`), what is
  gone never counted or retired (`gone`); a date alone goes to the row (`redate`,
  `_Catalog.set_mtime`); unaskable = not broken. A healthy group is never read.
  `_place_group` commits when it set an old group aside, before anything else happens; not for
  `replaces` alone (a migration keeps its cadence). (m-a) a copy current under `--no-convert`
  is adopted when it has no row (`as_is_current`), and that loop commits every
  `CONVERT_COMMIT_S`.
  **v0.14.0 (round PB-2b, same plan, section 6; tests `tests/test_pb2b.py`).** (6.1)
  `_originals_with_jxl`: a photo with no TIFF in `rest` whose chosen JXL has a `picture` or
  unknown mark brings its JPEG and PNG (a `metadata` mark alone: none). (6.2) the restore
  never decodes a TIFF's JXL with a jxl-photo older than its `tool` (`_made_by`; a tool with no
  version and a JPEG ask for nothing): `_find_jxlphoto(..., needed)` takes the newest `tool`
  of the TIFF groups to decode now (after `_pair_versions`; no second choice, no kept
  original), `program_for` answers per group, again right before a decode. (6.3)
  `captureone_backup.py`: a restore to the real places, `--force` and `--revert-last` (not
  `--to`, not `--dry-run`) refuse in a process of a Windows package (`_package_name`,
  `_refused_in_a_package`, exit 2 before any write); after one, `_warn_private_copies` looks
  for Capture One folders in `Packages\*\LocalCache\Local` (named, exit 1; only looks).
  `conftest.py` answers "no package" for every test. (2b-4) `_clear_left_rows` (after
  `_adopt_rows`, and again after `_copy_all`; plain, `--no-convert`, resume and mirror; never a
  dry-run, a verify or a restore) deletes the files row of a plain copy whose JXL replaced it in
  a run stopped before its commit: only when the copy is `_proven_absent` (not found AND its
  own folder listed without the name) and `_group_lacks` nothing (every page there, READ, its
  row's bytes, made from the row's SHA-256; a TIFF: by a jxl-photo that writes the JP-25 mark;
  never a JP-25/26 file). A row without a SHA-256 stays. Nothing else clears a row without a
  file; the state table (S1-S22) is in the round's coder report, one test per row.
  **v0.14.0-rc13 (round PB-F, plan `_AI_tools/photo-backup/261219_PBF_plan.md`): the last
  round before v0.14.0.** (m2) `_copy_as_is` commits after the copy's row when the status has
  `old_outputs`, before the old group's pages leave. (m4) the kill sentences of
  `docs/reruns_and_moves.md` and above; the m1 limitation in `docs/tiff_to_jxl.md`. (item 5,
  JP-26) a file jxl-photo 2.31.2-dev5+ leaves out on purpose (an original it copied beside a
  JXL, `--on-imperfect complete`): `_jxlphoto_call(..., summary=True)` (only `_encode_one` and
  `_transcode_one`; only a single call) adds `--summary-json`, `_jxlphoto_summary` reads its
  `##JXLSUM## ` line into `_JxlRun.summary` (read only for JP-26: JP-25 and the notes read
  `not_perfect`, the serve answer), `_jxlphoto_said` drops that line; `_left_out_on_purpose`
  (the version gate `_JXLPHOTO_LEFT_OUT_SINCE` first; `class` `safety_gate`, `action` `left out
  of the run`, `file` = the input, normcase) -> `_left_out_conversion`: no JXL =
  `_Conversion.jxlphoto_left_out`, a JXL too = `_ConvertFailed (JP-26)`; `finish` hands it to
  `_keep_left_out` (`LEFT OUT BY JXL-PHOTO`, `_keep_with_row`: the core it shares with
  `_keep_as_tiff`; `_LEFT_OUT_REASON` row; `info["left_out"]`, never `failed`/`errors`/
  `failures`, never proof for `_record_not_converted`); `_not_converted_again` gives a JP-26 row
  up at once (`FileStatus.left_out_by_jxlphoto`, `LEFT OUT BY JXL-PHOTO AGAIN`, its own "This
  run" row); `_finish_kept_as_tiff` takes a JP-26 row too (`LEFT OUT BY JXL-PHOTO UNFINISHED`).
  The fake: `FAKE_JXLPHOTO_LEFT_OUT`, `_LEFT_OUT_SILENT`, `_LEFT_OUT_AS`, `--summary-json`.
  (item 6) `_originals_with_jxl` (`_tiffs_with_jxl` until rc14): every TIFF of the photo when any chosen JXL is marked. (item 4)
  `JXLPHOTO_MIN_VERSION` 2.31.2-dev5 (rc13); `_adopt_rows` also adopts the copy of a given-up
  TIFF/JPEG (a kill after a JP-25/26 copy took its name, before its files row: the
  not_converted row is committed first; found by the coder's attack on item 5, rc11's B3
  already had it). Tests: `tests/test_pbf.py`, the contract's
  `test_jp26_a_file_left_out_on_purpose_says_so`.
  **v0.14.1 (round PB-3a, plan `_AI_tools/photo-backup/261222_PB3_plan.md`, its tables are the
  spec; tests `tests/test_pb3a_*.py`, one per row, helpers in `tests/pb3a_kit.py`).** (5) the last
  step of a copy, `_land_temp`. (6) `_plain_state` / `_settle_groups`: a plain copy that is not its
  row's is `broken` (copied again without a question), one with another date is read
  (`CHECK_MAX_GB` a run; what is not read is `unread` and trusted by nothing; a dry run counts plain
  copies and reads JXL up to `CHECK_DRY_RUN_GB`) and gets its date back (`dated`, `_put_dates_back`). `verify` and
  `captureone_backup.py` call `_file_statuses` without rows: the source only, as before. (4) the
  question: `_changed_facts`, `_ask_changed`, `_write_changed_report` (the menu asks with the
  lines the backend wrote). (7) `restore_backup._find_unrecorded`; `--verify full` adopts nothing
  before it has proven it. (8) `_jxl_state`: a JXL pushes its TIFF out only when known whole;
  `_LATER_KINDS` and `_may_be_original` are looked at second and never make a session.
  **Round PB-3b (table "A x C" in `_AI_tools/photo-backup/261222_PB3b_coder_report.md` is the spec;
  `tests/test_pb3b_*.py`).** `_quiet_edits`, after `_settle_groups` and before anything trusts
  UP_TO_DATE: the change time of the source's folder listing says which files of the recorded size
  to read, the SHA-256 decides. `source_seen` in the catalog (no schema change) = "with this change
  time the source had these bytes", two per file (two disks that take turns; no volume number:
  `st_dev` differs between Python versions). Rules: never "later than", only "not noted"
  (Windows' copies keep the change time); never `verified_at` as proof (a verify records it for a
  sound copy of an edited source); a note only for bytes that were read, or when nothing wrote since
  the copy (`_nothing_since`, 26 h); the notes of a photo that is being replaced go BEFORE the copy,
  but for the one of the RECORDED bytes; a dry run writes none. `quiet` = other bytes under the recorded date: `_undated_allowed`, never by an
  answer given for later (`--changed always` is what the menu sends for those; the names a person
  saw go by `--allow-undated @FILE`, because the copy step reads more than the dry run).
  `follow` / `_follow_source` = a new date, the same bytes: rows first, then the copy's date.
  `_clear_moved_rows` = the row of a move that a hard stop cut.
  **After the check of PB-3a:** a file kept as JXL can have its newest sound version in its PLAIN copy
  (`by_copy` in `_convert_status`: the group broken, or older than the copy): then the copy's row is
  what the source is compared with, before `broken` is looked at. Such a copy with another date is
  read like any plain one (`_settle_copies`).
  **After the check of PB-3b (rc3; `tests/test_pb3b_fix.py`, table of every writer of a row in
  `_AI_tools/photo-backup/261223_PB3b_fix_report.md`). THE RULE: `files.sha256` and `copied_at` say
  what was READ. No path clears, replaces or renews them unless the bytes were read or copied in
  that run.** `exiftool -P` puts a date back 0.1 to 2.2 microseconds beside: `_Catalog.adopt` cleared
  the SHA-256 for that, and the edit was never read again, exit 0 (all made files of the suite had whole
  seconds: `WHEN` has a fraction now, `edit()` writes the date beside). So: `adopt` clears one only when the SIZE differs;
  a file like its source whose row is of another date or size is read, both sides
  (`_settle_row`, kind "row" of `_choose_reading`, `reread`), its note in the same commit;
  `note_source` never pushes out the note of the recorded bytes ((0, SHA-256) stands for one that
  was never there), because without any `_nothing_since` vouches for an edit with an old change time;
  `_clear_moved_rows` keeps the old row's `copied_at` (the copy was read there, not the source);
  "the same bytes" of a new date is said only after the backup's copy was read too
  (`_copies_to_read`); a JXL and a plain copy of one file can have the same source size and date and be
  of two versions (`twins` in `_quiet_edits`): the JXL retires no copy until the source was read;
  `captureone_backup._row_read_again`. A conversion that fails while the work disk
  is short of room (`_short_of_room`) never counts towards `CONVERT_GIVE_UP_AFTER`.
  **The release step of v0.14.1** (`_AI_tools/photo-backup/261223_v0141_release_step_report.md`): words, and
  the count of `captureone_backup.py` (`copied`: `failed` also holds copies that could not be read again).
  **Round PB-3c** (`261223_PB3c_report.md` there, with its tables; `tests/test_pb3c.py`): `_copy_as_is` leaves a row
  that `_settle_row` could not compare (`row_stays`); the three kinds of `_choose_reading` take turns, and in the kind
  "row" those of another size go first (`adopt` clears their SHA-256 past the limit); `_clear_left_rows` also
  lets the row go of a copy whose JXL is of ANOTHER version, when that JXL is the source's as it is now and the row's
  bytes are read in a store (`_replaced_by_another`, `_kept_in_a_store`; never on a guess: the row is then
  the only trace of that version). **`files.source_path` stays the place a file was COPIED from, on purpose**: with
  the new place there, a photo deleted from a library that has moved turns from `other_source` (kept) to
  `source_missing`, and `--move-orphans` and the mirror take it out (`docs/reruns_and_moves.md` promises
  that they do not). `--verify` checks such a file where its plan finds it (`_found_elsewhere`; nothing is written). **CPU time is measured without `PYTHONDONTWRITEBYTECODE`**: with it,
  `_mirror_stores` compiles `selective_backup.py` a second time in every run, and the size of the script
  looks like a slower run.
  **v0.14.2 (round "mend", plan `_AI_tools/photo-backup/261228_window_plan.md` section 2, state table and
  decisions in `261228_mend_report.md`; `tests/test_mend.py`, one test per row).** Every real run notes how it
  takes each file: `PlannedFile.came` (`_CAME_*`, set where `_Planner` adds it; with the width of the line:
  `wide:raw_or_jpeg`), written by `_note_came` before the first copy (catalog table `came_as`, by the file's own
  name `_own_rel`; no schema change). A note (`_Came`) keeps three things apart: `how` the last run took it, whether it
  ever came whole (`once`), whether it is `held` because its shoot lost its exports. **One word for all three was the
  fault of the first pass**: in a `+` line `once` decides, in the others `how`. `_Lines.why` is the one place that says
  why a file is not selected (`_OUT_*`), for the note and for the mirror; `args.line_rules` are the lines' rules.
  `_Catalog.came_known`: meta `came_at` = `updated_at`, else an older program wrote in between
  and only "whole" and "held" count. `Plan.sessions` = what the exports of each folder
  choose today. `_renamed_places` (needs `Plan.listed`, which `_run_backup` drops before the copy): a source gone from
  its place while its name, size and date lie at one that is not planned, or its size, ending and exact date under another
  name, is `renamed`, never `source_missing`. A name the backup knows says nothing by itself: only a row with THIS file's
  size and date is its copy (numbered anew, new names fall on old ones), and a planned file that waits for an
  answer (`_will_copy` false) is not taken. A place among the rejects of another shoot counts only when there is no other.
  `args.gone_lines` (listed folders that are gone): their backup is `line_gone`, out of the moves and out of
  `--total`, exit 1; new files that such a backup holds wait (`_wait_for_the_manifest`). What was said is remembered in
  the catalog's meta (`said_*`): in full when new, else one sentence. `Plan.chosen_alone` / `_chosen_alone_text` is a hint: it never changes the plan.
  **v0.14.3 (state table `_AI_tools/photo-backup/261229_mend4_table.md`; `tests/test_mend4.py`, one test per row).
  What was not asked, could not be read, or could not be told apart stays, and the log says so.** One gate before the
  mirror's trash and `orphans\`: `_orphan_reason` lets a row be `source_missing` only when `proof[key] == ""`; else it is
  `unproven`. Never add a second way round it, and never let a name, a limit or an error count as an answer. `proof` comes from
  `_Elsewhere` (called by `_renamed_places`): every file with the photo's ending that has no copy of its own (`own`: the
  same place, size and date, and another size than the photo) is asked for its `_sketch`: marks of the picture from four
  blocks at a power of two from the beginning and the end of the file, so that what a program writes before or behind the
  picture changes few of them. `_ask` goes once over the files against an index of the photos (never all with all).
  `_Answers` (`_photo_backup\asked.sqlite`) remembers them; a run that stops before it changes the backup writes it only when the
  asking took longer than `_ASK_KEEP_S`. `_by_name` only keeps a copy. Only the same bytes, or a place beside its photo, end the search
  at a file this run copies (`coming`); the same picture there is `likely`: a retouched version looks the same. A place among
  rejects counts when nothing was left to ask. A plain backup has no `proof` (None) and asks nothing. A JXL has other bytes than its photo: `_look_at_photo`
  notes the sketch when it is made. Nothing else is remembered: each night must find the same again.
- `manifest_backup.py` — per-folder modes, read from `backup_manifest.csv`
  (gitignored; `backup_manifest.example.csv` is versioned) and
  `backup_modes.csv` (versioned, UTF-8; `--modes` reads another). The code
  never names a mode, `_OUTTAKES` or `RAW SCANS`: those are settings of the
  CSV. It builds one `selective_backup._Planner` per manifest line (with
  `FolderRules`, the most specific line first) and hands the joined `Plan` to
  `selective_backup._run_backup(..., plan_fn=...)` — the copy, catalog, space
  check, versions, moves and orphans are the selective backup's own.
  `--analyze` plans every mode through the same `_Planner` and writes
  `<stamp>_analysis.csv`. `--verify` hands the same joined plan to
  `selective_backup._run_verify(..., plan_fn=...)`: only the manifest knows
  what each line selects. Never duplicate a copy or catalog routine here.
- `mirror_backup.py` — the mirror (v0.14.0): the backup follows a manifest
  (or `--source`): what changed is replaced, what is gone is removed, through
  a trash. It hands `selective_backup._run_backup(..., plan_fn=...,
  mirror=MirrorJob)` the same joined plan as `manifest_backup.py`; the job is
  called at fixed points (`review` before the summary, `space_lines` /
  `free_space`, `confirm`, `proceed_prompt`, `remove` before the copy,
  `old_copy` per changed file, `finish`). All of its policy lives in this
  script; `selective_backup.py` only has the call points and the parameters
  `listings=` (`_file_statuses`), `keep_old=` (`_handle_old_copy`),
  `old_copy=` (`_copy_all`), `freed=` (`_summary_lines`) — `None`/`0` = the
  normal backup, unchanged. Its lock functions are a deliberate copy of
  `mobile_backup.py` 0.1.4's (that script stays independent). The manifest's
  optional `Mirror` column (`disk`/`selection`) is read by
  `manifest_backup.read_manifest` and ignored by `manifest_backup.py` itself.
  Its screen: the verdict first, the mirror's box last (right above the
  question), tables label | files | size, concrete dates, the trash folder
  always printed; keep it that way (the owner reads it under pressure). The
  menu runs it ONCE, without `--yes`: the mirror asks with the numbers of the
  run that changes the backup (v0.14.0-rc2, finding 5 of the rc1 review; never
  a dry-run confirmed in the menu and then `--yes`). `keep_old_file` is its
  home for an old JXL group or a TIFF copy a JXL replaces: ours (a row, or no
  row and still the source TIFF's size and date: `adoptable`) to the trash,
  anything else to `versions\`.
- `photo_backup.py` — interactive menu + presets (`--run-preset`). It
  never copies by itself: it builds an argv and runs `selective_backup.py` (or
  `restore_backup.py`, via `run_restore`) as a child process (`run_backend`).
  It reads the backend's defaults by importing
  it (`_setting`) and always passes every selection option explicitly — a
  default repeated as a literal in the menu would silently override the
  owner's edit of `selective_backup.py` (the bug class of jxl-photo round 43).
  Its own settings (`CONFIG_PATH`, `VERIFY_MODE`, `MAX_ONLY_CHARS`,
  `FORMAT_ALTERNATIVES`, `RESTORE`, ...) are at its top; tests set
  `CONFIG_PATH` to a temp file. Every setting at the top of every script is
  named in its docs (`README.md` + `docs/`, or `README_mobile_backup.md`):
  `tests/test_docs.py::test_docs_cover_the_settings` (v0.13.2), with
  `NOT_SETTINGS` for the constants that are not settings. Since 261126
  (keep-days) `[9] Backup space` runs `--space-report`, `[4] Settings` keeps the
  five *_KEEP_DAYS per computer (`_KEEP_DAYS`, config keys `versions_keep_days`,
  ...), and `_run_child` passes them to every backup, manifest (not a verify or
  an analysis) and mirror run: this computer's value, else the script's setting.
- `restore_backup.py` — restores files out of a backup (`--to` /
  `--to-original`). A `%` in the restore's folder next to the target gives
  jxl-photo a temp folder of its own in the system's temp folder (`pbrestore_`,
  JP-22, removed after; refused when that one has a `%` too or is inside the
  backup); so does a work folder of 240+ characters (`_JXL_TEMP_MAX_CHARS`).
  The groups' results reach the main thread through a queue fed by
  `add_done_callback` (rc6 review, S2: no scan of every pending future per
  item). The menu's "try them again" is a marker file beside its config
  (`photo_backup._retry_marker`), never a config key: the menu writes its
  config from memory; so is "make them again" (`_reconvert_marker`,
  `--reconvert-older`). Both go only to a run that backs up (never one with an
  option of `_NOT_A_BACKUP`: `--verify`, `--analyze`, `--show-trash`,
  `--empty-trash`) and are spent only by one that really ran (no dry-run,
  exit 0 or 1). A backend may import the catalog and the copier from
  `selective_backup.py` (`import selective_backup as sb`); never duplicate
  the catalog format or the copy routine — they exist once. A TIFF or JPEG
  kept as JXL is one entry (`_JxlGroup`): its JXL files are copied (hash
  checked) under jxl-photo's own names into a folder of the restore NEXT TO THE
  TARGET, decoded there (TIFF: `_jxlphoto_decode_args`, `RESTORED_FROM_JXL`;
  JPEG: `_jxlphoto_rebuild_args`, and the rebuilt file must have the catalog's
  `source_sha256` → `RESTORED`, else `ERROR (JP-16)`), and the one file takes the
  target's name with `_rename_no_clobber`. Since rc4 a JPEG with djxl skips the
  copy: `_rebuild_jpeg_with_djxl` reads its JXL once from the backup (size and
  catalog SHA-256 checked), rebuilds it in memory (JP-18) and writes it next to
  the target; a JPEG needs no jxl-photo then (`NEEDS_JXLPHOTO` only without
  both). The groups run on two pools (`_run_group`: every error a status;
  JPEG `_jxl_workers()`, TIFF `_jxl_tiff_workers()`), their results kept by
  index, while the plain copies go on in order on the main thread; Ctrl+C
  cancels what has not started and writes the CSV. `--convert-back all|lossless|none`
  (v0.14.0-rc3; `--keep-jxl` = none): `lossless` brings back a group only when
  its `lossless` flag is 1 (every JPEG; a TIFF per JP-17), the others are
  restored as their JXL (`RESTORED_AS_JXL`). `_find_jxlphoto` falls back to
  the newest jxl-photo kept in the backup. **v0.14.0-rc9:** a TIFF group whose
  copy is kept in `originals\` with proof (`_kept_original`: the catalog's
  `originals` row read only, a plain file with its size, SHA-256 = the group's
  `source_sha256`: the row's, else read; the newest) is restored as that file
  (`_restore_original`, `_copy_file` with `expected_sha256`, `no_clobber`):
  `RESTORED_ORIGINAL`, no jxl-photo (`NEEDS_JXLPHOTO` never for it), also with
  `--convert-back lossless`; a copy that turns out other bytes falls back to
  decoding (`ORIGINAL NOT USED`, `_JxlGroup.fallback`) -- but a lossy group
  under `--convert-back lossless` never: its JXL files are restored as they are
  (`restore_members_as_jxl` -> `copy_plain`, `RESTORED_AS_JXL`; the 2nd+ rows in
  `extra_results`; review of rc9, S3). `_JxlGroup.lossless`
  is `sb._group_lossless` of every page's row.
  **v0.14.0-rc7:** the restore starts `sb._JxlServers` (root `pbrestore_serve_`
  in the system's temp folder, `log_dir` = `Logs\jxl-photo`) when a TIFF (or a
  JPEG without djxl) needs jxl-photo and `sb._serve_wanted` says the jxl-photo
  serves (the system's temp folder must have no `%`, be short and be outside the
  backup: else one call per file, logged); `_restore_group(..., servers=)` goes
  through `sb._jxlphoto_call`; the servers are closed and the folder removed in
  `_main`'s `finally`. A JPEG rebuilt by djxl (P5) makes no work folder: `work`
  is the one file `_rebuild_jpeg_with_djxl` creates (`open(..., "xb")`: a file
  already there is someone else's, `ERROR`, left alone) and renames to the
  target; it removes that file, and only that one, when the rename did not
  happen.
- `captureone_backup.py` — keeps what Capture One itself holds (profiles,
  styles, defaults, ...) in `<dest>\_captureone`, a backup root with its own
  catalog, so `selective_backup.py`'s orphan logic never sees those rows. Rows
  are `<label>\<rest>` and the restore resolves the label on the CURRENT
  machine (a new PC has another user name). Numbered folders change with
  Capture One versions (`Styles50`, `Recipes165`): never name one exactly,
  use the `*` patterns in its settings. Login data, cookies and the licence
  stay out. `RESTORE_CAPTUREONE.cmd` is generated into the backup for a PC
  without Python: robocopy `/XC /XN /XO` only, no `call` and no `( )` block
  around a path (both break on `%`/`)` in the backup's path). Tests point
  `PHOTOBACKUP_C1_*` (conftest) away from the real Capture One folders.
  `--force` is the ONE path that replaces a target file: the current file is
  copied to `%LOCALAPPDATA%\CaptureOne_old\old_<time>` and journaled before an
  atomic swap, with Capture One known to be closed (cannot tell = refuse).
  Without a catalog hash, a file is not replaced. Factory profiles need
  `--force-installed`; a monitor calibration (`mntr` + `vcgt`, or a file that
  cannot be read as ICC) never. `--revert-last` picks only `old_*` not ending
  in `_not`; its own snapshots are `revert_old_*`, same journal format.
  The old copy of a changed file keeps its name until the new one is on the
  disk: the backup uses `selective_backup._handle_old_copy` / `before_final`,
  never a routine of its own. `--force` journals `added` only after its copy
  of that file succeeded (a target that appears meanwhile is someone else's and
  `--revert-last` must never take it out); `--revert-last` does the same. A
  catalog row without a hash is filled by `--verify` only from a source with the
  row's size and date (`HASH_FILLED`), and its restore checks the size
  (`RESTORED_UNVERIFIED`). v0.13.1: the `.cmd` and the map are written from the
  catalog's rows (what the backup holds), never from this run's plan alone; the
  `.cmd` has `/XF *` + `TEMP_SUFFIX` on every robocopy line and gives
  `ELEVATED_ARGUMENT` to the instance it elevates. The journal records each
  file's absolute `target`; `--revert-last` undoes it there only when
  `_journal_target_problem` accepts it (v0.13.2, T3 of the 261112 sweep: the
  journal lives where any program of the user writes, and the revert may run as
  administrator): this run's root of the label, or for `Installed` an
  `INSTALL_DATA_FOLDERS` folder of an install folder (this run's, or one
  holding the program or every data folder: N10), and the real path of the
  target is its root's real path + rest (no link below the root). One bad line
  = exit 2, nothing changed; targets outside this run's roots are listed before
  the question. `_Snapshot._open` creates the journal with the `old_` folder:
  the newest `old_*` is always the one judged (`_last_snapshot` no longer skips
  one without a journal); no journal or an empty one = exit 2 ("Nothing to
  undo"; rename it `_not` to reach the previous one). A read-only target is
  made writable only in `before_final` (`_writable_before_swap`), after the
  current file is in the snapshot. Links are listed in `plan.links` and
  reported, except where `_walk` would not go anyway (`_link_left_out`); what
  could not be read is in `plan.unread` and is never "gone". The overlap checks
  (backup × Capture One folders, `--to` × backup) use `sb._overlaps`. The
  dry-run checks an existing catalog read-only (`_catalog_problem`). The map
  and the `.cmd` go through `_write_ours` (the `.cmd` first; an `OSError` is a
  message + exit 1, never a traceback after the copy). The backup's statuses
  come from `sb._file_statuses`; its copy stays one `sb._copy_file` per file
  (`test_n8_*` injects failures there; batching was left out on purpose).
- `mobile_backup.py` — mirrors the `JXL_mobile` folders to another disk as
  one album per event, numbered in shot order (exiftool); its own version
  (`0.1.x`) and its own README (`README_mobile_backup.md`). It is the one
  script that deletes on its destination: see its safety rule below. It saves
  its state right after the renames and every `STATE_SAVE_EVERY` copies, holds
  `run.lock` in its state folder while it runs, and keeps `state.json.bak` (the
  state of the last finished run).

## Safety rules (these are the product)
- **The source is READ-ONLY.** No code path may open a source file for
  writing, rename, delete, touch or set attributes on anything under a
  `--source`. Tests snapshot the source tree (path, size, mtime, hash) before
  and after every run and must find it identical. A destination is compared
  with every source as typed AND where it really is (`_overlaps`, with
  `os.path.realpath` through `_real`; v0.13.2): a junction, a symbolic link or
  a `subst` letter cannot lead the backup into a source. Use `_overlaps` for
  every such safety check (also restore target × backup); `_is_under` stays
  string-only for the catalog's own paths.
- **What the backup sets aside, and the only deletions of the normal backup
  (261126, keep-days).** Three kinds leave the backup's tree, each into a run
  folder `CATALOG_FOLDER\<store>\<stamp>\<rel>`: `versions` (the old copy of a
  changed file, a JXL group undone or made again, the JXL of an older version;
  `versions\` / `VERSIONS_KEEP_DAYS`, the mirror's `trash_versions\` /
  `MIRROR_VERSIONS_KEEP_DAYS`), `originals` (a TIFF copy its JXL replaced:
  `replaces`; `ORIGINALS_FOLDER` / `ORIGINALS_KEEP_DAYS`, the mirror's
  `trash_originals\` / `MIRROR_ORIGINALS_KEEP_DAYS`; one row each in the
  catalog's `originals` table, written with the move, removed with the file,
  checked by `_first_unsafe_rel`) and, mirror only, `removed` (`trash\` /
  `MIRROR_KEEP_DAYS`). A *_KEEP_DAYS is N (the first real run on or after the
  run's day + N deletes it), `0` (deleted at once, after the typed number) or
  `None`/`never` (only when space is short); anything else is exit 2 before
  reading (`_store_settings_errors`, `_keep_days_arg`). The normal backup
  deletes only (a) a run folder of `versions\` or `originals\` past its days
  (`_expired_runs`; TIFF copies a JXL replaced before v0.14.0-rc9 were set
  aside in `versions\` and follow `VERSIONS_KEEP_DAYS`), (b) what a person chose when space was short (`_room_options` /
  `_choose_room`, then `_typed_confirmation` of the total), (c) with a
  *_KEEP_DAYS of 0, a file at the moment it would be set aside (`_SetAside`)
  and the run folders already in that store (`_zero_day_runs`; the mirror's
  `zero_runs`), after the typed number (SF1) and never more files of a kind
  than were counted and typed (`_SetAside.left`; the mirror's `typed` /
  `_delete_now`): the typed number is an upper bound, anything more is moved
  (final review 261126, MF1/SF3; `_copy_as_is` retires a TIFF `replaces` copy
  as `originals`, the kind `_set_aside_counts` counted, converted or not), (d) a JPEG copy its proven JXL
  gives back byte for byte (`_retire_replaced`: the copy itself read, its
  SHA-256 = the group's `source_sha256`, and its row does not say other bytes;
  SF5). After deleting what the space check counted on, the disk is asked again
  (`_fits_now`; the mirror after `remove()`, minus `freed_during_copy()`): not
  enough = exit 2 before the first byte (MF2); a mirror that removed files
  first shows its box (`finish(..., stopped=)`, `MIRROR STOPPED`; SF2). A
  catalog that cannot be written in `_purge_store_run` sets
  `_Catalog.write_failed`: that deletion stops, no further run folder is
  purged, exit 1, never a traceback (SF6); the mirror's `remove()` then
  removes nothing (`catalog_failed`) and `_run_backup` shows its box
  (`finish(..., stopped=, todo=)`, `MIRROR STOPPED`; final review, SF2). Never in a dry-run, `--verify` or `--analyze`; never
  without a person for (b)/(c) (`--yes` leaves those files, `_leave_deletes`, exit 1, since v0.14.1: the new
  ones are copied; in the mirror it stops, exit 2, nothing changed; the
  mirror: `--unattended`); never through a link (`_store_problem` over every
  folder of `CATALOG_FOLDER` a real run writes into, before the first byte: the
  stores, `ORPHANS_FOLDER` with `--move-orphans`, `TOOLS_FOLDER` with
  `KEEP_TOOLS_IN_BACKUP` (`store_stop`, exit 2); the mirror's
  `_trash_problem(dest, written=True)` / `_written_folders`: its trash folders,
  `versions\`, `tools\`; final review, SF1); only folders named like a
  stamp (`_STAMP_NAME`: `_move_aside` names a FILE ` (2)`, never a run folder),
  only by their real path (`_purge_store_run`, shared with the mirror). Each run
  deletes only in its own stores; the normal backup lists the mirror's (the same
  disk, `_mirror_stores`) and never deletes there. Every run prints the space
  block (`_space_block_lines`); `--space-report` reads only the destination.
  A copy the mirror did not write always goes to the normal `versions\`.
  Otherwise **nothing on the destination is deleted** — except by
  `mirror_backup.py` (v0.14.0), see its rule below. With `--adopt-by-hash` the backup
  sets the date of a file it did not write (no row; never through a link) to
  the source's, and only when both were read and their SHA-256 is the same, and
  neither changed since (`_apply_hash_adoptions`). Its bytes are never written;
  a read-only one whose date would have to change is left as it is in that run
  (`held`: not adopted, not replaced, never made writable). A file whose source changed
  is replaced only with an answer (`_answered_yes`, v0.14.1; `SKIP CHANGED` in the log, its
  own summary row, exit 1 without one); then the old copy is MOVED to the versions
  folder first, never overwritten in place. A new file identical byte for byte
  to the old copy takes its place instead: `_handle_old_copy` compares the old
  copy with the hash of the bytes really copied (`before_final`, the last step
  before the final name), never with what the source held earlier, and the
  comparison only decides the versions folder, never whether to copy. The only
  file the tool removes is
  its own temp file (`*` + `TEMP_SUFFIX`): after a failed copy, and the one
  `_dest_accepts_writes` writes in `CATALOG_FOLDER` to test the destination
  after `DEST_CHECK_AFTER_ERRORS` failed copies in a row (a test that fails
  stops the copy and the reading, exit 1). The one
  folder removed outside `CATALOG_FOLDER` is one left empty by one of our own
  moves (a detected move/rename, or `--move-orphans`), with `os.rmdir` — never a
  file there (the run folders past their days are above). Nothing already in
  `versions\` or `orphans\` is replaced either: `_move_aside` renames with
  `_rename_no_clobber` and takes ` (2)`, ` (3)`, ... when a name is taken (two
  runs started in the same second share a stamp); a detected move uses
  `_rename_no_clobber` too; `_ensure_backup_id` never replaces a
  `volume.json` that is there, readable or not (v0.13.2). Never `os.replace`
  onto a name that may hold a file we did not just check.
- **`mirror_backup.py` removes only what it wrote, with proof (v0.14.0).** A
  catalogued file leaves the backup only when it is "ours" (`_ours`: the
  file still has its row's size and date) and its reason allows it:
  `source_missing` always; `not_selected` only in a `Mirror=selection` line, and only when a
  rule a person set or a withdrawn export took it out (`selective_backup._Lines.why`; since the round "mend"): what
  only happened in the shoot (first exports, the last one gone, a rename) or cannot be told
  keeps it, named, until `--follow FOLDER` and the typed number (never `--unattended`);
  `other_source` and `outside_run` (rows outside this run's prefixes) only
  with `--total`; `source_unreadable` never. Never behind a link the plan did
  not follow (`_behind_link`), never in a line with read errors (without a
  manifest: a run with any), never what the review did not show (`remove`
  re-asks `_find_orphans` and acts only when the reason is the same). A
  changed file that is ours: old copy to the trash; not ours: `versions\`
  (`sb._handle_old_copy`). What leaves goes to
  `_photo_backup\trash\<stamp>\<rel>` (`sb._move_aside`) for
  `MIRROR_KEEP_DAYS`; since 261126 (keep-days) the old copy it replaces goes to
  `trash_versions\` (`MIRROR_VERSIONS_KEEP_DAYS`), a TIFF copy a JXL replaces
  to `trash_originals\` (`MIRROR_ORIGINALS_KEEP_DAYS`, with its `originals`
  row), a JPEG copy whose JXL gives its bytes back is deleted when ours
  (`keep_old_file(..., kind)`); `--keep-days`, `--versions-keep-days`,
  `--originals-keep-days` set them for a run (`stores(args)`); a run deletes
  trash runs of the three past their dates
  (`_purge_trash_run` -> `sb._purge_store_run`: only folders named `\d{6}_\d{6}`,
  only by their real path, never following a link; `_trash_problem` stops a
  real run when `_photo_backup` or a trash folder is a link). The generic store
  code (`_StoreRun`, `_scan_tree`, `_store_runs`, `_purge_store_run`,
  `_expiry_text`, `_typed_confirmation`) lives once, in `selective_backup.py`;
  the mirror keeps thin wrappers (`_expiry_text(run, days)`: `None` = never,
  a sentinel = `MIRROR_KEEP_DAYS`; SF3). A store with 0 days that would delete
  something -- this run's files or what is already in it -- needs the typed
  number in `confirm` (`at_once`, `zero_runs`; `--unattended` stops), and a
  file is deleted at once only through `_delete_now(kind)`: its days are 0 AND
  `typed[kind]` (set only after the typed number) has room left -- never by the
  days alone (final review 261126, MF1; `_kind_for_good` is for the screens and
  counts). Its table
  splits a JPEG copy its JXL replaces by `_Item.ours` (deleted with proof, else
  the trash; not ours: `versions\`; SF4). When space is short the mirror uses the normal backup's chooser
  (`_room_options` over its three trash folders; its old "this run, without the
  trash" option is gone: `--keep-days 0` does that). Deleting for good before the date,
  a line over `MIRROR_MAX_DELETE_PERCENT` (unless `--allow-mass-delete`) and
  a total mirror need the number of files typed (`_typed_confirmation`);
  `--unattended` never asks and stops instead (exit 2, nothing changed). One
  real run at a time (`mirror.lock`). Files it did not write are never
  removed, only counted (`stray`). Since v0.14.0-rc2 (the rc1 review,
  `tests/test_mirror_review.py`): the limit per line counts `remove` AND
  `replace` items of ours (not `AUTO_UPDATE_EXTENSIONS`), checked after both
  are known; Ctrl+C while removing or purging still calls `finish`; the trash
  expires by its day (`(now.date() - run.when.date()).days`); a link inside a
  trash run is left and is not a problem; the space options are sorted by
  what they delete; an old copy whose `_dest_stat` is `unreadable` raises
  (the copy fails, the old copy stays); a typed choice must be ASCII digits.
- **Nothing is written, moved or deleted through a link inside the backup
  (v0.14.0-rc2, finding 1 of the rc1 review).** `_run_backup` refuses (exit 2,
  before the first byte; the mirror's STOP box) when `_first_dest_link` finds
  a link, junction or other reparse point (`_is_reparse`: lstat, a path that
  cannot be asked counts as one) on the way from the backup root to the folder
  of any planned file or catalog row: a junction into a source would let a
  copy, a versions move or the mirror's trash act on source files.
  `_prune_empty_parents` never `rmdir`s a reparse point (Windows removes a
  junction whose target is full), and `_source_stat`'s walk-up asks each folder
  about itself (`follow_symlinks=False`): behind a dangling junction a file is
  unreadable, never missing.
- **A TIFF or JPEG kept as JXL needs proof, and a failure copies the file
  (v0.14.0-rc2; JPEG rc3).** A TIFF's JXL group is kept only when jxl-photo
  exited 0 (given `--verify-roundtrip`: since jxl-photo 2.31.0-rc1 every page
  is decoded and compared with the TIFF's before it takes its name, JP-20,
  rc4; up to 2.30.x it compared pixels only with `--delete-source`),
  every file's `jxlphoto-srcsum` is
  `_jxlphoto_srcsum(SHA-256 photo-backup took before)`, `jxlphoto-pages` = the
  number of files, and the TIFF's size/date did not change (`_encode_one`). A
  JPEG's JXL (no marks: they break the rebuilding) is kept only when the JPEG
  jxl-photo rebuilds from it has the SHA-256 taken before (`_transcode_one`,
  `--force-transcode`): the same bytes. Anything else is `CONVERT FAILED ...
  (JP-n)` + `_copy_as_is` (exit 1). The catalog's `converted` rows carry `kind`
  and `lossless` (schema 3; `_tiff_lossless` from the class marks, JP-17); a
  schema 2 catalog reads with kind from the extension and lossless unknown,
  and is upgraded with `ALTER TABLE` when opened to write. JPEG exports ARE
  converted (byte for byte); TIFF exports never. Order: the new group's bytes
  are on the backup's disk next to their final names (copy route, rc4) before
  the old group moves aside; then the group gets its final names
  (`_rename_no_clobber`) and rows, THEN the TIFF copy it replaces leaves (never
  before). This run's work folder (`JXL_WORK_DIR\JXL_WORK_FOLDER\<pid>`), a
  conversion's folder in it, the folder there of a backup whose process no
  longer runs (`_pid_alive`; only a name that is digits AND holds
  `_WORK_MARK`), rc2/rc3's `_photo_backup\converting`, and `.pbtmp` folders
  under `tools` are the only folders this removes (`_remove_own_folder`,
  never a link), plus the empty `JXL_WORK_FOLDER` itself
  (`_remove_empty_work_parent`: `os.rmdir`, never a link). Nothing in `tools` is replaced or deleted otherwise.
  The reverse: a JXL group leaves only after the plain copy of the same file is
  in the backup (UP_TO_DATE, or recorded by this run) and holds the bytes the
  group was made from (SHA-256 = `source_sha256`); a failed or skipped copy, or
  no proof, keeps it (`_retire_undone`). `--reconvert-older`: when the new
  conversion fails, the old JXL stays only while it is whole in the backup
  (`_old_group_whole`); once part of it has left (`_place_group` retires it
  before the new names), the TIFF is copied as it is (`_copy_as_is`, which
  retires what is left of the old group after the copy); if that copy fails
  too, the TIFF has no copy in the backup's tree until the next run (the old
  JXL is in `versions\` or the mirror's trash; a mirror with no trash, or a
  normal backup with `VERSIONS_KEEP_DAYS = 0` typed, deleted it), exit 1
  (final review 261126, SF2). A kept TIFF original goes back into the tree
  only by a rename on the same disk, with proof that it is the source as it is
  now, no link or junction on the way to it (its real path is its place in the
  backup), and nothing at its place -- a file there is never replaced
  (`_put_back_originals`, rc9 and its review); the restore uses
  one only with proof too, and only reads it.
- **A resume finishes the saved plan's work, with proof, and nothing else (v0.14.0-rc10).** It
  never lists a source: each open file's source must still have the plan's size and date (else it
  is left for the next full run, counted, exit 0); its status is computed again from the
  destination (a listing never proves NEW) and the catalog; every action keeps its own proof when it
  acts (`_convert_status`'s `replaces`, `_retire_undone`, `_retire_replaced`, `_place_group`). It
  never deletes what is set aside, never moves, never looks for orphans, never puts back from
  `originals\`, never adopts by hash, never saves a plan, never reads a source through a folder
  that became a link or junction. It never hides a loss: the saved plan's read errors are its
  errors again (`Errors:`, exit 1). It refuses (exit 2, nothing changed; any malformed file is a
  refusal, never a traceback) a plan
  that is missing, used, not the one the catalog recorded (id + SHA-256), damaged (a rel
  `_unsafe_rel` rejects, a src outside the plan's sources, a value of the wrong type, a NUL, a
  wrong count), of another kind, version,
  backup ID, options, settings, manifest or modes, or older than `RESUME_MAX_DAYS`. Only the run
  that saved a plan, or a resume of it, marks it used. The plan file is
  ours: written as temp + fsync + `os.replace` only over a file whose header says it is our plan,
  never through a link (a link there stops a real run that would save one: `store_stop`), never
  deleted; a link, a junction or a folder at its temp name is never deleted either (the plan is
  then not saved). The mirror never resumes.
- **The restore never writes to the backup.** `restore_backup.py` opens the
  catalog read-only, never writes, moves or deletes anything under `--backup`,
  and never overwrites a target file that already exists. An empty `--to` or
  `--only` is exit 2 (v0.13.2: `""` meant the current folder / everything),
  and every target is checked against the backup as typed and where its
  folder really is (`inside_backup` → `REFUSED`).
- **Fail closed.** Not enough space, an unreadable catalog, a closed stdin
  without `--yes`, a destination inside a source (or the reverse, also
  through a link: `_overlaps`), a `--space-margin-gb` that is not finite or is
  negative (`_validate_usage`, the restore; v0.13.2): abort BEFORE the first
  byte is copied, exit code 2.
- A copy is written to a temp file next to its final name, verified, then
  `os.replace`d — a crash never leaves a half file under the final name.
  The restore uses `no_clobber=True` (`os.rename` on Windows): a target that
  appears during the restore is never replaced.
- **The last step of a copy is one step (v0.14.1).** `_land_temp`: the temp file renamed onto
  itself first (a holder is met while the old copy is there), then under `_ctrl_c_after`
  the old copy leaves (`before_final` returns an `_OldCopy`: `left` + `undo`), the name, the row
  (`landed`). An empty name is taken with `_rename_no_clobber` (`_PlaceTaken`), a file that is
  still there with one `os.replace`; with 0 days that replace IS the deletion: never an instant
  without either version. A new keeper of old copies returns its `_OldCopy`, and one that
  deletes honours `replacing`.
- **"Cannot be asked" is an answer of its own (v0.14.1).** `FileStatus.unasked` (+ `held`): not
  new, not changed, not damaged; nothing is written there, `NOT LOOKED AT`, exit 1. Never catch
  `OSError` as "not there": `FileNotFoundError` alone, with proof where it deletes a row.
- **No sound old copy is replaced without an answer, and exit 0 means that a person said so
  (v0.14.1, plan `_AI_tools/photo-backup/261222_PB3_plan.md`).** "Sound" = the bytes its row
  recorded. `_changed_photos` is the ONE list of photos the question, the rows, the log, the
  CSV, the menu's report and the exit code are about; `args.changed` is the answer (None,
  `replace`, `keep`, internal `odd` = far too many and nobody there), and it never reaches a JXL of
  another profile (`settings_only`). An unattended run never asks; `--changed ask` is the
  menu's own "a person is there". A source that is now empty or less than half of the backup's
  copy (`_far_smaller`) is covered by no stored answer: only by a person who had it on the
  screen, or `--allow-smaller` (`args.small_ok`; None only in the mirror).
- **The order of a copy is write → on the disk → final name → catalog.** The
  backup reads ahead on a thread (`_ReadAhead`) and flushes small files in
  batches (`finish_pending` in `_copy_all`), but a file gets its final name
  only after its `fsync`, and a catalog row only after that name: a re-run
  trusts a final name with the right size and mtime. The flush runs before
  `_finish_temp` because `copystat` can make the temp read-only. The catalog
  stays on the main thread (SQLite).
- **Leaving a file out needs proof (v0.5.0).** A jxl-photo derivative is
  skipped only when its own XMP says `jxlphoto-derived:` AND a JXL of the same
  photo that says `jxlphoto-src:` is selected in the same run
  (`_drop_derivatives`, `_jxl_role`). Anything unreadable or ambiguous is
  copied. Any new "skip" rule follows the same shape: positive evidence that
  the file can be remade from something this run copies.
- **A manifest's `Originals=raw` never leaves a photo without a copy.** It
  maps to `raw_or_jpeg`: RAW + sidecars + every JPEG, TIFF, PNG, HEIC or PSD
  (`ANCHOR_EXTENSIONS`) that has no RAW of the same photo beside it (`X
  (2).JPG` is another file, not a variant of `X`), and the sidecars of what it
  keeps (`photo_stems`). `raw+jpeg` (`raw_jpeg`) adds every JPEG; `all` copies
  everything: `raw` within `raw+jpeg` within `all`, in every mode (v0.12.1,
  `tests/test_bug_sweep_round2.py`).
- **A folder not exported yet is not lost in a `+` mode.** `Unexported=yes`
  in the modes table copies a folder without an export whole (`--unexported
  copy`, per line) -- also a subfolder of a session that `LeaveOut` does not
  name (v0.13.0); a folder with an export follows the rest of the mode.
- **A session leaves out only what the table names; the rest is judged alone
  (v0.13.0).** A direct subfolder of a session (export + an original beside
  it) goes "inside sessions" only when it matches the mode's `LeaveOut`
  (`FolderRules.leave_out`; `SESSION_LEAVE_OUT`, `*`, for `selective_backup.py`
  alone and for a table without the column). Any other one keeps the
  session's own `inside` in `build`, as the subfolder of a folder with an
  export and no original beside it always did: a session if it holds an
  export, a folder without an export if not. Order: `Exclude`, `AddWhole`,
  `AddFolders`, then `LeaveOut`. A table without the column, or with `*`,
  plans exactly what v0.12.1 planned (`tests/test_leave_out.py` keeps the
  v0.12.1 plans of the invariant tree as a fixed list), and no mode copies
  less than v0.12.1. The code never names `_OUTTAKES`: the table does.
- **Leaving out by a manifest line is the owner's explicit choice, and it is
  reported.** `Skip=yes` plans nothing and `Only` keeps only those extensions
  (both in `_Planner.build`, so analysis, dry-run and copy agree); the summary
  counts what they left out. Backed-up files they no longer select stay on
  the destination as `not_selected` orphans.
- **A manifest never hides a loss.** An export folder cannot have its own line
  below another line (the line above would stop being a session and lose its
  originals), and `--analyze` exits 1 when a folder could not be read.
- **A copy carries the dates of the bytes it holds (v0.12.0).** `_finish_temp`
  sets the temp's times from `stat0` (taken when the file was read), never from
  the source as it is at that moment: a file edited after it was read must show
  as CHANGED on the next run, not as old bytes under a new date.
- **The old copy of a CHANGED file keeps its name until the new one is on the
  disk (v0.12.0).** `_handle_old_copy` only decides; the move to the versions
  folder happens in `before_final`, for every size.
- **Two source files with one destination path are an error (v0.12.0)**, never
  a line in the log only: `_Planner._add` puts them in `errors` (summary,
  exit 1). The same file planned twice stays a warning.
- **Reading the catalog never writes to the backup (v0.12.0).** A read-only
  `_Catalog` with a pending `-journal` beside it reads a private copy
  (`scratch`); only a run that may write rolls the journal back.
- **Every listed file is planned or counted once, and a bigger mode never
  copies less (v0.12.1).** Each file under a source is in the plan or counted
  exactly once under `Not copied:`: in one `Stats` counter, or, for a folder
  without an export that is not copied, in its `unexported_folders` entry (a
  new "leave out" branch gets its own counter and summary line; links/junctions
  are counted in `_list_dir`, once per planner, cache or not; a Capture One
  cache folder that is itself a link, in a run that does not copy the cache,
  goes to `cache_links` / `Stats.c1_cache_links` instead of `links`, so
  "links/junctions not followed" names only what is NOT backed up — the
  owner's archive has 429 such junctions on G:, caches moved to another disk;
  v0.13.2). The exception: a
  folder skipped by its name (`SYSTEM_SKIP_FOLDERS`, `--exclude-folders`) is
  never listed, so its files are not counted; the folder is named instead
  (`skipped_folders`, once per planner, `SKIPPED FOLDER` in the log).
  `tests/test_bug_sweep_round2.py` checks this file by file (sizes `8**k`). Mode `N` ⊆ `N+1` and `N` ⊆
  `N+`: a folder with an export inside an `AddFolders` folder is a session, and
  a file there -- loose or inside its export folders (`_filter_keeps`) -- is
  copied when either the session or the `Originals` filter keeps it, as v0.12.0
  did. `tests/test_bug_sweep.py` checks both on synthetic trees;
  a change to `_Planner.build` must keep them. The rules allowed to copy
  less are `Exclude` (the owner's explicit choice, counted) and a folder skipped
  by its name (`SYSTEM_SKIP_FOLDERS`, `--exclude-folders`), which `_list_dir`
  leaves out everywhere, inside `AddFolders` folders too (v0.12.1 round 3;
  named, not counted), plus one declared case: in an `AddFolders` folder, a
  `Cache` below the first level of a `CaptureOne` inside an export folder counts as Capture One cache (v0.12.0
  copied it; a cache is made again).
- **A source that cannot be read is not a source that is gone (v0.12.1).**
  `_source_state` says `missing` only with proof: `FileNotFoundError` AND the
  nearest existing folder above could be listed; any other error is
  `unreadable`. Orphans (`source_missing` vs `source_unreadable` /
  `other_source`, the latter for a row whose `source_path` is under no
  `--source` of this run), the move detection and `--verify`
  (`SOURCE_UNREADABLE`) use it. `--move-orphans` moves only `source_missing`,
  and nothing in a run with an error in its plan. Never use `_exists()` to
  decide that a source is gone.
- **Only `--verify full` records `verified_at` (v0.12.1).** A quick verify
  reads no file; recording it would send the `--max-gb` queue back to its
  start. The same for `manifest_backup.py --verify` (it uses `_run_verify`).
- **A quick verify takes a planned source from the plan's listing (v0.13.2).**
  With `VERIFY_QUICK_USES_PLAN`, `_listed_sources` gives a job the planned
  file's size and date only when the planned path IS the row's `source_path`;
  every other row still goes through `_source_stat` (missing needs proof). A
  file listed but whose own `stat` is refused is `OK` in a quick verify and
  `SOURCE_UNREADABLE` in a full one (`test_b4_verify_says_source_unreadable`
  pins the old behaviour with the setting off).
- **A verify never ends on a file, and keeps what it checked (v0.13.1).**
  `_verify_row` turns every read error into a status (`DEST_UNREADABLE`,
  `SOURCE_UNREADABLE`), never an exception. `_verify_catalog` records
  `verified_at` through `write_marks` every `VERIFY_COMMIT_S`, in one short
  transaction, and writes the summary and `_verify.csv` on Ctrl+C too. With two
  drives the copy is hashed on `_CopyReader`'s thread while the main thread
  hashes the source (`_same_drive`, `VERIFY_PARALLEL`); the catalog stays on the
  main thread. A `DEST_MISSING` on a destination that no longer answers
  (`_dest_available`) stops the verify instead of being reported. `upsert`
  clears `verified_at`: the date belongs to the bytes that were read.
- **A listing never proves that a destination file is NEW (v0.13.1).**
  `_file_statuses` takes size and date from one `scandir` per destination
  folder only for a name the listing holds exactly as planned; a miss asks
  `os.stat` (`_file_status`). A false NEW would be `os.replace`d over an
  existing file without the versions folder. Only a folder that does not
  exist makes its files NEW without asking.
- **A name Windows rewrites goes through `os.path.relpath` (v0.13.1).**
  `_Planner._rel` cuts the base's prefix only when `_REL_REWRITTEN` finds no
  name ending in a dot or a space and no device name: relpath reads `Trip.` as
  `Trip`, which is how two folders with one destination are found (S8).
- **One odd file never stops a run (v0.13.1).** A file date goes to a CSV
  through `_csv_date` and to the catalog through `_db_ns` (SQLite holds 64
  bits: a date after 2262 is stored at the limit and compared the same way) --
  never `datetime.fromtimestamp` on a file date. A read asks for what the file
  holds (`_read_chunks`), never `handle.read(COPY_CHUNK_MB ...)`. A name
  Windows opens as a device (`NUL`: `relpath` raises `ValueError`) is an error
  of the plan: `_Planner._rel` records it and returns `None`, `_add` leaves the
  file out (v0.13.2).
- **The catalog is checked when it is opened (v0.13.1).** `_Catalog` runs
  `PRAGMA quick_check`: a damaged catalog is a `RuntimeError` (exit 2) for the
  backup, the dry-run, the verify, the restore and the menu. So is a row whose
  path would lead outside the backup (`_first_unsafe_rel` / `_unsafe_rel`: a
  `.` or `..` part, a drive or `:`, a root, empty; v0.13.2) — this tool never
  writes one, and every consumer of the rows (restore, `--move-orphans`, move
  detection, verify) joins `rel` to the backup's root. A run reads the
  catalog's rows inside `except sqlite3.Error`. A plan with a path under
  `CATALOG_FOLDER` is refused (`_reserved_rel_error`, exit 2).
- **The big CSVs list what changed (v0.13.1).** `_plan.csv` of a run that
  copies leaves out the UP_TO_DATE lines (`PLAN_CSV_UP_TO_DATE`; a dry-run
  lists every file); `_verify.csv` and the verify's `_plan.csv` leave out the
  OK ones (`VERIFY_CSV_OK`). A test that reads those lines sets the setting.
- **`mobile_backup.py` 0.1.3.** The state records the size and date a photo
  had while its bytes were read (`_copy` returns them); an entry with no source
  and no mirror file is dropped (`forget`, never in a run with a read error); a
  mirror file that a live photo holds is never deleted in another entry's name
  (`held_by_another`); `chmod` only on our temp suffixes or a file the state
  proves ours; the album never depends on `--source` (`album_folder` searches
  up to the drive; a partial album is numbered with the state's other photos,
  counted only).
- **`mobile_backup.py` 0.1.5.** `_copy` replaces only our own old copy (`ours`), any other name is
  taken only while it is free. A mirror file is ours by size AND date (`_is_ours`; 2 s, or the hour
  FAT shows between summer and winter); another date = the source's bytes decide, only while the
  source is the recorded one. ExifTool: `-@ -`, the lines on its input (UTF-8).
- **`mobile_backup.py` 0.1.4.** One run at a time: `take_lock` creates
  `run.lock` with O_CREAT|O_EXCL (PID + process start time); a live holder =
  exit 2, nothing changed; a dead one (or a reused PID) is taken over and
  logged; `_process_status` never calls `os.kill` on Windows (it would end the
  process); a `--dry-run` takes no lock and stops while a live run holds one.
  A delete that fails for a photo still in a source postpones that photo's new
  copy (`postponed` in `execute`): the state never forgets a file it put in the
  mirror. A mirror path is "absent" only on FileNotFoundError
  (`_mirror_stat`); any other error freezes every action that touches that
  album (`_leave_unreadable_albums`), exit 1. Copies and the state are fsynced
  before `os.replace`; the state's replace is retried on PermissionError
  (`_replace_retrying`); `state.json.bak` is written after every finished run
  and used (no delete/rename/forget, exit 1) when `state.json` cannot be read.
  The overlap check compares `os.path.realpath` too (`_overlaps`).
- **`mobile_backup.py` deletes only with proof (0.1.2).** It is the one script
  that deletes on its destination (a mirror). A photo is deleted or renumbered
  only when its path is under a `--source` of this run (`_under_run`; never by
  the root recorded in the state, which a narrower test run would pin), and
  nothing is deleted or renamed in a run where `os.walk` (`onerror`) or a
  `stat` failed on a source. Since 0.1.4 also: never a photo behind a link or
  junction the walk did not follow (`find_photos` does not follow them;
  `behind_link` in `plan`), never in a mirror folder that could not be read,
  and never as a mass delete: a run whose photos gone outnumber its new ones
  by more than `MAX_DELETE_PERCENT` of the mirror's photos of its sources (and
  by at least `MAX_DELETE_MIN`) changes nothing and exits 1 unless
  `--allow-mass-delete`. A photo exiftool gave no record for keeps no `shot` in the state, so
  the next run reads it again; a null `shot` of a state written before 0.1.2
  is read once more.

## Settings are never hardcoded
Every user-editable setting lives at the TOP of `selective_backup.py`
(`EXPORT_NAME_CONTAINS`, `EXPORT_FORMATS`, `CAPTUREONE_FOLDER_NAMES`,
`SPACE_MARGIN_GB`, ...). Code and argparse defaults READ those constants —
never repeat a default as a literal (`"export"`, `"Cache"`, `"jxl>tif>jpg"`).
A literal equal to the default passes every test and silently discards the
owner's edit.

## Owner's archive (what the code must handle)
Measured on 2026-10-06 (read-only survey of `G:\<year>`, ~9.3 TB, 1.19 M
files):
- Export folder names: 37 spellings, all containing "export"
  (`Lightroom_Export` 553, `_EXPORT` 158, `C1_Export_WEB`, `Exported`,
  `export`, `Lioghtroom_Export`, ...).
- File names: Nikon `DSC_9360`, Nikon AdobeRGB `_DSC6489` (leading
  underscore), Canon `IMG_0014`, film scans `000037`, phone
  `20130805_192545`. NEVER derive a photo's key by cutting at the first `_`:
  match against the real stems in the folder (see the plan).
- `_EXPORT` subfolders: `16B_JXL`, `JXL_mobile`, `TIFF16`, `sRGB`, `WEB`,
  `CHECK`, `AdobeRGB`.
- `CaptureOne\Cache` (Proxies, Thumbnails) is regenerable and skipped by
  default; `CaptureOne\Settings*` and `NKSC_PARAM` are always copied.
- Paths contain Japanese and Portuguese characters, spaces, `[FINAL]`,
  `～`. Longest seen: 194 chars — the destination prefix can push it past
  260, so all file I/O uses Windows extended paths.

## Verification
- After editing: `python -m py_compile photo_backup.py selective_backup.py
  restore_backup.py`.
- Tests: `python -m pytest tests/` (the `python` 3.12 interpreter; `py -3.XX`
  reaches 3.9-3.15, each with pytest, rich, numpy and tifffile). Tests build
  synthetic trees in `tmp_path` and set `PHOTOBACKUP_LOG_DIR`, so no test
  writes to `Logs\`. The tests need Python 3.12+ (an older Python stops at the
  import of `selective_backup`, exit 2: `_MIN_PYTHON`); measured 27/11: the
  full suite passes on 3.12-3.15. The scripts must still COMPILE on 3.9 (no
  3.12-only syntax such as `f"{row["rel"]}"`): Python compiles a whole file
  before the check runs, and an old Python would show a SyntaxError instead
  of the message (`tests/test_py_versions.py` runs each script with
  `py -3.9` when it is installed).
- **Real-archive checks**: the owner's photo library, `D:` (it was `G:` until
  December 2026), is READ-ONLY for every agent.
  A `--dry-run` over a `D:` folder is always allowed; a real copy goes only
  to `E:\temp_jxl\photo_backup_test` (scratch). The plan lists the exact
  commands and expected results — paste their output into the report.
- When fixing a bug, prove the new test **fails against the pre-fix code**:
  `git show HEAD:selective_backup.py > <tmpdir>/selective_backup.py` and run the test
  there. Do **not** use `git stash`.
- Changing a function's signature or return shape: grep every caller and
  every test double first; new parameters go last, with a default.

## Editing source safely
- Bash heredocs eat backslashes (Windows paths, regexes). Use the Edit tool
  for exact edits; when a bulk edit needs Python, write the script to a file
  and `assert s.count(old) == N` before replacing.
- Stage files by name, never `git add -A`.

## AI workflow: planner → coder → reviewer
Same as the sibling repo `jxl-photo`. Documents live in `AI_tools/`
(gitignored), named `YYMMDD_<Tool>_<kind>_<topic>.md` with the same
`<topic>` across plan / report / review.
1. **Plan** (Claude/Opus): literal and complete; every decision taken.
2. **Code** (the coder): follow the plan literally. When the
   plan is wrong or ambiguous, take the most conservative option (fail
   closed, change less) and record it. **Never commit.** Write the report:
   per plan item done/partly/not done; every decision and deviation; the
   commands run with their REAL output; what was not verified. Finish by
   telling the user the report's path.
3. **Review** (Claude/Opus): re-run tests and real checks, must-fix /
   should-fix list, commit verdict.

## Commits and releases
- Commits carry the repo owner's authorship only — **no `Co-Authored-By` or
  `Claude-Session` trailers**.
- Tags: `vX.Y.Z`; a test version before a release is `vX.Y.Z-rcN` (since
  v0.14.0-rc1; never `_betaN`, as in jxl-photo: the version is written into
  the catalog, `created_by` / `updated_by`, and must stay a clean
  `X.Y.Z[-rcN]`). `__version__` is the same in every script but
  `mobile_backup.py` (its own `0.1.x`).
- Each program shows its name and version: the summary's first line
  (`sb._program_name()`: the script it was started as), the mirror's box
  borders (`_top_rule`), the console's title (`sb._set_console_title`; the
  menu takes its title back after each script it runs).

## Docs map
- `README.md` — short by design, in jxl-photo's format (owner's rule,
  2026-11-18: the README must not grow; about 250 lines, from 1365): the
  opening lines, one session tree, "Does it fit" in short, features one line
  each, the scripts, a short install, the menu's and the command line's quick
  start, the modes table, safety and "Good to know" one line each, the
  documentation table and a SHORT "What's new" for the current release ONLY
  (replaced at each release, never appended to; the same bullets go to the
  top of `docs/whats_new.md`). No table of contents, no release table, no
  option or setting tables. Anything longer goes to a page below, with a link
  and a row in the documentation table.
- `docs/how_it_selects.md` — sessions, how an export finds its originals,
  "Does it fit" in full, export formats, jxl-photo derivatives,
  `--unselected`, folders without an export, inside sessions.
- `docs/per_folder_modes.md` — `manifest_backup.py`: the two CSVs, every
  column, the shipped modes and their sizes, its options and settings.
- `docs/menu.md` — the menu item by item, unattended runs, after jxl-photo,
  the menu's settings.
- `docs/mirror.md` — `mirror_backup.py`: getting a file back (first, for the
  owner under pressure), the two modes, the `Mirror` column, what leaves and
  what never does, the screen, the trash, the locks, space, unattended runs,
  options, settings, logs and exit codes.
- `docs/commands_and_settings.md` — every option and setting of
  `selective_backup.py`, the logs and CSVs, exit codes.
- `docs/safety.md` — every safety guarantee in full (the README keeps one
  line each).
- `docs/reruns_and_moves.md` — re-runs, the versions folder, pause and resume
  (`--resume`), what the backup sets aside and for how long (the three kinds, their days, the space block,
  `--space-report`, room on demand), moves, orphans.
- `docs/verifying.md` — verify, statuses, the check after each copy, a
  damaged catalog (the backend's message points to "A damaged catalog", which
  the README's "Good to know" names too), rolling verify, backup ID.
- `docs/restoring.md` — `restore_backup.py`: options, outcomes, its setting.
- `docs/captureone.md` — `captureone_backup.py`: what is kept, the restore,
  force and undo, its options and settings.
- `docs/jxlphoto_contract.md` — the contract with jxl-photo (仕様書): every
  item JP-1 to JP-26 with its rule, where it lives in both programs and what
  breaks; the minimum version and how it was measured; how to run the
  contract test against any jxl-photo or an old tag.
- `docs/tiff_to_jxl.md` — a TIFF or JPEG kept as JXL in the backup (the file
  name stays: links), with the restore's `--convert-back` table: profiles and the
  `Tiff` column, the proof, a second run, TIFF copies already there, moving
  from FreeFileSync, the restore, verify, space, the tools kept in the backup,
  its options and settings (v0.14.0-rc2).
- `docs/related_projects.md` — the Windows program, jxl-photo and c1-cache-link.
- `docs/whats_new.md` — the short notes of each release, newest first, and
  the at-a-glance table. `docs/version_history.md` — every release in detail.
- `README_mobile_backup.md` — `mobile_backup.py`: usage, how it numbers,
  the sync and delete rules, its settings.
- `tests/test_docs.py`: every `--flag` and every setting appears in
  `README.md` + `docs/` (the release notes do not count), and every relative
  link of the README, the mobile README and `docs/` leads to a file and a
  heading that exist. A section moved between pages keeps its heading or
  updates every link to it.

## Pending list
The owner keeps one list of everything still pending, across all repos, in
`../PENDENCIAS.md` (the folder above this repo, outside git, in Portuguese).
Read it when asked what is left to do. When work here finishes an item, leaves
something for later, or waits on a decision from the owner, update that file in
the same session: remove what is done, add what is new. It is private: never
copy its contents into tracked files, commits or release notes.
