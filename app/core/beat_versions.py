"""Kami Beat B5b: proje surum gecmisi.

Saklama: beat_projects/<pid>.versions/ altinda her surum ayri JSON anlik goruntu (<vid>.json) + index.json
(id, t, name, source, summary, hash, rev, named). Proje JSON'u kucuk; ses dosyalari yolla referanslidir ->
kaydedilmis surumlerin basvurdugu kayitlar hicbir temizlik isleminde silinmez (referenced_paths / is_referenced;
beat_shelf.remove_item ve beat_ideas.remove_idea dosya silmeden once buna bakar).

Kaynaklar: auto (anlamli degisiklikten sonra en fazla 10 dk'da bir; save_project kancasi, bosta kalmadan da),
manual ("Surum kaydet", adli -> hic silinmez), pre_restore (geri yuklemeden once), bounce (bounce oncesi/sonrasi).
Saklama politikasi: son 24 saatin tamami, daha eskiler gunde 1 (o gunun en yenisi), toplam en fazla ~200 (adli elle
kayitlar sayilmadan once en eskiler silinir; adlilar hic silinmez).

Karsilastirma (diff): kanal ekle/sil, klip sayisi ve sure, FX zinciri (eklenen/cikarilan, onemli parametre), seviye/
pan/send, bolumler, master, soz ZAMANLAMASI (metin degil), tune/warp, comp, throws, BPM/ton, bus zincirleri.
Geri don: once mevcut durum 'pre_restore' surumu, sonra surum yeni durum olarak yazilir (rev artar; MCP gunlugune
tek geri al adimi). 'Bu surumden yeni proje' kopya olusturur."""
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
from typing import Any

log = logging.getLogger("kami.beat_versions")

AUTO_INTERVAL = 600.0          # sn: otomatik surumler arasi en az
KEEP_ALL_S = 86400.0           # son 24 saat: hepsi
MAX_VERSIONS = 200
SOURCES = {"auto": "Otomatik", "manual": "Elle", "pre_restore": "Geri yüklemeden önce", "bounce": "Bounce",
           "finish": "Şarkıyı bitir", "beat_edit": "Beat işlemi"}     # B6b
_META_KEYS = ("rev", "updated_at", "mcp_last", "last_mixdown")
_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_G = threading.Lock()
_NOW = time.time                 # testler zamani degistirebilir


def _bs():
    from app.core import beat_studio
    return beat_studio


def _safe(pid: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "", str(pid or ""))


def _lock(pid: str) -> threading.RLock:
    with _LOCKS_G:
        return _LOCKS.setdefault(_safe(pid), threading.RLock())


def versions_dir(pid: str) -> Path:
    return _bs().projects_dir() / f"{_safe(pid)}.versions"


def _index_file(pid: str) -> Path:
    return versions_dir(pid) / "index.json"


