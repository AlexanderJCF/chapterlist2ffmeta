#!/usr/bin/env python3
"""Turn a pasted chapter list into an FFmpeg FFMETADATA chapter file, and an M4B's
chapters back into a plain list.

Standard library only. Run it as a script or install it with pip.
"""

import argparse
import itertools
import json
import locale
import math
import re
import shutil
import subprocess
import sys
from decimal import Decimal, InvalidOperation
from fractions import Fraction

__version__ = "0.1.0"

PLACEHOLDER_MS = 60_000      # end of the last chapter when start times come without a total
DEFAULT_TOLERANCE = 10.0     # seconds the list's total may differ from the audio before a warning
NERO_LIMIT = 255             # players that read only the Nero chapter list show this many

UNIT_SECONDS = {
    "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600,
    "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
    "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1,
}
WRAPPING = "()[],;."         # characters a time may be wrapped in or followed by: "(12:34)", "5:00."
DASHES = ("-", "\u2013", "\u2014")
SEPARATORS = " -\u2013\u2014|\u00b7:,;"   # trimmed from both ends of a title
_CELLS = re.compile(r"\t| {2,}")   # table cells: tabs, or runs of two or more spaces
# Something shaped like a clock time: digits with colons, points or commas between them,
# not part of a word. clock_ms decides whether it really is one. A dash or a bracket
# may touch it: "Prologue-5:00", "Prologue(5:00)", "5:00-Prologue".
_CLOCK_LIKE = re.compile(r"(?<!\w)\d[\d:.,]*\d(?!\w)")
_UNIT_NAMES = "hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s"
# One number with its own unit: "45m", "1 hr", "3.5s".
_PIECE = re.compile(r"(\d+(?:\.\d+)?) ?(" + _UNIT_NAMES + ")", re.I)
# A unit time: one or more of those in a row, not glued to a word or a decimal point.
# Every number needs its own unit, so in "Chapter 1 45m" the 1 stays in the title.
_UNIT_TIME = re.compile(r"(?<![\w.])(?:\d+(?:\.\d+)? ?(?:" + _UNIT_NAMES + r") ?)+(?<! )(?!\w)", re.I)


class ChapterError(Exception):
    """A problem that stops the tool: no times found, ffprobe failed, and so on."""


def _digits(text):
    return text.isascii() and text.isdigit()


def clock_ms(text):
    """'1:02:03', '62:03', '1:02:03.250' or '1:02:03,25' in milliseconds; None for anything else."""
    *larger, last = text.split(":")
    if len(larger) not in (1, 2) or not all(map(_digits, larger)) or len(larger[0]) > 3:
        return None
    # the seconds field: two digits, then optionally a decimal mark and one to three digits
    if not (_digits(last[:2]) and (len(last) == 2 or (last[2:3] in (".", ",") and _digits(last[3:]) and len(last) <= 6))):
        return None
    hours, minutes = (int(larger[0]), larger[1]) if len(larger) == 2 else (0, larger[0])
    if int(last[:2]) > 59 or (len(larger) == 2 and (len(minutes) > 2 or int(minutes) > 59)):
        return None
    return (hours * 3600 + int(minutes) * 60) * 1000 + int(Decimal(last.replace(",", ".")) * 1000)


def _unit_times(text):
    """(start, end, ms) for each unit time. Pieces join while their units get smaller
    ("1h 2m 3s"); a unit as large as the one before starts a new time, so in
    "The 1990s 4m" the 1990s and the 4m are separate."""
    found = []
    for run in _UNIT_TIME.finditer(text):
        for piece in _PIECE.finditer(run.group()):
            size = UNIT_SECONDS[piece.group(2).lower()]
            start, end = run.start() + piece.start(), run.start() + piece.end()
            ms = Decimal(piece.group(1)) * size * 1000
            if found and found[-1][4] is run and found[-1][3] > size:
                found[-1][1:4] = [end, found[-1][2] + ms, size]
            else:
                found.append([start, end, ms, size, run])
    return [(start, end, int(ms)) for start, end, ms, _, _ in found]


def _clock_times(text):
    return [(m.start(), m.end(), ms) for m in _CLOCK_LIKE.finditer(text) if (ms := clock_ms(m.group())) is not None]


def _find_times(text):
    """(start, end, ms) for each time in the text. Clock times win; unit times
    count only when there is no clock time."""
    found = _clock_times(text)
    if not found:
        found = _unit_times(text)
    return found


