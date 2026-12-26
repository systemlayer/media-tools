#!/usr/bin/env python3
import argparse
import bisect
import errno
import hashlib
import json
import math
import os
import re
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
import tomllib
from array import array
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import BinaryIO, Callable, IO, Generator, cast

# The CLI reports this release version.
VERSION = "1.0.1"

# Opus granules always use this clock.
RATE = 48000

# Search this far before the requested fade for a smooth packet boundary.
MAX_TAIL_LOOKBACK_SECONDS = 5


# A chapter uses playable sample offsets.
@dataclass
class Chapter:
  start: int
  fade: int = 0
  title: str = ""


# Parse unsigned decimal seconds or clock notation.
def parse_time(value: str, clock: bool = True) -> Fraction:
  parts = value.split(":")
  if len(parts) > (3 if clock else 1) or not re.fullmatch(r"(?:\d+(?:\.\d*)?|\.\d+)", parts[-1]):
    raise ValueError(f"invalid time {value}")
  seconds = Fraction(parts[-1])
  for index, field in enumerate(reversed(parts[:-1])):
    if not field.isdecimal() or (index == 0 and seconds >= 60) or (index and int(field) >= 60):
      raise ValueError(f"invalid time {value}")
    seconds += int(field) * 60 ** (index + 1)
  return seconds


# Round sample ties forward.
def round_samples(seconds: Fraction) -> int:
  return math.floor(seconds * RATE + Fraction(1, 2))


# Convert numeric seconds or a quoted start time to playable samples.
def parse_offset(value: object, clock: bool) -> int:
  if clock and isinstance(value, str):
    return round_samples(parse_time(value))
  if type(value) is int and value >= 0:
    return value * RATE
  if isinstance(value, Decimal) and value.is_finite() and value >= 0:
    return round_samples(Fraction(value))
  raise ValueError(f"invalid {'start' if clock else 'fade'} time {value}")


# Read the chapter array once and identify invalid rows by track number.
def parse_chapters(text: str) -> list[Chapter]:
  rows: object = tomllib.loads(text, parse_float=Decimal).get("chapters")
  if not isinstance(rows, list) or not rows:
    raise ValueError("expected a nonempty chapters array")
  chapters: list[Chapter] = []
  for index, row in enumerate(cast(list[object], rows), 1):
    if not isinstance(row, list):
      raise ValueError(f"chapter {index} must be an array")
    fields = cast(list[object], row)
    if len(fields) not in (2, 3):
      raise ValueError(f"chapter {index} needs a start, fade and optional title")
    title = fields[2] if len(fields) == 3 and fields[2] else ""
    if not isinstance(title, str):
      raise ValueError(f"chapter {index} title must be a string")
    try:
      start = parse_offset(fields[0], True)
      fade = parse_offset(fields[1], False)
    except ValueError as error:
      raise ValueError(f"chapter {index}: {error}") from error
    chapters.append(Chapter(start, fade, title))
  return chapters


# Read chapter timestamps from ffprobe without floating-point conversion.
def probe_chapters(path: Path) -> list[Chapter]:
  data = subprocess.check_output(["ffprobe", "-v", "error", "-show_chapters", "-of", "json", path])
  chapters: list[Chapter] = []
  for item in json.loads(data)["chapters"]:
    start = Fraction(item["time_base"]) * item["start"]
    title = item.get("tags", {}).get("title", "")
    chapters.append(Chapter(round_samples(start), title=" ".join(title.splitlines())))
  if not chapters:
    raise ValueError("no embedded chapters")
  return chapters


