"""Kami Beat B5b: "Bu sarkidaki vokal gibi".

Akis: referans sarki -> vokal ayirma (kami_beat.separate_stems / UVR; onbellek DATA_DIR/beat_vocalref/<sha1>/,
ayni dosya tekrar ayrilmaz) -> vokal parmak izi (yalniz vokal aktif bolgelerde, numpy) -> kullanicinin kuru vokali
ve mevcut zincirden gecmis hali icin ayni parmak izi -> farklar hedef ayarlara cevrilir -> beat_style adim yapisiyla
(B2 VST haritasi, yoksa yerlesik) "Referans: <sarki>" adli ozel onayar -> dogrulama dongusu (zincirden gecir, yeniden
olc, onu/sonra mesafe; en fazla 2 tur, deterministik).

Parmak izi olcutleri (her biri icin guven 0..1):
  ton dengesi (1/3 oktav bantlari, spektral merkez, parlaklik 3-8 kHz / 200-800 Hz, govde 150-400, camur 250-500,
  hava 10-16 kHz), sibilans (5-9 kHz tepe orani), dinamik (crest, kisa donem seviye sapmasi, PLR), yanki (kelime
  sonlarindan 50-600 ms sonraki enerji + sonum egimi -> kuru/islak, RT, oda sinifi, kaba on gecikme), delay (dalga
  bicimi otokorelasyonunda 100-1150 ms keskin tepe -> sure, BPM notasi, seviye; zarf otokorelasyonu ritmik hecelerle
  karistigi icin dalga duzeyi kullanildi; yanki dogrusal ongoruyle cikarilip reverb/yogunluk ondan olculur),
  doygunluk (yerel tek/cift harmonik vurgusu + seviyeye bagli parlaklik egimi -> sat_idx, kaba; harmonik/gurultu),
  ton duzeltme sertligi (+-15 cent orani + nota gecis hizi -> dogal/siki/robot),
  genislik/double (L/R korelasyonu, kisa gecikmeli kopya izi).

UVR yoksa ayirma yapilmaz: tam miks uzerinden "kaba tahmin" (vokal bandi agirlikli; acikca daha az guvenilir
etiketli, guvenler dusurulur) ve kurulum yonlendirmesi (aitools "uvr" girdisi; kullanici tiklar).

Dogrulama: pedalboard varsa zincir beat_fx.process ile (tek render yolu), yoksa yerlesik efektlerin numpy
benzetimiyle (yaklasik; raporda belirtilir). Kaynak ses dosyalarina dokunulmaz; sozler degismez."""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import math
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from app import paths

log = logging.getLogger("kami.beat_vocalref")

SR = 48000
CACHE_VER = 1
FP_VER = 1
MAX_ANALYZE_S = 75.0          # parmak izi icin en fazla bu kadar sn aktif vokal (esit aralikli dilimler)
SIM_S = 24.0                  # dogrulama/arama benzetimi kesiti (sn)
EQ_LIMIT_DB = 8.0             # esleme EQ siniri (kaba hata yapma)
EQ_LO_HZ = 100.0              # bunun alti esleme disi (HPF bolgesi)
BANDS = [round(1000.0 * 2.0 ** (k / 3.0), 1) for k in range(-13, 15)]   # 50 Hz .. 16 kHz (1/3 oktav)

_SEP_LOCK = threading.Lock()


def cache_root() -> Path:
    d = paths.DATA_DIR / "beat_vocalref"
    d.mkdir(parents=True, exist_ok=True)
    return d


def file_sha1(path: str) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as fh:
        for blk in iter(lambda: fh.read(1 << 20), b""):
            h.update(blk)
    return h.hexdigest()


def _np():
    import numpy as np
    return np


def _db(x: float, floor: float = -120.0) -> float:
    return 10.0 * math.log10(x) if x > 1e-30 else floor


def _r(x: Any, n: int = 2) -> Any:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return x
    return round(v, n) if math.isfinite(v) else None


# ================================================================ sinyal yardimcilari
def to_stereo(x):
    np = _np()
    x = np.asarray(x, dtype="float32")
    if x.ndim == 1:
        x = np.stack([x, x], axis=1)
    if x.shape[1] == 1:
        x = np.repeat(x, 2, axis=1)
    return np.ascontiguousarray(x[:, :2])


def frame_db(m, sr: int, win_s: float):
    """Pencere RMS'i (dBFS) dizisi (esit, ortusmesiz pencereler)."""
    np = _np()
    w = max(1, int(win_s * sr))
    n = len(m) // w
    if n == 0:
        return np.full(1, -120.0)
    p = (np.asarray(m[:n * w], dtype="float64") ** 2).reshape(n, w).mean(axis=1)
    return 10.0 * np.log10(np.maximum(p, 1e-12))


def active_mask(m, sr: int, win_s: float = 0.02, rel_db: float = 30.0):
    """(maske, esik dB, tepe95 dB). Esik: max(-55, p95 - rel_db)."""
    np = _np()
    e = frame_db(m, sr, win_s)
    p95 = float(np.percentile(e, 95)) if len(e) else -120.0
    thr = max(-55.0, p95 - rel_db)
    return e > thr, thr, p95


