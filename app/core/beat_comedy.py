"""Kami Beat B8b: komik efekt paketi — drunk tune, cirtlak ses (chipmunk), robot, abarti autotune (hard tune),
vocal fry / dev sesi, "dramatik outro".

Hepsi TEK render yolundan gecer (beat_studio.render_track_audio): yerlesik ozel numpy efekt modulleri
(beat_fx.FX_SCHEMA 'voice_shift' / 'robot' / 'drunk' / 'fry'; pedalboard gerekmez, her makinede ayni) ve B4'un
'autotune' modulu (hard tune: guc 100, hiz 0 ms, insanlik 0; Rubber Band). Graillon 3 bu PC'de pedalboard'da
yuklenemiyor (B2) -> yerlesik karsiliklar kullanilir.

Zamana bagli moduller (voice_shift, drunk, fry, robot) MUTLAK zaman cizelgesi ornegiyle calisir (beat_fx.process
'_t0'): faz / darbe izgarasi / sentez izgarasi tamponun nereden basladigina bagli degil -> pencereli onizleme
(on-isleme dahil) ile bounce ayni ornekleri uretir.

voice_shift {semitones -12..12, window_ms 20..120}
  Iki kafali dongusel gecikme hatti perde kaydirici: gecikme d(n) testere disi (genislik W), egim (1 - r),
  r = 2^(st/12) -> okuma hizi r; iki kafa W/2 fazli, sin^2 capraz gecis (toplam 1). Formant perdeyle BIRLIKTE kayar
  (yeniden ornekleme gibi): + yon cirtlak/cocuk (chipmunk), - yon dev. Sure degismez.
robot {pitch_hz 50..400, ring_hz 0..200, ring_mix 0..1, mix 0..1}
  Sifir fazli STFT yeniden sentezi: sentez noktalari mutlak P = sr / pitch_hz ornek izgarasinda; her noktada
  1024 orneklik Hann cercevesinin genlik spektrumu sifir fazla geri cevrilir (fftshift) ve P araliklarla ust uste
  eklenir -> cikis P periyotlu (perde pitch_hz'e SABITLENIR), spektral zarf (sesli harfler) korunur. Istege bagli
  halka modulasyonu (metalik). Seviye girisin RMS'ine esitlenir.
drunk {depth_cents 5..150, rate_hz 0.1..4}
  Degisken gecikme (wow): d(t) = D0 + A m(t), m = 0.65 sin(2 pi f t) + 0.35 sin(2 pi 0.37 f t + 1.3);
  anlik perde orani 1 - d'(t); A, tepe sapma depth_cents olacak sekilde: A = depth / (1731 * 2 pi f * 0.7795).
fry {depth 0..1, rate_hz 20..120, jitter 0..0.6}
  Duzensiz darbe dizisiyle genlik modulasyonu (gicirti): darbe anlari t_k = (k + jitter u_k) / rate (u_k k'nin
  karma degeri, durumsuz), her darbeden sonra hizli sonum. 'Vocal fry / dev' onayari: voice_shift -5 + fry.
"""
from __future__ import annotations

import math
from typing import Any

SR = 48000
VS_WINDOW_MS = 50.0
ROBOT_N = 1024
DRUNK_K = 0.7795             # max |m'| / (2 pi f) (sayisal: 0.65 + 0.35 * 0.37 ile tepe cakismasi)
OUTRO_TAIL = 4.0             # sn: dramatik outro reverb kuyrugu (klip tail_sec)

PRESETS: dict[str, dict[str, Any]] = {
    "drunk": {"label": "Drunk tune", "desc": "Sarhoş gibi dalgalanan perde (yavaş wow + sapma)."},
    "chipmunk": {"label": "Cırtlak ses", "desc": "Perde ve formant yukarı (+8 yarım ton): sincap / çocuk sesi."},
    "robot": {"label": "Robot", "desc": "Perde tek notaya sabitlenir (sıfır fazlı yeniden sentez) + hafif halka modülasyonu."},
    "hard_tune": {"label": "Abartı autotune", "desc": "Hard tune: düzeltme 100, hız 0 ms, insanlık 0 — notalar yarım tona kilitlenir."},
    "fry": {"label": "Vocal fry / dev", "desc": "Perde ve formant aşağı (−5) + gıcırtılı fry darbeleri."},
    "outro": {"label": "Dramatik outro", "desc": "Yavaşlama (bant) + büyük reverb + impact + fade — tek tık."},
}


