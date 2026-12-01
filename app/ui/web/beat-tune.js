"use strict";
/* Kami Beat B4: "Ton & Zamanlama" paneli (window.BeatTune).
   - Nota gorunumu (Retune benzeri): piyano satirlari, gam notalari vurgulu, ham perde egrisi + duzeltilmis egri,
     nota bloklari; hedefe cekilmis hal hayalet blok. Blok dikey surukle = hedef nota, cift tik = bu notayi
     duzeltme disi birak / geri al, sag tik: gama oturt / oldugu gibi birak / yarim ton +- / otomatik.
   - Kaydiricilar: Guc, Hiz (ms; 0 = sert 'robot'), Insanlik (vibrato koru), Formant koru; hizli onayarlar
     Dogal / Siki / Robot-Hyperpop; gam secici: Otomatik (proje tonu) / Beat'ten bul / Vokalden bul / elle.
   - Zamanlama: izgara, guc, pencere, 'Ritme oturt'; zaman cizelgesinde kelime basina erken/gec isaretleri (renk + ms),
     elle zamanli kelimeler kilitli. A/B (ac/kapat) aninda; her islem tek geri al adimi.
   Is mantigi Python'da (beat_pitch / beat_tune / beat_warp): bu dosya api.beat_tune_op'u cagirip donen tracks'i
   uygular. Soz metnine hic yazmaz. */
