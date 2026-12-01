"""Kami Beat B2: VST3 parametre sozlugu + saglam parametre atamasi.

Kullanicinin Windows PC'sinde pedalboard 0.9.26 ile 20 VST3'un GERCEK parametre adlari/degerleri/araliklari
cikarildi: app/core/data/vst_params_ref.json (anahtar = eklenti adi; deger = {param: {value (string_value),
range [min, max, adim] (yoksa [null, null, null]), choices}}). 2a'da tarz onayarlari parametre adlarini
tahmin ediyordu; cogu bulunamadigi icin eklenti VARSAYILAN ayarda kaliyordu (Kotelnikov esik 0 dB = hic
sikistirmiyor, OTT depth 100 = asiri). Bu modul:

- PLUGINS: katalog anahtari (beat_style.VST_CATALOG) -> {ref (JSON'daki ad), rol, params {mantiksal: gercek}}.
  Mantiksal adlar her eklentide ayni: threshold_db, ratio, attack_ms, release_ms, makeup_db, mix_pct, drive,
  saturation, width_pct, deess_db, freq_hz, gain_db, q, feedback_pct, decay_ms, delay_ms, ceiling_db, formant,
  correction, scale ... Birim donusumu gereken mantiksal adlar CONVERTERS ile (orn. MDelay geri besleme % -> dB,
  T-De-Esser frekans -> 'High' secenegi, Graillon gam -> allow_* notalari, kazanc-azaltma hedefi -> esik).
- to_values(key, logical, ctx): mantiksal sozluk -> {gercek_ad: fiziksel deger} (+ eksik liste). Degerler JSON'a
  guvenli: -inf yerine "-inf" dizgesi (JSON'da Infinity yok, arayuz JSON.parse'i bozulmasin).
- set_param(plugin, ad, deger): pedalboard eklentisine fiziksel deger atar. Sayi -> araliga kirpilir ve
  setattr (pedalboard fiziksel degeri ham degere cevirir); secenek -> en yakin eslesme; On/Off, yes/no ->
  bool; araligi okunamayan ("4.0:1", "1.80 : 1", "100,00", "-15.9 dB") parametrelerde ham deger (0..1) metin
  geri okumasiyla aranir. Atanamazsa log + rapor, ASLA cokmez. Sonuc geri okunup dogrulanir.
- auto_threshold / measure_level: kazanc-azaltma hedefli otomatik esik (kanalin gercek seviyesine gore).
- scale_notes / parse_key: Graillon/MAutoPitch ton (gam) atamasi.
- note_ms: BPM -> ms (1/4, 1/8, noktali 1/8 ...); pedalboard host tempo vermedigi icin senkron yerine ms.
"""
from __future__ import annotations

import difflib
import json
import logging
import math
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)

REF_PATH = Path(__file__).resolve().parent / "data" / "vst_params_ref.json"
DEFAULT_LEVEL_DB = -14.0     # kanal seviyesi olculemezse: iyi kaydedilmis rap vokalinin yuksek bolumleri (kisa RMS)
NEG_INF = "-inf"             # JSON'a guvenli eksi sonsuz


@lru_cache(maxsize=1)
def reference() -> dict[str, dict[str, Any]]:
    """vst_params_ref.json (onbellekli). Dosya yoksa bos sozluk (uygulama yine calisir)."""
    try:
        return json.loads(REF_PATH.read_text(encoding="utf-8"))
    except Exception:
        log.warning("vst_params_ref.json okunamadi", exc_info=True)
        return {}


# ---------------- deger metni ayristirma ----------------
_NUM_RE = re.compile(r"[-+]?\s*(?:\d+(?:[.,]\d+)?|[.,]\d+)")


def parse_number(text: Any) -> float | None:
    """Eklentinin string_value'sundan sayi: '0.0 dB' -> 0.0, '50.0 %' -> 50.0, '20 kHz' -> 20000,
    '4.0:1' -> 4.0, '1.80 : 1' -> 1.8, '100,00' -> 100.0, '-inf' -> -inf, 'Infinity' -> inf, '+50' -> 50,
    '1 / 8' -> 0.125. Sayi yoksa (Off, Tube, silence) None."""
    if isinstance(text, bool):
        return 1.0 if text else 0.0
    if isinstance(text, (int, float)):
        return float(text)
    s = str(text or "").strip()
    if not s:
        return None
    low = s.lower()
    if re.match(r"^[-]\s*(inf|infinity)\b", low) or low in ("-∞",):
        return -math.inf
    if re.match(r"^[+]?\s*(inf|infinity)\b", low) or low in ("∞",):
        return math.inf
    frac = re.match(r"^\s*(\d+)\s*/\s*(\d+)\s*$", s)
    if frac and float(frac.group(2)) != 0:
        return float(frac.group(1)) / float(frac.group(2))
    m = _NUM_RE.search(s)
    if not m:
        return None
    tok = m.group(0).replace(" ", "")
    if "," in tok and "." not in tok:
        tok = tok.replace(",", ".")
    try:
        v = float(tok)
    except ValueError:
        return None
    rest = s[m.end():].strip().lower()
    if rest.startswith("khz"):
        v *= 1000.0
    elif re.match(r"^(s|sec)\b", rest):
        v *= 1000.0          # '1.2 s' -> ms (zaman parametrelerinde)
    return v


def unit_of(text: Any) -> str:
    """'0.0 dB' -> 'dB', '50.0 %' -> '%', '20 kHz' -> 'Hz' (Hz'e cevrilir), '300.0 ms' -> 'ms', '4.0:1' -> ':1'."""
    s = str(text or "").strip()
    m = _NUM_RE.search(s)
    rest = s[m.end():].strip() if m else ""
    low = rest.lower()
    if low.startswith("khz") or low.startswith("hz"):
        return "Hz"
    if low.startswith("db"):
        return "dB"
    if low.startswith("ms"):
        return "ms"
    if low.startswith("%"):
        return "%"
    if low.startswith("cents"):
        return "cents"
    if re.match(r"^:\s*1", rest):
        return ":1"
    return ""


_BOOL_TRUE = {"1", "true", "on", "yes", "y", "evet", "acik", "açık", "enabled"}
_BOOL_FALSE = {"0", "false", "off", "no", "n", "hayir", "hayır", "kapali", "kapalı", "disabled", "--"}


def to_bool(v: Any) -> bool | None:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return float(v) >= 0.5
    s = str(v or "").strip().lower()
    if s in _BOOL_TRUE:
        return True
    if s in _BOOL_FALSE:
        return False
    return None


def _norm(s: Any) -> str:
    return re.sub(r"[^a-z0-9#+\-.]+", "", str(s or "").lower())


def nearest_choice(value: Any, choices: list[str]) -> str | None:
    """Secenek listesinde en yakin eslesme: birebir (buyuk/kucuk harf, bosluk duyarsiz) -> sayisal en yakin ->
    alt dizge -> difflib benzerligi."""
    ch = [str(c) for c in choices or []]
    if not ch:
        return None
    nv = _norm(value)
    for c in ch:
        if _norm(c) == nv:
            return c
    num = parse_number(value)
    nums = [(c, parse_number(c)) for c in ch]
    if num is not None and all(n is not None for _, n in nums):
        return min(nums, key=lambda cn: abs(cn[1] - num))[0]
    if nv:
        sub = [c for c in ch if nv in _norm(c) or (_norm(c) and _norm(c) in nv)]
        if sub:
            return min(sub, key=lambda c: abs(len(_norm(c)) - len(nv)))
    best = difflib.get_close_matches(str(value), ch, n=1, cutoff=0.0)
    return best[0] if best else None


