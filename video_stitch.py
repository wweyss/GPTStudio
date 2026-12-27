"""ffmpeg helpers for long videos: last frame of a segment (-> start frame of the next one) and lossless concatenation.

Every ffmpeg call runs under one global semaphore (memory protection) and a hard timeout; temp files live in a private
temporary directory that is always removed. Nothing here talks to a paid API.
"""
import asyncio
import math
import os
import shutil
import tempfile

FFMPEG_SLOTS = 2
FFMPEG_TIMEOUT = 120
_sem = asyncio.Semaphore(FFMPEG_SLOTS)  # global: at most FFMPEG_SLOTS ffmpeg/ffprobe processes at once


class StitchError(Exception):
    pass


class StitchPending(Exception):
    """Every paid part is finished and stored, only ffmpeg failed: retried later without calling the AI."""


def available() -> bool:
    return shutil.which("ffmpeg") is not None


async def _ffmpeg(*args, timeout=None, cwd=None):
    async with _sem:
        try:
            proc = await asyncio.create_subprocess_exec("ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", *args,
                                                        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE, cwd=cwd)
        except OSError as error:
            raise StitchError("ffmpeg is not installed") from error
        try:
            _, err = await asyncio.wait_for(proc.communicate(), timeout or FFMPEG_TIMEOUT)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise StitchError("ffmpeg timeout") from None
        except asyncio.CancelledError:
            proc.kill()
            raise
    if proc.returncode != 0:
        raise StitchError((err or b"").decode("utf-8", "replace")[-200:] or "ffmpeg failed")


async def last_frame(video: bytes) -> tuple[bytes, str]:
    """(PNG bytes, mime) of the final frame of an MP4."""
    work = tempfile.mkdtemp(prefix="gs-frame-")
    try:
        src, dst = os.path.join(work, "in.mp4"), os.path.join(work, "last.png")
        await asyncio.to_thread(_write, src, video)
        await _ffmpeg("-y", "-sseof", "-0.1", "-i", src, "-vframes", "1", dst)
        data = await asyncio.to_thread(_read, dst)
        if not data:
            raise StitchError("empty frame")
        return data, "image/png"
    finally:
        shutil.rmtree(work, ignore_errors=True)


