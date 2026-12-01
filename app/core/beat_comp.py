"""Kami Beat B3: akilli comping onerisi (Logic / Pro Tools 'swipe comping' mantigi).

Destedeki her take ayni satirlari okur (dongu kaydi). Her take'in kelimeleri (beat_words) kelime YUVALARINA hizalanir:
soz metni hizalamasi varsa yuva = soz kelimesinin sirasi (li), yoksa zaman uzerinden dinamik programlama (DTW benzeri,
kelime merkezleri arasi uzaklik + bosluk cezasi). Her (yuva, take) icin puan 0..1:

  netlik     (clarity) : Whisper kelime olasiligi p (tahmini kelimede 0.35, enerji parcasinda notr 0.5)
  seviye     (level)   : kelime RMS'inin o yuvadaki take medyanina yakinligi; kirpma (tepe >= -0.3 dBFS) ve cok kisik
                         (RMS < -45 dBFS) cezasi
  zamanlama  (timing)  : kelime basinin take'ler arasi uzlasi zamanina (medyan) ve 1/16 izgaraya yakinligi
  gurultu    (noise)   : kelime cevresi yerel SNR (kelime RMS'i - cevredeki 300 ms'nin %10'luk RMS tabani)

Toplam = WEIGHTS ile agirlikli ortalama. Cok sik take degistirmek dogal duyulmaz: Viterbi ile en iyi yol, her
gecis SWITCH_COST kadar cezali -> dogal obekler. Gecis noktasi iki take'in de sessiz oldugu yere (iki sinyalin
toplam enerjisinin minimumu) oturtulur. Cikti: comp parcalari + kelime basina gerekce.
Agirliklar gercek vokal kayitlariyla HENUZ kalibre edilmedi (sentetik testlerle dogrulandi).
"""
from __future__ import annotations

import math
from typing import Any

from app.core import beat_clips, beat_words

WEIGHTS = {"clarity": 0.40, "level": 0.20, "timing": 0.25, "noise": 0.15}
WEIGHT_NOTES = {
    "clarity": "Whisper'ın kelimeden emin olması (p): net okunan kelime yüksek",
    "level": "kelime seviyesinin diğer take'lerin medyanına yakınlığı; kırpma ve çok kısık ceza alır",
    "timing": "kelime başının take'ler arası ortak zamana ve 1/16 ızgaraya yakınlığı",
    "noise": "kelime çevresindeki gürültüye göre temizlik (yerel SNR)",
}
SWITCH_COST = 0.08          # her take degisimi (puan birimi)
CLIP_DBFS = -0.3
QUIET_DB = -45.0
LEVEL_RANGE_DB = 9.0
TIMING_RANGE_MS = 80.0
SNR_LO, SNR_HI = 10.0, 40.0
SR = beat_words.ANALYSIS_SR


def _take_label(tr: dict[str, Any], c: dict[str, Any], k: int) -> str:
    tk = next((t for t in tr.get("takes") or [] if t.get("id") == c.get("take_id")), None)
    lbl = str((tk or {}).get("label") or "").strip()
    return f"{k + 1}. take" + (f" ({lbl})" if lbl and not lbl.lower().startswith("take") else "")


