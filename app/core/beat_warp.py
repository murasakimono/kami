"""Kami Beat B4: zamanlama duzeltme (klip duzeyinde, yikici degil) + TEK eslem fonksiyonu (src_to_out / out_to_src).

Klip alani
  warp: {on, grid ("1/8"|"1/16"|"1/8t"|"1/16t"|"1/4"), amount (0-100: izgaraya cekme orani), window_ms (yalniz bu
         kadar sapmayi duzelt; daha uzaktakiler kasitli sayilir), min_ms (altindaki sapmalara dokunma),
         anchors: [[kaynak_t, hedef_t(, "m")], ...], lock_manual: true}
  Iki zaman da KAYNAK DOSYA zamanidir: hedef_t, kelimenin esnetmeden sonra duyulacagi yerin kaynak cinsinden
  karsiligi. Zaman cizelgesi = clip.start + (eslem(s) - src_in). Klip basi (src_in) ve sonu (src_out) her zaman sabit
  capa: klip uzunlugu ve sonraki klipler kaymaz. Bolunen / kirpilan / comp parcasi klipte ic capalar korunur, yeni
  kenarlar sabit capa olur (her yerde ayni kural -> cizim, kelimeler, sozle duzenleme ve render ayni eslemi gorur).
  Esnetme orani (kaynak sure / hedef sure) her bolumde [0.8, 1.25] araliginda tutulur (asan capa zayiflatilir).
  Esleme monoton: capalar kesismez.

Capa hesabi (compute)
  Noktalar: B3 kelime baslangiclari (rap'te hece/kelime basi = vurus), yoksa beat_analysis.onsets. Hedef = en yakin
  izgara noktasi (proje BPM'i; izgara kokeni: noktayi iceren bolumun basi, yoksa beat klibinin basi, yoksa soz
  baslangici). Cekme = sapma x amount. Elle zamanlanmis kelimeler (words_manual, satir capasi) SABIT capa (simdiki
  yerinde kalir) — allow_manual acikca verilmedikce.
"""
from __future__ import annotations

import math
from typing import Any

GRIDS = {"1/4": 1.0, "1/8": 0.5, "1/16": 0.25, "1/8t": 1.0 / 3.0, "1/16t": 1.0 / 6.0}
DEFAULTS: dict[str, Any] = {"on": True, "grid": "1/16", "amount": 70.0, "window_ms": 90.0, "min_ms": 8.0,
                            "anchors": [], "lock_manual": True}
RATIO_LO, RATIO_HI = 0.8, 1.25
EDGE = 0.012                 # sn: klip kenarina bundan yakin capa kullanilmaz
MIN_GAP = 0.010              # sn: bundan yakin iki capadan ilki kalir


def _num(v: Any, d: float) -> float:
    if isinstance(v, bool):
        return d
    try:
        x = float(v)
    except (TypeError, ValueError):
        return d
    return x if math.isfinite(x) else d


def normalize(w: Any) -> dict[str, Any] | None:
    """Klip warp alani (kopya). Gecersiz -> None (alan silinir)."""
    if not isinstance(w, dict):
        return None
    grid = str(w.get("grid") or DEFAULTS["grid"])
    if grid not in GRIDS:
        grid = DEFAULTS["grid"]
    anchors = []
    for a in w.get("anchors") or []:
        if isinstance(a, (list, tuple)) and len(a) >= 2:
            s, t = _num(a[0], -1.0), _num(a[1], -1.0)
            if s < 0 or t < 0:
                continue
            row: list[Any] = [round(s, 5), round(t, 5)]
            if len(a) > 2 and a[2] in ("m", "f"):
                row.append(a[2])
            anchors.append(row)
    anchors.sort(key=lambda r: r[0])
    return {"on": bool(w.get("on", True)), "grid": grid,
            "amount": max(0.0, min(100.0, _num(w.get("amount"), DEFAULTS["amount"]))),
            "window_ms": max(5.0, min(400.0, _num(w.get("window_ms"), DEFAULTS["window_ms"]))),
            "min_ms": max(0.0, min(60.0, _num(w.get("min_ms"), DEFAULTS["min_ms"]))),
            "anchors": anchors, "lock_manual": bool(w.get("lock_manual", True))}


