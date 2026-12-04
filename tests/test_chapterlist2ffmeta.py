import json
import shutil
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import chapterlist2ffmeta as c  # noqa: E402

SCRIPT = ROOT / "chapterlist2ffmeta.py"
HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
needs_ffmpeg = pytest.mark.skipif(not HAVE_FFMPEG, reason="FFmpeg and ffprobe are not on PATH")


def run(*args, stdin=b""):
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], input=stdin, capture_output=True)


# ── times ──────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text, ms", [
    ("1:02:03", 3_723_000),
    ("01:02:03", 3_723_000),
    ("62:03", 3_723_000),
    ("2:03", 123_000),
    ("1:02:03.250", 3_723_250),
    ("1:02:03.5", 3_723_500),
    ("1:02:03,25", 3_723_250),
    ("1h 2m 3s", 3_723_000),
    ("1h2m3s", 3_723_000),
    ("2m 3s", 123_000),
    ("45s", 45_000),
    ("1 hr 5 min", 3_900_000),
    ("3.5s", 3_500),
    ("90", 90_000),
    ("90.25", 90_250),
])
def test_parse_time(text, ms):
    assert c.parse_time(text) == ms


@pytest.mark.parametrize("text", ["1:60", "1:75:00", "abc", "", "1:2", "Chapter 3", "30s 2m", "1h 1h", "1 45m", "5 months"])
def test_parse_time_rejects(text):
    assert c.parse_time(text) is None


# ── lines ──────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("line, title, ms", [
    ("0:00:00 Prologue", "Prologue", 0),
    ("Prologue 12:34", "Prologue", 754_000),
    ("Prologue - 1:02:03.250", "Prologue", 3_723_250),
    ("Chapter 1 (12:34)", "Chapter 1", 754_000),
    ("Chapter Two 1h 2m 3s", "Chapter Two", 3_723_000),
    ("1. Prologue 5:00", "Prologue", 300_000),
    ("12) Prologue 5:00", "Prologue", 300_000),
    ("3 - Prologue 5:00", "Prologue", 300_000),
    ("1 00:05:00 Title", "Title", 300_000),
    ("24 7 Living 5:00", "24 7 Living", 300_000),
    ("40 Winks for Owls 3:00", "40 Winks for Owls", 180_000),
    ("00:12:40 Lunch at 12:30", "Lunch at 12:30", 760_000),
    ("4:50 from Harbour Lane\t00:27:44", "4:50 from Harbour Lane", 1_664_000),
    ("2049\t12:00", "2049", 720_000),
    ("2049 12:00", "2049", 720_000),
    ("14\tChapter 9: The Lantern Keeper\t00:52:18", "Chapter 9: The Lantern Keeper", 3_138_000),
    ("1.\tPrologue\t5:00", "Prologue", 300_000),
    ("Prologue.  5:00", "Prologue", 300_000),
    ("Prologue 5:00.", "Prologue", 300_000),
    ("And then...  5:00", "And then...", 300_000),
    ("Prologue ( 5:00 )", "Prologue", 300_000),
    ("Prologue 1 hr 5 min", "Prologue", 3_900_000),
    ("Kettle\t0:00:00\t0:05:00", "Kettle", 300_000),
    ("Été à Montréal – 終章  0:01:00", "Été à Montréal – 終章", 60_000),
    ("Mud\\Brick = home; #1  4:00", "Mud\\Brick = home; #1", 240_000),
    # a number in the title never joins a unit time: each number needs its own unit
    ("Chapter 1 45m", "Chapter 1", 2_700_000),
    ("Ch 1 1h 2m", "Ch 1", 3_720_000),
    ("Part 3 45m", "Part 3", 2_700_000),
    ("Book 7 30s", "Book 7", 30_000),
    ("Chapter 2 1 hr 5 min", "Chapter 2", 3_900_000),
    ("Chapter 5 1.5h", "Chapter 5", 5_400_000),
    ("Book 1 h 30m", "Book", 5_400_000),
    ("The 1990s 4m", "The 1990s", 240_000),       # s then m: a larger unit starts a new time           # "1 h" is a number with its unit
    # a clock time touching the title through a dash or a bracket
    ("Prologue-5:00", "Prologue", 300_000),
    ("Prologue(5:00)", "Prologue", 300_000),
    ("Prologue\u20135:00", "Prologue", 300_000),
    ("Prologue\u20145:00", "Prologue", 300_000),
    ("5:00-Prologue", "Prologue", 300_000),
    ("(5:00) Prologue", "Prologue", 300_000),
    # a stray ".." beside the time goes; an ellipsis stays
    ("Prologue 05:00 ..", "Prologue", 300_000),
    ("Prologue ... 05:00", "Prologue ...", 300_000),
])
def test_parse_line(line, title, ms):
    assert c.parse_list(line) == ([(title, ms)], [])


