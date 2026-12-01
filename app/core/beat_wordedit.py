"""Kami Beat B3: sozle duzenleme + kelimeye sag tik islemleri (saf, yan etkisiz; yeni liste/sozluk dondurur).

Hepsi YIKICI OLMAYAN klip islemleri: kaynak dosyaya dokunulmaz, yalniz klip kesitleri (src_in/src_out/start) degisir.
  delete_range : [t0, t1) sesi kanaldan cikar. Varsayilan BOSLUK BIRAKIR (rap'te beat senkronu korunur);
                 close_gap=True acikca verilirse sonraki klipler sola kayar.
  move_range   : araligi ayri klip(ler) yapip yeni zamana tasir (copy=True: kopyalar).
  copy_to      : araligin DUYULAN sesini baska bir kanala ayni zamana (ya da kaymayla) kopyalar.
  gain_range   : ses otomasyonuna kelime cevresinde rampali nokta cifti (mevcut otomasyon korunur).
  throws       : kelime suresince bus'a send patlamasi (render: beat_mixbus.send_env).
Sinirlar beat_words'te inceltilmis (kelime arasi enerji minimumu) noktalardir; kesimlerde 10 ms fade.
Comp'lu destede tasima/silme sanal kliplerle yapilamaz -> acik hata ('comp_stack'); kopyalama sanal kliplerle calisir.
"""
from __future__ import annotations

import uuid
from typing import Any, Callable

from app.core import beat_clips as BC
from app.core import beat_mixbus

FADE = BC.XFADE
THROW_RAMP = 0.02            # sn (15-30 ms araliginda)
THROW_LEVELS = {"hafif": -8.0, "orta": -3.0, "guclu": 2.0}
GAIN_RAMP = 0.02


def _ids(ids: Any) -> Callable[[str], str]:
    if isinstance(ids, list):
        pool = list(ids)
        return lambda kind: pool.pop(0) if pool else (BC.new_stack_id() if kind == "s" else BC._new_id())
    return ids or (lambda kind: BC.new_stack_id() if kind == "s" else BC._new_id())


def _groups(clips: list[dict[str, Any]], t0: float, t1: float) -> list[list[dict[str, Any]]]:
    """[t0, t1) ile ortusen klip gruplari: destesiz klip tek basina, destede (aktif uye ortusuyorsa) tum uyeler."""
    out, seen = [], set()
    for c in BC.stack_view(clips, expand=False):
        s, e = BC.clip_bounds(c)
        if e <= t0 or s >= t1:
            continue
        sid = c.get("stack_id")
        if sid:
            if sid in seen:
                continue
            seen.add(sid)
            out.append([x for x in clips if x.get("stack_id") == sid])
        else:
            out.append([next(x for x in clips if x.get("id") == c.get("id"))])
    return out


def comp_conflict(clips: list[dict[str, Any]], t0: float, t1: float) -> str:
    """Araliga dokunan comp'lu destenin kimligi (yoksa '')."""
    for g in _groups(clips, t0, t1):
        sid = g[0].get("stack_id")
        if sid and BC.has_comp(clips, sid):
            return str(sid)
    return ""


def _cut3(m: dict[str, Any], t0: float, t1: float, fade: float):
    """Klibi sol / orta / sag olarak keser (kesim kenarlarinda fade). Olmayan parca None.
    B4: warp'li klipte t0/t1 (duyulan zaman) once duz eksene cevrilir (beat_warp.linear_time): kesim, kelimenin
    KAYNAKTAKI yerinden yapilir."""
    from app.core import beat_warp
    if isinstance(m.get("warp"), dict):
        ms0, me0 = BC.clip_bounds(m)
        t0 = beat_warp.linear_time(m, min(max(t0, ms0), me0))
        t1 = beat_warp.linear_time(m, min(max(t1, ms0), me0))
    ms, me = BC.clip_bounds(m)
    left = mid = right = None
    if t0 - ms >= BC.MIN_LEN:
        left = BC.set_fade(BC.trim_end(m, t0), m.get("fade_in"), fade)
    if me - t1 >= BC.MIN_LEN:
        right = BC.set_fade(BC.trim_start(m, t1), fade, m.get("fade_out"))
    a, b = max(ms, t0), min(me, t1)
    if b - a >= BC.MIN_LEN:
        mid = BC.trim_start(BC.trim_end(m, b), a)
        mid = BC.set_fade(mid, fade if a > ms + 1e-6 else m.get("fade_in"), fade if b < me - 1e-6 else m.get("fade_out"))
    for p in (left, mid, right):
        if p is not None:
            BC._with_fx(p)
    return left, mid, right


