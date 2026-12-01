"""Kami Beat B2: gercek VST parametreleriyle tarz onayarlari.

- set_param birim/secenek donusumleri (vst_params_ref.json'daki GERCEK string_value bicimleriyle; taklit eklenti)
- sozluk kapsami: 12 tarzda (+ katman esleniklerinde, her tercih sirasinda) kullanilan her VST parametresi JSON'da
- kazanc-azaltma hedefli otomatik esik, kanal seviyesi olcumu
- Graillon / MAutoPitch gam atamasi (Am, F#m, C, Eb; ton bilinmiyorsa kromatik + dusuk duzeltme)
- BPM -> ms (1/4, 1/8, noktali 1/8), MDelay ve yerlesik delay
- yogunluk gercek parametreleri olcekler
- beat_fx: values set_param ile uygulanir, havuzdaki ornek ilk duruma doner, sira state -> values -> params
- kb_fx_set_param mantiksal/Turkce adlarla, kb_style_apply seviye + ton ile (MCP)
- Windows dogrulama aracinin saf kisimlari (sinyal uretimi, metrikler, beklenti kontrolleri, ozet, atlandi raporu)
"""
from __future__ import annotations

import json
import math
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT))
from beat_vst_mock import MockPedalboard, MockPlugin  # noqa: E402

SR = 48000
ALL_REFS = ["TDR Nova", "TDR Kotelnikov", "MJUCjr", "IVGI2", "T-Saturator", "T-De-Esser 2", "ValhallaSupermassive",
            "Techivation Tilt EQ", "Wider", "OTT", "LoudMax", "Vocal Doubler", "MCompressor", "MEqualizer", "MDelay",
            "MCharmVerb", "MAutoPitch", "MSaturator", "MStereoExpander", "Auburn Sounds Graillon 3"]
# dosya adlari (C:\Program Files\Common Files\VST3 altindaki .vst3 adlari)
FILE_OF = {"Auburn Sounds Graillon 3": "Graillon 3", "OTT": "OTT", "Vocal Doubler": "Vocal Doubler"}


def plug(*refs):
    return [{"name": FILE_OF.get(r, r), "path": f"/vst/{FILE_OF.get(r, r)}.vst3"} for r in refs]


ALL_PLUGINS = plug(*ALL_REFS)


@pytest.fixture()
def vm():
    from app.core import beat_vstmap
    return beat_vstmap


@pytest.fixture()
def st(tmp_path, monkeypatch):
    from app.core import beat_style
    monkeypatch.setattr(beat_style, "settings_dir", lambda: (tmp_path / "set").mkdir(exist_ok=True) or tmp_path / "set")
    return beat_style


def nolookup(_p):
    return None


# =============================== 1. set_param ===============================
@pytest.mark.parametrize("ref,name,value,text,how", [
    ("TDR Kotelnikov", "threshold_db", -22.0, "-22.0", "setattr"),              # '0.0' bicimi, [-50, 0]
    ("TDR Kotelnikov", "threshold_db", -80.0, "-50.0", "setattr"),              # araliga kirpilir
    ("TDR Kotelnikov", "ratio", 8.0, "7.0", "setattr"),                         # Kotelnikov en fazla 7:1
    ("TDR Kotelnikov", "attack_ms", "8 ms", "8.0", "setattr"),                 # birim sonekli dizge
    ("MJUCjr", "compress", 20.5, "20.5 dB", "setattr"),                         # '0.0 dB'
    ("MJUCjr", "timing", "FAST", "fast", "setattr"),                            # secenek: buyuk/kucuk harf
    ("T-De-Esser 2", "intensity", "4.0:1", "4.0:1", "raw-search"),              # araligi okunamayan oran
    ("T-De-Esser 2", "frequency_range", "high", "High", "setattr"),
    ("MCompressor", "ratio", "4.00 : 1", None, "raw-search"),                   # '1.80 : 1'
    ("Vocal Doubler", "amount", 60, "60,00", "raw-search"),                     # virgullu ondalik '100,00'
    ("MDelay", "feedback_tap_1", -10.46, None, "raw-search"),                   # '-15.9 dB' araliksiz
    ("MDelay", "dry", "-inf", "-inf dB", "raw-search"),                         # %100 islak bus
    ("MDelay", "delay_tap_1", 321.429, "321 ms", "setattr"),
    ("Auburn Sounds Graillon 3", "dry_mix_db", "-inf", "-inf", "raw"),          # [-inf, 6] aralik
    ("Auburn Sounds Graillon 3", "allow_c_sharp", False, "no", "setattr"),      # yes/no -> bool
    ("Auburn Sounds Graillon 3", "allow_c_sharp", "yes", "yes", "setattr"),
    ("TDR Nova", "hp_active", "On", "On", "setattr"),                           # On/Off -> bool
    ("TDR Nova", "band_4_type", "high s", "High S", "setattr"),
    ("TDR Nova", "hp_type", "24 dB/oct", "24dB/oct", "setattr"),                # bosluk duyarsiz secenek
    ("ValhallaSupermassive", "mix", 12.0, "12.0 %", "setattr"),                 # '50.0 %'
    ("ValhallaSupermassive", "delaysync", "msec", "Msec", "setattr"),
    ("Wider", "amount_wider", 90.0, "90%", "setattr"),                          # '0%'
    ("Wider", "amount_wider", 500.0, "200%", "setattr"),
    ("T-Saturator", "max_frequency", 12000.0, "12 kHz", "setattr"),             # '20 kHz' -> Hz
    ("T-Saturator", "smash", 20, "+20", "setattr"),                             # '+50'
    ("Techivation Tilt EQ", "high_cut_cutoff", "7.5 kHz", "7.5 kHz", "setattr"),
    ("LoudMax", "output_db", -1.0, "-1.0", "setattr"),
    ("LoudMax", "isp_detection", 1, "On", "setattr"),
    ("OTT", "depth", 35, "35", "setattr"),
    ("OTT", "byp_upwd_l", "bypass", "BYPASS", "setattr"),
    ("MEqualizer", "type_1_eq_1", "HighPass", "HighPass", "setattr"),
    ("MStereoExpander", "depth", 60.0, "60.00%", "setattr"),
])
def test_set_param_real_formats(vm, ref, name, value, text, how):
    p = MockPlugin(ref)
    r = vm.set_param(p, name, value, vm.ref_param(ref, name))
    assert r["ok"], r
    assert r["how"] == how
    if text is not None:
        assert r["text"] == text
    else:
        assert vm._close(vm.parse_number(r["text"]), vm.parse_number(value))


def test_set_param_never_raises(vm):
    p = MockPlugin("TDR Kotelnikov")
    r = vm.set_param(p, "yok_boyle", 1.0)
    assert not r["ok"] and r["error"] == "param_missing"
    r = vm.set_param(p, "threshold_db", "abc")
    assert not r["ok"] and "sayi" in r["error"]
    assert p.text("threshold_db") == "0.0"                    # degismedi
    r = vm.set_param(p, "quality", "Ultra")                    # secenek yok -> en yakin
    assert r["ok"] and r["text"] in ("Eco", "Precise")
    r = vm.set_param(object(), "x", 1)                         # parametresi olmayan nesne
    assert not r["ok"]


def test_parse_number_and_units(vm):
    cases = {"0.0 dB": 0.0, "50.0 %": 50.0, "20 kHz": 20000.0, "4.0:1": 4.0, "1.80 : 1": 1.8, "100,00": 100.0,
             "-inf": -math.inf, "Infinity": math.inf, "+50": 50.0, "-15.9 dB": -15.9, "26.0 kHz": 26000.0,
             "100% wet, 0% dry": 100.0, "1 / 8": 0.125, "Off": None, "Tube": None}
    for t, v in cases.items():
        assert vm.parse_number(t) == v, t
    assert vm.unit_of("300.0 ms") == "ms" and vm.unit_of("20 kHz") == "Hz" and vm.unit_of("4.0:1") == ":1"
    assert vm.to_bool("yes") is True and vm.to_bool("Off") is False and vm.to_bool("belki") is None


