#!/usr/bin/env python3
"""Turn a pasted chapter list into an FFmpeg FFMETADATA chapter file, and an M4B's
chapters back into a plain list.

Standard library only. Run it as a script or install it with pip.
"""

from __future__ import annotations

import argparse
import json
import locale
import re
import shutil
import subprocess
import sys
from fractions import Fraction

__version__ = "0.1.0"

PLACEHOLDER_MS = 60_000      # end of the last chapter when start times come without a total
DEFAULT_TOLERANCE = 10.0     # seconds the list's total may differ from the audio before a warning
NERO_LIMIT = 255             # players that read only the Nero chapter list show this many

# h:mm:ss, mm:ss, either with .mmm or ,mmm. Not part of a longer run of digits and colons.
_CLOCK = re.compile(r"(?<![\d:.,])(?:(\d{1,3}):)?(\d{1,3}):(\d{2})(?:[.,](\d{1,3}))?(?![\d:]|[.,]\d)")
# 1h 2m 3s, 2m3s, 45s, 1 hr 5 min, 3.5s
_UNITS = re.compile(
    r"(?<![\w.])(?=\d)"
    r"(?:(\d+)\s?h(?:ours?|rs?)?(?![a-z]))?\s*"
    r"(?:(\d+)\s?m(?:in(?:ute)?s?)?(?![a-z]))?\s*"
    r"(?:(\d+(?:\.\d+)?)\s?s(?:ec(?:ond)?s?)?(?![a-z]))?"
    r"(?<!\s)(?!\w)",
    re.I,
)
# A row number in front of a line: "1. ", "1) ", "1 - ", or "1 " before the time itself.
_ROW = re.compile(r"^\d{1,3}(?:[.)]\s+|\s+[-–—]\s+|\s+(?=\d))")
_CELLS = re.compile(r"\t| {2,}")


class ChapterError(Exception):
    """A problem that stops the tool: no times found, ffprobe failed, and so on."""


def _match_ms(m: re.Match) -> int | None:
    """Milliseconds for a _CLOCK or _UNITS match, or None when it isn't a real time."""
    if m.re is _CLOCK:
        h, mins, secs, frac = m.groups()
        mins, secs = int(mins), int(secs)
        if secs > 59 or (h is not None and mins > 59):
            return None
        ms = ((int(h or 0) * 60 + mins) * 60 + secs) * 1000
        return ms + (int((frac + "00")[:3]) if frac else 0)
    h, mins, secs = m.groups()
    if h is None and mins is None and secs is None:
        return None
    return (int(h or 0) * 3600 + int(mins or 0) * 60) * 1000 + round(Fraction(secs or "0") * 1000)


def _times(text: str) -> list[tuple[re.Match, int]]:
    """Every time in a piece of text, clock times first; unit times only when there are none."""
    for pattern in (_CLOCK, _UNITS):
        found = [(m, ms) for m in pattern.finditer(text) if (ms := _match_ms(m)) is not None]
        if found:
            return found
    return []


def parse_time(text: str, plain_seconds: bool = True) -> int | None:
    """A whole string read as one duration, in milliseconds; None if it isn't one.
    Accepts h:mm:ss[.mmm], mm:ss, 1h 2m 3s and, with plain_seconds, a number of seconds."""
    text = text.strip()
    if plain_seconds and re.fullmatch(r"\d+(?:\.\d+)?", text):
        return round(Fraction(text) * 1000)
    for pattern in (_CLOCK, _UNITS):
        m = pattern.fullmatch(text)
        if m and (ms := _match_ms(m)) is not None:
            return ms
    return None


def _tidy(title: str) -> str:
    title = re.sub(r"[(\[]\s*[)\]]", " ", title)       # brackets the time sat in
    title = re.sub(r"\s+", " ", title)
    return title.strip(" -–—|·:,;")