class ComedyError(Exception):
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


def _r(x: float, n: int = 6) -> float:
    return round(float(x), n)


def _as2(x):
    import numpy as np
    a = np.asarray(x, dtype=np.float32)
    if a.ndim == 1:
        a = np.stack([a, a], axis=1)
    return a


def _read_frac(x, pos):
    from app.core.beat_motion import read_frac
    return read_frac(x, pos)


# ================================================================ DSP
def voice_shift(data, sr: int, semitones: float, t0: float = 0.0, window_ms: float = VS_WINDOW_MS):
    """Perde + formant birlikte (sure sabit). (n, 2) -> (n, 2). Mutlak ornek izgarasi (t0)."""
    import numpy as np
    x = _as2(data).astype(np.float64)
    n = len(x)
    st = max(-12.0, min(12.0, _num(semitones, 0.0)))
    if not n or abs(st) < 1e-3:
        return x.astype(np.float32)
    r = 2.0 ** (st / 12.0)
    W = max(16.0, _num(window_ms, VS_WINDOW_MS) / 1000.0 * sr)
    s0 = int(round(float(t0) * sr))
    na = (s0 + np.arange(n, dtype=np.float64))
    ph = np.mod(na * (1.0 - r) / W, 1.0)
    out = np.zeros_like(x)
    for off in (0.0, 0.5):
        p = np.mod(ph + off, 1.0)
        d = p * W
        w = np.sin(np.pi * p) ** 2
        out += _read_frac(x, np.arange(n) - d) * w[:, None]
    return out.astype(np.float32)


