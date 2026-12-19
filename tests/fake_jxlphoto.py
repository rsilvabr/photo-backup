"""A stand-in for jxl-photo in the tests (selective_backup.JXLPHOTO): the
command line photo-backup calls, and files shaped where photo-backup looks.

    fake_jxlphoto.py encode --version
    fake_jxlphoto.py encode <tiff> <folder> --mode 0 --distance D ... --verify-roundtrip
    fake_jxlphoto.py decode <folder> <folder> --mode 0 ...
    fake_jxlphoto.py transcode <jpeg> <folder> --mode 0 ... --force-transcode
    fake_jxlphoto.py transcode <jxl> <folder> --mode 0 ... --format jpeg

encode writes <stem>.jxl: the JXL container signature, an XMP box with the
jxlphoto-src and jxlphoto-srcsum tokens (the real srcsum of the TIFF's bytes)
and the class marks (jxlphoto-origin, jxlphoto-scan for a TIFF whose bytes say
SCAN), then the TIFF's bytes in a jxlc box. A TIFF whose bytes hold PAGES=<n>
becomes n files (<stem>.jxl, <stem>_page1.jxl, ...) with jxlphoto-pages,
jxlphoto-page and jxlphoto-mpg, each holding a slice of the bytes. decode puts
the slices back together as <stem>.tif. transcode keeps a JPEG's bytes in a
JXL without marks, and gives them back with --format jpeg. The environment
(set by the tests):
    FAKE_JXLPHOTO_FAIL   exit | none | srcsum | short | changed | verify (encode),
                         exit | none | mismatch (transcode): how it fails; verify:
                         page 1 fails the page check (JP-20) and the run ends the
                         way jxl-photo's does (ERROR line, then a summary), exit 1
    FAKE_JXLPHOTO_ENVS   a folder: each call writes the JXLPHOTO_* variables it got,
                         TMPDIR, TEMP, TMP and Python's tempfile.gettempdir()
    FAKE_JXLPHOTO_LEAK_TEMP  any value: a call leaves a file in its temp folder (as
                         jxl-photo's exiftool argument files could)
    FAKE_JXLPHOTO_SLEEP  seconds a call waits before it works (a long conversion);
                         FAKE_JXLPHOTO_SLEEP_ONLY: only for a file (or a folder holding
                         one) whose name holds this text; FAKE_JXLPHOTO_SLEEP_PIDS: a
                         folder where each waiting call writes <its process id>.pid
Like jxl-photo, every command writes a log in JXLPHOTO_LOG_DIR\\<backend>\\.
Like jxl-photo 2.31.0-rc3 (JP-22), a command whose temp folder (TMPDIR, TEMP, TMP:
Python's tempfile.gettempdir()) has a '%' in its path prints a usage line and one
`error:` line on stderr and exits 2, before it writes anything (no log either);
`--version` is answered first.
    FAKE_JXLPHOTO_ONLY   fail only for a file whose name holds this text
    FAKE_JXLPHOTO_DECODE_FAIL   any value: decode (and the JPEG rebuild) stop with exit 1
    FAKE_JXLPHOTO_REBUILD_WRONG  any value: a rebuilt JPEG is not the original's bytes
    FAKE_JXLPHOTO_CALLS  a folder: each call writes its arguments there (one JSON file)
    FAKE_JXLPHOTO_VERSION  what `encode --version` says (default 9.9.9; "none": no number)
What a JXL leaves out of its TIFF (JP-25, jxl-photo 2.31.2-dev2): encode reads a real
TIFF's tags (every IFD of a classic TIFF) and marks every page with
jxlphoto-leftout:<kind>:<what>, as jxl-photo does: tag 37724 (Photoshop layers) ->
picture:photoshop-layers, tag 50740 -> metadata:dng-private-data, any other private tag
(32768+) bigger than FAKE_JXLPHOTO_TAG_MAX bytes (default 64 MiB) ->
metadata:tifftag-<n>. Synthetic bytes say it too: LEFTOUT=<kind>:<what> marks every page,
PAGE<n>_LEFTOUT=<kind>:<what> only page n, NOTPERFECT=<class> puts the class in the serve
answer only (no mark). A serve answer carries "not_perfect": one entry per finding, as
jxl-photo gives it (each mark once: picture_left_out or metadata_left_out, an unknown kind
as picture_left_out; then one per NOTPERFECT class), [] when nothing was left out. FAKE_JXLPHOTO_NO_LEFTOUT (any value): an
older jxl-photo, which writes no mark and no not_perfect.
A file jxl-photo leaves out on purpose (JP-26, jxl-photo 2.31.2-dev5: an original it copied
beside a JXL, which its record names, given alone to encode or transcode):
    FAKE_JXLPHOTO_LEFT_OUT  a file whose name holds this text is left out as dev5 does:
                         exit 0, nothing written, a WARNING line "Left out: <file> -- ...
                         it is the one file this run was given: no output is written for
                         it, on purpose (not a failure) ...", and one not_perfect entry
                         {file: the input, class: safety_gate, action: "left out of the run",
                         reason, output: null, retry} (the serve answer, --summary-json)
    FAKE_JXLPHOTO_LEFT_OUT_SILENT  any value: as dev3/dev4 do -- one INFO line, no entry
    FAKE_JXLPHOTO_LEFT_OUT_AS  file (the entry names another file) | action (other words) |
                         jxl (the file is converted as usual AND the entry is given)
With --summary-json (a single call; photo-backup never gives it to a serve process) a
command prints, last on stdout, one line `##JXLSUM## {...}` whose "not_perfect" is what
its serve answer would carry.

Serve mode (jxl-photo 2.31.0-rc3, JP-23): `fake_jxlphoto.py <command> --serve <options>`
reads one JSON job per line on stdin ({"id", "input", "output"}), does what ONE call
does for `<command> <input> <output> <options>` (the same CALLS, ENVS, LEAK_TEMP, SLEEP
and failure knobs; FAKE_JXLPHOTO_SLEEP_PIDS writes the server's pid), and answers one JSON
line on stdout ({"id", "exit", "outputs", "error"}); its first line says
{"serve": 1, "version", "script"}; at the end of stdin it says {"end": true, ...}. One log
for all jobs, JXLPHOTO_LOG_DIR\\<backend>\\<time>_<pid>.log. Knobs:
    FAKE_JXLPHOTO_SERVE_PIDS  a folder: each server writes <pid>.json (pid, command, options)
    FAKE_JXLPHOTO_SERVE  refuse (an old jxl-photo: argparse's error, exit 2) | garbage (a
                         first line that is not the protocol) | die (a job's process ends
                         without answering) | wrongid (the answer has another id) | fatal (a
                         job that raised: answered with exit 2, then the process ends);
                         die, wrongid and fatal for a file whose name holds
                         FAKE_JXLPHOTO_ONLY (every job when it is not set)
"""
import contextlib
import hashlib
import io
import json
import os
import re
import struct
import sys
import tempfile
import time

