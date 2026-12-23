# SPDX-License-Identifier: MIT
"""The library's samples, all computed here from sines and seeded noise (CC0): nothing recorded, nothing downloaded.

INSTRUMENTS: {name: function giving its zones}. A zone is a dict: left, right (None: mono), root key, low and high key,
loop (True: the whole sample). Standard library only."""
import cmath
import math
import random

RATE = 48000
TAU = 2 * math.pi


def hz(key):
    return 440 * 2 ** ((key - 69) / 12)


def fft(x):
    """An unscaled inverse FFT of a list whose length is a power of two."""
    n = len(x)
    shift = 32 - n.bit_length() + 1
    x = [x[int(f"{i:032b}"[::-1], 2) >> shift] for i in range(n)]
    size = 2
    while size <= n:
        half = size // 2
        turns = [cmath.rect(1, TAU * i / size) for i in range(half)]
        for start in range(0, n, size):
            for i, turn in enumerate(turns, start):
                a, b = x[i], x[i + half] * turn
                x[i], x[i + half] = a + b, a - b
        size *= 2
    return x


def ensemble(seed, root, partials, spread, frames=1 << 17):
    """A stereo loop of many detuned players: each partial (its number, its level) is a band of bins with random
    phases, `spread` cents wide. Every bin turns a whole number of times in the loop, so it has no seam."""
    rng, bins = random.Random(seed), [0j] * frames
    for number, level in partials:
        centre = hz(root) * number * frames / RATE
        width = max(1.0, centre * (2 ** (spread / 1200) - 1))
        reach, middle = int(3 * width) + 1, round(centre)
        steady = cmath.rect(1.3 * level, rng.uniform(0, TAU)) * (1 + 1j) / 2  # one player in tune, so that the note never thins out
        bins[middle] += steady
        bins[frames - middle] += 1j * steady.conjugate()
        for i in range(max(1, int(centre) - reach), min(frames // 2, int(centre) + reach + 1)):
            size = 0.6 * level * math.exp(-0.5 * ((i - centre) / width) ** 2) / math.sqrt(width)
            left, right = (cmath.rect(size, rng.uniform(0, TAU)) for _ in range(2))
            # left + i*right as one complex signal: the bin and its mirror
            bins[i] += (left + 1j * right) / 2
            bins[frames - i] += (left.conjugate() + 1j * right.conjugate()) / 2
    wave = fft(bins)
    return [z.real for z in wave], [z.imag for z in wave]


def zones(roots, make):
    """A zone for each root, meeting halfway; the first and the last reach the ends of the keyboard."""
    out = []
    for i, root in enumerate(roots):
        left, right, loop = make(root)
        out.append({"left": left, "right": right, "loop": loop, "root": root,
                    "low": 0 if i == 0 else (roots[i - 1] + root) // 2 + 1,
                    "high": 127 if i == len(roots) - 1 else (root + roots[i + 1]) // 2})
    return out


def strings():
    def make(root):
        top = min(40, int(12000 / hz(root)))
        body = [(n, (1 + 0.5 * math.sin(n * 2.3)) / n ** 1.15 / (1 + (n * hz(root) / 5000) ** 2)) for n in range(1, top + 1)]
        return *ensemble(root, root, body, 14), True
    return zones([40, 48, 56, 64, 72, 80], make)


def choir():
    formants = ((650, 90, 1.0), (1080, 110, 0.5), (2650, 170, 0.16), (3400, 250, 0.08))  # an open "ah"

    def make(root):
        top = max(2, int(5000 / hz(root)))
        body = []
        for n in range(1, top + 1):
            f = n * hz(root)
            body.append((n, (0.12 + sum(g / (1 + ((f - c) / w) ** 2) for c, w, g in formants)) / n ** 0.5))
        return *ensemble(1000 + root, root, body, 18), True
    return zones([44, 52, 60, 68, 76], make)


def harp():
    def make(root):
        f, seconds = hz(root), 3.2 if root < 60 else 2.2 if root < 78 else 1.4
        out = [0.0] * int(seconds * RATE)
        for n in range(1, min(16, int(14000 / f)) + 1):
            stretched = n * f * math.sqrt(1 + 0.00012 * n * n)
            level = abs(math.sin(math.pi * n * 0.29)) / n ** 1.35  # plucked at 29 % of the string
            turn = cmath.rect(math.exp(-(1.1 + 0.55 * n) * (f / 260) ** 0.45 / RATE), TAU * stretched / RATE)
            z = complex(level)
            for i in range(len(out)):
                out[i] += z.imag
                z *= turn
        return faded(out), None, False
    return zones([38, 46, 54, 62, 70, 78, 86, 94], make)


def faded(x, attack=0.0008, release=0.03):
    a, r = int(attack * RATE), int(release * RATE)
    for i in range(a):
        x[i] *= i / a
    for i in range(r):
        x[-1 - i] *= i / r
    return x


def drum(seconds, seed=0, tone=(), noise=0.0, noise_decay=0.1, low=0.0, high=0.0, bursts=(0.0,)):
    """tone: (start Hz, end Hz, sweep s, decay s, level) sines; noise through a one-pole high-pass at `low` Hz and
    low-pass at `high` Hz (0: neither), struck at each of `bursts` (s)."""
    rng, count = random.Random(seed), int(seconds * RATE)
    out = [0.0] * count
    for f0, f1, sweep, decay, level in tone:
        phase = 0.0
        for i in range(count):
            t = i / RATE
            phase += TAU * (f1 + (f0 - f1) * math.exp(-t / sweep)) / RATE
            out[i] += level * math.sin(phase) * math.exp(-t / decay)
    if noise:
        a = 1 - math.exp(-TAU * low / RATE)
        b = 1 - math.exp(-TAU * high / RATE) if high else 1.0
        slow = slow2 = smooth = 0.0
        starts = [int(b * RATE) for b in bursts]
        for i in range(count):
            x = rng.uniform(-1, 1)
            slow += a * (x - slow)
            x -= slow
            slow2 += a * (x - slow2)
            x -= slow2
            smooth += b * (x - smooth)
            last = max((s for s in starts if s <= i), default=0)
            out[i] += noise * smooth * math.exp(-(i - last) / RATE / (noise_decay if last == starts[-1] else 0.008))
    return faded(out, 0.0003, 0.01)


def metal(base, ratios, decay, level):
    """The inharmonic partials of a cymbal or a bell."""
    return [(base * r, base * r, 1, decay / (1 + 0.15 * i), level / (1 + 0.3 * i)) for i, r in enumerate(ratios)]


def drums():
    """One zone a drum, on its General MIDI key; `group`: the drums that cut each other off."""
    plate = (1.0, 1.342, 1.505, 1.823, 2.17, 2.632, 3.141, 3.77)
    kit = {
        36: drum(0.6, tone=[(190, 49, 0.028, 0.17, 1.0), (1800, 300, 0.004, 0.006, 0.35)]),
        37: drum(0.12, 1, [(1720, 1650, 0.01, 0.014, 0.8), (520, 500, 0.01, 0.012, 0.5)], 0.25, 0.008, 900),
        38: drum(0.4, 2, [(260, 184, 0.02, 0.09, 0.6), (420, 331, 0.015, 0.05, 0.3)], 0.9, 0.11, 700, 9500),
        39: drum(0.4, 3, noise=1.0, noise_decay=0.09, low=900, high=5200, bursts=(0.0, 0.011, 0.022, 0.034)),
        41: drum(0.9, 4, [(150, 82, 0.05, 0.26, 1.0)], 0.12, 0.03, 200, 3000),
        42: drum(0.14, 5, metal(3300, plate, 0.03, 0.12), 0.8, 0.028, 6500),
        45: drum(0.8, 6, [(195, 112, 0.045, 0.22, 1.0)], 0.12, 0.03, 200, 3500),
        46: drum(0.8, 7, metal(3300, plate, 0.22, 0.12), 0.8, 0.2, 6500),
        49: drum(2.2, 8, metal(2350, plate, 0.6, 0.12), 0.9, 0.55, 3500),
        50: drum(0.7, 9, [(265, 158, 0.04, 0.18, 1.0)], 0.12, 0.03, 200, 4000),
        51: drum(1.8, 10, metal(2900, plate, 0.55, 0.3), 0.3, 0.35, 6000),
        56: drum(0.4, 11, [(562, 562, 1, 0.09, 0.6), (845, 845, 1, 0.08, 0.6)], 0.1, 0.01, 1500),
    }
    group = {42: 1, 46: 1}
    return [{"left": x, "right": None, "loop": False, "root": 60, "low": key, "high": key, "group": group.get(key, 0)}
            for key, x in kit.items()]


INSTRUMENTS = {"drums": drums, "strings": strings, "choir": choir, "harp": harp}


def pcm(zone, peak=0.7):
    """The zone's 16-bit samples, interleaved, at the given peak: every zone as loud as the next."""
    channels = [ch for ch in (zone["left"], zone["right"]) if ch]
    scale = peak * 32767 / max(abs(x) for ch in channels for x in ch)
    return [round(x * scale) for frame in zip(*channels) for x in frame]


if __name__ == "__main__":  # self-check: the transform against a direct sum, and every loop's seam
    data = [complex(i % 5, -i % 3) for i in range(16)]
    direct = [sum(v * cmath.rect(1, TAU * i * k / 16) for k, v in enumerate(data)) for i in range(16)]
    assert all(abs(a - b) < 1e-9 for a, b in zip(fft(data), direct))
    left, _ = ensemble(1, 60, [(1, 1.0), (2, 0.5)], 9, 1 << 12)
    steps = [abs(b - a) for a, b in zip(left, left[1:])]
    assert abs(left[0] - left[-1]) <= 1.01 * max(steps), "the loop has a seam"
    print("samples: self-check passed")
