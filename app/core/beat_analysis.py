"""Kami Beat B1: MCP "dinleme" — Claude kulakla duyamaz, sayisal geri bildirim.

Olcumler (48 kHz, (N,2) float32):
  - ITU-R BS.1770-4 / EBU R128: K-agirlik (iki biquad; FIR'e cevrilmis durtu yaniti + FFT overlap-add, scipy yok),
    400 ms / %75 ortusmeli bloklar, mutlak -70 LUFS + goreli -10 LU kapisi -> entegre LUFS; 3 sn kisa donem tepe.
  - Gercek tepe: 4x FFT ust ornekleme (parca parca, kenar paylari atilir).
  - RMS, ornek tepe, clipping (|x| >= 0.999 ardisik ornekler, sure), gurultu tabani (50 ms pencere RMS'lerinin
    5. yuzdeligi, dijital sessizlik haric), 5 bant spektral denge (beat_reference.band_profile), stereo korelasyon +
    genislik (S/M), vokal/beat orani (dB, entegre LUFS farki), maskeleme ipucu (1-4 kHz'te beat - vokal enerjisi).
  - Take karsilastirmasi: seviye, gurultu tabani, SNR, clipping, hece baslangiclarinin beat izgarasina (1/16)
    sapmasi (ms) -> puan + en iyi take.
Yorumlar 2-5 maddelik Turkce, sayilardan turetilir (kural tabanli; "kaba" esikler acikca belirtilir).
"""
from __future__ import annotations

import math
from typing import Any

SR = 48000
_ABS_GATE = -70.0
_REL_GATE = -10.0
_FIR_LEN = 8192
_FIR_CACHE: dict[int, Any] = {}

# BS.1770 K-agirlik katsayilari (48 kHz)
_K1_B = (1.53512485958697, -2.69169618940638, 1.19839281085285)
_K1_A = (1.0, -1.69065929318241, 0.73248077421585)
_K2_B = (1.0, -2.0, 1.0)
_K2_A = (1.0, -1.99004745483398, 0.99007225036621)

# Kaba "dengeli rap/pop miksi" bant profili (toplam enerjiye oran, dB). Yorumda yalniz >= 6 dB sapma soylenir.
BAND_REF = {"low": -3.5, "mid": -5.5, "highmid": -13.0, "bright": -20.0, "air": -27.0}
BAND_NAMES = {"low": "alçak (20-250 Hz)", "mid": "orta (250 Hz-2 kHz)", "highmid": "üst orta (2-6 kHz)",
              "bright": "parlaklık (6-10 kHz)", "air": "hava (10-16 kHz)"}


def _db(x: float, floor: float = -120.0) -> float:
    return round(max(floor, 20.0 * math.log10(max(float(x), 1e-12))), 2)


def _k_fir():
    """K-agirlik IIR'inin ilk _FIR_LEN ornegi (geri kalan enerji ihmal edilebilir: kutup yaricapi <= 0.995)."""
    import numpy as np
    h = _FIR_CACHE.get(SR)
    if h is not None:
        return h
    imp = np.zeros(_FIR_LEN)
    imp[0] = 1.0
    out = imp
    for b, a in ((_K1_B, _K1_A), (_K2_B, _K2_A)):
        y = np.zeros(_FIR_LEN)
        x1 = x2 = y1 = y2 = 0.0
        for n in range(_FIR_LEN):
            x0 = out[n]
            y0 = b[0] * x0 + b[1] * x1 + b[2] * x2 - a[1] * y1 - a[2] * y2
            y[n] = y0
            x2, x1, y2, y1 = x1, x0, y1, y0
        out = y
    _FIR_CACHE[SR] = out
    return out