def _align_by_time(ref: list[dict[str, Any]], other: list[dict[str, Any]], gap: float = 0.25) -> dict[int, int]:
    """Zaman tabanli monoton hizalama (kelime merkezleri). Dondurur {ref_i: other_j}."""
    n, m = len(ref), len(other)
    if not n or not m:
        return {}
    cr = [(w["t0"] + w["t1"]) / 2 for w in ref]
    co = [(w["t0"] + w["t1"]) / 2 for w in other]
    INF = float("inf")
    D = [[INF] * (m + 1) for _ in range(n + 1)]
    B = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        D[i][0] = i * gap
        B[i][0] = 2
    for j in range(m + 1):
        D[0][j] = j * gap
        B[0][j] = 3
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            d = abs(cr[i - 1] - co[j - 1])
            sub = D[i - 1][j - 1] + (d if d < 0.6 else INF)
            up, left = D[i - 1][j] + gap, D[i][j - 1] + gap
            if sub <= up and sub <= left:
                D[i][j], B[i][j] = sub, 1
            elif up <= left:
                D[i][j], B[i][j] = up, 2
            else:
                D[i][j], B[i][j] = left, 3
    i, j = n, m
    out: dict[int, int] = {}
    while i > 0 and j > 0:
        if B[i][j] == 1:
            out[i - 1] = j - 1
            i, j = i - 1, j - 1
        elif B[i][j] == 2:
            i -= 1
        else:
            j -= 1
    return out


