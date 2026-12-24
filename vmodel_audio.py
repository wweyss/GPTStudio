"""Restore original audio to a face-swapped video without re-encoding video."""
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

MAX_BYTES = 100 * 1024 * 1024


async def restore_audio(video: bytes, original: bytes) -> bytes:
    if not video or not original or max(len(video), len(original)) > MAX_BYTES:
        raise ValueError("Invalid video size")
    with TemporaryDirectory(prefix="vmodel-audio-") as directory:
        root = Path(directory)
        swapped = root / "swapped.mp4"
        source = root / "source.mp4"
        output = root / "result.mp4"
        swapped.write_bytes(video)
        source.write_bytes(original)
        process = await asyncio.create_subprocess_exec(
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
            "-protocol_whitelist", "file,pipe", "-i", str(swapped),
            "-protocol_whitelist", "file,pipe", "-i", str(source),
            "-map", "0:v:0", "-map", "1:a:0?", "-c:v", "copy",
            "-c:a", "aac", "-af", "apad", "-shortest",
            "-map_metadata", "-1", "-map_chapters", "-1",
            "-movflags", "+faststart", "-fs", str(MAX_BYTES),
            str(output),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            await asyncio.wait_for(process.wait(), timeout=120)
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        if process.returncode != 0 or not output.is_file():
            raise RuntimeError("Audio restoration failed")
        if not 0 < output.stat().st_size < MAX_BYTES:
            raise RuntimeError("Invalid restored video size")
        return output.read_bytes()