def delete_range(clips: list[dict[str, Any]], t0: float, t1: float, close_gap: bool = False, ids: Any = None,
                 fade: float = FADE) -> dict[str, Any]:
    gen = _ids(ids)
    t0, t1 = BC.r6(min(t0, t1)), BC.r6(max(t0, t1))
    if t1 - t0 < BC.MIN_LEN:
        return {"ok": False, "error": "too_short", "clips": [dict(c) for c in clips]}
    sid = comp_conflict(clips, t0, t1)
    if sid:
        return {"ok": False, "error": "comp_stack", "stack_id": sid, "clips": [dict(c) for c in clips]}
    groups = _groups(clips, t0, t1)
    if not groups:
        return {"ok": False, "error": "nothing_here", "clips": [dict(c) for c in clips]}
    out = [dict(c) for c in clips]
    removed = 0
    for g in groups:
        sid = g[0].get("stack_id")
        new_sid = ""
        repl: list[dict[str, Any]] = []
        for m in g:
            left, mid, right = _cut3(m, t0, t1, fade)
            if mid is not None:
                removed += 1
            first = [m.get("id")]
            if left is not None:
                left["id"] = first.pop()
                repl.append(left)
            if right is not None:
                right["id"] = first.pop() if first else gen("c")
                if sid and left is not None:
                    new_sid = new_sid or gen("s")
                    right["stack_id"] = new_sid
                repl.append(right)
        i = min(BC._find(out, m.get("id")) for m in g)
        ids_old = {m.get("id") for m in g}
        rest = [c for c in out if c.get("id") not in ids_old]
        out = rest[:i] + repl + rest[i:]
    out = BC._dissolve_singletons(out)
    shift = 0.0
    if close_gap:
        shift = BC.r6(t1 - t0)
        for c in out:
            if BC._num(c.get("start")) >= t1 - 1e-6:
                c["start"] = BC.r6(BC._num(c.get("start")) - shift)
    return {"ok": True, "clips": out, "removed": removed, "shift": shift, "t0": t0, "t1": t1}


