#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Verified CC0-1.0 sample fetcher, processor and waveform builder for the Oscairn Factory Library.

Downloads pinned upstream CC0-1.0 multi-samples listed in tools/sample-sources.json (verified by SHA-256) into
build/cache/samples/, decodes and resamples them to 48 kHz 16-bit PCM via ffmpeg, trims silence, constructs
phase-aligned equal-power crossfade loops for sustained instruments, normalizes peaks without clipping, and exposes
INSTRUMENTS for tools/build.py.

CLI usage:
  python3 tools/sample_catalog.py --pin-hashes     # fetch all manifest files and fill SHA-256 pins
  python3 tools/sample_catalog.py --pack-test      # pack & verify all instruments into build/sample-test/
"""
import argparse
import array
import hashlib
import json
import math
import random
import shutil
import struct
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = ROOT / "tools/sample-sources.json"
CACHE_DIR = ROOT / "build/cache/samples"
TOOLS_DIR = ROOT / "build/cache/bin"

RATE = 48000
TAU = 2 * math.pi


def load_manifest():
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def source_url(source_cfg: dict, rel_path: str) -> str:
    quoted = urllib.parse.quote(rel_path)
    return f"https://raw.githubusercontent.com/{source_cfg['repo']}/{source_cfg['commit']}/{quoted}"


ALLOWED_LICENSES = ("CC0-1.0", "Unlicense")


def fetch_source_file(manifest: dict, source_key: str, rel_path: str, expected_sha256: str = "", allow_unpinned: bool = False) -> tuple[Path, str]:
    """Fetches a pinned public-domain (CC0-1.0 / Unlicense) sample into build/cache/samples/, verifying its SHA-256."""
    src = manifest["sources"][source_key]
    if src.get("license") not in ALLOWED_LICENSES:
        raise SystemExit(f"refusing non-public-domain source {source_key}: {src.get('license')}")
    safe_name = rel_path.replace("/", "__")
    dest = CACHE_DIR / source_key / safe_name
    if dest.is_file():
        digest = sha256_bytes(dest.read_bytes())
        if expected_sha256 and digest != expected_sha256:
            dest.unlink()
        else:
            return dest, digest
    url = source_url(src, rel_path)
    req = urllib.request.Request(url, headers={"User-Agent": "oscairn-factory-library"})
    data = None
    for attempt in range(7):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = resp.read()
            break
        except urllib.error.HTTPError as exc:
            if exc.code not in (429, 500, 502, 503, 504) or attempt == 6:
                raise
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
            delay = min(60.0, float(retry_after)) if retry_after and retry_after.isdigit() else min(60.0, 2.0 * (2 ** attempt))
            time.sleep(delay)
        except urllib.error.URLError:
            if attempt == 6:
                raise
            time.sleep(min(30.0, 2.0 * (2 ** attempt)))
    digest = sha256_bytes(data)
    if expected_sha256:
        if digest != expected_sha256:
            raise SystemExit(f"{url}: SHA-256 {digest}, expected {expected_sha256}")
    elif not allow_unpinned:
        raise SystemExit(f"{source_key}/{rel_path}: missing SHA-256 pin (run with --pin-hashes first)")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return dest, digest


# ---- Audio decoding & DSP (16-bit 48 kHz) ----

def probe_audio_info(path: Path) -> tuple[int, int]:
    """Probes (sample_rate, channels) from WAV header or FLAC STREAMINFO."""
    head = path.read_bytes()[:64]
    if head[:4] == b"fLaC":
        v = int.from_bytes(head[18:26], "big")
        sr = (v >> 44) & 0xFFFFF
        ch = ((v >> 41) & 0x7) + 1
        return sr, 1 if ch == 1 else 2
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        with wave.open(str(path), "rb") as w:
            return w.getframerate(), 1 if w.getnchannels() == 1 else 2
    return RATE, 2


def decode_pcm16(path: Path) -> tuple[list[float], list[float] | None]:
    """Decodes any WAV or FLAC file to 48 kHz float channels in [-1, 1] using ffmpeg."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        for cand in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg"):
            if Path(cand).is_file():
                ffmpeg = cand
                break
    if not ffmpeg:
        raise SystemExit("ffmpeg is required to decode and resample upstream CC0 samples")
    _, channels = probe_audio_info(path)
    proc = subprocess.run(
        [ffmpeg, "-v", "error", "-i", str(path), "-ar", str(RATE), "-ac", str(channels), "-f", "s16le", "-"],
        capture_output=True,
        check=True,
    )
    samples = array.array("h")
    samples.frombytes(proc.stdout)
    inv = 1.0 / 32768.0
    if channels == 1:
        return [s * inv for s in samples], None
    return [samples[i] * inv for i in range(0, len(samples), 2)], [samples[i + 1] * inv for i in range(0, len(samples), 2)]


