"""Kami Beat B7: Koc katmani - her kayittan sonra kisa, uygulanabilir rapor.

Olcutler (hepsi take'in HAM kaydi uzerinde; kaynak ses dosyasi yalniz okunur, sozler degismez):
- ritim : hece baslangiclari (beat_analysis.onsets) vs en yakin izgara (beat_warp.nearest_grid; BPM + bolum/beat
          kokeni, 1/8 ya da 1/16). Satir bazinda (Whisper/elle kelime zamani varsa: kelimelerin soz satiri) ya da
          olcu bazinda (kelime yoksa). Sabit ofset (medyan) ayri raporlanir: tum take ayni yone kaymis ve dagilim
          kucukse "tarz olabilir" denir; satir sirasi o zaman ofsetten arindirilmis sapmayla yapilir.
- seviye: kirpma (0 dBFS'e yakin ornek kosulari), aktif vokal seviyesi (50 ms RMS), birimlerin (satir/olcu)
          aktif seviyesi -> kisik kalanlar (take medyaninin 8 dB alti), onerilen giris kazanci.
- nefes : beat_clean.detect_breaths (kisa, genis bantli, perdesiz olay + ardindan sozlu ses); kelime zamani varsa
          konum (satir ortasi / satir arasi), satir sonlarinda enerji dususu (son kelime satirin geri kalanindan
          6 dB+ dusuk) ve perde dususu (YIN, 2 yarim ton+).
- oda   : sessiz araliklarda gurultu tabani (beat_clean.noise_profile), yanki (beat_vocalref._reverb_metrics:
          kelime sonu kuyrugu + RT sinifi), plosif (100 Hz alti kisa darbe; FFT ile, scipy kullanilmaz).
- oneriler: oncelik puanli adaylar -> (puan, kimlik) sirasiyla ilk 1-3; deterministik. Her olcutte guven ve
          "neden" (olcum degerleri).
Gecmis: rapor <projeler>/coach/<pid>/<klip>.json; ayni satir/olcu anahtarinin onceki take'lerdeki puaniyla
gelisim ("ritim sapmasi 38 -> 21 ms")."""
from __future__ import annotations

import json
import logging
import math
import re
import time
from pathlib import Path
from typing import Any

log = logging.getLogger("kami.beat_coach")

SR = 48000
VER = 1
GRIDS = ("1/8", "1/16")
DEFAULT_GRID = "1/16"
FRAME_S = 0.05                  # seviye penceresi
STYLE_MIN_MS = 15.0             # sabit ofset bundan buyukse ve dagilim kucukse "tarz olabilir"
LINE_BAD_MS = 25.0              # satir/olcu ritim puani bunun ustunde: oneri adayi
DIR_MS = 8.0                    # erken/gec yonu esigi
CLIP_THR = 0.989                # ~ -0.1 dBFS
CLIP_MERGE_S = 0.05
QUIET_REL_DB = 8.0              # birim aktif seviyesi take medyaninin bu kadar alti: kisik
TARGET_AVG_DB = -18.0           # aktif vokal hedef ortalamasi (giris kazanci onerisi)
PEAK_MAX_DB = -6.0              # tepe icin pay
GAIN_OK_DB = 3.0
END_DROP_DB = 6.0
END_DROP_ST = 2.0
NOISE_GOOD = -60.0
NOISE_OK = -50.0
PLOSIVE_HZ = 100.0
MAX_TIPS = 3


# ---------------------------------------------------------------- yardimcilar
def _np():
    import numpy as np
    return np


def _db(x: float, floor: float = -120.0) -> float:
    return 20.0 * math.log10(x) if x > 10 ** (floor / 20.0) else floor


def _pdb(p: float) -> float:
    return 10.0 * math.log10(p) if p > 1e-12 else -120.0


def _r(x: Any, n: int = 1) -> Any:
    return None if x is None else round(float(x), n)


def fmt_t(t: float) -> str:
    t = max(0.0, float(t))
    return f"{int(t // 60)}:{t % 60:04.1f}"


def _mono(x):
    np = _np()
    a = np.asarray(x, dtype="float64")
    return a.mean(axis=1) if a.ndim == 2 else a.reshape(-1)


def frame_db(m, sr: int, win: float = FRAME_S):
    np = _np()
    hop = max(1, int(round(win * sr)))
    n = len(m) // hop
    if n <= 0:
        return np.zeros(0)
    r = np.mean(m[: n * hop].reshape(n, hop) ** 2, axis=1)
    return 10.0 * np.log10(np.maximum(r, 1e-12))


def _pmean_db(vals) -> float | None:
    np = _np()
    v = np.asarray(vals, dtype="float64")
    if not len(v):
        return None
    return _pdb(float(np.mean(10.0 ** (v / 10.0))))


# ---------------------------------------------------------------- birimler (satir / olcu)
def lyric_line_labels(lyrics: Any) -> dict[int, str]:
    """Soz satiri n -> 'Verse 2 · 3. satır' (basliksiz blokta '7. satır'). Metin yalniz okunur."""
    from app.core.beat_lyrics import parse_lyrics
    out: dict[int, str] = {}
    try:
        pl = parse_lyrics(lyrics or "")
    except Exception:
        return out
    for b in pl.get("blocks") or []:
        hdr = str(b.get("header") or "").strip()
        for k, n in enumerate(b.get("lines") or []):
            out[int(n)] = f"{hdr} · {k + 1}. satır" if hdr else f"{int(n) + 1}. satır"
    return out