def _atomic(fp: Path, text: str) -> None:
    fp.parent.mkdir(parents=True, exist_ok=True)
    tmp = fp.with_name(f"{fp.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, fp)


def read_index(pid: str) -> list[dict[str, Any]]:
    try:
        d = json.loads(_index_file(pid).read_text("utf-8"))
        items = d.get("versions") if isinstance(d, dict) else None
        return [e for e in items or [] if isinstance(e, dict) and e.get("id")]
    except (OSError, ValueError):
        return []


def _write_index(pid: str, items: list[dict[str, Any]]) -> None:
    _atomic(_index_file(pid), json.dumps({"v": 1, "pid": pid, "versions": items}, ensure_ascii=False, indent=1))


def content(proj: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in (proj or {}).items() if k not in _META_KEYS}


def content_hash(proj: dict[str, Any]) -> str:
    raw = json.dumps(content(proj), sort_keys=True, ensure_ascii=True, default=str)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _fmt_dur(sec: float) -> str:
    sec = max(0.0, float(sec or 0.0))
    return f"{int(sec // 60)}:{int(sec % 60):02d}"


def _clip_len(c: dict[str, Any]) -> float:
    try:
        return max(0.0, float(c.get("src_out", 0.0)) - float(c.get("src_in", 0.0)))
    except (TypeError, ValueError):
        return 0.0


def _song_end(proj: dict[str, Any]) -> float:
    end = 0.0
    for t in proj.get("tracks") or []:
        for c in t.get("clips") or []:
            try:
                end = max(end, float(c.get("start", 0.0)) + _clip_len(c))
            except (TypeError, ValueError):
                pass
    return end


def summary(proj: dict[str, Any]) -> str:
    trs = proj.get("tracks") or []
    n_clips = sum(len(t.get("clips") or []) for t in trs)
    return f"{len(trs)} kanal, {n_clips} klip, {_fmt_dur(_song_end(proj))}"


# ---------------------------------------------------------------- saklama politikasi
def retention(items: list[dict[str, Any]], now: float | None = None, max_n: int = MAX_VERSIONS) -> tuple[list, list]:
    """(tutulan, silinen). Adli (named) hic silinmez; son 24 saat hepsi; eskiler gunde 1 (gunun en yenisi);
    toplam max_n'i asarsa adsizlarin en eskileri."""
    now = _NOW() if now is None else now
    items = sorted(items, key=lambda e: float(e.get("t") or 0))
    keep, drop = [], []
    per_day: dict[str, dict[str, Any]] = {}
    for e in items:
        t = float(e.get("t") or 0)
        if e.get("named") or now - t < KEEP_ALL_S:
            keep.append(e)
            continue
        day = time.strftime("%Y-%m-%d", time.localtime(t))
        if day in per_day:
            drop.append(per_day[day])
        per_day[day] = e
    keep.extend(per_day.values())
    keep.sort(key=lambda e: float(e.get("t") or 0))
    while len(keep) > max_n:
        victim = next((e for e in keep if not e.get("named")), None)
        if victim is None:
            break
        keep.remove(victim)
        drop.append(victim)
    return keep, drop


# ---------------------------------------------------------------- kaydet / listele / yukle
def save(pid: str, name: str = "", source: str = "manual", proj: dict[str, Any] | None = None,
         now: float | None = None, dedupe: bool | None = None, note: str = "") -> dict[str, Any]:
    """Surum kaydeder. dedupe (varsayilan: yalniz auto): son surumle ayni icerikse yazmaz."""
    if source not in SOURCES:
        source = "manual"
    if proj is None:
        ld = _bs().load_project(pid)
        if not ld.get("ok"):
            return {"ok": False, "error": ld.get("error") or "not_found"}
        proj = ld["project"]
    now = _NOW() if now is None else float(now)
    dedupe = (source == "auto") if dedupe is None else bool(dedupe)
    h = content_hash(proj)
    with _lock(pid):
        items = read_index(pid)
        if dedupe and items and items[-1].get("hash") == h:
            return {"ok": True, "skipped": "same", "version": items[-1]}
        vid = f"{int(now * 1000):013d}_{uuid.uuid4().hex[:4]}"
        nm = str(name or "").strip()[:60]
        if not nm:
            nm = {"manual": f"Sürüm {sum(1 for e in items if e.get('source') == 'manual') + 1}",
                  "pre_restore": "Geri yüklemeden önce", "bounce": "Bounce", "auto": "Otomatik",
                  "finish": "Şarkıyı bitir öncesi", "beat_edit": "Beat işlemi öncesi"}[source]
        entry = {"id": vid, "t": round(now, 3), "name": nm, "source": source, "source_label": SOURCES[source],
                 "summary": summary(proj) + (f" · {note}" if note else ""), "hash": h,
                 "rev": int(proj.get("rev") or 0), "named": source == "manual", "project_name": proj.get("name", "")}
        _atomic(versions_dir(pid) / f"{vid}.json", json.dumps(proj, ensure_ascii=False))
        items.append(entry)
        keep, drop = retention(items, now)
        for e in drop:
            try:
                (versions_dir(pid) / f"{e['id']}.json").unlink(missing_ok=True)
            except OSError:
                pass
        _write_index(pid, keep)
    return {"ok": True, "version": entry, "dropped": len(drop)}


def maybe_auto(pid: str, proj: dict[str, Any], now: float | None = None) -> dict[str, Any] | None:
    """save_project kancasi: son surumden >= 10 dk gectiyse ve icerik degistiyse otomatik surum."""
    now = _NOW() if now is None else float(now)
    items = read_index(pid)
    if items and now - float(items[-1].get("t") or 0) < AUTO_INTERVAL:
        return None
    if items and items[-1].get("hash") == content_hash(proj):
        return None
    return save(pid, "", "auto", proj, now)


def list_versions(pid: str) -> list[dict[str, Any]]:
    out = []
    for e in reversed(read_index(pid)):
        d = dict(e)
        d["when"] = time.strftime("%d.%m %H:%M", time.localtime(float(e.get("t") or 0)))
        out.append(d)
    return out


def find(pid: str, ref: str) -> dict[str, Any] | None:
    """Surum: kimlik, ad (buyuk/kucuk harf duyarsiz), 'son' / 'onceki' ya da 'dun' (dunden kalan en yeni)."""
    items = read_index(pid)
    if not items:
        return None
    r = str(ref or "").strip()
    low = r.lower()
    hit = next((e for e in items if e["id"] == r), None) or next((e for e in reversed(items)
                                                                 if str(e.get("name", "")).lower() == low), None)
    if hit:
        return hit
    if low in ("son", "last", "latest"):
        return items[-1]
    if low in ("önceki", "onceki", "previous"):
        return items[-2] if len(items) > 1 else items[-1]
    if low in ("dün", "dun", "dünkü", "dunku", "yesterday"):
        today0 = time.mktime(time.strptime(time.strftime("%Y-%m-%d", time.localtime(_NOW())), "%Y-%m-%d"))
        old = [e for e in items if float(e.get("t") or 0) < today0]
        return old[-1] if old else None
    return None


def load_version(pid: str, vid: str) -> dict[str, Any] | None:
    try:
        d = json.loads((versions_dir(pid) / f"{_safe(vid)}.json").read_text("utf-8"))
        return d if isinstance(d, dict) and isinstance(d.get("tracks"), list) else None
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------- karsilastirma
_PARAM_KEYS = ("threshold_db", "ratio", "gain_db", "cutoff_hz", "freq_hz", "mix", "wet_level", "room_size",
               "drive_db", "delay_seconds", "feedback", "attack_ms", "release_ms", "strength_pct", "semitones")
_PARAM_TR = {"threshold_db": "eşik", "ratio": "oran", "gain_db": "kazanç", "cutoff_hz": "frekans", "freq_hz": "frekans",
             "mix": "karışım", "wet_level": "ıslak", "room_size": "oda", "drive_db": "sürüş",
             "delay_seconds": "süre", "feedback": "geri besleme", "attack_ms": "atak", "release_ms": "bırakma",
             "strength_pct": "güç", "semitones": "yarım ton"}


def _fx_label(f: dict[str, Any]) -> str:
    from app.core import beat_fx
    if str(f.get("type")) == "vst3":
        return str(f.get("name") or "VST")
    return str(f.get("name") or (beat_fx.FX_SCHEMA.get(str(f.get("type")), {}).get("label")) or f.get("type") or "?")


def _num(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _fx_diff(a: list[dict[str, Any]], b: list[dict[str, Any]]) -> list[str]:
    la, lb = [_fx_label(f) for f in a or []], [_fx_label(f) for f in b or []]
    out = []
    added = [x for x in lb if x not in la]
    removed = [x for x in la if x not in lb]
    if added:
        out.append("eklenen efekt: " + ", ".join(added))
    if removed:
        out.append("çıkarılan efekt: " + ", ".join(removed))
    for fa in a or []:
        lab = _fx_label(fa)
        fb = next((x for x in b or [] if _fx_label(x) == lab and x.get("type") == fa.get("type")), None)
        if fb is None:
            continue
        ch = []
        for k in _PARAM_KEYS:
            va, vb = _num(fa.get(k)), _num(fb.get(k))
            if va is None or vb is None:
                continue
            if abs(va - vb) > max(0.05, abs(va) * 0.03):
                ch.append(f"{_PARAM_TR.get(k, k)} {va:g} → {vb:g}")
        if isinstance(fa.get("values"), dict) and isinstance(fb.get("values"), dict) and fa["values"] != fb["values"]:
            nk = sum(1 for k in set(fa["values"]) | set(fb["values"]) if fa["values"].get(k) != fb["values"].get(k))
            ch.append(f"{nk} eklenti ayarı")
        if fa.get("curve") != fb.get("curve") and (fa.get("curve") or fb.get("curve")):
            ch.append("EQ eğrisi")
        if bool(fa.get("bypass")) != bool(fb.get("bypass")):
            ch.append("kapalı" if fb.get("bypass") else "açık")
        if ch:
            out.append(f"{lab}: " + ", ".join(ch[:4]))
    return out


def diff(a: dict[str, Any], b: dict[str, Any], a_name: str = "A", b_name: str = "B") -> dict[str, Any]:
    """a -> b degisiklikleri (b yeni kabul edilir). {lines, changes{...}, same}. Soz METNI raporlanmaz."""
    lines: list[str] = []
    ch: dict[str, Any] = {"tracks_added": [], "tracks_removed": [], "tracks": {}, "sections": None, "master": [],
                          "lyric_timing": None, "bpm": None, "key": None, "buses": []}
    ta = {t.get("id"): t for t in a.get("tracks") or []}
    tb = {t.get("id"): t for t in b.get("tracks") or []}
    for tid in tb:
        if tid not in ta:
            ch["tracks_added"].append(tb[tid].get("name") or tid)
    for tid in ta:
        if tid not in tb:
            ch["tracks_removed"].append(ta[tid].get("name") or tid)
    if ch["tracks_added"]:
        lines.append("Kanal eklendi: " + ", ".join(ch["tracks_added"]))
    if ch["tracks_removed"]:
        lines.append("Kanal silindi: " + ", ".join(ch["tracks_removed"]))
    for tid, t1 in tb.items():
        t0 = ta.get(tid)
        if t0 is None:
            continue
        tc: dict[str, Any] = {}
        c0, c1 = t0.get("clips") or [], t1.get("clips") or []
        d0, d1 = sum(_clip_len(c) for c in c0), sum(_clip_len(c) for c in c1)
        if len(c0) != len(c1) or abs(d0 - d1) > 0.05:
            tc["clips"] = [len(c0), len(c1)]
            tc["clip_sec"] = [round(d0, 2), round(d1, 2)]
        moved = sum(1 for x in c1 for y in c0 if x.get("id") == y.get("id")
                    and abs(float(x.get("start") or 0) - float(y.get("start") or 0)) > 0.005)
        if moved:
            tc["moved"] = moved
        fx = _fx_diff(t0.get("fx") or [], t1.get("fx") or [])
        if fx:
            tc["fx"] = fx
        for k, lab, fmt in (("volume_db", "seviye", "{:+.1f} dB"), ("pan", "pan", "{:+.2f}")):
            va, vb = _num(t0.get(k)) or 0.0, _num(t1.get(k)) or 0.0
            if abs(va - vb) > 0.05:
                tc[k] = [va, vb]
        for k in ("mute", "solo"):
            if bool(t0.get(k)) != bool(t1.get(k)):
                tc[k] = [bool(t0.get(k)), bool(t1.get(k))]
        if (t0.get("sends") or {}) != (t1.get("sends") or {}):
            tc["sends"] = [t0.get("sends") or {}, t1.get("sends") or {}]
        s0, s1 = (t0.get("style") or {}).get("name"), (t1.get("style") or {}).get("name")
        if s0 != s1:
            tc["style"] = [s0, s1]
        ids0 = {c.get("id"): c for c in c0}
        tune_n = sum(1 for c in c1 if c.get("id") in ids0 and (c.get("tune") != ids0[c["id"]].get("tune")
                                                               or c.get("warp") != ids0[c["id"]].get("warp")))
        tune_n += sum(1 for c in c1 if c.get("id") not in ids0 and (c.get("tune") or c.get("warp")))
        if tune_n:
            tc["tune_warp"] = tune_n
        comp_n = sum(1 for c in c1 if (c.get("comp") or None) != (ids0.get(c.get("id"), {}).get("comp") or None))
        if comp_n:
            tc["comp"] = comp_n
        th0, th1 = len(t0.get("throws") or []), len(t1.get("throws") or [])
        if th0 != th1 or (t0.get("throws") or []) != (t1.get("throws") or []):
            tc["throws"] = [th0, th1]
        if tc:
            ch["tracks"][tid] = tc
            nm = t1.get("name") or tid
            parts = []
            if "clips" in tc:
                parts.append(f"klip {tc['clips'][0]} → {tc['clips'][1]} ({_fmt_dur(tc['clip_sec'][0])} → {_fmt_dur(tc['clip_sec'][1])})")
            if "moved" in tc:
                parts.append(f"{tc['moved']} klip taşındı")
            if "style" in tc:
                parts.append(f"tarz {tc['style'][0] or '—'} → {tc['style'][1] or '—'}")
            parts += tc.get("fx") or []
            if "volume_db" in tc:
                parts.append(f"seviye {tc['volume_db'][0]:+.1f} → {tc['volume_db'][1]:+.1f} dB")
            if "pan" in tc:
                parts.append(f"pan {tc['pan'][0]:+.2f} → {tc['pan'][1]:+.2f}")
            for k, lab in (("mute", "sessiz"), ("solo", "solo")):
                if k in tc:
                    parts.append(f"{lab} {'açıldı' if tc[k][1] else 'kapandı'}")
            if "sends" in tc:
                parts.append("send: " + ", ".join(f"{k} {v:+.0f}" for k, v in (tc["sends"][1] or {}).items()) or "send kaldırıldı")
            if "tune_warp" in tc:
                parts.append(f"ton/zamanlama düzeltmesi değişti ({tc['tune_warp']} klip)")
            if "comp" in tc:
                parts.append(f"comp değişti ({tc['comp']} deste)")
            if "throws" in tc:
                parts.append(f"efekt atma {tc['throws'][0]} → {tc['throws'][1]}")
            lines.append(f"{nm}: " + "; ".join(parts))
    sa, sb = a.get("sections") or [], b.get("sections") or []
    if sa != sb:
        na = [s.get("name") for s in sa]
        nb = [s.get("name") for s in sb]
        ch["sections"] = {"before": len(sa), "after": len(sb), "names": nb}
        lines.append(f"Bölümler: {len(sa)} → {len(sb)}" + (f" ({', '.join(str(x) for x in nb[:6])})" if na != nb else " (sınırlar değişti)"))
    ma, mb = a.get("master") or {}, b.get("master") or {}
    for k in sorted(set(ma) | set(mb)):
        if ma.get(k) != mb.get(k):
            ch["master"].append([k, ma.get(k), mb.get(k)])
    if ch["master"]:
        lines.append("Master: " + ", ".join(f"{k} {va} → {vb}" for k, va, vb in ch["master"][:5]))
    la, lb = a.get("lyric_times") or {}, b.get("lyric_times") or {}
    aa = [round(float(x.get("t") or 0), 2) for x in la.get("anchors") or [] if isinstance(x, dict)]
    ab = [round(float(x.get("t") or 0), 2) for x in lb.get("anchors") or [] if isinstance(x, dict)]
    if aa != ab or la.get("start") != lb.get("start") or la.get("bars_per_line") != lb.get("bars_per_line"):
        ch["lyric_timing"] = {"anchors": [len(aa), len(ab)], "start": [la.get("start"), lb.get("start")]}
        lines.append(f"Söz zamanlaması değişti (çapa {len(aa)} → {len(ab)}" +
                     (f", başlangıç {la.get('start')} → {lb.get('start')}" if la.get("start") != lb.get("start") else "") + ")")
    if (a.get("lyrics") or "") != (b.get("lyrics") or ""):
        ch["lyrics_changed"] = True
        lines.append("Söz metni farklı (metin gösterilmez).")
    for k, lab in (("bpm", "BPM"), ("key", "Ton")):
        if a.get(k) != b.get(k):
            ch[k] = [a.get(k), b.get(k)]
            lines.append(f"{lab}: {a.get(k)} → {b.get(k)}")
    ba = {x.get("id"): x for x in a.get("buses") or [] if isinstance(x, dict)}
    for x in b.get("buses") or []:
        if not isinstance(x, dict):
            continue
        y = ba.get(x.get("id"))
        if y is None:
            ch["buses"].append(f"{x.get('name')} eklendi")
        else:
            d = _fx_diff(y.get("fx") or [], x.get("fx") or [])
            if d or abs((_num(y.get("volume_db")) or 0) - (_num(x.get("volume_db")) or 0)) > 0.05:
                ch["buses"].append(f"{x.get('name')}: " + ("; ".join(d) if d else "seviye"))
    for bid, y in ba.items():
        if bid not in {x.get("id") for x in b.get("buses") or [] if isinstance(x, dict)}:
            ch["buses"].append(f"{y.get('name')} silindi")
    if ch["buses"]:
        lines.append("Bus: " + " · ".join(ch["buses"][:4]))
    same = not lines
    return {"lines": lines or ["Fark yok."], "changes": ch, "same": same, "from": a_name, "to": b_name}


def compare(pid: str, va: str, vb: str = "current") -> dict[str, Any]:
    """Iki surum (ya da surum <-> 'current'). Donus: diff + adlar."""
    def get(ref):
        if ref in ("", "current", "şimdiki", "simdiki"):
            ld = _bs().load_project(pid)
            return (ld.get("project") if ld.get("ok") else None), "Şimdiki"
        e = find(pid, ref)
        return (load_version(pid, e["id"]) if e else None), (e or {}).get("name", ref)
    a, an = get(va)
    b, bn = get(vb)
    if a is None or b is None:
        return {"ok": False, "error": "version_not_found"}
    out = diff(a, b, an, bn)
    out["ok"] = True
    return out


# ---------------------------------------------------------------- geri don / kopya
def restore(pid: str, vid: str) -> dict[str, Any]:
    """Surumu yeni durum olarak yukler: once mevcut durum 'pre_restore' surumu; rev artar; MCP gunlugune geri al
    adimi (kb_undo tek adimda geri getirir)."""
    from app.core import beat_sync
    e = find(pid, vid)
    ver = load_version(pid, e["id"]) if e else None
    if ver is None:
        return {"ok": False, "error": "version_not_found"}
    ld = _bs().load_project(pid)
    if not ld.get("ok"):
        return ld
    cur = ld["project"]
    pre = save(pid, "", "pre_restore", cur, dedupe=False, note=f"→ {e['name']}")
    pdir = _bs().projects_dir()
    pre_name = beat_sync.write_pre_snapshot(pdir, _safe(pid), cur)
    new = copy.deepcopy(ver)
    new["id"] = cur["id"]
    new["rev"] = beat_sync.rev_of(cur)           # dogrudan yazilsin (birlestirme degil)
    res = _bs().save_project(new)
    if not res.get("ok"):
        return {"ok": False, "error": res.get("error") or "save_failed"}
    try:
        lbl = f"Sürüme dönüldü: {e['name']}"
        d = beat_sync.read_mcp_log(pdir, _safe(pid))
        d.setdefault("entries", []).append({"id": uuid.uuid4().hex[:8], "label": lbl, "pre": pre_name,
                                            "rev_before": beat_sync.rev_of(cur), "rev_after": int(new.get("rev") or 0),
                                            "t": time.time(), "kind": "edit", "undone": False})
        d["last"] = {"label": lbl, "rev": int(new.get("rev") or 0), "t": time.time()}
        d["busy"] = False
        beat_sync.write_mcp_log(pdir, _safe(pid), d)
    except Exception:
        log.debug("MCP gunlugu yazilamadi", exc_info=True)
    return {"ok": True, "project": new, "restored": e, "pre_version": (pre.get("version") or {}).get("id"),
            "rev": new.get("rev")}


def copy_as_new(pid: str, vid: str, name: str = "") -> dict[str, Any]:
    e = find(pid, vid)
    ver = load_version(pid, e["id"]) if e else None
    if ver is None:
        return {"ok": False, "error": "version_not_found"}
    new = copy.deepcopy(ver)
    new["id"] = uuid.uuid4().hex[:10]
    new["name"] = (str(name or "").strip() or f"{ver.get('name') or 'Proje'} ({e['name']})")[:80]
    new.pop("rev", None)
    res = _bs().save_project(new)
    if not res.get("ok"):
        return {"ok": False, "error": res.get("error")}
    return {"ok": True, "pid": new["id"], "name": new["name"], "project": new}


# ---------------------------------------------------------------- dinle (A/B)
def _render(proj: dict[str, Any], start: float, dur: float, sr: int = 48000):
    import numpy as np
    from app.core import beat_master
    info: dict[str, Any] = {}
    mix = _bs().mix_array(proj, sr, info, str(proj.get("id") or ""))
    if mix is None:
        return None, info
    cfg = beat_master.normalize(proj.get("master"))
    mix, _plan = beat_master.process(mix, cfg, proj, sr, info)
    a = max(0, int(start * sr))
    b = len(mix) if dur <= 0 else min(len(mix), a + int(dur * sr))
    return np.ascontiguousarray(mix[a:b]), info


def listen(pid: str, vid: str, start: float = 0.0, dur: float = 30.0) -> dict[str, Any]:
    """Secili surumun ve simdikinin master'li miksi (icerik ozetiyle onbellekli), seviye esitlenmis A/B dosyalari."""
    import numpy as np
    from app.core import beat_analysis as ba
    e = find(pid, vid)
    ver = load_version(pid, e["id"]) if e else None
    if ver is None:
        return {"ok": False, "error": "version_not_found"}
    ld = _bs().load_project(pid)
    if not ld.get("ok"):
        return ld
    cur = ld["project"]
    d = versions_dir(pid) / "_render"
    d.mkdir(parents=True, exist_ok=True)
    out: dict[str, Any] = {"ok": True}
    sig = {}
    for tag, proj in (("version", ver), ("current", cur)):
        key = f"{content_hash(proj)}_{int(start * 1000)}_{int(dur * 1000)}"
        fp = d / f"{key}.wav"
        if fp.is_file():
            data, _ = _bs()._read_audio_np(str(fp))
            out[f"{tag}_cached"] = True
        else:
            data, _info = _render(proj, start, dur)
            if data is None:
                return {"ok": False, "error": "no_playable_tracks", "which": tag}
            _bs()._write_wav_np(str(fp), data, 48000)
        sig[tag] = (fp, data)
    lv = {k: ba.loudness(v[1]).get("integrated") for k, v in sig.items()}
    target = min([x for x in lv.values() if x is not None] or [-14.0])
    for tag, (fp, data) in sig.items():
        g = 0.0 if lv[tag] is None else target - float(lv[tag])
        if abs(g) < 0.05:
            out[tag] = str(fp)
        else:
            fp2 = d / f"{fp.stem}_lm{int(round(g * 10))}.wav"
            if not fp2.is_file():
                _bs()._write_wav_np(str(fp2), (data * np.float32(10 ** (g / 20.0))).astype("float32"), 48000)
            out[tag] = str(fp2)
        out[f"{tag}_lufs"] = None if lv[tag] is None else round(float(lv[tag]), 2)
    out["matched_lufs"] = round(float(target), 2)
    out["version"] = out["version"]
    out["name"] = e["name"]
    files = sorted(d.glob("*.wav"), key=lambda p: p.stat().st_mtime)
    for old in files[:-24]:
        old.unlink(missing_ok=True)
    return out


# ---------------------------------------------------------------- temizlik korumasi
def _paths_in(proj: dict[str, Any]) -> set[str]:
    out = set()
    for t in proj.get("tracks") or []:
        if t.get("path"):
            out.add(str(t["path"]))
        for tk in t.get("takes") or []:
            if isinstance(tk, dict) and tk.get("path"):
                out.add(str(tk["path"]))
        for c in t.get("clips") or []:
            if isinstance(c, dict) and c.get("path"):
                out.add(str(c["path"]))
    r = proj.get("reference")
    if isinstance(r, dict) and r.get("path"):
        out.add(str(r["path"]))
    return out


def _norm(p: str) -> str:
    try:
        return os.path.normcase(os.path.abspath(str(p)))
    except Exception:
        return str(p)


def referenced_paths() -> set[str]:
    """Tum projelerin VE tum kaydedilmis surumlerin kullandigi ses dosyalari (normalize)."""
    pdir = _bs().projects_dir()
    out: set[str] = set()
    for fp in list(pdir.glob("*.kbeat.json")) + list(pdir.glob("*.versions/*.json")):
        if fp.name == "index.json":
            continue
        try:
            d = json.loads(fp.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(d, dict):
            out |= {_norm(p) for p in _paths_in(d)}
    return out


def is_referenced(path: str) -> bool:
    return bool(path) and _norm(path) in referenced_paths()
