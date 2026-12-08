/* Kami Beat B8b: eglence studyosu — hareketli efektler, meme ses paleti, komik efekt paketi, tarz donusturucu.
   Is mantigi Python'da (beat_motion / beat_meme / beat_comedy / beat_convert; MCP ile ayni cekirdek, kb_undo + arayuz
   geri al). Bu dosya:
   - Efektler: zaman cizelgesi bolgesi sag tik "Efektler ›" ve kelime sag tik menusu -> onMotion(kind, tid, t0, t1)
     -> parametre kutusu -> beat_fx_motion_apply / beat_comedy_apply (arka plan isi, serverMutate = tek geri al adimi)
   - Meme paleti: arama + etiket, ▶ onizleme (Web Audio), lisans etiketi, zaman cizelgesine surukle-birak
     (MT_MEME -> beat_meme_place), dosya ekle (Kendi dosyam), "kendin uret" (numpy sentez), Openverse/Freesound
     YALNIZ CC0 / kamu mali arama + ekleme; Freesound anahtari parola alanindan (DPAPI'de saklanir)
   - Komik efektler: drunk, cirtlak, robot, abarti autotune, fry/dev, dramatik outro
   - Tarz donustur: hedef kartlari -> plan onizlemesi (adimlar) -> Uygula (once surum; Geri al tek adim)
   host: { api(), getProj(), TL(), selTid(), runJob(name, args, onTick), serverMutate(label, fn), setStatus(t), esc(s) } */