def _section_at(proj: dict[str, Any], t: float) -> dict[str, Any] | None:
    for s in proj.get("sections") or []:
        try:
            if float(s.get("start")) <= t < float(s.get("end")):
                return s
        except (TypeError, ValueError):
            continue
    return None


def bar_unit(proj: dict[str, Any], t: float) -> dict[str, Any]:
    """t'nin olcusu: bolum (ya da beat/soz koken) basina gore k. olcu. Anahtar takeler arasi sabit."""
    from app.core import beat_transport, beat_warp
    o = beat_warp.grid_origin(proj, t)
    bar = beat_transport.bar_sec(float(proj.get("bpm") or 120.0) or 120.0)
    k = int(math.floor((t - o) / bar + 1e-9))
    sec = _section_at(proj, t)
    name = str((sec or {}).get("name") or "").strip()
    lbl = f"{name} · {k + 1}. ölçü" if name else f"{k + 1}. ölçü"
    return {"key": f"bar:{o:.3f}:{k}", "label": lbl, "kind": "bar", "t0": round(o + k * bar, 4),
            "t1": round(o + (k + 1) * bar, 4)}


def line_units(words: list[dict[str, Any]], lyrics: Any) -> list[dict[str, Any]]:
    """Kelimeler (zaman cizelgesi t0/t1, soz satiri 'line') -> satir birimleri."""
    labels = lyric_line_labels(lyrics)
    by: dict[int, list[dict[str, Any]]] = {}
    for w in words:
        ln = w.get("line")
        if ln is None:
            continue
        by.setdefault(int(ln), []).append(w)
    out = []
    for ln, ws in by.items():
        ws = sorted(ws, key=lambda w: float(w["t0"]))
        out.append({"key": f"line:{ln}", "label": labels.get(ln, f"{ln + 1}. satır"), "kind": "line", "line": ln,
                    "t0": round(float(ws[0]["t0"]), 4), "t1": round(float(ws[-1]["t1"]), 4), "words": ws})
    out.sort(key=lambda u: u["t0"])
    return out


def _unit_for(units: list[dict[str, Any]], t: float, pad: float = 0.12) -> dict[str, Any] | None:
    best, bd = None, 1e9
    for u in units:
        if u["t0"] - pad <= t <= u["t1"] + pad:
            d = 0.0 if u["t0"] <= t <= u["t1"] else min(abs(t - u["t0"]), abs(t - u["t1"]))
            if d < bd:
                best, bd = u, d
    return best


# ---------------------------------------------------------------- ritim
def analyze_rhythm(m, sr: int, proj: dict[str, Any], start: float, units: list[dict[str, Any]] | None,
                   grid: str = DEFAULT_GRID) -> dict[str, Any]:
    from app.core import beat_analysis, beat_warp
    np = _np()
    grid = grid if grid in GRIDS else DEFAULT_GRID
    x = m if sr == beat_analysis.SR else None
    if x is None:
        return {"ok": False, "error": "sr"}
    ons = [start + o for o in beat_analysis.onsets(x)]
    has_bpm = float(proj.get("bpm") or 0) > 0
    rows = []
    for t in ons:
        g = beat_warp.nearest_grid(proj, t, grid)
        rows.append({"t": round(t, 4), "grid_t": round(g, 4), "dev_ms": round((t - g) * 1000.0, 1)})
    if len(rows) < 4:
        return {"ok": False, "error": "few_onsets", "count": len(rows), "grid": grid,
                "why": {"onsets": len(rows)}, "confidence": 0.0}
    devs = np.array([r["dev_ms"] for r in rows])
    off = float(np.median(devs))
    spread = float(np.mean(np.abs(devs - off)))
    mean_abs = float(np.mean(np.abs(devs)))
    style = abs(off) >= STYLE_MIN_MS and spread <= max(12.0, 0.6 * abs(off))
    by_line = bool(units) and all(u["kind"] == "line" for u in units)
    groups: dict[str, dict[str, Any]] = {}
    for r in rows:
        u = _unit_for(units or [], r["t"]) if by_line else None
        if u is None:
            u = bar_unit(proj, r["t"])
        g = groups.setdefault(u["key"], {"key": u["key"], "label": u["label"], "kind": u["kind"],
                                          "t0": u["t0"], "t1": u["t1"], "devs": []})
        g["devs"].append(r["dev_ms"])
    out_units = []
    for g in groups.values():
        d = np.array(g.pop("devs"))
        mean = float(np.mean(d))
        rel = float(np.mean(np.abs(d - off)))
        g.update(n=int(len(d)), mean_ms=_r(mean), mean_abs_ms=_r(float(np.mean(np.abs(d)))), rel_abs_ms=_r(rel),
                 dir="geç" if mean - (off if style else 0.0) > DIR_MS else
                 ("erken" if mean - (off if style else 0.0) < -DIR_MS else "yerinde"))
        g["score_ms"] = g["rel_abs_ms"] if style else g["mean_abs_ms"]
        out_units.append(g)
    out_units.sort(key=lambda u: u["t0"])
    worst = sorted([u for u in out_units if u["n"] >= 2], key=lambda u: (-u["score_ms"], u["t0"]))[:3]
    conf = min(1.0, len(rows) / 24.0) * (1.0 if by_line else 0.8) * (1.0 if has_bpm else 0.4)
    if not proj.get("sections") and not any(t.get("role") == "beat" and t.get("clips") for t in proj.get("tracks") or []):
        conf *= 0.6                                   # izgara kokeni tahmini (0 sn)
    note = ""
    if style:
        note = f"Tüm take ~{abs(off):.0f} ms {'geride' if off > 0 else 'önde'}: sabit kayma, tarz olabilir (laid-back)."
    # rastgele seviye: izgaraya hic oturmayan baslangiclarin |sapma| ortalamasi adim/4. Olculen buna yakinsa ritim
    # ifadesi guvenilmez (triplet/serbest akis, yanlis BPM ya da izgara kokeni) -> oneriye donusmez.
    step_ms = float(beat_warp.grid_step(proj.get("bpm"), grid)) * 1000.0
    chance_ms = step_ms / 4.0
    locked = spread < 0.75 * chance_ms              # sabit kayma (laid-back) kilitli sayilir: medyan etrafindaki dagilima bakilir
    if not locked:
        conf *= 0.25
        note = (f"Heceler {grid} ızgarasına rastgele dağılmış gibi (dağılım {spread:.0f} ms, rastgele ≈ {chance_ms:.0f} ms): "
                f"triplet/serbest akış olabilir ya da BPM/ızgara başlangıcı yanlış; ritim yorumu bu yüzden güvenilir değil.")
    return {"ok": True, "grid": grid, "locked": bool(locked), "chance_ms": _r(chance_ms), "basis": "line" if by_line else "bar", "count": len(rows),
            "offset_ms": _r(off), "spread_ms": _r(spread), "mean_abs_ms": _r(mean_abs),
            "max_ms": _r(float(np.max(np.abs(devs)))), "style_offset": bool(style), "note": note,
            "units": out_units, "worst": [u["key"] for u in worst], "confidence": round(conf, 2),
            "why": {"onsets": len(rows), "median_dev_ms": _r(off), "spread_ms": _r(spread), "bpm": proj.get("bpm"),
                    "grid": grid, "chance_ms": _r(chance_ms)}, "onsets": rows[:400]}