# ---------------------------------------------------------------- capa kisiti (monoton + oran)
def enforce(xs: list[float], ys: list[float], fixed: list[bool] | None = None,
            lo: float = RATIO_LO, hi: float = RATIO_HI) -> list[float]:
    """ys'yi (hedefler) her bolumde lo <= dx/dy <= hi olacak sekilde duzeltir; ilk ve son dugum ve fixed=True
    olanlar oynamaz. Sapma d = y - x; kisit: d[i+1] - d[i] in [dx(1/hi - 1), dx(1/lo - 1)]. Ileri/geri kirpma
    (asan capa zayiflar), sonunda dogrulama; olmazsa sapmalar yarilanir."""
    n = len(xs)
    if n <= 2:
        return list(xs)
    fx = list(fixed) if fixed else [False] * n
    fx[0] = fx[-1] = True
    d = [ys[i] - xs[i] for i in range(n)]
    d[0] = d[-1] = 0.0

    def bounds(i: int) -> tuple[float, float]:
        dx = xs[i + 1] - xs[i]
        return dx * (1.0 / hi - 1.0), dx * (1.0 / lo - 1.0)

    def ok() -> bool:
        for i in range(n - 1):
            a, b = bounds(i)
            if not (a - 1e-9 <= d[i + 1] - d[i] <= b + 1e-9):
                return False
        return True
    for _ in range(12):
        for i in range(1, n):                  # ileri
            if fx[i]:
                continue
            a, b = bounds(i - 1)
            d[i] = min(max(d[i], d[i - 1] + a), d[i - 1] + b)
        for i in range(n - 2, -1, -1):         # geri
            if fx[i]:
                continue
            a, b = bounds(i)
            d[i] = min(max(d[i], d[i + 1] - b), d[i + 1] - a)
        if ok():
            break
    k = 0
    while not ok() and k < 40:
        d = [0.0 if fx[i] and (i in (0, n - 1)) else (d[i] if fx[i] else d[i] * 0.5) for i in range(n)]
        k += 1
    if not ok():
        d = [0.0] * n
    return [xs[i] + d[i] for i in range(n)]


def knots(clip: dict[str, Any]) -> tuple[list[float], list[float]]:
    """Klibin eslem dugumleri (kaynak -> hedef, ikisi de kaynak zamaninda). Warp yoksa kimlik [src_in, src_out]."""
    a = _num(clip.get("src_in"), 0.0)
    b = max(a, _num(clip.get("src_out"), a))
    w = clip.get("warp")
    xs, ys = [a], [a]
    fixed = [True]
    if isinstance(w, dict) and w.get("on", True) and w.get("anchors"):
        for row in sorted((r for r in w["anchors"] if isinstance(r, (list, tuple)) and len(r) >= 2), key=lambda r: _num(r[0], 0)):
            s, t = _num(row[0], -1.0), _num(row[1], -1.0)
            if s <= a + EDGE or s >= b - EDGE or t <= a + EDGE / 2 or t >= b - EDGE / 2:
                continue
            if s - xs[-1] < MIN_GAP:
                continue
            xs.append(s)
            ys.append(t)
            fixed.append(len(row) > 2 and row[2] == "f")
    xs.append(b)
    ys.append(b)
    fixed.append(True)
    ys = enforce(xs, ys, fixed)
    return xs, ys


def is_warped(clip: dict[str, Any]) -> bool:
    xs, ys = knots(clip)
    return any(abs(x - y) > 1e-5 for x, y in zip(xs, ys))


def _interp(v, xp: list[float], fp: list[float]):
    import numpy as np
    return np.interp(v, xp, fp)


class Mapper:
    """Bir klibin eslemi (dugumler bir kez hesaplanir). fwd: kaynak -> zaman cizelgesi, inv: tersi.
    Skaler verilirse skaler (float), dizi verilirse numpy dizisi doner."""

    def __init__(self, clip: dict[str, Any]):
        self.a = _num(clip.get("src_in"), 0.0)
        self.st = _num(clip.get("start"), 0.0)
        self.xs, self.ys = knots(clip)
        self.ident = len(self.xs) <= 2 or not any(abs(x - y) > 1e-9 for x, y in zip(self.xs, self.ys))

    def map_src(self, s):
        if self.ident:
            return s if not hasattr(s, "__len__") else __import__("numpy").asarray(s, dtype="float64")
        r = _interp(s, self.xs, self.ys)
        return float(r) if not hasattr(s, "__len__") else r

    def fwd(self, s):
        r = self.map_src(s)
        return self.st + (r - self.a)

    def inv(self, t):
        import numpy as np
        u = (np.asarray(t, dtype="float64") if hasattr(t, "__len__") else float(t)) - self.st + self.a
        if self.ident:
            return u
        r = _interp(u, self.ys, self.xs)
        return float(r) if not hasattr(t, "__len__") else r


def src_map(clip: dict[str, Any], s):
    """Kaynak zamani -> esnetilmis kaynak zamani (ayni eksende)."""
    return Mapper(clip).map_src(s)


def src_to_out(clip: dict[str, Any], s):
    """TEK eslem: kaynak zamani -> zaman cizelgesi. Warp yoksa clip.start + (s - src_in)."""
    return Mapper(clip).fwd(s)


