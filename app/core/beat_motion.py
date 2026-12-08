"""Kami Beat B8b: tek tikla hareketli efektler — stutter, kelime tekrari, "yeah"/adlib etiketi, ters adlib,
tape-stop / tape-start.

Hepsi YIKICI OLMAYAN klip islemleri ve TEK render yolundan gecer (beat_studio.render_track_audio); kaynak dosyaya
dokunulmaz, soz metnine (proj['lyrics']) hic yazilmaz. Geri alma: MCP/arayuz mutate gunlugu (tek adim).

Ortak desen
  - Uretilen kopyalar beat_wordedit.move_range(copy=True) ile DUYULAN sesten alinir (comp/warp/ton dahil) ve
    'motion': {kind, gid} etiketi tasir. Kelimeler paneli bu klipleri saymaz (beat_words.timeline_words) -> kelime
    tekrari / stutter soz panelini degistirmez.
  - Yerine konan ozgun bolge silinmez: ayri klip olur (beat_clips.region_split, 10 ms capraz gecis) ve
    'muted' + 'motion_mute': gid alir -> render'da duyulmaz, kelimeler panelinde yerinde gorunur.

stutter       bolge [t0, t1) (adim izgarasina oturur) -> ilk adim (1/8, 1/16, 1/32, 1/8t, 1/16t; BPM senkron) N kez
              tekrar; istege bagli perde dususu (son tekrarda -pitch_drop yarim ton, voice_shift) ve kazanc azalmasi.
word_repeat   secili kelime [w0, w1) -> kelimeden sonraki ilk izgara noktasindan itibaren N kopya (aralik = kelimeyi
              kapsayan izgara kati), kopya basina kazanc azalmasi.
adlib_tag     kisa kaynak (zaman cizelgesi bolgesi | meme paleti ogesi | dosya kesiti) -> bolgede her `every` vurusta
              (+offset) ya da verilen anlarda "Adlib etiketleri" kanalina.
reverse_adlib secili kelime/bolge ters cevrilir (klip 'reverse'); 'reverse_reverb' modulu + head_sec ile kelimeden
              ONCE kabaran ters reverb kuyrugu (swell). mode 'before' (ozgun kalir, ters kopya kelimeye biter) |
              'in_place' (ozgun bolge ters haliyle degisir).
tape          'stop' (hiz 1 -> 0) / 'start' (0 -> 1) / 'slow' (1 -> end_speed; dramatik outro). Bolge kanal(lar)da ayri
              klip olur, klibe 'tape' modulu (dur sn) eklenir. tail_sec > 0 -> klip HER ZAMAN butun olarak islenir
              (beat_studio kuyruklu klip yolu) -> tampon klip basinda baslar, onizleme == bounce.
              Okuma konumu: stop/slow p(t) = integral_0^t s ; start p(t) = D - integral_t^D s (sonda gercek zamana
              kavusur). s(u) = 1 - (1 - e) u^c (stop/slow), e + (1 - e) u^c (start). Dogrusal enterpolasyon ->
              tepe girisi asmaz (kirpma yok). stop: son %12'de, start: ilk %12'de kosinus fade (DC tutma tiki yok).
"""
from __future__ import annotations

import copy
import math
import uuid
from typing import Any

RATES = {"1/4": 1.0, "1/8": 0.5, "1/16": 0.25, "1/32": 0.125, "1/8t": 1.0 / 3.0, "1/16t": 1.0 / 6.0}
STUT_FADE = 0.003            # sn: stutter dilim kenar fade'i
WORD_FADE = 0.006
MAX_REPEATS = 128
MAX_TAGS = 64
TAPE_FADE = 0.12             # stop/start: dur'un bu orani kadar fade
TAPE_BARS = (0.25, 1.0)      # tape suresi siniri (olcu)
SWELL_MAX = 4.0              # sn
TAG_TRACK_NAME = "Adlib etiketleri"


class MotionError(Exception):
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


def _gid() -> str:
    return "m" + uuid.uuid4().hex[:6]


