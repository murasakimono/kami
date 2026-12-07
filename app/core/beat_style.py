"""Kami Beat Asama 2a: tarz onayarlari, adlib hizli efektleri ve efekt atmalari (throws).

Tarz onayari = sirali adim listesi. Her adim "tercih edilen VST3 + yedek yerlesik efekt" ciftidir:
- kullanicinin makinesinde (scan_vst3) tercih edilen eklenti kuruluysa o eklenir. Bilinen parametreler
  (mix/depth/width gibi 0..1 ham degerli olanlar) eklentinin GERCEK parametre listesinde ada gore aranir
  (beat_fx.vst_params, onbellekli) ve bulunursa ayarlanir; bulunamazsa eklenti varsayilaniyla eklenir ve
  "ayari eklenti penceresinden incelt" notu dusulur (adim ve not arayuzde gorunur).
- eklenti yoksa FX_SCHEMA'daki esdeger yerlesik efekt (pedalboard) bilinen degerleriyle eklenir. Boylece her
  makinede calisir; "Kurulu eklentileri kullan" kapatilirsa tum zincir yerlesik (birebir ayarli) kurulur.
- Yogunluk (0-100, 50 = tasarlanan): wet/mix, kompresyon orani/esigi ve saturasyon surusu olceklenir.
- Katman esleniği: ayni onayarin double/adlib/chant turevi (ince + genis / bant + delay / koro + genis reverb).
- Kullanici onayarlari: DATA_DIR/beat_settings/user_presets.json (kayitlar/projeler disinda), listenin basinda.

Adlib hizli efektleri ve atmalar klip fx'i olarak eklenir (R4 klip fx altyapisi); delay suresi proje BPM'ine
kilitli (1/4, 1/8, noktali 1/8). Atmalarda bolge region_split ile ayri klip olur, ortadaki parcaya efekt ve
kuyruk (tail_sec; ters reverb'de head_sec) yazilir: render kuyrugu klip sonrasina tasir.
"""
from __future__ import annotations

import copy
import json
import logging
import math
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from app import paths
from app.core import beat_clips, beat_fx, beat_vstmap

log = logging.getLogger(__name__)

DEFAULT_INTENSITY = 50
LAYER_KINDS = ("double", "adlib", "chant")
KIND_NAMES = {"double": "Double", "adlib": "Adlib", "chant": "Chant"}

# ---------------- Kullanicinin VST3 eklentileri (dosya adina gore eslesme) ----------------
VST_CATALOG: dict[str, dict[str, str]] = {
    "graillon": {"label": "Graillon 3", "re": r"graillon"},
    "mautopitch": {"label": "MAutoPitch", "re": r"^mautopitch"},
    "nova": {"label": "TDR Nova", "re": r"^tdr\s*nova"},
    "tilt": {"label": "Tilt EQ", "re": r"tilt\s*eq"},
    "mequalizer": {"label": "MEqualizer", "re": r"^mequalizer"},
    "kotelnikov": {"label": "TDR Kotelnikov", "re": r"kotelnikov"},
    "mjuc": {"label": "MJUCjr", "re": r"^mjuc"},
    "mcompressor": {"label": "MCompressor", "re": r"^mcompressor"},
    "ivgi": {"label": "IVGI2", "re": r"^ivgi"},
    "tsat": {"label": "T-Saturator", "re": r"^t-?\s*saturator"},
    "msaturator": {"label": "MSaturator", "re": r"^msaturator"},
    "tdeess": {"label": "T-De-Esser 2", "re": r"^t-?\s*de-?\s*esser"},
    "supermassive": {"label": "Valhalla Supermassive", "re": r"supermassive"},
    "mcharmverb": {"label": "MCharmVerb", "re": r"^mcharmverb"},
    "mdelay": {"label": "MDelay", "re": r"^mdelay"},
    "ott": {"label": "OTT", "re": r"^(xfer\s*)?ott$|^ott\b"},
    "wider": {"label": "Wider", "re": r"^wider"},
    "doubler": {"label": "Vocal Doubler", "re": r"vocal\s*doubler"},
    "mstereoexpander": {"label": "MStereoExpander", "re": r"^mstereoexpander"},
    "loudmax": {"label": "LoudMax", "re": r"^loudmax"},
}


def installed_map(plugins: list[dict[str, Any]] | None) -> dict[str, dict[str, Any]]:
    """{katalog anahtari: eklenti kaydi (name, path)} — scan_vst3()['plugins'] verilir."""
    out: dict[str, dict[str, Any]] = {}
    for p in plugins or []:
        stem = str(p.get("name") or Path(str(p.get("path") or "")).stem).strip().lower()
        if not stem or beat_fx.is_unloadable(str(p.get("path") or "")):    # 01.12: pedalboard yukleyemiyor
            continue
        for k, spec in VST_CATALOG.items():
            if k not in out and re.search(spec["re"], stem):
                out[k] = p
    return out


# ---------------- BPM'e kilitli delay ----------------
SYNC_NOTES = {"1/4": 1.0, "1/8": 0.5, "1/8d": 0.75, "1/16": 0.25, "1/2": 2.0}
SYNC_LABELS = {"1/4": "1/4", "1/8": "1/8", "1/8d": "nokta 1/8", "1/16": "1/16", "1/2": "1/2"}


def delay_time(bpm: float, note: str = "1/8") -> float:
    """Proje BPM'ine kilitli delay suresi (sn). BPM yoksa 120. Delay semasi araligina (0.01-2 sn) sikistirilir."""
    try:
        b = float(bpm)
    except (TypeError, ValueError):
        b = 0.0
    if not math.isfinite(b) or b <= 0:
        b = 120.0
    beats = SYNC_NOTES.get(str(note or "1/8"), 0.5)
    return round(max(0.01, min(2.0, 60.0 / b * beats)), 6)


def delay_tail(sec: float, feedback: float, floor_db: float = -60.0, cap: float = 8.0) -> float:
    """Geri beslemeli delay kuyrugunun -60 dB'e inme suresi (yankilarin sayisi x sure), ust sinirli."""
    fb = max(0.01, min(0.95, float(feedback)))
    n = math.ceil(math.log(10 ** (floor_db / 20.0)) / math.log(fb))
    return round(max(0.1, min(cap, float(sec) * (n + 1))), 3)


# ---------------- yerlesik efekt kisayollari ----------------
def _hpf(hz): return {"type": "highpass", "cutoff_hz": float(hz)}
def _lpf(hz): return {"type": "lowpass", "cutoff_hz": float(hz)}
def _peak(hz, db, q=1.0): return {"type": "peak", "cutoff_hz": float(hz), "gain_db": float(db), "q": float(q)}
def _hshelf(hz, db): return {"type": "highshelf", "cutoff_hz": float(hz), "gain_db": float(db), "q": 0.707}
def _deess(hz, db): return {"type": "deesser", "freq_hz": float(hz), "gain_db": float(db)}
def _comp(thr, ratio, att, rel): return {"type": "compressor", "threshold_db": float(thr), "ratio": float(ratio),
                                         "attack_ms": float(att), "release_ms": float(rel)}
def _dist(db): return {"type": "distortion", "drive_db": float(db)}
def _verb(room, wet, damp=0.5, dry=0.92): return {"type": "reverb", "room_size": float(room), "damping": float(damp),
                                                  "wet_level": float(wet), "dry_level": float(dry), "width": 1.0}
def _delay(sec, fb, mix): return {"type": "delay", "delay_seconds": float(sec), "feedback": float(fb), "mix": float(mix)}
def _chorus(rate=0.6, depth=0.15, mix=0.25): return {"type": "chorus", "rate_hz": rate, "depth": depth,
                                                     "centre_delay_ms": 9.0, "feedback": 0.0, "mix": mix}
def _lim(thr=-1.0): return {"type": "limiter", "threshold_db": float(thr), "release_ms": 100.0}


def _st(role: str, label: str, fallback: list[dict[str, Any]] | None, vst: tuple[str, ...] = (),
        want: list[tuple[tuple[str, ...], float]] | None = None, bypass: bool = False, note: str = "",
        sync: str = "", fb_note: str = "", kind: str = "", args: dict[str, Any] | None = None,
        why: str = "") -> dict[str, Any]:
    """Onayar adimi. B2: kind + args verilirse adim cozumlemede kurulur (BUILDERS[kind]): yerlesik yedek ve her
    tercih edilen eklenti icin MANTIKSAL parametreler kanal seviyesi / ton / BPM / yogunlukla hesaplanir ve
    beat_vstmap ile GERCEK parametre adlarina + fiziksel degerlere cevrilir (fx['values']).
    want: [(ad kaliplari, ham 0..1)] eski (2a) yol — geriye uyum icin duruyor."""
    return {"role": role, "label": label, "fallback": fallback or [], "vst": tuple(vst), "want": list(want or []),
            "bypass": bool(bypass), "note": note, "sync": sync, "fb_note": fb_note, "kind": kind,
            "args": dict(args or {}), "why": why}


def _f2(x: float) -> float:
    return round(float(x), 2)


# ---- adim kurucular: (args, ctx, f) -> {fallback, logic {vst_key: mantiksal}, wet, note} ----
# f = yogunluk / 50 (50 = tasarlanan). ctx = {level_db (kanalin yuksek bolum seviyesi), key (ton), bpm}.
def _b_tune(a, ctx, f):
    notes = beat_vstmap.scale_notes(ctx.get("key"))
    corr = float(a.get("correction", 60.0))
    smooth = float(a.get("smooth", 12.0))
    note = ""
    if notes is None:                      # ton bilinmiyor: kromatik + dusuk duzeltme (yanlis notaya cekmesin)
        corr = min(corr, 30.0)
        note = "ton bilinmiyor: kromatik + düşük düzeltme"
    else:
        note = f"gam: {ctx.get('key')}"
    key = ctx.get("key") if notes is not None else ""
    logic = {
        "graillon": {"correction_on": True, "correction": corr, "smooth": smooth, "inertia": a.get("inertia", 20.0),
                     "wet_db": 0.0, "dry_db": beat_vstmap.NEG_INF, "pitch_st": 0.0, "scale": key},
        "mautopitch": {"correction": corr, "speed": max(0.0, min(100.0, 100.0 - smooth * 2.0)), "scale": key},
    }
    # B4: Graillon/MAutoPitch yoksa ya da yuklenemiyorsa yerlesik 'Otomatik ton' (cevrimdisi; once 'atlandi'ydi)
    from app.core import beat_tune
    fb = beat_tune.style_fx(corr, smooth, key)
    return {"fallback": [fb], "logic": logic, "note": note}


