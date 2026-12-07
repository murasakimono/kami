"""Kami Beat B5a: master motoru — platform hedefleri, referansa gore master, ton/glue/genislik, rapor, onizleme.

Zincir (deterministik; onizleme == bounce == ciktilar):
    miks (beat_studio.mix_array, normalizasyonsuz)
      -> EQ (dogrusal fazli FIR, orta/yan ayri): referans eslemesi (mode=reference) + ton egrisi (tone)
      -> glue (hafif bus kompresoru: oran 2, atak 30 ms, birakma 150 ms; GR ~ glue/100*3 dB)
      -> genislik (yan kanal kazanci; 120 Hz alti yan kanal kisilir = bas mono)
      -> beat_studio.master_to_target_ex (entegre LUFS hedefi + beat_fx.np_limiter ile gercek tepe tavani)
Varsayilan ayar (Genel -14 / -1, platform modu) EQ/glue/genislik adimlarini atlar: eski projelerle birebir ayni.

Referansa gore master (Matchering MANTIGI; kod kopyalanmadi, algoritma burada sifirdan yazildi):
  1) miks ve referans orta (M) / yan (S) kanallara ayrilir; ikisinde de en yuksek bolumlerden (RMS'i en yuksek
     %25'lik 3 sn'lik dilimler) ortalama genlik spektrumu (Welch: FFT 4096, Hann, %50 ortusme, 48 kHz),
  2) oran = ref / miks (dB); duzey farki (log-frekans medyani) cikarilir, ~1/6 oktav log-frekansta yumusatilir,
     +-12 dB'ye (S: +-6 dB) sinirlanir, 20 Hz alti / 18 kHz ustu sabitlenir (yalniz kisma), `amount` ile harmanlanir,
  3) frekans ornekleme + Hann pencere ile 8193 tap'lik dogrusal fazli FIR; numpy FFT overlap-add, gecikme telafili
     (uzunluk korunur),
  4) seviye: platform hedefi (varsayilan; referans genelde ~-8 LUFS kulup seviyesidir ve platformlar kisar) ya da
     "referans kadar yuksek" (level="reference").
Yalniz numpy (scipy/resampy/pyloudnorm/Matchering yok)."""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

SR = 48000
NFFT = 4096                    # analiz FFT'si (Welch)
SEG_SEC = 3.0                  # yuksek bolum dilimi
LOUD_FRAC = 0.25               # RMS'i en yuksek %25 dilim
MAX_FRAMES = 1200              # dilim icinden en fazla bu kadar Welch cercevesi (esit aralikli)
FIR_TAPS = 8193                # dogrusal fazli FIR (tek sayi: tip I, gecikme = 4096 ornek)
FIR_GRID = 16384               # frekans ornekleme izgarasi
MATCH_LIMIT_DB = 12.0          # orta kanal egri siniri
SIDE_LIMIT_DB = 6.0            # yan kanal egri siniri
SMOOTH_OCT = 1.0 / 6.0
F_LO, F_HI = 20.0, 18000.0
BASS_MONO_HZ = 120.0
CACHE_VER = 1

# ---------------------------------------------------------------- platform hedefleri
# 2026 itibariyla yayin platformlarinin ses seviyesi normalizasyonu (yaklasik; platformlar zaman zaman degistirir).
# up=True: sessiz parcayi da acar (tepe payi -1 dBTP'ye kadar; Spotify 'normal' modunda sinirlayicisiz).
# up=False: yalniz kisar (daha sessiz gonderilen parca sessiz kalir).
PLATFORMS: list[dict[str, Any]] = [
    {"id": "genel", "name": "Genel (-14 / -1)", "lufs": -14.0, "tp": -1.0, "up": None,
     "desc": "Çoğu platformun ortak hedefi: -14 LUFS, tepe -1 dBTP. Nereye yükleyeceğini bilmiyorsan bu."},
    {"id": "spotify", "name": "Spotify", "lufs": -14.0, "tp": -1.0, "up": True,
     "desc": "Spotify parçaları -14 LUFS'e getirir: daha yüksekse kısar, sessizse tepe payı kadar açar. "
             "-14'ten yüksek master gönderirsen tavanı -2 dBTP yapmanı önerir."},
    {"id": "youtube", "name": "YouTube", "lufs": -14.0, "tp": -1.0, "up": False,
     "desc": "YouTube -14 LUFS'ten yüksek parçayı kısar, sessiz parçayı açmaz."},
    {"id": "apple", "name": "Apple Music", "lufs": -16.0, "tp": -1.0, "up": True,
     "desc": "Apple Music (Ses Denetimi) -16 LUFS hedefler; diğerlerinden 2 dB daha sessiz."},
    {"id": "tidal", "name": "Tidal", "lufs": -14.0, "tp": -1.0, "up": False,
     "desc": "Tidal -14 LUFS civarına kısar; sessiz parçayı açmaz."},
    {"id": "amazon", "name": "Amazon Music", "lufs": -14.0, "tp": -1.0, "up": True,
     "desc": "Amazon Music -14 LUFS civarına getirir."},
    {"id": "deezer", "name": "Deezer", "lufs": -14.0, "tp": -1.0, "up": False,
     "desc": "Deezer -14 LUFS civarına kısar."},
    {"id": "tiktok", "name": "TikTok / Reels", "lufs": -14.0, "tp": -1.0, "up": False,
     "desc": "Kısa video uygulamaları yaklaşık -14 LUFS'e kısar; telefonda net duyulsun diye bu hedef yeterli."},
    {"id": "yuksek", "name": "Yüksek (SoundCloud/kulüp)", "lufs": -10.0, "tp": -1.0, "up": None,
     "warn": "Platformlar bunu -14'e kısar; fazladan yükseklik yalnız dinamiği (vuruşların patlamasını) götürür.",
     "desc": "SoundCloud / DJ seti / kulüp için yüksek master (-10 LUFS). Spotify/YouTube'da avantajı yok."},
    {"id": "ozel", "name": "Özel", "lufs": None, "tp": None, "up": None,
     "desc": "Hedef LUFS ve tavanı kendin seç."},
]
_PBY = {p["id"]: p for p in PLATFORMS}
PREDICT_IDS = ("spotify", "youtube", "apple", "tidal", "amazon", "deezer", "tiktok")

