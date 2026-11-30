"""Kami Beat B1 testleri icin sentetik ses uretici (pytest toplamaz: test_ oneki yok).

120 BPM (bar = 2 sn). Beat 32 sn: 0-8 sn sakin (pad + hat), 8-24 sn orta (kick + snare + pad), 24-32 sn yuksek
(kick + snare + hat + parlak lead). Vokal take'leri 8 sn: 1/8 izgarasinda heceler (sesli harmonik ton), cumle
oncesi nefes; take'lere farkli zamanlama sapmasi / gurultu tabani / clipping verilebilir."""
from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np

SR = 48000
BPM = 120.0
BEAT = 60.0 / BPM


def _write(path: Path, x: np.ndarray) -> str:
    x = np.asarray(x, dtype="float32")
    if x.ndim == 1:
        x = np.stack([x, x], axis=1)
    x = np.clip(x, -1.0, 1.0)
    try:
        import soundfile as sf
        sf.write(str(path), x, SR, subtype="FLOAT")
    except Exception:
        p = subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "f32le", "-ar", str(SR), "-ac", "2",
                            "-i", "pipe:0", "-c:a", "pcm_f32le", str(path)], input=x.tobytes(), capture_output=True)
        assert p.returncode == 0, p.stderr
    return str(path)


def beat(path: Path, seconds: float = 32.0, seed: int = 1) -> str:
    rng = np.random.default_rng(seed)
    n = int(seconds * SR)
    t = np.arange(n) / SR
    out = np.zeros(n)
    pad = sum(np.sin(2 * np.pi * f * t) for f in (220.0, 261.63, 329.63)) * 0.035
    out += pad
    kick_len = int(0.25 * SR)
    kt = np.arange(kick_len) / SR
    kick = np.sin(2 * np.pi * (50 + 60 * np.exp(-kt * 30)) * kt) * np.exp(-kt * 14) * 0.55
    sn_len = int(0.18 * SR)
    snare = rng.standard_normal(sn_len) * np.exp(-np.arange(sn_len) / SR * 22) * 0.22
    hat_len = int(0.05 * SR)
    hat = np.diff(rng.standard_normal(hat_len + 1)) * np.exp(-np.arange(hat_len) / SR * 80) * 0.05
    nb = int(seconds / BEAT)
    for b in range(nb):
        s = int(b * BEAT * SR)
        tb = b * BEAT
        if tb >= 8.0:
            e = min(n, s + kick_len)
            out[s:e] += kick[: e - s]
            if b % 2 == 1:
                e = min(n, s + sn_len)
                out[s:e] += snare[: e - s]
        for h in (0, 1):
            hs = int((tb + h * BEAT / 2) * SR)
            e = min(n, hs + hat_len)
            if hs < n and (tb < 8.0 or tb >= 24.0):
                out[hs:e] += hat[: e - hs] * (2.0 if tb >= 24.0 else 1.0)
    hi = t >= 24.0
    out[hi] += (np.sign(np.sin(2 * np.pi * 880.0 * t[hi])) * 0.03 + np.sin(2 * np.pi * 1760.0 * t[hi]) * 0.03)
    return _write(path, out)


def vocal(path: Path, seconds: float = 8.0, jitter_ms: float = 4.0, noise_db: float = -72.0, amp: float = 0.35,
          f0: float = 180.0, delay_ms: float = 0.0, seed: int = 2, breaths: bool = True, step: float = BEAT / 2) -> str:
    """Hece = 110 ms sesli ton (f0 + harmonikler, atak 5 ms); her 1/8'de, 4 hecede bir bosluk (cumle sonu)."""
    rng = np.random.default_rng(seed)
    n = int(seconds * SR)
    out = rng.standard_normal(n) * (10 ** (noise_db / 20.0))
    syl = int(0.11 * SR)
    st = np.arange(syl) / SR
    env = np.minimum(1.0, st / 0.005) * np.exp(-st * 9)
    tone = sum((0.6 / k) * np.sin(2 * np.pi * f0 * k * st) for k in range(1, 7)) * env
    k = 0
    t = 0.5
    while t < seconds - 0.2:
        if k % 5 == 4:                          # cumle arasi: nefes
            if breaths:
                bl = int(0.25 * SR)
                bs = int((t - 0.05) * SR)
                br = rng.standard_normal(bl) * np.hanning(bl) * 0.02
                br = np.convolve(br, np.ones(3) / 3, mode="same")
                e = min(n, bs + bl)
                out[bs:e] += br[: e - bs]
        else:
            j = rng.uniform(-jitter_ms, jitter_ms) / 1000.0 + delay_ms / 1000.0
            s = int(max(0.0, t + j) * SR)
            e = min(n, s + syl)
            out[s:e] += tone[: e - s] * amp
        k += 1
        t += step
    return _write(path, out)


def sine(path: Path, amp: float = 0.1, freq: float = 1000.0, seconds: float = 6.0) -> str:
    t = np.arange(int(seconds * SR)) / SR
    return _write(path, amp * np.sin(2 * np.pi * freq * t))