def _b_eq_clean(a, ctx, f):
    hp = float(a.get("hp", 90.0))
    mud = a.get("mud")
    lp = a.get("lp")
    fb = [_hpf(hp)]
    nova = {"hp_on": True, "hp_hz": hp, "hp_slope": "24dB/oct", "auto_gain": False}
    meq = {"hp_on": True, "hp_type": "HighPass", "hp_hz": hp}
    if mud:
        hz, db, q = float(mud[0]), float(mud[1]), float(mud[2] if len(mud) > 2 else 1.3)
        fb.append(_peak(hz, db, q))
        nova.update(mud_on=True, mud_type="Bell", mud_hz=hz, mud_db=db, mud_q=q)
        meq.update(mud_on=True, mud_type="Peak", mud_hz=hz, mud_db=db, mud_q=q)
    if lp:
        fb.append(_lpf(lp))
        nova.update(lp_on=True, lp_hz=float(lp), lp_slope="12dB/oct")
        meq.update(lp_on=True, lp_type="LowPass", lp_hz=float(lp))
    return {"fallback": fb, "logic": {"nova": nova, "mequalizer": meq}}


def _b_eq_tone(a, ctx, f):
    pres, air, lp = a.get("pres"), a.get("air"), a.get("lp")
    fb, nova, meq = [], {"auto_gain": False}, {}
    if pres:
        hz, db, q = float(pres[0]), float(pres[1]), float(pres[2] if len(pres) > 2 else 1.0)
        fb.append(_peak(hz, db, q))
        nova.update(pres_on=True, pres_type="Bell", freq_hz=hz, gain_db=db, q=q)
        meq.update(pres_on=True, pres_type="Peak", freq_hz=hz, gain_db=db, q=q)
    if air:
        hz, db = float(air[0]), float(air[1])
        fb.append(_hshelf(hz, db))
        nova.update(air_on=True, air_type="High S", air_hz=hz, air_db=db, air_q=0.7)
        meq.update(air_on=True, air_type="HighShelf", air_hz=hz, air_db=db)
    if lp:
        fb.append(_lpf(lp))
        nova.update(lp_on=True, lp_hz=float(lp), lp_slope="12dB/oct")
        meq.update(lp_on=True, lp_type="LowPass", lp_hz=float(lp))
    return {"fallback": fb, "logic": {"nova": nova, "mequalizer": meq}}


def _b_band(a, ctx, f):
    hp, lp = float(a["hp"]), float(a["lp"])
    tilt, drive = float(a.get("tilt", 0.0)), float(a.get("drive", 50.0))
    return {"fallback": [_hpf(hp), _lpf(lp)], "logic": {
        "tilt": {"hp_on": True, "hp_hz": hp, "lp_on": True, "lp_hz": lp, "tilt_db": tilt,
                 "drive": max(0.0, min(100.0, drive * f)), "auto_gain": True},
        "nova": {"hp_on": True, "hp_hz": hp, "hp_slope": "24dB/oct", "lp_on": True, "lp_hz": lp, "lp_slope": "24dB/oct",
                 "auto_gain": False},
        "mequalizer": {"hp_on": True, "hp_type": "HighPass", "hp_hz": hp, "lp_on": True, "lp_type": "LowPass", "lp_hz": lp}}}


def _b_deess(a, ctx, f):
    hz, db = float(a.get("freq", 6500.0)), float(a.get("db", -4.0))
    d = db * f
    mix = 100.0 if f >= 0.5 else 200.0 * f
    return {"fallback": [_deess(hz, d)], "logic": {
        "tdeess": {"deess_db": d, "freq_hz": hz, "ratio": float(a.get("ratio", 4.0)),
                   "sharpness_db": float(a.get("sharp", 10.0)), "mix_pct": mix}}}


def _b_comp(a, ctx, f):
    gr, ratio = float(a.get("gr", 6.0)), float(a.get("ratio", 4.0))
    att, rel = float(a.get("att", 8.0)), float(a.get("rel", 90.0))
    g = max(0.0, gr * f)
    r = 1.0 + (ratio - 1.0) * f
    thr = beat_vstmap.builtin_comp_threshold(ctx, g, r, att, rel)    # 01.12: kanalin kendi kesitiyle
    fb = dict(_comp(thr, max(1.0, r), att, rel), style_gr=_f2(g))
    return {"fallback": [fb], "gr": g, "logic": {
        "kotelnikov": {"gr_db": g, "ratio": r, "attack_ms": att, "release_ms": rel,
                       "release_rms_ms": min(2000.0, rel * 2.5), "knee_db": float(a.get("knee", 3.0)), "makeup_db": 0.0},
        "mjuc": {"gr_db": g, "timing": "fast" if att <= 6.0 else "auto"},
        "mcompressor": {"gr_db": g, "ratio": r, "attack_ms": att, "release_ms": rel, "knee": "Soft", "makeup_db": 0.0}}}


def _b_sat(a, ctx, f):
    d = max(0.0, float(a.get("drive_db", 3.0)) * f)
    return {"fallback": [_dist(d)], "logic": {
        "ivgi": {"drive": min(10.0, d * 0.8), "output_db": -d * 0.35, "asymmetry": float(a.get("asym", 5.0))},
        "tsat": {"saturation": min(100.0, d * 6.0), "sat_type": a.get("type", "Tube"), "mix_pct": 100.0,
                 "makeup_db": max(-12.0, -d * 0.3)},
        "msaturator": {"drive_db": d, "output_db": -d * 0.5, "mix_pct": 100.0, "sat_mode": "Soft 1"}}}


def _b_ott(a, ctx, f):
    d = max(0.0, min(100.0, float(a.get("depth", 25.0)) * f))
    g = d / 10.0                              # yerlesik yedek: hafif hizli kompresyon (depth 30 ~ 3 dB GR)
    thr = beat_vstmap.builtin_comp_threshold(ctx, g, 2.5, 3.0, 60.0)
    return {"fallback": [_comp(thr, 2.5, 3.0, 60.0)], "logic": {
        "ott": {"depth_pct": d, "time_pct": float(a.get("time", 100.0)), "input_db": 0.0, "output_db": -d * 0.04,
                "upward_pct": float(a.get("up", 70.0)), "downward_pct": 100.0}}}


def _b_verb(a, ctx, f):
    size, mix, damp = float(a.get("size", 0.35)), float(a.get("mix", 0.12)), float(a.get("damp", 0.5))
    m = max(0.0, min(1.0, mix * f))
    return {"fallback": [_verb(size, m, damp)], "wet": m, "logic": {
        "supermassive": {"mix_pct": m * 100.0, "delay_sync": "Msec", "delay_ms": 20.0 + size * 180.0,
                         "feedback_pct": 40.0 + size * 45.0, "density_pct": 70.0, "width_pct": 100.0,
                         "lowcut_hz": 200.0, "highcut_hz": 3000.0 + (1.0 - damp) * 11000.0,
                         "moddepth_pct": 30.0, "modrate_hz": 0.3},
        "mcharmverb": {"mix_pct": m * 100.0, "decay_ms": 600.0 + size * 3500.0, "size_pct": size * 100.0,
                       "predelay_ms": 15.0}}}


def _b_delay(a, ctx, f):
    sync, fb_, mix = str(a.get("sync", "1/8")), float(a.get("fb", 0.25)), float(a.get("mix", 0.12))
    m = max(0.0, min(1.0, mix * f))
    ms = beat_vstmap.note_ms(ctx.get("bpm"), sync)
    sec = delay_time(ctx.get("bpm") or 0.0, sync)
    return {"fallback": [dict(_delay(sec, fb_, m), sync=sync)], "wet": m, "sync": sync, "logic": {
        "mdelay": {"tap_on": True, "sync_on": False, "sync_by_tap": False, "delay_ms": ms,
                   "feedback_pct": fb_ * 100.0, "mix_pct": m * 100.0}}}


def _b_wide(a, ctx, f):
    w = max(0.0, min(1.0, float(a.get("amount", 0.6)) * f))
    return {"fallback": [_chorus(mix=round(0.25 * w / 0.6, 4))], "logic": {
        "wider": {"width_pct": w * 100.0},
        "doubler": {"amount_pct": w * 100.0, "separation_pct": 60.0, "variation_pct": 30.0, "effect_only": False},
        "mstereoexpander": {"width_pct": w * 100.0}}}


def _b_limit(a, ctx, f):
    c = float(a.get("ceiling", -1.0))
    return {"fallback": [_lim(c)], "logic": {"loudmax": {"threshold_db": 0.0, "ceiling_db": c, "isp": True}}}


def _b_bus_verb(a, ctx, f):
    """Reverb bus'i: %100 islak (seviye send'le). Supermassive mix %100, oda ~0.62 (orta-buyuk, koyu ust)."""
    size, damp = float(a.get("size", 0.62)), float(a.get("damp", 0.5))
    return {"fallback": [{"type": "reverb", "room_size": size, "damping": damp, "wet_level": 1.0, "dry_level": 0.0,
                          "width": 1.0}], "logic": {
        "supermassive": {"mix_pct": 100.0, "delay_sync": "Msec", "delay_ms": 20.0 + size * 180.0,
                         "feedback_pct": 40.0 + size * 45.0, "density_pct": 70.0, "width_pct": 100.0, "lowcut_hz": 200.0,
                         "highcut_hz": 3000.0 + (1.0 - damp) * 11000.0, "moddepth_pct": 30.0, "modrate_hz": 0.3},
        "mcharmverb": {"mix_pct": 100.0, "decay_ms": 600.0 + size * 3500.0, "size_pct": size * 100.0, "predelay_ms": 15.0}}}