# ---------------- parametre tanimi (pedalboard nesnesi ve/veya JSON referansi) ----------------
def _g(obj: Any, attr: str, d: Any = None) -> Any:
    try:
        v = getattr(obj, attr)
        return d if v is None else v
    except Exception:
        return d


def _range_of(prm: Any, ref: dict[str, Any] | None) -> tuple[float | None, float | None, float | None]:
    rng = _g(prm, "range") if prm is not None else None
    if not (isinstance(rng, (tuple, list)) and len(rng) >= 2):
        rng = (ref or {}).get("range")
    if not (isinstance(rng, (tuple, list)) and len(rng) >= 2):
        return None, None, None

    def num(x):
        if x is None or isinstance(x, bool):
            return None
        try:
            return float(x)
        except (TypeError, ValueError):
            return None
    lo, hi = num(rng[0]), num(rng[1])
    st = num(rng[2]) if len(rng) > 2 else None
    return lo, hi, st


def param_kind(prm: Any, ref: dict[str, Any] | None = None) -> str:
    """'bool' | 'choice' | 'number' | 'text' (araligi okunamayan; ham deger aranir)."""
    ref = ref or {}
    choices = [str(c) for c in (_g(prm, "valid_values") or ref.get("choices") or [])] if prm is not None or ref else []
    rng = _g(prm, "range") if prm is not None else ref.get("range")
    if _g(prm, "is_boolean", False) or (isinstance(rng, (list, tuple)) and len(rng) >= 2 and rng[0] is False
                                         and rng[1] is True) or sorted(c.lower() for c in choices) == ["false", "true"]:
        return "bool"
    lo, hi, _ = _range_of(prm, ref)
    if lo is not None and hi is not None:
        return "number"
    if choices:
        return "choice"
    return "text"


def ref_param(plugin_ref: str, name: str) -> dict[str, Any] | None:
    return (reference().get(plugin_ref) or {}).get(name)


# ---------------- saglam atama ----------------
def _text_for_raw(prm: Any, raw: float) -> str:
    f = _g(prm, "get_text_for_raw_value")
    if callable(f):
        try:
            return str(f(float(raw)))
        except Exception:
            pass
    prm.raw_value = float(raw)
    return str(_g(prm, "string_value", ""))


def _close(a: float | None, b: float, lo: float | None = None, hi: float | None = None,
           step: float | None = None) -> bool:
    if a is None:
        return False
    if math.isinf(b) or math.isinf(a):
        return a == b or (math.isinf(b) and b < 0 and a <= -90.0)
    span = (hi - lo) if (lo is not None and hi is not None and math.isfinite(lo) and math.isfinite(hi)) else 0.0
    tol = max(abs(b) * 0.03, span * 0.01, (step or 0.0) * 0.6, 0.05)
    return abs(a - b) <= tol


def raw_search(prm: Any, target: Any, steps: int = 200) -> float | None:
    """Ham degeri (0..1) metin geri okumasiyla bul. Sayi hedefinde kaba tarama + daraltma (monoton varsayimi
    yok: en yakin komsuluk icinde ikiye bolme); metin hedefinde birebir eslesme. Bulunamazsa None."""
    tnum = parse_number(target) if not isinstance(target, bool) else None
    if isinstance(target, str) and tnum is None:
        want = _norm(target)
        for i in range(steps + 1):
            r = i / steps
            if _norm(_text_for_raw(prm, r)) == want:
                return r
        return None
    if tnum is None:
        return None
    grid = []
    for i in range(steps + 1):
        r = i / steps
        grid.append((r, parse_number(_text_for_raw(prm, r))))
    vals = [(r, v) for r, v in grid if v is not None]
    if not vals:
        return None

    def dist(v):
        if math.isinf(tnum) or math.isinf(v):
            return 0.0 if v == tnum else (1e9 if not (math.isinf(tnum) and tnum < 0 and v <= -90) else 1.0)
        return abs(v - tnum)
    best_r, best_v = min(vals, key=lambda rv: dist(rv[1]))
    if math.isinf(tnum):
        return best_r
    lo_r, hi_r = max(0.0, best_r - 1.0 / steps), min(1.0, best_r + 1.0 / steps)
    v_lo, v_hi = parse_number(_text_for_raw(prm, lo_r)), parse_number(_text_for_raw(prm, hi_r))
    if v_lo is not None and v_hi is not None and min(v_lo, v_hi) <= tnum <= max(v_lo, v_hi):
        inc = v_hi >= v_lo
        a, b = lo_r, hi_r
        for _ in range(30):
            m = (a + b) / 2
            vm = parse_number(_text_for_raw(prm, m))
            if vm is None:
                break
            if (vm < tnum) == inc:
                a = m
            else:
                b = m
            if abs(b - a) < 1e-6:
                break
        r = (a + b) / 2
        vr = parse_number(_text_for_raw(prm, r))
        if vr is not None and dist(vr) <= dist(best_v):
            return r
    return best_r


_RAW_MEMO: dict[tuple, float] = {}       # (eklenti, ad, deger) -> dogrulanmis ham deger (onizlemede her islemede arama yok)


def _memo_raw(prm: Any, mk: tuple | None, target: Any) -> float | None:
    """Onceden dogrulanmis ham degeri dene; metin hala tutuyorsa onu dondur, yoksa ara ve (dogrulanirsa) sakla."""
    if mk is not None and mk in _RAW_MEMO:
        r = _RAW_MEMO[mk]
        txt = _text_for_raw(prm, r)
        tv = parse_number(target) if not isinstance(target, bool) else None
        if (tv is not None and _close(parse_number(txt), tv)) or (tv is None and _norm(txt) == _norm(target)):
            return r
    r = raw_search(prm, target)
    if r is not None and mk is not None:
        if len(_RAW_MEMO) > 4096:
            _RAW_MEMO.clear()
        _RAW_MEMO[mk] = r
    return r