# Round sample offsets to the requested clock precision, carrying halfway values forward.
def format_clock(samples: int, digits: int) -> str:
  scale = 10 ** digits
  ticks = (samples * scale + RATE // 2) // RATE
  seconds, fraction = divmod(ticks, scale)
  minutes, seconds = divmod(seconds, 60)
  hours, minutes = divmod(minutes, 60)
  return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{fraction:0{digits}d}"


# Show the chapter-relative join in clock time and decimal seconds.
def format_join(samples: int) -> str:
  return f"{format_clock(samples, 9)} ({samples/RATE:.9f})"


# Publish a completed file from /tmp, copying when the destination is on another filesystem.
def publish_file(temp: Path, target: Path, overwrite: bool) -> None:
  try:
    if overwrite:
      temp.replace(target)
    else:
      os.link(temp, target)
      temp.unlink()
    return
  except OSError as error:
    if error.errno != errno.EXDEV:
      raise
  with temp.open("rb") as source:
    if overwrite:
      target.unlink(missing_ok=True)
    with target.open("xb") as output:
      shutil.copyfileobj(source, output)
  temp.unlink()


# Write the UTF-8 TOML list in /tmp before publishing it.
def write_list(path: Path, chapters: list[Chapter]) -> None:
  timestamps = [format_clock(chapter.start, 3) for chapter in chapters]
  width = max(map(len, timestamps)) + 4
  with tempfile.TemporaryDirectory(dir="/tmp") as folder:
    temp = Path(folder) / "chapters"
    with temp.open("w", encoding="utf-8") as output:
      output.write("# Start time, Fade-out (seconds), Optional title\n")
      output.write("chapters = [\n")
      for timestamp, chapter in zip(timestamps, chapters):
        start = f'"{timestamp}",'.ljust(width)
        # TOML also requires escaping DEL in basic strings.
        quoted = json.dumps(chapter.title, ensure_ascii=False).replace("\x7f", "\\u007f")
        output.write(f"  [{start}0, {quoted}],\n")
      output.write("]\n")
    publish_file(temp, path, True)


# Scan decoded frames across pipe reads, ignoring unbounded quiet runs.
def scan_frames(stream: IO[bytes], channels: int, limit: float, minimum: int) -> list[Chapter]:
  chapters = [Chapter(0)]
  quiet = 0
  position = 0
  while data := stream.read(4096 * channels * 4):
    frame: tuple[float, ...]
    for frame in struct.iter_unpack(f"<{channels}f", data):
      if max(map(abs, frame)) < limit:
        quiet += 1
      else:
        if quiet >= minimum and quiet < position:
          chapters.append(Chapter(position - quiet // 2))
        quiet = 0
      position += 1
  return chapters


# Measure the loudest sample across channels in each 100ms block read from FFmpeg.
def read_peaks(stream: IO[bytes], channels: int) -> list[float]:
  peaks: list[float] = []
  while data := stream.read(RATE // 10 * channels * 4):
    samples = array("f", data)
    if samples.itemsize != 4 or len(samples) % channels:
      raise ValueError("invalid decoded audio frame")
    if sys.byteorder == "big":
      samples.byteswap()
    peak = max(max(samples), -min(samples))
    peaks.append(20 * math.log10(max(peak, 1e-10)))
  return peaks


# Find bounded dips relative to the surrounding 30 seconds and rank by depth and duration.
def find_adaptive_chapters(peaks: list[float], minimum: int) -> list[Chapter]:
  block = RATE // 10
  candidates: list[tuple[float, int]] = []
  start = 0
  score = 0.0
  for index, peak in enumerate(peaks):
    median = statistics.median(peaks[max(0, index - 150):index + 151])
    depth = median - peak - 10.5
    if depth >= 0:
      score += depth
      continue
    if start and (index - start) * block >= minimum:
      candidates.append((-score, (start + index) * block // 2))
    start = index + 1
    score = 0.0

  # Keep the strongest midpoint in each group of competing cuts.
  starts = [0]
  for score, midpoint in sorted(candidates):
    index = bisect.bisect_left(starts, midpoint)
    if midpoint - starts[index - 1] < 5 * RATE:
      continue
    if index < len(starts) and starts[index] - midpoint < 5 * RATE:
      continue
    starts.insert(index, midpoint)
  return [Chapter(start) for start in starts]


# Decode the first audio stream with FFmpeg and collect pause midpoints.
def detect(path: Path, threshold: str | None, pause: str | None) -> list[Chapter]:
  if threshold is not None and not re.fullmatch(r"-?(?:\d+(?:\.\d*)?|\.\d+)dB", threshold, re.I):
    raise ValueError("expected a nonpositive threshold in dB")
  db = float(threshold[:-2]) if threshold is not None else 0.0
  if pause is None:
    pause = "1" if threshold is None else "3"
  minimum = math.ceil(parse_time(pause, False) * RATE)
  if not math.isfinite(db) or db > 0 or minimum <= 0:
    raise ValueError("expected a nonpositive threshold and a positive minimum pause")
  data = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "a:0",
                                  "-show_entries", "stream=channels:stream_tags=title",
                                  "-of", "json", path])
  stream = json.loads(data)["streams"][0]
  channels = int(stream["channels"])
  title = ""
  for key, value in stream.get("tags", {}).items():
    if key.lower() == "title":
      title = value
      break
  command = ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", path, "-map", "0:a:0", "-ar", str(RATE),
             "-f", "f32le", "-"]
  with subprocess.Popen(command, stdout=subprocess.PIPE) as process:
    assert process.stdout is not None
    if threshold is None:
      chapters = find_adaptive_chapters(read_peaks(process.stdout, channels), minimum)
    else:
      chapters = scan_frames(process.stdout, channels, 10 ** (db / 20), minimum)
    if process.wait():
      raise subprocess.CalledProcessError(process.returncode, command)
  for chapter in chapters:
    chapter.title = title
  return chapters


# Build the non-reflected Ogg CRC lookup table.
def build_crc() -> list[int]:
  table: list[int] = []
  for byte in range(256):
    value = byte << 24
    bits_left = 8
    while bits_left:
      value = (value << 1) ^ (0x04c11db7 if value & 0x80000000 else 0)
      bits_left -= 1
    table.append(value & 0xffffffff)
  return table


# Reuse the CRC table across pages.
CRC = build_crc()


# Calculate a page checksum with its checksum field cleared.
def checksum(page: bytes) -> int:
  value = 0
  for byte in page:
    value = ((value << 8) & 0xffffffff) ^ CRC[(value >> 24) ^ byte]
  return value


# Derive decoded samples from the Opus TOC and frame count.
def count_samples(packet: bytes) -> int:
  toc = packet[0]
  config = toc >> 3
  if config < 12:
    size = (480, 960, 1920, 2880)[config % 4]
  elif config < 16:
    size = (480, 960)[config % 2]
  else:
    size = 120 << (config % 4)
  count = (1, 2, 2, packet[1] & 63 if len(packet) > 1 else 0)[toc & 3]
  if not 0 < size * count <= 5760:
    raise ValueError("invalid Opus packet duration")
  return size * count


# Store packets and cumulative decoded sample boundaries.
@dataclass
class Audio:
  head: bytes
  tags: bytes
  packets: list[bytes]
  edges: list[int]
  skip: int
  end: int


# Read one logical stream, checking page sequence, continuation and CRC.
def read_audio(path: Path) -> Audio:
  packets: list[bytes] = []
  partial = bytearray()
  edges = [0]
  serial = None
  sequence = 0
  origin = None
  with path.open("rb") as source:
    while True:
      header = source.read(27)
      magic, flags, granule, number, index, crc, count = struct.unpack("<5sBqIIIB", header)
      if serial is None:
        serial = number
      if (magic != b"OggS\0" or serial != number or index != sequence or
              bool(flags & 1) != bool(partial) or bool(flags & 2) != (sequence == 0)):
        raise ValueError("invalid Ogg page sequence")
      sequence += 1
      laces = source.read(count)
      body = source.read(sum(laces))
      if len(body) != sum(laces) or checksum(header[:22] + bytes(4) + header[26:] +
                                             laces + body) != crc:
        raise ValueError("invalid Ogg page checksum")
      offset = 0
      before = len(edges)
      for size in laces:
        partial.extend(body[offset:offset + size])
        offset += size
        if size < 255:
          packets.append(bytes(partial))
          partial.clear()
          if len(packets) > 2:
            edges.append(edges[-1] + count_samples(packets[-1]))
      if len(edges) > before and not flags & 4:
        if origin is None:
          origin = granule - edges[-1]
        if origin < 0 or granule != origin + edges[-1]:
          raise ValueError("invalid Ogg granule position")
      if flags & 4:
        if partial or source.read(1):
          raise ValueError("expected one complete Ogg stream")
        break
  head, tags = packets[:2]
  if not head.startswith(b"OpusHead") or not tags.startswith(b"OpusTags"):
    raise ValueError("expected Opus headers")
  skip = struct.unpack_from("<H", head, 10)[0]
  end = granule - (origin or 0)
  if not skip < end <= edges[-1] or end <= edges[before - 1]:
    raise ValueError("invalid final Opus granule")
  return Audio(head, tags, packets[2:], edges, skip, end)


# Copy raw comments, including repeated artwork, with track-specific replacements.
def update_tags(tags: bytes, chapter: Chapter) -> bytes:
  offset = 12 + struct.unpack_from("<I", tags, 8)[0]
  count = struct.unpack_from("<I", tags, offset)[0]
  prefix = tags[:offset]
  offset += 4
  comments: list[bytes] = []
  for comment_number in range(1, count + 1):
    length = struct.unpack_from("<I", tags, offset)[0]
    offset += 4
    field = tags[offset:offset + length]
    offset += length
    if len(field) != length:
      raise ValueError(f"truncated Opus comment {comment_number}")
    name = field.partition(b"=")[0].upper()
    if name == b"OPUSSPLICE_SOURCE_START":
      continue
    key = name.split(b"-")[0]
    if key.startswith(b"REPLAYGAIN_") or key in (b"R128_TRACK_GAIN", b"R128_ALBUM_GAIN"):
      continue
    if key.startswith(b"CHAPTER") or key in (
        b"DURATION", b"LENGTH", b"TOTALDURATION", b"TOTAL_SAMPLES", b"FILESIZE", b"BPS",
            b"NUMBER_OF_FRAMES", b"NUMBER_OF_BYTES"):
      continue
    if chapter.title and key == b"TITLE":
      continue
    comments.append(field)
  if chapter.title:
    comments.append(b"TITLE=" + chapter.title.encode())
  comments.append(b"OPUSSPLICE_SOURCE_START=" + format_clock(chapter.start, 3).encode())
  return prefix + struct.pack("<I", len(comments)) + b"".join(
      struct.pack("<I", len(field)) + field for field in comments)


# Write copied packets and an optional fade tail on one continuous Ogg timeline.
def write_stream(output: BinaryIO, audio: Audio, start: int, end: int, tags: bytes,
                 tail: Audio | None) -> None:
  first = max(0, bisect.bisect_right(audio.edges, start - 3840) - 1)
  last = bisect.bisect_left(audio.edges, end)
  base = audio.edges[first]
  head = audio.head[:10] + struct.pack("<H", start - base) + audio.head[12:]
  # The main part always comes directly from the source, even in a trial.
  # Never re-encode these packets. Only the optional tail may be encoded.
  packets = audio.packets[first:last]
  edges = audio.edges[first + 1:last + 1]
  if tail is not None:
    join = edges[-1]
    packets.extend(tail.packets)
    edges.extend(join + edge for edge in tail.edges[1:])
    end = join + tail.end
  sequence = 0
  for index, packet in enumerate([head, tags, *packets]):
    granule = 0 if index < 2 else min(end, edges[index - 2]) - base
    laces = bytes([255]) * (len(packet) // 255) + bytes([len(packet) % 255])
    for offset in range(0, len(laces), 255):
      segments = laces[offset:offset + 255]
      final = offset + 255 >= len(laces)
      flags = (2 if sequence == 0 else 0) | (1 if offset else 0)
      if final and index == len(packets) + 1:
        flags |= 4
      header = struct.pack("<4sBBqIIIB", b"OggS", 0, flags, granule if final else -1,
                           1, sequence, 0, len(segments))
      page = header + segments + packet[offset * 255:(offset + 255) * 255]
      output.write(page[:22] + struct.pack("<I", checksum(page)) + page[26:])
      sequence += 1


# Have FFmpeg decode the source and write only the faded tail to a temporary file.
def encode_tail(path: Path, temp: Path, audio: Audio, start: int, end: int, fade_start: int) -> Audio:
  # The tail runs from the candidate join to the chapter end. Trim away
  # the entire main part before the encoder sees any samples.
  # A single Opus stream has no midstream pre-skip. Advance the encoder input by
  # its lookahead so the final granule still lands exactly on the chapter boundary.
  delay = 120
  gain = struct.unpack_from("<h", audio.head, 16)[0] / 256
  filters = (f"atrim=start_sample={start}:end_sample={end},asetpts=PTS-STARTPTS,"
             f"afade=t=out:ss={fade_start-start}:ns={end-fade_start},volume={-gain}dB,"
             f"apad=whole_len={delay+1},atrim=start_sample={delay},asetpts=PTS-STARTPTS")
  # Opus supports different bitrates and compatible encoder settings within one stream.
  # Raise FFmpeg's libopus defaults (64kbps mono, 96kbps stereo) to preserve more
  # detail during re-encoding. Let FFmpeg choose the bitrate for other layouts.
  bitrate = {1: "96k", 2: "192k"}.get(audio.head[9])
  bitrate_args = ["-b:a", bitrate] if bitrate else []
  # Parallel FFmpeg processes must not change or restore the shared terminal settings.
  subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", path, "-map", "0:a:0",
                  "-map_metadata", "-1", "-map_chapters", "-1", "-af", filters,
                  "-c:a", "libopus", "-application", "lowdelay", *bitrate_args, "-y", temp], check=True)
  tail = read_audio(temp)
  if tail.skip != delay or tail.end != max(end - start, delay + 1):
    raise ValueError("unexpected encoded tail length")
  if tail.head[9] != audio.head[9] or tail.head[18:] != audio.head[18:]:
    raise ValueError("encoded tail has incompatible Opus channel mapping")
  tail.end = end - start
  return tail


# Decode a temporary Ogg file with FFmpeg for a sample-by-sample comparison.
def decode_samples(path: Path, channels: int, frames: int) -> "array[float]":
  data = subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", path,
                                  "-map", "0:a:0", "-af", f"atrim=end_sample={frames}",
                                  "-f", "f32le", "-"])
  samples = array("f", data)
  if sys.byteorder == "big":
    samples.byteswap()
  if len(samples) != frames * channels:
    raise ValueError("unexpected decoded sample count")
  return samples