def _whole_time(text):
    """The text read as exactly one time, in milliseconds, or None."""
    found = _find_times(text)
    return found[0][2] if len(found) == 1 and found[0][:2] == (0, len(text)) else None


def parse_time(text, plain_seconds=True):
    """A whole string read as one duration, in milliseconds; None if it isn't one.
    Accepts h:mm:ss[.mmm], mm:ss, 1h 2m 3s and, with plain_seconds, a number of seconds."""
    text = text.strip()
    ms = _whole_time(text)
    if ms is None and plain_seconds:
        try:
            seconds = Decimal(text)
        except InvalidOperation:
            return None
        ms = int(seconds * 1000) if seconds.is_finite() and seconds >= 0 else None
    return ms


def _row_number(tokens):
    """How many leading tokens are a row number: "1." or "1)", "1 -", or a bare "1"
    straight before a clock time ("1 0:05:00 Title"). A bare number before a word
    ("24 7 Living") is part of the title."""
    if len(tokens) < 2:
        return 0
    head = tokens[0].rstrip(".)")
    if not (_digits(head) and len(head) <= 3):
        return 0
    if head != tokens[0]:
        return 1
    if tokens[1] in DASHES:
        return 2
    clocks = _clock_times(tokens[1])
    return 1 if clocks and not tokens[1][:clocks[0][0]].strip("([") else 0


def _tidy(title):
    title = " ".join(re.sub(r"[(\[]\s*[)\]]", " ", title).split())   # brackets the time sat in
    title = title.strip(SEPARATORS)
    if not title.endswith("..."):            # a full stop or a stray ".." beside the time; keep an ellipsis
        title = title.rstrip(".").rstrip(SEPARATORS)
    return title


def _readings(line):
    """How a line could be read. A table row has one reading, under "row"; other lines
    have "last" (the last time on the line) and, when they apply, "lead" (a time
    that starts the line) and "tail" (one that ends it). None when there's no time."""
    cells = [c.strip() for c in _CELLS.split(line) if c.strip()]
    if len(cells) > 1:
        times = [(i, _whole_time(c.strip(WRAPPING + " "))) for i, c in enumerate(cells)]
        times = [(i, ms) for i, ms in times if ms is not None]
        if times:
            # The last time cell is the chapter's; other time cells (a start column beside a
            # length column) are left out of the title.
            ms = times[-1][1]
            timed = {i for i, _ in times}
            words = [c for i, c in enumerate(cells) if i not in timed]
            if words and times[0][0] > 0:          # a row number can only lead the line
                if len(words) > 1 and _digits(words[0].rstrip(".)")) and len(words[0].rstrip(".)")) <= 3:
                    words = words[1:]
                else:
                    tokens = words[0].split()
                    drop = _row_number(tokens)
                    if drop < len(tokens):
                        words[0] = " ".join(tokens[drop:])
            return {"row": (_tidy(" ".join(words)), ms)}
    drop = _row_number(line.split())
    parts = line.split(None, drop)
    body = parts[drop] if len(parts) > drop else ""
    times = _find_times(body)
    if not times:
        return None

    def reading(start, end, ms):
        return _tidy(body[:start] + " " + body[end:]), ms

    out = {"last": reading(*times[-1])}
    if not body[:times[0][0]].strip(" ([{"):
        out["lead"] = reading(*times[0])
    if not body[times[-1][1]:].strip(" )]}.,;"):
        out["tail"] = reading(*times[-1])
    return out


def parse_list(text):
    """Read a pasted list, one chapter per line with a title and a time. Returns the
    (title, ms) rows and the numbers of the non-empty lines that had no time.

    A table row (cells split by tabs or two or more spaces) takes its last cell that
    is a time. On other lines, when there is a time at both ends, the list decides:
    if more lines start with a time than end with one, the first time is the chapter's
    ("00:12:40 Lunch at 12:30"), otherwise the last ("4:50 from Harbour Lane 12:00").
    Untitled chapters are numbered."""
    if text.startswith("\ufeff"):
        text = text[1:]
    readings, timeless = [], []
    for number, line in enumerate(text.split("\n"), 1):
        line = line.strip()
        if line:
            r = _readings(line)
            if r is None:
                timeless.append(number)
            else:
                readings.append(r)
    starting = sum(1 for r in readings if "lead" in r)
    ending = sum(1 for r in readings if "tail" in r)
    prefer = ("lead", "tail") if starting >= ending else ("tail", "lead")
    rows = []
    for r in readings:
        title, ms = r.get("row") or r.get(prefer[0]) or r.get(prefer[1]) or r["last"]
        rows.append((title or "Chapter {}".format(len(rows) + 1), ms))
    return rows, timeless