def set_param(plugin: Any, name: str, value: Any, ref: dict[str, Any] | None = None,
              table: dict[str, Any] | None = None, memo: str = "") -> dict[str, Any]:
    """pedalboard eklentisine FIZIKSEL deger atar ve geri okur. Dondurur:
    {ok, name, want, set (atanan), text (geri okunan string_value), kind, how, error?}. Hicbir durumda
    istisna firlatmaz (atanamazsa ok=False + log). table: plugin.parameters onceden alinmissa (pedalboard her
    erisimde sozluk kurar); memo: eklenti adi verilirse ham deger aramasi sonucu saklanir."""
    res: dict[str, Any] = {"ok": False, "name": name, "want": value, "set": None, "text": "", "kind": "?", "how": ""}
    try:
        if table is None:
            table = getattr(plugin, "parameters", None) or {}
        prm = table.get(name) if hasattr(table, "get") else None
    except Exception:
        prm = None
    mk = (memo, name, repr(value)) if memo else None
    if prm is None:
        res["error"] = "param_missing"
        log.info("VST parametresi yok: %s", name)
        return res
    kind = param_kind(prm, ref)
    res["kind"] = kind
    try:
        if kind == "bool":
            b = to_bool(value)
            if b is None:
                raise ValueError(f"bool degil: {value!r}")
            res["set"] = b
            try:
                setattr(plugin, name, b)
                res["how"] = "setattr"
            except Exception:
                prm.raw_value = 1.0 if b else 0.0
                res["how"] = "raw"
            rb = to_bool(_g(prm, "string_value", ""))
            if rb is None:
                rb = float(_g(prm, "raw_value", 0.0)) >= 0.5
            res["ok"] = rb == b
        elif kind == "choice":
            choices = [str(c) for c in (_g(prm, "valid_values") or (ref or {}).get("choices") or [])]
            c = nearest_choice(value, choices)
            if c is None:
                raise ValueError(f"secenek yok: {value!r}")
            res["set"] = c
            try:
                setattr(plugin, name, c)
                res["how"] = "setattr"
            except Exception:
                r = raw_search(prm, c)
                if r is None and len(choices) > 1:
                    r = choices.index(c) / (len(choices) - 1)
                prm.raw_value = float(r or 0.0)
                res["how"] = "raw"
            res["ok"] = _norm(_g(prm, "string_value", "")) == _norm(c) or nearest_choice(
                _g(prm, "string_value", ""), choices) == c
        elif kind == "number":
            lo, hi, step = _range_of(prm, ref)
            v = parse_number(value)
            if v is None:
                raise ValueError(f"sayi degil: {value!r}")
            v = max(lo, min(hi, v))
            res["set"] = v
            done = False
            if math.isfinite(v):
                try:
                    setattr(plugin, name, v)
                    done = True
                    res["how"] = "setattr"
                except Exception:
                    log.debug("setattr basarisiz, ham arama: %s=%s", name, v, exc_info=True)
            if not done:
                r = _memo_raw(prm, mk, v)
                if r is None:
                    if math.isfinite(lo) and math.isfinite(hi) and hi > lo:
                        r = (v - lo) / (hi - lo)
                    else:
                        r = 0.0 if v <= lo else 1.0
                prm.raw_value = max(0.0, min(1.0, float(r)))
                res["how"] = "raw"
            rb = parse_number(_g(prm, "string_value", ""))
            res["ok"] = _close(rb, v, lo, hi, step)
        else:   # text: araligi okunamayan (orn. '4.0:1', '-15.9 dB', '100,00') -> ham deger aranir
            r = _memo_raw(prm, mk, value)
            if r is None:
                raise ValueError(f"metinle eslesmedi: {value!r}")
            prm.raw_value = max(0.0, min(1.0, float(r)))
            res["set"] = value
            res["how"] = "raw-search"
            txt = _g(prm, "string_value", "")
            tv = parse_number(value) if not isinstance(value, bool) else None
            res["ok"] = _close(parse_number(txt), tv) if tv is not None else _norm(txt) == _norm(value)
    except Exception as exc:
        res["error"] = str(exc)[:160]
        log.warning("VST parametresi atanamadi: %s=%r (%s)", name, value, exc)
    res["text"] = str(_g(prm, "string_value", "") or "")
    if not res["ok"] and "error" not in res:
        res["error"] = "readback_mismatch"
        log.info("VST parametresi geri okuma farkli: %s istenen=%r okunan=%r", name, value, res["text"])
    return res


def apply_values(plugin: Any, values: dict[str, Any] | None, plugin_ref: str = "") -> list[dict[str, Any]]:
    """{gercek_ad: fiziksel} sirayla atanir (sira onemli: orn. 'correction' acilip sonra 'corr_amount')."""
    out = []
    try:
        table = getattr(plugin, "parameters", None) or {}
    except Exception:
        table = {}
    for k, v in (values or {}).items():
        out.append(set_param(plugin, str(k), v, ref_param(plugin_ref, str(k)) if plugin_ref else None, table,
                             plugin_ref or ""))
    return out


# ---------------- ton (gam) ----------------
NOTE_KEYS = ("c", "c_sharp", "d", "d_sharp", "e", "f", "f_sharp", "g", "g_sharp", "a", "a_sharp", "b")
_PC = {"c": 0, "d": 2, "e": 4, "f": 5, "g": 7, "a": 9, "b": 11}
_TR_NOTES = {"do": "c", "re": "d", "mi": "e", "fa": "f", "sol": "g", "la": "a", "si": "b"}
MAJOR = (0, 2, 4, 5, 7, 9, 11)
MINOR = (0, 2, 3, 5, 7, 8, 10)     # dogal minor (Am -> A B C D E F G)


def parse_key(key: Any) -> tuple[int, str] | None:
    """'Am', 'A minor', 'F#m', 'C', 'Eb', 'Ebm', 'C major', 'La minör', 'Bbmin' -> (perde sinifi, 'major'|'minor')."""
    s = str(key or "").strip()
    if not s:
        return None
    low = s.lower().replace("♯", "#").replace("♭", "b")
    m = re.match(r"^(do|re|mi|fa|sol|la|si)\b\s*([#b]|diyez|bemol)?\s*(.*)$", low)
    if m:
        root, acc, rest = _TR_NOTES[m.group(1)], m.group(2) or "", m.group(3)
        acc = "#" if acc in ("#", "diyez") else ("b" if acc in ("b", "bemol") else "")
    else:
        m = re.match(r"^([a-g])\s*(#|b(?=$|\s|m|-|maj|min))?\s*(.*)$", low)
        if not m:
            return None
        root, acc, rest = m.group(1), m.group(2) or "", m.group(3)
    pc = (_PC[root] + (1 if acc == "#" else -1 if acc == "b" else 0)) % 12
    rest = rest.strip()
    minor = bool(re.match(r"^(m(?!aj)|min|minor|minör|moll|-)", rest))
    return pc, "minor" if minor else "major"


def scale_notes(key: Any) -> list[str] | None:
    """Gamin notalari NOTE_KEYS adlariyla (Am -> a, b, c, d, e, f, g). Ton bilinmiyorsa None (kromatik)."""
    k = parse_key(key)
    if k is None:
        return None
    pc, mode = k
    iv = MINOR if mode == "minor" else MAJOR
    want = {(pc + i) % 12 for i in iv}
    return [NOTE_KEYS[i] for i in range(12) if i in want]


def project_key(proj: dict[str, Any] | None) -> str:
    """Projenin tonu BILINIYORSA (analiz/raf/kullanici) o, yoksa '' (kromatik). Yeni projede varsayilan 'Am'
    yazilidir; bu, key_known yoksa ve beat kanalinda ses yoksa bilinmiyor sayilir."""
    p = proj or {}
    k = str(p.get("key") or "").strip()
    if not k or parse_key(k) is None:
        return ""
    if p.get("key_known") or k != "Am":
        return k
    for t in p.get("tracks") or []:
        if isinstance(t, dict) and t.get("role") == "beat" and (t.get("clips") or t.get("path")):
            return k
    return ""


# ---------------- BPM -> ms ----------------
NOTE_BEATS = {"1/2": 2.0, "1/4": 1.0, "1/4d": 1.5, "1/8": 0.5, "1/8d": 0.75, "1/8t": 1.0 / 3.0, "1/16": 0.25,
              "1/16d": 0.375}


def note_ms(bpm: Any, note: str = "1/8") -> float:
    """BPM'e kilitli sure (ms). BPM yoksa/gecersizse 120. 1/4 = bir vurus, nokta 1/8 = 0.75 vurus."""
    try:
        b = float(bpm)
    except (TypeError, ValueError):
        b = 0.0
    if not math.isfinite(b) or b <= 0:
        b = 120.0
    return round(60000.0 / b * NOTE_BEATS.get(str(note or "1/8"), 0.5), 3)