# ================================================================ DSP: tape stop / start / slow
def read_frac(x, pos):
    """x (n, ch) dogrusal enterpolasyonla kesirli konumlarda; aralik disi 0."""
    import numpy as np
    n = len(x)
    i0 = np.floor(pos).astype(np.int64)
    fr = (pos - i0)[:, None]
    ok0 = (i0 >= 0) & (i0 < n)
    ok1 = (i0 + 1 >= 0) & (i0 + 1 < n)
    a = np.where(ok0[:, None], x[np.clip(i0, 0, n - 1)], 0.0)
    b = np.where(ok1[:, None], x[np.clip(i0 + 1, 0, n - 1)], 0.0)
    return a * (1.0 - fr) + b * fr


def tape_speed(u, mode: str, end_speed: float = 0.0, curve: float = 1.0):
    import numpy as np
    u = np.clip(np.asarray(u, dtype=np.float64), 0.0, 1.0)
    c = max(0.25, min(4.0, curve))
    e = max(0.0, min(1.0, end_speed))
    if mode == "start":
        return e + (1.0 - e) * u ** c
    return 1.0 - (1.0 - e) * u ** c


def tape_positions(D: int, mode: str, end_speed: float = 0.0, curve: float = 1.0):
    """Ornek basina okuma konumu (tampon basina gore, ornek) ve hiz. D: rampa uzunlugu (ornek)."""
    import numpy as np
    u = (np.arange(D) + 0.5) / max(1, D)
    s = tape_speed(u, mode, end_speed, curve)
    if mode == "start":
        rev = np.cumsum(s[::-1])[::-1]                 # sum_{j >= k} s_j
        p = D - rev
    else:
        p = np.concatenate([[0.0], np.cumsum(s)[:-1]])
    return p, s


def tape_process(data, sr: int, mode: str, dur: float, end_speed: float = 0.0, curve: float = 1.0):
    """(n, 2) tamponun ilk dur sn'si rampa ile okunur; geri kalani aynen."""
    import numpy as np
    x = np.asarray(data, dtype=np.float32)
    n = len(x)
    D = min(n, int(round(max(0.0, dur) * sr)))
    if D < 8:
        return x
    mode = mode if mode in ("stop", "start", "slow") else "stop"
    e = 0.0 if mode in ("stop", "start") else max(0.05, min(0.99, end_speed))
    p, _ = tape_positions(D, mode, e, curve)
    seg = read_frac(x[:D].astype(np.float64), p)
    F = max(1, int(TAPE_FADE * D))
    g = np.ones(D)
    if mode == "stop":
        g[D - F:] = 0.5 + 0.5 * np.cos(np.pi * np.arange(1, F + 1) / F)
    elif mode == "start":
        g[:F] = 0.5 - 0.5 * np.cos(np.pi * np.arange(F) / F)
    y = x.copy()
    y[:D] = (seg * g[:, None]).astype(np.float32)
    return y


def fx_tape(data, sr: int, fx: dict[str, Any], pb=None):
    """beat_fx kancasi: tampon = klip (kuyruklu klip yolu; klip basinda baslar)."""
    return tape_process(data, sr, str(fx.get("mode") or "stop"), _num(fx.get("dur"), 0.0),
                        _num(fx.get("end_speed"), 0.0), _num(fx.get("curve"), 1.0))


# ================================================================ klip yardimcilari
def _bpm(proj: dict[str, Any]) -> float:
    b = _num(proj.get("bpm"), 120.0)
    return b if b > 0 else 120.0


def _track(proj: dict[str, Any], tid: str) -> dict[str, Any]:
    for t in proj.get("tracks") or []:
        if str(t.get("id")) == str(tid):
            return t
    raise MotionError("track_not_found", f"Kanal bulunamadı: {tid}")


def step_of(proj: dict[str, Any], rate: str) -> float:
    if str(rate) not in RATES:
        raise MotionError("bad_rate", "rate: " + " | ".join(RATES))
    return 60.0 / _bpm(proj) * RATES[str(rate)]


