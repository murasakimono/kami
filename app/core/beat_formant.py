"""Kami Beat B6b: formant kaydirma (perde degismeden ses rengini derinlestir / incelt).

Alan (klip ya da kanal)
  formant: {semi: -6..+6 (yarim ton; + ince/cocuk, - derin/dev), preserve: bool}
  `preserve` = perde kaydirmada (B4 ton duzeltme / elle yarim ton) formanti koru: Rubber Band'e giden
  preserve_formants bayragi. Klipte alan varsa klibinki gecerli; yoksa kanalin `formant` alani kullanilir
  (kanal duzeyi ayar = o kanaldaki alansiz tum klipler).

Yontem (secim nedeni)
  pedalboard 0.9.26 `time_stretch` formant KAYDIRMA parametresi sunmuyor (yalniz preserve_formants on/off).
  "perde +n (formant kaymaz) -> perde -n (formant korunur)" Rubber Band birlesimi olculdu: formant kaymasi
  kararsiz cikti (sentetik vokalde +3 yarim ton istenince f0=150 Hz'de +0.45, f0=110 Hz'de +2.9 olculdu),
  iki R3 gecisi ~0.35 sn / 2 sn ses. Bunun yerine STFT'de kepstral "gercek zarf" (true envelope, Robel)
  kaydirma: her cercevede log genlik = zarf + ince yapi (harmonikler); zarf frekans ekseninde k = 2^(n/12)
  oraninda olceklenir, ince yapi (perde) ve faz aynen kalir -> temel frekans degismez. Lifter kesimi cercevenin
  kepstral perde periyodunun 0.6 kati (harmonik dalgacigi zarfa sizmasin). Olcum (tests/test_beat_b6b.py ile
  ayni olcer): f0 110-220 Hz'de +-3/+-6 yarim tonda formant kaymasi hedefin +-0.3 yarim tonu icinde, f0 sapmasi
  < %0.05; ~0.05 sn / 2 sn ses (mono).
"""
from __future__ import annotations

import math
from typing import Any

FORMANT_VER = 1
SEMI_MAX = 6.0
NFFT = 2048                  # 48 kHz'de 43 ms
HOP = 512                    # %75 ortusme
LIFT_FAC = 0.6               # lifter = kepstral perde periyodu x bu
TE_ITERS = 8                 # gercek zarf yinelemesi
BLOCK = 2048                 # bellek siniri: ayni anda islenen cerceve sayisi


def _num(v: Any, d: float) -> float:
    if isinstance(v, bool):
        return d
    try:
        x = float(v)
    except (TypeError, ValueError):
        return d
    return x if math.isfinite(x) else d


def normalize(f: Any) -> dict[str, Any] | None:
    """formant alani (kopya). Gecersiz -> None."""
    if not isinstance(f, dict):
        return None
    semi = round(max(-SEMI_MAX, min(SEMI_MAX, _num(f.get("semi"), 0.0))), 2)
    return {"semi": semi, "preserve": bool(f.get("preserve", True))}


def semi_of(f: Any) -> float:
    n = normalize(f)
    return n["semi"] if n else 0.0


def active(f: Any) -> bool:
    return abs(semi_of(f)) >= 0.01