# ---------------------------------------------------------------- seviye
def clip_events(m, sr: int, start: float, thr: float = CLIP_THR) -> list[float]:
    """Kirpma olaylari (zaman cizelgesi sn): >= thr ardisik 2+ ornek ya da tam olcek (0.999+) tek ornek."""
    np = _np()
    a = np.abs(m)
    hot = a >= thr
    if not hot.any():
        return []
    idx = np.flatnonzero(hot)
    ev: list[float] = []
    i = 0
    while i < len(idx):
        j = i
        while j + 1 < len(idx) and idx[j + 1] == idx[j] + 1:
            j += 1
        if j > i or a[idx[i]] >= 0.999:
            t = float(start + idx[i] / sr)
            if not ev or t - ev[-1] > CLIP_MERGE_S:
                ev.append(round(t, 3))
        i = j + 1
    return ev


def analyze_level(m, sr: int, start: float, units: list[dict[str, Any]], floor_db: float | None) -> dict[str, Any]:
    np = _np()
    peak = _db(float(np.max(np.abs(m)))) if len(m) else -120.0
    fdb = frame_db(m, sr)
    if not len(fdb):
        return {"ok": False, "error": "too_short", "confidence": 0.0}
    top = float(np.max(fdb))
    gate = max((floor_db if floor_db is not None else -90.0) + 10.0, top - 40.0)
    act = fdb > gate
    avg = _pmean_db(fdb[act]) if act.any() else None
    ev = clip_events(m, sr, start)
    ft = start + (np.arange(len(fdb)) + 0.5) * FRAME_S
    rows = []
    for u in units:
        sel = act & (ft >= u["t0"]) & (ft <= u["t1"])
        lv = _pmean_db(fdb[sel]) if sel.sum() >= 2 else None
        if lv is not None:
            rows.append({"key": u["key"], "label": u["label"], "t0": u["t0"], "t1": u["t1"], "level_db": _r(lv)})
    med = float(np.median([r["level_db"] for r in rows])) if rows else None
    quiet = []
    for r in rows:
        r["rel_db"] = _r(r["level_db"] - med) if med is not None else None
        if med is not None and r["level_db"] < med - QUIET_REL_DB:
            quiet.append(r["key"])
    gain = None
    if avg is not None:
        gain = min(TARGET_AVG_DB - avg, PEAK_MAX_DB - peak)
        gain = float(round(gain))
    status = "patlıyor" if ev else ("kısık" if gain is not None and gain >= GAIN_OK_DB else
                                    ("yüksek" if gain is not None and gain <= -GAIN_OK_DB else "iyi"))
    conf = min(1.0, float(act.sum()) * FRAME_S / 10.0)
    return {"ok": True, "peak_db": _r(peak), "avg_db": _r(avg), "clip_count": len(ev), "clips": ev[:40],
            "units": rows, "quiet": quiet, "gain_db": gain, "status": status, "confidence": round(conf, 2),
            "why": {"peak_db": _r(peak), "active_avg_db": _r(avg), "active_s": _r(float(act.sum()) * FRAME_S),
                    "unit_median_db": _r(med), "clip_threshold_dbfs": _r(_db(CLIP_THR), 2),
                    "target_avg_db": TARGET_AVG_DB, "peak_max_db": PEAK_MAX_DB}}


# ---------------------------------------------------------------- nefes
def _word_level(fdb, ft, w) -> float | None:
    sel = (ft >= float(w["t0"])) & (ft <= float(w["t1"]))
    if sel.sum() == 0:
        np = _np()
        i = int(np.argmin(np.abs(ft - (float(w["t0"]) + float(w["t1"])) / 2.0)))
        return float(fdb[i])
    return _pmean_db(fdb[sel])