def trim_leading_silence(left: list[float], right: list[float] | None, threshold: float = 0.002, preroll_ms: float = 2.0):
    n = len(left)
    start = 0
    if right is None:
        while start < n and abs(left[start]) < threshold:
            start += 1
    else:
        while start < n and max(abs(left[start]), abs(right[start])) < threshold:
            start += 1
    start = max(0, start - int(preroll_ms * RATE / 1000))
    return left[start:], (right[start:] if right is not None else None)


def trim_trailing_silence(left: list[float], right: list[float] | None, threshold: float = 0.0008, max_sec: float | None = None, fade_ms: float = 35.0):
    n = len(left)
    cap = min(n, int(max_sec * RATE)) if max_sec else n
    end = cap
    min_keep = min(cap, int(0.08 * RATE))
    if right is None:
        while end > min_keep and abs(left[end - 1]) < threshold:
            end -= 1
    else:
        while end > min_keep and max(abs(left[end - 1]), abs(right[end - 1])) < threshold:
            end -= 1
    # Keep a tiny 10ms tail past threshold
    end = min(cap, end + int(0.01 * RATE))
    out_l = left[:end]
    out_r = right[:end] if right is not None else None
    fade = min(len(out_l) // 4, int(fade_ms * RATE / 1000))
    if fade > 1:
        for i in range(fade):
            g = i / fade
            out_l[-1 - i] *= g
            if out_r is not None:
                out_r[-1 - i] *= g
    # Gentle 0.5 ms de-click attack
    att = min(len(out_l) // 8, int(0.0005 * RATE))
    for i in range(att):
        g = i / att
        out_l[i] *= g
        if out_r is not None:
            out_r[i] *= g
    return out_l, out_r


def normalize(left: list[float], right: list[float] | None, peak: float = 0.78):
    mx = max((abs(x) for x in left), default=0.0)
    if right is not None:
        mx = max(mx, max((abs(x) for x in right), default=0.0))
    if mx <= 1e-9:
        return left, right
    scale = peak / mx
    return [x * scale for x in left], ([x * scale for x in right] if right is not None else None)


def make_crossfade_loop(left: list[float], right: list[float] | None, root_midi: int, loop_target_sec: float = 1.3, xfade_sec: float = 0.22):
    """Creates a seamless, phase-aligned equal-power crossfade loop from a sustained recording.

    Returns (left, right, loop_start, loop_end) truncated right at loop_end.
    """
    n = len(left)
    xfade = min(int(xfade_sec * RATE), n // 6)
    # Start the loop after the attack settles (~0.65s or 25% of sample)
    loop_start = min(int(0.65 * RATE), max(xfade + 64, n // 4))
    target_end = min(n - 64, loop_start + int(loop_target_sec * RATE))
    if target_end <= loop_start + xfade + 256:
        # Short sample fallback
        loop_start = max(xfade + 32, n // 5)
        target_end = n - 16

    # Phase-align loop_end to loop_start within +/- 1.5 fundamental periods using correlation on mono sum
    f0 = 440.0 * (2.0 ** ((root_midi - 69) / 12.0))
    period = max(32, min(2048, int(round(RATE / f0))))
    search = min(int(1.5 * period), target_end - (loop_start + xfade + 64), n - target_end - 1)
    win = min(1024, xfade)
    best_end = target_end
    if search > 8:
        ref = left[loop_start - win:loop_start]
        best_score = -1e30
        step = 2 if search > 200 else 1
        for delta in range(-search, search + 1, step):
            cand = target_end + delta
            if cand <= loop_start + xfade + 64 or cand >= n:
                continue
            seg = left[cand - win:cand]
            score = sum(a * b for a, b in zip(ref, seg))
            if score > best_score:
                best_score = score
                best_end = cand
        # Refine +/- 4 samples around best_end
        for cand in range(max(loop_start + xfade + 64, best_end - 4), min(n, best_end + 5)):
            seg = left[cand - win:cand]
            score = sum(a * b for a, b in zip(ref, seg))
            if score > best_score:
                best_score = score
                best_end = cand

    loop_end = best_end
    out_l = left[:loop_end]
    out_r = right[:loop_end] if right is not None else None

    # Equal-power crossfade over [loop_end - xfade, loop_end) blending with [loop_start - xfade, loop_start)
    for i in range(xfade):
        t = (i + 0.5) / xfade
        fade_out = math.cos(0.5 * math.pi * t)
        fade_in = math.sin(0.5 * math.pi * t)
        idx_end = loop_end - xfade + i
        idx_pre = loop_start - xfade + i
        out_l[idx_end] = out_l[idx_end] * fade_out + left[idx_pre] * fade_in
        if out_r is not None and right is not None:
            out_r[idx_end] = out_r[idx_end] * fade_out + right[idx_pre] * fade_in

    return out_l, out_r, loop_start, loop_end


# ---- Pure CC0-1.0 synthesized electronic drums (909 kit + 808 cowbell) ----

def _faded(x, attack=0.0003, release=0.01):
    a, r = min(len(x) // 4, int(attack * RATE)), min(len(x) // 4, int(release * RATE))
    for i in range(a):
        x[i] *= i / a
    for i in range(r):
        x[-1 - i] *= i / r
    return x


def _synth_drum(seconds, seed=0, tone=(), noise=0.0, noise_decay=0.1, low=0.0, high=0.0, bursts=(0.0,), drive=0.0):
    rng, count = random.Random(seed), int(seconds * RATE)
    out = [0.0] * count
    for f0, f1, sweep, decay, level in tone:
        phase = 0.0
        for i in range(count):
            t = i / RATE
            phase += TAU * (f1 + (f0 - f1) * math.exp(-t / sweep)) / RATE
            out[i] += level * math.sin(phase) * math.exp(-t / decay)
    if noise:
        a = 1.0 - math.exp(-TAU * low / RATE) if low else 0.0
        b = 1.0 - math.exp(-TAU * high / RATE) if high else 1.0
        slow = slow2 = smooth = 0.0
        starts = [int(burst * RATE) for burst in bursts]
        for i in range(count):
            x = rng.uniform(-1.0, 1.0)
            if a:
                slow += a * (x - slow)
                x -= slow
                slow2 += a * (x - slow2)
                x -= slow2
            smooth += b * (x - smooth)
            last = max((s for s in starts if s <= i), default=0)
            dec = noise_decay if last == starts[-1] else 0.008
            out[i] += noise * smooth * math.exp(-(i - last) / RATE / dec)
    if drive > 0.0:
        out = [math.tanh(x * (1.0 + drive)) for x in out]
    return _faded(out, 0.0002, 0.012)


def _synth_square_bell(seconds, freqs, decay):
    count = int(seconds * RATE)
    out = [0.0] * count
    for f in freqs:
        for i in range(count):
            t = i / RATE
            sq = 1.0 if math.sin(TAU * f * t) >= 0 else -1.0
            out[i] += 0.5 * sq * math.exp(-t / decay)
    # Gentle 1-pole bandpass to tame aliasing above ~4 kHz
    a_lp = 1.0 - math.exp(-TAU * 3200 / RATE)
    a_hp = 1.0 - math.exp(-TAU * 420 / RATE)
    lp = hp = 0.0
    for i, x in enumerate(out):
        lp += a_lp * (x - lp)
        hp += a_hp * (lp - hp)
        out[i] = lp - hp
    return _faded(out, 0.0003, 0.015)


def _metal(base, ratios, decay, level):
    return [(base * r, base * r, 1.0, decay / (1.0 + 0.14 * i), level / (1.0 + 0.28 * i)) for i, r in enumerate(ratios)]


def synth_cowbell_808():
    return _synth_square_bell(0.38, (540.0, 800.0), 0.095)


def synth_kit_909():
    """Punchy, studio-grade 909-style electronic house/techno drum kit (100% CC0-1.0)."""
    plate = (1.0, 1.342, 1.505, 1.823, 2.17, 2.632, 3.141, 3.77)
    credit = "Oscairn Factory Library: 909-style synthesised kit (CC0-1.0)"
    hits = {
        36: (_synth_drum(0.55, 100, tone=[(230, 52, 0.018, 0.19, 1.0), (2400, 320, 0.0025, 0.004, 0.55)], drive=0.8), 0, 0.86),
        37: (_synth_drum(0.10, 101, tone=[(1650, 1520, 0.008, 0.012, 0.8), (470, 440, 0.008, 0.010, 0.6)], noise=0.3, noise_decay=0.008, low=1100), 0, 0.80),
        38: (_synth_drum(0.36, 102, tone=[(275, 188, 0.014, 0.075, 0.72), (440, 340, 0.012, 0.045, 0.35)], noise=1.0, noise_decay=0.105, low=950, high=11000, drive=0.3), 0, 0.85),
        39: (_synth_drum(0.38, 103, noise=1.0, noise_decay=0.095, low=1050, high=5400, bursts=(0.0, 0.010, 0.020, 0.031)), 0, 0.82),
        40: (_synth_drum(0.34, 104, tone=[(310, 210, 0.014, 0.065, 0.65)], noise=1.1, noise_decay=0.12, low=1300, high=12000, drive=0.45), 0, 0.84),
        41: (_synth_drum(0.75, 105, tone=[(155, 78, 0.045, 0.22, 1.0)], noise=0.15, noise_decay=0.025, low=250, high=3200, drive=0.35), 0, 0.82),
        42: (_synth_drum(0.11, 106, tone=_metal(3750, plate, 0.022, 0.16), noise=0.95, noise_decay=0.024, low=7200), 1, 0.78),
        44: (_synth_drum(0.14, 107, tone=_metal(3600, plate, 0.028, 0.14), noise=0.85, noise_decay=0.032, low=6400), 1, 0.75),
        45: (_synth_drum(0.65, 108, tone=[(205, 112, 0.04, 0.19, 1.0)], noise=0.15, noise_decay=0.025, low=300, high=3600, drive=0.35), 0, 0.82),
        46: (_synth_drum(0.75, 109, tone=_metal(3750, plate, 0.20, 0.16), noise=0.95, noise_decay=0.22, low=6800), 1, 0.80),
        49: (_synth_drum(1.9, 110, tone=_metal(2550, plate, 0.55, 0.14), noise=0.95, noise_decay=0.52, low=3800), 0, 0.80),
        50: (_synth_drum(0.55, 111, tone=[(275, 158, 0.035, 0.16, 1.0)], noise=0.15, noise_decay=0.022, low=350, high=4200, drive=0.35), 0, 0.82),
        51: (_synth_drum(1.6, 112, tone=_metal(3150, plate, 0.50, 0.28), noise=0.35, noise_decay=0.32, low=6200), 0, 0.78),
        56: (_synth_square_bell(0.32, (562.0, 845.0), 0.08), 0, 0.78),
    }
    zones = []
    for key, (pcm_l, grp, pk) in sorted(hits.items()):
        l_norm, _ = normalize(pcm_l, None, pk)
        zones.append({
            "left": l_norm, "right": None, "root": 60, "low": key, "high": key,
            "vel_lo": 1, "vel_hi": 127, "transpose": 0, "loop": False,
            "loop_start": 0, "loop_end": 0, "group": grp, "credit": credit,
        })
    return zones


# ---- Instrument builder ----

def build_instrument(name: str, manifest: dict | None = None, allow_unpinned: bool = False) -> list[dict]:
    """Builds all processed zones for an instrument key."""
    if name == "drums":
        name = "drums_acoustic"
    manifest = manifest or load_manifest()
    spec = manifest["instruments"][name]

    if spec.get("synth_kit") == "kit_909":
        return synth_kit_909()

    kind = spec["kind"]
    out = []

    if kind == "drums":
        for z in spec["zones"]:
            key = z["key"]
            if z.get("synth") == "cowbell_808":
                l_norm, _ = normalize(synth_cowbell_808(), None, z.get("peak", 0.80))
                out.append({
                    "left": l_norm, "right": None, "root": 60, "low": key, "high": key,
                    "vel_lo": z.get("vel_lo", 1), "vel_hi": z.get("vel_hi", 127),
                    "transpose": z.get("transpose", 0), "loop": False,
                    "loop_start": 0, "loop_end": 0, "group": z.get("group", 0),
                    "credit": "Oscairn Factory Library: 808-style synthesised cowbell (CC0-1.0)",
                })
                continue
            path, _ = fetch_source_file(manifest, z["source"], z["path"], z.get("sha256", ""), allow_unpinned)
            left, right = decode_pcm16(path)
            left, right = trim_leading_silence(left, right, threshold=0.0015, preroll_ms=1.5)
            left, right = trim_trailing_silence(left, right, threshold=0.0008, max_sec=z.get("max_sec", 1.5), fade_ms=25.0)
            left, right = normalize(left, right, z.get("peak", 0.82))
            out.append({
                "left": left, "right": right, "root": 60, "low": key, "high": key,
                "vel_lo": z.get("vel_lo", 1), "vel_hi": z.get("vel_hi", 127),
                "transpose": z.get("transpose", 0), "loop": False,
                "loop_start": 0, "loop_end": 0, "group": z.get("group", 0),
                "credit": manifest["sources"][z["source"]]["credit"],
            })
        return out

    # Melodic instrument: zones sorted by (root, vel_lo), unique roots meeting halfway across 0..127
    raw_zones = sorted(spec["zones"], key=lambda x: (x["root"], x.get("vel_lo", 1)))
    unique_roots = sorted({z["root"] for z in raw_zones})
    key_ranges = {}
    for idx, r in enumerate(unique_roots):
        lo = 0 if idx == 0 else (unique_roots[idx - 1] + r) // 2 + 1
        hi = 127 if idx == len(unique_roots) - 1 else (r + unique_roots[idx + 1]) // 2
        key_ranges[r] = (lo, hi)
    mode = spec.get("mode", "oneshot")
    default_peak = spec.get("peak", 0.76)

    for z in raw_zones:
        root = z["root"]
        low, high = key_ranges[root]
        vel_lo = z.get("vel_lo", 1)
        vel_hi = z.get("vel_hi", 127)
        peak = z.get("peak", default_peak)
        path, _ = fetch_source_file(manifest, z["source"], z["path"], z.get("sha256", ""), allow_unpinned)
        left, right = decode_pcm16(path)
        credit = manifest["sources"][z["source"]]["credit"]

        if mode == "sfz_loop":
            orig_sr, _ = probe_audio_info(path)
            scale = RATE / orig_sr if orig_sr else 1.0
            ls = round(z["loop_start"] * scale)
            le = min(len(left), round(z["loop_end"] * scale))
            # Truncate cleanly just past loop_end to save space
            keep = min(len(left), le + 64)
            left = left[:keep]
            right = right[:keep] if right is not None else None
            left, right = normalize(left, right, peak)
            out.append({
                "left": left, "right": right, "root": root, "low": low, "high": high,
                "vel_lo": vel_lo, "vel_hi": vel_hi, "transpose": 0, "loop": True,
                "loop_start": ls, "loop_end": le, "group": 0, "credit": credit,
            })
        elif mode == "loop":
            left, right = trim_leading_silence(left, right, threshold=0.0012, preroll_ms=4.0)
            left, right, ls, le = make_crossfade_loop(
                left, right, root,
                loop_target_sec=spec.get("loop_target_sec", 1.3),
                xfade_sec=spec.get("xfade_sec", 0.22),
            )
            left, right = normalize(left, right, peak)
            out.append({
                "left": left, "right": right, "root": root, "low": low, "high": high,
                "vel_lo": vel_lo, "vel_hi": vel_hi, "transpose": 0, "loop": True,
                "loop_start": ls, "loop_end": le, "group": 0, "credit": credit,
            })
        else:
            left, right = trim_leading_silence(left, right, threshold=0.0015, preroll_ms=2.0)
            left, right = trim_trailing_silence(left, right, threshold=0.0008, max_sec=z.get("max_sec", spec.get("max_sec", 3.2)), fade_ms=40.0)
            left, right = normalize(left, right, peak)
            out.append({
                "left": left, "right": right, "root": root, "low": low, "high": high,
                "vel_lo": vel_lo, "vel_hi": vel_hi, "transpose": 0, "loop": False,
                "loop_start": 0, "loop_end": 0, "group": 0, "credit": credit,
            })

    return out


def pcm16_interleaved(zone: dict) -> bytes:
    """Packs zone float samples into 16-bit signed little-endian PCM bytes with strict [-32767, 32767] clamp."""
    left, right = zone["left"], zone["right"]
    out = array.array("h")
    if right is None:
        for x in left:
            out.append(max(-32767, min(32767, round(x * 32767))))
    else:
        for l_s, r_s in zip(left, right):
            out.append(max(-32767, min(32767, round(l_s * 32767))))
            out.append(max(-32767, min(32767, round(r_s * 32767))))
    return out.tobytes()


def is_drum_instrument(name: str, manifest: dict | None = None) -> bool:
    if name == "drums":
        return True
    manifest = manifest or load_manifest()
    return manifest["instruments"][name]["kind"] == "drums"


def list_instruments() -> list[str]:
    return list(load_manifest()["instruments"].keys())


# Compatibility map matching tools/samples.py
INSTRUMENTS = {
    name: (lambda n=name: build_instrument(n))
    for name in (
        "drums",
        "drums_acoustic",
        "drums_jazz",
        "drums_808",
        "drums_909",
        "bass_finger",
        "bass_pick",
        "bass_upright",
        "guitar_nylon",
        "guitar_clean",
        "strings",
        "harp",
        "choir",
        "brass",
        "flute",
        "vibraphone",
        "marimba",
        "xylophone",
        "glockenspiel",
        "timpani",
        "tubular_bells",
        "steel_drums",
    )
}


# ---- CLI: hash pinning & end-to-end samplepack verification ----

def _crc32c(data: bytes) -> int:
    c = 0xFFFFFFFF
    for b in data:
        c ^= b
        for _ in range(8):
            c = (c >> 1) ^ 0x82F63B78 if c & 1 else c >> 1
    return c ^ 0xFFFFFFFF


def pin_hashes():
    manifest = load_manifest()
    fetched = {}
    for inst_name, spec in manifest["instruments"].items():
        for z in spec.get("zones", []):
            if "source" not in z:
                continue
            key = (z["source"], z["path"])
            if key not in fetched:
                _, digest = fetch_source_file(manifest, z["source"], z["path"], allow_unpinned=True)
                fetched[key] = digest
                print(f"  pinned {z['source']}/{z['path']} -> {digest[:16]}...")
            z["sha256"] = fetched[key]
    MANIFEST_PATH.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Pinned {len(fetched)} unique CC0-1.0 upstream files in {MANIFEST_PATH}")


def pack_test(selected: list[str] | None = None):
    sp = TOOLS_DIR / "samplepack"
    if not sp.is_file():
        raise SystemExit(f"{sp} not found; run tools/get-tools.sh first")
    manifest = load_manifest()
    out_dir = ROOT / "build/sample-test"
    shutil.rmtree(out_dir, ignore_errors=True)
    (out_dir / "samples").mkdir(parents=True)
    (out_dir / "waveforms").mkdir(parents=True)
    work = out_dir / "work"
    work.mkdir(parents=True)

    names = selected or list(manifest["instruments"].keys())
    unique_osp = {}
    total_zones = 0
    print(f"{'Instrument':18} {'Zones':>5} {'Loop':>4} {'MaxPeak':>7} {'MaxSeam':>8} {'Packed MB':>10}")
    print("-" * 60)

    for name in names:
        zones = build_instrument(name, manifest)
        total_zones += len(zones)
        inst_osps = {}
        max_peak = 0.0
        max_seam = 0.0
        has_loop = False
        banks, order = [], []

        for z in zones:
            l_ch, r_ch = z["left"], z["right"]
            pk = max(abs(x) for x in l_ch)
            if r_ch is not None:
                pk = max(pk, max(abs(x) for x in r_ch))
            max_peak = max(max_peak, pk)
            if pk > 0.99 or pk < 0.05:
                raise SystemExit(f"{name}: bad peak {pk:.4f} on root/key {z['root']}/{z['low']}")
            if z["loop"]:
                has_loop = True
                ls, le = z["loop_start"], z["loop_end"]
                # Measure jump error relative to the natural 1-sample slope right before loop_start
                pred_l = 2 * l_ch[le - 1] - l_ch[le - 2]
                seam = abs(pred_l - l_ch[ls])
                if r_ch is not None:
                    pred_r = 2 * r_ch[le - 1] - r_ch[le - 2]
                    seam = max(seam, abs(pred_r - r_ch[ls]))
                max_seam = max(max_seam, seam)

            wav, osp = work / "zone.wav", work / "zone.osp"
            osp.unlink(missing_ok=True)
            with wave.open(str(wav), "wb") as w:
                w.setparams((2 if r_ch is not None else 1, 2, RATE, 0, "NONE", ""))
                w.writeframes(pcm16_interleaved(z))
            sample_id = subprocess.check_output(
                [str(sp), "pack", "-o", str(osp), "--credit", z["credit"], str(wav)], text=True
            ).split()[0]
            dst_osp = out_dir / "samples" / f"{sample_id}.osp"
            if not dst_osp.exists():
                shutil.copyfile(osp, dst_osp)
            sz = dst_osp.stat().st_size
            inst_osps[sample_id] = sz
            unique_osp[sample_id] = sz

            ls = z["loop_start"] if z["loop"] else 0
            le = z["loop_end"] if z["loop"] else 0
            head = (z["low"], z["high"], z["vel_lo"], z["vel_hi"], z["root"], z["transpose"], int(z["loop"]), 0)
            tail = (0, 0, 0, 0, 0, 0, 0, ls, le)
            banks.append((head, tail, bytes.fromhex(sample_id)))

        # Build & check .owf waveform
        banks.sort(key=lambda b: struct.pack("<5BbBB", *b[0]) + b[2])
        for _, _, sid in banks:
            if sid not in order:
                order.append(sid)
        body = struct.pack("<HH", len(order), len(banks)) + b"".join(order)
        for head, tail, sid in banks:
            body += struct.pack("<5BbBBHHiihHIIII", *head, order.index(sid), *tail)
        wf_id = sha256_bytes(b"oscairn-waveform-1\0" + body)
        owf = out_dir / "waveforms" / f"{wf_id}.owf"
        owf.write_bytes(b"OPWF" + struct.pack("<HHII", 1, 0, 16 + len(body), _crc32c(body)) + body)
        subprocess.run([str(sp), "waveform", "check", str(owf)], check=True, capture_output=True)

        inst_mb = sum(inst_osps.values()) / (1024 * 1024)
        seam_str = f"{max_seam:.4f}" if has_loop else "  -   "
        print(f"{name:18} {len(zones):5d} {'yes' if has_loop else 'no':>4} {max_peak:7.3f} {seam_str:>8} {inst_mb:10.2f}")

    total_mb = sum(unique_osp.values()) / (1024 * 1024)
    print("-" * 60)
    print(f"TOTAL: {len(names)} instruments, {total_zones} zones, {len(unique_osp)} unique .osp files, {total_mb:.2f} MB")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--pin-hashes", action="store_true", help="download all upstream CC0 files and pin SHA-256 hashes")
    ap.add_argument("--pack-test", action="store_true", help="build, pack and verify all instruments with samplepack")
    ap.add_argument("instruments", nargs="*", help="optional subset of instruments for --pack-test")
    args = ap.parse_args()
    if args.pin_hashes:
        pin_hashes()
    if args.pack_test:
        pack_test(args.instruments or None)
    if not args.pin_hashes and not args.pack_test:
        ap.print_help()


if __name__ == "__main__":
    main()
