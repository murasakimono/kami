"""Kami Beat MCP sunucusu (stdio, bagimliliksiz satir basina JSON-RPC) — Claude ile KONUSARAK miks.

Calistirma: gelistirmede `python -m app.core.beat_mcp_server`, kurulu Kami'de `Kami.exe --beat-mcp`.
Kalip app/core/picture_mcp.py ile ayni (initialize, tools/list, tools/call, ping; hata -> isError icerik).

Ilkeler:
  - Araclar Kami Beat'in CEKIRDEK fonksiyonlarini cagirir (beat_studio / beat_clips / beat_style / beat_layers /
    beat_mixbus / beat_clean / beat_sections / beat_lyrics / beat_reference / beat_shelf / beat_ideas); is mantigi
    kopyalanmaz. Arayuzun yalniz JS'te yaptigi kucuk "uygula" adimlari (onayari kanala yazma, send'ler) burada
    arayuzle ayni alanlarla yapilir.
  - "Acik proje": beat_projects/current.json ({pid, by, t}). Beat penceresi proje acinca yazar; kb_open/kb_new
    MCP adina yazar (pencere o projeye gecer). pid verilmezse acik proje kullanilir.
  - Her degisiklik: once anlik goruntu (<id>.history/mcp/) + gunluk (<id>.mcp.json) -> kb_undo. Kayit rev'li
    (beat_sync): arayuz ayni anda kaydederse reddetmeden birlesir; pencere 1 sn icinde yeniden yukler.
  - Uzun isler (bolum analizi, temizlik, bounce, indirme) is parcaciginda; `wait` sn icinde biterse sonuc
    dogrudan, bitmezse job_id doner (kb_job_status).
  - Guvenlik: dosya silinmez (klip silme = projeden cikarma, ham dosya kalir); yalniz proje/kayit klasorleri ve
    kullanicinin verdigi dosya yollari okunur; sir yok.
"""
from __future__ import annotations

import copy
import json
import os
import sys
import threading
import time
import traceback
import uuid
from pathlib import Path
from typing import Any, Callable

PROTO = "2025-06-18"
AUDIO_EXT = (".wav", ".mp3", ".flac", ".m4a", ".ogg", ".aac", ".aif", ".aiff", ".opus", ".wma")
JOB_WAIT = 45.0
_LOG_LOCK = threading.Lock()


def _bs():
    from app.core import beat_studio
    return beat_studio


def _sync():
    from app.core import beat_sync
    return beat_sync


def _pdir() -> Path:
    return _bs().projects_dir()


def _r(x: Any, n: int = 3) -> Any:
    try:
        return round(float(x), n)
    except (TypeError, ValueError):
        return x


class ToolError(Exception):
    """Kullaniciya/Claude'a okunur Turkce hata."""


# ================================================================ acik proje (current.json)
def current_file() -> Path:
    return _pdir() / "current.json"