def analyze_breath(m, sr: int, start: float, units: list[dict[str, Any]], pitch: dict[str, Any] | None = None) -> dict[str, Any]:
    from app.core import beat_clean
    np = _np()
    regs = beat_clean.detect_breaths(m.astype("float32"), sr)
    lines = [u for u in units if u["kind"] == "line"]
    words = sorted([w for u in lines for w in u["words"]], key=lambda w: float(w["t0"]))
    events = []
    for r0, r1, _ in regs:
        t0, t1 = start + float(r0), start + float(r1)
        pos, line_key, lbl = "bilinmiyor", "", ""
        if words:
            prev = [w for w in words if float(w["t1"]) <= t0 + 0.05]
            nxt = [w for w in words if float(w["t0"]) >= t1 - 0.05]
            pw, nw = (prev[-1] if prev else None), (nxt[0] if nxt else None)
            if pw is not None and nw is not None and pw.get("line") == nw.get("line"):
                pos = "satır ortası"
                u = next((u for u in lines if u.get("line") == pw.get("line")), None)
                line_key, lbl = (u["key"], u["label"]) if u else ("", "")
            elif nw is not None:
                pos = "satır başı"
                u = next((u for u in lines if u.get("line") == nw.get("line")), None)
                line_key, lbl = (u["key"], u["label"]) if u else ("", "")
            else:
                pos = "satır sonu"
        events.append({"t0": round(t0, 3), "t1": round(t1, 3), "pos": pos, "key": line_key, "label": lbl})
    fdb = frame_db(m, sr, 0.01)
    ft = start + (np.arange(len(fdb)) + 0.5) * 0.01
    ends = []
    for u in lines:
        ws = u["words"]
        if len(ws) < 3:
            continue
        lv = [_word_level(fdb, ft, w) for w in ws]
        if any(v is None for v in lv):
            continue
        rest = _pmean_db(lv[:-1])
        drop = (rest - lv[-1]) if rest is not None else 0.0
        st_drop = None
        if pitch is not None and len(pitch.get("t", [])):
            pt, pm = np.asarray(pitch["t"]) + start, np.asarray(pitch["midi"])

            def med(a, b):
                s = (pt >= a) & (pt <= b) & (pm > 0)
                return float(np.median(pm[s])) if s.sum() >= 3 else None
            last = med(float(ws[-1]["t0"]), float(ws[-1]["t1"]))
            body = med(float(ws[0]["t0"]), float(ws[-2]["t1"]))
            if last is not None and body is not None:
                st_drop = body - last
        ends.append({"key": u["key"], "label": u["label"], "t": round(float(ws[-1]["t0"]), 3), "drop_db": _r(drop),
                     "pitch_drop_st": _r(st_drop), "flag": bool(drop >= END_DROP_DB or (st_drop or 0.0) >= END_DROP_ST)})
    mid = [e for e in events if e["pos"] == "satır ortası"]
    flagged = [e for e in ends if e["flag"]]
    conf = (0.7 if words else 0.4) if regs or ends else (0.6 if words else 0.3)
    return {"ok": True, "count": len(events), "events": events[:60], "mid_line": len(mid),
            "line_ends": ends, "end_drops": [e["key"] for e in flagged],
            "avg_end_drop_db": _r(float(np.mean([e["drop_db"] for e in ends]))) if ends else None,
            "has_words": bool(words), "confidence": round(conf, 2),
            "why": {"breaths": len(events), "mid_line": len(mid), "lines_checked": len(ends),
                    "end_drop_threshold_db": END_DROP_DB, "pitch_drop_threshold_st": END_DROP_ST}}


# ---------------------------------------------------------------- oda
def detect_plosives(m, sr: int, start: float = 0.0) -> list[float]:
    """100 Hz alti kisa darbeler (pop): 1024 FFT / 5 ms adim; LF payi >= %60, LF >= -30 dBFS, 30 ms oncesine gore
    +15 dB yukselis, en cok 80 ms suren kosu. Zaman cizelgesi sn."""
    np = _np()
    nwin, hop = 1024, int(0.005 * sr)
    if len(m) < nwin * 2:
        return []
    nfr = 1 + (len(m) - nwin) // hop
    out_lf = np.empty(nfr)
    out_all = np.empty(nfr)
    f = np.fft.rfftfreq(nwin, 1.0 / sr)
    lo = f <= PLOSIVE_HZ
    lo[0] = False
    w = np.hanning(nwin)
    norm = float(np.sum(w ** 2)) * nwin / 2.0
    for s in range(0, nfr, 2048):
        e = min(nfr, s + 2048)
        idx = np.arange(nwin)[None, :] + hop * np.arange(s, e)[:, None]
        P = np.abs(np.fft.rfft(m[idx] * w[None, :], axis=1)) ** 2 / norm
        out_lf[s:e] = P[:, lo].sum(axis=1)
        out_all[s:e] = P[:, 1:].sum(axis=1)
    lf_db = 10.0 * np.log10(np.maximum(out_lf, 1e-12))
    share = out_lf / np.maximum(out_all, 1e-12)
    back = int(round(0.03 / 0.005))
    cand = (share >= 0.6) & (lf_db >= -30.0)
    ev: list[float] = []
    i = 0
    max_run = int(0.08 / 0.005) + 4                  # pencere boyu (~21 ms) kosuyu uzatir
    while i < nfr:
        if not cand[i]:
            i += 1
            continue
        j = i
        while j + 1 < nfr and cand[j + 1]:
            j += 1
        pre = float(lf_db[max(0, i - back)])
        peak = float(np.max(lf_db[i:j + 1]))
        if j - i + 1 <= max_run and peak - pre >= 15.0:
            t = start + (i * hop + nwin / 2.0) / sr
            if not ev or t - ev[-1] > 0.1:
                ev.append(round(t, 3))
        i = j + 1
    return ev


