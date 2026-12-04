"""Kami Beat B5a — Windows dogrulama araci (GERCEK miks + referans, gercek ffmpeg, kuruluysa gercek VST).

Calistirma (repo kokunden, Windows):
    .venv\\Scripts\\python.exe tools\\beat_verify_b5a.py --mix "D:\\miks.wav" --ref "D:\\referans.mp3"
    .venv\\Scripts\\python.exe tools\\beat_verify_b5a.py --pid <proje_id> --ref "D:\\referans.mp3"     # projeden
    .venv\\Scripts\\python.exe tools\\beat_verify_b5a.py                                              # sentetik

Yaptiklari:
  a) Referansa gore master (amount 100, platform seviyesi): 5 bant farki (beat_reference.band_profile) ONCE / SONRA.
     Olcut (EQ adimi, sinirlayici oncesi): en buyuk |fark| dusmeli; her bantta |fark| <= 2.0 dB (gercek muzikte
     bolumler degistigi icin bulutta sentetikte kullanilan 1.5'ten gevsek). Sinirlayici sonrasi fark ayrica
     raporlanir (after_final; vurus anlarindaki kisma tizi biraz dusurebilir — bilgi). Dinlemelik: ref_miks_once.wav / ref_master_sonra.wav / ref_referans.wav
     (ayni seviyeye esitli 20 sn).
  b) Her platform onayari (genel, spotify, apple, youtube, yuksek, ozel -16/-2): master'li dosya yazilir, ffmpeg
     ebur128 ile olculur. Olcut: |LUFS - hedef| <= 0.5, gercek tepe <= tavan + 0.1 (ffmpeg olceri numpy 4x'ten
     0.3-0.4 dB yuksek okuyabilir; render_mixdown bunu duzeltir — burada da ayni kural uygulanir).
  c) Ton modu (sicak / parlak / vurus + glue 50 + genislik 70): NaN yok, uzunluk ayni, LUFS hedefte.
  d) --pid verilirse: beat_exports ile tam / enstrumantal / akapella / canli / stem / kesit -> sure tutarliligi
     (alternatifler tam sarkiyla ayni uzunlukta), ayni kazanc (gain_db), stem toplami ~ master'siz miks
     (|fark| <= -60 dBFS RMS), kesit bar hizali ve istenen uzunlukta.
  e) Bus onayarlari (Kisa oda ... Slap): kurulu Supermassive / MDelay ile cozulur ve sentetik vokale bus olarak
     uygulanir (pedalboard varsa gercek VST): sessiz/NaN olmamali; motor (vst/builtin) raporlanir.
Cikti: %LOCALAPPDATA%\\Kami\\data\\beat_verify\\b5a\\b5a_rapor.json + kisa ozet; WAV'lar ayni klasorde.
Saf kisimlar tests/test_beat_b5a.py'de test edilir (tests icinde --quick ile sentetik calisma).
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
LIMITS = {"band_after_db": 2.0, "lufs_tol": 0.5, "tp_tol": 0.1, "stem_err_dbfs": -60.0}
PRESETS = [("genel", {}), ("spotify", {}), ("apple", {}), ("youtube", {}), ("yuksek", {}),
           ("ozel", {"target_lufs": -16.0, "ceiling_db": -2.0})]


# ======================= saf kisimlar =======================
def synth_mix(sec: float = 24.0, seed: int = 3):
    """Kick + bas + pad + hece benzeri vokal (sentetik 'sarki'); stereo."""
    import numpy as np
    rng = np.random.default_rng(seed)
    n = int(sec * SR)
    t = np.arange(n) / SR
    out = np.zeros((n, 2))
    beat = 0.5
    kl = int(0.25 * SR)
    kt = np.arange(kl) / SR
    kick = np.sin(2 * np.pi * (45 + 70 * np.exp(-kt * 30)) * kt) * np.exp(-kt * 12) * 0.6
    for b in range(int(sec / beat)):
        s = int(b * beat * SR)
        e = min(n, s + kl)
        out[s:e] += kick[:e - s, None]
        if b % 2:
            sl = min(n - s, int(0.15 * SR))
            sn = rng.standard_normal(sl) * np.exp(-np.arange(sl) / SR * 25) * 0.2
            out[s:s + sl, 0] += sn
            out[s:s + sl, 1] += sn * 0.8
    out[:, 0] += 0.12 * np.sin(2 * np.pi * 55 * t) + 0.04 * np.sin(2 * np.pi * 220 * t)
    out[:, 1] += 0.12 * np.sin(2 * np.pi * 55 * t) + 0.04 * np.sin(2 * np.pi * 277 * t)
    syl = np.zeros(n)
    for k in range(int(sec / 0.25)):
        s = int(k * 0.25 * SR)
        L = int(0.18 * SR)
        if s + L > n or k % 8 == 7:
            continue
        tt = np.arange(L) / SR
        f0 = 180 + 40 * ((k * 7) % 5)
        syl[s:s + L] += sum((0.5 / h) * np.sin(2 * np.pi * f0 * h * tt) for h in range(1, 8)) * np.hanning(L) * 0.3
    out += syl[:, None]
    return (out / np.max(np.abs(out)) * 0.7).astype("float32")


def synth_ref(mix, seed: int = 4):
    """Referans: bas +5 dB, ust orta +2 dB, tiz +3 dB (parlak, dolu), ~-9 LUFS (tepe 0.95'i asarsa kisilir)."""
    import numpy as np
    from app.core import beat_analysis as ba
    X = np.fft.rfft(mix, axis=0)
    f = np.fft.rfftfreq(len(mix), 1 / SR)
    g = np.where(f < 200, 10 ** (5 / 20), 1.0) * np.where((f > 2000) & (f < 6000), 10 ** (2 / 20), 1.0) * \
        np.where(f > 8000, 10 ** (3 / 20), 1.0)
    y = np.fft.irfft(X * g[:, None], len(mix), axis=0).astype("float32")
    lu = ba.loudness(y)["integrated"] or -20.0
    y = y * 10 ** ((-9.0 - lu) / 20)
    pk = float(np.max(np.abs(y)))
    return (y * (0.95 / pk if pk > 0.95 else 1.0)).astype("float32")      # dosyaya yazarken kirpilmasin


def band_diffs(ref_bands: dict, x) -> dict[str, float]:
    from app.core import beat_reference as br
    b = br.band_profile(x, SR)
    return {k: round(float(ref_bands[k]) - float(b[k]), 2) for k in ref_bands}


def check_platform(lufs: float | None, tp: float | None, target: float, ceiling: float) -> list[str]:
    p = []
    if lufs is None or abs(lufs - target) > LIMITS["lufs_tol"]:
        p.append(f"LUFS {lufs} hedef {target} (±{LIMITS['lufs_tol']})")
    if tp is None or tp > ceiling + LIMITS["tp_tol"]:
        p.append(f"gerçek tepe {tp} > tavan {ceiling}")
    return p


def check_ref(before: dict[str, float], after: dict[str, float]) -> list[str]:
    p = []
    if max(abs(v) for v in after.values()) >= max(abs(v) for v in before.values()):
        p.append("bant farkı azalmadı")
    for k, v in after.items():
        if abs(v) > LIMITS["band_after_db"]:
            p.append(f"{k} bandında fark {v:+.1f} dB > {LIMITS['band_after_db']}")
    return p


# ======================= dogrulama =======================
def _measure_file(path: str) -> dict[str, Any]:
    from app.core import beat_studio as bs
    m = bs.measure_lufs(path)
    return {"lufs": m.get("lufs"), "tp": m.get("peak_db"), "approx": m.get("approx", True), "lra": m.get("lra")}


def _write_master(out: Path, name: str, x, ceiling: float) -> dict[str, Any]:
    """render_mixdown ile ayni kural: ffmpeg olceri tavani asarsa fark kadar kis."""
    import numpy as np
    from app.core import beat_studio as bs
    p = out / name
    bs._write_wav_np(str(p), x, SR)
    m = _measure_file(str(p))
    if not m["approx"] and isinstance(m["tp"], (int, float)) and m["tp"] > ceiling + 0.02:
        x = x * np.float32(10.0 ** ((ceiling - 0.05 - float(m["tp"])) / 20.0))
        bs._write_wav_np(str(p), x, SR)
        m = _measure_file(str(p))
    m["path"] = str(p)
    return m


def verify(out: Path, mix_path: str = "", ref_path: str = "", pid: str = "", quick: bool = False) -> dict[str, Any]:
    import numpy as np
    from app.core import beat_analysis as ba, beat_fx, beat_master as bm, beat_studio as bs
    t0 = time.time()
    rep: dict[str, Any] = {"t": time.strftime("%Y-%m-%d %H:%M:%S"), "fx": beat_fx.available(), "source": "", "problems": []}
    proj = None
    if pid:
        ld = bs.load_project(pid)
        if not ld.get("ok"):
            rep["problems"].append(f"proje açılamadı: {ld.get('error')}")
            return rep
        proj = ld["project"]
        mix = bs.mix_array(proj, SR)
        rep["source"] = f"proje {proj.get('name')} ({pid})"
    elif mix_path:
        mix, _ = bs._read_audio_np(mix_path, SR)
        rep["source"] = mix_path
    else:
        mix = synth_mix(12.0 if quick else 24.0)
        rep["source"] = "sentetik"
    if mix is None or not len(mix):
        rep["problems"].append("miks boş")
        return rep
    if ref_path:
        rp = ref_path
    else:
        rp = str(out / "sentetik_referans.wav")
        bs._write_wav_np(rp, synth_ref(mix), SR)
    rep["reference"] = rp

    # a) referansa gore
    ra = bm.ref_analysis(rp)
    cfg = {"preset": "spotify", "mode": "reference", "ref_path": rp, "amount": 100}
    mst, pl = bm.process(mix, cfg, proj)
    before = band_diffs(ra["bands"], mix)
    after = band_diffs(ra["bands"], bm.color(mix, pl))      # olcut: EQ adiminin kendisi (sinirlayici oncesi)
    final = band_diffs(ra["bands"], mst)                   # bilgi: seviye + sinirlayici sonrasi (vurus anlarinda kisma)
    a = {"before": before, "after": after, "after_final": final, "stages": pl["stages"], "problems": check_ref(before, after)}
    if not quick:
        r = bm.report(mst, SR, cfg, pl)
        a["report"] = {k: r[k] for k in ("lufs", "true_peak_db", "lra", "plr")}
        a["platforms"] = [p["text"] for p in r["platforms"]]
        w = bm.loudest_window(mst, 20.0)
        sl = slice(int(w * SR), int((w + 20.0) * SR))
        lm = ba.loudness(mst)["integrated"] or -14.0
        for nm, x in (("ref_miks_once.wav", mix), ("ref_master_sonra.wav", mst)):
            lx = ba.loudness(x)["integrated"] or lm
            seg = x[sl] * np.float32(10 ** ((lm - lx) / 20))
            bs._write_wav_np(str(out / nm), seg / max(1.0, float(np.max(np.abs(seg))) / 0.98), SR)
        ref, _ = bs._read_audio_np(rp, SR)
        lr = ba.loudness(ref)["integrated"] or lm
        rw = bm.loudest_window(ref, 20.0)
        seg = ref[int(rw * SR):int((rw + 20) * SR)] * np.float32(10 ** ((lm - lr) / 20))
        bs._write_wav_np(str(out / "ref_referans.wav"), seg / max(1.0, float(np.max(np.abs(seg))) / 0.98), SR)
    rep["reference_match"] = a

    # b) platform hedefleri
    plats = []
    for preset, extra in (PRESETS[:3] if quick else PRESETS):
        c = bm.normalize({"preset": preset, **extra})
        y, p2 = bm.process(mix, c, proj)
        m = _write_master(out, f"platform_{preset}.wav", y, c["ceiling_db"])
        if m["approx"]:
            m["lufs"], m["tp"] = ba.loudness(y)["integrated"], round(ba.true_peak_db(y), 2)
        plats.append({"preset": preset, "target": c["target_lufs"], "ceiling": c["ceiling_db"], "lufs": m["lufs"],
                      "tp": m["tp"], "lra": m.get("lra"), "measured_by": "numpy" if m["approx"] else "ffmpeg ebur128",
                      "limiter": p2.get("lim"), "problems": check_platform(m["lufs"], m["tp"], c["target_lufs"], c["ceiling_db"])})
        if quick:
            Path(m["path"]).unlink(missing_ok=True)
    rep["platforms"] = plats

    # c) ton modu
    tones = []
    for tone in (("sicak",) if quick else ("sicak", "parlak", "vurus")):
        c = {"mode": "style", "tone": tone, "glue": 50, "width": 70}
        y, p3 = bm.process(mix, c, proj)
        prob = []
        if not np.all(np.isfinite(y)):
            prob.append("NaN/inf")
        if len(y) != len(mix):
            prob.append("uzunluk değişti")
        lu = ba.loudness(y)["integrated"]
        if lu is None or abs(lu + 14.0) > LIMITS["lufs_tol"]:
            prob.append(f"LUFS {lu}")
        tones.append({"tone": tone, "stages": p3["stages"], "glue_engine": "pedalboard" if beat_fx.pedalboard_module() else "numpy",
                      "lufs": lu, "problems": prob})
    rep["tones"] = tones

    # d) ciktilar (projeden)
    if proj is not None:
        rep["exports"] = verify_exports(proj, out)

    # e) bus onayarlari
    rep["bus_presets"] = verify_bus_presets(quick)
    rep["elapsed"] = round(time.time() - t0, 1)
    return rep


def verify_exports(proj: dict[str, Any], out: Path) -> dict[str, Any]:
    import numpy as np
    from app.core import beat_exports as bx, beat_studio as bs
    d = out / "ciktilar"
    r = bx.run(proj, {"kinds": ["full", "instrumental", "acapella", "live", "stems", "clip"], "folder": str(d),
                      "clip": {"length": 30, "format": "wav24"}})
    res: dict[str, Any] = {"ok": r.get("ok"), "problems": [], "files": []}
    if not r.get("ok"):
        res["problems"].append(str(r.get("error")))
        return res
    files = r["files"]
    res["files"] = [{k: f.get(k) for k in ("name", "lufs", "peak_db", "duration", "gain_db", "start", "why")} for f in files]
    full = next((f for f in files if f["kind"] == "full"), None)
    for f in files:
        if f["kind"] in ("instrumental", "acapella", "live") and full and abs(f["duration"] - full["duration"]) > 1e-3:
            res["problems"].append(f"{f['name']} süresi farklı")
        if f["kind"] in ("full", "instrumental", "acapella", "live") and f.get("peak_db") is not None and f["peak_db"] > -0.9:
            res["problems"].append(f"{f['name']} tepe {f['peak_db']}")
    gains = {f["gain_db"] for f in files if f["kind"] in ("full", "instrumental", "acapella", "live")}
    if len(gains) > 1:
        res["problems"].append(f"alternatif sürümlerin kazancı farklı: {gains}")
    stems = [f for f in files if f["kind"] == "stem"]
    if stems:
        arrs = [bs._read_audio_np(f["path"], SR)[0] for f in stems]
        n = min(len(a) for a in arrs)
        tot = np.sum([a[:n] for a in arrs], axis=0) / (10 ** (stems[0]["scale_db"] / 20))
        mix = bs.mix_array(bx.variant(proj, "full"), SR)
        m = min(n, len(mix))
        err = 20 * math.log10(float(np.sqrt(np.mean((tot[:m] - mix[:m]) ** 2))) + 1e-12)
        res["stem_sum_err_dbfs"] = round(err, 1)
        if err > LIMITS["stem_err_dbfs"]:
            res["problems"].append(f"stem toplamı miksten sapıyor ({err:.1f} dBFS)")
    clip = next((f for f in files if f["kind"] == "clip"), None)
    if clip:
        bar = 240.0 / float(proj.get("bpm") or 120.0)
        if abs(clip["start"] / bar - round(clip["start"] / bar)) > 1e-6:
            res["problems"].append("kesit bar'a hizalı değil")
        if clip["duration"] > 30.0 + 1e-3:
            res["problems"].append("kesit uzun")
    return res


def verify_bus_presets(quick: bool = False) -> list[dict[str, Any]]:
    import numpy as np
    from app.core import beat_mixbus as mb, beat_studio as bs
    try:
        plugins = bs.scan_vst3().get("plugins") or []
    except Exception:
        plugins = []
    n = int(2.0 * SR)
    x = np.zeros((n, 2), dtype="float32")
    t = np.arange(int(0.2 * SR)) / SR
    x[:len(t)] = (np.sin(2 * np.pi * 220 * t) * np.hanning(len(t)) * 0.5)[:, None]
    out = []
    for p in mb.BUS_PRESETS[:2] if quick else mb.BUS_PRESETS:
        r = mb.bus_preset_fx(p["id"], plugins, 120.0)
        info: dict[str, Any] = {}
        y = mb.process_bus(x, SR, {"id": "t", "fx": r["fx"], "volume_db": 0.0}, 120.0, info)
        tail = float(np.sqrt(np.mean(y[int(0.3 * SR):] ** 2)))
        prob = []
        if not np.all(np.isfinite(y)):
            prob.append("NaN/inf")
        if tail < 1e-5:
            prob.append("kuyruk yok (efekt duyulmadı)")
        row = {"preset": p["name"], "engine": r["engine"], "plugins": [f.get("name") for f in r["fx"]],
               "skipped": info.get("skipped") or [], "tail_db": round(20 * math.log10(tail + 1e-12), 1), "problems": prob}
        if p["kind"] == "bus_delay":
            # 01.12: yalniz "kuyruk var mi" yetmedi (MDelay her ikinci renderda sessiz / yanki yanlis yerde) ->
            # darbe ile ilk yanki zamani beklenen nota suresinde mi, ard arda iki render ayni mi
            from app.core import beat_vstmap as vm
            want = vm.note_ms(120.0, str(p["args"].get("sync") or "1/4"))
            imp = np.zeros((n, 2), dtype="float32")
            imp[int(0.1 * SR)] = 0.8
            got = []
            for _ in range(2):
                yi = mb.process_bus(imp, SR, {"id": "t", "fx": r["fx"], "volume_db": 0.0}, 120.0, {})
                e = np.abs(yi).max(axis=1)
                e[:int(0.1 * SR) + int(0.01 * SR)] = 0.0
                got.append(round((int(np.argmax(e > 0.3 * float(e.max()))) - int(0.1 * SR)) / SR * 1000.0, 1) if e.max() > 0 else None)
            row["echo_ms"], row["echo_want_ms"] = got, want
            if any(g is None or abs(g - want) > 3.0 for g in got):
                prob.append(f"ilk yankı {got} ms, beklenen {want} ms")
        out.append(row)
    return out


def problems_of(rep: dict[str, Any]) -> list[str]:
    out = list(rep.get("problems") or [])
    out += [f"referans: {p}" for p in (rep.get("reference_match") or {}).get("problems") or []]
    out += [f"{x['preset']}: {p}" for x in rep.get("platforms") or [] for p in x["problems"]]
    out += [f"ton {x['tone']}: {p}" for x in rep.get("tones") or [] for p in x["problems"]]
    out += [f"çıktı: {p}" for p in (rep.get("exports") or {}).get("problems") or []]
    out += [f"bus {x['preset']}: {p}" for x in rep.get("bus_presets") or [] for p in x["problems"]]
    return out


def summarize(rep: dict[str, Any]) -> str:
    L = [f"Kami Beat B5a doğrulama — kaynak: {rep.get('source')} · pedalboard: {(rep.get('fx') or {}).get('pedalboard')}"]
    a = rep.get("reference_match") or {}
    if a:
        L.append("Referansa göre (bant farkı önce → EQ sonrası [master sonrası]): " + ", ".join(
            f"{k} {a['before'][k]:+.1f}→{a['after'][k]:+.1f} [{a['after_final'][k]:+.1f}]" for k in a["before"]))
    for p in rep.get("platforms") or []:
        L.append(f"  {p['preset']:8s} hedef {p['target']:6.1f} → {p['lufs']} LUFS, tepe {p['tp']} (tavan {p['ceiling']}) [{p['measured_by']}]")
    for b in rep.get("bus_presets") or []:
        L.append(f"  bus {b['preset']}: {b['engine']} {b['plugins']} kuyruk {b['tail_db']} dB"
                 + (f" · ilk yankı {b['echo_ms']} ms (beklenen {b['echo_want_ms']})" if b.get("echo_ms") else "")
                 + ("" if not b["problems"] else " · " + "; ".join(b["problems"])))
    ex = rep.get("exports")
    if ex:
        L.append(f"Çıktılar: {len(ex.get('files') or [])} dosya, stem toplam hatası {ex.get('stem_sum_err_dbfs')} dBFS")
    pr = problems_of(rep)
    L.append("SORUN YOK" if not pr else "SORUNLAR:\n  - " + "\n  - ".join(pr))
    return "\n".join(L)


def report_dir() -> Path:
    from app import paths
    d = paths.DATA_DIR / "beat_verify" / "b5a"
    d.mkdir(parents=True, exist_ok=True)
    return d


def main(argv: list[str] | None = None) -> int:
    for _s in (sys.stdout, sys.stderr):   # Windows konsolu cp1254: rapordaki ok/ozel karakterler cokertmesin
        try:
            _s.reconfigure(errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="Kami Beat B5a Windows doğrulama (master + çıktılar + bus önayarları)")
    ap.add_argument("--mix", default="", help="Gerçek miks WAV/MP3 (master'sız)")
    ap.add_argument("--pid", default="", help="Kami Beat proje kimliği (çıktılar da denenir)")
    ap.add_argument("--ref", default="", help="Referans şarkı (yoksa sentetik)")
    ap.add_argument("--out", default="", help="Rapor klasörü (varsayılan DATA_DIR/beat_verify/b5a)")
    ap.add_argument("--quick", action="store_true", help="Kısa sentetik çalışma (testler için)")
    a = ap.parse_args(argv)
    out = Path(a.out) if a.out else report_dir()
    out.mkdir(parents=True, exist_ok=True)
    rep = verify(out, a.mix, a.ref, a.pid, a.quick)
    (out / "b5a_rapor.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(summarize(rep))
    return 1 if problems_of(rep) else 0


if __name__ == "__main__":
    raise SystemExit(main())