def _b_bus_delay(a, ctx, f):
    """Delay bus'i: %100 islak, BPM'e kilitli (MDelay secilirse ms ile: host tempo vermez)."""
    sync, fb_ = str(a.get("sync", "1/4")), float(a.get("fb", 0.32))
    return {"fallback": [{"type": "delay", "delay_seconds": delay_time(ctx.get("bpm") or 0.0, sync), "feedback": fb_,
                          "mix": 1.0, "sync": sync}], "sync": sync, "logic": {
        "mdelay": {"tap_on": True, "sync_on": False, "sync_by_tap": False,
                   "delay_ms": beat_vstmap.note_ms(ctx.get("bpm"), sync), "feedback_pct": fb_ * 100.0,
                   "mix_pct": 100.0}}}


BUILDERS: dict[str, Callable[[dict[str, Any], dict[str, Any], float], dict[str, Any]]] = {
    "tune": _b_tune, "eq_clean": _b_eq_clean, "eq_tone": _b_eq_tone, "band": _b_band, "deess": _b_deess,
    "comp": _b_comp, "sat": _b_sat, "ott": _b_ott, "verb": _b_verb, "delay": _b_delay, "wide": _b_wide,
    "limit": _b_limit, "bus_verb": _b_bus_verb, "bus_delay": _b_bus_delay,
}


# adim fabrikalari (zincir sirasi: ton -> temizlik EQ (HPF + camur) -> de-esser -> kompresor -> ton EQ (varlik/hava)
# -> renk -> OTT -> reverb/delay -> genislik -> son guvenlik)
def tune(on: bool = False, correction: float = 60.0, smooth: float = 12.0):
    return _st("tune", "Ton düzeltme", None, ("graillon", "mautopitch"), bypass=not on, kind="tune",
               args={"correction": correction, "smooth": smooth},
               fb_note="yerleşik Otomatik ton (çevrimdışı; canlı monitörde duyulmaz)",
               note="" if on else "kapalı eklendi: LED ile aç (gam projenin tonundan)")
def eq_clean(hp, mud=None, lp=None, prefer=("nova", "mequalizer")):
    lab = f"Temizlik EQ: HPF {int(hp)} Hz" + (f" · {int(mud[0])} Hz {mud[1]:+g} dB" if mud else "")
    return _st("eq_clean", lab, None, prefer, kind="eq_clean", args={"hp": hp, "mud": mud, "lp": lp})
def eq_tone(pres=None, air=None, lp=None, prefer=("nova", "mequalizer")):
    parts = ([f"{pres[0] / 1000:g} kHz {pres[1]:+g}"] if pres else []) + ([f"hava {air[0] / 1000:g} kHz {air[1]:+g}"] if air else []) \
        + ([f"LPF {lp / 1000:g} kHz"] if lp else [])
    return _st("eq_tone", "Ton EQ: " + ", ".join(parts), None, prefer, kind="eq_tone", args={"pres": pres, "air": air, "lp": lp})
def band(hp, lp, tilt=0.0, drive=50.0, prefer=("tilt", "nova", "mequalizer")):
    return _st("band", f"Bant {int(hp)} Hz–{lp / 1000:g} kHz", None, prefer, kind="band",
               args={"hp": hp, "lp": lp, "tilt": tilt, "drive": drive})
def deess(hz, db, sharp=10.0): return _st("deess", f"De-esser {hz / 1000:g} kHz", None, ("tdeess",), kind="deess",
                                          args={"freq": hz, "db": db, "sharp": sharp})
def comp(gr, ratio, att, rel, prefer=("kotelnikov", "mjuc", "mcompressor"), knee=3.0):
    return _st("comp", f"Kompresör {ratio:g}:1 (hedef {gr:g} dB GR)", None, prefer, kind="comp",
               args={"gr": gr, "ratio": ratio, "att": att, "rel": rel, "knee": knee})
def sat(drive_db, prefer=("ivgi", "tsat", "msaturator"), type_="Tube"):
    return _st("sat", "Saturasyon", None, prefer, kind="sat", args={"drive_db": drive_db, "type": type_})
def ott(depth, up=70.0):
    return _st("ott", f"OTT {int(depth)}", None, ("ott",), kind="ott", args={"depth": depth, "up": up},
               fb_note="yerleşik yedek: hafif hızlı kompresyon")
def verb(size, mix, damp=0.5, prefer=("supermassive", "mcharmverb")):
    return _st("verb", "Reverb", None, prefer, kind="verb", args={"size": size, "mix": mix, "damp": damp})
def delay(sync, fb, mix, prefer=("mdelay",)):
    return _st("delay", f"Delay {SYNC_LABELS.get(sync, sync)}", None, prefer, kind="delay", sync=sync,
               args={"sync": sync, "fb": fb, "mix": mix})
def wide(amount=0.6, prefer=("wider", "doubler", "mstereoexpander")):
    return _st("wide", "Genişlik", None, prefer, kind="wide", args={"amount": amount})
def limit(ceiling=-1.0, prefer=("loudmax",)):
    return _st("limit", "Son güvenlik limiter", None, prefer, kind="limit", args={"ceiling": ceiling})
# 2a geriye uyum (eski adim fabrikalari)
def hpf(hz): return eq_clean(hz)
def lpf(hz): return _st("lpf", f"LPF {hz / 1000:g} kHz", [_lpf(hz)])
def mud(hz, db): return _st("eq", f"Çamur kesimi {int(hz)} Hz", [_peak(hz, db, 1.3)])
def presence(hz, db): return _st("eq", f"Varlık {hz / 1000:g} kHz", [_peak(hz, db, 1.0)])
def bright(hz, db, prefer=("nova", "mequalizer")): return eq_tone(air=(hz, db), prefer=prefer)


