"use strict";
/* Kami Beat B5a (window.BeatMaster): Master paneli + Ciktilar penceresi.
   - Master: hedef platform (aciklamali), mod (Platform / Referansa gore / Ton), referans + guc, ton dugmeleri,
     glue / genislik, A/B (master'siz / master'li / referans; Python seviye esitler), rapor karti (LUFS / gercek
     tepe / LRA / PLR + platform tahminleri), Bounce. Ayar PROJ.master'a yazilir (geri al + kayit host.edit ile).
   - Ciktilar: tur onay kutulari, bicim, klasor, akapella kuru, canli surumde kapanacak kanallar, kesit ayarlari,
     stem .zip; arka plan isi (ilerleme + iptal), sonuc listesi (LUFS / TP) ve "Klasoru ac". */
(function (root) {
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const $ = (q) => document.querySelector(q);
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const fmtDb = (v, d = 1) => (v == null || !Number.isFinite(Number(v)) ? "—" : `${Number(v) > 0 ? "+" : ""}${Number(v).toFixed(d)}`);

  /** host: { api(), getProj(), edit(label, fn), flushSave(), runJob(name, args), setStatus(t), stopTimeline(), afterBounce(r) } */
  function create(host) {
    const S = { info: null, prev: null, ab: "mst", audios: {}, job: "", exp: null, lastResult: null };
    const api = () => host.api();
    const P = () => host.getProj();
    const cfg = () => Object.assign({}, S.info?.default || {}, P()?.master || {});

    async function init() {
      const r = await api()?.beat_master_info?.().catch(() => null);
      if (r?.ok) S.info = r;
      fillStatic();
      refresh();
      return r;
    }
    function info() { return S.info; }
    function platform(id) { return (S.info?.platforms || []).find((p) => p.id === id) || null; }

    function fillStatic() {
      const I = S.info;
      if (!I) return;
      $("#mstPreset").innerHTML = I.platforms.map((p) => `<option value="${esc(p.id)}" title="${esc(p.desc)}">${esc(p.name)}${p.lufs != null ? ` (${p.lufs} LUFS)` : ""}</option>`).join("");
      $("#mstTone").innerHTML = I.tones.map((t) => `<button type="button" class="kb-mst-chip" data-tone="${esc(t.id)}" title="${esc(t.desc)}">${esc(t.name)}</button>`).join("");
      $("#expFormat").innerHTML = I.formats.map((f) => `<option value="${esc(f.id)}">${esc(f.name)}</option>`).join("");
      $("#expClipFmt").innerHTML = I.formats.map((f) => `<option value="${esc(f.id)}" ${f.id === "m4a" ? "selected" : ""}>${esc(f.name)}</option>`).join("");
      $("#expClipLen").innerHTML = I.clip_lengths.map((v) => `<option value="${v}" ${v === 30 ? "selected" : ""}>${v} sn</option>`).join("");
      const tip = { full: "Master'lı final", instrumental: "Vokal rollü kanallar kapalı (beat + enstrüman)", acapella: "Yalnız vokal kanalları",
        live: "TV track: beat + back/adlib/double, ana vokal kapalı (aşağıdan düzelt)", stems: "Her kanal + bus ayrı dosya (efektli, master'sız, aynı uzunluk)",
        clip: "Nakarat ya da en yüksek bölüm; bar'a hizalı, fade'li, master'lı" };
      $("#expKinds").innerHTML = I.kinds.map((k) => `<label class="kb-chk" title="${esc(tip[k.id] || "")}"><input type="checkbox" data-kind="${esc(k.id)}" ${k.id === "full" ? "checked" : ""}><span>${esc(k.name)}</span></label>`).join("");
    }

    // ---------------- Master paneli ----------------
    function refresh() {
      if (!S.info || !P()) return;
      const c = cfg();
      const p = platform(c.preset) || platform("genel");
      $("#mstPreset").value = c.preset;
      $("#mstPresetDesc").textContent = p ? p.desc + (p.warn ? " ⚠ " + p.warn : "") : "";
      $("#mstCustom").hidden = c.preset !== "ozel";
      $("#mstTarget").value = String(c.target_lufs);
      $("#mstCeiling").value = String(c.ceiling_db);
      document.querySelectorAll("#mstMode [data-mode]").forEach((b) => b.classList.toggle("on", b.dataset.mode === c.mode));
      $("#mstRefBox").hidden = c.mode !== "reference";
      $("#mstStyleBox").hidden = c.mode === "platform";
      const rp = refPath(c);
      $("#mstRefName").textContent = rp ? rp.split(/[\\/]/).pop() + (c.ref_path ? "" : " (proje referansı)") : "Referans yok — seç ya da üstteki “Referans…”";
      $("#mstRefName").title = rp;
      $("#mstRefUseProj").hidden = !c.ref_path;
      $("#mstAmount").value = String(c.amount);
      $("#mstAmountVal").textContent = `%${Math.round(c.amount)}`;
      $("#mstLevel").value = c.level;
      document.querySelectorAll("#mstTone [data-tone]").forEach((b) => b.classList.toggle("on", b.dataset.tone === c.tone));
      $("#mstGlue").value = String(c.glue);
      $("#mstGlueVal").textContent = c.glue > 0 ? `%${Math.round(c.glue)} (~${(c.glue / 100 * 3).toFixed(1)} dB)` : "kapalı";
      $("#mstWidth").value = String(c.width);
      $("#mstWidthVal").textContent = Math.abs(c.width - 50) < 0.01 ? "değişmez" : `%${Math.round(c.width)}`;
      $("#mstBypass").checked = !!c.bypass;
      const btn = $("#mixdownBtn");
      if (btn) {
        const short = c.preset === "ozel" ? `${c.target_lufs} LUFS` : `${p?.name?.replace(/ \(.*\)$/, "") || "Genel"} ${c.target_lufs}`;
        btn.textContent = `Bounce (${short})`;
        btn.title = `Projenin master ayarıyla WAV: ${p?.desc || ""}`;
      }
      describe(c);
    }
    let DESC_T = 0;
    function describe(c) {
      clearTimeout(DESC_T);
      DESC_T = setTimeout(async () => {
        const r = await api()?.beat_master_describe?.(c).catch(() => null);
        if (!r?.ok) return;
        $("#mstAdvice").innerHTML = [r.summary, ...(r.advice || []).map((a) => "⚠ " + a)].map((t) => `<div>${esc(t)}</div>`).join("");
      }, 120);
    }
    function refPath(c) {
      if (c.ref_path) return c.ref_path;
      const r = P()?.reference;
      return (r && r.path) || P()?.reference_path || "";
    }
    function set(label, patch) {
      if (!P()) return;
      host.edit(label, () => {
        const c = cfg();
        if (patch.preset && patch.preset !== "ozel" && !("ceiling_db" in patch)) {
          const p = platform(patch.preset);
          if (p) { patch.target_lufs = p.lufs; patch.ceiling_db = p.tp; }
        }
        P().master = Object.assign(c, patch);
      });
      dropPreview();
      refresh();
    }
    function dropPreview() {
      for (const a of Object.values(S.audios)) { try { a.pause(); } catch {} }
      S.audios = {};
      S.prev = null;
      renderAB();
    }

    function show(on) {
      const box = $("#masterPanel");
      box.hidden = on === undefined ? !box.hidden : !on;
      if (!box.hidden) {
        const rc = $("#masterBtn").getBoundingClientRect();
        box.style.top = `${rc.bottom + 6}px`;
        box.style.left = `${Math.max(8, Math.min(rc.left - 120, window.innerWidth - 430))}px`;
        refresh();
      } else dropPreview();
    }

    async function preview() {
      if (!P()) return;
      await host.flushSave();
      host.stopTimeline?.();
      dropPreview();
      $("#mstPrev").disabled = true;
      host.setStatus("Master önizlemesi hazırlanıyor (tam miks + master, ilk sefer biraz sürer)…");
      try {
        const r = await host.runJob("beat_master_preview", [P().id, -1, 20]);
        if (!r?.ok) { host.setStatus("Önizleme yapılamadı: " + (r?.error || "?")); return; }
        S.prev = r;
        for (const [k, path] of [["raw", r.raw_path], ["mst", r.master_path], ["ref", r.ref_path]]) {
          if (!path) continue;
          const u = await api()?.beat_media_url?.(path).catch(() => null);
          if (u?.ok && u.url) { const a = new Audio(u.url); a.preload = "auto"; a.loop = true; S.audios[k] = a; }
        }
        renderReport(r.report);
        renderAB();
        playAB(S.audios[S.ab] ? S.ab : "mst");
        host.setStatus(`Önizleme: ${r.start.toFixed(1)}–${(r.start + r.dur).toFixed(1)} sn (en yüksek bölüm), seviyeler eşit — A/B düğmeleriyle geç.`);
      } finally { $("#mstPrev").disabled = false; }
    }
    function renderAB() {
      const r = S.prev;
      const lbl = { raw: "Master'sız", mst: "Master'lı", ref: "Referans" };
      $("#mstAB").innerHTML = ["raw", "mst", "ref"].map((k) => {
        const has = !!S.audios[k];
        const g = k === "raw" ? r?.raw_gain_db : k === "ref" ? r?.ref_gain_db : null;
        return `<button type="button" class="kb-mst-chip ${S.ab === k && has ? "on" : ""}" data-ab="${k}" ${has ? "" : "disabled"} title="${g != null ? `Seviye eşitlemek için ${fmtDb(g)} dB` : ""}">${lbl[k]}</button>`;
      }).join("") + (Object.keys(S.audios).length ? `<button type="button" class="btn ic" data-ab="stop" title="Durdur">■</button>` : "");
    }
    function playAB(k) {
      const a = S.audios[k];
      if (!a) return;
      const cur = Object.values(S.audios).find((x) => !x.paused);
      const t = cur ? cur.currentTime : (S.audios[S.ab]?.currentTime || 0);
      for (const [kk, x] of Object.entries(S.audios)) if (kk !== k) x.pause();
      try { a.currentTime = Math.min(t, (a.duration || t + 1) - 0.05); } catch {}
      a.play().catch(() => {});
      S.ab = k;
      renderAB();
    }

    async function measure() {
      if (!P()) return;
      await host.flushSave();
      $("#mstReport").innerHTML = '<div class="kb-mut">Ölçülüyor (tam miks + master)…</div>';
      const r = await host.runJob("beat_master_report", [P().id]);
      if (!r?.ok) { $("#mstReport").innerHTML = `<div class="kb-warn">Ölçülemedi: ${esc(r?.error || "?")}</div>`; return; }
      renderReport(r);
    }
    function renderReport(r) {
      if (!r) { $("#mstReport").innerHTML = ""; return; }
      const ref = r.reference;
      $("#mstReport").innerHTML = `<div class="kb-mst-nums">
          <span title="Entegre ses seviyesi"><b>${r.lufs ?? "—"}</b> LUFS</span>
          <span title="Gerçek tepe (4x üst örnekleme)"><b>${r.true_peak_db ?? "—"}</b> dBTP</span>
          <span title="Loudness range: kısa dönem LUFS dağılımının %10-95 aralığı (dinamik)"><b>${r.lra ?? "—"}</b> LU LRA</span>
          <span title="Tepe / ses seviyesi oranı (düşük = sıkışık)"><b>${r.plr ?? "—"}</b> dB PLR</span></div>
        <ul class="kb-ref-notes">${(r.platforms || []).map((p) => `<li>${esc(p.text)}</li>`).join("")}</ul>
        ${ref ? `<div class="kb-mst-ref"><b>Referansa göre</b><div>Önce: ${esc((ref.before || []).slice(0, 3).map((n) => n.text).join(" · "))}</div>
          <div>Sonra: ${esc((ref.after || []).slice(0, 3).map((n) => n.text).join(" · "))}</div></div>` : ""}
        ${(r.notes || []).length ? `<div class="kb-mut">${esc(r.notes.join(" "))}</div>` : ""}`;
    }

    async function bounce() {
      $("#mixdownBtn")?.click();
    }

    function wire() {
      $("#masterBtn").onclick = (e) => { e.currentTarget.blur(); show(); };
      $("#mstClose").onclick = () => show(false);
      $("#mstPreset").addEventListener("change", (e) => set("Master hedefi: " + (platform(e.target.value)?.name || e.target.value), { preset: e.target.value, target_set: true }));   // B6b: hedef bilerek secildi
      $("#mstTarget").addEventListener("change", (e) => set("Master hedef LUFS", { preset: "ozel", target_lufs: Math.max(-30, Math.min(-6, Number(e.target.value) || -14)) }));
      $("#mstCeiling").addEventListener("change", (e) => set("Master tavanı", { ceiling_db: Math.max(-6, Math.min(0, Number(e.target.value) || -1)) }));
      for (const id of ["#mstTarget", "#mstCeiling"]) $(id).addEventListener("keydown", (e) => e.stopPropagation());
      $("#mstMode").addEventListener("click", (e) => {
        const b = e.target.closest("[data-mode]");
        if (!b) return;
        const patch = { mode: b.dataset.mode };
        if (b.dataset.mode === "style" && !Number(cfg().glue)) patch.glue = 30;    // ton modunda hafif glue ile baslar
        set("Master modu: " + b.textContent, patch);
      });
      $("#mstTone").addEventListener("click", (e) => { const b = e.target.closest("[data-tone]"); if (b) set("Master tonu: " + b.textContent, { tone: b.dataset.tone }); });
      const slider = (id, key, label) => {
        $(id).addEventListener("input", (e) => {
          const v = Number(e.target.value);
          if (key === "amount") $("#mstAmountVal").textContent = `%${Math.round(v)}`;
          if (key === "glue") $("#mstGlueVal").textContent = v > 0 ? `%${Math.round(v)} (~${(v / 100 * 3).toFixed(1)} dB)` : "kapalı";
          if (key === "width") $("#mstWidthVal").textContent = Math.abs(v - 50) < 0.01 ? "değişmez" : `%${Math.round(v)}`;
        });
        $(id).addEventListener("change", (e) => set(label, { [key]: Number(e.target.value) }));
        $(id).addEventListener("dblclick", () => set(label + " varsayılan", { [key]: S.info?.default?.[key] ?? 0 }));
      };
      slider("#mstAmount", "amount", "Referans gücü");
      slider("#mstGlue", "glue", "Glue");
      slider("#mstWidth", "width", "Genişlik");
      $("#mstLevel").addEventListener("change", (e) => set("Master seviyesi", { level: e.target.value }));
      $("#mstBypass").addEventListener("change", (e) => set(e.target.checked ? "Master renk adımları kapalı" : "Master renk adımları açık", { bypass: e.target.checked }));
      $("#mstRefChoose").onclick = async () => {
        const pr = await api()?.beat_pick_audio?.();
        if (pr?.path) set("Master referansı", { ref_path: pr.path, ref_start: 0, mode: "reference" });
      };
      $("#mstRefUseProj").onclick = () => set("Master referansı: proje referansı", { ref_path: "", ref_start: 0 });
      $("#mstPrev").onclick = () => preview();
      $("#mstAB").addEventListener("click", (e) => {
        const b = e.target.closest("[data-ab]");
        if (!b) return;
        if (b.dataset.ab === "stop") { for (const a of Object.values(S.audios)) a.pause(); return; }
        playAB(b.dataset.ab);
      });
      $("#mstMeasure").onclick = () => measure();
      $("#mstBounce").onclick = () => bounce();
      // ciktilar
      $("#exportBtn").onclick = (e) => { e.currentTarget.blur(); showExport(); };
      $("#expClose").onclick = () => showExport(false);
      $("#expFolderPick").onclick = async () => { const r = await api()?.beat_pick_folder?.(); if (r?.path) $("#expFolder").value = r.path; };
      $("#expRun").onclick = () => runExport();
      $("#expCancel").onclick = async () => { if (S.job) await api()?.beat_export_cancel?.(S.job); };
      $("#expOpen").onclick = () => { const f = S.lastResult?.folder; if (f) api()?.beat_open_folder?.(f); };
      $("#expKinds").addEventListener("change", syncExportUi);
      for (const id of ["#expFolder", "#expArtist", "#expFadeIn", "#expFadeOut"]) $(id).addEventListener("keydown", (e) => e.stopPropagation());
    }

    // ---------------- Ciktilar penceresi ----------------
    function kinds() { return [...document.querySelectorAll("#expKinds [data-kind]")].filter((x) => x.checked).map((x) => x.dataset.kind); }
    function syncExportUi() {
      const k = new Set(kinds());
      $("#expDryRow").hidden = !k.has("acapella");
      $("#expLive").hidden = !k.has("live");
      $("#expClip").hidden = !k.has("clip");
      $("#expZipRow").hidden = !k.has("stems");
      $("#expRun").disabled = !k.size || !!S.job;
    }
    async function showExport(on) {
      const box = $("#exportDlg");
      box.hidden = on === undefined ? !box.hidden : !on;
      if (box.hidden || !P()) return;
      const rc = $("#exportBtn").getBoundingClientRect();
      box.style.top = `${rc.bottom + 6}px`;
      box.style.left = `${Math.max(8, Math.min(rc.left - 200, window.innerWidth - 470))}px`;
      await host.flushSave();
      const r = await api()?.beat_export_tracks?.(P().id).catch(() => null);
      if (!r?.ok) return;
      S.exp = r;
      if (!$("#expFolder").value || $("#expFolder").dataset.pid !== P().id) { $("#expFolder").value = r.folder; $("#expFolder").dataset.pid = P().id; }
      const cls = { beat: "beat", fx: "efekt", main: "ana vokal", backing: "back / adlib" };
      $("#expLiveList").innerHTML = r.tracks.filter((t) => t.role === "vocal").map((t) => `<label class="kb-chk" title="${esc(cls[t.class] || "")}">
          <input type="checkbox" data-livemute="${esc(t.id)}" ${r.live_mute.includes(t.id) ? "checked" : ""}><span>${esc(t.name)} <span class="kb-mut">(${esc(cls[t.class] || "")})</span></span></label>`).join("")
        || '<span class="kb-mut">Vokal kanalı yok.</span>';
      $("#expClipSec").innerHTML = '<option value="">Otomatik (Nakarat / en yüksek)</option>' + (r.sections || [])
        .map((s) => `<option value="${esc(s.id)}">${esc(s.name)} (${Number(s.start).toFixed(0)}–${Number(s.end).toFixed(0)} sn)</option>`).join("");
      syncExportUi();
    }
    async function runExport() {
      if (!P() || S.job) return;
      const ks = kinds();
      if (!ks.length) return;
      await host.flushSave();
      const opts = {
        kinds: ks, format: $("#expFormat").value, folder: $("#expFolder").value.trim(), acapella_dry: $("#expDry").checked,
        live_mute: [...document.querySelectorAll("#expLiveList [data-livemute]")].filter((x) => x.checked).map((x) => x.dataset.livemute),
        stems_zip: $("#expZip").checked, artist: $("#expArtist").value.trim(),
        clip: { length: Number($("#expClipLen").value) || 30, section: $("#expClipSec").value, format: $("#expClipFmt").value,
          fade_in: Number($("#expFadeIn").value) || 0.5, fade_out: Number($("#expFadeOut").value) || 1.0 },
      };
      const st = await api()?.beat_export_start?.(P().id, opts).catch(() => null);
      if (!st?.ok) { host.setStatus("Çıktı başlatılamadı: " + (st?.error || "?")); return; }
      S.job = st.job;
      $("#expProg").hidden = false;
      $("#expCancel").hidden = false;
      $("#expOpen").hidden = true;
      $("#expResults").innerHTML = "";
      syncExportUi();
      try {
        for (;;) {
          await sleep(400);
          const s = await api()?.beat_export_status?.(S.job).catch(() => null);
          if (!s?.ok) break;
          $("#expProgBar").style.width = `${Math.max(3, Math.round((s.progress || 0) * 100))}%`;
          $("#expProgTxt").textContent = s.text || "";
          if (s.state === "running") continue;
          if (s.state === "done") {
            S.lastResult = s.result;
            renderResults(s.result);
            host.setStatus(`✓ ${s.result.files.length} dosya çıktı: ${s.result.folder}`);
          } else if (s.state === "cancelled") host.setStatus("Çıktı iptal edildi.");
          else host.setStatus("Çıktı hatası: " + (s.result?.error || s.text || "?"));
          break;
        }
      } finally {
        S.job = "";
        $("#expCancel").hidden = true;
        syncExportUi();
      }
    }
    function renderResults(r) {
      $("#expOpen").hidden = !r?.folder;
      $("#expResults").innerHTML = (r.files || []).map((f) => `<li title="${esc(f.path)}"><b>${esc(f.name)}</b>
          <span class="kb-mut">${f.lufs != null ? `${f.lufs} LUFS · ${f.peak_db} dBTP` : ""}${f.duration ? ` · ${Number(f.duration).toFixed(1)} sn` : ""}${f.why ? ` · ${esc(f.why)}` : ""}</span></li>`).join("")
        + (r.warnings || []).map((w) => `<li class="kb-warn">${esc(w)}</li>`).join("")
        + (r.fx_skipped?.length ? `<li class="kb-warn">Atlanan efektler: ${esc(r.fx_skipped.join(", "))}</li>` : "");
    }

    wire();
    return { init, refresh, info, show, showExport, preview, measure };
  }
  root.BeatMaster = { create };
})(window);
