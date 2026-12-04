"""Kami Beat B5b — Windows dogrulama araci ("Bu sarkidaki vokal gibi" + surum gecmisi + bulut yedegi).

Calistirma (repo kokunden, Windows):
    .venv\\Scripts\\python.exe tools\\beat_verify_b5b.py --ref "D:\\modern_sarki.mp3" --pid <proje_id>
    .venv\\Scripts\\python.exe tools\\beat_verify_b5b.py --ref "D:\\modern_sarki.mp3" --pid <proje_id> --force-sep
    .venv\\Scripts\\python.exe tools\\beat_verify_b5b.py --quick          # sentetik (UVR'siz kaba tahmin yolu)

Proje dosyalarina ve gercek Drive klasorune YAZMAZ: proje JSON'u okunur (load_project degil; goc kaydi olmasin) ve
gecici veri klasorune (<out>/_gecici_veri) kopyalanir; surum ve bulut adimlari orada calisir. Bulut klasoru
varsayilan <out>/_bulut (gecici); --cloud-dir yalniz acikca verilirse kullanilir. Tek kalici yazim: vokal ayirma
onbellegi (DATA_DIR/beat_vocalref/<sha1>/; UVR modelleri DATA_DIR'de oldugu icin ayirma gercek veri klasoruyle
calisir) — proje degil.

Yaptiklari ve olcutler:
  a) UVR ayirma: sure (sn), cikan stem'ler; --force-sep onbellegi atlar. UVR kurulu degilse not + kaba tahmin.
  b) Parmak izi + zincir: referans / kuru vokal / mevcut zincir; onerilen zincirden (pedalboard varsa GERCEK
     VST'lerle, tek render yolu) gecirilip yeniden olculur. Olcut: toplam uzaklik belirgin azalmali (sonra <
     once - 0.05); ana olcutlerden (ton, parlaklik, yogunluk, yanki) uzaklasan varsa SORUN.
     Dinlemelik: vref_once.wav / vref_sonra.wav / vref_referans_vokal.wav (-18 LUFS esit).
  c) Surum turu (gecici kopya): kaydet -> zinciri uygula -> kaydet -> fark ozeti bos olmamali -> dinle (A/B,
     sure) -> geri don (icerik ilk surumle birebir) -> 'yeni proje' kopyasi acilmali.
  d) Bulut: paket (manifest + sha1), ikinci yedekte hicbir ses tekrar kopyalanmamali (artimli), geri yukleme baska
     kokte tum sesleri sha1 dogrulamasiyla baglamali, pakette gizli dosya (settings.json / .bin) olmamali.
Cikti: <out>/b5b_rapor.json + WAV'lar; cikis kodu 0 = sorun yok."""
from __future__ import annotations

import argparse
import copy
import json
import math
import os
import shutil
import sys
import time
import zipfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SR = 48000
MAIN_METRICS = ("tone", "bright_db", "dyn_db", "rev_tail_db")


# ======================= saf kisimlar =======================
def synth_vocal(sec: float = 16.0, seed: int = 5):
    """Formantli testere hece dizisi (tests/beat_vocal_synth ile ayni fikir, kisaltilmis)."""
    import numpy as np
    rng = np.random.default_rng(seed)
    n = int(sec * SR)
    f0 = np.zeros(n)
    amp = np.zeros(n)
    t = 0.25
    k = 0
    while t < sec - 0.5:
        d = float(rng.uniform(0.16, 0.38))
        gap = float(rng.choice([0.06, 0.1, 0.55, 0.7])) if k % 3 == 2 else float(rng.uniform(0.04, 0.12))
        i0, i1 = int(t * SR), int(min(sec, t + d) * SR)
        tt = np.arange(i1 - i0) / SR
        m = 50 + [0, 2, 3, 5, 7, 8, 10][int(rng.integers(0, 7))] + 0.3 * np.sin(2 * np.pi * 5.5 * tt) \
            + float(rng.normal(0, 0.25))
        f0[i0:i1] = 440.0 * 2 ** ((m - 69) / 12)
        e = np.clip(np.minimum(1, tt / 0.015) * np.minimum(1, (tt[-1] - tt) / 0.03 + 1e-9), 0, 1)
        amp[i0:i1] = 10 ** (float(rng.uniform(-4, 4)) / 20) * e
        t += d + gap
        k += 1
    ph = 2 * np.pi * np.cumsum(f0) / SR
    saw = sum(np.where(f0 * h < SR * 0.45, np.sin(h * ph) / h, 0.0) for h in range(1, 30))
    X = np.fft.rfft(saw * amp)
    f = np.fft.rfftfreq(n, 1 / SR)
    H = 0.15 + np.exp(-0.5 * ((f - 700) / 120) ** 2) + 0.7 * np.exp(-0.5 * ((f - 1200) / 150) ** 2) \
        + 0.45 * np.exp(-0.5 * ((f - 2600) / 220) ** 2)
    v = np.fft.irfft(X * H, n)
    v = v / np.max(np.abs(v)) * 0.5 + 1e-4 * rng.standard_normal(n)
    return v.astype("float32")