def test_time_at_both_ends_follows_the_rest_of_the_list():
    ends = c.parse_list("Intro 1:00\n4:50 from Harbour Lane 41:07\nEnd 2:00")[0]
    assert ends[1] == ("4:50 from Harbour Lane", 2_467_000)
    starts = c.parse_list("0:00 Intro\n4:50 from Harbour Lane 41:07\n50:00 End")[0]
    assert starts[1] == ("from Harbour Lane 41:07", 290_000)


def test_a_title_that_is_only_a_time_is_lost_in_a_table_row():
    # documented: the last time cell is the chapter's, other time cells are dropped
    assert c.parse_list("5:00\t0:00:30")[0] == [("Chapter 1", 30_000)]


def test_lines_without_times_are_skipped_and_reported():
    rows, skipped = c.parse_list("﻿Title\tLength\n\nPrologue\t5:00\nnotes\nOne\t6:00\n")
    assert rows == [("Prologue", 300_000), ("One", 360_000)]
    assert skipped == [1, 4]


def test_empty_title_gets_a_number():
    rows, _ = c.parse_list("0:00\n5:00 Two")
    chapters, _ = c.build_chapters(rows, "starts", 600_000)
    assert [t for t, _, _ in chapters] == ["Chapter 1", "Two"]


# ── starts or lengths ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("values, kind", [
    ([0, 300_000, 600_000], "starts"),
    ([0], "starts"),
    ([0, 300_000, 200_000], "starts"),            # a first length of 0 is impossible: out of order instead
    ([300_000, 600_000, 900_000], "lengths"),     # rises, but not from 0
    ([300_000, 200_000], "lengths"),
    ([], "lengths"),
])
def test_detect_kind(values, kind):
    assert c.detect_kind(values) == kind


def test_rising_lengths_get_a_warning_unless_forced():
    assert "use --starts" in c.kind_warnings([60_000, 120_000, 180_000], "lengths")[0]
    assert c.kind_warnings([60_000, 120_000, 180_000], "lengths", guessed=False) == []
    assert c.kind_warnings([60_000, 120_000], "lengths") == []
    assert c.kind_warnings([60_000, 30_000, 180_000], "lengths") == []


def test_starts_after_zero_warn_that_the_opening_has_no_chapter():
    w = c.kind_warnings([15_000, 60_000], "starts", guessed=False)
    assert len(w) == 1 and "0:00:15" in w[0]
    assert c.kind_warnings([0, 60_000], "starts") == []


def test_cli_out_of_order_starts_from_zero_are_an_error():
    p = run("--total", "10:00", stdin=b"0:00 A\n5:00 B\n3:00 C\n")
    assert p.returncode == 1 and b"out of order" in p.stderr


@pytest.mark.parametrize("value", ["-1", "nan", "inf"])
def test_cli_rejects_a_bad_tolerance(value):
    p = run("--tolerance", value, stdin=b"A 1:00\n")
    assert p.returncode == 2 and b"--tolerance" in p.stderr