# Her tarz: (yorum = NEDEN). Rap vokali icin baslangic noktasi: HPF 90-110 Hz, de-esser 5-8 kHz, kompresor
# 3:1-5:1 / atak 3-15 ms / birakma 60-120 ms / 4-8 dB GR hedefi (esik kanalin olculen seviyesinden), OTT rap'te
# 15-35, hyperpop'ta 40-60; reverb/delay bus varsa send'e (bus %100 islak), LoudMax yalniz zincir sonu guvenlik
# (esik 0 dB = surmez, tavan -1 dBTP, ISP acik).
PRESETS: list[dict[str, Any]] = [
    {"id": "temiz_trap", "name": "Temiz Trap", "genre": "Trap", "kind": "vocal",
     "desc": "Net, parlak, hafif oda — modern trap vokali.",
     "why": "24 dB/okt HPF 95 Hz + 300 Hz çamur kesimi temiz zemin; Kotelnikov 4:1 (hedef 6 dB GR, eşik kayıt seviyesine göre) seviyeyi sabitler; 10 kHz hava rafı trap parlaklığı, hafif OTT (18) cila, kısa 1/8 delay boşlukları doldurur.",
     "steps": [tune(False),                                    # Graillon kapali: LED ile acilirsa dogal duzeltme
               eq_clean(95, (300, -2.5, 1.3)),                 # ugultu/sandalye/pop altini kes, kutu sesini temizle
               deess(6500, -5),                                # trap'te parlak tepe -> s'ler once kontrol
               comp(6, 4.0, 8, 80),                            # 8 ms atak gecisleri korur, 80 ms birakma ritme oturur
               eq_tone(pres=(3000, 1.5, 1.0), air=(10000, 3.0)),  # kompresorden sonra ekle: anlasilirlik + hava
               sat(2.0),                                       # IVGI hafif: harmonik yogunluk, duyulur bozulma yok
               ott(18),                                        # rap alt sinirina yakin: detay, nefes pompalamasin
               verb(0.35, 0.12),                               # kucuk oda: vokal onde kalir
               delay("1/8", 0.2, 0.10),                        # 1/8 kisa yanki: bosluklari doldurur
               limit()]},
    {"id": "karanlik_drill", "name": "Karanlık Drill", "genre": "Drill", "kind": "vocal",
     "desc": "Koyu, sert, önde — UK/NY drill teslimatı.",
     "why": "Kotelnikov 5:1 hızlı atak (hedef 7 dB GR) agresif teslimatı öne iter; 2.5 kHz varlık korunur, 11 kHz LPF tepeyi karartır; T-Saturator Tape kirli sıcaklık, OTT 25; koyu reverb ve noktalı 1/8 delay drill kaymasına uyar.",
     "steps": [tune(False),
               eq_clean(100, (280, -3.0, 1.2)),                # drill beat'inin 808'i ile vokal alti cakismasin
               deess(6200, -5),
               comp(7, 5.0, 5, 70),                            # hizli atak: sert, sabit, onde
               eq_tone(pres=(2500, 2.0, 1.0), lp=11000),       # varlik var ama tepe kisik (koyu ton)
               sat(4.0, ("tsat", "ivgi", "msaturator"), "Tape"),
               ott(25),
               verb(0.5, 0.10, 0.7),                           # koyu (sonumlu) orta oda
               delay("1/8d", 0.25, 0.12),                      # noktali 1/8: drill kaymasi
               limit()]},
    {"id": "hyperpop", "name": "Hyperpop", "genre": "Hyperpop", "kind": "vocal",
     "desc": "Belirgin ton düzeltme, çok parlak, sıkıştırılmış.",
     "why": "Graillon açık ve sert (düzeltme 100, yumuşaklık 1 ms: robotik); 9 kHz +5 dB hava; Kotelnikov 6:1 (8 dB GR) + OTT 50 yüzeyi duvar gibi düzler; T-Saturator Clip parlak bozulma; geniş reverb + 1/8 delay.",
     "steps": [tune(True, correction=100.0, smooth=1.0),        # hyperpop imzasi: sert ton duzeltme
               eq_clean(120, (350, -2.0, 1.2)),
               deess(7500, -6),
               comp(8, 6.0, 3, 60),
               eq_tone(pres=(4000, 2.0, 1.0), air=(9000, 5.0)),
               sat(6.0, ("tsat", "ivgi", "msaturator"), "Clip"),
               ott(50, up=100.0),                              # hyperpop: 40-60 araligi, yukari tam guc
               verb(0.4, 0.15),
               delay("1/8", 0.3, 0.15),
               limit()]},
    {"id": "boom_bap", "name": "Boom Bap", "genre": "Boom Bap", "kind": "vocal",
     "desc": "Sıcak, analog, kısa oda — 90'lar rap.",
     "why": "MJUCjr vari-mu yavaş ve yumuşak (hedef 5 dB GR) geçişleri korur; IVGI analog doygunluk ve 14 kHz LPF sıcaklık; 3 kHz hafif varlık; reverb neredeyse kuru.",
     "steps": [tune(False),
               eq_clean(80, (400, -1.5, 1.0)),                 # 80 Hz: gogus sicakligi kalsin
               deess(6500, -3),
               comp(5, 3.5, 15, 120, ("mjuc", "kotelnikov", "mcompressor")),   # tup karakteri, yavas
               eq_tone(pres=(3000, 1.5, 0.9), lp=14000),
               sat(4.0),                                       # IVGI: bant/konsol rengi
               verb(0.15, 0.07),
               limit()]},
    {"id": "lofi", "name": "Lo-fi", "genre": "Lo-fi", "kind": "vocal",
     "desc": "Bant genişliği dar, doygun, derin reverb.",
     "why": "Tilt EQ 150 Hz–7.5 kHz bant + koyu eğim (-1.5 dB) eski kayıt hissi; MJUCjr yumuşak (5 dB GR); T-Saturator Tape belirgin doygunluk; koyu uzun reverb ve 1/4 delay.",
     "steps": [band(150, 7500, tilt=-1.5, drive=60.0),           # dar bant: kaset/radyo hissi (s'ler de yumusar)
               comp(5, 3.0, 14, 120, ("mjuc", "kotelnikov", "mcompressor")),
               sat(7.0, ("tsat", "ivgi", "msaturator"), "Tape"),
               verb(0.6, 0.22, 0.7),
               delay("1/4", 0.3, 0.15),
               limit(-1.5)]},
    {"id": "phonk", "name": "Phonk", "genre": "Phonk", "kind": "vocal",
     "desc": "Memphis tadında bant, ağır saturasyon, OTT.",
     "why": "Tilt EQ 180 Hz–9 kHz bant ve ağır T-Saturator (Tube) kirli Memphis tonu; Kotelnikov 5:1 (7 dB GR); OTT 30 detayı öne çeker; noktalı 1/8 delay kuyruğu.",
     "steps": [band(180, 9000, tilt=0.0, drive=70.0),
               deess(6500, -4),
               comp(7, 5.0, 4, 70),
               sat(10.0, ("tsat", "ivgi", "msaturator"), "Tube"),
               ott(30),
               delay("1/8d", 0.35, 0.20),
               verb(0.45, 0.15),
               limit()]},
    {"id": "disstrack", "name": "Disstrack", "genre": "Diss", "kind": "vocal",
     "desc": "Agresif, en önde, hafif distortion.",
     "why": "Kotelnikov 6:1 hızlı (hedef 8 dB GR) ve 4 kHz +2.5 dB varlık vokali beat'in önüne koyar; IVGI ile hafif distortion agresyon katar; reverb neredeyse yok ki sözler net kalsın.",
     "steps": [tune(False),
               eq_clean(100, (320, -3.0, 1.2)),
               deess(6800, -5),
               comp(8, 6.0, 3, 60),
               eq_tone(pres=(4000, 2.5, 1.0)),
               sat(8.0),
               verb(0.12, 0.05),
               limit()]},
    {"id": "hard", "name": "Hard", "genre": "Rage / Hard", "kind": "vocal",
     "desc": "Yoğun kompresyon + parlaklık + OTT.",
     "why": "MJUCjr hızlı + yüksek sürüş (hedef 9 dB GR) ve OTT 35 seviyeyi duvar gibi sabitler; 8 kHz +4.5 dB hava kalabalık beat'te vokali keser; reverb kısa.",
     "steps": [tune(False),
               eq_clean(105),
               deess(7000, -6),
               comp(9, 8.0, 2, 50, ("mjuc", "kotelnikov", "mcompressor")),     # MJUC fast: rage pompasi
               eq_tone(air=(8000, 4.5)),
               sat(5.0),
               ott(35),                                        # rap ust siniri
               verb(0.25, 0.08),
               limit()]},
    {"id": "soft", "name": "Soft", "genre": "R&B / Melodik", "kind": "vocal",
     "desc": "Yumuşak, daha fazla reverb, az kompresyon.",
     "why": "MJUCjr 2.5:1 yavaş (hedef 4 dB GR) dinamiği korur; üstte hafif hava, geniş Supermassive reverb ve 1/4 delay yumuşak bir alan açar.",
     "steps": [tune(False, correction=50.0, smooth=20.0),
               eq_clean(80, (300, -1.5, 1.0)),
               deess(6500, -3),
               comp(4, 2.5, 15, 120, ("mjuc", "kotelnikov", "mcompressor")),
               eq_tone(air=(10000, 1.5)),
               verb(0.65, 0.25),
               delay("1/4", 0.25, 0.12),
               limit()]},
    {"id": "storytelling", "name": "Storytelling", "genre": "Hikâye", "kind": "vocal",
     "desc": "Net, kuru, anlaşılır; az efekt.",
     "why": "Her kelime duyulsun diye 350 Hz çamur kesilir ve 3.5 kHz anlaşılırlık bölgesi hafif açılır; Kotelnikov 3.5:1 (5 dB GR) şeffaf; reverb neredeyse kuru, delay yok.",
     "steps": [tune(False),
               eq_clean(90, (350, -2.0, 1.2)),
               deess(6500, -4),
               comp(5, 3.5, 10, 100),
               eq_tone(pres=(3500, 2.0, 1.0)),
               verb(0.1, 0.04),
               limit()]},
    {"id": "sinematik", "name": "Sinematik Dramatik", "genre": "NF tarzı", "kind": "vocal",
     "desc": "Koyu büyük reverb, double genişliği, dramatik.",
     "why": "Büyük ve koyu Supermassive (oda 0.85) sinematik alan, 1/4 delay ve Wider (%90) NF tarzı geniş hissi verir; Kotelnikov 4:1 (6 dB GR) dinamik dramayı korur.",
     "steps": [tune(False),
               eq_clean(100, (300, -2.0, 1.2)),
               deess(6800, -4),
               comp(6, 4.0, 8, 90),
               eq_tone(pres=(6000, 2.0, 0.9)),
               sat(2.0),
               verb(0.85, 0.30, 0.6),
               delay("1/4", 0.35, 0.15),
               wide(0.6),
               limit()]},
    {"id": "telefon_radyo", "name": "Telefon / Radyo", "genre": "Adlib", "kind": "adlib",
     "desc": "Dar bant, kirli — adlib ve ara sesler için.",
     "why": "Tilt EQ 450 Hz–3.4 kHz bant telefon hoparlörünü taklit eder, 1.8 kHz tepe ve ağır T-Saturator Clip radyo kirliliği verir; Kotelnikov 6:1 hızlı sabitler.",
     "steps": [band(450, 3400, tilt=2.0, drive=80.0),
               _st("eq", "Telefon tepesi 1.8 kHz", [_peak(1800, 5.0, 1.0)]),
               sat(10.0, ("tsat", "ivgi", "msaturator"), "Clip"),
               comp(6, 6.0, 3, 60),
               verb(0.2, 0.08),
               limit()]},
]
_BY_ID = {p["id"]: p for p in PRESETS}


def resync_fx(fx: dict[str, Any], bpm: float) -> dict[str, Any]:
    """'sync'li delay'i (yerlesik ya da MDelay) BPM'e yeniden kilitler (kopya). Bus zinciri ve onayar cozumleme."""
    out = dict(fx)
    sync = str(out.get("sync") or "")
    if not sync:
        return out
    if str(out.get("type")) == "delay":
        out["delay_seconds"] = delay_time(bpm, sync)
    elif str(out.get("type")) == "vst3" and isinstance(out.get("values"), dict):
        real, _ = beat_vstmap.real_param(str(out.get("vst_key") or beat_vstmap.key_for(out.get("path") or out.get("name"))),
                                         "delay_ms")
        if real:
            out["values"] = dict(out["values"], **{real: beat_vstmap.note_ms(bpm, sync)})
    return out


def _locked_ms(fx: dict[str, Any]) -> tuple[str, float | None]:
    """(gercek parametre adi | 'delay_seconds', su anki gecikme ms) ya da ('', None)."""
    if str(fx.get("type")) == "delay":
        try:
            return "delay_seconds", float(fx.get("delay_seconds")) * 1000.0
        except (TypeError, ValueError):
            return "delay_seconds", None
    if str(fx.get("type")) == "vst3" and isinstance(fx.get("values"), dict):
        real, _ = beat_vstmap.real_param(str(fx.get("vst_key") or beat_vstmap.key_for(fx.get("path") or fx.get("name"))),
                                         "delay_ms")
        if real and real in fx["values"]:
            try:
                return real, float(fx["values"][real])
            except (TypeError, ValueError):
                return real, None
    return "", None