def analyze_room(m, sr: int, start: float, avg_db: float | None) -> dict[str, Any]:
    from app.core import beat_clean, beat_vocalref
    np = _np()
    prof = beat_clean.noise_profile(m.astype("float32"), sr)
    floor = float(prof["floor_db"])
    sep = (avg_db - floor) if avg_db is not None else None
    noise_conf = 0.8 if sep is not None and sep >= 20.0 else 0.3
    noise_rating = "iyi" if floor < NOISE_GOOD else ("orta" if floor < NOISE_OK else "kötü")
    try:
        rv = beat_vocalref._reverb_metrics(np.asarray(m, dtype="float64"), sr)
    except Exception as exc:
        log.debug("yanki olculemedi: %s", exc)
        rv = {}
    tail, cls, n_off = rv.get("rev_tail_db"), str(rv.get("rev_class") or ""), int(rv.get("offsets") or 0)
    if n_off < 3 or tail is None:
        label = "bilinmiyor"
    elif cls in ("plate", "buyuk_salon") or tail > -20.0:
        label = "yankılı"
    elif cls == "kisa_oda" and tail > -30.0:
        label = "orta"
    else:
        label = "kuru"
    pl = detect_plosives(m, sr, start)
    return {"ok": True, "noise_db": _r(floor), "noise_rating": noise_rating, "noise_at": [round(start + prof["t0"], 3),
                                                                                         round(start + prof["t1"], 3)],
            "reverb": label, "rev_tail_db": tail, "rt_s": rv.get("rt_s"), "rev_class": cls,
            "plosives": pl[:40], "plosive_count": len(pl),
            "confidence": {"noise": noise_conf, "reverb": round(min(1.0, n_off / 12.0), 2), "plosive": 0.6},
            "why": {"noise_floor_db": _r(floor), "vocal_minus_floor_db": _r(sep), "rev_tail_db": tail,
                    "rt_s": rv.get("rt_s"), "word_ends": n_off, "plosive_hz": PLOSIVE_HZ}}


# ---------------------------------------------------------------- oneriler
def _lbl_of(rep: dict[str, Any], key: str) -> str:
    for part in ("rhythm", "level"):
        for u in (rep.get(part) or {}).get("units") or []:
            if u.get("key") == key:
                return u.get("label") or ""
    return ""