VERSION = os.environ.get("FAKE_JXLPHOTO_VERSION", "9.9.9")    # "none": no version said
SIGNATURE = b"\x00\x00\x00\x0cJXL \r\n\x87\n"


def box(kind, payload):
    return struct.pack(">I4s", 8 + len(payload), kind) + payload


def xmp(tokens):
    items = "".join(f"<rdf:li>{token}</rdf:li>" for token in tokens)
    return (f'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF><rdf:Description>'
            f"<dc:subject><rdf:Bag>{items}</rdf:Bag></dc:subject>"
            f"</rdf:Description></rdf:RDF></x:xmpmeta>").encode("utf-8")


def boxes(data):
    pos = 12
    while pos + 8 <= len(data):
        length, kind = struct.unpack(">I4s", data[pos:pos + 8])
        yield kind, data[pos + 8:pos + length]
        pos += length


PRIVATE_TAG = 32768                     # TIFF tags from here are private


def tiff_tags(data):
    """{tag: size in bytes} of every IFD of a classic TIFF (II or MM); {} for
    anything else (the synthetic bytes of most tests)."""
    if data[:4] == b"II*\x00":
        end = "<"
    elif data[:4] == b"MM\x00*":
        end = ">"
    else:
        return {}
    sizes = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8,
             13: 4, 16: 8, 17: 8, 18: 8}
    tags = {}
    seen = set()
    offset = struct.unpack(end + "I", data[4:8])[0]
    while offset and offset not in seen and offset + 2 <= len(data):
        seen.add(offset)
        count = struct.unpack(end + "H", data[offset:offset + 2])[0]
        for index in range(count):
            start = offset + 2 + 12 * index
            if start + 12 > len(data):
                return tags
            tag, kind, number = struct.unpack(end + "HHI", data[start:start + 8])
            tags[tag] = tags.get(tag, 0) + sizes.get(kind, 1) * number
        after = offset + 2 + 12 * count
        if after + 4 > len(data):
            break
        offset = struct.unpack(end + "I", data[after:after + 4])[0]
    return tags