def snap(proj: dict[str, Any], t: float, step: float, mode: str = "round") -> float:
    from app.core import beat_warp
    o = beat_warp.grid_origin(proj, max(0.0, t))
    k = (t - o) / step
    k = math.ceil(k - 1e-6) if mode == "ceil" else (math.floor(k + 1e-6) if mode == "floor" else round(k))
    return max(0.0, o + k * step)


def clip_len(c: dict[str, Any]) -> float:
    from app.core import beat_clips
    s, e = beat_clips.clip_bounds(c)
    return e - s


def isolate(tr: dict[str, Any], a: float, b: float, xfade: float | None = None) -> list[dict[str, Any]]:
    """[a, b) ile ortusen duyulan klipler ayri parca olur (region_split); orta AKTIF parcalar (tr['clips'] icindeki
    sozlukler) doner."""
    from app.core import beat_clips
    hit = []
    for c in list(beat_clips.stack_view(tr.get("clips") or [], expand=False)):
        s, e = beat_clips.clip_bounds(c)
        if c.get("muted") or min(b, e) - max(a, s) < beat_clips.MIN_LEN:
            continue
        hit.append((c["id"], max(a, s), min(b, e)))
    mids = []
    for cid, lo, hi in hit:
        rs = beat_clips.region_split(tr["clips"], cid, lo, hi, *(() if xfade is None else (xfade,)))
        tr["clips"] = rs["clips"]
        m = next((x for x in tr["clips"] if x.get("id") == rs.get("mid_id")), None)
        if m is not None:
            mids.append(m)
    return mids


def heard_copies(tr: dict[str, Any], a: float, b: float, dest: float, fade: float) -> list[dict[str, Any]]:
    """Kanalin [a, b) DUYULAN sesi dest'e kopya klip(ler) (listeye eklenmez)."""
    from app.core import beat_wordedit as BW
    base = [dict(c) for c in tr.get("clips") or [] if not c.get("motion_mute")]
    r = BW.move_range(base, a, b, dest, copy=True, fade=fade)
    if not r.get("ok"):
        raise MotionError("nothing_here", "Bölgede duyulan ses yok.")
    return r["clips"][len(base):]


def _mute_region(tr: dict[str, Any], a: float, b: float, gid: str, xfade: float | None = None) -> list[str]:
    out = []
    for m in isolate(tr, a, b, xfade):
        m["muted"] = True
        m["motion_mute"] = gid
        out.append(m["id"])
    return out


def _tag(c: dict[str, Any], kind: str, gid: str, **extra: Any) -> dict[str, Any]:
    from app.core import beat_clips
    c = copy.deepcopy(c)
    c["id"] = beat_clips._new_id()
    for k in ("stack_id", "stack_active", "comp", "comp_of", "comp_src", "muted", "motion_mute"):
        c.pop(k, None)
    c["motion"] = {"kind": kind, "gid": gid, **extra}
    return c


# ================================================================ islemler (proje yerinde degisir)
def stutter(proj: dict[str, Any], track: str, t0: float, t1: float, rate: str = "1/16", pitch_drop: float = 0.0,
            decay_db: float = 0.0) -> dict[str, Any]:
    tr = _track(proj, track)
    L = step_of(proj, rate)
    a = snap(proj, min(t0, t1), L)
    b = snap(proj, max(t0, t1), L)
    if b - a < 2 * L - 1e-9:
        b = a + 2 * L
    n = max(2, min(MAX_REPEATS, int(round((b - a) / L))))
    b = a + n * L
    gid = _gid()
    src = heard_copies(tr, a, a + L, a, STUT_FADE)
    muted = _mute_region(tr, a, b, gid, STUT_FADE)
    pd = max(0.0, min(12.0, _num(pitch_drop, 0.0)))
    dd = max(0.0, min(24.0, _num(decay_db, 0.0)))
    made = []
    for k in range(n):
        u = k / (n - 1) if n > 1 else 0.0
        for p in src:
            q = _tag(p, "stutter", gid, k=k)
            q["start"] = _r(p["start"] + k * L)
            if dd:
                q["gain_db"] = _r(_num(q.get("gain_db"), 0.0) - dd * u)
            if pd and u > 0:
                q["fx"] = list(q.get("fx") or []) + [{"type": "voice_shift", "semitones": _r(-pd * u, 3),
                                                      "window_ms": 25.0, "motion": gid}]
            made.append(q)
    tr["clips"] = list(tr.get("clips") or []) + made
    return {"gid": gid, "track": tr["id"], "t0": _r(a, 4), "t1": _r(b, 4), "step": _r(L, 6), "repeats": n,
            "rate": rate, "clips": [c["id"] for c in made], "muted": muted}