def suggestions(rep: dict[str, Any]) -> list[dict[str, Any]]:
    """Oncelik puanli adaylar -> (puan azalan, kimlik) ile en cok 3. Soz yazimina ait oneri YOK (yalniz performans/oda)."""
    c: list[dict[str, Any]] = []
    lv, rh, br, rm = rep.get("level") or {}, rep.get("rhythm") or {}, rep.get("breath") or {}, rep.get("room") or {}
    if lv.get("clip_count"):
        t = lv["clips"][0]
        where = rep.get("where_at", {}).get(str(t)) or fmt_t(t)
        c.append({"id": "clip", "prio": 100, "t": t, "where": where,
                  "text": f"Ses {lv['clip_count']} yerde patladı (ilki {where}): giriş kazancını ~6 dB düşür ya da "
                          f"o bölümleri mikrofondan bir karış geride oku.",
                  "why": "Kırpılan (0 dBFS'e dayanan) tepe sonradan düzeltilemez; kayıtta tepe −6 dBFS civarında kalsın."})
    if (rm.get("plosive_count") or 0) >= 2:
        t = rm["plosives"][0]
        c.append({"id": "plosive", "prio": 70 + min(10, rm["plosive_count"]), "t": t, "where": fmt_t(t),
                  "text": f"P/B patlaması {rm['plosive_count']} yerde (ilki {fmt_t(t)}): pop filtresi kullan ya da "
                          f"mikrofonu ağzının 15-20° yanına çevir.",
                  "why": "Patlamalı ünsüzlerin hava darbesi 100 Hz altında güm sesi yapar; açı ve filtre darbeyi kapsülden uzak tutar."})
    if rh.get("ok") and rh.get("worst") and rh.get("locked", True):
        u = next((x for x in rh["units"] if x["key"] == rh["worst"][0]), None)
        if u and (u.get("score_ms") or 0) >= LINE_BAD_MS:
            d = u["dir"]
            ms = abs(u["mean_ms"] - (rh["offset_ms"] if rh.get("style_offset") else 0.0))
            txt = (f"{u['label']}: vuruştan ortalama {ms:.0f} ms {d} kaldın — o satırı metronom açık, ilk heceyi vuruşa "
                   f"oturtarak tekrar oku." if d in ("geç", "erken") else
                   f"{u['label']}: heceler vuruş çevresinde dağınık (±{u['score_ms']:.0f} ms) — yavaş tempoda bir kez "
                   f"çalışıp sonra tekrar oku.")
            c.append({"id": "rhythm", "prio": 60 + min(30, int(u["score_ms"] - LINE_BAD_MS)), "t": u["t0"],
                      "where": u["label"], "key": u["key"], "text": txt,
                      "why": f"Izgara {rh['grid']}; bu {('satırda' if u['kind'] == 'line' else 'ölçüde')} {u['n']} hece, "
                             f"ortalama sapma {u['mean_ms']:+.0f} ms."})
    if lv.get("quiet"):
        k = lv["quiet"][0]
        u = next((x for x in lv["units"] if x["key"] == k), None)
        if u:
            c.append({"id": "quiet", "prio": 55, "t": u["t0"], "where": u["label"], "key": k,
                      "text": f"{u['label']} kısık kaldı ({u['rel_db']:+.0f} dB): o kısmı 5 cm daha yakından ya da "
                              f"aynı enerjiyle oku.",
                      "why": "Take'in geri kalanından 8 dB+ düşük kısımlar miksde kaybolur; kompresör de gürültüyü birlikte yükseltir."})
    if lv.get("gain_db") is not None and lv["gain_db"] >= 4 and not lv.get("clip_count"):
        c.append({"id": "gain", "prio": 50, "t": None, "where": "tüm take",
                  "text": f"Genel seviye düşük (ortalama {lv['avg_db']:.0f} dBFS): giriş kazancını ~{lv['gain_db']:+.0f} dB artır.",
                  "why": f"Hedef aktif vokal ≈ {TARGET_AVG_DB:.0f} dBFS, tepe ≤ {PEAK_MAX_DB:.0f} dBFS; düşük kayıt gürültü tabanına yaklaşır."})
    if rm.get("noise_rating") == "kötü":
        c.append({"id": "noise", "prio": 52, "t": None, "where": "sessiz aralıklar",
                  "text": f"Ortam gürültüsü yüksek ({rm['noise_db']:.0f} dBFS): fan/klima/buzdolabını kapat, mikrofonun "
                          f"arkasını gürültü kaynağına çevir.",
                  "why": f"Sessiz aralıkta taban {rm['noise_db']:.0f} dBFS (iyi: −60 altı)."})
    elif rm.get("noise_rating") == "orta":
        c.append({"id": "noise", "prio": 25, "t": None, "where": "sessiz aralıklar",
                  "text": f"Ortam gürültüsü orta ({rm['noise_db']:.0f} dBFS): daha sessiz bir saatte ya da kapı-pencere kapalı kaydet.",
                  "why": "Taban −60 dBFS altında olunca temizleme gerekmez."})
    if rm.get("reverb") == "yankılı":
        c.append({"id": "reverb", "prio": 48, "t": None, "where": "oda",
                  "text": "Oda yankılı: arkana battaniye/yorgan as ya da dolap önüne geç, mikrofona 10-15 cm daha yaklaş.",
                  "why": f"Kelime sonu kuyruğu {rm.get('rev_tail_db')} dB (RT ≈ {rm.get('rt_s')} sn); yankı sonradan temiz silinmez."})
    elif rm.get("reverb") == "orta":
        c.append({"id": "reverb", "prio": 30, "t": None, "where": "oda",
                  "text": "Biraz oda yankısı var: boş duvara dönük kaydetme, arkana bir battaniye as.",
                  "why": f"Kelime sonu kuyruğu {rm.get('rev_tail_db')} dB."})
    if br.get("mid_line"):
        e = next(x for x in br["events"] if x["pos"] == "satır ortası")
        c.append({"id": "breath_mid", "prio": 45 + min(10, br["mid_line"]), "t": e["t0"],
                  "where": e["label"] or fmt_t(e["t0"]),
                  "text": f"{e['label'] or fmt_t(e['t0'])} ortasında nefes aldın ({fmt_t(e['t0'])}): satıra girmeden "
                          f"önce derin nefes al; gerekirse satırı iki nefese böl, cümle aralarında al.",
                  "why": f"{br['mid_line']} nefes kelimeler arasında, aynı satırın içinde duyuldu."})
    if br.get("end_drops"):
        k = br["end_drops"][0]
        e = next(x for x in br["line_ends"] if x["key"] == k)
        n = len(br["end_drops"])
        c.append({"id": "line_end", "prio": 40 + min(10, n), "t": e["t"], "where": e["label"], "key": k,
                  "text": f"Satır sonları düşüyor ({n} satır; ör. {e['label']}: son kelime {e['drop_db']:.0f} dB kısık"
                          f"{', perde ' + format(e['pitch_drop_st'], '.0f') + ' yarım ton aşağı' if (e.get('pitch_drop_st') or 0) >= END_DROP_ST else ''}"
                          f"): son heceye kadar nefesi koru, satırı bilerek bitir.",
                  "why": f"Son kelime satırın geri kalanından {END_DROP_DB:.0f} dB+ düşükse sözler sonda yutulur."})
    c.sort(key=lambda x: (-x["prio"], x["id"]))
    return c[:MAX_TIPS]


def _summary(rep: dict[str, Any]) -> str:
    parts = []
    rh, lv, br, rm = rep.get("rhythm") or {}, rep.get("level") or {}, rep.get("breath") or {}, rep.get("room") or {}
    if rh.get("ok") and rh.get("locked") is False:
        parts.append("ritim ızgaraya oturmuyor (yorum yok)")
    elif rh.get("ok"):
        parts.append(f"ritim ±{rh['spread_ms' if rh.get('style_offset') else 'mean_abs_ms']:.0f} ms"
                     + (f" (sabit {rh['offset_ms']:+.0f} ms)" if rh.get("style_offset") else ""))
    if lv.get("ok"):
        parts.append(f"tepe {lv['peak_db']:.1f} dBFS" + (f", {lv['clip_count']} patlama" if lv.get("clip_count") else ""))
    if br.get("ok") and br.get("has_words"):
        parts.append(f"{br['mid_line']} satır ortası nefes")
    if rm.get("ok"):
        parts.append(f"oda {rm['reverb']}, gürültü {rm['noise_rating']}")
    return " · ".join(parts)