def leftout_marks(data):
    """({page: [marks]}, key None = every page; [serve classes]) of what the
    JXL of these bytes leaves out (JP-25)."""
    marks = {None: []}
    if os.environ.get("FAKE_JXLPHOTO_NO_LEFTOUT"):
        return marks, []
    tag_max = int(os.environ.get("FAKE_JXLPHOTO_TAG_MAX", str(64 << 20)))
    for tag, size in sorted(tiff_tags(data).items()):
        if tag == 37724:
            marks[None].append("picture:photoshop-layers")
        elif tag == 50740:
            marks[None].append("metadata:dng-private-data")
        elif tag >= PRIVATE_TAG and size > tag_max:
            marks[None].append(f"metadata:tifftag-{tag}")
    for match in re.finditer(rb"(?<![A-Z0-9_])LEFTOUT=([a-z]+:[a-z0-9-]+)", data):
        marks[None].append(match.group(1).decode())
    for match in re.finditer(rb"PAGE(\d+)_LEFTOUT=([a-z]+:[a-z0-9-]+)", data):
        marks.setdefault(int(match.group(1)), []).append(match.group(2).decode())
    classes = [match.group(1).decode() for match in re.finditer(rb"NOTPERFECT=([a-z_]+)", data)]
    return marks, classes


NOT_PERFECT = []                        # the entries of the last encode, for a serve answer
RECORDED_ACTION = "left out of the run"  # jxl-photo's _RECORDED_ACTION (JP-26)


def left_out(source):
    """JP-26: whether `source` is left out on purpose (FAKE_JXLPHOTO_LEFT_OUT), saying
    it the way jxl-photo 2.31.2-dev5 does (or dev4: FAKE_JXLPHOTO_LEFT_OUT_SILENT).
    Returns True when the call ends here (exit 0, nothing written)."""
    text = os.environ.get("FAKE_JXLPHOTO_LEFT_OUT", "")
    if not text or text not in os.path.basename(source):
        return False
    original = os.path.join(os.path.dirname(os.path.dirname(source)), "TIFF",
                            os.path.basename(source))
    if os.environ.get("FAKE_JXLPHOTO_LEFT_OUT_SILENT"):
        say(f"12:00:01 | INFO | Left out: {source} -- the original of {original} that this "
            f"toolkit copied there earlier (the size recorded, and the date of "
            f"{os.path.basename(source)}): not a photo of its own")
        return True
    how = os.environ.get("FAKE_JXLPHOTO_LEFT_OUT_AS", "")
    reason = (f"this toolkit copied the original of {original} to this name; the size "
              f"recorded, and the date of {os.path.basename(source)}, which is still there: "
              f"this file is not a photo of its own (never converted, overwritten nor "
              f"removed); it is the one file this run was given: no output is written for it, "
              f"on purpose (not a failure); to have this file treated as a photo, give it "
              f"another name")
    say(f"12:00:01 | WARNING | Left out: {source} -- {reason}")
    NOT_PERFECT.append({"file": os.path.join(os.path.dirname(source), "other.tif")
                        if how == "file" else source,
                        "class": "safety_gate", "reason": reason, "output": None,
                        "action": "kept out of the run" if how == "action" else RECORDED_ACTION,
                        "retry": "no: a safety rule"})
    return how != "jxl"


