"""Audiobooks with the voices already on your computer (no internet, no extra installs).

Windows: System.Speech (SAPI) via PowerShell · macOS: `say` · Linux: espeak-ng / espeak.
MP3 encoding uses the optional `lameenc` package or ffmpeg if available; otherwise WAV/M4A is kept.
"""

from __future__ import annotations

import asyncio
import platform
import re
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path

from .exports import apply_replacements
from .jobs import JobContext
from .library import safe_filename

PS_SCRIPT = r"""param([string]$In, [string]$Out, [string]$Voice = "", [int]$Rate = 0, [switch]$List)
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
if ($List) { $s.GetInstalledVoices() | Where-Object { $_.Enabled } | ForEach-Object { $_.VoiceInfo.Name }; exit 0 }
if ($Voice) { $s.SelectVoice($Voice) }
$s.Rate = [Math]::Max(-10, [Math]::Min(10, $Rate))
$s.SetOutputToWaveFile($Out)
$s.Speak([System.IO.File]::ReadAllText($In, [System.Text.Encoding]::UTF8))
$s.Dispose()
"""
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def backend() -> str | None:
    system = platform.system()
    if system == "Windows":
        return "sapi"
    if system == "Darwin" and shutil.which("say"):
        return "say"
    for exe in ("espeak-ng", "espeak"):
        if shutil.which(exe):
            return exe
    return None


def _ps_file() -> Path:
    path = Path(tempfile.gettempdir()) / "gleaner_tts.ps1"
    if not path.exists() or path.read_text(encoding="utf-8") != PS_SCRIPT:
        path.write_text(PS_SCRIPT, encoding="utf-8")
    return path


def list_voices() -> list[str]:
    kind = backend()
    try:
        if kind == "sapi":
            out = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(_ps_file()), "-List"],
                                 capture_output=True, text=True, timeout=30, creationflags=_NO_WINDOW)
            return [v.strip() for v in out.stdout.splitlines() if v.strip()]
        if kind == "say":
            out = subprocess.run(["say", "-v", "?"], capture_output=True, text=True, timeout=30)
            return [re.split(r"\s{2,}", line.strip())[0] for line in out.stdout.splitlines() if line.strip()]
        if kind:
            out = subprocess.run([kind, "--voices"], capture_output=True, text=True, timeout=30)
            return [line.split()[3] for line in out.stdout.splitlines()[1:] if len(line.split()) > 3]
    except (OSError, subprocess.SubprocessError):
        pass
    return []


def synthesize(text: str, out_stem: Path, voice: str = "", rate: int = 0) -> Path:
    """Render ``text`` to an audio file next to ``out_stem`` and return its path."""
    kind = backend()
    if kind is None:
        raise RuntimeError("No speech engine found. On Linux install espeak-ng (sudo apt install espeak-ng).")
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as handle:
        handle.write(text)
        text_file = handle.name
    try:
        if kind == "sapi":
            out = out_stem.with_suffix(".wav")
            cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(_ps_file()),
                   "-In", text_file, "-Out", str(out), "-Rate", str(rate)]
            if voice:
                cmd += ["-Voice", voice]
            subprocess.run(cmd, check=True, capture_output=True, timeout=3600, creationflags=_NO_WINDOW)
            return out
        if kind == "say":
            aiff = out_stem.with_suffix(".aiff")
            cmd = ["say", "-r", str(175 + rate * 10), "-o", str(aiff), "-f", text_file] + (["-v", voice] if voice else [])
            subprocess.run(cmd, check=True, capture_output=True, timeout=3600)
            m4a = out_stem.with_suffix(".m4a")
            if shutil.which("afconvert"):
                subprocess.run(["afconvert", "-f", "m4af", "-d", "aac", str(aiff), str(m4a)], check=True, capture_output=True)
                aiff.unlink(missing_ok=True)
                return m4a
            return aiff
        out = out_stem.with_suffix(".wav")
        cmd = [kind, "-s", str(165 + rate * 10), "-w", str(out), "-f", text_file] + (["-v", voice] if voice else [])
        subprocess.run(cmd, check=True, capture_output=True, timeout=3600)
        return out
    finally:
        Path(text_file).unlink(missing_ok=True)


