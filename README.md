# chapterlist2ffmeta

Turns a chapter list into an FFmpeg FFMETADATA chapter file, so you can add chapters to an M4B audiobook with FFmpeg. It also works the other way: it lists the chapters already in an M4B, as start times or as lengths.

Chapter lists found on audiobook databases and publisher pages give each chapter's title with either its start time or its length. FFmpeg wants a text file with one `[CHAPTER]` block per chapter, start and end in milliseconds, and certain characters in titles escaped. Writing that by hand for a 40-chapter book is slow and easy to get wrong.

## What it does

- Reads a list from a text file or standard input. Each line holds a title and a time, in either order. Times can be `1:02:03`, `62:03`, `1:02:03.250` (or `,250`) and `1h 2m 3s`. A dash or a bracket may touch a clock time (`Prologue-5:00`, `Prologue(5:00)`). In a unit time every number needs its own unit, so `Chapter 1 45m` is chapter "Chapter 1", 45 minutes long. A leading row number is dropped: `1.`, `1)`, `1 -`, a bare number straight before a time (`1 0:05:00 Title`), or a number column in a copied table. A bare number before a word stays in the title, so `24 7 Living 5:00` keeps "24 7 Living". Lines with no time, such as a table's header row, are skipped and reported.
- In a copied table, the last cell that is a time is the chapter's time, and other cells that are times (a start column beside a length column) are left out of the title. A title that is nothing but a time is lost in that case, and the chapter is numbered instead.
- Works out whether the times are start times or lengths. A list whose first time is 0 is start times, since no chapter lasts no time at all; anything else is lengths. It warns when lengths rise steadily like start times, and when start times begin after 0, leaving the opening without a chapter. `--starts` or `--lengths` overrides the guess, and the tool always says which reading it used.
- Ends the last chapter at the audio's length, from `--total 5:42:10` or from the file itself with `--audio book.m4b` (needs ffprobe). It warns when the lengths add up to more than 10 seconds away from the audio's length (`--tolerance` changes that), which usually means the list is for a different edition.
- Writes `;FFMETADATA1` with one block per chapter, `TIMEBASE=1/1000`, `START` and `END` in milliseconds, and titles with `=`, `;`, `#`, `\` and line breaks escaped. The file is UTF-8 without a byte order mark.
- Refuses to write a list with chapters out of order, two chapters starting at the same time, overlapping chapters, or chapters of zero length, and says which ones. Warnings go to standard error; errors exit with status 1 and no chapter file is written.
- With `--from-m4b book.m4b`, runs `ffprobe -v error -print_format json -show_chapters` and prints one `start  title` line per chapter (`length  title` with `--lengths`). The tool reads that output back in, so you can list a book's chapters, edit the list, and write it again. It checks the book's chapters the same way, printing the list first and then any problems, with status 1.

It uses the Python standard library only. The list modes don't need FFmpeg; `--audio` and `--from-m4b` need ffprobe on your PATH.

## Install

Python 3.10 or later. Either run the script as it is:

```
python chapterlist2ffmeta.py --help
```

or install it from this folder, which adds a `chapterlist2ffmeta` command:

```
pip install .
```

## Examples

The examples use a three-minute book, `book.m4b`, and the installed command; with the script, write `python chapterlist2ffmeta.py` in its place. Messages go to standard error, the chapter file to `-o` or standard output.

### From a pasted list of chapter lengths

`lengths.txt`, copied from a table on a web page (the columns are separated by tabs):

```
#	Chapter	Length
1	Opening Credits	0:00:30
2	Chapter 1: The Letter	0:01:20
3	Chapter 2: Rain; then Sun	0:01:10
```

```
chapterlist2ffmeta lengths.txt --audio book.m4b -o chapters.txt
```

```
warning: skipped 1 line with no time (line 1)
note: read the times as chapter lengths; use --starts if they are start times
note: wrote 3 chapters to chapters.txt
```

`chapters.txt`:

```
;FFMETADATA1

[CHAPTER]
TIMEBASE=1/1000
START=0
END=30000
title=Opening Credits

[CHAPTER]
TIMEBASE=1/1000
START=30000
END=110000
title=Chapter 1: The Letter