def word_repeat(proj: dict[str, Any], track: str, t0: float, t1: float, times: int = 3, grid: str = "1/8",
                decay_db: float = 3.0) -> dict[str, Any]:
    tr = _track(proj, track)
    w0, w1 = sorted((max(0.0, _num(t0, 0.0)), max(0.0, _num(t1, 0.0))))
    if w1 - w0 < 0.03:
        raise MotionError("too_short", "Kelime çok kısa.")
    g = step_of(proj, grid)
    times = max(1, min(16, int(_num(times, 3))))
    space = g * max(1, math.ceil((w1 - w0) / g - 1e-6))
    first = snap(proj, w1, g, "ceil")
    gid = _gid()
    src = heard_copies(tr, w0, w1, w0, WORD_FADE)
    dd = max(0.0, min(24.0, _num(decay_db, 3.0)))
    made, at = [], []
    for k in range(times):
        dest = first + k * space
        for p in src:
            q = _tag(p, "word_repeat", gid, k=k)
            q["start"] = _r(p["start"] - w0 + dest)
            q["gain_db"] = _r(_num(q.get("gain_db"), 0.0) - dd * (k + 1))
            made.append(q)
        at.append(_r(dest, 4))
    tr["clips"] = list(tr.get("clips") or []) + made
    return {"gid": gid, "track": tr["id"], "word": [_r(w0, 4), _r(w1, 4)], "at": at, "grid": grid,
            "clips": [c["id"] for c in made]}


def tag_track(proj: dict[str, Any], track: str = "", create: bool = True) -> dict[str, Any] | None:
    from app.core import beat_layers
    if track:
        return _track(proj, track)
    tr = next((t for t in proj.get("tracks") or [] if t.get("adlib_tags")), None)
    if tr is None and create:
        tracks = proj.get("tracks") or []
        tr = beat_layers.new_track(tracks, role="sample", name=TAG_TRACK_NAME)
        tr["adlib_tags"] = True
        tr["volume_db"] = -2.0
        proj["tracks"] = beat_layers.add_track(tracks, tr)
        if tr not in proj["tracks"]:
            raise MotionError("too_many_tracks", "En fazla 24 kanal.")
    return tr


def tag_positions(proj: dict[str, Any], t0: float, t1: float, every: float = 4.0, offset: float = 0.0) -> list[float]:
    from app.core import beat_warp
    spb = 60.0 / _bpm(proj)
    ev = max(0.25, min(32.0, _num(every, 4.0))) * spb
    off = max(0.0, _num(offset, 0.0)) * spb
    a, b = sorted((max(0.0, _num(t0, 0.0)), max(0.0, _num(t1, 0.0))))
    o = beat_warp.grid_origin(proj, a)
    k = math.ceil((a - off - o) / ev - 1e-6)
    out = []
    while len(out) < MAX_TAGS:
        t = o + k * ev + off
        if t >= b - 1e-6:
            break
        if t >= a - 1e-6:
            out.append(_r(t, 6))
        k += 1
    return out


