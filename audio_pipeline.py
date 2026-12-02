#!/usr/bin/env python3
"""Audio pipeline for GigaAM transcription via the running gigaam-dictate daemon.

Protocol (same as ~/.local/bin/gigaam-toggle):
    connect to $XDG_RUNTIME_DIR/gigaam-dictate.sock (AF_UNIX, SOCK_STREAM)
    send JSON {"wav": <path>}
    read until EOF -> JSON response {"ok": bool, "text"?: str, "error"?: str}

Stages: extract audio (mp4/etc) -> mp3 192k, convert to mono 16kHz WAV,
split into overlapping fragments if longer than max_chunk seconds, send each
to the socket, stitch text, write .txt and .md outputs.
"""
import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

XDG_RUNTIME_DIR = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
SOCKET = os.path.join(XDG_RUNTIME_DIR, "gigaam-dictate.sock")
DEFAULT_MAX_CHUNK = 25.0   # seconds; daemon single-shot fails above ~30s
OVERLAP = 2.0              # seconds of overlap between fragments
SAMPLE_RATE = 16000


class PipelineError(Exception):
    pass


def _require_tool(name):
    path = shutil.which(name)
    if not path:
        raise PipelineError(f"required tool '{name}' not found in PATH")
    return path


def check_tools():
    ffmpeg = _require_tool("ffmpeg")
    ffprobe = _require_tool("ffprobe")
    if not os.path.exists(SOCKET):
        raise PipelineError(f"socket not found: {SOCKET} (is gigaam-dictate.service running?)")
    return ffmpeg, ffprobe


def has_audio_stream(ffprobe, path):
    out = subprocess.run(
        [ffprobe, "-v", "error", "-select_streams", "a",
         "-show_entries", "stream=index", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=False,
    )
    return bool(out.stdout.strip())


def probe_duration(ffprobe, path):
    out = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        capture_output=True, text=True, check=False,
    )
    try:
        return float(out.stdout.strip())
    except ValueError:
        raise PipelineError(f"could not read duration of {path}: {out.stderr.strip() or out.stdout.strip()}")


def run_ffmpeg(ffmpeg, args, desc):
    proc = subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error"] + args,
        capture_output=True, text=True, check=False,
    )
    if proc.returncode != 0:
        tail = "\n".join(proc.stderr.strip().splitlines()[-5:]) or "(no error output)"
        raise PipelineError(f"ffmpeg failed ({desc}): {tail}")


def extract_audio(ffmpeg, ffprobe, src, out_dir, progress=None):
    """Extract audio track to .mp3 192 kbps in out_dir. Returns mp3 path."""
    if progress:
        progress("extracting", 0.05)
    src = Path(src)
    if not has_audio_stream(ffprobe, src):
        raise PipelineError("В выбранном видеофайле отсутствует аудиодорожка")
    mp3 = Path(out_dir) / (src.stem + ".mp3")
    run_ffmpeg(ffmpeg, [
        "-y", "-i", str(src),
        "-map", "0:a:0", "-vn", "-codec:a", "libmp3lame", "-b:a", "192k",
        str(mp3),
    ], "extract audio")
    if not mp3.exists() or mp3.stat().st_size == 0:
        raise PipelineError(f"audio extraction produced no output: {mp3}")
    if progress:
        progress("extracting", 0.2)
    return mp3


def convert_to_wav(ffmpeg, src, out_dir, progress=None):
    """Convert to mono 16kHz PCM WAV for the model. Returns wav path."""
    if progress:
        progress("converting", 0.25)
    src = Path(src)
    wav = Path(out_dir) / (src.stem + ".16k.wav")
    run_ffmpeg(ffmpeg, [
        "-y", "-i", str(src),
        "-map", "0:a:0", "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE),
        "-c:a", "pcm_s16le",
        str(wav),
    ], "convert to 16kHz mono WAV")
    if not wav.exists() or wav.stat().st_size == 0:
        raise PipelineError(f"conversion produced no output: {wav}")
    if progress:
        progress("converting", 0.35)
    return wav


def split_fragments(ffmpeg, ffprobe, wav, max_chunk, overlap, tmpdir, progress=None):
    """Split wav into overlapping fragments if longer than max_chunk.
    Returns list of fragment paths (single-element list if short enough)."""
    duration = probe_duration(ffprobe, wav)
    if duration <= max_chunk:
        return [Path(wav)], duration
    fragments = []
    start = 0.0
    idx = 0
    while start < duration:
        frag = Path(tmpdir) / f"frag-{idx:04d}.wav"
        run_ffmpeg(ffmpeg, [
            "-y", "-ss", f"{start:.3f}", "-t", f"{max_chunk:.3f}",
            "-i", str(wav),
            "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le",
            str(frag),
        ], f"split fragment {idx}")
        if not frag.exists() or frag.stat().st_size == 0:
            raise PipelineError(f"fragment extraction failed: {frag}")
        fragments.append(frag)
        start += max_chunk - overlap
        idx += 1
        if progress:
            progress("splitting", min(0.35 + 0.05 * (idx / max(1, len(fragments))), 0.4))
    return fragments, duration