# Measure the worst spike and the overall error across all channels.
def score_join(source: "array[float]", trial: "array[float]") -> tuple[float, float]:
  errors = [abs(a - b) for a, b in zip(source, trial, strict=True)]
  return max(errors), math.sqrt(sum(error * error for error in errors) / len(errors))


# Limit concurrent FFmpeg processes to the CPUs available to this process.
def count_workers(total: int) -> int:
  count = getattr(os, "process_cpu_count", os.cpu_count)()
  return min(total, 8, count or 1)


# Run checks in threads, yielding results in input order and cancelling queued work on exit.
def check_candidates(candidates: list[int], check: Callable[[int], tuple[float, float, Audio]]
                     ) -> Generator[tuple[float, float, Audio], None, None]:
  workers = count_workers(len(candidates))
  if workers <= 1:
    for join in candidates:
      yield check(join)
    return
  remaining = iter(candidates[workers:])
  pending: deque[Future[tuple[float, float, Audio]]] = deque()
  with ThreadPoolExecutor(max_workers=workers) as pool:
    try:
      for join in candidates[:workers]:
        pending.append(pool.submit(check, join))
      while pending:
        yield pending.popleft().result()
        join = next(remaining, None)
        if join is not None:
          pending.append(pool.submit(check, join))
    finally:
      for future in pending:
        future.cancel()


