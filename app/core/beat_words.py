"""Kami Beat B3: kayit basina kelime zamanlari (Whisper) + soz metnine hizalama + sinir inceltme + enerji yedegi.

Veri modeli
  Transkript KAYNAK DOSYA basinadir (klipten bagimsiz), kaynak zamaninda: words = [{w, s, e, p, rs, re}]
    w: Whisper'in duydugu, s/e: inceltilmis sinirlar (sn), p: Whisper kelime olasiligi, rs/re: ham Whisper sinirlari.
  Onbellek: DATA_DIR/beat_words/<sha1(yol|mtime|boyut|model|dil)>.json  (model "energy" = Whisper'siz yedek).
  Zaman cizelgesi zamani = clip.start + (w.s - clip.src_in); yalniz [src_in, src_out] icindekiler. Boylece klip
  kesilip tasininca kelimeler kendiliginden dogru yerde kalir; comp'un sanal klipleri de ayni formulle eslenir.

Soz metnine hizalama (en onemli kalite adimi)
  Whisper rap'te sik yanlis yazar. Taninan kelimeler kullanicinin soz kelimeleriyle yari-global dizi hizalamasiyla
  eslenir (Turkce kucuk harf + aksan/noktalama sadelestirme + difflib benzerligi). Gosterilen kelime = KULLANICININ
  kelimesi (metin DEGISMEZ, project.lyrics'e hic yazilmaz), zaman = eslesen Whisper kelimesi. Eslesmeyen soz
  kelimeleri komsulardan enterpolasyon (est: true), soz metninde olmayan taninanlar extra: true (ad-lib, "yeah").

Whisper yoksa
  Enerji tabanli hece/obek bolutleme -> isimsiz parcalar (w: "", est: true, seg: "energy"). Comping obek duzeyinde,
  sag tik ve sozle duzenleme parca secimiyle calismaya devam eder.

Bu modul soz YAZMAZ / ONERMEZ; yalniz kullanicinin metnini zaman bilgisiyle eslestirir.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import logging
import math
import os
import re
import threading
import unicodedata
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)

ANALYSIS_SR = 16000
REFINE_WIN = 0.060          # sn: sinir inceltme arama yaricapi
RMS_WIN = 0.010             # sn: inceltme RMS penceresi
RMS_HOP = 0.002
DEFAULT_LANG = "tr"
PAUSE_LINE = 0.55           # sn: soz yoksa bu kadar duraklama yeni satir sayilir
PROMPT_MAX = 700            # karakter: Whisper initial_prompt ust siniri (~224 token)
GAP_REC = 0.7               # hizalama: soz metninde olmayan taninan kelime maliyeti
GAP_LYR = 0.7               # hizalama: okunmamis (ic) soz kelimesi maliyeti
FUZZY_COST = 1.2            # hizalama: dusuk benzerlikli ikame (konum eslesir, yazim degil)
SIM_OK = 0.5

_TR_FOLD = str.maketrans({"ç": "c", "ğ": "g", "ı": "i", "ö": "o", "ş": "s", "ü": "u", "â": "a", "î": "i", "û": "u"})
_TOKEN_RE = re.compile(r"[^\w']+", re.UNICODE)
_ALIGN_CACHE: dict[str, list[dict[str, Any]]] = {}
_ALIGN_LOCK = threading.Lock()
_PROGRESS: dict[str, Any] = {"state": "idle"}


# ---------------------------------------------------------------- metin sadelestirme
def fold(s: Any) -> str:
    """Karsilastirma anahtari: Turkce kucuk harf, Turkce harfler ASCII'ye, aksan ve noktalama atilir."""
    from app.core.beat_lyrics import tr_lower
    t = tr_lower(s).translate(_TR_FOLD)
    t = unicodedata.normalize("NFKD", t)
    t = "".join(ch for ch in t if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", "", t)


EXTRA_JOIN_GAP = 0.8      # sn: sozde olmayan kelime bir satira bundan uzaksa ayri "sozde yok" blogu


def lyric_words(text: Any) -> list[dict[str, Any]]:
    """Soz metninin kelimeleri: [{w (yazildigi gibi), f (anahtar), line (soz satiri n), li (sira)}]."""
    from app.core.beat_lyrics import parse_lyrics
    out: list[dict[str, Any]] = []
    for ln in parse_lyrics(text)["lines"]:
        if ln["kind"] != "line":
            continue
        for tok in str(ln["text"]).split():
            f = fold(tok)
            if f:
                out.append({"w": tok, "f": f, "line": ln["n"], "li": len(out)})
    return out


def lyric_line_texts(text: Any) -> list[str]:
    from app.core.beat_lyrics import parse_lyrics
    return [ln["text"] for ln in parse_lyrics(text)["lines"] if ln["kind"] == "line"]


# ---------------------------------------------------------------- hizalama (saf)
def _sim(a: str, b: str, memo: dict[tuple[str, str], float]) -> float:
    if a == b:
        return 1.0
    k = (a, b)
    v = memo.get(k)
    if v is None:
        sm = difflib.SequenceMatcher(None, a, b)
        v = sm.ratio() if sm.real_quick_ratio() >= SIM_OK and sm.quick_ratio() >= SIM_OK else 0.0
        memo[k] = v
    return v


def align_tokens(lyr: list[str], rec: list[str], rec_t: list[float] | None = None,
                 win: dict[int, tuple[float, float]] | None = None) -> list[tuple[int, int, float]]:
    """Yari-global hizalama: soz dizisinin bas/son bosluklari bedava (take sozun bir kismini okur), ic bosluklar ve
    fazladan taninan kelimeler ucretli. win = {soz_i: (lo, hi)}: o soz kelimesi YALNIZ baslangici bu pencerede olan
    taninan kelimeyle eslesebilir (kullanicinin elle satir zamani = SERT kisit). Dondurur (soz_i, taninan_j, benzerlik)."""
    n, m = len(lyr), len(rec)
    if not n or not m:
        return []
    win = win or {}
    memo: dict[tuple[str, str], float] = {}
    INF = float("inf")
    D = [[INF] * (m + 1) for _ in range(n + 1)]
    B = [[0] * (m + 1) for _ in range(n + 1)]       # 1 = capraz, 2 = soz boslugu (yukari), 3 = taninan boslugu (sol)
    for i in range(n + 1):
        D[i][0] = 0.0
        B[i][0] = 2
    for j in range(1, m + 1):
        D[0][j] = j * GAP_REC
        B[0][j] = 3
    for i in range(1, n + 1):
        Di, Dp, Bi = D[i], D[i - 1], B[i]
        li = lyr[i - 1]
        w = win.get(i - 1)
        for j in range(1, m + 1):
            if w is not None and rec_t is not None and not (w[0] <= rec_t[j - 1] <= w[1]):
                sub = INF
            else:
                sim = _sim(li, rec[j - 1], memo)
                sub = Dp[j - 1] + ((1.0 - sim) if sim >= SIM_OK else FUZZY_COST)
            up = Dp[j] + (0.0 if j == m else GAP_LYR)          # sondaki okunmamis soz kelimeleri bedava
            left = Di[j - 1] + GAP_REC
            if sub <= up and sub <= left:
                Di[j], Bi[j] = sub, 1
            elif up <= left:
                Di[j], Bi[j] = up, 2
            else:
                Di[j], Bi[j] = left, 3
    i, j = n, m
    pairs: list[tuple[int, int, float]] = []
    while i > 0 and j > 0:
        b = B[i][j]
        if b == 1:
            pairs.append((i - 1, j - 1, _sim(lyr[i - 1], rec[j - 1], memo)))
            i, j = i - 1, j - 1
        elif b == 2:
            i -= 1
        else:
            j -= 1
    pairs.reverse()
    return pairs


def _pause_lines(words: list[dict[str, Any]]) -> None:
    line = 0
    prev = None
    for w in words:
        if prev is not None and w["s"] - prev > PAUSE_LINE:
            line += 1
        w["line"] = line
        prev = w["e"]


ANCHOR_WIN = 0.5            # sn: elle satir zamaninin cevresinde ilk kelime aranir
MANUAL_E_MAX = 1.5          # sn: bitisi verilmemis elle kelimenin en uzun suresi


def match_marks(lw: list[dict[str, Any]], marks: list[dict[str, Any]] | None) -> dict[int, dict[str, Any]]:
    """Elle isaretler [{li, f, s, e?}] -> {soz_i: isaret}. Soz metni sonradan degistiyse ayni kelime (f) +-5 sira
    icinde aranir; bulunamayan isaret yok sayilir (silinmez)."""
    out: dict[int, dict[str, Any]] = {}
    n = len(lw)
    for m in marks or []:
        try:
            li = int(m.get("li"))
        except (TypeError, ValueError):
            continue
        f = str(m.get("f") or "")
        k = li if 0 <= li < n and (not f or lw[li]["f"] == f) else -1
        if k < 0 and f:
            cands = [j for j in range(max(0, li - 5), min(n, li + 6)) if lw[j]["f"] == f]
            k = min(cands, key=lambda j: abs(j - li)) if cands else -1
        if k >= 0:
            out[k] = m
    return out


def align_to_lyrics(words: list[dict[str, Any]], lyrics: Any, anchors: dict[int, float] | None = None,
                    marks: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Kaynak zamanli taninan kelimeler -> gosterim kelimeleri (kaynak zamaninda, zaman sirali):
    {w, s, e, p, line, li, heard, src, [est], [extra], [fuzzy], [manual], [seg]}.
    src: manual (kullanicinin elle zamani: satir capasi ya da kelime isareti) | whisper | est | energy.
    Kullanicinin elle verdigi zamanlar OTORITEDIR: anchors {satir: kaynak_sn} hizalamada sert kisit (satirin ilk
    kelimesi +-0.5 sn icinde aranir) ve o kelimenin baslangici capa olur; marks (kelime isaretleri) her seyi ezer.
    Whisper bu zamanlari hic degistirmez. Soz yoksa duraklamalardan satir (li = None)."""
    rec = [w for w in words or [] if isinstance(w, dict)]
    lw = lyric_words(lyrics)
    anchors = dict(anchors or {})
    base = [{"w": str(w.get("w") or ""), "s": float(w["s"]), "e": float(w["e"]), "p": float(w.get("p", 0.0) or 0.0),
             "heard": str(w.get("w") or ""), "li": None, "line": None,
             "src": "energy" if w.get("seg") == "energy" else ("est" if w.get("est") else "whisper"),
             **({"est": True} if w.get("est") else {}), **({"seg": w["seg"]} if w.get("seg") else {})} for w in rec]
    has_text = bool(rec) and any(fold(w.get("w")) for w in rec)
    mk = match_marks(lw, marks) if lw else {}
    if not lw or (not has_text and not mk and not anchors):
        _pause_lines(base)
        return base
    first_of: dict[int, int] = {}
    for x in lw:
        first_of.setdefault(x["line"], x["li"])
    fixed: dict[int, dict[str, Any]] = {}
    matched_rec: set[int] = set()
    if has_text:
        win = {first_of[n]: (a - ANCHOR_WIN, a + ANCHOR_WIN) for n, a in anchors.items() if n in first_of}
        pairs = align_tokens([x["f"] for x in lw], [fold(w.get("w")) or "_" for w in rec],
                             [b["s"] for b in base], win)
        for i, j, sim in pairs:
            d = dict(base[j])
            d.update(w=lw[i]["w"], line=lw[i]["line"], li=i, src="whisper")
            if sim < SIM_OK:
                d["fuzzy"] = True
            fixed[i] = d
            matched_rec.add(j)
    for n, a in anchors.items():                           # elle satir zamani: ilk kelimenin basi
        i = first_of.get(n)
        if i is None:
            continue
        d = fixed.get(i)
        if d is not None and a < d["e"] - 0.02:
            d.update(s=round(a, 4), src="manual", manual=True)
            d.pop("fuzzy", None)
        else:
            fixed[i] = {"w": lw[i]["w"], "s": round(a, 4), "e": None, "p": 0.0, "heard": "", "li": i,
                        "line": lw[i]["line"], "src": "manual", "manual": True}
    for i, m in mk.items():                                # elle kelime isareti: her seyi ezer
        d = fixed.get(i) or {"w": lw[i]["w"], "p": 0.0, "heard": "", "li": i, "line": lw[i]["line"]}
        e = m.get("e")
        d.update(s=round(float(m["s"]), 4), e=None if e is None else round(float(e), 4), src="manual", manual=True)
        d.pop("fuzzy", None)
        d.pop("est", None)
        fixed[i] = d
    # elle zamanlarla celisen (sirayi bozan) Whisper eslesmeleri tahmine duser; elle olanlar asla dusmez
    order = sorted(fixed)
    man = [i for i in order if fixed[i].get("manual")]
    for i in order:
        d = fixed[i]
        if d.get("manual"):
            continue
        before = [fixed[k]["s"] for k in man if k < i]
        after = [fixed[k]["s"] for k in man if k > i]
        if (before and d["s"] < max(before)) or (after and d["s"] > min(after)):
            fixed.pop(i)
    if not fixed:
        _pause_lines(base)
        return base
    order = sorted(fixed)
    for k, i in enumerate(order):                          # bitisi olmayan elle kelime: sonraki kelimeye kadar
        d = fixed[i]
        if d.get("e") is None:
            nxt = fixed[order[k + 1]]["s"] if k + 1 < len(order) else d["s"] + 0.6
            d["e"] = round(max(d["s"] + 0.05, min(nxt, d["s"] + MANUAL_E_MAX)), 4)
    out: list[dict[str, Any]] = [fixed[i] for i in order]
    for k in range(len(order) - 1):                        # aradaki okunmus ama zamani bilinmeyen kelimeler
        i0, i1 = order[k], order[k + 1]
        if i1 - i0 < 2:
            continue
        prev_e, next_s = fixed[i0]["e"], fixed[i1]["s"]
        if next_s < prev_e:
            prev_e = fixed[i0]["s"]
        span = max(0.0, next_s - prev_e)
        lens = [max(1, len(lw[x]["f"])) for x in range(i0 + 1, i1)]
        tot = float(sum(lens))
        t = prev_e
        for x, ln in zip(range(i0 + 1, i1), lens):
            d = span * ln / tot
            out.append({"w": lw[x]["w"], "s": round(t, 4), "e": round(t + d, 4), "p": 0.0, "heard": "", "li": x,
                        "line": lw[x]["line"], "est": True, "src": "est"})
            t += d
    if has_text:                                           # soz metninde olmayan taninanlar (ad-lib)
        lyr = sorted((o for o in out if o.get("li") is not None), key=lambda o: o["s"])
        xb, last_x = -1, None
        for j, w in enumerate(base):
            if j in matched_rec:
                continue
            if any(o.get("manual") and o["s"] < w["e"] and w["s"] < o["e"] for o in out):
                continue
            prev = next((o for o in reversed(lyr) if o["s"] <= w["s"]), None)
            nxt = next((o for o in lyr if o["s"] > w["s"]), None)
            # 01.12 (gercek kayitla goruldu): satir icindeki / satira yakin ad-lib o satira katilir; uzun bosluktan
            # sonra gelen (sozde olmayan bir dize) ayri "sozde yok" blogu olur -> satir surukleme onu tasimaz.
            if prev and nxt and prev["line"] == nxt["line"]:
                line = prev["line"]
            elif prev and w["s"] - float(prev.get("e") or prev["s"]) <= EXTRA_JOIN_GAP:
                line = prev["line"]
            elif nxt and nxt["s"] - w["e"] <= EXTRA_JOIN_GAP:
                line = nxt["line"]
            else:
                line = None
            d = dict(w, extra=True, line=line)
            if line is None:
                if last_x is None or w["s"] - last_x > EXTRA_JOIN_GAP:
                    xb += 1
                d["xb"] = xb
                last_x = w["e"]
            out.append(d)
    out.sort(key=lambda o: (o["s"], o["e"]))
    return out


def normalize_marks(marks: Any) -> list[dict[str, Any]]:
    """Kanal alani `words_manual`: [{id, path, li, f, s, e?}] (kaynak zamani). Gecersizler atilir."""
    out, seen = [], set()
    for m in marks if isinstance(marks, list) else []:
        if not isinstance(m, dict):
            continue
        try:
            li = int(m.get("li"))
            s = float(m.get("s"))
        except (TypeError, ValueError):
            continue
        mid = str(m.get("id") or "")
        p = str(m.get("path") or "")
        if li < 0 or s < 0 or not mid or not p or mid in seen or not math.isfinite(s):
            continue
        seen.add(mid)
        d = {"id": mid, "path": p, "li": li, "f": str(m.get("f") or ""), "s": round(s, 4)}
        e = m.get("e")
        try:
            if e is not None and math.isfinite(float(e)) and float(e) > s + 0.01:
                d["e"] = round(float(e), 4)
        except (TypeError, ValueError):
            pass
        out.append(d)
    return out


# ---------------------------------------------------------------- sinyal: RMS, inceltme, enerji bolutleme
def _mono(x):
    import numpy as np
    a = np.asarray(x, dtype="float64")
    return a.mean(axis=1) if a.ndim == 2 else a


def rms_db(x, sr: int, win: float = RMS_WIN, hop: float = RMS_HOP):
    """(zamanlar, dB): pencere merkezleri. x mono ya da (N,2)."""
    import numpy as np
    m = _mono(x)
    w = max(1, int(round(win * sr)))
    h = max(1, int(round(hop * sr)))
    if len(m) < w:
        return np.zeros(0), np.zeros(0)
    sq = np.concatenate([[0.0], np.cumsum(m * m)])
    st = np.arange(0, len(m) - w + 1, h)
    db = 10.0 * np.log10((sq[st + w] - sq[st]) / w + 1e-12)
    return (st + w / 2.0) / sr, db


def _argmin_in(ts, db, lo: float, hi: float, default: float) -> float:
    import numpy as np
    if hi <= lo or not len(ts):
        return default
    i0 = int(np.searchsorted(ts, lo, side="left"))
    i1 = int(np.searchsorted(ts, hi, side="right"))
    if i1 <= i0:
        return default
    k = i0 + int(np.argmin(db[i0:i1]))
    return float(ts[k])


def refine_boundaries(words: list[dict[str, Any]], x, sr: int, win: float = REFINE_WIN) -> list[dict[str, Any]]:
    """Kesim noktalarini +-win icinde yerel enerji minimumuna (10 ms RMS) oturtur. Kelime ICINE kesme konmaz:
    baslangic en fazla kelimenin ortasina kadar ileri, onceki kelimenin sonundan geriye gidemez; bitis simetrik.
    Ham sinirlar rs/re'de saklanir."""
    ts, db = rms_db(x, sr)
    ws = sorted([dict(w) for w in words], key=lambda w: (float(w["s"]), float(w["e"])))
    raw = [(float(w["s"]), float(w["e"])) for w in ws]
    for k, w in enumerate(ws):
        s, e = raw[k]
        mid = (s + e) / 2.0
        prev_e = ws[k - 1]["e"] if k else 0.0
        next_s = raw[k + 1][0] if k + 1 < len(ws) else e + win
        ns = _argmin_in(ts, db, max(s - win, prev_e), min(s + win, mid), s)
        ne = _argmin_in(ts, db, max(e - win, mid), min(e + win, max(next_s, mid)), e)
        if ne - ns < 0.03:
            ns, ne = s, e
        w.setdefault("rs", round(s, 4))
        w.setdefault("re", round(e, 4))
        w["s"], w["e"] = round(ns, 4), round(ne, 4)
    return ws


def energy_segments(x, sr: int, min_len: float = 0.08, merge_gap: float = 0.08, split_long: float = 0.6) -> list[dict[str, Any]]:
    """Whisper'siz yedek: sesli bolgeler (gurultu tabani + 12 dB / tepe - 40 dB esigi), kisa bosluklar birlesir,
    uzun obekler en derin ic enerji cukurlarindan (>= 6 dB) bolunur -> hece/obek parcalari."""
    import numpy as np
    ts, db = rms_db(x, sr, 0.02, 0.005)
    if not len(ts):
        return []
    top = float(np.max(db))
    floor = float(np.percentile(db, 10))
    thr = max(floor + 12.0, top - 40.0)
    on = db > thr
    regs: list[list[float]] = []
    i = 0
    n = len(on)
    while i < n:
        if not on[i]:
            i += 1
            continue
        j = i
        while j < n and on[j]:
            j += 1
        a, b = float(ts[i] - 0.01), float(ts[j - 1] + 0.01)
        if regs and a - regs[-1][1] < merge_gap:
            regs[-1][1] = b
        else:
            regs.append([max(0.0, a), b])
        i = j
    out: list[list[float]] = []
    for a, b in regs:
        parts = [[a, b]]
        changed = True
        while changed:
            changed = False
            nxt = []
            for pa, pb in parts:
                if pb - pa <= split_long:
                    nxt.append([pa, pb])
                    continue
                i0 = int(np.searchsorted(ts, pa + 0.12))
                i1 = int(np.searchsorted(ts, pb - 0.12))
                if i1 - i0 < 3:
                    nxt.append([pa, pb])
                    continue
                seg = db[i0:i1]
                k = int(np.argmin(seg))
                dip = float(seg[k])
                around = min(float(np.max(db[max(0, i0 + k - 40):i0 + k + 1])), float(np.max(db[i0 + k:i0 + k + 41])))
                if around - dip >= 6.0:
                    t = float(ts[i0 + k])
                    nxt += [[pa, t], [t, pb]]
                    changed = True
                else:
                    nxt.append([pa, pb])
            parts = nxt
        out += [p for p in parts if p[1] - p[0] >= min_len]
    return [{"w": "", "s": round(a, 4), "e": round(b, 4), "p": 0.0, "est": True, "seg": "energy"} for a, b in out]


# ---------------------------------------------------------------- onbellek + ayarlar
def words_dir() -> Path:
    from app import paths
    d = paths.DATA_DIR / "beat_words"
    d.mkdir(parents=True, exist_ok=True)
    return d


def settings() -> dict[str, Any]:
    from app import paths
    try:
        st = json.loads(Path(paths.SETTINGS_PATH).read_text("utf-8"))
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError, AttributeError):
        return {}


def whisper_model() -> str:
    return str(settings().get("whisper_model") or "large-v3-turbo")


def beat_lang() -> str:
    v = str(settings().get("beat_words_lang") or DEFAULT_LANG).strip().lower()
    return v if v == "auto" or re.fullmatch(r"[a-z]{2,3}", v) else DEFAULT_LANG


def cache_key(path: str, model: str, lang: str = "") -> str:
    p = os.path.abspath(str(path))
    try:
        st = os.stat(p)
        sig = f"{st.st_mtime_ns}|{st.st_size}"
    except OSError:
        sig = "missing"
    return hashlib.sha1(f"{p}|{sig}|{model}|{lang}".encode("utf-8")).hexdigest()


def cache_file(path: str, model: str, lang: str = "") -> Path:
    return words_dir() / f"{cache_key(path, model, lang)}.json"


def read_cached(path: str, model: str = "", lang: str = "") -> dict[str, Any] | None:
    """Whisper (ayarli model + dil) onbellegi, yoksa enerji yedegi. Hicbiri yoksa None."""
    cands = [(model or whisper_model(), lang or beat_lang()), ("energy", "")]
    for m, lg in cands:
        fp = cache_file(path, m, lg)
        if fp.is_file():
            try:
                d = json.loads(fp.read_text("utf-8"))
                if isinstance(d, dict) and isinstance(d.get("words"), list):
                    return d
            except (OSError, ValueError):
                continue
    return None


def _write_cache(path: str, model: str, lang: str, data: dict[str, Any]) -> None:
    fp = cache_file(path, model, lang)
    tmp = fp.with_name(fp.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, fp)


def _read_audio(path: str):
    from app.core import beat_studio
    x, _ = beat_studio._read_audio_np(path, ANALYSIS_SR)
    return x


# ---------------------------------------------------------------- transkript (kaynak dosya basina)
def whisper_available() -> bool:
    try:
        from app.core import aitools
        return bool(aitools.installed("whisper"))
    except Exception:
        return False


def _ffmpeg() -> str:
    try:
        from app.engines.ytdlp_engine import find_ffmpeg
        return find_ffmpeg() or ""
    except Exception:
        import shutil
        return shutil.which("ffmpeg") or ""


def run_whisper(path: str, prompt: str, lang: str, model: str, on_p: Callable[[float], None] | None,
                cancel: threading.Event) -> dict[str, Any]:
    """app.tools.studio_words_run alt sureci (GPU -> CPU yedegi aitools._run_json'da). {words, lang} ya da {error}."""
    import tempfile
    from app.core import aitools
    fd, out = tempfile.mkstemp(prefix="kbeat_words_", suffix=".json")
    os.close(fd)
    pfile = ""
    try:
        if prompt:
            fd2, pfile = tempfile.mkstemp(prefix="kbeat_prompt_", suffix=".txt")
            os.close(fd2)
            Path(pfile).write_text(prompt[:PROMPT_MAX], encoding="utf-8")
        args = ["app.tools.studio_words_run", str(path), out, "0.000", "100000.000", lang or "auto", model,
                aitools.models_dir("whisper"), _ffmpeg()] + ([pfile] if pfile else [])
        res = aitools._run_json(args, lambda m: on_p(float(m.get("p", 0.0))) if on_p and "p" in m else None, cancel, "whisper")
        if "done" not in res:
            return {"error": str(res.get("error") or "whisper")[:300]}
        d = json.loads(Path(out).read_text("utf-8"))
        return {"words": d.get("words") or [], "lang": d.get("lang") or lang}
    finally:
        for f in (out, pfile):
            if f:
                try:
                    os.remove(f)
                except OSError:
                    pass


def transcribe_file(path: str, prompt: str = "", lang: str = "", model: str = "", force: bool = False,
                    use_whisper: bool | None = None, on_p: Callable[[float], None] | None = None,
                    cancel: threading.Event | None = None) -> dict[str, Any]:
    """Kaynak dosyanin transkripti (onbellekli). Whisper yoksa / kapaliysa enerji yedegi.
    Dondurur {ok, engine: whisper|energy, words, cached}."""
    cancel = cancel or threading.Event()
    path = os.path.abspath(str(path))
    if not os.path.isfile(path):
        return {"ok": False, "error": "file_missing", "path": path}
    lang = lang or beat_lang()
    model = model or whisper_model()
    wh = whisper_available() if use_whisper is None else bool(use_whisper)
    if not force:
        fp = cache_file(path, model, lang) if wh else cache_file(path, "energy", "")
        if fp.is_file():
            try:
                d = json.loads(fp.read_text("utf-8"))
                return {"ok": True, "engine": d.get("engine", "energy"), "words": d.get("words") or [], "cached": True}
            except (OSError, ValueError):
                pass
    x = _read_audio(path)
    if wh:
        r = run_whisper(path, prompt, lang, model, on_p, cancel)
        if "error" in r:
            if cancel.is_set():
                return {"ok": False, "error": "cancelled"}
            return {"ok": False, "error": r["error"]}
        words = [{"w": str(w.get("w") or "").strip(), "s": float(w["s"]), "e": float(w["e"]),
                  "p": float(w.get("p", 0.0) or 0.0)} for w in r["words"] if isinstance(w, dict) and "s" in w and "e" in w]
        words = refine_boundaries(words, x, ANALYSIS_SR)
        data = {"engine": "whisper", "model": model, "lang": r.get("lang") or lang, "path": path, "words": words}
        _write_cache(path, model, lang, data)
    else:
        words = energy_segments(x, ANALYSIS_SR)
        data = {"engine": "energy", "model": "energy", "lang": "", "path": path, "words": words}
        _write_cache(path, "energy", "", data)
    return {"ok": True, "engine": data["engine"], "words": words, "cached": False}


# ---------------------------------------------------------------- kanal duzeyi
def track_sources(tr: dict[str, Any]) -> list[str]:
    """Kanalin tum kliplerinin (destedeki tum take'ler dahil) benzersiz kaynak dosyalari."""
    seen: list[str] = []
    for c in tr.get("clips") or []:
        p = str(c.get("path") or "")
        if p and p not in seen:
            seen.append(p)
    return seen


def get_progress() -> dict[str, Any]:
    return dict(_PROGRESS)


def transcribe_track(proj: dict[str, Any], track_id: str, force: bool = False, use_whisper: bool | None = None,
                     cancel: threading.Event | None = None) -> dict[str, Any]:
    """Kanalin tum kaynaklarini transkript eder (onbellekli). Soz metni Whisper'a ipucu (initial_prompt) olarak gider;
    metin DEGISTIRILMEZ. Whisper yoksa enerji yedegiyle calisir ve need_tool='whisper' doner."""
    cancel = cancel or threading.Event()
    tr = next((t for t in proj.get("tracks") or [] if t.get("id") == track_id), None)
    if tr is None:
        return {"ok": False, "error": "track_not_found"}
    srcs = [p for p in track_sources(tr) if os.path.isfile(p)]
    if not srcs:
        return {"ok": False, "error": "no_clips"}
    wh = whisper_available() if use_whisper is None else bool(use_whisper)
    prompt = " ".join(lyric_line_texts(proj.get("lyrics") or ""))[:PROMPT_MAX]
    files = []
    _PROGRESS.update(state="running", track=track_id, done=0, total=len(srcs), p=0.0, engine="whisper" if wh else "energy")
    try:
        for k, p in enumerate(srcs):
            if cancel.is_set():
                return {"ok": False, "error": "cancelled"}

            def on_p(f: float, k=k) -> None:
                _PROGRESS["p"] = round((k + max(0.0, min(1.0, f))) / len(srcs), 3)
            r = transcribe_file(p, prompt=prompt, force=force, use_whisper=wh, on_p=on_p, cancel=cancel)
            if not r.get("ok"):
                return {"ok": False, "error": r.get("error"), "path": p}
            files.append({"path": p, "engine": r["engine"], "words": len(r["words"]), "cached": r.get("cached", False)})
            _PROGRESS.update(done=k + 1, p=round((k + 1) / len(srcs), 3))
    finally:
        _PROGRESS["state"] = "idle"
    out: dict[str, Any] = {"ok": True, "track_id": track_id, "engine": "whisper" if wh else "energy", "files": files,
                           "words": sum(f["words"] for f in files)}
    if not wh:
        out["need_tool"] = "whisper"
        out["hint"] = "Whisper kurulu değil: kelimeler yerine enerji öbekleri kullanıldı. Whisper'ı kur → kelime kelime."
    return out


def aligned_for_path(path: str, lyrics: Any, anchors: dict[int, float] | None = None,
                     marks: list[dict[str, Any]] | None = None) -> tuple[list[dict[str, Any]], str]:
    """Onbellekteki transkript + guncel soz metni + kullanicinin elle zamanlari (kaynak zamaninda) -> gosterim
    kelimeleri. (kelimeler, motor: whisper | energy | manual | ''). Transkript yoksa da elle isaret/capa varsa calisir
    (Whisper'siz 'dokunarak oturt' modu)."""
    tx = read_cached(path)
    if not tx and not marks and not anchors:
        return [], ""
    tw = (tx or {}).get("words") or []
    key = hashlib.sha1(json.dumps([path, (tx or {}).get("model"), len(tw), tw[:1], tw[-1:], str(lyrics or ""),
                                   sorted((anchors or {}).items()), marks or []], ensure_ascii=False,
                                  default=str).encode("utf-8")).hexdigest()
    with _ALIGN_LOCK:
        hit = _ALIGN_CACHE.get(key)
    if hit is None:
        hit = align_to_lyrics(tw, lyrics, anchors, marks)
        for w in hit:
            w.setdefault("li", None)
            w.setdefault("heard", "")
            w.setdefault("src", "energy" if w.get("seg") == "energy" else "whisper")
        with _ALIGN_LOCK:
            if len(_ALIGN_CACHE) > 64:
                _ALIGN_CACHE.clear()
            _ALIGN_CACHE[key] = hit
    eng = str((tx or {}).get("engine") or "")
    if any(w.get("manual") for w in hit) and eng != "whisper":
        eng = "manual"
    return [dict(w) for w in hit], eng


def project_anchors(proj: dict[str, Any]) -> dict[int, float]:
    """Kullanicinin elle satir zamanlari (zaman cizelgesi): lyric_times.anchors + 'sozler buradan baslar' bayragi
    (ilk satir capasiz ise ona). beat_lyrics ile ayni cozumleme."""
    from app.core import beat_lyrics
    lt = proj.get("lyric_times") if isinstance(proj.get("lyric_times"), dict) else {}
    texts = lyric_line_texts(proj.get("lyrics") or "")
    out = beat_lyrics.resolve_anchors(lt.get("anchors") or [], texts)
    st = beat_lyrics.lyric_start(lt.get("start")) if "start" in lt else None
    if st is not None and texts and 0 not in out:
        out[0] = float(st)
    return out


def _clip_anchors(c: dict[str, Any], anchors: dict[int, float]) -> dict[int, float]:
    from app.core import beat_clips, beat_warp
    s, e = beat_clips.clip_bounds(c)
    mp = beat_warp.Mapper(c)          # B4: warp'li klipte zaman cizelgesi -> kaynak TEK eslemle
    return {n: round(float(mp.inv(t)), 4) for n, t in anchors.items() if s - 1e-6 <= t < e}


def clip_words(clip: dict[str, Any], aligned: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Kaynak zamanli kelimeler -> bu klibin zaman cizelgesi kelimeleri (merkezi klip icindekiler, kenara kirpilir).
    B4: zaman cizelgesi = beat_warp.src_to_out (warp yoksa clip.start + (s - src_in))."""
    from app.core import beat_clips, beat_warp
    c = beat_clips.normalize(clip)
    a, b = c["src_in"], c["src_out"]
    mp = beat_warp.Mapper(c)
    out = []
    for w in aligned:
        mid = (w["s"] + w["e"]) / 2.0
        if mid < a or mid > b:
            continue
        t0 = max(c["start"], float(mp.fwd(max(a, w["s"]))))
        t1 = min(c["start"] + (b - a), float(mp.fwd(min(b, w["e"]))))
        if t1 - t0 < 0.005:
            continue
        d = dict(w)
        d["t0"], d["t1"] = round(t0, 4), round(t1, 4)
        out.append(d)
    return out


def timeline_words(proj: dict[str, Any], tr: dict[str, Any], member: dict[str, Any] | None = None) -> dict[str, Any]:
    """Kanalin DUYULAN kelimeleri (comp'un sanal klipleri dahil) ya da yalniz `member` klibinin kelimeleri.
    Her kelime: {i, w, t0, t1, p, line, li, heard, est, extra, seg, clip_id, take_id, path, s, e}.
    clip_id: gercek klip kimligi (comp parcasinda tutucu: comp_of; kaynak take'in kimligi src_clip)."""
    from app.core import beat_clips
    lyrics = proj.get("lyrics") or ""
    clips = [member] if member is not None else beat_clips.stack_view(tr.get("clips") or [])
    words: list[dict[str, Any]] = []
    engines: set[str] = set()
    missing = 0
    anchors = project_anchors(proj) if str(lyrics).strip() else {}
    marks = normalize_marks(tr.get("words_manual"))
    for c in clips:
        # B8b: hareketli efekt kopyalari (stutter, kelime tekrari, ters adlib) kelime sayilmaz; yerine konan ozgun
        # bolge (motion_mute) sessiz olsa da kelimeleri yerinde gorunur -> kelimeler / soz paneli degismez
        if c.get("motion") or (c.get("muted") and not c.get("motion_mute")) or not c.get("path"):
            continue
        pm = [m for m in marks if m["path"] == str(c["path"])]
        al, eng = aligned_for_path(str(c["path"]), lyrics, _clip_anchors(c, anchors), pm)
        if not eng:
            missing += 1
            continue
        engines.add(eng)
        for w in clip_words(c, al):
            w["clip_id"] = str(c.get("comp_of") or c.get("id"))
            w["src_clip"] = str(c.get("comp_src") or c.get("id"))
            w["take_id"] = str(c.get("take_id") or "")
            w["path"] = str(c.get("path"))
            words.append(w)
    words.sort(key=lambda w: (w["t0"], w["t1"]))
    if not str(lyrics).strip() or not engines <= {"whisper", "manual"} or any(w.get("line") is None for w in words):
        line, prev = 0, None                          # soz yok / enerji parcalari: satir = duraklamalar
        for w in words:
            if prev is not None and w["t0"] - prev > PAUSE_LINE:
                line += 1
            w["line"] = line
            prev = w["t1"]
    for i, w in enumerate(words):
        w["i"] = i
    eng = "whisper" if "whisper" in engines else ("manual" if "manual" in engines else ("energy" if engines else ""))
    return {"words": words, "engine": eng, "missing": missing}


# ---------------------------------------------------------------- metinle secim (MCP)
def find_words(words: list[dict[str, Any]], text: str = "", occurrence: int | None = None, t0: float | None = None,
               t1: float | None = None, line: int | None = None) -> list[list[dict[str, Any]]]:
    """Kelime ya da kelime dizisi arar (Turkce kucuk harf + aksan sadelestirme; gosterilen ve duyulan yazim).
    Dondurur: eslesme listesi (her biri ardisik kelimeler). occurrence (1'den) verilirse yalniz o."""
    pool = [w for w in words if (t0 is None or w["t1"] > t0) and (t1 is None or w["t0"] < t1)
            and (line is None or w.get("line") == line)]
    toks = [fold(x) for x in str(text or "").split() if fold(x)]
    hits: list[list[dict[str, Any]]] = []
    if not toks:
        if str(text or "").strip():
            return []
        # metin yok: aralik / satir tek parca
        return [pool] if pool and (t0 is not None or t1 is not None or line is not None) else []
    else:
        n = len(toks)
        i = 0
        while i + n <= len(pool):
            seq = pool[i:i + n]
            if all(fold(w.get("w")) == tk or fold(w.get("heard")) == tk for w, tk in zip(seq, toks)):
                hits.append(seq)
                i += n
            else:
                i += 1
    if occurrence is not None and hits:
        k = int(occurrence)
        hits = [hits[k - 1]] if 1 <= k <= len(hits) else []
    return hits


def span_of(seq: list[dict[str, Any]]) -> tuple[float, float]:
    return round(min(w["t0"] for w in seq), 4), round(max(w["t1"] for w in seq), 4)