def move_range(clips: list[dict[str, Any]], t0: float, t1: float, dest: float, copy: bool = False, ids: Any = None,
               snap: dict[str, Any] | None = None, fade: float = FADE) -> dict[str, Any]:
    """[t0, t1) -> dest (yeni baslangic). snap={'bpm','division'} verilirse dest izgaraya yapisir."""
    gen = _ids(ids)
    t0, t1 = BC.r6(min(t0, t1)), BC.r6(max(t0, t1))
    if t1 - t0 < BC.MIN_LEN:
        return {"ok": False, "error": "too_short", "clips": [dict(c) for c in clips]}
    d0 = BC._num(dest)
    if snap:
        d0 = BC.snap_time(d0, BC._num(snap.get("bpm")), snap.get("division", 4))
    delta = BC.r6(max(0.0, d0) - t0)
    out = [dict(c) for c in clips]
    if copy:
        made = []
        for v in BC.stack_view(clips):
            s, e = BC.clip_bounds(v)
            if e <= t0 or s >= t1 or v.get("muted"):
                continue
            _, mid, _ = _cut3(v, t0, t1, fade)
            if mid is None:
                continue
            for k in ("stack_id", "stack_active", "comp", "comp_of", "comp_src"):
                mid.pop(k, None)
            mid["id"] = gen("c")
            mid["start"] = BC.r6(max(0.0, mid["start"] + delta))
            made.append(mid)
        if not made:
            return {"ok": False, "error": "nothing_here", "clips": out}
        return {"ok": True, "clips": out + made, "new_ids": [m["id"] for m in made], "delta": delta}
    sid = comp_conflict(clips, t0, t1)
    if sid:
        return {"ok": False, "error": "comp_stack", "stack_id": sid, "clips": out}
    groups = _groups(clips, t0, t1)
    if not groups:
        return {"ok": False, "error": "nothing_here", "clips": out}
    new_ids = []
    for g in groups:
        sid = g[0].get("stack_id")
        sm = sa = ""
        repl: list[dict[str, Any]] = []
        mids: list[dict[str, Any]] = []
        for m in g:
            left, mid, right = _cut3(m, t0, t1, fade)
            first = [m.get("id")]
            if left is not None:
                left["id"] = first.pop()
                repl.append(left)
            if mid is not None:
                mid["id"] = gen("c")
                mid["start"] = BC.r6(max(0.0, mid["start"] + delta))
                if sid and (left is not None or right is not None):
                    sm = sm or gen("s")
                    mid["stack_id"] = sm
                mids.append(mid)
            if right is not None:
                right["id"] = first.pop() if first else gen("c")
                if sid and left is not None:
                    sa = sa or gen("s")
                    right["stack_id"] = sa
                repl.append(right)
        new_ids += [m["id"] for m in mids if m.get("stack_active") or not m.get("stack_id")]
        i = min(BC._find(out, m.get("id")) for m in g)
        ids_old = {m.get("id") for m in g}
        rest = [c for c in out if c.get("id") not in ids_old]
        out = rest[:i] + repl + mids + rest[i:]
    return {"ok": True, "clips": BC._dissolve_singletons(out), "new_ids": new_ids, "delta": delta}


def copy_to(src_clips: list[dict[str, Any]], dst_clips: list[dict[str, Any]], t0: float, t1: float,
            shift: float = 0.0, ids: Any = None, fade: float = FADE) -> dict[str, Any]:
    """Kaynak kanalin [t0, t1) DUYULAN sesini hedef kanala ayni zamana (+shift sn) yeni klip(ler) olarak koyar."""
    r = move_range(src_clips, t0, t1, BC.r6(t0 + shift), copy=True, ids=ids, fade=fade)
    if not r.get("ok"):
        return dict(r, clips=[dict(c) for c in dst_clips])
    made = r["clips"][len(src_clips):]
    return {"ok": True, "clips": [dict(c) for c in dst_clips] + made, "new_ids": r["new_ids"]}


def gain_range(automation: Any, t0: float, t1: float, db: float, ramp: float = GAIN_RAMP) -> dict[str, Any]:
    """Ses otomasyonuna [t0, t1) icin +db (rampali). Aralik icindeki mevcut noktalar da +db kayar; disi aynen kalir."""
    a = beat_mixbus.normalize_automation(automation)
    pts = a["volume"]
    lo, hi = beat_mixbus.AUTO_VOL_RANGE
    t0, t1 = min(t0, t1), max(t0, t1)
    r0, r1 = max(0.0, t0 - ramp), t1 + ramp
    v = lambda t: beat_mixbus.value_at(pts, t, 0.0)  # noqa: E731
    keep = [p for p in pts if p[0] < r0 - 1e-6 or p[0] > r1 + 1e-6]
    inside = [[p[0], max(lo, min(hi, p[1] + db))] for p in pts if t0 + 1e-6 < p[0] < t1 - 1e-6]
    new = [[r0, v(r0)], [t0, max(lo, min(hi, v(t0) + db))], [t1, max(lo, min(hi, v(t1) + db))], [r1, v(r1)]]
    out = dict(automation) if isinstance(automation, dict) else {}
    out["volume"] = beat_mixbus.normalize_points(keep + inside + new, lo, hi)
    out["pan"] = a["pan"]
    return out


# ---------------- efekt atma (send patlamasi) ----------------
def throw_db(level: Any) -> float:
    if isinstance(level, (int, float)) and not isinstance(level, bool):
        return max(-30.0, min(6.0, float(level)))
    from app.core.beat_words import fold
    k = fold(level or "orta")
    return THROW_LEVELS.get(k, THROW_LEVELS["orta"])


