"""Kami Beat B8a: drop araclari — filtre supurmesi, kirilma (break), riser/impact, sidechain pompasi, saturasyon.

Hepsi TEK render yolundan gecer (beat_studio.render_track_audio): supurme ve pompa yerlesik efekt modulu
(beat_fx.FX_SCHEMA 'filter_sweep' / 'pump', ozel numpy islem), kirilma kanal ses otomasyonu (beat_mixbus), riser/impact
uretilmis WAV klip (proje klasoru <pid>.files/drop/; kaynak degil), saturasyon var olan 'distortion' (Saturator).

Zamana bagli efektler (supurme, pompa) mutlak zaman cizelgesi saniyesiyle calisir: render_track_audio isledigi
tamponun baslangic saniyesini beat_fx.process(t0_sec=...) ile verir, process modul kopyasina '_t0' yazar. Boylece
pencereli onizleme (on-isleme dahil) ile bounce ayni ornekleri uretir.

filter_sweep  {type, mode: 'lpf'|'hpf', points: [[t, hz], ...], slope_db (12..48), res_db (0..12)}
  - STFT (2048/512, periodik Hann, %75 ortusme; MUTLAK izgara: kare baslangici hop'un kati) ile kare basina
    Butterworth genlik egrisi |H| = 1/sqrt(1+(f/fc)^(2n)) (hpf: fc/f), n = slope_db/6; res_db kesimde log-frekans
    Gauss tepe. fc noktalar arasinda log-frekans dogrusal. Noktalarin disinda modul YOK (birebir gecirir).
pump          {type, depth_db, release_ms, attack_ms, rate (vurus), bpm, origin, hits?: [t], start?, end?}
  - Kazanc zarfi: vurus aninda -depth dB, sonra exp(-5 dt / release) ile geri doner; vurustan attack_ms once
    dogrusal inis (tik yok). hits yoksa BPM'e senkron: origin + k * rate * 60/bpm; hits varsa (kick'e gore) o anlar.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
from pathlib import Path
from typing import Any

SR = 48000
SWEEP_N = 2048
SWEEP_HOP = 512
SWEEP_F_MIN, SWEEP_F_MAX = 20.0, 20000.0
BREAK_RAMP = 0.01             # sn: kirilma kenar rampasi
BREAK_DEPTHS = {"cut": -40.0, "dip": -12.0}
PUMP_MAX_HITS = 20000
KICK_LAT = 0.0                # kare: dogrusal alt bant akisi tepesinin kick baslangicina gore kaymasi
RISER_PEAK_DB = -3.0
IMPACT_PEAK_DB = -1.0
DROP_TRACK_NAME = "Drop FX"


class DropError(Exception):
    def __init__(self, code: str, msg: str):
        super().__init__(msg)
        self.code, self.msg = code, msg


def _num(v: Any, d: float) -> float:
    if isinstance(v, bool):
        return d
    try:
        x = float(v)
    except (TypeError, ValueError):
        return d
    return x if math.isfinite(x) else d


def _r(x: float, n: int = 4) -> float:
    return round(float(x), n)


# ================================================================ DSP: filtre supurmesi
def sweep_points(fx: dict[str, Any]) -> list[list[float]]:
    pts = []
    for p in (fx or {}).get("points") or []:
        if isinstance(p, (list, tuple)) and len(p) >= 2:
            t, hz = _num(p[0], -1.0), _num(p[1], -1.0)
            if t >= 0 and hz > 0:
                pts.append([t, max(SWEEP_F_MIN, min(SWEEP_F_MAX, hz))])
    pts.sort(key=lambda p: p[0])
    return pts[:512]


def sweep_cutoff(fx: dict[str, Any], t):
    """Kesim frekansi (Hz) zaman(lar)da; noktalar arasi log-frekans dogrusal. Aralik disinda nan."""
    import numpy as np
    pts = sweep_points(fx)
    t = np.asarray(t, dtype=np.float64)
    if len(pts) < 1:
        return np.full(t.shape, np.nan)
    ts = np.array([p[0] for p in pts])
    lf = np.log2(np.array([p[1] for p in pts]))
    out = 2.0 ** np.interp(t, ts, lf)
    return np.where((t >= ts[0]) & (t <= ts[-1]), out, np.nan)


def sweep_gain(fx: dict[str, Any], f, fc: float):
    """Tek kare genlik egrisi (dogrusal)."""
    import numpy as np
    from app.core import beat_fx
    c = beat_fx.clamp_fx(fx)
    n = max(1.0, _num(c.get("slope_db"), 24.0) / 6.0)
    f = np.maximum(np.asarray(f, dtype=np.float64), 1.0)
    ratio = (f / fc) if str(fx.get("mode") or "lpf") != "hpf" else (fc / f)
    g = 1.0 / np.sqrt(1.0 + ratio ** (2.0 * n))
    res = _num(c.get("res_db"), 0.0)
    if res > 0.01:
        g = g * 10.0 ** (res * np.exp(-0.5 * (np.log2(f / fc) / 0.25) ** 2) / 20.0)
    return g


def sweep_process(data, sr: int, fx: dict[str, Any], t0: float = 0.0):
    """(N,2) -> (N,2); tamponun ilk ornegi mutlak t0 sn. Supurme araligi disindaki ornekler birebir."""
    import numpy as np
    x = np.asarray(data, dtype=np.float32)
    pts = sweep_points(fx)
    n = len(x)
    if len(pts) < 2 or not n:
        return x
    N, H = SWEEP_N, SWEEP_HOP
    s0 = int(round(float(t0) * sr))
    ta, tb = int(math.floor(pts[0][0] * sr)), int(math.ceil(pts[-1][0] * sr))
    P0 = int(math.floor((ta - N) / H)) * H
    P1 = int(math.ceil((tb + N) / H)) * H
    lo, hi = max(s0, P0), min(s0 + n, P1)
    if hi <= lo:
        return x
    # [P0 - N, P1 + N) mutlak araligin ornekleri (tampon disi sifir)
    A0 = P0 - N
    seg = np.zeros((P1 + N - A0, x.shape[1]), dtype=np.float64)
    c0, c1 = max(s0, A0), min(s0 + n, P1 + N)
    seg[c0 - A0: c1 - A0] = x[c0 - s0: c1 - s0]
    w = 0.5 - 0.5 * np.cos(2.0 * np.pi * np.arange(N) / N)           # periodik Hann: hop N/4'te toplam 2
    f = np.fft.rfftfreq(N, 1.0 / sr)
    out = np.zeros_like(seg)
    starts = np.arange(P0 - N + H, P1, H)                            # [P0, P1) her ornegi 4 karede
    centers = (starts + N / 2.0) / sr
    fcs = sweep_cutoff(fx, centers)
    for st, fc in zip(starts, fcs):
        i = st - A0
        fr = seg[i:i + N]
        if not np.isfinite(fc):
            out[i:i + N] += fr * w[:, None]
            continue
        g = sweep_gain(fx, f, float(fc))
        spec = np.fft.rfft(fr * w[:, None], axis=0) * g[:, None]
        out[i:i + N] += np.fft.irfft(spec, n=N, axis=0)
    out *= 0.5
    y = x.copy()
    y[lo - s0: hi - s0] = out[lo - A0: hi - A0].astype(np.float32)
    return y


# ================================================================ DSP: sidechain pompasi
def pump_hits(fx: dict[str, Any], ta: float, tb: float):
    """[ta, tb] araligini kapsayan vurus anlari (sn, artan)."""
    import numpy as np
    hits = fx.get("hits")
    if isinstance(hits, list) and hits:
        h = np.array(sorted(_num(v, -1.0) for v in hits if _num(v, -1.0) >= 0), dtype=np.float64)
        return h
    bpm = _num(fx.get("bpm"), 120.0)
    bpm = bpm if bpm > 0 else 120.0
    step = 60.0 / bpm * max(0.0625, _num(fx.get("rate"), 1.0))
    org = _num(fx.get("origin"), 0.0)
    k0 = int(math.floor((ta - org) / step)) - 1
    k1 = int(math.ceil((tb - org) / step)) + 1
    if k1 - k0 > PUMP_MAX_HITS:
        k1 = k0 + PUMP_MAX_HITS
    return org + step * np.arange(k0, k1 + 1, dtype=np.float64)


def pump_gain_db(fx: dict[str, Any], t):
    """Zaman(lar)da kazanc (dB, <= 0)."""
    import numpy as np
    from app.core import beat_fx
    c = beat_fx.clamp_fx(fx)
    t = np.atleast_1d(np.asarray(t, dtype=np.float64))
    if not len(t):
        return t
    depth = _num(c.get("depth_db"), 8.0)
    rel = max(0.005, _num(c.get("release_ms"), 180.0) / 1000.0)
    att = max(0.0002, _num(c.get("attack_ms"), 3.0) / 1000.0)
    h = pump_hits(fx, float(t.min()), float(t.max()))
    if not len(h) or depth <= 0:
        return np.zeros_like(t)
    i = np.searchsorted(h, t, side="right") - 1
    prev = np.where(i >= 0, t - h[np.clip(i, 0, len(h) - 1)], np.inf)
    nxt = np.where(i + 1 < len(h), h[np.clip(i + 1, 0, len(h) - 1)] - t, np.inf)
    shape = np.exp(-5.0 * prev / rel)
    shape = np.maximum(shape, np.where(nxt < att, 1.0 - nxt / att, 0.0))
    red = depth * shape
    a, b = fx.get("start"), fx.get("end")
    if a is not None or b is not None:
        lo = _num(a, -np.inf) if a is not None else -np.inf
        hi = _num(b, np.inf) if b is not None else np.inf
        red = np.where((t >= lo) & (t < hi), red, 0.0)
    return -red


def pump_process(data, sr: int, fx: dict[str, Any], t0: float = 0.0):
    import numpy as np
    x = np.asarray(data, dtype=np.float32)
    if not len(x):
        return x
    t = float(t0) + np.arange(len(x), dtype=np.float64) / sr
    g = 10.0 ** (pump_gain_db(fx, t) / 20.0)
    return (x * g[:, None]).astype(np.float32)


# beat_fx.process kancalari (pb kullanilmaz; '_t0' process tarafindan yazilir)
def fx_sweep(data, sr: int, fx: dict[str, Any], pb=None):
    return sweep_process(data, sr, fx, _num(fx.get("_t0"), 0.0))


def fx_pump(data, sr: int, fx: dict[str, Any], pb=None):
    return pump_process(data, sr, fx, _num(fx.get("_t0"), 0.0))


def scale_fx_times(fx_list: list[dict[str, Any]] | None, f: float) -> int:
    """B6b tempo degisimi: zamana bagli drop modullerinin saniyeleri f ile olceklenir (yerinde). Degisen sayisi."""
    n = 0
    for fx in fx_list or []:
        if not isinstance(fx, dict):
            continue
        t = str(fx.get("type") or "")
        if t == "filter_sweep" and fx.get("points"):
            fx["points"] = [[_r(p[0] * f, 6), p[1]] for p in sweep_points(fx)]
            n += 1
        elif t == "pump":
            for k in ("origin", "start", "end"):
                if fx.get(k) is not None:
                    fx[k] = _r(_num(fx[k], 0.0) * f, 6)
            if isinstance(fx.get("hits"), list):
                fx["hits"] = [_r(_num(h, 0.0) * f, 5) for h in fx["hits"]]
            n += 1
    return n


# ================================================================ proje yardimcilari
def _bpm(proj: dict[str, Any]) -> float:
    b = _num(proj.get("bpm"), 120.0)
    return b if b > 0 else 120.0


def _track(proj: dict[str, Any], tid: str) -> dict[str, Any]:
    for t in proj.get("tracks") or []:
        if str(t.get("id")) == str(tid):
            return t
    raise DropError("track_not_found", f"Kanal bulunamadı: {tid}")


def snap_region(proj: dict[str, Any], t0: float, t1: float, grid: str = "1/4") -> tuple[float, float]:
    """Bolgeyi izgaraya oturtur (en az bir izgara adimi)."""
    from app.core import beat_warp
    a, b = sorted((max(0.0, _num(t0, 0.0)), max(0.0, _num(t1, 0.0))))
    if not grid:
        return _r(a, 6), _r(b, 6)
    g = beat_warp.grid_step(_bpm(proj), grid)
    a2 = max(0.0, beat_warp.nearest_grid(proj, a, grid))
    b2 = beat_warp.nearest_grid(proj, b, grid)
    if b2 - a2 < g - 1e-9:
        b2 = a2 + g
    return _r(a2, 6), _r(b2, 6)


def beat_track_ids(proj: dict[str, Any]) -> list[str]:
    return [str(t["id"]) for t in proj.get("tracks") or [] if t.get("role") == "beat"]


def _new_fx_id() -> str:
    import uuid
    return "d" + uuid.uuid4().hex[:6]


def add_sweep(proj: dict[str, Any], track: str, t0: float, t1: float, mode: str = "lpf", direction: str = "",
              f_lo: float | None = None, f_hi: float | None = None, slope_db: float = 24.0, res_db: float = 3.0,
              grid: str = "1/4") -> dict[str, Any]:
    """Kanal zincirine supurme modulu ekler. lpf varsayilan 'down' (acik -> kapali: build), hpf varsayilan 'up'
    (incelir). Dondurur: {fx, t0, t1}."""
    tr = _track(proj, track)
    mode = "hpf" if str(mode).lower() in ("hpf", "highpass", "hp") else "lpf"
    direction = str(direction or ("down" if mode == "lpf" else "up")).lower()
    a, b = snap_region(proj, t0, t1, grid)
    if mode == "lpf":
        lo, hi = _num(f_lo, 300.0), _num(f_hi, 20000.0)
    else:
        lo, hi = _num(f_lo, 20.0), _num(f_hi, 1500.0)
    lo, hi = max(SWEEP_F_MIN, min(lo, hi)), min(SWEEP_F_MAX, max(lo, hi))
    if mode == "lpf":
        pts = [[a, hi], [b, lo]] if direction == "down" else [[a, lo], [b, hi]]
    else:
        pts = [[a, lo], [b, hi]] if direction == "up" else [[a, hi], [b, lo]]
    fx = {"type": "filter_sweep", "id": _new_fx_id(), "mode": mode, "points": pts,
          "slope_db": max(12.0, min(48.0, _num(slope_db, 24.0))), "res_db": max(0.0, min(12.0, _num(res_db, 3.0))),
          "drop": "sweep"}
    tr.setdefault("fx", []).append(fx)
    return {"fx": fx, "t0": a, "t1": b, "track": tr["id"]}


def add_break(proj: dict[str, Any], tracks: list[str] | None, t0: float, t1: float, depth: str | float = "cut",
              grid: str = "1/4") -> dict[str, Any]:
    """Secili kanallarda (varsayilan: beat kanallari) [t0, t1) ses otomasyonuyla kisilir/kesilir.
    Var olan otomasyon korunur: kenarlardaki eski deger rampanin dis ucuna yazilir, aradaki noktalar silinir."""
    from app.core import beat_mixbus
    a, b = snap_region(proj, t0, t1, grid)
    d = BREAK_DEPTHS.get(str(depth), None) if isinstance(depth, str) else None
    db = d if d is not None else max(beat_mixbus.AUTO_VOL_RANGE[0], min(0.0, _num(depth, -40.0)))
    ids = list(tracks or []) or beat_track_ids(proj)
    if not ids:
        raise DropError("no_beat", "Kırılma için kanal yok (beat kanalı boş).")
    done = []
    for tid in ids:
        tr = _track(proj, tid)
        auto = beat_mixbus.normalize_automation(tr.get("automation"))
        vol = auto["volume"]
        va = beat_mixbus.value_at(vol, a, 0.0)
        vb = beat_mixbus.value_at(vol, b, 0.0)
        r = min(BREAK_RAMP, (b - a) / 4.0)
        keep = [p for p in vol if p[0] < a - r - 1e-6 or p[0] > b + 1e-6]
        add = [[a - r if a - r >= 0 else 0.0, va], [a + (r if a - r < 0 else 0.0), db], [b - r, db], [b, vb]]
        if a - r < 0:
            add = add[1:]
        pts = beat_mixbus.normalize_points(keep + add, *beat_mixbus.AUTO_VOL_RANGE)
        tr["automation"] = dict(tr.get("automation") or {}, volume=pts, pan=auto["pan"])
        done.append(tr["id"])
    return {"tracks": done, "t0": a, "t1": b, "depth_db": db}


def kick_hits(proj: dict[str, Any], key_track: str, sr: int = 24000) -> list[float]:
    """Anahtar kanalin (TEK render yolu) alt bant (<150 Hz) baslangiclari (sn)."""
    import numpy as np
    from app.core import beat_studio, kami_beat
    tr = _track(proj, key_track)
    y = beat_studio.render_track_audio(tr, SR)
    if not len(y):
        return []
    m = y.mean(axis=1).astype(np.float64)
    m = m[: len(m) // 2 * 2].reshape(-1, 2).mean(axis=1)               # 48k -> 24k
    env, fps = kami_beat.onset_envelope(m, sr, 256, 1024, low_hz=150.0, linear=True)
    if not len(env) or float(env.max()) <= 0:
        return []
    thr = max(float(env.mean() + 1.5 * env.std()), 0.25 * float(env.max()))   # trampet/hi-hat alt bant sizintisi elenir
    gap = max(1, int(0.09 * fps))
    e = np.concatenate([[0.0], env, [0.0]])
    hits: list[float] = []
    last = -10 ** 9
    for i in range(len(env)):
        if e[i + 1] >= thr and e[i + 1] >= e[i] and e[i + 1] >= e[i + 2] and i - last >= gap:
            hits.append(round(max(0.0, (i + KICK_LAT) / fps), 4))
            last = i
    return hits[:PUMP_MAX_HITS]


def add_pump(proj: dict[str, Any], track: str, depth_db: float = 8.0, release_ms: float = 180.0, rate: float = 1.0,
             source: str = "bpm", key_track: str = "", t0: float | None = None, t1: float | None = None,
             attack_ms: float = 3.0) -> dict[str, Any]:
    """Kanal zincirine sidechain pompasi. source='bpm' (proje BPM'i + izgara kokeni; tempo degisince kilit
    yenilenir) | 'kick' (anahtar kanalin kick anlari). t0/t1 verilirse yalniz o bolgede."""
    from app.core import beat_warp
    tr = _track(proj, track)
    fx: dict[str, Any] = {"type": "pump", "id": _new_fx_id(), "depth_db": max(0.0, min(24.0, _num(depth_db, 8.0))),
                          "release_ms": max(20.0, min(1000.0, _num(release_ms, 180.0))),
                          "attack_ms": max(0.5, min(30.0, _num(attack_ms, 3.0))),
                          "rate": max(0.25, min(4.0, _num(rate, 1.0))), "drop": "pump"}
    if str(source) == "kick":
        kt = key_track or (beat_track_ids(proj) or [""])[0]
        if not kt or kt == tr["id"]:
            raise DropError("no_key", "Kick anahtarı için kanal seç (key_track).")
        hits = kick_hits(proj, kt)
        if not hits:
            raise DropError("no_hits", "Anahtar kanalda kick bulunamadı; source='bpm' dene.")
        fx.update(hits=hits, key_track=kt, source="kick")
    else:
        fx.update(bpm=_bpm(proj), origin=_r(beat_warp.grid_origin(proj, _num(t0, 0.0) if t0 is not None else 0.0), 6),
                  source="bpm", bpm_lock=True)
    if t0 is not None and t1 is not None:
        a, b = sorted((max(0.0, _num(t0, 0.0)), max(0.0, _num(t1, 0.0))))
        fx.update(start=_r(a, 6), end=_r(b, 6))
    tr.setdefault("fx", []).append(fx)
    return {"fx": fx, "track": tr["id"], "hits": len(fx.get("hits") or [])}


def relock_pumps(proj: dict[str, Any]) -> int:
    """BPM'e kilitli pompalar (bpm_lock) proje BPM'ini izler. Degisen sayisi."""
    bpm = _bpm(proj)
    n = 0
    for tr in proj.get("tracks") or []:
        for fx in tr.get("fx") or []:
            if isinstance(fx, dict) and fx.get("type") == "pump" and fx.get("bpm_lock") and abs(_num(fx.get("bpm"), 0) - bpm) > 1e-6:
                fx["bpm"] = bpm
                n += 1
    return n


def add_saturation(proj: dict[str, Any], track: str, drive_db: float = 8.0, t0: float | None = None,
                   t1: float | None = None) -> dict[str, Any]:
    """Var olan 'distortion' (Saturator) yerlesigi. Bolge verilirse bolge ayri klip olur (R4 region_split) ve
    efekt o klibe; yoksa kanal zincirine."""
    from app.core import beat_clips
    tr = _track(proj, track)
    fx = {"type": "distortion", "drive_db": max(0.0, min(40.0, _num(drive_db, 8.0))), "drop": "sat"}
    if t0 is None or t1 is None:
        tr.setdefault("fx", []).append(fx)
        return {"level": "track", "track": tr["id"], "clips": []}
    a, b = sorted((max(0.0, _num(t0, 0.0)), max(0.0, _num(t1, 0.0))))
    hit = []
    for c in list(beat_clips.stack_view(tr.get("clips") or [], expand=False)):
        s, e = beat_clips.clip_bounds(c)
        lo, hi = max(a, s), min(b, e)
        if hi - lo < 0.02 or c.get("muted"):
            continue
        rs = beat_clips.region_split(tr["clips"], c["id"], lo, hi)
        tr["clips"] = rs["clips"]
        mid = next((x for x in tr["clips"] if x.get("id") == rs.get("mid_id")), None)
        if mid is None:
            continue
        mid["fx"] = list(mid.get("fx") or []) + [dict(fx)]
        hit.append(mid["id"])
    if not hit:
        raise DropError("no_clip", "Bölgede klip yok.")
    return {"level": "clip", "track": tr["id"], "clips": hit}


# ================================================================ riser / impact (uretilmis icerik)
def synth_riser(dur: float, sr: int = SR, seed: int = 7, f0: float = 180.0, f1: float = 1400.0):
    """Gurultu supurmesi (kesim 300 Hz -> 9 kHz, STFT kare kazanciyla) + perde yukselisi (testere, f0 -> f1),
    genlik t^2 ile kabarir, tam sonda biter. Tepe RISER_PEAK_DB. (n, 2) float32."""
    import numpy as np
    n = max(1, int(round(dur * sr)))
    rng = np.random.default_rng(seed)
    t = np.arange(n) / sr
    u = t / max(dur, 1e-6)
    noise = rng.standard_normal((n, 2))
    fx = {"type": "filter_sweep", "mode": "lpf", "points": [[0.0, 300.0], [dur, 9000.0]], "slope_db": 12.0,
          "res_db": 6.0}
    nz = sweep_process(noise.astype(np.float32), sr, fx, 0.0).astype(np.float64)
    f = f0 * (f1 / f0) ** u
    ph = np.cumsum(2.0 * np.pi * f / sr)
    saw = 2.0 * ((ph / (2 * np.pi)) % 1.0) - 1.0
    tone = 0.5 * saw + 0.5 * np.sin(ph * 1.005)
    y = 0.6 * nz + 0.4 * np.stack([tone, np.roll(tone, 37)], axis=1)
    y *= (u ** 2)[:, None]
    fo = min(n, int(0.004 * sr))
    if fo:
        y[-fo:] *= np.linspace(1.0, 0.0, fo)[:, None]
    pk = float(np.max(np.abs(y))) or 1.0
    return (y / pk * 10 ** (RISER_PEAK_DB / 20.0)).astype(np.float32)


def synth_impact(dur: float = 2.0, sr: int = SR, seed: int = 11):
    """Sub dusus (sinus 70 -> 32 Hz, ustel sonum) + gurultu patlamasi (0.25 sn) + kisa kuyruk. Tepe IMPACT_PEAK_DB."""
    import numpy as np
    n = max(1, int(round(dur * sr)))
    rng = np.random.default_rng(seed)
    t = np.arange(n) / sr
    f = 32.0 + 38.0 * np.exp(-t * 3.0)
    sub = np.sin(np.cumsum(2.0 * np.pi * f / sr)) * np.exp(-t * 1.8)
    burst = rng.standard_normal((n, 2)) * np.exp(-t * 14.0)[:, None]
    tail = rng.standard_normal((n, 2)) * (0.15 * np.exp(-t * 2.5))[:, None]
    y = 0.8 * sub[:, None] + 0.35 * burst + tail
    fi = min(n, int(0.001 * sr))
    if fi:
        y[:fi] *= np.linspace(0.0, 1.0, fi)[:, None]
    fo = min(n, int(0.03 * sr))
    if fo:
        y[-fo:] *= np.linspace(1.0, 0.0, fo)[:, None]
    pk = float(np.max(np.abs(y))) or 1.0
    return (y / pk * 10 ** (IMPACT_PEAK_DB / 20.0)).astype(np.float32)


def files_dir(pid: str) -> Path:
    from app.core import beat_studio
    safe = re.sub(r"[^a-zA-Z0-9_-]", "", str(pid or "")) or "proje"
    d = beat_studio.projects_dir() / f"{safe}.files" / "drop"
    d.mkdir(parents=True, exist_ok=True)
    return d


def drop_track(proj: dict[str, Any], create: bool = True) -> dict[str, Any] | None:
    from app.core import beat_layers
    tr = next((t for t in proj.get("tracks") or [] if t.get("drop_fx")), None)
    if tr is None and create:
        tracks = proj.get("tracks") or []
        tr = beat_layers.new_track(tracks, role="sample", name=DROP_TRACK_NAME)
        tr["drop_fx"] = True
        tr["volume_db"] = -3.0
        proj["tracks"] = beat_layers.add_track(tracks, tr)
        if tr not in proj["tracks"]:
            raise DropError("too_many_tracks", "En fazla 24 kanal.")
    return tr


def add_riser_impact(proj: dict[str, Any], at: float, kind: str = "both", bars: float = 2.0,
                     track: str = "", grid: str = "1/4") -> dict[str, Any]:
    """Drop anina (at, izgaraya oturtulur) riser (bitisi tam at) ve/veya impact (baslangici at) klibi ekler."""
    from app.core import beat_clips, beat_studio, beat_warp
    bpm = _bpm(proj)
    t = max(0.0, beat_warp.nearest_grid(proj, _num(at, 0.0), grid) if grid else _num(at, 0.0))
    bars = max(0.25, min(16.0, _num(bars, 2.0)))
    bar_s = 4.0 * 60.0 / bpm
    tr = _track(proj, track) if track else drop_track(proj)
    pid = str(proj.get("id") or "")
    out = []
    kinds = ["riser", "impact"] if kind in ("both", "") else [str(kind)]
    for k in kinds:
        if k == "riser":
            dur = bars * bar_s
            key = hashlib.sha1(json.dumps(["riser", round(dur, 6), SR, 1]).encode()).hexdigest()[:10]
            fp = files_dir(pid) / f"riser_{bars:g}bar_{bpm:g}bpm_{key}.wav"
            if not fp.is_file():
                beat_studio._write_wav_np(str(fp), synth_riser(dur), SR)
            start = t - dur
        elif k == "impact":
            dur = max(1.5, min(4.0, bar_s))
            key = hashlib.sha1(json.dumps(["impact", round(dur, 6), SR, 1]).encode()).hexdigest()[:10]
            fp = files_dir(pid) / f"impact_{key}.wav"
            if not fp.is_file():
                beat_studio._write_wav_np(str(fp), synth_impact(dur), SR)
            start = t
        else:
            raise DropError("bad_kind", "kind: riser | impact | both")
        L = beat_studio.audio_duration(str(fp)) or dur
        src_in = max(0.0, -start)
        c = beat_clips.normalize({"id": beat_clips._new_id(), "path": str(fp), "take_id": "", "src_in": _r(src_in, 6),
                                  "src_out": _r(L, 6), "src_len": _r(L, 6), "start": _r(max(0.0, start), 6),
                                  "gain_db": 0.0, "fade_in": 0.0, "fade_out": 0.0, "drop": k})
        tr.setdefault("clips", []).append(c)
        out.append({"kind": k, "clip_id": c["id"], "start": c["start"], "end": _r(c["start"] + L - src_in, 6),
                    "path": str(fp)})
    return {"track": tr["id"], "at": _r(t, 6), "clips": out}
