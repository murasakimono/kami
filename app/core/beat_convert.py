"""Kami Beat B8b: tarz donusturucu — "Bunu drill yap", "hyperpop yap", lo-fi, slowed + reverb, nightcore, phonk.

Her donusum bir ONAYAR listesidir (adimlar + parametreler). Akis: plan(proj, hedef) -> kullaniciya gosterilir ->
apply (MCP/arayuz: once B5b surumu, tek mutate = tek geri al adimi) -> kb_undo / arayuz geri al ile tek adimda geri.
Plan deterministiktir (ayni proje + hedef -> ayni adimlar); kaynak dosyalar degismez (beat ton/tempo B6b islenmis
kopya uretir), soz metnine dokunulmaz.

Adim turleri
  tempo_key   B6b beat ton/tempo (beat_beatproc.set_key_tempo): bpm (ILK tempoya gore hedef), semi (ilk tona gore),
              vocals: keep | move | stretch (slowed/nightcore'da vokal de yeni tempoya oturur)
  vocal_style B2 vokal zinciri tarzi (beat_style.resolve + kanal alanlari; kurulu VST yoksa yerlesik)
  track_fx    kanala yerlesik efektler (EQ, saturasyon, reverb, wow, perde+formant); 'convert' etiketli -> yeni bir
              donusum oncekinin modullerini kaldirip kendi modullerini koyar (ust uste binmez)
  master      B5a master 'style' modu: ton (sicak/parlak/vurus) + glue + genislik
Drill: tempo 140-145 bandina (yari zaman hissi icin 71 de esdeger; ilk tempoya en yakin oran), karanlik vokal
zinciri, beat'te hi-hat vurgusu (9 kHz raf +2 dB) ve vurus tonu. 808 kayan bas URETILMEZ (beat uretmiyoruz).
"""
from __future__ import annotations

import copy
import math
from typing import Any

TARGETS: dict[str, dict[str, Any]] = {
    "drill": {"label": "Drill", "desc": "140-145 BPM yarım zaman hissi, karanlık sert vokal, kısa delay, hi-hat vurgusu."},
    "hyperpop": {"label": "Hyperpop", "desc": "Hızlandırma + perde yukarı + abartı autotune + parlak/doygun zincir."},
    "lofi": {"label": "Lo-fi", "desc": "Biraz yavaş, dar bant, bant doygunluğu ve hafif wow, sıcak master."},
    "slowed_reverb": {"label": "Slowed + reverb", "desc": "%85 hız, perde aşağı (plak gibi), büyük reverb."},
    "nightcore": {"label": "Nightcore", "desc": "%125 hız, perde yukarı (vokal dahil), parlak master."},
    "phonk": {"label": "Phonk", "desc": "130-145 BPM, Memphis bandı, ağır saturasyon, dolgun alt uç."},
}
_ALIASES = {"drill": "drill", "hyperpop": "hyperpop", "lo-fi": "lofi", "lofi": "lofi", "lo fi": "lofi",
            "slowed": "slowed_reverb", "slowed+reverb": "slowed_reverb", "slowed + reverb": "slowed_reverb",
            "slowed_reverb": "slowed_reverb", "nightcore": "nightcore", "sped up": "nightcore", "spedup": "nightcore",
            "phonk": "phonk"}
VOCAL_PRESET = {"drill": "karanlik_drill", "hyperpop": "hyperpop", "lofi": "lofi", "slowed_reverb": "soft",
                "nightcore": "temiz_trap", "phonk": "phonk"}


class ConvertError(Exception):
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


def target_id(t: str) -> str:
    k = _ALIASES.get(str(t or "").strip().lower())
    if not k:
        raise ConvertError("bad_target", "hedef: " + " | ".join(TARGETS))
    return k


def _semi_of_ratio(r: float) -> float:
    return round(12.0 * math.log2(r), 2)


def _nearest_tempo(bpm0: float, choices: tuple[float, ...]) -> float:
    return min(choices, key=lambda c: (abs(math.log2(c / bpm0)), c))


def vocal_track_ids(proj: dict[str, Any]) -> list[str]:
    """Ana vokal kanallari (rol vocal, katman olmayan; klibi olan ya da vocal1)."""
    out = []
    for t in proj.get("tracks") or []:
        if t.get("role") == "vocal" and not t.get("layer_of") and (t.get("clips") or t.get("id") == "vocal1"):
            out.append(t["id"])
    return out


def beat_track_ids(proj: dict[str, Any]) -> list[str]:
    return [t["id"] for t in proj.get("tracks") or [] if t.get("role") == "beat"]


def _fx(kind: str, **kw: Any) -> dict[str, Any]:
    return {"type": kind, **kw}