[CHAPTER]
TIMEBASE=1/1000
START=110000
END=180000
title=Chapter 2: Rain\; then Sun
```

### From start times

`starts.txt`:

```
0:00 Opening Credits
0:30 Chapter 1: The Letter
1:50 Chapter 2: Rain; then Sun
```

```
chapterlist2ffmeta starts.txt --total 3:00 -o chapters.txt
```

This writes the same file as the first example. A list of start times doesn't say where the last chapter ends, so give the book's length with `--total` or `--audio`. Without either, the last chapter ends 60 seconds after it starts and the tool warns you; FFmpeg stores whatever end the file gives.

With no file name the tool reads standard input: run it, paste the list, then press Ctrl+Z and Enter on Windows or Ctrl+D on macOS and Linux.

### Listing the chapters of an existing M4B

```
chapterlist2ffmeta --from-m4b book-chaptered.m4b
```

```
0:00:00  Opening Credits
0:00:30  Chapter 1: The Letter
0:01:50  Chapter 2: Rain; then Sun
```

```
chapterlist2ffmeta --from-m4b book-chaptered.m4b --lengths
```

```
0:00:30  Opening Credits
0:01:20  Chapter 1: The Letter
0:01:10  Chapter 2: Rain; then Sun
```

Add `-o list.txt` to save the list, edit it, then turn it back into a chapter file with the first or second example.

## Applying the chapter file with FFmpeg

This writes the chapters into a copy of the book without re-encoding the audio. It keeps the book's own title, author and cover, and takes only the chapters from `chapters.txt`:

```
ffmpeg -i book.m4b -i chapters.txt -map 0:a -map 0:v? -map_metadata 0 -map_chapters 1 -c copy -disposition:v attached_pic -movflags +faststart book-chaptered.m4b
```

- `-map 0:a -map 0:v?` takes the audio and the cover, if there is one, from the book.
- `-map_metadata 0` keeps the book's tags. With `-map_metadata 1` the copy would take its tags from the chapter file, which has none, and lose the book's title and author.
- `-map_chapters 1` takes the chapters from the second input, `chapters.txt`.
- `-c copy` copies the audio and cover as they are.

Check the result with `chapterlist2ffmeta --from-m4b book-chaptered.m4b`.

## Notes

Three things that trip people up when they write chapter files by hand.

### Time bases

Each `[CHAPTER]` block has a `TIMEBASE` line that says what unit `START` and `END` count in. This tool always writes `TIMEBASE=1/1000`, so the numbers are milliseconds. Chapters written into an M4B by FFmpeg 9 are stored in a time base taken from the file's streams (1/44100 for 44.1 kHz audio, 1/4410000 with a cover, with a 44.1 kHz test book), and exporting with `-f ffmetadata` copies that time base; FFmpeg 8.1 stored 1/1000. FFmpeg 9 also snaps chapter times to audio samples, so 1.234 s is stored as 54419/44100. Both forms of the file are valid input to FFmpeg. Don't leave the line out: according to FFmpeg's documentation, a block without one is read in nanoseconds.

`--from-m4b` converts each chapter from the time base ffprobe reports for it, so its output is in real time whichever time base the file uses.

### Windows PowerShell

Use `-o chapters.txt` rather than `> chapters.txt`. Windows PowerShell 5.1 re-encodes redirected output, adding a byte order mark or writing UTF-16 depending on its settings, and FFmpeg refuses the file with `Invalid data found when processing input`. Likewise, give the list as a file name rather than piping it in with `Get-Content`: what a pipe sends to the tool depends on PowerShell's `$OutputEncoding`, and with an ASCII setting accented letters arrive as question marks.

### Chapters in an M4B

In an M4B each chapter ends where the next one begins, so overlapping chapters can't be read back from one; the last chapter keeps the end it was given, even past the end of the audio. A list with chapters out of order breaks the QuickTime chapter track, which is why the tool refuses to write one.

## Tests

```
pip install pytest
python -m pytest -q
```

The tests that build a short silent M4B and read its chapters back need FFmpeg and ffprobe on your PATH; they are skipped without them.

## Related

Made by the developer of Voxbound, a paid Windows app that does this job with a GUI.

Free guides on the Voxbound site:

- [How to add or edit chapters in an M4B file without re-encoding](https://voxbound.app/guides/edit-m4b-chapters)
- [How to combine MP3 files into one M4B with chapters on Windows](https://voxbound.app/guides/merge-mp3-to-m4b)

## Licence

MIT. See [LICENSE](LICENSE).