def relock_delays(proj: dict[str, Any]) -> int:
    """B6 (01.12; B2 EKSIK'i): BPM degisince 'sync'li delay'ler (kanal, klip, bus; yerlesik ya da MDelay) yeni tempoya
    yeniden kilitlenir. Her kilitte ayarlanan sure 'sync_ms' damgasina yazilir; sonraki kilitte deger damgadan
    farkliysa kullanici (ya da Claude) sureyi elle degistirmistir -> kilit birakilir ('sync' silinir), degere
    dokunulmaz. Idempotent; degisen efekt sayisini doner."""
    try:
        bpm = float(proj.get("bpm") or 0.0)
    except (TypeError, ValueError):
        return 0
    if bpm <= 0:
        return 0
    n = 0
    try:                       # B8a: BPM'e kilitli sidechain pompalari (bpm_lock) yeni tempoyu izler
        from app.core import beat_drop
        n += beat_drop.relock_pumps(proj)
    except Exception:
        pass
    lists: list[list[dict[str, Any]]] = []
    for tr in proj.get("tracks") or []:
        lists.append(tr.get("fx") or [])
        for c in tr.get("clips") or []:
            lists.append(c.get("fx") or [])
    for b in proj.get("buses") or []:
        lists.append(b.get("fx") or [])
    for lst in lists:
        for i, f in enumerate(lst):
            if not isinstance(f, dict) or not f.get("sync"):
                continue
            key, cur = _locked_ms(f)
            if not key or cur is None:
                continue
            stamp = f.get("sync_ms")
            if stamp is not None and abs(cur - float(stamp)) > 1.0:
                nf = {k: v for k, v in f.items() if k not in ("sync", "sync_ms")}     # elle degismis: kilit birak
                lst[i] = nf
                n += 1
                continue
            want = beat_vstmap.note_ms(bpm, str(f["sync"]))
            if abs(cur - want) <= 0.5 and stamp is not None:
                continue
            nf = resync_fx(f, bpm)
            nf["sync_ms"] = round(want, 3)
            if nf != f:
                lst[i] = nf
                n += 1
    return n


# ---------------- yogunluk olcekleme ----------------
_WET_PARAM = ("mix", "wet", "depth", "amount", "width")
_WET_LOGICAL = ("mix_pct", "depth_pct", "width_pct", "amount_pct")


def scale_fx(fx: dict[str, Any], intensity: float) -> dict[str, Any]:
    """Tek modulu yogunluga gore olcekler (kopya). 50 = tasarlanan; 0 = en hafif; 100 = iki kat.
    wet/mix: x f; kompresor: oran 1+(r-1)f, esik t(0.5+0.5f); saturasyon surusu x f; VST'de mix/depth/width ham x f.
    B2: VST 'values' (fiziksel) icinde karisim/derinlik/genislik karsiligi olan gercek parametreler x f (aralikta).
    Yerlesik onayarlar artik yogunlugu adim kurucularinda uygular; bu fonksiyon kullanici onayarlari icin."""
    f = max(0.0, min(100.0, float(intensity))) / 50.0
    out = copy.deepcopy(fx)
    t = str(out.get("type") or "").lower()
    if t == "reverb" or t == "reverse_reverb":
        out["wet_level"] = float(out.get("wet_level", 0.12)) * f
    elif t in ("delay", "chorus"):
        out["mix"] = float(out.get("mix", 0.15)) * f
    elif t == "compressor":
        out["ratio"] = 1.0 + (float(out.get("ratio", 4.0)) - 1.0) * f
        out["threshold_db"] = float(out.get("threshold_db", -18.0)) * (0.5 + 0.5 * f)
    elif t == "distortion":
        out["drive_db"] = float(out.get("drive_db", 3.0)) * f
    elif t == "vst3":
        if isinstance(out.get("params"), dict):
            for k in list(out["params"]):
                if any(w in k.lower() for w in _WET_PARAM):
                    out["params"][k] = float(out["params"][k]) * f
        if isinstance(out.get("values"), dict):
            key = str(out.get("vst_key") or beat_vstmap.key_for(out.get("path") or out.get("name")))
            reals = {beat_vstmap.real_param(key, lg)[0] for lg in _WET_LOGICAL} - {""}
            pref = beat_vstmap.ref_name(key)
            for k in list(out["values"]):
                v = out["values"][k]
                if k in reals and isinstance(v, (int, float)) and not isinstance(v, bool):
                    out["values"][k] = beat_vstmap.sanitize(pref, k, float(v) * f)
        if out.get("style_wet") is not None:
            out["style_wet"] = round(min(1.0, float(out["style_wet"]) * f), 4)
    return beat_fx.clamp_fx(out)


def scale_chain(fx_list: list[dict[str, Any]], intensity: float) -> list[dict[str, Any]]:
    return [scale_fx(f, intensity) for f in fx_list or [] if isinstance(f, dict)]


# ---------------- cozumleme ----------------
def _default_lookup(path: str) -> list[str] | None:
    r = beat_fx.vst_params(path, limit=1000)
    if not r.get("ok"):
        return None
    return [str(p.get("key") or "") for p in r.get("params") or []]


def _match_param(keys: list[str], patterns: tuple[str, ...]) -> str | None:
    norm = [(k, re.sub(r"[^a-z0-9]+", "_", k.lower())) for k in keys]
    for pat in patterns:
        for k, n in norm:
            if pat in n:
                return k
    return None


def _sync_fx(fx: dict[str, Any], sync: str, bpm: float) -> dict[str, Any]:
    if sync and fx.get("type") == "delay":
        fx["delay_seconds"] = delay_time(bpm, sync)
        fx["sync"] = sync
    return fx


def make_ctx(level_db: Any = None, key: str | None = "", bpm: float = 0.0) -> dict[str, Any]:
    """level_db: dBFS sayi ya da beat_studio.track_level / beat_vstmap.level_info sonucu (loud_db + det_key)."""
    det = ""
    if isinstance(level_db, dict):
        det = str(level_db.get("det_key") or "")
        level_db = level_db.get("loud_db")
    return {"level_db": level_db, "key": str(key or ""), "bpm": float(bpm or 0.0), "det_key": det}


def resolve_steps(steps: list[dict[str, Any]], plugins: list[dict[str, Any]] | None = None, use_vst: bool = True,
                  bpm: float = 0.0, param_lookup: Callable[[str], list[str] | None] | None = None,
                  ctx: dict[str, Any] | None = None, intensity: float = DEFAULT_INTENSITY) -> dict[str, Any]:
    """Adim listesi -> fx zinciri + adim raporu. B2: kurucu adimlarda (kind) tercih edilen eklenti kuruluysa o,
    GERCEK parametre adlari + fiziksel degerlerle (fx['values']; beat_vstmap.to_values); eklentinin gercek
    parametre listesi okunabiliyorsa (param_lookup) listede olmayan ad atlanir ve not dusulur. Kurulu degilse
    yerlesik yedek (ayni mantiksal degerlerden). Yogunluk (intensity) kurucularda uygulanir."""
    inst = installed_map(plugins) if use_vst else {}
    lookup = param_lookup or _default_lookup
    ctx = dict(ctx or {})
    ctx.setdefault("bpm", float(bpm or 0.0))
    if not ctx.get("bpm"):
        ctx["bpm"] = float(bpm or 0.0)
    f = max(0.0, min(100.0, float(intensity))) / 50.0
    fx_out: list[dict[str, Any]] = []
    report: list[dict[str, Any]] = []
    vst_total = vst_inst = 0
    for st in steps:
        built = BUILDERS[st["kind"]](st.get("args") or {}, ctx, f) if st.get("kind") in BUILDERS else None
        logic = (built or {}).get("logic") or {}
        if st["vst"]:
            vst_total += 1
        step_note = " · ".join(x for x in (st["note"], (built or {}).get("note", "")) if x)
        key, keys, dropped = None, None, []
        for k in st["vst"]:
            if k not in inst or not (k in logic or st["want"] or not built):
                continue
            kp = str(inst[k].get("path") or "")
            kk = None
            if k in logic or st["want"]:
                try:
                    kk = lookup(kp)
                except Exception:
                    log.debug("VST parametre listesi okunamadi: %s", kp, exc_info=True)
            if beat_fx.is_unloadable(kp):          # 01.12: bu sirada yuklenemedigi anlasildi -> siradaki
                dropped.append(VST_CATALOG[k]["label"])
                continue
            key, keys = k, kk
            break
        if dropped:
            step_note = " · ".join(x for x in (step_note, ", ".join(dropped) + " bu bilgisayarda yüklenemiyor") if x)
        if key:
            vst_inst += 1
            plg = inst[key]
            path = str(plg.get("path") or "")
            fx: dict[str, Any] = {"type": "vst3", "path": path, "name": VST_CATALOG[key]["label"], "vst_key": key,
                                  "style_role": st["role"]}
            note = step_note
            if key in logic:
                check = (lambda real, _k=set(keys): real in _k) if keys else None
                vals, missing = beat_vstmap.to_values(key, logic[key], ctx, check)
                if vals:
                    fx["values"] = vals
                if missing:
                    note = (note + "; " if note else "") + "eklentide bulunamayan parametre: " + ", ".join(missing[:6])
            elif st["want"]:            # 2a geriye uyum: ham 0..1, ada gore
                params: dict[str, float] = {}
                missing = []
                for pats, raw in st["want"]:
                    k = _match_param(keys, pats) if keys is not None else None
                    if k:
                        params[k] = max(0.0, min(1.0, float(raw)))
                    else:
                        missing.append(pats[0])
                if params:
                    fx["params"] = params
                if missing:
                    note = (note + "; " if note else "") + "ayarı eklenti penceresinden incelt (" + ", ".join(missing) + ")"
            else:
                note = (note + "; " if note else "") + "eklenti varsayılanıyla eklendi — ayarı pencereden incelt"
            if built and built.get("wet") is not None:
                fx["style_wet"] = round(float(built["wet"]), 4)
            if built and built.get("gr") is not None:
                fx["style_gr"] = _f2(built["gr"])
            if st.get("sync") or (built or {}).get("sync"):
                fx["sync"] = st.get("sync") or built["sync"]
            if st["bypass"]:
                fx["bypass"] = True
            fx_out.append(fx)
            report.append({"role": st["role"], "label": st["label"], "engine": "vst", "plugin": VST_CATALOG[key]["label"],
                           "note": note, "values": dict(fx.get("values") or {})})
            continue
        fallback = (built or {}).get("fallback") if built else st["fallback"]
        if not fallback:
            report.append({"role": st["role"], "label": st["label"], "engine": "skip", "plugin": "",
                           "note": (", ".join(dropped) + " bu bilgisayarda yüklenemiyor; " if dropped else
                                    "eklenti kurulu değil, ") + "yerleşik karşılığı yok — atlandı"})
            continue
        for fb in fallback:
            fxb = _sync_fx(dict(fb), st.get("sync", ""), ctx["bpm"])
            fxb["style_role"] = st["role"]
            if st["bypass"]:
                fxb["bypass"] = True
            fx_out.append(beat_fx.clamp_fx(fxb))
        if not built:            # statik (2a) adim: yogunluk sonradan
            fx_out[-len(fallback):] = scale_chain(fx_out[-len(fallback):], intensity)
        bnote = st.get("fb_note") or ("" if not st["vst"] else "tercih edilen eklenti yok — yerleşik efekt")
        if dropped:
            bnote = " · ".join(x for x in (", ".join(dropped) + " bu bilgisayarda yüklenemiyor — yerleşik efekt",
                                          st.get("fb_note") or "") if x)
        report.append({"role": st["role"], "label": st["label"], "engine": "builtin", "plugin": "", "note": bnote})
    return {"fx": fx_out, "steps": report, "vst_total": vst_total, "vst_installed": vst_inst}