# ---------------- seviye olcumu + otomatik esik ----------------
def measure_level(data: Any, sr: int = 48000, win: float = 0.05) -> dict[str, Any]:
    """Kanal seviyesi (saf numpy): kisa pencereli (50 ms) RMS, sessizlik kapili.
    loud_db = aktif pencerelerin 90. yuzdeligi (kompresorun asil calistigi yuksek heceler), rms_db = aktif
    pencerelerin enerji ortalamasi, peak_db = ornek tepesi. Ses yoksa None degerler."""
    import numpy as np
    x = np.asarray(data, dtype="float64")
    if x.ndim == 2:
        x = x.mean(axis=1)
    n = int(max(1, round(win * sr)))
    out: dict[str, Any] = {"loud_db": None, "rms_db": None, "peak_db": None, "active": 0.0}
    if x.size < n:
        return out
    peak = float(np.max(np.abs(x)))
    if peak <= 1e-7:
        return out
    m = x.size // n
    fr = x[:m * n].reshape(m, n)
    p = np.mean(fr * fr, axis=1)
    db = 10.0 * np.log10(np.maximum(p, 1e-14))
    gate = max(-60.0, float(np.max(db)) - 40.0)
    act = db > gate
    if not np.any(act):
        return out
    out["loud_db"] = round(float(np.percentile(db[act], 90)), 2)
    out["rms_db"] = round(float(10.0 * np.log10(max(float(np.mean(p[act])), 1e-14))), 2)
    out["peak_db"] = round(20.0 * math.log10(peak), 2)
    out["active"] = round(float(np.mean(act)), 3)
    return out


# ---------------- yerlesik kompresor esigi (01.12, Windows'ta olculdu) ----------------
# pedalboard Compressor (JUCE) dedektoru tam ornek hizinda PEAK izleyici, zaman sabiti t/(2*pi): sesi loud_db'den
# D dB yuksek gorur. D ataga, release'e ve kaydin tepe/ortalama farkina bagli (sentetik vokal 3 ms'de 6.6, gercek
# mikrofon kayitlarinda 4.1-5.3 dB): sabit bir duzeltme yanlis olur. Bu yuzden esik, kanalin kendi kesitinde
# gercek pb.Compressor + ayni GR olcusuyle ikili aramayla bulunur (GR esige gore monoton). Kesit yoksa ya da
# pedalboard yoksa gercek kayit ortalamasindan bir model (D_model) kullanilir.
DET_CACHE: dict[str, tuple[Any, int]] = {}
_THR_CACHE: dict[tuple, float] = {}
DET_MAX_S = 30.0


def det_excerpt(data: Any, sr: int, max_s: float = DET_MAX_S) -> Any:
    """Mono float32 kesit: max_s'den uzunsa enerjisi en yuksek pencere (kompresorun asil calistigi bolum)."""
    import numpy as np
    x = np.asarray(data, dtype="float32")
    if x.ndim == 2:
        x = x.mean(axis=1)
    w = int(max_s * sr)
    if x.size <= w:
        return np.ascontiguousarray(x)
    hop = max(1, sr // 10)
    e = np.cumsum(np.concatenate([[0.0], (x.astype("float64") ** 2)]))
    starts = np.arange(0, x.size - w + 1, hop)
    best = int(starts[int(np.argmax(e[starts + w] - e[starts]))])
    return np.ascontiguousarray(x[best:best + w])


def register_det(data: Any, sr: int, key: str | None = None) -> str:
    import hashlib
    ex = det_excerpt(data, sr)
    k = key or hashlib.sha1(ex.tobytes()[:400000] + str((ex.size, sr)).encode()).hexdigest()[:20]
    if len(DET_CACHE) > 64:
        DET_CACHE.clear()
        _THR_CACHE.clear()
    DET_CACHE[k] = (ex, int(sr))
    return k


def level_info(data: Any, sr: int, key: str | None = None) -> dict[str, Any]:
    """measure_level + det_key (yerlesik kompresor esigi icin kesit DET_CACHE'te)."""
    m = measure_level(data, sr)
    if m.get("loud_db") is not None:
        m["det_key"] = register_det(data, sr, key)
    return m


def comp_gr_db(inp: Any, out: Any, sr: int, win: float = 0.05) -> float | None:
    """Kompresor GR olcusu: girdinin aktif pencerelerinin en yuksek %30'unda (giris dB - cikis dB) medyani.
    (tools/beat_verify_windows.gain_reduction_db ile ayni tanim; gecikmesiz zincir icin hizalama yok.)"""
    import numpy as np

    def fdb(v):
        v = np.asarray(v, dtype="float64")
        if v.ndim == 2:
            v = v.mean(axis=1)
        n = int(round(win * sr))
        k = len(v) // n
        fr = v[:k * n].reshape(k, n)
        return 10.0 * np.log10(np.maximum(np.mean(fr * fr, axis=1), 1e-14))
    a, b = fdb(inp), fdb(out)
    k = min(len(a), len(b))
    if k == 0:
        return None
    a, b = a[:k], b[:k]
    act = a > max(-60.0, float(np.max(a)) - 40.0)
    if not np.any(act):
        return None
    sel = act & (a >= float(np.percentile(a[act], 70)))
    return float(np.median(a[sel] - b[sel]))


def d_model(attack_ms: float) -> float:
    """Kesit yokken dedektor kaymasi tahmini (gercek mikrofon kayitlari: 3 ms ~4.6, 8 ms ~3.3, 20 ms ~2 dB)."""
    a = max(0.1, float(attack_ms))
    return max(1.0, min(7.0, 4.6 - 1.25 * math.log(a / 3.0)))


def builtin_comp_threshold(ctx: dict[str, Any] | None, target_gr_db: float, ratio: float, attack_ms: float,
                           release_ms: float, pb: Any = None) -> float:
    """Yerlesik (pedalboard) kompresorun hedef GR'yi verecegi esik (dBFS, -60..0)."""
    g = max(0.0, float(target_gr_db))
    r = max(1.01, float(ratio))
    if g <= 0.05:
        return 0.0
    ctx = ctx or {}
    det = DET_CACHE.get(str(ctx.get("det_key") or ""))
    if det is not None:
        if pb is None:
            try:
                from app.core import beat_fx
                pb = beat_fx.pedalboard_module()
            except Exception:
                pb = None
        if pb is not None and hasattr(pb, "Compressor"):
            ck = (ctx.get("det_key"), round(g, 2), round(r, 3), round(float(attack_ms), 2), round(float(release_ms), 1))
            if ck in _THR_CACHE:
                return _THR_CACHE[ck]
            try:
                thr = _solve_thr(pb, det[0], det[1], g, r, float(attack_ms), float(release_ms))
                _THR_CACHE[ck] = thr
                return thr
            except Exception:
                pass
    return auto_threshold(_level(ctx) + d_model(attack_ms), g, r, -60.0, 0.0)


def _solve_thr(pb, x, sr: int, g: float, r: float, att: float, rel: float) -> float:
    import numpy as np
    x2 = np.ascontiguousarray(x[None, :], dtype="float32")

    def gr(t):
        y = pb.Pedalboard([pb.Compressor(threshold_db=float(t), ratio=r, attack_ms=att, release_ms=rel)])(x2, sr)
        v = comp_gr_db(x, np.asarray(y)[0], sr)
        return 0.0 if v is None else v
    lo, hi = -60.0, 0.0
    if gr(hi) >= g:
        return hi
    if gr(lo) <= g:
        return lo
    for _ in range(16):
        mid = 0.5 * (lo + hi)
        if gr(mid) > g:
            lo = mid
        else:
            hi = mid
    return round(0.5 * (lo + hi), 2)


def auto_threshold(level_db: float | None, target_gr_db: float, ratio: float, lo: float = -60.0,
                   hi: float = 0.0) -> float:
    """Kazanc-azaltma hedefli esik: esigin L kadar ustundeki sinyalde GR = (L - T)(1 - 1/R).
    Yuksek bolum seviyesi (loud_db) hedef GR'yi alsin diye T = L - GR / (1 - 1/R). Boylece sessiz ya da
    gurultulu kayitta ayni onayar ayni karakteri verir. Seviye yoksa DEFAULT_LEVEL_DB. Araliga kirpilir."""
    lv = DEFAULT_LEVEL_DB if level_db is None or not math.isfinite(float(level_db)) else float(level_db)
    g = max(0.0, float(target_gr_db))
    r = max(1.01, float(ratio))
    thr = lv - g / (1.0 - 1.0 / r)
    return round(max(lo, min(hi, thr)), 2)


def expected_gr(level_db: float, threshold_db: float, ratio: float) -> float:
    """auto_threshold'un tersi (test ve dogrulama araci icin)."""
    over = max(0.0, float(level_db) - float(threshold_db))
    return over * (1.0 - 1.0 / max(1.0, float(ratio)))


# ---------------- donusturuculer ----------------
def _clampf(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(v)))