(function (root) {
  "use strict";

  const MT_MEME = "application/x-kami-meme";
  const MOTION_TR = { stutter: "Stutter", word_repeat: "Kelime tekrarı", adlib_tag: "Adlib / “yeah” etiketi",
    reverse_adlib: "Ters adlib", tape_stop: "Tape-stop", tape_start: "Tape-start" };
  const COMEDY_TR = { drunk: "Drunk tune", chipmunk: "Cırtlak ses", robot: "Robot", hard_tune: "Abartı autotune",
    fry: "Vocal fry / dev", outro: "Dramatik outro" };
  const SYNTH_TR = { air_horn: "Air horn", vinyl_scratch: "Vinil scratch", boom: "Boom", whoosh: "Whoosh", laser: "Lazer",
    riser: "Riser", impact: "Impact" };
  /** Bolge sag tik alt menusu (beat-timeline.js bu listeyi kullanir). */
  const REGION_ITEMS = [
    ["stutter:1/8", "Stutter 1/8"], ["stutter:1/16", "Stutter 1/16"], ["stutter:1/32", "Stutter 1/32"],
    ["word_repeat", "Kelime tekrarı…"], ["adlib_tag", "Adlib / “yeah” etiketi…"],
    ["reverse_adlib:before", "Ters adlib (kelimeye kabarır)"], ["reverse_adlib:in_place", "Ters adlib (yerinde)"],
    ["tape_stop", "Tape-stop (bölge sonunda durur)"], ["tape_start", "Tape-start (bölge başında kalkar)"],
    ["-", ""], ["comedy:chipmunk", "Cırtlak ses"], ["comedy:robot", "Robot"], ["comedy:drunk", "Drunk tune"],
    ["comedy:hard_tune", "Abartı autotune"], ["comedy:fry", "Vocal fry / dev"], ["comedy:outro", "Dramatik outro (bölge)"]];

  function create(host) {
    const api = () => host.api();
    const P = () => host.getProj();
    const TL = () => host.TL();
    const esc = host.esc || ((s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])));
    const S = { boxes: {}, items: [], tags: [], tag: "", q: "", remote: [], remoteProv: "openverse", pick: null };

    // ---------------------------------------------------------------- ortak kutu
    function box(id, title, width) {
      let b = S.boxes[id];
      if (!b) {
        b = document.createElement("div");
        b.className = "kb-refbox kb-b6b kb-edit kb-fun";
        b.style.width = width + "px";
        b.setAttribute("role", "dialog");
        b.innerHTML = `<div class="kb-refbox-head"><b>${esc(title)}</b><button type="button" class="btn ic" data-x="close" title="Kapat">✕</button></div><div class="kb-b6b-body"></div>`;
        b.querySelector('[data-x="close"]').onclick = () => { b.hidden = true; stopAudition(); };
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
    const errText = (r) => r?.error || "bilinmeyen hata";
    const playhead = () => Math.max(0, Number(TL()?.getPlayhead?.() ?? 0) || 0);
    const selTrack = () => host.selTid?.() || "vocal1";
    const trName = (tid) => P()?.tracks?.find((t) => t.id === tid)?.name || tid;

    // ---------------------------------------------------------------- Web Audio onizleme
    const bufCache = new Map();
    let audition = null;
    function stopAudition() { try { audition?.stop(); } catch {} audition = null; }
    async function playFile(path) {
      stopAudition();
      try {
        let buf = bufCache.get(path);
        if (!buf) {
          const m = await api()?.beat_media_url?.(path);
          if (!m?.ok) throw new Error("url");
          const ab = await fetch(m.direct_url || m.url).then((x) => x.arrayBuffer());
          buf = await TL().audioCtx().decodeAudioData(ab);
          bufCache.set(path, buf);
        }
        const ctx = TL().audioCtx();
        const src = ctx.createBufferSource();
        src.buffer = buf;
        src.connect(ctx.destination);
        src.start(ctx.currentTime + 0.01);
        audition = src;
      } catch { host.setStatus("Ses çalınamadı."); }
    }

    // ---------------------------------------------------------------- 1) hareketli efektler
    async function runMotion(effect, args, b) {
      if (b) progRow(b, true, 20, "Uygulanıyor…");
      const r = await host.serverMutate(`${MOTION_TR[effect] || effect} uygulandı (geri al: Ctrl+Z)`,
        () => host.runJob("beat_fx_motion_apply", [P().id, effect, args], b ? () => pollProg(b) : null));
      if (b) progRow(b, false);
      if (!r?.ok) host.setStatus(`${MOTION_TR[effect] || effect} uygulanamadı: ${errText(r)}`);
      else if (b) b.hidden = true;
      return r;
    }
    async function runComedy(preset, args, b) {
      if (b) progRow(b, true, 20, "Uygulanıyor…");
      const r = await host.serverMutate(`${COMEDY_TR[preset] || preset} uygulandı (geri al: Ctrl+Z)`,
        () => host.runJob("beat_comedy_apply", [P().id, preset, args], b ? () => pollProg(b) : null));
      if (b) progRow(b, false);
      if (!r?.ok) host.setStatus(`${COMEDY_TR[preset] || preset} uygulanamadı: ${errText(r)}`);
      return r;
    }

    /** Bolge / kelime sag tik: kind = REGION_ITEMS anahtari ya da word_* kisayolu. */
    function onMotion(kind, tid, t0, t1, x, y) {
      if (!P()) return;
      const [k, opt] = String(kind).split(":");
      if (k === "stutter" && opt) return openMotion("stutter", tid, t0, t1, x, y, { rate: opt });
      if (k === "reverse_adlib") return runMotion("reverse_adlib", { track: tid, start: t0, end: t1, mode: opt || "before", swell_beats: 1 });
      if (k === "comedy") {
        if (opt === "outro") return openOutro(t0, t1, x, y);
        return runComedy(opt, { track: tid, start: t0, end: t1 });
      }
      return openMotion(k, tid, t0, t1, x, y, {});
    }

    function openMotion(effect, tid, t0, t1, x, y, pre) {
      const b = box("motion", "Hareketli efekt", 330);
      const body = b.querySelector(".kb-b6b-body");
      const items = S.items.length ? S.items : [];
      const field = {
        stutter: `<label class="kb-ref-row"><span>Adım</span><select class="kb-sel" data-f="rate">${["1/8", "1/16", "1/32", "1/8t", "1/16t"].map((r) => `<option ${r === (pre.rate || "1/16") ? "selected" : ""}>${r}</option>`).join("")}</select></label>
          <label class="kb-ref-row"><span>Perde düşüşü</span><input type="range" min="0" max="12" step="1" value="0" data-f="pitch_drop"><b data-f="pdL">0 yt</b></label>
          <label class="kb-ref-row"><span>Sönüm</span><input type="range" min="0" max="12" step="1" value="0" data-f="decay_db"><b data-f="ddL">0 dB</b></label>`,
        word_repeat: `<label class="kb-ref-row"><span>Tekrar</span><select class="kb-sel" data-f="count">${[1, 2, 3, 4, 6, 8].map((n) => `<option ${n === 3 ? "selected" : ""}>${n}</option>`).join("")}</select></label>
          <label class="kb-ref-row"><span>Izgara</span><select class="kb-sel" data-f="grid"><option>1/4</option><option selected>1/8</option><option>1/16</option><option>1/8t</option></select></label>
          <label class="kb-ref-row"><span>Sönüm</span><input type="range" min="0" max="12" step="1" value="3" data-f="decay_db"></label>`,
        adlib_tag: `<label class="kb-ref-row"><span>Kaynak</span><select class="kb-sel" data-f="src">
            <option value="region">Bu bölgenin sesi (${t0.toFixed(2)}–${t1.toFixed(2)})</option>
            ${items.map((it) => `<option value="meme:${esc(it.id)}">Palet: ${esc(it.name)} [${esc(it.license_label)}]</option>`).join("")}</select></label>
          <label class="kb-ref-row"><span>Nereye</span><select class="kb-sel" data-f="where"><option value="next4">Sonraki 4 ölçü</option><option value="next8">Sonraki 8 ölçü</option><option value="next16">Sonraki 16 ölçü</option></select></label>
          <label class="kb-ref-row"><span>Sıklık</span><select class="kb-sel" data-f="every"><option value="1">Her vuruş</option><option value="2">2 vuruşta bir</option><option value="4" selected>Her ölçü</option><option value="8">2 ölçüde bir</option></select></label>
          <label class="kb-ref-row"><span>Vuruş</span><select class="kb-sel" data-f="offset"><option value="0">1</option><option value="1">2</option><option value="2">3</option><option value="3" selected>4</option><option value="3.5">4 ve</option></select></label>`,
        tape_stop: `<label class="kb-ref-row"><span>Süre</span><select class="kb-sel" data-f="bars"><option value="0.25">1/4 ölçü</option><option value="0.5" selected>1/2 ölçü</option><option value="1">1 ölçü</option><option value="region">Bölge kadar</option></select></label>
          <label class="kb-ref-row"><span>Eğri</span><input type="range" min="0.5" max="3" step="0.1" value="1" data-f="curve"></label>
          <label class="kb-chk"><input type="checkbox" data-f="all" checked><span>Tüm kanallar (kapalı: yalnız ${esc(trName(tid))})</span></label>`,
      }[effect === "tape_start" ? "tape_stop" : effect] || "";
      body.innerHTML = `<div class="kb-b6b-now"><b>${esc(MOTION_TR[effect] || effect)}</b><span class="kb-mut">${t0.toFixed(2)}–${t1.toFixed(2)} sn · ${esc(trName(tid))}</span></div>
        ${field}${PROG_HTML}<div class="kb-mut">Klip olarak eklenir (kaynak ve söz değişmez); Ctrl+Z tek adımda geri alır.</div>
        <div class="kb-pop-btns"><button type="button" class="btn ok" data-f="go">Uygula</button></div>`;
      const q = (k) => body.querySelector(`[data-f="${k}"]`);
      if (q("pitch_drop")) q("pitch_drop").oninput = () => { q("pdL").textContent = `${q("pitch_drop").value} yt`; };
      if (q("decay_db") && q("ddL")) q("decay_db").oninput = () => { q("ddL").textContent = `${q("decay_db").value} dB`; };
      q("go").onclick = async () => {
        const args = { track: tid, start: t0, end: t1 };
        if (effect === "stutter") { args.rate = q("rate").value; args.pitch_drop = +q("pitch_drop").value; args.decay_db = +q("decay_db").value; }
        else if (effect === "word_repeat") { args.count = +q("count").value; args.grid = q("grid").value; args.decay_db = +q("decay_db").value; }
        else if (effect === "adlib_tag") {
          const sv = q("src").value;
          if (sv.startsWith("meme:")) args.meme = sv.slice(5);
          else { args.source_track = tid; args.source_start = t0; args.source_end = t1; }
          const bar = 4 * 60 / (+P().bpm || 120);
          const nb = { next4: 4, next8: 8, next16: 16 }[q("where").value] || 4;
          args.start = t1; args.end = t1 + nb * bar;
          args.every = +q("every").value; args.offset = +q("offset").value;
          delete args.track;
        } else if (effect === "tape_stop" || effect === "tape_start") {
          const bv = q("bars").value;
          if (bv !== "region") { delete args.start; delete args.end; args.at = effect === "tape_stop" ? t1 : t0; args.bars = +bv; }
          args.curve = +q("curve").value;
          if (!q("all").checked) args.tracks = [tid];
          delete args.track;
        }
        q("go").disabled = true;
        await runMotion(effect, args, b);
        q("go").disabled = false;
      };
      place(b, x, y);
    }

    function openOutro(t0, t1, x, y) {
      const p = P();
      if (!p) return;
      const b = box("outro", "Dramatik outro", 320);
      const body = b.querySelector(".kb-b6b-body");
      const bar = 4 * 60 / (+p.bpm || 120);
      const a = t0 ?? Math.max(0, playhead()), z = t1 ?? a + 4 * bar;
      body.innerHTML = `<div class="kb-mut">Yavaşlama (bant) + büyük reverb + impact + fade — tüm duyulan kanallarda.</div>
        <label class="kb-ref-row"><span>Başlangıç</span><input type="number" step="0.1" min="0" value="${a.toFixed(2)}" data-o="a"><b>sn</b></label>
        <label class="kb-ref-row"><span>Bitiş</span><input type="number" step="0.1" min="0" value="${z.toFixed(2)}" data-o="z"><b>sn</b></label>
        <label class="kb-ref-row"><span>Son hız</span><input type="range" min="0.3" max="0.9" step="0.05" value="0.55" data-o="slow"></label>
        <label class="kb-ref-row"><span>Vuruş</span><select class="kb-sel" data-o="hit"><option value="impact">Impact (başta)</option><option value="riser">Riser (sonda)</option><option value="both">İkisi</option><option value="none">Yok</option></select></label>
        ${PROG_HTML}<div class="kb-pop-btns"><button type="button" class="btn ok" data-o="go">Outro yap</button></div>`;
      const q = (k) => body.querySelector(`[data-o="${k}"]`);
      q("go").onclick = async () => {
        q("go").disabled = true;
        const r = await runComedy("outro", { start: +q("a").value, end: +q("z").value, slow_to: +q("slow").value, hit: q("hit").value }, b);
        q("go").disabled = false;
        if (r?.ok) b.hidden = true;
      };
      place(b, x, y);
    }

    // ---------------------------------------------------------------- 2) komik efektler
    function openComedy() {
      const p = P();
      if (!p) return;
      const b = box("comedy", "Komik efektler", 340);
      const body = b.querySelector(".kb-b6b-body");
      const tid = selTrack();
      const sel = [...(TL()?.selection?.() || [])];
      body.innerHTML = `<label class="kb-ref-row"><span>Kanal</span><select class="kb-sel" data-c="track">${p.tracks.map((t) => `<option value="${esc(t.id)}" ${t.id === tid ? "selected" : ""}>${esc(t.name || t.id)}</option>`).join("")}</select></label>
        <label class="kb-ref-row"><span>Hedef</span><select class="kb-sel" data-c="target"><option value="track">Kanalın tamamı (zincir sonuna)</option>${sel.length ? `<option value="clips" selected>Seçili ${sel.length} klip</option>` : ""}</select></label>
        <label class="kb-ref-row"><span>Şiddet</span><input type="range" min="25" max="200" step="5" value="100" data-c="amount"><b data-c="amL">%100</b></label>
        <div class="kb-fun-grid">${Object.entries(COMEDY_TR).filter(([k]) => k !== "outro").map(([k, v]) => `<button type="button" class="btn" data-preset="${k}">${esc(v)}</button>`).join("")}
          <button type="button" class="btn" data-preset="outro">Dramatik outro…</button></div>
        ${PROG_HTML}<div class="kb-pop-btns"><button type="button" class="btn" data-c="rm" title="Bu kanaldaki tüm komik modülleri kaldır">Kaldır</button></div>
        <div class="kb-mut">Yerleşik (numpy / Rubber Band); Graillon gerekmez. Ctrl+Z geri alır.</div>`;
      const q = (k) => body.querySelector(`[data-c="${k}"]`);
      q("amount").oninput = () => { q("amL").textContent = `%${q("amount").value}`; };
      body.querySelectorAll("[data-preset]").forEach((btn) => {
        btn.onclick = async () => {
          const pr = btn.dataset.preset;
          if (pr === "outro") { openOutro(null, null); return; }
          const args = { track: q("track").value, amount: +q("amount").value };
          if (q("target").value === "clips") args.clip_ids = [...(TL()?.selection?.() || [])];
          btn.disabled = true;
          await runComedy(pr, args, b);
          btn.disabled = false;
        };
      });
      q("rm").onclick = () => runComedy("remove", { track: q("track").value }, b);
      place(b);
    }

    // ---------------------------------------------------------------- 3) meme paleti
    async function refreshPalette() {
      const r = await api()?.beat_meme_list?.(S.q, S.tag, "").catch(() => null);
      if (r?.ok) { S.items = r.items || []; S.tags = r.tags || []; }
      renderPalette();
    }
    function renderPalette() {
      const b = S.boxes.meme;
      if (!b) return;
      const list = b.querySelector('[data-p="list"]');
      const tags = b.querySelector('[data-p="tags"]');
      tags.innerHTML = S.tags.slice(0, 18).map((t) => `<button type="button" class="kb-chip ${S.tag === t.tag ? "ok" : ""}" data-tag="${esc(t.tag)}">#${esc(t.tag)} ${t.n}</button>`).join("");
      list.innerHTML = S.items.length ? S.items.map((it) => `
        <div class="kb-edit-loop kb-meme-it" draggable="true" data-id="${esc(it.id)}" title="Zaman çizelgesine sürükle">
          <button type="button" class="btn ic" data-a="play" title="Dinle">▶</button>
          <span><b>${esc(it.name)}</b> <span class="kb-mut">${(+it.duration).toFixed(1)} sn · ${esc((it.tags || []).map((t) => "#" + t).join(" "))}</span></span>
          <span class="kb-chip ${it.license === "own" ? "mid" : "ok"}" title="${esc(it.license_url || it.url || "")}">${esc(it.license_label)}</span>
          <button type="button" class="btn ic" data-a="add" title="Çalma çizgisine ekle">＋</button>
          <button type="button" class="btn ic" data-a="del" title="Paletten sil">🗑</button>
        </div>`).join("") : `<div class="kb-mut">Palet boş — dosya ekle, sentezle ya da CC0 ara.</div>`;
    }
    async function placeItem(id, at, tid) {
      const p = P();
      if (!p) return;
      const it = S.items.find((x) => x.id === id);
      const r = await host.serverMutate(`✓ “${it?.name || "ses"}” → ${at.toFixed(2)} sn`, () => host.runJob("beat_meme_place", [p.id, id, at, tid || "", ""]));
      if (!r?.ok) host.setStatus("Yerleştirilemedi: " + errText(r));
    }
    function openPalette() {
      const b = box("meme", "Meme ses paleti", 470);
      const body = b.querySelector(".kb-b6b-body");
      body.innerHTML = `
        <div class="kb-ref-row"><input type="search" placeholder="Ara (ad, etiket)…" data-p="q" value="${esc(S.q)}"><button type="button" class="btn" data-p="file">Dosya ekle</button></div>
        <div class="kb-fun-tags" data-p="tags"></div>
        <div class="kb-edit-loops" data-p="list"></div>
        <details class="kb-fun-sec"><summary>Kendin üret (Kami sentezi, CC0)</summary>
          <div class="kb-fun-grid">${Object.entries(SYNTH_TR).map(([k, v]) => `<button type="button" class="btn" data-synth="${k}">${esc(v)}</button>`).join("")}</div></details>
        <details class="kb-fun-sec"><summary>CC0 / kamu malı ara (Openverse, Freesound)</summary>
          <div class="kb-ref-row"><select class="kb-sel" data-p="prov"><option value="openverse">Openverse</option><option value="freesound">Freesound</option></select>
            <input type="search" placeholder="ör. air horn, bruh, vine boom" data-p="rq"><button type="button" class="btn" data-p="rgo">Ara</button></div>
          <div class="kb-mut" data-p="rst">Yalnız CC0 ve kamu malı sonuçlar gösterilir; diğer lisanslar reddedilir.</div>
          <div class="kb-edit-loops" data-p="rlist"></div>
          <div class="kb-ref-row" data-p="keyrow"><input type="password" autocomplete="off" placeholder="Freesound API anahtarı (freesound.org/apiv2/apply)" data-p="key"><button type="button" class="btn" data-p="keyset">Kaydet</button></div>
        </details>${PROG_HTML}`;
      const q = (k) => body.querySelector(`[data-p="${k}"]`);
      let tmr = 0;
      q("q").oninput = () => { clearTimeout(tmr); tmr = setTimeout(() => { S.q = q("q").value; refreshPalette(); }, 200); };
      q("tags").onclick = (e) => { const t = e.target.closest("[data-tag]"); if (!t) return; S.tag = S.tag === t.dataset.tag ? "" : t.dataset.tag; refreshPalette(); };
      q("file").onclick = async () => {
        const pick = await api()?.beat_pick_audio?.();
        if (!pick?.path) return;
        const r = await host.runJob("beat_meme_add_file", [pick.path, "", ["kendi"]]);
        host.setStatus(r?.ok ? `✓ Palete eklendi: ${r.item.name} (Kendi dosyam)` : "Eklenemedi: " + errText(r));
        refreshPalette();
      };
      body.querySelectorAll("[data-synth]").forEach((btn) => {
        btn.onclick = async () => {
          btn.disabled = true;
          const r = await host.runJob("beat_meme_add_synth", [btn.dataset.synth, "", []]);
          btn.disabled = false;
          host.setStatus(r?.ok ? `✓ Üretildi: ${r.item.name} (Kami sentezi, CC0)` : "Üretilemedi: " + errText(r));
          refreshPalette();
        };
      });
      q("list").onclick = async (e) => {
        const row = e.target.closest(".kb-meme-it");
        const a = e.target.closest("[data-a]")?.dataset.a;
        if (!row || !a) return;
        const it = S.items.find((x) => x.id === row.dataset.id);
        if (!it) return;
        if (a === "play") playFile(it.path);
        else if (a === "add") placeItem(it.id, playhead(), "");
        else if (a === "del") { await api()?.beat_meme_remove?.(it.id); refreshPalette(); }
      };
      q("list").addEventListener("dragstart", (e) => {
        const row = e.target.closest(".kb-meme-it");
        if (!row) return;
        e.dataTransfer.effectAllowed = "copy";
        try { e.dataTransfer.setData(MT_MEME, row.dataset.id); e.dataTransfer.setData("text/plain", "kami-meme:" + row.dataset.id); } catch {}
      });
      q("rgo").onclick = async () => {
        const prov = q("prov").value, query = q("rq").value.trim();
        if (!query) return;
        q("rst").textContent = "Aranıyor…";
        const r = await host.runJob("beat_meme_remote_search", [prov, query, 1]);
        if (!r?.ok) { q("rst").textContent = "Arama olmadı: " + errText(r); return; }
        S.remote = r.results || [];
        q("rst").textContent = `${S.remote.length} CC0/kamu malı sonuç` + (r.rejected ? ` (${r.rejected} lisans/uzunluk nedeniyle elendi)` : "");
        q("rlist").innerHTML = S.remote.map((x, i) => `<div class="kb-edit-loop"><span></span><span><b>${esc(x.name)}</b> <span class="kb-mut">${esc(x.author)} · ${(+x.duration).toFixed(1)} sn</span></span>
          <span class="kb-chip ok">${esc(x.license.toUpperCase())}</span><button type="button" class="btn ic" data-r="${i}" title="Palete ekle">＋</button><span></span></div>`).join("");
      };
      q("rlist").onclick = async (e) => {
        const i = e.target.closest("[data-r]")?.dataset.r;
        if (i == null) return;
        const res = S.remote[+i];
        const r = await host.runJob("beat_meme_remote_add", [res, "", []]);
        host.setStatus(r?.ok ? `✓ Palete eklendi: ${r.item.name} (${r.item.license_label})` : "Eklenemedi: " + errText(r));
        refreshPalette();
      };
      q("keyset").onclick = async () => {
        const k = q("key").value.trim();
        if (!k) return;
        const r = await api()?.beat_meme_key_set?.(k).catch(() => null);
        q("key").value = "";
        host.setStatus(r?.ok ? "✓ Freesound anahtarı güvenli kaydedildi (DPAPI)." : "Anahtar kaydedilemedi: " + errText(r));
      };
      place(b, window.innerWidth - 500, 80);
      refreshPalette();
    }
    const dragKind = (e) => (e.dataTransfer?.types || []).includes(MT_MEME);
    async function dropOnTimeline(e, at) {
      let id = "";
      try { id = e.dataTransfer.getData(MT_MEME); } catch {}
      if (!id) { const m = /^kami-meme:(.+)$/.exec(String(e.dataTransfer.getData("text/plain") || "")); if (m) id = m[1]; }
      if (!id || !at) return false;
      const lane = P()?.tracks?.find((t) => t.id === at.lane);
      await placeItem(id, at.t, lane && lane.role !== "beat" && lane.role !== "vocal" ? lane.id : "");
      return true;
    }

    // ---------------------------------------------------------------- 4) tarz donusturucu
    async function openConvert() {
      const p = P();
      if (!p) return;
      const b = box("convert", "Tarz dönüştür", 480);
      const body = b.querySelector(".kb-b6b-body");
      const t = await api()?.beat_style_convert_targets?.().catch(() => null);
      const targets = t?.targets || [];
      body.innerHTML = `<div class="kb-mut">“Bunu drill yap”: önce plan gösterilir, sonra uygulanır (önce sürüm kaydedilir; Ctrl+Z tek adımda geri alır).</div>
        <div class="kb-fun-cards">${targets.map((x) => `<button type="button" class="kb-fun-card" data-t="${esc(x.id)}"><b>${esc(x.label)}</b><span class="kb-mut">${esc(x.desc)}</span></button>`).join("")}</div>
        <div data-v="plan"></div>${PROG_HTML}
        <div class="kb-pop-btns"><button type="button" class="btn ok" data-v="go" disabled>Uygula</button></div>`;
      const q = (k) => body.querySelector(`[data-v="${k}"]`);
      let cur = "";
      body.querySelectorAll("[data-t]").forEach((c) => {
        c.onclick = async () => {
          body.querySelectorAll("[data-t]").forEach((x) => x.classList.toggle("on", x === c));
          cur = c.dataset.t;
          q("plan").innerHTML = `<div class="kb-mut">Plan hazırlanıyor…</div>`;
          const r = await host.runJob("beat_style_convert", [P().id, cur, "plan", {}]);
          if (!r?.ok) { q("plan").innerHTML = `<div class="kb-b6b-warn">${esc(errText(r))}</div>`; q("go").disabled = true; return; }
          const pl = r.plan;
          q("plan").innerHTML = `<div class="kb-b6b-now"><b>${esc(pl.label)}</b><span class="kb-mut">${pl.bpm0} → ${pl.bpm} BPM · ton ${pl.semi > 0 ? "+" : ""}${pl.semi} yt</span></div>
            <ol class="kb-fun-steps">${pl.steps.map((s) => `<li>${esc(s.label)}</li>`).join("")}</ol>
            ${pl.notes.length ? `<div class="kb-b6b-warn">${pl.notes.map(esc).join("<br>")}</div>` : ""}`;
          q("go").disabled = false;
        };
      });
      q("go").onclick = async () => {
        if (!cur) return;
        q("go").disabled = true;
        progRow(b, true, 5, "Başlıyor…");
        const r = await host.serverMutate(`✓ Tarz dönüştürüldü (geri al: Ctrl+Z)`, () => host.runJob("beat_style_convert", [P().id, cur, "apply", {}], () => pollProg(b)));
        progRow(b, false);
        q("go").disabled = false;
        if (!r?.ok) { host.setStatus("Dönüştürülemedi: " + errText(r)); return; }
        const w = r.info?.warnings || [];
        host.setStatus(`✓ ${r.info.label}: ${r.info.bpm} BPM ${r.info.key || ""}${w.length ? " — " + w[0] : ""} (Ctrl+Z geri alır)`);
        b.hidden = true;
      };
      place(b);
    }

    refreshPalette();
    return { onMotion, openMotion, openComedy, openOutro, openPalette, openConvert, dropOnTimeline, dragKind, refreshPalette };
  }

  root.BeatFun = { create, REGION_ITEMS, MT_MEME };
})(typeof window !== "undefined" ? window : globalThis);