# Field order also determines the search key used for checksums.
CACHE_FIELDS: tuple[str, ...] = ("source_sha256", "ffmpeg_version", "rate", "max_tail_lookback_samples",
                                 "search_version", "start", "end", "fade")


# Index valid rows by their search settings, keeping the last valid duplicate.
def index_cache(rows: list[object]) -> dict[tuple[str | int, ...], int]:
  entries: dict[tuple[str | int, ...], int] = {}
  for row in rows:
    if not isinstance(row, dict):
      continue
    fields = cast(dict[str, object], row)
    values = tuple(fields.get(name) for name in CACHE_FIELDS)
    if not all(type(value) is str for value in values[:2]):
      continue
    if not all(type(value) is int for value in values[2:]):
      continue
    key = cast(tuple[str | int, ...], values)
    join = fields.get("join")
    if type(join) is int and fields.get("checksum") == hash_join(key, join):
      entries[key] = join
  return entries


# Read the working directory cache and identify the source and FFmpeg version.
def load_cache(path: Path, source: Path) -> tuple[dict[tuple[str | int, ...], int], list[str | int]] | None:
  try:
    with source.open("rb") as stream:
      digest = hashlib.file_digest(stream, "sha256").hexdigest()
    version = subprocess.check_output(["ffmpeg", "-version"], stderr=subprocess.STDOUT)
    first_line = version.partition(b"\n")[0].decode("utf-8").strip()
    if not first_line:
      print("Cache unavailable: missing FFmpeg version", file=sys.stderr)
      return None
    settings = [digest, first_line, RATE, round(MAX_TAIL_LOOKBACK_SECONDS * RATE), 2]
    try:
      data: object = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
      return {}, settings
    except (ValueError, RecursionError):
      return {}, settings
    if isinstance(data, dict):
      entries = cast(dict[str, object], data).get("opussplice")
      if isinstance(entries, list):
        return index_cache(cast(list[object], entries)), settings
    print(f"Skipping unrelated cache file {path}", file=sys.stderr)
  except (OSError, UnicodeError, subprocess.CalledProcessError) as error:
    print(f"Cache unavailable: {error}", file=sys.stderr)
  return None


