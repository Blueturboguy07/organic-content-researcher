# /// script
# requires-python = ">=3.10,<3.13"
# dependencies = ["demucs", "faster-whisper", "soundfile", "numpy", "pillow"]
# ///
"""Measure one reel for its diary: word times, how each word is said, sound onsets, cuts, music level.

Usage: uv run scripts/measure_reel.py < job.json      job = {"url": "https://..."} or {"file": "/path/clip.mp4"}
With "only": "sounds" just the length and the onsets are measured ("spoken": [[from, to], ...] says when somebody speaks).
Prints one JSON object. Nothing of the clip stays on this computer. Needs ffmpeg, and yt-dlp for a url.
This is the only part of the engine that needs packages. The engine starts it through DIARY_MEASURE_COMMAND.
"""
import base64
import io
import json
import os
import subprocess as sp
import sys
import tempfile

import numpy as np

HOP = 0.01             # seconds between two level values
MAX_SECONDS = 185
WORD_MAX = 1.5         # a longer word is a word and the silence after it
SHEET = (8, 4)         # frames in a row, rows
SHEET_FPS = 4
WHISPER = os.environ.get("DIARY_WHISPER", "large-v3-turbo")


def run(*cmd, binary=False, timeout=300):
    p = sp.run(cmd, capture_output=True, timeout=timeout)
    if p.returncode:
        raise RuntimeError(f"{cmd[0]}: {p.stderr.decode('utf8', 'replace').strip()[-200:]}")
    return p.stdout if binary else p.stdout.decode("utf8", "replace")


def get(job, tmp):
    if job.get("file"):
        return job["file"]
    url = str(job.get("url") or "")
    if not url.startswith(("https://", "http://")):
        raise ValueError("no url")
    run("yt-dlp", "--no-update", "-q", "--no-warnings", "--no-playlist", "--match-filter", f"duration<=?{MAX_SECONDS}",
        "-f", "b[height<=1280]/bv*[height<=1280]+ba/b/w", "-o", os.path.join(tmp, "clip.%(ext)s"), "--", url)
    got = [f for f in os.listdir(tmp) if f.startswith("clip.") and not f.endswith(".part")]
    if not got:
        raise RuntimeError("the clip could not be downloaded, or it is too long")
    return os.path.join(tmp, got[0])