def add_throw(throws: Any, t0: float, t1: float, bus: str, db: float, tid: str = "") -> list[dict[str, Any]]:
    out = beat_mixbus.normalize_throws(throws)
    out.append({"id": tid or "th_" + uuid.uuid4().hex[:6], "t0": BC.r6(min(t0, t1)), "t1": BC.r6(max(t0, t1)),
                "bus": str(bus), "db": float(db)})
    return beat_mixbus.normalize_throws(out)


def remove_throws(throws: Any, ids: list[str] | None = None, t0: float | None = None, t1: float | None = None) -> list[dict[str, Any]]:
    out = []
    for th in beat_mixbus.normalize_throws(throws):
        hit = (ids is not None and th["id"] in ids) or (ids is None and t0 is not None and t1 is not None
                                                          and th["t1"] > t0 and th["t0"] < t1)
        if not hit:
            out.append(th)
    return out


def shift_throws(throws: Any, after: float, shift: float) -> list[dict[str, Any]]:
    out = []
    for th in beat_mixbus.normalize_throws(throws):
        if th["t0"] >= after - 1e-6:
            th = dict(th, t0=BC.r6(th["t0"] - shift), t1=BC.r6(th["t1"] - shift))
        out.append(th)
    return out


# ---------------- ortak islem dagitici (API + MCP ayni yolu kullanir) ----------------
class OpError(Exception):
    def __init__(self, code: str, msg: str = "", **extra: Any):
        super().__init__(msg or code)
        self.code = code
        self.extra = extra


OP_ERRORS = {
    "comp_stack": "Bu aralıkta comp'lu bir take destesi var: sanal comp parçaları taşınamaz/silinemez. "
                  "Önce comp'u düzleştir (Düzleştir) ya da temizle.",
    "nothing_here": "Bu aralıkta duyulan ses yok.",
    "too_short": "Aralık çok kısa.",
    "track_not_found": "Kanal bulunamadı.",
    "stack_not_found": "Take destesi bulunamadı.",
    "bad_op": "Bilinmeyen işlem.",
    "same_track": "Hedef kanal kaynakla aynı.",
    "manual_locked": "Bu kelimenin zamanını kullanıcı elle vermiş: yalnız açık istekle (allow_manual_override) değiştirilir.",
    "bad_word": "Söz kelimesi bulunamadı (söz metni ve kelime sırası).",
}


def _tr(proj: dict[str, Any], tid: str) -> dict[str, Any]:
    tr = next((t for t in proj.get("tracks") or [] if t.get("id") == tid), None)
    if tr is None:
        raise OpError("track_not_found")
    return tr


def ensure_bus(proj: dict[str, Any], bus_id: str) -> None:
    """Atma icin bus yoksa varsayilan Reverb/Delay bus'lari kurulur (BPM'e kilitli delay)."""
    buses = proj.get("buses") if isinstance(proj.get("buses"), list) else []
    if any(isinstance(b, dict) and b.get("id") == bus_id for b in buses):
        return
    dflt = beat_mixbus.default_buses(None, float(proj.get("bpm") or 120.0))
    have = {b.get("id") for b in buses if isinstance(b, dict)}
    proj["buses"] = list(buses) + [b for b in dflt if b["id"] not in have]


