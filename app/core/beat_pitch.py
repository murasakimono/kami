"""Kami Beat B4: perde analizi (YIN F0), nota bolutleme, otomatik gam (Krumhansl-Schmuckler) — saf numpy.

YIN (de Cheveigne & Kawahara 2002)
  16 kHz mono, adim 5 ms, cerceve ~40 ms (butunleme penceresi W = 384 ornek + en buyuk gecikme 267 = 60 Hz).
  Fark fonksiyonu FFT ile cerceveler toplu (parca parca) hesaplanir: d(tau) = e(0) + e(tau) - 2 r(tau).
  Birikimli ortalama normalizasyon (CMND), mutlak esik 0.12 (esigi asan ilk cukurun yerel minimumu; yoksa genel
  minimum), parabolik ara degerleme, aralik 60-1000 Hz. Seslilik: aperiyodiklik (CMND minimumu) + RMS kapisi.
  Oktav hatasi: kisa medyan + +-12 yarim ton sicrama duzeltmesi. Cikti: t (sn), f0 (Hz, sessiz = 0), guven (0..1),
  midi (kesirli; sessiz = 0).

Nota bolutleme
  Kararli sesli bolgeler notalara ayrilir: sessizlik ya da kisa medyanin nota referansindan > 0.7 yarim ton
  surekli (>= 15 ms) sapmasi yeni nota baslatir; < 50 ms notalar komsuya katilir. Nota merkezi = guven agirlikli
  medyan; vibrato ve kayma nota ici sapma olarak kalir (duzeltme egrisi humanize ile korur).
  Nota: {id, t0, t1 (KAYNAK zamani, sn), midi (merkez), cents_dev, voiced_ratio}; id = sha1(kaynak adi | t0 ms).

Onbellek: paths.DATA_DIR / "beat_pitch" / <sha1(yol|mtime|boyut|ayar surumu)>.json  (B3 beat_words kalibi).
Gam: proje tonu | beat'ten (kami_beat.detect_key) | vokalden (nota sureli perde sinifi histogrami + KS profilleri)
| 'kromatik' | kullanicinin nota kumesi. Turkce / Ingilizce nota adlari (Do/C, La minor/Am).
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import threading
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

ANALYSIS_SR = 16000
HOP = 80                     # 5 ms
FMIN, FMAX = 60.0, 1000.0
TAU_MAX = int(math.ceil(ANALYSIS_SR / FMIN))      # 267
TAU_MIN = int(math.floor(ANALYSIS_SR / FMAX))     # 16
WIN = 384                    # butunleme penceresi (W + TAU_MAX ~ 40 ms cerceve)
YIN_THR = 0.12
APERIODIC_MAX = 0.30         # bundan buyuk CMND minimumu = sessiz (perde yok)
RMS_GATE_REL = 45.0          # dB: dosyanin en yuksek cerceve seviyesinin bu kadar alti sessiz
RMS_GATE_ABS = -60.0         # dBFS
SPLIT_ST = 0.7               # nota bolme esigi (yarim ton)
SPLIT_FRAMES = 3             # >= 15 ms surekli sapma
MIN_NOTE = 0.05              # sn
GAP_FRAMES = 2               # notayi bolmeyen kisa sessiz bosluk (10 ms)
SETTINGS_VER = 1             # analiz ayari surumu (onbellek anahtari)

NOTE_EN = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
NOTE_TR = ("Do", "Do#", "Re", "Re#", "Mi", "Fa", "Fa#", "Sol", "Sol#", "La", "La#", "Si")
MAJOR = (0, 2, 4, 5, 7, 9, 11)
MINOR = (0, 2, 3, 5, 7, 8, 10)
# Krumhansl-Kessler profilleri (kami_beat ile ayni degerler)
KS_MAJ = (6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88)
KS_MIN = (6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17)
CHROMATIC_WORDS = ("chromatic", "kromatik", "chrom", "all", "hepsi", "")

_MEM: dict[str, dict[str, Any]] = {}
_MEM_LOCK = threading.Lock()


# ---------------------------------------------------------------- yardimcilar
def hz_to_midi(f):
    import numpy as np
    f = np.asarray(f, dtype="float64")
    out = np.zeros_like(f)
    m = f > 0
    out[m] = 69.0 + 12.0 * np.log2(f[m] / 440.0)
    return out


def midi_to_hz(m: float) -> float:
    return 440.0 * 2.0 ** ((float(m) - 69.0) / 12.0)


def decimate_to(x, sr: int, target: int = ANALYSIS_SR):
    """Mono diziyi target'a indirger (numpy; scipy yok). Tam kat ise kutu (boxcar) suzgec + seyreltme, degilse
    kutu suzgec + dogrusal ara degerleme. F0 icin yeterli (60-1000 Hz)."""
    import numpy as np
    x = np.asarray(x, dtype="float64")
    if sr == target or not len(x):
        return x
    k = sr / float(target)
    w = max(1, int(round(k)))
    if w > 1:
        c = np.concatenate([[0.0], np.cumsum(x)])
        y = (c[w:] - c[:-w]) / w
        y = np.concatenate([y, np.full(w - 1, y[-1] if len(y) else 0.0)])
    else:
        y = x
    if abs(k - w) < 1e-9:
        return y[::w].copy()
    n = int(len(x) / k)
    return np.interp(np.arange(n) * k, np.arange(len(y)), y)


def _median_filter(a, k: int):
    import numpy as np
    a = np.asarray(a, dtype="float64")
    if k <= 1 or len(a) < k:
        return a.copy()
    h = k // 2
    p = np.pad(a, (h, h), mode="edge")
    win = np.lib.stride_tricks.sliding_window_view(p, k)
    return np.median(win, axis=1)


# ---------------------------------------------------------------- YIN
def yin(x, sr: int = ANALYSIS_SR, hop: int = HOP, thr: float = YIN_THR, chunk: int = 1500) -> dict[str, Any]:
    """x: mono (sr'de; ANALYSIS_SR degilse indirgenir). Dondurur {t, f0, conf, midi} (numpy dizileri), t = cerceve
    merkezi (sn). Cerceveler parca parca (chunk) FFT ile toplu islenir."""
    import numpy as np
    x = np.asarray(x, dtype="float64")
    if x.ndim == 2:
        x = x.mean(axis=1)
    if sr != ANALYSIS_SR:
        x = decimate_to(x, sr, ANALYSIS_SR)
        sr = ANALYSIS_SR
    L = WIN + TAU_MAX + 1
    pad = L // 2
    xp = np.concatenate([np.zeros(pad), x, np.zeros(L)])
    nfr = max(0, int(math.ceil(len(x) / hop)))
    f0 = np.zeros(nfr)
    ap = np.ones(nfr)
    rms = np.full(nfr, -150.0)
    nfft = 1 << int(math.ceil(math.log2(L + WIN)))
    taus = np.arange(TAU_MAX + 1)
    for s0 in range(0, nfr, chunk):
        s1 = min(nfr, s0 + chunk)
        idx = (np.arange(s0, s1) * hop)[:, None] + np.arange(L)[None, :]
        fr = xp[idx]
        fr = fr - fr.mean(axis=1, keepdims=True)
        head = fr[:, :WIN]
        rms[s0:s1] = 10.0 * np.log10(np.mean(head * head, axis=1) + 1e-15)
        # r(tau) = sum_{j<W} x_j x_{j+tau}  (capraz ilinti, FFT)
        A = np.fft.rfft(head, nfft, axis=1)
        B = np.fft.rfft(fr, nfft, axis=1)
        r = np.fft.irfft(np.conj(A) * B, nfft, axis=1)[:, :TAU_MAX + 1]
        cs = np.concatenate([np.zeros((len(fr), 1)), np.cumsum(fr * fr, axis=1)], axis=1)
        e0 = cs[:, WIN][:, None]
        et = cs[:, taus + WIN] - cs[:, taus]
        d = np.maximum(e0 + et - 2.0 * r, 0.0)
        d[:, 0] = 0.0
        cm = np.cumsum(d[:, 1:], axis=1)
        dn = np.ones_like(d)
        dn[:, 1:] = d[:, 1:] * taus[1:][None, :] / np.maximum(cm, 1e-12)
        sub = dn[:, TAU_MIN:]
        below = sub < thr
        has = below.any(axis=1)
        first = np.where(has, below.argmax(axis=1), sub.argmin(axis=1))
        # esigin altindaki ilk cukurun yerel minimumuna in
        cur = first.copy()
        nmax = sub.shape[1] - 1
        rows = np.arange(len(sub))
        for _ in range(64):
            nxt = np.minimum(cur + 1, nmax)
            go = has & (cur < nmax) & (sub[rows, nxt] < sub[rows, cur])
            if not go.any():
                break
            cur = np.where(go, nxt, cur)
        tau = cur + TAU_MIN
        # parabolik ara degerleme
        tl = np.clip(tau - 1, 1, TAU_MAX)
        tr_ = np.clip(tau + 1, 1, TAU_MAX)
        y0, y1, y2 = dn[rows, tl], dn[rows, tau], dn[rows, tr_]
        den = y0 - 2.0 * y1 + y2
        shift = np.where(np.abs(den) > 1e-12, 0.5 * (y0 - y2) / np.where(np.abs(den) > 1e-12, den, 1.0), 0.0)
        shift = np.clip(shift, -1.0, 1.0)
        tf = tau + shift
        ap[s0:s1] = np.clip(y1, 0.0, 1.0)
        f0[s0:s1] = sr / np.maximum(tf, 1.0)
    top = float(rms.max()) if nfr else -150.0
    gate = max(RMS_GATE_ABS, top - RMS_GATE_REL)
    voiced = (ap <= APERIODIC_MAX) & (rms >= gate) & (f0 >= FMIN * 0.98) & (f0 <= FMAX * 1.02)
    midi = hz_to_midi(np.where(voiced, f0, 0.0))
    midi = fix_octaves(midi)
    f0 = np.where(midi > 0, 440.0 * 2.0 ** ((midi - 69.0) / 12.0), 0.0)
    conf = np.where(midi > 0, 1.0 - ap, 0.0)
    t = np.arange(nfr) * (hop / float(sr))
    return {"t": t, "f0": f0, "conf": conf, "midi": midi, "hop": hop / float(sr)}


def fix_octaves(midi, k: int = 9):
    """Sesli bolgelerde kisa medyandan ~12 yarim ton sapan tekil cerceveleri (oktav sicramasi) geri katlar,
    sonra 3'luk medyan ile tekil sivri uclari yumusatir."""
    import numpy as np
    m = np.asarray(midi, dtype="float64").copy()
    v = m > 0
    if v.sum() < 3:
        return m
    # yalniz sesli cerceveler uzerinde (bosluklar arasinda) medyan
    idx = np.nonzero(v)[0]
    seq = m[idx]
    for _ in range(2):
        med = _median_filter(seq, k)
        dif = seq - med
        up = np.abs(dif - 12.0) < 1.5
        dn = np.abs(dif + 12.0) < 1.5
        up2 = np.abs(dif - 24.0) < 1.5
        dn2 = np.abs(dif + 24.0) < 1.5
        seq = seq - 12.0 * up + 12.0 * dn - 24.0 * up2 + 24.0 * dn2
    med3 = _median_filter(seq, 3)
    spike = np.abs(seq - med3) > 1.5
    seq = np.where(spike, med3, seq)
    m[idx] = seq
    return m


# ---------------------------------------------------------------- nota bolutleme
def _wmedian(vals, w) -> float:
    import numpy as np
    vals = np.asarray(vals, dtype="float64")
    w = np.asarray(w, dtype="float64") + 1e-9
    o = np.argsort(vals)
    cw = np.cumsum(w[o])
    return float(vals[o][np.searchsorted(cw, cw[-1] / 2.0)])


def note_id(src_key: str, t0: float) -> str:
    return "n_" + hashlib.sha1(f"{src_key}|{int(round(float(t0) * 1000))}".encode("utf-8")).hexdigest()[:8]


def segment_notes(t, midi, conf, src_key: str = "") -> list[dict[str, Any]]:
    """Kararli sesli bolgeleri notalara ayirir. t/midi/conf cerceve dizileri (midi 0 = sessiz)."""
    import numpy as np
    t = np.asarray(t, dtype="float64")
    m = np.asarray(midi, dtype="float64")
    c = np.asarray(conf, dtype="float64")
    n = len(m)
    if n == 0:
        return []
    hop = float(t[1] - t[0]) if n > 1 else HOP / ANALYSIS_SR
    v = m > 0
    # kisa sessiz bosluklari kapat (nota bolunmesin)
    vv = v.copy()
    i = 0
    while i < n:
        if not vv[i]:
            j = i
            while j < n and not vv[j]:
                j += 1
            if i > 0 and j < n and j - i <= GAP_FRAMES:
                vv[i:j] = True
            i = j
        else:
            i += 1
    sm = m.copy()
    if v.any():
        idx = np.nonzero(v)[0]
        sm[idx] = _median_filter(m[idx], 5)
    segs: list[list[int]] = []
    i = 0
    while i < n:
        if not vv[i]:
            i += 1
            continue
        j = i
        while j < n and vv[j]:
            j += 1
        # [i, j) sesli bolge -> perde degisiminden bol
        start = i
        ref_vals: list[float] = []
        k = i
        dev_run = 0
        while k < j:
            if v[k]:
                ref = float(np.median(ref_vals[-20:])) if ref_vals else sm[k]
                if abs(sm[k] - ref) > SPLIT_ST:
                    dev_run += 1
                    if dev_run >= SPLIT_FRAMES:
                        cut = k - SPLIT_FRAMES + 1
                        if cut > start:
                            segs.append([start, cut])
                        start = cut
                        ref_vals = [float(x) for x in sm[cut:k + 1] if x > 0]
                        dev_run = 0
                else:
                    dev_run = 0
                    ref_vals.append(float(sm[k]))
            k += 1
        segs.append([start, j])
        i = j
    # kisa notalari komsuya kat
    min_fr = max(1, int(round(MIN_NOTE / hop)))
    merged: list[list[int]] = []
    for s in segs:
        if merged and s[1] - s[0] < min_fr and merged[-1][1] == s[0]:
            merged[-1][1] = s[1]
        elif merged and merged[-1][1] - merged[-1][0] < min_fr and merged[-1][1] == s[0]:
            merged[-1][1] = s[1]
        else:
            merged.append(list(s))
    out = []
    for a, b in merged:
        vm = v[a:b]
        if vm.sum() < max(2, min_fr // 2):
            continue
        center = _wmedian(m[a:b][vm], c[a:b][vm])
        t0 = float(t[a]) - hop / 2.0
        t1 = float(t[b - 1]) + hop / 2.0
        out.append({"id": note_id(src_key, t0), "t0": round(max(0.0, t0), 4), "t1": round(t1, 4),
                    "midi": round(center, 3), "cents_dev": round((center - round(center)) * 100.0, 1),
                    "voiced_ratio": round(float(vm.mean()), 3)})
    seen: set[str] = set()
    for nt in out:                     # ayni ms'de iki nota (cok nadir) -> kimlik cakismasin
        while nt["id"] in seen:
            nt["id"] = nt["id"] + "x"
        seen.add(nt["id"])
    return out


# ---------------------------------------------------------------- dosya analizi + onbellek
def pitch_dir() -> Path:
    from app import paths
    d = paths.DATA_DIR / "beat_pitch"
    d.mkdir(parents=True, exist_ok=True)
    return d


def cache_key(path: str) -> str:
    p = os.path.abspath(str(path))
    try:
        st = os.stat(p)
        sig = f"{st.st_mtime_ns}|{st.st_size}"
    except OSError:
        sig = "missing"
    return hashlib.sha1(f"{p}|{sig}|yin{SETTINGS_VER}".encode("utf-8")).hexdigest()


def src_key(path: str) -> str:
    return os.path.basename(str(path or ""))


def _read(path: str):
    from app.core import beat_studio
    x, _ = beat_studio._read_audio_np(path, ANALYSIS_SR)
    return x


def analyze_frames(x, sr: int, key: str = "") -> dict[str, Any]:
    """Bellekteki ses -> {hop, f0[], conf[], midi[], notes[]} (JSON'a uygun listeler)."""
    r = yin(x, sr)
    notes = segment_notes(r["t"], r["midi"], r["conf"], key)
    return {"hop": r["hop"], "f0": [round(float(v), 2) for v in r["f0"]],
            "conf": [round(float(v), 3) for v in r["conf"]], "midi": [round(float(v), 3) for v in r["midi"]],
            "notes": notes, "dur": round(len(r["t"]) * r["hop"], 4)}


def analyze_file(path: str, force: bool = False, data=None, sr: int = ANALYSIS_SR) -> dict[str, Any]:
    """Kaynak dosyanin perde analizi (onbellekli; bellek + disk). data verilirse dosya okunmaz."""
    p = str(path or "")
    if data is None and not os.path.isfile(p):
        return {"ok": False, "error": "file_missing"}
    key = cache_key(p)
    if not force:
        with _MEM_LOCK:
            hit = _MEM.get(key)
        if hit is not None:
            return hit
        fp = pitch_dir() / f"{key}.json"
        if fp.is_file():
            try:
                d = json.loads(fp.read_text("utf-8"))
                if isinstance(d, dict) and d.get("ver") == SETTINGS_VER and isinstance(d.get("notes"), list):
                    d["ok"] = True
                    d["cached"] = True
                    _remember(key, d)
                    return d
            except (OSError, ValueError):
                pass
    try:
        x = _read(p) if data is None else data
    except Exception as exc:
        log.debug("perde analizi: okunamadi %s", p, exc_info=True)
        return {"ok": False, "error": f"read_failed: {exc}"[:200]}
    import numpy as np
    xm = np.asarray(x, dtype="float64")
    if xm.ndim == 2:
        xm = xm.mean(axis=1)
    d = analyze_frames(xm, sr if data is not None else ANALYSIS_SR, src_key(p))
    d.update({"ok": True, "ver": SETTINGS_VER, "path": p})
    try:
        fp = pitch_dir() / f"{key}.json"
        tmp = fp.with_name(fp.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, fp)
    except OSError:
        log.debug("perde onbellegi yazilamadi", exc_info=True)
    d["cached"] = False
    _remember(key, d)
    return d


def _remember(key: str, d: dict[str, Any]) -> None:
    with _MEM_LOCK:
        if len(_MEM) > 16:
            _MEM.pop(next(iter(_MEM)))
        _MEM[key] = d


def clip_notes(clip: dict[str, Any], analysis: dict[str, Any]) -> list[dict[str, Any]]:
    """Klibin [src_in, src_out] kesitindeki notalar (merkezi kesit icinde olanlar)."""
    a, b = float(clip.get("src_in") or 0.0), float(clip.get("src_out") or 0.0)
    out = []
    for nt in analysis.get("notes") or []:
        mid = (nt["t0"] + nt["t1"]) / 2.0
        if a <= mid <= b:
            out.append(dict(nt))
    return out


# ---------------------------------------------------------------- adlar + gam
def note_name(midi: float, lang: str = "en", octave: bool = True) -> str:
    k = int(round(float(midi)))
    names = NOTE_TR if str(lang).lower().startswith("tr") else NOTE_EN
    nm = names[k % 12]
    return f"{nm}{k // 12 - 1}" if octave else nm


def key_name(pc: int, mode: str, lang: str = "en") -> str:
    if str(lang).lower().startswith("tr"):
        return f"{NOTE_TR[pc % 12]} {'minör' if mode == 'minor' else 'majör'}"
    return f"{NOTE_EN[pc % 12]}{'m' if mode == 'minor' else ''}"


def _pc_of_name(s: str) -> int | None:
    from app.core import beat_vstmap
    k = beat_vstmap.parse_key(s)
    return None if k is None else k[0]


def parse_scale(scale: Any) -> list[int] | None:
    """Gam tanimi -> perde siniflari (siralı) | None (kromatik). Kabul: 'Am', 'C', 'La minör', 'F#m', 'kromatik',
    ['A', 'C', 'E'] / ['La', 'Do'] / [9, 0, 4]. Gecersiz ton -> None (kromatik: yanlis notaya cekmesin)."""
    from app.core import beat_vstmap
    if isinstance(scale, (list, tuple, set)):
        pcs: set[int] = set()
        for s in scale:
            if isinstance(s, bool):
                continue
            if isinstance(s, (int, float)):
                pcs.add(int(s) % 12)
                continue
            p = _pc_of_name(str(s))
            if p is not None:
                pcs.add(p)
        return sorted(pcs) if pcs and len(pcs) < 12 else None
    s = str(scale or "").strip()
    if s.lower() in CHROMATIC_WORDS:
        return None
    k = beat_vstmap.parse_key(s)
    if k is None:
        return None
    pc, mode = k
    iv = MINOR if mode == "minor" else MAJOR
    return sorted({(pc + i) % 12 for i in iv})


def scale_label(scale: Any, lang: str = "tr") -> str:
    from app.core import beat_vstmap
    if isinstance(scale, (list, tuple)):
        pcs = parse_scale(scale)
        if pcs is None:
            return "Kromatik" if lang == "tr" else "Chromatic"
        names = NOTE_TR if lang == "tr" else NOTE_EN
        return "Özel: " + " ".join(names[p] for p in pcs)
    k = beat_vstmap.parse_key(scale)
    if k is None:
        return "Kromatik" if lang == "tr" else "Chromatic"
    return f"{key_name(k[0], k[1], 'en')} ({key_name(k[0], k[1], 'tr')})"


def nearest_in_scale(midi: float, pcs: list[int] | None) -> int:
    """Gamdaki en yakin nota (MIDI tamsayi). pcs None = kromatik (en yakin yarim ton)."""
    m = float(midi)
    if not pcs:
        return int(round(m))
    base = int(math.floor(m))
    best, bd = int(round(m)), 1e9
    for cand in range(base - 6, base + 7):
        if cand % 12 in pcs:
            d = abs(cand - m)
            if d < bd - 1e-9:
                best, bd = cand, d
    return best


def pc_histogram(notes: list[dict[str, Any]]) -> list[float]:
    h = [0.0] * 12
    for nt in notes:
        d = max(0.0, float(nt["t1"]) - float(nt["t0"])) * float(nt.get("voiced_ratio") or 1.0)
        h[int(round(float(nt["midi"]))) % 12] += d
    return h


def detect_key_notes(notes: list[dict[str, Any]]) -> dict[str, Any]:
    """Vokal notalarindan ton (Krumhansl-Schmuckler: sure agirlikli perde sinifi histogrami ile 24 profilin
    Pearson korelasyonu). Dondurur {key, pc, mode, score, second, confidence, tr}."""
    import numpy as np
    h = np.asarray(pc_histogram(notes), dtype="float64")
    if h.sum() <= 0:
        return {"key": "", "pc": None, "mode": "", "score": 0.0, "confidence": 0.0, "tr": ""}
    res = []
    for root in range(12):
        for mode, prof in (("major", KS_MAJ), ("minor", KS_MIN)):
            p = np.roll(np.asarray(prof), root)
            r = float(np.corrcoef(h, p)[0, 1]) if h.std() > 0 else 0.0
            res.append((r, root, mode))
    res.sort(key=lambda x: -x[0])
    r, root, mode = res[0]
    second = res[1][0]
    return {"key": key_name(root, mode), "pc": root, "mode": mode, "score": round(r, 3), "second": round(second, 3),
            "confidence": round(max(0.0, min(1.0, (r - second) * 5.0 + max(0.0, r) * 0.5)), 3),
            "tr": key_name(root, mode, "tr")}


def report(notes: list[dict[str, Any]], pcs: list[int] | None, overrides: dict[str, Any] | None = None,
           worst: int = 5) -> dict[str, Any]:
    """Analiz raporu: gam disi nota orani (sure agirlikli), hedefe ortalama sapma (cent), en sorunlu notalar."""
    tot = out_d = 0.0
    devs: list[tuple[float, dict[str, Any]]] = []
    for nt in notes:
        d = max(0.0, float(nt["t1"]) - float(nt["t0"]))
        tot += d
        center = float(nt["midi"])
        near = int(round(center))
        if pcs and near % 12 not in pcs:
            out_d += d
        tgt = nearest_in_scale(center, pcs)
        ov = (overrides or {}).get(nt["id"]) if overrides else None
        if isinstance(ov, dict) and isinstance(ov.get("target"), (int, float)):
            tgt = int(ov["target"])
        cents = (center - tgt) * 100.0
        devs.append((cents, nt))
    if not notes:
        return {"notes": 0, "out_of_scale_pct": 0.0, "mean_abs_cents": None, "worst": []}
    mean_abs = sum(abs(c) for c, _ in devs) / len(devs)
    devs.sort(key=lambda x: -abs(x[0]))
    return {"notes": len(notes), "out_of_scale_pct": round(100.0 * out_d / tot, 1) if tot > 0 else 0.0,
            "mean_abs_cents": round(mean_abs, 1),
            "worst": [{"id": nt["id"], "t0": nt["t0"], "t1": nt["t1"], "note": note_name(nt["midi"]),
                       "note_tr": note_name(nt["midi"], "tr"), "cents": round(c, 1),
                       "target": note_name(nearest_in_scale(nt["midi"], pcs))} for c, nt in devs[:worst]]}


def advice(rep: dict[str, Any], scale_txt: str = "") -> str:
    """Kullaniciya (ses muhendisi degil) kisa Turkce oneri."""
    if not rep.get("notes"):
        return "Perdeli (sesli) bölge bulunamadı — rap konuşma tonunda ton düzeltme çoğu zaman gerekmez."
    m = rep.get("mean_abs_cents") or 0.0
    oos = rep.get("out_of_scale_pct") or 0.0
    parts = [f"{rep['notes']} nota, ortalama sapma {m:.0f} cent, gam dışı %{oos:.0f}" + (f" ({scale_txt})" if scale_txt else "") + "."]
    if m < 12 and oos < 10:
        parts.append("Vokal zaten temiz: 'Doğal' önayarı (hafif) yeter ya da hiç gerekmez.")
    elif m < 30:
        parts.append("'Doğal' önayarı önerilir (güç 60, hız 60 ms, vibrato korunur).")
    else:
        parts.append("'Sıkı' önayarı önerilir; efekt olarak isteniyorsa 'Robot/Hyperpop'.")
    if oos > 35:
        parts.append("Gam dışı oranı yüksek: gam yanlış olabilir — 'Vokalden bul' ile kontrol et.")
    return " ".join(parts)