def _source_clips(proj: dict[str, Any], source: dict[str, Any]) -> tuple[list[dict[str, Any]], float, str]:
    """Etiket kaynagi -> (0 sn'de baslayan kopya klip(ler), sure, ad)."""
    from app.core import beat_clips, beat_studio
    s = dict(source or {})
    if s.get("meme"):
        from app.core import beat_meme
        it = beat_meme.get_item(str(s["meme"]))
        if it is None:
            raise MotionError("meme_not_found", "Palet öğesi bulunamadı.")
        path, a, b, name = it["path"], 0.0, float(it.get("duration") or 0.0), it.get("name") or "meme"
    elif s.get("path"):
        path, a, b, name = str(s["path"]), _num(s.get("src_in"), 0.0), _num(s.get("src_out"), 0.0), "dosya"
    elif s.get("track") is not None and s.get("start") is not None and s.get("end") is not None:
        tr = _track(proj, str(s["track"]))
        a, b = sorted((_num(s["start"], 0.0), _num(s["end"], 0.0)))
        if b - a < 0.03:
            raise MotionError("too_short", "Kaynak bölge çok kısa.")
        cl = heard_copies(tr, a, b, 0.0, WORD_FADE)
        return cl, b - a, f"{tr.get('name') or tr['id']} {a:.2f} sn"
    else:
        raise MotionError("no_source", "Kaynak gerekli: {track, start, end} | {meme} | {path, src_in, src_out}.")
    import os
    if not os.path.isfile(path):
        raise MotionError("file_missing", "Kaynak dosya yok.")
    L = beat_studio.audio_duration(path) or 0.0
    b = min(b, L) if b > 0 else L
    if b - a < 0.03:
        raise MotionError("too_short", "Kaynak çok kısa.")
    c = beat_clips.normalize({"id": beat_clips._new_id(), "path": path, "take_id": "", "src_in": _r(a), "src_out": _r(b),
                              "src_len": _r(L), "start": 0.0, "gain_db": 0.0, "fade_in": 0.003, "fade_out": 0.006})
    return [c], b - a, str(name)


def adlib_tag(proj: dict[str, Any], source: dict[str, Any], t0: float | None = None, t1: float | None = None,
              every: float = 4.0, offset: float = 0.0, times: list[float] | None = None, track: str = "",
              gain_db: float = 0.0) -> dict[str, Any]:
    src, dur, name = _source_clips(proj, source)
    if times:
        pos = sorted({_r(max(0.0, _num(t, 0.0)), 6) for t in times})[:MAX_TAGS]
    else:
        if t0 is None or t1 is None:
            raise MotionError("no_region", "Bölge (start/end) ya da anlar (times) gerekli.")
        pos = tag_positions(proj, t0, t1, every, offset)
    if not pos:
        raise MotionError("no_positions", "Bölgede yerleştirilecek ızgara noktası yok.")
    tr = tag_track(proj, track)
    gid = _gid()
    made = []
    for i, t in enumerate(pos):
        for p in src:
            q = _tag(p, "adlib_tag", gid, k=i)
            q["start"] = _r(p["start"] + t)
            q["gain_db"] = _r(_num(q.get("gain_db"), 0.0) + _num(gain_db, 0.0))
            made.append(q)
    tr["clips"] = list(tr.get("clips") or []) + made
    return {"gid": gid, "track": tr["id"], "at": pos, "source": name, "dur": _r(dur, 4), "clips": [c["id"] for c in made]}


def reverse_adlib(proj: dict[str, Any], track: str, t0: float, t1: float, mode: str = "before",
                  swell_beats: float = 1.0, room: float = 0.85, wet: float = 0.55) -> dict[str, Any]:
    from app.core import beat_clips
    tr = _track(proj, track)
    a, b = sorted((max(0.0, _num(t0, 0.0)), max(0.0, _num(t1, 0.0))))
    if b - a < 0.03:
        raise MotionError("too_short", "Bölge çok kısa.")
    mode = "in_place" if mode == "in_place" else "before"
    swell = max(0.0, min(SWELL_MAX, _num(swell_beats, 1.0) * 60.0 / _bpm(proj)))
    gid = _gid()
    src = heard_copies(tr, a, b, a, WORD_FADE)
    muted = _mute_region(tr, a, b, gid, WORD_FADE) if mode == "in_place" else []
    end = b if mode == "in_place" else a                # ters kopyanin bitis ani
    made = []
    for p in src:
        s, e = beat_clips.clip_bounds(p)
        q = _tag(p, "reverse_adlib", gid, mode=mode)
        q["reverse"] = True
        q["start"] = _r(max(0.0, end - (e - a)))       # ayna: kaynakta sonda olan basa
        q["fx"] = list(q.get("fx") or []) + [{"type": "reverse_reverb", "room_size": max(0.0, min(1.0, _num(room, 0.85))),
                                              "damping": 0.5, "wet_level": max(0.0, min(1.0, _num(wet, 0.55))),
                                              "dry_level": 1.0, "motion": gid}]
        q["head_sec"] = _r(min(swell, max(0.0, q["start"])))
        made.append(beat_clips.normalize(q))
    tr["clips"] = list(tr.get("clips") or []) + made
    return {"gid": gid, "track": tr["id"], "t0": _r(a, 4), "t1": _r(b, 4), "mode": mode, "swell": _r(swell, 4),
            "clips": [c["id"] for c in made], "muted": muted}