def _db(lin: float, floor: float = -60.0) -> float:
    return max(floor, 20.0 * math.log10(max(float(lin), 1e-6)))


def _level(ctx: dict[str, Any] | None) -> float:
    lv = (ctx or {}).get("level_db")
    try:
        lv = float(lv)
    except (TypeError, ValueError):
        return DEFAULT_LEVEL_DB
    return lv if math.isfinite(lv) else DEFAULT_LEVEL_DB


def _ref_lo_hi(plugin_ref: str, name: str, d_lo: float, d_hi: float) -> tuple[float, float]:
    lo, hi, _ = _range_of(None, ref_param(plugin_ref, name))
    lo = d_lo if lo is None or not math.isfinite(lo) else lo
    hi = d_hi if hi is None or not math.isfinite(hi) else hi
    return lo, hi


def _gr_threshold(real: str, lo_d: float, ratio_real: str, r_lo: float, r_hi: float):
    """gr_db (+ ratio) -> esik. Oran eklentinin araligina kirpilip esik O ORANLA hesaplanir (Kotelnikov en fazla 7:1)."""
    def conv(lg: dict[str, Any], ctx: dict[str, Any], ref: str) -> dict[str, Any]:
        lo, hi = _ref_lo_hi(ref, real, lo_d, 0.0)
        r = _clampf(lg.get("ratio", 4.0), r_lo, r_hi)
        out = {real: auto_threshold(_level(ctx), lg["gr_db"], r, lo, hi)}
        if "ratio" in lg and ratio_real:
            out[ratio_real] = round(r, 2)
        return out
    return conv


def _mjuc_compress(lg: dict[str, Any], ctx: dict[str, Any], ref: str) -> dict[str, Any]:
    """MJUCjr vari-mu: esik/oran yok; 'compress' sabit ic esige giden giris surusu. Yaklasim (Windows dogrulama
    araci GR'yi olcer): -14 dBFS yuksek bolumde 12 dB surus ~ 6 dB GR; hedef GR basina 1.5 dB, sessiz kayitta
    eksik seviye kadar fazla surus. makeup = surusun bir kismi (cikis seviyesi kabaca sabit)."""
    g = float(lg["gr_db"])
    drive = 12.0 + (g - 6.0) * 1.5 + (DEFAULT_LEVEL_DB - _level(ctx))
    drive = round(_clampf(drive if g > 0 else 0.0, 0.0, 48.0), 1)
    out = {"compress": drive}
    if "makeup_db" not in lg:
        out["makeup"] = round(_clampf(g * 0.5, -12.0, 36.0), 1)
    return out


def _deess_threshold(real: str):
    """deess_db (istenen azaltma, negatif dB) -> esik. Sibilan bant yuksek bolumlerde kanal seviyesinin ~12 dB
    altinda; daha fazla azaltma = daha dusuk esik. Seviye goreli (sessiz kayitta da ayni etki)."""
    def conv(lg: dict[str, Any], ctx: dict[str, Any], ref: str) -> dict[str, Any]:
        lo, hi = _ref_lo_hi(ref, real, -60.0, 0.0)
        thr = _level(ctx) - 12.0 + 1.5 * float(lg["deess_db"])
        return {real: round(_clampf(thr, lo, hi), 1)}
    return conv


def _tdeess_range(lg: dict[str, Any], ctx: dict[str, Any], ref: str) -> dict[str, Any]:
    """T-De-Esser 2 frekans bolgesi secenekleri: Low-Hi / Mid-Hi / High / Hi-End (yaklasik 3/4.5/6.5/9 kHz)."""
    f = float(lg["freq_hz"])
    c = "Low-Hi" if f < 4000 else "Mid-Hi" if f < 5800 else "High" if f < 8000 else "Hi-End"
    return {"frequency_range": c}


def _ratio_text(real: str, fmt: str, lo: float = 1.0, hi: float = 20.0):
    def conv(lg, ctx, ref):
        return {real: fmt.format(_clampf(lg["ratio"], lo, hi))}
    return conv


def _graillon_scale(lg: dict[str, Any], ctx: dict[str, Any], ref: str) -> dict[str, Any]:
    notes = scale_notes(lg.get("scale"))
    allow = set(notes) if notes else set(NOTE_KEYS)
    return {f"allow_{n}": n in allow for n in NOTE_KEYS}


def _mautopitch_scale(lg: dict[str, Any], ctx: dict[str, Any], ref: str) -> dict[str, Any]:
    notes = scale_notes(lg.get("scale"))
    allow = set(notes) if notes else set(NOTE_KEYS)
    return {n: n in allow for n in NOTE_KEYS}


MDELAY_SUM_DB = -6.02


def _mdelay_fb(lg, ctx, ref):
    return {"feedback_tap_1": round(_db(_clampf(lg["feedback_pct"], 0, 99) / 100.0), 2)}


def _mdelay_mix(lg, ctx, ref):
    """Yerlesik delay modeli (1-mix)*kuru + mix*islak -> MDelay: dry = 20log(1-mix), tap kazanci = 20log(mix)."""
    m = _clampf(lg["mix_pct"], 0.0, 100.0) / 100.0
    # 01.12 (Windows'ta olculdu): MDelay tap'i stereo girisi mono'ya TOPLAYIP ortaya koyar -> iliskili stereo sinyalde
    # 0 dB tap = +6 dB yanki (darbe 0.9 -> yanki 1.8). Toplamayi telafi: -6.02 dB.
    out = {"gain_tap_1": round(_db(m) + MDELAY_SUM_DB, 2)}
    if "dry_db" not in lg:
        out["dry"] = NEG_INF if m >= 0.999 else round(_db(1.0 - m), 2)
    return out