def k_weight(x):
    """(N,) ya da (N,C) -> K-agirlikli (ayni boy). FFT overlap-add."""
    import numpy as np
    x = np.asarray(x, dtype="float64")
    one = x.ndim == 1
    if one:
        x = x[:, None]
    n = len(x)
    if n == 0:
        return x[:, 0] if one else x
    h = _k_fir()
    L = 1 << 17
    nfft = L + _FIR_LEN
    nfft = 1 << (nfft - 1).bit_length()
    H = np.fft.rfft(h, nfft)
    y = np.zeros((n + _FIR_LEN, x.shape[1]))
    for s in range(0, n, L):
        blk = x[s:s + L]
        Y = np.fft.irfft(np.fft.rfft(blk, nfft, axis=0) * H[:, None], nfft, axis=0)
        m = len(blk) + _FIR_LEN - 1
        y[s:s + m] += Y[:m]
    y = y[:n]
    return y[:, 0] if one else y


def _block_powers(kw, block: float, step: float):
    """K-agirlikli (N,C) -> blok basina kanal-toplamli ortalama guc (G=1 sol/sag)."""
    import numpy as np
    n = len(kw)
    bl, st = int(round(block * SR)), int(round(step * SR))
    if n < bl or bl <= 0:
        if n == 0:
            return np.zeros(0)
        return np.array([float(np.sum(np.mean(kw ** 2, axis=0)))])
    sq = kw ** 2
    cs = np.concatenate([np.zeros((1, sq.shape[1])), np.cumsum(sq, axis=0)])
    starts = np.arange(0, n - bl + 1, st)
    p = (cs[starts + bl] - cs[starts]) / bl
    return p.sum(axis=1)


def _lufs(p) -> float:
    return -0.691 + 10.0 * math.log10(max(float(p), 1e-20))


def loudness(x, kw=None) -> dict[str, Any]:
    """Entegre LUFS (kapili), kisa donem (3 sn) tepe, anlik (400 ms) tepe. Sessizse None."""
    import numpy as np
    x = np.asarray(x, dtype="float64")
    if x.ndim == 1:
        x = x[:, None]
    if kw is None:
        kw = k_weight(x)
    p = _block_powers(kw, 0.4, 0.1)
    if not len(p):
        return {"integrated": None, "short_max": None, "momentary_max": None}
    lk = np.array([_lufs(v) for v in p])
    g1 = p[lk > _ABS_GATE]
    if not len(g1):
        return {"integrated": None, "short_max": None, "momentary_max": None}
    rel = _lufs(float(np.mean(g1))) + _REL_GATE
    g2 = p[(lk > _ABS_GATE) & (lk > rel)]
    integ = _lufs(float(np.mean(g2))) if len(g2) else None
    ps = _block_powers(kw, 3.0, 0.1)
    st = max(_lufs(v) for v in ps) if len(ps) else None
    return {"integrated": round(integ, 2) if integ is not None else None,
            "short_max": round(st, 2) if st is not None and st > _ABS_GATE else None,
            "momentary_max": round(float(np.max(lk)), 2) if float(np.max(lk)) > _ABS_GATE else None}