def encode(tiff, folder):
    del NOT_PERFECT[:]
    if left_out(tiff):
        return 0
    data = open(tiff, "rb").read()
    srcsum = hashlib.sha256(hashlib.sha256(data).digest()).hexdigest()[:16]
    fail = os.environ.get("FAKE_JXLPHOTO_FAIL", "")
    only = os.environ.get("FAKE_JXLPHOTO_ONLY", "")
    if only and only not in os.path.basename(tiff):
        fail = ""
    if fail == "exit":
        print("ERROR: the fake jxl-photo was told to fail", file=sys.stderr)
        return 1
    if fail == "none":
        return 0
    if fail == "srcsum":
        srcsum = "0" * 16
    match = re.search(rb"PAGES=(\d+)", data)
    pages = int(match.group(1)) if match else 1
    if fail == "verify":            # page 0 written, page 1 fails its check: jxl-photo's output
        name = os.path.basename(tiff)
        stem = os.path.splitext(name)[0]
        with open(os.path.join(folder, stem + ".jxl"), "wb") as handle:
            handle.write(SIGNATURE + box(b"xml ", xmp([f"jxlphoto-srcsum:{srcsum}"])))
        say(f"12:00:01 | ERROR | [2/2] ERROR page1 | {name} | round-trip verification FAILED "
            f"on page 1: mean ratio 0.412, PSNR 14.2 dB — brightness is not the source's")
        say("--------------------------------------------------")
        say("12:00:01 | INFO | Done: 1 OK | 0 overwrites | 0 skipped | 1 errors")
        say("12:00:01 | INFO | D50 patch: 0 applied | 2 skipped (already correct)")
        say("12:00:01 | INFO | Log: (the fake's log)")
        return 1
    stem = os.path.splitext(os.path.basename(tiff))[0]
    step = -(-len(data) // pages)
    written = pages - 1 if fail == "short" and pages > 1 else pages
    marks, classes = leftout_marks(data)
    every = [mark for page_marks in marks.values() for mark in page_marks]
    findings = [("metadata_left_out" if mark.split(":", 1)[0] == "metadata"
                 else "picture_left_out", mark) for mark in dict.fromkeys(every)]
    findings += [(np_class, np_class) for np_class in classes]
    for np_class, reason in findings:
        NOT_PERFECT.append({"file": tiff, "class": np_class, "reason": reason,
                            "output": os.path.join(folder, stem + ".jxl"),
                            "action": "source kept", "retry": "no: this route cannot carry it"})
    for page in range(written):
        name = stem if page == 0 else f"{stem}_page{page}"
        # the class marks (JP-17): a TIFF whose bytes say SCAN is a film scan, 8BIT
        # an 8-bit TIFF; PAGE<n>_EIGHT: only its page n is 8-bit (pages classed apart)
        eight = b"8BIT" in data or (b"PAGE%d_EIGHT" % page) in data
        tokens = [f"jxlphoto-src:{os.path.basename(tiff).replace(' ', '_')}",
                  f"jxlphoto-srcsum:{srcsum}", "jxlphoto-depth:16",
                  f"jxlphoto-origin:{'tiff8' if eight else 'tiff16'}"]
        if b"SCAN" in data:
            tokens.append("jxlphoto-scan:raw")
        if pages > 1:
            tokens += [f"jxlphoto-pages:{pages}", f"jxlphoto-page:{page}",
                       f"jxlphoto-mpg:{srcsum}"]
        tokens += [f"jxlphoto-leftout:{mark}" for mark in marks[None] + marks.get(page, [])]
        content = (SIGNATURE + box(b"ftyp", b"jxl \x00\x00\x00\x00jxl ")
                   + box(b"xml ", xmp(tokens)) + box(b"jxlc", data[page * step:(page + 1) * step]))
        with open(os.path.join(folder, name + ".jxl"), "wb") as handle:
            handle.write(content)
    if fail == "changed":                       # the TIFF changes while it is converted
        with open(tiff, "ab") as handle:
            handle.write(b"edited")
    return 0


def decode(folder, out):
    if os.environ.get("FAKE_JXLPHOTO_DECODE_FAIL"):
        print("ERROR: the fake decoder was told to fail", file=sys.stderr)
        return 1
    parts = []
    for name in sorted(os.listdir(folder)):
        if not name.lower().endswith(".jxl"):
            continue
        data = open(os.path.join(folder, name), "rb").read()
        page, payload = 0, b""
        for kind, content in boxes(data):
            if kind == b"xml ":
                found = re.search(rb"jxlphoto-page:(\d+)", content)
                page = int(found.group(1)) if found else 0
            elif kind == b"jxlc":
                payload = content
        parts.append((page, name, payload))
    if not parts:
        print("no JXL found", file=sys.stderr)
        return 1
    parts.sort()
    stem = re.sub(r"_page\d+$", "", os.path.splitext(parts[0][1])[0])
    with open(os.path.join(out, stem + ".tif"), "wb") as handle:
        handle.write(b"".join(payload for _page, _name, payload in parts))
    return 0


def transcode(source, folder, argv):
    """A JPEG -> <stem>.jxl (its bytes in a jxlc box, no XMP: as the real one
    keeps a JPEG rebuildable) + checksums.md5; with --format jpeg, a JXL ->
    <stem>.jpg rebuilt from those bytes. FAKE_JXLPHOTO_FAIL: exit, none, or
    mismatch (a JXL whose JPEG comes back different)."""
    stem = os.path.splitext(os.path.basename(source))[0]
    if "--format" in argv:
        if os.environ.get("FAKE_JXLPHOTO_DECODE_FAIL"):
            print("ERROR: the fake decoder was told to fail", file=sys.stderr)
            return 1
        payload = b""
        for kind, content in boxes(open(source, "rb").read()):
            if kind == b"jxlc":
                payload = content
        if os.environ.get("FAKE_JXLPHOTO_REBUILD_WRONG"):
            payload += b"!"                 # a rebuild that is not the original's bytes
        with open(os.path.join(folder, stem + ".jpg"), "wb") as handle:
            handle.write(payload)
        return 0
    if left_out(source):
        return 0
    data = open(source, "rb").read()
    fail = os.environ.get("FAKE_JXLPHOTO_FAIL", "")
    only = os.environ.get("FAKE_JXLPHOTO_ONLY", "")
    if only and only not in os.path.basename(source):
        fail = ""
    if fail == "exit":
        print("ERROR: EncodeImageJXL() failed (the fake was told to)", file=sys.stderr)
        return 1
    if fail == "none":
        return 0
    payload = data + (b"x" if fail == "mismatch" else b"")
    with open(os.path.join(folder, stem + ".jxl"), "wb") as handle:
        handle.write(SIGNATURE + box(b"ftyp", b"jxl \x00\x00\x00\x00jxl ")
                     + box(b"jbrd", b"reconstruction") + box(b"jxlc", payload))
    with open(os.path.join(folder, "checksums.md5"), "w", encoding="utf-8") as handle:
        handle.write(f"{hashlib.md5(data).hexdigest()}  {stem}.jxl\n")
    return 0


LOG = []


def say(line):
    """A line of jxl-photo's output: to the console and to this call's log."""
    print(line)
    LOG.append(line)


BACKENDS = {"encode": "jxl_tiff_encoder", "decode": "jxl_tiff_decoder",
            "transcode": "jxl_jpeg_transcoder"}


def write_log(argv, code):
    folder = os.environ.get("JXLPHOTO_LOG_DIR")
    if not folder or not argv or argv[0] not in BACKENDS or "--version" in argv:
        return
    folder = os.path.join(folder, BACKENDS[argv[0]])
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, f"{stamp():020d}_{os.getpid()}.log"), "w",
              encoding="utf-8") as handle:
        handle.write("\n".join([f"fake jxl-photo {' '.join(argv)}"] + LOG
                               + [f"exit {code}"]) + "\n")