def test_every_reference_param_roundtrips_its_own_default(vm):
    """Referanstaki HER parametrenin kendi varsayilan degeri (string_value) set_param ile geri atanabilmeli."""
    bad = []
    for ref, params in vm.reference().items():
        p = MockPlugin(ref)
        for name, info in params.items():
            if name in ("program", "preset", "mode") and not info.get("choices"):
                continue
            pv = vm.parse_number(info["value"])
            if vm.param_kind(None, info) == "text" and ((pv is None and str(info["value"]).strip().lower() != "off")
                                                        or pv == math.inf):
                continue        # taklit sinirlamasi: 'center'/'silence'/'Infinity' metinlerini taklit uretmez (gercek eklenti uretir)
            r = vm.set_param(p, name, info["value"], info)
            if not r["ok"]:
                bad.append((ref, name, info["value"], r["text"], r.get("error")))
    assert not bad, bad[:10]


# =============================== 2. sozluk kapsami ===============================
def test_mapped_real_names_exist_in_reference(vm):
    for key, spec in vm.PLUGINS.items():
        ref = vm.reference().get(spec["ref"])
        assert ref, f"{key}: referansta yok ({spec['ref']})"
        missing = [r for r in spec["params"].values() if r not in ref]
        assert not missing, (key, missing)
    from app.core import beat_style
    assert set(vm.PLUGINS) <= set(beat_style.VST_CATALOG)


def _all_values(st, presets_kinds, plugins):
    out = []
    for pid, kind in presets_kinds:
        r = st.resolve(pid + kind, plugins, 50, True, 128, nolookup, level_db=-16.0, key="F#m")
        for f in r["fx"]:
            if f["type"] == "vst3":
                out.append((pid + kind, f["vst_key"], f.get("values") or {}))
    return out


def test_every_style_vst_param_is_in_reference_json(st, vm):
    """12 tarz x (ana + double/adlib/chant) x her tercih sirasi: urettigi her gercek ad JSON'da olmali."""
    combos = [(p["id"], k) for p in st.PRESETS for k in ("", ":double", ":adlib", ":chant")]
    seen_keys = set()
    problems = []
    for pid, kind in combos:
        base = st._BY_ID[pid]
        steps = st.counterpart_steps(base["steps"], kind[1:]) if kind else base["steps"]
        for s in steps:
            for k in s["vst"]:                                 # her tercihi tek basina kurulu say
                r = st.resolve_steps([s], plug(vm.ref_name(k)), True, 128, nolookup,
                                     st.make_ctx(-16.0, "Eb", 128), 50)
                for f in r["fx"]:
                    if f["type"] != "vst3":
                        continue
                    seen_keys.add(f["vst_key"])
                    ref = vm.reference()[vm.ref_name(f["vst_key"])]
                    for real, v in (f.get("values") or {}).items():
                        if real not in ref:
                            problems.append((pid + kind, f["vst_key"], real))
                    if not f.get("values"):
                        problems.append((pid + kind, f["vst_key"], "DEGER YOK"))
    assert not problems, problems[:12]
    # her katalog eklentisi en az bir tarzda gercekten kullaniliyor
    assert seen_keys == set(vm.PLUGINS), set(vm.PLUGINS) - seen_keys


def test_every_style_value_assigns_on_mock_plugin(st, vm):
    """Tum eklentiler kuruluyken 12 tarz + eslenikler: her deger taklit eklentide dogru geri okunur."""
    bad = []
    for pid, key, vals in _all_values(st, [(p["id"], k) for p in st.PRESETS for k in ("", ":double", ":adlib", ":chant")],
                                      ALL_PLUGINS):
        p = MockPlugin(vm.ref_name(key))
        for r in vm.apply_values(p, vals, vm.ref_name(key)):
            if not r["ok"]:
                bad.append((pid, key, r["name"], r["want"], r["text"]))
    assert not bad, bad[:10]


def test_style_defaults_fixed_not_plugin_defaults(st):
    """2a'daki asil hata: Kotelnikov esik 0 dB (hic sikistirmiyor), OTT depth 100 (asiri). Artik gercek degerler."""
    r = st.resolve("temiz_trap", ALL_PLUGINS, 50, True, 140, nolookup, level_db=-16.0)
    kot = next(f for f in r["fx"] if f.get("vst_key") == "kotelnikov")["values"]
    assert kot["threshold_db"] < -15 and kot["ratio"] == 4.0 and kot["attack_ms"] == 8.0 and kot["release_peak_ms"] == 80.0
    o = next(f for f in r["fx"] if f.get("vst_key") == "ott")["values"]
    assert 15 <= o["depth"] <= 35
    hp = st.resolve("hyperpop", ALL_PLUGINS, 50, True, 140, nolookup)
    assert 40 <= next(f for f in hp["fx"] if f.get("vst_key") == "ott")["values"]["depth"] <= 60
    lm = next(f for f in r["fx"] if f.get("vst_key") == "loudmax")
    assert lm["values"] == {"thresh_db": 0.0, "output_db": -1.0, "isp_detection": True} and lm is r["fx"][-1]
    # rap zinciri kurallari: HPF 90-110 Hz (24 dB/okt), de-esser 5-8 kHz, oran 3-6, atak 2-15 ms, birakma 50-120 ms
    for p in st.PRESETS:
        for s in p["steps"]:
            a = s.get("args") or {}
            if s.get("kind") == "eq_clean":
                assert 80 <= a["hp"] <= 120, p["id"]
            if s.get("kind") == "deess":
                assert 5000 <= a["freq"] <= 8000, p["id"]
            if s.get("kind") == "comp":
                assert 2.5 <= a["ratio"] <= 8 and 2 <= a["att"] <= 15 and 50 <= a["rel"] <= 120 and 4 <= a["gr"] <= 9, p["id"]
            if s.get("kind") == "ott":
                assert (15 <= a["depth"] <= 35) or (p["id"] == "hyperpop" and 40 <= a["depth"] <= 60), p["id"]


def test_lookup_drops_names_missing_in_real_plugin(st):
    look = lambda p: ["threshold_db", "ratio"] if "Kotelnikov" in p else None   # noqa: E731
    r = st.resolve("storytelling", plug("TDR Kotelnikov"), 50, True, 120, look)
    kot = next(f for f in r["fx"] if f.get("vst_key") == "kotelnikov")
    assert set(kot["values"]) == {"threshold_db", "ratio"}
    assert any("bulunamayan" in n and "attack_ms" in n for n in r["notes"])


# =============================== 3. otomatik esik ===============================
def test_auto_threshold_math(vm):
    assert vm.auto_threshold(-14.0, 6.0, 4.0) == -22.0
    assert vm.auto_threshold(None, 6.0, 4.0) == -22.0                      # varsayilan seviye -14
    assert vm.auto_threshold(-30.0, 6.0, 4.0) == -38.0
    assert vm.auto_threshold(-5.0, 0.0, 4.0) == -5.0                      # GR 0 -> esik = seviye
    assert vm.auto_threshold(-40.0, 12.0, 2.0, lo=-50.0) == -50.0          # araliga kirpilir
    for lv in (-30.0, -18.0, -8.0):
        for g, r in ((4, 3.0), (6, 4.0), (8, 6.0)):
            thr = vm.auto_threshold(lv, g, r, -80, 0)
            assert vm.expected_gr(lv, thr, r) == pytest.approx(g, abs=0.02)


def test_auto_threshold_follows_recording_level(st, vm):
    """Sessiz (-30) ve gurultulu (-10) kayitta ayni onayar ayni GR'yi hedefler: esik farki = seviye farki."""
    q = st.resolve("temiz_trap", [], 50, True, 120, level_db=-30.0)
    l = st.resolve("temiz_trap", [], 50, True, 120, level_db=-10.0)
    cq = next(f for f in q["fx"] if f["type"] == "compressor")
    cl = next(f for f in l["fx"] if f["type"] == "compressor")
    assert cl["threshold_db"] - cq["threshold_db"] == pytest.approx(20.0)
    # 01.12: yerlesik (JUCE) kompresorun peak dedektoru sesi loud_db'den D dB yuksek gorur; kesit yokken model
    d = vm.d_model(cq["attack_ms"])
    assert vm.expected_gr(-30.0 + d, cq["threshold_db"], cq["ratio"]) == pytest.approx(6.0, abs=0.05) == cq["style_gr"]
    kq = next(f for f in st.resolve("temiz_trap", ALL_PLUGINS, 50, True, 120, nolookup, level_db=-30.0)["fx"]
              if f.get("vst_key") == "kotelnikov")["values"]
    assert kq["threshold_db"] == pytest.approx(-38.0)
    # Hard 8:1 Kotelnikov'da 7:1'e kirpilir; esik o oranla hesaplanir (GR hedefi korunur)
    h = st.resolve("hard", plug("TDR Kotelnikov"), 50, True, 120, nolookup, level_db=-14.0)
    hv = next(f for f in h["fx"] if f.get("vst_key") == "kotelnikov")["values"]
    assert hv["ratio"] == 7.0 and vm.expected_gr(-14.0, hv["threshold_db"], 7.0) == pytest.approx(9.0, abs=0.05)
    # de-esser esigi de seviye goreli
    d1 = next(f for f in st.resolve("hard", ALL_PLUGINS, 50, True, 120, nolookup, level_db=-30.0)["fx"] if f.get("vst_key") == "tdeess")
    d2 = next(f for f in st.resolve("hard", ALL_PLUGINS, 50, True, 120, nolookup, level_db=-10.0)["fx"] if f.get("vst_key") == "tdeess")
    assert d2["values"]["processing_db"] - d1["values"]["processing_db"] == pytest.approx(20.0)
    # MJUC: sessiz kayitta daha fazla surus
    m1 = next(f for f in st.resolve("hard", plug("MJUCjr"), 50, True, 120, nolookup, level_db=-26.0)["fx"] if f.get("vst_key") == "mjuc")
    m2 = next(f for f in st.resolve("hard", plug("MJUCjr"), 50, True, 120, nolookup, level_db=-14.0)["fx"] if f.get("vst_key") == "mjuc")
    assert m1["values"]["compress"] - m2["values"]["compress"] == pytest.approx(12.0) and m2["values"]["timing"] == "fast"