def detect_kind(values):
    """Start times or lengths. A list whose first time is 0 is start times, since no
    chapter lasts no time at all; anything else is lengths."""
    return "starts" if values[:1] == [0] else "lengths"


def kind_warnings(values, kind, guessed=True):
    """Warnings about how the times were read; guessed is False when --starts or
    --lengths said which they are."""
    warnings = []
    rising = len(values) >= 3 and all(values[k] < values[k + 1] for k in range(len(values) - 1))
    if kind == "lengths" and rising and guessed:
        warnings.append("the times rise like start times; use --starts if they are")
    if kind == "starts" and values and values[0] > 0:
        warnings.append("the first chapter starts at {}, so the audio before it has no chapter".format(
            format_ms(values[0])))
    return warnings


def build_chapters(rows, kind, total_ms=None, tolerance_ms=round(DEFAULT_TOLERANCE * 1000)):
    """(title, start, end) chapters from parsed rows, and a list of warnings."""
    warnings, chapters = [], []
    if kind != "starts":
        ends = list(itertools.accumulate(ms for _, ms in rows))      # lengths: each ends at the running total
        chapters = [[title, end - ms, end] for (title, ms), end in zip(rows, ends)]
        at = ends[-1] if ends else 0
        if total_ms is not None and chapters:
            if abs(at - total_ms) > tolerance_ms:
                warnings.append("the lengths add up to {}, the audio is {}: the last chapter now ends at the end of the "
                                "audio. Check the list is for the same edition.".format(format_ms(at), format_ms(total_ms)))
            chapters[-1][2] = total_ms
    else:
        following = [ms for _, ms in rows[1:]] + [None]       # each chapter ends where the next starts
        chapters = [[title, start, end] for (title, start), end in zip(rows, following)]
        if chapters:
            if total_ms is not None:
                chapters[-1][2] = total_ms
            else:
                chapters[-1][2] = chapters[-1][1] + PLACEHOLDER_MS
                warnings.append("start times don't say where the last chapter ends, so it ends {} s after its start. "
                                "FFmpeg stores that end as given; pass --total or --audio to end it at the end of the "
                                "audio.".format(PLACEHOLDER_MS // 1000))
    return [tuple(c) for c in chapters], warnings


def validate(chapters, total_ms=None) -> list[str]:
    """Errors in a chapter list: out of order, duplicate starts, overlaps, zero or
    negative length, and chapters that start at or after the end of the audio."""
    errors = []

    def name(i):
        return 'chapter {} ("{}")'.format(i + 1, chapters[i][0])

    for i, (_, start, end) in enumerate(chapters):
        if i:
            prev_start, prev_end = chapters[i - 1][1], chapters[i - 1][2]
            if start < prev_start:
                errors.append("{} starts at {}, before chapter {} at {}: out of order".format(
                    name(i), format_ms(start), i, format_ms(prev_start)))
            elif start == prev_start:
                errors.append("{} starts at {}, the same time as chapter {}".format(name(i), format_ms(start), i))
            elif start < prev_end:
                errors.append("{} starts at {}, before chapter {} ends at {}: they overlap".format(
                    name(i), format_ms(start), i, format_ms(prev_end)))
        if end == start:
            errors.append("{} has zero length (starts and ends at {})".format(name(i), format_ms(start)))
        elif end < start:
            errors.append("{} ends at {}, before it starts at {}".format(name(i), format_ms(end), format_ms(start)))
        if total_ms is not None and start >= total_ms:
            errors.append("{} starts at {}, at or after the end of the audio ({})".format(
                name(i), format_ms(start), format_ms(total_ms)))
    return errors


def escape(value: str) -> str:
    """Escape a value for an FFMETADATA file: '=', ';', '#', '\\' and newlines get a backslash."""
    return re.sub(r"([\\=;#\n])", r"\\\1", value.replace("\r", ""))


def to_ffmetadata(chapters) -> str:
    out = [";FFMETADATA1"]
    for title, start, end in chapters:
        out += ["", "[CHAPTER]", "TIMEBASE=1/1000", "START={}".format(start), "END={}".format(end),
                "title=" + escape(title)]
    return "\n".join(out) + "\n"


def format_ms(ms: int, with_ms: bool | None = None) -> str:
    """h:mm:ss, with .mmm when the time has milliseconds (or when with_ms says so)."""
    sign, ms = ("-", -ms) if ms < 0 else ("", ms)
    secs, rest = divmod(ms, 1000)
    text = "{}{}:{:02d}:{:02d}".format(sign, secs // 3600, secs // 60 % 60, secs % 60)
    if with_ms or (with_ms is None and rest):
        text += ".{:03d}".format(rest)
    return text


def to_list(chapters, lengths: bool = False) -> str:
    """'start  title' lines (or 'length  title'), which parse_list reads back."""
    values = [end - start if lengths else start for _, start, end in chapters]
    with_ms = any(v % 1000 for v in values)
    return "".join("{}  {}\n".format(format_ms(v, with_ms), " ".join(title.split()))
                   for v, (title, _, _) in zip(values, chapters))


def _ffprobe() -> str:
    exe = shutil.which("ffprobe")
    if not exe:
        raise ChapterError("ffprobe was not found on PATH; install FFmpeg, or give the length with --total")
    return exe


def _run_ffprobe(args) -> str:
    p = subprocess.run([_ffprobe(), "-v", "error", *args], capture_output=True)
    if p.returncode:
        raise ChapterError("ffprobe failed: " + p.stderr.decode("utf-8", "replace").strip())
    return p.stdout.decode("utf-8")


def audio_ms(path: str) -> int:
    """The length of an audio file in milliseconds, from ffprobe."""
    out = _run_ffprobe(["-show_entries", "format=duration", "-of", "csv=p=0", path]).strip()
    try:
        return round(Fraction(out) * 1000)
    except (ValueError, ZeroDivisionError):
        raise ChapterError("ffprobe gave no length for {}".format(path)) from None


def read_m4b(path: str):
    """A file's chapters as (title, start_ms, end_ms), read with ffprobe. Times are
    converted from each chapter's own time base: FFmpeg 8.1 stores 1/1000, FFmpeg 9 a
    time base taken from the file's streams (1/44100 for 44.1 kHz audio)."""
    data = json.loads(_run_ffprobe(["-print_format", "json", "-show_chapters", path]) or "{}")
    chapters = []
    for number, c in enumerate(data.get("chapters", []), 1):
        tb = Fraction(c["time_base"])
        title = (c.get("tags") or {}).get("title") or f"Chapter {number}"
        chapters.append((title, round(c["start"] * tb * 1000), round(c["end"] * tb * 1000)))
    return chapters


def _read_text(path: str) -> str:
    if path == "-":
        if sys.stdin.isatty():
            print("Paste the list, then press Ctrl+Z and Enter (Windows) or Ctrl+D (macOS, Linux).", file=sys.stderr)
        data = sys.stdin.buffer.read()
    else:
        with open(path, "rb") as f:
            data = f.read()
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode(locale.getpreferredencoding(False), "replace")


def _write(text: str, path: str | None) -> None:
    """UTF-8 without a byte order mark and with \\n line endings: FFmpeg refuses a
    chapter file that starts with a BOM."""
    if path and path != "-":
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    elif sys.stdout.isatty():
        sys.stdout.write(text)
    else:
        sys.stdout.flush()
        sys.stdout.buffer.write(text.encode("utf-8"))
        sys.stdout.buffer.flush()


EXAMPLES = """\
examples:
  # a list of chapter lengths copied from a web page, ended at the book's real length
  chapterlist2ffmeta lengths.txt --audio book.m4b -o chapters.txt

  # start times typed or pasted at the keyboard, with the book's length given
  chapterlist2ffmeta --total 5:42:10 -o chapters.txt

  # the chapters already in a book, as start times or as lengths
  chapterlist2ffmeta --from-m4b book.m4b
  chapterlist2ffmeta --from-m4b book.m4b --lengths

  # then write the chapters into a copy of the book without re-encoding
  ffmpeg -i book.m4b -i chapters.txt -map 0:a -map 0:v? -map_metadata 0 -map_chapters 1 -c copy -disposition:v attached_pic -movflags +faststart book-chaptered.m4b

input lines:
  Each line holds a title and a time, in any order: 0:00:00 Prologue, Prologue 12:34,
  1. Chapter One (1:02:03.250), Chapter Two 1h 2m 3s, or a table row copied with tabs.
  Lines with no time are skipped and reported. A number in front of a line is a row
  number, and dropped, when it ends in . or ), is followed by a dash, or comes straight
  before a time. In a table row the last cell that is a time is the chapter's; other
  time cells (a start column beside a length column) are left out of the title, so a
  title that is nothing but a time is lost there.

  The times are read as start times when the first is 0 (no chapter lasts no time at
  all), and as lengths otherwise; --starts or --lengths overrides that. Start times
  without --total or --audio leave the last chapter's end unknown: it is set {placeholder} s
  after its start, with a warning.

exit status:
  0 done, perhaps with warnings; 1 errors found, in which case no chapter file is written
  (--from-m4b still prints the list, then the problems); 2 bad options.
""".format(placeholder=PLACEHOLDER_MS // 1000)


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="chapterlist2ffmeta",
        description="Turn a chapter list (titles with start times or lengths) into an FFmpeg FFMETADATA "
                    "chapter file, or list the chapters already in an M4B.",
        epilog=EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("input", nargs="?", default="-", help="the chapter list, a text file; - or nothing reads standard input")
    p.add_argument("-o", "--output", help="write here instead of standard output (UTF-8, no byte order mark)")
    kind = p.add_mutually_exclusive_group()
    kind.add_argument("--starts", action="store_true", help="the times are start times")
    kind.add_argument("--lengths", action="store_true",
                      help="the times are chapter lengths; with --from-m4b, print lengths instead of start times")
    total = p.add_mutually_exclusive_group()
    total.add_argument("--total", metavar="DURATION",
                       help="the audio's length (h:mm:ss[.mmm], 1h 2m 3s or seconds): ends the last chapter there")
    total.add_argument("--audio", metavar="FILE", help="read the audio's length from this file with ffprobe")
    p.add_argument("--tolerance", type=float, default=DEFAULT_TOLERANCE, metavar="SECONDS",
                   help="warn when the lengths' total differs from the audio by more than this (default %(default)g)")
    p.add_argument("--from-m4b", metavar="FILE", help="list the chapters in FILE (needs ffprobe)")
    p.add_argument("--version", action="version", version="%(prog)s " + __version__)
    return p


def _say(kind: str, message: str) -> None:
    print("{}: {}".format(kind, message), file=sys.stderr)


def main(argv=None) -> int:
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(errors="backslashreplace")
    parser = _parser()
    args = parser.parse_args(argv)
    if not math.isfinite(args.tolerance) or args.tolerance < 0:
        parser.error("--tolerance must be a number of seconds, 0 or more")
    try:
        if args.from_m4b:
            if args.input != "-" or args.starts or args.total or args.audio:
                parser.error("--from-m4b takes only -o and --lengths")
            chapters = read_m4b(args.from_m4b)
            if not chapters:
                _say("warning", "{} has no chapters".format(args.from_m4b))
            errors = validate(chapters)
            _write(to_list(chapters, args.lengths), args.output)
            for e in errors:
                _say("error", e)
            return 1 if errors else 0

        if args.total is not None:
            total_ms = parse_time(args.total)
            if total_ms is None:
                parser.error("--total: can't read {!r} as a duration".format(args.total))
        elif args.audio:
            total_ms = audio_ms(args.audio)
        else:
            total_ms = None

        rows, skipped = parse_list(_read_text(args.input))
        if skipped:
            shown = ", ".join(map(str, skipped[:10])) + (", ..." if len(skipped) > 10 else "")
            _say("warning", "skipped {} line{} with no time (line {})".format(
                len(skipped), "" if len(skipped) == 1 else "s", shown))
        if not rows:
            raise ChapterError("no chapter times found in the input")

        times = [row[1] for row in rows]
        guessed = not (args.starts or args.lengths)
        kind = "starts" if args.starts else "lengths" if args.lengths else detect_kind(times)
        if guessed:
            _say("note", "read the times as start times; use --lengths if they are lengths" if kind == "starts"
                 else "read the times as chapter lengths; use --starts if they are start times")
        for w in kind_warnings(times, kind, guessed):
            _say("warning", w)
        chapters, warnings = build_chapters(rows, kind, total_ms, round(args.tolerance * 1000))
        for w in warnings:
            _say("warning", w)
        errors = validate(chapters, total_ms)
        if errors:
            for e in errors:
                _say("error", e)
            _say("error", "nothing written")
            return 1
        if len(chapters) > NERO_LIMIT:
            _say("warning", "{} chapters: players that read only the Nero chapter list show the first {}".format(
                len(chapters), NERO_LIMIT))
        _write(to_ffmetadata(chapters), args.output)
        if args.output and args.output != "-":
            _say("note", "wrote {} chapter{} to {}".format(len(chapters), "" if len(chapters) == 1 else "s", args.output))
        return 0
    except (ChapterError, OSError) as e:
        _say("error", str(e))
        return 1


if __name__ == "__main__":
    sys.exit(main())