def transcribe_wav(wav_path, timeout=600):
    """Send one WAV to the daemon socket and return its text."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(SOCKET)
        s.sendall(json.dumps({"wav": str(wav_path)}).encode())
        data = b""
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            data += chunk
    except (socket.error, OSError) as e:
        raise PipelineError(f"socket communication failed: {e}")
    finally:
        try:
            s.close()
        except OSError:
            pass
    if not data:
        raise PipelineError("empty response from daemon")
    resp = json.loads(data.decode("utf-8", "replace"))
    if not resp.get("ok"):
        raise PipelineError(f"daemon error: {resp.get('error', 'unknown')}")
    return resp.get("text", "").strip()


def _word_overlap(prev_text, next_text):
    """Longest word-suffix of prev_text that equals a prefix of next_text."""
    pw = prev_text.split()
    nw = next_text.split()
    max_len = min(len(pw), len(nw), 40)
    for n in range(max_len, 0, -1):
        if pw[-n:] == nw[:n]:
            return n
    return 0


def stitch_texts(fragments_text):
    """Join fragment texts, removing overlapping words at boundaries."""
    if not fragments_text:
        return ""
    out = fragments_text[0]
    for t in fragments_text[1:]:
        n = _word_overlap(out, t)
        if n > 0:
            t = " ".join(t.split()[n:])
        out = (out + " " + t).strip() if t else out
    return out


def write_outputs(src, text, duration, fragment_count, out_dir, progress=None,
                  write_txt=True, write_md=True):
    src = Path(src)
    txt = Path(out_dir) / (src.stem + ".txt") if write_txt else None
    md = Path(out_dir) / (src.stem + ".md") if write_md else None
    if progress:
        progress("writing", 0.9)
    if txt:
        txt.write_text(text + "\n", encoding="utf-8")
    meta = [
        f"# {src.name}",
        "",
        f"- Source: `{src}`",
        f"- Duration: {duration:.1f} s",
        f"- Fragments: {fragment_count}",
        f"- Created: {time.strftime('%Y-%m-%d %H:%M:%S')}",
        "",
        "---",
        "",
        text,
        "",
    ]
    if md:
        md.write_text("\n".join(meta), encoding="utf-8")
    if progress:
        progress("writing", 1.0)
    return txt, md


def process(src, out_dir=None, max_chunk=DEFAULT_MAX_CHUNK, overlap=OVERLAP, progress=None,
            write_txt=True, write_md=True, keep_mp3=True):
    """Full pipeline. Returns dict with paths and metadata."""
    ffmpeg, ffprobe = check_tools()
    src = Path(src)
    if not src.is_file():
        raise PipelineError(f"input file not found: {src}")
    out_dir = Path(out_dir) if out_dir else src.parent / (src.stem + "_transcript")
    out_dir.mkdir(parents=True, exist_ok=True)

    mp3 = extract_audio(ffmpeg, ffprobe, src, out_dir, progress)
    wav = convert_to_wav(ffmpeg, mp3, out_dir, progress)

    with tempfile.TemporaryDirectory(prefix="gigaam-frag-") as tmp:
        fragments, duration = split_fragments(ffmpeg, ffprobe, wav, max_chunk, overlap, tmp, progress)
        n = len(fragments)
        texts = []
        for i, frag in enumerate(fragments):
            if progress:
                progress("transcribing", 0.4 + 0.5 * (i / max(1, n)))
            texts.append(transcribe_wav(frag))
        text = stitch_texts(texts)

    if not keep_mp3 and mp3.exists():
        try:
            mp3.unlink()
        except OSError:
            pass
    if progress:
        progress("writing", 0.9)
    txt, md = write_outputs(src, text, duration, n, out_dir, progress, write_txt, write_md)
    return {
        "source": str(src),
        "mp3": str(mp3) if keep_mp3 else None,
        "wav": str(wav),
        "txt": str(txt),
        "md": str(md),
        "duration": duration,
        "fragments": n,
        "text": text,
    }


def _progress_printer(stage, frac):
    print(f"[{frac*100:5.1f}%] {stage}", file=sys.stderr, flush=True)


def main():
    ap = argparse.ArgumentParser(description="Transcribe media via gigaam-dictate daemon")
    ap.add_argument("input", help="audio/video file (mp4, mp3, ...)")
    ap.add_argument("-o", "--out-dir", help="output directory (default: <stem>_transcript next to input)")
    ap.add_argument("--max-chunk", type=float, default=DEFAULT_MAX_CHUNK,
                    help=f"max seconds per socket request (default {DEFAULT_MAX_CHUNK})")
    ap.add_argument("--overlap", type=float, default=OVERLAP, help=f"fragment overlap in seconds (default {OVERLAP})")
    args = ap.parse_args()
    try:
        result = process(args.input, args.out_dir, args.max_chunk, args.overlap, _progress_printer)
    except PipelineError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)
    print(json.dumps({k: v for k, v in result.items() if k != "text"}, ensure_ascii=False, indent=2))
    print(f"\n--- text ({len(result['text'])} chars) ---\n{result['text']}")


if __name__ == "__main__":
    main()