def apply_op(proj: dict[str, Any], op: str, a: dict[str, Any], seed: int = 0, presets: dict[str, Any] | None = None,
             ids: Any = None) -> dict[str, Any]:
    """proj'u YERINDE degistirir. Dondurur ozet; hata -> OpError. Soz metnine (proj['lyrics']) hic dokunmaz."""
    op = str(op or "")
    tr = _tr(proj, str(a.get("track") or ""))
    t0 = BC._num(a.get("t0"))
    t1 = BC._num(a.get("t1"))
    if op == "delete":
        r = delete_range(tr.get("clips") or [], t0, t1, bool(a.get("close_gap")), ids=ids)
        if not r["ok"]:
            raise OpError(r["error"], **({"stack_id": r["stack_id"]} if r.get("stack_id") else {}))
        tr["clips"] = r["clips"]
        if r["shift"]:
            tr["throws"] = shift_throws(remove_throws(tr.get("throws"), t0=r["t0"], t1=r["t1"]), r["t1"], r["shift"])
            if not tr["throws"]:
                tr.pop("throws", None)
        return {"removed": r["removed"], "shift": r["shift"], "t0": r["t0"], "t1": r["t1"]}
    if op in ("move", "copy"):
        snap = None
        div = a.get("snap")
        if div not in (None, False, 0, "0", ""):
            snap = {"bpm": float(proj.get("bpm") or 120.0), "division": 4 if div is True else int(div)}
        r = move_range(tr.get("clips") or [], t0, t1, BC._num(a.get("dest")), copy=op == "copy", ids=ids, snap=snap)
        if not r["ok"]:
            raise OpError(r["error"], **({"stack_id": r["stack_id"]} if r.get("stack_id") else {}))
        tr["clips"] = r["clips"]
        return {"new_ids": r["new_ids"], "delta": r["delta"], "dest": BC.r6(min(t0, t1) + r["delta"])}
    if op == "copy_to":
        target = str(a.get("target") or "")
        kind = str(a.get("kind") or "")
        shift = 0.0
        created = False
        if kind in ("double", "adlib") and not target:
            from app.core import beat_layers
            pl = beat_layers.prepare_layer(proj.get("tracks") or [], kind, tr["id"], t0, t1, seed, presets, False)
            if not pl.get("ok"):
                raise OpError(str(pl.get("error") or "layer"))
            proj["tracks"] = pl["tracks"]
            target, created = pl["track_id"], pl["created"]
            tr = _tr(proj, tr["id"])
        if kind == "double":
            from app.core import beat_layers
            # double: kusursuz kopya kulaga 'faz' gibi gelir -> chant sapma mantigiyla 5-15 ms gecikme
            shift = beat_layers.chant_deviation(seed, len(tr.get("clips") or []))["delay_ms"] / 1000.0
        dst = _tr(proj, target)
        if dst is tr:
            raise OpError("same_track")
        r = copy_to(tr.get("clips") or [], dst.get("clips") or [], t0, t1, shift, ids=ids)
        if not r["ok"]:
            raise OpError(r["error"])
        dst["clips"] = r["clips"]
        return {"target": dst["id"], "target_name": dst.get("name"), "created": created, "shift_ms": round(shift * 1000, 1),
                "new_ids": r["new_ids"]}
    if op == "gain":
        db = max(-24.0, min(24.0, BC._num(a.get("db"))))
        tr["automation"] = gain_range(tr.get("automation"), t0, t1, db)
        return {"db": db}
    if op == "throw":
        kind = str(a.get("kind") or "reverb")
        bus = str(a.get("bus") or ("delay" if kind == "delay" else "reverb"))
        ensure_bus(proj, bus)
        db = throw_db(a.get("level", a.get("db", "orta")))
        tr["throws"] = add_throw(tr.get("throws"), t0, t1, bus, db, str(a.get("id") or ""))
        return {"bus": bus, "db": db, "throws": tr["throws"]}
    if op == "throw_remove":
        ids_ = a.get("ids")
        tr["throws"] = remove_throws(tr.get("throws"), list(ids_) if ids_ else None,
                                     None if ids_ else t0, None if ids_ else t1)
        if not tr["throws"]:
            tr.pop("throws", None)
        return {"throws": tr.get("throws") or []}
    if op == "throw_level":
        db = throw_db(a.get("level"))
        ths = beat_mixbus.normalize_throws(tr.get("throws"))
        for th in ths:
            if th["id"] in (a.get("ids") or [a.get("id")]):
                th["db"] = db
        tr["throws"] = ths
        return {"db": db}
    if op == "mark":
        return _op_mark(proj, tr, a)
    if op == "mark_clear":
        from app.core import beat_words
        lis = a.get("lis")
        keep = []
        n0 = len(beat_words.normalize_marks(tr.get("words_manual")))
        for m in beat_words.normalize_marks(tr.get("words_manual")):
            if (lis is None or m["li"] in [int(x) for x in lis]) and (not a.get("path") or m["path"] == a.get("path")):
                continue
            keep.append(m)
        if keep:
            tr["words_manual"] = keep
        else:
            tr.pop("words_manual", None)
        return {"cleared": n0 - len(keep)}
    sid = str(a.get("stack_id") or "")
    if op.startswith("comp_"):
        if not sid or not BC.stack_members(tr.get("clips") or [], sid):
            raise OpError("stack_not_found")
    if op == "comp_set":
        tr["clips"] = BC.comp_set(tr.get("clips") or [], sid, t0, t1, str(a.get("clip_id") or ""))
        return {"comp": BC.comp_timeline(tr["clips"], sid)}
    if op == "comp_apply":
        tr["clips"] = BC.comp_set_many(tr.get("clips") or [], sid, list(a.get("parts") or []))
        return {"comp": BC.comp_timeline(tr["clips"], sid)}
    if op == "comp_clear":
        tr["clips"] = BC.comp_clear(tr.get("clips") or [], sid)
        return {}
    if op == "comp_flatten":
        tr["clips"] = BC.comp_flatten(tr.get("clips") or [], sid, ids)
        return {}
    raise OpError("bad_op")