def synth_reference(x):
    """Kuru vokal -> parlak + sikistirilmis + yankili + 1/8 noktali delay'li 'referans sarki' (vokal + gurultu)."""
    import numpy as np
    from app.core import beat_vocalref as V
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1 / SR)
    y = np.fft.irfft(X * 10 ** (6 / 20 / (1 + (4000 / np.maximum(f, 1)) ** 2)), len(x))
    y, _ = V.sim_compressor(np.stack([y, y], 1).astype("float32"), SR, -26.0, 8.0, 3.0, 60.0)
    y = y[:, 0] / np.max(np.abs(y)) * 0.5
    rng = np.random.default_rng(9)
    L = int(1.2 * SR)
    ir = rng.standard_normal(L) * 10 ** (-3 * np.arange(L) / SR / 1.0)
    ir[: int(0.01 * SR)] = 0
    ir /= np.sqrt(np.sum(ir ** 2))
    nf = 1 << (len(y) + L).bit_length()
    y = y + np.fft.irfft(np.fft.rfft(y, nf) * np.fft.rfft(ir, nf), nf)[: len(y)] * 10 ** (-10 / 20)
    d = int(0.375 * SR)
    w = np.zeros(len(y))
    for k in range(1, 5):
        w[k * d:] += y[: len(y) - k * d] * 10 ** (-12 / 20) * 0.3 ** (k - 1)
    return (y + w + 0.002 * rng.standard_normal(len(y))).astype("float32")


def check_vocal_like(before: dict[str, float], after: dict[str, float]) -> list[str]:
    """Olcut: toplam uzaklik azalmali; ana olcutlerden belirgin uzaklasan olmamali."""
    from app.core import beat_vocalref as V
    out = []
    tb, ta = V.total_distance(before), V.total_distance(after)
    if not ta < tb - 0.05:
        out.append(f"toplam uzaklık azalmadı ({tb:.2f} → {ta:.2f})")
    for k in MAIN_METRICS:
        if k in before and k in after and after[k] > before[k] + 0.3:
            out.append(f"{k}: referanstan uzaklaştı ({before[k]:.2f} → {after[k]:.2f})")
    return out


def pack_secret_names(names: list[str]) -> list[str]:
    bad = []
    for n in names:
        low = n.lower()
        if low.endswith((".bin", ".key", ".dpapi")) or os.path.basename(low) in ("settings.json", "credentials.json") \
                or "token" in os.path.basename(low):
            bad.append(n)
    return bad


# ======================= dogrulama =======================
def _read_project_json(pid: str) -> dict[str, Any]:
    from app.core import beat_studio
    fp = beat_studio._proj_file(pid)
    if not fp.is_file():
        raise SystemExit(f"Proje bulunamadı: {pid}")
    return json.loads(fp.read_text("utf-8"))