# Bind the selected sample to the complete search key.
def hash_join(key: tuple[str | int, ...], join: int) -> str:
  payload = json.dumps([json.dumps(key, separators=(",", ":")), join], separators=(",", ":"))
  return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# Write flat rows in insertion order and publish the updated cache from /tmp.
def save_cache(path: Path, entries: dict[tuple[str | int, ...], int]) -> None:
  try:
    rows: list[dict[str, str | int]] = []
    for key, join in entries.items():
      row = dict(zip(CACHE_FIELDS, key, strict=True))
      row["join"] = join
      row["checksum"] = hash_join(key, join)
      rows.append(row)
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
      temp = Path(folder) / "cache.json"
      temp.write_text(json.dumps({"opussplice": rows}, indent=2) + "\n", encoding="utf-8")
      publish_file(temp, path, True)
  except (OSError, ValueError, RecursionError) as error:
    print(f"Could not save cache: {error}", file=sys.stderr)


# Write temporary excerpts and trials, using FFmpeg to encode and compare tails.
def choose_join(folder: Path, audio: Audio, start: int, end: int, target: int,
                candidates: list[int], cached: int | None = None) -> tuple[int, Audio]:
  excerpt = folder / "excerpt.opus"
  base = max(start, candidates[0] - RATE)
  channels = audio.head[9]
  # Give the decoder up to one second of copied history before the first join.
  with excerpt.open("wb") as output:
    write_stream(output, audio, base, end, audio.tags, None)
  if cached is not None:
    return cached, encode_tail(excerpt, folder / "tail.opus", audio,
                               cached - base, end - base, target - base)
  reference = decode_samples(excerpt, channels, min(end, candidates[-1] + 2880) - base)
  best: tuple[float, float, int, int] | None = None
  winner: Audio | None = None
  total = len(candidates)

  # Encode and decode a trial with FFmpeg in a private temporary directory.
  def check(join: int) -> tuple[float, float, Audio]:
    with tempfile.TemporaryDirectory(dir=folder) as directory:
      trial = Path(directory) / "trial.opus"
      offset = join - base
      tail = encode_tail(excerpt, Path(directory) / "tail.opus",
                         audio, offset, end - base, target - base)
      with trial.open("wb") as output:
        write_stream(output, audio, base, join, audio.tags, tail)
      frames = min(end - base, offset + 2880)
      decoded = decode_samples(trial, channels, frames)
      begin = offset * channels
      peak, rms = score_join(reference[begin:frames * channels], decoded[begin:])
      return peak, rms, tail

  with closing(check_candidates(candidates, check)) as results:
    for index, (peak, rms, tail) in enumerate(results, 1):
      join = candidates[index - 1]
      rank = (peak, rms, abs(join - target), join)
      if best is None or rank < best:
        best = rank
        winner = tail
      if index * 10 // total > (index - 1) * 10 // total:
        print(f"  Checked {index} of {total} joins.", flush=True)
  if best is None or winner is None:
    raise ValueError("no eligible fade join")
  return best[-1], winner