async def concat(parts: list[bytes]) -> bytes:
    """Join MP4 segments (same codec/size from the same model) with the concat demuxer: `-c copy`, re-encode only as a fallback."""
    if len(parts) == 1:
        return parts[0]
    work = tempfile.mkdtemp(prefix="gs-concat-")
    try:
        names = []
        for i, data in enumerate(parts):
            name = os.path.join(work, f"seg{i}.mp4")
            await asyncio.to_thread(_write, name, data)
            names.append(name)
        lst, out = os.path.join(work, "list.txt"), os.path.join(work, "out.mp4")
        await asyncio.to_thread(_write, lst, "".join(f"file '{n.replace(chr(92), '/')}'\n" for n in names).encode())
        try:
            await _ffmpeg("-y", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", out)
        except StitchError:
            await _ffmpeg("-y", "-f", "concat", "-safe", "0", "-i", lst, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", out)
        data = await asyncio.to_thread(_read, out)
        if not data:
            raise StitchError("empty output")
        return data
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _write(path, data):
    with open(path, "wb") as handle:
        handle.write(data)


def _read(path):
    with open(path, "rb") as handle:
        return handle.read()


# ------------------------------------------------------------------ disk-based variants (segments never sit in RAM together)
MIN_SEGMENT_SECONDS = 1.0


async def probe(path: str) -> dict:
    """{'duration': float, 'video': bool, 'audio': bool} from ffprobe. Raises StitchError for an unreadable / non-video file."""
    async with _sem:
        try:
            proc = await asyncio.create_subprocess_exec("ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path,
                                                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        except OSError as error:
            raise StitchError("ffprobe is not installed") from error
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), 30)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise StitchError("ffprobe timeout") from None
    if proc.returncode != 0:
        raise StitchError("ffprobe failed")
    import json
    try:
        info = json.loads(out or b"{}")
        kinds = {s.get("codec_type") for s in info.get("streams", [])}
        duration = float((info.get("format") or {}).get("duration") or 0)
    except (ValueError, TypeError):
        raise StitchError("ffprobe output is unreadable") from None
    return {"duration": duration, "video": "video" in kinds, "audio": "audio" in kinds}


async def last_frame_file(path: str) -> tuple[bytes, str]:
    """Final frame of an MP4 on disk -> (PNG bytes, mime)."""
    work = tempfile.mkdtemp(prefix="gs-frame-")
    try:
        dst = os.path.join(work, "last.png")
        await _ffmpeg("-y", "-sseof", "-0.1", "-i", path, "-vframes", "1", dst)
        data = await asyncio.to_thread(_read, dst)
        if not data:
            raise StitchError("empty frame")
        return data, "image/png"
    finally:
        shutil.rmtree(work, ignore_errors=True)


async def mux_audio(video_path: str, audio_path: str, out_path: str) -> None:
    """Replace the sound of an MP4 with an audio track: video is copied, audio becomes AAC, the shorter stream ends the file.
    Inputs are never modified; the caller decides what a failure means (StitchError)."""
    work = tempfile.mkdtemp(prefix="gs-mux-")
    try:
        tmp = os.path.join(work, "out.mp4")
        await _ffmpeg("-y", "-i", video_path, "-i", audio_path, "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                      "-shortest", "-movflags", "+faststart", "-f", "mp4", tmp)
        if not os.path.isfile(tmp) or os.path.getsize(tmp) <= 0:
            raise StitchError("empty output")
        await asyncio.to_thread(shutil.move, tmp, out_path)
    finally:
        shutil.rmtree(work, ignore_errors=True)


async def strip_audio(video_path: str, out_path: str) -> str:
    """Copy of a video without its audio stream (video is copied, not re-encoded). Raises StitchError; the input is never modified."""
    work = tempfile.mkdtemp(prefix="gs-strip-")
    try:
        tmp = os.path.join(work, "out.mp4")
        await _ffmpeg("-y", "-i", video_path, "-c:v", "copy", "-an", "-movflags", "+faststart", "-f", "mp4", tmp)
        if not os.path.isfile(tmp) or os.path.getsize(tmp) <= 0:
            raise StitchError("empty output")
        await asyncio.to_thread(shutil.move, tmp, out_path)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return out_path


async def extract_audio(video_path: str, out_path: str) -> str | None:
    """The audio track of a video as AAC, or None when the video has no audio stream. Raises StitchError; the input is never modified."""
    if not (await probe(video_path)).get("audio"):
        return None
    work = tempfile.mkdtemp(prefix="gs-extract-")
    try:
        tmp = os.path.join(work, "out.m4a")
        await _ffmpeg("-y", "-i", video_path, "-vn", "-c:a", "aac", "-b:a", "128k", "-f", "ipod", tmp)
        if not os.path.isfile(tmp) or os.path.getsize(tmp) <= 0:
            raise StitchError("empty output")
        await asyncio.to_thread(shutil.move, tmp, out_path)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return out_path


async def concat_files(paths: list[str], out_path: str) -> None:
    """Join MP4 files on disk into out_path (`-c copy`; re-encode only as a fallback). Inputs are never modified or deleted,
    so a failed join can simply be repeated without calling the AI again."""
    if not paths:
        raise StitchError("nothing to join")
    work = tempfile.mkdtemp(prefix="gs-concat-")
    try:
        lst = os.path.join(work, "list.txt")
        await asyncio.to_thread(_write, lst, "".join("file '%s'\n" % p.replace(chr(92), "/").replace("'", "'\\''") for p in paths).encode())
        try:
            await _ffmpeg("-y", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", "-f", "mp4", out_path)
        except StitchError:
            await _ffmpeg("-y", "-f", "concat", "-safe", "0", "-i", lst, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-f", "mp4", out_path)
        if not os.path.isfile(out_path) or os.path.getsize(out_path) <= 0:
            raise StitchError("empty output")
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ------------------------------------------------------------------ reel assembly (several scenes + narration + music)
REEL_FFMPEG_TIMEOUT = 300   # one full re-encode / mix: far longer than a stream-copy join
REEL_SIZES = {"9:16": (1080, 1920), "16:9": (1920, 1080)}
CROSSFADE_SECONDS = 0.5


async def join_clips(paths: list[str], out_path: str, ratio: str, crossfade: bool = False, trims: list | None = None) -> None:
    """Scene clips of different models (other sizes / codecs) -> one MP4 of the reel size. Every clip is scaled and padded to the
    frame, optionally with a short crossfade between scenes. Sound is kept only when EVERY clip has it. Inputs are never modified.
    `trims[n]` = None (whole clip) or the keep-segments [(start, end), ...] of clip n, clamped to its real length."""
    if len(paths) < 2 or ratio not in REEL_SIZES:
        raise StitchError("nothing to join")
    infos = [await probe(p) for p in paths]
    if not all(i["video"] and i["duration"] > 0 for i in infos):
        raise StitchError("unreadable clip")
    pieces = []   # (input index, start, end, trimmed)
    for n, info in enumerate(infos):
        t = trims[n] if trims and n < len(trims) else None
        segs = [(max(0.0, float(a)), min(info["duration"], float(b))) for a, b in t] if t else [(0.0, info["duration"])]
        segs = [(a, b) for a, b in segs if b - a >= 0.3]
        if not segs:
            raise StitchError("trim too short")
        pieces += [(n, a, b, bool(t)) for a, b in segs]
    durations = [b - a for _, a, b, _ in pieces]
    fade = CROSSFADE_SECONDS if crossfade and min(durations) > 2 * CROSSFADE_SECONDS else 0
    sound = all(i["audio"] for i in infos)
    width, height = REEL_SIZES[ratio]
    parts, args = [], []
    uses = {n: sum(1 for p in pieces if p[0] == n) for n in range(len(paths))}
    for n, path in enumerate(paths):
        args += ["-i", path]
        if uses[n] > 1:
            parts.append(f"[{n}:v]split={uses[n]}" + "".join(f"[sv{n}_{k}]" for k in range(uses[n])))
            if sound:
                parts.append(f"[{n}:a]asplit={uses[n]}" + "".join(f"[sa{n}_{k}]" for k in range(uses[n])))
    seen = {}
    for idx, (n, start, end, trimmed) in enumerate(pieces):
        k = seen[n] = seen.get(n, -1) + 1
        vin, ain = (f"[sv{n}_{k}]", f"[sa{n}_{k}]") if uses[n] > 1 else (f"[{n}:v]", f"[{n}:a]")
        cut = f"trim=start={start:.3f}:end={end:.3f},setpts=PTS-STARTPTS," if trimmed else ""
        parts.append(f"{vin}{cut}scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,"
                     f"setsar=1,fps={REEL_FPS},format=yuv420p[v{idx}]")
        if sound:
            acut = f"atrim=start={start:.3f}:end={end:.3f},asetpts=PTS-STARTPTS," if trimmed else ""
            parts.append(f"{ain}{acut}aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo[a{idx}]")
    count = len(pieces)
    if fade:
        video, audio, passed = "v0", "a0", 0.0
        for n in range(1, count):
            passed += durations[n - 1] - fade   # start of the n-th transition on the joined timeline
            parts.append(f"[{video}][v{n}]xfade=transition=fade:duration={fade}:offset={passed:.3f}[x{n}]")
            video = f"x{n}"
            if sound:
                parts.append(f"[{audio}][a{n}]acrossfade=d={fade}[y{n}]")
                audio = f"y{n}"
    else:
        video, audio = "vv", "aa"
        inputs = "".join(f"[v{n}]" + (f"[a{n}]" if sound else "") for n in range(count))
        parts.append(f"{inputs}concat=n={count}:v=1:a={1 if sound else 0}[vv]" + ("[aa]" if sound else ""))
    maps = ["-map", f"[{video}]"] + (["-map", f"[{audio}]"] if sound else ["-an"])
    await _ffmpeg("-y", *args, "-filter_complex", ";".join(parts), *maps, "-c:v", "libx264", "-pix_fmt", "yuv420p",
                  *(["-c:a", "aac"] if sound else []), "-movflags", "+faststart", "-f", "mp4", out_path,
                  timeout=REEL_FFMPEG_TIMEOUT * count)
    if not os.path.isfile(out_path) or os.path.getsize(out_path) <= 0:
        raise StitchError("empty output")
REEL_FPS = 30
REEL_TAIL = 0.4             # silence after the narration before the next scene
REEL_FONT = "DejaVu Sans"   # fonts-dejavu-core (Dockerfile): Cyrillic
# libass lays SRT out on a 288-unit-high canvas, so these sizes scale with the frame. 9:16 keeps clear of the Reels UI at the bottom.
REEL_STYLE = {"9:16": "FontSize=10,MarginV=48,MarginL=16,MarginR=16", "16:9": "FontSize=15,MarginV=18,MarginL=20,MarginR=20"}
REEL_LINE = {"9:16": 42, "16:9": 70}   # characters of one subtitle cue
REEL_MIN_SCENE = 1.5        # a scene is never cut shorter than this (or than its own clip)
REEL_ZOOM = 0.08            # the slow push-in / pull-out: up to 8 % over the scene
REEL_DUCK = "sidechaincompress=threshold=0.03:ratio=8:attack=20:release=300"


def scene_seconds(clip: float, voice: float) -> float:
    """Length of a scene in the montage: the narration plus a short tail (the clip is trimmed to it, no dragging); a longer
    narration holds the last frame; no narration keeps the whole clip. Never below REEL_MIN_SCENE (capped by the clip)."""
    if voice <= 0:
        return clip
    return max(voice + REEL_TAIL, min(clip, REEL_MIN_SCENE))


def zoom_filter(index: int, width: int, height: int, seconds: float) -> str:
    """A subtle zoom, alternating by scene: even scenes push in, odd scenes pull out (zoompan over the scaled frame, 30 fps)."""
    frames = max(int(seconds * REEL_FPS), 1)
    step = REEL_ZOOM / frames
    z = f"min(zoom+{step:.6f},{1 + REEL_ZOOM})" if index % 2 == 0 else f"if(eq(on,1),{1 + REEL_ZOOM},max(zoom-{step:.6f},1))"
    return f"zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={width}x{height}:fps={REEL_FPS}"


def _cues(text: str, limit: int) -> list[str]:
    """Narration split at word boundaries into cues of about `limit` characters; markup characters of ASS are removed."""
    markup = "<>{}" + chr(92)
    words = "".join(" " if c in markup else c for c in text).split()
    cues = []
    for word in words:
        if cues and len(cues[-1]) + 1 + len(word) <= limit:
            cues[-1] += " " + word
        else:
            cues.append(word)
    return cues


def _stamp(seconds: float) -> str:
    ms = int(round(seconds * 1000))
    return "%02d:%02d:%02d,%03d" % (ms // 3600000, ms // 60000 % 60, ms // 1000 % 60, ms % 1000)


def srt(text: str, seconds: float, limit: int = 42) -> str:
    """One scene's subtitles over the narration's `seconds`, shared between the cues by their length."""
    cues = _cues(text, limit)
    total = sum(len(c) for c in cues) or 1
    out, start = [], 0.0
    for number, cue in enumerate(cues, 1):
        end = start + seconds * len(cue) / total
        out.append(f"{number}\n{_stamp(start)} --> {_stamp(end)}\n{cue}\n")
        start = end
    return "\n".join(out)


async def render_reel(scenes: list[dict], music: str | None, out_path: str, ratio: str) -> float:
    """scenes: [{video, narration (path or None), text}] -> one MP4 at out_path; returns its length in seconds.

    Pass 1 (per scene, one at a time: bounded RAM): the clip is re-encoded to the common size / 30 fps, its own sound dropped, the
    narration becomes the only audio and its text is burned in; the clip is trimmed to the narration plus a short tail (a longer narration holds the last frame) and gets a slow
    alternating zoom.
    Pass 2: the uniform scenes are joined without another video encode and the music is mixed under them, ducked by the narration.
    Inputs are never modified, so a failed render can simply be repeated."""
    if not scenes:
        raise StitchError("nothing to render")
    width, height = REEL_SIZES[ratio]
    work = tempfile.mkdtemp(prefix="gs-reel-")   # ffmpeg runs inside it: relative names need no filter-graph escaping
    try:
        names, total = [], 0.0
        for i, scene in enumerate(scenes):
            video = os.path.abspath(scene["video"])
            narration = os.path.abspath(scene["narration"]) if scene.get("narration") else None
            clip = (await probe(video))["duration"]
            voice = (await probe(narration))["duration"] if narration else 0.0
            seconds = math.ceil(scene_seconds(clip, voice) * REEL_FPS) / REEL_FPS
            if seconds <= 0:
                raise StitchError("empty scene")
            # without narration (its step failed) the text is still shown, for the length of the clip
            await asyncio.to_thread(_write, os.path.join(work, f"s{i}.srt"),
                                    srt(scene.get("text") or "", voice or seconds, REEL_LINE[ratio]).encode("utf-8"))
            vf = (f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},setsar=1,fps={REEL_FPS},"
                  f"tpad=stop_mode=clone:stop_duration={seconds:.3f},trim=duration={seconds:.3f},setpts=PTS-STARTPTS,"
                  f"{zoom_filter(i, width, height, seconds)}")
            if scene.get("text"):
                vf += f",subtitles=s{i}.srt:force_style='FontName={REEL_FONT},Outline=1.2,Shadow=0,Alignment=2,{REEL_STYLE[ratio]}'"
            vf += ",format=yuv420p[v]"
            source = ["-i", narration] if narration else ["-f", "lavfi", "-t", f"{seconds:.3f}", "-i", "anullsrc=r=48000:cl=stereo"]
            graph = vf + f";[1:a]aresample=48000,aformat=channel_layouts=stereo,apad,atrim=duration={seconds:.3f}[a]"
            name = f"seg{i}.mkv"   # PCM audio: no AAC priming gaps at the joins
            await _ffmpeg("-y", "-i", video, *source, "-filter_complex", graph, "-map", "[v]", "-map", "[a]",
                          "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-r", str(REEL_FPS), "-c:a", "pcm_s16le",
                          name, timeout=REEL_FFMPEG_TIMEOUT, cwd=work)
            names.append(name)
            total += seconds
        await asyncio.to_thread(_write, os.path.join(work, "list.txt"), "".join(f"file '{n}'\n" for n in names).encode())
        args = ["-y", "-f", "concat", "-safe", "0", "-i", "list.txt"]
        if music:
            args += ["-stream_loop", "-1", "-i", os.path.abspath(music), "-filter_complex",
                     "[0:a]asplit=2[voice][key];[1:a]aresample=48000,aformat=channel_layouts=stereo,volume=0.35[music];"
                     f"[music][key]{REEL_DUCK}[ducked];[voice][ducked]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[a]",
                     "-map", "0:v", "-map", "[a]"]
        await _ffmpeg(*args, "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-t", f"{total:.3f}",
                      "-movflags", "+faststart", "-f", "mp4", os.path.abspath(out_path), timeout=REEL_FFMPEG_TIMEOUT, cwd=work)
        if not os.path.isfile(out_path) or os.path.getsize(out_path) <= 0:
            raise StitchError("empty output")
        return total
    finally:
        shutil.rmtree(work, ignore_errors=True)


async def restore_swap_audio(video, storage, refs):
    """Fill a missing soundtrack only. A local failure must never resubmit a paid swap."""
    import logging
    from pathlib import Path
    key = next((r.get("key") for r in refs if r.get("role") == "ref_video"), None)
    if not key or not isinstance(video, bytes) or not video:
        return video
    try:
        with tempfile.TemporaryDirectory(prefix="swap-") as root:
            result, source, out = (Path(root) / name for name in ("swap.mp4", "source.mp4", "out.mp4"))
            await asyncio.to_thread(result.write_bytes, video)
            info = await probe(str(result))
            if info["audio"] or not info["video"] or not 0 < info["duration"] <= 600:
                return video
            raw = await asyncio.to_thread(storage.read, key)
            if not raw:
                return video
            await asyncio.to_thread(source.write_bytes, raw)
            del raw
            original = await probe(str(source))
            if not original["audio"] or abs(original["duration"] - info["duration"]) > 0.5:
                return video
            limit = 200 * 1024 * 1024
            await _ffmpeg("-protocol_whitelist", "file", "-f", "mov", "-i", str(result),
                          "-protocol_whitelist", "file", "-f", "mov", "-i", str(source),
                          "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac",
                          "-af", "apad", "-t", str(info["duration"]), "-fs", str(limit),
                          "-map_metadata", "-1", "-map_chapters", "-1", "-movflags", "+faststart", str(out))
            check = await probe(str(out))
            if (check["video"] and check["audio"] and abs(check["duration"] - info["duration"]) < 0.15
                    and 0 < out.stat().st_size < limit):
                return await asyncio.to_thread(out.read_bytes)
    except (OSError, StitchError, ValueError):
        logging.getLogger(__name__).warning("Could not restore swap audio, keeping provider video")
    return video