def to_mp3(source: Path) -> Path:
    """Convert WAV to MP3 with lameenc or ffmpeg when available; otherwise return the original file."""
    target = source.with_suffix(".mp3")
    if source.suffix == ".wav":
        try:
            import lameenc  # type: ignore[import-not-found]

            with wave.open(str(source), "rb") as wav:
                if wav.getsampwidth() == 2:
                    encoder = lameenc.Encoder()
                    encoder.set_bit_rate(64)
                    encoder.set_in_sample_rate(wav.getframerate())
                    encoder.set_channels(wav.getnchannels())
                    encoder.set_quality(2)
                    data = encoder.encode(wav.readframes(wav.getnframes())) + encoder.flush()
                    target.write_bytes(bytes(data))
                    source.unlink(missing_ok=True)
                    return target
        except ImportError:
            pass
    if shutil.which("ffmpeg") and source.suffix in (".wav", ".aiff"):
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(source), "-codec:a", "libmp3lame", "-b:a", "64k",
                        str(target)], check=True, capture_output=True, creationflags=_NO_WINDOW)
        source.unlink(missing_ok=True)
        return target
    return source


def chapter_script(heading: str, paragraphs: list[str]) -> str:
    lines = [heading + "."]
    for p in paragraphs:
        p = re.sub(r"^(#+|•)\s*", "", p).strip()
        if p:
            lines.append(p)
    return "\n\n".join(lines)


async def run_audiobook(ctx: JobContext) -> None:
    from .exports import chapter_heading

    params = ctx.job.params
    library = ctx.library
    item = library.get(params["item_id"])
    ctx.job.item_id, ctx.job.title = item.id, f"Audiobook: {item.title}"
    if backend() is None:
        raise RuntimeError("No speech engine found on this computer. On Linux, install espeak-ng.")
    voice = params.get("voice") or ctx.settings.get("tts_voice", "")
    rate = int(params.get("rate", ctx.settings.get("tts_rate", 0)) or 0)
    start, end = int(params.get("start") or 1), int(params.get("end") or 10**9)
    numbers = [n for n in library.chapter_numbers(item.id) if start <= n <= end]
    audio_dir = library.item_dir(item.id) / "audio"
    audio_dir.mkdir(exist_ok=True)
    tracks = {t["n"]: t for t in item.data.get("audio", [])}
    ctx.ui.set_units([str(n) for n in numbers], {str(n): "skip" for n in numbers if n in tracks and (audio_dir / tracks[n]["file"]).exists()})
    ctx.job.done = sum(1 for s in ctx.job.unit_state.values() if s == "skip")
    for n in numbers:
        if ctx.job.unit_state.get(str(n)) == "skip":
            continue
        chapter = apply_replacements(item, library.read_chapter(item.id, n) or {})
        heading = chapter_heading(item, chapter)
        ctx.ui.unit(str(n), "active")
        ctx.ui.set_status(f"Reading aloud: {heading[:60]}")
        stem = audio_dir / safe_filename(f"{n:04d} {heading[:70]}")
        try:
            raw = await asyncio.to_thread(synthesize, chapter_script(heading, chapter.get("paragraphs", [])), stem, voice, rate)
            final = await asyncio.to_thread(to_mp3, raw)
        except (subprocess.SubprocessError, OSError, RuntimeError) as exc:
            ctx.ui.unit(str(n), "fail")
            ctx.ui.log(f"✗ {heading}: {str(exc).splitlines()[0][:160]}", "error")
            continue
        tracks[n] = {"n": n, "title": heading, "file": final.name}
        item.data["audio"] = [tracks[k] for k in sorted(tracks)]
        library.save(item)
        ctx.ui.unit(str(n), "ok")
        ctx.ui.log(f"✓ {final.name}")
    playlist = audio_dir / "playlist.m3u"
    playlist.write_text("#EXTM3U\n" + "".join(f"#EXTINF:-1,{t['title']}\n{t['file']}\n" for t in item.data.get("audio", [])),
                        encoding="utf-8")
    ctx.job.result = f"{len(item.data.get('audio', []))} audio chapters ready"
