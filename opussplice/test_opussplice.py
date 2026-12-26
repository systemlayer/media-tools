import base64
import contextlib
import errno
import io
import json
import struct
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
import opussplice as op


# Exercise the CLI with temporary synthetic audio and artwork.
class SpliceTests(unittest.TestCase):
  # Generate an Opus fixture with a trimmed last packet.
  def setUp(self):
    folder = tempfile.TemporaryDirectory()
    self.addCleanup(folder.cleanup)
    self.root = Path(folder.name)
    self.source = self.root / "source.opus"
    self.output = self.root / "tracks"
    self.list = self.root / "chapters.toml"
    image = subprocess.check_output(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                                     "color=red:s=64x64", "-frames:v", "1", "-f", "image2pipe",
                                     "-c:v", "png", "-"])
    self.picture = base64.b64encode(image).decode()
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                    "aevalsrc='0.1*sin(440*2*PI*t)*(between(t,0.2,0.6)+between(t,4,4.4))'"
                    ":s=48000:d=5.001",
                    "-c:a", "libopus", "-metadata", "artist=Test", "-metadata", "DURATION=5",
                    "-metadata", "CHAPTER001=00:00:00.000", "-metadata", "CHAPTER001NAME=First",
                    "-metadata", "CHAPTER002=00:00:01.123", "-metadata", "TITLE=Original",
                    "-metadata", "ReplayGain_Track_Gain=-3 dB",
                    "-metadata", "REPLAYGAIN_ALBUM_PEAK=0.9",
                    "-metadata", "r128_track_gain=-768", "-metadata", "R128_ALBUM_GAIN=-512",
                    "-metadata", "COVERART=" + self.picture, self.source], check=True)

  # Invoke the executable and check its exit status.
  def invoke(self, *args, fail=False):
    result = subprocess.run([Path(__file__).with_name("opussplice.py").resolve(), *args],
                            capture_output=True, text=True, cwd=self.root)
    self.assertEqual(bool(result.returncode), fail, result.stderr)
    return result

  # Decode a track to inspect its playable samples.
  def decode(self, name):
    raw = subprocess.check_output(["ffmpeg", "-v", "error", "-i", self.output / name,
                                   "-map", "0:a:0", "-f", "f32le", "-"])
    return struct.unpack(f"<{len(raw)//4}f", raw)

  # Verify embedded chapter extraction and copied packet identity.
  def test_extract(self):
    self.invoke("extract", "--input", self.source, "--chapters-file", self.list)
    self.invoke("extract", "-i", self.source, "-c", self.list)
    self.assertEqual(self.list.read_text(),
                     '# Start time, Fade-out (seconds), Optional title\nchapters = [\n  ["00:00:00.000", 0, "First"],\n  ["00:00:01.123", 0, ""],\n]\n')
    self.invoke("split", "-i", self.source, self.output, "-c", self.list)
    first = op.read_audio(self.output / "001.opus")
    source = op.read_audio(self.source)
    self.assertEqual(first.packets, source.packets[:len(first.packets)])
    self.assertIn(b"TITLE=First", first.tags)
    self.assertEqual(len(self.decode("001.opus")), 53904)
    self.assertEqual(len(self.decode("002.opus")), 240048 - 53904)

  # Require a chapter file even when the source has embedded chapters.
  def test_split_requires_chapters_file(self):
    result = self.invoke("split", "-i", self.source, self.output, fail=True)
    self.assertEqual(result.returncode, 2)
    self.assertIn("--chapters-file", result.stderr)
    self.assertFalse(self.output.exists())

  # Check repeated comments directly because FFmpeg merges duplicate metadata keys.
  def test_repeated_tags(self):
    fields = [b"ReplayGain_Track_Gain=-3 dB", b"replaygain_track_gain=-4 dB",
              b"OPUSSPLICE_SOURCE_START=old", b"opussplice_source_start=older",
              b"COMMENT=REPLAYGAIN_TRACK_GAIN"]
    prefix = b"OpusTags" + struct.pack("<I", 0)
    tags = prefix + struct.pack("<I", len(fields))
    for field in fields:
      tags += struct.pack("<I", len(field)) + field
    start = b"OPUSSPLICE_SOURCE_START=00:03:22.348"
    expected = prefix + struct.pack("<II", 2, len(fields[-1])) + fields[-1]
    expected += struct.pack("<I", len(start)) + start
    self.assertEqual(op.update_tags(tags, op.Chapter(202348 * op.RATE // 1000)), expected)

  # Verify that a single stream preserves the copied prefix and fades the tail.
  def test_fade(self):
    messages = io.StringIO()
    chapters = op.parse_chapters('chapters = [[0, 0.2, "New title"], [0.501, 0]]')
    serial = io.StringIO()
    with patch.object(op, "MAX_TAIL_LOOKBACK_SECONDS", .1):
      with patch.object(op, "count_workers", return_value=1), contextlib.redirect_stdout(serial):
        op.split(self.source, self.output, chapters, False, cache=False)
      serial_tracks = {path.name: path.read_bytes() for path in self.output.iterdir()}
      with patch.object(op, "count_workers", return_value=2), contextlib.redirect_stdout(messages):
        op.split(self.source, self.output, chapters, True, cache=False)
    self.assertEqual(messages.getvalue(), serial.getvalue())
    for track_path in self.output.iterdir():
      self.assertEqual(track_path.read_bytes(), serial_tracks[track_path.name])
    self.assertIn("Chapter 001 of 2 (New title)", messages.getvalue())
    self.assertIn("Chapter 002 of 2", messages.getvalue())
    self.assertIn("Copying all audio packets", messages.getvalue())
    self.assertIn("Checked", messages.getvalue())
    track = op.read_audio(self.output / "001.opus")
    original = op.read_audio(self.source)
    for key in (b"REPLAYGAIN_TRACK_GAIN", b"REPLAYGAIN_ALBUM_PEAK",
                b"R128_TRACK_GAIN", b"R128_ALBUM_GAIN"):
      self.assertIn(key + b"=", original.tags.upper())
    line = next(line for line in messages.getvalue().splitlines() if "Selected join" in line)
    join = round(float(line.split()[-1].strip("()")) * op.RATE)
    self.assertEqual(line, f"  Selected join at {op.format_join(join)}")
    self.assertLessEqual(round(.201 * op.RATE), join)
    self.assertLessEqual(join, round(.301 * op.RATE))
    count = original.edges.index(join + original.skip)
    self.assertEqual(track.packets[:count], original.packets[:count])
    self.assertNotEqual(track.packets[count:], original.packets[count:len(track.packets)])
    data = track.tags
    copied = op.read_audio(self.output / "002.opus")
    self.assertIn(b"TITLE=Original", copied.tags)
    self.assertIn(b"OPUSSPLICE_SOURCE_START=00:00:00.000", data)
    self.assertIn(b"OPUSSPLICE_SOURCE_START=00:00:00.501", copied.tags)
    for tags in (data, copied.tags):
      self.assertIn(self.picture.encode(), tags)
      self.assertEqual(tags.lower().count(b"artist=test"), 1)
      self.assertNotIn(b"REPLAYGAIN_", tags.upper())
      self.assertNotIn(b"R128_TRACK_GAIN=", tags.upper())
      self.assertNotIn(b"R128_ALBUM_GAIN=", tags.upper())
    self.assertEqual(data.count(b"TITLE=New title"), 1)
    self.assertNotIn(b"DURATION=", data)
    self.assertNotIn(b"CHAPTER001", data)
    samples = self.decode("001.opus")
    self.assertEqual(len(samples), 24048)
    self.assertGreater(max(samples[join+480:join+960]), .06)
    self.assertLess(max(samples[-480:]), .01)
    self.assertLess(abs(samples[join] - samples[join-1]), .1)
    self.assertLess(abs(samples[-1]), .01)

  # Synchronize two checks to verify private files and deterministic tie-breaking.
  def test_parallel_joins(self):
    audio = op.read_audio(self.source)
    first, second = audio.edges[10:12]
    barrier = threading.Barrier(2, timeout=10)
    paths = []
    encode = op.encode_tail

    def overlap(path, temp, *args):
      paths.append(temp)
      barrier.wait()
      return encode(path, temp, *args)
    with patch.object(op, "count_workers", return_value=2), patch.object(op, "encode_tail", overlap), \
            patch.object(op, "score_join", return_value=(0.0, 0.0)), contextlib.redirect_stdout(io.StringIO()):
      join, tail = op.choose_join(self.root, audio, audio.skip, 24000, second, [first, second])
    self.assertEqual(join, second)
    self.assertEqual(tail.end, 24000 - second)
    self.assertEqual(len(set(paths)), 2)
    self.assertTrue(all(not path.parent.exists() for path in paths))

  # Propagate worker failures and remove temporary files before returning.
  def test_parallel_failure(self):
    chapters = op.parse_chapters('chapters = [[0, 0.2], [0.501, 0]]')
    with patch.object(op, "MAX_TAIL_LOOKBACK_SECONDS", .1), \
            patch.object(op, "count_workers", return_value=2), \
            patch.object(op, "encode_tail", side_effect=ValueError("failed")), \
            contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(ValueError, "failed"):
      op.split(self.source, self.output, chapters, False)
    self.assertEqual(list(self.output.iterdir()), [])

  # Write the chapter file and run split against the temporary source and output.
  def split_with_file(self, rows: str, *options: str, fail: bool = False):
    self.list.write_text(f"chapters = [{rows}]", encoding="utf-8")
    return self.invoke("split", "-i", self.source, self.output, "-c", self.list, *options, fail=fail)

  # Exercise cache reuse and per-chapter checksum recovery in a temporary directory.
  def test_join_cache(self):
    rows = "[0, 0.1], [0.5, 0.1], [1, 0]"
    path = self.root / "cache.json"
    with contextlib.chdir(self.root), patch.object(op, "MAX_TAIL_LOOKBACK_SECONDS", .1):
      def run(text=rows):
        with contextlib.redirect_stdout(io.StringIO()) as output:
          op.split(self.source, self.output, op.parse_chapters("chapters = [" + text + "]"), True)
        return output.getvalue().count("Using cached join")
      self.assertEqual(run(), 0)
      original = (self.output / "001.opus").read_bytes()
      with patch.object(op, "score_join", side_effect=AssertionError):
        self.assertEqual(run(), 2)
        self.assertEqual((self.output / "001.opus").read_bytes(), original)
        self.assertEqual(run(rows.replace("0.1]", '0.1, "New"]')), 2)
      data = json.loads(path.read_text())
      entries = data["opussplice"]
      self.assertEqual(len(entries), 2)
      entry = entries[0]
      self.assertEqual(list(entry), ["source_sha256", "ffmpeg_version", "rate",
                                     "max_tail_lookback_samples", "search_version",
                                     "start", "end", "fade", "join", "checksum"])
      self.assertEqual(entry["rate"], 48000)
      self.assertEqual(entry["max_tail_lookback_samples"], 4800)
      self.assertEqual(entry["fade"], 4800)
      entries.extend([{}, dict(entry, join=False), dict(entry, checksum="bad")])
      path.write_text(json.dumps(data))
      self.assertEqual(run(), 2)
      entries[:] = entries[:2]
      entry["join"] += 960 if entry["join"] < 18000 else -960
      path.write_text(json.dumps(data))
      self.assertEqual(run(), 1)
      self.assertEqual(run(), 2)
      with patch.object(op, "load_cache", side_effect=AssertionError):
        with contextlib.redirect_stdout(io.StringIO()):
          op.split(self.source, self.output, op.parse_chapters("chapters = [" + rows + "]"),
                   True, cache=False)
      with patch.object(op, "MAX_TAIL_LOOKBACK_SECONDS", .12):
        self.assertEqual(run(), 0)
      self.assertEqual(run(rows.replace("0.5", "0.55")), 0)
      path.write_text("{")
      self.assertEqual(run(), 0)
      path.unlink()
      path.mkdir()
      self.assertEqual(run(), 0)

  # Check that only the trimmed first line of the FFmpeg report affects the search key.
  def test_cache_version(self):
    path = self.root / "cache.json"
    with patch.object(subprocess, "check_output") as version:
      version.return_value = b"  ffmpeg 1  \r\nconfiguration: A\nlibopus 1\n"
      first = op.load_cache(path, self.source)
      self.assertEqual(first[1][1], "ffmpeg 1")
      version.return_value = b"ffmpeg 1\nconfiguration: B\nlibopus 2\n"
      self.assertEqual(first, op.load_cache(path, self.source))
      version.return_value = b"ffmpeg 2\n"
      self.assertNotEqual(first, op.load_cache(path, self.source))
      version.assert_called_with(["ffmpeg", "-version"], stderr=subprocess.STDOUT)
      version.return_value = b"  \n"
      with contextlib.redirect_stderr(io.StringIO()):
        self.assertIsNone(op.load_cache(path, self.source))

  # Force cross-filesystem publication and check that all staging paths are cleaned up.
  def test_cross_filesystem(self):
    error = OSError(errno.EXDEV, "cross-device link")
    cache = self.root / "cache.json"
    chapters = [op.Chapter(0)]
    with patch.object(Path, "replace", autospec=True, side_effect=error) as replace, \
            patch.object(op.os, "link", side_effect=error) as link, \
            contextlib.redirect_stdout(io.StringIO()):
      op.write_list(self.list, chapters)
      key = ("hash", "ffmpeg 1", 48000, 4800, 1, 0, 24000, 4800)
      op.save_cache(cache, {key: 18000})
      op.split(self.source, self.output, chapters, False)
      op.split(self.source, self.output, chapters, True)
      target = self.output / "001.opus"
      original = target.read_bytes()
      with self.assertRaises(FileExistsError):
        op.publish_file(self.source, target, False)
      self.assertEqual(target.read_bytes(), original)
    self.assertEqual(op.parse_chapters(self.list.read_text()), chapters)
    self.assertEqual(op.load_cache(cache, self.source)[0], {key: 18000})
    self.assertEqual(op.read_audio(target).packets, op.read_audio(self.source).packets)
    for call in replace.call_args_list:
      self.assertEqual(call.args[0].parent.parent, Path("/tmp"))
      self.assertFalse(call.args[0].parent.exists())
    staged = link.call_args_list[0].args[0]
    self.assertEqual(staged.parent.parent, Path("/tmp"))
    self.assertFalse(staged.parent.exists())

  # Check join precision and rounding across a minute boundary.
  def test_join_format(self):
    self.assertEqual(op.format_join(13755528), "00:04:46.573500000 (286.573500000)")
    self.assertEqual(op.format_clock(60 * op.RATE - 24, 3), "00:01:00.000")

  # Check millisecond ties, hour rollover and wider hour columns.
  def test_timestamp_rounding(self):
    hour = 3600 * op.RATE
    chapters = [op.Chapter(23), op.Chapter(24), op.Chapter(hour - 24), op.Chapter(100 * hour)]
    op.write_list(self.list, chapters)
    lines = self.list.read_text().splitlines()
    self.assertEqual(lines[0], "# Start time, Fade-out (seconds), Optional title")
    rows = lines[2:-1]
    self.assertEqual(rows, [
        '  ["00:00:00.000",  0, ""],',
        '  ["00:00:00.001",  0, ""],',
        '  ["01:00:00.000",  0, ""],',
        '  ["100:00:00.000", 0, ""],',
    ])

  # Preserve manual edits and round-trip titles through the generated TOML.
  def test_chapter_format(self):
    title = 'Café #1 "quoted" \\'
    op.write_list(self.list, [op.Chapter(0, title=title), op.Chapter(60000)])
    self.assertEqual(self.list.read_text(encoding="utf-8"),
                     '# Start time, Fade-out (seconds), Optional title\nchapters = [\n  ["00:00:00.000", 0, "Café #1 \\"quoted\\" \\\\"],\n  ["00:00:01.250", 0, ""],\n]\n')
    manual = self.list.read_text(encoding="utf-8").replace(
        '["00:00:01.250", 0, ""]', '["00:00:01.25",0] # cut')
    self.list.write_text(manual, encoding="utf-8")
    original = self.list.read_bytes()
    self.invoke("split", "-i", self.source, self.output, "-c", self.list)
    self.assertEqual(self.list.read_bytes(), original)
    self.assertEqual(len(self.decode("001.opus")), 60000)
    self.assertIn(f"TITLE={title}".encode(), op.read_audio(self.output / "001.opus").tags)

  # Keep the source title when an edited row omits the title or supplies a falsy value.
  def test_unset_titles(self):
    for field in ("", ', ""', ", false", ", 0", ", 0.0", ", []", ", {}"):
      self.split_with_file(f"[0, 0{field}]", "-w")
      self.assertIn(b"TITLE=Original", op.read_audio(self.output / "001.opus").tags)

  # Reject malformed documents and invalid fields before creating tracks.
  def test_invalid_toml(self):
    for text in ("0 0", "chapters = [", "chapters = [1]", "chapters = [[0]]",
                 "chapters = [[0, 0, 1]]", "chapters = [[true, 0]]", "chapters = [[0, inf]]",
                 "chapters = [[nan, 0]]", 'chapters = [[0, "1:00"]]'):
      self.list.write_text(text, encoding="utf-8")
      self.invoke("split", "-i", self.source, self.output, "-c", self.list, fail=True)
      self.assertFalse(self.output.exists())

  # Check option names and the role of each path in command help.
  def test_path_help(self):
    for command in ("extract", "detect", "split"):
      help_text = self.invoke(command, "--help").stdout
      self.assertIn("-i, --input INPUT", help_text)
      self.assertIn("-c, --chapters-file CHAPTERS_FILE", help_text)
      if command == "split":
        self.assertIn("read chapters", help_text)
        self.assertIn("output directory", help_text)
      else:
        self.assertIn("write chapters", help_text)
        self.assertNotIn("positional arguments:", help_text)

  # Reject positional file paths and missing required arguments before doing I/O.
  def test_required_paths(self):
    for command in ("extract", "detect", "split"):
      output = [self.output] if command == "split" else []
      for args in ([self.source, self.list], ["-i", self.source, self.list],
                   [self.source, "-c", self.list], ["-i", self.source], ["-c", self.list]):
        result = self.invoke(command, *args, *output, fail=True)
        self.assertEqual(result.returncode, 2)
    result = self.invoke("split", "-i", self.source, "-c", self.list, fail=True)
    self.assertEqual(result.returncode, 2)

  # Protect the source when writing chapters through an alias.
  def test_chapters_file_matches_input(self):
    self.list.symlink_to(self.source)
    for command in ("extract", "detect"):
      result = self.invoke(command, "--input", self.source, "--chapters-file", self.list, fail=True)
      self.assertIn("chapter list would overwrite the input", result.stderr)

  # Reject invalid plans before replacing any existing tracks.
  def test_errors(self):
    self.split_with_file("[0, 0]")
    target = self.output / "001.opus"
    original = target.read_bytes()
    self.split_with_file("[0, 0]", fail=True)
    for rows in ("", "[0, 0], [1, 4.001]", "[0, 0], [1.001, 4]", "[1, 0], [1, 0]", "[0, -1]", "[5.001, 0]"):
      self.split_with_file(rows, "--overwrite", fail=True)
      self.assertEqual(target.read_bytes(), original)
    self.split_with_file("[0.2, 0]", "-w")
    self.assertEqual(len(self.decode("001.opus")), 230448)

  # Check the full lookback, including exact packet boundaries and the minimum duration.
  def test_lookback(self):
    edges = list(range(0, 7 * op.RATE + 1, 960))
    audio = op.Audio(b"", b"", [], edges, 312, edges[-1])
    target = audio.edges[300]
    fade = audio.end - target
    candidates, end = op.plan_cuts(audio, [op.Chapter(0, fade)])[0]
    self.assertEqual(candidates, audio.edges[50:301])
    self.assertEqual(end, audio.end)
    minimum = 5 * op.RATE
    fade = audio.end - audio.skip - minimum
    op.plan_cuts(audio, [op.Chapter(0, fade)])
    with self.assertRaisesRegex(ValueError, "chapter 1.*needs"):
      op.plan_cuts(audio, [op.Chapter(0, fade + 1)])

  # Reject a fade with insufficient lookback before creating any tracks.
  def test_missing_join(self):
    self.split_with_file("[0, 0.001], [0.005, 0]", fail=True)
    self.assertFalse(self.output.exists())

  # Reject both interior trims before creating or replacing any tracks.
  def test_short_cut_errors(self):
    rows = "[0.020, 0], [0.022083333, 0]"
    result = self.split_with_file(rows, fail=True)
    self.assertIn("chapter 1", result.stderr)
    self.assertIn("pre-skip", result.stderr)
    self.assertFalse(self.output.exists())
    self.split_with_file("[0, 0]")
    target = self.output / "001.opus"
    original = target.read_bytes()
    audio = op.read_audio(self.source)
    start = (audio.end - audio.skip - 100) / op.RATE
    result = self.split_with_file(f"[0, 0], [{start}, 0]",
                                  "--overwrite", fail=True)
    self.assertIn("chapter 2", result.stderr)
    self.assertEqual(target.read_bytes(), original)
    self.assertFalse((self.output / "002.opus").exists())

  # Verify short copied cuts and reject a fade without enough lookback.
  def test_short_valid_cuts(self):
    audio = op.read_audio(self.source)
    boundary = audio.edges[2] - audio.skip
    for offset in (0, -100, -50):
      start = boundary + offset
      rows = f"[{start / op.RATE}, 0], [{(start + 100) / op.RATE}, 0]"
      self.split_with_file(rows, "--overwrite")
      self.assertEqual(len(self.decode("001.opus")), 100)
    start = (boundary - 50) / op.RATE
    end = (boundary + 480) / op.RATE
    self.split_with_file(f"[{start}, 0.01], [{end}, 0]",
                         "--overwrite", fail=True)
    self.assertEqual(len(self.decode("001.opus")), 100)

  # Exercise detection and feed the editable output back into split.
  def test_detect(self):
    self.invoke("detect", "--input", self.source, "--chapters-file",
                self.list, "--threshold", "-45dB", "--min-pause", "3")
    chapters = op.parse_chapters(self.list.read_text())
    self.assertEqual(len(chapters), 2)
    self.assertEqual([chapter.title for chapter in chapters], ["Original", "Original"])
    first, second = self.list.read_text().splitlines()[2:4]
    self.assertEqual(first.index("0,"), second.index("0,"))
    self.assertAlmostEqual(chapters[1].start / 48000, 2.3, delta=.1)
    self.invoke("split", "--input", self.source, self.output, "--chapters-file", self.list)
    self.assertEqual(len(self.decode("001.opus")), chapters[1].start)
    self.invoke("detect", "-i", self.source, "-c", self.list, "--min-pause", "4")
    self.assertEqual(self.list.read_text(),
                     '# Start time, Fade-out (seconds), Optional title\n'
                     'chapters = [\n  ["00:00:00.000", 0, "Original"],\n]\n')
    self.invoke("detect", "-i", self.source, "-c", self.list, "--threshold", "1dB", fail=True)

  # Check stereo activity, exact minimum length and odd midpoint rounding.
  def test_scan(self):
    frames = [(0, 0), (0, 1)] + [(0, 0)] * 4097 + [(1, 0), (0, 0)]
    stream = io.BytesIO(b"".join(struct.pack("<ff", *frame) for frame in frames))
    self.assertEqual(op.scan_frames(stream, 2, .1, 4097), [op.Chapter(0), op.Chapter(2051)])

  # Verify the adaptive default and the minimum override through the CLI.
  def test_adaptive(self):
    source = self.root / "adaptive.opus"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                    "aevalsrc='0.1*sin(440*2*PI*t)*not(between(t,6,9))':s=48000:d=15",
                    "-c:a", "libopus", source], check=True)
    self.source = source
    self.invoke("detect", "-i", self.source, "-c", self.list)
    chapters = op.parse_chapters(self.list.read_text())
    self.assertEqual(len(chapters), 2)
    self.assertEqual([chapter.title for chapter in chapters], ["", ""])
    first, second = self.list.read_text().splitlines()[2:4]
    self.assertEqual(first.index("0,"), second.index("0,"))
    self.assertAlmostEqual(chapters[1].start / op.RATE, 7.5, delta=.2)
    self.invoke("split", "--input", self.source, self.output, "--chapters-file", self.list)
    self.assertEqual(len(self.decode("001.opus")), chapters[1].start)
    self.invoke("detect", "-i", self.source, "-c", self.list, "-m", "4")
    self.assertEqual(self.list.read_text(
    ), "# Start time, Fade-out (seconds), Optional title\nchapters = [\n  [\"00:00:00.000\", 0, \"\"],\n]\n")

  # Check local volume changes, competing dips, and unbounded silence.
  def test_adaptive_pauses(self):
    peaks = [-5.] * 200 + [-20.] * 10 + [-5.] * 10 + [-30.] * 10 + [-5.] * 200
    peaks += [-35.] * 200 + [-50.] * 10 + [-35.] * 200
    self.assertEqual(op.find_adaptive_chapters(peaks, op.RATE),
                     [op.Chapter(0), op.Chapter(1080000), op.Chapter(3048000)])
    self.assertEqual(op.find_adaptive_chapters(peaks, op.RATE + 1), [op.Chapter(0)])
    for levels in ([], [-200.] * 20, [-200.] * 10 + [-5.] * 30 + [-200.] * 10):
      self.assertEqual(op.find_adaptive_chapters(levels, op.RATE), [op.Chapter(0)])

  # Include both channels and a partial final block in peak measurements.
  def test_peaks(self):
    stream = io.BytesIO(struct.pack("<ff", 0, -.5) * 4800 + struct.pack("<ff", 1, 0))
    peaks = op.read_peaks(stream, 2)
    self.assertEqual(len(peaks), 2)
    self.assertAlmostEqual(peaks[0], -6.02, places=2)
    self.assertEqual(peaks[1], 0)