def tape(proj: dict[str, Any], mode: str = "stop", t0: float | None = None, t1: float | None = None,
         at: float | None = None, bars: float = 0.5, tracks: list[str] | None = None, curve: float = 1.0) -> dict[str, Any]:
    from app.core import beat_warp
    mode = "start" if mode == "start" else "stop"
    bar = 4.0 * 60.0 / _bpm(proj)
    if t0 is not None and t1 is not None:
        a, b = sorted((max(0.0, _num(t0, 0.0)), max(0.0, _num(t1, 0.0))))
        D = max(TAPE_BARS[0] * bar, min(TAPE_BARS[1] * bar, b - a))
        if mode == "stop":
            a = b - D
        else:
            b = a + D
    else:
        if at is None:
            raise MotionError("no_region", "Bölge (start/end) ya da an (at) + bars gerekli.")
        t = max(0.0, beat_warp.nearest_grid(proj, _num(at, 0.0), "1/16"))
        D = max(TAPE_BARS[0], min(TAPE_BARS[1], _num(bars, 0.5))) * bar
        a, b = (t - D, t) if mode == "stop" else (t, t + D)
    a = max(0.0, a)
    if b - a < 0.05:
        raise MotionError("too_short", "Bölge çok kısa.")
    ids = list(tracks or []) or [t["id"] for t in proj.get("tracks") or [] if not t.get("mute")]
    gid = _gid()
    done, clips = [], []
    for tid in ids:
        tr = _track(proj, tid)
        for m in isolate(tr, a, b):
            m["fx"] = list(m.get("fx") or []) + [{"type": "tape", "mode": mode, "dur": _r(clip_len(m)),
                                                  "curve": max(0.25, min(4.0, _num(curve, 1.0))), "motion": gid}]
            m["tail_sec"] = max(0.01, _num(m.get("tail_sec"), 0.0))
            m["motion_fx"] = gid
            clips.append(m["id"])
            if tr["id"] not in done:
                done.append(tr["id"])
    if not clips:
        raise MotionError("no_clip", "Bölgede duyulan klip yok.")
    return {"gid": gid, "mode": mode, "t0": _r(a, 4), "t1": _r(b, 4), "bars": _r((b - a) / bar, 4), "tracks": done,
            "clips": clips}


def list_groups(proj: dict[str, Any]) -> list[dict[str, Any]]:
    """Projedeki hareketli efekt gruplari (ozet)."""
    g: dict[str, dict[str, Any]] = {}
    for tr in proj.get("tracks") or []:
        for c in tr.get("clips") or []:
            m = c.get("motion") if isinstance(c.get("motion"), dict) else None
            gid = (m or {}).get("gid") or c.get("motion_fx")
            if not gid:
                continue
            e = g.setdefault(gid, {"gid": gid, "kind": (m or {}).get("kind") or "tape", "tracks": set(), "clips": 0,
                                   "t0": float("inf")})
            e["tracks"].add(tr["id"])
            e["clips"] += 1
            e["t0"] = min(e["t0"], _num(c.get("start"), 0.0))
    return [dict(v, tracks=sorted(v["tracks"]), t0=_r(v["t0"], 3)) for v in sorted(g.values(), key=lambda x: x["t0"])]