def plan(proj: dict[str, Any], target: str, intensity: float = 50.0) -> dict[str, Any]:
    """Deterministik donusum plani (proje degismez)."""
    from app.core import beat_beatproc as BP
    tgt = target_id(target)
    st = BP.kt_state(proj)
    bpm0, semi0 = st["bpm0"], st["semi"]
    has_beat = any(c.get("path") for tr in BP.beat_tracks(proj) for c in tr.get("clips") or [])
    has_voc = any(c.get("path") for tid in vocal_track_ids(proj) for tr in proj.get("tracks") or []
                  if tr.get("id") == tid for c in tr.get("clips") or [])
    beats, vocs = beat_track_ids(proj), vocal_track_ids(proj)
    steps: list[dict[str, Any]] = []
    notes: list[str] = []
    ratio, semi, vocals_mode = 1.0, semi0, "keep"
    if tgt == "drill":
        ratio = _nearest_tempo(bpm0, (142.0, 71.0)) / bpm0
    elif tgt == "phonk":
        ratio = 1.0 if (130.0 <= bpm0 <= 145.0 or 65.0 <= bpm0 <= 72.5) else _nearest_tempo(bpm0, (140.0, 70.0)) / bpm0
    elif tgt == "hyperpop":
        ratio, semi = 1.15, 2.0
    elif tgt == "lofi":
        ratio = 0.9
    elif tgt == "slowed_reverb":
        ratio, semi, vocals_mode = 0.85, _semi_of_ratio(0.85), "stretch"
    elif tgt == "nightcore":
        ratio, semi, vocals_mode = 1.25, _semi_of_ratio(1.25), "stretch"
    ratio = max(BP.RATIO_MIN, min(BP.RATIO_MAX, ratio))
    semi = max(-BP.SEMI_MAX, min(BP.SEMI_MAX, semi))
    new_bpm = round(bpm0 * ratio, 2)
    if not has_voc and vocals_mode == "stretch":
        vocals_mode = "keep"
    if has_beat and (abs(ratio - st["ratio"]) > 1e-4 or abs(semi - semi0) > 0.004):
        steps.append({"kind": "tempo_key", "bpm": new_bpm, "semi": round(semi, 2), "vocals": vocals_mode,
                      "label": f"Beat {bpm0:g} → {new_bpm:g} BPM, ton {semi:+.2f} yt" +
                               (" (vokal yeni tempoya oturur)" if vocals_mode != "keep" else "")})
    elif not has_beat:
        notes.append("Beat kanalında klip yok: tempo/ton adımı atlandı.")
    if abs(ratio - 1.0) > 0.2:
        notes.append("Tempo %20'den fazla değişiyor: Rubber Band yapaylığı duyulabilir.")
    vp = VOCAL_PRESET[tgt]
    for tid in vocs:
        steps.append({"kind": "vocal_style", "track": tid, "preset": vp, "intensity": float(intensity),
                      "label": f"{tid}: vokal zinciri '{vp}'"})
    vfx: list[dict[str, Any]] = []
    bfx: list[dict[str, Any]] = []
    master: dict[str, Any] = {"mode": "style"}
    if tgt == "drill":
        bfx = [_fx("highshelf", cutoff_hz=9000.0, gain_db=2.0, q=0.707), _fx("lowshelf", cutoff_hz=90.0, gain_db=1.5, q=0.707)]
        master.update(tone="vurus", glue=40.0, width=55.0)
    elif tgt == "phonk":
        bfx = [_fx("distortion", drive_db=10.0), _fx("lowshelf", cutoff_hz=80.0, gain_db=3.0, q=0.707)]
        master.update(tone="vurus", glue=50.0, width=50.0)
    elif tgt == "hyperpop":
        bfx = [_fx("distortion", drive_db=4.0), _fx("highshelf", cutoff_hz=8000.0, gain_db=3.0, q=0.707)]
        master.update(tone="parlak", glue=40.0, width=75.0)
    elif tgt == "lofi":
        bfx = [_fx("highpass", cutoff_hz=70.0), _fx("lowpass", cutoff_hz=5500.0), _fx("distortion", drive_db=6.0),
               _fx("drunk", depth_cents=12.0, rate_hz=0.5)]
        master.update(tone="sicak", glue=30.0, width=40.0)
    elif tgt == "slowed_reverb":
        bfx = [_fx("reverb", room_size=0.85, damping=0.4, wet_level=0.25, dry_level=0.85, width=1.0)]
        vfx = [_fx("voice_shift", semitones=semi, window_ms=50.0),
               _fx("reverb", room_size=0.9, damping=0.4, wet_level=0.35, dry_level=0.85, width=1.0)]
        master.update(tone="sicak", glue=20.0, width=60.0)
    elif tgt == "nightcore":
        bfx = [_fx("highshelf", cutoff_hz=8000.0, gain_db=2.5, q=0.707)]
        vfx = [_fx("voice_shift", semitones=semi, window_ms=40.0)]
        master.update(tone="parlak", glue=30.0, width=60.0)
    for tid in beats:
        if bfx:
            steps.append({"kind": "track_fx", "track": tid, "fx": copy.deepcopy(bfx),
                          "label": f"{tid}: " + ", ".join(f["type"] for f in bfx)})
    for tid in vocs:
        if vfx:
            steps.append({"kind": "track_fx", "track": tid, "fx": copy.deepcopy(vfx),
                          "label": f"{tid}: " + ", ".join(f["type"] for f in vfx)})
    steps.append({"kind": "master", "settings": master,
                  "label": f"Master: ton {master.get('tone')}, glue {master.get('glue'):g}, genişlik {master.get('width'):g}"})
    if tgt == "hyperpop":
        notes.append("Hyperpop vokal zinciri sert ton düzeltme (hard tune) içerir.")
    if tgt in ("slowed_reverb", "nightcore") and has_voc:
        notes.append("Vokal perde+formant modülüyle beat'le aynı yönde kaydırılır (plak hızı hissi).")
    return {"target": tgt, "label": TARGETS[tgt]["label"], "desc": TARGETS[tgt]["desc"], "bpm0": bpm0,
            "bpm": new_bpm, "ratio": round(ratio, 6), "semi": round(semi, 2), "steps": steps, "notes": notes}


