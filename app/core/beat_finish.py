"""Kami Beat B6b: "Sarkiyi bitir" sihirbazi — yayina hazirlik kontrol listesi + onayli uygulama.

finish_check(proj) deterministik kontrol listesi doner (projeye yazmaz). Her madde:
  {id, title, status: ok | fix | ask | warn | info, detail, fix: aciklama | None, choices?: [...]}
  - beat_end      : son vokalden sonra olcu sinirinda bitis (OUTRO_BARS olcu) + yumusak cikis (fade)
  - lead_silence  : bastaki sessizlik (ilk duyulan ses > LEAD_MAX sn ise tum zaman cizelgesi sola kayar)
  - vocal_chain   : zincirsiz vokal kanallari -> onerilen varsayilan zincir (vocal1: Temiz Rap, digerleri: rol/ada gore)
  - levels        : on-master miks tepe seviyesi (kirpma) -> tum kanallar ayni dB kisilir; ham kayitta kirpma yalniz bildirilir
  - master_target : master platform hedefi secilmemisse SORULUR (choices: platformlar)
  - lyrics        : soz / satir zamani eksikleri YALNIZ bildirilir (metin asla degismez)
finish_fix(proj, items) secilen duzeltmeleri yerinde uygular. finish_apply(pid, ...) = surum (B5b) -> duzeltmeler
(MCP gunlugu: geri alinabilir) -> bounce -> secilen ciktilar (B5a beat_exports) -> ozet rapor.
"""
from __future__ import annotations

import logging
import math
import os
import re
from typing import Any, Callable

log = logging.getLogger(__name__)

OUTRO_BARS = 2
END_SLACK_BARS = 4
LEAD_MAX = 0.3
LEAD_KEEP = 0.05
FADE_MIN = 1.5
PEAK_TARGET_DB = -3.0
PEAK_FIX_DB = 0.0
SILENCE_DB = -45.0
FIXABLE = ("beat_end", "lead_silence", "vocal_chain", "levels", "master_target")


def _num(v: Any, d: float = 0.0) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return d
    return x if math.isfinite(x) else d


def _fmt(t: float) -> str:
    t = max(0.0, float(t))
    return f"{int(t // 60)}:{t % 60:04.1f}"


def _audible(tr: dict[str, Any]) -> list[dict[str, Any]]:
    from app.core import beat_clips
    return [c for c in beat_clips.stack_view(tr.get("clips") or []) if c.get("path") and not c.get("muted")]


def _tracks_on(proj: dict[str, Any]) -> list[dict[str, Any]]:
    trs = [t for t in proj.get("tracks") or [] if isinstance(t, dict)]
    solo = [t for t in trs if t.get("solo")]
    return [t for t in (solo or trs) if not t.get("mute")]


def bar_len(proj: dict[str, Any]) -> float:
    bpm = _num(proj.get("bpm"), 120.0) or 120.0
    return 240.0 / bpm


def grid_origin(proj: dict[str, Any]) -> float:
    if "grid_offset" in proj:
        return _num(proj.get("grid_offset"), 0.0)
    from app.core import beat_clips
    starts = [beat_clips.clip_bounds(c)[0] for t in proj.get("tracks") or [] if t.get("role") == "beat" for c in _audible(t)]
    return min(starts) if starts else 0.0


def bar_ceil(proj: dict[str, Any], t: float) -> float:
    o, b = grid_origin(proj), bar_len(proj)
    return o + math.ceil((t - o) / b - 1e-6) * b


def song_marks(proj: dict[str, Any]) -> dict[str, Any]:
    from app.core import beat_clips
    beat_end, last_v, first_v = 0.0, 0.0, None
    end_clips: list[dict[str, Any]] = []
    for tr in _tracks_on(proj):
        for c in _audible(tr):
            s, e = beat_clips.clip_bounds(c)
            if tr.get("role") == "beat":
                if e > beat_end + 1e-6:
                    beat_end, end_clips = e, [c]
                elif abs(e - beat_end) <= 1e-6:
                    end_clips.append(c)
            else:
                last_v = max(last_v, e)
                first_v = s if first_v is None else min(first_v, s)
    return {"beat_end": beat_end, "last_vocal": last_v, "first_vocal": first_v, "end_clips": end_clips}