def effective(c: dict[str, Any], tr: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Klip icin gecerli formant ayari: klibin alani, yoksa kanalinki."""
    own = normalize(c.get("formant"))
    if own is not None:
        return own
    return normalize((tr or {}).get("formant"))


def with_track(c: dict[str, Any], tr: dict[str, Any] | None) -> dict[str, Any]:
    """Kanal formant ayarini alansiz klibe tasir (render/imza icin kopya; proje degismez)."""
    if c.get("formant") is not None or not isinstance((tr or {}).get("formant"), dict):
        return c
    f = normalize(tr["formant"])
    if f is None:
        return c
    return dict(c, formant=f)


def sig_part(c: dict[str, Any]) -> list[Any]:
    f = normalize(c.get("formant"))
    if f is None or not active(f):
        return []
    return [["f", f["semi"], FORMANT_VER]]


# ---------------------------------------------------------------- isleme
def _frames(n: int, hop: int) -> int:
    return n // hop + 1


def envelope_shift_mono(x, sr: int, semi: float, nfft: int | None = None, hop: int | None = None):
    """Tek kanal formant kaydirma (uzunluk korunur). x: 1-B float."""
    import numpy as np
    x = np.asarray(x, dtype=np.float64)
    n = len(x)
    if n == 0 or abs(semi) < 0.01:
        return x.astype(np.float32)
    nfft = int(nfft or (NFFT if sr >= 32000 else NFFT // 2))
    hop = int(hop or nfft // 4)
    k = 2.0 ** (float(semi) / 12.0)
    win = np.hanning(nfft + 1)[:-1]
    pad = nfft
    xp = np.concatenate([np.zeros(pad), x, np.zeros(pad + hop)])
    nfr = (len(xp) - nfft) // hop + 1
    R = nfft // hop
    nb = nfft // 2 + 1
    bins = np.arange(nb, dtype=np.float64)
    src = bins / k
    i0 = np.clip(np.floor(src).astype(int), 0, nb - 2)
    fr = src - i0
    beyond = src > nb - 1
    nq = np.arange(nfft)[None, :]
    lo_q, hi_q = max(4, int(sr / 1000)), int(sr / 55)
    out = np.zeros((nfr + R, hop))
    for b0 in range(0, nfr, BLOCK):
        b1 = min(nfr, b0 + BLOCK)
        idx = np.arange(nfft)[None, :] + hop * np.arange(b0, b1)[:, None]
        F = np.fft.rfft(xp[idx] * win, axis=1)
        L = np.log(np.abs(F) + 1e-10)
        c = np.fft.irfft(L, axis=1)
        pk = lo_q + np.argmax(c[:, lo_q:hi_q], axis=1)
        voiced = c[np.arange(len(c)), pk] > 0.08
        P = np.where(voiced, pk, int(sr / 400)).astype(np.float64)
        q = np.clip((LIFT_FAC * P).astype(int), 16, nfft // 4)[:, None]
        lift = ((nq < q) | (nq > nfft - q)).astype(np.float64)
        A = L
        C = L
        for _ in range(TE_ITERS):
            C = np.fft.rfft(np.fft.irfft(A, axis=1) * lift, axis=1).real
            A = np.maximum(L, C)
        env = C
        # temel frekansin altindaki zarf serbest (harmonik yok): ilk harmonik degeriyle sabitlenir
        b_f0 = np.clip((nfft / P * 0.9).astype(int), 2, nb // 4)
        low = bins[None, :] < b_f0[:, None]
        env = np.where(low, np.take_along_axis(env, b_f0[:, None], 1), env)
        fine = L - env
        ew = env[:, i0] * (1.0 - fr) + env[:, i0 + 1] * fr
        ew = np.where(beyond[None, :], env[:, -1:], ew)
        Y = np.exp(fine + ew) * np.exp(1j * np.angle(F))
        y = np.fft.irfft(Y, axis=1) * win
        yr = y.reshape(len(y), R, hop)
        for r in range(R):
            out[b0 + r: b1 + r] += yr[:, r, :]
    wsum = (win ** 2).reshape(R, hop).sum(axis=0)       # sabit (COLA): her atlamada ayni toplam
    flat = out.reshape(-1) / np.maximum(np.tile(wsum, nfr + R), 1e-9)
    return flat[pad: pad + n].astype(np.float32)


def shift(seg, sr: int, semi: float):
    """(n, 2) float32 -> ayni uzunlukta formant kaydirilmis kopya. Iki kanal ayni ise bir kez islenir."""
    import numpy as np
    seg = np.asarray(seg, dtype=np.float32)
    if not len(seg) or abs(float(semi)) < 0.01:
        return seg
    if seg.ndim == 1:
        return envelope_shift_mono(seg, sr, semi)
    L = envelope_shift_mono(seg[:, 0], sr, semi)
    if seg.shape[1] > 1 and not np.array_equal(seg[:, 0], seg[:, 1]):
        Rr = envelope_shift_mono(seg[:, 1], sr, semi)
    else:
        Rr = L
    return np.ascontiguousarray(np.stack([L, Rr], axis=1), dtype=np.float32)


# ---------------------------------------------------------------- olcum (testler + rapor)
def f0_autocorr(x, sr: int, fmin: float = 70.0, fmax: float = 500.0) -> float:
    import numpy as np
    x = np.asarray(x, dtype=np.float64)
    x = x - x.mean()
    seg = x[: min(len(x), 16384)]
    ac = np.correlate(seg, seg, "full")[len(seg) - 1:]
    lo, hi = int(sr / fmax), int(sr / fmin)
    kk = lo + int(np.argmax(ac[lo:hi]))
    a, b, c = ac[kk - 1], ac[kk], ac[kk + 1]
    den = a - 2 * b + c
    kk = kk + (0.5 * (a - c) / den if den else 0.0)
    return float(sr / kk)


def harmonic_envelope(x, sr: int, f0: float, fmax: float = 5000.0):
    """Harmonik genliklerinden spektral zarf (dB): (frekanslar, dB)."""
    import numpy as np
    from scipy import signal as ss
    nfft = 8192
    f, P = ss.welch(np.asarray(x, dtype=np.float64), sr, nperseg=nfft)
    A = np.sqrt(P)
    hs = np.arange(1, int(fmax / f0))
    amps = []
    for h in hs:
        i = int(round(h * f0 * nfft / sr))
        w = max(2, int(0.3 * f0 * nfft / sr))
        amps.append(A[max(0, i - w): i + w].max())
    return hs * f0, 20 * np.log10(np.asarray(amps) + 1e-12)


def measure_formant_shift(ref, out, sr: int, search: float = 8.0, lo: float = 200.0, hi: float = 4500.0) -> dict[str, Any]:
    """Iki sinyalin zarf kaymasi (yarim ton): out(f) ~ ref(f/k) olacak k'yi log-frekansta korelasyonla bulur.
    Dondurur {semi, corr, f0_ref, f0_out}."""
    import numpy as np
    f0r, f0o = f0_autocorr(ref, sr), f0_autocorr(out, sr)
    g = np.geomspace(lo, hi, 400)
    fr_, ar = harmonic_envelope(ref, sr, f0r)
    fo_, ao = harmonic_envelope(out, sr, f0o)
    er = np.interp(np.log(g), np.log(fr_), ar)
    eo = np.interp(np.log(g), np.log(fo_), ao)
    best = (-9.0, 0.0)
    for s in np.arange(-search, search + 1e-9, 0.05):
        kk = 2.0 ** (s / 12.0)
        m = (g / kk >= g[0]) & (g / kk <= g[-1])
        if m.sum() < 100:
            continue
        a = np.interp(np.log(g[m] / kk), np.log(g), er)
        a = a - a.mean()
        b = eo[m] - eo[m].mean()
        den = math.sqrt(float((a * a).sum() * (b * b).sum())) or 1.0
        cc = float((a * b).sum() / den)
        if cc > best[0]:
            best = (cc, float(s))
    return {"semi": round(best[1], 2), "corr": round(best[0], 3), "f0_ref": round(f0r, 2), "f0_out": round(f0o, 2)}