MODES = ("platform", "reference", "style")
TONES: dict[str, dict[str, Any]] = {
    "notr": {"name": "Nötr", "desc": "Ton değişmez.", "curve": []},
    "sicak": {"name": "Sıcak", "desc": "Alt uç biraz dolgun, tiz biraz yumuşak (+1.5 dB 180 Hz altı, -1.5 dB 7 kHz üstü).",
              "curve": [("low", 180.0, 1.5), ("high", 7000.0, -1.5)]},
    "parlak": {"name": "Parlak", "desc": "Üst uç açık, net (+2 dB 8 kHz üstü, -0.5 dB alt).",
               "curve": [("high", 8000.0, 2.0), ("low", 200.0, -0.5), ("bell", 3000.0, 0.5, 0.8)]},
    "vurus": {"name": "Vuruş", "desc": "Kick ve vurgu öne (+2 dB 60 Hz, -1 dB 350 Hz çamur, +1 dB 3.5 kHz).",
              "curve": [("bell", 60.0, 2.0, 0.7), ("bell", 350.0, -1.0, 0.8), ("bell", 3500.0, 1.0, 0.8)]},
}
LEVELS = ("platform", "reference")

DEFAULT: dict[str, Any] = {"preset": "genel", "target_lufs": -14.0, "ceiling_db": -1.0, "mode": "platform",
                           "ref_path": "", "ref_start": 0.0, "amount": 100.0, "tone": "notr", "glue": 0.0,
                           "width": 50.0, "level": "platform", "bypass": False, "target_set": False}


def _num(v: Any, d: float, lo: float | None = None, hi: float | None = None) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return d
    if not math.isfinite(x):
        return d
    if lo is not None:
        x = max(lo, x)
    if hi is not None:
        x = min(hi, x)
    return x


def platform(pid: str) -> dict[str, Any] | None:
    return _PBY.get(str(pid or ""))


def platforms_table() -> list[dict[str, Any]]:
    return [{k: v for k, v in p.items()} for p in PLATFORMS]


def normalize(m: Any) -> dict[str, Any]:
    """Proje `master` alani -> tam ayar. Eksik/gecersiz -> varsayilan (bugunku davranis: -14 LUFS / -1 dBTP)."""
    m = m if isinstance(m, dict) else {}
    out = dict(DEFAULT)
    preset = str(m.get("preset") or "genel")
    if preset not in _PBY:
        preset = "genel"
    out["preset"] = preset
    p = _PBY[preset]
    if preset == "ozel":
        out["target_lufs"] = round(_num(m.get("target_lufs"), -14.0, -30.0, -6.0), 2)
        out["ceiling_db"] = round(_num(m.get("ceiling_db"), -1.0, -6.0, 0.0), 2)
    else:
        out["target_lufs"] = float(p["lufs"])
        # tavan: platformun tavani; kullanici daha dusuk (guvenli) tavan secebilir (ornegin Spotify icin -2)
        out["ceiling_db"] = round(_num(m.get("ceiling_db"), float(p["tp"]), -6.0, float(p["tp"])), 2)
    mode = str(m.get("mode") or "platform")
    out["mode"] = mode if mode in MODES else "platform"
    out["ref_path"] = str(m.get("ref_path") or "")
    out["ref_start"] = round(_num(m.get("ref_start"), 0.0, 0.0, 36000.0), 3)
    out["amount"] = round(_num(m.get("amount"), 100.0, 0.0, 100.0), 1)
    tone = str(m.get("tone") or "notr")
    out["tone"] = tone if tone in TONES else "notr"
    out["glue"] = round(_num(m.get("glue"), 0.0, 0.0, 100.0), 1)
    out["width"] = round(_num(m.get("width"), 50.0, 0.0, 100.0), 1)
    lv = str(m.get("level") or "platform")
    out["level"] = lv if lv in LEVELS else "platform"
    out["bypass"] = bool(m.get("bypass"))
    out["target_set"] = bool(m.get("target_set")) or preset != "genel"    # B6b: hedef bilerek secildi mi
    return out


def describe(cfg: dict[str, Any]) -> str:
    """Tek cumle Turkce ozet."""
    c = normalize(cfg)
    p = _PBY[c["preset"]]
    parts = [f"{p['name']}: {c['target_lufs']:g} LUFS, tavan {c['ceiling_db']:g} dBTP"]
    if c["bypass"]:
        parts.append("renk adımları kapalı (yalnız seviye + sınırlayıcı)")
    elif c["mode"] == "reference":
        parts.append(f"referansa göre (güç %{c['amount']:g}"
                     + (", seviye referans kadar" if c["level"] == "reference" else "") + ")")
    if not c["bypass"] and c["mode"] != "platform":
        if c["tone"] != "notr":
            parts.append(f"ton {TONES[c['tone']]['name']}")
        if c["glue"] > 0:
            parts.append(f"glue %{c['glue']:g}")
        if abs(c["width"] - 50.0) > 0.01:
            parts.append(f"genişlik %{c['width']:g}")
    return "; ".join(parts) + "."


def advice(cfg: dict[str, Any]) -> list[str]:
    """Secimle ilgili uyarilar (Spotify -2 dBTP onerisi, yuksek seviye uyarisi)."""
    c = normalize(cfg)
    out = []
    p = _PBY[c["preset"]]
    if p.get("warn"):
        out.append(p["warn"])
    if c["target_lufs"] > -14.0 and c["ceiling_db"] > -2.0:
        out.append("Spotify, -14 LUFS'ten yüksek masterlar için tavanı -2 dBTP yapmanı öneriyor "
                   "(MP3/AAC'ye çevrilirken taşma olmasın).")
    return out