def _options(line: str):
    """How a line could be read: a fixed (title, ms) for a table row, or the
    readings with the time at the start, at the end, and the last time found."""
    cells = [c.strip() for c in _CELLS.split(line) if c.strip()]
    if len(cells) > 1:
        timed = [i for i, c in enumerate(cells) if parse_time(c.strip("()[] "), plain_seconds=False) is not None]
        if timed:
            ms = parse_time(cells[timed[-1]].strip("()[] "), plain_seconds=False)
            rest = [c for i, c in enumerate(cells) if i not in timed]
            title = " ".join(rest)
            if timed[0] != 0:                            # a number can lead the line only if the time doesn't
                if len(rest) > 1 and re.fullmatch(r"\d{1,3}[.)]?", rest[0]):
                    title = " ".join(rest[1:])           # a row-number column
                elif len(rest) == 1:
                    title = _ROW.sub("", title, count=1) or title
            return {"fixed": (_tidy(title), ms)}
    body = _ROW.sub("", line, count=1)
    found = _times(body)
    if not found:
        return None

    def reading(m, ms):
        return _tidy(body[:m.start()] + " " + body[m.end():]), ms

    out = {"last": reading(*found[-1])}
    if found[0][0].start() == 0:
        out["lead"] = reading(*found[0])
    if not body[found[-1][0].end():].strip(" )]."):
        out["tail"] = reading(*found[-1])
    return out


def parse_list(text: str) -> tuple[list[tuple[str, int]], list[int]]:
    """Read a pasted list: one chapter per line, a title and a time. Returns the
    (title, ms) rows and the numbers of the non-empty lines that had no time.

    A table row (cells split by tabs or two or more spaces) takes its last cell that
    is a time. Otherwise a line with a time at both ends is read the way most lines
    in the list are read: "00:05:00 Meeting at 10:30" takes the first time in a list of
    start-first lines, "3:10 to Yuma 41:07" the last in a list of time-last lines."""
    lines = text.lstrip("﻿").splitlines()
    options, skipped = [], []
    for n, line in enumerate(lines, 1):
        line = line.strip()
        if not line:
            continue
        o = _options(line)
        if o is None:
            skipped.append(n)
        else:
            options.append(o)
    lead = sum("lead" in o for o in options)
    tail = sum("tail" in o for o in options)
    order = ("lead", "tail") if lead >= tail else ("tail", "lead")
    rows = []
    for o in options:
        title, ms = o.get("fixed") or o.get(order[0]) or o.get(order[1]) or o["last"]
        rows.append((title, ms))
    return rows, skipped


def detect_kind(values: list[int]) -> str:
    """'starts' when the times begin at 0 and rise, else 'lengths'."""
    if values and values[0] == 0 and all(b > a for a, b in zip(values, values[1:])):
        return "starts"
    return "lengths"


def build_chapters(rows, kind, total_ms=None, tolerance_ms=round(DEFAULT_TOLERANCE * 1000)):
    """(title, start, end) chapters from parsed rows, and a list of warnings."""
    warnings, chapters = [], []
    rows = [(title or "Chapter {}".format(i + 1), ms) for i, (title, ms) in enumerate(rows)]
    if kind == "lengths":
        at = 0
        for title, ms in rows:
            chapters.append([title, at, at + ms])
            at += ms
        if total_ms is not None and chapters:
            if abs(at - total_ms) > tolerance_ms:
                warnings.append("the lengths add up to {}, the audio is {}: the last chapter now ends at the end of the "
                                "audio. Check the list is for the same edition.".format(format_ms(at), format_ms(total_ms)))
            chapters[-1][2] = total_ms
    else:
        for i, (title, ms) in enumerate(rows):
            end = rows[i + 1][1] if i + 1 < len(rows) else None
            chapters.append([title, ms, end])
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
    converted from each chapter's own time base, which differs between FFmpeg builds."""
    data = json.loads(_run_ffprobe(["-print_format", "json", "-show_chapters", path]) or "{}")
    chapters = []
    for i, c in enumerate(data.get("chapters", [])):
        tb = Fraction(c["time_base"])
        title = (c.get("tags") or {}).get("title") or "Chapter {}".format(i + 1)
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
  A leading row number is dropped. Lines with no time are skipped and reported.

  The times are read as start times when they begin at 0 and rise, and as lengths
  otherwise; --starts or --lengths overrides that. Start times without --total or
  --audio leave the last chapter's end unknown: it is set {placeholder} s after its start,
  with a warning.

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

        kind = "starts" if args.starts else "lengths" if args.lengths else detect_kind([ms for _, ms in rows])
        if not (args.starts or args.lengths):
            _say("note", "read the times as start times; use --lengths if they are lengths" if kind == "starts"
                 else "read the times as chapter lengths; use --starts if they are start times")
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