_LAST_STAMP = [0]


def stamp():
    """time.time_ns(), never the same twice in this process: the clock ticks
    in steps, and a serve job follows the one before it within one tick."""
    _LAST_STAMP[0] = max(time.time_ns(), _LAST_STAMP[0] + 1)
    return _LAST_STAMP[0]


def record_call(argv):
    """The CALLS and ENVS files of one call (a serve job too)."""
    calls = os.environ.get("FAKE_JXLPHOTO_CALLS")
    if calls:                           # a folder: one file per call (calls run at once)
        os.makedirs(calls, exist_ok=True)
        name = f"{stamp():020d}_{os.getpid()}.json"
        with open(os.path.join(calls, name), "w", encoding="utf-8") as handle:
            json.dump(argv, handle)
    envs = os.environ.get("FAKE_JXLPHOTO_ENVS")
    if envs:
        os.makedirs(envs, exist_ok=True)
        name = f"{stamp():020d}_{os.getpid()}.json"
        with open(os.path.join(envs, name), "w", encoding="utf-8") as handle:
            json.dump({"argv": argv, "gettempdir": tempfile.gettempdir(),
                       **{key: value for key, value in os.environ.items()
                          if key.startswith("JXLPHOTO_") or key in ("TMPDIR", "TEMP", "TMP")}},
                      handle)