def test_measure_level(vm):
    t = np.arange(SR * 2) / SR
    x = (0.1 * np.sin(2 * np.pi * 220 * t)).astype("float32")
    x[SR // 2: SR] = 0.0                                                   # sessiz bolum kapidan gecmez
    m = vm.measure_level(np.stack([x, x], 1), SR)
    assert m["loud_db"] == pytest.approx(20 * math.log10(0.1 / math.sqrt(2)), abs=0.2)
    assert m["peak_db"] == pytest.approx(-20.0, abs=0.05) and 0.6 < m["active"] < 0.8
    m2 = vm.measure_level(np.stack([x, x], 1) * 0.1, SR)
    assert m2["loud_db"] == pytest.approx(m["loud_db"] - 20.0, abs=0.05)
    assert vm.measure_level(np.zeros((SR, 2)), SR)["loud_db"] is None


def test_track_level_measures_dry_input(tmp_path, monkeypatch):
    from app.core import beat_fx, beat_studio
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", False)
    t = np.arange(SR * 2) / SR
    x = (0.2 * np.sin(2 * np.pi * 300 * t)).astype("float32")
    p = tmp_path / "v.wav"
    beat_studio._write_wav_np(str(p), np.stack([x, x], 1), SR)
    tr = {"id": "v", "fx": [{"type": "gain", "gain_db": 12.0}], "clips": [
        {"id": "c", "take_id": "t", "path": str(p), "start": 0.0, "src_in": 0.0, "src_out": 2.0, "gain_db": 0.0,
         "fade_in": 0.0, "fade_out": 0.0, "muted": False, "fx": [{"type": "gain", "gain_db": -20.0}]}]}
    m = beat_studio.track_level(tr)
    assert m["ok"] and m["loud_db"] == pytest.approx(20 * math.log10(0.2 / math.sqrt(2)), abs=0.3)   # efektsiz
    assert beat_studio.track_level(tr).get("cached") is True
    tr["clips"][0]["gain_db"] = -6.0                                       # klip kazanci giris seviyesine dahil
    assert beat_studio.track_level(tr)["loud_db"] == pytest.approx(m["loud_db"] - 6.0, abs=0.3)
    assert beat_studio.track_level({"clips": []})["ok"] is False


# =============================== 4. gam ===============================
@pytest.mark.parametrize("key,notes", [
    ("Am", {"a", "b", "c", "d", "e", "f", "g"}),
    ("F#m", {"f_sharp", "g_sharp", "a", "b", "c_sharp", "d", "e"}),
    ("C", {"c", "d", "e", "f", "g", "a", "b"}),
    ("Eb", {"d_sharp", "f", "g", "g_sharp", "a_sharp", "c", "d"}),
    ("La minör", {"a", "b", "c", "d", "e", "f", "g"}),
    ("Ebmin", {"d_sharp", "f", "f_sharp", "g_sharp", "a_sharp", "b", "c_sharp"}),
])
def test_graillon_scale(st, key, notes):
    r = st.resolve("hyperpop", plug("Auburn Sounds Graillon 3"), 50, True, 120, nolookup, key=key)
    g = next(f for f in r["fx"] if f.get("vst_key") == "graillon")
    allow = {k[6:] for k, v in g["values"].items() if k.startswith("allow_") and v is True}
    assert allow == notes
    assert sum(1 for k in g["values"] if k.startswith("allow_")) == 12
    assert g["values"]["correction"] is True and g["values"]["corr_amount"] == 100.0 and g["values"]["smooth"] == 1.0
    assert "bypass" not in g                                                # hyperpop'ta acik
    assert r["key"] == key
    m = st.resolve("hyperpop", plug("MAutoPitch"), 50, True, 120, nolookup, key=key)
    ma = next(f for f in m["fx"] if f.get("vst_key") == "mautopitch")["values"]
    assert {k for k in ("c", "c_sharp", "d", "d_sharp", "e", "f", "f_sharp", "g", "g_sharp", "a", "a_sharp", "b") if ma[k]} == notes


def test_graillon_unknown_key_chromatic_low_correction(st, vm):
    r = st.resolve("hyperpop", plug("Auburn Sounds Graillon 3"), 50, True, 120, nolookup, key="")
    g = next(f for f in r["fx"] if f.get("vst_key") == "graillon")["values"]
    assert all(g[f"allow_{n}"] is True for n in vm.NOTE_KEYS) and g["corr_amount"] <= 30.0
    assert any("kromatik" in n for n in r["notes"]) and r["key"] == ""
    soft = st.resolve("soft", plug("Auburn Sounds Graillon 3"), 50, True, 120, nolookup, key="C")
    sg = next(f for f in soft["fx"] if f.get("vst_key") == "graillon")
    assert sg["bypass"] is True and sg["values"]["corr_amount"] == 50.0       # kapali ama acilinca dogal
    # proje tonu bilinirligi
    assert vm.project_key({"key": "Am"}) == ""                                # yeni proje varsayilani
    assert vm.project_key({"key": "Am", "key_known": True}) == "Am"
    assert vm.project_key({"key": "F#m"}) == "F#m"
    assert vm.project_key({"key": "Am", "tracks": [{"role": "beat", "clips": [{"id": "c"}]}]}) == "Am"
    assert vm.project_key({"key": "xyz", "key_known": True}) == ""


# =============================== 5. BPM -> ms ===============================
def test_bpm_to_ms(vm, st):
    assert vm.note_ms(120, "1/4") == 500.0 and vm.note_ms(120, "1/8") == 250.0 and vm.note_ms(120, "1/8d") == 375.0
    assert vm.note_ms(140, "1/8d") == pytest.approx(321.429, abs=0.001) and vm.note_ms(0, "1/4") == 500.0
    assert vm.note_ms("abc", "1/8") == 250.0 and vm.note_ms(90, "1/16") == pytest.approx(166.667, abs=0.001)
    r = st.resolve("temiz_trap", plug("MDelay"), 50, True, 90, nolookup)
    md = next(f for f in r["fx"] if f.get("vst_key") == "mdelay")
    assert md["values"]["delay_tap_1"] == pytest.approx(333.333, abs=0.001) and md["sync"] == "1/8"
    assert md["values"]["synchronization_1_synchronization_1"] is False and md["values"]["tap_1_tap_1"] is True
    assert md["values"]["feedback_tap_1"] == pytest.approx(20 * math.log10(0.2), abs=0.01)
    assert md["values"]["gain_tap_1"] == pytest.approx(20 * math.log10(0.10) + vm.MDELAY_SUM_DB, abs=0.01)   # 01.12: mono toplama telafisi
    assert md["values"]["dry"] == pytest.approx(20 * math.log10(0.90), abs=0.01)
    b = st.resolve("temiz_trap", [], 50, True, 90)
    assert next(f for f in b["fx"] if f["type"] == "delay")["delay_seconds"] == pytest.approx(1 / 3, abs=1e-5)
    # BPM degisince yeniden kilit (yerlesik + MDelay)
    assert st.resync_fx(md, 120)["values"]["delay_tap_1"] == 250.0
    dr = st.resolve("karanlik_drill", plug("MDelay"), 50, True, 140, nolookup)
    assert next(f for f in dr["fx"] if f.get("vst_key") == "mdelay")["values"]["delay_tap_1"] == pytest.approx(321.429, abs=0.001)


# =============================== 6. yogunluk ===============================
def test_intensity_scales_real_params(st):
    def v(pid, inten, key, real, lvl=-14.0):
        r = st.resolve(pid, ALL_PLUGINS, inten, True, 120, nolookup, level_db=lvl)
        return next(f for f in r["fx"] if f.get("vst_key") == key)["values"][real]
    assert [v("hard", i, "ott", "depth") for i in (0, 50, 100)] == [0.0, 35.0, 70.0]
    assert [v("hard", i, "supermassive", "mix") for i in (0, 50, 100)] == [0.0, 8.0, 16.0]
    assert [v("hard", i, "ivgi", "drive") for i in (0, 50, 100)] == [0.0, 4.0, 8.0]
    sat = [v("hyperpop", i, "tsat", "saturation") for i in (0, 50, 100)]
    assert sat == [0.0, 36.0, 72.0]
    thr = [v("temiz_trap", i, "kotelnikov", "threshold_db") for i in (0, 50, 100)]
    assert thr[0] == pytest.approx(-14.0) and thr[0] > thr[1] > thr[2]          # 0: GR 0 -> esik = seviye
    rat = [v("temiz_trap", i, "kotelnikov", "ratio") for i in (0, 50, 100)]
    assert rat == [1.1, 4.0, 7.0]                                              # 1.0 -> eklenti alt siniri 1.1
    wid = [v("sinematik", i, "wider", "amount_wider") for i in (0, 50, 100)]
    assert wid == [0.0, 90.0, 150.0]                                         # genislik 1.0 ile sinirli
    de = [v("hard", i, "tdeess", "mix") for i in (0, 12.5, 25, 100)]
    assert de == [0.0, 50.0, 100.0, 100.0]
    # EQ kazanclari yogunlukla degismez (ton karakteri)
    tone = lambda i: next(f for f in st.resolve("hard", ALL_PLUGINS, i, True, 120, nolookup)["fx"]   # noqa: E731
                          if f.get("style_role") == "eq_tone")["values"]["band_4_gain_db"]
    assert tone(0) == tone(100) == 4.5


def test_user_preset_vst_values_scale(st):
    fx = [{"type": "vst3", "path": "/vst/Wider.vst3", "name": "Wider", "vst_key": "wider", "values": {"amount_wider": 80.0}},
          {"type": "vst3", "path": "/vst/ValhallaSupermassive.vst3", "name": "Valhalla Supermassive", "vst_key": "supermassive",
           "style_role": "verb", "style_wet": 0.2, "values": {"mix": 20.0, "feedback": 60.0}}]
    out = st.scale_chain(fx, 100)
    assert out[0]["values"]["amount_wider"] == 160.0 and out[1]["values"] == {"mix": 40.0, "feedback": 60.0}
    assert out[1]["style_wet"] == 0.4
    assert st.scale_chain(fx, 100 * 10)[0]["values"]["amount_wider"] == 160.0     # 0-100 siniri
    from app.core import beat_mixbus
    keep, sends = beat_mixbus.chain_to_sends(fx)
    assert len(keep) == 1 and sends["reverb"] == pytest.approx(round(20 * math.log10(0.2), 1))


# =============================== 7. beat_fx uygulama ===============================
def test_apply_vst_state_values_order_and_pool_reset(monkeypatch):
    from app.core import beat_fx
    pb = MockPedalboard()
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", pb)
    beat_fx.POOL.clear()
    path = "/vst/TDR Kotelnikov.vst3"
    p1 = beat_fx.POOL.acquire(pb, path)
    rep = []
    beat_fx.apply_vst_state(p1, {"type": "vst3", "path": path, "vst_key": "kotelnikov",
                                 "values": {"threshold_db": -24.0, "ratio": 4.0, "attack_ms": 8.0}}, rep)
    assert [r["ok"] for r in rep] == [True, True, True]
    assert p1.text("threshold_db") == "-24.0" and p1.text("ratio") == "4.0"
    beat_fx.POOL.release(path, p1)
    p2 = beat_fx.POOL.acquire(pb, path)
    assert p2 is p1
    beat_fx.apply_vst_state(p2, {"type": "vst3", "path": path, "values": {"ratio": 2.5}})   # vst_key yok: yoldan
    assert p2.text("threshold_db") == "0.0" and p2.text("ratio") == "2.5"     # onceki kanalin esigi tasinmadi
    # sira: state_b64 -> values -> params (son dokunus kazanir)
    import base64
    st_b64 = base64.b64encode(MockPlugin("TDR Kotelnikov").raw_state).decode()
    raw_thr = p2.parameters["threshold_db"].raw_for_value(-10.0)
    beat_fx.apply_vst_state(p2, {"type": "vst3", "path": path, "state_b64": st_b64, "values": {"threshold_db": -30.0},
                                 "params": {"threshold_db": raw_thr}})
    assert p2.text("threshold_db") == "-10.0"
    beat_fx.apply_vst_state(p2, {"type": "vst3", "path": path, "state_b64": st_b64, "values": {"threshold_db": -30.0}})
    assert p2.text("threshold_db") == "-30.0"
    beat_fx.POOL.clear()


def test_clamp_fx_keeps_values_and_json_safe(st):
    from app.core import beat_fx
    r = st.resolve("hyperpop", ALL_PLUGINS, 50, True, 120, nolookup, key="Am")
    s = json.dumps(r["fx"], allow_nan=False)                                 # -inf yok ("-inf" dizgesi)
    assert '"-inf"' in s
    for f in r["fx"]:
        assert beat_fx.clamp_fx(f).get("values") == f.get("values")
    assert beat_fx.chain_hash(r["fx"]) != beat_fx.chain_hash(st.resolve("hyperpop", ALL_PLUGINS, 60, True, 120, nolookup, key="Am")["fx"])


def test_editor_receives_values(monkeypatch, tmp_path):
    from app.core import beat_fx
    seen = {}

    class _Done(Exception):
        pass
    monkeypatch.setattr(beat_fx, "available", lambda: {"pedalboard": True, "vst": True, "editor": True})
    monkeypatch.setattr(beat_fx.os.path, "exists", lambda p: True)

    def fake_run(cmd, **kw):
        seen["in"] = json.loads(Path(cmd[-2]).read_text(encoding="utf-8"))
        Path(cmd[-1]).write_text(json.dumps({"ok": True, "state_b64": "eA==", "params": {}}), encoding="utf-8")
    monkeypatch.setattr(beat_fx.subprocess, "run", fake_run)
    r = beat_fx.open_editor("/vst/Wider.vst3", "", {}, values={"amount_wider": 90.0})
    assert r["ok"] and seen["in"]["values"] == {"amount_wider": 90.0}
    # alt surec degerleri uygular
    pb = MockPedalboard()
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", pb)
    inp, out = tmp_path / "in.json", tmp_path / "out.json"
    inp.write_text(json.dumps({"values": {"amount_wider": 90.0}}), encoding="utf-8")
    holder = {}
    orig = MockPedalboard.load_plugin

    def load(self, path):
        p = orig(self, path)
        object.__setattr__(p, "show_editor", lambda: holder.setdefault("txt", p.text("amount_wider")))
        return p
    monkeypatch.setattr(MockPedalboard, "load_plugin", load)
    assert beat_fx.editor_child_main("/vst/Wider.vst3", str(inp), str(out)) == 0
    assert holder["txt"] == "90%"


# =============================== 8. mantiksal adlar (MCP + arayuz) ===============================
def test_assign_logical_names(vm):
    f = {"type": "vst3", "path": "/vst/TDR Kotelnikov.vst3", "name": "TDR Kotelnikov", "params": {"threshold_db": 0.3}}
    r = vm.assign_logical(f, "eşik", "-20 dB")
    assert r["ok"] and r["real"] == "threshold_db" and f["values"] == {"threshold_db": -20.0} and "params" not in f
    assert vm.assign_logical(f, "oran", 12)["value"] == 7.0                      # araliga kirpilir
    assert vm.assign_logical(f, "atak", 5)["real"] == "attack_ms"
    assert vm.assign_logical(f, "release_ms", 90)["real"] == "release_peak_ms"
    assert vm.assign_logical(f, "soft_knee_db", 4)["real"] == "soft_knee_db"    # gercek ad dogrudan
    assert not vm.assign_logical(f, "yok_boyle", 1)["ok"]
    g = {"type": "vst3", "path": "/vst/Graillon 3.vst3", "name": "Graillon 3"}
    w = vm.assign_logical(g, "gam", "F#m")["written"]
    assert {k[6:] for k, v in w.items() if v} == {"f_sharp", "g_sharp", "a", "b", "c_sharp", "d", "e"}
    assert vm.assign_logical(g, "düzeltme", 40)["real"] == "corr_amount"
    m = {"type": "vst3", "path": "/vst/MDelay.vst3", "name": "MDelay"}
    assert vm.assign_logical(m, "geri besleme", 30)["written"] == {"feedback_tap_1": pytest.approx(-10.46, abs=0.01)}
    assert vm.assign_logical(m, "süre", 250)["real"] == "delay_tap_1"
    wd = {"type": "vst3", "path": "/vst/Wider.vst3", "name": "Wider"}
    assert vm.assign_logical(wd, "genişlik", 60)["value"] == 90.0
    lm = {"type": "vst3", "path": "/vst/LoudMax.vst3", "name": "LoudMax"}
    assert vm.assign_logical(lm, "tavan", -1.0)["real"] == "output_db"
    assert vm.assign_logical(lm, "isp", "On")["value"] is True
    lp = vm.logical_params("kotelnikov")
    thr = next(x for x in lp if x["real"] == "threshold_db")
    assert thr["label"] == "Eşik" and thr["min"] == -50.0 and thr["max"] == 0.0 and thr["kind"] == "number"
    assert next(x for x in vm.logical_params("tdeess") if x["real"] == "frequency_range")["choices"] == ["Low-Hi", "Mid-Hi", "High", "Hi-End"]
    assert vm.key_for("C:/VST3/TDR Kotelnikov.vst3") == "kotelnikov" and vm.key_for("Graillon 3") == "graillon"


@pytest.fixture()
def M(tmp_path, monkeypatch):
    from app.core import beat_fx, beat_mcp_server, beat_studio, beat_style
    monkeypatch.setattr(beat_studio, "projects_dir", lambda: (tmp_path / "proj").mkdir(exist_ok=True) or tmp_path / "proj")
    monkeypatch.setattr(beat_studio, "recordings_dir", lambda: (tmp_path / "rec").mkdir(exist_ok=True) or tmp_path / "rec")
    monkeypatch.setattr(beat_studio, "_GLOBAL_LATENCY_GETTER", None)
    monkeypatch.setattr(beat_studio, "scan_vst3", lambda: {"ok": True, "plugins": ALL_PLUGINS})
    monkeypatch.setattr(beat_style, "settings_dir", lambda: (tmp_path / "set").mkdir(exist_ok=True) or tmp_path / "set")
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", False)
    from app.core.settings import Settings
    monkeypatch.setattr(beat_mcp_server, "_settings", lambda: Settings(tmp_path / "settings.json"))
    if hasattr(beat_mcp_server._plugins, "_c"):
        monkeypatch.delattr(beat_mcp_server._plugins, "_c")
    yield beat_mcp_server
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", None)


def _call(M, tool, **args):
    r = M.call_tool(tool, args)
    txt = r["content"][0]["text"]
    assert not r.get("isError"), f"{tool}: {txt}"
    return json.loads(txt)


def test_mcp_style_apply_uses_level_and_key_and_logical_set_param(M, tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import beat_mcp_synth as SY
    v = SY.vocal(tmp_path / "v.wav", seconds=4.0, amp=0.05, seed=3)
    _call(M, "kb_new", name="B2", key="F#m")
    _call(M, "kb_add_audio", path=v, track="vocal1", start=0)
    r = _call(M, "kb_style_apply", preset_id="temiz_trap", track="vocal1", use_sends=False)
    assert r["key"] == "F#m" and r["level_db"] is not None and r["level_db"] < -20     # kisik kayit olculdu
    pr = M.load("")
    fx = next(t for t in pr["tracks"] if t["id"] == "vocal1")["fx"]
    kot = next(f for f in fx if f.get("vst_key") == "kotelnikov")
    from app.core import beat_vstmap
    assert beat_vstmap.expected_gr(r["level_db"], kot["values"]["threshold_db"], 4.0) == pytest.approx(6.0, abs=0.05)
    g = next(f for f in fx if f.get("vst_key") == "graillon")
    assert g["values"]["allow_f_sharp"] is True and g["values"]["allow_f"] is False
    s = _call(M, "kb_fx_set_param", track="vocal1", fx_type="TDR Kotelnikov", param="eşik", value=-25)
    assert s["param"] == "threshold_db" and s["value"] == -25.0
    s = _call(M, "kb_fx_set_param", track="vocal1", fx_type="TDR Kotelnikov", param="oran", value="9")
    assert s["value"] == 7.0 and "sıkıştırıldı" in s["summary"]
    s = _call(M, "kb_fx_set_param", track="vocal1", fx_type="Graillon 3", param="gam", value="C")
    pr = M.load("")
    g = next(f for f in next(t for t in pr["tracks"] if t["id"] == "vocal1")["fx"] if f.get("vst_key") == "graillon")
    assert g["values"]["allow_f"] is True and g["values"]["allow_f_sharp"] is False
    # bilinmeyen ad + sayi olmayan deger -> anlasilir hata (cokme yok)
    err = M.call_tool("kb_fx_set_param", {"track": "vocal1", "fx_type": "TDR Kotelnikov", "param": "yok", "value": "abc"})
    assert err.get("isError") and "Mantıksal adlar" in err["content"][0]["text"]


def test_api_style_resolve_measures_track(tmp_path, monkeypatch, st):
    from app.core import beat_fx, beat_studio
    from app.ui.api import Api
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", False)
    monkeypatch.setattr(beat_studio, "projects_dir", lambda: (tmp_path / "proj").mkdir(exist_ok=True) or tmp_path / "proj")
    t = np.arange(SR * 2) / SR
    x = (0.05 * np.sin(2 * np.pi * 300 * t)).astype("float32")
    p = tmp_path / "v.wav"
    beat_studio._write_wav_np(str(p), np.stack([x, x], 1), SR)
    proj = beat_studio.create_project("api")["project"]
    proj["key"], proj["key_known"] = "Eb", True
    beat_studio.save_project(proj)
    api = Api.__new__(Api)
    api._beat_vst_cache = (1e18, [])
    import time as _t
    api._beat_vst_cache = (_t.monotonic(), [])
    lite = {"id": "vocal1", "clips": [{"id": "c", "take_id": "t", "path": str(p), "start": 0.0, "src_in": 0.0,
                                       "src_out": 2.0, "gain_db": 0.0, "fade_in": 0.0, "fade_out": 0.0, "muted": False}]}
    r = api.beat_style_resolve("temiz_trap", 50, True, 120, False, proj["id"], "vocal1", lite)
    assert r["ok"] and r["key"] == "Eb" and r["level_db"] == pytest.approx(20 * math.log10(0.05 / math.sqrt(2)), abs=0.3)
    comp = next(f for f in r["fx"] if f["type"] == "compressor")
    # kesit var ama pedalboard yok (_PB_OVERRIDE False) -> model: L + D(atak) - GR/(1-1/R)
    from app.core import beat_vstmap as vmm
    assert comp["threshold_db"] == pytest.approx(r["level_db"] + vmm.d_model(comp["attack_ms"]) - 8.0, abs=0.05)
    r0 = api.beat_style_resolve("temiz_trap", 50, True, 120, False)            # eski imza calisir
    assert r0["ok"] and r0["level_db"] is None
    mp = api.beat_vst_main_params("C:/VST3/OTT.vst3")
    assert mp["ok"] and mp["key"] == "ott" and any(x["real"] == "depth" and x["label"] == "Derinlik" for x in mp["params"])


def test_js_wiring_b2():
    node = shutil.which("node")
    web = ROOT / "app" / "ui" / "web"
    if node:
        for name in ("beat.js", "beat-fx.js", "beat-clips.js"):
            p = subprocess.run([node, "--check", str(web / name)], capture_output=True, text=True, timeout=60)
            assert p.returncode == 0, (name, p.stderr)
    fxjs = (web / "beat-fx.js").read_text(encoding="utf-8")
    assert "beat_vst_main_params" in fxjs and "data-vkey" in fxjs and "delete fx.values" in fxjs
    assert "fx.values || {}" in fxjs                                       # pencereye onayar degerleri gider
    js = (web / "beat.js").read_text(encoding="utf-8")
    assert "resolveStyle(id, inten, c0.tr.id)" in js and "PROJ?.id" in js
    spec = (ROOT / "packaging" / "kami.spec").read_text(encoding="utf-8")
    assert "app\\\\core\\\\data" in spec
    out = subprocess.run(["git", "check-ignore", "app/core/data/vst_params_ref.json"], cwd=ROOT, capture_output=True, text=True)
    assert out.returncode == 1                                             # gitignore'a takilmiyor


# =============================== 9. dogrulama araci (saf kisimlar) ===============================
@pytest.fixture()
def V():
    from tools import beat_verify_windows
    return beat_verify_windows


def test_verify_synth_signals(V, vm):
    x = V.synth_vocal(SR, 6.0, level_db=-18.0)
    assert x.shape == (SR * 6, 2) and x.dtype == np.float32 and V.finite_ok(x)
    assert vm.measure_level(x, SR)["loud_db"] == pytest.approx(-18.0, abs=0.5)
    assert V.width_pct(x) == 0.0
    sib = V.band_rms_db(x, SR, 5000, 9000) - V.band_rms_db(x, SR, 20, 20000)
    assert sib > -25.0                                                     # belirgin sibilan icerik
    no_sib = V.synth_vocal(SR, 6.0, level_db=-18.0, sib=0.0)
    assert V.band_rms_db(no_sib, SR, 5000, 9000) < V.band_rms_db(x, SR, 5000, 9000) - 10
    fr = V.frame_db(x)
    assert np.sum(fr < -50) > 10                                           # ifade aralari (yalniz hafif nefes)
    b = V.synth_beat(SR, 4.0, 140)
    assert V.finite_ok(b) and V.true_peak(b) < 0.5 and V.lufs(b) is not None
    assert np.array_equal(V.synth_vocal(SR, 2.0, seed=1), V.synth_vocal(SR, 2.0, seed=1))   # deterministik


def _static_comp(x, thr_db, ratio, sr=SR, win=0.01):
    """Test icin basit (frame) kompresor: esik ustu (L - T)(1 - 1/R) dB azaltma."""
    m = x.mean(axis=1)
    n = int(win * sr)
    y = x.copy()
    for i in range(0, len(m), n):
        seg = m[i:i + n]
        lv = 10 * np.log10(max(float(np.mean(seg * seg)), 1e-14))
        g = max(0.0, lv - thr_db) * (1 - 1 / ratio)
        y[i:i + n] *= 10 ** (-g / 20)
    return y


def test_verify_metrics(V, vm):
    x = V.synth_vocal(SR, 6.0, level_db=-16.0)
    assert V.gain_reduction_db(x, x * 0.5) == pytest.approx(6.02, abs=0.01)
    d = np.concatenate([np.zeros((240, 2), np.float32), x[:-240] * 0.5])   # 5 ms eklenti gecikmesi
    assert V.gain_reduction_db(x, d) == pytest.approx(6.02, abs=0.1)
    thr = vm.auto_threshold(-16.0, 6.0, 4.0)
    y = _static_comp(x, thr, 4.0)
    assert 3.5 <= V.gain_reduction_db(x, y) <= 8.0                         # hedef 6 dB civari
    assert V.gain_reduction_db(np.zeros((SR, 2)), np.zeros((SR, 2))) is None
    X = np.fft.rfft(x, axis=0)
    f = np.fft.rfftfreq(len(x), 1 / SR)
    X[(f >= 5000) & (f <= 9000)] *= 10 ** (-6 / 20)
    ds = np.fft.irfft(X, len(x), axis=0).astype("float32")
    assert V.sibilant_drop_db(x, ds) == pytest.approx(6.0, abs=0.6)
    assert V.sibilant_drop_db(x, x * 0.3) == pytest.approx(0.0, abs=0.01)  # duz kazanc: azalma yok
    side = np.stack([x[:, 0], np.roll(x[:, 0], 300)], 1)
    assert V.width_pct(side) > 10
    assert not V.finite_ok(np.array([[0.0, np.nan]]))
    assert V.style_traits([{"style_role": "comp"}, {"style_role": "deess", "bypass": True}]) == {"comp": True, "deess": False, "wide": False}


def test_verify_expectations_and_summary(V, tmp_path, monkeypatch):
    tr = {"comp": True, "deess": True, "wide": True}
    good = {"finite": True, "tp_out": -1.2, "gr_db": 5.5, "sib_drop_db": 3.0, "width_pct": 25.0, "width_in_pct": 0.0,
            "preview_warm_s": 0.8}
    assert V.check_style(good, tr) == []
    bad = dict(good, finite=False, tp_out=0.7, gr_db=0.3, sib_drop_db=0.2, width_pct=1.0, preview_warm_s=2.4)
    fl = V.check_style(bad, tr)
    assert len(fl) == 6 and any("NaN" in x for x in fl) and any("kazanç" in x for x in fl) and any("önizleme" in x for x in fl)
    assert V.check_style(dict(good, gr_db=14.0), {"comp": True})[0].startswith("kazanç azaltma 14.0")
    assert V.check_style(dict(good, gr_db=None), {"comp": False}) == []
    assert V.check_bounce({"lufs": -14.3, "tp": -1.05}) == []
    assert len(V.check_bounce({"lufs": -12.0, "tp": -0.2})) == 2
    rep = {"report_path": "x.json", "params": {"OTT": {"ok": 5, "total": 6, "rows": [{"name": "depth", "ok": False, "want": 35, "text": "100", "error": "readback_mismatch"}], "missing_names": []}},
           "styles": [dict(good, id="hard", mode="vst", flags=[]), dict(bad, id="soft", mode="builtin", flags=fl)],
           "bounce": {"lufs": -14.1, "tp": -1.1, "flags": []}}
    txt = V.summarize(rep)
    assert "5/6" in txt and "OTT: 1 hatalı" in txt and "1 beklenti dışı" in txt and "Bounce: -14.1 LUFS" in txt
    out = tmp_path / "r.json"
    import builtins
    real_import = builtins.__import__

    def no_pb(name, *a, **kw):                    # Windows'ta pedalboard var: "yok" durumu zorlanir
        if name == "pedalboard" or name.startswith("pedalboard."):
            raise ImportError("test: pedalboard yok")
        return real_import(name, *a, **kw)
    monkeypatch.setattr(builtins, "__import__", no_pb)
    assert V.main(["--out", str(out)]) == 0                                # pedalboard yok -> atlandi
    d = json.loads(out.read_text(encoding="utf-8"))
    assert d["skipped"] is True and "pedalboard" in d["reason"]


def test_verify_test_values_cover_styles(V, vm):
    for key in vm.PLUGINS:
        vals = V._test_values_for(key)
        ref = vm.reference()[vm.ref_name(key)]
        assert vals and all(k in ref for k in vals), key
        p = MockPlugin(vm.ref_name(key))
        res = vm.apply_values(p, vals, vm.ref_name(key))
        assert all(r["ok"] for r in res), (key, [r for r in res if not r["ok"]][:3])


def test_verify_comp_only_strips_makeup(V, st):
    r = st.resolve("hard", plug("MJUCjr"), 50, True, 120, nolookup)
    co = V._comp_only(r["fx"])
    assert len(co) == 1 and co[0]["values"]["makeup"] == 0.0 and co[0]["values"]["compress"] > 0
    assert next(f for f in r["fx"] if f.get("vst_key") == "mjuc")["values"]["makeup"] > 0      # asil zincir degismedi


# ---------------- 01.12: Windows dogrulamasindan cikan duzeltmeler ----------------
def test_np_limiter_ceiling_and_transparency():
    """JUCE pb.Limiter makeup + sert kirpma yapiyordu; np_limiter tavani asmaz, altindaki sese dokunmaz."""
    from app.core import beat_fx, beat_analysis as ba
    rng = np.random.default_rng(4)
    t = np.arange(SR * 6) / SR
    x = np.stack([0.3 * np.sin(2 * np.pi * 150 * t)] * 2, 1) + 0.03 * rng.standard_normal((len(t), 2))
    x = x.astype("float32")
    for k in range(30):
        i = int(rng.integers(0, len(t) - 400))
        x[i:i + 300] *= 3.5
    for c in (-1.0, -3.0, -6.0):
        y = beat_fx.np_limiter(x, SR, c, 80.0)
        assert ba.true_peak_db(y) <= c + 0.05
        assert y.shape == x.shape and np.all(np.isfinite(y))
    q = (0.1 * np.sin(2 * np.pi * 220 * t))[:, None].repeat(2, 1).astype("float32")
    assert np.array_equal(beat_fx.np_limiter(q, SR, -1.0), q)
    # tepeden uzaktaki ornekler degismez (tutma + rampa disi)
    z = np.zeros((SR * 2, 2), "float32")
    z[SR] = 0.99
    zz = 0.2 * np.sin(2 * np.pi * 100 * np.arange(SR * 2) / SR)
    z += zz[:, None].astype("float32")
    y = beat_fx.np_limiter(z, SR, -6.0, 50.0)
    assert np.allclose(y[:SR // 2], z[:SR // 2]) and np.allclose(y[-SR // 3:], z[-SR // 3:])


def test_limiter_fx_routes_to_numpy_and_live_approx(monkeypatch):
    from app.core import beat_fx, beat_analysis as ba
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", False)
    t = np.arange(SR * 2) / SR
    x = np.stack([0.9 * np.sin(2 * np.pi * 200 * t)] * 2, 1).astype("float32")
    y, info = beat_fx.process(x, SR, [{"type": "limiter", "threshold_db": -6.0, "release_ms": 60.0}])
    assert info["applied"] == 1 and not info["skipped"] and ba.true_peak_db(y) <= -5.95
    assert "limiter" in beat_fx.CUSTOM_FX

    class Comp:
        def __init__(self, **kw): self.kw = kw

    class Clip(Comp):
        pass
    fake = type("pb", (), {"Compressor": Comp, "Clipping": Clip})
    plugins, _, skipped = beat_fx.build_plugins(fake, [{"type": "limiter", "threshold_db": -2.0, "release_ms": 90.0}])
    assert not skipped and isinstance(plugins[0], Comp) and plugins[0].kw["threshold_db"] == -2.0
    assert plugins[0].kw["ratio"] >= 20 and isinstance(plugins[1], Clip) and plugins[1].kw["threshold_db"] == -2.0
    h1 = beat_fx.chain_hash([{"type": "limiter", "threshold_db": -1.0}])
    assert beat_fx.CHAIN_HASH_VER >= 2 and len(h1) == 16


def test_builtin_comp_threshold_bisects_on_excerpt(vm):
    """Kesit + pedalboard varsa esik ikili aramayla bulunur: sahte kompresor (gercek GR egrisi) ile hedef tutar."""
    t = np.arange(SR * 4) / SR
    env = 0.02 + 0.2 * (np.sin(2 * np.pi * 0.7 * t) > 0)
    x = (env * np.sin(2 * np.pi * 220 * t)).astype("float32")
    key = vm.register_det(x, SR)

    class Comp:
        def __init__(self, threshold_db, ratio, attack_ms, release_ms):
            self.t, self.r = threshold_db, ratio

    class Board:
        def __init__(self, plugins): self.c = plugins[0]

        def __call__(self, a, sr):
            lv = 20 * np.log10(np.maximum(np.abs(a), 1e-9)) + 4.0     # peak dedektor gibi +4 dB gorur
            over = np.maximum(0.0, lv - self.c.t)
            return a * 10 ** (-(over * (1 - 1 / self.c.r)) / 20)
    fake = type("pb", (), {"Compressor": Comp, "Pedalboard": Board})
    ctx = {"level_db": vm.measure_level(x, SR)["loud_db"], "det_key": key}
    for g, r in ((4.0, 3.0), (7.0, 5.0)):
        thr = vm.builtin_comp_threshold(ctx, g, r, 8.0, 90.0, pb=fake)
        y = Board([Comp(thr, r, 8.0, 90.0)])(x[None, :], SR)[0]
        assert vm.comp_gr_db(x, y, SR) == pytest.approx(g, abs=0.15)
    assert vm.builtin_comp_threshold(ctx, 0.0, 4.0, 8.0, 90.0, pb=fake) == 0.0
    # kesit yoksa model
    m = vm.builtin_comp_threshold({"level_db": -20.0}, 6.0, 4.0, 3.0, 90.0)
    assert m == pytest.approx(vm.auto_threshold(-20.0 + vm.d_model(3.0), 6.0, 4.0))
    assert vm.d_model(3.0) > vm.d_model(8.0) > vm.d_model(30.0) >= 1.0


def test_unloadable_plugin_falls_back(monkeypatch, tmp_path, st):
    """Graillon 3 pedalboard'da yuklenemiyor: ilk denemede kayda yazilir, tarz siradakine / yerlesige duser."""
    from app.core import beat_fx
    from app import paths
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path)
    monkeypatch.setattr(beat_fx, "_UNLOAD", None)
    vp = tmp_path / "Graillon 3.vst3"
    vp.write_bytes(b"x")

    class FakePb:
        @staticmethod
        def load_plugin(path):
            raise ImportError("Failed to load plugin as VST3Plugin. Errors were:\n\tVST3Plugin: Unable to scan plugin")
    with pytest.raises(beat_fx.PluginUnloadable):
        beat_fx.POOL.acquire(FakePb, str(vp))
    assert beat_fx.is_unloadable(str(vp))
    assert (tmp_path / "beat_settings" / "vst_unloadable.json").is_file()
    plugins = [{"name": "Auburn Sounds Graillon 3", "path": str(vp)}]
    assert "graillon" not in st.installed_map(plugins)
    import os
    os.utime(vp, (1, 1))                          # eklenti guncellendi -> yeniden denenir
    assert not beat_fx.is_unloadable(str(vp))
    beat_fx.mark_unloadable(str(vp), "scan failure")
    beat_fx.forget_unloadable(str(vp))
    assert not beat_fx.is_unloadable(str(vp))


def test_level_match_inserts_fixed_gain_before_limiter(monkeypatch, st, vm):
    """Zincir seviyeyi yariya indiriyorsa (-6.02 dB) limiter'dan once +6.02 dB sabit kazanc eklenir."""
    from app.core import beat_fx
    t = np.arange(SR * 12) / SR
    x = (0.1 * np.sin(2 * np.pi * 220 * t) * (1 + 0.5 * np.sin(2 * np.pi * 0.5 * t))).astype("float32")
    key = vm.register_det(x, SR)
    monkeypatch.setattr(beat_fx, "pedalboard_module", lambda: object())
    seen = []

    def fake_process(data, sr, fx_list, **kw):
        seen.append([f.get("type") for f in fx_list])
        return data * 0.5, {"applied": len(fx_list), "skipped": []}
    monkeypatch.setattr(beat_fx, "process", fake_process)
    st._LM_CACHE.clear()
    fx = [{"type": "compressor", "threshold_db": -20.0, "style_role": "comp"},
          {"type": "limiter", "threshold_db": -1.0, "style_role": "limit"}]
    out, g = st.level_match(fx, {"det_key": key})
    assert g == pytest.approx(6.02, abs=0.05)
    assert [f.get("style_role") for f in out] == ["comp", "autogain", "limit"] and out[1]["gain_db"] == g
    assert seen == [["compressor"]]                              # limiter olcume girmez
    out2, g2 = st.level_match(out, {"det_key": key})             # tekrar: onbellek, cift kazanc yok
    assert g2 == g and sum(1 for f in out2 if f.get("style_role") == "autogain") == 1 and len(seen) == 1
    assert st.level_match(fx, {"det_key": ""}) == (fx, None)     # kesit yok -> dokunma
    r = st.resolve("temiz_trap", [], 50, False, 120, level_db={"loud_db": -22.0, "det_key": key})
    assert r["level_match_db"] == pytest.approx(6.02, abs=0.05) and any("Seviye eşleme" in n for n in r["notes"])
    r0 = st.resolve("temiz_trap", [], 50, False, 120, level_db={"loud_db": -22.0, "det_key": key}, level_match_on=False)
    assert r0["level_match_db"] is None and not any(f.get("style_role") == "autogain" for f in r0["fx"])


def test_noreset_plugins_off_main_thread(monkeypatch, tmp_path):
    """IVGI2/MJUCjr is parcaciginda reset=True ile patliyordu: reset=False + on-dolgu + gecikme telafisi."""
    import threading
    from app.core import beat_fx
    vp = tmp_path / "IVGI2.vst3"
    vp.write_bytes(b"x")
    LAT = 4
    calls = []

    class Plg:
        def __init__(self):
            self.state = 0.0

        def __call__(self, x, sr, reset=True):
            calls.append((threading.current_thread() is threading.main_thread(), reset))
            if reset and threading.current_thread() is not threading.main_thread():
                raise RuntimeError(f"Plugin {vp} must be reloaded on the main thread. Please pass `reset=False`")
            y = np.concatenate([np.zeros((x.shape[0], LAT), "float32"), x[:, :-LAT]], axis=1) * 0.5
            if not reset:                                   # onceki islemeden kalan "kuyruk" ilk 0.2 sn'de
                y[:, :int(0.2 * sr)] += self.state
            self.state = 0.3
            return y if not reset else np.concatenate([y[:, LAT:], np.zeros((x.shape[0], LAT), "float32")], axis=1)

    class FakePb:
        @staticmethod
        def load_plugin(path):
            return Plg()
        Pedalboard = None
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", FakePb)
    monkeypatch.setattr(beat_fx, "NORESET", set())
    beat_fx.POOL.clear()
    t = np.arange(SR * 2) / SR
    x = np.stack([0.4 * np.sin(2 * np.pi * 330 * t) * (t > 0.3)] * 2, 1).astype("float32")
    ref, _ = beat_fx.process(x, SR, [{"type": "vst3", "path": str(vp)}])           # ana is parcacigi
    assert np.allclose(ref[:-LAT], x[:-LAT] * 0.5, atol=1e-6)
    got = {}

    def work():
        got["y"], got["info"] = beat_fx.process(x, SR, [{"type": "vst3", "path": str(vp)}])
        got["y2"], _ = beat_fx.process(x, SR, [{"type": "vst3", "path": str(vp)}])
    th = threading.Thread(target=work)
    th.start()
    th.join()
    assert got["info"]["applied"] == 1 and not got["info"]["skipped"]
    assert str(vp) in beat_fx.NORESET
    for k in ("y", "y2"):                                     # gecikme hizali, kuyruk on-dolguda kaldi
        assert np.allclose(got[k][:-LAT], ref[:-LAT], atol=1e-6)
    assert (False, False) in calls and calls.count((False, True)) == 1          # bir kez denendi, sonra dogrudan
    beat_fx.POOL.clear()


def test_xcorr_lag():
    from app.core import beat_fx
    rng = np.random.default_rng(3)
    a = rng.standard_normal(SR).astype("float32")
    for lag in (0, 4, 137):
        b = np.concatenate([np.zeros(lag, "float32"), a, np.zeros(500, "float32")])
        assert beat_fx._xcorr_lag(a, b, 512) == lag
    assert beat_fx._xcorr_lag(np.zeros(SR), np.zeros(SR + 10), 64) == 0
    s = np.sin(2 * np.pi * 330 * np.arange(SR) / SR)                     # periyodik: en erken tepe
    assert beat_fx._xcorr_lag(s, np.concatenate([np.zeros(4), s, np.zeros(9000)]), 8192) == 4


def test_all_vst_work_on_single_vst_thread(monkeypatch, tmp_path):
    """JUCE mesaj is parcacigi: yukleme, parametre okuma ve isleme hep ayni 'kami-vst' is parcaciginda."""
    import threading
    from app.core import beat_fx
    vp = tmp_path / "TDR Kotelnikov.vst3"
    vp.write_bytes(b"x")
    seen = []

    class Prm:
        raw_value, min_value, max_value, units, label = 0.5, 0.0, 1.0, "", ""

    class Plg:
        parameters = {"threshold": Prm()}
        raw_state = b"s"

        def __call__(self, x, sr, reset=True):
            seen.append(("proc", threading.current_thread().name))
            return x

    class FakePb:
        @staticmethod
        def load_plugin(path):
            seen.append(("load", threading.current_thread().name))
            return Plg()
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", FakePb)
    beat_fx.POOL.clear()
    x = np.zeros((SR // 10, 2), "float32")
    res = {}

    def worker(i):
        res[i] = beat_fx.process(x, SR, [{"type": "vst3", "path": str(vp)}])[1]
    ths = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    beat_fx.vst_params(str(vp), refresh=True)
    assert all(r["applied"] == 1 for r in res.values())
    assert seen and {name for _, name in seen} == {"kami-vst"}
    assert beat_fx.vst_run(lambda: threading.current_thread().name) == "kami-vst"
    assert beat_fx.vst_run(lambda: beat_fx.vst_run(lambda: 7)) == 7           # yeniden girisli
    with pytest.raises(ZeroDivisionError):
        beat_fx.vst_run(lambda: 1 / 0)                                        # hata cagirana iletilir
    beat_fx.POOL.clear()


def test_reset_silence_falls_back_and_drains(monkeypatch, tmp_path):
    """01.12 Windows: MDelay reset=True ile her ikinci cagrida tam sessiz cikiyordu. Sesli girise tam sessiz cikti
    -> sifirlamasiz yol + NORESET; sifirlamasiz yolda onceki kuyruk bosaltilir (hayalet yanki yok)."""
    from app.core import beat_fx
    vp = tmp_path / "MDelay.vst3"
    vp.write_bytes(b"x")

    class Dly:
        def __init__(self):
            self.n = 0
            self.tail = 0.0

        def __call__(self, x, sr, reset=True):
            if reset:
                self.n += 1
                self.tail = 0.0
                if self.n % 2 == 0:
                    return np.zeros_like(x)            # MDelay hatasi
            y = x.copy()
            if not reset and self.tail > 0:            # onceki kuyruk ilk ornekleri kirletir, her cagrida azalir
                y[:, :100] += self.tail
                self.tail *= 0.01
            self.tail = max(self.tail, float(np.max(np.abs(x))) * 0.5)
            return y

    class FakePb:
        @staticmethod
        def load_plugin(path):
            return Dly()
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", FakePb)
    monkeypatch.setattr(beat_fx, "NORESET", set())
    beat_fx.POOL.clear()
    x = np.zeros((SR, 2), "float32")
    x[SR // 2] = 0.8
    outs = [beat_fx.process(x, SR, [{"type": "vst3", "path": str(vp)}])[0] for _ in range(4)]
    assert all(float(np.max(np.abs(o))) == pytest.approx(0.8, abs=1e-6) for o in outs)
    assert str(vp) not in beat_fx.NORESET            # donusumlu sifirlama: ikinci reset=True denemesi yetti
    beat_fx.POOL.clear()

    class Dead(Dly):                                 # sifirlama hep sessiz: sifirlamasiz yol + bosaltma
        def __call__(self, x, sr, reset=True):
            if reset:
                return np.zeros_like(x)
            return Dly.__call__(self, x, sr, reset=False)
    vp2 = tmp_path / "Dead.vst3"
    vp2.write_bytes(b"x")
    FakePb.load_plugin = staticmethod(lambda path: Dead())
    outs = [beat_fx.process(x, SR, [{"type": "vst3", "path": str(vp2)}])[0] for _ in range(3)]
    assert all(float(np.max(np.abs(o))) == pytest.approx(0.8, abs=1e-6) for o in outs)
    assert str(vp2) in beat_fx.NORESET
    assert all(float(np.max(np.abs(o[:200]))) < 1e-4 for o in outs)    # bosaltma: hayalet kuyruk yok
    beat_fx.POOL.clear()


def test_noreset_keeps_delay_echo_time():
    """01.12 Windows (MDelay): sifirlamasiz yolun gecikme telafisi yankinin kendisini eklenti gecikmesi sanip
    siliyordu (375 -> 109 ms). Delay ciktisi korunur; kucuk gercek gecikme (4 ornek) yine telafi edilir."""
    from app.core import beat_fx

    class Delay:
        def __init__(self, d, dry):
            self.d, self.dry = d, dry

        def __call__(self, x, sr, reset=True):
            y = np.zeros_like(x)
            y[:, self.d:] = x[:, :-self.d]
            return y + (x * self.dry if self.dry else 0)
    rng = np.random.default_rng(1)
    x = np.zeros((2, SR * 2), "float32")
    x[:, SR // 4:SR // 4 + 2000] = rng.standard_normal(2000).astype("float32") * 0.3
    d = int(0.375 * SR)
    y = beat_fx._noreset_call(Delay(d, 0.0), x, SR)
    e = np.abs(y).max(axis=0)
    first = int(np.argmax(e > 0.05))
    assert abs(first - (SR // 4 + d)) <= 2                      # yanki 375 ms'de kaldi
    y2 = beat_fx._noreset_call(Delay(4, 0.0), x, SR)            # 4 orneklik gercek gecikme (IVGI2 gibi)
    assert np.allclose(y2[:, :-8], x[:, :-8], atol=1e-6)