def set_current(pid: str, by: str = "mcp") -> None:
    cf = current_file()
    cf.parent.mkdir(parents=True, exist_ok=True)
    tmp = cf.with_name(f"current.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"pid": pid, "by": by, "t": time.time()}), "utf-8")
    os.replace(tmp, cf)


def read_current() -> dict[str, Any]:
    try:
        d = json.loads(current_file().read_text("utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _recent_hint() -> str:
    items = (_bs().list_projects().get("projects") or [])[:5]
    if not items:
        return "Hiç proje yok: kb_new ile oluştur."
    return "Son projeler: " + ", ".join(f"{p['name']} ({p['id']})" for p in items) + " — kb_open ile aç."


def cur_pid(pid: str = "") -> str:
    pid = str(pid or "").strip() or str(read_current().get("pid") or "")
    if not pid:
        raise ToolError("Açık Kami Beat projesi yok. " + _recent_hint())
    if not _bs()._proj_file(pid).is_file():
        raise ToolError(f"Proje bulunamadı: {pid}. " + _recent_hint())
    return pid


def load(pid: str = "") -> dict[str, Any]:
    pid = cur_pid(pid)
    ld = _bs().load_project(pid)
    if not ld.get("ok"):
        raise ToolError(f"Proje açılamadı: {ld.get('error')}")
    return ld["project"]


# ================================================================ degisiklik + gunluk + geri al
def _strip_meta(p: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in p.items() if k not in ("rev", "updated_at", "mcp_last")}


def _log_entry(pid: str, label: str, pre_name: str, rev_before: int, rev_after: int, kind: str = "edit") -> None:
    S = _sync()
    with _LOG_LOCK:
        d = S.read_mcp_log(_pdir(), pid)
        d.setdefault("entries", []).append({"id": uuid.uuid4().hex[:8], "label": label, "pre": pre_name,
                                            "rev_before": rev_before, "rev_after": rev_after, "t": time.time(),
                                            "kind": kind, "undone": False})
        d["busy"] = False
        d["last"] = {"label": label, "rev": rev_after, "t": time.time()}
        S.write_mcp_log(_pdir(), pid, d)


def _busy(pid: str, on: bool, label: str = "") -> None:
    with _LOG_LOCK:
        _sync().set_busy(_pdir(), pid, on, label)


def mutate(pid: str, label: str, fn: Callable[[dict[str, Any]], Any]) -> tuple[dict[str, Any], Any]:
    """Projeyi yukle -> anlik goruntu -> fn(proj) yerinde degistirir -> kaydet -> gunluk. fn hata atarsa
    hicbir sey yazilmaz. Degisiklik yoksa kayit/gunluk yok. Dondurur (proj, fn sonucu)."""
    pid = cur_pid(pid)
    S = _sync()
    _busy(pid, True, label)
    try:
        proj = load(pid)
        pre = copy.deepcopy(proj)
        extra = fn(proj)
        if _strip_meta(proj) == _strip_meta(pre):
            return proj, extra
        pre_name = S.write_pre_snapshot(_pdir(), pid, pre)
        res = _bs().save_project(proj)
        if not res.get("ok"):
            raise ToolError(f"Kaydedilemedi: {res.get('error')}")
        _log_entry(pid, label, pre_name, S.rev_of(pre), int(proj.get("rev") or 0))
        return proj, extra
    finally:
        _busy(pid, False)


def mutate_core(pid: str, label: str, fn: Callable[[str], dict[str, Any]]) -> dict[str, Any]:
    """Kendi kaydeden cekirdek fonksiyonlar icin (add_take_to_track, shelf.add_to_project ...): once anlik goruntu,
    sonra fn(pid), sonra gunluk. fn {"ok": False} donerse ToolError."""
    pid = cur_pid(pid)
    S = _sync()
    _busy(pid, True, label)
    try:
        pre = load(pid)
        pre_name = S.write_pre_snapshot(_pdir(), pid, pre)
        res = fn(pid)
        if not isinstance(res, dict) or not res.get("ok"):
            raise ToolError(_err_text((res or {}).get("error") if isinstance(res, dict) else "bilinmeyen hata"))
        after = load(pid)
        _log_entry(pid, label, pre_name, S.rev_of(pre), S.rev_of(after))
        return res
    finally:
        _busy(pid, False)


_ERR_TR = {
    "track_not_found": "kanal bulunamadı", "clip_not_found": "klip bulunamadı", "not_found": "bulunamadı",
    "file_missing": "dosya diskte yok", "no_beat": "Beat kanalında duyulan klip yok", "too_short": "ses çok kısa",
    "protected_track": "temel kanallar (beat, vocal1) silinemez", "too_many_tracks": "en fazla 24 kanal",
    "no_playable_tracks": "duyulan kanalda klip yok", "preset_not_found": "önayar bulunamadı",
    "nothing_selected": "hiçbir temizlik işlemi seçili değil", "file_not_found": "dosya bulunamadı",
    "no_vocal_or_verse": "vokal klibi ya da Verse bölümü yok", "bad_url": "geçersiz bağlantı",
    "main_not_found": "ana vokal kanalı bulunamadı", "no_main_vocal": "katman klibinin çevresinde ana vokal yok",
}


def _err_text(e: Any) -> str:
    e = str(e or "bilinmeyen hata")
    return _ERR_TR.get(e, e)


# ================================================================ isler (uzun islemler)
_JOBS: dict[str, dict[str, Any]] = {}
_JOBS_LOCK = threading.Lock()


def start_job(kind: str, fn: Callable[[], dict[str, Any]], wait: float = JOB_WAIT,
              progress: Callable[[], dict[str, Any]] | None = None) -> dict[str, Any]:
    jid = f"{kind}_{uuid.uuid4().hex[:6]}"
    job: dict[str, Any] = {"id": jid, "kind": kind, "state": "running", "t0": time.time(), "result": None,
                           "error": "", "progress": progress}
    with _JOBS_LOCK:
        _JOBS[jid] = job
        for k in [k for k, j in _JOBS.items() if j["state"] != "running" and time.time() - j["t0"] > 3600]:
            _JOBS.pop(k, None)
    done = threading.Event()

    def run() -> None:
        try:
            job["result"] = fn()
            job["state"] = "done"
        except ToolError as exc:
            job.update(state="error", error=str(exc))
        except Exception as exc:
            job.update(state="error", error=f"{type(exc).__name__}: {exc}"[:300])
        finally:
            job["t1"] = time.time()
            done.set()
    threading.Thread(target=run, daemon=True, name=f"kb-{kind}").start()
    if done.wait(max(0.0, min(float(wait if wait is not None else JOB_WAIT), 55.0))):
        return job_view(job)
    return {"ok": True, "job_id": jid, "state": "running",
            "summary": f"İş sürüyor ({kind}); birkaç saniye sonra kb_job_status job_id={jid} ile sor."}


def job_view(job: dict[str, Any]) -> dict[str, Any]:
    if job["state"] == "running":
        out: dict[str, Any] = {"ok": True, "job_id": job["id"], "state": "running",
                               "elapsed": round(time.time() - job["t0"], 1)}
        try:
            if job.get("progress"):
                out["progress"] = job["progress"]()
        except Exception:
            pass
        return out
    if job["state"] == "error":
        raise ToolError(job["error"] or "iş başarısız")
    res = dict(job["result"] or {})
    res.setdefault("ok", True)
    res["job_id"] = job["id"]
    res["state"] = "done"
    return res


# ================================================================ arama yardimcilari
def _track(proj: dict[str, Any], track: str = "", default: str = "") -> dict[str, Any]:
    key = str(track or default or "").strip()
    trs = proj.get("tracks") or []
    if not key:
        raise ToolError("Kanal belirt (track). Kanallar: " + ", ".join(f"{t.get('id')} ({t.get('name')})" for t in trs))
    low = key.lower()
    for t in trs:
        if str(t.get("id")) == key:
            return t
    for t in trs:
        if str(t.get("name") or "").lower() == low:
            return t
    if low in ("beat", "altyapı", "altyapi"):
        b = next((t for t in trs if t.get("role") == "beat"), None)
        if b:
            return b
    raise ToolError(f"Kanal bulunamadı: {key}. Kanallar: " +
                    ", ".join(f"{t.get('id')} ({t.get('name')})" for t in trs))


def _clip(proj: dict[str, Any], clip_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    for t in proj.get("tracks") or []:
        for c in t.get("clips") or []:
            if c.get("id") == clip_id:
                return t, c
    raise ToolError(f"Klip bulunamadı: {clip_id}. kb_summary ile klip kimliklerine bak.")


def _clip_at(tr: dict[str, Any], t: float, t1: float | None = None) -> dict[str, Any] | None:
    """[t, t1) araligiyla en cok ortusen duyulan klip (capraz gecisli komsularda dogru parcayi secer)."""
    from app.core import beat_clips
    t1 = t + 1e-3 if t1 is None or t1 <= t else t1
    best, best_ov = None, 0.0
    for c in beat_clips.stack_view(tr.get("clips") or [], expand=False):
        s, e = beat_clips.clip_bounds(c)
        ov = min(e, t1) - max(s, t)
        if ov > best_ov:
            best, best_ov = c, ov
    return next(x for x in tr["clips"] if x.get("id") == best.get("id")) if best else None


def _audio_path(path: str) -> str:
    p = str(path or "").strip().strip('"')
    if not p:
        raise ToolError("Dosya yolu boş.")
    p = os.path.abspath(os.path.expanduser(p))
    if not os.path.isfile(p):
        raise ToolError(f"Dosya bulunamadı: {p}")
    if not p.lower().endswith(AUDIO_EXT):
        raise ToolError("Ses dosyası değil (wav, mp3, flac, m4a, ogg ...).")
    return p


def _plugins() -> list[dict[str, Any]]:
    c = getattr(_plugins, "_c", None)
    if c and time.monotonic() - c[0] < 120:
        return c[1]
    try:
        plugins = _bs().scan_vst3().get("plugins") or []
    except Exception:
        plugins = []
    _plugins._c = (time.monotonic(), plugins)  # type: ignore[attr-defined]
    return plugins


def _seed(pid: str) -> int:
    from app.core import beat_layers
    return beat_layers.fnv1a(str(pid or ""))


def _pitch_ok() -> bool:
    from app.core import beat_fx
    return bool(beat_fx.available().get("pedalboard"))


# ================================================================ arac kaydi
TOOLS: dict[str, dict[str, Any]] = {}


def tool(name: str, desc: str, props: dict[str, Any], required: list[str] | None = None):
    def deco(fn: Callable[..., Any]):
        TOOLS[name] = {"fn": fn, "schema": {"name": name, "description": desc,
                                            "inputSchema": {"type": "object", "properties": props,
                                                            "required": required or [],
                                                            "additionalProperties": False}}}
        return fn
    return deco


S_ = {"type": "string"}
N_ = {"type": "number"}
B_ = {"type": "boolean"}
PID = {"type": "string", "description": "Proje kimliği (boş: Kami Beat'te açık proje)"}
TRACK = {"type": "string", "description": "Kanal kimliği ya da adı (ör. 'vocal1', 'beat', 'Adlib / Back Vokal')"}
CLIP = {"type": "string", "description": "Klip kimliği (c_...); kb_summary'de görünür"}
WAIT = {"type": "number", "description": "En fazla bu kadar sn bekle (varsayılan 45, en çok 55); bitmezse job_id döner"}
FX_T = {"type": "object", "description": "Efekt modülü: {type, ...parametreler}. Tür ve parametreler kb_fx_schema'da "
        "(ör. {\"type\":\"compressor\",\"threshold_db\":-18,\"ratio\":4}). VST3: {\"type\":\"vst3\",\"path\":...,\"params\":{ad: 0..1}}"}
TARGET_PROPS = {"track": TRACK, "clip_id": CLIP,
                "bus": {"type": "string", "description": "Bus kimliği ('reverb' / 'delay')"}, "pid": PID}


# ================================================================ ozet
def _fx_brief(fx: list[dict[str, Any]] | None) -> str:
    parts = []
    for f in fx or []:
        if not isinstance(f, dict):
            continue
        nm = f.get("name") if f.get("type") == "vst3" else f.get("type")
        parts.append(f"{nm}{' (bypass)' if f.get('bypass') else ''}")
    return " > ".join(parts) or "—"


def _clip_view(tr: dict[str, Any], c: dict[str, Any], audible: set[str]) -> dict[str, Any]:
    from app.core import beat_clips
    s, e = beat_clips.clip_bounds(c)
    takes = {t.get("id"): t.get("label") for t in tr.get("takes") or []}
    v: dict[str, Any] = {"id": c.get("id"), "start": _r(s), "end": _r(e), "take": takes.get(c.get("take_id"), c.get("take_id"))}
    if c.get("stack_id"):
        v["stack"] = c["stack_id"]
        v["active"] = c.get("id") in audible
    if float(c.get("gain_db") or 0):
        v["gain_db"] = _r(c.get("gain_db"), 2)
    if c.get("muted"):
        v["muted"] = True
    if float(c.get("fade_in") or 0) or float(c.get("fade_out") or 0):
        v["fade"] = [_r(c.get("fade_in")), _r(c.get("fade_out"))]
    if c.get("pan") is not None:
        v["pan"] = _r(c.get("pan"), 2)
    if beat_clips.has_clip_fx(c):
        v["fx"] = _fx_brief(c.get("fx"))
    if c.get("tail_sec") or c.get("head_sec"):
        v["tail"] = [_r(c.get("head_sec") or 0), _r(c.get("tail_sec") or 0)]
    if isinstance(c.get("clean"), dict):
        cl = c["clean"]
        v["clean"] = "+".join(k for k in ("noise", "breath", "click") if (cl.get(k) or {}).get("on")) or "kapalı"
    if isinstance(c.get("tune"), dict):        # B4
        tn = c["tune"]
        v["tune"] = ("açık" if tn.get("on", True) else "kapalı") + f" güç {_r(tn.get('amount'), 0)} / {_r(tn.get('speed_ms'), 0)} ms"
    if isinstance(c.get("warp"), dict):
        v["timing_fix"] = ("açık" if c["warp"].get("on", True) else "kapalı") + f" {c['warp'].get('grid', '1/16')}"
    return v


def project_summary(proj: dict[str, Any], detail: str = "normal", max_clips: int = 40) -> dict[str, Any]:
    from app.core import beat_clips, beat_lyrics, beat_mixbus
    bs = _bs()
    tracks = proj.get("tracks") or []
    dur = 0.0
    trs = []
    for t in tracks:
        clips = t.get("clips") or []
        aud = {c.get("id") for c in beat_clips.stack_view(clips, expand=False)}
        dur = max(dur, beat_clips.track_end(clips))
        row: dict[str, Any] = {"id": t.get("id"), "name": t.get("name"), "role": t.get("role"),
                               "volume_db": _r(t.get("volume_db"), 1), "pan": _r(t.get("pan"), 2),
                               "mute": bool(t.get("mute")), "solo": bool(t.get("solo")),
                               "clips": len(aud), "takes_total": len(clips)}
        if t.get("layer"):
            row["layer"] = f"{t['layer']} → {t.get('layer_of') or 'vocal1'}"
        if t.get("style"):
            row["style"] = f"{t['style'].get('name')} ({_r(t['style'].get('intensity'), 0)})"
        elif t.get("preset"):
            row["preset"] = t["preset"]
        row["fx"] = _fx_brief(t.get("fx"))
        if t.get("denoise"):
            row["denoise"] = True
        sends = {k: _r(v, 1) for k, v in (t.get("sends") or {}).items() if v is not None and float(v) > -60}
        if sends:
            row["sends"] = sends
        if beat_mixbus.has_automation(t):
            a = beat_mixbus.normalize_automation(t.get("automation"))
            row["automation"] = {k: len(v) for k, v in a.items() if v}
        if beat_mixbus.make_room_active(t):
            row["vocal_space"] = beat_mixbus.normalize_make_room(t.get("make_room"))
        if detail != "short":
            vis = [_clip_view(t, c, aud) for c in clips]
            if len(vis) > max_clips:
                row["clip_list"] = vis[:max_clips]
                row["clip_list_truncated"] = len(vis) - max_clips
            else:
                row["clip_list"] = vis
        trs.append(row)
    lt = proj.get("lyric_times") or {}
    lyr = str(proj.get("lyrics") or "")
    p = beat_lyrics.parse_lyrics(lyr)
    sung = [x for x in p["lines"] if x["kind"] == "line"]
    lyr_out: dict[str, Any] = {"lines": len(sung), "start": beat_lyrics.lyric_start(lt.get("start")),
                               "bars_per_line": lt.get("bars_per_line", 1), "anchors": len(lt.get("anchors") or [])}
    if sung and detail != "short":
        times = beat_lyrics.line_times(lyr, proj.get("sections") or [], float(proj.get("bpm") or 120.0),
                                       float(lt.get("bars_per_line") or 1), lt.get("anchors"), 4, lt.get("start"))
        tm = {x["n"]: x["t"] for x in times}
        lim = 60 if detail == "full" else 16
        lyr_out["line_times"] = [{"n": x["n"], "t": _r(tm.get(x["n"]), 2), "text": x["text"][:80]} for x in sung[:lim]]
        if len(sung) > lim:
            lyr_out["more_lines"] = len(sung) - lim
    ref = proj.get("reference") if isinstance(proj.get("reference"), dict) else {}
    eff = bs.effective_latency(proj)
    out = {"ok": True, "id": proj.get("id"), "name": proj.get("name"), "bpm": _r(proj.get("bpm"), 2),
           "key": proj.get("key"), "duration": _r(dur, 2), "rev": proj.get("rev", 0), "tracks": trs,
           "sections": [{"id": s.get("id"), "name": s.get("name"), "start": _r(s.get("start"), 2),
                         "end": _r(s.get("end"), 2)} for s in proj.get("sections") or []],
           "lyrics": lyr_out,
           "buses": [{"id": b["id"], "name": b["name"], "volume_db": b["volume_db"], "mute": b["mute"],
                      "fx": _fx_brief(b["fx"])} for b in beat_mixbus.normalize_buses(proj.get("buses"))],
           "reference": {"path": ref.get("path", ""), "gain_db": ref.get("gain_db", 0.0)} if ref.get("path") else None,
           "latency": {"project_ms": _r(proj.get("latency_ms") or 0, 1), "effective_ms": eff.get("ms"),
                       "source": eff.get("source")},
           "last_mixdown": proj.get("last_mixdown") or ""}
    if proj.get("beat_meta"):
        bm = proj["beat_meta"]
        out["beat_meta"] = {"title": bm.get("title"), "producer": bm.get("producer"),
                            "license": (bm.get("license") or {}).get("kind")}
    return out


# ================================================================ PROJE
@tool("kb_projects", "Kami Beat projelerini listeler (en son değişen önce) ve hangisinin açık olduğunu söyler.", {})
def kb_projects() -> dict:
    items = _bs().list_projects().get("projects") or []
    cur = read_current()
    return {"ok": True, "current": cur.get("pid", ""), "projects": [
        {"id": p["id"], "name": p["name"], "bpm": p.get("bpm"), "key": p.get("key"),
         "updated": time.strftime("%Y-%m-%d %H:%M", time.localtime(float(p.get("updated_at") or 0)))} for p in items[:50]]}


@tool("kb_open", "Projeyi açık proje yapar; Kami Beat penceresi açıksa o projeye geçer.", {"pid": {"type": "string", "description": "Proje kimliği ya da tam adı"}}, ["pid"])
def kb_open(pid: str) -> dict:
    key = str(pid or "").strip()
    if not _bs()._proj_file(key).is_file():
        m = [p for p in _bs().list_projects().get("projects") or [] if str(p.get("name", "")).lower() == key.lower()]
        if not m:
            raise ToolError(f"Proje bulunamadı: {key}. " + _recent_hint())
        key = m[0]["id"]
    set_current(key, "mcp")
    try:      # B5b: proje acikken gunde 1 bulut yedegi (ayar aciksa; arka planda)
        from app.core import beat_cloud
        threading.Thread(target=lambda: beat_cloud.maybe_auto(key, "daily", _settings()), daemon=True).start()
    except Exception:
        pass
    return {**project_summary(load(key), "short"), "summary": "Proje açıldı."}


@tool("kb_new", "Yeni boş proje oluşturur (Beat, Ana Vokal, Adlib kanallarıyla) ve açık proje yapar.", {
    "name": {"type": "string", "description": "Proje adı"},
    "bpm": {"type": "number", "description": "Tempo (boş: beat eklenince ölçülür)"},
    "key": {"type": "string", "description": "Ton, ör. 'Am'"}}, ["name"])
def kb_new(name: str, bpm: float = 0.0, key: str = "") -> dict:
    p = _bs().create_project(str(name or "Yeni Parça"))["project"]
    if bpm and float(bpm) > 0 or key:
        if bpm and float(bpm) > 0:
            p["bpm"] = float(bpm)
        if key:
            p["key"] = str(key)
            p["key_known"] = True
            p["key_uncertain"] = False
        _bs().save_project(p)
    set_current(p["id"], "mcp")
    return {"ok": True, "pid": p["id"], "summary": f"'{p['name']}' oluşturuldu ve açıldı.",
            "tracks": [t["id"] for t in p["tracks"]]}


@tool("kb_summary", "Açık projenin özeti: bpm, ton, süre, kanallar (rol, ses, pan, mute/solo, fx, send, klip sayısı), "
      "klipler (id, başlangıç/bitiş sn, take, deste, fx/temizlik rozeti), bölümler, söz satır zamanları, bus'lar, "
      "referans, gecikme. Düzenlemeden önce çağır.", {
          "pid": PID, "detail": {"type": "string", "enum": ["short", "normal", "full"],
                                 "description": "short: klip listesi yok; full: tüm söz satırları"},
          "max_clips": {"type": "integer", "description": "Kanal başına en fazla klip (varsayılan 40)"}})
def kb_summary(pid: str = "", detail: str = "normal", max_clips: int = 40) -> dict:
    return project_summary(load(pid), detail, max(1, int(max_clips or 40)))


# ================================================================ MEDYA
def _stack_onto(proj: dict[str, Any], tid: str, new_id: str, onto_id: str) -> str:
    """new_id klibini onto_id ile ayni konuma, ayni desteye (aktif) koyar. Deste kimligi doner."""
    from app.core import beat_clips
    tr = _track(proj, tid)
    clips = list(tr.get("clips") or [])
    onto = next((c for c in clips if c.get("id") == onto_id), None)
    new = next((c for c in clips if c.get("id") == new_id), None)
    if onto is None or new is None:
        raise ToolError("Desteye eklenecek klip aynı kanalda olmalı.")
    sid = onto.get("stack_id") or ""
    if not sid:
        sid = beat_clips.new_stack_id()
        clips = [dict(x, stack_id=sid, stack_active=True) if x.get("id") == onto_id else x for x in clips]
    new = dict(new, start=onto.get("start"))
    clips = [c for c in clips if c.get("id") != new_id]
    tr["clips"] = beat_clips.stack_push(clips, sid, beat_clips.normalize(new))
    return sid


@tool("kb_add_audio", "Ses dosyasını kanala yeni take + klip olarak ekler (ham dosya kopyalanmaz/değişmez). "
      "Beat kanalına eklenince BPM ve ton ölçülür. stack_with verilirse aynı konuma, o klibin destesine yeni take olarak "
      "girer (take karşılaştırma için).", {
          "path": {"type": "string", "description": "Ses dosyasının tam yolu"},
          "track": {"type": "string", "description": "Hedef kanal (varsayılan 'vocal1'; beat için 'beat')"},
          "start": {"type": "number", "description": "Zaman çizelgesinde başlangıç (sn); -1 ya da boş = kanalın sonu (boşsa 0)"},
          "label": {"type": "string", "description": "Take adı"},
          "stack_with": {"type": "string", "description": "Bu klibin destesine (aynı konuma) take olarak ekle"},
          "pid": PID}, ["path"])
def kb_add_audio(path: str, track: str = "vocal1", start: float = -1.0, label: str = "", stack_with: str = "",
                 pid: str = "") -> dict:
    p = _audio_path(path)
    proj = load(pid)
    tr = _track(proj, track, "vocal1")
    tid = tr["id"]
    st = None if start is None or float(start) < 0 else float(start)
    if stack_with:
        _, onto = _clip(proj, stack_with)
        st = float(onto.get("start") or 0.0)
    holder: dict[str, Any] = {}

    def core(pid_: str) -> dict[str, Any]:
        res = _bs().add_take_to_track(pid_, tid, p, label=label, start=st)
        holder.update(res)
        if res.get("ok") and stack_with and res.get("clip"):
            def restack(pr):
                holder["stack_id"] = _stack_onto(pr, tid, res["clip"]["id"], stack_with)
            pr = _bs().load_project(pid_)["project"]
            restack(pr)
            _bs().save_project(pr)
        return res
    mutate_core(proj["id"], f"Ses eklendi: {os.path.basename(p)} → {tr.get('name')}", core)
    after = load(proj["id"])
    c = holder.get("clip") or {}
    out = {"ok": True, "track": tid, "clip_id": c.get("id"), "take_id": (holder.get("take") or {}).get("id"),
           "start": _r(c.get("start")), "end": _r(float(c.get("start") or 0) + float(c.get("src_out") or 0) - float(c.get("src_in") or 0)),
           "summary": f"{os.path.basename(p)} {tr.get('name')} kanalına eklendi."}
    if holder.get("stack_id"):
        out["stack_id"] = holder["stack_id"]
        out["summary"] += f" Deste {holder['stack_id']} (aktif take bu)."
    if tr.get("role") == "beat":
        out["bpm"], out["key"] = after.get("bpm"), after.get("key")
    return out


@tool("kb_add_beat_from_url", "Bağlantıdaki beat'i (YouTube vb.) yalnız ses olarak indirir, lisansını tahmin edip beat "
      "rafına koyar ve isteğe bağlı projenin Beat kanalına ekler. Uzun sürebilir: job_id döner.", {
          "url": {"type": "string", "description": "http(s) bağlantı"},
          "add_to_project": {"type": "boolean", "description": "İndirince açık projenin Beat kanalına ekle (varsayılan true)"},
          "start": {"type": "number", "description": "Beat'in başlangıcı (sn, varsayılan 0)"},
          "wait": WAIT, "pid": PID}, ["url"])
def kb_add_beat_from_url(url: str, add_to_project: bool = True, start: float = 0.0, wait: float = JOB_WAIT,
                         pid: str = "") -> dict:
    from app.core import beat_shelf
    target = cur_pid(pid) if add_to_project else ""

    def run() -> dict[str, Any]:
        r = beat_shelf.add_from_url(str(url or ""), engine=None)
        if not r.get("ok"):
            raise ToolError(f"İndirilemedi: {_err_text(r.get('error'))} {r.get('detail') or ''}".strip())
        it = r["item"]
        out = {"ok": True, "item_id": it.get("id"), "title": it.get("title"), "bpm": it.get("bpm"),
               "key": it.get("key"), "license": (it.get("license") or {}).get("kind"), "file": it.get("file")}
        if target:
            res = mutate_core(target, f"Beat raftan eklendi: {it.get('title')}",
                              lambda p_: beat_shelf.add_to_project(p_, it["id"], float(start or 0.0)))
            out["clip_id"] = (res.get("clip") or {}).get("id")
            out["warnings"] = beat_shelf.release_warnings(load(target))
        out["summary"] = f"'{it.get('title')}' indirildi" + (" ve Beat kanalına eklendi." if target else ", rafta.")
        return out
    return start_job("beat_url", run, wait, lambda: beat_shelf.progress())


@tool("kb_job_status", "Uzun bir işin (indirme, bölüm analizi, temizlik, bounce) durumu / sonucu.", {
    "job_id": {"type": "string"}}, ["job_id"])
def kb_job_status(job_id: str) -> dict:
    job = _JOBS.get(str(job_id or ""))
    if not job:
        raise ToolError("İş bulunamadı (sunucu yeniden başlamış olabilir).")
    return job_view(job)


@tool("kb_shelf_list", "Beat rafındaki beat'leri listeler (başlık, yapımcı, BPM, ton, lisans).", {
    "query": S_, "bpm_min": N_, "bpm_max": N_, "key": S_,
    "license_kind": {"type": "string", "enum": ["", "free_nonprofit", "free_profit", "credit_required", "lease_required", "unknown"]}})
def kb_shelf_list(query: str = "", bpm_min: float = 0.0, bpm_max: float = 0.0, key: str = "", license_kind: str = "") -> dict:
    from app.core import beat_shelf
    r = beat_shelf.list_items(str(query or ""), float(bpm_min or 0), float(bpm_max or 0), str(key or ""), str(license_kind or ""))
    items = r.get("items") or r.get("shelf") or []
    return {"ok": True, "items": [{"id": i.get("id"), "title": i.get("title"), "producer": i.get("producer"),
                                   "bpm": i.get("bpm"), "key": i.get("key"),
                                   "license": (i.get("license") or {}).get("kind"),
                                   "file_ok": bool(i.get("file") and os.path.isfile(str(i.get("file"))))} for i in items[:60]]}


@tool("kb_shelf_to_project", "Raftaki beat'i açık projenin Beat kanalına ekler (lisans bilgisi projeye yazılır).", {
    "item_id": S_, "start": {"type": "number", "description": "sn (varsayılan 0)"}, "pid": PID}, ["item_id"])
def kb_shelf_to_project(item_id: str, start: float = 0.0, pid: str = "") -> dict:
    from app.core import beat_shelf
    res = mutate_core(pid, "Beat raftan eklendi", lambda p_: beat_shelf.add_to_project(p_, str(item_id), float(start or 0.0)))
    pr = load(pid)
    return {"ok": True, "clip_id": (res.get("clip") or {}).get("id"), "bpm": pr.get("bpm"), "key": pr.get("key"),
            "warnings": beat_shelf.release_warnings(pr), "summary": "Beat eklendi."}


@tool("kb_ideas_list", "Fikir rafındaki kısa kayıtları (melodi/söz fikirleri) listeler.", {"query": S_, "tag": S_})
def kb_ideas_list(query: str = "", tag: str = "") -> dict:
    from app.core import beat_ideas
    r = beat_ideas.list_ideas(str(query or ""), str(tag or ""), "")
    return {"ok": True, "ideas": [{"id": i.get("id"), "name": i.get("name"), "tags": i.get("tags"),
                                   "duration": i.get("duration"), "note": i.get("note"),
                                   "link": i.get("link")} for i in (r.get("items") or [])[:60]]}


@tool("kb_idea_to_project", "Fikir kaydını açık projede bir kanala klip olarak ekler.", {
    "idea_id": S_, "track": TRACK, "start": {"type": "number", "description": "sn; -1 = kanal sonu"}, "pid": PID}, ["idea_id"])
def kb_idea_to_project(idea_id: str, track: str = "vocal1", start: float = -1.0, pid: str = "") -> dict:
    from app.core import beat_ideas
    proj = load(pid)
    tid = _track(proj, track, "vocal1")["id"]
    res = mutate_core(proj["id"], "Fikir projeye eklendi",
                      lambda p_: beat_ideas.add_idea_to_project(p_, str(idea_id), tid, float(start if start is not None else -1)))
    return {"ok": True, "track": tid, "clip_id": (res.get("clip") or {}).get("id"), "summary": "Fikir eklendi."}


# ================================================================ DUZENLEME (klipler)
def _members(tr: dict[str, Any], c: dict[str, Any]) -> list[str]:
    from app.core import beat_clips
    return [m["id"] for m in beat_clips.stack_members(tr.get("clips") or [], c["stack_id"])] if c.get("stack_id") else [c["id"]]


@tool("kb_clip_split", "Klibi t anında (zaman çizelgesi sn) ikiye böler. Destedeyse tüm take'ler bölünür, sağ parçalar yeni deste olur.", {
    "clip_id": CLIP, "t": {"type": "number", "description": "Bölme anı (sn)"}, "pid": PID}, ["clip_id", "t"])
def kb_clip_split(clip_id: str, t: float, pid: str = "") -> dict:
    from app.core import beat_clips

    def fn(pr):
        tr, c = _clip(pr, clip_id)
        s, e = beat_clips.clip_bounds(c)
        if not (s + beat_clips.MIN_LEN < float(t) < e - beat_clips.MIN_LEN):
            raise ToolError(f"t klibin içinde olmalı ({_r(s)}–{_r(e)} sn).")
        sid2 = beat_clips.new_stack_id() if c.get("stack_id") else ""
        made = []
        for mid in _members(tr, c):
            nid = "c_" + uuid.uuid4().hex[:8]
            tr["clips"] = beat_clips.split(tr["clips"], mid, float(t), nid)
            if sid2:
                for x in tr["clips"]:
                    if x["id"] == nid:
                        x["stack_id"] = sid2
            made.append(nid)
        return made
    _, made = mutate(pid, f"Klip bölündü ({_r(t, 2)} sn)", fn)
    return {"ok": True, "left_id": clip_id, "right_ids": made, "summary": f"Bölündü; sağ parça {made[0]}."}


@tool("kb_clip_trim", "Klibin kenarlarını kırpar/uzatır (kaynak sınırları içinde). start = yeni sol kenar sn, end = yeni sağ kenar sn.", {
    "clip_id": CLIP, "start": {"type": "number", "description": "Yeni sol kenar (sn)"},
    "end": {"type": "number", "description": "Yeni sağ kenar (sn)"}, "pid": PID}, ["clip_id"])
def kb_clip_trim(clip_id: str, start: float | None = None, end: float | None = None, pid: str = "") -> dict:
    from app.core import beat_clips
    if start is None and end is None:
        raise ToolError("start ya da end ver.")

    def fn(pr):
        tr, c = _clip(pr, clip_id)
        ids = set(_members(tr, c))
        out = []
        for x in tr["clips"]:
            if x["id"] in ids:
                y = x
                if start is not None:
                    y = beat_clips.trim_start(y, float(start))
                if end is not None:
                    y = beat_clips.trim_end(y, float(end))
                x = y
            out.append(x)
        tr["clips"] = out
        _, c2 = _clip(pr, clip_id)
        return beat_clips.clip_bounds(c2)
    _, b = mutate(pid, "Klip kırpıldı", fn)
    return {"ok": True, "clip_id": clip_id, "start": b[0], "end": b[1], "summary": f"Klip {b[0]}–{b[1]} sn."}


@tool("kb_clip_move", "Klibi taşır (deste ise tüm take'ler birlikte). start = yeni başlangıç sn; track verilirse o kanala "
      "taşınır (klibin efektleri/fade/kazancı, take etiketi ve elle kelime zamanları korunur; üst üste binme serbest); "
      "single=true: desteden yalnız bu take ayrılıp taşınır; snap = ızgara bölümü (1 bar, 4 vuruş, 8, 16; 0 kapalı).", {
          "clip_id": CLIP, "start": {"type": "number", "description": "Yeni başlangıç (sn); boş = aynı"},
          "track": {"type": "string", "description": "Hedef kanal (boş = aynı kanal)"},
          "single": {"type": "boolean", "description": "Destede yalnız bu take (varsayılan: tüm deste)"},
          "snap": {"type": "integer", "enum": [0, 1, 2, 4, 8, 16, 32]}, "pid": PID}, ["clip_id"])
def kb_clip_move(clip_id: str, start: float | None = None, track: str = "", snap: int = 0, single: bool = False,
                 pid: str = "") -> dict:
    from app.core import beat_clips

    def fn(pr):
        tr, _c = _clip(pr, clip_id)
        dst = _track(pr, track) if track else tr
        sn = {"bpm": float(pr.get("bpm") or 120.0), "division": int(snap)} if snap else None
        r = beat_clips.move_to_track(pr, clip_id, tr["id"], dst["id"], start, sn, bool(single))     # B6a: tek cekirdek
        if not r.get("ok"):
            raise ToolError("Taşınamadı: " + _err_text(r.get("error")))
        pr["tracks"] = r["project"]["tracks"]
        return r["track"], r["start"], r["moved"]
    _, (tid, ns, moved) = mutate(pid, "Klip taşındı", fn)
    return {"ok": True, "clip_id": clip_id, "track": tid, "start": _r(ns), "moved": moved,
            "summary": f"Klip {tid} kanalında {_r(ns, 2)} sn'ye taşındı" + (f" ({len(moved)} take)." if len(moved) > 1 else ".")}


@tool("kb_clip_delete", "Klibi projeden çıkarır (ham dosya silinmez). Destedeyse yalnız bu take çıkar; whole_stack=true ile tüm deste.", {
    "clip_id": CLIP, "whole_stack": B_, "pid": PID}, ["clip_id"])
def kb_clip_delete(clip_id: str, whole_stack: bool = False, pid: str = "") -> dict:
    from app.core import beat_clips

    def fn(pr):
        tr, c = _clip(pr, clip_id)
        if c.get("stack_id") and whole_stack:
            tr["clips"] = [x for x in tr["clips"] if x.get("stack_id") != c["stack_id"]]
        elif c.get("stack_id"):
            tr["clips"] = beat_clips.stack_remove(tr["clips"], clip_id)
        else:
            tr["clips"] = beat_clips.delete(tr["clips"], clip_id)
        return tr["id"]
    _, tid = mutate(pid, "Klip silindi", fn)
    return {"ok": True, "track": tid, "summary": "Klip projeden çıkarıldı (dosya diskte duruyor)."}


@tool("kb_clip_duplicate", "Klibin kopyasını hemen arkasına koyar (deste ise tüm take'ler, yeni deste).", {"clip_id": CLIP, "pid": PID}, ["clip_id"])
def kb_clip_duplicate(clip_id: str, pid: str = "") -> dict:
    from app.core import beat_clips

    def fn(pr):
        tr, c0 = _clip(pr, clip_id)
        end = beat_clips.clip_bounds(c0)[1]
        sid2 = beat_clips.new_stack_id() if c0.get("stack_id") else ""
        fresh = ""
        for mid in _members(tr, c0):
            nid = "c_" + uuid.uuid4().hex[:8]
            tr["clips"] = beat_clips.duplicate(tr["clips"], mid, nid)
            for x in tr["clips"]:
                if x["id"] == nid:
                    x["start"] = end
                    if sid2:
                        x["stack_id"] = sid2
            if mid == clip_id:
                fresh = nid
        return fresh
    _, nid = mutate(pid, "Klip kopyalandı", fn)
    return {"ok": True, "new_clip_id": nid, "summary": f"Kopya {nid}."}


def _clip_field(pid: str, clip_id: str, label: str, upd: Callable[[dict[str, Any]], dict[str, Any]], stack: bool = False):
    def fn(pr):
        tr, c = _clip(pr, clip_id)
        ids = set(_members(tr, c)) if stack else {clip_id}
        tr["clips"] = [upd(x) if x["id"] in ids else x for x in tr["clips"]]
        return next(x for x in tr["clips"] if x["id"] == clip_id)
    return mutate(pid, label, fn)[1]


@tool("kb_clip_fade", "Klibin giriş/çıkış fade süreleri (sn).", {"clip_id": CLIP, "fade_in": N_, "fade_out": N_, "pid": PID}, ["clip_id"])
def kb_clip_fade(clip_id: str, fade_in: float | None = None, fade_out: float | None = None, pid: str = "") -> dict:
    from app.core import beat_clips
    c = _clip_field(pid, clip_id, "Klip fade", lambda x: beat_clips.set_fade(
        x, x.get("fade_in") if fade_in is None else float(fade_in), x.get("fade_out") if fade_out is None else float(fade_out)))
    return {"ok": True, "clip_id": clip_id, "fade_in": c["fade_in"], "fade_out": c["fade_out"], "summary": "Fade ayarlandı."}


@tool("kb_clip_gain", "Klip kazancı (dB, -24..+24).", {"clip_id": CLIP, "gain_db": N_, "pid": PID}, ["clip_id", "gain_db"])
def kb_clip_gain(clip_id: str, gain_db: float, pid: str = "") -> dict:
    g = max(-24.0, min(24.0, float(gain_db)))
    _clip_field(pid, clip_id, f"Klip kazancı {g:+.1f} dB", lambda x: dict(x, gain_db=g))
    return {"ok": True, "clip_id": clip_id, "gain_db": g, "summary": f"Klip kazancı {g:+.1f} dB."}


@tool("kb_clip_mute", "Klibi sessize alır / açar.", {"clip_id": CLIP, "muted": B_, "pid": PID}, ["clip_id"])
def kb_clip_mute(clip_id: str, muted: bool = True, pid: str = "") -> dict:
    _clip_field(pid, clip_id, "Klip sessiz" if muted else "Klip sesi açık", lambda x: dict(x, muted=bool(muted)))
    return {"ok": True, "clip_id": clip_id, "muted": bool(muted), "summary": "Tamam."}


@tool("kb_stack_list", "Take destelerini listeler (her deste: üyeler, aktif take, konum).", {"track": TRACK, "pid": PID})
def kb_stack_list(track: str = "", pid: str = "") -> dict:
    from app.core import beat_clips
    pr = load(pid)
    trs = [_track(pr, track)] if track else pr.get("tracks") or []
    out = []
    for tr in trs:
        takes = {t.get("id"): t.get("label") for t in tr.get("takes") or []}
        seen = []
        for c in tr.get("clips") or []:
            sid = c.get("stack_id")
            if not sid or sid in seen:
                continue
            seen.append(sid)
            mem = beat_clips.stack_members(tr["clips"], sid)
            act = beat_clips.stack_active_id(tr["clips"], sid)
            s, e = beat_clips.clip_bounds(next(m for m in mem if m["id"] == act))
            out.append({"track": tr["id"], "stack_id": sid, "start": s, "end": e, "active": act,
                        "members": [{"clip_id": m["id"], "take": takes.get(m.get("take_id"), m.get("take_id"))} for m in mem]})
    return {"ok": True, "stacks": out}


@tool("kb_stack_set_active", "Destede duyulacak take'i seçer (clip_id = destenin üyesi).", {"clip_id": CLIP, "pid": PID}, ["clip_id"])
def kb_stack_set_active(clip_id: str, pid: str = "") -> dict:
    from app.core import beat_clips

    def fn(pr):
        tr, c = _clip(pr, clip_id)
        if not c.get("stack_id"):
            raise ToolError("Bu klip bir destede değil.")
        tr["clips"] = beat_clips.stack_set_active(tr["clips"], c["stack_id"], clip_id)
        tk = next((t for t in tr.get("takes") or [] if t.get("id") == c.get("take_id")), None)
        if tk:
            tr["active_take"] = tk["id"]
        return c["stack_id"]
    _, sid = mutate(pid, "Aktif take seçildi", fn)
    return {"ok": True, "stack_id": sid, "active": clip_id, "summary": f"Destede {clip_id} duyulacak."}


@tool("kb_region_split", "Klibin [start, end) aralığını ayrı klip yapar (10 ms çapraz geçiş; efektsiz halde duyulan değişmez). "
      "Bölgeye efekt vermek için önce bunu, sonra kb_fx_* (clip_id) kullan.", {
          "clip_id": CLIP, "start": N_, "end": N_, "pid": PID}, ["clip_id", "start", "end"])
def kb_region_split(clip_id: str, start: float, end: float, pid: str = "") -> dict:
    from app.core import beat_clips

    def fn(pr):
        tr, _ = _clip(pr, clip_id)
        r = beat_clips.region_split(tr["clips"], clip_id, float(start), float(end))
        if not r["mid_id"]:
            raise ToolError("Bölge çok kısa ya da klibin dışında.")
        tr["clips"] = r["clips"]
        return r["mid_id"]
    _, mid = mutate(pid, f"Bölge ayrıldı ({_r(start, 2)}–{_r(end, 2)} sn)", fn)
    return {"ok": True, "region_clip_id": mid, "summary": f"Bölge artık ayrı klip: {mid}."}


# ================================================================ KANALLAR
def _tracks_op(pr: dict[str, Any], op: str, args: dict[str, Any]) -> dict[str, Any]:
    from app.core import beat_layers
    r = beat_layers.tracks_op(pr.get("tracks") or [], op, args, _bs().VOCAL_PRESETS)
    if not r.get("ok"):
        raise ToolError(_err_text(r.get("error")))
    pr["tracks"] = r["tracks"]
    return r


@tool("kb_track_add", "Yeni kanal ekler (vokal kanalına varsayılan Temiz Rap zinciri gelir).", {
    "name": S_, "role": {"type": "string", "enum": ["vocal", "beat", "fx"]},
    "index": {"type": "integer", "description": "Sıra (0 = en üst; boş = en alta)"}, "pid": PID})
def kb_track_add(name: str = "", role: str = "vocal", index: int | None = None, pid: str = "") -> dict:
    _, r = mutate(pid, f"Kanal eklendi: {name or role}", lambda pr: _tracks_op(pr, "add", {"name": name, "role": role, "index": index}))
    return {"ok": True, "track_id": r["track_id"], "summary": f"Kanal {r['track_id']} eklendi."}


@tool("kb_track_remove", "Kanalı projeden çıkarır (klip dosyaları silinmez; 'beat' ve 'vocal1' korunur).", {"track": TRACK, "pid": PID}, ["track"])
def kb_track_remove(track: str, pid: str = "") -> dict:
    def fn(pr):
        tid = _track(pr, track)["id"]
        _tracks_op(pr, "remove", {"id": tid})
        return tid
    _, tid = mutate(pid, "Kanal silindi", fn)
    return {"ok": True, "removed": tid, "summary": f"{tid} kaldırıldı."}


@tool("kb_track_rename", "Kanalı yeniden adlandırır.", {"track": TRACK, "name": S_, "pid": PID}, ["track", "name"])
def kb_track_rename(track: str, name: str, pid: str = "") -> dict:
    def fn(pr):
        tid = _track(pr, track)["id"]
        _tracks_op(pr, "rename", {"id": tid, "name": name})
        return tid
    _, tid = mutate(pid, f"Kanal adı: {name}", fn)
    return {"ok": True, "track_id": tid, "summary": "Ad değişti."}


@tool("kb_track_reorder", "Kanal sırası: order = kanal kimlikleri listesi (eksikler sonda kalır) ya da track + index.", {
    "order": {"type": "array", "items": {"type": "string"}}, "track": TRACK, "index": {"type": "integer"}, "pid": PID})
def kb_track_reorder(order: list[str] | None = None, track: str = "", index: int | None = None, pid: str = "") -> dict:
    def fn(pr):
        if order:
            _tracks_op(pr, "reorder", {"ids": [_track(pr, x)["id"] for x in order]})
        elif track and index is not None:
            _tracks_op(pr, "move", {"id": _track(pr, track)["id"], "index": int(index)})
        else:
            raise ToolError("order ya da track + index ver.")
        return [t["id"] for t in pr["tracks"]]
    _, ids = mutate(pid, "Kanal sırası değişti", fn)
    return {"ok": True, "order": ids, "summary": " > ".join(ids)}


@tool("kb_track_set", "Kanal ayarları: ses (dB, -60..+12), pan (-1 sol .. +1 sağ), mute, solo, send'ler (bus'a dB; -60 = kapalı). "
      "Katman kanalında elle ayar otomatik yerleşimi kapatır.", {
          "track": TRACK, "volume_db": N_, "pan": N_, "mute": B_, "solo": B_,
          "sends": {"type": "object", "description": "{\"reverb\": -12, \"delay\": -18} (dB; -60 = kapalı)",
                    "additionalProperties": {"type": "number"}},
          "color": {"type": "string", "description": "#RRGGBB"}, "pid": PID}, ["track"])
def kb_track_set(track: str, volume_db: float | None = None, pan: float | None = None, mute: bool | None = None,
                 solo: bool | None = None, sends: dict[str, float] | None = None, color: str = "", pid: str = "") -> dict:
    from app.core import beat_mixbus

    def fn(pr):
        tr = _track(pr, track)
        ch = []
        if volume_db is not None:
            tr["volume_db"] = round(max(-60.0, min(12.0, float(volume_db))), 2)
            ch.append(f"ses {tr['volume_db']:+.1f} dB")
        if pan is not None:
            tr["pan"] = round(max(-1.0, min(1.0, float(pan))), 3)
            ch.append(f"pan {tr['pan']:+.2f}")
        if (volume_db is not None or pan is not None) and tr.get("layer"):
            tr["auto_place"] = False
        if mute is not None:
            tr["mute"] = bool(mute)
            ch.append("mute" if mute else "mute kapalı")
        if solo is not None:
            tr["solo"] = bool(solo)
            ch.append("solo" if solo else "solo kapalı")
        if sends:
            buses = {b["id"] for b in beat_mixbus.normalize_buses(pr.get("buses"))}
            bad = [k for k in sends if k not in buses]
            if bad:
                raise ToolError(f"Bus yok: {', '.join(bad)}. Bus'lar: {', '.join(sorted(buses))}")
            s = dict(tr.get("sends") or {})
            for k, v in sends.items():
                s[k] = round(max(-60.0, min(12.0, float(v))), 1)
            tr["sends"] = s
            ch.append("send " + ", ".join(f"{k} {v:+.0f} dB" for k, v in sends.items()))
        if color:
            _tracks_op(pr, "recolor", {"id": tr["id"], "color": color})
        return tr["id"], ch
    bits = [f"ses {float(volume_db):+.1f} dB" if volume_db is not None else "", f"pan {float(pan):+.2f}" if pan is not None else "",
            ("mute" if mute else "mute kapalı") if mute is not None else "", ("solo" if solo else "solo kapalı") if solo is not None else "",
            "send" if sends else ""]
    _, (tid, ch) = mutate(pid, f"{track}: " + ", ".join(b for b in bits if b), fn)
    return {"ok": True, "track_id": tid, "summary": f"{tid}: " + (", ".join(ch) or "değişiklik yok")}


@tool("kb_layer_place", "Double / adlib / chant katmanı: ana vokale bağlı hedef kanalı seçer ya da oluşturur (ana vokalin "
      "altına, katman önayarıyla), pan/sesi kurala göre dağıtır (double tek: +0.3 −6 dB; çift: L/R ±0.6; adlib dönüşümlü "
      "±0.5; chant −0.7..+0.7). audio_path verilirse dosya o kanala start'tan eklenir. Double/chant için sonra "
      "kb_layer_align_suggest ile hizala.", {
          "kind": {"type": "string", "enum": ["double", "adlib", "chant"]},
          "main_track": {"type": "string", "description": "Ana vokal kanalı (varsayılan vocal1)"},
          "start": {"type": "number", "description": "Katman aralığı başı (sn)"},
          "end": {"type": "number", "description": "Katman aralığı sonu (sn); boşsa dosya süresi"},
          "audio_path": {"type": "string", "description": "Eklenecek katman kaydı (isteğe bağlı)"},
          "label": S_, "pid": PID}, ["kind"])
def kb_layer_place(kind: str, main_track: str = "vocal1", start: float = 0.0, end: float | None = None,
                   audio_path: str = "", label: str = "", pid: str = "") -> dict:
    from app.core import beat_clips, beat_layers
    p = _audio_path(audio_path) if audio_path else ""
    pr0 = load(pid)
    main = _track(pr0, main_track, "vocal1")
    t0 = max(0.0, float(start or 0.0))
    t1 = float(end) if end is not None else t0 + (_bs().audio_duration(p) if p else 1.0)

    def prep(pr):
        r = beat_layers.prepare_layer(pr.get("tracks") or [], kind, main["id"], t0, t1, _seed(pr["id"]),
                                      _bs().VOCAL_PRESETS, _pitch_ok())
        if not r.get("ok"):
            raise ToolError(_err_text(r.get("error")))
        pr["tracks"] = r["tracks"]
        return r
    _, r = mutate(pr0["id"], f"{kind} kanalı hazır", prep)
    tid = r["track_id"]
    clip_id = ""
    if p:
        res = mutate_core(pr0["id"], f"{kind} kaydı eklendi", lambda p_: _bs().add_take_to_track(p_, tid, p, label=label or kind.capitalize(), start=t0))
        clip_id = (res.get("clip") or {}).get("id") or ""

    def lay(pr):
        out = beat_layers.layout_layers(pr.get("tracks") or [], main["id"], _seed(pr["id"]), _pitch_ok())
        pr["tracks"] = out
        tr = _track(pr, tid)
        delay = float((tr.get("chant_dev") or {}).get("delay_ms") or 0.0) if kind == "chant" else 0.0
        if delay and clip_id:
            tr["clips"] = [beat_clips.normalize(dict(c, start=max(0.0, float(c["start"]) + delay / 1000.0)))
                           if c["id"] == clip_id else c for c in tr["clips"]]
        return {"pan": tr.get("pan"), "volume_db": tr.get("volume_db"), "delay_ms": delay, "name": tr.get("name")}
    _, info = mutate(pr0["id"], f"{kind} yerleştirildi", lay)
    return {"ok": True, "track_id": tid, "created": bool(r.get("created")), "clip_id": clip_id, **info,
            "summary": f"{kind} → {info['name']} (pan {info['pan']:+.2f}, {info['volume_db']:+.1f} dB)"
                       + (f", klip {clip_id}" if clip_id else "") + "."}


@tool("kb_layer_align_suggest", "Katman klibini (double/chant) ana vokale hizalama önerisi: sabit ofset ya da parçalı; "
      "projeye yazmaz. Sonra kb_layer_align_apply.", {
          "track": TRACK, "clip_id": CLIP, "main_track": S_,
          "bias_ms": {"type": "number", "description": "Bilerek gecikme (chant için ms)"}, "pid": PID}, ["track", "clip_id"])
def kb_layer_align_suggest(track: str, clip_id: str, main_track: str = "", bias_ms: float = 0.0, pid: str = "") -> dict:
    from app.core import beat_layers
    pr = load(pid)
    tr = _track(pr, track)
    r = beat_layers.propose_alignment(pr, tr["id"], clip_id, main_track and _track(pr, main_track)["id"] or "", float(bias_ms or 0))
    if not r.get("ok"):
        raise ToolError("Hizalanamadı: " + _err_text(r.get("error")))
    segs = r.get("segments") or []
    return {"ok": True, "offset_ms": r.get("offset_ms"), "split": bool(r.get("split")), "segments": len(segs),
            "confidence": r.get("confidence", r.get("score")),
            "summary": (f"Katman ana vokale göre {abs(float(r.get('offset_ms') or 0)):.0f} ms "
                        f"{'geç' if float(r.get('offset_ms') or 0) > 0 else 'erken'}"
                        + (f"; {len(segs)} parçalı hizalama önerildi" if r.get("split") else "") + ". Uygulamak için kb_layer_align_apply.")}


@tool("kb_layer_align_apply", "Katman hizalama önerisini uygular (klip kaydırılır ya da parçalanıp ayrı ayrı kaydırılır).", {
    "track": TRACK, "clip_id": CLIP, "main_track": S_, "bias_ms": N_, "pid": PID}, ["track", "clip_id"])
def kb_layer_align_apply(track: str, clip_id: str, main_track: str = "", bias_ms: float = 0.0, pid: str = "") -> dict:
    from app.core import beat_layers

    def fn(pr):
        tr = _track(pr, track)
        r = beat_layers.propose_alignment(pr, tr["id"], clip_id, main_track and _track(pr, main_track)["id"] or "", float(bias_ms or 0))
        if not r.get("ok"):
            raise ToolError("Hizalanamadı: " + _err_text(r.get("error")))
        before = {c["id"] for c in tr.get("clips") or []}
        tr["clips"] = r["clips"]
        return r, [c["id"] for c in tr["clips"] if c["id"] not in before]
    _, (r, new) = mutate(pid, "Katman ana vokale hizalandı", fn)
    return {"ok": True, "offset_ms": r.get("offset_ms"), "split": bool(r.get("split")), "new_clip_ids": new,
            "summary": "Hizalandı."}


# ================================================================ EFEKT
def _fx_owner(pr: dict[str, Any], track: str = "", clip_id: str = "", bus: str = "") -> tuple[dict[str, Any], str, str]:
    """(fx listesini tasiyan sozluk, seviye, ad). Tam olarak biri verilmeli."""
    from app.core import beat_mixbus
    given = [x for x in (track, clip_id, bus) if x]
    if len(given) != 1:
        raise ToolError("Hedef olarak tam olarak birini ver: track, clip_id ya da bus.")
    if clip_id:
        tr, c = _clip(pr, clip_id)
        c.setdefault("fx", [])
        return c, "clip", f"klip {clip_id} ({tr.get('name')})"
    if bus:
        pr["buses"] = beat_mixbus.normalize_buses(pr.get("buses"))
        b = next((x for x in pr["buses"] if x["id"] == bus or x["name"].lower() == str(bus).lower()), None)
        if b is None:
            raise ToolError(f"Bus yok: {bus}. Bus'lar: {', '.join(x['id'] for x in pr['buses'])}")
        return b, "bus", f"bus {b['name']}"
    tr = _track(pr, track)
    tr.setdefault("fx", [])
    return tr, "track", f"kanal {tr.get('name')}"


def _fx_view(fx: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for i, f in enumerate(fx or []):
        if not isinstance(f, dict):
            continue
        d = {k: v for k, v in f.items() if k not in ("state_b64",)}
        if f.get("state_b64"):
            d["state"] = "eklenti penceresinden kayıtlı"
        out.append({"index": i, **d})
    return out


def _make_fx(spec: dict[str, Any] | None, fx_type: str = "", params: dict[str, Any] | None = None) -> dict[str, Any]:
    from app.core import beat_fx
    spec = dict(spec or {})
    t = str(spec.get("type") or fx_type or "").lower()
    if not t:
        raise ToolError("Efekt türü ver (kb_fx_schema).")
    if t == "vst3":
        path = str(spec.get("path") or (params or {}).get("path") or "")
        if not path:
            raise ToolError("VST3 için path gerekli (kb_vst_list).")
        out = {"type": "vst3", "path": path, "name": spec.get("name") or os.path.splitext(os.path.basename(path))[0],
               "params": {str(k): v for k, v in (spec.get("params") or {}).items()}}
        return beat_fx.clamp_fx(out)
    base = beat_fx.default_fx(t)
    if base is None:
        raise ToolError(f"Bilinmeyen efekt türü: {t}. Türler: {', '.join(beat_fx.FX_SCHEMA)}")
    for k, v in {**{k: v for k, v in spec.items() if k != "type"}, **(params or {})}.items():
        base[k] = v
    return beat_fx.clamp_fx(base)


def _mark_custom(owner: dict[str, Any], level: str) -> None:
    """Elle fx degisikligi: arayuz onayar kartini 'Ozel' gostersin diye (style kalir, imza eskir)."""
    if level == "track" and isinstance(owner.get("style"), dict):
        owner["style"].pop("fx_mcp", None)


@tool("kb_fx_schema", "Yerleşik efekt türleri ve parametreleri (anahtar, birim, aralık, varsayılan) + bu makinede pedalboard/VST durumu.", {})
def kb_fx_schema() -> dict:
    from app.core import beat_fx
    sc = beat_fx.schema_public()
    return {"ok": True, "available": beat_fx.available(), "types": {
        k: {"label": v["label"], "group": v["group"],
            "params": [f"{p['key']} ({p['unit'] or '-'}, {p['min']}..{p['max']}, vars. {p['default']})" for p in v["params"]]}
        for k, v in sc.items()}}


@tool("kb_fx_get", "Kanal / klip / bus efekt zincirini sırasıyla gösterir (index, tür, parametreler, bypass).", dict(TARGET_PROPS))
def kb_fx_get(track: str = "", clip_id: str = "", bus: str = "", pid: str = "") -> dict:
    pr = load(pid)
    owner, level, nm = _fx_owner(pr, track, clip_id, bus)
    out = {"ok": True, "level": level, "target": nm, "chain": _fx_view(owner.get("fx") or [])}
    if level == "track":
        out["style"] = owner.get("style")
        out["denoise"] = bool(owner.get("denoise"))
    return out


@tool("kb_fx_set_chain", "Zinciri baştan kurar (liste sırası = işlem sırası).", {
    **TARGET_PROPS, "chain": {"type": "array", "items": FX_T}}, ["chain"])
def kb_fx_set_chain(chain: list[dict[str, Any]], track: str = "", clip_id: str = "", bus: str = "", pid: str = "") -> dict:
    fx = [_make_fx(f) for f in chain or []]

    def fn(pr):
        owner, level, nm = _fx_owner(pr, track, clip_id, bus)
        owner["fx"] = fx
        _mark_custom(owner, level)
        return nm
    _, nm = mutate(pid, f"Efekt zinciri kuruldu ({len(fx)} modül)", fn)
    return {"ok": True, "target": nm, "chain": _fx_view(fx), "summary": f"{nm}: {_fx_brief(fx)}"}


@tool("kb_fx_add", "Zincire efekt ekler (index boş = sona).", {
    **TARGET_PROPS, "fx": FX_T, "type": {"type": "string", "description": "fx yerine kısaca tür"},
    "params": {"type": "object", "description": "Parametreler (tür ile birlikte)"}, "index": {"type": "integer"}})
def kb_fx_add(fx: dict[str, Any] | None = None, type: str = "", params: dict[str, Any] | None = None, index: int | None = None,
              track: str = "", clip_id: str = "", bus: str = "", pid: str = "") -> dict:
    f = _make_fx(fx, type, params)

    def fn(pr):
        owner, level, nm = _fx_owner(pr, track, clip_id, bus)
        lst = list(owner.get("fx") or [])
        i = len(lst) if index is None or int(index) < 0 or int(index) > len(lst) else int(index)
        lst.insert(i, f)
        owner["fx"] = lst
        _mark_custom(owner, level)
        return nm, i, lst
    _, (nm, i, lst) = mutate(pid, f"Efekt eklendi: {f.get('name') or f['type']}", fn)
    return {"ok": True, "target": nm, "index": i, "summary": f"{nm}: {_fx_brief(lst)}"}


def _fx_edit(pid: str, label: str, track: str, clip_id: str, bus: str, op: Callable[[list[dict[str, Any]]], Any]):
    def fn(pr):
        owner, level, nm = _fx_owner(pr, track, clip_id, bus)
        lst = [dict(x) for x in owner.get("fx") or []]
        extra = op(lst)
        owner["fx"] = lst
        _mark_custom(owner, level)
        return nm, lst, extra
    return mutate(pid, label, fn)[1]


def _idx(lst: list[Any], index: int) -> int:
    i = int(index)
    if not 0 <= i < len(lst):
        raise ToolError(f"index 0..{len(lst) - 1} olmalı (zincirde {len(lst)} modül).")
    return i


@tool("kb_fx_remove", "Zincirden index'teki efekti çıkarır.", {**TARGET_PROPS, "index": {"type": "integer"}}, ["index"])
def kb_fx_remove(index: int, track: str = "", clip_id: str = "", bus: str = "", pid: str = "") -> dict:
    nm, lst, rm = _fx_edit(pid, "Efekt çıkarıldı", track, clip_id, bus, lambda L: L.pop(_idx(L, index)))
    return {"ok": True, "target": nm, "removed": rm.get("name") or rm.get("type"), "summary": f"{nm}: {_fx_brief(lst)}"}


@tool("kb_fx_move", "Efektin sırasını değiştirir (index → to).", {**TARGET_PROPS, "index": {"type": "integer"}, "to": {"type": "integer"}}, ["index", "to"])
def kb_fx_move(index: int, to: int, track: str = "", clip_id: str = "", bus: str = "", pid: str = "") -> dict:
    def op(L):
        f = L.pop(_idx(L, index))
        L.insert(max(0, min(len(L), int(to))), f)
    nm, lst, _ = _fx_edit(pid, "Efekt sırası değişti", track, clip_id, bus, op)
    return {"ok": True, "target": nm, "summary": f"{nm}: {_fx_brief(lst)}"}


@tool("kb_fx_bypass", "Efekti atla / geri aç (bypass).", {**TARGET_PROPS, "index": {"type": "integer"}, "bypass": B_}, ["index"])
def kb_fx_bypass(index: int, bypass: bool = True, track: str = "", clip_id: str = "", bus: str = "", pid: str = "") -> dict:
    def op(L):
        i = _idx(L, index)
        if bypass:
            L[i]["bypass"] = True
        else:
            L[i].pop("bypass", None)
    nm, lst, _ = _fx_edit(pid, "Efekt bypass" if bypass else "Efekt açıldı", track, clip_id, bus, op)
    return {"ok": True, "target": nm, "summary": f"{nm}: {_fx_brief(lst)}"}


@tool("kb_fx_set_param", "Efekt parametresi. Efekt index ya da tür adıyla (ilk eşleşen), parametre anahtarı ya da etiketiyle "
      "(ör. 'threshold_db' / 'Eşik'). VST3'te param = mantıksal ad ya da Türkçe takma ad ('eşik', 'oran', 'atak', "
      "'karışım', 'genişlik', 'tavan'...) veya eklentinin gerçek parametre adı (ör. Kotelnikov 'threshold_db', Wider "
      "'amount_wider'); değer FİZİKSEL birimde (dB, ms, %, Hz, On/Off, seçenek adı). Gerçek adı olmayan bilinmeyen "
      "ad için eski davranış: ham 0..1.", {
          **TARGET_PROPS, "index": {"type": "integer"}, "fx_type": {"type": "string", "description": "index yerine tür"},
          "param": S_, "value": {"type": "string",
                                 "description": "Fiziksel değer: sayı (-20, 4, 150) ya da metin ('On'/'Off', seçenek adı 'Tube', ton 'Am'); sayı da gönderilebilir"}}, ["param", "value"])
def kb_fx_set_param(param: str, value: Any, index: int | None = None, fx_type: str = "", track: str = "",
                    clip_id: str = "", bus: str = "", pid: str = "") -> dict:
    from app.core import beat_fx, beat_vstmap

    def op(L):
        if index is not None:
            i = _idx(L, index)
        else:
            i = next((k for k, f in enumerate(L) if str(f.get("type")).lower() == str(fx_type).lower()
                      or str(f.get("name") or "").lower() == str(fx_type).lower()), -1)
            if i < 0:
                raise ToolError(f"Zincirde '{fx_type}' yok.")
        f = L[i]
        if str(f.get("type")) == "vst3":
            r = beat_vstmap.assign_logical(f, str(param), value)
            if r.get("ok"):
                return i, r["real"], r["value"]
            if r.get("error") == "converter":
                raise ToolError(r["message"])
            # bilinmeyen ad: 2a davranisi (ham 0..1, eklentinin kendi parametre adi)
            try:
                raw = float(value)
            except (TypeError, ValueError):
                raise ToolError(f"{f.get('name') or 'VST'}: parametre yok: {param}. Mantıksal adlar: "
                                + ", ".join(x["logical"] for x in beat_vstmap.logical_params(r.get("key", ""))[:14]))
            f.setdefault("params", {})[str(param)] = max(0.0, min(1.0, raw))
            return i, str(param), f["params"][str(param)]
        sc = beat_fx.FX_SCHEMA.get(str(f.get("type")).lower()) or {"params": []}
        p = next((x for x in sc["params"] if x["key"] == param or x["label"].lower() == str(param).lower()), None)
        if p is None:
            raise ToolError(f"{f.get('type')} için parametre yok: {param}. Olanlar: {', '.join(x['key'] for x in sc['params'])}")
        f[p["key"]] = value
        L[i] = beat_fx.clamp_fx(f)
        return i, p["key"], L[i][p["key"]]
    nm, lst, (i, key, v) = _fx_edit(pid, f"{param} = {value}", track, clip_id, bus, op)

    def _differs(a, b):
        try:
            return float(a) != float(b)
        except (TypeError, ValueError):
            return str(a) != str(b)
    return {"ok": True, "target": nm, "index": i, "param": key, "value": v,
            "summary": f"{nm} #{i} {key} = {v}" + (" (aralığa sıkıştırıldı)" if _differs(v, value) else "")}


@tool("kb_styles", "Tarz önayarları (Temiz Trap, Karanlık Drill, Hyperpop, Boom Bap, Lo-fi, Phonk, Disstrack, Hard, Soft, "
      "Storytelling, Sinematik, Telefon/Radyo + kullanıcınınkiler): açıklama, neden, kurulu eklenti oranı; adlib hızlı "
      "efektleri ve atma türleri.", {})
def kb_styles() -> dict:
    from app.core import beat_style
    r = beat_style.list_presets(_plugins())
    cat = beat_style.catalog()
    return {"ok": True, "presets": [{"id": p["id"], "name": p["name"], "genre": p["genre"], "kind": p["kind"],
                                     "desc": p["desc"], "why": p.get("why", ""), "user": p.get("user", False),
                                     "plugins": f"{p['vst_installed']}/{p['vst_total']}"} for p in r["presets"]],
            "layer_variants": "Bir önayarın katman eşleniği: '<id>:double', '<id>:adlib', '<id>:chant'",
            "adlib_fx": cat["adlib"], "throws": cat["throws"], "sync_notes": cat["sync"]}


def _apply_sends(tr: dict[str, Any], r: dict[str, Any]) -> None:
    """beat.js applySends ile ayni."""
    if not r.get("use_sends"):
        return
    s = dict(tr.get("sends") or {})
    s.update(r.get("sends") or {})
    for b in ("reverb", "delay"):
        if b not in (r.get("sends") or {}) and b in (tr.get("style_sends") or []):
            s.pop(b, None)
    tr["sends"] = s
    tr["style_sends"] = list((r.get("sends") or {}).keys())


def _apply_style_to_track(tr: dict[str, Any], r: dict[str, Any], preset_id: str, intensity: float) -> None:
    """beat.js applyStyle (kanal seviyesi) ile ayni alanlar. fx_mcp: arayuz imzayi kendi JSON'uyla yeniden hesaplar."""
    tr["fx"] = copy.deepcopy(r["fx"])
    tr["style"] = {"id": preset_id, "name": r["name"], "intensity": float(intensity), "use_vst": bool(r.get("use_vst")),
                   "fx_sig": "", "fx_mcp": copy.deepcopy(r["fx"])}
    tr["preset"] = ""
    tr.pop("preset_base", None)
    tr["denoise"] = bool(r.get("denoise"))
    _apply_sends(tr, r)


@tool("kb_style_apply", "Tarz önayarını kanala (ya da yalnız bir klibe) uygular: zincir tek adımda kurulur. Kurulu VST3 "
      "varsa o, yoksa yerleşik eşdeğer. use_sends: reverb/delay kanal sonunda değil bus send'i olur. "
      "apply_to_layers: ana vokalin double/adlib/chant kanallarına eşlenik önayar.", {
          "preset_id": {"type": "string", "description": "kb_styles'taki id (ör. 'hard', 'temiz_trap', 'hard:double')"},
          "track": TRACK, "clip_id": {"type": "string", "description": "Yalnız bu klibe (kanal yerine)"},
          "intensity": {"type": "number", "description": "0-100 (50 = tasarlanan)"},
          "use_vst": {"type": "boolean", "description": "Kurulu eklentileri kullan (varsayılan true)"},
          "use_sends": {"type": "boolean", "description": "Reverb/Delay'i bus send'ine çevir (varsayılan: bus varsa true)"},
          "apply_to_layers": B_, "pid": PID}, ["preset_id"])
def kb_style_apply(preset_id: str, track: str = "", clip_id: str = "", intensity: float = 50.0, use_vst: bool = True,
                   use_sends: bool | None = None, apply_to_layers: bool = False, pid: str = "") -> dict:
    from app.core import beat_style
    pr0 = load(pid)
    sends_ok = bool(pr0.get("buses")) if use_sends is None else bool(use_sends) and bool(pr0.get("buses"))
    inten = max(0.0, min(100.0, float(intensity if intensity is not None else 50.0)))
    bpm = float(pr0.get("bpm") or 0.0)
    from app.core import beat_vstmap
    key = beat_vstmap.project_key(pr0)
    if not track and not clip_id:
        track = "vocal1"

    def _lvl(tr_or_none):      # B2: otomatik esik icin kanalin efektsiz giris seviyesi
        try:
            m = _bs().track_level(tr_or_none) if tr_or_none else {}
        except Exception:
            m = {}
        return m if m.get("ok") else None      # loud_db + det_key (yerlesik kompresor esigi)
    if clip_id:
        _, c0 = _clip(pr0, clip_id)
        lvl = _lvl({"id": "clip", "clips": [c0]})
    else:
        lvl = _lvl(_track(pr0, track))
    r = beat_style.resolve(str(preset_id), _plugins(), inten, bool(use_vst), bpm, use_sends=sends_ok and not clip_id,
                           level_db=lvl, key=key)
    if not r.get("ok"):
        raise ToolError(f"Önayar bulunamadı: {preset_id} (kb_styles).")
    extra_res = []
    if apply_to_layers and not clip_id:
        tid0 = _track(pr0, track)["id"]
        for sg in beat_style.layer_suggestions(pr0.get("tracks") or [], tid0, str(preset_id)):
            t2 = next((t for t in pr0.get("tracks") or [] if t.get("id") == sg["track_id"]), None)
            r2 = beat_style.resolve(sg["preset_id"], _plugins(), inten, bool(use_vst), bpm, use_sends=sends_ok,
                                    level_db=_lvl(t2), key=key)
            if r2.get("ok"):
                extra_res.append((sg, r2))

    def fn(pr):
        if clip_id:
            _, c = _clip(pr, clip_id)
            c["fx"] = copy.deepcopy(r["fx"])
            return f"klip {clip_id}", []
        tr = _track(pr, track)
        _apply_style_to_track(tr, r, str(preset_id), inten)
        done = []
        for sg, r2 in extra_res:
            t2 = next((t for t in pr["tracks"] if t.get("id") == sg["track_id"]), None)
            if t2:
                _apply_style_to_track(t2, r2, sg["preset_id"], inten)
                done.append(f"{t2.get('name')} → {r2['name']}")
        return tr.get("name"), done
    _, (nm, done) = mutate(pr0["id"], f"Claude: {r['name']} uygulandı", fn)
    notes = r.get("notes") or []
    out = {"ok": True, "target": nm, "preset": r["name"], "modules": len(r["fx"]),
           "plugins": f"{r.get('vst_installed', 0)}/{r.get('vst_total', 0)}", "chain": _fx_brief(r["fx"]),
           "sends": r.get("sends") or {}, "why": r.get("why", ""), "notes": notes[:4],
           "level_db": r.get("level_db"), "key": r.get("key") or "kromatik (ton bilinmiyor)",
           "summary": f"{r['name']} → {nm} ({len(r['fx'])} modül"
                      + (f", eklenti {r['vst_installed']}/{r['vst_total']}" if r.get("vst_total") else "") + ")."}
    if done:
        out["layers"] = done
        out["summary"] += " Katmanlar: " + "; ".join(done) + "."
    elif not clip_id and not apply_to_layers:
        sg = beat_style.layer_suggestions(load(pr0["id"]).get("tracks") or [], _track(pr0, track)["id"], str(preset_id))
        if sg:
            out["layer_suggestions"] = [f"{x['track_name']} → {x['name']}" for x in sg]
            out["summary"] += " Katmanlara eşlenik için apply_to_layers=true ile tekrar çağır."
    return out


@tool("kb_adlib_fx", "Adlib hızlı efekti: phone (telefon), high / low (±4 yarım ton), whisper (fısıltı), autopan "
      "(dönüşümlü sol/sağ), echo_tail (son vuruşa BPM'li yankı). clip_ids boşsa kanalın tüm klipleri.", {
          "kind": {"type": "string", "enum": ["phone", "high", "low", "whisper", "autopan", "echo_tail"]},
          "track": {"type": "string", "description": "Adlib kanalı (varsayılan 'adlib')"},
          "clip_ids": {"type": "array", "items": {"type": "string"}},
          "note": {"type": "string", "enum": ["1/4", "1/8", "1/8d"], "description": "echo_tail delay notası"}, "pid": PID}, ["kind"])
def kb_adlib_fx(kind: str, track: str = "adlib", clip_ids: list[str] | None = None, note: str = "1/8d", pid: str = "") -> dict:
    from app.core import beat_clips, beat_style
    pr0 = load(pid)
    recipe = beat_style.quick_fx(str(kind), float(pr0.get("bpm") or 0.0), str(note or "1/8d"))
    if not recipe.get("ok"):
        raise ToolError(f"Bilinmeyen adlib efekti: {kind}")

    def fn(pr):
        tr = _track(pr, track, "adlib")
        own = {c["id"] for c in tr.get("clips") or []}
        ids = [i for i in (clip_ids or []) if i in own]
        if clip_ids and not ids:
            raise ToolError("Verilen klipler bu kanalda değil.")
        if not ids:
            ids = [c["id"] for c in (beat_clips.stack_view(tr.get("clips") or [], expand=False) if recipe["mode"] == "echo_tail" else tr.get("clips") or [])]
        if not ids:
            raise ToolError(f"{tr.get('name')} kanalında klip yok.")
        r = beat_style.apply_adlib(tr["clips"], ids, recipe)
        tr["clips"] = r["clips"]
        return tr.get("name"), r["ids"]
    _, (nm, ids) = mutate(pr0["id"], f"Claude: adlib {recipe['label']}", fn)
    return {"ok": True, "track": nm, "clip_ids": ids, "effect": recipe["label"],
            "summary": f"{nm}: {recipe['label']} ({len(ids)} klip)."}


# ================================================================ B3: kelimeler, comping, sozle duzenleme, efekt atma
WHISPER_HINT = ("Whisper kurulu değil. Kami Beat'te 'Whisper'ı kur → kelime kelime' düğmesine (ya da Kami > Ayarlar > "
                "Yapay zeka araçları > Whisper) tıklayarak bir kez kur; o zamana kadar kelimeler yerine enerji öbekleri var.")
SEL_PROPS = {
    "track": TRACK,
    "text": {"type": "string", "description": "Kelime ya da kelime dizisi (Türkçe küçük harf + aksan duyarsız; söz metnindeki ya da duyulan yazım)"},
    "occurrence": {"type": "integer", "description": "Birden çok eşleşmede yalnız bu sıradaki (1'den). Boş: hepsi"},
    "line": {"type": "integer", "description": "Söz satırı (0'dan; kb_words'te görünür)"},
    "start": {"type": "number", "description": "Aralık başı (sn) — metin yerine zamanla seçim ya da metni bu aralıkta ara"},
    "end": {"type": "number", "description": "Aralık sonu (sn)"},
    "pid": PID,
}


def _bw():
    from app.core import beat_words
    return beat_words


def _we():
    from app.core import beat_wordedit
    return beat_wordedit


def _member_index(tr: dict[str, Any]) -> dict[str, int]:
    """klip id -> destedeki sirasi (1'den)."""
    from app.core import beat_clips
    out: dict[str, int] = {}
    for c in tr.get("clips") or []:
        sid = c.get("stack_id")
        if sid and c.get("id") not in out:
            for k, m in enumerate(beat_clips.stack_members(tr.get("clips") or [], sid)):
                out[str(m.get("id"))] = k + 1
    return out


def _words(pr: dict[str, Any], tr: dict[str, Any], need_text: bool = False) -> dict[str, Any]:
    tw = _bw().timeline_words(pr, tr)
    if not tw["engine"]:
        raise ToolError(f"{tr.get('name')} kanalının kelime zamanları yok: önce kb_transcribe track={tr.get('id')}.")
    if need_text and not any(w.get("w") for w in tw["words"]):
        raise ToolError("Kelimeyi metinle seçmek için Whisper gerekli. " + WHISPER_HINT +
                        " Şimdilik start/end (sn) ile zamanla seçebilirsin.")
    return tw


def _ranges(pr: dict[str, Any], tr: dict[str, Any], text: str = "", occurrence: int | None = None, line: int | None = None,
            start: float | None = None, end: float | None = None, single: bool = False) -> list[tuple[float, float, str]]:
    """Secim -> [(t0, t1, etiket)]. Metin/satir yoksa start-end araligi dogrudan."""
    BW = _bw()
    if not str(text or "").strip() and line is None:
        if start is None or end is None or float(end) - float(start) < 0.01:
            raise ToolError("Seçim yok: text (kelime), line (satır) ya da start+end (sn) ver.")
        return [(float(start), float(end), f"{_r(start, 2)}–{_r(end, 2)} sn")]
    tw = _words(pr, tr, need_text=bool(str(text or "").strip()))
    hits = BW.find_words(tw["words"], str(text or ""), occurrence, start, end, line)
    if not hits:
        what = f"'{text}'" if text else f"{line}. satır"
        raise ToolError(f"{what} bulunamadı. kb_words ile kanalın kelimelerine bak.")
    if single and len(hits) > 1:
        raise ToolError(f"'{text}' {len(hits)} kez geçiyor: occurrence (1..{len(hits)}) ver.")
    out = []
    for seq in hits:
        a, b = BW.span_of(seq)
        out.append((a, b, " ".join(w.get("w") or "·" for w in seq)))
    return out


def _op(pr: dict[str, Any], op: str, args: dict[str, Any]) -> dict[str, Any]:
    from app.core import beat_studio
    WE = _we()
    try:
        return WE.apply_op(pr, op, args, seed=_seed(pr.get("id") or ""), presets=beat_studio.VOCAL_PRESETS)
    except WE.OpError as exc:
        raise ToolError(WE.OP_ERRORS.get(exc.code, exc.code))


def _find_stack(tr: dict[str, Any], stack_id: str = "") -> str:
    from app.core import beat_clips
    if stack_id:
        if not beat_clips.stack_members(tr.get("clips") or [], stack_id):
            raise ToolError(f"Deste bulunamadı: {stack_id}. kb_stack_list ile bak.")
        return stack_id
    sids: dict[str, int] = {}
    for c in tr.get("clips") or []:
        if c.get("stack_id"):
            sids[c["stack_id"]] = sids.get(c["stack_id"], 0) + 1
    multi = [k for k, n in sids.items() if n >= 2]
    if not multi:
        raise ToolError(f"{tr.get('name')} kanalında take destesi yok (döngüde kayıtla birden çok take oluşur).")
    if len(multi) > 1:
        raise ToolError("Birden çok deste var, stack_id ver: " + ", ".join(multi))
    return multi[0]


@tool("kb_transcribe", "Kanalın kayıtlarını kelime zamanlı yazıya döker (Whisper; kullanıcının söz metni ipucu olarak verilir, "
      "metin DEĞİŞMEZ). Önbellekli: aynı kayıt bir kez çözülür. Whisper kurulu değilse enerji öbekleri (hece/öbek) çıkar ve "
      "kurulum yönlendirmesi döner. Sözle düzenleme, comping ve kelimeye efekt araçlarından önce çalıştır.", {
          "track": TRACK, "force": {"type": "boolean", "description": "Önbelleği yok say, yeniden çöz"}, "wait": WAIT, "pid": PID})
def kb_transcribe(track: str = "vocal1", force: bool = False, wait: float = JOB_WAIT, pid: str = "") -> dict:
    pr = load(pid)
    tr = _track(pr, track, "vocal1")
    BW = _bw()

    def run() -> dict:
        r = BW.transcribe_track(pr, tr["id"], force=bool(force))
        if not r.get("ok"):
            raise ToolError(f"Yazıya dökülemedi: {_err_text(r.get('error'))}")
        if r["engine"] == "whisper":
            r["summary"] = f"{tr.get('name')}: {r['words']} kelime ({len(r['files'])} kayıt). kb_words ile bak."
        else:
            r["summary"] = f"{tr.get('name')}: {r['words']} enerji öbeği. " + WHISPER_HINT
        return r
    return start_job("transcribe", run, wait, progress=BW.get_progress)


@tool("kb_words", "Kanalın DUYULAN kelimeleri (comp dahil): zaman çizelgesi zamanı (t0, t1 sn), kelime (kullanıcının yazımı), "
      "duyulan yazım (heard), take (destedeki sıra), p (Whisper netliği), est (tahmini zaman), extra (sözde olmayan ad-lib), "
      "line (söz satırı). Aralık ya da satırla süzülebilir.", {
          "track": TRACK, "start": N_, "end": N_, "line": {"type": "integer"}, "limit": {"type": "integer"}, "pid": PID})
def kb_words(track: str = "vocal1", start: float | None = None, end: float | None = None, line: int | None = None,
             limit: int = 300, pid: str = "") -> dict:
    pr = load(pid)
    tr = _track(pr, track, "vocal1")
    tw = _words(pr, tr)
    mi = _member_index(tr)
    out = []
    for w in tw["words"]:
        if (start is not None and w["t1"] <= float(start)) or (end is not None and w["t0"] >= float(end)):
            continue
        if line is not None and w.get("line") != line:
            continue
        d = {"w": w.get("w") or "", "t0": w["t0"], "t1": w["t1"], "line": w.get("line"), "p": w.get("p"),
             "take": mi.get(w.get("src_clip") or ""), "clip_id": w.get("clip_id"), "li": w.get("li"),
             "src": w.get("src") or ("energy" if w.get("seg") == "energy" else "whisper")}
        for k in ("est", "extra", "fuzzy"):
            if w.get(k):
                d[k] = True
        if w.get("heard") and fold_ne(w.get("heard"), w.get("w")):
            d["heard"] = w["heard"]
        if w.get("seg"):
            d["seg"] = w["seg"]
        out.append(d)
    n = len(out)
    out = out[: max(1, int(limit or 300))]
    res = {"ok": True, "track": tr["id"], "engine": tw["engine"], "count": n, "words": out,
           "note": "src=manual: kullanıcının elle verdiği zaman (otorite; kb_word_time yalnız allow_manual_override ile değiştirir)"}
    if tw["engine"] not in ("whisper", "manual"):
        res["hint"] = WHISPER_HINT
    return res


def fold_ne(a: Any, b: Any) -> bool:
    return _bw().fold(a) != _bw().fold(b)


@tool("kb_word_time", "Bir söz kelimesinin zamanını elle verir (kullanıcının 'dokunarak oturt' düzeltmesi gibi saklanır; "
      "yeniden transkriptte korunur, Whisper ezmez). Kelimeyi text (+occurrence) ya da li (söz kelimesi sırası, kb_words) ile seç; "
      "start (sn) zorunlu, end isteğe bağlı. Kullanıcının zaten elle zamanladığı kelime YALNIZ allow_manual_override=true ile "
      "değişir. action='clear': seçilen (ya da li verilmezse tüm) elle kelime zamanlarını kaldırır.", {
          "track": TRACK, "text": SEL_PROPS["text"], "occurrence": SEL_PROPS["occurrence"],
          "li": {"type": "integer", "description": "Söz kelimesi sırası (0'dan)"}, "start": N_, "end": N_,
          "action": {"type": "string", "enum": ["set", "clear"]}, "allow_manual_override": B_, "pid": PID})
def kb_word_time(track: str = "vocal1", text: str = "", occurrence: int | None = None, li: int | None = None,
                 start: float | None = None, end: float | None = None, action: str = "set",
                 allow_manual_override: bool = False, pid: str = "") -> dict:
    pr0 = load(pid)
    tr0 = _track(pr0, track, "vocal1")
    if li is None and str(text or "").strip():
        tw = _words(pr0, tr0, need_text=True)
        hits = [h for h in _bw().find_words(tw["words"], text, occurrence) if h[0].get("li") is not None]
        if not hits:
            raise ToolError(f"'{text}' söz metninde bulunamadı.")
        if len(hits) > 1 and occurrence is None:
            raise ToolError(f"'{text}' {len(hits)} kez geçiyor: occurrence ver.")
        li = int(hits[0][0]["li"])
    if action == "clear":
        if not allow_manual_override:
            raise ToolError("Elle verilmiş zamanları kaldırmak yalnız açık istekle: allow_manual_override=true.")
        _, r = mutate(pr0["id"], "Claude: elle kelime zamanlarını kaldır",
                      lambda pr: _op(pr, "mark_clear", {"track": tr0["id"], "lis": None if li is None else [li]}))
        return {"ok": True, "cleared": r["cleared"], "summary": f"{r['cleared']} elle kelime zamanı kaldırıldı."}
    if li is None or start is None:
        raise ToolError("Kelime (text ya da li) ve start (sn) ver.")
    _, r = mutate(pr0["id"], f"Claude: kelime zamanı (#{li} → {_r(start, 2)} sn)",
                  lambda pr: _op(pr, "mark", {"track": tr0["id"], "li": li, "t0": float(start),
                                              "t1": None if end is None else float(end), "override": bool(allow_manual_override)}))
    return {"ok": True, "word": r["word"], "li": li, "start": float(start), "end": end,
            "summary": f"'{r['word']}' {_r(start, 2)} sn'ye elle oturtuldu."}


@tool("kb_delete_words", "Seçili kelimelerin sesini kanaldan çıkarır (sınırlar kelime arası sessizlikte, 10 ms fade; kaynak dosya "
      "değişmez). Varsayılan BOŞLUK BIRAKIR (beat senkronu korunur); close_gap=true açıkça verilirse sonraki klipler sola kayar. "
      "Metinle birden çok eşleşmede hepsi silinir (occurrence ile tek).", {
          **SEL_PROPS, "close_gap": {"type": "boolean", "description": "Boşluğu kapat (sonrakileri sola kaydır). Varsayılan false"}})
def kb_delete_words(track: str = "vocal1", text: str = "", occurrence: int | None = None, line: int | None = None,
                    start: float | None = None, end: float | None = None, close_gap: bool = False, pid: str = "") -> dict:
    pr0 = load(pid)
    tr0 = _track(pr0, track, "vocal1")
    rngs = _ranges(pr0, tr0, text, occurrence, line, start, end)
    tot = {"removed": 0, "shift": 0.0}

    def fn(pr):
        tr = _track(pr, tr0["id"])
        for a, b, _ in sorted(rngs, key=lambda x: -x[0]):           # sondan basa: kaydirma oncekileri bozmaz
            r = _op(pr, "delete", {"track": tr["id"], "t0": a, "t1": b, "close_gap": bool(close_gap)})
            tot["removed"] += r["removed"]
            tot["shift"] += r["shift"]
    lbl = ", ".join(x[2] for x in rngs[:3]) + (" …" if len(rngs) > 3 else "")
    mutate(pr0["id"], f"Claude: kelime sil ({lbl})", fn)
    return {"ok": True, "track": tr0["id"], "ranges": [[a, b, t] for a, b, t in rngs], "removed": tot["removed"],
            "shift": round(tot["shift"], 4),
            "summary": f"{len(rngs)} seçim silindi ({lbl})" + (f"; sonrakiler {tot['shift']:.2f} sn sola kaydı." if close_gap else
                                                               "; boşluk bırakıldı (beat senkronu korunur).")}


def _dest(pr: dict[str, Any], to_time: float | None, bar: float | None) -> float:
    if bar is not None:
        return (float(bar) - 1.0) * 240.0 / float(pr.get("bpm") or 120.0)
    if to_time is None:
        raise ToolError("Hedef ver: to_time (sn) ya da bar (1'den).")
    return float(to_time)


MOVE_PROPS = {**SEL_PROPS, "to_time": {"type": "number", "description": "Hedef başlangıç (sn)"},
              "bar": {"type": "number", "description": "Hedef bar (1'den; BPM'den sn'ye çevrilir)"},
              "snap": {"type": "integer", "description": "Izgaraya yapıştır: bar başına bölüm (1 bar, 4 vuruş, 16 onaltılık); 0 kapalı"}}


@tool("kb_move_words", "Seçili kelime(ler)i / satırı yeni zamana taşır: ses bölünüp ayrı klip olur ve taşınır (kaynak değişmez, "
      "kaynağın yerinde boşluk kalır). Hedef to_time (sn) ya da bar. Comp'lu destede önce kb_comp_clear (flatten) gerekir.", MOVE_PROPS)
def kb_move_words(track: str = "vocal1", text: str = "", occurrence: int | None = None, line: int | None = None,
                  start: float | None = None, end: float | None = None, to_time: float | None = None, bar: float | None = None,
                  snap: int = 0, pid: str = "") -> dict:
    pr0 = load(pid)
    tr0 = _track(pr0, track, "vocal1")
    (a, b, lbl), = _ranges(pr0, tr0, text, occurrence, line, start, end, single=True)
    dest = _dest(pr0, to_time, bar)
    _, r = mutate(pr0["id"], f"Claude: taşı ({lbl} → {_r(dest, 2)} sn)",
                  lambda pr: _op(pr, "move", {"track": tr0["id"], "t0": a, "t1": b, "dest": dest, "snap": int(snap or 0)}))
    return {"ok": True, "track": tr0["id"], "from": [a, b], "dest": r["dest"], "new_clip_ids": r["new_ids"],
            "summary": f"'{lbl}' {_r(a, 2)} sn'den {_r(r['dest'], 2)} sn'ye taşındı."}


@tool("kb_copy_words", "Seçili kelime(ler)i / satırı kopyalar: aynı kanalda başka zamana (nakarat satırını tekrar koy: to_time / bar) "
      "ya da başka kanala aynı zamana (to_track) ya da double/adlib katmanına (to_layer; double 5-15 ms kaydırılır, kanal yoksa "
      "oluşturulur). Comp'lu destede duyulan comp kopyalanır.", {
          **MOVE_PROPS, "to_track": TRACK, "to_layer": {"type": "string", "enum": ["double", "adlib"]}})
def kb_copy_words(track: str = "vocal1", text: str = "", occurrence: int | None = None, line: int | None = None,
                  start: float | None = None, end: float | None = None, to_time: float | None = None, bar: float | None = None,
                  snap: int = 0, to_track: str = "", to_layer: str = "", pid: str = "") -> dict:
    pr0 = load(pid)
    tr0 = _track(pr0, track, "vocal1")
    (a, b, lbl), = _ranges(pr0, tr0, text, occurrence, line, start, end, single=True)
    if to_track or to_layer:
        tgt = _track(pr0, to_track)["id"] if to_track else ""
        _, r = mutate(pr0["id"], f"Claude: {lbl} → {to_layer or tgt}",
                      lambda pr: _op(pr, "copy_to", {"track": tr0["id"], "t0": a, "t1": b, "target": tgt, "kind": to_layer}))
        return {"ok": True, "target": r["target"], "target_name": r["target_name"], "created": r["created"],
                "shift_ms": r["shift_ms"], "new_clips": len(r["new_ids"]),
                "summary": f"'{lbl}' {r['target_name']} kanalına kopyalandı" + (f" ({r['shift_ms']} ms kaydırma)." if r["shift_ms"] else ".")}
    dest = _dest(pr0, to_time, bar)
    _, r = mutate(pr0["id"], f"Claude: kopyala ({lbl} → {_r(dest, 2)} sn)",
                  lambda pr: _op(pr, "copy", {"track": tr0["id"], "t0": a, "t1": b, "dest": dest, "snap": int(snap or 0)}))
    return {"ok": True, "track": tr0["id"], "dest": r["dest"], "new_clips": len(r["new_ids"]), "new_clip_ids": r["new_ids"],
            "summary": f"'{lbl}' {_r(r['dest'], 2)} sn'ye kopyalandı."}


@tool("kb_comp_suggest", "Akıllı comping önerisi: destedeki her take'in her kelimesi puanlanır (netlik = Whisper p, seviye "
      "tutarlılığı / kırpma, zamanlama = take'ler arası uzlaşı + 1/16 ızgara, yerel gürültü) ve gereksiz take değişimi "
      "cezalandırılarak (Viterbi) doğal öbekler seçilir. Kelime başına gerekçe döner; apply=true ile comp uygulanır (kaynak "
      "değişmez, kb_undo ile geri alınır). Transkript yoksa önce çıkarılır.", {
          "track": TRACK, "stack_id": {"type": "string", "description": "Deste kimliği (boş: kanaldaki tek deste)"},
          "apply": {"type": "boolean"}, "wait": WAIT, "pid": PID})
def kb_comp_suggest(track: str = "vocal1", stack_id: str = "", apply: bool = False, wait: float = JOB_WAIT, pid: str = "") -> dict:
    from app.core import beat_comp
    pr = load(pid)
    tr = _track(pr, track, "vocal1")
    sid = _find_stack(tr, stack_id)

    def run() -> dict:
        r = beat_comp.suggest(pr, tr["id"], sid)
        if not r.get("ok") and r.get("error") == "not_transcribed":
            t = _bw().transcribe_track(pr, tr["id"])
            if not t.get("ok"):
                raise ToolError(f"Yazıya dökülemedi: {_err_text(t.get('error'))}")
            r = beat_comp.suggest(pr, tr["id"], sid)
        if not r.get("ok"):
            raise ToolError({"no_words": "Take'lerde kelime/öbek bulunamadı.",
                             "stack_not_found_or_single": "Destede en az 2 take olmalı."}.get(r.get("error"), str(r.get("error"))))
        if not _bw().whisper_available():
            r["hint"] = WHISPER_HINT
        if apply:
            mutate(pr["id"], f"Claude: akıllı comp ({r['switches']} geçiş)",
                   lambda p2: _op(p2, "comp_apply", {"track": tr["id"], "stack_id": sid, "parts": r["parts"]}))
        r["applied"] = bool(apply)
        r["words"] = r["words"][:80]
        return r
    return start_job("comp", run, wait, progress=_bw().get_progress)


@tool("kb_comp_set", "Comp: seçili kelime(ler)i / aralığı destedeki belirli take'ten duyurur (take = 1'den sıra ya da clip_id). "
      "Kaynak dosyalar değişmez; sınırlarda 10 ms çapraz geçiş.", {
          **SEL_PROPS, "take": {"type": "integer", "description": "Destedeki take sırası (1'den; kb_stack_list / kb_words)"},
          "clip_id": CLIP, "stack_id": {"type": "string"}})
def kb_comp_set(track: str = "vocal1", text: str = "", occurrence: int | None = None, line: int | None = None,
                start: float | None = None, end: float | None = None, take: int | None = None, clip_id: str = "",
                stack_id: str = "", pid: str = "") -> dict:
    from app.core import beat_clips
    pr0 = load(pid)
    tr0 = _track(pr0, track, "vocal1")
    sid = _find_stack(tr0, stack_id)
    mem = beat_clips.stack_members(tr0.get("clips") or [], sid)
    if not clip_id:
        if take is None or not 1 <= int(take) <= len(mem):
            raise ToolError(f"take (1..{len(mem)}) ya da clip_id ver.")
        clip_id = str(mem[int(take) - 1]["id"])
    rngs = _ranges(pr0, tr0, text, occurrence, line, start, end)

    def fn(pr):
        for a, b, _ in rngs:
            _op(pr, "comp_set", {"track": tr0["id"], "stack_id": sid, "t0": a, "t1": b, "clip_id": clip_id})
    k = next((i + 1 for i, m in enumerate(mem) if m["id"] == clip_id), "?")
    mutate(pr0["id"], f"Claude: comp → {k}. take", fn)
    return {"ok": True, "stack_id": sid, "take": k, "ranges": [[a, b, t] for a, b, t in rngs],
            "comp": beat_clips.comp_timeline(_track(load(pr0["id"]), tr0["id"]).get("clips") or [], sid),
            "summary": f"{len(rngs)} seçim {k}. take'ten duyuluyor."}


@tool("kb_comp_clear", "Comp'u temizler (deste yine aktif take'i duyurur). flatten=true: comp normal kliplere çevrilir ve deste "
      "çözülür (diğer take'ler projeden çıkar, dosyaları kalır) — sözle taşıma/silme için gerekir.", {
          "track": TRACK, "stack_id": {"type": "string"}, "flatten": {"type": "boolean"}, "pid": PID})
def kb_comp_clear(track: str = "vocal1", stack_id: str = "", flatten: bool = False, pid: str = "") -> dict:
    pr0 = load(pid)
    tr0 = _track(pr0, track, "vocal1")
    sid = _find_stack(tr0, stack_id)
    mutate(pr0["id"], "Claude: comp " + ("düzleştir" if flatten else "temizle"),
           lambda pr: _op(pr, "comp_flatten" if flatten else "comp_clear", {"track": tr0["id"], "stack_id": sid}))
    return {"ok": True, "stack_id": sid, "flattened": bool(flatten),
            "summary": "Comp normal kliplere çevrildi." if flatten else "Comp temizlendi."}


@tool("kb_throw", "Efekt atma. (1) Kelimeye send patlaması (önerilen; mode='send' ya da text/line verilince): kelime süresince "
      "Reverb/Delay bus'ına send açılır (delay BPM'e kilitli; bus yoksa kurulur), kuyruk doğal çınlar. action: add (varsayılan) / "
      "remove / list; level hafif/orta/güçlü ya da dB. Kelimeyi metinle seç (örn. text='yeah' → her 'yeah'; occurrence ile tek). "
      "(2) Eski bölge efekti (mode='region' ya da yalnız start/end + kind): [start, end) ayrı klip olur, ona delay/reverb/telefon/"
      "ters reverb verilir.", {
          "kind": {"type": "string", "enum": ["delay", "reverb", "phone", "reverse"]},
          "action": {"type": "string", "enum": ["add", "remove", "list"]},
          "mode": {"type": "string", "enum": ["send", "region"]},
          "level": {"type": "string", "description": "hafif / orta / güçlü (ya da dB sayısı)"},
          **SEL_PROPS, "clip_id": CLIP, "note": {"type": "string", "enum": ["1/4", "1/8", "1/8d"]}})
def kb_throw(kind: str = "reverb", action: str = "add", mode: str = "", level: str = "orta", track: str = "vocal1",
             text: str = "", occurrence: int | None = None, line: int | None = None, start: float | None = None,
             end: float | None = None, clip_id: str = "", note: str = "1/8", pid: str = "") -> dict:
    from app.core import beat_mixbus, beat_style
    action = str(action or "add")
    use_send = mode == "send" or action in ("remove", "list") or bool(str(text or "").strip()) or line is not None
    if mode == "region" or (not use_send and kind in ("phone", "reverse")):
        use_send = False
    pr0 = load(pid)
    if use_send:
        tr0 = _track(pr0, track, "vocal1")
        if action == "list":
            return {"ok": True, "track": tr0["id"], "throws": beat_mixbus.normalize_throws(tr0.get("throws"))}
        if kind not in ("delay", "reverb"):
            raise ToolError("Send patlaması yalnız reverb / delay.")
        rngs = _ranges(pr0, tr0, text, occurrence, line, start, end)
        lv = level
        try:
            lv = float(level)
        except (TypeError, ValueError):
            pass

        def fn(pr):
            for a, b, _ in rngs:
                if action == "remove":
                    _op(pr, "throw_remove", {"track": tr0["id"], "t0": a, "t1": b})
                else:
                    _op(pr, "throw", {"track": tr0["id"], "t0": a, "t1": b, "kind": kind, "level": lv})
        lbl = ", ".join(x[2] for x in rngs[:3]) + (" …" if len(rngs) > 3 else "")
        verb = "kaldır" if action == "remove" else ("yankı at" if kind == "delay" else "reverb at")
        mutate(pr0["id"], f"Claude: {verb} ({lbl})", fn)
        return {"ok": True, "mode": "send", "track": tr0["id"], "added": 0 if action == "remove" else len(rngs),
                "ranges": [[a, b, t] for a, b, t in rngs],
                "throws": beat_mixbus.normalize_throws(_track(load(pr0["id"]), tr0["id"]).get("throws")),
                "summary": f"{len(rngs)} kelimeye {verb}" if action != "remove" else f"{len(rngs)} seçimdeki atma kaldırıldı"}
    if start is None or end is None:
        raise ToolError("Bölge efekti için start ve end (sn) ver; kelimeye atmak için text ver.")
    recipe = beat_style.quick_fx("throw_" + str(kind), float(pr0.get("bpm") or 0.0), str(note or "1/8"))
    if not recipe.get("ok"):
        raise ToolError(f"Bilinmeyen atma: {kind}")

    def fn2(pr):
        if clip_id:
            tr, c = _clip(pr, clip_id)
        else:
            tr = _track(pr, track, "vocal1")
            c = _clip_at(tr, float(start), float(end))
            if c is None:
                raise ToolError(f"{tr.get('name')} kanalında {start} sn'de klip yok.")
        r = beat_style.apply_throw(tr["clips"], c["id"], float(start), float(end), recipe)
        if not r["mid_id"]:
            raise ToolError("Bölge çok kısa ya da klibin dışında.")
        tr["clips"] = r["clips"]
        return tr.get("name"), r["mid_id"]
    _, (nm, mid) = mutate(pr0["id"], f"Claude: {recipe['label']} ({_r(start, 2)}–{_r(end, 2)} sn)", fn2)
    return {"ok": True, "mode": "region", "track": nm, "region_clip_id": mid, "effect": recipe["label"],
            "tail_sec": recipe.get("tail_sec"), "summary": f"{recipe['label']}: {nm} {_r(start, 2)}–{_r(end, 2)} sn (klip {mid})."}


@tool("kb_word_gain", "Kelime(ler)in sesini açar/kısar: ses otomasyonuna kelime çevresinde rampalı (20 ms) nokta çifti eklenir; "
      "mevcut otomasyon korunur. db örn. +3, -6.", {**SEL_PROPS, "db": N_})
def kb_word_gain(db: float, track: str = "vocal1", text: str = "", occurrence: int | None = None, line: int | None = None,
                 start: float | None = None, end: float | None = None, pid: str = "") -> dict:
    pr0 = load(pid)
    tr0 = _track(pr0, track, "vocal1")
    rngs = _ranges(pr0, tr0, text, occurrence, line, start, end)

    def fn(pr):
        for a, b, _ in rngs:
            _op(pr, "gain", {"track": tr0["id"], "t0": a, "t1": b, "db": float(db)})
    lbl = ", ".join(x[2] for x in rngs[:3])
    mutate(pr0["id"], f"Claude: ses {float(db):+.1f} dB ({lbl})", fn)
    return {"ok": True, "track": tr0["id"], "changed": len(rngs), "db": float(db), "ranges": [[a, b, t] for a, b, t in rngs],
            "summary": f"{len(rngs)} seçim {float(db):+.1f} dB."}


@tool("kb_vst_list", "Bu bilgisayarda kurulu VST3 eklentileri (ad, kategori, yol).", {})
def kb_vst_list() -> dict:
    from app.core import beat_fx
    return {"ok": True, "available": beat_fx.available(),
            "plugins": [{"name": p.get("name"), "category": p.get("category"), "path": p.get("path")} for p in _plugins()]}


# ================================================================ MIKS
def _clean_targets(pr: dict[str, Any], track: str, clip_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if clip_id:
        tr, c = _clip(pr, clip_id)
        return tr, [c] if c.get("path") else []
    tr = _track(pr, track, "vocal1")
    return tr, [c for c in tr.get("clips") or [] if c.get("path")]


@tool("kb_clean_analyze", "Temizlik önerisi (yazmaz): gürültü tabanı, nefes sayısı/bölgeleri, ağız sesi (tık) sayısı, önerilen ayarlar.", {
    "track": TRACK, "clip_id": CLIP, "wait": WAIT, "pid": PID})
def kb_clean_analyze(track: str = "vocal1", clip_id: str = "", wait: float = JOB_WAIT, pid: str = "") -> dict:
    from app.core import beat_clean
    tr, clips = _clean_targets(load(pid), track, clip_id)
    paths = list(dict.fromkeys(str(c["path"]) for c in clips))
    if not paths:
        raise ToolError(f"{tr.get('name')} kanalında temizlenecek klip yok.")

    def run():
        out = []
        for p in paths:
            r = beat_clean.analyze(p)
            if not r.get("ok"):
                out.append({"path": p, "error": _err_text(r.get("error"))})
                continue
            out.append({"file": os.path.basename(p), "noise_floor_db": r["noise"]["floor_db"], "noise": r["noise"]["why"],
                        "breaths": len(r["breath"]["regions"]), "clicks": r["click"]["count"],
                        "suggest": {"noise": r["noise"]["suggest"], "breath": r["breath"]["suggest"], "click": r["click"]["suggest"]}})
        return {"ok": True, "track": tr.get("name"), "sources": out,
                "summary": "; ".join(f"{x.get('file')}: {x.get('noise', x.get('error'))}, {x.get('breaths', 0)} nefes, "
                                     f"{x.get('clicks', 0)} tık" for x in out)}
    return start_job("clean_analyze", run, wait, beat_clean.progress)


@tool("kb_clean_apply", "Otomatik temizlik (yıkıcı değil; ham dosya değişmez, temiz kopya üretilir ve kliplere bağlanır): "
      "gürültü azaltma, nefes kısma (silmez; mode=remove ile siler), ağız sesi/tık giderme. Boş bırakılan ayarlar "
      "analiz önerisinden gelir. Uzun sürebilir.", {
          "track": TRACK, "clip_id": CLIP,
          "noise": {"type": "boolean"}, "noise_strength": {"type": "number", "description": "0-100"},
          "breath": {"type": "string", "enum": ["reduce", "remove", "off"]},
          "breath_db": {"type": "number", "description": "Nefes kısma (dB, -18..-6)"},
          "click": {"type": "boolean"}, "click_strength": {"type": "number", "description": "0-100"},
          "wait": WAIT, "pid": PID})
def kb_clean_apply(track: str = "vocal1", clip_id: str = "", noise: bool | None = None, noise_strength: float | None = None,
                   breath: str = "", breath_db: float | None = None, click: bool | None = None,
                   click_strength: float | None = None, wait: float = JOB_WAIT, pid: str = "") -> dict:
    from app.core import beat_clean
    pr0 = load(pid)
    tr0, clips = _clean_targets(pr0, track, clip_id)
    paths = list(dict.fromkeys(str(c["path"]) for c in clips))
    if not paths:
        raise ToolError(f"{tr0.get('name')} kanalında temizlenecek klip yok.")
    tid, ids = tr0["id"], [c["id"] for c in clips]

    def run():
        results: dict[str, dict[str, Any]] = {}
        infos = []
        for p in paths:
            a = beat_clean.analyze(p)
            if not a.get("ok"):
                continue
            s = {"noise": {"on": a["noise"]["suggest"]["on"] if noise is None else bool(noise),
                           "strength": a["noise"]["suggest"]["strength"] if noise_strength is None else float(noise_strength),
                           "method": "auto"},
                 "breath": {"on": bool(a["breath"]["regions"]) if not breath else breath != "off",
                            "mode": "remove" if breath == "remove" else "reduce",
                            "db": -10.0 if breath_db is None else float(breath_db), "regions": a["breath"]["regions"]},
                 "click": {"on": a["click"]["count"] > 0 if click is None else bool(click),
                           "strength": 50.0 if click_strength is None else float(click_strength)}}
            r = beat_clean.apply(p, s)
            if r.get("ok"):
                results[p] = beat_clean.clip_clean_field(p, r.get("settings") or s, r)
                infos.append({"file": os.path.basename(p), **(r.get("info") or {"cached": True})})
            elif r.get("error") == "nothing_selected":
                infos.append({"file": os.path.basename(p), "note": "temizlik gerekmedi / seçili işlem yok"})
            else:
                infos.append({"file": os.path.basename(p), "error": _err_text(r.get("error"))})
        if not results:
            return {"ok": True, "applied": 0, "sources": infos, "summary": "Temizlik uygulanmadı: " +
                    "; ".join(i.get("note") or i.get("error") or "" for i in infos)}

        def fn(pr):
            tr = _track(pr, tid)
            n = 0
            for c in tr.get("clips") or []:
                if c["id"] in ids and str(c.get("path")) in results:
                    c["clean"] = copy.deepcopy(results[str(c["path"])])
                    n += 1
            return n
        _, n = mutate(pr0["id"], f"Claude: temizlik uygulandı ({len(results)} kaynak)", fn)
        br = sum(int(i.get("breaths") or 0) for i in infos)
        ck = sum(int(i.get("clicks") or 0) for i in infos)
        return {"ok": True, "applied": n, "sources": infos,
                "summary": f"Temizlik {n} klibe bağlandı · {br} nefes kısıldı · {ck} tık giderildi."}
    return start_job("clean", run, wait, beat_clean.progress)


@tool("kb_clean_remove", "Temizliği kaldırır (klipler ham kayda döner; temiz dosya silinmez).", {"track": TRACK, "clip_id": CLIP, "pid": PID})
def kb_clean_remove(track: str = "vocal1", clip_id: str = "", pid: str = "") -> dict:
    def fn(pr):
        tr, clips = _clean_targets(pr, track, clip_id)
        n = 0
        for c in clips:
            if c.pop("clean", None) is not None:
                n += 1
        return n
    _, n = mutate(pid, "Temizlik kaldırıldı", fn)
    return {"ok": True, "clips": n, "summary": f"{n} klip ham kayda döndü."}


@tool("kb_vocal_space", "Beat'te vokale yer aç: vokal varken beat'in vokal bandını (band) ya da tamamını (wide) dinamik kısar.", {
    "track": {"type": "string", "description": "Beat kanalı (varsayılan 'beat')"}, "on": B_,
    "mode": {"type": "string", "enum": ["band", "wide"]},
    "center_hz": {"type": "number", "description": "Bant merkezi (Hz, 300-8000; varsayılan 2000)"},
    "width_oct": {"type": "number", "description": "Genişlik (oktav, 0.5-4)"},
    "depth_db": {"type": "number", "description": "En fazla kısma (dB; band 0-6, wide 0-3)"}, "pid": PID})
def kb_vocal_space(track: str = "beat", on: bool = True, mode: str = "", center_hz: float | None = None,
                   width_oct: float | None = None, depth_db: float | None = None, pid: str = "") -> dict:
    from app.core import beat_mixbus

    def fn(pr):
        tr = _track(pr, track, "beat")
        if tr.get("role") == "vocal":
            raise ToolError("Vokale yer açma beat (vokal olmayan) kanalda çalışır.")
        m = dict(beat_mixbus.normalize_make_room(tr.get("make_room")))
        m["on"] = bool(on)
        for k, v in (("mode", mode or None), ("center_hz", center_hz), ("width_oct", width_oct), ("depth_db", depth_db)):
            if v is not None:
                m[k] = v
        tr["make_room"] = beat_mixbus.normalize_make_room(m)
        return tr.get("name"), tr["make_room"]
    _, (nm, m) = mutate(pid, "Claude: vokale yer açıldı" if on else "Vokale yer açma kapandı", fn)
    return {"ok": True, "track": nm, "settings": m,
            "summary": f"{nm}: vokale yer aç {'açık' if m['on'] else 'kapalı'} ({m['mode']}, {m['center_hz']:.0f} Hz, en fazla {m['depth_db']:.1f} dB)."}


@tool("kb_automation_set", "Kanal ses/pan otomasyonu. points = [[sn, değer], ...] (ses: kanal sürgüsüne eklenen dB -40..+12; "
      "pan -1..1, pan noktası varsa pan düğmesinin yerine geçer). mode: replace (şeridi yaz), add (noktaları ekle), clear (sil).", {
          "track": TRACK, "param": {"type": "string", "enum": ["volume", "pan"]},
          "points": {"type": "array", "items": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2}},
          "mode": {"type": "string", "enum": ["replace", "add", "clear"]}, "pid": PID}, ["track", "param"])
def kb_automation_set(track: str, param: str, points: list[list[float]] | None = None, mode: str = "replace", pid: str = "") -> dict:
    from app.core import beat_mixbus
    if param not in ("volume", "pan"):
        raise ToolError("param 'volume' ya da 'pan' olmalı.")

    def fn(pr):
        tr = _track(pr, track)
        a = beat_mixbus.normalize_automation(tr.get("automation"))
        if mode == "clear":
            a[param] = []
        elif mode == "add":
            a[param] = (a[param] or []) + [list(p) for p in points or []]
        else:
            a[param] = [list(p) for p in points or []]
        a = beat_mixbus.normalize_automation(a)
        tr["automation"] = a
        return tr.get("name"), a[param]
    _, (nm, pts) = mutate(pid, f"Otomasyon ({param})", fn)
    return {"ok": True, "track": nm, "param": param, "points": pts[:50], "count": len(pts),
            "summary": f"{nm} {param} otomasyonu: {len(pts)} nokta."}


@tool("kb_bus_set", "Bus (reverb / delay) ses (dB), mute; fx verilirse bus zinciri yeniden kurulur.", {
    "bus": {"type": "string", "description": "'reverb' ya da 'delay'"}, "volume_db": N_, "mute": B_,
    "fx": {"type": "array", "items": FX_T}, "pid": PID}, ["bus"])
def kb_bus_set(bus: str, volume_db: float | None = None, mute: bool | None = None, fx: list[dict[str, Any]] | None = None,
               pid: str = "") -> dict:
    chain = [_make_fx(f) for f in fx] if fx is not None else None

    def fn(pr):
        b, _, nm = _fx_owner(pr, "", "", bus)
        if volume_db is not None:
            b["volume_db"] = max(-60.0, min(12.0, float(volume_db)))
        if mute is not None:
            b["mute"] = bool(mute)
        if chain is not None:
            b["fx"] = chain
        pr.pop("buses_auto", None)
        return dict(b)
    _, b = mutate(pid, f"Bus {bus}", fn)
    return {"ok": True, "bus": b["id"], "volume_db": b["volume_db"], "mute": b["mute"], "fx": _fx_brief(b["fx"]),
            "summary": f"Bus {b['name']}: {b['volume_db']:+.1f} dB{' (mute)' if b['mute'] else ''}, {_fx_brief(b['fx'])}."}


@tool("kb_reference_set", "Referans parçayı ayarlar (A/B için). match_level=true: miksle aynı algılanan seviyeye eşitler.", {
    "path": {"type": "string", "description": "Referans ses dosyası (boş = referansı kaldır)"},
    "start": {"type": "number", "description": "Referansta başlangıç (sn)"}, "gain_db": N_,
    "match_level": B_, "wait": WAIT, "pid": PID})
def kb_reference_set(path: str = "", start: float = 0.0, gain_db: float | None = None, match_level: bool = True,
                     wait: float = JOB_WAIT, pid: str = "") -> dict:
    from app.core import beat_reference
    p = _audio_path(path) if path else ""
    pid_ = cur_pid(pid)

    def run():
        g = float(gain_db or 0.0)
        res: dict[str, Any] = {}
        if p and match_level and gain_db is None:
            res = beat_reference.analyze(pid_, p, float(start or 0.0))
            if res.get("ok") and (res.get("match") or {}).get("ok"):
                g = float(res["match"]["gain_db"])

        def fn(pr):
            pr["reference"] = {"path": p, "gain_db": g, "start": float(start or 0.0)} if p else {"path": "", "gain_db": 0.0, "start": 0.0}
            pr["reference_path"] = p
        mutate(pid_, "Referans ayarlandı" if p else "Referans kaldırıldı", fn)
        out = {"ok": True, "path": p, "gain_db": g, "summary": (f"Referans: {os.path.basename(p)} ({g:+.1f} dB)" if p else "Referans kaldırıldı.")}
        if res.get("ok"):
            out.update(ref_lufs=res.get("ref_lufs"), mix_lufs=res.get("mix_lufs"), notes=[n["text"] for n in res.get("notes") or []])
        return out
    return start_job("reference", run, wait)


@tool("kb_reference_compare", "Miksi referansla karşılaştırır: entegre LUFS farkı + 5 bant ton farkları (Türkçe maddeler).", {"wait": WAIT, "pid": PID})
def kb_reference_compare(wait: float = JOB_WAIT, pid: str = "") -> dict:
    from app.core import beat_reference
    pr = load(pid)
    ref = pr.get("reference") if isinstance(pr.get("reference"), dict) else {}
    if not ref.get("path"):
        raise ToolError("Referans yok: önce kb_reference_set.")

    def run():
        r = beat_reference.analyze(pr["id"], str(ref["path"]), float(ref.get("start") or 0.0))
        if not r.get("ok"):
            raise ToolError(_err_text(r.get("error")))
        notes = [n["text"] for n in r.get("notes") or []]
        return {"ok": True, "ref_lufs": r.get("ref_lufs"), "mix_lufs": r.get("mix_lufs"), "level": (r.get("match") or {}).get("text"),
                "ref_bands": r.get("ref_bands"), "mix_bands": r.get("mix_bands"), "notes": notes,
                "summary": " ".join([(r.get("match") or {}).get("text") or ""] + notes)}
    return start_job("refcmp", run, wait)


# ================================================================ ASISTAN / ANALIZ
def _section(pr: dict[str, Any], section: str) -> dict[str, Any]:
    secs = pr.get("sections") or []
    key = str(section or "").strip()
    s = next((x for x in secs if x.get("id") == key), None) or \
        next((x for x in secs if str(x.get("name") or "").lower() == key.lower()), None)
    if s is None:
        raise ToolError(f"Bölüm bulunamadı: {key}. Bölümler: " + ", ".join(f"{x.get('name')} ({x.get('id')})" for x in secs))
    return s


@tool("kb_sections_analyze", "Beat'i analiz eder: BPM, ton, bölüm haritası (Intro/Verse/Nakarat/Köprü/Outro tahmini). "
      "apply=true (varsayılan) sonucu projeye yazar.", {"apply": B_, "wait": WAIT, "pid": PID})
def kb_sections_analyze(apply: bool = True, wait: float = JOB_WAIT, pid: str = "") -> dict:
    from app.core import beat_sections
    pid_ = cur_pid(pid)

    def run():
        r = beat_sections.analyze_project(pid_)
        if not r.get("ok"):
            raise ToolError("Analiz olmadı: " + _err_text(r.get("error")))
        secs = [{"id": x["id"], "name": x["name"], "start": x["start"], "end": x["end"]} for x in r.get("sections") or []]
        if apply:
            def fn(pr):
                if r.get("bpm", 0) > 0:
                    pr["bpm"] = r["bpm"]
                if r.get("key"):
                    pr["key"] = r["key"]
                    pr["key_known"] = True            # B2: Graillon gami icin ton biliniyor
                    pr["key_conf"] = float(r.get("key_conf") or 0.0)
                    pr["key_uncertain"] = bool(r.get("key_uncertain", False))   # B8b
                    from app.core import beat_tune
                    beat_tune.sync_scales(pr)         # B4: ton adimlarinin gami yeni tona
                pr["sections"] = secs
            mutate(pid_, f"Claude: analiz — {len(secs)} bölüm", fn)
        return {"ok": True, "applied": bool(apply), "bpm": r.get("bpm"), "key": r.get("key"), "camelot": r.get("camelot"),
                "engine": r.get("engine"), "sections": [{"id": s["id"], "name": s["name"], "start": _r(s["start"], 2),
                                                         "end": _r(s["end"], 2)} for s in secs],
                "summary": f"{r.get('bpm') or '?'} BPM · {r.get('key') or 'ton ?'} · {len(secs)} bölüm (tahmini; "
                           "kb_section_rename ile düzelt)."}
    return start_job("sections", run, wait, beat_sections.get_progress)


@tool("kb_section_rename", "Bölümü yeniden adlandırır (ör. Verse 1, Nakarat, Köprü).", {
    "section": {"type": "string", "description": "Bölüm kimliği ya da adı"}, "name": S_, "pid": PID}, ["section", "name"])
def kb_section_rename(section: str, name: str, pid: str = "") -> dict:
    from app.core import beat_sections

    def fn(pr):
        s = _section(pr, section)
        pr["sections"] = beat_sections.rename_section(pr["sections"], s["id"], name)
        return s["id"]
    _, sid = mutate(pid, f"Bölüm adı: {name}", fn)
    return {"ok": True, "section_id": sid, "summary": f"Bölüm → {name}."}


@tool("kb_section_split", "Bölümü t anına en yakın bar sınırından ikiye böler.", {
    "section": S_, "t": {"type": "number", "description": "sn"}, "pid": PID}, ["section", "t"])
def kb_section_split(section: str, t: float, pid: str = "") -> dict:
    from app.core import beat_sections

    def fn(pr):
        s = _section(pr, section)
        r = beat_sections.split_section(pr["sections"], s["id"], float(t), float(pr.get("bpm") or 120.0))
        if not r["ok"]:
            raise ToolError("Bölünemedi: t bölümün içinde (bar sınırında) olmalı.")
        pr["sections"] = r["sections"]
        return r
    _, r = mutate(pid, "Bölüm bölündü", fn)
    return {"ok": True, "new_section_id": r["new_id"], "at": r["at"], "summary": f"Bölündü ({r['at']} sn)."}


@tool("kb_section_edge", "Bölüm sınırını taşır: edge='start' (baş) ya da 'end' (son) t saniyeye. Komşu bölümle ortak kenar "
      "birlikte kayar (boşluk/örtüşme olmaz), en kısa bölüm 1 ölçü, snap=true (varsayılan) ölçü başına yapıştırır; "
      "ilk bölümün başı 0'ın, son bölümün sonu şarkı sonunun dışına taşmaz.", {
          "section": {"type": "string", "description": "Bölüm kimliği ya da adı"},
          "edge": {"type": "string", "enum": ["start", "end"]}, "t": {"type": "number", "description": "Yeni kenar (sn)"},
          "snap": B_, "pid": PID}, ["section", "edge", "t"])
def kb_section_edge(section: str, edge: str, t: float, snap: bool = True, pid: str = "") -> dict:
    from app.core import beat_clips, beat_sections

    def fn(pr):
        s = _section(pr, section)
        end = max([beat_clips.track_end(tr.get("clips") or []) for tr in pr.get("tracks") or []] or [0.0])
        r = beat_sections.set_section_edge(pr["sections"], s["id"], str(edge), float(t), float(pr.get("bpm") or 120.0),
                                           float(pr.get("grid_offset") or 0.0), bool(snap), end if end > 0 else None)
        if not r["ok"]:
            raise ToolError({"bad_edge": "edge 'start' ya da 'end' olmalı.",
                             "no_room": "Kenarı taşıyacak yer yok (en kısa bölüm 1 ölçü)."}.get(r["error"], r["error"]))
        pr["sections"] = r["sections"]
        return r
    _, r = mutate(pid, "Bölüm kenarı", fn)
    return {"ok": True, "t": r["t"], "moved": r["moved"],
            "sections": [{"id": x.get("id"), "name": x.get("name"), "start": _r(x.get("start"), 3), "end": _r(x.get("end"), 3)}
                         for x in r["sections"]],
            "summary": f"Bölüm {'başı' if edge == 'start' else 'sonu'} {_r(r['t'], 2)} sn."}


@tool("kb_section_merge", "Bölümü bir öncekine katar.", {"section": S_, "pid": PID}, ["section"])
def kb_section_merge(section: str, pid: str = "") -> dict:
    from app.core import beat_sections

    def fn(pr):
        s = _section(pr, section)
        r = beat_sections.merge_section_prev(pr["sections"], s["id"])
        if not r["ok"]:
            raise ToolError("İlk bölümün öncesi yok." if r.get("error") == "first_section" else "Bölüm bulunamadı.")
        pr["sections"] = r["sections"]
        return r["kept_id"]
    _, kid = mutate(pid, "Bölüm birleştirildi", fn)
    return {"ok": True, "kept_id": kid, "summary": "Birleştirildi."}


@tool("kb_lyrics_set", "Söz metnini projeye yazar. METNİ DEĞİŞTİRMEZ: verilen metin harfiyen kaydedilir ([Nakarat] gibi "
      "başlıklar bölüme bağlanır). bars_per_line verilirse satır başına bar.", {
          "text": {"type": "string", "description": "Kullanıcının sözleri (olduğu gibi)"},
          "bars_per_line": {"type": "number", "description": "Satır başına bar (varsayılan 1)"}, "pid": PID}, ["text"])
def kb_lyrics_set(text: str, bars_per_line: float | None = None, pid: str = "") -> dict:
    from app.core import beat_lyrics
    raw = text if isinstance(text, str) else str(text)

    def fn(pr):
        pr["lyrics"] = raw
        lt = pr.setdefault("lyric_times", {"bars_per_line": 1, "anchors": []})
        if bars_per_line is not None and float(bars_per_line) > 0:
            lt["bars_per_line"] = float(bars_per_line)
    pr, _ = mutate(pid, "Claude: sözler güncellendi", fn)
    p = beat_lyrics.parse_lyrics(pr.get("lyrics") or "")
    sung = [x for x in p["lines"] if x["kind"] == "line"]
    return {"ok": True, "lines": len(sung), "blocks": len(p["blocks"]), "chars": len(raw),
            "summary": f"Sözler kaydedildi ({len(sung)} satır, metin değiştirilmedi)."}


@tool("kb_lyrics_analyze", "Söz analizi: satır başına hece, kafiye grupları, BPM'e göre bar süresi (metni değiştirmez).", {
    "text": {"type": "string", "description": "Boş = projedeki sözler"}, "pid": PID})
def kb_lyrics_analyze(text: str = "", pid: str = "") -> dict:
    try:
        pr = load(pid)
    except ToolError:
        if not text:
            raise
        pr = {}
    t = text or str(pr.get("lyrics") or "")
    bpm = float(pr.get("bpm") or 0.0)
    r = _bs().analyze_lyrics_bars(t, bpm)
    lines = [x for x in r["lines"] if x["kind"] == "line"]
    syl = [x["syllables"] for x in lines]
    return {"ok": True, "total_lines": r["total_lines"], "total_syllables": r["total_syllables"],
            "rhyme_groups": r["rhyme_groups"], "bar_seconds": round(240.0 / bpm, 3) if bpm else None,
            "lines": [{"n": x["n"], "text": x["text"], "syllables": x["syllables"], "rhyme": x["rhyme_group"]} for x in lines[:120]],
            "summary": (f"{r['total_lines']} satır, ort. {sum(syl) / len(syl):.1f} hece/satır, {r['rhyme_groups']} kafiye grubu."
                        if syl else "Söz yok.")}


@tool("kb_lyrics_start", "Sözlerin başlangıç işareti (sn). from_vocal=true: vokal kanalındaki ilk sesli an (yoksa ilk Verse). clear=true: kaldır.", {
    "t": {"type": "number", "description": "sn"}, "from_vocal": B_, "clear": B_, "pid": PID})
def kb_lyrics_start(t: float | None = None, from_vocal: bool = False, clear: bool = False, pid: str = "") -> dict:
    from app.core import beat_lyrics, beat_sections
    pr0 = load(pid)
    src = "elle"
    if clear:
        val = None
    elif from_vocal:
        r = beat_sections.find_lyric_start(pr0)
        if not r.get("ok"):
            raise ToolError("Bulunamadı: " + _err_text(r.get("error")))
        val, src = float(r["start"]), ("vokalden" if r.get("source") == "vocal" else "ilk Verse'ten")
    elif t is not None:
        val = beat_lyrics.lyric_start(t)
        if val is None:
            raise ToolError("t >= 0 olmalı.")
    else:
        raise ToolError("t, from_vocal ya da clear ver.")

    def fn(pr):
        lt = pr.setdefault("lyric_times", {"bars_per_line": 1, "anchors": []})
        if val is None:
            lt.pop("start", None)
        else:
            lt["start"] = beat_lyrics.lyric_start(val)
    mutate(pr0["id"], "Söz başlangıcı" if val is not None else "Söz başlangıcı kaldırıldı", fn)
    return {"ok": True, "start": val, "source": src,
            "summary": "Söz başlangıç işareti kaldırıldı." if val is None else f"Sözler {_r(val, 2)} sn'de başlıyor ({src})."}


def _settings():
    from app.core.settings import Settings
    return Settings()


@tool("kb_latency_get", "Kayıt gecikmesi: genel ayar, proje değeri, etkin değer ve kaynağı (ms).", {"pid": PID})
def kb_latency_get(pid: str = "") -> dict:
    bs = _bs()
    try:
        g = float(_settings().get("beat_latency_ms", 0.0) or 0.0)
    except Exception:
        g = 0.0
    bs.set_global_latency_getter(lambda: g)
    pr = load(pid)
    eff = bs.effective_latency(pr)
    return {"ok": True, "global_ms": g, "project_ms": float(pr.get("latency_ms") or 0.0), "effective_ms": eff["ms"],
            "source": eff["source"], "summary": f"Etkin gecikme {eff['ms']} ms ({'proje' if eff['source'] == 'project' else 'genel ayar'})."}


@tool("kb_latency_set", "Kayıt gecikmesini ayarlar (ms, -500..500; pozitif = kayıt o kadar erkene kaydırılır). scope: project "
      "(bu proje) ya da global (Kami ayarı; Kami açıksa Ayarlar'dan da doğrula).", {
          "ms": N_, "scope": {"type": "string", "enum": ["project", "global"]}, "pid": PID}, ["ms"])
def kb_latency_set(ms: float, scope: str = "project", pid: str = "") -> dict:
    v = max(-500.0, min(500.0, float(ms)))
    if scope == "global":
        st = _settings()
        st.set("beat_latency_ms", v)
        return {"ok": True, "global_ms": st.get("beat_latency_ms"), "summary": f"Genel gecikme {v:.1f} ms (yeni kayıtlara uygulanır)."}

    def fn(pr):
        pr["latency_ms"] = v
    mutate(pid, f"Proje gecikmesi {v:.1f} ms", fn)
    return {"ok": True, "project_ms": v, "summary": f"Proje gecikmesi {v:.1f} ms (0 = genel ayar kullanılır)."}


# ================================================================ "DINLEME" (sayisal geri bildirim)
@tool("kb_analyze_mix", "Miksi 'dinler' (sayılarla): master ve kanallar için entegre LUFS, kısa dönem tepe, gerçek tepe/"
      "clipping, RMS, 5 bant ton dengesi, stereo genişlik/korelasyon; bölüm bölüm LUFS, vokal/beat oranı (dB), 1-4 kHz "
      "maskeleme, vokal gürültü tabanı + 2-5 maddelik Türkçe yorum. Değişiklikten sonra tekrar çağırıp karşılaştır.", {
          "tracks": {"type": "boolean", "description": "Kanal kanal ölçüm de (varsayılan true)"}, "wait": WAIT, "pid": PID})
def kb_analyze_mix(tracks: bool = True, wait: float = JOB_WAIT, pid: str = "") -> dict:
    from app.core import beat_analysis
    pr = load(pid)

    def run():
        r = beat_analysis.analyze_mix(pr, bool(tracks))
        if not r.get("ok"):
            raise ToolError(_err_text(r.get("error")))
        r["summary"] = " ".join(r.get("comments") or [])
        return r
    return start_job("analyze", run, wait)


@tool("kb_analyze_track", "Tek kanalı ölçer (post-fader varsayılan): LUFS, tepe, clipping, gürültü tabanı, bantlar, stereo, bölüm bölüm seviye + yorum.", {
    "track": TRACK, "post_fader": B_, "wait": WAIT, "pid": PID}, ["track"])
def kb_analyze_track(track: str, post_fader: bool = True, wait: float = JOB_WAIT, pid: str = "") -> dict:
    from app.core import beat_analysis
    pr = load(pid)
    tid = _track(pr, track)["id"]

    def run():
        r = beat_analysis.analyze_track(pr, tid, bool(post_fader))
        if not r.get("ok"):
            raise ToolError(_err_text(r.get("error")))
        r["summary"] = " ".join(r.get("comments") or [])
        return r
    return start_job("analyze_track", run, wait)


@tool("kb_compare_takes", "Destedeki take'leri karşılaştırır: seviye, gürültü tabanı, SNR, clipping, hece başlangıçlarının beat "
      "ızgarasından (1/16) sapması (ms) ve take'ler arası tutarlılık -> puan + en iyi take. stack_id ya da destedeki bir clip_id ver.", {
          "track": TRACK, "stack_id": S_, "clip_id": CLIP, "wait": WAIT, "pid": PID})
def kb_compare_takes(track: str = "", stack_id: str = "", clip_id: str = "", wait: float = JOB_WAIT, pid: str = "") -> dict:
    from app.core import beat_analysis
    pr = load(pid)
    if clip_id:
        tr, c = _clip(pr, clip_id)
        if not c.get("stack_id"):
            raise ToolError("Bu klip bir destede değil.")
        stack_id = c["stack_id"]
    elif stack_id:
        tr = next((t for t in pr.get("tracks") or [] if any(c.get("stack_id") == stack_id for c in t.get("clips") or [])), None)
        if tr is None:
            raise ToolError(f"Deste bulunamadı: {stack_id}")
    else:
        tr = _track(pr, track, "vocal1")
        sids = [c["stack_id"] for c in tr.get("clips") or [] if c.get("stack_id")]
        if not sids:
            raise ToolError(f"{tr.get('name')} kanalında deste yok (kb_stack_list).")
        stack_id = sids[-1]

    def run():
        r = beat_analysis.compare_takes(pr, tr["id"], stack_id)
        if not r.get("ok"):
            raise ToolError(_err_text(r.get("error")))
        r["summary"] = " ".join(r.get("comments") or [])
        return r
    return start_job("takes", run, wait)


# ================================================================ CIKTI
def _preview_dir() -> Path:
    d = _bs().recordings_dir() / "_mcp_preview"
    d.mkdir(parents=True, exist_ok=True)
    return d


@tool("kb_preview", "Bölgeyi efektleriyle render edip kısa dosya yapar (master ya da tek kanal) — kullanıcıya 'şunu dinle' "
      "diyebilmek için yol döner. En fazla 120 sn.", {
          "start": {"type": "number", "description": "sn (varsayılan 0)"}, "dur": {"type": "number", "description": "sn (varsayılan 20)"},
          "track": {"type": "string", "description": "Boş = tüm miks"}, "format": {"type": "string", "enum": ["wav", "mp3"]},
          "wait": WAIT, "pid": PID})
def kb_preview(start: float = 0.0, dur: float = 20.0, track: str = "", format: str = "wav", wait: float = JOB_WAIT,
               pid: str = "") -> dict:
    import numpy as np
    from app.core import beat_mixbus
    pr = load(pid)
    t0 = max(0.0, float(start or 0.0))
    d = max(0.5, min(120.0, float(dur or 20.0)))
    tr = _track(pr, track) if track else None
    sr = 48000

    def run():
        info: dict[str, Any] = {}
        if tr is None:
            mix = _bs().mix_array(pr, sr, info)
            if mix is None:
                raise ToolError("Miks boş.")
            seg = mix[int(t0 * sr): int((t0 + d) * sr)]
        else:
            data = _bs().render_track_audio(tr, sr, {}, t0, t0 + d, info=info)
            seg = beat_mixbus.apply_fader(data, tr, sr, int(t0 * sr)) if len(data) else data
        if not len(seg):
            raise ToolError("Bu aralıkta ses yok.")
        seg = np.asarray(seg, dtype="float32")
        pk = float(np.max(np.abs(seg)))
        if pk > 0.999:
            seg = seg * (0.98 / pk)
        name = f"{pr['id']}_{'master' if tr is None else tr['id']}_{int(t0 * 1000)}_{int(d * 1000)}_{uuid.uuid4().hex[:4]}"
        out = _preview_dir() / f"{name}.{'mp3' if format == 'mp3' else 'wav'}"
        _bs()._write_wav_np(str(out), seg, sr)
        old = sorted(_preview_dir().glob("*.*"), key=lambda p: p.stat().st_mtime)
        for f in old[:-12]:
            f.unlink(missing_ok=True)
        return {"ok": True, "path": str(out), "start": t0, "dur": round(len(seg) / sr, 2),
                "target": "master" if tr is None else tr.get("name"), "fx_skipped": sorted(set(info.get("skipped") or [])),
                "summary": f"Önizleme hazır: {out}"}
    return start_job("preview", run, wait)


@tool("kb_bounce", "Final miks dosyası (tüm efektler, bus'lar, otomasyon; projenin master ayarı: hedef LUFS + gerçek tepe "
      "tavanı, referansa göre / ton). Lisans uyarılarını (raftan beat: ticari kullanım/kredi) döner.", {
          "target_lufs": {"type": "number", "description": "Boş = projenin master ayarı (kb_master; varsayılan -14). Sayı verilirse yalnız hedef LUFS onu ezer"},
          "path": {"type": "string", "description": "Çıktı yolu (.wav/.mp3; boş = Kami kayıt klasörü)"}, "wait": WAIT, "pid": PID})
def kb_bounce(target_lufs: float | None = None, path: str = "", wait: float = JOB_WAIT, pid: str = "") -> dict:
    pid_ = cur_pid(pid)
    out = ""
    if path:
        out = os.path.abspath(os.path.expanduser(str(path).strip().strip('"')))
        if not out.lower().endswith((".wav", ".mp3", ".flac")):
            raise ToolError("Çıktı .wav, .mp3 ya da .flac olmalı.")
        if not os.path.isdir(os.path.dirname(out)):
            raise ToolError(f"Klasör yok: {os.path.dirname(out)}")
    tl = None if target_lufs is None else max(-30.0, min(-6.0, float(target_lufs)))

    def run():
        holder: dict[str, Any] = {}

        def core(p_):
            r = _bs().bounce(p_, out_path=out, target_lufs=tl)
            holder.update(r)
            return r
        mutate_core(pid_, "Claude: bounce alındı", core)
        r = holder
        warn = [w.get("message") or str(w) for w in r.get("release_warnings") or [] if w.get("level") != "info"]
        return {"ok": True, "path": r.get("path"), "lufs": r.get("lufs"), "peak_db": r.get("peak_db"), "duration": r.get("duration"),
                "fx_skipped": r.get("fx_skipped") or [], "release_warnings": r.get("release_warnings") or [],
                "master": r.get("master"),
                "summary": f"Bounce: {r.get('path')} ({r.get('lufs')} LUFS, tepe {r.get('peak_db')} dBTP)"
                           + (". Uyarı: " + "; ".join(warn) if warn else ".")}
    return start_job("bounce", run, wait)


# ================================================================ B5a: MASTER + CIKTILAR + BUS FX
@tool("kb_platforms", "Yayın platformlarının ses seviyesi hedefleri (LUFS, gerçek tepe tavanı) ve her seçimin tek cümle "
      "anlamı; master ton seçenekleri. kb_master preset'i buradaki id'lerden biri olmalı.", {})
def kb_platforms() -> dict:
    from app.core import beat_master
    rows = beat_master.platforms_table()
    return {"ok": True, "platforms": [{k: r.get(k) for k in ("id", "name", "lufs", "tp", "desc", "warn") if r.get(k) is not None}
                                      for r in rows],
            "tones": [{"id": k, "name": v["name"], "desc": v["desc"]} for k, v in beat_master.TONES.items()],
            "modes": {"platform": "Yalnız seviye (LUFS hedefi + tepe tavanı)",
                      "reference": "Referans şarkının ton dengesine benzet (Matchering mantığı) + seviye",
                      "style": "Referanssız: ton (sıcak/parlak/vuruş) + glue + genişlik + seviye"},
            "summary": "Spotify/YouTube/Tidal/Amazon/Deezer/TikTok ≈ -14 LUFS, Apple Music ≈ -16 LUFS, tepe -1 dBTP. "
                       "Daha yüksek master platformlarda kısılır; tek kazancın dinamik kaybıdır."}


@tool("kb_master", "Master ayarı: göster (alan vermeden) ya da değiştir. preset = platform (kb_platforms: genel, spotify, "
      "youtube, apple, tidal, amazon, deezer, tiktok, yuksek, ozel). mode: platform (yalnız seviye) / reference (referansa "
      "göre: 'şu şarkıya benzet'; ref_path ya da projenin A/B referansı) / style (ton + glue + genişlik). amount 0-100 "
      "referans eşleme gücü; level: platform (varsayılan; platform hedefine) / reference (referans kadar yüksek). "
      "tone: notr/sicak/parlak/vurus. glue 0-100 (hafif bus kompresörü, ~3 dB'e kadar). width 0-100 (50 = değişmez; "
      "bas her zaman mono). bypass: renk adımlarını kapat (seviye + sınırlayıcı kalır). Bounce ve çıktılar bunu kullanır.", {
          "preset": S_, "target_lufs": {"type": "number", "description": "Yalnız preset='ozel' iken (-30..-6)"},
          "ceiling_db": {"type": "number", "description": "Gerçek tepe tavanı dBTP (platformunkinden yüksek olamaz; ör. -2)"},
          "mode": {"type": "string", "enum": ["platform", "reference", "style"]},
          "ref_path": {"type": "string", "description": "Referans ses dosyası (boş bırakılırsa projenin A/B referansı)"},
          "ref_start": N_, "amount": N_, "tone": {"type": "string", "enum": ["notr", "sicak", "parlak", "vurus"]},
          "glue": N_, "width": N_, "level": {"type": "string", "enum": ["platform", "reference"]}, "bypass": B_,
          "reset": {"type": "boolean", "description": "Varsayılana dön (Genel -14 / -1, platform modu)"}, "pid": PID})
def kb_master(preset: str | None = None, target_lufs: float | None = None, ceiling_db: float | None = None,
              mode: str | None = None, ref_path: str | None = None, ref_start: float | None = None,
              amount: float | None = None, tone: str | None = None, glue: float | None = None, width: float | None = None,
              level: str | None = None, bypass: bool | None = None, reset: bool = False, pid: str = "") -> dict:
    from app.core import beat_master
    given = {k: v for k, v in dict(preset=preset, target_lufs=target_lufs, ceiling_db=ceiling_db, mode=mode,
                                   ref_path=ref_path, ref_start=ref_start, amount=amount, tone=tone, glue=glue, width=width,
                                   level=level, bypass=bypass).items() if v is not None}
    if preset is not None and beat_master.platform(preset) is None:
        raise ToolError(f"Bilinmeyen preset: {preset}. Seçenekler: " + ", ".join(p["id"] for p in beat_master.PLATFORMS))
    if ref_path:
        given["ref_path"] = _audio_path(ref_path)
    if target_lufs is not None and preset is None:
        given["preset"] = "ozel"
    if not given and not reset:
        pr = load(pid)
        c = beat_master.normalize(pr.get("master"))
        rp, _ = beat_master.resolve_ref(c, pr)
        return {"ok": True, "settings": c, "reference": rp, "summary": beat_master.describe(c),
                "advice": beat_master.advice(c)}

    def fn(pr):
        cur = {} if reset else beat_master.normalize(pr.get("master"))
        if "preset" in given and given["preset"] != "ozel" and "ceiling_db" not in given:
            cur.pop("ceiling_db", None)              # yeni platformun tavani
        extra = {"target_set": True} if "preset" in given else {}     # B6b: hedef bilerek secildi ('genel' dahil)
        c = beat_master.normalize({**cur, **given, **extra})
        if c["mode"] == "reference":
            rp, _ = beat_master.resolve_ref(c, pr)
            if not rp or not os.path.isfile(rp):
                raise ToolError("Referansa göre master için referans dosyası gerekli: ref_path ver ya da kb_reference_set.")
        pr["master"] = c
        return c
    _, c = mutate(pid, "Master ayarı", fn)
    return {"ok": True, "settings": c, "summary": beat_master.describe(c), "advice": beat_master.advice(c)}


@tool("kb_master_report", "Master'lı tam miksi ölçer (master ayarıyla, bounce ile aynı yol): entegre LUFS, gerçek tepe, LRA "
      "(dinamik aralık), PLR, her platform için tahmin ('Spotify 0.8 dB kısar'); referans modunda referansla bant farkı "
      "önce/sonra. preview=true: dinlemek için seviye eşitlenmiş kısa A/B dosyaları (master'sız / master'lı / referans).", {
          "preview": B_, "start": {"type": "number", "description": "Önizleme başlangıcı sn (boş/negatif = en yüksek 20 sn)"},
          "dur": N_, "wait": WAIT, "pid": PID})
def kb_master_report(preview: bool = False, start: float | None = None, dur: float = 20.0, wait: float = JOB_WAIT,
                     pid: str = "") -> dict:
    from app.core import beat_master
    pr = load(pid)

    def run():
        try:
            if preview:
                r = beat_master.preview(pr, -1.0 if start is None else float(start), float(dur or 20.0))
                rep = r.pop("report")
                files = {k: r.get(k) for k in ("master_path", "raw_path", "ref_path") if r.get(k)}
                extra = {"preview": {**files, "start": r.get("start"), "dur": r.get("dur"),
                                     "raw_gain_db": r.get("raw_gain_db"), "ref_gain_db": r.get("ref_gain_db")}}
            else:
                full = beat_master.render_full(pr)
                rep = beat_master.report(full["mst"], 48000, pr.get("master"), full.get("full_plan") or full.get("plan"))
                extra = {}
        except ValueError as exc:
            raise ToolError(_err_text(str(exc)))
        lines = [f"{rep['lufs']} LUFS, gerçek tepe {rep['true_peak_db']} dBTP, LRA {rep['lra']} LU, PLR {rep['plr']} dB."]
        lines += [p["text"] for p in rep["platforms"]]
        ref = rep.get("reference")
        if ref:
            lines.append("Referansa göre önce: " + "; ".join(n["text"] for n in ref["before"][:3]))
            lines.append("Sonra: " + "; ".join(n["text"] for n in ref["after"][:3]))
        return {"ok": True, **rep, **extra, "summary": " ".join(lines)}
    return start_job("master", run, wait)


_EXPORT_KINDS = ["full", "instrumental", "acapella", "live", "stems", "clip"]


@tool("kb_export", "Çıktıları üretir (arka planda; uzun sürerse job_id → kb_job_status). kinds: full (tam şarkı, master'lı), "
      "instrumental (vokal kanalları kapalı), acapella (yalnız vokaller; acapella_dry=true kuru), live (TV track: beat + back/"
      "adlib/double, ana vokal kapalı; live_mute ile kapanacak kanalları değiştir), stems (her kanal + bus ayrı, master'sız), "
      "clip (TikTok/Reels kesiti: Nakarat ya da en yüksek bölüm, bar'a hizalı, fade'li). Alternatif sürümler tam şarkının "
      "master kazancını aynen alır (seviyeler tutarlı). format: wav24 (varsayılan) / wav16 / flac / mp3 / m4a. "
      "folder boş = Müzik\\Kami Beat\\<proje adı>.", {
          "kinds": {"type": "array", "items": {"type": "string", "enum": _EXPORT_KINDS}},
          "format": {"type": "string", "enum": ["wav24", "wav16", "flac", "mp3", "m4a"]},
          "folder": S_, "acapella_dry": B_,
          "live_mute": {"type": "array", "items": {"type": "string"}, "description": "Canlı sürümde kapanacak kanal kimlikleri"},
          "clip_length": {"type": "integer", "enum": [15, 30, 60]}, "clip_section": {"type": "string", "description": "Bölüm adı/kimliği (boş = Nakarat ya da en yüksek)"},
          "clip_format": {"type": "string", "enum": ["m4a", "mp3", "wav24", "wav16", "flac"]},
          "stems_zip": B_, "artist": S_, "wait": WAIT, "pid": PID})
def kb_export(kinds: list[str] | None = None, format: str = "wav24", folder: str = "", acapella_dry: bool = False,
              live_mute: list[str] | None = None, clip_length: int = 30, clip_section: str = "", clip_format: str = "m4a",
              stems_zip: bool = False, artist: str = "", wait: float = JOB_WAIT, pid: str = "") -> dict:
    from app.core import beat_exports
    pr = load(pid)
    ks = [k for k in (kinds or ["full"]) if k in _EXPORT_KINDS]
    if not ks:
        raise ToolError("kinds boş ya da geçersiz: " + ", ".join(_EXPORT_KINDS))
    fd = ""
    if folder:
        fd = os.path.abspath(os.path.expanduser(str(folder).strip().strip('"')))
    if live_mute is not None:
        ids = {str(t.get("id")) for t in pr.get("tracks") or []}
        bad = [x for x in live_mute if str(x) not in ids]
        if bad:
            live_mute = [str(_track(pr, x)["id"]) for x in live_mute]     # ad verilmisse kimlige cevir (yoksa hata)
    st = {"progress": 0.0, "text": ""}
    opts = {"kinds": ks, "format": format, "folder": fd, "acapella_dry": acapella_dry, "live_mute": live_mute,
            "clip": {"length": clip_length, "section": clip_section, "format": clip_format}, "stems_zip": stems_zip,
            "artist": artist}

    def run():
        def prog(f, t):
            st.update(progress=round(f, 3), text=t)
        r = beat_exports.run(pr, opts, prog)
        if not r.get("ok"):
            raise ToolError(_err_text(r.get("error")))
        lines = [f"{x['name']} ({x['lufs']} LUFS, tepe {x['peak_db']} dBTP)" for x in r["files"] if x.get("lufs") is not None]
        return {**r, "summary": r["summary"] + (": " + "; ".join(lines[:8]) if lines else "")
                + (" Uyarı: " + " ".join(r["warnings"]) if r.get("warnings") else "")}
    return start_job("export", run, wait, progress=lambda: dict(st))


_BUS_DONE = {"add": "Eklendi", "remove": "Kaldırıldı", "preset": "Önayar kuruldu", "set": "Ayarlandı"}


@tool("kb_bus_fx", "Bus'lar (reverb/delay send dönüşleri): action = list | add (yeni bus, en fazla 4; preset ile) | remove | "
      "set (ad, ses dB, mute, solo) | preset (zinciri önayarla kur: kisa_oda, buyuk_salon, plate, delay_14, delay_18d, slap; "
      "kuruluysa Supermassive/MDelay) | fx_add | fx_remove | fx_move | fx_bypass | fx_set (param + value). Bus'a send: kb_track_set.", {
          "action": {"type": "string", "enum": ["list", "add", "remove", "set", "preset", "fx_add", "fx_remove", "fx_move",
                                                "fx_bypass", "fx_set"]},
          "bus": {"type": "string", "description": "Bus kimliği ya da adı (ör. 'reverb', 'delay', 'bus3')"},
          "name": S_, "preset": S_, "volume_db": N_, "mute": B_, "solo": B_, "fx": FX_T,
          "index": {"type": "integer"}, "to": {"type": "integer"}, "bypass": B_, "param": S_,
          "value": {"type": "string", "description": "fx_set: fiziksel değer (sayı da gönderilebilir)"},
          "use_vst": B_, "pid": PID}, ["action"])
def kb_bus_fx(action: str, bus: str = "", name: str = "", preset: str = "", volume_db: float | None = None,
              mute: bool | None = None, solo: bool | None = None, fx: dict[str, Any] | None = None, index: int | None = None,
              to: int | None = None, bypass: bool = True, param: str = "", value: Any = None, use_vst: bool = True,
              pid: str = "") -> dict:
    from app.core import beat_mixbus

    def view(pr):
        bs = beat_mixbus.normalize_buses(pr.get("buses"))
        return [{"id": b["id"], "name": b["name"], "volume_db": b["volume_db"], "mute": b["mute"], "solo": bool(b.get("solo")),
                 "fx": _fx_view(b["fx"]), "senders": [t.get("id") for t in pr.get("tracks") or []
                                                       if b["id"] in (t.get("sends") or {})]} for b in bs]
    if action == "list":
        pr = load(pid)
        v = view(pr)
        return {"ok": True, "buses": v, "presets": [{k: p[k] for k in ("id", "name", "desc")} for p in beat_mixbus.BUS_PRESETS],
                "summary": "; ".join(f"{b['name']} ({b['id']}): {b['volume_db']:+.1f} dB, {_fx_brief(b['fx'])}" for b in v) or "Bus yok."}
    if action in ("fx_add", "fx_remove", "fx_move", "fx_bypass", "fx_set"):
        if not bus:
            raise ToolError("bus ver.")
        if action == "fx_add":
            return kb_fx_add(fx=fx, index=index, bus=bus, pid=pid)
        if index is None and action != "fx_set":
            raise ToolError("index ver (kb_bus_fx action=list).")
        if action == "fx_remove":
            return kb_fx_remove(index=int(index), bus=bus, pid=pid)
        if action == "fx_move":
            if to is None:
                raise ToolError("to ver.")
            return kb_fx_move(index=int(index), to=int(to), bus=bus, pid=pid)
        if action == "fx_bypass":
            return kb_fx_bypass(index=int(index), bypass=bypass, bus=bus, pid=pid)
        return kb_fx_set_param(param=param, value=value, index=index, bus=bus, pid=pid)
    res: dict[str, Any] = {}
    if action in ("add", "preset"):
        pr0 = load(pid)
        if preset:
            try:
                res = beat_mixbus.bus_preset_fx(preset, _plugins() if use_vst else [], float(pr0.get("bpm") or 120.0), use_vst)
            except KeyError:
                raise ToolError("Bilinmeyen bus önayarı: " + preset + ". Seçenekler: " +
                                ", ".join(p["id"] for p in beat_mixbus.BUS_PRESETS))
        elif action == "preset":
            raise ToolError("preset ver.")

    def fn(pr):
        pr["buses"] = beat_mixbus.normalize_buses(pr.get("buses"))
        pr.pop("buses_auto", None)
        if action == "add":
            if len(pr["buses"]) >= beat_mixbus.MAX_BUSES:
                raise ToolError(f"En fazla {beat_mixbus.MAX_BUSES} bus.")
            bid = beat_mixbus.new_bus_id(pr["buses"])
            b = {"id": bid, "name": (name or res.get("name") or f"Bus {len(pr['buses']) + 1}")[:32],
                 "fx": res.get("fx") or [], "volume_db": float(volume_db or 0.0), "mute": False}
            if res.get("engine"):
                b["engine"] = res["engine"]
            pr["buses"].append(b)
            return b
        b, _, _ = _fx_owner(pr, "", "", bus)
        if action == "remove":
            pr["buses"] = [x for x in pr["buses"] if x["id"] != b["id"]]
            for t in pr.get("tracks") or []:
                if isinstance(t.get("sends"), dict):
                    t["sends"].pop(b["id"], None)
                if isinstance(t.get("throws"), list):
                    t["throws"] = [x for x in t["throws"] if not (isinstance(x, dict) and x.get("bus") == b["id"])]
            return b
        if action == "preset":
            b["fx"] = res["fx"]
            b["engine"] = res.get("engine") or "builtin"
            if name:
                b["name"] = name[:32]
            return b
        if action == "set":
            if name:
                b["name"] = name[:32]
            if volume_db is not None:
                b["volume_db"] = max(-60.0, min(12.0, float(volume_db)))
            if mute is not None:
                b["mute"] = bool(mute)
            if solo is not None:
                if solo:
                    b["solo"] = True
                else:
                    b.pop("solo", None)
            return b
        raise ToolError(f"Bilinmeyen action: {action}")
    pr, b = mutate(pid, {"add": "Bus eklendi", "remove": "Bus kaldırıldı", "preset": "Bus önayarı",
                         "set": "Bus ayarı"}.get(action, "Bus"), fn)
    return {"ok": True, "bus": b["id"], "buses": view(pr),
            "summary": _BUS_DONE.get(action, "") + f": {b['name']} ({b['id']}) — {_fx_brief(b.get('fx'))}"
                       + (f" [{res.get('engine')}]" if res.get("engine") else "")}


# ================================================================ B5b: BU SARKIDAKI VOKAL GIBI + SURUMLER + BULUT YEDEGI
_VREF: dict[tuple, dict[str, Any]] = {}
_VREF_CANCEL: dict[str, threading.Event] = {}


def _vref_brief(res: dict[str, Any]) -> dict[str, Any]:
    plan = res.get("plan") or {}
    t = plan.get("targets") or {}
    return {"ref": res.get("ref_name"), "mode": res.get("mode"), "reliable": res.get("reliable"),
            "warning": res.get("warning", ""), "comparison": (res.get("compare") or {}).get("lines") or [],
            "metrics": [{k: r.get(k) for k in ("name", "ref", "you", "diff", "word", "dir", "conf")}
                        for r in (res.get("compare") or {}).get("rows") or []],
            "preset_name": plan.get("name"), "chain": _fx_brief(plan.get("fx")), "sends": plan.get("sends") or {},
            "bus_presets": {k: v.get("name") for k, v in (plan.get("bus") or {}).items()},
            "targets": {k: t.get(k) for k in ("comp_gr", "comp_ratio", "deess_db", "sat_drive", "tune", "double",
                                              "reverb", "delay") if k in t},
            "eq_max_db": max([abs(v) for _, v in t.get("eq_curve") or []] or [0.0]),
            "verify": (plan.get("report") or {}).get("lines") or [], "engine": plan.get("engine"),
            "rounds": len(plan.get("rounds") or [])}


@tool("kb_vocal_like", "'Bu şarkıdaki vokal gibi': referans şarkının vokalini ayırır (UVR; yoksa tam miks üzerinden kaba "
      "tahmin), parlaklık / yoğunluk / yankı / delay / doygunluk / ton düzeltme / double ölçer, kanaldaki vokali "
      "karşılaştırır ve benzer zincir kurar ('Referans: <şarkı>' önayarı; EQ en çok ±8 dB, seviye eşlemeli), önce/sonra "
      "doğrular. action: analyze (yalnız öneri, projeye yazmaz) / apply (kanala uygular, tek geri al; bus önayarı da "
      "seçilir) / cancel (job_id). Uzun sürebilir: bitmezse job_id döner (kb_job_status). 'Vokalimi şu şarkıdaki gibi "
      "yap' isteği: action=apply.", {
          "ref": {"type": "string", "description": "Referans ses dosyası (boş: projenin A/B referansı)"},
          "track": TRACK, "action": {"type": "string", "enum": ["analyze", "apply", "cancel"]},
          "amount": {"type": "number", "description": "0-100: farkın ne kadarı kapatılsın (varsayılan 100)"},
          "use_vst": B_, "set_buses": {"type": "boolean", "description": "Reverb/Delay bus zincirini referansın yankı "
                                                                          "türüne çevir (varsayılan true)"},
          "open_double": {"type": "boolean", "description": "Referansta double varsa boş Double katman kanalı aç"},
          "job_id": S_, "wait": WAIT, "pid": PID})
def kb_vocal_like(ref: str = "", track: str = "vocal1", action: str = "analyze", amount: float = 100.0,
                  use_vst: bool = True, set_buses: bool = True, open_double: bool = False, job_id: str = "",
                  wait: float = JOB_WAIT, pid: str = "") -> dict:
    from app.core import beat_vocalref, beat_vstmap
    if action == "cancel":
        ev = _VREF_CANCEL.get(str(job_id or ""))
        if ev is None:
            raise ToolError("Bu kimlikte süren vokal analizi yok.")
        ev.set()
        return {"ok": True, "summary": "İptal istendi."}
    pr = load(pid)
    tr = _track(pr, track, "vocal1")
    tid, pid_ = tr["id"], pr["id"]
    refp = _audio_path(ref) if str(ref or "").strip() else beat_vocalref.project_ref(pr)
    if not refp:
        raise ToolError("Referans şarkı yok: ref ile dosya ver ya da kb_reference_set ile projeye ekle.")
    amt = max(0.0, min(100.0, float(amount if amount is not None else 100.0)))
    ev = threading.Event()
    holder: dict[str, Any] = {"pct": 0, "text": "Başlıyor…"}

    def prog(f, text=""):
        holder["pct"] = int(round(float(f) * 100))
        if text:
            holder["text"] = text

    def get_res():
        key = (pid_, tid, refp, amt)
        hit = _VREF.get(key)
        if hit is not None:
            return hit
        p2 = load(pid_)
        t2 = _track(p2, tid)
        try:
            lvl = _bs().track_level(t2)
            lvl = lvl if lvl.get("ok") else None
        except Exception:
            lvl = None
        res = beat_vocalref.analyze(p2, tid, refp, amt, _plugins(), bool(use_vst), lvl, beat_vstmap.project_key(p2),
                                    prog, ev)
        if not res.get("ok"):
            err = res.get("error")
            msg = {"no_clips": "Kanalda klip yok.", "no_vocal": "Kanalda vokal bulunamadı.",
                   "cancelled": "İptal edildi.", "no_reference": "Referans şarkı yok."}.get(err, _err_text(err))
            raise ToolError(msg + (" " + res["hint"] if res.get("hint") else ""))
        if len(_VREF) > 16:
            _VREF.clear()
        _VREF[key] = res
        return res

    def run():
        res = get_res()
        out = {"ok": True, **_vref_brief(res)}
        if action != "apply":
            out["summary"] = res.get("summary") or ""
            return out
        sv = beat_vocalref.save_preset(res)
        pres = (sv.get("preset") or {}).get("id", "")

        def fn(p):
            return beat_vocalref.apply_plan(p, tid, res, pres, bool(set_buses), bool(open_double))
        _, done = mutate(pid_, f"Claude: {res['plan']['name']} uygulandı", fn)
        out.update(applied=done["done"], preset_id=pres,
                   summary=" · ".join(done["done"]) + ". " + " ".join(((res["plan"].get("report") or {}).get("lines") or [])[:1]))
        return out
    r = start_job("vocal_like", run, wait, progress=lambda: dict(holder))
    if r.get("job_id"):
        _VREF_CANCEL[r["job_id"]] = ev
    return r


@tool("kb_vocal_compare", "Referans şarkının vokali ile kanaldaki vokalin parmak izi karşılaştırması (parlaklık, gövde, "
      "çamur, hava, sibilans, yoğunluk, yankı + sınıf, delay notası, doygunluk, ton düzeltme, genişlik; her biri güvenle). "
      "Mevcut zincir varsa onunla da karşılaştırır. Projeye yazmaz.", {
          "ref": {"type": "string", "description": "Referans ses dosyası (boş: projenin A/B referansı)"},
          "track": TRACK, "wait": WAIT, "pid": PID})
def kb_vocal_compare(ref: str = "", track: str = "vocal1", wait: float = JOB_WAIT, pid: str = "") -> dict:
    from app.core import beat_vocalref
    pr = load(pid)
    tr = _track(pr, track, "vocal1")
    refp = _audio_path(ref) if str(ref or "").strip() else beat_vocalref.project_ref(pr)
    if not refp:
        raise ToolError("Referans şarkı yok: ref ile dosya ver ya da kb_reference_set ile projeye ekle.")
    bpm = float(pr.get("bpm") or 0.0)

    def run():
        rf = beat_vocalref.ref_fingerprint(refp, bpm)
        if not rf.get("ok"):
            raise ToolError(_err_text(rf.get("error")))
        xd = beat_vocalref.excerpt_active(beat_vocalref.track_audio(tr, False), beat_vocalref.SR, beat_vocalref.MAX_ANALYZE_S)
        dry = beat_vocalref.fingerprint(xd, beat_vocalref.SR, bpm)
        if dry.get("error"):
            raise ToolError("Kanalda vokal bulunamadı.")
        c = beat_vocalref.compare(rf["fp"], dry)
        out = {"ok": True, "ref": beat_vocalref.song_name(refp), "mode": rf["mode"],
               "rows": [{k: r.get(k) for k in ("name", "ref", "you", "diff", "word", "dir", "conf")} for r in c["rows"]],
               "lines": c["lines"], "distance": c["distance"], "tone_db": c["tone_db"],
               "reverb": {"ref": rf["fp"].get("rev_class"), "you": dry.get("rev_class"), "rt_ref": rf["fp"].get("rt_s")},
               "delay": {"ref": rf["fp"].get("delay"), "you": dry.get("delay")},
               "tune": {"ref": rf["fp"].get("tune_class"), "you": dry.get("tune_class")}}
        if tr.get("fx") or tr.get("sends"):
            xc = beat_vocalref.excerpt_active(beat_vocalref.track_audio(tr, True), beat_vocalref.SR, beat_vocalref.MAX_ANALYZE_S)
            cc = beat_vocalref.compare(rf["fp"], beat_vocalref.fingerprint(xc, beat_vocalref.SR, bpm), "mevcut zincirinden")
            out["current_chain"] = cc["lines"]
        if rf["mode"] == "mix":
            out["warning"] = "UVR yok: kaba tahmin (tam miks). " + beat_vocalref.uvr_status()["hint"]
        out["summary"] = " ".join(c["lines"][:4]) or "Belirgin fark yok."
        return out
    return start_job("vocal_compare", run, wait)


@tool("kb_versions", "Proje sürüm geçmişi. action: list / save (name: 'Mix v1'; adlı sürümler hiç silinmez) / compare "
      "(version ↔ other; other boş = şimdiki: kanal, klip, efekt, seviye, bölüm, master, söz zamanlaması, tune, comp, "
      "throws farkları) / restore (sürüme dön; önce şimdiki durum saklanır, kb_undo ile geri alınır) / copy (sürümden "
      "yeni proje) / listen (sürüm ve şimdiki master'lı, seviye eşit A/B dosyaları). version: kimlik, ad, 'son', "
      "'önceki' ya da 'dün' (dünden kalan en yeni). 'Dünkü sürüme dön': action=restore, version='dün'.", {
          "action": {"type": "string", "enum": ["list", "save", "compare", "restore", "copy", "listen"]},
          "version": S_, "other": S_, "name": S_, "start": N_, "dur": N_, "limit": {"type": "integer"},
          "wait": WAIT, "pid": PID})
def kb_versions(action: str = "list", version: str = "", other: str = "", name: str = "", start: float = 0.0,
                dur: float = 30.0, limit: int = 20, wait: float = JOB_WAIT, pid: str = "") -> dict:
    from app.core import beat_versions as BV
    pid_ = cur_pid(pid)
    if action == "list":
        items = BV.list_versions(pid_)[: max(1, int(limit or 20))]
        return {"ok": True, "versions": [{k: e.get(k) for k in ("id", "name", "when", "source_label", "summary", "named")}
                                         for e in items],
                "summary": f"{len(items)} sürüm" + (f"; en yeni: {items[0]['name']} ({items[0]['when']})" if items else "")}
    if action == "save":
        r = BV.save(pid_, str(name or ""), "manual")
        if not r.get("ok"):
            raise ToolError(_err_text(r.get("error")))
        return {"ok": True, "version": r["version"]["id"], "name": r["version"]["name"],
                "summary": f"Sürüm kaydedildi: {r['version']['name']} ({r['version']['summary']})."}
    e = BV.find(pid_, str(version or "son"))
    if e is None:
        raise ToolError(f"Sürüm bulunamadı: {version or 'son'}. kb_versions action=list ile bak.")
    if action == "compare":
        r = BV.compare(pid_, e["id"], str(other or "current"))
        if not r.get("ok"):
            raise ToolError("Karşılaştırılacak sürüm bulunamadı.")
        return {"ok": True, "from": r["from"], "to": r["to"], "lines": r["lines"], "same": r["same"],
                "summary": f"{r['from']} → {r['to']}: " + " · ".join(r["lines"][:5])}
    if action == "restore":
        _busy(pid_, True, "sürüme dön")
        try:
            r = BV.restore(pid_, e["id"])
        finally:
            _busy(pid_, False)
        if not r.get("ok"):
            raise ToolError(_err_text(r.get("error")))
        return {"ok": True, "restored": e["name"], "rev": r["rev"],
                "summary": f"'{e['name']}' sürümüne dönüldü ({e['when'] if 'when' in e else ''}). Önceki durum "
                           f"'Geri yüklemeden önce' sürümü olarak saklandı; kb_undo ile geri alınır."}
    if action == "copy":
        r = BV.copy_as_new(pid_, e["id"], str(name or ""))
        if not r.get("ok"):
            raise ToolError(_err_text(r.get("error")))
        set_current(r["pid"], "mcp")
        return {"ok": True, "pid": r["pid"], "name": r["name"], "summary": f"Yeni proje açıldı: {r['name']} ({r['pid']})."}
    if action == "listen":
        def run():
            r = BV.listen(pid_, e["id"], float(start or 0.0), float(dur or 30.0))
            if not r.get("ok"):
                raise ToolError(_err_text(r.get("error")))
            r["summary"] = f"A/B hazır: sürüm {r['version']} · şimdiki {r['current']} (ikisi de {r['matched_lufs']} LUFS)."
            return r
        return start_job("version_listen", run, wait)
    raise ToolError(f"Bilinmeyen işlem: {action}")


@tool("kb_backup", "Bulut (Google Drive eşitleme klasörü) yedeği. action: status (klasör bulundu mu, otomatik ayarlar) / now "
      "(şimdi yedekle: proje + sürüm geçmişi + kullanılan tüm sesler; aynı ses bir kez) / list / restore (path: .kbeatpack "
      "ya da 'son'; mode new = yeni proje, overwrite = bu projenin üzerine, önce sürüm) / set (cloud_dir, auto_bounce, "
      "auto_daily, keep). Ayarlar ve token'lar pakete girmez. 'Bu projeyi Drive'a yedekle': action=now.", {
          "action": {"type": "string", "enum": ["status", "now", "list", "restore", "set"]},
          "path": S_, "mode": {"type": "string", "enum": ["new", "overwrite"]},
          "cloud_dir": S_, "auto_bounce": B_, "auto_daily": B_, "keep": {"type": "integer"}, "wait": WAIT, "pid": PID})
def kb_backup(action: str = "status", path: str = "", mode: str = "new", cloud_dir: str | None = None,
              auto_bounce: bool | None = None, auto_daily: bool | None = None, keep: int | None = None,
              wait: float = JOB_WAIT, pid: str = "") -> dict:
    from app.core import beat_cloud as C
    st_obj = _settings()
    if action == "set":
        try:
            if cloud_dir is not None:
                d = str(cloud_dir or "").strip()
                if d and not os.path.isdir(d):
                    raise ToolError(f"Klasör yok: {d}")
                st_obj.set("beat_cloud_dir", d)
            if auto_bounce is not None:
                st_obj.set("beat_cloud_auto_bounce", bool(auto_bounce))
            if auto_daily is not None:
                st_obj.set("beat_cloud_auto_daily", bool(auto_daily))
            if keep is not None:
                st_obj.set("beat_cloud_keep", int(keep))
        except (KeyError, ValueError, TypeError) as exc:
            raise ToolError(f"Ayar kaydedilemedi: {exc}")
        action = "status"
    if action == "status":
        s = C.status(st_obj)
        return {"ok": True, "found": s["ok"], "dir": s["dir"], "source": s["source"], "auto_bounce": s["auto_bounce"],
                "auto_daily": s["auto_daily"], "keep": s["keep"],
                "candidates": [c["path"] for c in s["candidates"]], "others": [c["path"] for c in s["others"]],
                "summary": s["message"]}
    if action == "list":
        nm = ""
        try:
            nm = load(pid).get("name") or ""
        except ToolError:
            nm = ""
        r = C.list_backups(None, nm, st_obj)
        return {"ok": True, "dir": r["dir"], "backups": [{k: b[k] for k in ("path", "when", "project", "files", "reason")}
                                                         for b in r["backups"][:20]],
                "summary": f"{len(r['backups'])} yedek" + (f"; en yeni {r['backups'][0]['when']}" if r["backups"] else "")}
    if action == "now":
        pid_ = cur_pid(pid)

        def run():
            r = C.backup_now(pid_, settings=st_obj)
            if not r.get("ok"):
                raise ToolError(r.get("message") or _err_text(r.get("error")))
            return {k: r[k] for k in ("ok", "path", "files", "assets_new", "assets_reused", "bytes_copied", "missing",
                                      "summary")}
        return start_job("backup", run, wait)
    if action == "restore":
        pack = str(path or "").strip()
        if pack in ("", "son", "last"):
            nm = load(pid).get("name") or ""
            items = C.list_backups(None, nm, st_obj)["backups"]
            if not items:
                raise ToolError("Bu projenin bulut yedeği yok (kb_backup action=list).")
            pack = items[0]["path"]
        if not os.path.isfile(pack):
            raise ToolError(f"Yedek paketi bulunamadı: {pack}")
        if mode == "overwrite":
            holder: dict[str, Any] = {}

            def core(p_):
                r = C.restore(pack, "overwrite", p_)
                holder.update(r)
                return r
            mutate_core(pid, "Claude: buluttan geri yüklendi", core)
            return {"ok": True, "pid": holder.get("pid"), "missing": holder.get("missing") or [],
                    "summary": holder.get("summary", "") + " (önceki durum sürüm olarak saklandı; kb_undo ile geri alınır)."}

        def run():
            r = C.restore(pack, "new")
            if not r.get("ok"):
                raise ToolError(_err_text(r.get("error")))
            set_current(r["pid"], "mcp")
            return {k: r[k] for k in ("ok", "pid", "name", "dir", "files", "missing", "versions", "summary")}
        return start_job("restore", run, wait)
    raise ToolError(f"Bilinmeyen işlem: {action}")


# ================================================================ B6b: BEAT TON/TEMPO + YAPIMCI ETIKETI + SARKIYI BITIR
_B6B_CANCEL: dict[str, threading.Event] = {}


def _bp():
    from app.core import beat_beatproc
    return beat_beatproc


def _bp_call(fn: Callable[[], Any]) -> Any:
    BP = _bp()
    try:
        return fn()
    except BP.ProcError as exc:
        raise ToolError(exc.msg + (f" {exc.extra.get('hint')}" if exc.extra.get("hint") and exc.code != "uvr_missing" else ""))
    except BP.Cancelled:
        raise ToolError("İptal edildi.")


def b6b_key_tempo(pid: str, semi: float | None = None, bpm: float | None = None, pct: float | None = None,
                  vocals: str = "keep", prog: Callable[[float, str], None] | None = None,
                  cancel: threading.Event | None = None) -> dict[str, Any]:
    """Arayuz (beat_set_beat_key_tempo) + MCP ortak cekirdegi: once surum (B5b), sonra gunluklu kayit (kb_undo)."""
    from app.core import beat_versions
    pid = cur_pid(pid)
    ev = cancel or threading.Event()
    try:
        beat_versions.save(pid, "Ton/Tempo öncesi", "beat_edit", dedupe=True)
    except Exception:
        pass                                   # surum yazilamadi: islem yine yapilir
    BP = _bp()
    parts = []
    if semi is not None:
        parts.append(f"ton {float(semi):+g}")
    if bpm:
        parts.append(f"{float(bpm):g} BPM")
    elif pct:
        parts.append(f"%{float(pct):g}")
    _, r = mutate(pid, "Beat ton/tempo: " + (", ".join(parts) or "aynı"),
                  lambda pr: _bp_call(lambda: BP.set_key_tempo(pr, semi, bpm, pct, vocals, prog, ev.is_set)))
    return r


def b6b_tag_apply(pid: str, tags: list[dict[str, Any]], mode: str = "inst", prog=None, cancel=None) -> dict[str, Any]:
    from app.core import beat_versions
    pid = cur_pid(pid)
    ev = cancel or threading.Event()
    try:
        beat_versions.save(pid, "Etiket temizliği öncesi", "beat_edit", dedupe=True)
    except Exception:
        pass                                   # surum yazilamadi: islem yine yapilir
    BP = _bp()
    on = sum(1 for t in tags if t.get("on", True))
    _, r = mutate(pid, f"Yapımcı etiketi: {on} aralık" if on else "Yapımcı etiketi temizliği kaldırıldı",
                  lambda pr: _bp_call(lambda: BP.tag_apply(pr, tags, mode, "", "", prog, ev.is_set)))
    return r


def _job_prog(holder: dict[str, Any]):
    def prog(f, text=""):
        holder["pct"] = int(round(max(0.0, min(1.0, float(f))) * 100))
        if text:
            holder["text"] = text
    return prog


@tool("kb_beat_key_tempo", "Beat'in tonunu ve temposunu değiştirir (Rubber Band R3, iki geçiş: önce perde sonra esnetme; "
      "kaynak dosya değişmez, işlenmiş kopya önbellekte; bounce/önizleme aynı dosyayı okur). semi: ilk tona göre -6..+6 "
      "yarım ton (proje tonu güncellenir, ton düzeltme yeni tonu kullanır). bpm: hedef BPM ya da pct: ilk tempoya göre % "
      "(bölümler, ızgara, döngü, beat klipleri orantılı ölçeklenir, sync'li delay'ler yeniden kilitlenir). vocals: 'keep' "
      "(varsayılan; vokal klipler yerinde kalır + uyarı) | 'move' (klip başlangıçları yeni tempoya taşınır) | 'stretch' "
      "(move + B4 ritme oturt). semi=0 ve pct=100 orijinale döner. action='info' anlık durum, 'cancel' (job_id) iptal. "
      "Önce otomatik sürüm; kb_undo geri alır.", {
          "semi": N_, "bpm": N_, "pct": N_, "vocals": {"type": "string", "enum": ["keep", "move", "stretch"]},
          "action": {"type": "string", "enum": ["set", "info", "cancel"]}, "job_id": S_, "wait": WAIT, "pid": PID})
def kb_beat_key_tempo(semi: float | None = None, bpm: float | None = None, pct: float | None = None, vocals: str = "keep",
                      action: str = "set", job_id: str = "", wait: float = JOB_WAIT, pid: str = "") -> dict:
    BP = _bp()
    if action == "cancel":
        ev = _B6B_CANCEL.get(str(job_id or ""))
        if ev is None:
            raise ToolError("Bu kimlikte süren ton/tempo işi yok.")
        ev.set()
        return {"ok": True, "summary": "İptal istendi."}
    pr = load(pid)
    if action == "info" or (semi is None and not bpm and not pct):
        v = BP.kt_view(pr)
        return {"ok": True, **v, "summary": f"Beat: {v['bpm']:g} BPM, {v['key'] or '?'} (ilk: {v['bpm0']:g} BPM, "
                                            f"{v['key0'] or '?'}; ton {v['semi']:+g}, tempo %{v['pct']:g})."}
    ev = threading.Event()
    holder: dict[str, Any] = {"pct": 0, "text": "Başlıyor…"}
    pid_ = pr["id"]

    def run():
        r = b6b_key_tempo(pid_, semi, bpm, pct, vocals, _job_prog(holder), ev)
        w = (" " + " ".join(r["warnings"])) if r["warnings"] else ""
        return dict(r, summary=f"Beat {r['bpm']:g} BPM, {r['key'] or '?'} (ton {r['semi']:+g}, tempo %{r['pct']:g}); "
                               f"{r['scaled']['sections']} bölüm ölçeklendi, {r['relocked']} delay kilitlendi.{w}")
    res = start_job("beat_kt", run, wait, progress=lambda: dict(holder))
    if res.get("job_id"):
        _B6B_CANCEL[res["job_id"]] = ev
    return res


@tool("kb_producer_tag", "Free beat'lerdeki tekrarlayan yapımcı etiketlerini ('DJ X on the beat') bulur ve siler. "
      "action='scan': beat'i ayırır (UVR, önbellekli; yoksa açık hata + kurulum yönlendirmesi), vokal kökündeki enerji "
      "olaylarını aday yapar, birbirine (ve example_start/example_end ile işaretlenen örneğe) benzeyen TEKRARLARI yüksek "
      "güvenle işaretler → aday listesi (id, zaman, güven, on). action='apply': ids (yoksa on=true olanlar) aralıklarında "
      "beat yerine enstrüman kökü (mode='inst', kısa çapraz geçiş) ya da kısma (mode='duck'); kaynak değişmez, geri alınır. "
      "action='clear' temizliği kaldırır, 'list' son taramayı gösterir.", {
          "action": {"type": "string", "enum": ["scan", "apply", "clear", "list", "cancel"]},
          "ids": {"type": "array", "items": {"type": "string"}, "description": "Uygulanacak aday kimlikleri (g1, g2 …)"},
          "mode": {"type": "string", "enum": ["inst", "duck"]},
          "example_start": N_, "example_end": N_, "job_id": S_, "wait": WAIT, "pid": PID})
def kb_producer_tag(action: str = "scan", ids: list[str] | None = None, mode: str = "inst", example_start: float | None = None,
                    example_end: float | None = None, job_id: str = "", wait: float = JOB_WAIT, pid: str = "") -> dict:
    BP = _bp()
    if action == "cancel":
        ev = _B6B_CANCEL.get(str(job_id or ""))
        if ev is None:
            raise ToolError("Bu kimlikte süren tarama yok.")
        ev.set()
        return {"ok": True, "summary": "İptal istendi."}
    pr = load(pid)
    pid_ = pr["id"]

    def brief(c):
        return {k: c.get(k) for k in ("id", "at", "at_end", "t0", "t1", "conf", "repeats", "on")}
    if action == "list":
        sc = BP.last_scan(pr)
        if not sc:
            raise ToolError("Henüz tarama yok: action='scan'.")
        cur = BP.main_beat_clip(pr) or {}
        applied = (BP.normalize_proc(cur.get("proc")) or {}).get("tags") or []
        return {"ok": True, "candidates": [brief(c) for c in sc["candidates"]], "applied": applied,
                "summary": f"{len(sc['candidates'])} aday, {sum(1 for c in sc['candidates'] if c['on'])} tanesi tekrar eden etiket."}
    if action == "scan":
        ev = threading.Event()
        holder: dict[str, Any] = {"pct": 0, "text": "Başlıyor…"}
        ex = (float(example_start), float(example_end)) if example_start is not None and example_end is not None else None

        def run():
            r = _bp_call(lambda: BP.tag_scan(load(pid_), "", ex, _job_prog(holder), ev))
            on = [c for c in r["candidates"] if c["on"]]
            return {"ok": True, "candidates": [brief(c) for c in r["candidates"]], "cached_separation": r["cached"],
                    "summary": (f"{len(r['candidates'])} aday; {len(on)} tanesi tekrar eden etiket (ör. "
                                + ", ".join(f"{c['at']:.1f} sn" for c in on[:4]) + "). Uygulamak için action='apply'."
                                if on else f"{len(r['candidates'])} aday, tekrar eden etiket bulunamadı.")}
        res = start_job("tag_scan", run, wait, progress=lambda: dict(holder))
        if res.get("job_id"):
            _B6B_CANCEL[res["job_id"]] = ev
        return res
    if action == "clear":
        r = b6b_tag_apply(pid_, [], mode)
        return {"ok": True, **r, "summary": "Yapımcı etiketi temizliği kaldırıldı."}
    if action != "apply":
        raise ToolError("action: scan | apply | clear | list | cancel")
    sc = BP.last_scan(pr)
    if not sc:
        raise ToolError("Önce action='scan' ile tara.")
    want = set(ids or [])
    tags = [dict(c, on=(c["id"] in want) if want else bool(c["on"])) for c in sc["candidates"]]
    if not any(t["on"] for t in tags):
        raise ToolError("Seçili aday yok (ids ver ya da taramada tekrar eden etiket çıkmalı).")
    r = b6b_tag_apply(pid_, tags, mode)
    return {"ok": True, **r, "summary": f"{r['tags_on']} etiket aralığı ({r['seconds_removed']} sn) "
                                        f"{'enstrüman köküyle değiştirildi' if r['mode'] == 'inst' else 'kısıldı'}; kb_undo geri alır."}


@tool("kb_finish_song", "Şarkıyı bitir: action='check' yayına hazırlık kontrol listesi (beat sonu + fade, baştaki sessizlik, "
      "vokal zincirleri, seviye/kırpma, master platform hedefi, söz/zaman eksikleri — sözler yalnız bildirilir, metin "
      "değişmez). action='apply': items (madde kimlikleri; yoksa düzeltilebilir hepsi) uygulanır; master hedefi "
      "seçilmemişse platform ver (spotify, youtube, apple …). Önce otomatik sürüm, sonra bounce ve kinds verilirse "
      "çıktılar (full, instrumental, acapella, live, stems, clip).", {
          "action": {"type": "string", "enum": ["check", "apply"]},
          "items": {"type": "array", "items": {"type": "string"}}, "platform": S_,
          "kinds": {"type": "array", "items": {"type": "string"}}, "format": S_, "folder": S_,
          "bounce": B_, "wait": WAIT, "pid": PID})
def kb_finish_song(action: str = "check", items: list[str] | None = None, platform: str = "", kinds: list[str] | None = None,
                   format: str = "wav24", folder: str = "", bounce: bool = True, wait: float = JOB_WAIT, pid: str = "") -> dict:
    from app.core import beat_finish
    pr = load(pid)
    pid_ = pr["id"]
    if action == "check":
        r = beat_finish.finish_check(pr)
        return {"ok": True, "items": [{k: v for k, v in i.items() if k not in ("plan",)} for i in r["items"]],
                "fixable": r["fixable"], "summary": r["summary"]}
    if action != "apply":
        raise ToolError("action: check | apply")
    chk = beat_finish.finish_check(pr, measure_levels=False)
    sel = list(items) if items else list(chk["fixable"]) + (["levels"] if "levels" not in chk["fixable"] else [])
    its: list[Any] = [{"id": i, "value": platform} if i == "master_target" else i for i in sel]
    outs = {"kinds": list(kinds), "format": format, **({"folder": folder} if folder else {})} if kinds else None
    holder: dict[str, Any] = {"pct": 0, "text": "Başlıyor…"}

    def run():
        r = beat_finish.finish_apply(pid_, its, outs, bool(bounce), _job_prog(holder), mutator=mutate)
        if not r.get("ok"):
            raise ToolError(_err_text(r.get("error")))
        return r
    return start_job("finish", run, wait, progress=lambda: dict(holder))


@tool("kb_coach", "Koç raporu (B7): bir take için kısa, uygulanabilir rapor — ritim (hece başlangıçları vs vuruş; satır ya "
      "da Whisper yoksa ölçü bazında, sabit kayma ayrı: 'tarz olabilir'), seviye (patlama, kısık kısımlar, önerilen "
      "kazanç), nefes (satır ortasında mı, satır sonu düşüşü), oda (gürültü tabanı, yankı, P/B patlaması) ve öncelik "
      "sıralı 1-3 öneri (yer + kısa açıklama), önceki take'lere göre gelişim. action='report' hesaplar ve take ile "
      "saklar; 'last' saklanan raporu verir. clip_id yoksa kanalın (varsayılan vocal1) en son take'i. Projeyi, "
      "sözleri ve kaynak sesi değiştirmez; söz yazımı önerisi vermez.", {
          "action": {"type": "string", "enum": ["report", "last"]}, "clip_id": CLIP, "track": TRACK,
          "grid": {"type": "string", "enum": ["1/8", "1/16"]}, "full": B_, "wait": WAIT, "pid": PID})
def kb_coach(action: str = "report", clip_id: str = "", track: str = "", grid: str = "1/16", full: bool = False,
             wait: float = JOB_WAIT, pid: str = "") -> dict:
    from app.core import beat_coach
    pr = load(pid)
    pid_ = pr["id"]
    tid = _track(pr, track)["id"] if track else ""
    if clip_id:
        _clip(pr, clip_id)

    def view(rep: dict[str, Any]) -> dict[str, Any]:
        rep = beat_coach.strip_for_ui(rep)
        if full:
            return {"ok": True, "report": rep}
        rh, lv, br, rm = rep.get("rhythm") or {}, rep.get("level") or {}, rep.get("breath") or {}, rep.get("room") or {}
        return {"ok": True, "clip_id": rep.get("clip_id"), "track_id": rep.get("track_id"), "summary": rep.get("summary"),
                "tips": rep.get("tips"), "notes": rep.get("notes"), "progress": (rep.get("progress") or {}).get("text"),
                "rhythm": {k: rh.get(k) for k in ("basis", "grid", "offset_ms", "spread_ms", "mean_abs_ms", "style_offset",
                                                  "note", "confidence")} | {
                    "worst": [u for u in rh.get("units") or [] if u.get("key") in (rh.get("worst") or [])]},
                "level": {k: lv.get(k) for k in ("peak_db", "avg_db", "clip_count", "clips", "quiet", "gain_db", "status",
                                                 "confidence")},
                "breath": {k: br.get(k) for k in ("count", "mid_line", "events", "end_drops", "avg_end_drop_db",
                                                  "confidence")},
                "room": {k: rm.get(k) for k in ("noise_db", "noise_rating", "reverb", "rev_tail_db", "rt_s",
                                                "plosive_count", "plosives", "confidence")}}

    if action == "last":
        if clip_id:
            rep = beat_coach.load_report(pid_, clip_id)
        else:
            reps = beat_coach.list_reports(pid_, tid)
            rep = reps[-1] if reps else None
        if not rep:
            raise ToolError("Bu take için saklı koç raporu yok: kb_coach (action='report') ile oluştur.")
        out = view(rep)
        out["report"] = beat_coach.strip_for_ui(rep)
        return out
    if action != "report":
        raise ToolError("action: report | last")

    def run():
        r = beat_coach.coach_report(pid_, clip_id, tid, grid if grid in beat_coach.GRIDS else beat_coach.DEFAULT_GRID)
        if not r.get("ok"):
            raise ToolError({"no_take": "Kanalda take yok.", "audio_missing": "Take'in ses dosyası bulunamadı.",
                             "too_short": "Take çok kısa (en az 0.5 sn).", "track_not_found": "Kanal bulunamadı.",
                             "clip_not_found": "Klip bulunamadı."}.get(r.get("error"), f"Rapor çıkarılamadı: {r.get('error')}"))
        return view(r["report"])
    return start_job("coach", run, wait)


# ================================================================ B8a: edit/mashup studyosu (mashup, sample cevirme, chop, drop)
def _bf():
    from app.core import beat_flip
    return beat_flip


def _bd():
    from app.core import beat_drop
    return beat_drop


def _b8_call(fn: Callable[[], Any]) -> Any:
    BF, BD = _bf(), _bd()
    try:
        return fn()
    except BF.FlipError as exc:
        raise ToolError(exc.msg)
    except BD.DropError as exc:
        raise ToolError(exc.msg)
    except _bp().ProcError as exc:
        raise ToolError(exc.msg)
    except _bp().Cancelled:
        raise ToolError("İptal edildi.")


def _b8_version(pid: str, name: str) -> None:
    from app.core import beat_versions
    try:
        beat_versions.save(pid, name, "beat_edit", dedupe=True)
    except Exception:
        pass                                   # surum yazilamadi: islem yine yapilir


def b8_mashup_add(pid: str, path: str, opts: dict[str, Any] | None = None, prog=None, cancel=None) -> dict[str, Any]:
    """Arayuz (beat_mashup_add) + MCP ortak cekirdegi: once surum, gunluklu kayit (kb_undo / arayuz geri al)."""
    pid = cur_pid(pid)
    o = dict(opts or {})
    src = _audio_path(path)
    _b8_version(pid, "Mashup katmanı öncesi")
    BF = _bf()
    reg = o.get("region")
    _, r = mutate(pid, f"Mashup katmanı: {os.path.basename(src)}", lambda pr: _b8_call(lambda: BF.mashup_add(
        pr, src, str(o.get("part") or "full"), bool(o.get("match", True)), float(o.get("at") or 0.0),
        float(o.get("semi_fine") or 0.0), float(o.get("tempo_fine") or 0.0), bool(o.get("align", True)),
        float(o.get("nudge_beats") or 0.0), str(o.get("name") or ""),
        (float(reg[0]), float(reg[1])) if isinstance(reg, (list, tuple)) and len(reg) == 2 else None,
        int(o.get("repeats") or 1), str(o.get("track") or ""), prog, cancel)))
    return r


def b8_mashup_update(pid: str, track: str, opts: dict[str, Any] | None = None, prog=None, cancel=None) -> dict[str, Any]:
    pid = cur_pid(pid)
    o = dict(opts or {})
    BF = _bf()

    def fn(pr):
        tid = _track(pr, track)["id"]
        return _b8_call(lambda: BF.mashup_update(pr, tid, o.get("match"), o.get("semi_fine"), o.get("tempo_fine"),
                                                 o.get("part"), o.get("nudge_beats"), o.get("align"), prog, cancel,
                                                 bpm_pick=o.get("bpm_pick")))
    _, r = mutate(pid, "Mashup katmanı ayarı", fn)
    return r


def b8_drop(pid: str, tool_name: str, a: dict[str, Any]) -> dict[str, Any]:
    """Drop araclari ortak cekirdegi (arayuz beat_drop_apply + kb_drop)."""
    pid = cur_pid(pid)
    BD = _bd()
    t0, t1 = a.get("start"), a.get("end")

    def tid_of(pr, default_beat: bool = False):
        tr = a.get("track") or ""
        if not tr and default_beat:
            ids = BD.beat_track_ids(pr)
            if ids:
                return ids[0]
        return _track(pr, tr)["id"]

    def need_region():
        if t0 is None or t1 is None:
            raise ToolError("Bölge gerekli: start ve end (sn).")
        return float(t0), float(t1)
    if tool_name == "sweep":
        a0, a1 = need_region()
        fn = lambda pr: BD.add_sweep(pr, tid_of(pr, True), a0, a1, str(a.get("mode") or "lpf"), str(a.get("direction") or ""),
                                     a.get("f_lo"), a.get("f_hi"), float(a.get("slope_db") or 24.0),
                                     float(a.get("res_db") if a.get("res_db") is not None else 3.0), str(a.get("grid") or "1/4"))
        label = f"Filtre süpürmesi ({a.get('mode') or 'lpf'})"
    elif tool_name == "break":
        a0, a1 = need_region()
        trs = [str(x) for x in (a.get("tracks") or ([a["track"]] if a.get("track") else []))]
        fn = lambda pr: BD.add_break(pr, [_track(pr, x)["id"] for x in trs] or None, a0, a1,
                                     a.get("depth_db") if a.get("depth_db") is not None else str(a.get("depth") or "cut"),
                                     str(a.get("grid") or "1/4"))
        label = "Kırılma (break)"
    elif tool_name in ("riser", "impact", "riser_impact"):
        at = a.get("at")
        if at is None:
            at = t1 if t1 is not None else t0
        if at is None:
            raise ToolError("Drop anı gerekli: at (sn).")
        kind = {"riser_impact": "both"}.get(tool_name, tool_name)
        fn = lambda pr: BD.add_riser_impact(pr, float(at), kind, float(a.get("bars") or 2.0),
                                            _track(pr, a["track"])["id"] if a.get("track") else "", str(a.get("grid") or "1/4"))
        label = {"riser": "Riser", "impact": "Impact", "both": "Riser + impact"}[kind]
    elif tool_name == "pump":
        fn = lambda pr: BD.add_pump(pr, tid_of(pr), float(a.get("depth_db") if a.get("depth_db") is not None else 8.0),
                                    float(a.get("release_ms") or 180.0), float(a.get("rate") or 1.0),
                                    str(a.get("source") or "bpm"), str(a.get("key_track") or ""),
                                    None if t0 is None else float(t0), None if t1 is None else float(t1))
        label = "Sidechain pompası"
    elif tool_name == "saturate":
        fn = lambda pr: BD.add_saturation(pr, tid_of(pr, True), float(a.get("drive_db") or 8.0),
                                          None if t0 is None else float(t0), None if t1 is None else float(t1))
        label = "Saturasyon"
    else:
        raise ToolError("tool: sweep | break | riser | impact | riser_impact | pump | saturate")
    _, r = mutate(pid, f"Drop: {label}", lambda pr: _b8_call(lambda: fn(pr)))
    return dict(r, label=label)


MASHUP_O = {"part": {"type": "string", "enum": ["full", "vocals", "inst"], "description": "Tümü | yalnız vokal | yalnız enstrüman (UVR ayırma, önbellekli)"},
            "match": {"type": "boolean", "description": "Ton/tempo projeye otomatik eşlensin (varsayılan açık)"},
            "at": {"type": "number", "description": "Yaklaşık konum (sn); ilk ölçü başı bunun ölçü çizgisine oturur"},
            "semi_fine": {"type": "number", "description": "Yarım ton ince ayarı (eşleşmeye eklenir)"},
            "tempo_fine": {"type": "number", "description": "Tempo ince ayarı (%; -25..25)"},
            "nudge_beats": {"type": "number", "description": "Elle kaydırma (vuruş; ör. 0.5, -1)"},
            "align": {"type": "boolean", "description": "İlk ölçü başını ızgaraya hizala (varsayılan açık)"},
            "bpm_pick": {"type": "number", "description": "Tempo belirsizken (bpm_uncertain) kaynağın gerçek BPM'i (ör. 165); 0 = seçimi kaldır"}}


@tool("kb_mashup", "Mashup katmanı: action='add' path'teki şarkı/sample'ı yeni 'sample' kanalı olarak ekler; BPM/ton bulunur "
      "(güvenle), projenin BPM'ine (yarı/çift tempo: en yakın oran) ve tonuna (en kısa yoldan -6..+6) Rubber Band ile "
      "eşlenir (kaynak değişmez, işlenmiş kopya önbellekte), ilk ölçü başı ızgaraya oturur. action='update' (track) "
      "eşleşmeyi aç/kapa, ince ayar, part, kaydırma; 'list' katmanları gösterir. Önce otomatik sürüm; kb_undo geri alır.", {
          "action": {"type": "string", "enum": ["add", "update", "list"]}, "path": S_, "track": TRACK, "name": S_,
          **MASHUP_O, "wait": WAIT, "pid": PID})
def kb_mashup(action: str = "add", path: str = "", track: str = "", name: str = "", part: str = "", match: bool | None = None,
              at: float | None = None, semi_fine: float | None = None, tempo_fine: float | None = None,
              nudge_beats: float | None = None, align: bool | None = None, wait: float = JOB_WAIT, pid: str = "",
              bpm_pick: float | None = None) -> dict:
    pr = load(pid)
    pid_ = pr["id"]
    if action == "list":
        ls = [{"track": t["id"], "name": t.get("name"), **{k: t["mashup"].get(k) for k in
               ("orig", "part", "bpm", "bpm_conf", "bpm_uncertain", "bpm_alt", "bpm_pick", "key", "key_conf", "match", "mult", "semi_auto", "semi_fine",
                "tempo_fine", "nudge_beats", "anchor")}} for t in pr.get("tracks") or [] if isinstance(t.get("mashup"), dict)]
        return {"ok": True, "layers": ls, "summary": f"{len(ls)} mashup katmanı." if ls else "Mashup katmanı yok."}
    holder: dict[str, Any] = {"pct": 0, "text": "Başlıyor…"}
    o = {k: v for k, v in {"part": part or None, "match": match, "at": at, "semi_fine": semi_fine, "tempo_fine": tempo_fine,
                           "nudge_beats": nudge_beats, "align": align, "name": name, "bpm_pick": bpm_pick}.items() if v is not None}

    def brief(r):
        p, m = r["plan"], r["meta"]
        half = {0.5: " (yarı tempo)", 2.0: " (çift tempo)"}.get(p["mult"], "")
        tu = (f" TEMPO BELIRSIZ ({m['bpm']:g} / {m.get('bpm_alt') or '?'} BPM): tempo eşlenmedi; doğrusunu "
              f"bpm_pick ile seç." if p.get("tempo_uncertain") else "")
        return (f"{m['bpm']:g} BPM {m['key'] or '?'} → oran {p['ratio']:.3f}{half}, ton {p['semi']:+g}; "
                f"ilk ölçü başı {m['anchor']:.2f} sn'ye hizalı.{tu} kb_undo geri alır.")
    if action == "update":
        if not track:
            raise ToolError("track gerekli (kb_mashup action='list').")
        o.pop("name", None)
        return start_job("mashup", lambda: dict(r := b8_mashup_update(pid_, track, o, _job_prog(holder)),
                                                summary="Katman güncellendi: " + brief(r)), wait, progress=lambda: dict(holder))
    if action != "add":
        raise ToolError("action: add | update | list")
    if track:
        o["track"] = track
    return start_job("mashup", lambda: dict(r := b8_mashup_add(pid_, path, o, _job_prog(holder)),
                                            summary=f"Katman {r['track']} eklendi: " + brief(r)), wait, progress=lambda: dict(holder))


@tool("kb_sample_flip", "Sample çevirme asistanı: action='analyze' (path) BPM, ton, güven, ölçü başı ve ölçü sınırlarında "
      "1/2/4 ölçülük döngü adayları (tekrar/benzerlik + enerjiye göre sıralı; id L1..). action='to_clip' seçilen döngüyü "
      "(loop_id ya da start/end kaynak sn) projeye eşlenmiş klip olarak koyar (repeats kez, at konumunda; yeni sample "
      "kanalı). action='to_chop' döngüyü chop pedine kurar (kb_chop).", {
          "action": {"type": "string", "enum": ["analyze", "to_clip", "to_chop"]}, "path": S_, "loop_id": S_,
          "start": N_, "end": N_, "repeats": {"type": "integer"}, "at": N_, "match": B_,
          "mode": {"type": "string", "enum": ["equal", "onset"]}, "grid": {"type": "string", "enum": ["1/8", "1/16"]},
          "force": B_, "wait": WAIT, "pid": PID})
def kb_sample_flip(action: str = "analyze", path: str = "", loop_id: str = "", start: float | None = None,
                   end: float | None = None, repeats: int = 4, at: float = 0.0, match: bool = True, mode: str = "equal",
                   grid: str = "1/16", force: bool = False, wait: float = JOB_WAIT, pid: str = "") -> dict:
    BF = _bf()
    src = _audio_path(path)
    if action == "analyze":
        def run():
            a = _b8_call(lambda: BF.analyze(src, bool(force)))
            top = a["loops"][:3]
            return {"ok": True, **{k: a.get(k) for k in ("bpm", "bpm_conf", "key", "key_conf", "camelot", "downbeat",
                                                          "db_conf", "duration", "loops", "cached")},
                    "summary": f"{a['bpm']:g} BPM (güven {a['bpm_conf']:.2f}), {a['key'] or '?'} (güven {a['key_conf']:.2f}); "
                               f"ilk ölçü başı {a['downbeat']:.2f} sn. Döngü adayları: " +
                               (", ".join(f"{c['id']} {c['bars']} ölçü @ {c['t0']:.2f} sn (puan {c['score']:.2f})" for c in top) or "yok")}
        return start_job("flip", run, wait)
    if start is not None and end is not None:
        reg = (float(start), float(end))
    else:
        a = _b8_call(lambda: BF.analyze(src))
        c = next((x for x in a["loops"] if x["id"] == loop_id), None)
        if c is None:
            raise ToolError("Döngü bulunamadı: önce action='analyze', sonra loop_id ver (ya da start/end).")
        reg = (c["t0"], c["t1"])
    pr = load(pid)
    pid_ = pr["id"]
    if action == "to_clip":
        holder: dict[str, Any] = {"pct": 0, "text": "Başlıyor…"}
        return start_job("flip", lambda: dict(r := b8_mashup_add(pid_, src, {"region": reg, "repeats": max(1, int(repeats or 1)),
                                                                            "at": float(at or 0.0), "match": bool(match)},
                                                                 _job_prog(holder)),
                                              summary=f"Döngü {reg[0]:.2f}–{reg[1]:.2f} sn → {r['track']} ({len(r['clips'])} klip, "
                                                      f"oran {r['plan']['ratio']:.3f}, ton {r['plan']['semi']:+g})."),
                         wait, progress=lambda: dict(holder))
    if action == "to_chop":
        return kb_chop("setup", src, reg[0], reg[1], mode, grid, 0, match, wait=wait, pid=pid_)
    raise ToolError("action: analyze | to_clip | to_chop")


@tool("kb_chop", "Chop pedi: action='setup' (path + start/end kaynak sn) bölgeyi eşit (grid 1/8, 1/16) ya da geçişlere "
      "(mode='onset') göre 8-16 dilime böler (match: önce projeye eşlenir); 'get' pedi gösterir; 'slice' (slice=i) dilim "
      "başına ters/kazanç/perde; 'write' ped vuruşlarını (hits=[{slice, t}], t zaman çizelgesi sn) ızgaraya kuantize "
      "klip dizisi olarak yazar (choke: sonraki vuruş öncekini keser); 'clear' pedi kaldırır. kb_undo geri alır.", {
          "action": {"type": "string", "enum": ["setup", "get", "slice", "write", "clear"]}, "path": S_, "start": N_,
          "end": N_, "mode": {"type": "string", "enum": ["equal", "onset"]}, "grid": S_, "count": {"type": "integer"},
          "match": B_, "slice": {"type": "integer"}, "reverse": B_, "gain_db": N_, "semi": N_,
          "hits": {"type": "array", "items": {"type": "object"}}, "track": TRACK, "choke": B_, "wait": WAIT, "pid": PID})
def kb_chop(action: str = "get", path: str = "", start: float | None = None, end: float | None = None, mode: str = "equal",
            grid: str = "1/16", count: int = 0, match: bool = True, slice: int | None = None, reverse: bool | None = None,
            gain_db: float | None = None, semi: float | None = None, hits: list[dict[str, Any]] | None = None,
            track: str = "", choke: bool = True, wait: float = JOB_WAIT, pid: str = "") -> dict:
    BF = _bf()
    pr = load(pid)
    pid_ = pr["id"]

    def view(ch):
        return {"ok": True, "chop": ch, "summary": f"Ped: {len(ch['slices'])} dilim ({ch['mode']}), "
                                                   f"{ch['t0']:.2f}–{ch['t1']:.2f} sn; tuşlar " +
                                                   " ".join(s["key"].upper() for s in ch["slices"])}
    if action == "get":
        ch = BF.normalize_chop(pr.get("chop"))
        if ch is None:
            raise ToolError("Ped kurulu değil: action='setup'.")
        return view(ch)
    if action == "clear":
        mutate(pid_, "Chop pedi kaldırıldı", lambda p: p.pop("chop", None))
        return {"ok": True, "summary": "Ped kaldırıldı."}
    if action == "setup":
        src = _audio_path(path)
        if start is None or end is None:
            raise ToolError("start ve end gerekli (kaynak sn).")
        holder: dict[str, Any] = {"pct": 0, "text": "Başlıyor…"}
        return start_job("chop", lambda: view(mutate(pid_, "Chop pedi kuruldu", lambda p: _b8_call(lambda: BF.chop_setup(
            p, src, float(start), float(end), mode, grid, bool(match), int(count or 0), _job_prog(holder))))[1]),
            wait, progress=lambda: dict(holder))
    if action == "slice":
        if slice is None:
            raise ToolError("slice (dilim no) gerekli.")
        _, ch = mutate(pid_, f"Chop dilimi {int(slice) + 1}", lambda p: _b8_call(lambda: BF.chop_set_slice(p, int(slice), reverse, gain_db, semi)))
        return view(ch)
    if action == "write":
        def fn(p):
            tid = _track(p, track)["id"] if track else ""
            return _b8_call(lambda: BF.chop_write(p, list(hits or []), tid, grid or "1/16", bool(choke)))
        _b8_version(pid_, "Chop kaydı öncesi")
        _, r = mutate(pid_, "Chop vuruşları yazıldı", fn)
        return {"ok": True, **r, "summary": f"{len(r['clips'])} klip {r['track']} kanalına yazıldı (ızgaraya kuantize). kb_undo geri alır."}
    raise ToolError("action: setup | get | slice | write | clear")


@tool("kb_drop", "Drop araçları (BPM senkron, tek render yolu, kb_undo geri alır). tool: 'sweep' (start/end bölgesinde "
      "LPF/HPF kesim otomasyonu; mode lpf|hpf, direction down|up), 'break' (bölgede beat'i kes depth='cut' ya da kıs "
      "'dip'/depth_db; tracks varsayılan beat), 'riser' / 'impact' / 'riser_impact' (numpy sentez; riser drop anında "
      "(at) biter, impact başlar; bars), 'pump' (sidechain pompası: depth_db, release_ms, rate vuruş; source 'bpm' "
      "ya da 'kick' + key_track; start/end verilirse yalnız bölgede), 'saturate' (Saturator; bölge verilirse yalnız o "
      "kısım). Bölgeler ızgaraya (1/4) oturur.", {
          "tool": {"type": "string", "enum": ["sweep", "break", "riser", "impact", "riser_impact", "pump", "saturate"]},
          "track": TRACK, "tracks": {"type": "array", "items": {"type": "string"}}, "start": N_, "end": N_, "at": N_,
          "mode": {"type": "string", "enum": ["lpf", "hpf"]}, "direction": {"type": "string", "enum": ["down", "up"]},
          "f_lo": N_, "f_hi": N_, "res_db": N_, "depth": {"type": "string", "enum": ["cut", "dip"]}, "depth_db": N_,
          "bars": N_, "release_ms": N_, "rate": N_, "source": {"type": "string", "enum": ["bpm", "kick"]},
          "key_track": S_, "drive_db": N_, "grid": S_, "pid": PID}, ["tool"])
def kb_drop(tool: str, track: str = "", tracks: list[str] | None = None, start: float | None = None, end: float | None = None,
            at: float | None = None, mode: str = "", direction: str = "", f_lo: float | None = None, f_hi: float | None = None,
            res_db: float | None = None, depth: str = "", depth_db: float | None = None, bars: float | None = None,
            release_ms: float | None = None, rate: float | None = None, source: str = "", key_track: str = "",
            drive_db: float | None = None, grid: str = "", pid: str = "") -> dict:
    a = {k: v for k, v in {"track": track, "tracks": tracks, "start": start, "end": end, "at": at, "mode": mode,
                           "direction": direction, "f_lo": f_lo, "f_hi": f_hi, "res_db": res_db, "depth": depth,
                           "depth_db": depth_db, "bars": bars, "release_ms": release_ms, "rate": rate, "source": source,
                           "key_track": key_track, "drive_db": drive_db, "grid": grid}.items() if v not in (None, "", [])}
    r = b8_drop(pid, str(tool), a)
    det = ""
    if "t0" in r:
        det = f" {r['t0']:.2f}–{r['t1']:.2f} sn"
    elif "at" in r:
        det = f" @ {r['at']:.2f} sn"
    return {"ok": True, **{k: v for k, v in r.items() if k != "fx"}, "fx": r.get("fx"),
            "summary": f"{r['label']}{det} eklendi" + (f" ({r['track']})" if r.get("track") else "") + "; kb_undo geri alır."}


# ================================================================ B8b: eglence studyosu
def _b8b_call(fn: Callable[[], Any]) -> Any:
    from app.core import beat_comedy, beat_convert, beat_meme, beat_motion
    try:
        return _b8_call(fn)
    except (beat_motion.MotionError, beat_comedy.ComedyError, beat_meme.MemeError, beat_convert.ConvertError) as exc:
        raise ToolError(exc.msg)


def _word_span(pr: dict[str, Any], tr: dict[str, Any], text: str, occurrence: int | None) -> tuple[float, float]:
    from app.core import beat_words
    tw = beat_words.timeline_words(pr, tr)
    hits = beat_words.find_words(tw["words"], text, occurrence)
    if not hits:
        raise ToolError(f"Kelime bulunamadı: '{text}' (kelime zamanları yoksa önce kb_words / transkript).")
    return beat_words.span_of(hits[0])


MOTION_EFFECTS = ("stutter", "word_repeat", "adlib_tag", "reverse_adlib", "tape_stop", "tape_start")


def b8b_motion(pid: str, effect: str, a: dict[str, Any]) -> dict[str, Any]:
    """Hareketli efektler ortak cekirdegi (arayuz beat_fx_motion_apply + kb_motion_fx). Tek mutate = tek geri al."""
    from app.core import beat_motion as MO
    pid = cur_pid(pid)
    t0, t1 = a.get("start"), a.get("end")

    def region(pr, tr):
        if a.get("word"):
            return _word_span(pr, tr, str(a["word"]), a.get("occurrence"))
        if t0 is None or t1 is None:
            raise ToolError("Bölge gerekli: start ve end (sn) ya da word (kelime metni).")
        return float(t0), float(t1)

    def fn(pr):
        if effect == "stutter":
            tr = _track(pr, a.get("track") or "", "vocal1")
            x0, x1 = region(pr, tr)
            return MO.stutter(pr, tr["id"], x0, x1, str(a.get("rate") or "1/16"), float(a.get("pitch_drop") or 0.0),
                              float(a.get("decay_db") or 0.0))
        if effect == "word_repeat":
            tr = _track(pr, a.get("track") or "", "vocal1")
            x0, x1 = region(pr, tr)
            return MO.word_repeat(pr, tr["id"], x0, x1, int(a.get("count") or 3), str(a.get("grid") or "1/8"),
                                  float(a.get("decay_db") if a.get("decay_db") is not None else 3.0))
        if effect == "adlib_tag":
            src: dict[str, Any] = {}
            if a.get("meme"):
                src = {"meme": a["meme"]}
            elif a.get("path"):
                src = {"path": _audio_path(str(a["path"])), "src_in": a.get("src_in") or 0.0, "src_out": a.get("src_out") or 0.0}
            elif a.get("source_track") or a.get("source_word"):
                str_ = _track(pr, a.get("source_track") or "", "vocal1")
                if a.get("source_word"):
                    s0, s1 = _word_span(pr, str_, str(a["source_word"]), a.get("source_occurrence"))
                else:
                    s0, s1 = float(a.get("source_start") or 0.0), float(a.get("source_end") or 0.0)
                src = {"track": str_["id"], "start": s0, "end": s1}
            tt = a.get("times")
            return MO.adlib_tag(pr, src, None if t0 is None else float(t0), None if t1 is None else float(t1),
                                float(a.get("every") or 4.0), float(a.get("offset") or 0.0),
                                [float(x) for x in tt] if isinstance(tt, list) else None,
                                _track(pr, a["track"])["id"] if a.get("track") else "", float(a.get("gain_db") or 0.0))
        if effect == "reverse_adlib":
            tr = _track(pr, a.get("track") or "", "vocal1")
            x0, x1 = region(pr, tr)
            return MO.reverse_adlib(pr, tr["id"], x0, x1, str(a.get("mode") or "before"),
                                    float(a.get("swell_beats") if a.get("swell_beats") is not None else 1.0))
        if effect in ("tape_stop", "tape_start"):
            trs = [_track(pr, x)["id"] for x in a.get("tracks") or []]
            return MO.tape(pr, effect.split("_")[1], None if t0 is None else float(t0), None if t1 is None else float(t1),
                           a.get("at"), float(a.get("bars") or 0.5), trs or None, float(a.get("curve") or 1.0))
        raise ToolError("effect: " + " | ".join(MOTION_EFFECTS))
    label = {"stutter": "Stutter", "word_repeat": "Kelime tekrarı", "adlib_tag": "Adlib etiketi",
             "reverse_adlib": "Ters adlib", "tape_stop": "Tape-stop", "tape_start": "Tape-start"}.get(effect, effect)
    _, r = mutate(pid, f"Hareketli efekt: {label}", lambda pr: _b8b_call(lambda: fn(pr)))
    return dict(r, label=label, effect=effect)


@tool("kb_motion_fx", "Tek tıkla hareketli efektler (BPM senkron, klip olarak, tek render yolu, kb_undo geri alır; söz "
      "metni ve kaynak ses değişmez). effect: 'stutter' (start/end bölgesinin ilk adımı rate=1/8|1/16|1/32 tekrar; "
      "pitch_drop yarım ton düşüş, decay_db), 'word_repeat' (word='kelime' ya da start/end; count kez, grid ızgarasına), "
      "'adlib_tag' (kaynak: meme=palet id | source_word / source_track+source_start+source_end | path; start/end "
      "bölgesinde her 'every' vuruşta (+offset) ya da times=[sn]; 'Adlib etiketleri' kanalına), 'reverse_adlib' (kelime/"
      "bölge ters + ters reverb kabarması; mode before|in_place, swell_beats), 'tape_stop' / 'tape_start' (start/end ya "
      "da at + bars 0.25-1; tracks varsayılan tümü). 'list' projedeki hareketli efektleri gösterir.", {
          "effect": {"type": "string", "enum": list(MOTION_EFFECTS) + ["list"]}, "track": TRACK, "start": N_, "end": N_,
          "word": {"type": "string", "description": "Kelime metni (kelime zamanlarından bulunur)"},
          "occurrence": {"type": "integer"}, "rate": {"type": "string", "enum": ["1/8", "1/16", "1/32", "1/8t", "1/16t"]},
          "pitch_drop": N_, "decay_db": N_, "count": {"type": "integer", "description": "word_repeat: tekrar sayısı (1-16)"},
          "times": {"type": "array", "items": {"type": "number"}, "description": "adlib_tag: yerleştirme anları (sn)"},
          "grid": {"type": "string", "enum": ["1/4", "1/8", "1/16", "1/8t"]}, "meme": S_, "source_track": S_,
          "source_word": S_, "source_occurrence": {"type": "integer"}, "source_start": N_, "source_end": N_, "path": S_,
          "every": N_, "offset": N_, "gain_db": N_, "mode": {"type": "string", "enum": ["before", "in_place"]},
          "swell_beats": N_, "at": N_, "bars": N_, "tracks": {"type": "array", "items": {"type": "string"}}, "curve": N_,
          "pid": PID}, ["effect"])
def kb_motion_fx(effect: str, track: str = "", start: float | None = None, end: float | None = None, word: str = "",
                 occurrence: int | None = None, rate: str = "", pitch_drop: float | None = None, decay_db: float | None = None,
                 count: int | None = None, times: list[float] | None = None, grid: str = "", meme: str = "", source_track: str = "", source_word: str = "",
                 source_occurrence: int | None = None, source_start: float | None = None, source_end: float | None = None,
                 path: str = "", every: float | None = None, offset: float | None = None, gain_db: float | None = None,
                 mode: str = "", swell_beats: float | None = None, at: float | None = None, bars: float | None = None,
                 tracks: list[str] | None = None, curve: float | None = None, pid: str = "") -> dict:
    from app.core import beat_motion as MO
    if effect == "list":
        g = MO.list_groups(load(pid))
        return {"ok": True, "groups": g, "summary": (f"{len(g)} hareketli efekt: " + ", ".join(
            f"{x['kind']} @ {x['t0']:.2f} sn" for x in g[:12])) if g else "Hareketli efekt yok."}
    a = {k: v for k, v in {"track": track, "start": start, "end": end, "word": word, "occurrence": occurrence,
                           "rate": rate, "pitch_drop": pitch_drop, "decay_db": decay_db, "count": count, "times": times,
                           "grid": grid, "meme": meme,
                           "source_track": source_track, "source_word": source_word,
                           "source_occurrence": source_occurrence, "source_start": source_start,
                           "source_end": source_end, "path": path, "every": every, "offset": offset, "gain_db": gain_db,
                           "mode": mode, "swell_beats": swell_beats, "at": at, "bars": bars, "tracks": tracks,
                           "curve": curve}.items() if v not in (None, "", [])}
    r = b8b_motion(pid, str(effect), a)
    det = ""
    if "t0" in r:
        det = f" {r['t0']:.2f}–{r['t1']:.2f} sn"
    elif r.get("at"):
        det = " @ " + ", ".join(f"{x:.2f}" for x in r["at"][:8]) + " sn"
    extra = f", {r['repeats']} tekrar ({r['rate']})" if "repeats" in r else ""
    return {"ok": True, **r, "summary": f"{r['label']}{det}{extra} → {r.get('track') or ', '.join(r.get('tracks') or [])}; kb_undo geri alır."}


def b8b_comedy(pid: str, preset: str, a: dict[str, Any]) -> dict[str, Any]:
    from app.core import beat_comedy as CO
    pid = cur_pid(pid)
    t0, t1 = a.get("start"), a.get("end")

    def fn(pr):
        if preset == "outro":
            if t0 is None or t1 is None:
                raise ToolError("Outro bölgesi gerekli: start ve end (sn).")
            trs = [_track(pr, x)["id"] for x in a.get("tracks") or []]
            return CO.dramatic_outro(pr, float(t0), float(t1), float(a.get("slow_to") or 0.55),
                                     hit=str(a.get("hit") or "impact"), tracks=trs or None)
        tr = _track(pr, a.get("track") or "", "vocal1")
        if preset == "remove":
            return CO.remove_preset(pr, tr["id"])
        return CO.apply_preset(pr, preset, tr["id"], [str(x) for x in a.get("clip_ids") or []] or None,
                               None if t0 is None else float(t0), None if t1 is None else float(t1),
                               float(a.get("amount") if a.get("amount") is not None else 100.0))
    label = CO.PRESETS.get(preset, {}).get("label") or ("Komik efektleri kaldır" if preset == "remove" else preset)
    _, r = mutate(pid, f"Komik efekt: {label}", lambda pr: _b8b_call(lambda: fn(pr)))
    return dict(r, label=label, preset=preset)


@tool("kb_comedy", "Komik efekt paketi (tek tık önayar, yerleşik numpy/Rubber Band; Graillon gerekmez; kb_undo geri alır). "
      "preset: 'drunk' (dalgalı perde), 'chipmunk' (cırtlak: perde+formant +8), 'robot' (perde sabit + halka mod.), "
      "'hard_tune' (abartı autotune: notalar yarım tona kilit), 'fry' (vocal fry / dev: -5 + gıcırtı), 'outro' (dramatik "
      "outro: start/end bölgesinde yavaşlama + büyük reverb + impact + fade; tracks varsayılan tümü), 'remove' (kanaldaki "
      "komik modülleri kaldır). Hedef: start/end bölgesi (ayrı klip olur) | clip_ids | yoksa kanal zinciri. amount 0-200.", {
          "preset": {"type": "string", "enum": ["drunk", "chipmunk", "robot", "hard_tune", "fry", "outro", "remove"]},
          "track": TRACK, "clip_ids": {"type": "array", "items": {"type": "string"}}, "start": N_, "end": N_,
          "amount": N_, "slow_to": N_, "hit": {"type": "string", "enum": ["impact", "riser", "both", "none"]},
          "tracks": {"type": "array", "items": {"type": "string"}}, "pid": PID}, ["preset"])
def kb_comedy(preset: str, track: str = "", clip_ids: list[str] | None = None, start: float | None = None,
              end: float | None = None, amount: float | None = None, slow_to: float | None = None, hit: str = "",
              tracks: list[str] | None = None, pid: str = "") -> dict:
    a = {k: v for k, v in {"track": track, "clip_ids": clip_ids, "start": start, "end": end, "amount": amount,
                           "slow_to": slow_to, "hit": hit, "tracks": tracks}.items() if v not in (None, "", [])}
    r = b8b_comedy(pid, str(preset), a)
    if preset == "outro":
        s = f"Dramatik outro {r['t0']:.2f}–{r['t1']:.2f} sn ({', '.join(r['tracks'])}; hız → {r['slow_to']:g})"
    elif preset == "remove":
        s = f"{r['removed']} komik modül kaldırıldı ({r['track']})"
    else:
        s = f"{r['label']} → {r['track']} ({'kanal zinciri' if r['level'] == 'track' else str(len(r['clips'])) + ' klip'})"
    return {"ok": True, **{k: v for k, v in r.items() if k != "fx"}, "fx": r.get("fx"), "summary": s + "; kb_undo geri alır."}


def b8b_meme(action: str, a: dict[str, Any], pid: str = "") -> dict[str, Any]:
    """Meme paleti ortak cekirdegi (kitaplik islemleri proje degistirmez; place gunluklu mutate)."""
    from app.core import beat_meme as ME
    if action in ("list", "search"):
        items = ME.list_items(str(a.get("query") or ""), str(a.get("tag") or ""), str(a.get("source") or ""))
        return {"items": items, "tags": ME.all_tags()}
    if action == "tags":
        return {"tags": ME.all_tags()}
    if action == "add_file":
        return {"item": _b8b_call(lambda: ME.add_file(_audio_path(str(a.get("path") or "")), str(a.get("name") or ""),
                                                      a.get("tags"), float(a.get("t0") or 0.0), float(a.get("t1") or 0.0)))}
    if action == "add_synth":
        return {"item": _b8b_call(lambda: ME.add_synth(str(a.get("kind") or ""), str(a.get("name") or ""), a.get("tags"),
                                                       int(a.get("seed") or 0)))}
    if action == "remote_search":
        return _b8b_call(lambda: ME.remote_search(str(a.get("provider") or "openverse"), str(a.get("query") or ""),
                                                  int(a.get("page") or 1)))
    if action == "remote_add":
        res = a.get("result")
        if not isinstance(res, dict):
            raise ToolError("result gerekli (remote_search sonucundaki öğe).")
        return {"item": _b8b_call(lambda: ME.remote_add(res, str(a.get("name") or ""), a.get("tags")))}
    if action == "remove":
        return {"removed": ME.remove(str(a.get("item_id") or ""))}
    if action == "update":
        return {"item": _b8b_call(lambda: ME.update(str(a.get("item_id") or ""), a.get("name"), a.get("tags")))}
    if action == "place":
        pid = cur_pid(pid)
        _, r = mutate(pid, "Meme sesi yerleştirildi", lambda pr: _b8b_call(lambda: ME.place(
            pr, str(a.get("item_id") or ""), float(a.get("at") or 0.0),
            _track(pr, a["track"])["id"] if a.get("track") else "", str(a.get("snap") or ""))))
        return r
    if action == "key_status":
        return {"freesound_key": ME.freesound_has_key()}
    raise ToolError("action: list | search | tags | add_file | add_synth | remote_search | remote_add | place | remove | update | key_status")


@tool("kb_meme", "Meme ses paleti (yerel kitaplık; her öğenin lisansı görünür). action: 'list'/'search' (query, tag, source), "
      "'tags', 'add_file' (kendi dosyan; lisans 'Kendi dosyam'), 'add_synth' (kind: air_horn | vinyl_scratch | boom | "
      "whoosh | laser | riser | impact — Kami sentezi, CC0), 'remote_search' (provider openverse | freesound; YALNIZ CC0 / "
      "kamu malı sonuçlar), 'remote_add' (result = remote_search öğesi; lisans yeniden doğrulanır, CC0 dışı reddedilir), "
      "'place' (item_id → zaman çizelgesi at sn; 'Meme sesleri' kanalı; kb_undo geri alır), 'remove', 'update', "
      "'key_status'. Freesound API anahtarı yalnız Kami arayüzünden girilir (DPAPI).", {
          "action": {"type": "string", "enum": ["list", "search", "tags", "add_file", "add_synth", "remote_search",
                                                "remote_add", "place", "remove", "update", "key_status"]},
          "query": S_, "tag": S_, "source": {"type": "string", "enum": ["own", "synth", "freesound", "openverse"]},
          "path": S_, "name": S_, "tags": {"type": "array", "items": {"type": "string"}},
          "kind": {"type": "string", "enum": ["air_horn", "vinyl_scratch", "boom", "whoosh", "laser", "riser", "impact"]},
          "provider": {"type": "string", "enum": ["openverse", "freesound"]}, "page": {"type": "integer"},
          "result": {"type": "object"}, "item_id": S_, "at": N_, "track": TRACK, "snap": S_, "t0": N_, "t1": N_,
          "pid": PID}, ["action"])
def kb_meme(action: str, query: str = "", tag: str = "", source: str = "", path: str = "", name: str = "",
            tags: list[str] | None = None, kind: str = "", provider: str = "", page: int = 1,
            result: dict[str, Any] | None = None, item_id: str = "", at: float = 0.0, track: str = "", snap: str = "",
            t0: float = 0.0, t1: float = 0.0, pid: str = "") -> dict:
    a = {"query": query, "tag": tag, "source": source, "path": path, "name": name, "tags": tags, "kind": kind,
         "provider": provider, "page": page, "result": result, "item_id": item_id, "at": at, "track": track,
         "snap": snap, "t0": t0, "t1": t1}
    r = b8b_meme(str(action), a, pid)
    if action in ("list", "search"):
        it = r["items"]
        s = (f"{len(it)} ses: " + ", ".join(f"{x['name']} [{x['license_label']}]" for x in it[:10])) if it else "Palet boş."
    elif action == "remote_search":
        s = f"{len(r['results'])} CC0/kamu malı sonuç ({r['rejected']} lisans/uzunluk nedeniyle elendi)."
    elif "item" in r:
        s = f"'{r['item']['name']}' paletde ({r['item'].get('license_label') or r['item'].get('license')})."
    elif action == "place":
        s = f"'{r['item']['name']}' → {r['track']} @ {r['start']:.2f} sn; kb_undo geri alır."
    else:
        s = "Tamam."
    return {"ok": True, **r, "summary": s}


def b8b_convert(pid: str, target: str, action: str = "plan", opts: dict[str, Any] | None = None, prog=None,
                cancel=None) -> dict[str, Any]:
    from app.core import beat_convert as CV
    pid = cur_pid(pid)
    o = dict(opts or {})
    inten = max(0.0, min(100.0, float(o.get("intensity") if o.get("intensity") is not None else 50.0)))
    if action == "plan":
        return _b8b_call(lambda: CV.plan(load(pid), target, inten))
    if action != "apply":
        raise ToolError("action: plan | apply")
    pl = _b8b_call(lambda: CV.plan(load(pid), target, inten))
    _b8_version(pid, f"Tarz dönüştürme öncesi ({pl['label']})")
    plugs = _plugins()
    _, r = mutate(pid, f"Tarz dönüştür: {pl['label']}", lambda pr: _b8b_call(lambda: CV.apply(pr, pl, plugs, prog, cancel)))
    return dict(r, plan=pl)


@tool("kb_style_convert", "Tarz dönüştürücü: 'bunu drill yap'. target: drill | hyperpop | lofi | slowed_reverb | nightcore | "
      "phonk. action='plan' adımları gösterir (beat ton/tempo B6b, vokal zinciri tarzı, kanal efektleri, master tonu; "
      "değiştirmez), 'apply' önce sürüm kaydeder sonra planı tek adımda uygular (kb_undo tek adımda geri alır), "
      "'targets' hedefleri listeler. intensity 0-100 (vokal zinciri).", {
          "target": {"type": "string", "enum": ["drill", "hyperpop", "lofi", "slowed_reverb", "nightcore", "phonk"]},
          "action": {"type": "string", "enum": ["plan", "apply", "targets"]}, "intensity": N_, "wait": WAIT,
          "pid": PID})
def kb_style_convert(target: str = "", action: str = "plan", intensity: float | None = None, wait: float = JOB_WAIT,
                     pid: str = "") -> dict:
    from app.core import beat_convert as CV
    if action == "targets" or not target:
        return {"ok": True, "targets": [{"id": k, **v} for k, v in CV.TARGETS.items()],
                "summary": "Hedefler: " + ", ".join(f"{k} ({v['label']})" for k, v in CV.TARGETS.items())}
    if action == "plan":
        pl = b8b_convert(pid, target, "plan", {"intensity": intensity})
        return {"ok": True, "plan": pl, "summary": f"{pl['label']} planı: " + "; ".join(s["label"] for s in pl["steps"]) +
                ((" — not: " + " ".join(pl["notes"])) if pl["notes"] else "")}
    pid_ = cur_pid(pid)
    holder: dict[str, Any] = {"pct": 0, "text": "Başlıyor…"}
    return start_job("convert", lambda: dict(r := b8b_convert(pid_, target, "apply", {"intensity": intensity},
                                                              _job_prog(holder)),
                                             ok=True, summary=f"{r['label']} uygulandı: {r['bpm']} BPM {r['key'] or ''}; "
                                                              f"{len(r['done'])} adım. kb_undo tek adımda geri alır."),
                     wait, progress=lambda: dict(holder))


# ================================================================ GERI AL
@tool("kb_history", "Claude'un bu projede yaptığı son değişiklikler (geri alınabilir olanlar).", {"limit": {"type": "integer"}, "pid": PID})
def kb_history(limit: int = 15, pid: str = "") -> dict:
    pid_ = cur_pid(pid)
    d = _sync().read_mcp_log(_pdir(), pid_)
    ents = list(reversed(d.get("entries") or []))[: max(1, int(limit or 15))]
    return {"ok": True, "entries": [{"id": e["id"], "label": e["label"], "undone": e.get("undone", False), "kind": e.get("kind"),
                                     "rev": e.get("rev_after"), "when": time.strftime("%H:%M:%S", time.localtime(e.get("t", 0)))}
                                    for e in ents]}


@tool("kb_undo", "Claude'un son değişikliğini (steps kadar) geri alır: proje o değişiklikten önceki hale döner. Arayüzde "
      "sonradan elle değişiklik yapıldıysa onlar da gider; bu durumda force=true istenir.", {
          "steps": {"type": "integer", "description": "Kaç değişiklik (varsayılan 1)"}, "force": B_, "pid": PID})
def kb_undo(steps: int = 1, force: bool = False, pid: str = "") -> dict:
    S = _sync()
    pid_ = cur_pid(pid)
    d = S.read_mcp_log(_pdir(), pid_)
    live = [e for e in d.get("entries") or [] if not e.get("undone") and e.get("kind") != "undo"]
    if not live:
        raise ToolError("Geri alınacak Claude değişikliği yok.")
    n = max(1, min(int(steps or 1), len(live)))
    target = live[-n:]
    cur = load(pid_)
    last_rev = int((d.get("entries") or [{}])[-1].get("rev_after") or 0)     # son MCP yazimi (geri al dahil)
    if S.rev_of(cur) != last_rev and not force:
        raise ToolError("Son Claude değişikliğinden sonra projede başka değişiklik var (arayüz). Geri alırsam onlar da "
                        "gider; emin olursan force=true ile tekrar çağır.")
    pre = S.read_pre_snapshot(_pdir(), pid_, target[0]["pre"])
    if pre is None:
        raise ToolError("Anlık görüntü bulunamadı (çok eski).")
    _busy(pid_, True, "geri al")
    try:
        before_name = S.write_pre_snapshot(_pdir(), pid_, cur)
        pre["rev"] = S.rev_of(cur)          # dogrudan yazilsin (birlestirme degil)
        res = _bs().save_project(pre)
        if not res.get("ok"):
            raise ToolError("Kaydedilemedi.")
        with _LOG_LOCK:
            d = S.read_mcp_log(_pdir(), pid_)
            ids = {e["id"] for e in target}
            for e in d.get("entries") or []:
                if e["id"] in ids:
                    e["undone"] = True
            lbl = "Geri alındı: " + ", ".join(e["label"] for e in target)
            d["entries"].append({"id": uuid.uuid4().hex[:8], "label": lbl, "pre": before_name, "rev_before": S.rev_of(cur),
                                 "rev_after": int(pre["rev"]), "t": time.time(), "kind": "undo", "undone": False})
            d["last"] = {"label": lbl, "rev": int(pre["rev"]), "t": time.time()}
            d["busy"] = False
            S.write_mcp_log(_pdir(), pid_, d)
    finally:
        _busy(pid_, False)
    return {"ok": True, "undone": [e["label"] for e in target], "summary": "Geri alındı: " + "; ".join(e["label"] for e in target)}


# ================================================================ protokol
# ================================================================ B4: ton duzeltme + zamanlama + gam
def _bt():
    from app.core import beat_tune
    return beat_tune


RANGE_PROPS = {
    "track": TRACK, "clip_id": CLIP,
    "section": {"type": "string", "description": "Bölüm adı ya da kimliği (ör. 'Nakarat', 'Verse 2'); o bölümün aralığı"},
    "line": {"type": "integer", "description": "Söz satırı (0'dan; kb_words) — o satırın kelime aralığı"},
    "text": {"type": "string", "description": "Kelime / kelime dizisi — o kelimelerin aralığı"},
    "occurrence": {"type": "integer", "description": "Birden çok eşleşmede yalnız bu sıradaki (1'den)"},
    "start": {"type": "number", "description": "Aralık başı (sn)"}, "end": {"type": "number", "description": "Aralık sonu (sn)"},
    "pid": PID,
}


def _tune_range(pr: dict[str, Any], tr: dict[str, Any], section: str = "", line: int | None = None, text: str = "",
                occurrence: int | None = None, start: float | None = None, end: float | None = None) -> tuple[float, float, str] | None:
    """Bolum / soz satiri / kelime / zaman araligi -> (t0, t1, etiket) | None (tum kanal)."""
    if section:
        s = _section(pr, section)
        return float(s["start"]), float(s["end"]), str(s.get("name") or section)
    if line is not None or str(text or "").strip():
        rr = _ranges(pr, tr, text, occurrence, line, start, end)
        return min(a for a, _, _ in rr), max(b for _, b, _ in rr), ", ".join(x[2] for x in rr[:2])[:60]
    if start is not None and end is not None:
        if float(end) - float(start) < 0.01:
            raise ToolError("Aralık çok kısa.")
        return float(start), float(end), f"{_r(start, 2)}–{_r(end, 2)} sn"
    return None


def _tune_err(exc: Exception) -> ToolError:
    return ToolError(getattr(exc, "msg", None) or str(exc))


def _tune_clips(pr: dict[str, Any], tr: dict[str, Any], clip_id: str = "", rng: tuple[float, float, str] | None = None):
    BT = _bt()
    if clip_id:
        c = next((x for x in tr.get("clips") or [] if x.get("id") == clip_id), None)
        if c is None:
            raise ToolError(f"Klip bulunamadı: {clip_id}.")
        return [c]
    cl = BT.target_clips(tr, None, rng[0] if rng else None, rng[1] if rng else None)
    from app.core import beat_clips
    aud = {c.get("id") for c in beat_clips.stack_view(tr.get("clips") or [], expand=False)}
    cl = [c for c in cl if c.get("id") in aud]
    if not cl:
        raise ToolError(f"{tr.get('name')} kanalında (seçimde) klip yok.")
    return cl


@tool("kb_pitch_analyze", "Vokalin perdesini analiz eder (yazmaz): notalar (zaman, nota adı Türkçe/İngilizce, cent sapması, hedef), "
      "gam dışı nota oranı, ortalama cent sapması, en sorunlu notalar ve öneri metni. Kanalın duyulan klipleri ya da bölüm / "
      "satır / zaman aralığı.", {**RANGE_PROPS, "limit": {"type": "integer", "description": "En çok bu kadar nota listele (varsayılan 60)"},
                                 "wait": WAIT})
def kb_pitch_analyze(track: str = "vocal1", clip_id: str = "", section: str = "", line: int | None = None, text: str = "",
                     occurrence: int | None = None, start: float | None = None, end: float | None = None, limit: int = 60,
                     wait: float = JOB_WAIT, pid: str = "") -> dict:
    pr = load(pid)
    tr = _track(pr, track, "vocal1")
    rng = _tune_range(pr, tr, section, line, text, occurrence, start, end)
    cl = _tune_clips(pr, tr, clip_id, rng)
    BT = _bt()

    def run() -> dict:
        from app.core import beat_pitch
        notes, per = [], []
        allp = []
        scale = ""
        for c in cl:
            v = BT.clip_view(pr, tr, c, step=8)
            if not v.get("ok"):
                per.append({"clip_id": c["id"], "error": v.get("error")})
                continue
            scale = scale or v["scale"]
            for n in v["notes"]:
                if rng and (n["t1"] <= rng[0] or n["t0"] >= rng[1]):
                    continue
                notes.append({"id": n["id"], "clip_id": c["id"], "t0": n["t0"], "t1": n["t1"], "note": n["name"],
                              "note_tr": n["name_tr"], "cents": n["cents"], "target": n["target_name"],
                              "in_scale": n["in_scale"], **({"off": True} if n["off"] else {}), **({"manual": True} if n["manual"] else {})})
                allp.append({"id": n["id"], "t0": n["s0"], "t1": n["s1"], "midi": n["midi"], "voiced_ratio": 1.0})
            per.append({"clip_id": c["id"], "tune": v["tune"] if v["active"] else None, "after_cents": (v.get("after") or {}).get("mean_abs_cents")})
        if not allp:
            raise ToolError("Perdeli (sesli) nota bulunamadı (rap konuşma tonunda normal).")
        pcs = beat_pitch.parse_scale(scale.split(" ")[0]) if scale and scale != "kromatik" else None
        rep = beat_pitch.report(allp, pcs)
        vocal_key = beat_pitch.detect_key_notes(allp)
        return {"ok": True, "track": tr["id"], "range": list(rng) if rng else None, "scale": scale, "report": rep,
                "vocal_key": vocal_key.get("key"), "vocal_key_tr": vocal_key.get("tr"), "clips": per,
                "notes": notes[: max(1, int(limit or 60))], "notes_total": len(notes),
                "summary": beat_pitch.advice(rep, scale) + (f" Vokalin tahmini tonu: {vocal_key.get('key')} ({vocal_key.get('tr')})." if vocal_key.get("key") else "")}
    return start_job("pitch", run, wait)


@tool("kb_scale", "Proje gamı (tonu): action='get' göster; 'set' key ile ayarla (ör. 'Am', 'La minör', 'F#', 'kromatik'); "
      "'from_beat' beat'ten bul; 'from_vocal' vokalden bul (Krumhansl). set/from_*: proje tonu yazılır ve kanallardaki "
      "Graillon/MAutoPitch ton adımlarının allow_* gamı + yerleşik otomatik ton + klip ton düzeltmeleri yeni tona güncellenir; "
      "elle değiştirilmiş ('Özel') zincirler ezilmez, listelenir (force=true ile yine de güncellenir). apply=false: yalnız bul.", {
          "action": {"type": "string", "enum": ["get", "set", "from_beat", "from_vocal"]}, "key": S_,
          "track": TRACK, "force": B_, "apply": B_, "wait": WAIT, "pid": PID})
def kb_scale(action: str = "get", key: str = "", track: str = "vocal1", force: bool = False, apply: bool = True,
             wait: float = JOB_WAIT, pid: str = "") -> dict:
    from app.core import beat_pitch, beat_vstmap
    pr = load(pid)
    BT = _bt()
    if action == "get":
        k = beat_vstmap.project_key(pr)
        pk = beat_vstmap.parse_key(k) if k else None
        return {"ok": True, "key": k, "known": bool(k), "tr": beat_pitch.key_name(pk[0], pk[1], "tr") if pk else "",
                "notes": beat_vstmap.scale_notes(k) or "kromatik",
                "summary": f"Proje tonu: {k} ({beat_pitch.key_name(pk[0], pk[1], 'tr')})" if pk else "Proje tonu bilinmiyor (kromatik)."}

    def run() -> dict:
        if action == "set":
            k = str(key or "")
            if not k:
                raise ToolError("key ver (ör. 'Am', 'La minör', 'kromatik').")
            how = "elle"
        elif action in ("from_beat", "from_vocal"):
            d = BT.detect_scale(pr, "beat" if action == "from_beat" else "vocal", _track(pr, track, "vocal1")["id"])
            if not d.get("ok"):
                raise ToolError("Ton bulunamadı: " + _err_text(d.get("error")))
            k = d["key"]
            how = "beat'ten" if action == "from_beat" else f"vokalden ({d.get('notes')} nota, güven {d.get('confidence')})"
            if not apply:
                return {"ok": True, "key": k, "tr": d.get("tr"), "applied": False, "summary": f"Bulunan ton: {k} {how}."}
        else:
            raise ToolError("action: get | set | from_beat | from_vocal")
        box: dict[str, Any] = {}

        def fn(p):
            try:
                box["r"] = BT.apply_op(p, "scale_set", {"key": k, "force": bool(force)})
            except BT.OpError as exc:
                raise _tune_err(exc)
        mutate(pr["id"], f"Claude: proje tonu {k} ({how})", fn)
        r = box["r"]
        sy = r["sync"]
        msg = f"Proje tonu: {r['key'] or 'kromatik'} ({how}). {len(sy['updated'])} ton efekti güncellendi"
        if sy["flagged"]:
            msg += f"; {len(sy['flagged'])} efekt elle değiştirilmiş, ezilmedi (force=true ile güncellenir)"
        return {"ok": True, "key": r["key"], "updated": sy["updated"], "flagged": sy["flagged"], "clips": sy["clips"],
                "summary": msg + "."}
    return start_job("scale", run, wait)


@tool("kb_tune", "Ton düzeltme (yıkıcı değil; klip düzeyinde, render'da uygulanır). preset: 'Doğal' (güç 60, 60 ms, vibrato "
      "korunur) | 'Sıkı' (90/20/30) | 'Robot/Hyperpop' (100/0/0 sert). Ya da amount (0-100 güç), speed_ms (0 = sert/robot), "
      "humanize (0-100 vibrato koruma), formant (bool), scale ('auto' = proje tonu | 'Am' | 'kromatik'), on (A/B). "
      "action='remove' kaldırır. Seçim: clip_id ya da bölüm/satır/kelime/zaman aralığı (aralık klibin ortasındaysa o kısım "
      "ayrı klip yapılır: 'nakaratı daha sıkı tune et'), yoksa kanalın tüm klipleri. Canlı monitörde duyulmaz (çevrimdışı).", {
          **RANGE_PROPS, "preset": S_, "amount": N_, "speed_ms": N_, "humanize": N_, "formant": B_, "scale": S_, "on": B_,
          "action": {"type": "string", "enum": ["set", "remove"]}})
def kb_tune(track: str = "vocal1", clip_id: str = "", section: str = "", line: int | None = None, text: str = "",
            occurrence: int | None = None, start: float | None = None, end: float | None = None, preset: str = "",
            amount: float | None = None, speed_ms: float | None = None, humanize: float | None = None,
            formant: bool | None = None, scale: str | None = None, on: bool | None = None, action: str = "set",
            pid: str = "") -> dict:
    pr0 = load(pid)
    tr0 = _track(pr0, track, "vocal1")
    rng = _tune_range(pr0, tr0, section, line, text, occurrence, start, end)
    BT = _bt()
    if preset and not BT.preset_key(preset):
        raise ToolError("Önayar: Doğal, Sıkı ya da Robot/Hyperpop.")
    args: dict[str, Any] = {"track": tr0["id"], "preset": preset or None, "amount": amount, "speed_ms": speed_ms,
                            "humanize": humanize, "formant": formant, "scale": scale, "on": on}
    if clip_id:
        args["clip_ids"] = [clip_id]
    elif rng:
        args["t0"], args["t1"] = rng[0], rng[1]
    op = "tune_clear" if action == "remove" else "tune_set"
    if op == "tune_set" and not any(v is not None for k, v in args.items() if k not in ("track", "clip_ids", "t0", "t1")):
        args["preset"] = "dogal"
    box: dict[str, Any] = {}

    def fn(p):
        try:
            box["r"] = BT.apply_op(p, op, args)
        except BT.OpError as exc:
            raise _tune_err(exc)
    what = rng[2] if rng else (clip_id or tr0.get("name"))
    _, _ = mutate(pr0["id"], f"Claude: ton düzeltme {'kaldır' if op == 'tune_clear' else (preset or 'ayar')} ({what})", fn)
    r = box["r"]
    if op == "tune_clear":
        return {"ok": True, "clips": r["clips"], "summary": f"Ton düzeltme kaldırıldı ({len(r['clips'])} klip)."}
    t = r["tune"]
    return {"ok": True, "clips": r["clips"], "tune": t,
            "summary": f"Ton düzeltme {('açık' if t.get('on', True) else 'kapalı')}: güç {t['amount']:.0f}, hız {t['speed_ms']:.0f} ms, "
                       f"insanlık {t['humanize']:.0f}, gam {t['scale'] if t['scale'] != 'auto' else 'proje tonu ' + (t.get('auto_key') or '(bilinmiyor → vokalden)')} "
                       f"— {len(r['clips'])} klip. Dinlemek için kb_preview; ölçmek için kb_pitch_analyze."}


@tool("kb_formant", "Formant kaydırma (B6b; perde DEĞİŞMEZ, ses rengi değişir): semi -6..+6 yarım ton (+ ince/çocuk, "
      "- derin/dev). preserve: perde kaydırmada (ton düzeltme / elle yarım ton) formantı koru. scope='track' kanalın "
      "tamamına (alanı olmayan tüm klipler, sonra kaydedilenler dahil), yoksa clip_id ya da bölüm/satır/kelime/zaman "
      "aralığı (aralık klibin ortasındaysa o kısım ayrı klip yapılır), hiçbiri yoksa kanalın tüm klipleri. "
      "action='remove' ayarı kaldırır. Yıkıcı değil: render'da uygulanır, kaynak dosya değişmez.", {
          **RANGE_PROPS, "semi": N_, "preserve": B_, "scope": {"type": "string", "enum": ["clips", "track"]},
          "action": {"type": "string", "enum": ["set", "remove"]}})
def kb_formant(track: str = "vocal1", clip_id: str = "", section: str = "", line: int | None = None, text: str = "",
               occurrence: int | None = None, start: float | None = None, end: float | None = None,
               semi: float | None = None, preserve: bool | None = None, scope: str = "clips", action: str = "set",
               pid: str = "") -> dict:
    pr0 = load(pid)
    tr0 = _track(pr0, track, "vocal1")
    rng = None if scope == "track" else _tune_range(pr0, tr0, section, line, text, occurrence, start, end)
    if action != "remove" and semi is None and preserve is None:
        raise ToolError("semi (-6..+6) ya da preserve ver; kaldırmak için action='remove'.")
    args: dict[str, Any] = {"track": tr0["id"], "semi": semi, "preserve": preserve, "scope": scope}
    if clip_id and scope != "track":
        args["clip_ids"] = [clip_id]
    elif rng:
        args["t0"], args["t1"] = rng[0], rng[1]
    op = "formant_clear" if action == "remove" else "formant_set"
    BT = _bt()
    box: dict[str, Any] = {}

    def fn(p):
        try:
            box["r"] = BT.apply_op(p, op, args)
        except BT.OpError as exc:
            raise _tune_err(exc)
    what = "kanal" if scope == "track" else (rng[2] if rng else (clip_id or tr0.get("name")))
    mutate(pr0["id"], f"Claude: formant {'kaldır' if op == 'formant_clear' else ''} ({what})".replace("  ", " "), fn)
    r = box["r"]
    f = r.get("formant") or {}
    tgt = "kanal geneli" if r["scope"] == "track" else f"{len(r['clips'])} klip"
    if op == "formant_clear":
        return {"ok": True, "scope": r["scope"], "clips": r["clips"], "summary": f"Formant ayarı kaldırıldı ({tgt})."}
    sm = f.get("semi", 0.0)
    feel = "değişmez" if abs(sm) < 0.01 else ("daha ince/genç" if sm > 0 else "daha derin/iri")
    return {"ok": True, "scope": r["scope"], "clips": r["clips"], "formant": f,
            "summary": f"Formant {sm:+.1f} yarım ton (ses rengi {feel}, perde aynı), formantı koru "
                       f"{'açık' if f.get('preserve', True) else 'kapalı'} — {tgt}. Dinlemek için kb_preview."}


@tool("kb_tune_note", "Tek notayı düzeltir (BandLab Retune gibi). Nota: note_id (kb_pitch_analyze) ya da time (sn, o andaki nota) "
      "ya da text (+occurrence: o kelimenin notaları). target: hedef nota adı ('A3', 'La3', 'C#4') ya da MIDI sayısı; shift: "
      "yarım ton (+1/-1); action: 'off' (olduğu gibi bırak) | 'snap' (gama oturt) | 'reset' (otomatik).", {
          "track": TRACK, "note_id": S_, "time": N_, "text": S_, "occurrence": {"type": "integer"},
          "target": {"type": "string", "description": "Hedef nota: 'A3', 'La3', 'C#4' ya da MIDI sayısı ('57')"},
          "shift": {"type": "integer"},
          "action": {"type": "string", "enum": ["set", "off", "snap", "reset"]}, "pid": PID})
def kb_tune_note(track: str = "vocal1", note_id: str = "", time: float | None = None, text: str = "",
                 occurrence: int | None = None, target: Any = None, shift: int | None = None, action: str = "set",
                 pid: str = "") -> dict:
    from app.core import beat_pitch
    pr0 = load(pid)
    tr0 = _track(pr0, track, "vocal1")
    BT = _bt()
    picks: list[tuple[str, str, str]] = []           # (clip_id, note_id, ad)
    views: dict[str, dict[str, Any]] = {}

    def view(c):
        if c["id"] not in views:
            views[c["id"]] = BT.clip_view(pr0, tr0, c, step=50)
        return views[c["id"]]
    from app.core import beat_clips
    aud = [c for c in beat_clips.stack_view(tr0.get("clips") or [], expand=False) if c.get("path") and not c.get("muted")]
    if note_id:
        for c in aud:
            v = view(c)
            n = next((x for x in v.get("notes") or [] if x["id"] == note_id), None)
            if n:
                picks.append((c["id"], n["id"], n["name"]))
                break
    else:
        if time is not None:
            t0 = t1 = float(time)
        elif str(text or "").strip():
            rr = _ranges(pr0, tr0, text, occurrence, None, None, None, single=occurrence is None)
            t0, t1 = rr[0][0], rr[0][1]
        else:
            raise ToolError("Nota seç: note_id, time (sn) ya da text.")
        for c in aud:
            s, e = beat_clips.clip_bounds(c)
            if e < t0 or s > t1:
                continue
            for n in view(c).get("notes") or []:
                if (t0 == t1 and n["t0"] <= t0 <= n["t1"]) or (t0 != t1 and n["t1"] > t0 and n["t0"] < t1):
                    picks.append((c["id"], n["id"], n["name"]))
    if not picks:
        raise ToolError("Nota bulunamadı (o anda perdeli ses yok olabilir). kb_pitch_analyze ile notalara bak.")
    tgt = None
    if target is not None and str(target).strip():
        if isinstance(target, (int, float)) or str(target).strip().lstrip("-").replace(".", "", 1).isdigit():
            tgt = int(round(float(target)))
        else:
            ts = str(target).strip()
            import re as _re
            m = _re.match(r"^(.*?)(-?\d)$", ts)
            pc = beat_pitch._pc_of_name(m.group(1) if m else ts)
            if pc is None or not m:
                raise ToolError("target: nota + oktav ver (ör. 'A3', 'La3', 'C#4') ya da MIDI sayısı.")
            tgt = (int(m.group(2)) + 1) * 12 + pc
    act = action if action in ("off", "snap", "reset") else "set"
    if act == "set" and tgt is None and shift is None:
        raise ToolError("target, shift ya da action ver.")

    def fn(p):
        for cid, nid, _ in picks:
            try:
                BT.apply_op(p, "tune_note", {"track": tr0["id"], "clip_id": cid, "note_id": nid,
                                             "action": "" if act == "set" else act, "target": tgt, "shift": shift})
            except BT.OpError as exc:
                raise _tune_err(exc)
    what = {"off": "olduğu gibi", "snap": "gama oturt", "reset": "otomatik"}.get(act) or \
        (beat_pitch.note_name(tgt) if tgt is not None else f"{int(shift):+d} yarım ton")
    mutate(pr0["id"], f"Claude: nota {', '.join(x[2] for x in picks[:3])} → {what}", fn)
    return {"ok": True, "notes": [{"clip_id": a, "note_id": b, "note": n} for a, b, n in picks], "action": act,
            "summary": f"{len(picks)} nota → {what}."}


@tool("kb_timing_analyze", "Zamanlama analizi (yazmaz): kelime başına beat ızgarasına erken/geç (ms), elle zamanlı kelimeler "
      "(kilitli), özet (ortalama |ms|, sistematik kayma, en büyük). Bölüm/satır/zaman aralığıyla süzülebilir.", {
          **RANGE_PROPS, "grid": {"type": "string", "enum": ["1/8", "1/16", "1/8t", "1/16t"]}, "limit": {"type": "integer"}})
def kb_timing_analyze(track: str = "vocal1", clip_id: str = "", section: str = "", line: int | None = None, text: str = "",
                      occurrence: int | None = None, start: float | None = None, end: float | None = None,
                      grid: str = "1/16", limit: int = 120, pid: str = "") -> dict:
    pr = load(pid)
    tr = _track(pr, track, "vocal1")
    rng = _tune_range(pr, tr, section, line, text, occurrence, start, end)
    tv = _bt().timing_view(pr, tr, grid, rng[0] if rng else None, rng[1] if rng else None)
    if not tv["words"]:
        raise ToolError(f"{tr.get('name')}: kelime zamanı yok — önce kb_transcribe.")
    st = tv["stats"]
    worst = sorted(tv["words"], key=lambda w: -abs(w["dev_ms"]))[:8]
    return {"ok": True, "track": tr["id"], "grid": grid, "range": list(rng) if rng else None, "stats": st, "late": tv["late"],
            "early": tv["early"], "worst": worst, "words": tv["words"][: max(1, int(limit or 120))],
            "summary": f"{len(tv['words'])} kelime: ızgaraya ort. {st.get('mean_abs_ms')} ms (kayma {st.get('offset_ms')} ms), "
                       f"geç {tv['late']} · erken {tv['early']} (±15 ms dışı). Düzeltmek için kb_timing_fix."}


@tool("kb_timing_fix", "Kaymış heceleri beat'e oturtur (yıkıcı değil; klip başı/sonu ve klip uzunluğu sabit, esnetme 0.8-1.25). "
      "grid (1/8, 1/16, 1/8t, 1/16t), amount (0-100 çekme gücü, varsayılan 70), window_ms (yalnız bu kadar sapmayı düzelt, "
      "varsayılan 90; daha uzağı kasıtlı sayılır), min_ms (8). Kullanıcının ELLE zamanladığı kelimeler oynamaz — yalnız "
      "allow_manual_override=true ile. Bölüm/satır/zaman aralığı verilirse yalnız oradaki kelimeler. action='remove' kaldırır, "
      "action='toggle' + on: A/B.", {
          **RANGE_PROPS, "grid": {"type": "string", "enum": ["1/8", "1/16", "1/8t", "1/16t"]}, "amount": N_, "window_ms": N_,
          "min_ms": N_, "allow_manual_override": B_, "action": {"type": "string", "enum": ["fix", "remove", "toggle"]}, "on": B_})
def kb_timing_fix(track: str = "vocal1", clip_id: str = "", section: str = "", line: int | None = None, text: str = "",
                  occurrence: int | None = None, start: float | None = None, end: float | None = None, grid: str = "1/16",
                  amount: float | None = None, window_ms: float | None = None, min_ms: float | None = None,
                  allow_manual_override: bool = False, action: str = "fix", on: bool | None = None, pid: str = "") -> dict:
    pr0 = load(pid)
    tr0 = _track(pr0, track, "vocal1")
    rng = _tune_range(pr0, tr0, section, line, text, occurrence, start, end)
    BT = _bt()
    cl = _tune_clips(pr0, tr0, clip_id, rng)
    op = {"remove": "warp_clear", "toggle": "warp_toggle"}.get(action, "warp_fix")
    args: dict[str, Any] = {"track": tr0["id"], "clip_ids": [c["id"] for c in cl], "grid": grid, "amount": amount,
                            "window_ms": window_ms, "min_ms": min_ms, "allow_manual": bool(allow_manual_override), "on": on}
    if rng and op == "warp_fix":
        args["t0"], args["t1"] = rng[0], rng[1]
    box: dict[str, Any] = {}

    def fn(p):
        try:
            box["r"] = BT.apply_op(p, op, args)
        except BT.OpError as exc:
            raise _tune_err(exc)
    what = rng[2] if rng else (clip_id or tr0.get("name"))
    mutate(pr0["id"], f"Claude: ritme oturt {grid} ({what})" if op == "warp_fix" else f"Claude: zamanlama {action} ({what})", fn)
    r = box["r"]
    if op != "warp_fix":
        return {"ok": True, "clips": r["clips"], "summary": f"Zamanlama düzeltme: {action} ({len(r['clips'])} klip)."}
    rows = [{"clip_id": x["clip_id"], "source": x["source"], "fixed": x["fixed"], "manual_locked": x["manual"], "far": x["far"],
             "before_ms": x["before"].get("mean_abs_ms"), "after_ms": x["after"].get("mean_abs_ms")} for x in r["clips"]]
    fixed = sum(x["fixed"] for x in rows)
    man = sum(x["manual_locked"] for x in rows)
    b = [x["before_ms"] for x in rows if x["before_ms"] is not None]
    a = [x["after_ms"] for x in rows if x["after_ms"] is not None]
    return {"ok": True, "clips": rows,
            "summary": f"{fixed} hece/kelime ızgaraya çekildi ({grid}); sapma ~{_r(sum(b) / len(b), 1) if b else '?'} → "
                       f"~{_r(sum(a) / len(a), 1) if a else '?'} ms" + (f"; {man} elle zamanlı kelime kilitli kaldı" if man else "") +
                       ". kb_preview ile dinle; kb_undo ile geri al."}


INSTRUCTIONS = (
    "Kami Beat MCP: kullanıcının (Türkçe konuşur) vokal/beat projesini konuşarak miksler. Önce kb_summary ile projeye bak; "
    "kimlikleri (kanal id, klip id, deste id) oradan al. Kulakla duyamazsın: değişiklikten önce ve sonra kb_analyze_mix / "
    "kb_analyze_track / kb_compare_takes ile sayısal ölç ve yorumla; kullanıcıya dinlemesi için kb_preview yolu ver. "
    "Sözleri (kb_lyrics_set) asla değiştirme, olduğu gibi yaz; söz/kafiye önerme. Kelime düzeyi işler (kb_transcribe → kb_words, "
    "kb_comp_suggest, kb_delete_words, kb_move_words, kb_copy_words, kb_throw, kb_word_gain) kelime zamanlarına dayanır. "
    "Ton/zamanlama: kb_pitch_analyze → kb_tune (Doğal/Sıkı/Robot) / kb_tune_note; kb_scale (proje gamı); kb_timing_analyze → "
    "kb_timing_fix (elle zamanlı kelimeler kilitli). Master: kb_platforms → kb_master (platform / referansa göre / ton) → "
    "kb_master_report (LUFS, tepe, platform tahminleri; preview=true dinlemelik A/B) → kb_bounce ya da kb_export "
    "(tam şarkı, enstrümantal, akapella, canlı, stem, TikTok kesiti). Bus efektleri: kb_bus_fx. Her değişiklik Kami Beat penceresine 1 sn içinde yansır ve "
    "kb_undo ile geri alınır. B6b: kb_formant (perde aynı, ses rengi), kb_beat_key_tempo (beat tonu/temposu), kb_producer_tag "
    "(yapımcı etiketi tara/sil), kb_finish_song (yayına hazırlık listesi + bounce + çıktılar). B7: kb_coach (kayıt sonrası koç "
    "raporu: ritim/seviye/nefes/oda + 1-3 öneri, gelişim). B8a: kb_mashup (çok parçalı mashup katmanı, ton/tempo otomatik), "
    "kb_sample_flip (BPM/ton + döngü adayları → klip/chop), kb_chop (chop pedi), kb_drop (süpürme, break, riser/impact, "
    "pompa, saturasyon). B8b: kb_motion_fx (stutter, kelime tekrarı, adlib etiketi, ters adlib, tape-stop), kb_comedy "
    "(drunk, cırtlak, robot, hard tune, fry, dramatik outro), kb_meme (CC0 meme ses paleti), kb_style_convert ('drill yap': "
    "plan → uygula → kb_undo). Uzun işlerde job_id gelirse kb_job_status ile sor. Süreler saniye, seviyeler dB, pan -1..1.")


def _io():
    """Pencereli (PyInstaller) Kami.exe'de sys.stdin/stdout None olur: devralinan boru tutamaclarini ac."""
    if sys.stdin is not None and sys.stdout is not None:
        return sys.stdin.buffer, sys.stdout.buffer
    import ctypes
    import msvcrt
    k = ctypes.windll.kernel32
    fi = msvcrt.open_osfhandle(k.GetStdHandle(-10), os.O_RDONLY)
    fo = msvcrt.open_osfhandle(k.GetStdHandle(-11), 0)
    return os.fdopen(fi, "rb", buffering=0), os.fdopen(fo, "wb", buffering=0)


def call_tool(name: str, args: dict[str, Any] | None) -> dict[str, Any]:
    """Araci calistirir; MCP 'content' sonucunu dondurur (hata -> isError)."""
    t = TOOLS.get(name)
    if not t:
        return {"isError": True, "content": [{"type": "text", "text": f"Bilinmeyen araç: {name}"}]}
    try:
        res = t["fn"](**(args or {}))
        return {"content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False, separators=(",", ":"), default=str)}]}
    except ToolError as exc:
        return {"isError": True, "content": [{"type": "text", "text": str(exc)}]}
    except TypeError as exc:
        return {"isError": True, "content": [{"type": "text", "text": f"Parametre hatası: {exc}"}]}
    except Exception as exc:
        return {"isError": True, "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"[:600]}]}


def handle(msg: dict) -> dict | None:
    mid, method = msg.get("id"), msg.get("method", "")
    if mid is None:
        return None
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": (msg.get("params") or {}).get("protocolVersion") or PROTO,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "kami-beat", "version": "1.0"},
            "instructions": INSTRUCTIONS}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": [t["schema"] for t in TOOLS.values()]}}
    if method == "tools/call":
        prm = msg.get("params") or {}
        if prm.get("name", "") not in TOOLS:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "bilinmeyen araç"}}
        return {"jsonrpc": "2.0", "id": mid, "result": call_tool(prm.get("name", ""), prm.get("arguments") or {})}
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"yok: {method}"}}


def main() -> int:
    try:
        from app import paths
        paths.ensure_dirs()
    except Exception:
        pass
    fin, fout = _io()
    for raw in iter(fin.readline, b""):
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except ValueError:
            continue
        try:
            out = handle(msg)
        except Exception:
            out = {"jsonrpc": "2.0", "id": msg.get("id"), "error": {"code": -32603, "message": traceback.format_exc()[-400:]}}
        if out is not None:
            fout.write((json.dumps(out, ensure_ascii=False) + "\n").encode("utf-8"))
            fout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