# Validate cuts and find the packet boundaries separating the main part and tail.
def plan_cuts(audio: Audio, chapters: list[Chapter]) -> list[tuple[list[int], int]]:
  if not chapters:
    raise ValueError("empty chapter list")
  cuts: list[tuple[list[int], int]] = []
  for index, chapter in enumerate(chapters):
    start = chapter.start + audio.skip
    end = chapters[index + 1].start + audio.skip if index + 1 < len(chapters) else audio.end
    if not audio.skip <= start < end <= audio.end:
      raise ValueError(f"chapter {index+1} has invalid or unordered starts")
    candidates: list[int] = []
    if chapter.fade:
      if chapter.fade >= end - start:
        raise ValueError(f"chapter {index+1} fade covers or exceeds the chapter")
      target = end - chapter.fade
      lookback = round(MAX_TAIL_LOOKBACK_SECONDS * RATE)
      if target - start < lookback:
        raise ValueError(f"chapter {index+1} is {(end-start)/RATE:.9f}s long but needs "
                         f"{(chapter.fade+lookback)/RATE:.9f}s for the fade and lookback")
      # Keep at least one playable sample in the copied main part.
      first = bisect.bisect_left(audio.edges, max(start + 1, target - lookback))
      last = bisect.bisect_right(audio.edges, target)
      candidates = audio.edges[first:last]
      if not candidates:
        raise ValueError(f"chapter {index+1} has no packet boundary in the fade lookback window")
    else:
      # FFmpeg 7.1.6 can retain skipped samples when both trims fall inside one packet.
      last = bisect.bisect_left(audio.edges, end)
      if audio.edges[last - 1] < start and end < audio.edges[last]:
        raise ValueError(f"chapter {index+1} requires pre-skip and final trimming within "
                         "one packet, which can add extra samples in FFmpeg")
    cuts.append((candidates, end))
  return cuts