# ---------------------------------------------------------------- tam analiz (saf)
def analyze_take(x, sr: int, proj: dict[str, Any], start: float = 0.0, words: list[dict[str, Any]] | None = None,
                 grid: str = DEFAULT_GRID, engine: str = "") -> dict[str, Any]:
    """x: take'in duyulan kaynak bolumu (mono/stereo, sr = 48000), start: zaman cizelgesindeki baslangici.
    words: zaman cizelgesi kelimeleri [{w, t0, t1, line}] (Whisper/elle); yoksa olcu bazli."""
    np = _np()
    m = _mono(x)
    if sr != SR:
        from app.core import beat_pitch
        m = beat_pitch.decimate_to(m, sr, SR) if sr > SR else np.interp(
            np.arange(int(len(m) * SR / sr)) * (sr / SR), np.arange(len(m)), m)
        sr = SR
    units = line_units(words, proj.get("lyrics") or "") if words else []
    notes = []
    if not units:
        notes.append("Kelime zamanı yok (Whisper kurulu değil ya da transkript yok): ritim ve seviye satır yerine "
                     "ölçü / zaman aralığı bazında; nefes konumu ve satır sonu ölçülmedi.")
    try:
        from app.core import beat_clean
        beat_clean_floor = float(beat_clean.noise_profile(m.astype("float32"), sr)["floor_db"])
    except Exception:
        beat_clean_floor = None
    rhythm = analyze_rhythm(m, sr, proj, start, units, grid)
    lvl_units = units
    if not lvl_units:
        seen: dict[str, dict[str, Any]] = {}
        dur = len(m) / sr
        t = start
        while t < start + dur - 0.05:
            u = bar_unit(proj, t + 1e-4)
            seen.setdefault(u["key"], u)
            t = max(u["t1"], t + 0.05)
        lvl_units = [dict(u, t0=max(u["t0"], start), t1=min(u["t1"], start + dur)) for u in seen.values()]
    level = analyze_level(m, sr, start, lvl_units, beat_clean_floor)
    pitch = None
    if units:
        try:
            from app.core import beat_pitch
            pitch = beat_pitch.yin(m, sr)
        except Exception as exc:
            log.debug("perde olculemedi: %s", exc)
    breath = analyze_breath(m, sr, start, units, pitch)
    room = analyze_room(m, sr, start, level.get("avg_db"))
    rep: dict[str, Any] = {"ver": VER, "start": round(start, 4), "dur": round(len(m) / sr, 3),
                           "basis": "line" if units else "bar", "engine": engine or ("words" if units else ""),
                           "rhythm": rhythm, "level": level, "breath": breath, "room": room, "notes": notes}
    # patlama zamanlarina yer etiketi (satir/olcu)
    wa = {}
    for t in level.get("clips") or []:
        u = _unit_for(lvl_units, t, 0.0)
        wa[str(t)] = f"{u['label']} ({fmt_t(t)})" if u else fmt_t(t)
    rep["where_at"] = wa
    rep["tips"] = suggestions(rep)
    rep["summary"] = _summary(rep)
    return rep


# ---------------------------------------------------------------- proje / gecmis
def coach_dir(pid: str) -> Path:
    from app.core import beat_studio
    d = beat_studio.projects_dir() / "coach" / re.sub(r"[^a-zA-Z0-9_-]", "", str(pid or ""))
    d.mkdir(parents=True, exist_ok=True)
    return d


def _report_file(pid: str, clip_id: str) -> Path:
    return coach_dir(pid) / (re.sub(r"[^a-zA-Z0-9_-]", "", str(clip_id or "")) + ".json")