def verify(out: Path, ref: str = "", pid: str = "", track: str = "vocal1", cloud_dir: str = "", amount: float = 100.0,
           force_sep: bool = False, quick: bool = False) -> dict[str, Any]:
    import numpy as np
    from app import paths
    from app.core import beat_cloud, beat_fx, beat_studio, beat_versions as BV, beat_vocalref as V, beat_vstmap
    rep: dict[str, Any] = {"problems": [], "notes": [], "fx": {"pedalboard": beat_fx.pedalboard_module() is not None},
                           "uvr": V.uvr_status()}
    real = paths.DATA_DIR
    synth_dir = out / "_sentetik"
    tmp = out / "_gecici_veri"
    shutil.rmtree(tmp, ignore_errors=True)
    proj = None
    if pid:
        proj = _read_project_json(pid)
        rep["source"] = f"proje {proj.get('name')} ({pid})"
    if not ref:
        synth_dir.mkdir(parents=True, exist_ok=True)
        x = synth_vocal(10.0 if quick else 20.0)
        ref = str(synth_dir / "sentetik_referans.wav")
        beat_studio._write_wav_np(ref, np.stack([synth_reference(x)] * 2, 1), SR)
        if proj is None:
            vp = str(synth_dir / "sentetik_vokal.wav")
            beat_studio._write_wav_np(vp, np.stack([x, x], 1), SR)
            rep["source"] = "sentetik"
            proj = {"_synthetic_vocal": vp}
    rep["ref"] = ref
    # a) ayirma (gercek veri klasoru: UVR modelleri orada)
    t0 = time.time()
    sep = V.separate(ref, lambda f, s: None, None, force=force_sep)
    rep["separation"] = {"ok": bool(sep.get("ok")), "cached": bool(sep.get("cached")), "sec": round(time.time() - t0, 1),
                         "uvr_sec": sep.get("sec"), "vocals": sep.get("vocals"), "error": sep.get("error")}
    if not sep.get("ok") and rep["uvr"]["installed"]:
        rep["problems"].append(f"UVR ayırma başarısız: {sep.get('error')}")
    if not rep["uvr"]["installed"]:
        rep["notes"].append("UVR kurulu değil: kaba tahmin (tam miks) yolu denendi.")
    try:
        tmp.mkdir(parents=True)
        if sep.get("sha"):
            src = real / "beat_vocalref" / sep["sha"]
            if src.is_dir():
                shutil.copytree(src, tmp / "beat_vocalref" / sep["sha"])
        paths.DATA_DIR = tmp
        if "_synthetic_vocal" in proj:
            p = beat_studio.create_project("Doğrulama (sentetik)")["project"]
            p["bpm"] = 120.0
            for t in p["tracks"]:
                t["fx"] = []
            beat_studio.save_project(p)
            beat_studio.add_take_to_track(p["id"], "vocal1", proj["_synthetic_vocal"], start=0.0)
            proj = beat_studio.load_project(p["id"])["project"]
        else:
            proj = copy.deepcopy(proj)
            proj.pop("rev", None)
            beat_studio.save_project(proj)
            proj = beat_studio.load_project(proj["id"])["project"]
        tpid = proj["id"]
        tr = next((t for t in proj["tracks"] if t.get("id") == track), None)
        if tr is None:
            rep["problems"].append(f"kanal yok: {track}")
            return rep
        # b) parmak izi + zincir + dogrulama
        plugins = [] if quick else (beat_studio.scan_vst3().get("plugins") or [])
        lvl = beat_studio.track_level(tr)
        lvl = lvl if lvl.get("ok") else None
        t1 = time.time()
        res = V.analyze(proj, track, ref, amount, plugins, True, lvl, beat_vstmap.project_key(proj))
        rep["analyze_sec"] = round(time.time() - t1, 1)
        if not res.get("ok"):
            rep["problems"].append(f"analiz: {res.get('error')}")
            return rep
        plan = res["plan"]
        rep["vocal_like"] = {"mode": res["mode"], "reliable": res["reliable"], "engine": plan["engine"],
                             "compare": res["compare"]["lines"], "before": plan["before"], "after": plan["after"],
                             "total_before": plan["report"]["total_before"], "total_after": plan["report"]["total_after"],
                             "report": plan["report"]["lines"], "rounds": plan["rounds"],
                             "chain": [f.get("name") or f.get("type") for f in plan["fx"]], "sends": plan["sends"],
                             "bus": {k: v["name"] for k, v in (plan.get("bus") or {}).items()},
                             "targets": {k: v for k, v in plan["targets"].items() if k != "eq_curve"},
                             "eq_curve": plan["targets"].get("eq_curve"), "vst": f"{plan['vst_installed']}/{plan['vst_total']}"}
        rep["problems"] += [f"vokal gibi: {p}" for p in check_vocal_like(plan["before"], plan["after"])]
        pv = V.previews(res, proj, 12.0 if quick else 20.0)
        if pv.get("ok"):
            for k, nm in (("before", "vref_once.wav"), ("after", "vref_sonra.wav"), ("ref", "vref_referans_vokal.wav")):
                shutil.copyfile(pv[k], out / nm)
        else:
            rep["problems"].append(f"önizleme: {pv.get('error')}")
        # c) surum turu
        v1 = BV.save(tpid, "Doğrulama v1")["version"]
        p2 = beat_studio.load_project(tpid)["project"]
        sv = V.save_preset(res)
        V.apply_plan(p2, track, res, (sv.get("preset") or {}).get("id", ""), True, False)
        beat_studio.save_project(p2)
        BV.save(tpid, "Doğrulama v2")
        d = BV.compare(tpid, v1["id"], "current")
        t2 = time.time()
        ls = BV.listen(tpid, v1["id"], 0.0, 10.0 if quick else 20.0)
        vr = {"diff": d.get("lines"), "listen_sec": round(time.time() - t2, 1), "listen_ok": bool(ls.get("ok"))}
        if not d.get("ok") or d.get("same"):
            rep["problems"].append("sürüm: fark özeti boş")
        if not ls.get("ok"):
            rep["problems"].append(f"sürüm dinle: {ls.get('error')}")
        r = BV.restore(tpid, v1["id"])
        cur = beat_studio.load_project(tpid)["project"]
        same = BV.content_hash(cur) == BV.content_hash(dict(BV.load_version(tpid, v1["id"]), id=tpid))
        vr["restore_ok"] = bool(r.get("ok")) and same
        if not vr["restore_ok"]:
            rep["problems"].append("sürüm: geri dönünce içerik ilk sürümle aynı değil")
        cp = BV.copy_as_new(tpid, v1["id"])
        vr["copy_ok"] = bool(cp.get("ok")) and beat_studio.load_project(cp.get("pid", "")).get("ok", False)
        if not vr["copy_ok"]:
            rep["problems"].append("sürüm: yeni proje kopyası açılamadı")
        rep["versions"] = vr
        # d) bulut
        cdir = Path(cloud_dir) if cloud_dir else out / "_bulut"
        cdir.mkdir(parents=True, exist_ok=True)
        t3 = time.time()
        b1 = beat_cloud.backup_now(tpid, str(cdir), keep=10)
        s1 = time.time() - t3
        time.sleep(1.1)
        t4 = time.time()
        b2 = beat_cloud.backup_now(tpid, str(cdir), keep=10)
        s2 = time.time() - t4
        cl: dict[str, Any] = {"first": {k: b1.get(k) for k in ("ok", "path", "files", "assets_new", "bytes_copied")},
                              "second": {k: b2.get(k) for k in ("ok", "assets_new", "assets_reused", "bytes_copied")},
                              "first_sec": round(s1, 2), "second_sec": round(s2, 2)}
        if not (b1.get("ok") and b2.get("ok")):
            rep["problems"].append(f"bulut: yedek alınamadı ({b1.get('error') or b2.get('error')})")
        else:
            if b2["assets_new"] != 0:
                rep["problems"].append("bulut: ikinci yedekte sesler yeniden kopyalandı (artımlı değil)")
            with zipfile.ZipFile(b2["path"]) as z:
                names = z.namelist()
            bad = pack_secret_names(names)
            if bad:
                rep["problems"].append(f"bulut: pakette gizli dosya: {bad}")
            rr = beat_cloud.restore(b2["path"], "new")
            cl["restore"] = {k: rr.get(k) for k in ("ok", "pid", "files", "missing", "versions", "dir")}
            if not rr.get("ok") or rr.get("missing"):
                rep["problems"].append(f"bulut: geri yükleme eksik ({rr.get('error') or rr.get('missing')})")
            else:
                np_ = beat_studio.load_project(rr["pid"])["project"]
                bad_paths = [c["path"] for t in np_["tracks"] for c in t.get("clips") or []
                             if not os.path.isfile(c["path"]) or not str(c["path"]).startswith(str(rr["dir"]))]
                if bad_paths:
                    rep["problems"].append(f"bulut: geri yüklenen projede yanlış bağlanan yol: {bad_paths[:2]}")
        rep["cloud"] = cl
    finally:
        paths.DATA_DIR = real
        shutil.rmtree(tmp, ignore_errors=True)
        if not cloud_dir:
            shutil.rmtree(out / "_bulut", ignore_errors=True)
    return rep