def _first_sound(c: dict[str, Any], max_s: float = 15.0) -> float | None:
    """Klipte ilk duyulan sesin zaman cizelgesindeki yeri (SILENCE_DB esigi, 20 ms cerceve)."""
    import numpy as np
    from app.core import beat_studio
    try:
        x, _ = beat_studio._read_audio_np(str(c.get("path") or ""), 8000)
    except Exception:
        return None
    a = int(_num(c.get("src_in")) * 8000)
    b = min(len(x), int((_num(c.get("src_in")) + max_s) * 8000), int(_num(c.get("src_out")) * 8000))
    m = np.abs(x[a:b]).max(axis=1) if b > a else np.zeros(0)
    W = 160
    n = len(m) // W
    if n == 0:
        return None
    lv = 20 * np.log10(1e-9 + m[: n * W].reshape(n, W).max(axis=1))
    hit = np.where(lv > SILENCE_DB)[0]
    if not len(hit):
        return None
    return _num(c.get("start")) + hit[0] * W / 8000.0


def _default_preset(tr: dict[str, Any]) -> str:
    nm = f"{tr.get('id', '')} {tr.get('name', '')}".lower()
    if re.search(r"adlib|ad-lib|back|koro|harmon|double|dbl", nm):
        return "melodic_trap"
    return "clean_rap"


def _clip_runs(path: str, a: float, b: float) -> int:
    """Ham kayitta kirpilmis (|x| >= 0.999) ornek obegi sayisi."""
    import numpy as np
    from app.core import beat_studio
    try:
        x, _ = beat_studio._read_audio_np(path, 48000)
    except Exception:
        return 0
    seg = np.abs(x[int(a * 48000): int(b * 48000)]).max(axis=1) if len(x) else np.zeros(0)
    hot = seg >= 0.999
    if not hot.any():
        return 0
    return int(np.count_nonzero(np.diff(hot.astype(np.int8)) == 1) + (1 if hot[0] else 0))


def _mix_peak(proj: dict[str, Any]) -> float | None:
    import numpy as np
    from app.core import beat_studio
    try:
        mix = beat_studio.mix_array(proj, 48000, {}, str(proj.get("id") or ""))
    except Exception:
        log.debug("finish: miks render edilemedi", exc_info=True)
        return None
    if mix is None or not len(mix):
        return None
    return float(20 * np.log10(1e-12 + float(np.max(np.abs(mix)))))