# Stage tracks and FFmpeg trials in /tmp before publishing each completed track.
def split(path: Path, directory: Path, chapters: list[Chapter], overwrite: bool,
          cache: bool = True) -> None:
  audio = read_audio(path)
  cuts = plan_cuts(audio, chapters)
  paths = [directory / f"{index+1:03d}.opus" for index in range(len(chapters))]
  for target in paths:
    if target.resolve() == path.resolve() or (not overwrite and target.exists()):
      raise FileExistsError(f"output already exists: {target}")
  directory.mkdir(parents=True, exist_ok=True)
  cache_path = Path("cache.json")
  state = load_cache(cache_path, path) if cache and any(cut[0] for cut in cuts) else None
  with tempfile.TemporaryDirectory(dir="/tmp") as folder:
    temp = Path(folder) / "track.opus"
    for chapter, (candidates, end), target in zip(chapters, cuts, paths):
      title = f" ({chapter.title})" if chapter.title else ""
      print(f"Chapter {target.stem} of {len(chapters)}{title} → {target.name}", flush=True)
      tags = update_tags(audio.tags, chapter)
      start = chapter.start + audio.skip
      join = end
      tail = None
      key: tuple[str | int, ...] = ()
      cached = None
      if candidates:
        if state is not None:
          entries, settings = state
          key = (*settings, start, end, chapter.fade)
          sample = entries.get(key)
          if sample in candidates:
            cached = sample
        if cached is None:
          print(f"  Checking {len(candidates)} joins before the fade.", flush=True)
        else:
          print("  Using cached join.", flush=True)
        join, tail = choose_join(Path(folder), audio, start, end, end - chapter.fade,
                                 candidates, cached)
        print(f"  Selected join at {format_join(join - start)}", flush=True)
      else:
        print("  Copying all audio packets.", flush=True)
      with temp.open("wb") as output:
        write_stream(output, audio, start, join, tags, tail)
      publish_file(temp, target, overwrite)
      print(f"  Saved {target}.", flush=True)
      if state is not None and key and cached is None:
        state[0][key] = join
        save_cache(cache_path, state[0])