def test_lengths_add_up():
    chapters, warnings = c.build_chapters([("A", 1000), ("B", 2000), ("C", 3000)], "lengths")
    assert chapters == [("A", 0, 1000), ("B", 1000, 3000), ("C", 3000, 6000)]
    assert warnings == []


def test_starts_end_where_the_next_begins_and_the_last_at_the_total():
    chapters, warnings = c.build_chapters([("A", 0), ("B", 1000), ("C", 3000)], "starts", 7500)
    assert chapters == [("A", 0, 1000), ("B", 1000, 3000), ("C", 3000, 7500)]
    assert warnings == []


def test_starts_without_a_total_get_a_placeholder_end_and_a_warning():
    chapters, warnings = c.build_chapters([("A", 0), ("B", 1000)], "starts")
    assert chapters[-1] == ("B", 1000, 1000 + c.PLACEHOLDER_MS)
    assert len(warnings) == 1 and "--total" in warnings[0]


# ── totals ─────────────────────────────────────────────────────────────────────

def test_total_within_tolerance_ends_the_last_chapter_quietly():
    chapters, warnings = c.build_chapters([("A", 60_000), ("B", 60_000)], "lengths", 123_000, 5_000)
    assert chapters[-1] == ("B", 60_000, 123_000)
    assert warnings == []


@pytest.mark.parametrize("total", [100_000, 140_000])
def test_total_beyond_tolerance_warns(total):
    chapters, warnings = c.build_chapters([("A", 60_000), ("B", 60_000)], "lengths", total, 5_000)
    assert chapters[-1][2] == total
    assert len(warnings) == 1 and "0:02:00" in warnings[0]


def test_lengths_longer_than_the_audio_fail_validation():
    chapters, _ = c.build_chapters([("A", 60_000), ("B", 60_000), ("C", 60_000)], "lengths", 100_000)
    errors = c.validate(chapters, 100_000)
    assert any("after the end of the audio" in e for e in errors)


# ── validation ─────────────────────────────────────────────────────────────────

def test_valid_list_has_no_errors():
    assert c.validate([("A", 0, 10), ("B", 10, 20)], 20) == []


@pytest.mark.parametrize("chapters, words", [
    ([("A", 0, 10), ("B", 30, 40), ("C", 20, 30)], "out of order"),
    ([("A", 0, 10), ("B", 0, 20)], "the same time"),
    ([("A", 0, 30), ("B", 20, 40)], "overlap"),
    ([("A", 0, 10), ("B", 10, 10)], "zero length"),
    ([("A", 0, 10), ("B", 10, 5)], "before it starts"),
])
def test_validate_finds(chapters, words):
    errors = c.validate(chapters)
    assert any(words in e for e in errors), errors


# ── FFMETADATA ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("raw, escaped", [
    ("plain", "plain"),
    ("a=b", "a\\=b"),
    ("a;b", "a\\;b"),
    ("#1", "\\#1"),
    ("Mud\\Brick", "Mud\\\\Brick"),
    ("two\nlines", "two\\\nlines"),
    ("Été – 終", "Été – 終"),
])
def test_escape(raw, escaped):
    assert c.escape(raw) == escaped


def test_ffmetadata_layout():
    text = c.to_ffmetadata([("A=1", 0, 1500), ("B", 1500, 3000)])
    assert text == (";FFMETADATA1\n\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=1500\ntitle=A\\=1\n"
                    "\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=1500\nEND=3000\ntitle=B\n")


def test_to_list_reads_back():
    chapters = [("Prologue", 0, 61_500), ("4:50 from Harbour Lane", 61_500, 3_723_000), ("2049", 3_723_000, 3_800_000)]
    starts = c.to_list(chapters)
    assert starts.splitlines()[0] == "0:00:00.000  Prologue"
    rows, _ = c.parse_list(starts)
    assert c.build_chapters(rows, c.detect_kind([ms for _, ms in rows]), 3_800_000)[0] == chapters
    rows, _ = c.parse_list(c.to_list(chapters, lengths=True))
    assert c.detect_kind([ms for _, ms in rows]) == "lengths"
    assert c.build_chapters(rows, "lengths")[0] == chapters