# ---------------------------------------------------------------- kontrol
def finish_check(proj: dict[str, Any], measure_levels: bool = True) -> dict[str, Any]:
    from app.core import beat_fx, beat_master
    items: list[dict[str, Any]] = []
    mk = song_marks(proj)
    bar = bar_len(proj)
    # 1) beat sonu
    if mk["beat_end"] <= 0:
        items.append({"id": "beat_end", "title": "Beat'in sonu", "status": "warn", "detail": "Beat kanalında duyulan klip yok.", "fix": None})
    elif mk["last_vocal"] <= 0:
        items.append({"id": "beat_end", "title": "Beat'in sonu", "status": "info",
                      "detail": "Vokal yok — bitiş noktası vokale göre seçilemez.", "fix": None})
    elif mk["beat_end"] < mk["last_vocal"] - 0.05:
        items.append({"id": "beat_end", "title": "Beat'in sonu", "status": "warn",
                      "detail": f"Son vokal ({_fmt(mk['last_vocal'])}) beat bittikten ({_fmt(mk['beat_end'])}) sonra sürüyor.", "fix": None})
    else:
        target = min(mk["beat_end"], bar_ceil(proj, mk["last_vocal"]) + OUTRO_BARS * bar)
        fade = max(FADE_MIN, min(bar, target - mk["last_vocal"])) if target - mk["last_vocal"] >= FADE_MIN else max(0.3, target - mk["last_vocal"])
        cur_fade = max([_num(c.get("fade_out")) for c in mk["end_clips"]] or [0.0])
        too_long = mk["beat_end"] > bar_ceil(proj, mk["last_vocal"]) + END_SLACK_BARS * bar + 0.05
        if not too_long and cur_fade >= min(fade, 1.0) - 1e-6:
            items.append({"id": "beat_end", "title": "Beat'in sonu", "status": "ok",
                          "detail": f"Beat {_fmt(mk['beat_end'])}'de bitiyor (son vokal {_fmt(mk['last_vocal'])}), {cur_fade:.1f} sn fade var.", "fix": None})
        else:
            what = (f"Beat {_fmt(mk['beat_end'])}'e kadar sürüyor, son vokal {_fmt(mk['last_vocal'])}." if too_long
                    else f"Beat sonunda yumuşak çıkış yok (fade {cur_fade:.1f} sn).")
            items.append({"id": "beat_end", "title": "Beat'in sonu", "status": "fix", "detail": what,
                          "fix": f"{_fmt(target)}'de ölçü başında bitir (son vokalden {OUTRO_BARS} ölçü sonra) + {fade:.1f} sn fade.",
                          "plan": {"end": round(target, 6), "fade": round(fade, 3)}})
    # 2) bastaki sessizlik
    firsts = []
    for tr in _tracks_on(proj):
        for c in _audible(tr):
            if tr.get("role") == "beat":
                fs = _first_sound(c)
                if fs is not None:
                    firsts.append(fs)
            else:
                firsts.append(_num(c.get("start")))
    if firsts:
        first = min(firsts)
        if first > LEAD_MAX:
            d = round(first - LEAD_KEEP, 6)
            items.append({"id": "lead_silence", "title": "Baştaki sessizlik", "status": "fix",
                          "detail": f"İlk ses {first:.2f} sn'de başlıyor.",
                          "fix": f"Tüm zaman çizelgesi {d:.2f} sn sola kayar (bölümler, döngü, söz zamanları dahil).",
                          "plan": {"shift": d}})
        else:
            items.append({"id": "lead_silence", "title": "Baştaki sessizlik", "status": "ok",
                          "detail": f"İlk ses {first:.2f} sn'de.", "fix": None})
    # 3) vokal zincirleri
    bare = [t for t in proj.get("tracks") or [] if t.get("role") not in ("beat", "sample") and _audible(t)
            and not beat_fx.active_fx(t.get("fx")) and not t.get("mute")]
    if bare:
        from app.core import beat_studio
        names = ", ".join(f"{t.get('name') or t['id']} → {beat_studio.VOCAL_PRESETS[_default_preset(t)]['name']}" for t in bare)
        items.append({"id": "vocal_chain", "title": "Vokal zincirleri", "status": "fix",
                      "detail": f"Zincirsiz vokal kanalı: {len(bare)}.", "fix": f"Önerilen zincir: {names}.",
                      "plan": {"tracks": {t["id"]: _default_preset(t) for t in bare}}})
    else:
        items.append({"id": "vocal_chain", "title": "Vokal zincirleri", "status": "ok",
                      "detail": "Kaydı olan her vokal kanalında zincir var.", "fix": None})
    # 4) seviye / kirpma
    raw = []
    for tr in _tracks_on(proj):
        if tr.get("role") == "beat":
            continue
        for c in _audible(tr):
            k = _clip_runs(str(c["path"]), _num(c.get("src_in")), _num(c.get("src_out")))
            if k:
                raw.append({"track": tr.get("name") or tr["id"], "clip_id": c.get("id"), "runs": k})
    peak = _mix_peak(proj) if measure_levels else None
    detail = []
    if peak is not None:
        detail.append(f"Master öncesi miks tepesi {peak:+.1f} dBFS")
    if raw:
        detail.append("ham kayıtta kırpılma: " + ", ".join(f"{r['track']} ({r['runs']} yer)" for r in raw[:5])
                      + " — düzeltilemez, yeniden kayıt önerilir")
    if peak is not None and peak > PEAK_FIX_DB:
        g = round(PEAK_TARGET_DB - peak, 1)
        items.append({"id": "levels", "title": "Seviye / kırpma", "status": "fix", "detail": "; ".join(detail) + ".",
                      "fix": f"Tüm kanallar {g:+.1f} dB (miks tepesi {PEAK_TARGET_DB:.0f} dBFS; master hedef LUFS'a yine getirir).",
                      "plan": {"gain_db": g}, "raw_clipping": raw})
    else:
        items.append({"id": "levels", "title": "Seviye / kırpma", "status": "warn" if raw else "ok",
                      "detail": ("; ".join(detail) or "Ölçülmedi") + ".", "fix": None, "raw_clipping": raw})
    # 5) master hedefi
    m = proj.get("master") if isinstance(proj.get("master"), dict) else {}
    cfg = beat_master.normalize(m)
    if m.get("target_set") or cfg["preset"] != "genel":
        items.append({"id": "master_target", "title": "Master hedefi", "status": "ok",
                      "detail": beat_master.describe(cfg), "fix": None})
    else:
        items.append({"id": "master_target", "title": "Master hedefi", "status": "ask",
                      "detail": "Platform hedefi seçilmemiş (genel -14 LUFS kullanılıyor).",
                      "fix": "Hedef platformu seç (Spotify, YouTube, Apple Music …).",
                      "choices": [{"id": p["id"], "name": p.get("name", p["id"]), "lufs": p.get("lufs"), "tp": p.get("tp")}
                                  for p in beat_master.platforms_table()]})
    # 6) sozler (yalniz bildirim)
    text = str(proj.get("lyrics") or "")
    lines = [ln for ln in text.splitlines() if ln.strip() and not re.match(r"^\s*\[.*\]\s*$", ln)]
    anchors = ((proj.get("lyric_times") or {}).get("anchors") or []) if isinstance(proj.get("lyric_times"), dict) else []
    if not lines:
        items.append({"id": "lyrics", "title": "Sözler", "status": "info",
                      "detail": "Söz metni yok (künye / lyric video için eklenebilir). Metin otomatik değiştirilmez.", "fix": None})
    elif not anchors:
        items.append({"id": "lyrics", "title": "Sözler", "status": "info",
                      "detail": f"{len(lines)} satır söz var, satır zamanı yok (teleprompter / lyric video için zamanla). "
                                "Metin değiştirilmez.", "fix": None})
    else:
        timed = {int(a.get("line", -1)) for a in anchors if isinstance(a, dict)}
        miss = len([i for i in range(len(lines)) if i not in timed])
        items.append({"id": "lyrics", "title": "Sözler", "status": "info" if miss else "ok",
                      "detail": (f"{miss}/{len(lines)} satırın zamanı yok (yalnız bildirim; metin değişmez)." if miss
                                 else f"{len(lines)} satır, zamanlar tamam."), "fix": None})
    todo = [i for i in items if i["status"] in ("fix", "ask")]
    return {"ok": True, "items": items, "fixable": [i["id"] for i in todo],
            "summary": ("Yayına hazır görünüyor." if not todo else f"{len(todo)} madde öneri bekliyor: " +
                        ", ".join(i["title"] for i in todo) + ".")}