def load_report(pid: str, clip_id: str) -> dict[str, Any] | None:
    fp = _report_file(pid, clip_id)
    try:
        return json.loads(fp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def list_reports(pid: str, track_id: str = "") -> list[dict[str, Any]]:
    out = []
    for fp in sorted(coach_dir(pid).glob("*.json")):
        try:
            d = json.loads(fp.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if track_id and d.get("track_id") != track_id:
            continue
        out.append(d)
    out.sort(key=lambda d: (float(d.get("created_at") or 0.0), str(d.get("clip_id") or "")))
    return out


def progress(cur: dict[str, Any], prev: list[dict[str, Any]]) -> dict[str, Any]:
    """Ayni satir/olcu anahtarinin en son onceki take'teki ritim puaniyla karsilastirma + take geneli."""
    rows = []
    for u in (cur.get("rhythm") or {}).get("units") or []:
        for p in reversed(prev):
            pu = next((x for x in (p.get("rhythm") or {}).get("units") or [] if x.get("key") == u["key"]), None)
            if pu and pu.get("score_ms") is not None:
                rows.append({"key": u["key"], "label": u["label"], "before_ms": pu["score_ms"], "now_ms": u["score_ms"],
                             "delta_ms": _r(u["score_ms"] - pu["score_ms"]), "from_clip": p.get("clip_id")})
                break
    overall = {}
    if prev:
        p = prev[-1]
        pr, cr = p.get("rhythm") or {}, cur.get("rhythm") or {}
        if pr.get("ok") and cr.get("ok"):
            k = "spread_ms" if cr.get("style_offset") else "mean_abs_ms"
            overall["rhythm_ms"] = [pr.get(k), cr.get(k)]
        overall["clip_count"] = [(p.get("level") or {}).get("clip_count"), (cur.get("level") or {}).get("clip_count")]
        overall["mid_line_breaths"] = [(p.get("breath") or {}).get("mid_line"), (cur.get("breath") or {}).get("mid_line")]
        overall["from_clip"] = p.get("clip_id")
    texts = []
    for r in sorted(rows, key=lambda r: (r["delta_ms"], r["key"]))[:3]:
        if abs(r["delta_ms"]) >= 3:
            texts.append(f"{r['label']}: ritim sapması {r['before_ms']:.0f} → {r['now_ms']:.0f} ms")
    if overall.get("rhythm_ms") and None not in overall["rhythm_ms"]:
        a, b = overall["rhythm_ms"]
        texts.insert(0, f"Take geneli ritim sapması {a:.0f} → {b:.0f} ms")
    return {"lines": rows, "overall": overall, "text": texts}


def _resolve(proj: dict[str, Any], clip_id: str = "", track_id: str = "") -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    trs = proj.get("tracks") or []
    if clip_id:
        for t in trs:
            for c in t.get("clips") or []:
                if c.get("id") == clip_id:
                    return t, c
        return None, None
    tr = next((t for t in trs if t.get("id") == (track_id or "vocal1")), None)
    if tr is None and not track_id:
        tr = next((t for t in trs if t.get("role") == "vocal" and t.get("clips")), None)
    if tr is None or not tr.get("clips"):
        return tr, None
    made = {str(tk.get("id")): float(tk.get("created_at") or 0.0) for tk in tr.get("takes") or []}
    cl = [c for c in tr["clips"] if c.get("path") and not c.get("muted")]
    if not cl:
        return tr, None
    from app.core import beat_clips
    # en son take; ayni take bolunduyse en uzun parcasi
    best = max(enumerate(cl), key=lambda ic: (made.get(str(ic[1].get("take_id")), 0.0),
                                              round(beat_clips.clip_len(beat_clips.normalize(ic[1])), 3), ic[0]))
    return tr, best[1]


def _words_for(proj: dict[str, Any], tr: dict[str, Any], clip: dict[str, Any], transcribe: bool) -> tuple[list[dict[str, Any]], str]:
    from app.core import beat_words
    path = str(clip.get("path") or "")
    if transcribe and beat_words.whisper_available() and not beat_words.read_cached(path):
        try:
            prompt = " ".join(beat_words.lyric_line_texts(proj.get("lyrics") or ""))[:beat_words.PROMPT_MAX]
            beat_words.transcribe_file(path, prompt=prompt, use_whisper=True)
        except Exception as exc:
            log.info("koc: transkript yapilamadi: %s", exc)
    member = {k: v for k, v in clip.items() if k != "comp"}
    try:
        tw = beat_words.timeline_words(proj, tr, member=member)
    except Exception as exc:
        log.debug("koc: kelimeler okunamadi: %s", exc)
        return [], ""
    eng = str(tw.get("engine") or "")
    if eng not in ("whisper", "manual"):
        return [], eng
    return [{"w": w.get("w"), "t0": w["t0"], "t1": w["t1"], "line": w.get("line")} for w in tw.get("words") or []], eng


def coach_report(pid: Any, clip_id: str = "", track_id: str = "", grid: str = DEFAULT_GRID,
                 words: list[dict[str, Any]] | None = None, save: bool = True, transcribe: bool = True) -> dict[str, Any]:
    """pid: proje kimligi ya da proje sozlugu. clip_id verilmezse kanalin (varsayilan vocal1) en son take'i.
    Projeye YAZMAZ (yalniz rapor JSON'u). Dondurur {ok, report} ya da {ok: False, error}."""
    from app.core import beat_clips, beat_studio
    if isinstance(pid, dict):
        proj = pid
    else:
        ld = beat_studio.load_project(str(pid or ""))
        if not ld.get("ok"):
            return {"ok": False, "error": ld.get("error") or "project_not_found"}
        proj = ld["project"]
    tr, clip = _resolve(proj, str(clip_id or ""), str(track_id or ""))
    if tr is None:
        return {"ok": False, "error": "track_not_found" if not clip_id else "clip_not_found"}
    if clip is None:
        return {"ok": False, "error": "no_take"}
    c = beat_clips.normalize(clip)
    path = c["path"]
    if not path or not Path(path).is_file():
        return {"ok": False, "error": "audio_missing"}
    try:
        data, sr = beat_studio._read_audio_np(path, SR)
    except Exception as exc:
        return {"ok": False, "error": f"audio_read: {exc}"[:160]}
    i0, i1 = int(round(c["src_in"] * sr)), int(round(c["src_out"] * sr))
    seg = _mono(data[i0:i1])
    if len(seg) < sr // 2:
        return {"ok": False, "error": "too_short"}
    eng = "given" if words is not None else ""
    if words is None:
        words, eng = _words_for(proj, tr, c, transcribe)
    rep = analyze_take(seg, sr, proj, c["start"], words, grid, eng)
    take = next((tk for tk in tr.get("takes") or [] if tk.get("id") == c["take_id"]), {})
    rep.update(pid=str(proj.get("id") or ""), track_id=str(tr.get("id")), track_name=str(tr.get("name") or ""),
               clip_id=c["id"], take_id=c["take_id"], take_label=str(take.get("label") or ""),
               created_at=round(time.time(), 3))
    if rep["pid"]:
        prev = [r for r in list_reports(rep["pid"], rep["track_id"]) if r.get("clip_id") != c["id"]]
        rep["progress"] = progress(rep, prev)
        if save:
            try:
                fp = _report_file(rep["pid"], c["id"])
                fp.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
                rep["file"] = str(fp)
            except OSError as exc:
                log.warning("koc raporu yazilamadi: %s", exc)
    else:
        rep["progress"] = {"lines": [], "overall": {}, "text": []}
    return {"ok": True, "report": rep}


def strip_for_ui(rep: dict[str, Any]) -> dict[str, Any]:
    """Arayuz/MCP icin hafif kopya (hece listesi atilir)."""
    r = json.loads(json.dumps(rep, ensure_ascii=False))
    (r.get("rhythm") or {}).pop("onsets", None)
    return r