def _wider_amount(lg, ctx, ref):
    return {"amount_wider": round(_clampf(lg["width_pct"] * 1.5, 0.0, 200.0), 1)}


# katalog anahtari -> sozluk
PLUGINS: dict[str, dict[str, Any]] = {
    "kotelnikov": {"ref": "TDR Kotelnikov", "role": "kompresör", "params": {
        "threshold_db": "threshold_db", "ratio": "ratio", "attack_ms": "attack_ms", "release_ms": "release_peak_ms",
        "release_rms_ms": "release_rms_ms", "knee_db": "soft_knee_db", "makeup_db": "makeup_db",
        "output_db": "out_gain_db", "sc_hpf_hz": "sc_hp_freq_hz", "quality": "quality"},
        "convert": {"gr_db": _gr_threshold("threshold_db", -50.0, "ratio", 1.1, 7.0)}},
    "mjuc": {"ref": "MJUCjr", "role": "kompresör (vari-mu)", "params": {
        "compress_db": "compress", "makeup_db": "makeup", "timing": "timing"},
        "convert": {"gr_db": _mjuc_compress}},
    "mcompressor": {"ref": "MCompressor", "role": "kompresör", "params": {
        "threshold_db": "threshold", "attack_ms": "attack", "release_ms": "release", "makeup_db": "output_gain",
        "knee": "knee_mode", "knee_pct": "knee_size", "input_db": "gain"},
        "convert": {"gr_db": _gr_threshold("threshold", -80.0, "", 1.0, 20.0),
                    "ratio": _ratio_text("ratio", "{:.2f} : 1", 1.0, 20.0)}},
    "tdeess": {"ref": "T-De-Esser 2", "role": "de-esser", "params": {
        "threshold_db": "processing_db", "sharpness_db": "sharpness_db", "mix_pct": "mix", "makeup_db": "make_up_db",
        "freq_range": "frequency_range", "quality": "quality"},
        "convert": {"deess_db": _deess_threshold("processing_db"), "freq_hz": _tdeess_range,
                    "ratio": _ratio_text("intensity", "{:.1f}:1", 1.0, 20.0)}},
    "nova": {"ref": "TDR Nova", "role": "dinamik EQ", "params": {
        "hp_on": "hp_active", "hp_hz": "hp_frequency_hz", "hp_slope": "hp_type",
        "lp_on": "lp_active", "lp_hz": "lp_frequency_hz", "lp_slope": "lp_type",
        "low_on": "band_1_active", "low_type": "band_1_type", "low_hz": "band_1_frequency_hz", "low_db": "band_1_gain_db", "low_q": "band_1_q",
        "mud_on": "band_2_active", "mud_type": "band_2_type", "mud_hz": "band_2_frequency_hz", "mud_db": "band_2_gain_db", "mud_q": "band_2_q",
        "freq_hz": "band_3_frequency_hz", "gain_db": "band_3_gain_db", "q": "band_3_q", "pres_type": "band_3_type", "pres_on": "band_3_active",
        "air_on": "band_4_active", "air_type": "band_4_type", "air_hz": "band_4_frequency_hz", "air_db": "band_4_gain_db", "air_q": "band_4_q",
        "auto_gain": "eq_auto_gain", "output_db": "output_gain_db"}},
    "mequalizer": {"ref": "MEqualizer", "role": "EQ", "params": {
        "hp_on": "enable_1_eq_1", "hp_type": "type_1_eq_1", "hp_hz": "frequency_1_eq_1",
        "mud_on": "enable_2_eq_2", "mud_type": "type_2_eq_2", "mud_hz": "frequency_2_eq_2", "mud_db": "gain_2_eq_2", "mud_q": "q_2_eq_2",
        "pres_on": "enable_3_eq_3", "pres_type": "type_3_eq_3", "freq_hz": "frequency_3_eq_3", "gain_db": "gain_3_eq_3", "q": "q_3_eq_3",
        "mid_on": "enable_4_eq_4",
        "lp_on": "enable_5_eq_5", "lp_type": "type_5_eq_5", "lp_hz": "frequency_5_eq_5",
        "air_on": "enable_6_eq_6", "air_type": "type_6_eq_6", "air_hz": "frequency_6_eq_6", "air_db": "gain_6_eq_6",
        "mix_pct": "dry_wet", "output_db": "gain"}},
    "tilt": {"ref": "Techivation Tilt EQ", "role": "tilt EQ + bant sınırı", "params": {
        "gain_db": "gain_db", "tilt_db": "gain_db", "drive": "drive", "hp_on": "enable_low_cut", "hp_hz": "low_cut_cutoff",
        "lp_on": "enable_high_cut", "lp_hz": "high_cut_cutoff", "output_db": "output_db", "auto_gain": "gain_compensation"}},
    "ivgi": {"ref": "IVGI2", "role": "saturasyon", "params": {
        "drive": "drive", "trim_db": "trim", "output_db": "output", "asymmetry": "asymmetry", "tone": "freqresponse"}},
    "tsat": {"ref": "T-Saturator", "role": "saturasyon", "params": {
        "saturation": "saturation", "drive": "saturation", "smash": "smash", "crunch": "crunch", "sat_type": "type",
        "mix_pct": "mix", "makeup_db": "make_up_db", "quality": "quality"}},
    "msaturator": {"ref": "MSaturator", "role": "saturasyon", "params": {
        "drive_db": "gain", "drive": "gain", "output_db": "output_gain", "mix_pct": "dry_wet", "sat_mode": "mode"}},
    "ott": {"ref": "OTT", "role": "çok bantlı üst/alt kompresör", "params": {
        "depth_pct": "depth", "mix_pct": "depth", "time_pct": "time", "input_db": "in_gain_db", "output_db": "out_gain_db",
        "upward_pct": "upwd_strgth", "downward_pct": "dnwd_strgth"}},
    "supermassive": {"ref": "ValhallaSupermassive", "role": "reverb/delay", "params": {
        "mix_pct": "mix", "delay_ms": "delay_ms", "delay_sync": "delaysync", "feedback_pct": "feedback", "decay_pct": "feedback",
        "density_pct": "density", "width_pct": "width", "lowcut_hz": "lowcut", "highcut_hz": "highcut",
        "modrate_hz": "modrate", "moddepth_pct": "moddepth"}},
    "mcharmverb": {"ref": "MCharmVerb", "role": "reverb", "params": {
        "mix_pct": "dry_wet_globals", "decay_ms": "length_globals", "size_pct": "size_globals",
        "predelay_ms": "predelay_globals", "output_db": "gain_globals"}},
    "mdelay": {"ref": "MDelay", "role": "delay", "params": {
        "delay_ms": "delay_tap_1", "tap_on": "tap_1_tap_1", "sync_on": "synchronization_1_synchronization_1",
        "sync_by_tap": "set_delay_by_sync_tap_1", "mode": "mode_tap_1", "dry_db": "dry", "wet_db": "gain_tap_1"},
        "convert": {"feedback_pct": _mdelay_fb, "mix_pct": _mdelay_mix}},
    "wider": {"ref": "Wider", "role": "stereo genişlik", "params": {"amount_pct": "amount_wider", "mono": "mono_mono"},
              "convert": {"width_pct": _wider_amount}},
    "doubler": {"ref": "Vocal Doubler", "role": "double / genişlik", "params": {
        "width_pct": "amount", "amount_pct": "amount", "separation_pct": "separation", "variation_pct": "variation",
        "effect_only": "effect_only"}},
    "mstereoexpander": {"ref": "MStereoExpander", "role": "stereo genişlik", "params": {
        "width_pct": "depth", "hp_hz": "high_pass_frequency"}},
    "loudmax": {"ref": "LoudMax", "role": "son güvenlik limiter", "params": {
        "threshold_db": "thresh_db", "ceiling_db": "output_db", "isp": "isp_detection"}},
    "graillon": {"ref": "Auburn Sounds Graillon 3", "role": "ton düzeltme", "params": {
        "correction_on": "correction", "correction": "corr_amount", "smooth": "smooth", "snap_st": "snap_max_st",
        "inertia": "inertia", "formant_on": "formant", "formant": "formant_amount", "pitch_st": "pitch_shift_st",
        "wet_db": "wet_mix_db", "dry_db": "dry_mix_db", "low_cut_hz": "low_cut", "output_db": "output_gain_db"},
        "convert": {"scale": _graillon_scale}},
    "mautopitch": {"ref": "MAutoPitch", "role": "ton düzeltme", "params": {
        "correction": "depth_automatic_tuning", "speed": "speed_automatic_tuning", "formant": "keep_formants_effects"},
        "convert": {"scale": _mautopitch_scale}},
}