def strip_convert(fx_list: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    return [f for f in fx_list or [] if not (isinstance(f, dict) and f.get("convert"))]


def apply(proj: dict[str, Any], pl: dict[str, Any], plugins: list[dict[str, Any]] | None = None,
          progress=None, cancel=None) -> dict[str, Any]:
    """Plani uygular (proje yerinde). Dondurur: {target, done: [adim etiketi], bpm, key, warnings}."""
    from app.core import beat_beatproc as BP
    from app.core import beat_master, beat_style, beat_vstmap
    tgt = pl["target"]
    done, warnings = [], []
    prog = progress or (lambda f, s="": None)
    for tr in proj.get("tracks") or []:                    # onceki donusumun modulleri (ust uste binmesin)
        if any(isinstance(f, dict) and f.get("convert") for f in tr.get("fx") or []):
            tr["fx"] = strip_convert(tr.get("fx"))
    n = max(1, len(pl["steps"]))
    for i, s in enumerate(pl["steps"]):
        k = s["kind"]
        if k == "tempo_key":
            prog(0.05 + 0.6 * i / n, "Beat ton / tempo (Rubber Band)…")
            vm = s.get("vocals", "keep")
            if vm == "stretch":
                from app.core import beat_tune
                if beat_tune.time_stretch_fn() is None:
                    vm = "move"
                    warnings.append("Rubber Band yok: vokaller yalnız yeni tempoya taşındı (gerilmedi).")
            r = BP.set_key_tempo(proj, semi=s["semi"], bpm=s["bpm"], vocals=vm,
                                 progress=(lambda f, t="", i=i: prog(0.05 + 0.6 * (i + f) / n, t)),
                                 cancel=(lambda: cancel.is_set()) if cancel is not None else None)
            warnings += [w for w in r.get("warnings") or [] if "eski tonda" not in w]
        elif k == "vocal_style":
            tr = next((t for t in proj.get("tracks") or [] if t.get("id") == s["track"]), None)
            if tr is None:
                continue
            r = beat_style.resolve(s["preset"], plugins or [], float(s.get("intensity", 50.0)), True,
                                   float(proj.get("bpm") or 0.0), use_sends=False, key=beat_vstmap.project_key(proj))
            if not r.get("ok"):
                warnings.append(f"Vokal tarzı bulunamadı: {s['preset']}")
                continue
            from app.core import beat_mcp_server as M
            M._apply_style_to_track(tr, r, s["preset"], float(s.get("intensity", 50.0)))
        elif k == "track_fx":
            tr = next((t for t in proj.get("tracks") or [] if t.get("id") == s["track"]), None)
            if tr is None:
                continue
            tr["fx"] = strip_convert(tr.get("fx")) + [dict(f, convert=tgt) for f in copy.deepcopy(s["fx"])]
        elif k == "master":
            cur = beat_master.normalize(proj.get("master"))
            proj["master"] = beat_master.normalize({**cur, **s["settings"]})
        done.append(s.get("label") or k)
    proj["style_convert"] = {"target": tgt, "label": pl["label"], "steps": len(pl["steps"])}
    prog(1.0, "Hazır")
    return {"target": tgt, "label": pl["label"], "done": done, "bpm": proj.get("bpm"), "key": proj.get("key") or "",
            "warnings": warnings}