# ---------------- katman esleniği ----------------
def _arg_steps(steps: list[dict[str, Any]], role: str) -> list[dict[str, Any]]:
    return [s for s in steps if s.get("role") == role and s.get("kind")]


def _insert_before(steps: list[dict[str, Any]], roles: tuple[str, ...], item: dict[str, Any]) -> None:
    i = next((j for j, s in enumerate(steps) if s.get("role") in roles), None)
    if i is None:
        i = next((j for j, s in enumerate(steps) if s.get("role") == "limit"), len(steps))
    steps.insert(i, item)


def counterpart_steps(steps: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    """Ana vokal adimlarindan katman esleniği (mantiksal duzeyde; boylece VST'de de gercek parametrelere iner):
    double: daha ince (HPF +40 Hz), daha sikisik (hedef GR +2 dB, oran x1.25), daha kuru (reverb/delay x0.6) + genislik
    adlib : bant (HPF >= 220 Hz, LPF 7.5 kHz), daha cok delay (1/8, mix >= 0.2), reverb x1.3
    chant : HPF >= 160 Hz, koro (chorus) + daha genis reverb (x1.4, oda +0.15) + genislik"""
    out = copy.deepcopy(steps)
    for s in out:
        a = s.get("args") or {}
        k = s.get("kind")
        if k in ("eq_clean", "band"):
            hp = float(a.get("hp", 90.0))
            a["hp"] = hp + 40.0 if kind == "double" else max(hp, 220.0 if kind == "adlib" else 160.0)
            s["label"] = re.sub(r"HPF \d+ Hz", f"HPF {int(a['hp'])} Hz", s["label"])
        elif k == "comp" and kind == "double":
            a["gr"] = float(a.get("gr", 6.0)) + 2.0
            a["ratio"] = float(a.get("ratio", 4.0)) * 1.25
        elif k == "verb":
            if kind == "double":
                a["mix"] = float(a.get("mix", 0.12)) * 0.6
            elif kind == "adlib":
                a["mix"] = float(a.get("mix", 0.12)) * 1.3
            else:
                a["mix"] = float(a.get("mix", 0.12)) * 1.4
                a["size"] = min(1.0, float(a.get("size", 0.3)) + 0.15)
        elif k == "delay":
            if kind == "double":
                a["mix"] = float(a.get("mix", 0.12)) * 0.6
            elif kind == "adlib":
                a["mix"] = max(float(a.get("mix", 0.12)) * 1.4, 0.2)
        elif s.get("role") == "highpass_static":
            pass
        s["args"] = a
    roles = [s.get("role") for s in out]
    if kind == "adlib":
        lp_known = any((s.get("args") or {}).get("lp") for s in out if s.get("kind") in ("eq_clean", "eq_tone", "band"))
        if not lp_known:
            ec = _arg_steps(out, "eq_clean")
            if ec:
                ec[0]["args"]["lp"] = 7500.0
                ec[0]["label"] += " · LPF 7.5 kHz"
            else:
                out.insert(0, eq_clean(220, lp=7500.0))
        if "delay" not in roles:
            _insert_before(out, ("verb", "delay"), delay("1/8", 0.3, 0.2))
    if kind == "chant" and "chorus" not in roles:
        _insert_before(out, ("verb", "delay"), _st("chorus", "Koro", [_chorus(0.8, 0.2, 0.25)]))
    if kind in ("double", "chant") and "wide" not in roles:
        i = next((j for j, s in enumerate(out) if s.get("role") == "limit"), len(out))
        out.insert(i, wide(0.6, ("doubler", "wider", "mstereoexpander")))
    return out


def _mul(fx: dict[str, Any], key: str, k: float, default: float) -> None:
    fx[key] = float(fx.get(key, default)) * k


def _wide_fx(plugins: list[dict[str, Any]] | None, use_vst: bool, lookup) -> list[dict[str, Any]]:
    return resolve_steps([wide(0.6, ("doubler", "wider", "mstereoexpander"))], plugins, use_vst, 0.0, lookup)["fx"]


def _vst_mix_scale(f: dict[str, Any], k: float) -> None:
    key = str(f.get("vst_key") or beat_vstmap.key_for(f.get("path") or f.get("name")))
    real, _ = beat_vstmap.real_param(key, "mix_pct")
    if real and isinstance(f.get("values"), dict) and isinstance(f["values"].get(real), (int, float)):
        f["values"][real] = beat_vstmap.sanitize(beat_vstmap.ref_name(key), real, float(f["values"][real]) * k)
    if f.get("style_wet") is not None:
        f["style_wet"] = round(min(1.0, float(f["style_wet"]) * k), 4)


def counterpart_fx(fx_list: list[dict[str, Any]], kind: str, plugins: list[dict[str, Any]] | None = None,
                   use_vst: bool = True, bpm: float = 0.0, lookup=None) -> list[dict[str, Any]]:
    """Hazir fx zincirinden (kullanici onayari) katman esleniği — counterpart_steps'in fx duzeyindeki karsiligi."""
    out = [copy.deepcopy(f) for f in fx_list or [] if isinstance(f, dict)]
    for f in out:
        t = str(f.get("type") or "").lower()
        role = f.get("style_role", "")
        if t == "highpass":
            hz = float(f.get("cutoff_hz", 90.0))
            f["cutoff_hz"] = hz + 40.0 if kind == "double" else max(hz, 220.0 if kind == "adlib" else 160.0)
        elif t == "compressor" and kind == "double":
            f["ratio"] = float(f.get("ratio", 4.0)) * 1.25
            f["threshold_db"] = float(f.get("threshold_db", -18.0)) - 2.0
        elif t == "reverb":
            if kind == "double":
                _mul(f, "wet_level", 0.6, 0.12)
            elif kind == "adlib":
                _mul(f, "wet_level", 1.3, 0.12)
            else:
                _mul(f, "wet_level", 1.4, 0.12)
                f["room_size"] = float(f.get("room_size", 0.3)) + 0.15
        elif t == "delay":
            if kind == "double":
                _mul(f, "mix", 0.6, 0.15)
            elif kind == "adlib":
                f["mix"] = max(float(f.get("mix", 0.15)) * 1.4, 0.2)
        elif t == "vst3" and role in ("verb", "delay"):
            k = {"double": 0.6, "adlib": 1.3, "chant": 1.4}[kind]
            if isinstance(f.get("params"), dict):
                for pk in list(f["params"]):
                    if any(w in pk.lower() for w in ("mix", "wet")):
                        f["params"][pk] = float(f["params"][pk]) * k
            _vst_mix_scale(f, k)
    out = [beat_fx.clamp_fx(f) for f in out]
    types_ = [str(f.get("type") or "") for f in out]
    roles = [f.get("style_role", "") for f in out]

    def insert_before_space(items: list[dict[str, Any]]) -> None:
        i = next((j for j, f in enumerate(out) if f.get("style_role") in ("verb", "delay") or f.get("type") in ("reverb", "delay")), None)
        if i is None:
            i = next((j for j, f in enumerate(out) if f.get("type") == "limiter" or f.get("style_role") == "limit"), len(out))
        out[i:i] = items

    if kind == "adlib":
        if "lowpass" not in types_:
            i = next((j + 1 for j, t in enumerate(types_) if t == "highpass"), 0)
            out.insert(i, {"type": "lowpass", "cutoff_hz": 7500.0, "style_role": "lpf"})
        if "delay" not in types_ and "delay" not in roles:
            insert_before_space([{"type": "delay", "delay_seconds": delay_time(bpm, "1/8"), "feedback": 0.3, "mix": 0.2,
                                  "sync": "1/8", "style_role": "delay"}])
    if kind == "chant" and "chorus" not in types_:
        insert_before_space([dict(_chorus(0.8, 0.2, 0.25), style_role="chorus")])
    if kind in ("double", "chant") and "wide" not in roles:
        w = _wide_fx(plugins, use_vst, lookup)
        i = next((j for j, f in enumerate(out) if f.get("type") == "limiter" or f.get("style_role") == "limit"), len(out))
        out[i:i] = w
    return out


# ---------------- kullanici onayarlari ----------------
_USER_LOCK = threading.Lock()


def settings_dir() -> Path:
    d = paths.DATA_DIR / "beat_settings"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _user_file() -> Path:
    return settings_dir() / "user_presets.json"


def load_user_presets() -> list[dict[str, Any]]:
    fp = _user_file()
    if not fp.is_file():
        return []
    try:
        data = json.loads(fp.read_text(encoding="utf-8"))
    except Exception:
        log.warning("user_presets.json okunamadi", exc_info=True)
        return []
    items = data.get("presets") if isinstance(data, dict) else data
    return [p for p in items or [] if isinstance(p, dict) and p.get("id") and isinstance(p.get("fx"), list)]


def _save_user_presets(items: list[dict[str, Any]]) -> None:
    fp = _user_file()
    tmp = fp.with_suffix(".tmp")
    tmp.write_text(json.dumps({"version": 1, "presets": items}, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(fp)


def save_user_preset(name: str, fx: list[dict[str, Any]], desc: str = "", genre: str = "",
                     denoise: bool = False, kind: str = "vocal") -> dict[str, Any]:
    nm = str(name or "").strip()[:60]
    if not nm:
        return {"ok": False, "error": "name_required"}
    chain = [beat_fx.clamp_fx(dict(f)) for f in fx or [] if isinstance(f, dict)]
    if not chain:
        return {"ok": False, "error": "empty_chain"}
    with _USER_LOCK:
        items = load_user_presets()
        same = next((p for p in items if p.get("name", "").lower() == nm.lower()), None)
        rec = {"id": same["id"] if same else "u_" + uuid.uuid4().hex[:8], "name": nm, "desc": str(desc or "")[:160],
               "genre": str(genre or "Kendi")[:30], "kind": kind if kind in ("vocal", "adlib") else "vocal",
               "denoise": bool(denoise), "fx": chain, "created": time.time()}
        items = [p for p in items if p["id"] != rec["id"]]
        items.insert(0, rec)
        _save_user_presets(items)
    return {"ok": True, "preset": rec}


def delete_user_preset(pid: str) -> dict[str, Any]:
    with _USER_LOCK:
        items = load_user_presets()
        left = [p for p in items if p.get("id") != pid]
        if len(left) == len(items):
            return {"ok": False, "error": "not_found"}
        _save_user_presets(left)
    return {"ok": True}


# ---------------- genel arayuz ----------------
def _split_id(preset_id: str) -> tuple[str, str]:
    base, _, kind = str(preset_id or "").partition(":")
    return base, (kind if kind in LAYER_KINDS else "")


def list_presets(plugins: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Kart izgarasi icin: kullanici onayarlari once, sonra yerlesik tarzlar (kurulu eklenti sayaciyla)."""
    inst = installed_map(plugins)
    out = []
    for u in load_user_presets():
        out.append({"id": u["id"], "name": u["name"], "desc": u.get("desc") or f"{len(u['fx'])} modül", "why": "",
                    "genre": u.get("genre") or "Kendi", "kind": u.get("kind") or "vocal", "user": True,
                    "vst_total": 0, "vst_installed": 0, "plugins": []})
    for p in PRESETS:
        want = [s for s in p["steps"] if s["vst"]]
        have = [VST_CATALOG[next(k for k in s["vst"] if k in inst)]["label"] for s in want if any(k in inst for k in s["vst"])]
        out.append({"id": p["id"], "name": p["name"], "desc": p["desc"], "why": p["why"], "genre": p["genre"],
                    "kind": p["kind"], "user": False, "vst_total": len(want), "vst_installed": len(have), "plugins": have})
    return {"ok": True, "presets": out, "intensity": DEFAULT_INTENSITY}


# ---------------- seviye esleme (01.12) ----------------
# Windows dogrulamasi: onayar zinciri vokalin seviyesini -15..+7 LU oynatiyordu (VST kompresorleri makeup'siz,
# yerlesik Distortion surusu kazanc ekler). Vokal-beat dengesi bozulur, A/B'de yuksek olan "daha iyi" duyulur.
# Zincir kanalin kesitinde (en enerjik 6 sn) bir kez islenir, LUFS farki kadar SABIT kazanc sinirlayicidan once
# eklenir: onizleme == bounce bozulmaz. Kesit ya da pedalboard yoksa dokunulmaz.
LEVEL_MATCH_S = 6.0           # LUFS icin yeterli; VST zinciri gercek zamanin ~7-11 kati hizli -> ~0.6-0.9 sn
LEVEL_MATCH_MAX_DB = 18.0
_LM_CACHE: dict[tuple, float | None] = {}


def _resample(x, sr: int, to: int = 48000):
    import numpy as np
    if sr == to:
        return x
    n = int(round(len(x) * to / sr))
    S = np.fft.rfft(np.asarray(x, dtype="float64"))
    Z = np.zeros(n // 2 + 1, dtype=complex)
    k = min(len(S), len(Z))
    Z[:k] = S[:k]
    return (np.fft.irfft(Z, n) * (n / len(x))).astype("float32")


def level_match(fx: list[dict[str, Any]], ctx: dict[str, Any] | None) -> tuple[list[dict[str, Any]], float | None]:
    """(yeni zincir, eklenen kazanc dB | None). Kazanc 'autogain' rollu gain efekti olarak limiter'dan once."""
    import numpy as np
    det = beat_vstmap.DET_CACHE.get(str((ctx or {}).get("det_key") or ""))
    act = [f for f in fx if not f.get("bypass") and f.get("style_role") != "autogain"]
    if det is None or not act or beat_fx.pedalboard_module() is None:
        return fx, None
    lim_i = next((j for j, f in enumerate(fx) if f.get("type") == "limiter" or f.get("style_role") == "limit"), len(fx))
    body = [f for f in fx[:lim_i] if f.get("style_role") != "autogain"]
    ck = (ctx.get("det_key"), beat_fx.chain_hash(body))
    if ck in _LM_CACHE:
        g = _LM_CACHE[ck]
    else:
        g = None
        try:
            from app.core import beat_analysis as ba
            x, sr = det
            seg = _resample(beat_vstmap.det_excerpt(x, sr, LEVEL_MATCH_S), sr, 48000)
            st2 = np.ascontiguousarray(np.stack([seg, seg], 1))
            y, _ = beat_fx.process(st2, 48000, body)
            lin, lout = ba.loudness(st2).get("integrated"), ba.loudness(y).get("integrated")
            if lin is not None and lout is not None:
                g = round(max(-LEVEL_MATCH_MAX_DB, min(LEVEL_MATCH_MAX_DB, float(lin) - float(lout))), 2)
        except Exception:
            log.debug("seviye esleme olculemedi", exc_info=True)
        if len(_LM_CACHE) > 256:
            _LM_CACHE.clear()
        _LM_CACHE[ck] = g
    out = [f for f in fx if f.get("style_role") != "autogain"]
    if g is None:
        return out, None
    if abs(g) >= 0.3:
        li = next((j for j, f in enumerate(out) if f.get("type") == "limiter" or f.get("style_role") == "limit"), len(out))
        out.insert(li, {"type": "gain", "gain_db": g, "style_role": "autogain", "name": "Seviye eşleme"})
    return out, g


def resolve(preset_id: str, plugins: list[dict[str, Any]] | None = None, intensity: float = DEFAULT_INTENSITY,
            use_vst: bool = True, bpm: float = 0.0, param_lookup=None, use_sends: bool = False,
            level_db: Any = None, key: str = "", level_match_on: bool = True) -> dict[str, Any]:
    """Onayar kimligi ('hard', 'hard:double', 'u_ab12cd34') -> {fx, steps, name, ...}.
    B2: yerlesik tarzlar adim kurucularla cozulur: level_db (kanalin olculen yuksek bolum seviyesi, dBFS;
    beat_vstmap.measure_level) kompresor/de-esser esigini hedef kazanc azaltmaya gore belirler, key (proje tonu,
    biliniyorsa) Graillon/MAutoPitch gamini; yogunluk gercek parametreleri olcekler. Kullanici onayarlarinda
    yogunluk sonradan (scale_chain).
    2b: use_sends=True ise kanal sonundaki reverb/delay adimlari zincirden cikar, Reverb/Delay bus send'ine
    (dB) donusur -> sonucta 'sends'."""
    base, kind = _split_id(preset_id)
    user = next((u for u in load_user_presets() if u["id"] == base), None) if base.startswith("u_") else None
    if user is None and base not in _BY_ID:
        return {"ok": False, "error": "preset_not_found"}
    ctx = make_ctx(level_db, key, bpm)
    if user is not None:
        fx = [beat_fx.clamp_fx(dict(f)) for f in user["fx"]]
        res = {"fx": fx, "steps": [], "vst_total": 0, "vst_installed": 0}
        name, denoise, why = user["name"], bool(user.get("denoise")), user.get("desc") or ""
        fx = res["fx"]
        if kind:
            fx = counterpart_fx(fx, kind, plugins, use_vst, bpm, param_lookup)
            name = f"{name} {KIND_NAMES[kind]}"
        fx = scale_chain(fx, intensity)
    else:
        p = _BY_ID[base]
        steps = counterpart_steps(p["steps"], kind) if kind else p["steps"]
        res = resolve_steps(steps, plugins, use_vst, bpm, param_lookup, ctx, intensity)
        name, denoise, why = p["name"], False, p["why"]
        if kind:
            name = f"{name} {KIND_NAMES[kind]}"
        fx = res["fx"]
    notes = [f"{s['label']}: {s['note']}" for s in res["steps"] if s.get("note")]
    sends: dict[str, float] = {}
    if use_sends:
        from app.core import beat_mixbus
        fx, sends = beat_mixbus.chain_to_sends(fx)
        if sends:
            notes.append("Reverb/Delay kanal sonunda değil, bus send'i olarak: " + ", ".join(
                f"{'Reverb' if k == 'reverb' else 'Delay'} {v:+.0f} dB" for k, v in sends.items()))
    lm_db = None
    if level_match_on:
        fx, lm_db = level_match(fx, ctx)
        if lm_db is not None and abs(lm_db) >= 0.3:
            notes.append(f"Seviye eşleme: {lm_db:+.1f} dB (önayar kaydın seviyesini değiştirmesin; vokal-beat dengesi korunur)")
    return {"ok": True, "id": preset_id, "base": base, "kind": kind, "name": name, "why": why, "fx": fx,
            "level_match_db": lm_db,
            "denoise": denoise, "steps": res["steps"], "vst_total": res["vst_total"],
            "vst_installed": res["vst_installed"], "notes": notes, "intensity": float(intensity), "use_vst": bool(use_vst),
            "use_sends": bool(use_sends), "sends": sends,
            "level_db": None if ctx.get("level_db") is None else round(float(ctx["level_db"]), 2),
            "key": ctx["key"] if beat_vstmap.parse_key(ctx["key"]) else ""}


def layer_suggestions(tracks: list[dict[str, Any]], main_tid: str, preset_id: str) -> list[dict[str, Any]]:
    """Ana vokale tarz uygulaninca, ona bagli katman kanallarina (double/adlib/chant) esleniği onerisi."""
    base, kind = _split_id(preset_id)
    if kind:
        return []
    main = next((t for t in tracks or [] if t.get("id") == main_tid), None)
    if not main or main.get("layer"):
        return []
    known = {p["id"]: p["name"] for p in PRESETS}
    known.update({u["id"]: u["name"] for u in load_user_presets()})
    nm = known.get(base, base)
    out = []
    for t in tracks or []:
        lay = t.get("layer")
        if lay in LAYER_KINDS and (t.get("layer_of") or "vocal1") == main_tid:
            out.append({"track_id": t.get("id"), "track_name": t.get("name") or t.get("id"), "kind": lay,
                        "preset_id": f"{base}:{lay}", "name": f"{nm} {KIND_NAMES[lay]}"})
    return out


# ---------------- adlib hizli efektleri + efekt atmalari ----------------
def _phone_fx() -> list[dict[str, Any]]:
    return [_hpf(450), _lpf(3400), _peak(1800, 5.0, 1.0), _dist(8.0)]


ADLIB_KINDS = {
    "phone": "Telefon", "high": "İnce ses", "low": "Kalın ses", "whisper": "Fısıltı / yakın",
    "autopan": "Otomatik pan", "echo_tail": "Yankı kuyruğu",
}
THROW_KINDS = {"delay": "Yankı at", "reverb": "Reverb at", "phone": "Telefon at", "reverse": "Ters reverb"}
PITCH_HIGH, PITCH_LOW = 4.0, -4.0           # yarim ton (formant korumasi yok: duz PitchShift)
AUTOPAN_AMOUNT = 0.5


def quick_fx(kind: str, bpm: float = 0.0, note: str = "1/8d") -> dict[str, Any]:
    """Adlib hizli efekti ya da atma tarifi: {fx, tail_sec, head_sec, label, mode}.
    mode: 'append' (klip fx'ine eklenir) | 'autopan' (klip pan'i) | 'throw' (bolge bolunur, ortaya efekt + kuyruk)."""
    k = str(kind or "")
    if k.startswith("throw_"):
        t = k[6:]
        if t == "delay":
            sec = delay_time(bpm, note)
            fb = 0.45
            return {"ok": True, "kind": k, "mode": "throw", "label": f"{THROW_KINDS['delay']} ({SYNC_LABELS.get(note, note)})",
                    "fx": [dict(_delay(sec, fb, 0.3), sync=note), {"type": "gain", "gain_db": 2.5}],
                    "tail_sec": delay_tail(sec, fb), "head_sec": 0.0}
        if t == "reverb":
            return {"ok": True, "kind": k, "mode": "throw", "label": THROW_KINDS["reverb"],
                    "fx": [_verb(0.85, 0.45, 0.4, 1.0)], "tail_sec": 3.0, "head_sec": 0.0}
        if t == "phone":
            return {"ok": True, "kind": k, "mode": "throw", "label": THROW_KINDS["phone"], "fx": _phone_fx(),
                    "tail_sec": 0.0, "head_sec": 0.0}
        if t == "reverse":
            return {"ok": True, "kind": k, "mode": "throw", "label": THROW_KINDS["reverse"],
                    "fx": [{"type": "reverse_reverb", "room_size": 0.85, "damping": 0.5, "wet_level": 0.6, "dry_level": 1.0}],
                    "tail_sec": 0.0, "head_sec": 1.2}
        return {"ok": False, "error": "unknown_kind"}
    if k == "phone":
        return {"ok": True, "kind": k, "mode": "append", "label": ADLIB_KINDS[k], "fx": _phone_fx(), "tail_sec": 0.0, "head_sec": 0.0}
    if k in ("high", "low"):
        st = PITCH_HIGH if k == "high" else PITCH_LOW
        return {"ok": True, "kind": k, "mode": "append", "label": f"{ADLIB_KINDS[k]} ({st:+g} yarım ton)",
                "fx": [{"type": "pitchshift", "semitones": st}], "tail_sec": 0.0, "head_sec": 0.0}
    if k == "whisper":
        return {"ok": True, "kind": k, "mode": "append", "label": ADLIB_KINDS[k],
                "fx": [_hpf(300), _dist(5.0), _hshelf(8000, 3.0), _verb(0.25, 0.15, 0.5, 0.95)], "tail_sec": 0.6, "head_sec": 0.0}
    if k == "autopan":
        return {"ok": True, "kind": k, "mode": "autopan", "label": ADLIB_KINDS[k], "fx": [], "amount": AUTOPAN_AMOUNT,
                "tail_sec": 0.0, "head_sec": 0.0}
    if k == "echo_tail":
        r = quick_fx("throw_delay", bpm, note)
        r.update(kind=k, mode="echo_tail", label=f"{ADLIB_KINDS[k]} ({SYNC_LABELS.get(note, note)})",
                 region_sec=round(60.0 / (float(bpm) if bpm and float(bpm) > 0 else 120.0), 6))
        return r
    return {"ok": False, "error": "unknown_kind"}


def _set_tail(c: dict[str, Any], recipe: dict[str, Any]) -> None:
    if recipe.get("tail_sec"):
        c["tail_sec"] = max(float(c.get("tail_sec") or 0.0), float(recipe["tail_sec"]))
    if recipe.get("head_sec"):
        c["head_sec"] = max(float(c.get("head_sec") or 0.0), float(recipe["head_sec"]))


def apply_throw(clips: list[dict[str, Any]], clip_id: str, t0: float, t1: float, recipe: dict[str, Any],
                ids: Any = None) -> dict[str, Any]:
    """Atma: [t0, t1) bolgesi ayri klip olur (region_split, 10 ms capraz gecis), ortadaki parcaya tarifin fx'i
    ve kuyrugu (tail_sec / head_sec) yazilir. Dondurur {clips, mid_id}."""
    r = beat_clips.region_split(clips, clip_id, t0, t1, beat_clips.XFADE, ids, recipe.get("fx") or [])
    if r["mid_id"]:
        for c in r["clips"]:
            if c.get("id") == r["mid_id"]:
                _set_tail(c, recipe)
    return r


def alternate_pan(clips: list[dict[str, Any]], ids: list[str], amount: float = AUTOPAN_AMOUNT) -> list[dict[str, Any]]:
    """Otomatik pan (pedalboard'da kanal pan otomasyonu yok): hedef klipler baslangic sirasina gore donusumlu
    sol/sag (-amount, +amount, ...). Ayni destedeki take'ler ayni pan'i alir."""
    out = [dict(c) for c in clips]
    want = set(ids or [])
    tg = [c for c in out if c.get("id") in want]
    groups: list[str] = []
    for c in sorted(tg, key=lambda x: (float(x.get("start") or 0.0), str(x.get("id")))):
        g = str(c.get("stack_id") or c.get("id"))
        if g not in groups:
            groups.append(g)
    a = max(0.0, min(1.0, float(amount)))
    for c in tg:
        i = groups.index(str(c.get("stack_id") or c.get("id")))
        c["pan"] = beat_clips.r6(-a if i % 2 == 0 else a)
    return out


def apply_adlib(clips: list[dict[str, Any]], ids: list[str], recipe: dict[str, Any], id_gen: Any = None) -> dict[str, Any]:
    """Adlib hizli efektini hedef kliplere uygular (tek islem = tek geri al). Dondurur {clips, ids}."""
    mode = recipe.get("mode")
    if mode == "autopan":
        return {"clips": alternate_pan(clips, ids, float(recipe.get("amount", AUTOPAN_AMOUNT))), "ids": list(ids)}
    if mode == "echo_tail":
        out = [dict(c) for c in clips]
        made = []
        reg = float(recipe.get("region_sec") or 0.5)
        tg = sorted([c for c in out if c.get("id") in set(ids)], key=lambda x: -float(x.get("start") or 0.0))
        for c in tg:
            s, e = beat_clips.clip_bounds(c)
            r = apply_throw(out, c["id"], max(s, e - reg), e, recipe, id_gen)
            out = r["clips"]
            if r["mid_id"]:
                made.append(r["mid_id"])
        return {"clips": out, "ids": made}
    out = []
    want = set(ids or [])
    for c in clips:
        d = dict(c)
        if d.get("id") in want:
            d["fx"] = [dict(f) for f in (d.get("fx") or []) if isinstance(f, dict)] + [dict(f) for f in recipe.get("fx") or []]
            _set_tail(d, recipe)
        out.append(d)
    return {"clips": out, "ids": list(ids)}


def catalog() -> dict[str, Any]:
    return {"ok": True, "adlib": [{"kind": k, "label": v} for k, v in ADLIB_KINDS.items()],
            "throws": [{"kind": "throw_" + k, "label": v} for k, v in THROW_KINDS.items()],
            "sync": [{"note": k, "label": SYNC_LABELS[k]} for k in ("1/4", "1/8", "1/8d")]}
