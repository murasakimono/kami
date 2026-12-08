/* Kami Beat B8a: edit / mashup studyosu — mashup katmani, sample cevirme asistani, chop pedi, drop araclari.
   Is mantigi Python'da (beat_flip / beat_drop; MCP ile ayni cekirdek, kb_undo + arayuz geri al). Bu dosya:
   - Katman ekle: dosya sec -> secenekler (tumu / yalniz vokal / yalniz enstruman, eslesme, konum) -> beat_mashup_add
     (arka plan isi; ilerleme beat_b8_progress) -> serverMutate (tek geri al adimi)
   - Katman ayari: sample kanali basligindaki "Eşleşme" -> eslesme ac/kapa, yarim ton / tempo ince ayari, kaydirma, part
   - Sample cevir: dosya -> beat_sample_analyze (BPM, ton, guven, olcu basi, dongu adaylari; ▶ dinle) -> klip ya da ped
   - Chop pedi: 4x4 ped, klavye 1-4 / Q-R / A-F / Z-V (Web Audio: cozulmus tampon, AudioBufferSourceNode — tetikleme
     anlik; ters = tamponun ters kopyasi, perde = playbackRate), dilim basina ters / kazanc / perde, kayit -> "Kaydet"
     (beat_chop_write: izgaraya kuantize klip dizisi; render tek yoldan, perde render'da sureyi korur: PitchShift)
   - Drop araclari: zaman cizelgesi secili bolge sag tik "Drop araçları ›" -> parametre kutusu -> beat_drop_apply
   host: { api(), getProj(), TL(), runJob(name, args, onTick), serverMutate(label, fn), setStatus(t), esc(s) } */