def robot(data, sr: int, pitch_hz: float = 110.0, t0: float = 0.0, ring_hz: float = 0.0, ring_mix: float = 0.0,
          mix: float = 1.0):
    import numpy as np
    x = _as2(data).astype(np.float64)
    n = len(x)
    if not n:
        return x.astype(np.float32)
    P = max(32, int(round(sr / max(40.0, min(500.0, _num(pitch_hz, 110.0))))))
    N = ROBOT_N
    h = N // 2
    s0 = int(round(float(t0) * sr))
    k0 = -(-(s0 - h) // P)                       # ilk sentez noktasi (mutlak, P'nin kati) >= s0 - h
    k1 = (s0 + n + h) // P
    win = np.hanning(N)
    y = np.zeros((n + 2 * N, x.shape[1]))       # cikis j -> y[j + N]
    wsum = np.zeros(n + 2 * N)
    pad = np.zeros((N, x.shape[1]))
    xp = np.concatenate([pad, x, pad])           # xp[i + N] = x[i]
    for k in range(k0, k1 + 1):
        c = k * P - s0                           # tampon icindeki merkez (-h <= c < n + h)
        a = c - h + N
        if a < 0 or a + N > len(xp):
            continue
        fr = xp[a:a + N] * win[:, None]
        mag = np.abs(np.fft.rfft(fr, axis=0))
        g = np.fft.fftshift(np.fft.irfft(mag, n=N, axis=0), axes=0) * win[:, None]
        y[a:a + N] += g                          # cerceve cikis [c - h, c + h) = y[a, a + N)
        wsum[a:a + N] += win
    y = y[N:N + n]
    wsum = wsum[N:N + n]
    y = y / np.maximum(wsum, 1e-3)[:, None]
    rx = float(np.sqrt(np.mean(x ** 2)) + 1e-12)
    ry = float(np.sqrt(np.mean(y ** 2)) + 1e-12)
    y *= rx / ry
    rh = max(0.0, min(200.0, _num(ring_hz, 0.0)))
    rm = max(0.0, min(1.0, _num(ring_mix, 0.0)))
    if rh > 0 and rm > 0:
        t = (s0 + np.arange(n)) / sr
        y *= (1.0 - rm + rm * np.cos(2 * np.pi * rh * t))[:, None]
    m = max(0.0, min(1.0, _num(mix, 1.0)))
    return (x * (1.0 - m) + y * m).astype(np.float32)


def drunk_mod(t, rate_hz: float):
    import numpy as np
    f = rate_hz
    return 0.65 * np.sin(2 * np.pi * f * t) + 0.35 * np.sin(2 * np.pi * 0.37 * f * t + 1.3)


def drunk_amp(depth_cents: float, rate_hz: float) -> float:
    """Gecikme modulasyon genligi (sn): tepe perde sapmasi ~ depth_cents."""
    f = max(0.05, rate_hz)
    return max(0.0, depth_cents) / (1731.23 * 2.0 * math.pi * f * DRUNK_K)


def drunk(data, sr: int, depth_cents: float = 60.0, rate_hz: float = 0.7, t0: float = 0.0):
    import numpy as np
    x = _as2(data).astype(np.float64)
    n = len(x)
    if not n:
        return x.astype(np.float32)
    f = max(0.1, min(4.0, _num(rate_hz, 0.7)))
    A = drunk_amp(max(0.0, min(150.0, _num(depth_cents, 60.0))), f)
    D0 = A + 0.002
    t = float(t0) + np.arange(n) / sr
    d = (D0 + A * drunk_mod(t, f)) * sr
    return _read_frac(x, np.arange(n) - d).astype(np.float32)


def _hash_u(k, seed: int):
    """Durumsuz [-0.5, 0.5) karma (k tamsayi dizisi)."""
    import numpy as np
    v = (np.asarray(k, dtype=np.uint64) * np.uint64(2654435761) + np.uint64(seed * 97 + 13)) % np.uint64(2 ** 32)
    v = (v ^ (v >> np.uint64(13))) * np.uint64(1274126177) % np.uint64(2 ** 32)
    return v.astype(np.float64) / 2.0 ** 32 - 0.5


def fry_gain(t, depth: float, rate_hz: float, jitter: float, seed: int = 5):
    import numpy as np
    t = np.asarray(t, dtype=np.float64)
    rate = max(20.0, min(120.0, rate_hz))
    k = np.floor(t * rate).astype(np.int64)
    best = np.full(t.shape, np.inf)
    for dk in (-1, 0, 1):
        kk = k + dk
        tk = (kk + jitter * _hash_u(kk, seed)) / rate
        dt = t - tk
        best = np.where((dt >= 0) & (dt < best), dt, best)
    e = np.exp(-np.minimum(best, 1.0) * rate * 5.0)
    return 1.0 - depth + depth * e


def fry(data, sr: int, depth: float = 0.6, rate_hz: float = 55.0, jitter: float = 0.3, t0: float = 0.0):
    import numpy as np
    x = _as2(data)
    n = len(x)
    if not n:
        return x
    t = float(t0) + np.arange(n) / sr
    g = fry_gain(t, max(0.0, min(1.0, _num(depth, 0.6))), _num(rate_hz, 55.0), max(0.0, min(0.6, _num(jitter, 0.3))))
    return (x * g[:, None]).astype(np.float32)


# beat_fx.process kancalari ('_t0' process tarafindan yazilir; pb kullanilmaz)
def fx_voice_shift(data, sr: int, fx: dict[str, Any], pb=None):
    return voice_shift(data, sr, _num(fx.get("semitones"), 0.0), _num(fx.get("_t0"), 0.0),
                       _num(fx.get("window_ms"), VS_WINDOW_MS))


def fx_robot(data, sr: int, fx: dict[str, Any], pb=None):
    return robot(data, sr, _num(fx.get("pitch_hz"), 110.0), _num(fx.get("_t0"), 0.0), _num(fx.get("ring_hz"), 0.0),
                 _num(fx.get("ring_mix"), 0.0), _num(fx.get("mix"), 1.0))


def fx_drunk(data, sr: int, fx: dict[str, Any], pb=None):
    return drunk(data, sr, _num(fx.get("depth_cents"), 60.0), _num(fx.get("rate_hz"), 0.7), _num(fx.get("_t0"), 0.0))


def fx_fry(data, sr: int, fx: dict[str, Any], pb=None):
    return fry(data, sr, _num(fx.get("depth"), 0.6), _num(fx.get("rate_hz"), 55.0), _num(fx.get("jitter"), 0.3),
               _num(fx.get("_t0"), 0.0))


# ================================================================ onayarlar
def preset_chain(preset: str, key: str = "", amount: float = 100.0) -> list[dict[str, Any]]:
    """Onayarin fx zinciri (her modul 'comedy' etiketli). amount 0-200: siddet (100 = tasarlanan)."""
    from app.core import beat_tune
    k = max(0.0, min(2.0, _num(amount, 100.0) / 100.0))
    p = str(preset)
    if p == "drunk":
        ch = [{"type": "drunk", "depth_cents": _r(min(150.0, 70.0 * k), 2), "rate_hz": 0.6}]
    elif p == "chipmunk":
        ch = [{"type": "voice_shift", "semitones": _r(min(12.0, 8.0 * k), 2), "window_ms": 40.0}]
    elif p == "robot":
        ch = [{"type": "robot", "pitch_hz": 110.0, "ring_hz": 30.0, "ring_mix": _r(min(1.0, 0.25 * k), 3), "mix": 1.0}]
    elif p == "hard_tune":
        fx = beat_tune.style_fx(100.0, 0.0, key or "auto")
        fx.update(speed_ms=0.0, humanize=0.0)
        ch = [fx]
    elif p == "fry":
        ch = [{"type": "voice_shift", "semitones": _r(max(-12.0, -5.0 * k), 2), "window_ms": 60.0},
              {"type": "fry", "depth": _r(min(1.0, 0.55 * k), 3), "rate_hz": 55.0, "jitter": 0.35}]
    else:
        raise ComedyError("bad_preset", "preset: " + " | ".join(x for x in PRESETS if x != "outro") + " (outro: ayrı)")
    for fx in ch:
        fx["comedy"] = p
    return ch


def _track(proj: dict[str, Any], tid: str) -> dict[str, Any]:
    for t in proj.get("tracks") or []:
        if str(t.get("id")) == str(tid):
            return t
    raise ComedyError("track_not_found", f"Kanal bulunamadı: {tid}")


def strip_comedy(fx_list: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    return [f for f in fx_list or [] if not (isinstance(f, dict) and f.get("comedy"))]


def apply_preset(proj: dict[str, Any], preset: str, track: str, clip_ids: list[str] | None = None,
                 t0: float | None = None, t1: float | None = None, amount: float = 100.0,
                 replace: bool = True) -> dict[str, Any]:
    """Komik onayari uygular: bolge (t0/t1) -> bolge ayri klip(ler), zincir o kliplere; clip_ids -> o kliplere;
    yoksa kanal zincirinin SONUNA. replace: ayni hedefteki onceki komik moduller kaldirilir (ust uste binmez)."""
    from app.core import beat_motion, beat_vstmap
    tr = _track(proj, track)
    ch = preset_chain(preset, beat_vstmap.project_key(proj), amount)
    import copy as _copy
    if t0 is not None and t1 is not None:
        a, b = sorted((max(0.0, _num(t0, 0.0)), max(0.0, _num(t1, 0.0))))
        mids = beat_motion.isolate(tr, a, b)
        if not mids:
            raise ComedyError("no_clip", "Bölgede klip yok.")
        for c in mids:
            base = strip_comedy(c.get("fx")) if replace else list(c.get("fx") or [])
            c["fx"] = base + _copy.deepcopy(ch)
        return {"level": "clip", "track": tr["id"], "clips": [c["id"] for c in mids], "preset": preset, "fx": ch}
    if clip_ids:
        hit = []
        for c in tr.get("clips") or []:
            if c.get("id") in set(clip_ids):
                base = strip_comedy(c.get("fx")) if replace else list(c.get("fx") or [])
                c["fx"] = base + _copy.deepcopy(ch)
                hit.append(c["id"])
        if not hit:
            raise ComedyError("clip_not_found", "Klip bulunamadı.")
        return {"level": "clip", "track": tr["id"], "clips": hit, "preset": preset, "fx": ch}
    base = strip_comedy(tr.get("fx")) if replace else list(tr.get("fx") or [])
    tr["fx"] = base + _copy.deepcopy(ch)
    return {"level": "track", "track": tr["id"], "clips": [], "preset": preset, "fx": ch}


def remove_preset(proj: dict[str, Any], track: str) -> dict[str, Any]:
    """Kanaldaki (kanal + klip) tum komik modulleri kaldirir."""
    tr = _track(proj, track)
    n = sum(1 for f in tr.get("fx") or [] if isinstance(f, dict) and f.get("comedy"))
    tr["fx"] = strip_comedy(tr.get("fx"))
    for c in tr.get("clips") or []:
        if c.get("fx"):
            n += sum(1 for f in c["fx"] if isinstance(f, dict) and f.get("comedy"))
            c["fx"] = strip_comedy(c["fx"])
    return {"track": tr["id"], "removed": n}


def dramatic_outro(proj: dict[str, Any], t0: float, t1: float, slow_to: float = 0.55, room: float = 0.95,
                   wet: float = 0.45, hit: str = "impact", tracks: list[str] | None = None) -> dict[str, Any]:
    """[t0, t1) bolgesinde tum duyulan kanallar: bant yavaslamasi (hiz 1 -> slow_to) + buyuk reverb (kuyruk
    OUTRO_TAIL sn) + bolge boyu fade-out; hit = impact (bolge basinda) | riser (bolge sonunda biter) | both | none."""
    from app.core import beat_drop, beat_motion
    a, b = sorted((max(0.0, _num(t0, 0.0)), max(0.0, _num(t1, 0.0))))
    if b - a < 0.25:
        raise ComedyError("too_short", "Outro bölgesi en az 0.25 sn olmalı.")
    slow_to = max(0.2, min(0.95, _num(slow_to, 0.55)))
    ids = list(tracks or []) or [t["id"] for t in proj.get("tracks") or [] if not t.get("drop_fx") and not t.get("mute")]
    done = []
    for tid in ids:
        tr = _track(proj, tid)
        mids = beat_motion.isolate(tr, a, b)
        for c in mids:
            d = beat_motion.clip_len(c)
            c["fx"] = list(c.get("fx") or []) + [
                {"type": "tape", "mode": "slow", "dur": _r(d), "end_speed": _r(slow_to, 4), "curve": 1.0, "outro": True},
                {"type": "reverb", "room_size": max(0.0, min(1.0, _num(room, 0.95))), "damping": 0.35,
                 "wet_level": max(0.0, min(1.0, _num(wet, 0.45))), "dry_level": 0.8, "width": 1.0, "outro": True}]
            c["tail_sec"] = OUTRO_TAIL
            c["fade_out"] = _r(max(0.0, d - 0.01))
            c["outro"] = True
        if mids:
            done.append(tr["id"])
    if not done:
        raise ComedyError("no_clip", "Outro bölgesinde duyulan klip yok.")
    hits = []
    if hit in ("impact", "both"):
        hits += beat_drop.add_riser_impact(proj, a, "impact", 1.0, "", "")["clips"]
    if hit in ("riser", "both"):
        bars = max(0.25, min(4.0, (b - a) / (4.0 * 60.0 / beat_drop._bpm(proj))))
        hits += beat_drop.add_riser_impact(proj, b, "riser", bars, "", "")["clips"]
    return {"tracks": done, "t0": _r(a, 4), "t1": _r(b, 4), "slow_to": slow_to, "hits": hits}