def leak_and_sleep(argv):
    """LEAK_TEMP and SLEEP of one call (a serve job too)."""
    if os.environ.get("FAKE_JXLPHOTO_LEAK_TEMP") and "--version" not in argv:
        with tempfile.NamedTemporaryFile("w", prefix="fake_jxlphoto_", suffix=".args",
                                         delete=False) as leaked:
            leaked.write("left behind\n")
    sleep = os.environ.get("FAKE_JXLPHOTO_SLEEP")
    if sleep and "--version" not in argv and len(argv) > 1:
        only = os.environ.get("FAKE_JXLPHOTO_SLEEP_ONLY", "")
        target = argv[1]
        names = os.listdir(target) if os.path.isdir(target) else [os.path.basename(target)]
        if not only or any(only in name for name in names):
            pids = os.environ.get("FAKE_JXLPHOTO_SLEEP_PIDS")
            if pids:
                os.makedirs(pids, exist_ok=True)
                with open(os.path.join(pids, f"{os.getpid()}.pid"), "w") as handle:
                    handle.write("waiting\n")
            time.sleep(float(sleep))


def percent_refusal():
    """JP-22: a temp folder with a '%' is refused before anything is written."""
    temp = tempfile.gettempdir()
    if "%" not in temp:
        return None
    return temp


def main(argv):
    if "--serve" in argv:
        return serve(argv[0], [item for item in argv[1:] if item != "--serve"])
    record_call(argv)
    temp = percent_refusal()
    if "--version" not in argv and temp:       # JP-22: refused before anything is written
        print("usage: fake_jxlphoto.py [-h] ...", file=sys.stderr)
        print(f"fake_jxlphoto.py: error: the temp folder has a '%' in its path ({temp}): "
              f"ExifTool reads a '%' in a file name as a format code, so it cannot keep its "
              f"files there. Set TEMP_DIR at the top of the script (or the TEMP and TMP "
              f"variables) to a folder without '%'.", file=sys.stderr)
        return 2
    leak_and_sleep(argv)
    code = run([item for item in argv if item != "--summary-json"])
    write_log(argv, code)
    if "--summary-json" in argv and "--version" not in argv:      # JP-26: last on stdout
        print("##JXLSUM## " + json.dumps({"script": BACKENDS.get(argv[0], "?"),
                                          "ok": int(code == 0), "errors": int(code != 0),
                                          "not_perfect": list(NOT_PERFECT)}))
    return code


ERROR_PREFIX = re.compile(r"^(?:\d\d:\d\d:\d\d \| )?ERROR(?: \| |:\s*)?")