def build_slots(take_words: list[list[dict[str, Any]]]) -> list[list[dict[str, Any] | None]]:
    """take_words[j] = j. take'in kelimeleri (zaman cizelgesi). Dondurur slots[k][j] = kelime ya da None."""
    T = len(take_words)
    use_li = sum(1 for ws in take_words if any(w.get("li") is not None and not w.get("est") for w in ws)) >= 2
    slots: list[list[dict[str, Any] | None]] = []
    if use_li:
        keys: dict[int, list[dict[str, Any] | None]] = {}
        for j, ws in enumerate(take_words):
            for w in ws:
                li = w.get("li")
                if li is None or w.get("extra"):
                    continue
                row = keys.setdefault(int(li), [None] * T)
                if row[j] is None or (row[j].get("est") and not w.get("est")):
                    row[j] = w
        rows = list(keys.values())
    else:
        ref_j = max(range(T), key=lambda j: len(take_words[j])) if T else 0
        ref = take_words[ref_j] if T else []
        rows = [[None] * T for _ in ref]
        for k, w in enumerate(ref):
            rows[k][ref_j] = w
        for j in range(T):
            if j == ref_j:
                continue
            for i, jj in _align_by_time(ref, take_words[j]).items():
                rows[i][j] = take_words[j][jj]
    for r in rows:
        if any(x is not None for x in r):
            slots.append(r)
    slots.sort(key=lambda r: sorted(x["t0"] for x in r if x is not None)[len([x for x in r if x is not None]) // 2])
    return slots


def _median(v: list[float]) -> float:
    s = sorted(v)
    n = len(s)
    return (s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2.0) if n else 0.0


def word_features(w: dict[str, Any], audio) -> dict[str, Any]:
    """Kelimenin kaynak sesindeki olcumleri (kaynak zamani s/e)."""
    import numpy as np
    if audio is None or not len(audio):
        return {"rms_db": None, "peak_db": None, "snr_db": None}
    m = beat_words._mono(audio)
    a, b = int(max(0.0, w["s"]) * SR), int(max(0.0, w["e"]) * SR)
    b = min(b, len(m))
    if b - a < int(0.01 * SR):
        return {"rms_db": None, "peak_db": None, "snr_db": None}
    seg = m[a:b]
    rms = 10.0 * math.log10(float(np.mean(seg * seg)) + 1e-12)
    peak = 20.0 * math.log10(float(np.max(np.abs(seg))) + 1e-12)
    pad = int(0.3 * SR)
    around = np.concatenate([m[max(0, a - pad):a], m[b:b + pad]])
    snr = None
    if len(around) >= int(0.03 * SR):
        _, db = beat_words.rms_db(around, SR)
        if len(db):
            snr = rms - float(np.percentile(db, 10))
    return {"rms_db": round(rms, 2), "peak_db": round(peak, 2), "snr_db": None if snr is None else round(snr, 2)}


def score_slot(row: list[dict[str, Any] | None], feats: list[dict[str, Any] | None], bpm: float) -> list[dict[str, Any] | None]:
    """Bir yuvadaki take'lerin puanlari (0..1) + bilesenleri."""
    live = [j for j, w in enumerate(row) if w is not None]
    rms_l = [feats[j]["rms_db"] for j in live if feats[j] and feats[j]["rms_db"] is not None]
    med_rms = _median(rms_l) if rms_l else None
    med_t0 = _median([row[j]["t0"] for j in live])
    grid = (60.0 / (bpm or 120.0)) / 4.0
    out: list[dict[str, Any] | None] = []
    for j, w in enumerate(row):
        if w is None:
            out.append(None)
            continue
        f = feats[j] or {}
        if w.get("seg") == "energy":
            cl = 0.5
        elif w.get("est"):
            cl = 0.35
        else:
            cl = max(0.0, min(1.0, float(w.get("p") or 0.0)))
        lv = 0.5
        if f.get("rms_db") is not None and med_rms is not None:
            lv = max(0.0, 1.0 - abs(f["rms_db"] - med_rms) / LEVEL_RANGE_DB)
            if f.get("peak_db") is not None and f["peak_db"] >= CLIP_DBFS:
                lv *= 0.3
            if f["rms_db"] < QUIET_DB:
                lv *= 0.3
        dev_ms = (w["t0"] - med_t0) * 1000.0
        cons = max(0.0, 1.0 - abs(dev_ms) / TIMING_RANGE_MS) if len(live) > 1 else 1.0
        gd = abs(w["t0"] - round(w["t0"] / grid) * grid) / (grid / 2.0)
        tm = 0.7 * cons + 0.3 * max(0.0, 1.0 - gd)
        nz = 0.5 if f.get("snr_db") is None else max(0.0, min(1.0, (f["snr_db"] - SNR_LO) / (SNR_HI - SNR_LO)))
        comp = {"clarity": round(cl, 3), "level": round(lv, 3), "timing": round(tm, 3), "noise": round(nz, 3)}
        total = sum(WEIGHTS[k] * comp[k] for k in WEIGHTS) / sum(WEIGHTS.values())
        out.append({"score": round(total, 4), "parts": comp, "dev_ms": round(dev_ms, 1), "p": round(cl, 3),
                    "clipped": bool(f.get("peak_db") is not None and f["peak_db"] >= CLIP_DBFS),
                    "rms_db": f.get("rms_db"), "snr_db": f.get("snr_db")})
    return out


def viterbi(scores: list[list[dict[str, Any] | None]], switch_cost: float = SWITCH_COST) -> list[int]:
    """En yuksek toplam puan - gecis cezasi yolu. scores[k][j] None = o take'te kelime yok (secilemez)."""
    if not scores:
        return []
    T = len(scores[0])
    NEG = -1e18
    best = [(s["score"] if s else NEG) for s in scores[0]]
    back: list[list[int]] = []
    for row in scores[1:]:
        nb, bk = [], []
        for j in range(T):
            if row[j] is None:
                nb.append(NEG)
                bk.append(0)
                continue
            cands = [(best[i] - (switch_cost if i != j else 0.0), i) for i in range(T)]
            v, i = max(cands, key=lambda x: (x[0], -abs(x[1] - j)))
            nb.append(v + row[j]["score"])
            bk.append(i)
        best = nb
        back.append(bk)
    j = max(range(T), key=lambda x: best[x])
    path = [j]
    for bk in reversed(back):
        j = bk[j]
        path.append(j)
    return list(reversed(path))


def _reason(k: int, ch: int, row: list[dict[str, Any] | None], label: str) -> str:
    me = row[ch]
    others = [s for j, s in enumerate(row) if s is not None and j != ch]
    bits = []
    if me is None:
        return f"{label}"
    if not others:
        return f"{label}: yalnız bu take'te var"
    best_other = max(others, key=lambda s: s["score"])
    if me["p"] >= max(o["p"] for o in others) + 0.05:
        bits.append(f"daha net ({me['p']:.2f})")
    if abs(me["dev_ms"]) <= 25:
        bits.append("zamanında")
    elif me["parts"]["timing"] > best_other["parts"]["timing"] + 0.1:
        bits.append("zamanlaması daha iyi")
    if any(o["clipped"] for o in others) and not me["clipped"]:
        bits.append("kırpma yok")
    if me["parts"]["noise"] > best_other["parts"]["noise"] + 0.15:
        bits.append("daha temiz")
    if me["score"] + 1e-9 < best_other["score"]:
        bits.append("geçiş azaltıldı (komşularıyla aynı take)")
    if not bits:
        bits.append(f"puan {me['score']:.2f}")
    return f"{label}: " + ", ".join(bits)


def _cut_point(a_w: dict[str, Any], b_w: dict[str, Any], a_audio, a_clip, b_audio, b_clip) -> float:
    """A kelimesinin bitisi ile B kelimesinin basi arasinda, iki take'in toplam enerjisinin en dusuk oldugu an."""
    import numpy as np
    lo, hi = sorted((a_w["t1"], b_w["t0"]))
    lo, hi = lo - 0.03, hi + 0.03
    ts = np.arange(lo, hi + 1e-9, 0.002)
    if not len(ts):
        return (a_w["t1"] + b_w["t0"]) / 2.0
    tot = np.zeros(len(ts))
    for au, c in ((a_audio, a_clip), (b_audio, b_clip)):
        if au is None or not len(au):
            continue
        m = beat_words._mono(au)
        src = (ts - float(c["start"]) + float(c["src_in"])) * SR
        w = int(0.005 * SR)
        for k, x in enumerate(src):
            i = int(x)
            if w <= i < len(m) - w:
                seg = m[i - w:i + w]
                tot[k] += float(np.mean(seg * seg))
    mid_lo, mid_hi = min(a_w["t1"], b_w["t0"]), max(a_w["t1"], b_w["t0"])
    # kelime icine kesme koyma: A kelimesinin ortasindan once, B kelimesinin ortasindan sonra kesilmez
    lim_lo = (a_w["t0"] + a_w["t1"]) / 2.0
    lim_hi = (b_w["t0"] + b_w["t1"]) / 2.0
    ok = (ts >= lim_lo) & (ts <= lim_hi)
    if not ok.any():
        return round((mid_lo + mid_hi) / 2.0, 4)
    tot[~ok] = np.inf
    return round(float(ts[int(np.argmin(tot))]), 4)


def suggest(proj: dict[str, Any], track_id: str, stack_id: str, switch_cost: float = SWITCH_COST) -> dict[str, Any]:
    """Destenin comp onerisi (projeye yazmaz). Transkriptler onbellekte olmali (beat_words.transcribe_track)."""
    tr = next((t for t in proj.get("tracks") or [] if t.get("id") == track_id), None)
    if tr is None:
        return {"ok": False, "error": "track_not_found"}
    clips = tr.get("clips") or []
    members = beat_clips.stack_members(clips, stack_id)
    if len(members) < 2:
        return {"ok": False, "error": "stack_not_found_or_single"}
    holder = beat_clips.comp_holder(clips, stack_id)
    take_words, audio, missing = [], [], []
    cache: dict[str, Any] = {}
    for m in members:
        mm = {k: v for k, v in m.items() if k != "comp"}
        tw = beat_words.timeline_words(proj, tr, member=mm)
        if tw["missing"]:
            missing.append(m.get("id"))
        take_words.append(tw["words"])
        p = str(m.get("path") or "")
        if p not in cache:
            try:
                cache[p] = beat_words._read_audio(p)
            except Exception:
                cache[p] = None
        audio.append(cache[p])
    if missing:
        return {"ok": False, "error": "not_transcribed", "clips": missing}
    slots = build_slots(take_words)
    if not slots:
        return {"ok": False, "error": "no_words"}
    bpm = float(proj.get("bpm") or 120.0)
    scores = []
    for row in slots:
        feats = [word_features(w, audio[j]) if w is not None else None for j, w in enumerate(row)]
        scores.append(score_slot(row, feats, bpm))
    path = viterbi(scores, switch_cost)
    labels = [_take_label(tr, m, k) for k, m in enumerate(members)]
    hs, he = beat_clips.clip_bounds(holder)
    parts: list[dict[str, Any]] = []
    words_out = []
    cur_t = hs
    for k, (row, ch) in enumerate(zip(slots, path)):
        w = row[ch]
        words_out.append({"slot": k, "w": w.get("w") or "", "t0": w["t0"], "t1": w["t1"], "take": ch + 1,
                          "clip_id": str(members[ch].get("id")), "score": scores[k][ch]["score"],
                          "scores": [None if s is None else s["score"] for s in scores[k]],
                          "reason": _reason(k, ch, scores[k], labels[ch])})
        if k + 1 < len(slots) and path[k + 1] != ch:
            nw = slots[k + 1][path[k + 1]]
            cut = _cut_point(w, nw, audio[ch], members[ch], audio[path[k + 1]], members[path[k + 1]])
            cut = max(cur_t + beat_clips.MIN_LEN, min(cut, he - beat_clips.MIN_LEN))
            parts.append({"t0": round(cur_t, 4), "t1": round(cut, 4), "clip_id": str(members[ch].get("id")), "take": ch + 1})
            cur_t = cut
    parts.append({"t0": round(cur_t, 4), "t1": round(he, 4), "clip_id": str(members[path[-1]].get("id")), "take": path[-1] + 1})
    switches = sum(1 for a, b in zip(path, path[1:]) if a != b)
    used = sorted({p["take"] for p in parts})
    summary = (f"{len(slots)} kelime yuvası, {len(members)} take: " + ", ".join(f"{labels[t - 1]}" for t in used) +
               f" kullanıldı; {switches} geçiş.")
    return {"ok": True, "track_id": track_id, "stack_id": stack_id, "parts": parts, "words": words_out,
            "switches": switches, "takes": [{"take": k + 1, "clip_id": str(m.get("id")), "label": labels[k]}
                                            for k, m in enumerate(members)],
            "weights": dict(WEIGHTS), "weight_notes": dict(WEIGHT_NOTES), "switch_cost": switch_cost,
            "summary": summary}


def word_take_scores(proj: dict[str, Any], tr: dict[str, Any], stack_id: str, t0: float, t1: float) -> list[dict[str, Any]]:
    """Sag tik 'baska take'ten al' alt menusu: [t0, t1) araligindaki kelime icin her take'in puani (yoksa None)."""
    clips = tr.get("clips") or []
    members = beat_clips.stack_members(clips, stack_id)
    rows = []
    bpm = float(proj.get("bpm") or 120.0)
    cand: list[dict[str, Any] | None] = []
    feats = []
    for m in members:
        mm = {k: v for k, v in m.items() if k != "comp"}
        ws = beat_words.timeline_words(proj, tr, member=mm)["words"]
        best = None
        for w in ws:
            ov = min(w["t1"], t1) - max(w["t0"], t0)
            if ov > 0 and (best is None or ov > best[0]):
                best = (ov, w)
        w = best[1] if best else None
        cand.append(w)
        try:
            au = beat_words._read_audio(str(m.get("path"))) if w is not None else None
        except Exception:
            au = None
        feats.append(word_features(w, au) if w is not None else None)
    sc = score_slot(cand, feats, bpm) if any(c is not None for c in cand) else [None] * len(members)
    for k, (m, s) in enumerate(zip(members, sc)):
        rows.append({"take": k + 1, "clip_id": str(m.get("id")), "label": _take_label(tr, m, k),
                     "score": None if s is None else s["score"], "p": None if s is None else s["p"]})
    return rows