(function (root) {
  "use strict";

  const PAD_KEYS = ["1", "2", "3", "4", "q", "w", "e", "r", "a", "s", "d", "f", "z", "x", "c", "v"];
  const PART_TR = { full: "Tümü", vocals: "Yalnız vokal", inst: "Yalnız enstrüman" };
  const DROP_TR = { sweep: "Filtre süpürmesi", sweep_hpf: "Filtre süpürmesi (HPF)", break: "Kırılma (kes)", break_dip: "Kırılma (kıs)",
    riser: "Riser", impact: "Impact", riser_impact: "Riser + impact", pump: "Sidechain pompası", saturate: "Saturasyon" };

  function create(host) {
    const api = () => host.api();
    const P = () => host.getProj();
    const TL = () => host.TL();
    const esc = host.esc || ((s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])));
    const S = { boxes: {}, flip: null, pad: { buf: null, path: "", rev: new Map(), rec: false, hits: [], t0Ctx: 0, t0Tl: 0, sel: 0, voices: [] } };

    // ---------------------------------------------------------------- ortak kutu + ilerleme
    function box(id, title, width) {
      let b = S.boxes[id];
      if (!b) {
        b = document.createElement("div");
        b.className = "kb-refbox kb-b6b kb-edit";
        b.style.width = width + "px";
        b.setAttribute("role", "dialog");
        b.innerHTML = `<div class="kb-refbox-head"><b>${esc(title)}</b><button type="button" class="btn ic" data-x="close" title="Kapat">✕</button></div><div class="kb-b6b-body"></div>`;
        b.querySelector('[data-x="close"]').onclick = () => { b.hidden = true; if (id === "pad") stopPad(); };
        document.body.appendChild(b);
        S.boxes[id] = b;
      }
      return b;
    }
    function place(b, x, y) {
      b.hidden = false;
      const w = b.offsetWidth || 380, h = b.offsetHeight || 300;
      b.style.left = Math.max(8, Math.min(x ?? (window.innerWidth - w) / 2, window.innerWidth - w - 12)) + "px";
      b.style.top = Math.max(8, Math.min(y ?? 90, window.innerHeight - h - 12)) + "px";
    }
    const PROG_HTML = `<div class="kb-exp-prog" hidden><span class="kb-mut"></span><div class="kb-exp-bar"><i></i></div></div>`;
    function progRow(b, on, pct, text) {
      const r = b.querySelector(".kb-exp-prog");
      if (!r) return;
      r.hidden = !on;
      r.querySelector("span").textContent = text || "";
      r.querySelector("i").style.width = Math.max(3, Math.min(100, pct || 0)) + "%";
    }
    async function pollProg(b) {
      const r = await api()?.beat_b8_progress?.().catch(() => null);
      if (r?.ok) progRow(b, true, r.pct, `${r.text || "Çalışıyor…"} %${r.pct}`);
    }
    function playhead() { const tl = TL(); return Math.max(0, Number(tl?.getPlayhead?.() ?? 0) || 0); }
    function errText(r) {
      if (r?.need_tool === "uvr") return (r.error || "UVR gerekli.") + " (Kami > Ayarlar > Yapay zekâ araçları)";
      return r?.error || "bilinmeyen hata";
    }

    // ---------------------------------------------------------------- Web Audio yardimcilari
    const bufCache = new Map();
    async function decode(path) {
      if (bufCache.has(path)) return bufCache.get(path);
      const m = await api()?.beat_media_url?.(path).catch(() => null);
      if (!m?.ok) throw new Error("url");
      const ab = await fetch(m.direct_url || m.url).then((x) => x.arrayBuffer());
      const buf = await TL().audioCtx().decodeAudioData(ab);
      bufCache.set(path, buf);
      return buf;
    }
    let audition = null;
    function stopAudition() { try { audition?.stop(); } catch {} audition = null; }
    async function playSegment(path, t0, t1) {
      stopAudition();
      const buf = await decode(path).catch(() => null);
      if (!buf) { host.setStatus("Ses çözülemedi."); return; }
      const ctx = TL().audioCtx();
      const src = ctx.createBufferSource();
      src.buffer = buf;
      src.connect(ctx.destination);
      src.start(ctx.currentTime + 0.01, Math.max(0, t0), Math.max(0.05, t1 - t0));
      audition = src;
    }

    // ---------------------------------------------------------------- 1) mashup katmani
    async function openMashupAdd() {
      const p = P();
      if (!p) return;
      const pick = await api()?.beat_pick_audio?.();
      if (!pick?.path) return;
      const b = box("mash", "Mashup katmanı ekle", 360);
      const body = b.querySelector(".kb-b6b-body");
      const at = playhead();
      body.innerHTML = `
        <div class="kb-mut" title="${esc(pick.path)}">${esc(pick.path.split(/[\\/]/).pop())}</div>
        <label class="kb-ref-row"><span>Parça</span><select class="kb-sel" data-m="part"><option value="full">Tümü</option><option value="vocals">Yalnız vokal (UVR)</option><option value="inst">Yalnız enstrüman (UVR)</option></select></label>
        <label class="kb-chk"><input type="checkbox" data-m="match" checked><span>Ton ve tempoyu projeye eşle (${esc(String(p.bpm))} BPM, ${esc(p.key || "?")})</span></label>
        <label class="kb-chk"><input type="checkbox" data-m="align" checked><span>İlk ölçü başını ızgaraya hizala</span></label>
        <label class="kb-ref-row"><span>Konum</span><input type="number" step="0.1" min="0" value="${at.toFixed(2)}" data-m="at"><b>sn</b></label>
        ${PROG_HTML}
        <div class="kb-pop-btns"><button type="button" class="btn ok" data-m="go">Ekle</button></div>`;
      const q = (k) => body.querySelector(`[data-m="${k}"]`);
      q("go").onclick = async () => {
        q("go").disabled = true;
        progRow(b, true, 2, "Başlıyor…");
        const opts = { part: q("part").value, match: q("match").checked, align: q("align").checked, at: +q("at").value || 0 };
        const r = await host.serverMutate("", () => host.runJob("beat_mashup_add", [P().id, pick.path, opts], () => pollProg(b)));
        q("go").disabled = false;
        progRow(b, false);
        if (!r?.ok) { host.setStatus("Katman eklenemedi: " + errText(r)); return; }
        b.hidden = true;
        const i = r.info, pl = i.plan, m = i.meta;
        const half = pl.mult === 0.5 ? " (yarı tempo)" : pl.mult === 2 ? " (çift tempo)" : "";
        const kun = (pl.key_uncertain ? " — ton belirsiz: ton eşlemesi yapılmadı, katman ayarından yarım tonu seç" : "")
          + (pl.tempo_uncertain ? ` — tempo belirsiz (${m.bpm} / ${m.bpm_alt} BPM): tempo eşlenmedi, katman ayarından doğrusunu seç` : "");
        host.setStatus(`✓ Katman: ${m.bpm} BPM (güven ${(+m.bpm_conf).toFixed(2)}), ${m.key || "?"} (güven ${(+m.key_conf).toFixed(2)}) → oran ${(+pl.ratio).toFixed(3)}${half}, ton ${pl.semi > 0 ? "+" : ""}${pl.semi}${kun}`);
      };
      place(b);
    }

    function openLayer(tid, anchorEl) {
      const tr = P()?.tracks?.find((t) => t.id === tid);
      const m = tr?.mashup;
      if (!m) return;
      const b = box("layer", "Katman eşleşmesi", 360);
      const body = b.querySelector(".kb-b6b-body");
      body.innerHTML = `
        <div class="kb-b6b-now"><span class="kb-mut">Kaynak</span><b>${esc(String(m.bpm))} BPM · ${esc(m.key || "?")}</b><span class="kb-mut">güven ${(+m.bpm_conf).toFixed(2)} / ${(+m.key_conf).toFixed(2)}</span></div>
        ${m.key_uncertain ? `<div class="kb-b6b-warn">Ton belirsiz (güven &lt; 0.40): otomatik ton eşlemesi yapılmadı — yarım tonu kulağınla seç.</div>` : ""}
        ${m.bpm_uncertain ? `<div class="kb-b6b-warn">Tempo belirsiz: ${esc(String(m.bpm))} mı ${esc(String(m.bpm_alt))} mı ayırt edilemedi (3'lü ritim). Doğrusunu seç (yapımcı sayfasında yazıyorsa onu):</div>
        <label class="kb-ref-row"><span>Gerçek BPM</span><select class="kb-sel" data-l="bpmpick"><option value="0" ${!m.bpm_pick ? "selected" : ""}>Seçilmedi (tempo eşlenmez)</option>${[m.bpm, m.bpm_alt].filter(Boolean).map((v) => `<option value="${v}" ${+m.bpm_pick === +v ? "selected" : ""}>${v} BPM</option>`).join("")}</select></label>` : ""}
        <label class="kb-chk"><input type="checkbox" data-l="match" ${m.match !== false ? "checked" : ""}><span>Projeye eşle (oto: ${m.semi_auto > 0 ? "+" : ""}${m.semi_auto ?? 0} yt, ${m.mult === 0.5 ? "yarı tempo" : m.mult === 2 ? "çift tempo" : "aynı tempo"})</span></label>
        <label class="kb-ref-row"><span>Yarım ton</span><input type="range" min="-6" max="6" step="1" value="${+m.semi_fine || 0}" data-l="semi"><b data-l="semiL">${(+m.semi_fine || 0) > 0 ? "+" : ""}${+m.semi_fine || 0}</b></label>
        <label class="kb-ref-row"><span>Tempo</span><input type="range" min="-10" max="10" step="0.1" value="${+m.tempo_fine || 0}" data-l="tempo"><b data-l="tempoL">${(+m.tempo_fine || 0).toFixed(1)}%</b></label>
        <label class="kb-ref-row"><span>Kaydır</span><input type="range" min="-4" max="4" step="0.25" value="${+m.nudge_beats || 0}" data-l="nudge"><b data-l="nudgeL">${(+m.nudge_beats || 0).toFixed(2)} vuruş</b></label>
        <label class="kb-ref-row"><span>Parça</span><select class="kb-sel" data-l="part">${Object.entries(PART_TR).map(([k, v]) => `<option value="${k}" ${m.part === k ? "selected" : ""}>${v}</option>`).join("")}</select></label>
        ${PROG_HTML}
        <div class="kb-pop-btns"><button type="button" class="btn ok" data-l="go">Uygula</button></div>`;
      const q = (k) => body.querySelector(`[data-l="${k}"]`);
      q("semi").oninput = () => { const v = +q("semi").value; q("semiL").textContent = `${v > 0 ? "+" : ""}${v}`; };
      q("tempo").oninput = () => { q("tempoL").textContent = `${(+q("tempo").value).toFixed(1)}%`; };
      q("nudge").oninput = () => { q("nudgeL").textContent = `${(+q("nudge").value).toFixed(2)} vuruş`; };
      q("go").onclick = async () => {
        q("go").disabled = true;
        progRow(b, true, 2, "Başlıyor…");
        const opts = { match: q("match").checked, semi_fine: +q("semi").value, tempo_fine: +q("tempo").value,
          nudge_beats: +q("nudge").value, part: q("part").value };
        if (q("bpmpick")) opts.bpm_pick = +q("bpmpick").value;
        const r = await host.serverMutate("Katman eşleşmesi güncellendi", () => host.runJob("beat_mashup_update", [P().id, tid, opts], () => pollProg(b)));
        q("go").disabled = false;
        progRow(b, false);
        if (!r?.ok) host.setStatus("Güncellenemedi: " + errText(r));
      };
      const rc = anchorEl?.getBoundingClientRect?.();
      place(b, rc ? rc.right + 8 : undefined, rc ? rc.top : undefined);
    }

    // ---------------------------------------------------------------- 2) sample cevirme asistani
    async function openFlip() {
      const pick = await api()?.beat_pick_audio?.();
      if (!pick?.path) return;
      const b = box("flip", "Sample çevirme asistanı", 440);
      const body = b.querySelector(".kb-b6b-body");
      body.innerHTML = `<div class="kb-mut">${esc(pick.path.split(/[\\/]/).pop())}</div>${PROG_HTML}<div data-f="res"></div>`;
      place(b);
      progRow(b, true, 10, "Analiz: BPM, ton, ölçü başı, döngüler…");
      const r = await host.runJob("beat_sample_analyze", [pick.path, false]);
      progRow(b, false);
      if (!r?.ok) { body.querySelector('[data-f="res"]').innerHTML = `<div class="kb-b6b-warn">${esc(errText(r))}</div>`; return; }
      S.flip = { path: pick.path, a: r };
      const loops = r.loops || [];
      body.querySelector('[data-f="res"]').innerHTML = `
        <div class="kb-b6b-now"><b>${esc(String(r.bpm))} BPM</b><span class="kb-mut">güven ${(+r.bpm_conf).toFixed(2)}</span>
          <b>${esc(r.key || "?")}</b><span class="kb-mut">${esc(r.camelot || "")} · güven ${(+r.key_conf).toFixed(2)}${r.key_uncertain ? " · ton belirsiz" : ""}</span></div>
        ${r.key_uncertain ? `<div class="kb-b6b-warn">Ton belirsiz — adaylar: ${esc((r.key_candidates || []).map((c) => c.key).join(" / ") || "?")}. Mashup'ta ton eşlemesi otomatik yapılmaz.</div>` : ""}
        <div class="kb-mut">İlk ölçü başı ${(+r.downbeat).toFixed(2)} sn · süre ${(+r.duration).toFixed(1)} sn</div>
        <div class="kb-edit-loops">${loops.length ? loops.map((c) => `
          <div class="kb-edit-loop" data-id="${esc(c.id)}">
            <button type="button" class="btn ic" data-a="play" title="Dinle">▶</button>
            <span><b>${esc(c.id)}</b> ${c.bars} ölçü · ${(+c.t0).toFixed(2)}–${(+c.t1).toFixed(2)} sn</span>
            <span class="kb-mut" title="tekrar ${c.repeat} · enerji ${c.energy}">puan ${(+c.score).toFixed(2)}</span>
            <button type="button" class="btn" data-a="clip" title="Projeye eşlenmiş klip (4 kez, çalma çizgisinde)">Klip ×4</button>
            <button type="button" class="btn" data-a="chop" title="Chop pedine kur">Ped</button>
          </div>`).join("") : `<div class="kb-mut">Döngü adayı bulunamadı (BPM güveni düşük olabilir).</div>`}</div>
        <label class="kb-chk"><input type="checkbox" data-f="match" checked><span>Projeye eşle (ton + tempo)</span></label>`;
      body.querySelector(".kb-edit-loops").onclick = async (e) => {
        const btn = e.target.closest("button");
        const row = e.target.closest(".kb-edit-loop");
        if (!btn || !row) return;
        const c = loops.find((x) => x.id === row.dataset.id);
        if (!c) return;
        const match = body.querySelector('[data-f="match"]').checked;
        if (btn.dataset.a === "play") playSegment(S.flip.path, c.t0, c.t1);
        else if (btn.dataset.a === "clip") {
          progRow(b, true, 2, "Döngü klibe…");
          const rr = await host.serverMutate(`Döngü ${c.id} → klip`, () => host.runJob("beat_mashup_add",
            [P().id, S.flip.path, { region: [c.t0, c.t1], repeats: 4, at: playhead(), match }], () => pollProg(b)));
          progRow(b, false);
          if (!rr?.ok) host.setStatus("Eklenemedi: " + errText(rr));
        } else if (btn.dataset.a === "chop") {
          await setupPad(S.flip.path, c.t0, c.t1, "equal", "1/16", match, b);
        }
      };
    }

    // ---------------------------------------------------------------- 3) chop pedi
    async function setupPad(path, t0, t1, mode, grid, match, progBox) {
      if (progBox) progRow(progBox, true, 2, "Ped kuruluyor…");
      const r = await host.serverMutate("Chop pedi kuruldu", () => host.runJob("beat_chop_setup",
        [P().id, path, t0, t1, mode || "equal", grid || "1/16", !!match, 0], () => progBox && pollProg(progBox)));
      if (progBox) progRow(progBox, false);
      if (!r?.ok) { host.setStatus("Ped kurulamadı: " + errText(r)); return; }
      openPad();
    }
    function chop() { return P()?.chop || null; }
    function reversed(i, s, buf) {
      const key = `${buf.length}:${i}:${s.t0}:${s.t1}`;
      if (S.pad.rev.has(key)) return S.pad.rev.get(key);
      const ctx = TL().audioCtx();
      const a = Math.floor(s.t0 * buf.sampleRate), z = Math.min(buf.length, Math.floor(s.t1 * buf.sampleRate));
      const out = ctx.createBuffer(buf.numberOfChannels, Math.max(1, z - a), buf.sampleRate);
      for (let ch = 0; ch < buf.numberOfChannels; ch++) {
        const src = buf.getChannelData(ch), dst = out.getChannelData(ch);
        for (let k = 0; k < dst.length; k++) dst[k] = src[z - 1 - k];
      }
      S.pad.rev.set(key, out);
      return out;
    }
    function trigger(i) {
      const ch = chop();
      const s = ch?.slices?.[i];
      const buf = S.pad.buf;
      if (!s || !buf) return;
      const ctx = TL().audioCtx();
      if (ctx.state === "suspended") ctx.resume();
      for (const v of S.pad.voices) { try { v.stop(); } catch {} }      // choke (mono): yeni vurus oncekini keser
      S.pad.voices = [];
      const src = ctx.createBufferSource();
      const g = ctx.createGain();
      g.gain.value = Math.pow(10, (+s.gain_db || 0) / 20);
      src.playbackRate.value = Math.pow(2, (+s.semi || 0) / 12);
      src.connect(g).connect(ctx.destination);
      const dur = s.t1 - s.t0;
      if (s.reverse) { src.buffer = reversed(i, s, buf); src.start(0, 0, dur); }
      else { src.buffer = buf; src.start(0, s.t0, dur); }
      S.pad.voices.push(src);
      const el = S.boxes.pad?.querySelector(`[data-pad="${i}"]`);
      if (el) { el.classList.add("hit"); setTimeout(() => el.classList.remove("hit"), 110); }
      if (S.pad.rec) {
        const tl = TL();
        const t = tl?.isPlaying?.() ? tl.getPlayhead() : S.pad.t0Tl + (ctx.currentTime - S.pad.t0Ctx);
        S.pad.hits.push({ slice: i, t: Math.max(0, t) });
        const n = S.boxes.pad?.querySelector('[data-p="nrec"]');
        if (n) n.textContent = `${S.pad.hits.length} vuruş`;
      }
    }
    function stopPad() { for (const v of S.pad.voices) { try { v.stop(); } catch {} } S.pad.voices = []; S.pad.rec = false; }
    async function openPad() {
      const ch = chop();
      if (!ch) { host.setStatus("Ped kurulu değil: Sample çevir → Ped ya da bölge seçip Chop."); return; }
      const b = box("pad", "Chop pedi", 420);
      const body = b.querySelector(".kb-b6b-body");
      const sl = ch.slices || [];
      body.innerHTML = `
        <div class="kb-mut">${sl.length} dilim (${ch.mode === "onset" ? "geçişlere göre" : "eşit " + esc(ch.grid)}) · tuşlar 1-4 / Q-R / A-F / Z-V · sağ tık = ters</div>
        <div class="kb-edit-pad">${PAD_KEYS.map((k, i) => {
          const s = sl[i];
          return `<button type="button" class="kb-edit-cell ${s ? "" : "off"} ${s?.reverse ? "rev" : ""} ${i === S.pad.sel ? "sel" : ""}" data-pad="${i}" ${s ? "" : "disabled"}>
            <kbd>${k.toUpperCase()}</kbd><span>${s ? (s.t1 - s.t0).toFixed(2) + " sn" : ""}</span>${s?.reverse ? "<i>⟲</i>" : ""}</button>`;
        }).join("")}</div>
        <div class="kb-edit-slice" data-p="slice"></div>
        <div class="kb-ref-row"><span>Böl</span><select class="kb-sel" data-p="mode"><option value="equal" ${ch.mode === "equal" ? "selected" : ""}>Eşit</option><option value="onset" ${ch.mode === "onset" ? "selected" : ""}>Geçişlere göre</option></select>
          <select class="kb-sel" data-p="grid"><option value="1/16" ${ch.grid === "1/16" ? "selected" : ""}>1/16</option><option value="1/8" ${ch.grid === "1/8" ? "selected" : ""}>1/8</option></select>
          <button type="button" class="btn" data-p="reslice">Yeniden böl</button></div>
        <div class="kb-ref-row"><button type="button" class="btn" data-p="rec">● Kayıt</button><span class="kb-mut" data-p="nrec">${S.pad.hits.length} vuruş</span>
          <label class="kb-chk"><input type="checkbox" data-p="choke" checked><span>Kes (mono)</span></label></div>
        ${PROG_HTML}
        <div class="kb-pop-btns"><button type="button" class="btn" data-p="clear">Vuruşları sil</button><button type="button" class="btn ok" data-p="save">Kaydet → zaman çizelgesi</button></div>`;
      const q = (k) => body.querySelector(`[data-p="${k}"]`);
      const drawSlice = () => {
        const s = chop()?.slices?.[S.pad.sel];
        q("slice").innerHTML = s ? `<b>Dilim ${S.pad.sel + 1}</b>
          <label class="kb-chk"><input type="checkbox" data-s="rev" ${s.reverse ? "checked" : ""}><span>Ters</span></label>
          <label class="kb-ref-row"><span>Kazanç</span><input type="range" min="-24" max="12" step="0.5" value="${s.gain_db}" data-s="gain"><b>${s.gain_db} dB</b></label>
          <label class="kb-ref-row"><span>Perde</span><input type="range" min="-12" max="12" step="1" value="${s.semi}" data-s="semi"><b>${s.semi > 0 ? "+" : ""}${s.semi}</b></label>` : "";
        const set = async (patch, label) => {
          const r = await host.serverMutate(label, () => api().beat_chop_slice(P().id, S.pad.sel, patch.reverse ?? null, patch.gain_db ?? null, patch.semi ?? null));
          if (r?.ok) openPad();
        };
        q("slice").querySelector('[data-s="rev"]')?.addEventListener("change", (e) => set({ reverse: e.target.checked }, `Dilim ${S.pad.sel + 1}: ${e.target.checked ? "ters" : "düz"}`));
        q("slice").querySelector('[data-s="gain"]')?.addEventListener("change", (e) => set({ gain_db: +e.target.value }, `Dilim ${S.pad.sel + 1}: ${e.target.value} dB`));
        q("slice").querySelector('[data-s="semi"]')?.addEventListener("change", (e) => set({ semi: +e.target.value }, `Dilim ${S.pad.sel + 1}: perde ${e.target.value}`));
      };
      drawSlice();
      const grid = body.querySelector(".kb-edit-pad");
      grid.onpointerdown = (e) => {
        const c = e.target.closest("[data-pad]");
        if (!c || c.disabled || e.button !== 0) return;
        S.pad.sel = +c.dataset.pad;
        trigger(S.pad.sel);
        grid.querySelectorAll(".sel").forEach((x) => x.classList.remove("sel"));
        c.classList.add("sel");
        drawSlice();
      };
      grid.oncontextmenu = async (e) => {
        const c = e.target.closest("[data-pad]");
        if (!c) return;
        e.preventDefault();
        const i = +c.dataset.pad, s = chop()?.slices?.[i];
        if (!s) return;
        const r = await host.serverMutate(`Dilim ${i + 1}: ${s.reverse ? "düz" : "ters"}`, () => api().beat_chop_slice(P().id, i, !s.reverse, null, null));
        if (r?.ok) openPad();
      };
      q("reslice").onclick = () => {
        const c = chop();
        const ratio = Number(c?.proc?.ratio) || 1;
        setupPad(c.orig, c.t0 * ratio, c.t1 * ratio, q("mode").value, q("grid").value, !!c.proc, b);
      };
      q("rec").onclick = () => {
        S.pad.rec = !S.pad.rec;
        if (S.pad.rec) { S.pad.t0Ctx = TL().audioCtx().currentTime; S.pad.t0Tl = playhead(); }
        q("rec").classList.toggle("pri", S.pad.rec);
        q("rec").textContent = S.pad.rec ? "■ Kaydı durdur" : "● Kayıt";
      };
      q("clear").onclick = () => { S.pad.hits = []; q("nrec").textContent = "0 vuruş"; };
      q("save").onclick = async () => {
        if (!S.pad.hits.length) { host.setStatus("Önce ● Kayıt ile pedlere bas."); return; }
        const hits = S.pad.hits.slice();
        const r = await host.serverMutate(`Chop: ${hits.length} vuruş yazıldı`, () => host.runJob("beat_chop_write",
          [P().id, hits, "", q("grid").value || "1/16", q("choke").checked]));
        if (!r?.ok) { host.setStatus("Yazılamadı: " + errText(r)); return; }
        S.pad.hits = [];
        q("nrec").textContent = "0 vuruş";
      };
      if (S.pad.path !== ch.path) {
        S.pad.buf = null;
        S.pad.rev.clear();
        S.pad.path = ch.path;
        S.pad.buf = await decode(ch.path).catch(() => null);
        if (!S.pad.buf) host.setStatus("Ped sesi çözülemedi.");
      }
      if (b.hidden) place(b);
    }
    document.addEventListener("keydown", (ev) => {
      const b = S.boxes.pad;
      if (!b || b.hidden || ev.repeat || ev.ctrlKey || ev.metaKey || ev.altKey) return;
      if (ev.target && /^(INPUT|TEXTAREA|SELECT)$/.test(ev.target.tagName) && ev.target.type !== "range" && ev.target.type !== "checkbox") return;
      const i = PAD_KEYS.indexOf(String(ev.key || "").toLowerCase());
      if (i < 0 || !chop()?.slices?.[i]) return;
      ev.preventDefault();
      ev.stopPropagation();
      trigger(i);
    }, true);

    // ---------------------------------------------------------------- 4) drop araclari
    function openDrop(tool, tid, t0, t1, x, y) {
      const p = P();
      if (!p) return;
      const b = box("drop", "Drop araçları", 330);
      const body = b.querySelector(".kb-b6b-body");
      const tr = p.tracks.find((t) => t.id === tid);
      const beatIds = p.tracks.filter((t) => t.role === "beat").map((t) => t.id);
      const others = p.tracks.filter((t) => t.id !== tid);
      const field = {
        sweep: `<label class="kb-ref-row"><span>Yön</span><select class="kb-sel" data-d="direction"><option value="down">Kapanır (build)</option><option value="up">Açılır</option></select></label>
          <label class="kb-ref-row"><span>Rezonans</span><input type="range" min="0" max="12" step="0.5" value="3" data-d="res_db"></label>`,
        sweep_hpf: `<label class="kb-ref-row"><span>Yön</span><select class="kb-sel" data-d="direction"><option value="up">İncelir (build)</option><option value="down">Dolar</option></select></label>
          <label class="kb-ref-row"><span>Rezonans</span><input type="range" min="0" max="12" step="0.5" value="3" data-d="res_db"></label>`,
        riser: `<label class="kb-ref-row"><span>Uzunluk</span><select class="kb-sel" data-d="bars"><option value="1">1 ölçü</option><option value="2" selected>2 ölçü</option><option value="4">4 ölçü</option></select></label>`,
        riser_impact: `<label class="kb-ref-row"><span>Uzunluk</span><select class="kb-sel" data-d="bars"><option value="1">1 ölçü</option><option value="2" selected>2 ölçü</option><option value="4">4 ölçü</option></select></label>`,
        pump: `<label class="kb-ref-row"><span>Derinlik</span><input type="range" min="1" max="24" step="0.5" value="8" data-d="depth_db"></label>
          <label class="kb-ref-row"><span>Bırakma</span><input type="range" min="40" max="600" step="10" value="180" data-d="release_ms"></label>
          <label class="kb-ref-row"><span>Sıklık</span><select class="kb-sel" data-d="rate"><option value="1">1/4</option><option value="0.5">1/8</option><option value="2">1/2</option></select></label>
          <label class="kb-ref-row"><span>Anahtar</span><select class="kb-sel" data-d="source"><option value="bpm">BPM (ızgara)</option>${others.map((t) => `<option value="kick:${esc(t.id)}">Kick: ${esc(t.name || t.id)}</option>`).join("")}</select></label>
          <label class="kb-chk"><input type="checkbox" data-d="whole"><span>Tüm kanala (bölge dışında da)</span></label>`,
        saturate: `<label class="kb-ref-row"><span>Sürüş</span><input type="range" min="1" max="30" step="0.5" value="8" data-d="drive_db"></label>`,
      }[tool] || "";
      body.innerHTML = `<div class="kb-b6b-now"><b>${esc(DROP_TR[tool] || tool)}</b><span class="kb-mut">${t0.toFixed(2)}–${t1.toFixed(2)} sn · ${esc(tr?.name || tid)}</span></div>
        ${tool.startsWith("break") ? `<div class="kb-mut">Kanallar: ${esc(beatIds.join(", ") || tid)} (ses otomasyonu)</div>` : ""}
        ${tool.startsWith("riser") || tool === "impact" ? `<div class="kb-mut">Drop anı: ${t1.toFixed(2)} sn (bölge sonu) · "Drop FX" kanalına</div>` : ""}
        ${field}${PROG_HTML}<div class="kb-pop-btns"><button type="button" class="btn ok" data-d="go">Uygula</button></div>`;
      const q = (k) => body.querySelector(`[data-d="${k}"]`);
      q("go").onclick = async () => {
        let name = tool;
        const args = { track: tid, start: t0, end: t1 };
        if (tool === "sweep" || tool === "sweep_hpf") { name = "sweep"; args.mode = tool === "sweep" ? "lpf" : "hpf"; args.direction = q("direction").value; args.res_db = +q("res_db").value; }
        else if (tool === "break" || tool === "break_dip") { name = "break"; args.depth = tool === "break" ? "cut" : "dip"; args.tracks = beatIds.length ? beatIds : [tid]; delete args.track; }
        else if (tool === "riser" || tool === "impact" || tool === "riser_impact") { args.at = t1; args.bars = +(q("bars")?.value || 2); delete args.track; }
        else if (tool === "pump") {
          args.depth_db = +q("depth_db").value; args.release_ms = +q("release_ms").value; args.rate = +q("rate").value;
          const sv = q("source").value;
          if (sv.startsWith("kick:")) { args.source = "kick"; args.key_track = sv.slice(5); } else args.source = "bpm";
          if (q("whole").checked) { delete args.start; delete args.end; }
        } else if (tool === "saturate") args.drive_db = +q("drive_db").value;
        q("go").disabled = true;
        progRow(b, true, 20, "Uygulanıyor…");
        const r = await host.serverMutate(`Drop: ${DROP_TR[tool] || tool}`, () => host.runJob("beat_drop_apply", [P().id, name, args], () => pollProg(b)));
        q("go").disabled = false;
        progRow(b, false);
        if (!r?.ok) { host.setStatus("Uygulanamadı: " + errText(r)); return; }
        b.hidden = true;
      };
      place(b, x, y);
    }

    /** Zaman cizelgesi bolgesi (klip ustunde Ctrl+surukle) -> chop pedi: klibin kaynak saniyesine cevrilir. */
    function chopFromRegion(tid, cid, t0, t1) {
      const tr = P()?.tracks?.find((t) => t.id === tid);
      const c = tr?.clips?.find((z) => z.id === cid);
      if (!c?.path) return;
      const off = (t) => (c.reverse ? Number(c.src_out) - (t - Number(c.start)) : Number(c.src_in) + (t - Number(c.start)));
      const a = off(t0), z = off(t1);
      setupPad(c.path, Math.min(a, z), Math.max(a, z), "equal", "1/16", false, null);
    }

    return { openMashupAdd, openLayer, openFlip, openPad, openDrop, chopFromRegion, trigger, padState: () => S.pad };
  }

  root.BeatEdit = { create, PAD_KEYS };
})(typeof window !== "undefined" ? window : globalThis);