def problems_of(rep: dict[str, Any]) -> list[str]:
    return list(rep.get("problems") or [])


def summarize(rep: dict[str, Any]) -> str:
    L = [f"Kami Beat B5b doğrulama — kaynak: {rep.get('source')} · pedalboard: {rep['fx']['pedalboard']} · "
         f"UVR: {'kurulu' if rep['uvr']['installed'] else 'yok'}"]
    s = rep.get("separation") or {}
    L.append(f"Ayırma: {'tamam' if s.get('ok') else 'yok/başarısız'}{' (önbellek)' if s.get('cached') else ''} · "
             f"{s.get('sec')} sn" + (f" (UVR {s.get('uvr_sec')} sn)" if s.get("uvr_sec") else ""))
    v = rep.get("vocal_like")
    if v:
        L.append(f"Vokal gibi [{v['mode']}, {v['engine']}, eklenti {v['vst']}]: toplam uzaklık {v['total_before']:.2f} → "
                 f"{v['total_after']:.2f} · analiz {rep.get('analyze_sec')} sn")
        L += ["  " + x for x in v["compare"][:5]]
        L += ["  ✓ " + x for x in v["report"][1:7]]
        L.append(f"  zincir: {' → '.join(str(c) for c in v['chain'])} · send {v['sends']} · bus {v['bus']}")
    vr = rep.get("versions")
    if vr:
        L.append(f"Sürümler: fark {len(vr.get('diff') or [])} satır · dinle {vr['listen_sec']} sn · geri dön "
                 f"{'tamam' if vr['restore_ok'] else 'HATA'} · kopya {'tamam' if vr['copy_ok'] else 'HATA'}")
    cl = rep.get("cloud")
    if cl:
        L.append(f"Bulut: 1. yedek {cl['first'].get('files')} ses / {cl['first_sec']} sn, 2. yedek yeni ses "
                 f"{cl['second'].get('assets_new')} ({cl['second_sec']} sn) · geri yükleme "
                 f"{'tamam' if (cl.get('restore') or {}).get('ok') else '—'}")
    for n in rep.get("notes") or []:
        L.append("Not: " + n)
    pr = problems_of(rep)
    L.append("SORUN YOK" if not pr else "SORUNLAR:\n  - " + "\n  - ".join(pr))
    return "\n".join(L)


