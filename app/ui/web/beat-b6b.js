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
        b.querySelector('[data-x="close"]').onclick = () => { b.hidden = true; if (id === "tag") drawTagLayer(); };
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

    // ---------------------------------------------------------------- 3) yapimci etiketi
    function beatLane() {
      const tr = (P()?.tracks || []).find((t) => t.role === "beat");
      return tr ? TL()?.contentEl?.()?.querySelector(`.kb-tl-lane[data-lane="${CSS.escape(tr.id)}"]`) : null;
    }
    function drawTagLayer() {
      const T = TL(), lane = beatLane();
      document.querySelectorAll(".kb-tag-layer").forEach((x) => x.remove());
      if (!T || !lane || !S.tags || S.boxes.tag?.hidden) return;
      const L = document.createElement("div");
      L.className = "kb-tag-layer";
      L.innerHTML = S.tags.map((c) => `<i class="kb-tag-mk ${S.tagSel[c.id] ? "on" : ""}" data-tag="${esc(c.id)}" style="left:${T.t2x(c.at)}px;width:${Math.max(4, T.t2x(c.at_end - c.at))}px"
        title="${esc(fmtT(c.at))} · güven %${Math.round(c.conf * 100)}${c.repeats ? ` · ${c.repeats} tekrar` : ""} — tıkla: aç/kapa">${S.tagSel[c.id] ? "✂" : ""}</i>`).join("");
      L.addEventListener("pointerdown", (e) => {
        const m = e.target.closest(".kb-tag-mk");
        if (!m) return;
        e.stopPropagation(); e.preventDefault();
        S.tagSel[m.dataset.tag] = !S.tagSel[m.dataset.tag];
        renderTagList(); drawTagLayer();
      });
      lane.appendChild(L);
    }
    function listen(a, b) {
      const T = TL();
      if (!T) return;
      T.stop?.();
      T.setPlayhead(Math.max(0, a - 0.5), false);
      T.play(Math.max(0, a - 0.5), { loop: null });
      clearTimeout(S.listenT);
      S.listenT = setTimeout(() => T.stop?.(), Math.max(800, (b - a + 1.0) * 1000));
    }
    function renderTagList() {
      const b = S.boxes.tag;
      if (!b) return;
      const list = b.querySelector('[data-g="list"]');
      if (!S.tags) { list.innerHTML = `<div class="kb-mut">Henüz tarama yok.</div>`; return; }
      if (!S.tags.length) { list.innerHTML = `<div class="kb-mut">Vokal kökünde aday olay bulunamadı.</div>`; return; }
      list.innerHTML = S.tags.map((c) => `
        <div class="kb-ver-row kb-tag-row ${S.tagSel[c.id] ? "sel" : ""}" data-id="${esc(c.id)}">
          <label class="kb-chk"><input type="checkbox" data-on="${esc(c.id)}" ${S.tagSel[c.id] ? "checked" : ""}><span>${esc(fmtT(c.at))}–${esc(fmtT(c.at_end))}</span></label>
          <span class="kb-mut">güven %${Math.round(c.conf * 100)}${c.repeats ? ` · ${c.repeats} tekrar` : " · tek"}</span>
          <button type="button" class="btn" data-play="${esc(c.id)}" title="Bu aralığı zaman çizelgesinde dinle">▶</button>
        </div>`).join("");
      list.querySelectorAll("[data-on]").forEach((x) => { x.onchange = () => { S.tagSel[x.dataset.on] = x.checked; renderTagList(); drawTagLayer(); }; });
      list.querySelectorAll("[data-play]").forEach((x) => { x.onclick = () => { const c = S.tags.find((z) => z.id === x.dataset.play); if (c) listen(c.at, c.at_end); }; });
    }
    async function openTag(anchorEl) {
      const p = P();
      if (!p) return;
      const b = box("tag", "Yapımcı etiketini temizle", 420);
      const body = b.querySelector(".kb-b6b-body");
      body.innerHTML = `
        <div class="kb-mut">Beat ayrılır (UVR, önbellekli); vokal kökünde belirgin ve <b>tekrar eden</b> sesler etiket adayı olur.
          Seçilenler beat'in işlenmiş kopyasında enstrüman köküyle değiştirilir (kaynak değişmez, geri alınabilir).</div>
        <label class="kb-chk"><input type="checkbox" data-g="ex"><span>Döngü bölgesi örnek etiket (benzerleri yüksek güvenle işaretlenir)</span></label>
        <div class="kb-pop-btns"><button type="button" class="btn" data-g="scan">Tara</button><button type="button" class="btn" data-g="cancel" hidden>İptal</button></div>
        ${PROG_HTML}
        <div class="kb-mut kb-b6b-warn" data-g="msg" hidden></div>
        <div class="kb-ver-list" data-g="list"></div>
        <label class="kb-ref-row"><span>Yöntem</span><select class="kb-sel" data-g="mode"><option value="inst">Enstrüman köküyle değiştir</option><option value="duck">Aralığı kıs (−24 dB)</option></select></label>
        <div class="kb-pop-btns"><button type="button" class="btn" data-g="clear">Temizliği kaldır</button><button type="button" class="btn ok" data-g="apply">Uygula</button></div>`;
      const q = (k) => body.querySelector(`[data-g="${k}"]`);
      const msg = (t) => { q("msg").hidden = !t; q("msg").textContent = t || ""; };
      q("scan").onclick = async () => {
        await host.flushSave?.();
        const lp = P()?.loop;
        const L = lp && q("ex").checked && Number(lp.end) - Number(lp.start) >= 0.2 ? [Number(lp.start), Number(lp.end)] : [null, null];
        q("scan").disabled = true; q("cancel").hidden = false; msg("");
        progRow(b, true, 0, "Başlıyor…");
        const r = await host.runJob("beat_tag_scan", [P().id, L[0], L[1]], () => pollProg(b)).catch((e) => ({ ok: false, message: String(e) }));
        q("scan").disabled = false; q("cancel").hidden = true; progRow(b, false);
        if (!r?.ok) { msg((r?.message || r?.error || "Tarama başarısız") + (r?.need_tool === "uvr" ? " (Kami ana pencere > Yapay zekâ araçları)" : "")); S.tags = null; renderTagList(); return; }
        S.tags = r.candidates || [];
        const applied = new Set((r.applied || []).filter((t) => t.on).map((t) => `${t.t0}|${t.t1}`));
        S.tagSel = {};
        S.tags.forEach((c) => { S.tagSel[c.id] = applied.size ? applied.has(`${c.t0}|${c.t1}`) : !!c.on; });
        msg(S.tags.some((c) => c.on) ? "" : "Tekrar eden etiket bulunamadı; adayları dinleyip elle seçebilirsin.");
        renderTagList(); drawTagLayer();
      };
      q("cancel").onclick = () => api()?.beat_b6b_cancel?.();
      const apply = async (tags, label) => {
        q("apply").disabled = q("clear").disabled = true;
        progRow(b, true, 0, "Uygulanıyor…");
        const r = await host.serverMutate(label, () => host.runJob("beat_tag_apply", [P().id, tags, q("mode").value], () => pollProg(b)));
        q("apply").disabled = q("clear").disabled = false; progRow(b, false);
        if (!r?.ok) { msg("Uygulanamadı: " + (r?.error || "?")); return; }
        host.setStatus(`${label} — ${r.info?.seconds_removed ?? 0} sn`);
        drawTagLayer();
      };
      q("apply").onclick = () => {
        if (!S.tags) { msg("Önce tara."); return; }
        const tags = S.tags.map((c) => ({ id: c.id, t0: c.t0, t1: c.t1, conf: c.conf, on: !!S.tagSel[c.id] }));
        if (!tags.some((t) => t.on)) { msg("Seçili aday yok."); return; }
        apply(tags, `Yapımcı etiketi temizlendi: ${tags.filter((t) => t.on).length} aralık`);
      };
      q("clear").onclick = () => apply([], "Yapımcı etiketi temizliği kaldırıldı");
      renderTagList();
      const rc = (anchorEl || document.body).getBoundingClientRect();
      place(b, rc.right + 8, rc.top);
      drawTagLayer();
    }

    // ---------------------------------------------------------------- 4) Sarkiyi bitir
    const ST_ICON = { ok: "✓", fix: "⚑", ask: "?", warn: "⚠", info: "ℹ" };
    async function openFinish(anchorEl) {
      const p = P();
      if (!p) return;
      const b = box("finish", "Şarkıyı bitir", 520);
      b.classList.add("kb-ver");
      const body = b.querySelector(".kb-b6b-body");
      body.innerHTML = `
        <div class="kb-mut">Önce kontrol listesi: her madde için durum + önerilen düzeltme. Onayladıklarını uygular (önce sürüm alınır,
          tek geri al), sonra bounce ve seçtiğin çıktılar. Sözler yalnız bildirilir, metin değişmez.</div>
        <div class="kb-b6b-items" data-n="items"><div class="kb-mut">Kontrol ediliyor…</div></div>
        <b>Çıktılar</b>
        <div class="kb-b6b-outs">
          ${[["instrumental", "Enstrümantal"], ["acapella", "Akapella"], ["live", "Canlı (TV track)"], ["stems", "Stem'ler"], ["clip", "TikTok/Reels kesiti"]]
            .map(([k, n]) => `<label class="kb-chk"><input type="checkbox" data-out="${k}"><span>${n}</span></label>`).join("")}
          <select class="kb-sel" data-n="fmt"><option value="wav24">WAV 24-bit</option><option value="flac">FLAC</option><option value="mp3">MP3 320</option><option value="m4a">M4A</option></select>
        </div>
        ${PROG_HTML}
        <div class="kb-b6b-sum" data-n="sum" hidden></div>
        <div class="kb-pop-btns"><button type="button" class="btn" data-n="recheck">Yeniden kontrol</button><button type="button" class="btn ok" data-n="go" disabled>Onayla ve bitir</button></div>`;
      const q = (k) => body.querySelector(`[data-n="${k}"]`);
      const rc = (anchorEl || document.body).getBoundingClientRect();
      place(b, rc.left - 300, rc.bottom + 6);
      const check = async () => {
        await host.flushSave?.();
        q("items").innerHTML = `<div class="kb-mut">Kontrol ediliyor (miks seviyesi ölçülüyor)…</div>`;
        q("go").disabled = true;
        const r = await host.runJob("beat_finish_check", [P().id]).catch(() => null);
        if (!r?.ok) { q("items").innerHTML = `<div class="kb-mut">Kontrol yapılamadı: ${esc(r?.error || "?")}</div>`; return; }
        S.finish = r;
        q("items").innerHTML = r.items.map((i) => `
          <div class="kb-b6b-item st-${esc(i.status)}">
            <span class="kb-b6b-ic">${ST_ICON[i.status] || "·"}</span>
            <div><b>${esc(i.title)}</b> <span class="kb-mut">${esc(i.detail || "")}</span>
              ${i.fix ? `<div>${i.status === "fix" ? `<label class="kb-chk"><input type="checkbox" data-item="${esc(i.id)}" checked><span>${esc(i.fix)}</span></label>` : `<span>${esc(i.fix)}</span>`}</div>` : ""}
              ${i.status === "ask" && i.choices ? `<select class="kb-sel" data-ask="${esc(i.id)}"><option value="">— seç —</option>${i.choices.map((c) => `<option value="${esc(c.id)}">${esc(c.name)} (${c.lufs} LUFS)</option>`).join("")}</select>` : ""}
            </div></div>`).join("") + `<div class="kb-mut">${esc(r.summary || "")}</div>`;
        q("go").disabled = false;
      };
      q("recheck").onclick = check;
      q("go").onclick = async () => {
        const items = [...body.querySelectorAll("[data-item]")].filter((x) => x.checked).map((x) => x.dataset.item);
        body.querySelectorAll("[data-ask]").forEach((s) => { if (s.value) items.push({ id: s.dataset.ask, value: s.value }); });
        const kinds = [...body.querySelectorAll("[data-out]")].filter((x) => x.checked).map((x) => x.dataset.out);
        const outputs = kinds.length ? { kinds, format: q("fmt").value } : null;
        q("go").disabled = q("recheck").disabled = true;
        progRow(b, true, 0, "Başlıyor…");
        const r = await host.serverMutate("Şarkıyı bitir", () => host.runJob("beat_finish_apply", [P().id, items, outputs, true], () => pollProg(b)));
        q("go").disabled = q("recheck").disabled = false;
        progRow(b, false);
        const sum = q("sum");
        sum.hidden = false;
        if (!r?.ok) { sum.textContent = "Uygulanamadı: " + (r?.error || "?"); return; }
        sum.innerHTML = `<b>Bitti.</b> ${esc(r.summary || "")}${r.exports?.folder ? `<div class="kb-mut">Klasör: ${esc(r.exports.folder)}</div>` : ""}`
          + (r.exports?.warnings?.length ? `<div class="kb-mut">⚠ ${esc(r.exports.warnings.join(" · "))}</div>` : "");
        host.setStatus("Şarkıyı bitir: " + (r.summary || "tamam"));
        check();
      };
      check();
    }

    return {
      openFormant, openKeyTempo, openTag, openFinish,
      afterRender: () => drawTagLayer(),
      onProject: () => { S.tags = null; S.tagSel = {}; Object.values(S.boxes).forEach((b) => { b.hidden = true; }); drawTagLayer(); },
      clipHasFormant: (tr, c) => Math.abs(Number((c.formant || tr.formant || {}).semi) || 0) >= 0.01,
      transposeKey,
    };
  }

  root.BeatB6b = { create, transposeKey };
})(window);