# Parse CLI arguments and dispatch filesystem and subprocess operations.
def main() -> None:
  parser = argparse.ArgumentParser(prog="opussplice")
  parser.add_argument("-V", "--version", action="version", version=VERSION)
  commands = parser.add_subparsers(dest="command", required=True)
  for name in ("extract", "detect", "split"):
    command = commands.add_parser(name, allow_abbrev=name != "split")
    command.add_argument("-i", "--input", type=Path, required=True, help="input Opus file")
    command.add_argument("-c", "--chapters-file", type=Path, required=True,
                         help="read chapters from a UTF-8 TOML file" if name == "split"
                         else "write chapters to a UTF-8 TOML file")
    if name == "detect":
      command.add_argument("-t", "--threshold",
                           help="use a fixed threshold in dB instead of adaptive detection")
      command.add_argument("-m", "--min-pause",
                           help="minimum seconds (default 1 adaptive, 3 fixed)")
    if name == "split":
      command.add_argument("output", type=Path, help="output directory")
      command.add_argument("-w", "--overwrite", action="store_true")
      command.add_argument("--no-cache", action="store_true", help="disable fade join caching")
  args = parser.parse_args()
  try:
    if args.command != "split" and args.input.resolve() == args.chapters_file.resolve():
      raise ValueError("chapter list would overwrite the input")
    if args.command == "detect":
      write_list(args.chapters_file, detect(args.input, args.threshold, args.min_pause))
    elif args.command == "extract":
      write_list(args.chapters_file, probe_chapters(args.input))
    else:
      chapters = parse_chapters(args.chapters_file.read_text(encoding="utf-8"))
      split(args.input, args.output, chapters, args.overwrite, cache=not args.no_cache)
  except (ValueError, OSError, struct.error, IndexError, subprocess.CalledProcessError) as error:
    parser.exit(1, f"opussplice: {error}\n")


if __name__ == "__main__":
  main()