# ---------------------------------------------------------------- spektrum analizi
def _ms(x):
    import numpy as np
    x = np.asarray(x, dtype="float64")
    if x.ndim == 1:
        x = np.stack([x, x], axis=1)
    if x.shape[1] == 1:
        x = np.repeat(x, 2, axis=1)
    return (x[:, 0] + x[:, 1]) * 0.5, (x[:, 0] - x[:, 1]) * 0.5


def freqs(sr: int = SR):
    import numpy as np
    return np.fft.rfftfreq(NFFT, 1.0 / sr)


def loud_segments(m, s, sr: int = SR, seg: float = SEG_SEC, frac: float = LOUD_FRAC) -> list[tuple[int, int]]:
    """RMS'i (M+S enerjisi) en yuksek %frac'lik (en az 3) seg sn'lik dilimler (sirali). Kisa sinyalde tamami."""
    import numpy as np
    n = len(m)
    L = int(seg * sr)
    if n <= L or L <= 0:
        return [(0, n)]
    k = n // L
    e = (m[:k * L] ** 2 + s[:k * L] ** 2).reshape(k, L).mean(axis=1)
    cnt = max(min(k, 3), int(math.ceil(k * frac)))      # kisa dosyada en az 3 dilim (tek dilim gurultulu tahmin)
    idx = np.sort(np.argsort(-e, kind="stable")[:cnt])
    return [(int(i) * L, int(i + 1) * L) for i in idx]