# eklenti adi (dosya adi / JSON anahtari) -> katalog anahtari
REF_TO_KEY = {v["ref"]: k for k, v in PLUGINS.items()}

# arayuz / MCP: Turkce ve ingilizce takma adlar -> mantiksal ad
ALIASES: dict[str, tuple[str, ...]] = {
    "threshold_db": ("esik", "eşik", "threshold", "thr", "thresh"),
    "gr_db": ("kazanc azaltma", "kazanç azaltma", "gr", "gain reduction", "hedef gr"),
    "ratio": ("oran", "ratio"),
    "attack_ms": ("atak", "attack"),
    "release_ms": ("birakma", "bırakma", "release", "salinim", "salınım"),
    "makeup_db": ("makeup", "telafi", "kazanc", "kazanç", "make up", "make_up"),
    "mix_pct": ("karisim", "karışım", "mix", "islak", "ıslak", "wet", "dry/wet", "dry_wet"),
    "drive": ("surus", "sürüş", "drive"),
    "saturation": ("saturasyon", "satürasyon", "saturation", "doygunluk"),
    "width_pct": ("genislik", "genişlik", "width", "stereo"),
    "deess_db": ("de-ess", "deess", "azaltma", "sibilan"),
    "freq_hz": ("frekans", "frequency", "freq"),
    "gain_db": ("gain", "eq kazanc", "eq kazanç"),
    "q": ("q", "bant genisligi", "bant genişliği"),
    "feedback_pct": ("geri besleme", "feedback", "fb"),
    "decay_ms": ("decay", "uzunluk", "kuyruk", "sonum", "sönüm"),
    "delay_ms": ("sure", "süre", "gecikme", "delay", "time"),
    "ceiling_db": ("tavan", "ceiling", "cikis tavani", "çıkış tavanı"),
    "formant": ("formant",),
    "correction": ("duzeltme", "düzeltme", "correction", "ton duzeltme", "ton düzeltme"),
    "scale": ("gam", "ton", "scale", "key"),
    "depth_pct": ("derinlik", "depth"),
    "hp_hz": ("hpf", "highpass", "alt kesim", "low cut"),
    "lp_hz": ("lpf", "lowpass", "ust kesim", "üst kesim", "high cut"),
    "output_db": ("cikis", "çıkış", "output", "out"),
    "tilt_db": ("tilt", "egim", "eğim"),
}

LOGICAL_LABELS = {
    "threshold_db": ("Eşik", "dB"), "gr_db": ("Hedef kazanç azaltma", "dB"), "ratio": ("Oran", ":1"),
    "attack_ms": ("Atak", "ms"), "release_ms": ("Bırakma", "ms"), "makeup_db": ("Telafi", "dB"),
    "mix_pct": ("Karışım", "%"), "drive": ("Sürüş", ""), "saturation": ("Saturasyon", "%"),
    "width_pct": ("Genişlik", "%"), "deess_db": ("De-ess azaltma", "dB"), "freq_hz": ("Frekans", "Hz"),
    "gain_db": ("Kazanç", "dB"), "q": ("Q", ""), "feedback_pct": ("Geri besleme", "%"),
    "decay_ms": ("Uzunluk", "ms"), "delay_ms": ("Süre", "ms"), "ceiling_db": ("Tavan", "dB"),
    "formant": ("Formant", "%"), "correction": ("Ton düzeltme miktarı", "%"), "depth_pct": ("Derinlik", "%"),
    "hp_hz": ("HPF", "Hz"), "lp_hz": ("LPF", "Hz"), "output_db": ("Çıkış", "dB"), "tilt_db": ("Eğim", "dB"),
    "smooth": ("Yumuşaklık", "ms"), "air_db": ("Hava", "dB"), "air_hz": ("Hava frekansı", "Hz"),
    "mud_db": ("Çamur kesimi", "dB"), "mud_hz": ("Çamur frekansı", "Hz"), "upward_pct": ("Yukarı güç", "%"),
    "time_pct": ("Zaman", "%"), "decay_pct": ("Uzunluk (geri besleme)", "%"), "size_pct": ("Oda", "%"),
    "amount_pct": ("Miktar", "%"), "separation_pct": ("Ayrışma", "%"), "variation_pct": ("Değişkenlik", "%"),
    "sharpness_db": ("Keskinlik", "dB"), "compress_db": ("Sıkıştırma", "dB"), "density_pct": ("Yoğunluk", "%"),
    "highcut_hz": ("Üst kesim", "Hz"), "lowcut_hz": ("Alt kesim", "Hz"), "pitch_st": ("Perde", "st"),
}


def key_for(name_or_path: Any) -> str:
    """Eklenti adi / yolu / katalog anahtari -> katalog anahtari ('' bilinmiyorsa)."""
    s = str(name_or_path or "").strip()
    if not s:
        return ""
    if s in PLUGINS:
        return s
    if s in REF_TO_KEY:
        return REF_TO_KEY[s]
    stem = Path(s).stem if ("/" in s or "\\" in s or s.lower().endswith(".vst3")) else s
    from app.core import beat_style
    m = beat_style.installed_map([{"name": stem, "path": s}])
    return next(iter(m), "")


def ref_name(key: str) -> str:
    return (PLUGINS.get(key) or {}).get("ref", "")


def logical_name(param: Any) -> str:
    """Takma ad / mantiksal ad -> mantiksal ad ('' eslesmezse)."""
    p = str(param or "").strip().lower()
    if not p:
        return ""
    if p in LOGICAL_LABELS or any(p in v["params"] or p in v.get("convert", {}) for v in PLUGINS.values()):
        return p
    for lg, al in ALIASES.items():
        if p in al:
            return lg
    return ""


