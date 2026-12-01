"""B5b test yardimcisi: sentetik vokal benzeri sinyal (formantli testere + nefes gurultusu + 's' patlamalari) ve
bilinen islemler (tiz raf, kompresyon, numpy reverb/delay, tanh doygunluk). Yalniz numpy."""
from __future__ import annotations

import math

import numpy as np

SR = 48000


def _formant(x, sr=SR, peaks=((700, 1.0, 120), (1200, 0.7, 150), (2600, 0.45, 220))):
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1 / sr)
    H = 0.15 + sum(a * np.exp(-0.5 * ((f - fc) / bw) ** 2) for fc, a, bw in peaks)
    H *= np.where(f < 90, (f / 90) ** 2, 1.0)
    return np.fft.irfft(X * H, len(x))


def vocal(sec=16.0, seed=3, tune="natural", base_midi=50, dyn_db=8.0, sib=True, stereo=False):
    """tune: 'natural' (vibrato + rastgele sapma + kayma) | 'steps' (tam yarim ton basamaklari, ani gecis)."""
    rng = np.random.default_rng(seed)
    n = int(sec * SR)
    f0 = np.zeros(n)
    amp = np.zeros(n)
    sib_mask = np.zeros(n)
    t = 0.25
    scale = [0, 2, 3, 5, 7, 8, 10, 12]
    prev = base_midi
    k = 0
    while t < sec - 0.5:
        d = float(rng.uniform(0.16, 0.38))
        gap = float(rng.choice([0.06, 0.1, 0.18, 0.55, 0.7])) if k % 3 == 2 else float(rng.uniform(0.04, 0.12))
        i0, i1 = int(t * SR), int(min(sec, t + d) * SR)
        note = base_midi + scale[int(rng.integers(0, len(scale)))]
        tt = np.arange(i1 - i0) / SR
        if tune == "steps":
            m = np.full(len(tt), float(note))
        else:
            glide = (prev - note) * np.exp(-tt / 0.06)
            m = note + glide + 0.3 * np.sin(2 * np.pi * 5.5 * tt) + float(rng.normal(0, 0.25))
        f0[i0:i1] = 440.0 * 2 ** ((m - 69) / 12)
        g = 10 ** (float(rng.uniform(-dyn_db / 2, dyn_db / 2)) / 20)
        e = np.minimum(1, tt / 0.015) * np.minimum(1, (tt[-1] - tt) / 0.03 + 1e-9)
        amp[i0:i1] = g * np.clip(e, 0, 1)
        if sib and k % 4 == 0:
            j1 = min(n, i0 + int(0.06 * SR))
            sib_mask[i0:j1] = g
        prev = note
        t += d + gap
        k += 1
    ph = 2 * np.pi * np.cumsum(f0) / SR
    saw = np.zeros(n)
    for h in range(1, 40):
        lim = f0 * h < SR * 0.45
        saw += np.where(lim, np.sin(h * ph) / h, 0.0)
    v = _formant(saw * amp)
    noise = rng.standard_normal(n)
    v += 0.01 * _formant(noise) * amp
    if sib:
        X = np.fft.rfft(noise)
        f = np.fft.rfftfreq(n, 1 / SR)
        s = np.fft.irfft(X * ((f > 5000) & (f < 9000)), n)
        v += 0.25 * s * sib_mask
    v = v / np.max(np.abs(v)) * 0.5
    v += 1e-4 * rng.standard_normal(n)          # gurultu tabani (~ -80 dBFS)
    v = v.astype("float32")
    return np.stack([v, v], axis=1) if stereo else v


def shelf(x, fc=4000.0, db=6.0):
    X = np.fft.rfft(x, axis=0)
    f = np.fft.rfftfreq(len(x), 1 / SR)
    g = 10 ** (db / 20.0 / (1 + (fc / np.maximum(f, 1.0)) ** 2))
    return np.fft.irfft(X * (g[:, None] if X.ndim == 2 else g), len(x), axis=0).astype("float32")


def compress(x, thr_db=-26.0, ratio=8.0):
    from app.core import beat_vocalref as V
    y, _ = V.sim_compressor(np.atleast_2d(x.T).T if x.ndim == 1 else x, SR, thr_db, ratio, 3.0, 60.0)
    y = y[:, 0] if x.ndim == 1 else y
    return (y / np.max(np.abs(y)) * 0.5).astype("float32")


def reverb(x, rt=1.2, wet_db=-8.0, seed=9):
    """Ustel sonumlu gurultu IR'si ile evrisim (RT60 = rt)."""
    rng = np.random.default_rng(seed)
    L = int(rt * 1.2 * SR)
    tt = np.arange(L) / SR
    ir = rng.standard_normal(L) * 10 ** (-3 * tt / rt)
    ir[: int(0.01 * SR)] = 0
    ir /= np.sqrt(np.sum(ir ** 2))
    m = x if x.ndim == 1 else x.mean(axis=1)
    nf = 1 << (len(m) + L).bit_length()
    w = np.fft.irfft(np.fft.rfft(m, nf) * np.fft.rfft(ir, nf), nf)[: len(m)]
    y = m + w * 10 ** (wet_db / 20)
    y = y.astype("float32")
    return y if x.ndim == 1 else np.stack([y, y], axis=1)


def delay(x, sec=0.375, fb=0.3, level_db=-8.0):
    d = int(sec * SR)
    m = x if x.ndim == 1 else x.mean(axis=1)
    w = np.zeros(len(m))
    g = 10 ** (level_db / 20)
    k = 1
    while k * d < len(m) and g * fb ** (k - 1) > 1e-3:
        w[k * d:] += m[: len(m) - k * d] * g * fb ** (k - 1)
        k += 1
    y = (m + w).astype("float32")
    return y if x.ndim == 1 else np.stack([y, y], axis=1)


def saturate(x, drive_db=18.0):
    g = 10 ** (drive_db / 20)
    y = np.tanh(x * g)
    return (y / np.max(np.abs(y)) * 0.5).astype("float32")


def widen(x, ms=15.0, amt=0.6):
    m = x if x.ndim == 1 else x.mean(axis=1)
    d = int(ms / 1000 * SR)
    r = np.concatenate([np.zeros(d), m[:-d]])
    return np.stack([m, (1 - amt) * m + amt * r], axis=1).astype("float32")
