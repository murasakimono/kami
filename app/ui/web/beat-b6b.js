/* Kami Beat B6b: formant (klip / kanal), beat Ton / Tempo penceresi, yapimci etiketi temizleme, "Sarkiyi bitir".
   Is mantigi Python'da (beat_formant / beat_beatproc / beat_finish). Bu dosya:
   - formant: klip sag tik "Formant…" kutusu (kaydirici + "Formanti koru" + kanalin tumu) -> host.edit (tek geri al)
   - Ton / Tempo: beat kanali basligi -> api.beat_set_beat_key_tempo (arka plan isi, ilerleme + iptal) -> serverMutate
   - Etiket: tara (UVR) -> adaylar listede + beat seridinde isaret (tikla: ac/kapa, ▶ dinle) -> uygula / kaldir
   - Sarkiyi bitir: kontrol listesi -> onaylanan maddeler + ciktilar -> uygula (surum, bounce, ciktilar) -> ozet
   host: { api(), getProj(), TL(), edit(label, fn), runJob(name, args, onTick), serverMutate(label, fn), setStatus(t),
           flushSave(), esc(s) } */
(function (root) {
  "use strict";

  const NOTES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"];
  const FLAT = { Db: "C#", Eb: "D#", Gb: "F#", Ab: "G#", Bb: "A#" };
  function transposeKey(key, semi) {
    const m = /^\s*([A-Ga-g])([#b]?)\s*(m(?!aj)|min|minor)?/.exec(String(key || ""));
    if (!m) return key || "—";
    let n = m[1].toUpperCase() + (m[2] || "");
    n = FLAT[n] || n;
    const i = NOTES.indexOf(n);
    if (i < 0) return key;
    return NOTES[(i + Math.round(semi) + 120) % 12] + (m[3] ? "m" : "");
  }
  function fmtT(t) { t = Math.max(0, Number(t) || 0); return `${Math.floor(t / 60)}:${(t % 60).toFixed(1).padStart(4, "0")}`; }

  function create(host) {
    const api = () => host.api();
    const P = () => host.getProj();
    const TL = () => host.TL();
    const esc = host.esc || ((s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])));
    const S = { tags: null, tagSel: {}, finish: null, boxes: {} };

    // ---------------------------------------------------------------- ortak kutu
    function box(id, title, width) {
      let b = S.boxes[id];
      if (!b) {
        b = document.createElement("div");
        b.className = "kb-refbox kb-b6b";
        b.style.width = width + "px";
        b.setAttribute("role", "dialog");
        b.innerHTML = `<div class="kb-refbox-head"><b>${esc(title)}</b><button type="button" class="btn ic" data-x="close" title="Kapat">✕</button></div><div class="kb-b6b-body"></div>`;
        b.querySelector('[data-x="close"]').onclick = () => { b.hidden = true; };
        document.body.appendChild(b);
        S.boxes[id] = b;
      }
      return b;
    }
    function place(b, x, y) {
      b.hidden = false;
      const w = b.offsetWidth || 380, h = b.offsetHeight || 300;
      b.style.left = Math.max(8, Math.min(x, window.innerWidth - w - 12)) + "px";
      b.style.top = Math.max(8, Math.min(y, window.innerHeight - h - 12)) + "px";
    }
    function progRow(b, on, pct, text) {
      const r = b.querySelector(".kb-exp-prog");
      if (!r) return;
      r.hidden = !on;
      r.querySelector("span").textContent = text || "";
      r.querySelector("i").style.width = Math.max(3, Math.min(100, pct || 0)) + "%";
    }
    async function pollProg(b) {
      const r = await api()?.beat_b6b_progress?.().catch(() => null);
      if (r?.ok) progRow(b, true, r.pct, `${r.text || "Çalışıyor…"} %${r.pct}`);
    }
    const PROG_HTML = `<div class="kb-exp-prog" hidden><span class="kb-mut"></span><div class="kb-exp-bar"><i></i></div></div>`;

    // ---------------------------------------------------------------- 1) formant
    function formantOf(tr, c) {
      const f = (c && c.formant) || tr.formant || null;
      return { semi: Number(f?.semi) || 0, preserve: f ? f.preserve !== false : true, own: !!(c && c.formant), track: !!tr.formant };
    }
    function openFormant(tid, cid, x, y) {
      const p = P();
      const tr = p?.tracks?.find((t) => t.id === tid);
      const c = tr?.clips?.find((q) => q.id === cid);
      if (!tr) return;
      const b = box("formant", "Formant", 300);
      const f = formantOf(tr, c);
      const body = b.querySelector(".kb-b6b-body");
      body.innerHTML = `
        <div class="kb-mut">Perde değişmeden ses rengi: − derin / iri, + ince / genç. Render'da uygulanır (kaynak değişmez).</div>
        <label class="kb-ref-row"><span>Formant</span><input type="range" min="-6" max="6" step="0.5" value="${f.semi}" data-f="semi"><b data-f="lbl">${f.semi > 0 ? "+" : ""}${f.semi.toFixed(1)}</b></label>
        <label class="kb-chk"><input type="checkbox" data-f="pres" ${f.preserve ? "checked" : ""}><span>Formantı koru (ton düzeltme / yarım ton kaydırmada)</span></label>
        <label class="kb-chk"><input type="checkbox" data-f="all" ${c ? (f.track && !f.own ? "checked" : "") : "checked disabled"}><span>Kanalın tümüne (sonraki kayıtlar dahil)</span></label>
        <div class="kb-pop-btns"><button type="button" class="btn" data-f="reset">Sıfırla</button></div>`;
      const q = (k) => body.querySelector(`[data-f="${k}"]`);
      const apply = (semi, pres, all, label) => {
        host.edit(label, () => {
          const t2 = P()?.tracks?.find((t) => t.id === tid);
          if (!t2) return;
          const val = (Math.abs(semi) < 0.01 && pres) ? null : { semi: Math.round(semi * 2) / 2, preserve: !!pres };
          if (all || !cid) {
            if (val) t2.formant = val; else delete t2.formant;
            if (cid) { const c2 = t2.clips.find((z) => z.id === cid); if (c2) delete c2.formant; }
          } else {
            t2.clips = t2.clips.map((z) => {
              if (z.id !== cid && !(c?.stack_id && z.stack_id === c.stack_id)) return z;
              const nz = Object.assign({}, z);
              if (val) nz.formant = val; else delete nz.formant;
              return nz;
            });
          }
        });
      };
      q("semi").oninput = () => { const v = +q("semi").value; q("lbl").textContent = `${v > 0 ? "+" : ""}${v.toFixed(1)}`; };
      q("semi").onchange = () => apply(+q("semi").value, q("pres").checked, q("all").checked, `Formant ${(+q("semi").value > 0 ? "+" : "") + q("semi").value}`);
      q("pres").onchange = () => apply(+q("semi").value, q("pres").checked, q("all").checked, q("pres").checked ? "Formantı koru: açık" : "Formantı koru: kapalı");
      q("all").onchange = () => apply(+q("semi").value, q("pres").checked, q("all").checked, q("all").checked ? "Formant: kanalın tümü" : "Formant: yalnız klip");
      q("reset").onclick = () => { q("semi").value = 0; q("lbl").textContent = "0.0"; q("pres").checked = true; apply(0, true, q("all").checked, "Formant sıfırlandı"); };
      place(b, x ?? window.innerWidth / 2 - 150, y ?? 120);
    }

    // ---------------------------------------------------------------- 2) Ton / Tempo
    async function openKeyTempo(anchorEl) {
      const p = P();
      if (!p) return;
      await host.flushSave?.();
      const info = await api()?.beat_beat_kt_info?.(p.id).catch(() => null);
      const kt = info?.ok ? info : { bpm: p.bpm, key: p.key, bpm0: p.bpm, key0: p.key, semi: 0, pct: 100, vocal_clips: 0, has_beat: true };
      const b = box("kt", "Beat: Ton / Tempo", 380);
      const body = b.querySelector(".kb-b6b-body");
      body.innerHTML = `
        <div class="kb-b6b-now"><span>Şimdi</span><b data-k="now">${Number(kt.bpm).toFixed(1)} BPM · ${esc(kt.key || "—")}</b>
          <span class="kb-mut">ilk: ${Number(kt.bpm0).toFixed(1)} BPM · ${esc(kt.key0 || "—")}</span></div>
        <label class="kb-ref-row"><span>Ton</span><input type="range" min="-6" max="6" step="1" value="${Math.round(kt.semi || 0)}" data-k="semi"><b data-k="semiLbl"></b></label>
        <label class="kb-ref-row"><span>Tempo</span><input type="number" min="${(kt.bpm0 * 0.5).toFixed(1)}" max="${(kt.bpm0 * 2).toFixed(1)}" step="0.5" value="${Number(kt.bpm).toFixed(1)}" data-k="bpm"><span>BPM</span>
          <input type="number" min="50" max="200" step="1" value="${Number(kt.pct || 100).toFixed(0)}" data-k="pct"><span>%</span></label>
        <label class="kb-ref-row"><span>Vokaller</span><select class="kb-sel" data-k="voc">
          <option value="keep">Yerinde kalsın (önerilen)</option><option value="move">Başlangıçları yeni tempoya taşı</option>
          <option value="stretch">Taşı + ritme oturt (B4)</option></select></label>
        <div class="kb-mut" data-k="note">${kt.vocal_clips ? `${kt.vocal_clips} vokal klip eski tempo/tonda kaydedildi: varsayılan olarak yerinde kalır.` : "Bölümler, ızgara, döngü ve beat klipleri tempoyla orantılı ölçeklenir."}
          Rubber Band (yüksek kalite), kaynak dosya değişmez; işlem öncesi sürüm alınır, geri alınabilir.</div>
        ${PROG_HTML}
        <div class="kb-pop-btns"><button type="button" class="btn" data-k="orig">Orijinale dön</button>
          <button type="button" class="btn" data-k="cancel" hidden>İptal</button><button type="button" class="btn ok" data-k="go">Uygula</button></div>`;
      const q = (k) => body.querySelector(`[data-k="${k}"]`);
      const lbl = () => { const s = +q("semi").value; q("semiLbl").textContent = `${s > 0 ? "+" : ""}${s} → ${transposeKey(kt.key0, s)}`; };
      lbl();
      q("semi").oninput = lbl;
      q("bpm").oninput = () => { q("pct").value = ((+q("bpm").value / kt.bpm0) * 100).toFixed(1); };
      q("pct").oninput = () => { q("bpm").value = ((+q("pct").value / 100) * kt.bpm0).toFixed(1); };
      const run = async (semi, bpm) => {
        q("go").disabled = q("orig").disabled = true;
        q("cancel").hidden = false;
        progRow(b, true, 0, "Başlıyor…");
        const r = await host.serverMutate(`Beat: ${semi > 0 ? "+" : ""}${semi} yarım ton · ${(+bpm).toFixed(1)} BPM`,
          () => host.runJob("beat_set_beat_key_tempo", [P().id, semi, bpm, null, q("voc").value], () => pollProg(b)));
        q("go").disabled = q("orig").disabled = false;
        q("cancel").hidden = true;
        progRow(b, false);
        if (!r?.ok) { host.setStatus("Ton/tempo uygulanamadı: " + (r?.error || "?")); return; }
        const i = r.info || {};
        q("now").textContent = `${Number(i.bpm).toFixed(1)} BPM · ${i.key || "—"}`;
        host.setStatus(`Beat ${Number(i.bpm).toFixed(1)} BPM, ${i.key || "—"} — ${i.scaled?.sections || 0} bölüm ölçeklendi${(i.warnings || []).length ? " · ⚠ " + i.warnings.join(" ") : ""}`);
      };
      q("go").onclick = () => run(+q("semi").value, +q("bpm").value);
      q("orig").onclick = () => run(0, kt.bpm0);
      q("cancel").onclick = () => api()?.beat_b6b_cancel?.();
      const rc = (anchorEl || document.body).getBoundingClientRect();
      place(b, rc.right + 8, rc.top);
    }

    return {
      openFormant, openKeyTempo,
      afterRender: () => {},
      onProject: () => { Object.values(S.boxes).forEach((b) => { b.hidden = true; }); },
      clipHasFormant: (tr, c) => Math.abs(Number((c.formant || tr.formant || {}).semi) || 0) >= 0.01,
      transposeKey,
    };
  }

  root.BeatB6b = { create, transposeKey };
})(window);