def excerpt_active(x, sr: int, max_s: float):
    """Aktif vokal kareleri yeterince olan esit aralikli dilimlerden en fazla max_s sn (kronolojik birlestirme yok:
    dilimler sirali, aralarinda 10 ms capraz gecis)."""
    np = _np()
    x = to_stereo(x)
    n = len(x)
    if n <= int(max_s * sr):
        return x
    L = int(4.0 * sr)
    k = n // L
    m = x.mean(axis=1)
    act, _, _ = active_mask(m, sr)
    per = max(1, len(act) // max(1, k))
    score = np.array([act[i * per:(i + 1) * per].mean() if (i + 1) * per <= len(act) else 0.0 for i in range(k)])
    need = int(max_s // 4.0)
    idx = np.sort(np.argsort(-score, kind="stable")[:need])
    parts = [x[i * L:(i + 1) * L] for i in idx]
    return np.ascontiguousarray(np.concatenate(parts, axis=0)) if parts else x[: int(max_s * sr)]


def _band_energy(P, f, lo: float, hi: float) -> float:
    np = _np()
    sel = (f >= lo) & (f < hi)
    return float(np.sum(P[sel])) if sel.any() else 0.0


def _stft_power(m, sr: int, nfft: int = 4096, hop: int = 2048, frames=None):
    """(frame merkezleri sn, guc spektrumlari (F, nfft/2+1)). frames: secilecek kare baslangiclari."""
    np = _np()
    if len(m) < nfft:
        m = np.concatenate([m, np.zeros(nfft - len(m))])
    starts = np.arange(0, len(m) - nfft + 1, hop) if frames is None else np.asarray(frames, dtype=int)
    win = np.hanning(nfft)
    out = []
    for i in range(0, len(starts), 256):
        fr = np.stack([m[s:s + nfft] for s in starts[i:i + 256]]) * win
        out.append(np.abs(np.fft.rfft(fr, axis=1)) ** 2)
    P = np.concatenate(out, axis=0) if out else np.zeros((0, nfft // 2 + 1))
    return (starts + nfft / 2) / sr, P


# ================================================================ parmak izi
def _tone_metrics(m, sr: int, act, win_s: float) -> dict[str, Any]:
    np = _np()
    nfft, hop = 4096, 2048
    t, P = _stft_power(m, sr, nfft, hop)
    f = np.fft.rfftfreq(nfft, 1.0 / sr)
    fi = np.clip((t / win_s).astype(int), 0, len(act) - 1)
    sel = act[fi] if len(P) else np.zeros(0, dtype=bool)
    if not sel.any():
        return {}
    Pa = P[sel]
    avg = Pa.mean(axis=0)
    tot = _band_energy(avg, f, 60.0, 18000.0) or 1e-30
    bands = []
    for fc in BANDS:
        lo, hi = fc / 2 ** (1 / 6), fc * 2 ** (1 / 6)
        bands.append([fc, round(_db(_band_energy(avg, f, lo, hi) / tot), 2)])
    sel_c = (f >= 80) & (f <= 16000)
    cen = float(np.sum(f[sel_c] * avg[sel_c]) / max(np.sum(avg[sel_c]), 1e-30))
    # sibilans: kare basina 5-9 kHz / toplam orani; tepe = %95'lik
    fr_tot = Pa[:, (f >= 60) & (f < 18000)].sum(axis=1) + 1e-30
    fr_sib = Pa[:, (f >= 5000) & (f < 9000)].sum(axis=1)
    ratio = 10.0 * np.log10(fr_sib / fr_tot + 1e-12)
    return {
        "bands": bands, "centroid_hz": round(cen, 1),
        "bright_db": round(_db(_band_energy(avg, f, 3000, 8000) / max(_band_energy(avg, f, 200, 800), 1e-30)), 2),
        "body_db": round(_db(_band_energy(avg, f, 150, 400) / tot), 2),
        "mud_db": round(_db(_band_energy(avg, f, 250, 500) / tot), 2),
        "air_db": round(_db(_band_energy(avg, f, 10000, 16000) / tot), 2),
        "sib_db": round(float(np.percentile(ratio, 95)), 2),
        "sib_peak_db": round(float(np.percentile(ratio, 95) - np.median(ratio)), 2),
        "frames": int(sel.sum()),
    }


def _dyn_metrics(x, m, sr: int) -> dict[str, Any]:
    np = _np()
    from app.core import beat_analysis as ba
    e50 = frame_db(m, sr, 0.05)
    p95 = float(np.percentile(e50, 95))
    loud = syllable_peaks(m, sr)
    e400 = frame_db(m, sr, 0.4)
    l4 = e400[e400 > float(np.percentile(e400, 95)) - 20.0]
    act, _, _ = active_mask(m, sr, 0.05)
    am = np.repeat(act, int(0.05 * sr))[: len(m)]
    rms = float(np.sqrt(np.mean(np.asarray(m[: len(am)][am], dtype="float64") ** 2))) if am.any() else 0.0
    pk = float(np.max(np.abs(m))) if len(m) else 0.0
    lu = ba.loudness(to_stereo(x)).get("integrated") if len(m) > sr else None
    return {"dyn_db": round(float(np.std(loud)) if len(loud) > 4 else 0.0, 2),
            "st_var_db": round(float(np.std(l4)) if len(l4) > 2 else 0.0, 2),
            "crest_db": round(20.0 * math.log10(pk / rms) if rms > 0 and pk > 0 else 0.0, 2),
            "plr_db": round(20.0 * math.log10(pk) - float(lu), 2) if lu is not None and pk > 0 else None,
            "lufs": None if lu is None else round(float(lu), 2), "loud_db": round(p95, 2)}


def syllable_peaks(m, sr: int):
    """Hece tepeleri (100 ms RMS, 25 ms adim, dB): +-75 ms'nin en buyugu, tepe95 - 20 dB ustunde, aralarinda >= 150 ms
    (kisa pencere kompresor atagindaki gecici tasmayi olcer; 100 ms hece govdesini).
    Kompresyon heceler arasi seviye farkini daraltir; reverb kuyrugu tepeleri pek degistirmez (yogunluk olcutu)."""
    np = _np()
    hop = int(0.025 * sr)
    w = int(0.1 * sr)
    m2 = np.asarray(m, dtype="float64") ** 2
    if len(m2) < w * 4:
        return np.zeros(0)
    cs = np.concatenate([[0.0], np.cumsum(m2)])
    st = np.arange(0, len(m2) - w, hop)
    e = 10.0 * np.log10(np.maximum((cs[st + w] - cs[st]) / w, 1e-12))      # 100 ms RMS, 25 ms adim
    p95 = float(np.percentile(e, 95))
    from numpy.lib.stride_tricks import sliding_window_view
    mx = np.concatenate([np.full(3, np.inf), sliding_window_view(e, 7).max(axis=1), np.full(3, np.inf)])
    idx = np.nonzero((e >= mx) & (e > p95 - 20.0))[0]
    sel, last = [], -99
    for i in idx:
        if i - last >= 6:
            sel.append(i)
            last = i
    return e[sel]


def _offsets(env, hi: float, drop: float = 12.0) -> list[tuple[int, int, float]]:
    """Kelime sonlari (10 ms zarf, dB): son 50 ms'nin tepesi >= hi iken zarf 50 ms icinde tepe - drop altina iner.
    Donus [(kare, bosluk kare, onceki tepe dB)]; bosluk = zarf yeniden tepe - 6 dB ustune cikana kadar (yeni hece;
    tepe - 6'dan zayif delay yankisi bosluk sayilir)."""
    out = []
    n = len(env)
    i = 5
    while i < n - 2:
        pk = float(env[i - 5:i].max())
        if pk >= hi and env[i] < pk - 6.0 and float(env[i:i + 5].min()) <= pk - drop:
            j = i + 1
            mn = float(env[i])
            while j < n and env[j] <= pk - 6.0 and env[j] <= mn + 10.0:   # yeni hece: tepeye yakin ya da ani yukselis
                mn = min(mn, float(env[j]))
                j += 1
            out.append((i, j - i, pk))
            i = max(j, i + 10)
        else:
            i += 1
    return out


def note_lengths(bpm: float) -> dict[str, float]:
    if not bpm or bpm <= 0:
        return {}
    q = 60.0 / float(bpm)
    return {"1/2": 2 * q, "1/4": q, "1/8d": 0.75 * q, "1/8": 0.5 * q, "1/16": 0.25 * q, "1/4d": 1.5 * q}


def nearest_note(sec: float, bpm: float, tol: float = 0.09) -> str:
    best, err = "", 1e9
    for k, v in note_lengths(bpm).items():
        e = abs(sec - v) / v
        if e < err:
            best, err = k, e
    return best if err <= tol else ""


ECHO_MIN_PROM = 0.07
ECHO_MAX_CV = 0.35            # dilimler arasi korelasyon degiskenligi: surekli delay ~0.05, tesaduf ~0.5
ECHO_SR = 8000


def echo_detect(m, sr: int) -> dict[str, Any]:
    """Delay yankisi: dalga bicimi otokorelasyonu (8 kHz, 250-3500 Hz). Yanki sesin birebir kopyasidir -> gecikmede
    keskin tepe; farkli hecelerin ritmik tekrari dalga duzeyinde korele olmaz. |ac| zarfi (10 ms tepe) gecikmenin
    +-40..120 ms halkasinin medyanindan ne kadar yuksek (prom). Tek yanki g icin ac ~ g/(1+g^2) -> seviye."""
    np = _np()
    from app.core import beat_pitch
    y = beat_pitch.decimate_to(np.asarray(m, dtype="float32"), sr, ECHO_SR).astype("float64")
    out = {"prom": 0.0, "raw_prom": 0.0, "cv": None, "ms": None, "level_db": None}
    if len(y) < ECHO_SR * 2:
        return out
    y = y[: ECHO_SR * 60]
    n2 = 1 << (2 * len(y)).bit_length()
    X = np.fft.rfft(y, n2)
    f = np.fft.rfftfreq(n2, 1.0 / ECHO_SR)
    X *= (f > 250) & (f < 3500)
    ac = np.fft.irfft(np.abs(X) ** 2, n2)[: int(1.3 * ECHO_SR)]
    if ac[0] <= 0:
        return out
    a0 = np.abs(ac / ac[0])
    w = int(0.005 * ECHO_SR)
    from numpy.lib.stride_tricks import sliding_window_view
    a = np.concatenate([np.zeros(w), sliding_window_view(a0, 2 * w + 1).max(axis=1), np.zeros(w)])
    r1, r2, loc = int(0.04 * ECHO_SR), int(0.12 * ECHO_SR), int(0.03 * ECHO_SR)
    best, bk = 0.0, 0
    for k in range(int(0.1 * ECHO_SR), int(1.15 * ECHO_SR)):
        if k + r2 >= len(a) or a[k] < a[k - loc:k + loc + 1].max():
            continue
        pr = float(a[k] - np.median(np.concatenate([a[k - r2:k - r1], a[k + r1:k + r2]])))
        if pr > best:
            best, bk = pr, k
    if bk:
        k = bk - w + int(np.argmax(a0[bk - w:bk + w + 1]))
        p = min(0.49, float(a0[k]))
        g = (1.0 - math.sqrt(max(0.0, 1.0 - 4.0 * p * p))) / (2.0 * p) if p > 1e-6 else 0.0
        # tutarlilik: surekli delay her dilimde ayni gecikmede ayni korelasyonu verir; tesadufen ayni notalari
        # tekrarlayan heceler (sentetik ya da sert tune'lu tekrar) dilimden dilime cok degisir
        yb = np.fft.irfft(X, n2)[: len(y)]
        K = int(min(6, len(yb) // int(2.5 * ECHO_SR)))
        cv = 0.0
        if K >= 3:
            Lk = len(yb) // K
            rs = []
            for j in range(K):
                seg = yb[j * Lk:(j + 1) * Lk]
                den = max(float(np.dot(seg, seg)), 1e-20)
                rs.append(max(float(np.dot(seg[dd:], seg[:-dd])) / den for dd in range(max(1, k - 3), k + 4)))
            mu = float(np.mean(rs))
            cv = float(np.std(rs) / mu) if mu > 1e-6 else 9.0
        out = {"prom": best if cv <= ECHO_MAX_CV else 0.0, "raw_prom": best, "cv": round(cv, 3),
               "ms": k / ECHO_SR * 1000.0, "level_db": 20.0 * math.log10(max(g, 1e-6))}
    return out


def _reverb_metrics(m, sr: int) -> dict[str, Any]:
    """Yanki: kelime sonlarindan 50-600 ms sonraki enerji (onceki 100 ms'ye gore) + sonum egimi (10 ms zarf)."""
    np = _np()
    env = frame_db(m, sr, 0.01)
    p95 = float(np.percentile(env, 95))
    floor = float(np.percentile(env, 3))
    offs = [o for o in _offsets(env, max(floor + 20.0, p95 - 18.0)) if o[0] >= 10]
    lin = 10.0 ** (env / 10.0)
    tails, slopes = [], []
    for o, gap, _pk in offs:
        if gap < 15:
            continue
        pre = _db(float(lin[o - 10:o].mean()))
        a, b = o + 5, min(o + 60, o + gap, len(env))
        if b - a < 8:
            continue
        tails.append(_db(float(lin[a:b].mean())) - pre)
        seg = env[o + 5:min(o + 30, o + gap, len(env))]
        tt = np.arange(len(seg)) * 0.01
        ok = seg > floor + 6.0
        if ok.sum() >= 4:
            slopes.append(float(np.polyfit(tt[ok], seg[ok], 1)[0]))
    wet = float(np.median(tails)) if tails else None
    slope = float(np.median(slopes)) if slopes else None
    # -60/egim, kelime sonunun kendi sonumuyle evrisim yuzunden ~1.25x uzun cikar (RT 0.4-2.5 sn sentetik olcum)
    rt = None if slope is None or slope >= -5.0 else max(0.1, min(6.0, -60.0 / slope * 0.8))
    if wet is None:
        cls = ""
    elif wet < -36.0 or rt is None:
        cls = "kuru"
    elif rt < 0.7:
        cls = "kisa_oda"
    elif rt < 1.6:
        cls = "plate"
    else:
        cls = "buyuk_salon"
    # ortalama kuyruk (onceki 100 ms'ye gore, dB): sonraki hece baslayinca o kelime sonunun katkisi kesilir
    L = 120
    acc, cnt = np.zeros(L), np.zeros(L)
    for o, gap, _pk in offs:
        ref_p = max(float(lin[o - 10:o].mean()), 1e-12)
        k = min(L, gap, len(lin) - o)
        acc[:k] += lin[o:o + k] / ref_p
        cnt[:k] += 1
    use = cnt >= max(2, 0.25 * len(offs))
    avg_tail = np.where(use, 10.0 * np.log10(acc / np.maximum(cnt, 1) + 1e-12), np.nan)
    predelay = 0.0
    if use[:12].all():
        k = 2 + int(np.argmax(avg_tail[2:12]))
        if avg_tail[k] > avg_tail[1] + 1.0:
            predelay = k * 10.0
    return {"rev_tail_db": _r(wet), "rev_slope_db_s": _r(slope, 1), "rt_s": _r(rt), "rev_class": cls,
            "predelay_ms": predelay, "offsets": len(tails), "long_gaps": int(sum(1 for o in offs if o[1] >= 45))}


def _space_metrics(m, sr: int, bpm: float) -> dict[str, Any]:
    """Delay (dalga otokorelasyonu) + yanki. Delay bulunursa ilk yanki ters tarakla (y[n] - g*y[n-d]) cikarilip yanki
    temizlenmis sinyalde olculur (yoksa kelime sonuna dusen onceki hecenin yankisi reverb sanilir)."""
    np = _np()
    m = np.asarray(m, dtype="float64")
    dl = echo_detect(m, sr)
    has_delay = bool(dl["prom"] >= ECHO_MIN_PROM)
    note = nearest_note(dl["ms"] / 1000.0, bpm) if has_delay and dl["ms"] else ""
    mc = m
    if has_delay and dl["ms"]:
        d0 = int(round(dl["ms"] / 1000.0 * sr))
        seg = m[: min(len(m), 20 * sr)]
        best, bd = -1e30, d0
        for d in range(max(1, d0 - 12), d0 + 13):        # 48 kHz'de ince gecikme (8 kHz kaba tahminden)
            if d >= len(seg):
                break
            v = float(np.dot(seg[d:], seg[:-d]))
            if v > best:
                best, bd = v, d
        # yanki zinciri (geri beslemeli) icin d, 2d, 3d, 4d gecikmeli dogrusal ongoru (en kucuk kareler): artik =
        # yeni icerik. Dogal sinyalin bu gecikmelerdeki zayif korelasyonu da gider (zararsiz).
        lags = [k * bd for k in (1, 2, 3, 4) if k * bd < len(m) // 2]
        sub = m[: min(len(m), 40 * sr)]
        L0 = max(lags)
        cols = [sub[L0 - lg:len(sub) - lg] for lg in lags]
        tgt = sub[L0:]
        R = np.array([[float(np.dot(ci, cj)) for cj in cols] for ci in cols])
        pv = np.array([float(np.dot(tgt, ci)) for ci in cols])
        try:
            c = np.linalg.solve(R + np.eye(len(lags)) * 1e-9 * max(float(np.trace(R)), 1e-12), pv)
        except np.linalg.LinAlgError:
            c = np.zeros(len(lags))
        mc = m.copy()
        for ck, lg in zip(c, lags):
            mc[lg:] -= ck * m[:-lg]
    out = _reverb_metrics(mc, sr)
    out["_clean"] = mc
    out["delay"] = {"on": has_delay, "ms": _r(dl["ms"], 1) if has_delay else None, "note": note,
                    "level_db": _r(dl["level_db"]) if has_delay else None, "prom": _r(dl["prom"], 3),
                    "raw_prom": _r(dl.get("raw_prom"), 3), "cv": dl.get("cv"), "cand_ms": _r(dl["ms"], 1)}
    return out


def _harm_metrics(m, sr: int, pitch: dict[str, Any]) -> dict[str, Any]:
    """Tek/cift harmonik orani + harmonik/gurultu (perdeli karelerde)."""
    np = _np()
    f0 = np.asarray(pitch.get("f0") or [], dtype="float64")
    conf = np.asarray(pitch.get("conf") or [], dtype="float64")
    hop = float(pitch.get("hop") or 0.005)
    ok = np.nonzero((f0 > 70) & (f0 < 600) & (conf > 0.6))[0]
    nfft = 4096
    if len(ok) < 10:
        sl = level_bright_slope(m, sr)
        return {"odd_even_db": None, "hnr_db": None, "harm_frames": 0, "sat_slope": _r(sl, 3),
                "sat_idx": None if sl is None else _r(10.0 * sl)}
    pick = ok[np.linspace(0, len(ok) - 1, min(240, len(ok))).round().astype(int)]
    win = np.hanning(nfft)
    oe, hn = [], []
    fbin = sr / nfft
    for i in pick:
        c = int(i * hop * sr)
        s0 = c - nfft // 2
        if s0 < 0 or s0 + nfft > len(m):
            continue
        X = np.abs(np.fft.rfft(m[s0:s0 + nfft] * win)) ** 2
        F = float(f0[i])
        amps = []
        hmask = np.zeros(len(X), dtype=bool)
        for k in range(1, 11):
            b = k * F / fbin
            lo, hi = int(b * 0.97) - 1, int(b * 1.03) + 2
            if hi >= len(X):
                break
            amps.append(float(X[lo:hi].max()))
            j = lo + int(np.argmax(X[lo:hi]))
            hmask[max(0, j - 2):j + 3] = True
        if len(amps) < 8:
            continue
        # yerel tek/cift vurgu: tek harmonigin (3,5,7,9) komsu cift harmoniklerin log ortalamasina gore dB'i
        # (formant/egim etkisi komsulukta sadelesir; simetrik doygunluk tek harmonikleri one cikarir)
        ld = [10.0 * math.log10(max(v, 1e-30)) for v in amps]
        loc = [ld[k] - 0.5 * (ld[k - 1] + ld[k + 1]) for k in (2, 4, 6, 8) if k + 1 < len(ld)]
        if loc:
            oe.append(float(np.mean(loc)))
        band = (np.arange(len(X)) * fbin >= 80) & (np.arange(len(X)) * fbin <= 5000)
        he = float(X[band & hmask].sum())
        ne = float(X[band & ~hmask].sum())
        if he > 0 and ne > 0:
            hn.append(10.0 * math.log10(he / ne))
    oe_v = float(np.median(oe)) if oe else None
    sl = level_bright_slope(m, sr)
    idx = None if oe_v is None and sl is None else (oe_v or 0.0) + 10.0 * (sl or 0.0)
    return {"odd_even_db": _r(oe_v), "hnr_db": _r(float(np.median(hn))) if hn else None, "harm_frames": len(oe),
            "sat_slope": _r(sl, 3), "sat_idx": _r(idx)}


def level_bright_slope(m, sr: int) -> float | None:
    """Doygunluk seviyeye bagli parlaklik uretir (EQ uretmez): yuksek karelerde parlaklik (3-8 kHz / 200-800 Hz)
    seviyeyle ne kadar artiyor (dB/dB, en yuksek 20 dB'lik karelerde dogrusal egim)."""
    np = _np()
    t, P = _stft_power(m, sr, 2048, 1024)
    if len(P) < 20:
        return None
    f = np.fft.rfftfreq(2048, 1.0 / sr)
    lv = 10 * np.log10(P[:, (f > 80) & (f < 16000)].sum(axis=1) + 1e-20)
    br = 10 * np.log10(P[:, (f >= 3000) & (f < 8000)].sum(axis=1) + 1e-20) \
        - 10 * np.log10(P[:, (f >= 200) & (f < 800)].sum(axis=1) + 1e-20)
    sel = lv > float(np.percentile(lv, 95)) - 20.0
    if sel.sum() < 10 or float(np.ptp(lv[sel])) < 3.0:
        return None
    return float(np.polyfit(lv[sel], br[sel], 1)[0])


def _tune_metrics(pitch: dict[str, Any]) -> dict[str, Any]:
    np = _np()
    midi = np.asarray(pitch.get("midi") or [], dtype="float64")
    conf = np.asarray(pitch.get("conf") or [], dtype="float64")
    hop = float(pitch.get("hop") or 0.005)
    ok = (midi > 30) & (midi < 96) & (conf > 0.6)
    if ok.sum() < 40:
        return {"in15": None, "trans_ms": None, "tune_class": "", "voiced_s": round(float(ok.sum()) * hop, 2)}
    v = midi[ok]
    ang = np.angle(np.mean(np.exp(2j * np.pi * (v - np.round(v)))))
    off = float(ang / (2 * np.pi))
    dev = (v - off) - np.round(v - off)
    in15 = float(np.mean(np.abs(dev) < 0.15))
    # nota gecisleri: >= 0.8 yarim ton atlayan ardisik notalar arasinda eski notadan ayrilma -> yeniye varma suresi
    trans = []
    notes = pitch.get("notes") or []
    for a, b in zip(notes, notes[1:]):
        if abs(float(b["midi"]) - float(a["midi"])) < 0.8 or float(b["t0"]) - float(a["t1"]) > 0.03:
            continue
        i0 = int(max(0.0, float(a["t1"]) - 0.08) / hop)
        i1 = int((float(b["t0"]) + 0.12) / hop)
        seg = midi[i0:i1]
        cseg = conf[i0:i1]
        if len(seg) < 4:
            continue
        ma, mb = float(a["midi"]), float(b["midi"])
        leave = next((k for k in range(len(seg)) if cseg[k] > 0.5 and abs(seg[k] - ma) > 0.3), None)
        if leave is None:
            continue
        arrive = next((k for k in range(leave, len(seg)) if cseg[k] > 0.5 and abs(seg[k] - mb) < 0.3), None)
        if arrive is None:
            continue
        trans.append((arrive - leave + 1) * hop * 1000.0)
    tr = float(np.median(trans)) if trans else None
    if in15 >= 0.85 and (tr is None or tr <= 30.0):
        cls = "robot"
    elif in15 >= 0.62:
        cls = "siki"
    else:
        cls = "dogal"
    return {"in15": round(in15, 3), "trans_ms": _r(tr, 1), "tune_class": cls, "tune_offset_c": round(off * 100, 1),
            "voiced_s": round(float(ok.sum()) * hop, 2), "transitions": len(trans)}


def _width_metrics(x, sr: int) -> dict[str, Any]:
    np = _np()
    x = to_stereo(x).astype("float64")
    L, R = x[:, 0], x[:, 1]
    act, _, _ = active_mask((L + R) * 0.5, sr, 0.02)
    am = np.repeat(act, int(0.02 * sr))[: len(L)]
    if am.sum() < sr // 2:
        return {"lr_corr": None, "side_db": None, "double": False, "copy_ms": None}
    l, r = L[: len(am)][am], R[: len(am)][am]
    den = math.sqrt(float(np.sum(l * l)) * float(np.sum(r * r))) or 1e-30
    corr = float(np.sum(l * r)) / den
    mid, side = (l + r) * 0.5, (l - r) * 0.5
    side_db = _db(float(np.sum(side ** 2)) / max(float(np.sum(mid ** 2)), 1e-30))
    # kisa gecikmeli kopya: L-R capraz korelasyonu 1..40 ms'de sifir gecikmeden belirgin buyuk mu
    copy_ms = None
    n = min(len(l), 8 * sr)
    if side_db > -30 and n > sr:
        a, b = l[:n], r[:n]
        n2 = 1 << (2 * n - 1).bit_length()
        cc = np.fft.irfft(np.fft.rfft(a, n2) * np.conj(np.fft.rfft(b, n2)), n2)
        cc = cc / den * (len(l) / n)
        maxlag = int(0.04 * sr)
        lags = np.concatenate([cc[1:maxlag], cc[-maxlag:]])
        k = int(np.argmax(np.abs(lags)))
        if abs(float(lags[k])) > max(0.25, abs(corr) + 0.1) and k > int(0.001 * sr):
            copy_ms = round((k + 1 if k < maxlag - 1 else k - 2 * maxlag + 1) / sr * 1000.0, 1)
    double = bool(corr < 0.85 or side_db > -12.0 or copy_ms is not None)
    return {"lr_corr": round(corr, 3), "side_db": round(side_db, 2), "double": double, "copy_ms": copy_ms}


def fingerprint(x, sr: int = SR, bpm: float = 0.0, mode: str = "stem", pitch: bool = True,
                max_s: float = MAX_ANALYZE_S) -> dict[str, Any]:
    """(N,2)|(N,) -> parmak izi sozlugu (JSON'a uygun). mode: 'stem' (ayrilmis/kuru vokal) | 'mix' (tam miks:
    vokal bandi agirlikli kaba tahmin, guvenler dusuk)."""
    np = _np()
    x = to_stereo(x)
    if mode == "mix":       # vokal bandi agirlikli: orta kanal + 150 Hz-8 kHz vurgusu (bas/hi-hat bastirilir)
        from app.core import beat_master
        f = beat_master.freqs(sr)
        g = np.where((f >= 150) & (f <= 8000), 0.0, -12.0)
        g = beat_master.smooth_log(g, f, 0.5)
        mid = x.mean(axis=1)
        x = to_stereo(beat_master.fir_apply(mid, beat_master.design_fir(g, sr, 2049)))
    x = excerpt_active(x, sr, max_s)
    m = x.mean(axis=1).astype("float64")
    act, thr, p95 = active_mask(m, sr, 0.02)
    active_s = float(act.sum()) * 0.02
    fp: dict[str, Any] = {"v": FP_VER, "mode": mode, "sr": sr, "duration": round(len(m) / sr, 2),
                          "active_s": round(active_s, 2), "bpm": float(bpm or 0.0)}
    if active_s < 1.0:
        fp["error"] = "no_vocal"
        return fp
    fp.update(_tone_metrics(m, sr, act, 0.02))
    sp = _space_metrics(m, sr, bpm)
    mc = sp.pop("_clean")
    fp.update(_dyn_metrics(x, mc, sr))         # yogunluk delay yankisi cikarilmis sinyalde (yanki tepeleri sayilmaz)
    fp.update(sp)
    if pitch:
        try:
            from app.core import beat_pitch
            y = beat_pitch.decimate_to(m.astype("float32"), sr, beat_pitch.ANALYSIS_SR)
            pa = beat_pitch.analyze_frames(y, beat_pitch.ANALYSIS_SR, "vref")
            pa["hop"] = beat_pitch.HOP / beat_pitch.ANALYSIS_SR
        except Exception:
            log.debug("perde analizi yapilamadi", exc_info=True)
            pa = {}
        fp.update(_harm_metrics(m, sr, pa))
        fp.update(_tune_metrics(pa))
    fp.update(_width_metrics(x, sr) if mode != "mix" else {"lr_corr": None, "side_db": None, "double": False,
                                                            "copy_ms": None})
    base = min(1.0, active_s / 20.0) * (0.45 if mode == "mix" else 1.0)
    fp["conf"] = {
        "tone": round(base, 2), "dyn": round(base * (0.8 if mode == "mix" else 1.0), 2),
        "space": round(base * min(1.0, (fp.get("offsets") or 0) / 6.0), 2),
        "delay": round(base * min(1.0, (fp.get("long_gaps") or 0) / 4.0), 2),
        "sat": round(base * 0.7 * min(1.0, (fp.get("harm_frames") or 0) / 60.0), 2),
        "tune": round(base * min(1.0, (fp.get("voiced_s") or 0.0) / 8.0), 2),
        "width": round(base if mode != "mix" else 0.0, 2),
    }
    return fp


# ================================================================ karsilastirma
METRICS: list[dict[str, Any]] = [
    {"key": "bright_db", "name": "Parlaklık", "unit": "dB", "scale": 2.5, "conf": "tone",
     "more": "daha parlak", "less": "daha mat"},
    {"key": "body_db", "name": "Gövde (150-400 Hz)", "unit": "dB", "scale": 2.5, "conf": "tone",
     "more": "daha dolgun", "less": "daha ince"},
    {"key": "mud_db", "name": "Çamur (250-500 Hz)", "unit": "dB", "scale": 2.5, "conf": "tone",
     "more": "daha boğuk", "less": "daha temiz"},
    {"key": "air_db", "name": "Hava (10-16 kHz)", "unit": "dB", "scale": 3.0, "conf": "tone",
     "more": "daha havadar", "less": "tepesi daha kısık"},
    {"key": "sib_db", "name": "Sibilans (s sesleri)", "unit": "dB", "scale": 2.5, "conf": "tone",
     "more": "s sesleri daha sert", "less": "s sesleri daha yumuşak"},
    {"key": "dyn_db", "name": "Yoğunluk (dinamik)", "unit": "dB", "scale": 1.0, "conf": "dyn", "invert": True,
     "more": "daha sıkıştırılmış (yoğun)", "less": "daha dinamik (az sıkıştırılmış)"},
    {"key": "rev_tail_db", "name": "Yankı miktarı", "unit": "dB", "scale": 5.0, "conf": "space",
     "more": "daha yankılı", "less": "daha kuru"},
    {"key": "sat_idx", "name": "Doygunluk", "unit": "", "scale": 2.0, "conf": "sat",
     "more": "daha doygun / kirli", "less": "daha temiz"},
    {"key": "in15", "name": "Ton düzeltme", "unit": "", "scale": 0.12, "conf": "tune",
     "more": "daha sıkı ton düzeltmeli", "less": "daha doğal (az ton düzeltme)"},
    {"key": "side_db", "name": "Genişlik", "unit": "dB", "scale": 4.0, "conf": "width",
     "more": "daha geniş (double/genişletici)", "less": "daha dar (mono)"},
]
_MBY = {m["key"]: m for m in METRICS}
CLASS_TR = {"kuru": "kuru", "kisa_oda": "kısa oda", "plate": "plate", "buyuk_salon": "büyük salon", "": "?"}
TUNE_TR = {"dogal": "doğal", "siki": "sıkı", "robot": "robot", "": "?"}


def tone_distance(a: dict[str, Any], b: dict[str, Any]) -> float | None:
    """1/3 oktav bant farklarinin (ortalamasi cikarilmis, 100 Hz-14 kHz) RMS'i, dB."""
    np = _np()
    ba, bb = a.get("bands") or [], b.get("bands") or []
    if not ba or not bb:
        return None
    d = np.array([x[1] - y[1] for x, y in zip(ba, bb) if EQ_LO_HZ <= x[0] <= 14000])
    if not len(d):
        return None
    d = d - np.median(d)
    return round(float(np.sqrt(np.mean(d ** 2))), 2)


def metric_value(fp: dict[str, Any], key: str) -> float | None:
    v = fp.get(key)
    if isinstance(v, bool) or v is None:
        return None
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    if key == "rev_tail_db":
        v = max(v, -45.0)                 # tabanin alti 'kuru' (gurultuye kadar inen fark anlamsiz)
    elif key == "side_db":
        v = max(v, -30.0)                 # tam mono = -30 (sonsuz fark anlamsiz)
    return v if math.isfinite(v) else None


def distances(ref: dict[str, Any], fp: dict[str, Any]) -> dict[str, float]:
    """Olcut basina normalize mesafe (|fark| / olcek); 'tone' = bant RMS / 2 dB."""
    out: dict[str, float] = {}
    td = tone_distance(ref, fp)
    if td is not None:
        out["tone"] = round(td / 2.0, 3)
    for m in METRICS:
        a, b = metric_value(ref, m["key"]), metric_value(fp, m["key"])
        if a is None or b is None:
            continue
        out[m["key"]] = round(abs(a - b) / m["scale"], 3)
    da, db_ = (ref.get("delay") or {}), (fp.get("delay") or {})
    if da.get("on") or db_.get("on"):
        out["delay"] = 0.0 if bool(da.get("on")) == bool(db_.get("on")) and (da.get("note") == db_.get("note")) else 1.0
    return out


def _amount_word(z: float) -> str:
    return "benzer" if z < 1.0 else ("biraz" if z < 2.0 else "belirgin")


def compare(ref: dict[str, Any], fp: dict[str, Any], who: str = "seninkinden") -> dict[str, Any]:
    """Referans <-> vokal karsilastirmasi: olcut satirlari + Turkce cumleler."""
    rows, lines = [], []
    td = tone_distance(ref, fp)
    for m in METRICS:
        a, b = metric_value(ref, m["key"]), metric_value(fp, m["key"])
        cf = min(float((ref.get("conf") or {}).get(m["conf"], 0.0)), float((fp.get("conf") or {}).get(m["conf"], 1.0)))
        if a is None or b is None:
            rows.append({"key": m["key"], "name": m["name"], "ref": a, "you": b, "diff": None, "conf": round(cf, 2)})
            continue
        d = a - b
        z = abs(d) / m["scale"]
        word = _amount_word(z)
        direction = m["more"] if d > 0 else m["less"]
        if m.get("invert"):            # dyn_db: dusuk = yogun
            direction = m["more"] if d < 0 else m["less"]
        rows.append({"key": m["key"], "name": m["name"], "ref": _r(a), "you": _r(b), "diff": _r(d), "z": round(z, 2),
                     "word": word, "dir": direction, "conf": round(cf, 2), "unit": m["unit"]})
        if word != "benzer":
            unit = f" (%{a * 100:.0f} ↔ %{b * 100:.0f})" if m["key"] == "in15" else \
                f" ({d:+.1f}{(' ' + m['unit']) if m['unit'] else ''})"
            extra = ""
            if m["key"] == "air_db" and d > 30.0:      # kayitta bu bantta neredeyse sinyal yok: EQ ile kapanmaz
                extra = " — senin kaydında 10-16 kHz'de neredeyse sinyal yok (mikrofon/kayıt sınırı); EQ bunu tam kapatamaz"
            lines.append((z, f"Referansın vokali {who} {word} {direction}{unit}"
                             + (" — güven düşük" if cf < 0.4 else "") + extra + "."))
    rc, uc = ref.get("rev_class") or "", fp.get("rev_class") or ""
    if rc:
        txt = f"Referansta yankı: {CLASS_TR.get(rc, rc)}"
        if ref.get("rt_s"):
            txt += f" (RT ≈ {float(ref['rt_s']):.1f} sn)"
        if ref.get("predelay_ms"):
            txt += f", ön gecikme ≈ {int(ref['predelay_ms'])} ms (kaba)"
        lines.append((0.5, txt + (f"; sende: {CLASS_TR.get(uc, uc)}." if uc else ".")))
    dr = ref.get("delay") or {}
    if dr.get("on"):
        lines.append((1.5, f"Referansta delay var: {dr.get('note') or str(int(dr.get('ms') or 0)) + ' ms'}"
                           + (f" ({float(dr['level_db']):+.0f} dB)" if dr.get("level_db") is not None else "")
                           + ("; sende yok." if not (fp.get("delay") or {}).get("on") else "; sende de var.")))
    if ref.get("tune_class"):
        lines.append((0.4, f"Ton düzeltme: referans {TUNE_TR.get(ref['tune_class'])}, sen {TUNE_TR.get(fp.get('tune_class') or '')}."))
    if ref.get("double") and not fp.get("double"):
        lines.append((1.2, "Referansta double / genişletici izi var (vokal stereo yayılıyor); seninki mono."))
    if td is not None and td >= 1.5:
        lines.append((td / 2.0, f"Ton dengesi farkı (1/3 oktav, ortalama) {td:.1f} dB."))
    lines.sort(key=lambda t: -t[0])
    return {"rows": rows, "tone_db": td, "lines": [t for _, t in lines], "distance": distances(ref, fp)}


# ================================================================ numpy benzetimi (pedalboard yokken)
def _biquad_mag(fx: dict[str, Any], f, sr: int):
    """RBJ biquad genlik yaniti (yerlesik EQ turleri)."""
    np = _np()
    t = str(fx.get("type") or "")
    if t == "deesser":
        fc, g, q = float(fx.get("freq_hz", 6800)), float(fx.get("gain_db", -4.0)), 2.2
        t = "peak"
    else:
        fc, g, q = float(fx.get("cutoff_hz", 1000)), float(fx.get("gain_db", 0.0)), float(fx.get("q", 0.707))
    w0 = 2 * math.pi * min(fc, sr * 0.49) / sr
    A = 10 ** (g / 40.0)
    al = math.sin(w0) / (2 * max(q, 0.05))
    cw = math.cos(w0)
    if t == "highpass":
        b = [(1 + cw) / 2, -(1 + cw), (1 + cw) / 2]
        a = [1 + al, -2 * cw, 1 - al]
    elif t == "lowpass":
        b = [(1 - cw) / 2, 1 - cw, (1 - cw) / 2]
        a = [1 + al, -2 * cw, 1 - al]
    elif t == "peak":
        b = [1 + al * A, -2 * cw, 1 - al * A]
        a = [1 + al / A, -2 * cw, 1 - al / A]
    elif t in ("highshelf", "lowshelf"):
        sq = 2 * math.sqrt(A) * al
        if t == "lowshelf":
            b = [A * ((A + 1) - (A - 1) * cw + sq), 2 * A * ((A - 1) - (A + 1) * cw), A * ((A + 1) - (A - 1) * cw - sq)]
            a = [(A + 1) + (A - 1) * cw + sq, -2 * ((A - 1) + (A + 1) * cw), (A + 1) + (A - 1) * cw - sq]
        else:
            b = [A * ((A + 1) + (A - 1) * cw + sq), -2 * A * ((A - 1) + (A + 1) * cw), A * ((A + 1) + (A - 1) * cw - sq)]
            a = [(A + 1) - (A - 1) * cw + sq, 2 * ((A - 1) - (A + 1) * cw), (A + 1) - (A - 1) * cw - sq]
    else:
        return None
    z = np.exp(-1j * 2 * np.pi * np.asarray(f) / sr)
    H = (b[0] + b[1] * z + b[2] * z * z) / (a[0] + a[1] * z + a[2] * z * z)
    return np.abs(H)


def _apply_mag(x, mag_fn, sr: int):
    np = _np()
    X = np.fft.rfft(x, axis=0)
    f = np.fft.rfftfreq(len(x), 1.0 / sr)
    return np.fft.irfft(X * mag_fn(f)[:, None], len(x), axis=0).astype("float32")


def sim_compressor(x, sr: int, thr: float, ratio: float, att_ms: float, rel_ms: float, knee: float = 3.0):
    """Ileri beslemeli kompresor (1 ms blok tepe/RMS dedektoru, atak/birakma yumusatma). Donus (y, ort. GR dB)."""
    np = _np()
    blk = max(1, int(sr * 0.001))
    m = np.abs(x).max(axis=1) if x.ndim == 2 else np.abs(x)
    n = len(m) // blk
    if n == 0:
        return x, 0.0
    lv = np.sqrt((m[:n * blk].astype("float64") ** 2).reshape(n, blk).mean(axis=1)) * math.sqrt(2.0)
    ldb = 20 * np.log10(np.maximum(lv, 1e-9))
    over = ldb - thr
    gr_t = np.where(over <= -knee / 2, 0.0,
                    np.where(over >= knee / 2, over * (1 - 1 / ratio),
                             (1 - 1 / ratio) * (over + knee / 2) ** 2 / (2 * max(knee, 1e-6))))
    ka = math.exp(-1.0 / max(att_ms, 0.1))
    kr = math.exp(-1.0 / max(rel_ms, 1.0))
    g = np.empty(n)
    s = 0.0
    for i in range(n):
        t = gr_t[i]
        s = (ka if t > s else kr) * s + (1 - (ka if t > s else kr)) * t
        g[i] = s
    gain = 10 ** (-np.repeat(g, blk) / 20.0)
    gain = np.concatenate([gain, np.full(len(m) - len(gain), gain[-1] if len(gain) else 1.0)])
    y = (x * (gain[:, None] if x.ndim == 2 else gain)).astype("float32")
    loud = ldb > float(np.percentile(ldb, 90)) - 15.0
    return y, float(g[loud].mean()) if loud.any() else 0.0


def sim_reverb_wet(x, sr: int, room: float, damp: float):
    from app.core import beat_fx
    return beat_fx._np_reverb_wet(x, sr, room, damp)


def sim_fx(x, sr: int, fx: dict[str, Any]):
    """Tek yerlesik efektin numpy benzetimi. Desteklenmeyen (vst3, chorus, autotune) -> (x, atlandi)."""
    np = _np()
    from app.core import beat_fx
    t = str(fx.get("type") or "").lower()
    c = beat_fx.clamp_fx(fx)
    if t in ("highpass", "lowpass", "peak", "highshelf", "lowshelf", "deesser"):
        return _apply_mag(x, lambda f: _biquad_mag(c, f, sr), sr), True
    if t == "match_eq":
        return beat_fx._match_eq_fx(x, sr, fx), True
    if t == "compressor":
        y, _ = sim_compressor(x, sr, float(c["threshold_db"]), float(c["ratio"]), float(c["attack_ms"]),
                              float(c["release_ms"]))
        return y, True
    if t == "distortion":
        g = 10 ** (float(c["drive_db"]) / 20.0)
        return np.tanh(x * g).astype("float32"), True
    if t == "gain":
        return (x * 10 ** (float(c["gain_db"]) / 20.0)).astype("float32"), True
    if t == "delay":
        return beat_fx._np_delay(x, sr, c), True
    if t == "reverb":
        wet = sim_reverb_wet(x, sr, float(c["room_size"]), float(c["damping"]))
        return (x * float(c["dry_level"]) + wet * float(c["wet_level"])).astype("float32"), True
    if t == "limiter":
        return beat_fx.np_limiter(x, sr, float(c["threshold_db"]), float(c["release_ms"])), True
    return x, False


def run_chain(x, sr: int, fx: list[dict[str, Any]], sends: dict[str, float] | None = None,
              buses: dict[str, list[dict[str, Any]]] | None = None) -> tuple[Any, dict[str, Any]]:
    """Kanal zinciri + send'ler (bus %100 islak) -> (y, bilgi). pedalboard varsa gercek render yolu, yoksa benzetim."""
    np = _np()
    from app.core import beat_fx
    x = to_stereo(x)
    info: dict[str, Any] = {"engine": "", "skipped": []}
    pb = beat_fx.pedalboard_module()
    act = beat_fx.active_fx(fx)

    def chain(sig, lst):
        if pb is not None:
            y, inf = beat_fx.process(sig, sr, lst)
            info["skipped"] += list(inf.get("skipped") or [])
            return y
        for f_ in beat_fx.active_fx(lst):
            sig, ok = sim_fx(sig, sr, f_)
            if not ok:
                info["skipped"].append(str(f_.get("name") or f_.get("type")))
        return sig
    info["engine"] = "pedalboard" if pb is not None else "numpy-benzetim"
    y = chain(x, act)
    dry_out = y
    for bid, db in (sends or {}).items():     # send kanal zincirinden sonra (miks yoluyla ayni)
        if db is None or float(db) <= -59.0:
            continue
        bfx = (buses or {}).get(bid) or []
        if not bfx:
            continue
        y = y + chain(dry_out * np.float32(10 ** (float(db) / 20.0)), bfx)
    return np.asarray(y, dtype="float32"), info


# ================================================================ zincir kurma
def eq_curve(ref: dict[str, Any], fp: dict[str, Any], amount: float = 100.0) -> list[list[float]]:
    """1/3 oktav fark egrisi (ref - vokal, medyani cikarilmis, 3 noktali yumusatma, +-8 dB, x amount). 100 Hz alti 0."""
    np = _np()
    ba, bb = ref.get("bands") or [], fp.get("bands") or []
    if not ba or not bb:
        return []
    fc = np.array([x[0] for x in ba])
    d = np.array([x[1] - y[1] for x, y in zip(ba, bb)], dtype="float64")
    use = (fc >= EQ_LO_HZ) & (fc <= 14000)
    d = d - float(np.median(d[use]))
    d = np.convolve(np.pad(d, 1, mode="edge"), np.ones(3) / 3.0, mode="valid")
    d[fc < EQ_LO_HZ] = 0.0
    d[fc > 14000] = np.minimum(d[fc > 14000], d[use][-1] if use.any() else 0.0)
    d = np.clip(d * max(0.0, min(100.0, float(amount))) / 100.0, -EQ_LIMIT_DB, EQ_LIMIT_DB)
    return [[float(f), round(float(v), 2)] for f, v in zip(fc, d)]


def _add_curves(a: list[list[float]], b: list[list[float]]) -> list[list[float]]:
    if not a:
        return b
    m = {f: v for f, v in b}
    return [[f, round(max(-EQ_LIMIT_DB, min(EQ_LIMIT_DB, v + m.get(f, 0.0))), 2)] for f, v in a]


def _grid_best(cands, measure: Callable[[Any], float | None], target: float) -> tuple[Any, float | None]:
    best, bv, berr = cands[0], None, 1e9
    for c in cands:
        v = measure(c)
        if v is None:
            continue
        e = abs(v - target)
        if e < berr - 1e-9:
            best, bv, berr = c, v, e
    return best, bv


BUS_FOR_CLASS = {"kisa_oda": "kisa_oda", "plate": "plate", "buyuk_salon": "buyuk_salon"}
BUS_FOR_NOTE = {"1/4": "delay_14", "1/8d": "delay_18d", "1/16": "slap"}


def plan_targets(ref: dict[str, Any], dry: dict[str, Any], x_dry, sr: int, amount: float = 100.0,
                 bpm: float = 0.0, has_buses: bool = True) -> dict[str, Any]:
    """Farklar -> hedef ayarlar (deterministik benzetim aramalari). x_dry: kullanicinin kuru vokal kesiti."""
    np = _np()
    a = max(0.0, min(100.0, float(amount))) / 100.0
    x = to_stereo(x_dry)[: int(SIM_S * sr)]
    t: dict[str, Any] = {"amount": round(a * 100), "notes": []}
    t["eq_curve"] = eq_curve(ref, dry, a * 100)
    # 1) EQ uygulanmis kuru vokal (sonraki aramalar bunun uzerinden)
    xe = x
    if t["eq_curve"]:
        xe, _ = sim_fx(x, sr, {"type": "match_eq", "curve": t["eq_curve"], "strength_pct": 100.0})
    # 2) kompresor: yogunluk (dyn_db) hedefine en yakin esik (oran 4, atak 8, birakma 80)
    loud = float(dry.get("loud_db") or -20.0)
    r_dyn, d_dyn = metric_value(ref, "dyn_db"), metric_value(dry, "dyn_db")
    gr, ratio = 2.0, 3.0
    if r_dyn is not None and d_dyn is not None:
        target = d_dyn + (r_dyn - d_dyn) * a
        res = {}

        def meas(c):
            rr, k = c
            y, g = sim_compressor(xe, sr, loud - k, rr, 6.0, 80.0)
            res[c] = g
            ll = syllable_peaks(y.mean(axis=1), sr)
            return float(np.std(ll)) if len(ll) > 4 else None
        if target < d_dyn - 0.2:
            c, _ = _grid_best([(rr, k) for rr in (2.5, 4.0, 6.0, 8.0) for k in (2.0, 5.0, 8.0, 11.0, 14.0, 18.0)],
                              meas, target)
            gr, ratio = round(max(1.0, min(14.0, res.get(c, 2.0))), 1), c[0]
            t["comp_thr"] = round(loud - c[1], 2)
    t["comp_gr"] = gr
    t["comp_ratio"] = ratio
    # 3) de-esser: referansin s tepeleri daha yumusaksa (ya da parlaklik ciddi artirildiysa) hafif
    sib_d = (metric_value(dry, "sib_peak_db") or 0.0) - (metric_value(ref, "sib_peak_db") or 0.0)
    boost = max([v for f, v in t["eq_curve"] if 5000 <= f <= 10000] or [0.0])
    ds = 0.0
    if sib_d > 1.0:
        ds = -min(10.0, 2.0 + sib_d * 1.5)
    elif boost > 3.0:
        ds = -min(6.0, boost * 0.6)
    t["deess_db"] = round(ds * a, 1)
    # 4) doygunluk: tek/cift harmonik farki belirgin + guven yeterli
    r_oe, d_oe = metric_value(ref, "sat_idx"), metric_value(dry, "sat_idx")
    cf = float((ref.get("conf") or {}).get("sat", 0.0))
    drive = 0.0
    if r_oe is not None and d_oe is not None and r_oe - d_oe > 2.0 and cf >= 0.3:
        from app.core import beat_pitch
        sub = xe[: int(8 * sr)]

        def meas_s(dv):
            yv = np.tanh(sub * 10 ** (dv / 20.0)).mean(axis=1)
            y16 = beat_pitch.decimate_to(yv.astype("float32"), sr, beat_pitch.ANALYSIS_SR)
            pa = beat_pitch.analyze_frames(y16, beat_pitch.ANALYSIS_SR, "vref")
            pa["hop"] = beat_pitch.HOP / beat_pitch.ANALYSIS_SR
            return _harm_metrics(yv.astype("float64"), sr, pa).get("sat_idx")
        drive, _ = _grid_best([0.0, 3.0, 6.0, 9.0, 12.0, 16.0, 20.0], meas_s, d_oe + (r_oe - d_oe) * a)
    t["sat_drive"] = float(drive)
    # 5) ton duzeltme (B4): yalniz referans belirgin tune'luysa
    rc = ref.get("tune_class") or ""
    tune = None
    if rc in ("siki", "robot") and float((ref.get("conf") or {}).get("tune", 0.0)) >= 0.4 \
            and (metric_value(ref, "in15") or 0) - (metric_value(dry, "in15") or 0) > 0.12:
        tune = {"preset": rc, "correction": 100.0 if rc == "robot" else 80.0, "smooth": 1.0 if rc == "robot" else 8.0}
    t["tune"] = tune
    # 6) double / genislik
    t["double"] = bool(ref.get("double") and not dry.get("double") and float((ref.get("conf") or {}).get("width", 0)) >= 0.4)
    t["wide"] = round(min(1.0, 0.3 + max(0.0, (metric_value(ref, "side_db") or -30.0) + 20.0) / 20.0), 2) \
        if ref.get("copy_ms") is not None else 0.0
    # 7) yanki: sinif -> bus onayari, send seviyesi kuyruk enerjisine gore (benzetim)
    cls = ref.get("rev_class") or ""
    rev = None
    if cls and cls != "kuru" and float((ref.get("conf") or {}).get("space", 0.0)) >= 0.25:
        from app.core import beat_mixbus
        pre = beat_mixbus._BUS_PRESET_BY[BUS_FOR_CLASS[cls]]
        room, damp = float(pre["args"]["size"]), float(pre["args"]["damp"])
        wet = sim_reverb_wet(xe, sr, room, damp)
        r_tail = metric_value(ref, "rev_tail_db")
        target = (metric_value(dry, "rev_tail_db") or -45.0) + ((r_tail or -45.0) - (metric_value(dry, "rev_tail_db") or -45.0)) * a

        def meas_r(db):
            y = xe + wet * np.float32(10 ** (db / 20.0))
            return metric_value(_reverb_metrics(y.mean(axis=1).astype("float64"), sr), "rev_tail_db")
        send, _ = _grid_best([-36.0, -30.0, -26.0, -22.0, -18.0, -15.0, -12.0, -9.0, -6.0, -3.0], meas_r, target)
        rev = {"class": cls, "bus_preset": BUS_FOR_CLASS[cls], "send_db": float(send), "room": room, "damp": damp}
    t["reverb"] = rev
    # 8) delay: nota -> bus onayari, send seviyesi tumsek seviyesine gore
    dr = ref.get("delay") or {}
    dly = None
    if dr.get("on") and float((ref.get("conf") or {}).get("delay", 0.0)) >= 0.25 and dr.get("level_db") is not None:
        note = dr.get("note") or ""
        from app.core import beat_style as bst
        fb = {"1/16": 0.06, "1/4": 0.32, "1/8d": 0.35}.get(note, 0.3)
        sec = bst.delay_time(bpm or 120.0, note) if note else float(dr.get("ms") or 250.0) / 1000.0
        from app.core import beat_fx
        wet = beat_fx._np_delay(xe, sr, {"type": "delay", "delay_seconds": sec, "feedback": fb, "mix": 1.0})
        target = float(dr["level_db"]) + 20.0 * math.log10(max(a, 0.05))

        def meas_d(db):
            y = xe + wet * np.float32(10 ** (db / 20.0))
            e = echo_detect(y.mean(axis=1), sr)
            return e["level_db"] if e["prom"] >= ECHO_MIN_PROM * 0.5 else -40.0
        send, _ = _grid_best([-30.0, -26.0, -22.0, -19.0, -16.0, -13.0, -10.0, -7.0, -4.0], meas_d, target)
        dly = {"note": note or "", "ms": dr.get("ms"), "bus_preset": BUS_FOR_NOTE.get(note, ""), "send_db": float(send)}
        if not note:
            t["notes"].append(f"Delay {int(dr.get('ms') or 0)} ms BPM notasına oturmuyor: en yakın 1/8 ile kuruldu.")
    t["delay"] = dly
    t["has_buses"] = bool(has_buses)
    return t


def steps_for(t: dict[str, Any]) -> list[dict[str, Any]]:
    """Hedef ayarlar -> beat_style adimlari (zincir sirasi tarzlarla ayni)."""
    from app.core import beat_style as bst
    steps = [bst.tune(bool(t.get("tune")), (t.get("tune") or {}).get("correction", 60.0),
                      (t.get("tune") or {}).get("smooth", 12.0))] if t.get("tune") else []
    steps.append(bst.eq_clean(80))
    if t.get("eq_curve"):
        mx = max(abs(v) for _, v in t["eq_curve"])
        steps.append(bst._st("eq_match", f"Referans EQ (en çok {mx:.1f} dB)",
                             [{"type": "match_eq", "curve": t["eq_curve"], "strength_pct": 100.0,
                               "name": "Referans EQ"}],
                             note="referansın vokal ton dengesine doğrusal fazlı eşleme (yerleşik, her makinede)"))
    if t.get("deess_db", 0.0) <= -0.5:
        steps.append(bst.deess(6500, float(t["deess_db"])))
    steps.append(bst.comp(float(t.get("comp_gr", 2.0)), float(t.get("comp_ratio", 3.0)), 6.0, 80.0))
    if t.get("sat_drive", 0.0) >= 1.0:
        steps.append(bst.sat(float(t["sat_drive"])))
    if t.get("wide", 0.0) > 0.05:
        steps.append(bst.wide(float(t["wide"])))
    if not t.get("has_buses"):
        if t.get("reverb"):
            r = t["reverb"]
            steps.append(bst.verb(r["room"], min(0.6, 10 ** (r["send_db"] / 20.0)), r["damp"]))
        if t.get("delay"):
            d = t["delay"]
            steps.append(bst.delay(d["note"] or "1/8", 0.3, min(0.5, 10 ** (d["send_db"] / 20.0))))
    steps.append(bst.limit())
    return steps


def bus_fx_for(t: dict[str, Any], plugins, bpm: float, use_vst: bool, lookup=None) -> dict[str, dict[str, Any]]:
    """{'reverb': {preset, fx, name}, 'delay': {...}} — B5a bus onayarlari (1/8 icin dogrudan bus_delay adimi)."""
    from app.core import beat_mixbus, beat_style as bst
    out: dict[str, dict[str, Any]] = {}
    if t.get("reverb"):
        r = beat_mixbus.bus_preset_fx(t["reverb"]["bus_preset"], plugins, bpm, use_vst, lookup)
        out["reverb"] = {"preset": r["preset"], "fx": r["fx"], "name": r["name"]}
    if t.get("delay"):
        d = t["delay"]
        if d.get("bus_preset"):
            r = beat_mixbus.bus_preset_fx(d["bus_preset"], plugins, bpm, use_vst, lookup)
            out["delay"] = {"preset": r["preset"], "fx": r["fx"], "name": r["name"]}
        else:
            note = d.get("note") or "1/8"
            st = bst._st("delay", f"Delay {note} (bus)", None, ("mdelay",), kind="bus_delay", sync=note,
                         args={"sync": note, "fb": 0.3}, note="%100 ıslak (bus)")
            rr = bst.resolve_steps([st], plugins, use_vst, bpm, lookup)
            for f in rr["fx"]:
                f.pop("style_role", None)
            out["delay"] = {"preset": f"delay_{note}", "fx": rr["fx"], "name": f"{note} delay"}
    return out


def _sim_bus_fx(bus: dict[str, dict[str, Any]], t: dict[str, Any], bpm: float) -> dict[str, list[dict[str, Any]]]:
    """Benzetimde bus zinciri: VST'li bus'larin yerine ayni ayarin yerlesik karsiligi."""
    from app.core import beat_fx, beat_style as bst
    out = {}
    if "reverb" in bus:
        r = t["reverb"]
        out["reverb"] = [{"type": "reverb", "room_size": r["room"], "damping": r["damp"], "wet_level": 1.0,
                          "dry_level": 0.0, "width": 1.0}]
    if "delay" in bus:
        note = (t.get("delay") or {}).get("note") or "1/8"
        fb = {"1/16": 0.06, "1/4": 0.32, "1/8d": 0.35}.get(note, 0.3)
        out["delay"] = [{"type": "delay", "delay_seconds": bst.delay_time(bpm or 120.0, note), "feedback": fb, "mix": 1.0}]
    pb = beat_fx.pedalboard_module()
    if pb is not None:              # gercek render: bus'in kendi zinciri
        return {k: v["fx"] for k, v in bus.items()}
    return out


def build(ref: dict[str, Any], dry: dict[str, Any], x_dry, sr: int = SR, amount: float = 100.0, bpm: float = 0.0,
          plugins=None, use_vst: bool = True, level: Any = None, key: str = "", has_buses: bool = True,
          ref_name: str = "Referans", lookup=None, tours: int = 2, current: dict[str, Any] | None = None) -> dict[str, Any]:
    """Tam plan: hedefler -> adimlar -> zincir (resolve_steps + seviye esleme) -> dogrulama turlari (<= 2)."""
    np = _np()
    from app.core import beat_style as bst, beat_mixbus
    t = plan_targets(ref, dry, x_dry, sr, amount, bpm, has_buses)
    if level is None and dry.get("loud_db") is not None:
        level = float(dry["loud_db"])          # kanal seviyesi verilmediyse kuru vokalin yuksek bolum seviyesi
    ctx = bst.make_ctx(level, key, bpm)
    from app.core import beat_fx
    sim_only = beat_fx.pedalboard_module() is None
    x = to_stereo(x_dry)[: int(SIM_S * sr)]
    rounds: list[dict[str, Any]] = []
    res = fx = sends = bus = None
    for tour in range(max(1, min(2, int(tours)))):
        steps = steps_for(t)
        res = bst.resolve_steps(steps, plugins, use_vst, bpm, lookup, ctx, bst.DEFAULT_INTENSITY)
        fx = res["fx"]
        if sim_only and t.get("comp_thr") is not None:   # pedalboard yok: esik benzetim aramasinin buldugu
            for f in fx:
                if f.get("type") == "compressor" and f.get("style_role") == "comp":
                    f["threshold_db"] = max(-60.0, min(0.0, float(t["comp_thr"])))
        sends, bus = {}, {}
        if has_buses:
            bus = bus_fx_for(t, plugins, bpm, use_vst, lookup)
            if t.get("reverb"):
                sends["reverb"] = t["reverb"]["send_db"]
            if t.get("delay"):
                sends["delay"] = t["delay"]["send_db"]
        fx, lm = bst.level_match(fx, ctx)
        y, info = run_chain(x, sr, fx, sends, _sim_bus_fx(bus, t, bpm))
        if lm is None:              # seviye esleme (pedalboard yoksa benzetimle): zincir seviyeyi degistirmesin
            from app.core import beat_analysis as ba
            li, lo = ba.loudness(x).get("integrated"), ba.loudness(y).get("integrated")
            if li is not None and lo is not None:
                lm = round(max(-bst.LEVEL_MATCH_MAX_DB, min(bst.LEVEL_MATCH_MAX_DB, float(li) - float(lo))), 2)
                if abs(lm) >= 0.3:
                    i = next((j for j, f in enumerate(fx) if f.get("type") == "limiter" or f.get("style_role") == "limit"), len(fx))
                    fx = fx[:i] + [{"type": "gain", "gain_db": lm, "style_role": "autogain", "name": "Seviye eşleme"}] + fx[i:]
                    y = (y * np.float32(10 ** (lm / 20.0))).astype("float32")
        after = fingerprint(y, sr, bpm, "stem", pitch=bool(t.get("tune") or t.get("sat_drive")),
                            max_s=SIM_S)
        if not t.get("tune") and not t.get("sat_drive"):
            for k in ("odd_even_db", "hnr_db", "sat_idx", "sat_slope", "in15", "trans_ms", "tune_class", "voiced_s"):
                if k in dry:
                    after[k] = dry[k]
            after.setdefault("conf", {}).update({k: (dry.get("conf") or {}).get(k, 0) for k in ("sat", "tune")})
        rounds.append({"tour": tour + 1, "engine": info["engine"], "skipped": info["skipped"],
                       "distance": distances(ref, after), "level_match_db": lm, "fp": after,
                       "_fx": fx, "_sends": dict(sends), "_bus": bus, "_res": res, "_t": copy.deepcopy(t)})
        resid = tone_distance(ref, after)
        if tour + 1 >= tours or resid is None or resid < 1.0:
            break
        corr = eq_curve(ref, after, 100.0 * 0.8)          # kalan farkin %80'i (asiri duzeltme yok)
        t["eq_curve"] = _add_curves(t["eq_curve"], corr) if t["eq_curve"] else corr
        t.setdefault("notes", []).append(f"2. tur: kalan ton farkı {resid:.1f} dB -> EQ eğrisi inceltildi.")
    # en iyi tur (toplam uzaklik en dusuk) secilir: 2. tur EQ'yu inceltirken baska olcutu bozabilir
    # (Windows'ta Miras referansinda 2. tur yanki kuyrugunu 0.39 -> 2.51 kotulestirdi, toplam 2.02 -> 2.15).
    best = min(rounds, key=lambda r: (total_distance(r["distance"]), r["tour"]))
    fx, sends, bus, res, t = best["_fx"], best["_sends"], best["_bus"], best["_res"], best["_t"]
    if best is not rounds[-1]:
        t.setdefault("notes", []).append(
            f"{rounds[-1]['tour']}. tur toplamda daha uzak çıktı ({total_distance(rounds[-1]['distance']):.2f} > "
            f"{total_distance(best['distance']):.2f}); {best['tour']}. turun zinciri kullanıldı.")
    before_d = distances(ref, dry)
    after_fp = best["fp"]
    report = verify_report(ref, dry, after_fp, current)
    name = f"Referans: {ref_name}"[:60]
    return {"ok": True, "name": name, "targets": t, "fx": fx, "sends": sends, "bus": bus,
            "steps": res["steps"] if res else [], "vst_total": res["vst_total"] if res else 0,
            "vst_installed": res["vst_installed"] if res else 0, "rounds": [
                {k: v for k, v in r.items() if k != "fp" and not k.startswith("_")} for r in rounds],
            "chosen_tour": best["tour"],
            "before": before_d, "after": best["distance"], "after_fp": after_fp, "report": report,
            "level_match_db": best["level_match_db"], "engine": best["engine"]}


def total_distance(d: dict[str, float]) -> float:
    keys = [k for k in d if k not in ("delay",)]
    return round(sum(min(4.0, d[k]) for k in keys) / max(1, len(keys)), 3)


def verify_report(ref: dict[str, Any], before: dict[str, Any], after: dict[str, Any],
                  current: dict[str, Any] | None = None) -> dict[str, Any]:
    """Olcut basina referansa uzaklik: kuru (once) / mevcut zincir / onerilen zincir (sonra) + Turkce cumleler."""
    db_, da = distances(ref, before), distances(ref, after)
    dc = distances(ref, current) if current else {}
    rows, lines = [], []
    names = {"tone": "Ton dengesi", **{m["key"]: m["name"] for m in METRICS}, "delay": "Delay"}
    for k in names:
        if k not in db_ and k not in da:
            continue
        b, a = db_.get(k), da.get(k)
        row = {"key": k, "name": names[k], "before": b, "after": a, "current": dc.get(k)}
        rows.append(row)
        if b is None or a is None:
            continue
        if b - a >= 0.3:
            lines.append(f"{names[k]}: referansa uzaklık {b:.1f} → {a:.1f} (yaklaştı).")
        elif a - b >= 0.3:
            lines.append(f"{names[k]}: {b:.1f} → {a:.1f} (uzaklaştı; kulakla kontrol et).")
    tb, ta = total_distance(db_), total_distance(da)
    head = f"Toplam uzaklık {tb:.2f} → {ta:.2f}" + (" (belirgin yaklaştı)." if tb - ta >= 0.3 else ".")
    return {"rows": rows, "lines": [head] + lines, "total_before": tb, "total_after": ta,
            "total_current": total_distance(dc) if dc else None}


# ================================================================ ayirma + onbellek
def uvr_status() -> dict[str, Any]:
    try:
        from app.core import aitools
        ok = aitools.installed("uvr")
    except Exception:
        ok = False
    return {"installed": bool(ok),
            "hint": "" if ok else "Vokal ayırma (UVR) kurulu değil. Kami > Yapay zekâ araçları > 'UVR (vokal ayırma)' "
                                  "girdisinden kur; kurulmadan da tam miks üzerinden kaba tahmin yapılır (daha az güvenilir)."}


def separate(path: str, progress: Callable[[float, str], None] | None = None,
             cancel: threading.Event | None = None, force: bool = False) -> dict[str, Any]:
    """Referans -> {ok, sha, dir, vocals, inst, cached}. UVR yoksa {ok: False, error: 'uvr_missing', hint}."""
    p = Path(str(path or ""))
    if not p.is_file():
        return {"ok": False, "error": "file_not_found"}
    sha = file_sha1(str(p))
    d = cache_root() / sha
    meta_f = d / "stems.json"
    if not force and meta_f.is_file():
        try:
            meta = json.loads(meta_f.read_text("utf-8"))
            if os.path.isfile(meta.get("vocals", "")):
                return dict(meta, ok=True, sha=sha, dir=str(d), cached=True)
        except (OSError, ValueError):
            pass
    st = uvr_status()
    if not st["installed"]:
        return {"ok": False, "error": "uvr_missing", "hint": st["hint"], "sha": sha}
    from app.core import kami_beat
    d.mkdir(parents=True, exist_ok=True)
    with _SEP_LOCK:
        if progress:
            progress(0.05, "Vokal ayrılıyor (UVR)…")
        t0 = time.time()
        r = kami_beat.separate_stems(str(p), str(d / "stems"), model=_vocal_model(),
                                     on_progress=(lambda f: progress(0.05 + 0.75 * f, "Vokal ayrılıyor (UVR)…")) if progress else None,
                                     cancel=cancel)
    if cancel is not None and cancel.is_set():
        return {"ok": False, "error": "cancelled", "sha": sha}
    if not r.get("ok"):
        return {"ok": False, "error": str(r.get("error") or "separation_failed")[:200], "sha": sha}
    files = [str(f) for f in r.get("files") or []]
    if not files:
        files = [str(f) for f in (d / "stems").glob("*.*")]
    def _label(f: str) -> str:
        # kok etiketi: kaynak adini cikar (ad "... Instrumental ..." iceren beat'te vokal koku elenmesin)
        b = os.path.basename(f)
        return b[len(p.stem):] if b.lower().startswith(p.stem.lower()) else b
    voc = next((f for f in files if re.search(r"vokal|vocal", _label(f), re.I)
                and not re.search(r"instrument|enstr|no.?vocal", _label(f), re.I)), "")
    inst = next((f for f in files if f != voc and re.search(r"instrument|enstr|no.?vocal", _label(f), re.I)), "")
    if not voc:
        return {"ok": False, "error": "no_vocal_stem", "sha": sha}
    meta = {"v": CACHE_VER, "src": str(p), "vocals": voc, "inst": inst, "sec": round(time.time() - t0, 1),
            "t": time.time()}
    meta_f.write_text(json.dumps(meta, ensure_ascii=False), "utf-8")
    return dict(meta, ok=True, sha=sha, dir=str(d), cached=False)


def _vocal_model() -> str:
    try:
        from app.core import aitools
        return str(getattr(aitools, "UVR_MODELS", [""])[0] or "htdemucs_ft.yaml")
    except Exception:
        return "htdemucs_ft.yaml"


def read_audio(path: str):
    from app.core import beat_studio
    data, _ = beat_studio._read_audio_np(path, SR)
    return data


def ref_fingerprint(path: str, bpm: float = 0.0, progress=None, cancel=None, allow_mix: bool = True) -> dict[str, Any]:
    """Referans parmak izi (onbellekli: <sha>/fp_<mod>_<bpm>.json). Ayirma yoksa tam miks kaba tahmini."""
    sep = separate(path, progress, cancel)
    if sep.get("error") == "cancelled":
        return sep
    if sep.get("ok"):
        mode = "stem"
    elif allow_mix and sep.get("error") in ("uvr_missing", "no_vocal_stem"):
        mode = "mix"
    else:
        return sep
    sha = sep.get("sha") or file_sha1(path)
    d = cache_root() / sha
    d.mkdir(parents=True, exist_ok=True)
    fpf = d / f"fp_{mode}_{int(round(bpm or 0))}_v{FP_VER}.json"
    if fpf.is_file():
        try:
            fp = json.loads(fpf.read_text("utf-8"))
            return {"ok": True, "fp": fp, "mode": mode, "sha": sha, "sep": sep, "cached": True}
        except (OSError, ValueError):
            pass
    if progress:
        progress(0.82, "Referans vokalinin parmak izi çıkarılıyor…")
    src = sep["vocals"] if mode == "stem" else path
    fp = fingerprint(read_audio(src), SR, bpm, mode)
    if fp.get("error"):
        return {"ok": False, "error": fp["error"], "sha": sha}
    fpf.write_text(json.dumps(fp, ensure_ascii=False), "utf-8")
    return {"ok": True, "fp": fp, "mode": mode, "sha": sha, "sep": sep, "cached": False}


# ================================================================ proje baglami
def track_audio(tr: dict[str, Any], with_fx: bool, sr: int = SR):
    """Kanalin kuru (efektsiz, send'siz) ya da mevcut zincirli sesi (tek render yolu)."""
    from app.core import beat_studio
    if with_fx:
        t2 = dict(tr)
    else:
        t2 = {"id": tr.get("id"), "fx": [], "denoise": False,
              "clips": [dict(c, fx=[], tail_sec=0.0, head_sec=0.0) for c in tr.get("clips") or [] if isinstance(c, dict)]}
    return beat_studio.render_track_audio(t2, sr)


def project_ref(proj: dict[str, Any]) -> str:
    r = proj.get("reference") if isinstance(proj.get("reference"), dict) else {}
    return str((r or {}).get("path") or proj.get("reference_path") or "")


def song_name(path: str) -> str:
    return re.sub(r"\s+", " ", Path(path).stem.replace("_", " ")).strip()[:40] or "Şarkı"


def analyze(proj: dict[str, Any], tid: str, ref_path: str = "", amount: float = 100.0, plugins=None,
            use_vst: bool = True, level: Any = None, key: str = "", progress=None, cancel=None,
            lookup=None) -> dict[str, Any]:
    """Uctan uca analiz + zincir onerisi (projeye YAZMAZ). Donus: karsilastirma, plan, dogrulama raporu."""
    tr = next((t for t in proj.get("tracks") or [] if t.get("id") == tid), None)
    if tr is None:
        return {"ok": False, "error": "track_not_found"}
    ref_path = ref_path or project_ref(proj)
    if not ref_path or not os.path.isfile(ref_path):
        return {"ok": False, "error": "no_reference"}
    if not [c for c in tr.get("clips") or [] if not c.get("muted")]:
        return {"ok": False, "error": "no_clips"}
    bpm = float(proj.get("bpm") or 0.0)
    prog = progress or (lambda f, s: None)
    rf = ref_fingerprint(ref_path, bpm, prog, cancel)
    if not rf.get("ok"):
        return rf
    if cancel is not None and cancel.is_set():
        return {"ok": False, "error": "cancelled"}
    prog(0.86, "Senin vokalin ölçülüyor…")
    xd = excerpt_active(track_audio(tr, False), SR, MAX_ANALYZE_S)
    dry = fingerprint(xd, SR, bpm, "stem")
    if dry.get("error"):
        return {"ok": False, "error": "no_vocal"}
    cur = None
    if tr.get("fx") or tr.get("sends"):
        try:
            xc = excerpt_active(track_audio(tr, True), SR, MAX_ANALYZE_S)
            cur = fingerprint(xc, SR, bpm, "stem")
        except Exception:
            log.debug("mevcut zincirli ses olculemedi", exc_info=True)
    if cancel is not None and cancel.is_set():
        return {"ok": False, "error": "cancelled"}
    prog(0.9, "Zincir kuruluyor ve doğrulanıyor…")
    name = song_name(ref_path)
    plan = build(rf["fp"], dry, xd, SR, amount, bpm, plugins, use_vst, level, key, bool(proj.get("buses")), name,
                 lookup, 2, cur)
    prog(1.0, "Hazır.")
    cmp_ = compare(rf["fp"], dry)
    out = {"ok": True, "ref_path": ref_path, "ref_name": name, "mode": rf["mode"], "sha": rf["sha"],
           "reliable": rf["mode"] == "stem", "ref": rf["fp"], "you": dry, "current": cur, "compare": cmp_,
           "compare_current": compare(rf["fp"], cur) if cur else None, "plan": plan, "track_id": tid,
           "amount": float(amount), "cached": bool(rf.get("cached"))}
    if rf["mode"] == "mix":
        out["warning"] = ("Vokal ayırma (UVR) yok: tahmin tam miks üzerinden (vokal bandı ağırlıklı) yapıldı — "
                          "daha az güvenilir. " + uvr_status()["hint"])
    out["summary"] = summary_text(out)
    return out


def summary_text(res: dict[str, Any]) -> str:
    lines = (res.get("compare") or {}).get("lines") or []
    rep = ((res.get("plan") or {}).get("report") or {}).get("lines") or []
    s = " ".join(lines[:4])
    if rep:
        s += " Önerilen zincirle: " + rep[0]
    if res.get("warning"):
        s = "(Kaba tahmin) " + s
    return s.strip()


def apply_plan(proj: dict[str, Any], tid: str, res: dict[str, Any], preset_id: str = "", set_buses: bool = True,
               open_double: bool = False) -> dict[str, Any]:
    """Plani kanala tarz onayari gibi uygular (proj yerinde). Bus onayari secildiyse ilgili bus zinciri degisir.
    open_double: referansta double varsa bos 'Double' katman kanali (esleniği onayarla)."""
    from app.core import beat_layers, beat_mixbus, beat_style as bst
    plan = res["plan"]
    tr = next((t for t in proj.get("tracks") or [] if t.get("id") == tid), None)
    if tr is None:
        raise KeyError("track_not_found")
    tr["fx"] = copy.deepcopy(plan["fx"])
    tr["style"] = {"id": preset_id or "vref", "name": plan["name"], "intensity": 50.0, "use_vst": True,
                   "fx_sig": "", "fx_mcp": copy.deepcopy(plan["fx"]),
                   "vocal_ref": {"sha": res.get("sha"), "ref": res.get("ref_path"), "amount": res.get("amount"),
                                 "mode": res.get("mode")}}
    tr["preset"] = ""
    tr.pop("preset_base", None)
    done = [f"{tr.get('name')} → {plan['name']} ({len(plan['fx'])} modül)"]
    if plan.get("sends"):
        s = dict(tr.get("sends") or {})
        for b in ("reverb", "delay"):
            if b in (tr.get("style_sends") or []) and b not in plan["sends"]:
                s.pop(b, None)
        s.update(plan["sends"])
        tr["sends"] = s
        tr["style_sends"] = list(plan["sends"].keys())
        done.append("send: " + ", ".join(f"{k} {v:+.0f} dB" for k, v in plan["sends"].items()))
    if set_buses and plan.get("bus"):
        buses = beat_mixbus.normalize_buses(proj.get("buses"))
        for bid, b in plan["bus"].items():
            bus = next((x for x in buses if x["id"] == bid), None)
            if bus is None:
                continue
            bus["fx"] = copy.deepcopy(b["fx"])
            done.append(f"{bus['name']} bus'ı: {b['name']}")
        proj["buses"] = buses
        proj["buses_auto"] = False
    if open_double and plan.get("targets", {}).get("double"):
        if not beat_layers.layer_tracks(proj.get("tracks") or [], "double", tid):
            nt = beat_layers.new_track(proj["tracks"], "vocal", "Double")
            nt.update({"layer": "double", "layer_of": tid})
            if preset_id:
                r2 = bst.resolve(f"{preset_id}:double", None, 50.0, True, float(proj.get("bpm") or 0.0))
                if r2.get("ok"):
                    nt["fx"] = r2["fx"]
                    nt["style"] = {"id": f"{preset_id}:double", "name": r2["name"], "intensity": 50.0,
                                   "use_vst": True, "fx_sig": "", "fx_mcp": copy.deepcopy(r2["fx"])}
            proj["tracks"] = beat_layers.add_track(proj["tracks"], nt)
            done.append("boş Double katman kanalı açıldı (kaydet ya da kopyala)")
    return {"done": done}


def save_preset(res: dict[str, Any]) -> dict[str, Any]:
    """'Referans: <sarki>' kullanici onayari (Ozel; tarz listesinde gorunur, degistirilebilir)."""
    from app.core import beat_style as bst
    plan = res["plan"]
    desc = " ".join((res.get("compare") or {}).get("lines", [])[:2])[:160]
    return bst.save_user_preset(plan["name"], plan["fx"], desc, "Referans", False, "vocal")


# ================================================================ onizleme (A/B: once / sonra / referans vokali)
def previews(res: dict[str, Any], proj: dict[str, Any], dur: float = 20.0) -> dict[str, Any]:
    """Seviye esitli (-18 LUFS) uc WAV: once (mevcut zincir), sonra (onerilen), referans vokali."""
    np = _np()
    from app.core import beat_analysis as ba, beat_studio
    tr = next((t for t in proj.get("tracks") or [] if t.get("id") == res["track_id"]), None)
    if tr is None:
        return {"ok": False, "error": "track_not_found"}
    plan = res["plan"]
    d = cache_root() / str(res.get("sha") or "x")
    d.mkdir(parents=True, exist_ok=True)
    n = int(dur * SR)
    xd = excerpt_active(track_audio(tr, False), SR, dur)[:n]
    before = excerpt_active(track_audio(tr, True), SR, dur)[:n] if (tr.get("fx") or tr.get("sends")) else xd
    after, info = run_chain(xd, SR, plan["fx"], plan.get("sends"), _sim_bus_fx(plan.get("bus") or {}, plan["targets"],
                                                                                 float(proj.get("bpm") or 0.0)))
    out = {}
    sep = separate(res["ref_path"]) if res.get("mode") == "stem" else {"ok": False}
    refv = read_audio(sep["vocals"] if sep.get("ok") else res["ref_path"])
    refv = excerpt_active(refv, SR, dur)[:n]
    tag = uuid.uuid4().hex[:6]
    for k, sig in (("before", before), ("after", after), ("ref", refv)):
        sig = to_stereo(sig)
        lu = ba.loudness(sig).get("integrated")
        if lu is not None:
            sig = sig * np.float32(10 ** ((-18.0 - float(lu)) / 20.0))
        pk = float(np.max(np.abs(sig))) if len(sig) else 0.0
        if pk > 0.98:
            sig = sig * np.float32(0.98 / pk)
        fp = d / f"ab_{res['track_id']}_{k}_{tag}.wav"
        beat_studio._write_wav_np(str(fp), sig, SR)
        out[k] = str(fp)
    for old in sorted(d.glob("ab_*.wav"), key=lambda p: p.stat().st_mtime)[:-9]:
        old.unlink(missing_ok=True)
    return {"ok": True, **out, "engine": info["engine"], "lufs": -18.0}


# ================================================================ arka plan isleri (arayuz: ilerleme + iptal)
_JOBS: dict[str, dict[str, Any]] = {}
_JLOCK = threading.Lock()


def start_job(fn: Callable[[Callable[[float, str], None], threading.Event], dict[str, Any]], kind: str = "vref") -> str:
    jid = f"{kind}_{uuid.uuid4().hex[:8]}"
    ev = threading.Event()
    job = {"id": jid, "state": "running", "pct": 0, "text": "Başlıyor…", "result": None, "cancel": ev, "t0": time.time()}
    with _JLOCK:
        _JOBS[jid] = job
        for k in [k for k, j in _JOBS.items() if j["state"] != "running" and time.time() - j["t0"] > 3600]:
            _JOBS.pop(k, None)

    def prog(f: float, text: str = "") -> None:
        job["pct"] = int(max(0, min(100, round(float(f) * 100))))
        if text:
            job["text"] = text

    def run() -> None:
        try:
            r = fn(prog, ev)
            job["result"] = r
            job["state"] = "cancelled" if ev.is_set() else "done"
        except Exception as exc:
            log.exception("vokal referans isi")
            job["result"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:200]}
            job["state"] = "done"
    threading.Thread(target=run, daemon=True, name=f"kb-{kind}").start()
    return jid


def job_status(jid: str) -> dict[str, Any]:
    j = _JOBS.get(str(jid))
    if not j:
        return {"ok": False, "state": "lost"}
    out = {"ok": True, "state": j["state"], "pct": j["pct"], "text": j["text"]}
    if j["state"] != "running":
        out["result"] = j["result"]
    return out


def cancel_job(jid: str) -> dict[str, Any]:
    j = _JOBS.get(str(jid))
    if not j:
        return {"ok": False, "error": "not_found"}
    j["cancel"].set()
    j["text"] = "İptal ediliyor…"
    return {"ok": True}


def strip_for_ui(res: dict[str, Any]) -> dict[str, Any]:
    """Arayuz/MCP icin hafif sonuc (spektrum dizileri ve ham parmak izi kisaltilmis)."""
    out = {k: v for k, v in res.items() if k not in ("ref", "you", "current")}
    if isinstance(out.get("plan"), dict):
        out["plan"] = {k: v for k, v in out["plan"].items() if k not in ("after_fp",)}
    for k in ("ref", "you", "current"):
        fp = res.get(k)
        if isinstance(fp, dict):
            out[k] = {kk: vv for kk, vv in fp.items() if kk not in ("bands",)}
    return out