def avg_spectrum(sig, segs: list[tuple[int, int]]):
    """Welch: secili dilimlerde Hann pencereli FFT genliklerinin ortalamasi (NFFT/2+1)."""
    import numpy as np
    hop = NFFT // 2
    starts = []
    for a, b in segs:
        if b - a >= NFFT:
            starts.extend(range(a, b - NFFT + 1, hop))
        elif b - a > 0:
            starts.append(a)
    if not starts:
        return np.zeros(NFFT // 2 + 1)
    if len(starts) > MAX_FRAMES:
        sel = np.linspace(0, len(starts) - 1, MAX_FRAMES).round().astype(int)
        starts = [starts[i] for i in sel]
    win = np.hanning(NFFT)
    acc = np.zeros(NFFT // 2 + 1)
    for i in range(0, len(starts), 128):
        fr = []
        for s0 in starts[i:i + 128]:
            f = sig[s0:s0 + NFFT]
            if len(f) < NFFT:
                f = np.concatenate([f, np.zeros(NFFT - len(f))])
            fr.append(f)
        acc += np.abs(np.fft.rfft(np.stack(fr) * win, axis=1)).sum(axis=0)
    return acc / len(starts)


def analyze_signal(x, sr: int = SR) -> dict[str, Any]:
    """(N,2) -> {m, s (genlik spektrumlari), lufs, bands, duration}."""
    import numpy as np
    from app.core import beat_analysis as ba, beat_reference
    m, s = _ms(x)
    segs = loud_segments(m, s, sr)
    lu = ba.loudness(np.asarray(x, dtype="float32")).get("integrated") if len(m) else None
    return {"m": avg_spectrum(m, segs), "s": avg_spectrum(s, segs), "lufs": lu,
            "bands": beat_reference.band_profile(x, sr) if len(m) else {}, "duration": round(len(m) / sr, 3)}


# ---------------------------------------------------------------- esleme egrisi
def smooth_log(r, f, oct_: float = SMOOTH_OCT):
    """Log-frekansta kutu yumusatma (genislik oct_ oktav). r ve f ayni boy (f artan, f[0]=0)."""
    import numpy as np
    r = np.asarray(r, dtype="float64")
    cs = np.concatenate([[0.0], np.cumsum(r)])
    half = 2.0 ** (oct_ / 2.0)
    ff = np.maximum(f, f[1] if len(f) > 1 else 1.0)
    lo = np.searchsorted(f, ff / half, side="left")
    hi = np.searchsorted(f, ff * half, side="right")
    hi = np.maximum(hi, lo + 1)
    out = (cs[hi] - cs[lo]) / (hi - lo)
    out[0] = out[1] if len(out) > 1 else out[0]
    return out


def ratio_curve(ref_spec, mix_spec, f, limit: float = MATCH_LIMIT_DB):
    """ref/miks genlik orani (dB) -> duzey farki cikarilmis, yumusatilmis, sinirli, kenarlari sabit egri."""
    import numpy as np
    ref = np.asarray(ref_spec, dtype="float64")
    mix = np.asarray(mix_spec, dtype="float64")
    eps = max(float(np.max(ref)), float(np.max(mix)), 1e-20) * 1e-6
    r = 20.0 * np.log10((ref + eps) / (mix + eps))
    band = (f >= F_LO) & (f <= F_HI)
    if not band.any():
        return np.zeros_like(r)
    # duzey farki: 40 Hz - 16 kHz arasinda log-frekansta esit aralikli orneklerin medyani (her oktav esit agirlik)
    lf = np.geomspace(40.0, 16000.0, 96)
    off = float(np.median(np.interp(lf, f, r)))
    r = smooth_log(r - off, f)
    r = np.clip(r, -limit, limit)
    i_lo = int(np.argmax(f >= F_LO))
    i_hi = int(np.nonzero(f <= F_HI)[0][-1])
    r[:i_lo] = min(float(r[i_lo]), 0.0)        # 20 Hz alti / 18 kHz ustu: sabit, yalniz kisma (ugultu/hisirti acilmaz)
    r[i_hi + 1:] = min(float(r[i_hi]), 0.0)
    return r


def _silent(spec, other) -> bool:
    import numpy as np
    return float(np.sum(np.asarray(spec) ** 2)) < 1e-6 * max(float(np.sum(np.asarray(other) ** 2)), 1e-30)


def match_curves(mix_an: dict[str, Any], ref_an: dict[str, Any], amount: float = 100.0, sr: int = SR):
    """(orta egri dB, yan egri dB) analiz izgarasinda. amount 0 -> duz. Yan kanal biri sessizse duz."""
    import numpy as np
    f = freqs(sr)
    a = max(0.0, min(100.0, float(amount))) / 100.0
    gm = ratio_curve(ref_an["m"], mix_an["m"], f, MATCH_LIMIT_DB) * a
    if _silent(ref_an["s"], ref_an["m"]) or _silent(mix_an["s"], mix_an["m"]):
        gs = np.zeros_like(gm)
    else:
        gs = ratio_curve(ref_an["s"], mix_an["s"], f, SIDE_LIMIT_DB) * a
    return gm, gs


def tone_curve(tone: str, sr: int = SR):
    """Ton egrisi (dB) analiz izgarasinda: raf (logistik, ~1 oktav gecis) ve can (log-frekans Gauss) toplami."""
    import numpy as np
    f = freqs(sr)
    lf = np.log2(np.maximum(f, 1.0))
    out = np.zeros_like(f)
    for item in TONES.get(tone, TONES["notr"])["curve"]:
        kind, fc, g = item[0], float(item[1]), float(item[2])
        x = lf - math.log2(fc)
        if kind == "high":
            out += g / (1.0 + 2.0 ** (-2.0 * x * 2.0))
        elif kind == "low":
            out += g / (1.0 + 2.0 ** (2.0 * x * 2.0))
        else:
            bw = float(item[3]) if len(item) > 3 else 1.0
            out += g * np.exp(-0.5 * (x / bw) ** 2)
    return out


def width_curve(width: float, sr: int = SR):
    """Yan kanal egrisi (dB): genislik 50 = 0 dB; 0..100 -> -6..+4 dB; 120 Hz altinda yan kanal kisilir (bas mono)."""
    import numpy as np
    f = freqs(sr)
    w = max(0.0, min(100.0, float(width)))
    g = (w - 50.0) / 50.0 * (4.0 if w >= 50 else 6.0)
    x = np.log2(np.maximum(f, 1.0)) - math.log2(BASS_MONO_HZ)
    bass = -12.0 / (1.0 + 2.0 ** (4.0 * x))          # 120 Hz'de -6 dB, 60 Hz'de ~-11 dB, 240 Hz'de ~-0.7 dB
    return g + bass


# ---------------------------------------------------------------- dogrusal fazli FIR
def design_fir(gain_db, sr: int = SR, taps: int = FIR_TAPS):
    """Analiz izgarasindaki kazanc egrisi (dB) -> simetrik (dogrusal fazli) FIR. Gecikme = taps // 2."""
    import numpy as np
    f = freqs(sr)
    fd = np.fft.rfftfreq(FIR_GRID, 1.0 / sr)
    mag = 10.0 ** (np.interp(fd, f, np.asarray(gain_db, dtype="float64")) / 20.0)
    h = np.fft.irfft(mag, FIR_GRID)                  # sifir fazli (dairesel simetrik)
    h = np.roll(h, taps // 2)[:taps] * np.hanning(taps + 2)[1:-1]
    return h


def fir_apply(x, h):
    """(N,) ya da (N,C) * FIR (overlap-add, numpy FFT). Gecikme (len(h)//2) telafi edilir: cikti boyu = girdi."""
    import numpy as np
    x = np.asarray(x, dtype="float64")
    one = x.ndim == 1
    if one:
        x = x[:, None]
    n, taps = len(x), len(h)
    d = taps // 2
    if n == 0:
        return x[:, 0] if one else x
    L = 1 << 16
    nfft = 1 << (L + taps - 1 - 1).bit_length()
    H = np.fft.rfft(h, nfft)
    y = np.zeros((n + taps - 1, x.shape[1]))
    for s in range(0, n, L):
        blk = x[s:s + L]
        Y = np.fft.irfft(np.fft.rfft(blk, nfft, axis=0) * H[:, None], nfft, axis=0)
        m = len(blk) + taps - 1
        y[s:s + m] += Y[:m]
    y = y[d:d + n]
    return y[:, 0] if one else y


def _flat(c) -> bool:
    import numpy as np
    return c is None or float(np.max(np.abs(c))) < 0.01


def apply_ms_eq(x, gm, gs, sr: int = SR):
    """Orta/yan egrileri (dB) uygulanmis (N,2). Duz egri dokunulmaz (birebir)."""
    import numpy as np
    if _flat(gm) and _flat(gs):
        return np.asarray(x, dtype="float32")
    m, s = _ms(x)
    if not _flat(gm):
        m = fir_apply(m, design_fir(gm, sr))
    if not _flat(gs):
        s = fir_apply(s, design_fir(gs, sr))
    return np.stack([m + s, m - s], axis=1).astype("float32")


# ---------------------------------------------------------------- glue (bus kompresoru)
GLUE_RATIO = 2.0
GLUE_ATTACK = 0.030
GLUE_RELEASE = 0.150
GLUE_MAX_GR = 3.0


def glue_threshold(x, glue: float, sr: int = SR) -> float | None:
    """Esik (dBFS): yuksek bolumlerde (%95'lik RMS) kazanc azaltma ~ glue/100*3 dB olacak sekilde."""
    import numpy as np
    gr = max(0.0, min(100.0, float(glue))) / 100.0 * GLUE_MAX_GR
    if gr <= 0.0:
        return None
    lv = _rms_db_blocks(x, sr, 0.05)
    lv = lv[lv > -70.0]
    if not len(lv):
        return None
    p95 = float(np.percentile(lv, 95))
    return p95 - gr / (1.0 - 1.0 / GLUE_RATIO)


def _rms_db_blocks(x, sr: int, block: float):
    import numpy as np
    x = np.asarray(x, dtype="float64")
    p = (x ** 2).mean(axis=1) if x.ndim == 2 else x ** 2
    b = max(1, int(block * sr))
    k = len(p) // b
    if k == 0:
        return np.array([10 * math.log10(max(float(p.mean()) if len(p) else 0.0, 1e-20))])
    return 10.0 * np.log10(np.maximum(p[:k * b].reshape(k, b).mean(axis=1), 1e-20))


def glue_np(x, thr_db: float, sr: int = SR):
    """Stereo bagli RMS kompresor (numpy): 1 ms bloklarda guc, atak/birakma tek kutuplu, kazanc orneklere enterpole."""
    import numpy as np
    x = np.asarray(x, dtype="float32")
    blk = max(1, int(round(sr * 0.001)))
    p = (x.astype("float64") ** 2).mean(axis=1)
    k = int(math.ceil(len(p) / blk))
    pad = np.concatenate([p, np.zeros(k * blk - len(p))])
    pw = pad.reshape(k, blk).mean(axis=1)
    # RMS dedektoru (10 ms) -> dB
    lvl = 10.0 * np.log10(np.maximum(_ema(pw, 10.0), 1e-20))
    want = np.where(lvl > thr_db, (lvl - thr_db) * (1.0 - 1.0 / GLUE_RATIO), 0.0)   # istenen azaltma (dB)
    ca = math.exp(-1.0 / (GLUE_ATTACK * 1000.0))
    cr = math.exp(-1.0 / (GLUE_RELEASE * 1000.0))
    gr = np.empty(k)
    g = 0.0
    for i in range(k):                                 # ~1000 adim/sn: 4 dk icin ~240 bin adim
        w = want[i]
        c = ca if w > g else cr
        g = c * g + (1.0 - c) * w
        gr[i] = g
    t_blk = (np.arange(k) + 0.5) * blk
    gain = 10.0 ** (-np.interp(np.arange(len(x)), t_blk, gr) / 20.0)
    return (x * gain[:, None].astype("float32")).astype("float32")


def _ema(p, n_blocks: float):
    import numpy as np
    a = math.exp(-1.0 / max(1.0, n_blocks))
    out = np.empty_like(p)
    acc = float(p[0]) if len(p) else 0.0
    # kucuk dongu: lfilter yok (scipy yok); 1 ms bloklar oldugu icin hizli
    for i in range(len(p)):
        acc = a * acc + (1.0 - a) * p[i]
        out[i] = acc
    return out


def glue_apply(x, thr_db: float, sr: int = SR):
    """pedalboard varsa Compressor (oran 2, atak 30 ms, birakma 150 ms), yoksa numpy RMS kompresor."""
    import numpy as np
    from app.core import beat_fx
    pb = beat_fx.pedalboard_module()
    if pb is not None and hasattr(pb, "Compressor") and hasattr(pb, "Pedalboard"):
        try:
            board = pb.Pedalboard([pb.Compressor(threshold_db=float(thr_db), ratio=GLUE_RATIO,
                                                 attack_ms=GLUE_ATTACK * 1000.0, release_ms=GLUE_RELEASE * 1000.0)])
            y = np.asarray(board(np.ascontiguousarray(np.asarray(x, dtype="float32").T), sr), dtype="float32").T
            if y.shape == np.shape(x):
                return y, "pedalboard"
        except Exception:
            log.debug("glue: pedalboard Compressor kullanilamadi", exc_info=True)
    return glue_np(x, thr_db, sr), "numpy"


# ---------------------------------------------------------------- referans analizi (onbellekli)
def cache_dir() -> Path:
    from app import paths
    d = Path(paths.DATA_DIR) / "beat_master"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _file_key(path: str, start: float) -> str:
    st = os.stat(path)
    raw = f"{os.path.abspath(path)}|{st.st_size}|{st.st_mtime_ns}|{float(start):.3f}|{CACHE_VER}|{NFFT}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def ref_analysis(path: str, start: float = 0.0) -> dict[str, Any]:
    """Referans dosyasi analizi (M/S spektrumu, LUFS, bantlar). DATA_DIR/beat_master/<sha>.json'da onbellekli."""
    import numpy as np
    if not path or not os.path.isfile(path):
        raise FileNotFoundError(path or "referans yok")
    fp = cache_dir() / f"{_file_key(path, start)}.json"
    if fp.is_file():
        try:
            d = json.loads(fp.read_text("utf-8"))
            d["m"] = np.asarray(d["m"], dtype="float64")
            d["s"] = np.asarray(d["s"], dtype="float64")
            d["cached"] = True
            return d
        except (OSError, ValueError, KeyError):
            log.debug("referans onbellegi bozuk, yeniden", exc_info=True)
    from app.core import beat_studio
    x, _ = beat_studio._read_audio_np(path, SR)
    s0 = max(0, int(round(float(start or 0.0) * SR)))
    if s0 < len(x):
        x = x[s0:]
    an = analyze_signal(x, SR)
    out = {"path": os.path.abspath(path), "start": float(start or 0.0), "lufs": an["lufs"], "bands": an["bands"],
           "duration": an["duration"], "m": an["m"], "s": an["s"]}
    try:
        tmp = fp.with_name(fp.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps({**out, "m": [round(float(v), 9) for v in an["m"]],
                                   "s": [round(float(v), 9) for v in an["s"]], "t": time.time()}), "utf-8")
        os.replace(tmp, fp)
        # en fazla 64 analiz tutulur
        olds = sorted(cache_dir().glob("*.json"), key=lambda p: p.stat().st_mtime)
        for o in olds[:-64]:
            o.unlink(missing_ok=True)
    except OSError:
        log.debug("referans onbellegi yazilamadi", exc_info=True)
    out["cached"] = False
    return out


def resolve_ref(cfg: dict[str, Any], proj: dict[str, Any] | None = None) -> tuple[str, float]:
    """Master referansi: ayardaki ref_path, yoksa projenin A/B referansi (beat_reference alani)."""
    c = normalize(cfg)
    if c["ref_path"]:
        return c["ref_path"], c["ref_start"]
    ref = (proj or {}).get("reference") if isinstance((proj or {}).get("reference"), dict) else {}
    return str(ref.get("path") or (proj or {}).get("reference_path") or ""), float(ref.get("start") or 0.0)


# ---------------------------------------------------------------- zincir
def plan(mix, cfg: dict[str, Any], proj: dict[str, Any] | None = None, sr: int = SR) -> dict[str, Any]:
    """Miks + ayar -> sabit (deterministik) zincir: {gm, gs, glue_thr, width_gs, target, ceiling, ...}.
    Alternatif surumler (enstrumantal/akapella/canli) ayni plani kullanir (tutarlilik kurali)."""
    import numpy as np
    c = normalize(cfg)
    pl: dict[str, Any] = {"cfg": c, "target": c["target_lufs"], "ceiling": c["ceiling_db"], "gm": None, "gs": None,
                          "glue_thr": None, "width_gs": None, "stages": [], "notes": [], "ref": None}
    color = (not c["bypass"]) and c["mode"] != "platform"
    if not color:
        return pl
    f = freqs(sr)
    gm = np.zeros_like(f)
    gs = np.zeros_like(f)
    if c["mode"] == "reference":
        rp, rs = resolve_ref(c, proj)
        if not rp or not os.path.isfile(rp):
            pl["notes"].append("Referans dosyası yok/erişilemiyor — referans eşleme atlandı.")
        else:
            ra = ref_analysis(rp, rs)
            ma = analyze_signal(mix, sr)
            mgm, mgs = match_curves(ma, ra, c["amount"], sr)
            gm += mgm
            gs += mgs
            pl["ref"] = {"path": rp, "start": rs, "lufs": ra.get("lufs"), "bands": ra.get("bands"),
                         "mix_bands": ma.get("bands"), "cached": ra.get("cached", False)}
            if c["amount"] > 0:
                pl["stages"].append("referans EQ")
            if c["level"] == "reference" and ra.get("lufs") is not None:
                pl["target"] = round(max(-30.0, min(-6.0, float(ra["lufs"]))), 2)
                pl["notes"].append(f"Seviye referans kadar: {pl['target']:g} LUFS (platformlar kısabilir).")
    if c["tone"] != "notr":
        t = tone_curve(c["tone"], sr)
        gm += t
        gs += t
        pl["stages"].append(f"ton {TONES[c['tone']]['name']}")
    pl["gm"] = None if _flat(gm) else gm
    pl["gs"] = None if _flat(gs) else gs
    if c["glue"] > 0:
        pre = apply_ms_eq(mix, pl["gm"], pl["gs"], sr)
        thr = glue_threshold(pre, c["glue"], sr)
        if thr is not None:
            pl["glue_thr"] = round(float(thr), 3)
            pl["stages"].append(f"glue %{c['glue']:g}")
    if abs(c["width"] - 50.0) > 0.01:
        pl["width_gs"] = width_curve(c["width"], sr)
        pl["stages"].append(f"genişlik %{c['width']:g}")
    return pl


def color(x, pl: dict[str, Any], sr: int = SR, info: dict[str, Any] | None = None):
    """Planin renk adimlari (EQ -> glue -> genislik); seviye/sinirlayici YOK."""
    info = {} if info is None else info
    y = apply_ms_eq(x, pl.get("gm"), pl.get("gs"), sr)
    if pl.get("glue_thr") is not None:
        y, eng = glue_apply(y, pl["glue_thr"], sr)
        info["glue_engine"] = eng
    if pl.get("width_gs") is not None:
        y = apply_ms_eq(y, None, pl["width_gs"], sr)
    return y


def process(mix, cfg: dict[str, Any] | None = None, proj: dict[str, Any] | None = None, sr: int = SR,
            info: dict[str, Any] | None = None, target: float | None = None):
    """Tam master: renk + master_to_target_ex. Dondurur (out, plan); plan['gain'] = uygulanan seviye kazanci.
    target verilirse hedef LUFS'i ezer (eski cagiranlar; >= 0 = LUFS dengelemesi kapali, yalniz tavan)."""
    from app.core import beat_studio
    info = {} if info is None else info
    pl = plan(mix, cfg or {}, proj, sr)
    if target is not None:
        pl["target"] = float(target)
    y = color(mix, pl, sr, info)
    out, g = beat_studio.master_to_target_ex(y, sr, pl["target"], pl["ceiling"], solve=True)
    pl["gain"] = float(g["gain"])
    pl["limited"] = bool(g["limited"])
    pl["lim"] = list(g.get("lim") or [120.0, 5.0])      # alternatif surumler ayni sinirlayici ayariyla
    return out, pl


def apply_fixed(x, pl: dict[str, Any], gain: float, sr: int = SR):
    """Alternatif surum: ayni renk + AYNI sabit kazanc; yalniz sinirlayici tavani korur (yeniden normalize yok)."""
    import numpy as np
    from app.core import beat_analysis as ba, beat_fx
    y = color(x, pl, sr) * np.float32(gain)
    c = float(pl["ceiling"])
    if not len(y) or float(np.max(np.abs(y))) < 1e-9:
        return y.astype("float32")
    tp = ba.true_peak_db(y)
    if tp > c:
        rel, look = (pl.get("lim") or [120.0, 5.0])[:2]
        y = beat_fx.np_limiter(y, sr, c - 0.15, float(rel), float(look))
        tp = ba.true_peak_db(y)
        if tp > c:
            y = y * np.float32(10.0 ** ((c - 0.05 - tp) / 20.0))
    return y.astype("float32")


# ---------------------------------------------------------------- olcum + rapor
def lra(x, sr: int = SR) -> float | None:
    """Loudness range (EBU Tech 3342): 3 sn kisa donem LUFS (10 Hz), mutlak kapi -70, goreli kapi -20 LU,
    %10-%95 araligi."""
    import numpy as np
    from app.core import beat_analysis as ba
    x = np.asarray(x, dtype="float64")
    if x.ndim == 1:
        x = x[:, None]
    if len(x) < int(3.0 * SR):
        return None
    p = ba._block_powers(ba.k_weight(x), 3.0, 0.1)
    if not len(p):
        return None
    lk = -0.691 + 10.0 * np.log10(np.maximum(p, 1e-20))
    g = lk > -70.0
    if not g.any():
        return None
    rel = -0.691 + 10.0 * math.log10(float(np.mean(p[g]))) - 20.0
    v = lk[g & (lk > rel)]
    if len(v) < 2:
        return 0.0
    return round(float(np.percentile(v, 95) - np.percentile(v, 10)), 2)


def predict(lufs: float | None, tp: float | None) -> list[dict[str, Any]]:
    """Her platform icin tahmini seviye degisikligi ve Turkce cumle."""
    out = []
    for pid in PREDICT_IDS:
        p = _PBY[pid]
        if lufs is None:
            out.append({"id": pid, "name": p["name"], "change_db": None, "text": f"{p['name']}: ölçülemedi."})
            continue
        need = float(p["lufs"]) - float(lufs)
        change = need
        if need < -0.1:
            text = f"{p['name']} bunu {abs(need):.1f} dB kısar."
        elif need > 0.1:
            if p["up"]:
                room = (-1.0 - float(tp)) if tp is not None else need
                change = max(0.0, min(need, room))
                if change + 0.1 < need:
                    text = (f"{p['name']} +{need:.1f} dB açmak ister ama tepe payı yüzünden yalnız +{change:.1f} dB "
                            f"açabilir (parça {need - change:.1f} dB sessiz kalır).")
                else:
                    text = f"{p['name']} +{need:.1f} dB açar."
            else:
                change = 0.0
                text = f"{p['name']} sessiz parçayı açmaz: parça diğerlerinden {need:.1f} dB sessiz kalır."
        else:
            change = 0.0
            text = f"{p['name']} dokunmaz (hedefte)."
        out.append({"id": pid, "name": p["name"], "target": p["lufs"], "change_db": round(change, 2), "text": text})
    return out


def report(x, sr: int = SR, cfg: dict[str, Any] | None = None, pl: dict[str, Any] | None = None,
           before=None) -> dict[str, Any]:
    """Master'li miks raporu: LUFS, gercek tepe, LRA, PLR, platform tahminleri, (referans modunda) bant farki."""
    import numpy as np
    from app.core import beat_analysis as ba, beat_reference
    x = np.asarray(x, dtype="float32")
    lu = ba.loudness(x).get("integrated") if len(x) else None
    tp = ba.true_peak_db(x) if len(x) else None
    r: dict[str, Any] = {"lufs": lu, "true_peak_db": round(tp, 2) if tp is not None else None, "lra": lra(x, sr),
                         "plr": round(tp - lu, 2) if (tp is not None and lu is not None) else None,
                         "duration": round(len(x) / sr, 2), "platforms": predict(lu, tp)}
    if cfg is not None:
        c = normalize(cfg)
        r["settings"] = c
        r["summary"] = describe(c)
        r["advice"] = advice(c)
    if pl is not None:
        r["stages"] = list(pl.get("stages") or [])
        r["notes"] = list(pl.get("notes") or [])
        r["gain_db"] = round(20.0 * math.log10(max(float(pl.get("gain") or 1.0), 1e-9)), 2)
        ref = pl.get("ref")
        if ref and ref.get("bands"):
            after = beat_reference.band_profile(x, sr)
            r["reference"] = {"path": ref["path"], "ref_lufs": ref.get("lufs"),
                              "before": beat_reference.compare_spectra(ref["bands"], ref.get("mix_bands") or {}, top=5),
                              "after": beat_reference.compare_spectra(ref["bands"], after, top=5),
                              "bands_ref": ref["bands"], "bands_before": ref.get("mix_bands"), "bands_after": after}
    return r


# ---------------------------------------------------------------- onizleme (disk onbellekli)
PREVIEW_DUR = 20.0
_PREV_KEEP = 6


def preview_dir() -> Path:
    d = cache_dir() / "preview"
    d.mkdir(parents=True, exist_ok=True)
    return d


def proj_sig(proj: dict[str, Any], cfg: dict[str, Any]) -> str:
    """Duyulan miksi ve master'i etkileyen her sey (kanallar, bus'lar, BPM, master ayari, referans dosyasi)."""
    from app.core import beat_studio
    c = normalize(cfg)
    rp, rs = resolve_ref(c, proj) if c["mode"] == "reference" else ("", 0.0)
    files = sorted({str(cl.get("path") or "") for t in proj.get("tracks") or [] for cl in t.get("clips") or []}
                   | {str((cl.get("clean") or {}).get("file") or "") for t in proj.get("tracks") or []
                      for cl in t.get("clips") or [] if isinstance(cl.get("clean"), dict)})
    raw = json.dumps({"t": proj.get("tracks") or [], "b": proj.get("buses") or [], "bpm": proj.get("bpm"),
                      "m": c, "ref": [rp, rs, beat_studio._file_sig(rp) if rp else None],
                      "f": [beat_studio._file_sig(p) for p in files if p], "v": CACHE_VER},
                     sort_keys=True, default=str)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def loudest_window(x, dur: float = PREVIEW_DUR, sr: int = SR) -> float:
    """En yuksek kisa donem enerjili dur sn'lik pencerenin baslangici (sn)."""
    import numpy as np
    n = len(x)
    w = int(dur * sr)
    if n <= w:
        return 0.0
    p = (np.asarray(x, dtype="float64") ** 2).mean(axis=1)
    b = sr // 10
    k = n // b
    e = p[:k * b].reshape(k, b).sum(axis=1)
    cs = np.concatenate([[0.0], np.cumsum(e)])
    wb = w // b
    if k <= wb:
        return 0.0
    tot = cs[wb:] - cs[:-wb]
    return round(float(np.argmax(tot)) * b / sr, 2)


def render_full(proj: dict[str, Any], cfg: dict[str, Any] | None = None, sr: int = SR,
                info: dict[str, Any] | None = None) -> dict[str, Any]:
    """Tam miks + master (disk onbellekli; ayni imza tekrar render edilmez). Dondurur {raw, mst, plan, key}."""
    import numpy as np
    from app.core import beat_studio
    c = normalize(cfg if cfg is not None else proj.get("master"))
    key = proj_sig(proj, c)
    d = preview_dir()
    fr, fm, fj = d / f"{key}_raw.wav", d / f"{key}_mst.wav", d / f"{key}.json"
    if fr.is_file() and fm.is_file() and fj.is_file():
        try:
            meta = json.loads(fj.read_text("utf-8"))
            raw, _ = beat_studio._read_audio_np(str(fr), sr)
            mst, _ = beat_studio._read_audio_np(str(fm), sr)
            for f in (fr, fm, fj):
                os.utime(f, None)
            return {"raw": raw, "mst": mst, "plan": meta.get("plan") or {}, "key": key, "cached": True,
                    "raw_scale": float(meta.get("raw_scale") or 1.0)}
        except (OSError, ValueError, RuntimeError):
            log.debug("master onizleme onbellegi okunamadi", exc_info=True)
    info = {} if info is None else info
    mix = beat_studio.mix_array(proj, sr, info, str(proj.get("id") or ""))
    if mix is None:
        raise ValueError("no_playable_tracks")
    mst, pl = process(mix, c, proj, sr, info)
    # ham miks 24-bit WAV'a kirpilmadan yazilsin diye olceklenir (olcek meta'da; A/B seviye eslemesi zaten yapilir)
    pk = float(np.max(np.abs(mix))) if len(mix) else 0.0
    scale = 0.98 / pk if pk > 0.98 else 1.0
    meta_plan = {"stages": pl.get("stages"), "notes": pl.get("notes"), "target": pl.get("target"),
                 "ceiling": pl.get("ceiling"), "gain": pl.get("gain"), "limited": pl.get("limited"), "lim": pl.get("lim"),
                 "ref": {k: v for k, v in (pl.get("ref") or {}).items()} if pl.get("ref") else None}
    try:
        beat_studio._write_wav_np(str(fr), mix * scale, sr)
        beat_studio._write_wav_np(str(fm), mst, sr)
        fj.write_text(json.dumps({"plan": meta_plan, "raw_scale": scale, "t": time.time()}, default=str), "utf-8")
        groups = sorted(d.glob("*.json"), key=lambda p: p.stat().st_mtime)
        for g in groups[:-_PREV_KEEP]:
            for f in (g, g.with_name(g.stem + "_raw.wav"), g.with_name(g.stem + "_mst.wav")):
                f.unlink(missing_ok=True)
    except (OSError, RuntimeError):
        log.debug("master onizleme onbellegi yazilamadi", exc_info=True)
    return {"raw": mix, "mst": mst, "plan": meta_plan, "key": key, "cached": False, "raw_scale": 1.0, "full_plan": pl}


def preview(proj: dict[str, Any], start: float = -1.0, dur: float = PREVIEW_DUR, cfg: dict[str, Any] | None = None,
            sr: int = SR) -> dict[str, Any]:
    """A/B onizleme: master'siz / master'li / referans pencereleri, ENTEGRE seviyeleri esitlenmis (master'li
    tam sarkinin LUFS'una). start < 0: master'li miksin en yuksek dur sn'si. Dondurur yollar + kazanclar + rapor."""
    import numpy as np
    from app.core import beat_analysis as ba, beat_studio
    c = normalize(cfg if cfg is not None else proj.get("master"))
    full = render_full(proj, c, sr)
    raw, mst = full["raw"], full["mst"]
    dur = max(3.0, min(60.0, float(dur or PREVIEW_DUR)))
    t0 = loudest_window(mst, dur, sr) if start is None or float(start) < 0 else max(0.0, float(start))
    a, b = int(t0 * sr), int((t0 + dur) * sr)
    if a >= len(mst):
        a, b = max(0, len(mst) - int(dur * sr)), len(mst)
        t0 = a / sr
    l_m = ba.loudness(mst).get("integrated")
    l_r = ba.loudness(raw).get("integrated")
    g_raw = (float(l_m) - float(l_r)) if (l_m is not None and l_r is not None) else 0.0
    d = preview_dir()
    tag = f"{full['key']}_{int(t0 * 1000)}_{int(dur * 1000)}"
    p_m, p_r = d / f"w_{tag}_m.wav", d / f"w_{tag}_r.wav"
    seg_r = raw[a:b] * np.float32(10.0 ** (g_raw / 20.0))
    pk = float(np.max(np.abs(seg_r))) if len(seg_r) else 0.0
    if pk > 0.999:                       # seviye esitleme tasirdiysa: yalniz bu pencereyi kis (bilgi olarak doner)
        seg_r = seg_r * np.float32(0.98 / pk)
        g_raw += 20.0 * math.log10(0.98 / pk)
    beat_studio._write_wav_np(str(p_m), mst[a:b], sr)
    beat_studio._write_wav_np(str(p_r), seg_r, sr)
    out: dict[str, Any] = {"ok": True, "start": round(t0, 2), "dur": round((b - a) / sr, 2), "master_path": str(p_m),
                           "raw_path": str(p_r), "raw_gain_db": round(g_raw, 2), "cached": full["cached"],
                           "plan": full["plan"]}
    rp, rs = resolve_ref(c, proj)
    if rp and os.path.isfile(rp):
        try:
            ref, _ = beat_studio._read_audio_np(rp, sr)
            s0 = int(max(0.0, rs) * sr)
            ref = ref[s0:] if s0 < len(ref) else ref
            l_ref = ba.loudness(ref).get("integrated")
            g_ref = (float(l_m) - float(l_ref)) if (l_m is not None and l_ref is not None) else 0.0
            rt = loudest_window(ref, dur, sr)
            seg = ref[int(rt * sr):int((rt + dur) * sr)] * np.float32(10.0 ** (g_ref / 20.0))
            pk = float(np.max(np.abs(seg))) if len(seg) else 0.0
            if pk > 0.999:
                seg = seg * np.float32(0.98 / pk)
                g_ref += 20.0 * math.log10(0.98 / pk)
            p_ref = d / f"w_{tag}_ref.wav"
            beat_studio._write_wav_np(str(p_ref), seg, sr)
            out.update(ref_path=str(p_ref), ref_gain_db=round(g_ref, 2), ref_start=round(rt, 2))
        except Exception:
            log.debug("referans onizleme penceresi yapilamadi", exc_info=True)
    olds = sorted(d.glob("w_*.wav"), key=lambda p: p.stat().st_mtime)
    for o in olds[:-18]:
        o.unlink(missing_ok=True)
    pl = full.get("full_plan") or dict(full["plan"] or {})
    out["report"] = report(mst, sr, c, pl)
    return out
