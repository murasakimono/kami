"use strict";
/* Kami Beat B3: Kelimeler paneli (sozle duzenleme + dokunarak oturt), akilli comping seritleri, zaman cizelgesinde
   kelime katmani (sinir surukleme, sag tik menusu) ve efekt atma isaretleri (window.BeatComp).
   Is mantigi Python'da (beat_words / beat_comp / beat_wordedit): bu dosya yalniz api.beat_word_op'u cagirip donen
   tracks/buses'i tek geri al adimi olarak uygular. Soz metnine (PROJ.lyrics) hic yazmaz, soz/kafiye onermez. */
(function (root) {
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const TAKE_COLORS = ["#9D6BFF", "#38BDF8", "#F59E0B", "#EC4899", "#14F195", "#F97316", "#A3E635", "#E879F9"];
  const fmt = (t) => (Number(t) || 0).toFixed(2);

  function create(opts) {
    const api = () => opts.api();
    const P = () => opts.getProj();
    const TL = () => opts.TL();
    const BC = root.BeatClips;
    const $ = (s) => document.querySelector(s);
    const W = {
      tid: "", words: [], engine: "", whisper: true, lyric: [], sel: null, anchor: -1, seq: 0, timer: 0,
      tap: { on: false, li: 0 }, comp: { sid: "", lanes: [], sugg: null, focus: null }, needTool: false,
    };

    function part() {
      const p = P();
      return p ? { id: p.id, tracks: p.tracks, buses: p.buses || [], bpm: p.bpm, lyrics: p.lyrics || "", lyric_times: p.lyric_times || {} } : null;
    }
    const track = () => (P()?.tracks || []).find((t) => t.id === W.tid) || null;
    const visible = () => !$("#pane-words")?.hidden;

    // ---------------- veri ----------------
    async function refresh() {
      const p = part();
      if (!p || !api()?.beat_words_get) return;
      if (!W.tid || !p.tracks.some((t) => t.id === W.tid)) W.tid = opts.selTid() || "vocal1";
      const seq = ++W.seq;
      const r = await api().beat_words_get(p, W.tid, "").catch(() => null);
      if (seq !== W.seq || !r?.ok) return;
      W.words = r.words || [];
      W.engine = r.engine || "";
      W.whisper = !!r.whisper;
      W.lyric = r.lyric_words || [];
      if (W.sel && (W.sel[1] >= W.words.length)) W.sel = null;
      await refreshComp();
      renderPanel();
      drawLayer();
    }
    function soon() { clearTimeout(W.timer); W.timer = setTimeout(refresh, 250); }

    function selRange() {
      if (!W.sel) return null;
      const ws = W.words.slice(W.sel[0], W.sel[1] + 1);
      if (!ws.length) return null;
      return { t0: Math.min(...ws.map((w) => w.t0)), t1: Math.max(...ws.map((w) => w.t1)), words: ws,
               label: ws.map((w) => w.w || "·").join(" ").slice(0, 40) };
    }

    async function op(name, args, label) {
      const p = part();
      if (!p || !api()?.beat_word_op) return null;
      const before = opts.snap();
      const r = await api().beat_word_op(p, name, Object.assign({ track: W.tid }, args)).catch((e) => ({ ok: false, message: String(e) }));
      if (!r?.ok) { opts.onStatus(r?.message || ("İşlem yapılamadı: " + (r?.error || "?"))); return r; }
      const P0 = P();
      P0.tracks = r.tracks;
      P0.buses = r.buses;
      opts.commitFrom(label, before);
      soon();
      return r;
    }

    // ---------------- Whisper kurulumu (ortak ai_install akisi; kullanici tiklar) ----------------
    async function installWhisper() {
      const A = api();
      const st = await A?.beat_whisper_status?.().catch(() => null);
      if (st?.installed) { W.whisper = true; opts.onStatus("Whisper zaten kurulu — 'Yazıya dök' ile kelime kelime çöz."); renderPanel(); return; }
      if (!confirm(`Whisper (kelime zamanlı yazıya dökme, ~${st?.size_gb || 3} GB, model ilk kullanımda iner) kurulsun mu? Bir kez kurulur.`)) return;
      if (!A?.ai_install) { opts.onStatus("Kurulum bu pencereden başlatılamadı: Kami > Ayarlar > Yapay zekâ araçları > Whisper."); return; }
      await A.ai_install("whisper");
      opts.onStatus("Whisper kuruluyor… (arka planda; bitince haber veririm)");
      for (let i = 0; i < 900; i++) {
        await new Promise((r) => setTimeout(r, 2000));
        const s = await A.beat_whisper_status().catch(() => null);
        if (s?.installed) { W.whisper = true; W.needTool = false; opts.onStatus("Whisper kuruldu — 'Yazıya dök' ile kelime kelime çöz."); renderPanel(); return; }
        if (s && !s.installing && i > 3) { opts.onStatus("Whisper kurulumu bitmedi/başarısız — Kami > Ayarlar'dan tekrar dene."); return; }
      }
    }

    async function transcribe(force) {
      const p = P();
      if (!p) return;
      opts.onStatus("Yazıya dökülüyor… (söz metnin ipucu olarak verilir, metin değişmez)");
      $("#wdTranscribe") && ($("#wdTranscribe").disabled = true);
      const r = await opts.runJob("beat_transcribe", [p.id, W.tid, !!force, part()], async () => {
        const pr = await api()?.beat_transcribe_progress?.().catch(() => null);
        if (pr?.state === "running") opts.onStatus(`Yazıya dökülüyor… %${Math.round((pr.p || 0) * 100)} (${pr.done || 0}/${pr.total || 0} kayıt)`);
      });
      $("#wdTranscribe") && ($("#wdTranscribe").disabled = false);
      if (!r?.ok) { opts.onStatus("Yazıya dökülemedi: " + (r?.error || "?")); return; }
      W.needTool = r.need_tool === "whisper";
      opts.onStatus(r.engine === "whisper" ? `${r.words} kelime bulundu.` : `${r.words} enerji öbeği (Whisper kurulu değil) — “Whisper'ı kur → kelime kelime” ya da “Dokunarak oturt”.`);
      refresh();
    }

    // ---------------- panel ----------------
    function trackOpts() {
      return (P()?.tracks || []).filter((t) => t.role !== "beat").map((t) => `<option value="${esc(t.id)}" ${t.id === W.tid ? "selected" : ""}>${esc(t.name)}</option>`).join("");
    }
    function stacksOf(tr) {
      const m = new Map();
      for (const c of tr?.clips || []) if (c.stack_id) m.set(c.stack_id, (m.get(c.stack_id) || 0) + 1);
      return [...m.entries()].filter(([, n]) => n >= 2).map(([k]) => k);
    }
    function engineBadge() {
      return W.engine === "whisper" ? "Whisper" : W.engine === "manual" ? "Elle" : W.engine === "energy" ? "Öbek (Whisper yok)" : "Yazıya dökülmedi";
    }
    // satir anahtari: soz satiri ("3") ya da sozde olmayan uzak blok ("x0") — 01.12
    function lineKey(w) { return w.line != null ? String(w.line) : "x" + (w.xb ?? 0); }

    function renderPanel() {
      const box = $("#wdBody");
      if (!box || !P()) return;
      const tr = track();
      const sr = selRange();
      const lines = new Map();
      W.words.forEach((w, i) => { const k = lineKey(w); if (!lines.has(k)) lines.set(k, []); lines.get(k).push([w, i]); });
      const inSel = (i) => W.sel && i >= W.sel[0] && i <= W.sel[1];
      const nextTap = W.tap.on ? W.lyric.find((x) => x.li === W.tap.li) : null;
      const single = sr && sr.words.length === 1 ? sr.words[0] : null;
      const stacks = stacksOf(tr);
      if (!stacks.includes(W.comp.sid)) W.comp.sid = stacks[0] || "";
      $("#wdTrack").innerHTML = trackOpts();
      $("#wdEngine").textContent = engineBadge();
      box.innerHTML = `
        <div class="kb-wd-tools">
          <button type="button" class="btn" id="wdTranscribe" title="Kanalın kayıtlarını kelime zamanlı yazıya döker (önbellekli). Söz metnin Whisper'a ipucu olur, METİN DEĞİŞMEZ.">Yazıya dök</button>
          ${!W.whisper ? `<button type="button" class="btn" id="wdInstall" title="Whisper kurulu değil: şimdilik enerji öbekleri. Kurunca kelime kelime çalışır.">Whisper'ı kur → kelime kelime</button>` : ""}
          <button type="button" class="btn ${W.tap.on ? "on" : ""}" id="wdTap" title="Dokunarak oturt: çalarken her kelimede T'ye bas — kelimenin başı işaretlenir (elle zaman = otorite; Whisper ezmez). Esc: bitir">${W.tap.on ? "■ Oturtmayı bitir" : "Dokunarak oturt (T)"}</button>
        </div>
        ${W.tap.on ? `<div class="kb-wd-tapbar">Sıradaki: <b>${esc(nextTap?.w || "— söz bitti —")}</b> <span class="kb-mut">(${(nextTap?.line ?? 0) + 1}. satır) — çalarken <kbd>T</kbd></span></div>` : ""}
        ${sr ? `<div class="kb-wd-selbar">
          <span class="kb-num">“${esc(sr.label)}” ${fmt(sr.t0)}–${fmt(sr.t1)} sn</span>
          <div class="kb-wd-acts">
            <button type="button" class="btn" data-wa="del" title="Sesi çıkar; varsayılan boşluk bırakır (beat senkronu korunur)">Sil</button>
            <label class="kb-chk" title="Açıkça seçilirse sonraki klipler sola kayar"><input type="checkbox" id="wdClose"><span>boşluğu kapat</span></label>
            <button type="button" class="btn" data-wa="move" title="Çalma çizgisine taşı (vuruşa yapışır; Shift: serbest)">Taşı → ▶</button>
            <button type="button" class="btn" data-wa="copy" title="Çalma çizgisine kopyala (nakarat satırını tekrar koy; Shift: serbest)">Kopyala → ▶</button>
            <button type="button" class="btn" data-wa="dbl">→ Double</button><button type="button" class="btn" data-wa="adl">→ Adlib</button>
            <button type="button" class="btn" data-wa="echo">Yankı at</button><button type="button" class="btn" data-wa="verb">Reverb at</button>
            <button type="button" class="btn ic" data-wa="g-3">−3</button><button type="button" class="btn ic" data-wa="g+3">+3</button>
          </div>
          ${single && single.li != null ? `<div class="kb-wd-acts"><span class="kb-mut">Elle zaman:</span>
            <button type="button" class="btn" data-wa="ms" title="Kelimenin başını çalma çizgisine oturt">Başı = ▶</button>
            <button type="button" class="btn" data-wa="me" title="Kelimenin sonunu çalma çizgisine oturt">Sonu = ▶</button>
            <button type="button" class="btn ic" data-wa="s-" title="Başı −10 ms">◀</button><button type="button" class="btn ic" data-wa="s+" title="Başı +10 ms">▶</button>
            ${single.src === "manual" ? `<span class="kb-badge-em">elle</span>` : ""}</div>` : ""}
        </div>` : ""}
        ${stacks.length ? compHtml(tr, stacks) : ""}
        <div class="kb-wd-lines" id="wdLines">${W.words.length ? [...lines.entries()].map(([ln, arr]) => `
          <div class="kb-wl ${ln[0] === "x" ? "kb-wl-x" : ""}" data-line="${ln}"><i class="kb-wl-h" draggable="true" data-dline="${ln}" title="${ln[0] === "x" ? "Sözde olmayan bölüm · " : ""}Satırı zaman çizelgesine sürükle: taşı (Ctrl: kopyala, Shift: ızgarasız)">⠿</i>${arr.map(([w, i]) =>
            `<span class="kb-wd-chip ${inSel(i) ? "sel" : ""} src-${esc(w.src || "")} ${w.extra ? "extra" : ""} ${w.est ? "est" : ""}" data-i="${i}" title="${fmt(w.t0)}–${fmt(w.t1)} sn · ${esc(w.src || "")}${w.p ? " · p " + Number(w.p).toFixed(2) : ""}${w.heard && w.heard !== w.w ? " · duyulan: " + esc(w.heard) : ""}">${esc(w.w || "·")}</span>`).join("")}</div>`).join("")
          : `<div class="kb-mut kb-wd-empty">${W.engine ? "Bu kanalda duyulan kelime yok." : "Kelime zamanı yok: “Yazıya dök” (Whisper) ya da “Dokunarak oturt” ile başla."}</div>`}</div>`;
      bindPanel();
    }

    function compHtml(tr, stacks) {
      const C = W.comp;
      const mem = BC.stackMembers(tr.clips || [], C.sid);
      if (!mem.length) return "";
      const tl = BC.compTimeline(tr.clips || [], C.sid);
      const s0 = Math.min(...mem.map((c) => BC.clipBounds(c)[0])), s1 = Math.max(...mem.map((c) => BC.clipBounds(c)[1]));
      const pct = (t) => (((t - s0) / Math.max(0.01, s1 - s0)) * 100).toFixed(3) + "%";
      const wpc = (a, b) => (((b - a) / Math.max(0.01, s1 - s0)) * 100).toFixed(3) + "%";
      const idx = new Map(mem.map((c, k) => [c.id, k]));
      const reason = (t0) => (C.sugg?.words || []).find((w) => Math.abs(w.t0 - t0) < 0.12)?.reason || "";
      const strip = tl.map((p) => `<i style="left:${pct(p.t0)};width:${wpc(p.t0, p.t1)};background:${TAKE_COLORS[(idx.get(p.clip_id) ?? 0) % 8]}" title="${idx.get(p.clip_id) + 1}. take ${fmt(p.t0)}–${fmt(p.t1)} sn"></i>`).join("");
      const lanes = mem.map((c, k) => {
        const ws = C.lanes[k] || [];
        const col = TAKE_COLORS[k % 8];
        return `<div class="kb-cl" data-k="${k}" style="--tk:${col}"><span class="kb-cl-lbl">${k + 1}</span><div class="kb-cl-track" data-k="${k}">${ws.map((w) => {
          const mid = (w.t0 + w.t1) / 2;
          const on = tl.find((p) => mid >= p.t0 && mid < p.t1)?.clip_id === c.id;
          const r = on ? reason(w.t0) : "";
          return `<b class="kb-cb ${on ? "on" : ""}" data-k="${k}" data-t0="${w.t0}" data-t1="${w.t1}" style="left:${pct(w.t0)};width:${wpc(w.t0, w.t1)}" title="${esc(w.w || "öbek")} · ${k + 1}. take${r ? " — " + esc(r) : ""}">${esc(w.w || "")}</b>`;
        }).join("")}</div></div>`;
      }).join("");
      return `<div class="kb-comp">
        <div class="kb-comp-head"><b>Akıllı comping</b>
          ${stacks.length > 1 ? `<select class="kb-sel" id="wdStack">${stacks.map((s, i) => `<option value="${esc(s)}" ${s === C.sid ? "selected" : ""}>Deste ${i + 1}</option>`).join("")}</select>` : ""}
          <button type="button" class="btn" id="wdSuggest" title="Her kelimenin en iyi okunduğu take'i öner (netlik, seviye, zamanlama, gürültü; gereksiz geçiş cezalı)">Öner</button>
          ${C.sugg ? `<button type="button" class="btn" id="wdApply" title="${esc(C.sugg.summary || "")}">Uygula</button>` : ""}
          <button type="button" class="btn" id="wdClear" title="Comp'u temizle (aktif take duyulur)">Temizle</button>
          <button type="button" class="btn" id="wdFlatten" title="Comp'u normal kliplere çevir, desteyi çöz (sözle taşıma/silme için)">Düzleştir</button>
        </div>
        ${C.sugg ? `<div class="kb-mut kb-comp-sum">${esc(C.sugg.summary || "")}</div>` : ""}
        <div class="kb-comp-strip">${strip}</div>
        <div class="kb-comp-lanes" id="wdLanes">${lanes}</div>
        <div class="kb-mut kb-comp-hint">Kelimeye tık: o kelime o take'ten · şeritte sürükle: aralık seç · ↑/↓: seçili kelimenin take'i</div>
      </div>`;
    }

    async function refreshComp() {
      const tr = track();
      const C = W.comp;
      const st = stacksOf(tr);
      if (!st.includes(C.sid)) { C.sid = st[0] || ""; C.sugg = null; }
      C.lanes = [];
      if (!C.sid) return;
      const mem = BC.stackMembers(tr.clips || [], C.sid);
      const p = part();
      const rs = await Promise.all(mem.map((c) => api().beat_words_get(p, W.tid, c.id).catch(() => null)));
      C.lanes = rs.map((r) => (r?.ok ? r.words : []));
    }

    function bindPanel() {
      const box = $("#wdBody");
      box.querySelector("#wdTranscribe").onclick = (e) => transcribe(e.shiftKey);
      const ib = box.querySelector("#wdInstall");
      if (ib) ib.onclick = installWhisper;
      box.querySelector("#wdTap").onclick = () => setTap(!W.tap.on);
      box.querySelectorAll("[data-wa]").forEach((b) => { b.onclick = (e) => selAction(b.dataset.wa, e); });
      // secim: tik / Shift+tik / surukle
      let drag = null;
      box.querySelectorAll(".kb-wd-chip").forEach((ch) => {
        ch.addEventListener("pointerdown", (e) => {
          if (e.button !== 0) return;
          const i = +ch.dataset.i;
          if (e.shiftKey && W.anchor >= 0) W.sel = [Math.min(W.anchor, i), Math.max(W.anchor, i)];
          else { W.anchor = i; W.sel = [i, i]; }
          drag = { i0: W.anchor, moved: false };
          document.addEventListener("pointerup", up, { once: true });
          markSel();
          e.preventDefault();
        });
        ch.addEventListener("pointerenter", () => {
          if (!drag) return;
          const i = +ch.dataset.i;
          drag.moved = true;
          W.sel = [Math.min(drag.i0, i), Math.max(drag.i0, i)];
          markSel();
        });
        ch.addEventListener("contextmenu", (e) => {
          e.preventDefault();
          const i = +ch.dataset.i;
          if (!(W.sel && i >= W.sel[0] && i <= W.sel[1])) { W.sel = [i, i]; W.anchor = i; }
          wordMenu(e.clientX, e.clientY);
        });
      });
      const up = () => {
        if (!drag) return;
        const moved = drag.moved;
        drag = null;
        const sr = selRange();
        if (sr && !moved) TL()?.setPlayhead(sr.t0);
        renderPanel();
        drawLayer();
      };
      box.querySelectorAll(".kb-wl-h").forEach((h) => {
        h.addEventListener("dragstart", (e) => {
          const ws = W.words.filter((w) => lineKey(w) === h.dataset.dline);
          if (!ws.length) return;
          e.dataTransfer.setData("text/kb-words", JSON.stringify({ t0: Math.min(...ws.map((w) => w.t0)), t1: Math.max(...ws.map((w) => w.t1)), tid: W.tid }));
          e.dataTransfer.effectAllowed = "copyMove";
        });
      });
      // comp
      const C = W.comp;
      const sel = box.querySelector("#wdStack");
      if (sel) sel.onchange = () => { C.sid = sel.value; C.sugg = null; refresh(); };
      const bs = box.querySelector("#wdSuggest");
      if (bs) bs.onclick = suggest;
      const ba = box.querySelector("#wdApply");
      if (ba) ba.onclick = () => op("comp_apply", { stack_id: C.sid, parts: C.sugg.parts }, `Akıllı comp uygulandı (${C.sugg.switches} geçiş)`);
      const bc = box.querySelector("#wdClear");
      if (bc) bc.onclick = () => op("comp_clear", { stack_id: C.sid }, "Comp temizlendi");
      const bf = box.querySelector("#wdFlatten");
      if (bf) bf.onclick = () => { if (confirm("Comp normal kliplere çevrilsin ve deste çözülsün mü? Diğer take'ler projeden çıkar (dosyaları kalır; geri alınabilir).")) op("comp_flatten", { stack_id: C.sid }, "Comp düzleştirildi"); };
      box.querySelectorAll(".kb-cl-track").forEach((ln) => bindLane(ln));
    }
    function markSel() {
      document.querySelectorAll("#wdLines .kb-wd-chip").forEach((c) => { const i = +c.dataset.i; c.classList.toggle("sel", !!W.sel && i >= W.sel[0] && i <= W.sel[1]); });
    }

    function bindLane(ln) {
      const k = +ln.dataset.k;
      const tr = track();
      const mem = BC.stackMembers(tr.clips || [], W.comp.sid);
      const s0 = Math.min(...mem.map((c) => BC.clipBounds(c)[0])), s1 = Math.max(...mem.map((c) => BC.clipBounds(c)[1]));
      const tAt = (x) => { const rc = ln.getBoundingClientRect(); return s0 + Math.max(0, Math.min(1, (x - rc.left) / rc.width)) * (s1 - s0); };
      let sw = null;
      ln.addEventListener("pointerdown", (e) => {
        if (e.button !== 0) return;
        sw = { x: e.clientX, t: tAt(e.clientX), blk: e.target.closest(".kb-cb") };
        ln.setPointerCapture(e.pointerId);
        e.preventDefault();
      });
      ln.addEventListener("pointermove", (e) => {
        if (!sw) return;
        let band = ln.querySelector(".kb-cl-band");
        if (Math.abs(e.clientX - sw.x) < 4) return;
        if (!band) { band = document.createElement("i"); band.className = "kb-cl-band"; ln.appendChild(band); }
        const rc = ln.getBoundingClientRect();
        const a = Math.min(sw.x, e.clientX) - rc.left, b = Math.max(sw.x, e.clientX) - rc.left;
        band.style.left = a + "px"; band.style.width = (b - a) + "px";
      });
      ln.addEventListener("pointerup", (e) => {
        if (!sw) return;
        const s = sw;
        sw = null;
        if (Math.abs(e.clientX - s.x) >= 4) {
          const a = Math.min(s.t, tAt(e.clientX)), b = Math.max(s.t, tAt(e.clientX));
          op("comp_set", { stack_id: W.comp.sid, t0: a, t1: b, clip_id: mem[k].id }, `Comp: ${fmt(a)}–${fmt(b)} sn → ${k + 1}. take`);
        } else if (s.blk) {
          const t0 = +s.blk.dataset.t0, t1 = +s.blk.dataset.t1;
          W.comp.focus = { t0, t1, k };
          op("comp_set", { stack_id: W.comp.sid, t0, t1, clip_id: mem[k].id }, `Comp: “${s.blk.textContent || "öbek"}” → ${k + 1}. take`);
        }
      });
    }

    async function suggest() {
      const p = P();
      const C = W.comp;
      opts.onStatus("Take'ler puanlanıyor…");
      const r = await opts.runJob("beat_comp_suggest", [p.id, W.tid, C.sid, part()]);
      if (!r?.ok) { opts.onStatus("Öneri yapılamadı: " + (r?.error === "no_words" ? "kelime/öbek yok" : r?.error || "?")); return; }
      C.sugg = r;
      if (r.need_tool) W.needTool = true;
      opts.onStatus(r.summary + " — “Uygula” ile comp'a dök (tek geri al adımı).");
      renderPanel();
    }

    // ---------------- secim islemleri ----------------
    function selAction(a, e) {
      const sr = selRange();
      if (!sr) return;
      const ph = TL()?.getPlayhead() ?? 0;
      const lbl = `“${sr.label}”`;
      const snapArg = e?.shiftKey ? 0 : 4;
      if (a === "del") op("delete", { t0: sr.t0, t1: sr.t1, close_gap: !!$("#wdClose")?.checked }, `${lbl} silindi${$("#wdClose")?.checked ? " (boşluk kapatıldı)" : " (boşluk bırakıldı)"}`);
      else if (a === "move") op("move", { t0: sr.t0, t1: sr.t1, dest: ph, snap: snapArg }, `${lbl} taşındı`);
      else if (a === "copy") op("copy", { t0: sr.t0, t1: sr.t1, dest: ph, snap: snapArg }, `${lbl} kopyalandı`);
      else if (a === "dbl" || a === "adl") op("copy_to", { t0: sr.t0, t1: sr.t1, kind: a === "dbl" ? "double" : "adlib" }, `${lbl} → ${a === "dbl" ? "Double" : "Adlib"}`);
      else if (a === "echo" || a === "verb") op("throw", { t0: sr.t0, t1: sr.t1, kind: a === "echo" ? "delay" : "reverb", level: "orta" }, `${lbl}: ${a === "echo" ? "yankı" : "reverb"} atıldı`);
      else if (a === "g-3" || a === "g+3") op("gain", { t0: sr.t0, t1: sr.t1, db: a === "g+3" ? 3 : -3 }, `${lbl} ${a === "g+3" ? "+3" : "−3"} dB`);
      else if (a === "ms" || a === "me" || a === "s-" || a === "s+") {
        const w = sr.words[0];
        let t0 = w.t0, t1 = w.t1;
        if (a === "ms") t0 = ph; else if (a === "me") t1 = ph; else t0 = w.t0 + (a === "s+" ? 0.01 : -0.01);
        if (t1 <= t0 + 0.02) t1 = null;
        op("mark", { li: w.li, t0, t1, override: true }, `“${w.w}” elle zamanlandı (${fmt(t0)} sn)`);
      }
    }

    // ---------------- dokunarak oturt ----------------
    function setTap(on) {
      W.tap.on = !!on;
      if (on) {
        const sr = selRange();
        const first = sr?.words.find((w) => w.li != null);
        W.tap.li = first ? first.li : 0;
        if (!W.lyric.length) { W.tap.on = false; opts.onStatus("Önce Söz panelinde sözlerini yaz — dokunarak oturt söz kelimelerini sırayla işaretler."); }
        else opts.onStatus("Dokunarak oturt: çal (Boşluk) ve her kelimenin başında T'ye bas. Esc: bitir.");
      }
      renderPanel();
    }
    function tapNow() {
      const tr = track();
      const lw = W.lyric.find((x) => x.li === W.tap.li);
      if (!tr || !lw) { setTap(false); opts.onStatus("Söz bitti — dokunarak oturtma tamam."); return; }
      const t = TL()?.getPlayhead() ?? 0;
      const clip = BC.stackView(tr.clips || []).filter((c) => !c.muted && c.path).find((c) => { const [s, e] = BC.clipBounds(c); return t >= s - 1e-6 && t < e; });
      if (!clip) { opts.onStatus(`${fmt(t)} sn'de ${tr.name} kanalında ses yok — kelime işaretlenmedi.`); return; }
      const s = Math.round((t - Number(clip.start) + Number(clip.src_in)) * 1e4) / 1e4;
      const before = opts.snap();
      const marks = (Array.isArray(tr.words_manual) ? tr.words_manual : []).filter((m) => !(m.path === clip.path && m.li === lw.li));
      marks.push({ id: "wm_" + Math.random().toString(16).slice(2, 8), path: clip.path, li: lw.li, f: lw.f, s });
      tr.words_manual = marks;
      opts.commitFrom(`Oturtuldu: “${lw.w}” ${fmt(t)} sn`, before);
      W.tap.li += 1;
      soon();
      renderPanel();
    }

    // ---------------- sag tik menusu (kelime / obek) ----------------
    let menu = null;
    const hideMenu = () => { if (menu) { menu.remove(); menu = null; } };
    document.addEventListener("pointerdown", (e) => { if (menu && !menu.contains(e.target)) hideMenu(); });
    async function wordMenu(x, y) {
      const sr = selRange();
      const tr = track();
      if (!sr || !tr) return;
      hideMenu();
      const w0 = sr.words[0];
      const holder = (tr.clips || []).find((c) => c.id === w0.clip_id);
      const sid = holder?.stack_id && BC.stackMembers(tr.clips, holder.stack_id).length > 1 ? holder.stack_id : "";
      const comped = sid && BC.hasComp(tr.clips, sid);
      const what = sr.words.every((w) => !w.w) ? "bu öbek" : `“${sr.label}”`;
      menu = document.createElement("div");
      menu.className = "kb-ctx";
      menu.innerHTML = `<div class="kb-ctx-t">${esc(what)} <span class="kb-mut">${fmt(sr.t0)}–${fmt(sr.t1)}</span></div>
        <button data-m="throw" data-kind="reverb">Yankı at (reverb)</button>
        <button data-m="throw" data-kind="delay">Delay at <kbd>BPM</kbd></button><hr>
        <button data-m="gain" data-db="3">Sesini aç <kbd>+3 dB</kbd></button><button data-m="gain" data-db="6">Sesini aç <kbd>+6 dB</kbd></button>
        <button data-m="gain" data-db="-3">Sesini kıs <kbd>−3 dB</kbd></button><button data-m="gain" data-db="-6">Sesini kıs <kbd>−6 dB</kbd></button><hr>
        <button data-m="del">Sustur / sil <kbd>boşluk kalır</kbd></button>
        ${sid ? `<div class="kb-ctx-sub" id="wmTakes"><span class="kb-mut">Başka take'ten al: puanlar yükleniyor…</span></div>` : ""}
        <button data-m="dbl">Double'a kopyala</button><button data-m="adl">Adlib'e kopyala</button>
        <button data-m="rfx" ${comped ? `disabled title="Comp'lu destede bölge efekti için önce Düzleştir"` : ""}>Bölgeye efekt…</button>
        ${opts.onMotion ? `<hr><div class="kb-ctx-t">Efektler</div>
        <button data-m="mo" data-k="word_repeat">Kelime tekrarı…</button><button data-m="mo" data-k="stutter:1/16">Stutter <kbd>1/16</kbd></button>
        <button data-m="mo" data-k="reverse_adlib:before">Ters adlib <kbd>kabarma</kbd></button><button data-m="mo" data-k="adlib_tag">“Yeah” etiketi (bu kelime)…</button>
        <button data-m="mo" data-k="comedy:chipmunk">Cırtlak</button><button data-m="mo" data-k="comedy:robot">Robot</button>` : ""}
        ${sr.words.length === 1 && w0.li != null ? `<hr><button data-m="ms">Başı = çalma çizgisi <kbd>elle</kbd></button>` : ""}`;
      document.body.appendChild(menu);
      menu.style.left = Math.min(x, innerWidth - menu.offsetWidth - 8) + "px";
      menu.style.top = Math.min(y, innerHeight - menu.offsetHeight - 8) + "px";
      menu.addEventListener("click", (e) => {
        const b = e.target.closest("button");
        if (!b || b.disabled) return;
        const m = b.dataset.m;
        hideMenu();
        if (m === "throw") op("throw", { t0: sr.t0, t1: sr.t1, kind: b.dataset.kind, level: "orta" }, `${what}: ${b.dataset.kind === "delay" ? "delay" : "yankı"} atıldı`);
        else if (m === "gain") op("gain", { t0: sr.t0, t1: sr.t1, db: +b.dataset.db }, `${what} ${+b.dataset.db > 0 ? "+" : ""}${b.dataset.db} dB`);
        else if (m === "del") op("delete", { t0: sr.t0, t1: sr.t1 }, `${what} silindi (boşluk bırakıldı)`);
        else if (m === "dbl" || m === "adl") op("copy_to", { t0: sr.t0, t1: sr.t1, kind: m === "dbl" ? "double" : "adlib" }, `${what} → ${m === "dbl" ? "Double" : "Adlib"}`);
        else if (m === "rfx" && holder) opts.onRegionFx(tr.id, holder.id, sr.t0, sr.t1);
        else if (m === "mo") opts.onMotion?.(b.dataset.k, tr.id, sr.t0, sr.t1, x, y);       // B8b
        else if (m === "ms") op("mark", { li: w0.li, t0: TL()?.getPlayhead() ?? 0, override: true }, `“${w0.w}” elle zamanlandı`);
        else if (m === "take") op("comp_set", { stack_id: sid, t0: sr.t0, t1: sr.t1, clip_id: b.dataset.cid }, `${what} → ${b.dataset.k}. take`);
      });
      if (sid) {
        const r = await api()?.beat_word_scores?.(part(), tr.id, sid, sr.t0, sr.t1).catch(() => null);
        const box = menu?.querySelector("#wmTakes");
        if (box) box.innerHTML = r?.ok ? `<span class="kb-mut">Başka take'ten al:</span>` + r.takes.map((t) =>
          `<button data-m="take" data-cid="${esc(t.clip_id)}" data-k="${t.take}" ${t.score == null ? "disabled" : ""}>${esc(t.label)} <kbd>${t.score == null ? "yok" : "puan " + t.score.toFixed(2)}</kbd></button>`).join("")
          : `<span class="kb-mut">Puanlar alınamadı</span>`;
      }
    }
    function throwMenu(x, y, tid, th) {
      hideMenu();
      menu = document.createElement("div");
      menu.className = "kb-ctx";
      menu.innerHTML = `<div class="kb-ctx-t">${th.bus === "delay" ? "Delay" : "Reverb"} atma <span class="kb-mut">${fmt(th.t0)}–${fmt(th.t1)} · ${th.db} dB</span></div>
        <button data-lv="hafif">Şiddet: hafif</button><button data-lv="orta">Şiddet: orta</button><button data-lv="güçlü">Şiddet: güçlü</button><hr>
        <button data-rm="1">Kaldır</button>`;
      document.body.appendChild(menu);
      menu.style.left = Math.min(x, innerWidth - menu.offsetWidth - 8) + "px";
      menu.style.top = Math.min(y, innerHeight - menu.offsetHeight - 8) + "px";
      menu.addEventListener("click", (e) => {
        const b = e.target.closest("button");
        if (!b) return;
        hideMenu();
        if (b.dataset.rm) op("throw_remove", { track: tid, ids: [th.id] }, "Atma kaldırıldı");
        else op("throw_level", { track: tid, id: th.id, level: b.dataset.lv }, `Atma şiddeti: ${b.dataset.lv}`);
      });
    }

    // ---------------- zaman cizelgesi katmani ----------------
    function drawLayer() {
      const T = TL();
      const ct = T?.contentEl?.();
      if (!T || !ct || !P()) return;
      ct.querySelectorAll(".kb-wd-layer").forEach((x) => x.remove());
      for (const tr of P().tracks || []) {
        const lane = ct.querySelector(`.kb-tl-lane[data-lane="${CSS.escape(tr.id)}"]`);
        if (!lane) continue;
        const ths = Array.isArray(tr.throws) ? tr.throws : [];
        const showWords = tr.id === W.tid && W.words.length && visible();
        if (!ths.length && !showWords) continue;
        const L = document.createElement("div");
        L.className = "kb-wd-layer";
        L.dataset.tid = tr.id;
        let h = ths.map((th) => `<i class="kb-th-mk ${th.bus === "delay" ? "dly" : "vrb"}" data-th="${esc(th.id)}" style="left:${T.t2x(th.t0)}px;width:${Math.max(4, T.t2x(th.t1 - th.t0))}px" title="${th.bus === "delay" ? "Delay" : "Reverb"} atma ${th.db} dB — sağ tık: şiddet / kaldır"></i>`).join("");
        if (showWords) {
          h += W.words.map((w, i) => {
            const sel = W.sel && i >= W.sel[0] && i <= W.sel[1];
            const wpx = Math.max(3, T.t2x(w.t1 - w.t0));
            return `<b class="kb-wb ${sel ? "sel" : ""} src-${esc(w.src || "")}" data-i="${i}" style="left:${T.t2x(w.t0)}px;width:${wpx}px" title="${esc(w.w || "öbek")} ${fmt(w.t0)}–${fmt(w.t1)} — kenarı sürükle: elle zaman · sağ tık: menü">${wpx > 26 ? esc(w.w || "") : ""}${w.li != null ? `<i class="kb-wb-e l"></i><i class="kb-wb-e r"></i>` : ""}</b>`;
          }).join("");
        }
        L.innerHTML = h;
        lane.appendChild(L);
        bindLayer(L, tr);
      }
    }
    function bindLayer(L, tr) {
      const T = TL();
      L.addEventListener("contextmenu", (e) => {
        const mk = e.target.closest(".kb-th-mk");
        const wb = e.target.closest(".kb-wb");
        if (!mk && !wb) return;
        e.preventDefault();
        e.stopPropagation();
        if (mk) { const th = (tr.throws || []).find((x) => x.id === mk.dataset.th); if (th) throwMenu(e.clientX, e.clientY, tr.id, th); return; }
        const i = +wb.dataset.i;
        if (!(W.sel && i >= W.sel[0] && i <= W.sel[1])) { W.sel = [i, i]; W.anchor = i; }
        wordMenu(e.clientX, e.clientY);
      });
      L.addEventListener("pointerdown", (e) => {
        const wb = e.target.closest(".kb-wb");
        if (!wb || e.button !== 0) return;
        e.stopPropagation();
        const i = +wb.dataset.i;
        const w = W.words[i];
        const edge = e.target.closest(".kb-wb-e");
        if (!edge) {
          if (e.shiftKey && W.anchor >= 0) W.sel = [Math.min(W.anchor, i), Math.max(W.anchor, i)];
          else { W.sel = [i, i]; W.anchor = i; }
          T.setPlayhead(w.t0);
          renderPanel();
          drawLayer();
          return;
        }
        const isL = edge.classList.contains("l");
        const rc = T.contentEl().getBoundingClientRect();
        wb.setPointerCapture(e.pointerId);
        let t = isL ? w.t0 : w.t1;
        const move = (ev) => {
          t = Math.max(0, T.x2t(ev.clientX - rc.left));
          if (isL) t = Math.min(t, w.t1 - 0.02); else t = Math.max(t, w.t0 + 0.02);
          const a = isL ? t : w.t0, b = isL ? w.t1 : t;
          wb.style.left = T.t2x(a) + "px";
          wb.style.width = Math.max(3, T.t2x(b - a)) + "px";
        };
        const up = () => {
          wb.removeEventListener("pointermove", move);
          wb.removeEventListener("pointerup", up);
          const a = isL ? t : w.t0, b = isL ? w.t1 : t;
          if (Math.abs((isL ? w.t0 : w.t1) - t) > 0.002) op("mark", { li: w.li, t0: a, t1: b, override: true }, `“${w.w}” sınırı elle düzeltildi`);
        };
        wb.addEventListener("pointermove", move);
        wb.addEventListener("pointerup", up);
      });
    }

    // zaman cizelgesine satir birakma (tasi / Ctrl: kopyala)
    function bindDrop() {
      const ct = TL()?.contentEl?.();
      if (!ct || ct.dataset.kbWdDrop) return;
      ct.dataset.kbWdDrop = "1";
      ct.addEventListener("dragover", (e) => { if ([...e.dataTransfer.types].includes("text/kb-words")) { e.preventDefault(); e.dataTransfer.dropEffect = e.ctrlKey ? "copy" : "move"; } });
      ct.addEventListener("drop", (e) => {
        const raw = e.dataTransfer.getData("text/kb-words");
        if (!raw) return;
        e.preventDefault();
        const d = JSON.parse(raw);
        const rc = ct.getBoundingClientRect();
        const dest = Math.max(0, TL().x2t(e.clientX - rc.left));
        W.tid = d.tid;
        op(e.ctrlKey ? "copy" : "move", { t0: d.t0, t1: d.t1, dest, snap: e.shiftKey ? 0 : 4 }, `Satır ${e.ctrlKey ? "kopyalandı" : "taşındı"} → ${fmt(dest)} sn`);
      });
    }

    // ---------------- klavye ----------------
    function onKey(e) {
      const k = e.key;
      if (W.tap.on && (k === "t" || k === "T") && !e.ctrlKey && !e.metaKey) { e.preventDefault(); tapNow(); return true; }
      if (W.tap.on && k === "Escape") { e.preventDefault(); setTap(false); return true; }
      const f = W.comp.focus;
      if (f && visible() && (k === "ArrowUp" || k === "ArrowDown")) {
        const tr = track();
        const mem = BC.stackMembers(tr?.clips || [], W.comp.sid);
        if (!mem.length) return false;
        e.preventDefault();
        const nk = (f.k + (k === "ArrowDown" ? 1 : -1) + mem.length) % mem.length;
        f.k = nk;
        op("comp_set", { stack_id: W.comp.sid, t0: f.t0, t1: f.t1, clip_id: mem[nk].id }, `Comp: kelime → ${nk + 1}. take`);
        return true;
      }
      return false;
    }

    function init() {
      const ts = $("#wdTrack");
      if (ts) ts.onchange = () => { W.tid = ts.value; W.sel = null; W.comp = { sid: "", lanes: [], sugg: null, focus: null }; refresh(); };
    }
    init();

    return {
      refresh, soon, onKey,
      afterRender: () => { bindDrop(); drawLayer(); if (visible()) soon(); },   // proje degisti (undo / MCP / duzenleme)
      onShow: () => { W.tid = opts.selTid() || W.tid; refresh(); },
      setTrack: (tid) => { if (tid && tid !== W.tid) { W.tid = tid; W.sel = null; W.comp = { sid: "", lanes: [], sugg: null, focus: null }; if (visible()) refresh(); } },
      state: () => W,
    };
  }

  root.BeatComp = { create };
})(window);