def serve(command, options):
    """The serve mode: see the module docstring."""
    temp = percent_refusal()
    if temp:
        print(f"--serve cannot start: the temp folder has a '%' in its path ({temp})",
              file=sys.stderr)
        return 2
    mode = os.environ.get("FAKE_JXLPHOTO_SERVE", "")
    if mode == "refuse":
        print("usage: fake_jxlphoto.py [-h] ...", file=sys.stderr)
        print("fake_jxlphoto.py: error: unrecognized arguments: --serve", file=sys.stderr)
        return 2
    out = sys.stdout.buffer

    def answer(payload):
        out.write((json.dumps(payload, ensure_ascii=True) + "\n").encode("ascii"))
        out.flush()

    if mode == "garbage":
        out.write(b"hello\n")
        out.flush()
        sys.stdin.buffer.read()
        return 0
    pids = os.environ.get("FAKE_JXLPHOTO_SERVE_PIDS")
    if pids:
        os.makedirs(pids, exist_ok=True)
        with open(os.path.join(pids, f"{os.getpid()}.json"), "w", encoding="utf-8") as handle:
            json.dump({"pid": os.getpid(), "command": command, "options": options}, handle)
    log = None
    folder = os.environ.get("JXLPHOTO_LOG_DIR")
    if folder:
        folder = os.path.join(folder, BACKENDS[command])
        os.makedirs(folder, exist_ok=True)
        log = open(os.path.join(folder, f"{stamp():020d}_{os.getpid()}.log"), "a",
                   encoding="utf-8")

    def write(text):
        if log is not None:
            log.write(text + "\n")
            log.flush()

    answer({"serve": 1, "version": VERSION, "script": BACKENDS[command] + ".py"})
    jobs = failed = 0
    only = os.environ.get("FAKE_JXLPHOTO_ONLY", "")
    for raw in sys.stdin.buffer:
        text = raw.decode("utf-8-sig").strip()
        if not text:
            continue
        jobs += 1
        try:
            job = json.loads(text)
        except ValueError:
            failed += 1
            answer({"id": None, "exit": 2, "outputs": [], "error": "bad job: not JSON"})
            continue
        job_id = job.get("id") if isinstance(job, dict) else None
        job_id = job_id if isinstance(job_id, str) else None
        problem = None
        if (not isinstance(job, dict) or set(job) != {"id", "input", "output"}
                or not all(isinstance(job[key], str) for key in job)):
            problem = "bad job: it needs exactly the string keys id, input, output"
        elif not (os.path.isabs(job["input"]) and os.path.isabs(job["output"])):
            problem = "bad job: input and output must be absolute paths"
        elif not os.path.exists(job["input"]):
            problem = f"bad job: input does not exist: {job['input']}"
        elif not os.path.isdir(job["output"]):
            problem = f"bad job: output is not a folder: {job['output']}"
        if problem:
            failed += 1
            answer({"id": job_id, "exit": 2, "outputs": [], "error": problem})
            continue
        argv = [command, job["input"], job["output"], *options]
        record_call(argv)
        leak_and_sleep(argv)
        write(f"serve job {job_id}: {job['input']} -> {job['output']}")
        picked = not only or only in os.path.basename(job["input"])
        if mode == "die" and picked:
            os._exit(3)
        before = set(os.listdir(job["output"]))
        del LOG[:]
        del NOT_PERFECT[:]
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured), contextlib.redirect_stderr(captured):
            code = run(argv)
        for line in LOG:
            write(line)
        for line in captured.getvalue().splitlines():
            write(line)
        write(f"serve job {job_id}: exit {code}")
        outputs = sorted(set(os.listdir(job["output"])) - before)
        lines = [line.strip() for line in captured.getvalue().splitlines() if line.strip()]
        if code == 0:
            error = ""
        else:
            failed += 1
            errors = [ERROR_PREFIX.sub("", line, count=1) for line in lines
                      if "ERROR" in line][:2]
            error = " | ".join(errors) if errors else (lines[-1] if lines else "see the log")
        if mode == "wrongid" and picked:
            answer({"id": "x", "exit": code, "outputs": outputs, "error": error})
            continue
        if mode == "fatal" and picked:
            answer({"id": job_id, "exit": 2, "outputs": [], "error":
                    "RuntimeError: the fake was told to"})
            return 2
        answer({"id": job_id, "exit": code, "outputs": outputs, "error": error,
                "not_perfect": list(NOT_PERFECT)})
    answer({"end": True, "jobs": jobs, "failed": failed})
    return 0


def run(argv):
    if len(argv) >= 2 and argv[1] == "--version":
        print("jxl-photo" if VERSION == "none" else f"jxl-photo {VERSION}")
        return 0
    if argv[0] == "encode":
        return encode(argv[1], argv[2])
    if argv[0] == "decode":
        return decode(argv[1], argv[2])
    if argv[0] == "transcode":
        return transcode(argv[1], argv[2], argv)
    print(f"unknown command {argv}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