def test_numbered_titles_survive_a_round_trip():
    # A number after the time is part of the title; only one leading the line is a row number.
    chapters = [("1. Prologue", 0, 60_000), ("01 - Intro", 60_000, 120_000), ("2) Two", 120_000, 180_000),
                ("3 Body", 180_000, 240_000)]
    for lengths in (False, True):
        rows, _ = c.parse_list(c.to_list(chapters, lengths))
        assert [t for t, _ in rows] == [t for t, _, _ in chapters]
    assert c.parse_list("0:00:00\t1. Prologue\n1.\tPrologue\t5:00\n1. Prologue\t5:00")[0] == [
        ("1. Prologue", 0), ("Prologue", 300_000), ("Prologue", 300_000)]


# ── command line ───────────────────────────────────────────────────────────────

def test_help_has_examples():
    p = run("--help")
    assert p.returncode == 0
    assert b"examples:" in p.stdout and b"--from-m4b" in p.stdout


def test_cli_stdin_to_file_is_utf8_without_bom(tmp_path):
    out = tmp_path / "chapters.txt"
    p = run("--lengths", "-o", out, stdin="Été 1:00\n終章 2:00\n".encode("utf-8"))
    assert p.returncode == 0, p.stderr
    data = out.read_bytes()
    assert data.startswith(b";FFMETADATA1\n") and b"\r\n" not in data
    assert "title=Été\n".encode("utf-8") in data and "title=終章\n".encode("utf-8") in data


def test_cli_stdout_is_utf8(tmp_path):
    p = run("--total", "0:03:00", stdin="0:00 Été\n1:00 終章\n".encode("utf-8"))
    assert p.returncode == 0, p.stderr
    assert "title=終章".encode("utf-8") in p.stdout
    assert b"read the times as start times" in p.stderr


def test_cli_reads_a_utf16_file(tmp_path):
    src = tmp_path / "list.txt"
    src.write_bytes("Été\t1:00\n".encode("utf-16"))
    p = run(src, "--lengths")
    assert p.returncode == 0 and "title=Été".encode("utf-8") in p.stdout


def test_cli_errors_write_nothing(tmp_path):
    out = tmp_path / "chapters.txt"
    p = run("--starts", "--total", "10:00", "-o", out, stdin=b"0:00 A\n5:00 B\n3:00 C\n")
    assert p.returncode == 1
    assert b"out of order" in p.stderr and b"nothing written" in p.stderr
    assert not out.exists()


def test_cli_no_times_is_an_error():
    p = run(stdin=b"just words\n")
    assert p.returncode == 1 and b"no chapter times" in p.stderr


def test_cli_bad_total_is_a_usage_error():
    p = run("--total", "soon", stdin=b"0:00 A\n")
    assert p.returncode == 2


def test_cli_warns_on_total_mismatch():
    p = run("--total", "10:00", stdin=b"A 2:00\nB 3:00\n")
    assert p.returncode == 0
    assert b"warning: the lengths add up to 0:05:00" in p.stderr
    assert b"END=600000" in p.stdout


# ── with FFmpeg ────────────────────────────────────────────────────────────────

def make_book(path, seconds=30):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", str(seconds),
                    "-c:a", "aac", "-metadata", "title=Test Book", str(path)], check=True)


def probe_chapters(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_chapters", str(path)],
                         capture_output=True, check=True).stdout.decode("utf-8")
    result = []
    for ch in json.loads(out)["chapters"]:
        # FFmpeg 8.1 reports 1/1000; FFmpeg 9 a stream time base such as 1/44100, with times
        # snapped to samples (1.234 s as 54419/44100), so compare to the millisecond.
        tb = Fraction(ch["time_base"])
        result.append((ch["tags"]["title"], round(ch["start"] * tb * 1000), round(ch["end"] * tb * 1000)))
    return result