def true_peak_db(x) -> float:
    """4x ust orneklemeli gercek tepe (dBTP)."""
    import numpy as np
    x = np.asarray(x, dtype="float64")
    if x.ndim == 1:
        x = x[:, None]
    n = len(x)
    if n == 0:
        return -120.0
    chunk, pad, up = 1 << 14, 64, 4
    ax = np.max(np.abs(x), axis=1)
    best = float(np.max(ax))
    if best <= 0.0:
        return -120.0
    # ara ornek tepesi ornek tepesini en fazla ~3 dB asar: yalniz o kadar yakin parcalar ust orneklenir
    for s in range(0, n, chunk):
        if float(np.max(ax[s:s + chunk])) < best * 0.70:
            continue
        a, b = max(0, s - pad), min(n, s + chunk + pad)
        seg = x[a:b]
        m = len(seg)
        if m < 8:
            continue
        S = np.fft.rfft(seg, axis=0)
        Z = np.zeros((m * up // 2 + 1, seg.shape[1]), dtype=complex)
        Z[:len(S)] = S
        y = np.fft.irfft(Z, m * up, axis=0) * up
        lo, hi = (s - a) * up, (s - a + min(chunk, n - s)) * up
        best = max(best, float(np.max(np.abs(y[lo:hi]))))
    return _db(best)


def clipping(x, thr: float = 0.999) -> dict[str, Any]:
    import numpy as np
    x = np.asarray(x)
    if x.ndim == 2:
        a = np.max(np.abs(x), axis=1)
    else:
        a = np.abs(x)
    hot = a >= thr
    cnt = int(np.sum(hot))
    runs = int(np.sum(hot[1:] & ~hot[:-1]) + (1 if len(hot) and hot[0] else 0)) if cnt else 0
    return {"samples": cnt, "events": runs, "seconds": round(cnt / SR, 3)}


def noise_floor_db(x, win: float = 0.05) -> float | None:
    """50 ms pencere RMS'lerinin 5. yuzdeligi (dijital sessizlik -100 dBFS alti haric)."""
    import numpy as np
    x = np.asarray(x, dtype="float64")
    if x.ndim == 2:
        x = x.mean(axis=1)
    w = int(win * SR)
    n = len(x) // w
    if n < 4:
        return None
    r = np.sqrt(np.mean(x[: n * w].reshape(n, w) ** 2, axis=1))
    d = 20.0 * np.log10(np.maximum(r, 1e-12))
    d = d[d > -100.0]
    if len(d) < 4:
        return None
    return round(float(np.percentile(d, 5)), 1)


def stereo(x) -> dict[str, Any]:
    import numpy as np
    x = np.asarray(x, dtype="float64")
    if x.ndim != 2 or x.shape[1] < 2 or not len(x):
        return {"correlation": 1.0, "width_pct": 0.0}
    L, R = x[:, 0], x[:, 1]
    den = math.sqrt(float(np.sum(L * L)) * float(np.sum(R * R)))
    corr = float(np.sum(L * R)) / den if den > 1e-20 else 1.0
    M, S = (L + R) * 0.5, (L - R) * 0.5
    mr, sr_ = math.sqrt(float(np.mean(M * M))), math.sqrt(float(np.mean(S * S)))
    width = 0.0 if mr < 1e-12 and sr_ < 1e-12 else (100.0 if mr < 1e-12 else min(100.0, 100.0 * sr_ / mr))
    return {"correlation": round(corr, 3), "width_pct": round(width, 1)}


def bands(x) -> dict[str, float]:
    from app.core import beat_reference
    return beat_reference.band_profile(x, SR)


def band_db(x, lo: float = 1000.0, hi: float = 4000.0) -> float:
    """Banttaki ortalama enerji (dBFS benzeri). Sessizse -120."""
    import numpy as np
    x = np.asarray(x, dtype="float32")
    if x.ndim == 2:
        x = x.mean(axis=1)
    if len(x) < 2048:
        return -120.0
    frame = 4096
    cnt = len(x) // frame
    idx = np.linspace(0, cnt - 1, num=min(cnt, 240)).round().astype(int) if cnt else []
    if not len(idx):
        return -120.0
    fr = np.stack([x[i * frame:(i + 1) * frame] for i in idx]) * np.hanning(frame)
    spec = np.abs(np.fft.rfft(fr, axis=1)) ** 2
    f = np.fft.rfftfreq(frame, 1.0 / SR)
    m = (f >= lo) & (f < hi)
    e = float(spec[:, m].sum(axis=1).mean()) / (frame * frame / 4.0)
    return round(10.0 * math.log10(max(e, 1e-14)), 2)


def measure(x, full: bool = True) -> dict[str, Any]:
    """Tek dizi icin tam olcum seti."""
    import numpy as np
    x = np.asarray(x, dtype="float64")
    if x.ndim == 1:
        x = np.stack([x, x], axis=1)
    if not len(x):
        return {"empty": True}
    ld = loudness(x)
    rms = math.sqrt(float(np.mean(x ** 2)))
    out: dict[str, Any] = {"lufs": ld["integrated"], "short_term_max_lufs": ld["short_max"],
                           "rms_db": _db(rms), "sample_peak_db": _db(float(np.max(np.abs(x)))),
                           "duration": round(len(x) / SR, 2)}
    if full:
        out["true_peak_db"] = true_peak_db(x)
        out["clipping"] = clipping(x)
        out["noise_floor_db"] = noise_floor_db(x)
        out["bands"] = bands(x)
        out.update(stereo(x))
    return out


def _slice(x, t0: float, t1: float):
    a, b = max(0, int(round(t0 * SR))), max(0, int(round(t1 * SR)))
    return x[a:b]


def _sections_of(proj: dict[str, Any], dur: float) -> list[dict[str, Any]]:
    secs = [s for s in proj.get("sections") or [] if isinstance(s, dict)]
    out = []
    for s in secs:
        t0, t1 = float(s.get("start") or 0.0), min(float(s.get("end") or 0.0), dur)
        if t1 - t0 >= 0.5:
            out.append({"id": s.get("id"), "name": s.get("name") or "Bölüm", "start": round(t0, 3), "end": round(t1, 3)})
    return out or [{"id": "", "name": "Tümü", "start": 0.0, "end": round(dur, 3)}]


def _sum(stems: list[tuple[Any, dict[str, Any]]], n: int):
    import numpy as np
    acc = np.zeros((n, 2), dtype="float64")
    for d, m in stems:
        off = m["offset"]
        e = min(n, off + len(d))
        if e > off:
            acc[off:e] += d[: e - off]
    return acc


def post_fader_stems(proj: dict[str, Any]) -> tuple[list[tuple[Any, dict[str, Any]]], int, dict[str, Any]]:
    """Duyulan kanallarin post-fader (surgu + pan + otomasyon) dizileri — miksle ayni render yolu."""
    from app.core import beat_mixbus, beat_studio
    info: dict[str, Any] = {}
    rendered, max_len = beat_studio.render_stems(proj, SR, info)
    out = [(beat_mixbus.apply_fader(d, m["tr"], SR, m["offset"]), m) for d, m in rendered]
    return out, max_len, {"rendered": rendered, "info": info}


def analyze_mix(proj: dict[str, Any], tracks: bool = True) -> dict[str, Any]:
    """Master + kanal + bolum bolum olcum ve Turkce yorum."""
    from app.core import beat_studio
    stems, n, ex = post_fader_stems(proj)
    if not stems or n == 0:
        return {"ok": False, "error": "no_playable_tracks", "comments": ["Miks boş: duyulan kanalda klip yok."]}
    master = beat_studio.mix_stems(proj, ex["rendered"], n, SR, ex["info"])
    import numpy as np
    master = np.asarray(master, dtype="float64")
    dur = len(master) / SR
    secs = _sections_of(proj, dur)
    voc = [(d, m) for d, m in stems if str(m["tr"].get("role") or "") == "vocal"]
    beat = [(d, m) for d, m in stems if str(m["tr"].get("role") or "") == "beat"]
    vsum = _sum(voc, len(master)) if voc else None
    bsum = _sum(beat, len(master)) if beat else None
    res: dict[str, Any] = {"ok": True, "duration": round(dur, 2), "master": measure(master)}
    if vsum is not None:
        res["vocal_floor_db"] = noise_floor_db(vsum[: n])
    sec_out = []
    for s in secs:
        m = _slice(master, s["start"], s["end"])
        row = {"name": s["name"], "id": s["id"], "start": s["start"], "end": s["end"]}
        ld = loudness(m)
        row.update(lufs=ld["integrated"], short_term_max_lufs=ld["short_max"], true_peak_db=true_peak_db(m),
                   clip_sec=clipping(m)["seconds"])
        if vsum is not None and bsum is not None:
            vl = loudness(_slice(vsum, s["start"], s["end"]))["integrated"]
            bl = loudness(_slice(bsum, s["start"], s["end"]))["integrated"]
            row["vocal_lufs"], row["beat_lufs"] = vl, bl
            row["vocal_vs_beat_db"] = round(vl - bl, 1) if vl is not None and bl is not None else None
            if vl is not None and bl is not None:
                vb = band_db(_slice(vsum, s["start"], s["end"]))
                bb = band_db(_slice(bsum, s["start"], s["end"]))
                row["mask_1_4k_db"] = round(bb - vb, 1)       # > 0: vokal bandinda beat daha guclu
        sec_out.append(row)
    res["sections"] = sec_out
    if vsum is not None and bsum is not None:
        vl, bl = loudness(vsum)["integrated"], loudness(bsum)["integrated"]
        res["vocal_vs_beat_db"] = round(vl - bl, 1) if vl is not None and bl is not None else None
    if tracks:
        trs = []
        for d, m in stems:
            tr = m["tr"]
            mm = measure(d, full=True)
            trs.append({"track_id": tr.get("id"), "name": tr.get("name"), "role": tr.get("role"), **mm})
        res["tracks"] = trs
    fx_sk = sorted(set(ex["info"].get("skipped") or []))
    if fx_sk:
        res["fx_skipped"] = fx_sk
    res["comments"] = mix_comments(res)
    return res


def analyze_track(proj: dict[str, Any], track_id: str, post_fader: bool = True) -> dict[str, Any]:
    from app.core import beat_mixbus, beat_studio
    tr = next((t for t in proj.get("tracks") or [] if t.get("id") == track_id), None)
    if tr is None:
        return {"ok": False, "error": "track_not_found"}
    info: dict[str, Any] = {}
    d = beat_studio.render_track_audio(tr, SR, {}, info=info)
    if not len(d):
        return {"ok": False, "error": "empty_track"}
    if post_fader:
        d = beat_mixbus.apply_fader(d, tr, SR, 0)
    import numpy as np
    d = np.asarray(d, dtype="float64")
    out: dict[str, Any] = {"ok": True, "track_id": track_id, "name": tr.get("name"), "role": tr.get("role"),
                           "post_fader": bool(post_fader), **measure(d)}
    secs = []
    for s in _sections_of(proj, len(d) / SR):
        m = _slice(d, s["start"], s["end"])
        if not len(m):
            continue
        ld = loudness(m)
        secs.append({"name": s["name"], "start": s["start"], "end": s["end"], "lufs": ld["integrated"],
                     "short_term_max_lufs": ld["short_max"]})
    out["sections"] = secs
    if info.get("skipped"):
        out["fx_skipped"] = sorted(set(info["skipped"]))
    out["comments"] = track_comments(out)
    return out


# ---------------------------------------------------------------- take karsilastirmasi
def onsets(x, min_gap: float = 0.09) -> list[float]:
    """Hece/vurgu baslangiclari (sn). 20 ms RMS penceresi (2 ms adim) -> log seviye -> 8 ms'lik artis; esigi asan
    yerel tepe, ardindaki 30 ms en yuksek seviyenin tepe seviyenin 30 dB icinde olmasi (gurultu kipirtisi degil) ve
    en az min_gap aralik. Zaman = artisin basladigi adim (sabit tespit gecikmesi takeler arasinda ortaktir)."""
    import numpy as np
    m = np.asarray(x, dtype="float64")
    m = m.mean(axis=1) if m.ndim == 2 else m
    hop, win = int(0.002 * SR), int(0.02 * SR)
    if len(m) < win * 3:
        return []
    sq = np.concatenate([[0.0], np.cumsum(m * m)])
    starts = np.arange(0, len(m) - win, hop)
    lv = 10.0 * np.log10((sq[starts + win] - sq[starts]) / win + 1e-14)
    lag = 4
    d = np.zeros_like(lv)
    d[lag:] = lv[lag:] - lv[:-lag]
    d[d < 0] = 0.0
    top = float(np.max(lv))
    gate = top - 30.0
    after = np.array([float(np.max(lv[i:i + 15])) for i in range(len(lv))])
    thr = max(6.0, float(np.mean(d) + 2.0 * np.std(d)))
    gap = max(1, int(min_gap / 0.002))
    out: list[int] = []
    for i in range(1, len(d) - 1):
        if d[i] >= thr and d[i] >= d[i - 1] and d[i] > d[i + 1] and after[i] >= gate:
            if out and i - out[-1] < gap:
                if d[i] > d[out[-1]]:
                    out[-1] = i
                continue
            out.append(i)
    # pencere sonu artisin bittigi yer: baslangic ~ pencere + gecikme kadar once
    return [round(float(max(0.0, (starts[i] + win - lag * hop) / SR)), 4) for i in out]


def grid_deviation_ms(times: list[float], bpm: float, division: int = 16) -> dict[str, Any]:
    if not times:
        return {"mean_abs_ms": None, "count": 0}
    g = (60.0 / (float(bpm) or 120.0)) * 4.0 / division
    sd = sorted((t - round(t / g) * g) * 1000.0 for t in times)
    off = sd[len(sd) // 2]                              # sistematik kayma (gecikme / tespit gecikmesi)
    spread = [abs(d - off) for d in sd]
    return {"mean_abs_ms": round(sum(abs(d) for d in sd) / len(sd), 1), "offset_ms": round(off, 1),
            "spread_ms": round(sum(spread) / len(spread), 1), "max_ms": round(max(abs(d) for d in sd), 1),
            "count": len(sd), "grid_ms": round(g * 1000.0, 1)}


def compare_takes(proj: dict[str, Any], track_id: str, stack_id: str) -> dict[str, Any]:
    """Destedeki her take'i ayri render edip olcer, puanlar. Zaman cizelgesi konumunda (beat izgarasi mutlak)."""
    import numpy as np
    from app.core import beat_clips, beat_studio
    tr = next((t for t in proj.get("tracks") or [] if t.get("id") == track_id), None)
    if tr is None:
        return {"ok": False, "error": "track_not_found"}
    members = beat_clips.stack_members(tr.get("clips") or [], stack_id)
    if len(members) < 2:
        return {"ok": False, "error": "stack_not_found_or_single"}
    bpm = float(proj.get("bpm") or 120.0)
    active = beat_clips.stack_active_id(tr.get("clips") or [], stack_id)
    cache: dict[str, Any] = {}
    rows = []
    for c in members:
        solo = {k: v for k, v in c.items() if k not in ("stack_id", "stack_active")}
        d = beat_studio.render_track_clips([solo], SR, cache)
        s0 = int(round(float(c.get("start") or 0.0) * SR))
        seg = np.asarray(d[s0:], dtype="float64") if len(d) > s0 else np.zeros((0, 2))
        if not len(seg):
            rows.append({"clip_id": c.get("id"), "take_id": c.get("take_id"), "error": "empty"})
            continue
        ld = loudness(seg)
        fl = noise_floor_db(seg)
        ons = [float(c.get("start") or 0.0) + t for t in onsets(seg)]
        gd = grid_deviation_ms(ons, bpm)
        clip = clipping(seg)
        rows.append({"clip_id": c.get("id"), "take_id": c.get("take_id"), "active": c.get("id") == active,
                     "lufs": ld["integrated"], "peak_db": _db(float(np.max(np.abs(seg)))), "noise_floor_db": fl,
                     "snr_db": round(ld["integrated"] - fl, 1) if ld["integrated"] is not None and fl is not None else None,
                     "clip_sec": clip["seconds"], "onsets": len(ons), "timing": gd, "_ons": ons})
    ok_rows = [r for r in rows if "error" not in r]
    if not ok_rows:
        return {"ok": False, "error": "all_takes_empty"}
    # takeler arasi zamanlama tutarliligi: her hecenin diger takelerin en yakin hecesine uzakligi (medyan)
    for r in ok_rows:
        others = [o["_ons"] for o in ok_rows if o is not r and o["_ons"]]
        dd = []
        for t in r["_ons"]:
            near = [min(abs(t - u) for u in ol) for ol in others if ol]
            if near:
                dd.append(sorted(near)[len(near) // 2] * 1000.0)
        r["consensus_ms"] = round(sum(dd) / len(dd), 1) if dd else None
    lufs_med = sorted(r["lufs"] for r in ok_rows if r["lufs"] is not None)
    med = lufs_med[len(lufs_med) // 2] if lufs_med else None
    for r in ok_rows:
        sc = 100.0
        tm = r["timing"]
        sc -= min(40.0, (tm.get("spread_ms") if tm.get("spread_ms") is not None else 30.0) * 1.0
                  + abs(tm.get("offset_ms") or 0.0) * 0.2)
        sc -= min(20.0, (r.get("consensus_ms") or 0.0) * 0.4)
        if r["noise_floor_db"] is not None:
            sc -= max(0.0, min(20.0, (r["noise_floor_db"] + 60.0) * 0.8))
        sc -= min(25.0, r["clip_sec"] * 50.0)
        if med is not None and r["lufs"] is not None:
            sc -= min(10.0, abs(r["lufs"] - med) * 1.5) if r["lufs"] < med - 3 else 0.0
        r["score"] = round(max(0.0, sc), 1)
    best = max(ok_rows, key=lambda r: r["score"])
    for r in rows:
        r.pop("_ons", None)
    comments = []
    for r in sorted(ok_rows, key=lambda r: -r["score"]):
        tm = r["timing"]
        bits = [f"zamanlama sapması ±{tm['spread_ms']} ms (sistematik {tm['offset_ms']:+.0f} ms)"
                if tm.get("spread_ms") is not None else "hece bulunamadı"]
        if r["noise_floor_db"] is not None:
            bits.append(f"gürültü tabanı {r['noise_floor_db']:.0f} dBFS")
        if r["clip_sec"]:
            bits.append(f"{r['clip_sec']} sn clipping")
        comments.append(f"{r['clip_id']}: puan {r['score']} — " + ", ".join(bits))
    comments = comments[:4]
    comments.insert(0, f"En iyi take: {best['clip_id']} (puan {best['score']}); kb_stack_set_active ile seçebilirsin.")
    return {"ok": True, "track_id": track_id, "stack_id": stack_id, "bpm": bpm, "takes": rows,
            "best_clip_id": best["clip_id"], "active_clip_id": active, "comments": comments[:5]}


# ---------------------------------------------------------------- yorumlar
def mix_comments(r: dict[str, Any]) -> list[str]:
    out: list[str] = []
    secs = r.get("sections") or []
    vb = [s for s in secs if s.get("vocal_vs_beat_db") is not None]
    if vb:
        worst = min(vb, key=lambda s: s["vocal_vs_beat_db"])
        loud = max(vb, key=lambda s: s["vocal_vs_beat_db"])
        if worst["vocal_vs_beat_db"] < -2.0:
            out.append(f"Vokal {worst['name']} bölümünde beat'in {abs(worst['vocal_vs_beat_db']):.1f} dB altında kalıyor "
                       f"(vokal {worst['vocal_lufs']} / beat {worst['beat_lufs']} LUFS) — vokali aç ya da beat'i kıs.")
        elif loud["vocal_vs_beat_db"] > 6.0:
            out.append(f"Vokal {loud['name']} bölümünde beat'in {loud['vocal_vs_beat_db']:.1f} dB üstünde; beat zayıf kalabilir.")
        else:
            out.append(f"Vokal/beat dengesi makul (bölümlerde {worst['vocal_vs_beat_db']:+.1f} … {loud['vocal_vs_beat_db']:+.1f} dB).")
    mk = [s for s in secs if (s.get("mask_1_4k_db") or -99) > 2.0]
    if mk:
        w = max(mk, key=lambda s: s["mask_1_4k_db"])
        out.append(f"{w['name']} bölümünde 1-4 kHz bandında beat vokalden {w['mask_1_4k_db']:.1f} dB güçlü: maskeleme — "
                   "kb_vocal_space (vokale yer aç) önerilir.")
    m = r.get("master") or {}
    cl = (m.get("clipping") or {}).get("seconds") or 0
    if cl > 0 or (m.get("true_peak_db") or -99) > 0.0:
        out.append(f"Master'da clipping var ({cl} sn, gerçek tepe {m.get('true_peak_db')} dBTP); bounce limitörü "
                   "yakalar ama kanal seviyelerini 2-3 dB düşürmek daha temiz.")
    if m.get("lufs") is not None:
        d = -14.0 - float(m["lufs"])
        out.append(f"Ham miks {m['lufs']} LUFS; bounce -14 LUFS hedefinde {d:+.1f} dB kazanç uygular.")
    b = m.get("bands") or {}
    dev = [(k, float(b[k]) - BAND_REF[k]) for k in BAND_REF if k in b]
    big = [x for x in dev if abs(x[1]) >= 6.0]
    if big:
        k, d = max(big, key=lambda x: abs(x[1]))
        out.append(f"Ton dengesi (kaba ölçüt): {BAND_NAMES[k]} bandı tipik miksten {d:+.1f} dB "
                   f"{'fazla' if d > 0 else 'az'}.")
    if m.get("correlation") is not None and m["correlation"] < 0.2:
        out.append(f"Stereo korelasyon düşük ({m['correlation']}): mono'da faz kaybı olabilir.")
    vf = r.get("vocal_floor_db")
    if vf is not None and vf > -55.0:
        out.append(f"Vokal gürültü tabanı {vf:.0f} dBFS (yüksek): kb_clean_apply önerilir.")
    if r.get("fx_skipped"):
        out.append("Not: bu makinede bazı efektler atlandı (" + ", ".join(r["fx_skipped"][:5]) + "); ölçüm efektsiz hale yakın.")
    return out[:5] if len(out) >= 2 else (out + ["Belirgin bir sorun bulunmadı."])[:5]


def track_comments(r: dict[str, Any]) -> list[str]:
    out = []
    if r.get("lufs") is not None:
        out.append(f"{r.get('name')}: {r['lufs']} LUFS, gerçek tepe {r.get('true_peak_db')} dBTP.")
    if (r.get("clipping") or {}).get("seconds"):
        out.append(f"{r['clipping']['seconds']} sn clipping — kanal sesini ya da klip kazancını düşür.")
    if r.get("noise_floor_db") is not None and r.get("role") == "vocal" and r["noise_floor_db"] > -55:
        out.append(f"Gürültü tabanı {r['noise_floor_db']:.0f} dBFS: temizlik (kb_clean_apply) önerilir.")
    secs = [s for s in r.get("sections") or [] if s.get("lufs") is not None]
    if len(secs) >= 2:
        lo, hi = min(secs, key=lambda s: s["lufs"]), max(secs, key=lambda s: s["lufs"])
        if hi["lufs"] - lo["lufs"] > 6:
            out.append(f"Bölümler arası seviye farkı büyük: {lo['name']} {lo['lufs']} / {hi['name']} {hi['lufs']} LUFS.")
    if r.get("correlation") is not None and r["correlation"] < 0.2:
        out.append(f"Stereo korelasyon düşük ({r['correlation']}).")
    return out[:5] or ["Belirgin bir sorun yok."]
