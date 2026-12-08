"""Kami Beat Revize 4: efekt semasi, efekt zinciri isleme (pedalboard / zarif yedek), VST3 parametreleri ve
eklentinin kendi penceresi.

- FX_SCHEMA: yerlesik efektlerin parametre tablosu (ad, birim, aralik, varsayilan). Anahtarlar mevcut fx
  sozluklerinin (VOCAL_PRESETS, beat_mcp) anahtarlariyla birebir ayni; arayuz (beat.js) surguleri bu tablodan
  kurar (api.beat_fx_schema).
- process(data, sr, fx_list, denoise): (N,2) float32 diziyi zincirden gecirir. pedalboard yoksa (bu Linux
  test ortami gibi) yalniz saf numpy ile birebir yapilabilen efektler (gain, 2a: delay) uygulanir, digerleri
  atlanir ve 'skipped' olarak bildirilir -> uygulama cokmeden kuru/yarim efektli calar. 2a: ozel efektler
  (CUSTOM_FX: ters reverb) zinciri bolumlere ayirir ve her makinede numpy ile islenir.
- VST3: load_plugin onbellekli havuz (ayni eklenti iki is parcaciginda ayni anda kullanilmaz), durum
  (state_b64 = plugin.raw_state) veya parametre degerleri (params = {ad: raw 0..1}) her islemede uygulanir.
  B2: values = {gercek_ad: fiziksel deger} (tarz onayarlari, 'Ana ayarlar') beat_vstmap.set_param ile atanir;
  state_b64'suz modulde havuzdaki ornek once eklentinin ilk durumuna doner (onceki kanalin ayari tasinmaz).
- vst_params(path): eklentinin parametre listesi (onbellekli; onemli ilk 24 + arama).
- open_editor(path, state_b64): plugin.show_editor() bloklar -> ayri SURECTE (python -m app.core.beat_fx
  --vst-editor / Kami.exe --vst-editor) calisir, pencere kapaninca durum JSON dosyasindan geri okunur.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import math
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _p(key: str, label: str, unit: str, lo: float, hi: float, default: float, step: float,
       pb: str | None = None, scale: str = "lin") -> dict[str, Any]:
    return {"key": key, "label": label, "unit": unit, "min": lo, "max": hi, "default": default, "step": step,
            "pb": pb or key, "scale": scale}


# type -> {label, group, pb (pedalboard sinifi), params:[...], fixed:{pb_kwarg: deger}}
FX_SCHEMA: dict[str, dict[str, Any]] = {
    "highpass": {"label": "Highpass", "group": "EQ", "pb": "HighpassFilter", "params": [
        _p("cutoff_hz", "Kesim", "Hz", 20.0, 2000.0, 90.0, 1.0, "cutoff_frequency_hz", "log")]},
    "lowpass": {"label": "Lowpass", "group": "EQ", "pb": "LowpassFilter", "params": [
        _p("cutoff_hz", "Kesim", "Hz", 500.0, 20000.0, 12000.0, 10.0, "cutoff_frequency_hz", "log")]},
    "peak": {"label": "Parametric EQ", "group": "EQ", "pb": "PeakFilter", "params": [
        _p("cutoff_hz", "Frekans", "Hz", 20.0, 20000.0, 1000.0, 1.0, "cutoff_frequency_hz", "log"),
        _p("gain_db", "Kazanç", "dB", -24.0, 24.0, 0.0, 0.1),
        _p("q", "Q", "", 0.1, 10.0, 1.0, 0.01)]},
    "lowshelf": {"label": "Low Shelf", "group": "EQ", "pb": "LowShelfFilter", "params": [
        _p("cutoff_hz", "Frekans", "Hz", 20.0, 2000.0, 150.0, 1.0, "cutoff_frequency_hz", "log"),
        _p("gain_db", "Kazanç", "dB", -24.0, 24.0, 0.0, 0.1),
        _p("q", "Q", "", 0.1, 4.0, 0.707, 0.01)]},
    "highshelf": {"label": "High Shelf", "group": "EQ", "pb": "HighShelfFilter", "params": [
        _p("cutoff_hz", "Frekans", "Hz", 1000.0, 20000.0, 8000.0, 10.0, "cutoff_frequency_hz", "log"),
        _p("gain_db", "Kazanç", "dB", -24.0, 24.0, 0.0, 0.1),
        _p("q", "Q", "", 0.1, 4.0, 0.707, 0.01)]},
    "deesser": {"label": "De-Esser", "group": "Dinamik", "pb": "PeakFilter", "fixed": {"q": 2.2}, "params": [
        _p("freq_hz", "Frekans", "Hz", 2000.0, 12000.0, 6800.0, 10.0, "cutoff_frequency_hz", "log"),
        _p("gain_db", "Azaltma", "dB", -18.0, 0.0, -4.0, 0.1)]},
    "compressor": {"label": "Compressor", "group": "Dinamik", "pb": "Compressor", "params": [
        _p("threshold_db", "Eşik", "dB", -60.0, 0.0, -18.0, 0.1),
        _p("ratio", "Oran", ":1", 1.0, 20.0, 4.0, 0.1),
        _p("attack_ms", "Atak", "ms", 0.1, 200.0, 8.0, 0.1, scale="log"),
        _p("release_ms", "Bırakma", "ms", 5.0, 1000.0, 85.0, 1.0, scale="log")]},
    "noisegate": {"label": "Noise Gate", "group": "Dinamik", "pb": "NoiseGate", "params": [
        _p("threshold_db", "Eşik", "dB", -80.0, 0.0, -42.0, 0.5),
        _p("ratio", "Oran", ":1", 1.0, 20.0, 6.0, 0.1),
        _p("attack_ms", "Atak", "ms", 0.1, 100.0, 1.0, 0.1, scale="log"),
        _p("release_ms", "Bırakma", "ms", 5.0, 1000.0, 100.0, 1.0, scale="log")]},
    # 01.12 (Windows'ta gercek pedalboard ile olculdu): pb.Limiter (JUCE) bir tavan sinirlayici DEGIL: -10 dBFS'te
    # sabit 4:1 ilk kademe + esikte tugla duvar + (3.75 - esik) dB makeup + 0 dBFS'te sert kirpma. Esik -1'de bile
    # tum sesi +4.75 dB yukseltiyor, duvar devreye girdiginde cikis kirpiliyordu. Artik ozel islem: cevrimdisi
    # np_limiter (onden bakan, 4x tepe tahmini, tavani asmaz, esigin altinda birim kazanc); canli monitorde
    # hizli kompresor + tavan kirpici (nedensel yaklasim).
    "limiter": {"label": "Limiter", "group": "Dinamik", "pb": "Limiter", "custom": True, "params": [
        _p("threshold_db", "Eşik", "dB", -24.0, 0.0, -1.0, 0.1),
        _p("release_ms", "Bırakma", "ms", 1.0, 1000.0, 100.0, 1.0, scale="log")]},
    "gain": {"label": "Gain", "group": "Dinamik", "pb": "Gain", "params": [
        _p("gain_db", "Kazanç", "dB", -24.0, 24.0, 0.0, 0.1)]},
    "distortion": {"label": "Saturator", "group": "Renk", "pb": "Distortion", "params": [
        _p("drive_db", "Sürüş", "dB", 0.0, 40.0, 3.0, 0.1)]},
    "chorus": {"label": "Chorus", "group": "Modülasyon", "pb": "Chorus", "params": [
        _p("rate_hz", "Hız", "Hz", 0.05, 10.0, 1.0, 0.01, scale="log"),
        _p("depth", "Derinlik", "%", 0.0, 1.0, 0.25, 0.01),
        _p("centre_delay_ms", "Gecikme", "ms", 1.0, 30.0, 7.0, 0.1),
        _p("feedback", "Geri besleme", "%", -0.95, 0.95, 0.0, 0.01),
        _p("mix", "Karışım", "%", 0.0, 1.0, 0.5, 0.01)]},
    "pitchshift": {"label": "Pitch Shift", "group": "Pitch", "pb": "PitchShift", "params": [
        _p("semitones", "Yarım ton", "st", -12.0, 12.0, 0.0, 0.1)]},
    "delay": {"label": "Delay", "group": "Alan", "pb": "Delay", "params": [
        _p("delay_seconds", "Süre", "sn", 0.01, 2.0, 0.25, 0.005),
        _p("feedback", "Geri besleme", "%", 0.0, 0.95, 0.2, 0.01),
        _p("mix", "Karışım", "%", 0.0, 1.0, 0.15, 0.01)]},
    "reverb": {"label": "Reverb", "group": "Alan", "pb": "Reverb", "params": [
        _p("room_size", "Oda", "%", 0.0, 1.0, 0.25, 0.01),
        _p("damping", "Sönüm", "%", 0.0, 1.0, 0.5, 0.01),
        _p("wet_level", "Islak", "%", 0.0, 1.0, 0.12, 0.01),
        _p("dry_level", "Kuru", "%", 0.0, 1.0, 0.9, 0.01),
        _p("width", "Genişlik", "%", 0.0, 1.0, 1.0, 0.01)]},
    # 2a: ters reverb (efekt atmasi). pedalboard'da hazir yok -> ozel (numpy) islem: ses ters cevrilir, reverb'un
    # yalniz islak kuyrugu alinir (pedalboard Reverb ya da numpy tarak yedegi), tekrar ters cevrilip kuruya eklenir.
    # Kabarma kelimeden ONCE duyulur; klibin head_sec alani bu kabarmaya yer acar.
    "reverse_reverb": {"label": "Ters Reverb", "group": "Alan", "pb": "Reverb", "custom": True, "params": [
        _p("room_size", "Oda", "%", 0.0, 1.0, 0.8, 0.01),
        _p("damping", "Sönüm", "%", 0.0, 1.0, 0.5, 0.01),
        _p("wet_level", "Islak", "%", 0.0, 1.0, 0.5, 0.01),
        _p("dry_level", "Kuru", "%", 0.0, 1.0, 1.0, 0.01)]},
    # B4: yerlesik ton duzeltici (cevrimdisi; YIN perde + nota bolutleme + gam, tek time_stretch cagrisi). Graillon 3
    # bu PC'de pedalboard'da yuklenmiyor (B2) -> tarz onayarlarinin ton adimi buna duser. Gam fx['scale'] alaninda
    # ('Am', 'auto' = proje tonu/vokalden); proje tonu degisince beat_tune.sync_scales esitler (scale_auto).
    # Canli monitorde ATLANIR (cevrimdisi analiz ister).
    "autotune": {"label": "Otomatik ton", "group": "Pitch", "pb": "time_stretch", "custom": True, "params": [
        _p("amount", "Güç", "%", 0.0, 100.0, 100.0, 1.0),
        _p("speed_ms", "Hız", "ms", 0.0, 200.0, 20.0, 1.0),
        _p("humanize", "İnsanlık", "%", 0.0, 100.0, 30.0, 1.0),
        _p("formant", "Formant koru", "", 0.0, 1.0, 1.0, 1.0)]},
    # B5b: "Bu sarkidaki vokal gibi" esleme EQ'su. fx['curve'] = [[hz, dB], ...] (1/3 oktav noktalari, +-8 dB);
    # beat_master'in dogrusal fazli FIR yolu (design_fir + fir_apply; gecikme telafili, boy degismez). Ozel
    # (numpy) islem: her makinede ayni; canli monitorde ATLANIR (FIR gecikmesi).
    "match_eq": {"label": "Eşleme EQ", "group": "EQ", "pb": "match_eq", "custom": True, "params": [
        _p("strength_pct", "Güç", "%", 0.0, 150.0, 100.0, 1.0)]},
    # B8a drop araclari (ozel numpy islem, zamana bagli: beat_drop; noktalar/vuruslar MUTLAK zaman cizelgesi sn'si).
    # filter_sweep: fx['mode'] lpf|hpf, fx['points'] [[t, hz], ...] (kesim otomasyonu); noktalar disinda birebir.
    "filter_sweep": {"label": "Filtre süpürmesi", "group": "EQ", "pb": "filter_sweep", "custom": True, "params": [
        _p("slope_db", "Eğim", "dB/okt", 12.0, 48.0, 24.0, 6.0),
        _p("res_db", "Rezonans", "dB", 0.0, 12.0, 3.0, 0.1)]},
    # pump: sidechain pompasi; fx['bpm'] + fx['origin'] (BPM'e senkron, 'rate' vurusta bir) ya da fx['hits'] (kick).
    "pump": {"label": "Sidechain pompası", "group": "Dinamik", "pb": "pump", "custom": True, "params": [
        _p("depth_db", "Derinlik", "dB", 0.0, 24.0, 8.0, 0.1),
        _p("release_ms", "Bırakma", "ms", 20.0, 1000.0, 180.0, 1.0, scale="log"),
        _p("attack_ms", "Atak", "ms", 0.5, 30.0, 3.0, 0.1),
        _p("rate", "Sıklık", "vuruş", 0.25, 4.0, 1.0, 0.25)]},
    # B8b hareketli efekt + komik paket (ozel numpy islem; beat_motion / beat_comedy). tape: klip duzeyi (kuyruklu klip
    # yolu: tampon klip basinda baslar), fx['mode'] stop|start|slow, fx['dur'] sn, fx['end_speed'] (slow).
    "tape": {"label": "Bant durdur / başlat", "group": "Hareket", "pb": "tape", "custom": True, "params": [
        _p("curve", "Eğri", "", 0.25, 4.0, 1.0, 0.05)]},
    "voice_shift": {"label": "Perde + formant (cırtlak / dev)", "group": "Pitch", "pb": "voice_shift", "custom": True, "params": [
        _p("semitones", "Yarım ton", "st", -12.0, 12.0, 8.0, 0.1),
        _p("window_ms", "Pencere", "ms", 20.0, 120.0, 50.0, 1.0)]},
    "robot": {"label": "Robot", "group": "Pitch", "pb": "robot", "custom": True, "params": [
        _p("pitch_hz", "Perde", "Hz", 50.0, 400.0, 110.0, 1.0, scale="log"),
        _p("ring_hz", "Halka mod.", "Hz", 0.0, 200.0, 30.0, 1.0),
        _p("ring_mix", "Halka karışımı", "%", 0.0, 1.0, 0.25, 0.01),
        _p("mix", "Karışım", "%", 0.0, 1.0, 1.0, 0.01)]},
    "drunk": {"label": "Drunk tune (wow)", "group": "Pitch", "pb": "drunk", "custom": True, "params": [
        _p("depth_cents", "Sapma", "cent", 5.0, 150.0, 60.0, 1.0),
        _p("rate_hz", "Hız", "Hz", 0.1, 4.0, 0.7, 0.01, scale="log")]},
    "fry": {"label": "Vocal fry", "group": "Renk", "pb": "fry", "custom": True, "params": [
        _p("depth", "Derinlik", "%", 0.0, 1.0, 0.6, 0.01),
        _p("rate_hz", "Darbe", "Hz", 20.0, 120.0, 55.0, 1.0),
        _p("jitter", "Düzensizlik", "%", 0.0, 0.6, 0.3, 0.01)]},
}
TIME_FX = {"filter_sweep", "pump", "voice_shift", "robot", "drunk", "fry"}   # B8a/B8b: mutlak baslangic sn ('_t0') ister
CUSTOM_FX = {k for k, v in FX_SCHEMA.items() if v.get("custom")}
LIVE_SKIP = {"autotune": "otomatik ton (yalnız çevrimdışı: canlı monitörde yok)",
             "match_eq": "eşleme EQ (yalnız çevrimdışı: canlı monitörde yok)",
             "filter_sweep": "filtre süpürmesi (zaman çizelgesine bağlı: canlı monitörde yok)",
             "pump": "sidechain pompası (zaman çizelgesine bağlı: canlı monitörde yok)",
             "tape": "bant durdur/başlat (klip düzeyi: canlı monitörde yok)",
             "voice_shift": "perde+formant (zaman çizelgesine bağlı: canlı monitörde yok)",
             "robot": "robot (zaman çizelgesine bağlı: canlı monitörde yok)",
             "drunk": "drunk tune (zaman çizelgesine bağlı: canlı monitörde yok)",
             "fry": "vocal fry (zaman çizelgesine bağlı: canlı monitörde yok)"}

VST_PARAM_TOP = 24          # cok parametreli eklentide arayuzde ilk gosterilen
_IMPORTANT = ("mix", "dry", "wet", "gain", "output", "input", "volume", "level", "threshold", "ratio", "attack",
              "release", "knee", "freq", "cutoff", "q", "drive", "sat", "pitch", "correction", "speed", "key",
              "scale", "size", "decay", "time", "feedback", "width", "depth", "rate", "tone", "ceiling", "amount")
_UNIMPORTANT = ("bypass", "midi", "cc ", "program", "preset", "learn", "oversampl", "latency", "ui ", "gui",
                "zoom", "theme", "license", "meter", "display")


def schema_public() -> dict[str, Any]:
    """Arayuz icin sema (pb alan adlari dahil degil; gerek yok ama zarar da yok)."""
    return {k: {"label": v["label"], "group": v["group"],
                "params": [{x: p[x] for x in ("key", "label", "unit", "min", "max", "default", "step", "scale")}
                           for p in v["params"]]}
            for k, v in FX_SCHEMA.items()}


def default_fx(fx_type: str) -> dict[str, Any] | None:
    sc = FX_SCHEMA.get(str(fx_type or "").lower())
    if not sc:
        return None
    out: dict[str, Any] = {"type": str(fx_type).lower()}
    for p in sc["params"]:
        out[p["key"]] = p["default"]
    return out


def _f(v: Any, d: float) -> float:
    if isinstance(v, bool):
        return d
    try:
        x = float(v)
    except (TypeError, ValueError):
        return d
    return x if math.isfinite(x) else d


def clamp_fx(fx: dict[str, Any]) -> dict[str, Any]:
    """Semadaki parametreleri araliga sikistirir (kopya). Bilinmeyen tur / VST oldugu gibi doner."""
    out = dict(fx or {})
    sc = FX_SCHEMA.get(str(out.get("type") or "").lower())
    if not sc:
        if str(out.get("type") or "").lower() == "vst3" and isinstance(out.get("params"), dict):
            out["params"] = {str(k): max(0.0, min(1.0, _f(v, 0.0))) for k, v in out["params"].items()}
        return out
    for p in sc["params"]:
        if p["key"] in out:
            out[p["key"]] = max(p["min"], min(p["max"], _f(out[p["key"]], p["default"])))
    return out


def fx_kwargs(fx: dict[str, Any]) -> tuple[str, dict[str, float]] | None:
    """Yerlesik efekt -> (pedalboard sinif adi, kwargs). Eksik parametre semadaki varsayilan; aralik sinirli."""
    t = str((fx or {}).get("type") or "").lower()
    sc = FX_SCHEMA.get(t)
    if not sc:
        return None
    c = clamp_fx(fx)
    kw = {p["pb"]: float(c.get(p["key"], p["default"])) for p in sc["params"]}
    kw.update(sc.get("fixed") or {})
    return sc["pb"], kw


def active_fx(fx_list: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    return [fx for fx in (fx_list or []) if isinstance(fx, dict) and not fx.get("bypass")]


CHAIN_HASH_VER = 4          # 01.12: limiter; B8a: filter_sweep/pump + zamana bagli islem; B8b: tape/voice_shift/robot/drunk/fry


def chain_hash(fx_list: list[dict[str, Any]] | None, denoise: bool = False) -> str:
    """Zincirin duyulan icerigini ozetler (bypass'li moduller ve gorsel alanlar haric)."""
    keep = []
    for fx in active_fx(fx_list):
        d = {k: v for k, v in fx.items() if k not in ("name", "ui", "id", "bypass")}
        keep.append(d)
    raw = json.dumps({"fx": keep, "dn": bool(denoise), "v": CHAIN_HASH_VER}, sort_keys=True, ensure_ascii=True, default=str)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


# ---------------- pedalboard erisimi (testte sahte modul enjekte edilebilir) ----------------
_PB_OVERRIDE: Any = None


def pedalboard_module():
    """pedalboard modulu ya da None. Testler _PB_OVERRIDE ile sahte (mock) modul verir."""
    if _PB_OVERRIDE is not None:
        return _PB_OVERRIDE or None
    try:
        import pedalboard as pb
        return pb
    except Exception:
        return None


def available() -> dict[str, Any]:
    pb = pedalboard_module()
    return {"pedalboard": pb is not None, "vst": pb is not None and hasattr(pb, "load_plugin"),
            "editor": pb is not None and os.name == "nt"}


# ---------------- yuklenemeyen eklentiler (01.12) ----------------
# Bazi VST3'ler pedalboard'da hic yuklenmez (Windows'ta: Auburn Sounds Graillon 3 "unsupported plugin format or
# scan failure"). Ilk hatada (yol, mtime) kalici kayda yazilir: tarz cozumu siradaki eklentiye / yerlesik yedege
# duser, her islemede tekrar denenip gunluk dolmaz. Eklenti guncellenince (mtime degisir) yeniden denenir.
_UNLOAD_LOCK = threading.Lock()
_UNLOAD: dict[str, dict[str, Any]] | None = None


def _unload_file() -> Path:
    from app import paths
    d = paths.DATA_DIR / "beat_settings"
    d.mkdir(parents=True, exist_ok=True)
    return d / "vst_unloadable.json"


def _unload_map() -> dict[str, dict[str, Any]]:
    global _UNLOAD
    if _UNLOAD is None:
        try:
            raw = json.loads(_unload_file().read_text(encoding="utf-8"))
            _UNLOAD = raw if isinstance(raw, dict) else {}
        except Exception:
            _UNLOAD = {}
    return _UNLOAD


def _mtime(path: str) -> float:
    try:
        return round(os.path.getmtime(path), 1)
    except OSError:
        return 0.0


def is_unloadable(path: str) -> str:
    """Yuklenemedigi kayitliysa hata metni, degilse ''."""
    if not path:
        return ""
    with _UNLOAD_LOCK:
        e = _unload_map().get(os.path.normcase(str(path)))
    if not e or float(e.get("mtime") or 0.0) != _mtime(path):
        return ""
    return str(e.get("error") or "yüklenemiyor")


def mark_unloadable(path: str, error: str) -> None:
    with _UNLOAD_LOCK:
        m = _unload_map()
        m[os.path.normcase(str(path))] = {"error": str(error)[:240], "mtime": _mtime(path)}
        try:
            _unload_file().write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception:
            log.debug("vst_unloadable yazilamadi", exc_info=True)


def forget_unloadable(path: str = "") -> None:
    """Kaydi sil (tek yol ya da hepsi): kullanici 'yeniden dene' dediginde."""
    with _UNLOAD_LOCK:
        m = _unload_map()
        if path:
            m.pop(os.path.normcase(str(path)), None)
        else:
            m.clear()
        try:
            _unload_file().write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception:
            pass


class PluginUnloadable(ImportError):
    pass


# ---------------- tek VST is parcacigi (01.12, Windows'ta olculdu) ----------------
# JUCE, VST'ye ILK dokunan is parcacigini "mesaj is parcacigi" yapar; baska is parcaciklari sonradan eklenti
# yukleyemez/sifirlayamaz ("must be reloaded on the main thread": TDR Kotelnikov, IVGI2, MJUCjr ...). Kami'de
# isler her seferinde farkli pywebview/MCP is parcacigindan gelir -> VST'ler rastgele yuklenemiyor ya da
# atlaniyordu. Tum pedalboard VST isleri (yukleme, parametre okuma, isleme) bu tek kalici is parcacigindan gecer.
class _VstThread:
    def __init__(self) -> None:
        import queue
        self._q: Any = queue.Queue()
        self._t: threading.Thread | None = None
        self._lock = threading.Lock()

    def _loop(self) -> None:
        while True:
            fn, a, kw, fut = self._q.get()
            if not fut.set_running_or_notify_cancel():
                continue
            try:
                fut.set_result(fn(*a, **kw))
            except BaseException as exc:          # noqa: BLE001 - cagirana aynen iletilir
                fut.set_exception(exc)

    def is_current(self) -> bool:
        return self._t is not None and threading.current_thread() is self._t

    def run(self, fn, *a, **kw):
        if self.is_current():
            return fn(*a, **kw)
        with self._lock:
            if self._t is None or not self._t.is_alive():
                self._t = threading.Thread(target=self._loop, name="kami-vst", daemon=True)
                self._t.start()
        from concurrent.futures import Future
        fut: Future = Future()
        self._q.put((fn, a, kw, fut))
        return fut.result()


VST_THREAD = _VstThread()


def vst_run(fn, *a, **kw):
    """fn'i VST is parcaciginda calistir (zaten oradaysa dogrudan)."""
    return VST_THREAD.run(fn, *a, **kw)


# ---------------- VST3 havuzu ----------------
class _PluginPool:
    """Ayni yoldaki eklenti icin bos ornek havuzu: ayni ornek iki is parcaciginda ayni anda kullanilmaz;
    load_plugin (yavas olabilir) her islemede tekrarlanmaz."""

    def __init__(self) -> None:
        self._free: dict[str, list[Any]] = {}
        self._init: dict[int, bytes] = {}
        self._lock = threading.Lock()

    def acquire(self, pb, path: str):
        with self._lock:
            lst = self._free.get(path) or []
            if lst:
                return lst.pop()
        prev = is_unloadable(path)
        if prev:
            raise PluginUnloadable(prev)
        try:
            plg = vst_run(pb.load_plugin, path)
        except (ImportError, RuntimeError, ValueError) as exc:
            msg = str(exc)
            if "load plugin" in msg.lower() or "scan" in msg.lower() or "unsupported" in msg.lower():
                mark_unloadable(path, msg.strip().splitlines()[-1] if msg.strip() else "yüklenemiyor")
                raise PluginUnloadable(is_unloadable(path)) from exc
            raise
        # B2: ilk (varsayilan) durum saklanir; havuzdan tekrar alinan ornek onceki kanalin ayarini tasimasin
        try:
            self._init[id(plg)] = bytes(plg.raw_state)
        except Exception:
            pass
        return plg

    def initial_state(self, plugin: Any) -> bytes | None:
        return self._init.get(id(plugin))

    def release(self, path: str, plugin: Any) -> None:
        if id(plugin) in TAINTED:
            TAINTED.discard(id(plugin))
            self._init.pop(id(plugin), None)
            return
        with self._lock:
            lst = self._free.setdefault(path, [])
            if len(lst) < 3:
                lst.append(plugin)
            else:
                self._init.pop(id(plugin), None)

    def clear(self) -> None:
        with self._lock:
            self._free.clear()
            self._init.clear()


POOL = _PluginPool()


def apply_vst_state(plugin: Any, fx: dict[str, Any], report: list | None = None) -> None:
    """Sira: (state_b64 yoksa eklentinin ilk durumu -> havuzdaki ornek temiz baslar) -> state_b64 (eklentinin
    kendi penceresinden) -> values (B2: {gercek_ad: fiziksel deger}, beat_vstmap.set_param; tarz onayarlari ve
    'Ana ayarlar' surguleri) -> params (ham 0..1 surguler; en son, kullanicinin son dokunusu kazanir).
    report verilirse set_param sonuclari eklenir (dogrulama araci)."""
    st = fx.get("state_b64")
    if st:
        try:
            plugin.raw_state = base64.b64decode(st)
        except Exception:
            log.debug("VST durumu yuklenemedi", exc_info=True)
    else:
        init = POOL.initial_state(plugin)
        if init:
            try:
                plugin.raw_state = init
            except Exception:
                log.debug("VST ilk durumu geri yuklenemedi", exc_info=True)
    values = fx.get("values")
    if isinstance(values, dict) and values:
        from app.core import beat_vstmap
        ref = beat_vstmap.ref_name(str(fx.get("vst_key") or "")) or beat_vstmap.ref_name(
            beat_vstmap.key_for(fx.get("path") or fx.get("name") or ""))
        res = beat_vstmap.apply_values(plugin, values, ref)
        bad = [r for r in res if not r.get("ok")]
        if bad:
            log.info("VST %s: %d/%d deger dogrulanamadi: %s", fx.get("name") or fx.get("path"), len(bad), len(res),
                     ", ".join(f"{r['name']}={r['want']!r}->{r['text']!r}" for r in bad[:6]))
        if report is not None:
            report.extend(res)
    params = fx.get("params")
    if isinstance(params, dict) and params:
        table = getattr(plugin, "parameters", {}) or {}
        for k, v in params.items():
            prm = table.get(k)
            if prm is None:
                continue
            try:
                prm.raw_value = max(0.0, min(1.0, float(v)))
            except Exception:
                log.debug("VST parametresi ayarlanamadi: %s", k, exc_info=True)


def build_plugins(pb, fx_list: list[dict[str, Any]] | None) -> tuple[list[Any], list[tuple[str, Any]], list[str]]:
    """pedalboard eklenti listesi + havuza geri verilecek VST'ler + atlanan moduller."""
    plugins: list[Any] = []
    borrowed: list[tuple[str, Any]] = []
    skipped: list[str] = []
    for fx in active_fx(fx_list):
        t = str(fx.get("type") or "").lower()
        try:
            if t == "vst3":
                vp = str(fx.get("path") or "")
                if not vp or not os.path.exists(vp) or not hasattr(pb, "load_plugin"):
                    skipped.append(fx.get("name") or "vst3")
                    continue
                plg = POOL.acquire(pb, vp)
                apply_vst_state(plg, fx)
                plugins.append(plg)
                borrowed.append((vp, plg))
                continue
            if t in LIVE_SKIP:       # B4: cevrimdisi efekt canli zincire girmez (acik not)
                skipped.append(LIVE_SKIP[t])
                continue
            if t == "limiter":       # canli (nedensel) yaklasim: hizli kompresor + tavan kirpici
                c = clamp_fx(fx)
                thr = _f(c.get("threshold_db"), -1.0)
                plugins.append(pb.Compressor(threshold_db=thr, ratio=20.0, attack_ms=0.5,
                                             release_ms=_f(c.get("release_ms"), 100.0)))
                if hasattr(pb, "Clipping"):
                    plugins.append(pb.Clipping(threshold_db=thr))
                continue
            spec = fx_kwargs(fx)
            if spec is None or not hasattr(pb, spec[0]):
                skipped.append(t or "?")
                continue
            plugins.append(getattr(pb, spec[0])(**spec[1]))
        except Exception:
            log.debug("FX dugumu eklenemedi: %s", fx, exc_info=True)
            skipped.append(t or "?")
    return plugins, borrowed, skipped


def _chunked_feedback(x, d: int, fb: float, feed_input_delayed: bool):
    """Geri beslemeli gecikme hatti, d ornek bloklar halinde vektorel.
    feed_input_delayed=True : w[t] = x[t-d] + fb*w[t-d]   (pedalboard/JUCE Delay'in islak cikisi)
    feed_input_delayed=False: y[t] = x[t]   + fb*y[t-d]   (tarak filtresi)"""
    import numpy as np
    n = len(x)
    y = np.zeros_like(x) if feed_input_delayed else x.astype("float32", copy=True)
    d = max(1, int(d))
    for k in range(d, n, d):
        m = min(d, n - k)
        if feed_input_delayed:
            y[k:k + m] = x[k - d:k - d + m] + fb * y[k - d:k - d + m]
        else:
            y[k:k + m] += fb * y[k - d:k - d + m]
    return y


def _np_delay(data, sr: int, fx: dict[str, Any]):
    """pedalboard.Delay ile ayni dogrusal model: islak = gecikme hattinin ciktisi (girdi + fb*islak geri beslenir),
    cikis = (1-mix)*kuru + mix*islak."""
    c = clamp_fx(fx)
    d = int(round(_f(c.get("delay_seconds"), 0.25) * sr))
    fb = _f(c.get("feedback"), 0.2)
    mix = _f(c.get("mix"), 0.15)
    w = _chunked_feedback(data, d, fb, True)
    return ((1.0 - mix) * data + mix * w).astype("float32")


_COMB_MS = (29.7, 37.1, 41.1, 43.7)


def _np_reverb_wet(x, sr: int, room: float, damping: float):
    """Yalniz islak reverb kuyrugu (pedalboard yokken): 4 paralel tarak, oda boyutu geri beslemeyi belirler.
    Yaklasiktir (Freeverb degil) ama kuyruk uzunlugu/yogunlugu ayni yonde davranir."""
    import numpy as np
    g = 0.70 + 0.27 * max(0.0, min(1.0, room))
    g *= 1.0 - 0.15 * max(0.0, min(1.0, damping))
    m = x.mean(axis=1) if x.ndim == 2 else x
    wl = np.zeros(len(m), dtype="float32")
    wr = np.zeros(len(m), dtype="float32")
    for k, ms in enumerate(_COMB_MS):
        y = _chunked_feedback(m.astype("float32"), int(round(ms / 1000.0 * sr)), g, False) - m
        wl += y
        wr += y if k % 2 == 0 else -y * 0.6 + y * 0.4
    norm = (1.0 - g) * 1.6
    return (np.stack([wl, wr], axis=1) * norm).astype("float32")


def _run_min(a, w: int):
    """out[i] = min(a[i:i+w]) (van Herk / Gil-Werman, vektorel). len(a) >= w."""
    import numpy as np
    n = len(a)
    m = -(-n // w) * w
    buf = np.full(m, np.inf)
    buf[:n] = a
    b = buf.reshape(-1, w)
    g = np.minimum.accumulate(b, axis=1).ravel()
    h = np.minimum.accumulate(b[:, ::-1], axis=1)[:, ::-1].ravel()
    k = n - w + 1
    return np.minimum(h[:k], g[w - 1:w - 1 + k])


def _peak_env(x, floor_lin: float):
    """Ornek basina tepe (kanallarin en buyugu); floor_lin*0.7 ustune cikan parcalarda 4x ust orneklemeyle ara
    ornek tepeleri de dahil (ara tepe ornek tepesini ~3 dB'den fazla asmaz, alttakiler tavana ulasamaz)."""
    import numpy as np
    ax = np.max(np.abs(x), axis=1).astype("float64")
    n = len(x)
    chunk, pad, up = 1 << 14, 64, 4
    for s in range(0, n, chunk):
        if float(np.max(ax[s:s + chunk])) < floor_lin * 0.70:
            continue
        a, b = max(0, s - pad), min(n, s + chunk + pad)
        seg = np.asarray(x[a:b], dtype="float64")
        m = len(seg)
        if m < 8:
            continue
        S = np.fft.rfft(seg, axis=0)
        Z = np.zeros((m * up // 2 + 1, seg.shape[1]), dtype=complex)
        Z[:len(S)] = S
        y = np.max(np.abs(np.fft.irfft(Z, m * up, axis=0) * up), axis=1)
        lo = s - a
        cnt = min(chunk, n - s)
        ax[s:s + cnt] = np.maximum(ax[s:s + cnt], y[lo * up:(lo + cnt) * up].reshape(cnt, up).max(axis=1))
    return ax


def np_limiter(data, sr: int, ceiling_db: float = -1.0, release_ms: float = 100.0, look_ms: float = 5.0):
    """Onden bakan tepe sinirlayici (cevrimdisi, gecikmesiz, saf numpy). Gereken kazanc g=min(1, tavan/tepe);
    once ortalanmis minimum (yaricap 2A), sonra nedensel tutma (release_ms), sonra kutu yumusatma (yaricap A).
    Her adim minimumu korudugu icin sonuc her ornekte gereken kazancin altinda: (tahmini gercek) tepe tavani
    asmaz; tavanin altindaki ses birim kazancla gecer. Atak = 2A rampa (A = look_ms), birakma = tutma + 2A rampa."""
    import numpy as np
    x = np.asarray(data, dtype="float32")
    if x.ndim == 1:
        x = x[:, None]
    n = len(x)
    if n == 0:
        return x
    c = 10.0 ** (float(ceiling_db) / 20.0)
    need = np.minimum(1.0, c / np.maximum(_peak_env(x, c), 1e-12))
    if float(need.min()) >= 1.0:
        return x
    a = max(1, int(round(look_ms * sr / 1000.0)))
    hold = max(a, int(round(max(0.0, release_ms) * sr / 1000.0)))
    r1 = 2 * a
    g1 = _run_min(np.concatenate([np.ones(r1), need, np.ones(r1)]), 2 * r1 + 1)
    gh = _run_min(np.concatenate([np.ones(hold), g1]), hold + 1)
    pad = np.concatenate([np.full(a, gh[0]), gh, np.full(a, gh[-1])])
    cs = np.concatenate([[0.0], np.cumsum(pad)])
    g = (cs[2 * a + 1:] - cs[:-(2 * a + 1)]) / (2 * a + 1)
    g = np.minimum(g, 1.0)
    return (x * g[:n, None].astype("float32")).astype("float32")


def _limiter_fx(data, sr: int, fx: dict[str, Any], pb=None):
    c = clamp_fx(fx)
    return np_limiter(data, sr, _f(c.get("threshold_db"), -1.0), _f(c.get("release_ms"), 100.0))


def _autotune_fx(data, sr: int, fx: dict[str, Any], pb=None):
    from app.core import beat_tune
    c = clamp_fx(fx)
    return beat_tune.fx_process(data, sr, c, pb)


def _reverse_reverb(data, sr: int, fx: dict[str, Any], pb=None):
    import numpy as np
    c = clamp_fx(fx)
    room, damp = _f(c.get("room_size"), 0.8), _f(c.get("damping"), 0.5)
    wet_l, dry_l = _f(c.get("wet_level"), 0.5), _f(c.get("dry_level"), 1.0)
    rev = np.ascontiguousarray(data[::-1])
    wet = None
    if pb is not None and hasattr(pb, "Reverb") and hasattr(pb, "Pedalboard"):
        try:
            board = pb.Pedalboard([pb.Reverb(room_size=room, damping=damp, wet_level=1.0, dry_level=0.0, width=1.0)])
            wet = np.asarray(board(np.ascontiguousarray(rev.T), sr), dtype="float32").T
            if wet.shape != rev.shape:
                wet = None
        except Exception:
            log.debug("ters reverb: pedalboard Reverb kullanilamadi", exc_info=True)
            wet = None
    if wet is None:
        wet = _np_reverb_wet(rev, sr, room, damp)
    return (data * dry_l + wet[::-1] * wet_l).astype("float32")


MATCH_EQ_TAPS = 4097
_MEQ_CACHE: dict[str, Any] = {}


def match_eq_curve(fx: dict[str, Any]) -> list[list[float]]:
    """fx['curve'] -> temiz [[hz, dB]] listesi (artan hz, +-12 dB sinirli, en fazla 64 nokta)."""
    pts = []
    for it in (fx or {}).get("curve") or []:
        try:
            hz, db = float(it[0]), float(it[1])
        except (TypeError, ValueError, IndexError):
            continue
        if math.isfinite(hz) and math.isfinite(db) and 10.0 <= hz <= 24000.0:
            pts.append([hz, max(-12.0, min(12.0, db))])
    pts.sort(key=lambda p: p[0])
    return pts[:64]


def match_eq_gain(fx: dict[str, Any], f):
    """Analiz izgarasinda (f, Hz) kazanc egrisi dB: noktalar arasi log-frekans dogrusal, uclar sabit; x guc."""
    import numpy as np
    pts = match_eq_curve(fx)
    if not pts:
        return np.zeros(len(f))
    k = _f(clamp_fx(fx).get("strength_pct"), 100.0) / 100.0
    lx = np.log2([p[0] for p in pts])
    ly = np.array([p[1] for p in pts], dtype="float64")
    return np.interp(np.log2(np.maximum(np.asarray(f, dtype="float64"), 1.0)), lx, ly) * k


def _match_eq_fx(data, sr: int, fx: dict[str, Any], pb=None):
    import numpy as np
    from app.core import beat_master
    f = beat_master.freqs(sr)
    g = match_eq_gain(fx, f)
    if float(np.max(np.abs(g))) < 0.01:
        return np.asarray(data, dtype="float32")
    key = hashlib.sha1(json.dumps([match_eq_curve(fx), clamp_fx(fx).get("strength_pct"), sr]).encode()).hexdigest()
    h = _MEQ_CACHE.get(key)
    if h is None:
        h = beat_master.design_fir(g, sr, MATCH_EQ_TAPS)
        if len(_MEQ_CACHE) > 32:
            _MEQ_CACHE.clear()
        _MEQ_CACHE[key] = h
    return np.asarray(beat_master.fir_apply(data, h), dtype="float32")


def _sweep_fx(data, sr: int, fx: dict[str, Any], pb=None):
    from app.core import beat_drop
    return beat_drop.fx_sweep(data, sr, fx, pb)


def _pump_fx(data, sr: int, fx: dict[str, Any], pb=None):
    from app.core import beat_drop
    return beat_drop.fx_pump(data, sr, fx, pb)


def _b8b_fx(name: str):
    def run(data, sr: int, fx: dict[str, Any], pb=None):
        if name == "tape":
            from app.core import beat_motion
            return beat_motion.fx_tape(data, sr, fx, pb)
        from app.core import beat_comedy
        return getattr(beat_comedy, "fx_" + name)(data, sr, fx, pb)
    return run


def _numpy_fallback(data, fx: dict[str, Any], sr: int = 48000):
    """pedalboard yokken birebir (dogrusal) yapilabilen efektler: gain, delay. Desteklenmiyorsa None."""
    t = str(fx.get("type") or "").lower()
    if t == "gain":
        g = 10.0 ** (_f(clamp_fx(fx).get("gain_db"), 0.0) / 20.0)
        return (data * g).astype("float32")
    if t == "delay":
        return _np_delay(data, sr, fx)
    return None


def process(data, sr: int, fx_list: list[dict[str, Any]] | None, denoise: bool = False,
            denoise_fn=None, t0_sec: float = 0.0) -> tuple[Any, dict[str, Any]]:
    """(N,2) float32 -> (N,2) float32 (ayni uzunluk). info: {engine, applied, skipped}.
    B8a: t0_sec = tamponun ilk orneginin mutlak zaman cizelgesi saniyesi (zamana bagli TIME_FX icin)."""
    import numpy as np
    info: dict[str, Any] = {"engine": "none", "applied": 0, "skipped": []}
    out = np.asarray(data, dtype="float32")
    if denoise and denoise_fn is not None and len(out):
        try:
            out = denoise_fn(out, sr)
            info["applied"] += 1
        except Exception:
            log.debug("denoise atlandi", exc_info=True)
            info["skipped"].append("denoise")
    act = active_fx(fx_list)
    if not act or not len(out):
        return out, info
    pb = pedalboard_module()
    info["engine"] = "pedalboard" if pb is not None else "numpy"
    # 2a: ozel (numpy) efektler (ters reverb) zinciri bolumlere ayirir; aradaki bolumler pedalboard ile tek seferde
    runs: list[tuple[bool, list[dict[str, Any]]]] = []
    for fx in act:
        cu = str(fx.get("type") or "").lower() in CUSTOM_FX
        if runs and not cu and not runs[-1][0]:
            runs[-1][1].append(fx)
        else:
            runs.append((cu, [fx]))
    for cu, run in runs:
        if cu:
            ct = str(run[0].get("type") or "").lower()
            if ct == "autotune" and (pb is None or not hasattr(pb, "time_stretch")):
                info["skipped"].append("otomatik ton (pedalboard time_stretch yok)")
                continue
            try:
                fn = {"limiter": _limiter_fx, "autotune": _autotune_fx, "match_eq": _match_eq_fx,
                      "filter_sweep": _sweep_fx, "pump": _pump_fx,
                      **{k: _b8b_fx(k) for k in ("tape", "voice_shift", "robot", "drunk", "fry")}}.get(ct, _reverse_reverb)
                out = fn(out, sr, dict(run[0], _t0=float(t0_sec)) if ct in TIME_FX else run[0], pb)
                info["applied"] += 1
            except Exception:
                log.debug("ozel efekt atlandi", exc_info=True)
                info["skipped"].append(ct or "?")
        elif pb is not None:
            if any(str(f.get("type") or "").lower() == "vst3" for f in run):
                out = vst_run(_process_pb, pb, out, sr, run, info)
            else:
                out = _process_pb(pb, out, sr, run, info)
        else:
            for fx in run:
                r = _numpy_fallback(out, fx, sr)
                if r is None:
                    info["skipped"].append(str(fx.get("type") or "?"))
                else:
                    out = r
                    info["applied"] += 1
    return out, info


# ---------------- ana is parcacigi disinda sifirlanamayan VST'ler (01.12) ----------------
# Windows'ta olculdu: IVGI2, MJUCjr, MBitFun sifirlanirken (reset=True) yeniden yuklenmek ister ve pedalboard bunu
# yalniz ana is parcaciginda yapar ("must be reloaded on the main thread"). Kami'de render hep is parcaciginda
# (pywebview API, MCP araclari) -> bu eklentili tarzlar uygulamada patliyordu. Yol: reset=False + 1 sn sessizlik
# on-dolgusu (ic durum bosalir; MJUCjr'de ana is parcacigi sonucuyla fark -75 dB) + gecikme telafisi (reset=False
# yolunda pedalboard eklenti gecikmesini telafi etmez; IVGI2 4 ornek) capraz korelasyonla.
NORESET: set[str] = set()
TAINTED: set[int] = set()           # basarisiz reset gormus ornekler: havuza geri konmaz
NORESET_FLUSH_S = 1.0
NORESET_PAD = 8192


NORESET_LAG_MAX = 2048
NORESET_LAG_NORM = 0.6


def _xcorr_lag(a, b, max_lag: int, min_norm: float = 0.0) -> int:
    """b, a'nin kac ornek gecikmis hali (0..max_lag). En enerjik <=1.5 sn bolumde FFT korelasyonu."""
    import numpy as np
    a = np.asarray(a, dtype="float64")
    b = np.asarray(b, dtype="float64")
    n = len(a)
    w = min(n, 72000)
    if w < 256 or float(np.max(np.abs(a))) < 1e-6:
        return 0
    hop = max(1, w // 4)
    starts = list(range(0, max(1, n - w + 1), hop))
    e = np.cumsum(np.concatenate([[0.0], a * a]))
    s0 = max(starts, key=lambda s: e[min(n, s + w)] - e[s])
    x = a[s0:s0 + w]
    y = b[s0:s0 + w + max_lag]
    m = 1 << int(np.ceil(np.log2(len(x) + len(y))))
    c = np.fft.irfft(np.fft.rfft(y, m) * np.conj(np.fft.rfft(x, m)), m)[:max_lag + 1]
    top = float(np.max(c))
    if top <= 0.0:
        return 0
    if min_norm > 0.0:                        # normalize korelasyon: zayifsa (gecikmis kopya degil) gecikme yok
        den = float(np.sqrt(np.sum(x * x) * np.sum(y[:len(x) + max_lag] ** 2)))
        if den <= 0.0 or top / den < min_norm:
            return 0
    # periyodik seste (uzatilmis nota) esit tepeler olur: maksimumun %95'ine ulasan EN ERKEN yerel tepe
    left = np.concatenate([[-np.inf], c[:-1]])
    right = np.concatenate([c[1:], [-np.inf]])
    ok = (c >= left) & (c >= right) & (c >= 0.95 * top)
    return int(np.argmax(ok)) if bool(np.any(ok)) else int(np.argmax(c))


NORESET_DRAIN_MAX_S = 12
NORESET_DRAIN_MIN_S = 3
NORESET_DRAIN_FLOOR = 3e-5          # ~ -90 dBFS


def _drain(plg, c: int, sr: int) -> None:
    """Sifirlamasiz yolda onceki render'in kuyrugu (geri beslemeli delay, uzun reverb) bir sonrakine tasmasin:
    cikis ~-90 dBFS altina inene kadar 1 sn'lik sessizlik besle (en cok NORESET_DRAIN_MAX_S). 01.12."""
    import numpy as np
    z = np.zeros((c, sr), "float32")
    for i in range(NORESET_DRAIN_MAX_S):
        out = np.asarray(plg(z, sr, reset=False))
        # en az NORESET_DRAIN_MIN_S: parametre yumusatmasi otursun (MDelay gecikme suresini teyp gibi kaydirarak
        # degistirir; 500 -> 375 ms gecisi 1 sn'de bitmedi, ilk yankilar 228/354 ms'ye dustu - Windows'ta olculdu)
        if i + 1 >= NORESET_DRAIN_MIN_S and float(np.max(np.abs(out))) < NORESET_DRAIN_FLOOR:
            break


def _noreset_call(plg, x2, sr: int):
    """x2 (kanal, ornek) -> ayni boyut; reset=False + kuyruk bosaltma + on-dolgu + gecikme telafisi."""
    import numpy as np
    c, n = x2.shape
    _drain(plg, c, sr)
    f = int(NORESET_FLUSH_S * sr)
    z = np.concatenate([np.zeros((c, f), "float32"), x2, np.zeros((c, NORESET_PAD), "float32")], axis=1)
    y = np.asarray(plg(np.ascontiguousarray(z), sr, reset=False), dtype="float32")
    if y.ndim == 1:
        y = y[None, :]
    # 01.12 (Windows, MDelay): delay/reverb ciktisi girisin gecikmis kopyasidir; capraz korelasyon yankinin kendisini
    # "eklenti gecikmesi" sanip siliyordu (1/8 noktali yanki 375 -> 109 ms). Gercek eklenti gecikmesi ~43 ms altinda:
    # yalniz bu aralikta ve korelasyon gucluyse (normalize >= 0.6) telafi et.
    lag = _xcorr_lag(x2.mean(axis=0), y[:, f:].mean(axis=0), NORESET_LAG_MAX, min_norm=NORESET_LAG_NORM)
    out = y[:, f + lag:f + lag + n]
    if out.shape[1] < n:
        out = np.concatenate([out, np.zeros((out.shape[0], n - out.shape[1]), "float32")], axis=1)
    return out


def _is_main_thread_reload(exc: BaseException) -> bool:
    return isinstance(exc, RuntimeError) and "main thread" in str(exc).lower()


def _run_chain_each(plugins: list[Any], paths: dict[int, str], x2, sr: int):
    """Eklentileri tek tek (cevrimdisi tum tampon: zincirle ayni sonuc); sifirlanamayanlar _noreset_call."""
    import numpy as np
    y = x2
    for plg in plugins:
        path = paths.get(id(plg), "")
        if path and path in NORESET:
            y = _noreset_call(plg, y, sr)
            continue
        try:
            x_in = y
            y = np.asarray(plg(np.ascontiguousarray(y), sr, reset=True), dtype="float32")
            # 01.12 (Windows'ta olculdu): MDelay reset=True ile HER IKINCI cagrida tamamen sessiz cikti veriyor (ham
            # pedalboard'da da: 0.9 / 0 / 0.9 / 0). Sesli girise tam sessiz cikti -> sifirlamasiz yolla tekrar ve
            # eklentiyi bir daha sifirlama (NORESET). Gercekten sessiz cikmasi gereken durumda da sonuc ayni (sessiz).
            if path and float(np.max(np.abs(y))) == 0.0 and float(np.max(np.abs(x_in))) > 1e-4:
                # Once bir kez daha reset=True: MDelay'de sifirlama donusumlu calisiyor, ikinci deneme temiz ve gercek
                # sifirlanmis sonuc verir (sifirlamasiz yolda MDelay gecikme degisiminde yankiyi yanlis yere koyuyordu).
                y = np.asarray(plg(np.ascontiguousarray(x_in), sr, reset=True), dtype="float32")
                if float(np.max(np.abs(y))) == 0.0:
                    NORESET.add(path)
                    log.info("VST sifirlaninca sessiz kaldi, sifirlamasiz yol: %s", path)
                    y = _noreset_call(plg, x_in, sr)
        except RuntimeError as exc:
            if not (path and _is_main_thread_reload(exc)):
                raise
            # Normalde VST is parcacigi mesaj is parcacigidir ve buraya dusulmez. Dusulduyse (JUCE'ye once baska is
            # parcacigi dokunmus): basarisiz reset ornegi kalici bozar (olculdu: -24.7 dB fark) -> taze ornek.
            NORESET.add(path)
            log.info("VST sifirlanamiyor (mesaj is parcacigi baska), on-dolgu yolu: %s", path)
            TAINTED.add(id(plg))
            y = _noreset_call(plg, y, sr)
        if y.ndim == 1:
            y = y[None, :]
    return y


def _process_pb(pb, out, sr: int, run: list[dict[str, Any]], info: dict[str, Any]):
    import numpy as np
    plugins, borrowed, skipped = build_plugins(pb, run)
    info["skipped"] += skipped
    try:
        if plugins:
            x2 = np.ascontiguousarray(out.T)                 # pedalboard (kanal, ornek) bekler
            paths = {id(plg): vp for vp, plg in borrowed}
            if borrowed:
                res = _run_chain_each(plugins, paths, x2, sr)
            else:
                res = pb.Pedalboard(plugins)(x2, sr)
            res = np.asarray(res, dtype="float32").T
            n = len(out)
            if len(res) < n:                                  # uzunluk korunur (zaman hizasi)
                res = np.concatenate([res, np.zeros((n - len(res), res.shape[1]), dtype="float32")])
            if res.shape[1] == 1:
                res = np.repeat(res, 2, axis=1)
            out = np.ascontiguousarray(res[:n, :2])
            info["applied"] += len(plugins)
    finally:
        for vp, plg in borrowed:
            POOL.release(vp, plg)
    return out


# ---------------- VST3 parametreleri ----------------
_PARAM_CACHE: dict[tuple[str, float], list[dict[str, Any]]] = {}
_PARAM_LOCK = threading.Lock()


def _param_score(name: str, idx: int) -> float:
    n = name.lower()
    s = 0.0
    if any(k in n for k in _IMPORTANT):
        s += 10.0
    if any(k in n for k in _UNIMPORTANT):
        s -= 20.0
    return s - idx * 0.01     # esitlikte eklentinin kendi sirasi


def _describe_param(key: str, prm: Any) -> dict[str, Any]:
    def g(attr, d=None):
        try:
            return getattr(prm, attr)
        except Exception:
            return d
    rng = g("range") or (None, None, None)
    vals = g("valid_values") or []
    try:
        vals = [str(v) for v in list(vals)[:64]]
    except Exception:
        vals = []
    return {
        "key": key, "label": str(g("name", key) or key), "unit": str(g("units", "") or g("label", "") or ""),
        "raw": _f(g("raw_value", 0.0), 0.0), "default_raw": _f(g("default_raw_value", g("raw_value", 0.0)), 0.0),
        "text": str(g("string_value", "") or ""),
        "min": rng[0] if isinstance(rng, (tuple, list)) and len(rng) > 0 else None,
        "max": rng[1] if isinstance(rng, (tuple, list)) and len(rng) > 1 else None,
        "boolean": bool(g("is_boolean", False)), "steps": int(_f(g("num_steps", 0), 0)) if g("is_discrete", False) else 0,
        "choices": vals if g("is_discrete", False) and 0 < len(vals) <= 64 else [],
    }


def vst_params(path: str, query: str = "", limit: int = VST_PARAM_TOP, refresh: bool = False) -> dict[str, Any]:
    """Eklentinin parametreleri. Onemli ilk `limit` (query bossa) veya ada gore arama sonuclari.
    Liste (path, mtime) anahtariyla onbelleklenir."""
    pb = pedalboard_module()
    if pb is None or not hasattr(pb, "load_plugin"):
        return {"ok": False, "error": "pedalboard_missing", "params": []}
    if not path or not os.path.exists(path):
        return {"ok": False, "error": "plugin_not_found", "params": []}
    try:
        mt = os.path.getmtime(path)
    except OSError:
        mt = 0.0
    key = (str(path), mt)
    with _PARAM_LOCK:
        cached = None if refresh else _PARAM_CACHE.get(key)
    if cached is None:
        def _read():
            plg = POOL.acquire(pb, path)
            try:
                table = getattr(plg, "parameters", {}) or {}
                return [_describe_param(k, prm) for k, prm in table.items()]
            finally:
                POOL.release(path, plg)
        try:
            cached = vst_run(_read)
        except PluginUnloadable as exc:
            log.info("VST yuklenemiyor (pedalboard): %s — %s", path, exc)
            return {"ok": False, "error": "unloadable", "message": str(exc)[:160], "params": []}
        except Exception as exc:
            log.warning("VST parametreleri okunamadi: %s", path, exc_info=True)
            return {"ok": False, "error": str(exc)[:160], "params": []}
        with _PARAM_LOCK:
            _PARAM_CACHE[key] = cached
    q = str(query or "").strip().lower()
    if q:
        hits = [p for p in cached if q in p["key"].lower() or q in p["label"].lower()]
    else:
        order = sorted(range(len(cached)), key=lambda i: -_param_score(cached[i]["label"] or cached[i]["key"], i))
        hits = [cached[i] for i in order]
    lim = max(1, int(limit or VST_PARAM_TOP))
    return {"ok": True, "params": hits[:lim], "total": len(cached), "more": max(0, len(hits) - lim)}


# ---------------- Eklentinin kendi penceresi (ayri surec) ----------------
def _editor_cmd(path: str, in_file: str, out_file: str) -> list[str]:
    from app import paths
    if paths.FROZEN:
        return [sys.executable, "--vst-editor", path, in_file, out_file]
    return [sys.executable, "-m", "app.core.beat_fx", "--vst-editor", path, in_file, out_file]


def open_editor(path: str, state_b64: str = "", params: dict[str, Any] | None = None,
                timeout: float = 6 * 3600, values: dict[str, Any] | None = None) -> dict[str, Any]:
    """Eklentinin kendi penceresini ayri surecte acar; pencere kapaninca {ok, state_b64, params} doner.
    show_editor() bloklar ve kendi mesaj dongusunu ister -> ana surecin (pywebview) donmasini onlemek icin
    ayri surec. Arka plan isi olarak cagrilir (api.job_start)."""
    av = available()
    if not av["pedalboard"]:
        return {"ok": False, "error": "pedalboard_missing"}
    if not av["editor"]:
        return {"ok": False, "error": "editor_windows_only"}
    if not path or not os.path.exists(path):
        return {"ok": False, "error": "plugin_not_found"}
    tmp = Path(tempfile.mkdtemp(prefix="kami_vst_"))
    in_f, out_f = tmp / "in.json", tmp / "out.json"
    in_f.write_text(json.dumps({"state_b64": state_b64 or "", "params": params or {}, "values": values or {}}),
                    encoding="utf-8")
    try:
        from app import paths
        subprocess.run(_editor_cmd(path, str(in_f), str(out_f)), cwd=str(paths.ROOT), timeout=timeout,
                       creationflags=NO_WINDOW, capture_output=True)
        return read_editor_result(str(out_f))
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "editor_timeout"}
    except Exception as exc:
        log.warning("VST penceresi acilamadi", exc_info=True)
        return {"ok": False, "error": str(exc)[:160]}
    finally:
        for f in (in_f, out_f):
            try:
                f.unlink()
            except OSError:
                pass
        try:
            tmp.rmdir()
        except OSError:
            pass


def read_editor_result(out_file: str) -> dict[str, Any]:
    try:
        d = json.loads(Path(out_file).read_text(encoding="utf-8"))
    except Exception:
        return {"ok": False, "error": "editor_no_result"}
    if not d.get("ok"):
        return {"ok": False, "error": str(d.get("error") or "editor_failed")}
    return {"ok": True, "state_b64": str(d.get("state_b64") or ""), "params": d.get("params") or {}}


def editor_child_main(path: str, in_file: str, out_file: str) -> int:
    """Alt surec: eklentiyi yukle, durumu uygula, show_editor() (pencere kapanana dek bloklar), durumu yaz."""
    res: dict[str, Any] = {"ok": False}
    try:
        pb = pedalboard_module()
        if pb is None:
            raise RuntimeError("pedalboard_missing")
        try:
            inp = json.loads(Path(in_file).read_text(encoding="utf-8"))
        except Exception:
            inp = {}
        plg = pb.load_plugin(path)
        apply_vst_state(plg, {"state_b64": inp.get("state_b64"), "params": inp.get("params"),
                              "values": inp.get("values"), "path": path})
        plg.show_editor()
        raw = b""
        try:
            raw = bytes(plg.raw_state)
        except Exception:
            log.debug("raw_state okunamadi", exc_info=True)
        vals: dict[str, float] = {}
        for k, prm in (getattr(plg, "parameters", {}) or {}).items():
            try:
                vals[k] = float(prm.raw_value)
            except Exception:
                continue
        res = {"ok": True, "state_b64": base64.b64encode(raw).decode("ascii") if raw else "", "params": vals}
    except Exception as exc:
        res = {"ok": False, "error": str(exc)[:200]}
    Path(out_file).write_text(json.dumps(res), encoding="utf-8")
    return 0 if res.get("ok") else 1


if __name__ == "__main__":   # python -m app.core.beat_fx --vst-editor <path> <in.json> <out.json>
    if len(sys.argv) >= 5 and sys.argv[1] == "--vst-editor":
        raise SystemExit(editor_child_main(sys.argv[2], sys.argv[3], sys.argv[4]))
    raise SystemExit(2)