def report_dir() -> Path:
    from app import paths
    d = paths.DATA_DIR / "beat_verify" / "b5b"
    d.mkdir(parents=True, exist_ok=True)
    return d


def main(argv: list[str] | None = None) -> int:
    for _s in (sys.stdout, sys.stderr):   # Windows konsolu cp1254: rapordaki ok/ozel karakterler cokertmesin
        try:
            _s.reconfigure(errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="Kami Beat B5b Windows doğrulama (vokal gibi + sürümler + bulut yedeği)")
    ap.add_argument("--ref", default="", help="Referans şarkı (modern, iyi mixlenmiş; yoksa sentetik)")
    ap.add_argument("--pid", default="", help="Kami Beat proje kimliği (yalnız okunur; işlemler geçici kopyada)")
    ap.add_argument("--track", default="vocal1", help="Kanal kimliği (varsayılan vocal1)")
    ap.add_argument("--amount", type=float, default=100.0, help="Güç 0-100")
    ap.add_argument("--cloud-dir", default="", help="Bulut klasörü (verilmezse geçici klasör; gerçek Drive'a yazılmaz)")
    ap.add_argument("--force-sep", action="store_true", help="Ayırma önbelleğini atla (UVR süresini ölç)")
    ap.add_argument("--out", default="", help="Rapor klasörü (varsayılan DATA_DIR/beat_verify/b5b)")
    ap.add_argument("--quick", action="store_true", help="Kısa sentetik çalışma (testler için)")
    a = ap.parse_args(argv)
    out = Path(a.out) if a.out else report_dir()
    out.mkdir(parents=True, exist_ok=True)
    rep = verify(out, a.ref, a.pid, a.track, a.cloud_dir, a.amount, a.force_sep, a.quick)
    (out / "b5b_rapor.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(summarize(rep))
    return 1 if problems_of(rep) else 0


if __name__ == "__main__":
    raise SystemExit(main())