# ---------------------------------------------------------------- uygulama
def _shift_timeline(proj: dict[str, Any], d: float) -> None:
    from app.core import beat_mixbus
    for tr in proj.get("tracks") or []:
        for c in tr.get("clips") or []:
            s = _num(c.get("start"))
            if s >= d:
                c["start"] = round(s - d, 6)
            else:
                cut = d - s
                c["src_in"] = round(_num(c.get("src_in")) + cut, 6)
                c["start"] = 0.0
                c["fade_in"] = max(0.0, _num(c.get("fade_in")) - cut)
        if isinstance(tr.get("automation"), dict):
            a = beat_mixbus.normalize_automation(tr["automation"])
            tr["automation"] = dict(tr["automation"], **{k: [[round(max(0.0, p[0] - d), 6), p[1]] for p in v] for k, v in a.items()})
    for s in proj.get("sections") or []:
        for k in ("start", "end"):
            if k in s:
                s[k] = round(max(0.0, _num(s[k]) - d), 6)
    if "grid_offset" in proj:
        proj["grid_offset"] = round(_num(proj["grid_offset"]) - d, 6)
    lp = proj.get("loop")
    if isinstance(lp, dict):
        for k in ("start", "end"):
            if k in lp:
                lp[k] = round(max(0.0, _num(lp[k]) - d), 6)
    lt = proj.get("lyric_times")
    if isinstance(lt, dict):
        for a in lt.get("anchors") or []:
            if isinstance(a, dict) and "t" in a:
                a["t"] = round(max(0.0, _num(a["t"]) - d), 6)


