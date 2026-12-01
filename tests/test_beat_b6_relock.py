"""B6 (01.12): BPM degisince 'sync'li delay'ler yeniden kilitlenir; elle degistirilmis sure korunur (B2 EKSIK'i)."""
import pytest

from app.core import beat_style as st, beat_studio as bs, beat_vstmap as vm


def _proj(bpm=120.0):
    return {"id": "relock1", "name": "t", "bpm": bpm, "tracks": [
        {"id": "v1", "fx": [{"type": "delay", "delay_seconds": 0.375, "feedback": 0.3, "mix": 0.2, "sync": "1/8d"},
                            {"type": "vst3", "path": "C:/x/MDelay.vst3", "name": "MDelay", "vst_key": "mdelay",
                             "sync": "1/4", "values": {"delay_tap_1": 500.0, "feedback_tap_1": -9.9}},
                            {"type": "compressor", "threshold_db": -20.0}],
         "clips": [{"id": "c1", "fx": [{"type": "delay", "delay_seconds": 0.25, "sync": "1/8"}]}]}],
        "buses": [{"id": "delay", "fx": [{"type": "delay", "delay_seconds": 0.5, "mix": 1.0, "sync": "1/4"}]}]}


def test_relock_follows_bpm_and_is_idempotent():
    p = _proj(120.0)
    st.relock_delays(p)                                     # ilk kilit: damga
    p["bpm"] = 90.0
    assert st.relock_delays(p) == 4
    tr = p["tracks"][0]
    assert tr["fx"][0]["delay_seconds"] == pytest.approx(vm.note_ms(90, "1/8d") / 1000)
    assert tr["fx"][1]["values"]["delay_tap_1"] == pytest.approx(vm.note_ms(90, "1/4"))
    assert tr["clips"][0]["fx"][0]["delay_seconds"] == pytest.approx(vm.note_ms(90, "1/8") / 1000)
    assert p["buses"][0]["fx"][0]["delay_seconds"] == pytest.approx(vm.note_ms(90, "1/4") / 1000)
    assert tr["fx"][2] == {"type": "compressor", "threshold_db": -20.0}
    assert st.relock_delays(p) == 0                         # idempotent


def test_manual_edit_breaks_lock_and_is_kept():
    p = _proj(120.0)
    st.relock_delays(p)
    p["tracks"][0]["fx"][0]["delay_seconds"] = 0.333        # kullanici elle degistirdi
    p["tracks"][0]["fx"][1]["values"]["delay_tap_1"] = 420.0
    p["bpm"] = 100.0
    st.relock_delays(p)
    f0, f1 = p["tracks"][0]["fx"][0], p["tracks"][0]["fx"][1]
    assert f0["delay_seconds"] == 0.333 and "sync" not in f0 and "sync_ms" not in f0
    assert f1["values"]["delay_tap_1"] == 420.0 and "sync" not in f1
    assert p["tracks"][0]["clips"][0]["fx"][0]["delay_seconds"] == pytest.approx(vm.note_ms(100, "1/8") / 1000)


def test_save_project_relocks_and_returns_project(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, "projects_dir", lambda: tmp_path)
    p = _proj(120.0)
    r = bs.save_project(p)
    assert r["ok"]
    p["bpm"] = 140.0
    r = bs.save_project(p)
    assert r.get("relocked") and r["project"]["tracks"][0]["fx"][0]["delay_seconds"] == pytest.approx(
        vm.note_ms(140, "1/8d") / 1000)
    r = bs.save_project(p)
    assert not r.get("relocked")