(function (root) {
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const NOTE_TR = ["Do", "Do#", "Re", "Re#", "Mi", "Fa", "Fa#", "Sol", "Sol#", "La", "La#", "Si"];
  const NOTE_EN = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"];
  const PRESETS = [["dogal", "Doğal", "güç 60 · 60 ms · vibrato korunur"], ["siki", "Sıkı", "güç 90 · 20 ms"],
    ["robot", "Robot/Hyperpop", "güç 100 · 0 ms (sert)"]];
  const GRIDS = { "1/8": 0.5, "1/16": 0.25, "1/8t": 1 / 3, "1/16t": 1 / 6 };
  const ROW = 11;

  function create(opts) {
    const api = () => opts.api();
    const P = () => opts.getProj();
    const TL = () => opts.TL();
    const $ = (s) => document.querySelector(s);
    const S = { tid: "", cid: "", view: null, busy: false, seq: 0, timer: 0, timing: null, grid: "1/16",
      wamount: 70, wwin: 90, drag: null };

    const visible = () => !$("#pane-tune")?.hidden;
    const track = () => (P()?.tracks || []).find((t) => t.id === S.tid) || null;
    const clip = () => (track()?.clips || []).find((c) => c.id === S.cid) || null;
    function part() {
      const p = P();
      return p ? { id: p.id, tracks: p.tracks, buses: p.buses || [], bpm: p.bpm, lyrics: p.lyrics || "",
        lyric_times: p.lyric_times || {}, key: p.key || "", key_known: !!p.key_known, sections: p.sections || [] } : null;
    }
    function audible(tr) {
      const BC = root.BeatClips;
      const list = BC?.stackView ? BC.stackView(tr?.clips || [], true) : (tr?.clips || []);
      return list.filter((c) => c.path && !c.muted && !String(c.id).includes("~"));
    }
    function pickClip() {
      const tr = track();
      if (!tr) { S.cid = ""; return; }
      const sel = [...(TL()?.selection?.() || [])].find((id) => (tr.clips || []).some((c) => c.id === id));
      if (sel) S.cid = sel;
      if (!(tr.clips || []).some((c) => c.id === S.cid)) S.cid = audible(tr)[0]?.id || "";
    }

    // ---------------- islem (tek geri al adimi) ----------------
    async function op(name, args, label, keepView) {
      const p = part();
      if (!p || !api()?.beat_tune_op) return null;
      const before = opts.snap();
      const r = await opts.runJob("beat_tune_op", [p, name, Object.assign({ track: S.tid }, args || {})]).catch((e) => ({ ok: false, message: String(e) }));
      if (!r?.ok) { opts.onStatus(r?.message || ("İşlem yapılamadı: " + (r?.error || "?"))); return r; }
      const P0 = P();
      P0.tracks = r.tracks;
      if (name === "scale_set" || name === "scale_sync") { P0.key = r.key; P0.key_known = r.key_known; }
      opts.commitFrom(label, before);
      const fl = r.info?.sync?.flagged || [];
      if (fl.length) opts.onStatus(`${label} — ${fl.length} zincir elle değiştirilmiş, gamı ezilmedi: ${fl.map((f) => `${f.plugin} (${f.reason})`).join(", ").slice(0, 160)}`);
      if (!keepView) soon();
      return r;
    }

    // ---------------- veri ----------------
    async function refresh() {
      if (!visible() || !P()) return;
      if (!S.tid || !track()) S.tid = opts.selTid() || "vocal1";
      pickClip();
      renderPanel();
      const c = clip();
      if (!c) { S.view = null; drawNotes(); return; }
      const seq = ++S.seq;
      S.busy = true;
      setInfo("Perde analiz ediliyor… (ilk seferde birkaç saniye)");
      const r = await opts.runJob("beat_tune_view", [part(), S.tid, S.cid]).catch(() => null);
      S.busy = false;
      if (seq !== S.seq) return;
      S.view = r?.ok ? r : null;
      if (!r?.ok) setInfo("Analiz yok: " + (r?.error || "?"));
      renderPanel();
      drawNotes();
      refreshTiming();
    }
    async function refreshTiming() {
      const p = part();
      if (!p || !api()?.beat_timing_view) return;
      const r = await api().beat_timing_view(p, S.tid, S.grid).catch(() => null);
      S.timing = r?.ok ? r : null;
      renderTiming();
      drawLayer();
    }
    function soon() { clearTimeout(S.timer); S.timer = setTimeout(refresh, 250); }
    function setInfo(t) { const el = $("#tnInfo"); if (el) el.textContent = t || ""; }

    // ---------------- panel ----------------
    function keyOpts(cur) {
      const out = [];
      for (let pc = 0; pc < 12; pc++) for (const m of ["", "m"]) {
        const k = NOTE_EN[pc] + m;
        out.push(`<option value="${k}" ${cur === k ? "selected" : ""}>${k} · ${NOTE_TR[pc]} ${m ? "minör" : "majör"}</option>`);
      }
      return out.join("");
    }
    function renderPanel() {
      const body = $("#tnBody");
      if (!body) return;
      const ts = $("#tnTrack");
      if (ts) ts.innerHTML = (P()?.tracks || []).filter((t) => t.role !== "beat").map((t) => `<option value="${esc(t.id)}" ${t.id === S.tid ? "selected" : ""}>${esc(t.name || t.id)}</option>`).join("");
      const tr = track();
      const c = clip();
      if (!tr || !c) { body.innerHTML = `<div class="kb-wd-empty kb-mut">Bu kanalda klip yok. Kayıt al ya da 📂 Ses ekle; sonra burada ton ve zamanlamayı düzelt.</div>`; return; }
      const t = c.tune || null;
      const w = c.warp || null;
      const v = S.view;
      const scale = t ? (Array.isArray(t.scale) ? "custom" : (t.scale || "auto")) : "auto";
      const projKey = P()?.key_known || (P()?.key && P().key !== "Am") ? P().key : "";
      const clipsSel = audible(tr).map((x, i) => `<option value="${esc(x.id)}" ${x.id === S.cid ? "selected" : ""}>${i + 1}. klip ${Number(x.start).toFixed(1)} sn${x.tune ? " ♪" : ""}${x.warp ? " ⏱" : ""}</option>`).join("");
      const rep = v?.report;
      const after = v?.after;
      const sl = (k, lbl, min, max, step, val, unit) => `<label class="kb-tn-sl"><span>${lbl}</span><input type="range" data-tk="${k}" min="${min}" max="${max}" step="${step}" value="${val}"><b>${val}${unit}</b></label>`;
      body.innerHTML = `
        <div class="kb-tn-row"><select class="kb-sel" id="tnClip" title="Klip">${clipsSel}</select>
          <span class="kb-mut" id="tnInfo">${S.busy ? "Analiz ediliyor…" : (v ? esc(v.advice || "") : "")}</span></div>
        <div class="kb-tn-sec"><b>Ton düzeltme</b>
          <label class="kb-tn-ab"><input type="checkbox" id="tnOn" ${t && t.on !== false ? "checked" : ""}> ${t ? "Açık (A/B)" : "Kapalı"}</label>
          ${t ? `<button class="btn ghost sm" id="tnClear" title="Ton düzeltmeyi bu klipten kaldır">Kaldır</button>` : ""}</div>
        <div class="kb-tn-row">${PRESETS.map(([k, n, d]) => `<button class="btn sm ${t?.preset === k ? "on" : ""}" data-tp="${k}" title="${esc(d)}">${esc(n)}</button>`).join("")}</div>
        <div class="kb-tn-row kb-tn-scale">
          <select class="kb-sel" id="tnScale" title="Gam">
            <option value="auto" ${scale === "auto" ? "selected" : ""}>Otomatik (proje tonu${projKey ? ": " + esc(projKey) : " bilinmiyor → vokalden"})</option>
            <option value="__beat">Beat'ten bul → proje tonu</option>
            <option value="__vocal">Vokalden bul → proje tonu</option>
            <option value="chromatic" ${scale === "chromatic" ? "selected" : ""}>Kromatik (her yarım ton)</option>
            <optgroup label="Elle (yalnız bu klip)">${keyOpts(scale)}</optgroup>
            ${scale === "custom" ? `<option value="custom" selected>Özel nota kümesi</option>` : ""}
          </select>
          <span class="kb-mut">${v ? "Gam: " + esc(v.scale) : ""}</span></div>
        ${sl("amount", "Güç", 0, 100, 1, t ? Math.round(t.amount) : 60, "")}
        ${sl("speed_ms", "Hız", 0, 200, 1, t ? Math.round(t.speed_ms) : 60, " ms")}
        ${sl("humanize", "İnsanlık", 0, 100, 1, t ? Math.round(t.humanize) : 70, "")}
        <label class="kb-tn-ab"><input type="checkbox" id="tnFormant" ${!t || t.formant !== false ? "checked" : ""}> Formant koru (ses rengi kaymasın)</label>
        <div class="kb-tn-rep kb-mut">${rep ? `${rep.notes} nota · sapma ${rep.mean_abs_cents ?? "—"} cent${after?.mean_abs_cents != null ? ` → düzeltme sonrası ~${after.mean_abs_cents} cent` : ""} · gam dışı %${rep.out_of_scale_pct}` : ""}</div>
        <div class="kb-tn-roll" id="tnRoll"><canvas id="tnCanvas"></canvas><div class="kb-tn-notes" id="tnNotes"></div></div>
        <div class="kb-mut kb-tn-hint">Nota bloğunu yukarı/aşağı sürükle = hedef nota · çift tık = bu notayı düzeltme · sağ tık: menü. Canlı monitörde ton düzeltme duyulmaz (çevrimdışı işlenir).</div>
        <div class="kb-tn-sec"><b>Zamanlama</b>
          <label class="kb-tn-ab"><input type="checkbox" id="twOn" ${w && w.on !== false ? "checked" : ""} ${w ? "" : "disabled"}> ${w ? "Açık (A/B)" : "Yok"}</label>
          ${w ? `<button class="btn ghost sm" id="twClear">Kaldır</button>` : ""}</div>
        <div class="kb-tn-row">
          <select class="kb-sel" id="twGrid" title="Izgara">${Object.keys(GRIDS).map((g) => `<option ${g === S.grid ? "selected" : ""}>${g}</option>`).join("")}</select>
          <label class="kb-tn-sl sm"><span>Güç</span><input type="range" id="twAmt" min="0" max="100" step="5" value="${S.wamount}"><b>${S.wamount}</b></label>
          <label class="kb-tn-sl sm"><span>Pencere</span><input type="range" id="twWin" min="20" max="200" step="5" value="${S.wwin}"><b>${S.wwin} ms</b></label>
          <button class="btn sm" id="twFix" title="Kaymış heceleri beat'e oturt (elle zamanlı kelimeler 🔒 oynamaz)">Ritme oturt</button></div>
        <div class="kb-tn-timing" id="tnTiming"></div>`;
      bindPanel();
    }
    function renderTiming() {
      const el = $("#tnTiming");
      if (!el) return;
      const tm = S.timing;
      if (!tm || !tm.words?.length) { el.innerHTML = `<span class="kb-mut">Kelime zamanı yok: Kelimeler panelinden yazıya dök (yoksa hece başlangıçları kullanılır).</span>`; return; }
      const st = tm.stats || {};
      el.innerHTML = `<div class="kb-mut">${tm.words.length} kelime · ızgaraya ort. ${st.mean_abs_ms ?? "—"} ms · geç ${tm.late} · erken ${tm.early}</div>
        <div class="kb-tn-words">${tm.words.slice(0, 160).map((w) => {
          const d = w.dev_ms, cls = Math.abs(d) <= 15 ? "ok" : (d > 0 ? "late" : "early");
          return `<span class="kb-tn-w ${cls}" title="${esc(w.w || "·")} ${d > 0 ? "+" : ""}${d} ms${w.manual ? " · elle zamanlı (kilitli)" : ""}">${w.manual ? "🔒" : ""}${esc(w.w || "·")}<i>${d > 0 ? "+" : ""}${Math.round(d)}</i></span>`;
        }).join("")}</div>`;
    }
    function bindPanel() {
      const body = $("#tnBody");
      $("#tnClip")?.addEventListener("change", (e) => { S.cid = e.target.value; refresh(); });
      $("#tnOn")?.addEventListener("change", (e) => {
        const c = clip();
        if (!c?.tune) op("tune_set", { clip_id: S.cid, preset: "dogal" }, "Ton düzeltme açıldı (Doğal)");
        else op("tune_toggle", { clip_id: S.cid, on: e.target.checked }, e.target.checked ? "Ton düzeltme açık" : "Ton düzeltme kapalı (A/B)");
      });
      $("#tnClear")?.addEventListener("click", () => op("tune_clear", { clip_id: S.cid }, "Ton düzeltme kaldırıldı"));
      body.querySelectorAll("[data-tp]").forEach((b) => b.addEventListener("click", () => op("tune_set", { clip_id: S.cid, preset: b.dataset.tp }, `Ton: ${b.textContent}`)));
      body.querySelectorAll("[data-tk]").forEach((inp) => {
        inp.addEventListener("input", () => { inp.nextElementSibling.textContent = inp.value + (inp.dataset.tk === "speed_ms" ? " ms" : ""); });
        inp.addEventListener("change", () => op("tune_set", { clip_id: S.cid, [inp.dataset.tk]: +inp.value }, `Ton ${inp.previousElementSibling.textContent}: ${inp.value}`));
      });
      $("#tnFormant")?.addEventListener("change", (e) => op("tune_set", { clip_id: S.cid, formant: e.target.checked }, e.target.checked ? "Formant korunuyor" : "Formant koruma kapalı"));
      $("#tnScale")?.addEventListener("change", (e) => scalePick(e.target.value));
      $("#twOn")?.addEventListener("change", (e) => op("warp_toggle", { clip_id: S.cid, on: e.target.checked }, e.target.checked ? "Zamanlama düzeltme açık" : "Zamanlama düzeltme kapalı (A/B)"));
      $("#twClear")?.addEventListener("click", () => op("warp_clear", { clip_id: S.cid }, "Zamanlama düzeltme kaldırıldı"));
      $("#twGrid")?.addEventListener("change", (e) => { S.grid = e.target.value; refreshTiming(); });
      const rng = (id, key, unit) => { const el = $(id); el?.addEventListener("input", () => { S[key] = +el.value; el.nextElementSibling.textContent = el.value + unit; }); };
      rng("#twAmt", "wamount", "");
      rng("#twWin", "wwin", " ms");
      $("#twFix")?.addEventListener("click", () => op("warp_fix", { clip_id: S.cid, grid: S.grid, amount: S.wamount, window_ms: S.wwin }, `Ritme oturtuldu (${S.grid}, güç ${S.wamount})`).then((r) => {
        const c = r?.info?.clips?.[0];
        if (c) opts.onStatus(`Ritme oturtuldu: ${c.fixed} hece · ızgara sapması ${c.before?.mean_abs_ms ?? "?"} → ${c.after?.mean_abs_ms ?? "?"} ms${c.manual ? ` · ${c.manual} elle zamanlı kelime kilitli` : ""}`);
      }));
    }
    async function scalePick(val) {
      if (val === "__beat" || val === "__vocal") {
        opts.onStatus(val === "__beat" ? "Beat'in tonu bulunuyor…" : "Vokalin tonu bulunuyor…");
        const r = await opts.runJob("beat_scale_detect", [part(), val === "__beat" ? "beat" : "vocal", S.tid]).catch(() => null);
        if (!r?.ok || !r.key) { opts.onStatus("Ton bulunamadı: " + (r?.error || "?")); renderPanel(); return; }
        await op("scale_set", { key: r.key }, `Proje tonu: ${r.key}${r.tr ? " (" + r.tr + ")" : ""} — ${val === "__beat" ? "beat'ten" : "vokalden"}`, true);
        if (clip()?.tune && clip().tune.scale !== "auto") await op("tune_set", { clip_id: S.cid, scale: "auto" }, "Klip gamı: proje tonu", true);
        soon();
        return;
      }
      if (!clip()?.tune) { await op("tune_set", { clip_id: S.cid, preset: "dogal", scale: val }, `Ton düzeltme (Doğal) · gam ${val}`); return; }
      op("tune_set", { clip_id: S.cid, scale: val }, `Klip gamı: ${val === "auto" ? "proje tonu" : val}`);
    }

    // ---------------- nota gorunumu ----------------
    function geom() {
      const v = S.view, c = clip();
      if (!v || !c) return null;
      const roll = $("#tnRoll");
      const W = Math.max(200, roll?.clientWidth || 300);
      const BCs = root.BeatClips;
      const len = (Number(c.src_out) - Number(c.src_in)) || 1;
      const t0 = Number(c.start) || 0, t1 = t0 + len;
      const ms = v.notes.flatMap((n) => [n.midi, n.target ?? n.midi]).concat(v.midi.filter((m) => m > 0));
      let lo = Math.floor(Math.min(...(ms.length ? ms : [57])) - 2), hi = Math.ceil(Math.max(...(ms.length ? ms : [69])) + 2);
      if (hi - lo < 12) { const mid = (hi + lo) / 2; lo = Math.floor(mid - 6); hi = Math.ceil(mid + 6); }
      const H = (hi - lo + 1) * ROW;
      return { W, H, lo, hi, t0, t1, x: (t) => (t - t0) / (t1 - t0) * W, y: (m) => (hi - m) * ROW + ROW / 2, bc: BCs };
    }
    function gridOrigin(t) {
      const p = P();
      let best = null;
      for (const s of p?.sections || []) { if (s.start <= t && t < s.end) return s.start; if (s.start <= t && (best === null || s.start > best)) best = s.start; }
      if (best !== null) return best;
      const beat = (p?.tracks || []).find((x) => x.role === "beat");
      if (beat?.clips?.length) return Math.min(...beat.clips.filter((c) => !c.muted).map((c) => Number(c.start) || 0));
      return Number(p?.lyric_times?.start) || 0;
    }
    function drawNotes() {
      const cv = $("#tnCanvas"), box = $("#tnNotes");
      if (!cv || !box) return;
      const g = geom();
      if (!g) { cv.width = 0; box.innerHTML = ""; return; }
      const dpr = window.devicePixelRatio || 1;
      cv.width = g.W * dpr; cv.height = g.H * dpr; cv.style.width = g.W + "px"; cv.style.height = g.H + "px";
      box.style.height = g.H + "px";
      const x = cv.getContext("2d");
      x.setTransform(dpr, 0, 0, dpr, 0, 0);
      const pcs = S.view.pcs;
      for (let m = g.lo; m <= g.hi; m++) {           // piyano satirlari (gam notalari vurgulu)
        const inS = !pcs || pcs.includes(((m % 12) + 12) % 12);
        const black = [1, 3, 6, 8, 10].includes(((m % 12) + 12) % 12);
        x.fillStyle = inS ? (black ? "rgba(157,107,255,.10)" : "rgba(157,107,255,.16)") : (black ? "rgba(0,0,0,.35)" : "rgba(0,0,0,.18)");
        x.fillRect(0, (g.hi - m) * ROW, g.W, ROW - 1);
        if (m % 12 === 0 || (inS && ROW >= 10 && g.W > 260)) {
          x.fillStyle = "rgba(237,233,246,.45)"; x.font = "9px monospace";
          x.fillText(NOTE_EN[((m % 12) + 12) % 12] + (Math.floor(m / 12) - 1), 2, (g.hi - m) * ROW + 9);
        }
      }
      const bpm = Number(P()?.bpm) || 120;           // vurus izgarasi (zaman cizelgesiyle ayni koken)
      const step = 60 / bpm * (GRIDS[S.grid] || 0.25), beat = 60 / bpm;
      const o = gridOrigin(g.t0);
      for (let t = o + Math.ceil((g.t0 - o) / step) * step; t < g.t1; t += step) {
        const isBeat = Math.abs(((t - o) / beat) - Math.round((t - o) / beat)) < 1e-6;
        x.fillStyle = isBeat ? "rgba(237,233,246,.22)" : "rgba(237,233,246,.07)";
        x.fillRect(Math.round(g.x(t)), 0, 1, g.H);
      }
      const line = (arr, col, w) => {             // perde egrisi (sessizde kesik)
        x.strokeStyle = col; x.lineWidth = w; x.beginPath();
        let on = false;
        S.view.t.forEach((t, i) => {
          const m = arr[i];
          if (!(m > 0)) { on = false; return; }
          const px = g.x(t), py = g.y(m);
          if (!on) { x.moveTo(px, py); on = true; } else x.lineTo(px, py);
        });
        x.stroke();
      };
      line(S.view.midi, "rgba(237,233,246,.55)", 1);
      if (S.view.active) line(S.view.corr, "rgba(20,241,149,.9)", 1.5);
      box.innerHTML = S.view.notes.map((n, i) => {
        const l = g.x(n.t0), wpx = Math.max(3, g.x(n.t1) - l);
        const ghost = !n.off && n.target != null && Math.abs(n.target - n.midi) > 0.05
          ? `<i class="kb-tn-ghost" style="left:${l}px;width:${wpx}px;top:${g.y(n.target) - ROW / 2 + 1}px" title="hedef ${esc(n.target_name)}"></i>` : "";
        return `${ghost}<b class="kb-tn-note ${n.off ? "off" : ""} ${n.manual ? "man" : ""} ${n.in_scale ? "" : "oos"}" data-i="${i}" style="left:${l}px;width:${wpx}px;top:${g.y(n.midi) - ROW / 2 + 1}px;height:${ROW - 2}px" title="${esc(n.name)} (${esc(n.name_tr)}) ${n.cents > 0 ? "+" : ""}${n.cents} cent → ${n.off ? "düzeltme yok" : esc(n.target_name)}${n.manual ? " · elle" : ""}"></b>`;
      }).join("");
      bindNotes(g);
    }
    function bindNotes(g) {
      const box = $("#tnNotes");
      if (!box || box.dataset.bound === S.cid + S.seq) return;
      box.dataset.bound = S.cid + S.seq;
      box.onpointerdown = (e) => {
        const b = e.target.closest(".kb-tn-note");
        if (!b || e.button !== 0) return;
        const n = S.view.notes[+b.dataset.i];
        const y0 = e.clientY, top0 = parseFloat(b.style.top);
        const base = n.target ?? Math.round(n.midi);
        let tgt = base;
        b.setPointerCapture(e.pointerId);
        const move = (ev) => { tgt = base - Math.round((ev.clientY - y0) / ROW); b.style.top = (top0 + (base - tgt) * ROW) + "px"; b.classList.toggle("drag", tgt !== base); };
        const up = () => {
          b.removeEventListener("pointermove", move); b.removeEventListener("pointerup", up);
          if (tgt !== base) op("tune_note", { clip_id: S.cid, note_id: n.id, target: tgt }, `Nota ${n.name} → ${NOTE_EN[((tgt % 12) + 12) % 12]}${Math.floor(tgt / 12) - 1}`);
        };
        b.addEventListener("pointermove", move); b.addEventListener("pointerup", up);
      };
      box.ondblclick = (e) => {
        const b = e.target.closest(".kb-tn-note");
        if (!b) return;
        const n = S.view.notes[+b.dataset.i];
        op("tune_note", { clip_id: S.cid, note_id: n.id, action: n.off ? "reset" : "off" }, n.off ? `Nota ${n.name} yeniden düzeltiliyor` : `Nota ${n.name} olduğu gibi bırakıldı`);
      };
      box.oncontextmenu = (e) => {
        const b = e.target.closest(".kb-tn-note");
        if (!b) return;
        e.preventDefault();
        const n = S.view.notes[+b.dataset.i];
        menu(e.clientX, e.clientY, [
          ["Gama oturt", () => op("tune_note", { clip_id: S.cid, note_id: n.id, action: "snap" }, `Nota ${n.name} gama oturtuldu`)],
          ["Olduğu gibi bırak", () => op("tune_note", { clip_id: S.cid, note_id: n.id, action: "off" }, `Nota ${n.name} olduğu gibi`)],
          ["Yarım ton +", () => op("tune_note", { clip_id: S.cid, note_id: n.id, shift: 1 }, `Nota ${n.name} +1 yarım ton`)],
          ["Yarım ton −", () => op("tune_note", { clip_id: S.cid, note_id: n.id, shift: -1 }, `Nota ${n.name} −1 yarım ton`)],
          ["Otomatik (elle ayarı sil)", () => op("tune_note", { clip_id: S.cid, note_id: n.id, action: "reset" }, `Nota ${n.name} otomatik`)],
        ]);
      };
    }
    function menu(x, y, items) {
      document.querySelectorAll(".kb-tn-menu").forEach((m) => m.remove());
      const m = document.createElement("div");
      m.className = "kb-tn-menu";
      m.style.left = x + "px"; m.style.top = y + "px";
      m.innerHTML = items.map(([t], i) => `<button data-i="${i}">${esc(t)}</button>`).join("");
      document.body.appendChild(m);
      m.onclick = (e) => { const b = e.target.closest("button"); if (b) { m.remove(); items[+b.dataset.i][1](); } };
      setTimeout(() => document.addEventListener("pointerdown", function off(ev) { if (!m.contains(ev.target)) { m.remove(); document.removeEventListener("pointerdown", off); } }), 0);
    }

    // ---------------- zaman cizelgesi katmani (erken/gec isaretleri; t2x/x2t ile ayni olcek) ----------------
    function drawLayer() {
      const T = TL();
      const ct = T?.contentEl?.();
      if (!T || !ct) return;
      ct.querySelectorAll(".kb-tm-layer").forEach((x) => x.remove());
      if (!visible() || !S.timing?.words?.length) return;
      const lane = ct.querySelector(`.kb-tl-lane[data-lane="${CSS.escape(S.tid)}"]`);
      if (!lane) return;
      const L = document.createElement("div");
      L.className = "kb-tm-layer";
      L.innerHTML = S.timing.words.map((w) => {
        const d = w.dev_ms, cls = Math.abs(d) <= 15 ? "ok" : (d > 0 ? "late" : "early");
        return `<i class="kb-tm-mk ${cls}" style="left:${T.t2x(w.t0)}px" title="${esc(w.w || "·")} ${d > 0 ? "+" : ""}${d} ms${w.manual ? " · elle zamanlı (kilitli)" : ""}">${w.manual ? "🔒" : ""}${Math.abs(d) > 15 ? (d > 0 ? "+" : "") + Math.round(d) : ""}</i>`;
      }).join("");
      lane.appendChild(L);
    }

    function init() {
      const ts = $("#tnTrack");
      if (ts) ts.onchange = () => { S.tid = ts.value; S.cid = ""; refresh(); };
      window.addEventListener("resize", () => { if (visible()) drawNotes(); });
    }
    init();

    return {
      refresh, soon,
      afterRender: () => { drawLayer(); if (visible() && !S.drag) soon(); },
      onShow: () => { S.tid = opts.selTid() || S.tid; S.cid = ""; refresh(); },
      setTrack: (tid) => { if (tid && tid !== S.tid) { S.tid = tid; S.cid = ""; if (visible()) refresh(); } },
      openClip: (tid, cid) => { S.tid = tid; S.cid = cid; refresh(); },
      hidden: () => { document.querySelectorAll(".kb-tm-layer").forEach((x) => x.remove()); },
      state: () => S,
    };
  }

  root.BeatTune = { create };
})(window);