def _norm_items(items: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for it in items or []:
        if isinstance(it, str):
            out[it] = None
        elif isinstance(it, dict) and it.get("id"):
            out[str(it["id"])] = it.get("value")
    return out


def finish_fix(proj: dict[str, Any], items: Any, check: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Secilen maddeleri (id listesi ya da {id, value}) kontrolun planina gore yerinde uygular. Soz metnine dokunmaz.
    Sira: bastaki sessizlik (kaydirma) -> beat sonu (kaydirmadan sonra yeniden hesap) -> zincir -> seviye -> master."""
    from app.core import beat_clips, beat_studio
    want = _norm_items(items)
    done: list[dict[str, Any]] = []
    chk = check or finish_check(proj, measure_levels="levels" in want)
    by = {i["id"]: i for i in chk["items"]}
    if "lead_silence" in want and by.get("lead_silence", {}).get("status") == "fix":
        d = float(by["lead_silence"]["plan"]["shift"])
        _shift_timeline(proj, d)
        done.append({"id": "lead_silence", "done": f"Zaman çizelgesi {d:.2f} sn sola kaydı."})
        if "beat_end" in want:
            by["beat_end"] = next(i for i in finish_check(proj, measure_levels=False)["items"] if i["id"] == "beat_end")
    if "beat_end" in want and by.get("beat_end", {}).get("status") == "fix":
        end, fade = float(by["beat_end"]["plan"]["end"]), float(by["beat_end"]["plan"]["fade"])
        n = 0
        for tr in proj.get("tracks") or []:
            if tr.get("role") != "beat":
                continue
            for c in tr.get("clips") or []:
                s, e = beat_clips.clip_bounds(c)
                if s >= end - 1e-6:
                    c["muted"] = True
                    n += 1
                elif e > end + 1e-6 or abs(e - end) <= 1e-6:
                    c["src_out"] = round(_num(c.get("src_in")) + (end - s), 6)
                    c["fade_out"] = round(min(fade, end - s), 6)
                    n += 1
        done.append({"id": "beat_end", "done": f"Beat {_fmt(end)}'de bitiyor, {fade:.1f} sn fade ({n} klip)."})
    if "vocal_chain" in want and by.get("vocal_chain", {}).get("status") == "fix":
        names = []
        for tid, key in by["vocal_chain"]["plan"]["tracks"].items():
            tr = next((t for t in proj.get("tracks") or [] if t.get("id") == tid), None)
            if tr is None or key not in beat_studio.VOCAL_PRESETS:
                continue
            tr["fx"] = [dict(f) for f in beat_studio.VOCAL_PRESETS[key]["fx"]]
            tr["preset"] = key
            names.append(f"{tr.get('name') or tid}: {beat_studio.VOCAL_PRESETS[key]['name']}")
        done.append({"id": "vocal_chain", "done": "Zincir: " + "; ".join(names)})
    if "levels" in want and by.get("levels", {}).get("status") == "fix":
        g = float(by["levels"]["plan"]["gain_db"])
        for tr in proj.get("tracks") or []:
            tr["volume_db"] = round(_num(tr.get("volume_db")) + g, 2)
        done.append({"id": "levels", "done": f"Tüm kanallar {g:+.1f} dB."})
    if "master_target" in want and by.get("master_target", {}).get("status") == "ask":
        val = want["master_target"]
        from app.core import beat_master
        ids = {p["id"] for p in beat_master.platforms_table()}
        if val in ids:
            m = dict(proj.get("master") or {})
            m["preset"] = val
            m["target_set"] = True
            proj["master"] = m
            done.append({"id": "master_target", "done": f"Master hedefi: {beat_master.describe(beat_master.normalize(m))}"})
        else:
            done.append({"id": "master_target", "skipped": "Hedef seçilmedi (platform kimliği ver)."})
    return done


def finish_apply(pid: str, items: Any, outputs: dict[str, Any] | None = None, do_bounce: bool = True,
                 progress: Callable[[float, str], None] | None = None, mutator: Callable | None = None) -> dict[str, Any]:
    """Surum -> duzeltmeler (mutator: MCP gunluklu kayit, geri alinabilir) -> bounce -> ciktilar -> ozet."""
    from app.core import beat_exports, beat_studio, beat_versions
    prog = progress or (lambda f, s: None)
    ld = beat_studio.load_project(pid)
    if not ld.get("ok"):
        return {"ok": False, "error": ld.get("error") or "not_found"}
    lyr0 = ld["project"].get("lyrics")
    prog(0.02, "Sürüm kaydediliyor…")
    ver = beat_versions.save(pid, "Şarkıyı bitir öncesi", "finish", dedupe=False)
    box: dict[str, Any] = {}

    def fn(pr):
        box["done"] = finish_fix(pr, items)
        return box["done"]
    prog(0.1, "Düzeltmeler uygulanıyor…")
    if mutator is None:
        pr = ld["project"]
        fn(pr)
        r = beat_studio.save_project(pr)
        if not r.get("ok"):
            return {"ok": False, "error": r.get("error")}
    else:
        mutator(pid, "Şarkıyı bitir", fn)
    proj = beat_studio.load_project(pid)["project"]
    res: dict[str, Any] = {"ok": True, "version": (ver.get("version") or {}).get("name"), "applied": box.get("done") or [],
                           "lyrics_unchanged": proj.get("lyrics") == lyr0}      # soz metni asla degismez
    if do_bounce:
        prog(0.3, "Bounce…")
        b = beat_studio.bounce(pid)
        res["bounce"] = {k: b.get(k) for k in ("ok", "path", "lufs", "peak_db", "duration", "error")}
        if b.get("master"):
            res["bounce"]["master"] = b["master"].get("summary")
    if outputs and outputs.get("kinds"):
        prog(0.6, "Çıktılar hazırlanıyor…")
        proj = beat_studio.load_project(pid)["project"]
        try:
            ex = beat_exports.run(proj, outputs, lambda f, s: prog(0.6 + 0.38 * f, s))
            res["exports"] = {"folder": ex.get("folder"), "files": [{k: f.get(k) for k in ("kind", "name", "path", "lufs")}
                                                                    for f in ex.get("files") or []],
                              "warnings": ex.get("warnings") or []}
        except Exception as exc:
            log.warning("finish: ciktilar uretilemedi", exc_info=True)
            res["exports"] = {"error": str(exc)[:200]}
    chk = finish_check(beat_studio.load_project(pid)["project"], measure_levels=False)
    res["after"] = [{"id": i["id"], "status": i["status"]} for i in chk["items"]]
    lines = [a.get("done") or a.get("skipped") or "" for a in res["applied"]]
    if res.get("bounce", {}).get("ok"):
        lines.append(f"Bounce: {os.path.basename(str(res['bounce'].get('path') or ''))} ({res['bounce'].get('lufs')} LUFS)")
    if res.get("exports", {}).get("files"):
        lines.append(f"Çıktılar: {len(res['exports']['files'])} dosya → {res['exports']['folder']}")
    res["summary"] = " · ".join(x for x in lines if x) or "Uygulanacak değişiklik yoktu."
    prog(1.0, "Bitti")
    return res
