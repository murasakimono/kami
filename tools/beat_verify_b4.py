"""Kami Beat B4 — Windows dogrulama araci (GERCEK pedalboard.time_stretch ile ton + zamanlama duzeltme).

Calistirma (repo kokunden, Windows):
    .venv\\Scripts\\python.exe tools\\beat_verify_b4.py                       # sentetik sinyallerle
    .venv\\Scripts\\python.exe tools\\beat_verify_b4.py --vocal "D:\\kayit.wav" --key Am --bpm 140   # + gercek vokal

Yaptiklari:
  a) Ton: +35 cent kaymis sentetik melodi (harmonikli, vibratolu) -> beat_tune.process_clip, onayarlar Dogal / Siki /
     Robot. Olcum (YIN): gamdaki en yakin notaya ortalama |cent| ONCE / SONRA. Beklenti: her onayarda dusmeli;
     Robot'ta <= 10 cent, Siki'da <= 15 cent. Uzunluk degismemeli, NaN yok, tik/artefakt: duzeltilmis sesin
     ornekler arasi en buyuk sicramasi girdinin 4 katini asmamali.
  b) Zamanlama: 1/16 izgarasindan +-20..45 ms kaymis hece patlamalari -> warp capalari (bilinen baslangiclar) ->
     process_clip. Olcum (beat_analysis.onsets): izgaraya ortalama |ms| ONCE / SONRA; dusmeli, uzunluk ayni.
  c) Ton + zamanlama birlikte (TEK time_stretch cagrisi) — ikisinin de olcutu saglanmali.
  d) Tarz dususu: bu PC'de Graillon/MAutoPitch yuklenemiyorsa 'hyperpop' ton adimi yerlesik 'autotune' olmali ve
     beat_fx.process ile duyulur duzeltme yapmali (<= 15 cent).
  e) --vocal verilirse: gercek vokal klibine Dogal + Ritme oturt (enerji baslangiclari); sapma once/sonra raporu.
  Cikti: %LOCALAPPDATA%\\Kami\\data\\beat_verify\\b4_rapor.json + kisa metin ozet. Islenmis WAV'lar ayni klasorde
  (kulakla dinlemek icin: *_once.wav / *_sonra.wav).
pedalboard yoksa "atlandi" der (rapor yine yazilir). Saf kisimlar tests/test_beat_b4.py'de mock ile test edilir.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SR = 48000
BPM = 120.0
LIMITS = {"robot": 10.0, "siki": 15.0, "builtin": 15.0, "timing_keep_ms": 5.0}   # timing_keep: ton zamanlamayi korumali (algi esigi ~10-20 ms; iki gecisle olculen en cok 3.5 ms)
CLICK_RATIO_MAX = 4.0


# ======================= saf kisimlar (bulutta test edilir) =======================
def synth_melody(sr: int = SR, cents: float = 35.0, vib: float = 25.0, seed: int = 1):
    """La minor melodi (8 nota x 0.4 sn, aralarda 60 ms sessizlik), her nota +cents kaymis, hafif vibrato."""
    import numpy as np
    rng = np.random.default_rng(seed)
    out = [np.zeros(int(0.1 * sr))]
    for m in (57, 59, 60, 62, 64, 65, 67, 69):
        n = int(0.4 * sr)
        t = np.arange(n) / sr
        f = 440.0 * 2 ** ((m + cents / 100.0 - 69) / 12.0) * 2 ** ((vib / 1200.0) * np.sin(2 * np.pi * 5.5 * t))
        ph = 2 * np.pi * np.cumsum(f) / sr
        x = sum((0.6 ** h) * np.sin(ph * (h + 1)) for h in range(8)) * 0.25
        r = int(0.008 * sr)
        x[:r] *= np.linspace(0, 1, r)
        x[-r:] *= np.linspace(1, 0, r)
        out += [x + rng.standard_normal(n) * 1e-4, np.zeros(int(0.06 * sr))]
    return np.concatenate(out).astype("float32")


def synth_offgrid(sr: int = SR, bpm: float = BPM, n: int = 16, seed: int = 2):
    """1/16 izgarasindan kaymis hece patlamalari. Dondurur (ses, dogru baslangiclar sn, izgara noktalari sn)."""
    import numpy as np
    rng = np.random.default_rng(seed)
    g = 60.0 / bpm / 4.0
    dur = (n + 4) * 2 * g
    x = np.zeros(int(dur * sr))
    starts, grid = [], []
    for k in range(n):
        gt = (k + 1) * 2 * g
        dev = rng.choice([-1, 1]) * rng.uniform(0.020, 0.045)
        s = gt + dev
        a = int(s * sr)
        ln = int(0.12 * sr)
        t = np.arange(ln) / sr
        env = np.exp(-t / 0.05) * np.minimum(1.0, t / 0.002)
        x[a:a + ln] += 0.4 * env * (np.sin(2 * np.pi * 180 * t) + 0.5 * np.sin(2 * np.pi * 360 * t) + 0.2 * rng.standard_normal(ln))
        starts.append(s)
        grid.append(gt)
    return x.astype("float32"), starts, grid


def mean_abs_cents(x, sr: int, pcs: list[int] | None) -> float | None:
    """YIN ile gamdaki en yakin notaya ortalama |cent| (nota basina medyan)."""
    import numpy as np
    from app.core import beat_pitch as P
    r = P.yin(np.asarray(x, dtype="float64"), sr)
    notes = P.segment_notes(r["t"], r["midi"], r["conf"], "v")
    if not notes:
        return None
    return float(np.mean([abs(n["midi"] - P.nearest_in_scale(n["midi"], pcs)) * 100.0 for n in notes]))


def grid_dev_ms(x, sr: int, bpm: float = BPM, origin: float = 0.0) -> float | None:
    import numpy as np
    from app.core import beat_analysis
    ons = beat_analysis.onsets(np.asarray(x, dtype="float64"))
    if not ons:
        return None
    g = 60.0 / bpm / 4.0
    return float(np.mean([abs((t - origin) - round((t - origin) / g) * g) * 1000.0 for t in ons]))


def _env(a, sr: int):
    import numpy as np
    a = np.abs(np.asarray(a, dtype="float64"))
    a = a.mean(axis=1) if a.ndim == 2 else a
    k = max(1, int(0.002 * sr))
    return np.convolve(a, np.ones(k) / k, "same")


def env_lags_ms(ref, y, sr: int, at: list[float], span: float = 0.12, search: float = 0.05) -> list[float]:
    """01.12: her olay cevresinde ref ile y'nin zarf gecikmesi (ms; y gec ise +). Perde kaydirma sonumlu
    patlamanin zarfini degistirdigi icin enerji esikli baslangic tespiti 30 ms'ye kadar yanilir; zarf korelasyonu
    gercek kaymayi olcer (Windows'ta gercek Rubber Band: ton duzeltme <= 1 ms)."""
    import numpy as np
    er, ey = _env(ref, sr), _env(y, sr)
    out = []
    for s in at:
        i0, i1 = int((s - 0.02) * sr), int((s + span) * sr)
        if i0 < 0 or i1 > len(er):
            continue
        a = er[i0:i1]
        best, bl = -1.0, 0
        step = max(1, sr // 2000)
        for L in range(-int(search * sr), int(search * sr), step):
            b = ey[i0 + L:i1 + L]
            if len(b) != len(a):
                continue
            v = float(np.dot(a, b))
            if v > best:
                best, bl = v, L
        out.append(round(bl / sr * 1000.0, 2))
    return out


def max_jump(x) -> float:
    import numpy as np
    a = np.asarray(x, dtype="float64")
    a = a.mean(axis=1) if a.ndim == 2 else a
    return float(np.max(np.abs(np.diff(a)))) if len(a) > 1 else 0.0


def finite_ok(x) -> bool:
    import numpy as np
    return bool(np.all(np.isfinite(np.asarray(x))))


def check_tune(row: dict[str, Any]) -> list[str]:
    bad = []
    b, a = row.get("before_cents"), row.get("after_cents")
    if b is None or a is None:
        return ["perde ölçülemedi"]
    if a >= b:
        bad.append(f"sapma düşmedi ({b:.1f} → {a:.1f} cent)")
    lim = LIMITS.get(row.get("preset", ""))
    if lim is not None and a > lim:
        bad.append(f"{row['preset']}: düzeltme sonrası {a:.1f} cent > {lim}")
    if not row.get("finite", True):
        bad.append("NaN/sonsuz")
    if not row.get("same_len", True):
        bad.append("uzunluk değişti")
    if (row.get("click_ratio") or 0.0) > CLICK_RATIO_MAX:
        bad.append(f"tık/artefakt şüphesi (sıçrama x{row['click_ratio']:.1f})")
    return bad


def check_timing(row: dict[str, Any]) -> list[str]:
    b, a = row.get("before_ms"), row.get("after_ms")
    if b is None or a is None:
        return ["başlangıçlar ölçülemedi"]
    bad = [] if a < b else [f"ızgara sapması düşmedi ({b:.1f} → {a:.1f} ms)"]
    if not row.get("same_len", True):
        bad.append("uzunluk değişti")
    if not row.get("finite", True):
        bad.append("NaN/sonsuz")
    return bad


def summarize(rep: dict[str, Any]) -> str:
    if rep.get("skipped"):
        return "B4 doğrulama: ATLANDI — " + str(rep.get("reason"))
    lines = ["Kami Beat B4 doğrulama (gerçek time_stretch)"]
    for r in rep.get("tune", []):
        lines.append(f"  ton {r['preset']:8s}: {r.get('before_cents', 0):.1f} → {r.get('after_cents') or 0:.1f} cent · "
                     f"{r.get('ms', 0):.0f} ms · {'OK' if not r['problems'] else '; '.join(r['problems'])}")
    for r in rep.get("timing", []):
        lines.append(f"  zamanlama {r['name']:8s}: {r.get('before_ms') or 0:.1f} → {r.get('after_ms') or 0:.1f} ms · "
                     f"{'OK' if not r['problems'] else '; '.join(r['problems'])}")
    st = rep.get("style")
    if st:
        lines.append(f"  tarz düşüşü: {st.get('engine')} · {st.get('after_cents')} cent · "
                     f"{'OK' if not st.get('problems') else '; '.join(st['problems'])}")
    if rep.get("vocal"):
        v = rep["vocal"]
        lines.append(f"  gerçek vokal: ton {v.get('before_cents')} → {v.get('after_cents')} cent · zamanlama "
                     f"{v.get('before_ms')} → {v.get('after_ms')} ms")
    for r in rep.get("tune_timing", []):
        lines.append(f"  ton {r['preset']:8s} zamanlamayı koruyor mu: en çok {r.get('max_abs_ms')} ms · "
                     f"{'OK' if not r['problems'] else '; '.join(r['problems'])}")
    for r in rep.get("timing", []):
        if r.get("lag_vs_warp_ms"):
            lines.append(f"  warp+ton yalnız-warp'a göre kayma: en çok {r['lag_vs_warp_ms'].get('max_abs')} ms")
    n = sum(len(r["problems"]) for r in rep.get("tune", []) + rep.get("timing", []) + rep.get("tune_timing", [])) + \
        len((st or {}).get("problems") or [])
    lines.append("SONUÇ: " + ("GEÇTİ" if n == 0 else f"{n} sorun"))
    return "\n".join(lines)


# ======================= Windows (gercek pedalboard) =======================
def _clip(path: str, dur: float, **kw) -> dict[str, Any]:
    return {"id": "v", "path": path, "src_in": 0.0, "src_out": round(dur, 6), "start": 0.0, **kw}


def _write(path: Path, x) -> str:
    import numpy as np
    from app.core import beat_clean
    a = np.asarray(x, dtype="float32")
    beat_clean.write_wav_f32(str(path), np.stack([a, a], 1) if a.ndim == 1 else a, SR)
    return str(path)


def _run(c: dict[str, Any], x, info: dict[str, Any]):
    import numpy as np
    from app.core import beat_tune
    seg = np.stack([x, x], 1).astype("float32") if np.ndim(x) == 1 else x
    t0 = time.time()
    y = beat_tune.process_clip(c, seg, SR, info)
    return y, (time.time() - t0) * 1000.0


def verify(out_dir: Path, vocal: str = "", key: str = "Am", bpm: float = BPM) -> dict[str, Any]:
    import numpy as np
    from app.core import beat_fx, beat_pitch, beat_style, beat_tune, beat_warp
    rep: dict[str, Any] = {"t": time.time(), "tune": [], "timing": []}
    pb = beat_fx.pedalboard_module()
    if pb is None or not hasattr(pb, "time_stretch"):
        rep.update(skipped=True, reason="pedalboard / time_stretch yok")
        return rep
    pcs = beat_pitch.parse_scale("Am")
    mel = synth_melody()
    mp = _write(out_dir / "b4_melodi_once.wav", mel)
    before = mean_abs_cents(mel, SR, pcs)
    j0 = max_jump(mel)
    for pk in ("dogal", "siki", "robot"):
        t = dict(beat_tune.tune_settings({"preset": pk}), scale="Am")
        info: dict[str, Any] = {"skipped": []}
        y, ms = _run(_clip(mp, len(mel) / SR, tune=t), mel, info)
        _write(out_dir / f"b4_melodi_{pk}_sonra.wav", y)
        row = {"preset": pk, "before_cents": before, "after_cents": mean_abs_cents(y.mean(axis=1), SR, pcs), "ms": ms,
               "finite": finite_ok(y), "same_len": len(y) == len(mel), "click_ratio": max_jump(y) / max(j0, 1e-9),
               "skipped": info["skipped"]}
        row["problems"] = check_tune(row) + list(info["skipped"])
        rep["tune"].append(row)
    x, starts, grid = synth_offgrid(bpm=bpm)
    op = _write(out_dir / "b4_zamanlama_once.wav", x)
    proj = {"bpm": bpm, "sections": [], "tracks": []}
    base = _clip(op, len(x) / SR)
    r = beat_warp.compute(proj, {}, base, {"grid": "1/16", "amount": 100, "window_ms": 90, "min_ms": 0},
                          points=[{"s": s} for s in starts])
    wc = dict(base, warp={"on": True, "anchors": r["anchors"]})
    from app.core import beat_analysis
    ons_in = beat_analysis.onsets(np.asarray(x, dtype="float64"))
    y_warp = None
    for name, c in (("warp", wc), ("warp+ton", dict(wc, tune=dict(beat_tune.tune_settings({"preset": "siki"}), scale="Am")))):
        info = {"skipped": []}
        y, ms = _run(c, x, info)
        _write(out_dir / f"b4_zamanlama_{name.replace('+', '_')}_sonra.wav", y)
        row = {"name": name, "before_ms": grid_dev_ms(x, SR, bpm), "ms": ms,
               "finite": finite_ok(y), "same_len": len(y) == len(x), "predicted_after_ms": r["after"].get("mean_abs_ms")}
        if name == "warp":
            y_warp = y
            row["after_ms"] = grid_dev_ms(y.mean(axis=1), SR, bpm)
            row["problems"] = check_timing(row) + list(info["skipped"])
        else:
            # ton eklenince zamanlama, yalniz-warp ciktisiyla ayni kalmali (zarf korelasyonu; esik tespiti yaniltir)
            lg = env_lags_ms(y_warp, y, SR, beat_analysis.onsets(np.asarray(y_warp, dtype="float64").mean(axis=1)))
            row["after_ms"] = rep["timing"][0].get("after_ms")
            row["lag_vs_warp_ms"] = {"mean": round(float(np.mean(lg)), 2) if lg else None, "max_abs": max((abs(v) for v in lg), default=None)}
            row["problems"] = list(info["skipped"])
            if not lg or row["lag_vs_warp_ms"]["max_abs"] > LIMITS["timing_keep_ms"]:
                row["problems"].append(f"ton düzeltme zamanlamayı kaydırdı (en çok {row['lag_vs_warp_ms']['max_abs']} ms)")
            if not row["finite"] or not row["same_len"]:
                row["problems"].append("uzunluk/NaN")
        rep["timing"].append(row)
    # ton duzeltme zamanlamayi korumali (her onayar, zarf gecikmesi)
    for pk in ("dogal", "siki", "robot"):
        c = dict(base, tune=dict(beat_tune.tune_settings({"preset": pk}), scale="Am"))
        y, _ = _run(c, x, {"skipped": []})
        lg = env_lags_ms(x, y, SR, ons_in)
        mx = max((abs(v) for v in lg), default=None)
        rep.setdefault("tune_timing", []).append({"preset": pk, "max_abs_ms": mx, "mean_ms": round(float(np.mean(lg)), 2) if lg else None,
                                                   "problems": [] if mx is not None and mx <= LIMITS["timing_keep_ms"] else
                                                   [f"zamanlama kaydı {mx} ms"]})
    # tarz dususu (gercek eklenti taramasi)
    try:
        from app.core import beat_studio
        plugins = beat_studio.scan_vst3().get("plugins") or []
    except Exception:
        plugins = []
    rs = beat_style.resolve("hyperpop", plugins, 50, True, bpm, key="Am")
    tfx = rs["fx"][0] if rs.get("fx") else {}
    st: dict[str, Any] = {"engine": tfx.get("type"), "plugin": tfx.get("name", ""), "problems": []}
    if tfx.get("type") == "autotune":
        y, info2 = beat_fx.process(np.stack([mel, mel], 1), SR, [tfx])
        st["after_cents"] = mean_abs_cents(y.mean(axis=1), SR, pcs)
        st["skipped"] = info2["skipped"]
        if st["after_cents"] is None or st["after_cents"] > LIMITS["builtin"]:
            st["problems"].append(f"yerleşik otomatik ton yetersiz ({st['after_cents']} cent)")
        _write(out_dir / "b4_hyperpop_yerlesik_sonra.wav", y)
    else:
        st["note"] = "ton adımı VST ile kuruldu (Graillon/MAutoPitch bu PC'de yüklenebiliyor)"
    rep["style"] = st
    if vocal:
        from app.core import beat_studio
        v, _ = beat_studio._read_audio_np(vocal, SR)
        vm = v.mean(axis=1)
        vp = beat_pitch.parse_scale(key)
        c = _clip(vocal, len(v) / SR, tune=dict(beat_tune.tune_settings({"preset": "dogal"}), scale=key))
        pts, _src = beat_warp.clip_points({"bpm": bpm, "tracks": [], "lyrics": ""}, {"clips": []}, c)
        rw = beat_warp.compute({"bpm": bpm, "sections": [], "tracks": []}, {}, c, {"grid": "1/16"}, points=pts)
        c["warp"] = {"on": True, "anchors": rw["anchors"]}
        info = {"skipped": []}
        y, ms = _run(c, v, info)
        _write(out_dir / "b4_vokal_sonra.wav", y)
        rep["vocal"] = {"path": vocal, "before_cents": mean_abs_cents(vm, SR, vp), "after_cents": mean_abs_cents(y.mean(axis=1), SR, vp),
                        "before_ms": grid_dev_ms(vm, SR, bpm), "after_ms": grid_dev_ms(y.mean(axis=1), SR, bpm),
                        "points": len(pts), "ms": ms, "skipped": info["skipped"]}
    return rep


def report_dir() -> Path:
    from app import paths
    d = paths.DATA_DIR / "beat_verify"
    d.mkdir(parents=True, exist_ok=True)
    return d


def main(argv: list[str] | None = None) -> int:
    for _s in (sys.stdout, sys.stderr):   # Windows konsolu cp1254: rapordaki ok/ozel karakterler cokertmesin
        try:
            _s.reconfigure(errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="Kami Beat B4 Windows doğrulama (gerçek time_stretch)")
    ap.add_argument("--vocal", default="", help="Gerçek vokal WAV (isteğe bağlı)")
    ap.add_argument("--key", default="Am")
    ap.add_argument("--bpm", type=float, default=BPM)
    ap.add_argument("--out", default="", help="Rapor klasörü (varsayılan DATA_DIR/beat_verify)")
    a = ap.parse_args(argv)
    out = Path(a.out) if a.out else report_dir()
    out.mkdir(parents=True, exist_ok=True)
    rep = verify(out, a.vocal, a.key, a.bpm)
    (out / "b4_rapor.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(summarize(rep))
    if rep.get("skipped"):
        return 0
    bad = sum(len(r["problems"]) for r in rep["tune"] + rep["timing"]) + len((rep.get("style") or {}).get("problems") or [])
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