def real_param(key: str, param: Any) -> tuple[str, str]:
    """(gercek ad, mantiksal ad). Gercek ad dogrudan verilmisse ('threshold_db', 'amount_wider') o; mantiksal ya da
    takma ad ('eşik', 'oran', 'mix') ise eklentideki karsiligi. Donusturuculu mantiksal adlarda gercek ad ''
    (to_values kullanilmali)."""
    spec = PLUGINS.get(key) or {}
    ref = reference().get(spec.get("ref", "")) or {}
    p = str(param or "").strip()
    if p in ref:
        return p, ""
    lg = logical_name(p) or p.lower()
    if lg in spec.get("params", {}):
        return spec["params"][lg], lg
    if lg in spec.get("convert", {}):
        return "", lg
    # yaygin esanlamlar: mix_pct yoksa depth; threshold yoksa gr
    for alt in {"mix_pct": ("depth_pct", "width_pct"), "depth_pct": ("mix_pct",), "width_pct": ("amount_pct", "mix_pct"),
                "drive": ("saturation", "drive_db"), "saturation": ("drive",), "decay_ms": ("decay_pct", "feedback_pct"),
                "threshold_db": ("gr_db", "deess_db")}.get(lg, ()):
        if alt in spec.get("params", {}):
            return spec["params"][alt], alt
        if alt in spec.get("convert", {}):
            return "", alt
    return "", lg if lg in LOGICAL_LABELS else ""


def to_values(key: str, logical: dict[str, Any], ctx: dict[str, Any] | None = None,
              check: Callable[[str], bool] | None = None) -> tuple[dict[str, Any], list[str]]:
    """Mantiksal sozluk -> {gercek_ad: fiziksel deger}, eksik mantiksal adlar. Sayilar referans araligina
    kirpilir; -inf "-inf" dizgesi olur. check(gercek_ad) verilirse (gercek eklentinin parametre listesi)
    listede olmayan atlanir ve eksik sayilir."""
    spec = PLUGINS.get(key)
    if not spec:
        return {}, list(logical or {})
    ctx = ctx or {}
    pref = spec["ref"]
    ref = reference().get(pref) or {}
    vals: dict[str, Any] = {}
    missing: list[str] = []
    conv = spec.get("convert", {})
    for lg, v in (logical or {}).items():
        if v is None:
            continue
        try:
            if lg in conv:
                vals.update(conv[lg](logical, ctx, pref))
            elif lg in spec["params"]:
                vals[spec["params"][lg]] = v
            elif lg in ref:                    # gercek ad dogrudan
                vals[lg] = v
            else:
                missing.append(lg)
        except Exception:
            log.debug("donusum hatasi %s.%s", key, lg, exc_info=True)
            missing.append(lg)
    out: dict[str, Any] = {}
    for real, v in vals.items():
        if check is not None and not check(real):
            missing.append(real)
            continue
        out[real] = sanitize(pref, real, v)
    return out, missing


def sanitize(plugin_ref: str, real: str, v: Any) -> Any:
    """Referans araligina kirp, JSON'a guvenli yap (-inf -> '-inf', bool korunur, secenek dizgesi korunur)."""
    if isinstance(v, bool):
        return v
    if isinstance(v, str):
        return v
    try:
        x = float(v)
    except (TypeError, ValueError):
        return str(v)
    rp = ref_param(plugin_ref, real) or {}
    lo, hi, _ = _range_of(None, rp)
    if lo is not None and hi is not None and param_kind(None, rp) == "number":
        x = max(lo, min(hi, x))
    if math.isinf(x):
        return NEG_INF if x < 0 else "inf"
    if math.isnan(x) or x == 0:
        return 0.0
    return round(x, 4)


def logical_params(key: str) -> list[dict[str, Any]]:
    """Arayuz 'Ana ayarlar' surguleri: mantiksal ad, Turkce etiket, gercek ad, birim, aralik/secenek, tur."""
    spec = PLUGINS.get(key)
    if not spec:
        return []
    ref = reference().get(spec["ref"]) or {}
    out = []
    seen = set()
    for lg, real in spec["params"].items():
        if real in seen or real not in ref:
            continue
        seen.add(real)
        rp = ref[real]
        lo, hi, st = _range_of(None, rp)
        kind = param_kind(None, rp)
        lab, unit = LOGICAL_LABELS.get(lg, (lg, ""))
        out.append({"logical": lg, "label": lab, "real": real, "unit": unit_of(rp.get("value")) or unit, "kind": kind,
                    "min": lo if lo is None or math.isfinite(lo) else None,
                    "max": hi if hi is None or math.isfinite(hi) else None, "step": st,
                    "choices": [str(c) for c in rp.get("choices") or []] if kind == "choice" else [],
                    "default": rp.get("value")})
    return out


def coverage_check(key: str, logical: dict[str, Any], ctx: dict[str, Any] | None = None) -> list[str]:
    """Test/dogrulama: mantiksal sozlugun urettigi gercek adlardan JSON'da OLMAYANLAR."""
    vals, missing = to_values(key, logical, ctx)
    ref = reference().get(ref_name(key)) or {}
    return [r for r in vals if r not in ref] + missing


def _coerce(v: Any) -> Any:
    if isinstance(v, (bool, int, float)):
        return v
    s = str(v).strip()
    b = to_bool(s)
    if s.lower() in ("on", "off", "yes", "no", "true", "false") and b is not None:
        return b
    n = parse_number(s)
    if n is not None and re.fullmatch(r"\s*[-+]?(\d+([.,]\d+)?|inf|infinity)\s*(db|ms|hz|khz|%|st)?\s*", s.lower()):
        return n
    return s


def assign_logical(fx: dict[str, Any], param: str, value: Any) -> dict[str, Any]:
    """VST fx kaydina (yerinde) mantiksal/takma/gercek adla FIZIKSEL deger yazar: fx['values'][gercek] = deger;
    ayni anahtardaki ham surgu degeri (fx['params']) silinir ki yeni deger kazansin. Donusturuculu mantiksal
    adlar (gam, MDelay geri besleme %, T-De-Esser frekansi, Wider genislik %) to_values ile birden cok gercek
    parametreye inebilir. Dondurur {ok, real, value, key, written} | {ok: False, error, key}."""
    key = str(fx.get("vst_key") or key_for(fx.get("path") or fx.get("name") or ""))
    if not key:
        return {"ok": False, "error": "unknown_plugin", "key": ""}
    real, lg = real_param(key, param)
    pref = ref_name(key)
    written: dict[str, Any] = {}
    if real:
        written[real] = sanitize(pref, real, _coerce(value))
    elif lg and lg in (PLUGINS[key].get("convert") or {}):
        cur = fx.get("values") or {}
        lgd: dict[str, Any] = {lg: _coerce(value)}
        rr, _ = real_param(key, "ratio")
        if lg == "gr_db" and rr and isinstance(cur.get(rr), (int, float)):
            lgd["ratio"] = cur[rr]
        try:
            written, _miss = to_values(key, lgd, {"level_db": fx.get("style_level")})
        except Exception as exc:
            return {"ok": False, "error": "converter", "key": key, "message": f"{param}: {exc}"}
        if not written:
            return {"ok": False, "error": "converter", "key": key, "message": f"{param}: değer çevrilemedi ({value!r})"}
    else:
        return {"ok": False, "error": "unknown", "key": key}
    vals = dict(fx.get("values") or {})
    vals.update(written)
    fx["values"] = vals
    if isinstance(fx.get("params"), dict):
        for k in written:
            fx["params"].pop(k, None)
        if not fx["params"]:
            fx.pop("params", None)
    first = next(iter(written))
    return {"ok": True, "real": first, "value": written[first], "key": key, "written": written}