def levels(x, sr):
    """Level in dB for each HOP, over a window of 30 ms."""
    p = (x ** 2).mean(axis=1) if x.ndim > 1 else x ** 2
    hop, win = int(sr * HOP), int(sr * 0.03)
    c = np.concatenate([[0.0], np.cumsum(p)])
    n = max(1, len(p) // hop)
    a = np.clip(np.arange(n) * hop + hop // 2 - win // 2, 0, len(p))
    b = np.clip(a + win, 0, len(p))
    return 10 * np.log10(np.maximum((c[b] - c[a]) / np.maximum(b - a, 1), 1e-10))


def pitch(x, sr):
    """The median pitch of a piece of voice in Hz, or None. Autocorrelation, 70 to 400 Hz."""
    n, out = int(sr * 0.04), []
    for i in range(0, len(x) - n, int(sr * 0.02)):
        f = x[i:i + n] - x[i:i + n].mean()
        if (f ** 2).mean() < 1e-6:
            continue
        ac = np.fft.irfft(np.abs(np.fft.rfft(f * np.hanning(n), 2 * n)) ** 2)[:n]
        lo, hi = int(sr / 400), int(sr / 70)
        k = lo + int(np.argmax(ac[lo:hi]))
        if ac[0] > 0 and ac[k] / ac[0] > 0.35:
            out.append(sr / k)
    return float(np.median(out)) if len(out) >= 2 else None


def separate(path, sr=44100):
    import soundfile as sf
    import torch
    from demucs.apply import apply_model
    from demucs.pretrained import get_model
    raw = run("ffmpeg", "-v", "error", "-i", path, "-vn", "-ac", "2", "-ar", str(sr), "-f", "f32le", "-", binary=True)
    mix = np.frombuffer(raw, np.float32).reshape(-1, 2)
    if len(mix) < sr // 2:
        raise RuntimeError("the clip has no sound")
    model = get_model("htdemucs")
    x = torch.from_numpy(mix.T.copy())
    mean, std = x.mean(), x.std() + 1e-8
    dev = "mps" if torch.backends.mps.is_available() else "cuda" if torch.cuda.is_available() else "cpu"
    with torch.no_grad():
        got = apply_model(model, ((x - mean) / std)[None], device=dev, split=True, overlap=0.1)[0] * std + mean
    voice = got[model.sources.index("vocals")].cpu().numpy().T
    return mix, voice, mix - voice, sr


def transcribe(voice, sr):
    """[[start, end, word], ...] from the voice alone, so music and effects do not move the times."""
    from faster_whisper import WhisperModel
    p = sp.run(["ffmpeg", "-v", "error", "-f", "f32le", "-ar", str(sr), "-ac", "2", "-i", "-", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
               input=voice.astype(np.float32).tobytes(), capture_output=True, timeout=120, check=True)
    mono = np.frombuffer(p.stdout, np.float32)
    model = WhisperModel(WHISPER, device="cpu", compute_type="int8", cpu_threads=6)
    parts, info = model.transcribe(mono, word_timestamps=True, beam_size=5, condition_on_previous_text=False, vad_filter=True,
                                   vad_parameters={"min_silence_duration_ms": 300})
    words = []
    for s in parts:
        for w in s.words or []:
            text = w.word.replace("\u2014", "-").replace("\u2013", "-")
            if words and text.strip() and not text[0].isspace():  # "5" and ".6" are one word
                words[-1][1], words[-1][2] = float(w.end), words[-1][2] + text.strip()
                continue
            for t in text.split():
                words.append([float(w.start), float(w.end), t])
    return words, info.language


def tidy(words, vdb, floor, length):
    """Word times in order, and each start moved to where the voice really begins when a silence comes before it."""
    out, last = [], 0.0
    for a, b, t in words:
        a = max(a, last)
        if a >= length - 0.02:
            a = max(last, length - 0.04)
        i, lo = int(a / HOP), int(max(last, a - 0.12) / HOP)
        if a - last > 0.12 or not out:
            hi = min(int((a + 0.35) / HOP), int(max(a + 0.02, b - 0.04) / HOP), len(vdb) - 1)
            quiet = [k for k in range(lo, hi) if vdb[k] < floor]
            if quiet and quiet[-1] + 1 <= hi:
                run_start = quiet[-1] + 1 if quiet[-1] < i + 12 else i
                a = max(last, run_start * HOP)
        b = min(max(b, a + 0.02), a + WORD_MAX, length)
        out.append([round(a, 3), round(b, 3), t])
        last = a + 0.01
    for k in range(len(out) - 1):
        out[k][1] = round(max(out[k][0] + 0.01, min(out[k][1], out[k + 1][0])), 3)
    return out


BANDS = {"low": (0, 400, 24), "mid": (400, 2500, 28), "high": (2500, 16000, 36)}  # Hz from, to, how far under the voice still counts


def loudest(x, i):
    """Where a sound that starts at i is loudest. It is followed for 1.5 s, or until it has fallen 10 dB."""
    top = i
    for k in range(i, min(len(x), i + int(1.5 / HOP))):
        if x[k] > x[top]:
            top = k
        elif x[k] < x[top] - 10:
            break
    return top


def onsets(other, voice, sr, voice_db):
    """[[time, peak against the voice in dB, bands, time of the loudest point], ...] of the sound without the voice.

    Each band is looked at alone: music sits low, so a whoosh or a click shows in the high band long before it moves the
    whole level. What is only the voice leaking through is left out."""
    found, freq = [], np.fft.rfftfreq(len(other), 1 / sr)
    o, v = np.fft.rfft(other.mean(axis=1)), np.fft.rfft(voice.mean(axis=1))
    full = levels(other, sr)
    for name, (lo, hi, under) in BANDS.items():
        keep = (freq >= lo) & (freq < hi)
        x, leak = (levels(np.fft.irfft(np.where(keep, f, 0), len(other)), sr) for f in (o, v))
        last = -1.0
        for i in range(0, len(x) - 5):
            base = np.median(x[max(0, i - 60):max(1, i - 1)]) if i >= 5 else voice_db - 60
            peak = i + int(np.argmax(x[i:i + 20]))
            if x[i] - base > 8 and (i < 5 or x[i] - x[i - 3] > 4) and x[peak] > voice_db - under and x[peak] > leak[peak] - 10 and i * HOP - last > 0.15:
                found.append((round(i * HOP, 2), name, i, loudest(x, i)))
                last = i * HOP
    out = []
    for t, name, i, top in sorted(found):
        if out and t - out[-1][0] <= 0.08:
            out[-1][2] += "+" + name if name not in out[-1][2] else ""
            if name == "high" or name == "mid" and "high" not in out[-1][2]:
                out[-1][3] = max(out[-1][0], round(top * HOP, 2))  # music sits low, so the higher band tells more about an effect
            continue
        out.append([t, round(float(full[i:i + 30].max() - voice_db), 1), name, round(top * HOP, 2)])
    return out


def picture(path, fps=30):
    """(hard cuts, [[time, share of the picture that changed], ...] for every clear change)."""
    raw = run("ffmpeg", "-v", "error", "-i", path, "-vf", f"fps={fps},scale=45:80", "-pix_fmt", "rgb24", "-f", "rawvideo", "-", binary=True)
    fr = np.frombuffer(raw, np.uint8).reshape(-1, 80, 45, 3).astype(np.float32)
    d, out, last = np.abs(np.diff(fr, axis=0)).mean(axis=(1, 2, 3)), [], -1.0
    for i, v in enumerate(d):
        base, t = np.median(d[max(0, i - 15):i + 15]), (i + 1) / fps
        if v > 22 and v > 3 * base + 8 and t - last > 0.25:
            out.append(round(t, 2))
            last = t
    blocks = fr[:, :80, :45].reshape(-1, 16, 5, 9, 5, 3).mean(axis=(2, 4))
    share = (np.abs(np.diff(blocks, axis=0)).mean(axis=3) > 25).mean(axis=(1, 2)) if len(fr) > 1 else np.zeros(0)
    changes = [[round((i + 1) / fps, 2), round(float(v), 2)] for i, v in enumerate(share)
               if v >= 0.04 and v >= share[max(0, i - 3):i + 4].max() and v > 2 * np.median(share[max(0, i - 15):i + 16])]
    return out, changes


def sheets(path):
    from PIL import Image, ImageDraw, ImageFont
    w, h, (cols, rows) = 216, 384, SHEET
    raw = run("ffmpeg", "-v", "error", "-i", path, "-vf", f"fps={SHEET_FPS},scale={w}:{h}", "-pix_fmt", "rgb24", "-f", "rawvideo", "-", binary=True)
    fr, out = np.frombuffer(raw, np.uint8).reshape(-1, h, w, 3), []
    font = ImageFont.load_default(24)
    for s in range(0, len(fr), cols * rows):
        page = Image.new("RGB", (cols * (w + 4), rows * (h + 4)), (255, 0, 255))
        for k, f in enumerate(fr[s:s + cols * rows]):
            im = Image.fromarray(f)
            dr, label = ImageDraw.Draw(im), f"{(s + k) / SHEET_FPS:.2f}"
            dr.rectangle([0, 0, len(label) * 14 + 6, 30], fill=(0, 0, 0))
            dr.text((3, 0), label, font=font, fill=(0, 255, 255))
            page.paste(im, ((k % cols) * (w + 4), (k // cols) * (h + 4)))
        buf = io.BytesIO()
        page.save(buf, "JPEG", quality=78)
        out.append(buf.getvalue())
    return out


def measure(job):
    import soundfile as sf
    with tempfile.TemporaryDirectory(prefix="diary_") as tmp:
        path = get(job, tmp)
        length = float(run("ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path).strip())
        if length > MAX_SECONDS:
            raise RuntimeError("the clip is too long")
        mix, voice, other, sr = separate(path)
        vdb, odb = levels(voice, sr), levels(other, sr)
        if job.get("only") == "sounds":
            t = np.arange(len(vdb)) * HOP
            said = np.zeros(len(vdb), bool)
            for a, b in job.get("spoken") or []:
                said |= (t >= a) & (t < b) & (vdb > np.percentile(vdb, 95) - 26)
            level = float(10 * np.log10(np.mean(10 ** (vdb[said] / 10)))) if said.any() else float(np.percentile(vdb, 95))
            return {"length_s": round(length, 2), "onsets": onsets(other, voice, sr, level), "tools": "demucs htdemucs, ffmpeg"}
        floor = max(float(np.percentile(vdb, 95)) - 26, -55)
        words, language = transcribe(voice, sr)
        words = tidy(words, vdb, floor, length)
        t = np.arange(len(vdb)) * HOP
        spoken = np.zeros(len(vdb), bool)
        for a, b, _ in words:
            spoken |= (t >= a) & (t < b)
        voice_db = float(10 * np.log10(np.mean(10 ** (vdb[spoken] / 10)))) if spoken.any() else float(np.percentile(vdb, 95))
        mono, said, end = voice.mean(axis=1), [], 0.0
        for a, b, w in words:
            i, j = int(a / HOP), max(int(b / HOP), int(a / HOP) + 1)
            hz = pitch(mono[int(a * sr):int(b * sr)], sr)
            said.append({"from_s": a, "to_s": b, "word": w, "db": round(float(vdb[i:j].max() - voice_db), 1) if i < len(vdb) else None,
                         "hz": round(hz) if hz else None, "pause_s": round(max(0.0, a - end), 2)})
            end = b
        second = int(round(1 / HOP))
        music = [round(float(np.median(odb[k:k + second]) - voice_db), 1) for k in range(0, len(odb), second)]
        clip, bare = os.path.join(tmp, "small.mp4"), os.path.join(tmp, "novoice.mp4")
        run("ffmpeg", "-v", "error", "-y", "-i", path, "-vf", "fps=12,scale=270:480", "-c:v", "libx264", "-crf", "30", "-preset", "veryfast",
            "-c:a", "aac", "-ac", "1", "-b:a", "96k", clip)
        wav = os.path.join(tmp, "other.wav")
        sf.write(wav, np.clip(other * 2, -1, 1), sr)
        run("ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=black:s=64x64:r=1", "-i", wav, "-shortest", "-c:v", "libx264",
            "-c:a", "aac", "-b:a", "128k", bare)

        hard, changes = picture(path)

        def data(kind, body):
            return f"data:{kind};base64," + base64.b64encode(body).decode()

        return {"length_s": round(length, 2), "language": language, "words": said, "onsets": onsets(other, voice, sr, voice_db), "cuts": hard, "changes": changes,
                "music_db": music, "tools": f"demucs htdemucs, faster-whisper {WHISPER}, ffmpeg",
                "clip": data("video/mp4", open(clip, "rb").read()), "novoice": data("video/mp4", open(bare, "rb").read()),
                "sheets": [data("image/jpeg", s) for s in sheets(path)]}


if __name__ == "__main__":
    real, sys.stdout = sys.stdout, sys.stderr  # packages talk; only the answer goes out
    try:
        answer = measure(json.load(sys.stdin))
    except Exception as ex:
        answer = {"error": f"{type(ex).__name__}: {ex}"[:200]}
    real.write(json.dumps(answer) + "\n")
    sys.exit(1 if "error" in answer else 0)