def manual_lis(proj: dict[str, Any], tr: dict[str, Any], path: str) -> set[int]:
    """Bu kaynakta elle zamanli soz kelimeleri (kelime isareti + elle satir capasinin ilk kelimesi)."""
    from app.core import beat_words
    out = {m["li"] for m in beat_words.normalize_marks(tr.get("words_manual")) if m["path"] == path}
    lw = beat_words.lyric_words(proj.get("lyrics") or "")
    first: dict[int, int] = {}
    for x in lw:
        first.setdefault(x["line"], x["li"])
    for n in beat_words.project_anchors(proj):
        if n in first:
            out.add(first[n])
    return out


def _op_mark(proj: dict[str, Any], tr: dict[str, Any], a: dict[str, Any]) -> dict[str, Any]:
    """Kelimenin elle zamani (zaman cizelgesi t0 [, t1]) -> kanal `words_manual` isareti (kaynak zamaninda; klip
    tasinsa da kelimeye yapisik kalir). Zaten elle zamanli kelime yalniz override=True ile degisir."""
    from app.core import beat_words
    lw = beat_words.lyric_words(proj.get("lyrics") or "")
    try:
        li = int(a.get("li"))
    except (TypeError, ValueError):
        raise OpError("bad_word")
    if not 0 <= li < len(lw):
        raise OpError("bad_word")
    t0 = BC._num(a.get("t0"))
    t1 = a.get("t1")
    clip = None
    for c in BC.stack_view(tr.get("clips") or []):
        s, e = BC.clip_bounds(c)
        if s - 1e-6 <= t0 < e and c.get("path") and not c.get("muted"):
            clip = c
    if clip is None:
        raise OpError("nothing_here")
    from app.core import beat_warp
    mp = beat_warp.Mapper(clip)       # B4: warp'li klipte zaman cizelgesi -> kaynak TEK eslemle
    path = str(clip["path"])
    if li in manual_lis(proj, tr, path) and not a.get("override"):
        raise OpError("manual_locked")
    marks = [m for m in beat_words.normalize_marks(tr.get("words_manual")) if not (m["path"] == path and m["li"] == li)]
    mk = {"id": str(a.get("id") or "wm_" + uuid.uuid4().hex[:6]), "path": path, "li": li, "f": lw[li]["f"],
          "s": round(float(mp.inv(t0)), 4)}
    if t1 is not None and BC._num(t1) > t0 + 0.01:
        mk["e"] = round(float(mp.inv(BC._num(t1))), 4)
    marks.append(mk)
    tr["words_manual"] = beat_words.normalize_marks(marks)
    return {"mark": mk, "word": lw[li]["w"]}
