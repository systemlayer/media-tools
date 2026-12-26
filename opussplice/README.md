# opussplice

Split an Ogg Opus file into numbered tracks using a TOML chapter list.

Use Python 3.11+ and `ffprobe` for embedded chapters. Pause detection and
fade-outs require `ffmpeg` with `libopus` support for fades.

## Extract embedded chapters

Save the chapters to a TOML file for editing.

```sh
python3 opussplice.py extract -i book.opus -c chapters.toml
```

## Detect pauses

Start a chapter at the beginning of the file and at the midpoint of each
detected pause. Review the cuts before splitting.

```sh
python3 opussplice.py detect -i book.opus -c chapters.toml
```

Both `extract` and `detect` replace the output file if it already exists.

## Split into tracks

Create a chapter list with `extract` or `detect`, or write one by hand.
Pass it to `split` to create `tracks/001.opus`, `tracks/002.opus`, and so on.

```sh
python3 opussplice.py split -i book.opus -c chapters.toml tracks/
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