def out_to_src(clip: dict[str, Any], t):
    """Ters eslem: zaman cizelgesi -> kaynak zamani."""
    return Mapper(clip).inv(t)


def linear_time(clip: dict[str, Any], t: float) -> float:
    """Warp'li klipte zaman cizelgesi t'nin duz (esnetmesiz) karsiligi: klip kesme islemleri (trim/split) bu
    eksende calisir (src = src_in + (t_lin - start))."""
    return _num(clip.get("start"), 0.0) + (out_to_src(clip, float(t)) - _num(clip.get("src_in"), 0.0))


def stretch_samples(clip: dict[str, Any], n: int, sr: int):
    """Ornek basina esnetme orani dizisi (giris = kaynak kesiti, n ornek) ya da None (warp yok).
    Oran = kaynak sure / hedef sure (pedalboard: >1 hizlandirir)."""
    import numpy as np
    xs, ys = knots(clip)
    if len(xs) <= 2 or not any(abs(x - y) > 1e-5 for x, y in zip(xs, ys)):
        return None
    a = xs[0]
    t = a + np.arange(n) / float(sr)
    out = np.ones(n, dtype="float64")
    for k in range(len(xs) - 1):
        dx, dy = xs[k + 1] - xs[k], ys[k + 1] - ys[k]
        r = dx / dy if dy > 1e-9 else 1.0
        i0 = int(round((xs[k] - a) * sr))
        i1 = n if k == len(xs) - 2 else int(round((xs[k + 1] - a) * sr))
        out[max(0, i0):max(0, min(n, i1))] = r
    return out


# ---------------------------------------------------------------- izgara
def grid_step(bpm: Any, grid: str = "1/16") -> float:
    b = _num(bpm, 120.0)
    if b <= 0:
        b = 120.0
    return 60.0 / b * GRIDS.get(str(grid), 0.25)


def grid_origin(proj: dict[str, Any], t: float) -> float:
    """Izgara kokeni: t'yi iceren bolumun basi (bolumler bar hizali), yoksa beat klibinin basi, yoksa soz baslangici."""
    best = None
    for s in proj.get("sections") or []:
        try:
            s0, s1 = float(s.get("start")), float(s.get("end"))
        except (TypeError, ValueError):
            continue
        if s0 <= t < s1:
            return s0
        if s0 <= t and (best is None or s0 > best):
            best = s0
    if best is not None:
        return best
    for tr in proj.get("tracks") or []:
        if tr.get("role") == "beat" and tr.get("clips"):
            try:
                return min(float(c.get("start") or 0.0) for c in tr["clips"] if not c.get("muted"))
            except ValueError:
                pass
    lt = proj.get("lyric_times") if isinstance(proj.get("lyric_times"), dict) else {}
    try:
        return float(lt.get("start")) if lt.get("start") is not None else 0.0
    except (TypeError, ValueError):
        return 0.0


def nearest_grid(proj: dict[str, Any], t: float, grid: str = "1/16") -> float:
    g = grid_step(proj.get("bpm"), grid)
    o = grid_origin(proj, t)
    return o + round((t - o) / g) * g