TITLES = ["Prologue: a=b; c#d \\ e", "Été à Montréal – 終章", "2049"]


@needs_ffmpeg
@pytest.mark.parametrize("listing, args", [
    # lengths, as a table pasted from a web page
    ("1\t{}\t0:10.5\n2\t{}\t0:12\n3\t{}\t0:07.5\n", []),
    # start times
    ("0:00:00 {}\n0:00:10.500 {}\n0:00:22.500 {}\n", ["--total", "30"]),
])
def test_ffmpeg_reads_the_chapters_back_exactly(tmp_path, listing, args):
    book, chapters, out = tmp_path / "in.m4b", tmp_path / "chapters.txt", tmp_path / "out.m4b"
    make_book(book)
    (tmp_path / "list.txt").write_text(listing.format(*TITLES), encoding="utf-8")
    p = run(tmp_path / "list.txt", "-o", chapters, *args)
    assert p.returncode == 0, p.stderr
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(book), "-i", str(chapters), "-map_metadata", "1",
                    "-map_chapters", "1", "-c", "copy", str(out)], check=True)
    assert probe_chapters(out) == [(TITLES[0], 0, 10_500), (TITLES[1], 10_500, 22_500), (TITLES[2], 22_500, 30_000)]


@needs_ffmpeg
@pytest.mark.parametrize("lengths", [False, True])
def test_round_trip_through_an_m4b(tmp_path, lengths):
    book, chapters, out = tmp_path / "in.m4b", tmp_path / "chapters.txt", tmp_path / "out.m4b"
    make_book(book)
    expected = [(TITLES[0], 0, 10_500), (TITLES[1], 10_500, 22_500), (TITLES[2], 22_500, 30_000)]
    chapters.write_text(c.to_ffmetadata(expected), encoding="utf-8", newline="\n")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(book), "-i", str(chapters), "-map", "0:a",
                    "-map_metadata", "0", "-map_chapters", "1", "-c", "copy", str(out)], check=True)
    assert c.read_m4b(str(out)) == expected

    p = run("--from-m4b", out, *(["--lengths"] if lengths else []))
    assert p.returncode == 0, p.stderr
    listing = p.stdout.decode("utf-8")
    p = run("--audio", out, stdin=listing.encode("utf-8"))
    assert p.returncode == 0, p.stderr
    assert p.stdout.decode("utf-8") == c.to_ffmetadata(expected)


@needs_ffmpeg
def test_audio_length_from_ffprobe(tmp_path):
    make_book(tmp_path / "in.m4b", seconds=12)
    assert abs(c.audio_ms(str(tmp_path / "in.m4b")) - 12_000) < 100


@needs_ffmpeg
def test_from_m4b_reports_overlaps(tmp_path):
    # In an M4B each chapter ends where the next starts, so an overlap can't be read back
    # from one; Matroska keeps both ends, in a 1/1000000000 time base.
    book, chapters, out = tmp_path / "in.m4b", tmp_path / "chapters.txt", tmp_path / "out.mka"
    make_book(book)
    chapters.write_text(c.to_ffmetadata([("A", 0, 20_000), ("B", 10_000, 30_000)]), encoding="utf-8", newline="\n")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(book), "-i", str(chapters), "-map_chapters", "1",
                    "-c", "copy", str(out)], check=True)
    p = run("--from-m4b", out)
    assert b"0:00:00  A" in p.stdout
    assert p.returncode == 1 and b"overlap" in p.stderr


def test_from_m4b_missing_file_is_an_error(tmp_path):
    p = run("--from-m4b", tmp_path / "missing.m4b")
    assert p.returncode == 1 and b"error:" in p.stderr
