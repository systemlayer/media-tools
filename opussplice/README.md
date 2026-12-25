# opussplice

Split an Ogg Opus file into numbered tracks using embedded chapters, detected
pauses, or a chapter list you edit yourself.

Use Python 3.11+ and `ffprobe` for embedded chapters. Pause detection and
fade-outs require `ffmpeg` with `libopus` support for fades.

## Extract embedded chapters

Save the chapters to a TOML file for editing.

```sh
python3 opussplice.py extract book.opus chapters.toml
```

## Detect pauses

Start a chapter at the beginning of the file and at the midpoint of each
detected pause. Review the cuts before splitting.

```sh
python3 opussplice.py detect book.opus chapters.toml
```

Both `extract` and `detect` replace the output file if it already exists.

## Split into tracks

Use embedded chapters to create `tracks/001.opus`, `tracks/002.opus`, and so on.

```sh
python3 opussplice.py split book.opus tracks/
```

To use an edited chapter list, pass `--chapters-file`.

```sh
python3 opussplice.py split book.opus edited/ --chapters-file chapters.toml
```

Add `--overwrite` to replace existing tracks.

## Chapter list

List start times in increasing order. Each track ends at the next start time
or the end of the file. Use `0` for no fade and leave the title empty to keep
the source title.

```toml
# Start time, Fade-out (seconds), Optional title
chapters = [
  ["00:00:00.000", 0, "Introduction"],
  ["00:01:30.500", 2, "Chapter One"],
  ["00:12:00.000", 0, ""],
]
```