def deviation_stats(proj: dict[str, Any], times: list[float], grid: str = "1/16") -> dict[str, Any]:
    """beat_analysis.grid_deviation_ms ile uyumlu ozet (izgara kokeni hizali: zamanlar kokene gore kaydirilir)."""
    from app.core import beat_analysis
    if not times:
        return {"mean_abs_ms": None, "count": 0}
    div = {"1/4": 4, "1/8": 8, "1/16": 16}.get(grid)
    shifted = [t - grid_origin(proj, t) for t in times]
    if div:
        return beat_analysis.grid_deviation_ms(shifted, _num(proj.get("bpm"), 120.0), div)
    g = grid_step(proj.get("bpm"), grid)
    sd = sorted((t - round(t / g) * g) * 1000.0 for t in shifted)
    off = sd[len(sd) // 2]
    return {"mean_abs_ms": round(sum(abs(d) for d in sd) / len(sd), 1), "offset_ms": round(off, 1),
            "spread_ms": round(sum(abs(d - off) for d in sd) / len(sd), 1), "max_ms": round(max(abs(d) for d in sd), 1),
            "count": len(sd), "grid_ms": round(g * 1000.0, 1)}


# ---------------------------------------------------------------- noktalar + capa hesabi
def clip_points(proj: dict[str, Any], tr: dict[str, Any], clip: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
    """Klibin vurus noktalari (kaynak zamani): kelime baslangiclari, yoksa enerji baslangiclari.
    Dondurur ([{s, w, li, manual}], kaynak: words | onsets | '')."""
    from app.core import beat_words
    a, b = _num(clip.get("src_in"), 0.0), _num(clip.get("src_out"), 0.0)
    member = {k: v for k, v in clip.items() if k not in ("comp",)}
    try:
        tw = beat_words.timeline_words(proj, tr, member=member)
    except Exception:
        tw = {"words": [], "engine": ""}
    pts = []
    for w in tw.get("words") or []:
        s = _num(w.get("s"), -1.0)
        if a + EDGE < s < b - EDGE:
            pts.append({"s": s, "w": w.get("w") or "", "li": w.get("li"), "manual": bool(w.get("manual")),
                        "est": bool(w.get("est"))})
    if pts:
        return pts, "words"
    try:
        from app.core import beat_analysis, beat_studio
        x, _ = beat_studio._read_audio_np(str(clip.get("path") or ""), beat_analysis.SR)
        i0, i1 = int(a * beat_analysis.SR), int(b * beat_analysis.SR)
        ons = beat_analysis.onsets(x[i0:i1])
        pts = [{"s": a + o, "w": "", "li": None, "manual": False, "est": True} for o in ons if a + EDGE < a + o < b - EDGE]
    except Exception:
        pts = []
    return pts, ("onsets" if pts else "")


def compute(proj: dict[str, Any], tr: dict[str, Any], clip: dict[str, Any], settings: dict[str, Any] | None = None,
            allow_manual: bool = False, points: list[dict[str, Any]] | None = None,
            only: tuple[float, float] | None = None) -> dict[str, Any]:
    """Capalari hesaplar (klibe yazmaz). settings: warp alanlari (grid/amount/window_ms/min_ms). only=(t0, t1):
    yalniz bu zaman cizelgesi araligindaki noktalar duzeltilir, digerleri simdiki yerinde sabit kalir.
    Dondurur {anchors, points[{s, w, t, grid_t, dev_ms, action, new_t}], source, before, after}."""
    st = normalize(dict(DEFAULTS, **{k: v for k, v in (settings or {}).items() if v is not None})) or dict(DEFAULTS)
    if points is None:
        points, source = clip_points(proj, tr, clip)
    else:
        source = "given"
    amt = st["amount"] / 100.0
    win, mn = st["window_ms"] / 1000.0, st["min_ms"] / 1000.0
    a = _num(clip.get("src_in"), 0.0)
    start = _num(clip.get("start"), 0.0)
    cur = dict(clip)                      # simdiki eslem (elle kelime simdiki yerinde kalsin)
    rows: list[list[Any]] = []
    out_pts = []
    for p in sorted(points, key=lambda q: q["s"]):
        s = float(p["s"])
        t_now = float(src_to_out(cur, s))
        t_lin = start + (s - a)
        g = nearest_grid(proj, t_lin, st["grid"])
        dev = t_lin - g
        cur_tgt = float(src_map(cur, s))
        action = "fix"
        if p.get("manual") and st["lock_manual"] and not allow_manual:
            action, tgt = "manual", cur_tgt
        elif only and not (only[0] - 1e-6 <= t_now < only[1]):
            action, tgt = "outside", cur_tgt
        elif abs(dev) < mn:
            action, tgt = "small", s
        elif abs(dev) > win:
            action, tgt = "far", s
        else:
            tgt = s - dev * amt
        flag = "f" if action != "fix" else None
        rows.append([round(s, 5), round(tgt, 5)] + ([flag] if flag else []))
        out_pts.append({"s": round(s, 4), "w": p.get("w") or "", "li": p.get("li"), "t": round(t_now, 4),
                        "grid_t": round(g, 4), "dev_ms": round(dev * 1000.0, 1), "action": action})
    # manuel (kullanicinin surukledigi) capalar korunur
    for row in (normalize(clip.get("warp")) or {}).get("anchors") or []:
        if len(row) > 2 and row[2] == "m" and not any(abs(r[0] - row[0]) < MIN_GAP for r in rows):
            rows.append(list(row))
    rows.sort(key=lambda r: r[0])
    new = dict(clip, warp=dict(st, anchors=rows, on=True))
    xs, ys = knots(new)
    eff = {round(x, 5): y for x, y in zip(xs, ys)}
    for p in out_pts:
        p["new_t"] = round(float(src_to_out(new, p["s"])), 4)
        p["moved_ms"] = round((p["new_t"] - p["t"]) * 1000.0, 1)
    anchors = []
    for r in rows:
        y = eff.get(round(r[0], 5), r[1])
        anchors.append([r[0], round(y, 5)] + r[2:])
    before = deviation_stats(proj, [p["t"] for p in out_pts], st["grid"])
    after = deviation_stats(proj, [p["new_t"] for p in out_pts], st["grid"])
    return {"anchors": anchors, "points": out_pts, "source": source, "before": before, "after": after,
            "settings": {k: st[k] for k in ("grid", "amount", "window_ms", "min_ms", "lock_manual")}}
