"use strict";
/* Kami Beat B5b (window.BeatVref): "Bu sarkidaki vokal gibi" paneli + Surumler penceresi + Bulut yedegi.
   - Vokal gibi: referans sec (dosya / proje referansi), guc, "Analiz et" (arka plan isi: ilerleme + iptal), referans
     <-> senin vokalin karsilastirma karti (cubuklar + guven), "Zinciri kur -> onizle" (seviye esit A/B: once / sonra /
     referans vokali), "Uygula" (tarz onayari gibi; geri al adimi serverMutate ile).
   - Surumler: liste (zaman, ad, kaynak), "Surum kaydet", secilene fark ozeti, "Dinle (A/B)", "Geri don",
     "Yeni proje olarak ac".
   - Bulut: klasor durumu (Drive bulundu / secilmedi), "Simdi yedekle", otomatik secenekler, son yedekler, geri yukle.
   Hesaplarin hepsi Python'da (beat_vocalref / beat_versions / beat_cloud). */
(function (root) {
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const $ = (q) => document.querySelector(q);
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const fmt = (v, d = 1) => (v == null || !Number.isFinite(Number(v)) ? "—" : `${Number(v) > 0 ? "+" : ""}${Number(v).toFixed(d)}`);
  const ERR = {
    no_reference: "Referans şarkı yok: dosya seç ya da üstteki “Referans…” ile projeye ekle.",
    no_clips: "Bu kanalda klip yok.", no_vocal: "Kanalda ölçülebilecek vokal bulunamadı.",
    track_not_found: "Kanal bulunamadı.", cancelled: "İptal edildi.", no_analysis: "Önce “Analiz et”.",
    file_not_found: "Dosya bulunamadı.", version_not_found: "Sürüm bulunamadı.", no_cloud_dir: "Yedek klasörü yok.",
    bad_pack: "Geçersiz yedek paketi.", no_playable_tracks: "Çalınacak kanal yok.",
  };
  const errText = (r) => ERR[r?.error] || r?.message || r?.error || "?";

  /** host: { api(), getProj(), selTid(), runJob(name, args), setStatus(t), flushSave(), serverMutate(label, fn),
      loadProj(id), stopTimeline() } */
  function create(host) {
    const api = () => host.api();
    const P = () => host.getProj();
    const V = { job: "", res: null, ref: "", audios: {}, ab: "after", uvr: null };
    const VER = { list: [], sel: "", audios: {}, ab: "version" };
    const CL = { st: null };

    function place(box, btn, w) {
      const rc = (btn || document.body).getBoundingClientRect();
      box.style.top = `${Math.min(rc.bottom + 6, window.innerHeight - 200)}px`;
      box.style.left = `${Math.max(8, Math.min(rc.left - 80, window.innerWidth - w - 12))}px`;
    }
    function stopAudios(m) { for (const a of Object.values(m)) { try { a.pause(); } catch {} } }
    async function audiosFor(paths) {
      const out = {};
      for (const [k, p] of Object.entries(paths)) {
        if (!p) continue;
        const u = await api()?.beat_media_url?.(p).catch(() => null);
        if (u?.ok && u.url) { const a = new Audio(u.url); a.preload = "auto"; a.loop = true; out[k] = a; }
      }
      return out;
    }
    function playIn(store, k, setKey) {
      const a = store[k];
      if (!a) return;
      const cur = Object.values(store).find((x) => !x.paused);
      const t = cur ? cur.currentTime : 0;
      for (const [kk, x] of Object.entries(store)) if (kk !== k) x.pause();
      try { a.currentTime = Math.min(t, (a.duration || t + 1) - 0.05); } catch {}
      a.play().catch(() => {});
      setKey(k);
    }

    // ================================================================ Bu sarkidaki vokal gibi
    function vrefShow(on) {
      const box = $("#vrefPanel");
      box.hidden = on === undefined ? !box.hidden : !on;
      if (box.hidden) { stopAudios(V.audios); return; }
      place(box, $("#vrefOpen"), 470);
      if (!V.ref) V.ref = projRef();
      renderRef();
      if (V.uvr == null) api()?.beat_uvr_status?.().then((r) => { V.uvr = r || {}; renderRef(); }).catch(() => {});
    }
    function projRef() { const p = P(); return String(p?.reference?.path || p?.reference_path || ""); }
    function trackName() { const p = P(); const t = (p?.tracks || []).find((x) => x.id === host.selTid()); return t?.name || host.selTid(); }
    function renderRef() {
      const r = V.ref;
      $("#vrefRefName").textContent = r ? r.split(/[\\/]/).pop() + (r === projRef() ? " (proje referansı)" : "") : "Referans yok — dosya seç";
      $("#vrefRefName").title = r;
      $("#vrefUseProj").hidden = !projRef() || r === projRef();
      $("#vrefTrack").textContent = trackName();
      const u = V.uvr;
      $("#vrefUvr").hidden = !u || u.installed !== false;
      $("#vrefUvr").textContent = u?.hint || "";
      $("#vrefAmountVal").textContent = `%${$("#vrefAmount").value}`;
    }
    async function analyze() {
      const p = P();
      if (!p) return;
      if (!V.ref) { host.setStatus(ERR.no_reference); return; }
      await host.flushSave();
      stopAudios(V.audios);
      V.audios = {};
      V.res = null;
      renderResult();
      const st = await api()?.beat_vocal_like_start?.(p.id, host.selTid(), V.ref, Number($("#vrefAmount").value), !!$("#styVst")?.checked).catch(() => null);
      if (!st?.ok) { host.setStatus("Analiz başlatılamadı: " + errText(st)); return; }
      V.job = st.job;
      prog(true, 2, "Başlıyor…");
      for (;;) {
        await sleep(400);
        const s = await api()?.beat_vocal_like_status?.(V.job).catch(() => null);
        if (!s || s.state === "lost") { prog(false); host.setStatus("Analiz kayboldu."); return; }
        if (s.state === "running") { prog(true, s.pct, s.text); continue; }
        prog(false);
        V.job = "";
        const r = s.result;
        if (!r?.ok) { $("#vrefResult").innerHTML = `<div class="kb-warn">${esc(errText(r))}${r?.hint ? "<br>" + esc(r.hint) : ""}</div>`; return; }
        V.res = r;
        renderResult();
        host.setStatus("Referans vokali analiz edildi: " + (r.compare?.lines?.[0] || ""));
        return;
      }
    }
    function prog(on, pct, txt) {
      $("#vrefProg").hidden = !on;
      $("#vrefAnalyze").disabled = !!on;
      $("#vrefCancel").hidden = !on;
      if (on) { $("#vrefProgTxt").textContent = txt || ""; $("#vrefProgBar").style.width = Math.max(3, Math.min(100, pct || 0)) + "%"; }
    }
    function bar(row) {
      if (row.diff == null) return `<div class="kb-vref-row kb-mut"><span>${esc(row.name)}</span><span>ölçülemedi</span></div>`;
      const z = Math.max(-3, Math.min(3, (row.diff || 0) / Math.max(1e-6, Math.abs(row.diff) / Math.max(row.z || 0.0001, 0.0001))));
      const w = Math.min(50, Math.abs(z) / 3 * 50);
      const left = z < 0 ? 50 - w : 50;
      const unit = row.key === "in15" ? "" : ` ${row.unit || ""}`;
      const vals = row.key === "in15" ? `ref %${Math.round(row.ref * 100)} · sen %${Math.round(row.you * 100)}` : `ref ${fmt(row.ref)} · sen ${fmt(row.you)}${unit}`;
      return `<div class="kb-vref-row ${row.word === "benzer" ? "same" : ""}" title="${esc(vals)} · güven %${Math.round((row.conf || 0) * 100)}">
        <span>${esc(row.name)}</span><span class="kb-vref-bar"><i style="left:${left}%;width:${w}%"></i><em></em></span>
        <span class="kb-vref-word">${esc(row.word === "benzer" ? "benzer" : `${row.word} ${row.dir}`)}</span>
        <span class="kb-vref-conf" style="opacity:${0.35 + 0.65 * (row.conf || 0)}">${Math.round((row.conf || 0) * 100)}</span></div>`;
    }
    function renderResult() {
      const r = V.res;
      $("#vrefActions").hidden = !r;
      if (!r) { $("#vrefResult").innerHTML = ""; renderAB(); return; }
      const c = r.compare || {};
      const t = r.plan?.targets || {};
      const rep = r.plan?.report || {};
      const plan = [];
      const eqMax = Math.max(0, ...(t.eq_curve || []).map((x) => Math.abs(x[1])));
      if (eqMax >= 0.5) plan.push(`Eşleme EQ (en çok ${eqMax.toFixed(1)} dB)`);
      if ((t.deess_db || 0) <= -0.5) plan.push(`De-esser ${t.deess_db} dB`);
      plan.push(`Kompresör ~${t.comp_gr} dB GR (${t.comp_ratio}:1)`);
      if ((t.sat_drive || 0) >= 1) plan.push(`Doygunluk ${t.sat_drive} dB`);
      if (t.tune) plan.push(`Ton düzeltme: ${t.tune.preset === "robot" ? "Robot" : "Sıkı"}`);
      if (t.reverb) plan.push(`Reverb: ${({ kisa_oda: "Kısa oda", plate: "Plate", buyuk_salon: "Büyük salon" })[t.reverb.class] || t.reverb.class} (send ${fmt(t.reverb.send_db, 0)} dB)`);
      if (t.delay) plan.push(`Delay ${t.delay.note || "1/8"} (send ${fmt(t.delay.send_db, 0)} dB)`);
      if (t.double) plan.push("Double öneriliyor (referansta var)");
      $("#vrefDouble").hidden = !t.double;
      $("#vrefResult").innerHTML = `
        ${r.warning ? `<div class="kb-warn">${esc(r.warning)}</div>` : ""}
        <div class="kb-vref-card"><div class="kb-vref-head"><b>Referans ↔ ${esc(trackName())}</b><span class="kb-mut">güven</span></div>
          ${(c.rows || []).map(bar).join("")}</div>
        <ul class="kb-ref-notes">${(c.lines || []).slice(0, 7).map((l) => `<li>${esc(l)}</li>`).join("")}</ul>
        <div class="kb-vref-plan"><b>${esc(r.plan?.name || "")}</b> <span class="kb-mut">(${esc(r.plan?.engine === "pedalboard" ? "gerçek zincirle doğrulandı" : "yaklaşık doğrulama: numpy benzetimi")})</span>
          <div>${plan.map((x) => `<span class="kb-vref-chip">${esc(x)}</span>`).join("")}</div></div>
        <ul class="kb-ref-notes kb-vref-rep">${(rep.lines || []).slice(0, 8).map((l) => `<li>${esc(l)}</li>`).join("")}</ul>`;
      renderAB();
    }
    async function preview() {
      const p = P();
      if (!p || !V.res) return;
      host.stopTimeline?.();
      stopAudios(V.audios);
      $("#vrefPrev").disabled = true;
      host.setStatus("A/B önizleme hazırlanıyor (önce / sonra / referans vokali)…");
      try {
        const r = await host.runJob("beat_vocal_like_preview", [p.id, host.selTid(), 20]);
        if (!r?.ok) { host.setStatus("Önizleme yapılamadı: " + errText(r)); return; }
        V.audios = await audiosFor({ before: r.before, after: r.after, ref: r.ref });
        renderAB();
        playIn(V.audios, "after", (k) => { V.ab = k; renderAB(); });
        host.setStatus("A/B: üçü de aynı seviyede (-18 LUFS) — düğmelerle geç.");
      } finally { $("#vrefPrev").disabled = false; }
    }
    function renderAB() {
      const lbl = { before: "Önce", after: "Sonra", ref: "Referans vokali" };
      $("#vrefAB").innerHTML = Object.keys(lbl).map((k) => `<button type="button" class="kb-mst-chip ${V.ab === k && V.audios[k] ? "on" : ""}" data-vab="${k}" ${V.audios[k] ? "" : "disabled"}>${lbl[k]}</button>`).join("")
        + (Object.keys(V.audios).length ? '<button type="button" class="btn ic" data-vab="stop" title="Durdur">■</button>' : "");
    }
    async function apply() {
      const p = P();
      if (!p || !V.res) return;
      const r = await host.serverMutate(`${V.res.plan?.name || "Referans"} uygulandı`,
        () => api()?.beat_vocal_like_apply?.(p.id, host.selTid(), !!$("#vrefBus").checked, !!$("#vrefDblOn").checked));
      if (!r?.ok) { host.setStatus("Uygulanamadı: " + errText(r)); return; }
      host.setStatus((r.done || []).join(" · ") + " — tarz listesinde “Özel” olarak düzenleyebilirsin.");
      host.afterApply?.();
    }

    // ================================================================ Surumler
    async function verShow(on) {
      const box = $("#verDlg");
      box.hidden = on === undefined ? !box.hidden : !on;
      if (box.hidden) { stopAudios(VER.audios); return; }
      place(box, $("#verBtn"), 480);
      await verLoad();
    }
    async function verLoad() {
      const p = P();
      if (!p) return;
      const r = await api()?.beat_versions_list?.(p.id).catch(() => null);
      VER.list = r?.versions || [];
      if (!VER.list.some((v) => v.id === VER.sel)) VER.sel = "";
      $("#verCmp").innerHTML = '<option value="current">Şimdiki</option>' + VER.list.map((v) => `<option value="${esc(v.id)}">${esc(v.when)} · ${esc(v.name)}</option>`).join("");
      $("#verList").innerHTML = VER.list.length ? VER.list.map((v) => `<div class="kb-ver-row ${v.id === VER.sel ? "sel" : ""}" data-vid="${esc(v.id)}">
          <span class="kb-ver-when">${esc(v.when)}</span><b>${esc(v.name)}</b><span class="kb-ver-src s-${esc(v.source)}">${esc(v.source_label)}</span>
          <span class="kb-mut">${esc(v.summary)}</span></div>`).join("") : '<div class="kb-mut">Henüz sürüm yok — ilk kayıtta otomatik oluşur ya da “Sürüm kaydet”.</div>';
      $("#verActions").hidden = !VER.sel;
    }
    async function verSelect(vid) {
      VER.sel = vid;
      stopAudios(VER.audios);
      VER.audios = {};
      renderVerAB();
      await verLoad();
      await verDiff();
    }
    async function verDiff() {
      const p = P();
      if (!p || !VER.sel) { $("#verDiff").innerHTML = ""; return; }
      await host.flushSave();
      $("#verDiff").innerHTML = '<div class="kb-mut">Karşılaştırılıyor…</div>';
      const r = await host.runJob("beat_version_diff", [p.id, VER.sel, $("#verCmp").value || "current"]);
      if (!r?.ok) { $("#verDiff").innerHTML = `<div class="kb-warn">${esc(errText(r))}</div>`; return; }
      $("#verDiff").innerHTML = `<div class="kb-mut">${esc(r.from)} → ${esc(r.to)}</div><ul class="kb-ref-notes">${(r.lines || []).map((l) => `<li>${esc(l)}</li>`).join("")}</ul>`;
    }
    async function verSave() {
      const p = P();
      if (!p) return;
      await host.flushSave();
      const r = await host.runJob("beat_version_save", [p.id, $("#verName").value.trim()]);
      if (!r?.ok) { host.setStatus("Sürüm kaydedilemedi: " + errText(r)); return; }
      $("#verName").value = "";
      host.setStatus(`Sürüm kaydedildi: ${r.version?.name}`);
      await verLoad();
    }
    async function verListen() {
      const p = P();
      if (!p || !VER.sel) return;
      await host.flushSave();
      host.stopTimeline?.();
      stopAudios(VER.audios);
      $("#verListen").disabled = true;
      host.setStatus("Sürüm ve şimdiki miks hazırlanıyor (master'lı, seviye eşit; ilk sefer biraz sürer)…");
      try {
        const r = await host.runJob("beat_version_listen", [p.id, VER.sel, 0, 30]);
        if (!r?.ok) { host.setStatus("Dinlenemedi: " + errText(r)); return; }
        VER.audios = await audiosFor({ version: r.version, current: r.current });
        renderVerAB();
        playIn(VER.audios, "version", (k) => { VER.ab = k; renderVerAB(); });
        host.setStatus(`A/B: ${r.name} ↔ şimdiki (ikisi de ${r.matched_lufs} LUFS)`);
      } finally { $("#verListen").disabled = false; }
    }
    function renderVerAB() {
      const lbl = { version: "Sürüm", current: "Şimdiki" };
      $("#verAB").innerHTML = Object.keys(lbl).map((k) => `<button type="button" class="kb-mst-chip ${VER.ab === k && VER.audios[k] ? "on" : ""}" data-verab="${k}" ${VER.audios[k] ? "" : "disabled"}>${lbl[k]}</button>`).join("")
        + (Object.keys(VER.audios).length ? '<button type="button" class="btn ic" data-verab="stop" title="Durdur">■</button>' : "");
    }
    async function verRestore() {
      const p = P();
      const v = VER.list.find((x) => x.id === VER.sel);
      if (!p || !v) return;
      if (!confirm(`“${v.name}” sürümüne dönülsün mü? Şimdiki durum önce “Geri yüklemeden önce” sürümü olarak saklanır.`)) return;
      stopAudios(VER.audios);
      const r = await host.serverMutate(`Sürüme dönüldü: ${v.name}`, () => api()?.beat_version_restore?.(p.id, v.id));
      if (!r?.ok) { host.setStatus("Geri dönülemedi: " + errText(r)); return; }
      await verLoad();
    }
    async function verCopy() {
      const p = P();
      const v = VER.list.find((x) => x.id === VER.sel);
      if (!p || !v) return;
      await host.flushSave();
      const r = await host.runJob("beat_version_copy", [p.id, v.id, ""]);
      if (!r?.ok) { host.setStatus("Kopyalanamadı: " + errText(r)); return; }
      verShow(false);
      await host.loadProj(r.pid);
      host.setStatus(`Yeni proje açıldı: ${r.name}`);
    }

    // ================================================================ Bulut yedegi
    async function cloudShow(on) {
      const box = $("#cloudDlg");
      box.hidden = on === undefined ? !box.hidden : !on;
      if (box.hidden) return;
      place(box, $("#cloudBtn"), 440);
      await cloudLoad();
    }
    async function cloudLoad() {
      const st = await host.runJob("beat_cloud_status", []);
      CL.st = st;
      if (!st) return;
      $("#cloudState").className = st.ok ? "kb-cloud-ok" : "kb-warn";
      $("#cloudState").textContent = st.message || "";
      $("#cloudCands").innerHTML = (st.candidates || []).concat(st.others || []).map((c) => `<option value="${esc(c.path)}">${esc(c.path)} — ${esc(c.how)}</option>`).join("");
      $("#cloudCandRow").hidden = !((st.candidates || []).length + (st.others || []).length);
      $("#cloudAutoBounce").checked = !!st.auto_bounce;
      $("#cloudAutoDaily").checked = !!st.auto_daily;
      $("#cloudKeep").value = String(st.keep || 10);
      $("#cloudNow").disabled = !st.ok || !P();
      const p = P();
      const lr = st.ok ? await host.runJob("beat_cloud_list", [p?.name || ""]) : null;
      const items = lr?.backups || [];
      $("#cloudList").innerHTML = items.length ? items.slice(0, 12).map((b) => `<div class="kb-ver-row" data-pack="${esc(b.path)}"><span class="kb-ver-when">${esc(b.when)}</span>
          <b>${esc(b.project)}</b><span class="kb-mut">${b.files} ses · ${(b.size / 1024).toFixed(0)} KB${b.reason ? " · " + esc(b.reason) : ""}</span>
          <button type="button" class="btn" data-restore="new" title="Yeni proje olarak geri yükle">Geri yükle</button>
          <button type="button" class="btn" data-restore="overwrite" title="Bu projenin üzerine (önce sürüm kaydı)">Üzerine</button></div>`).join("")
        : `<div class="kb-mut">${st.ok ? "Bu projenin yedeği yok." : ""}</div>`;
    }
    async function cloudSet(patch) {
      const r = await api()?.beat_cloud_set?.(patch.dir ?? null, patch.auto_bounce ?? null, patch.auto_daily ?? null, patch.keep ?? null).catch(() => null);
      if (r && r.ok === false && r.error) host.setStatus("Ayar kaydedilemedi: " + r.error);
      await cloudLoad();
    }
    async function cloudNow() {
      const p = P();
      if (!p) return;
      await host.flushSave();
      $("#cloudNow").disabled = true;
      host.setStatus("Buluta yedekleniyor…");
      try {
        const r = await host.runJob("beat_cloud_backup", [p.id]);
        host.setStatus(r?.ok ? r.summary : "Yedeklenemedi: " + errText(r));
      } finally { await cloudLoad(); }
    }
    async function cloudRestore(pack, mode) {
      const p = P();
      if (!pack) return;
      if (mode === "overwrite" && !confirm("Yedek bu projenin üzerine yüklensin mi? Şimdiki durum önce sürüm olarak saklanır.")) return;
      await host.flushSave();
      host.setStatus("Yedekten geri yükleniyor…");
      if (mode === "overwrite") {
        const r = await host.serverMutate("Buluttan geri yüklendi", () => api()?.beat_cloud_restore?.(pack, "overwrite", p?.id || ""));
        host.setStatus(r?.ok ? r.summary : "Geri yüklenemedi: " + errText(r));
        return;
      }
      const r = await host.runJob("beat_cloud_restore", [pack, "new", ""]);
      if (!r?.ok) { host.setStatus("Geri yüklenemedi: " + errText(r)); return; }
      cloudShow(false);
      await host.loadProj(r.pid);
      host.setStatus(r.summary);
    }
    let TICK = 0;
    function tick() {
      clearInterval(TICK);
      const run = () => { const p = P(); if (p) host.runJob("beat_cloud_tick", [p.id]).then((r) => { if (r?.backup?.ok) host.setStatus("Günlük bulut yedeği alındı: " + (r.backup.path || "").split(/[\\/]/).pop()); }).catch(() => {}); };
      setTimeout(run, 15000);
      TICK = setInterval(run, 3600 * 1000);
    }

    function wire() {
      $("#vrefOpen").onclick = (e) => { e.currentTarget.blur(); vrefShow(); };
      $("#vrefClose").onclick = () => vrefShow(false);
      $("#vrefChoose").onclick = async () => { const r = await api()?.beat_pick_audio?.(); if (r?.path) { V.ref = r.path; V.res = null; renderRef(); renderResult(); } };
      $("#vrefUseProj").onclick = () => { V.ref = projRef(); V.res = null; renderRef(); renderResult(); };
      $("#vrefAmount").addEventListener("input", renderRef);
      $("#vrefAnalyze").onclick = analyze;
      $("#vrefCancel").onclick = () => { if (V.job) api()?.beat_vocal_like_cancel?.(V.job); };
      $("#vrefPrev").onclick = preview;
      $("#vrefApply").onclick = apply;
      $("#vrefAB").addEventListener("click", (e) => {
        const k = e.target.closest("[data-vab]")?.dataset.vab;
        if (k === "stop") { stopAudios(V.audios); renderAB(); } else if (k) playIn(V.audios, k, (x) => { V.ab = x; renderAB(); });
      });
      $("#verBtn").onclick = (e) => { e.currentTarget.blur(); verShow(); };
      $("#verClose").onclick = () => verShow(false);
      $("#verSave").onclick = verSave;
      $("#verName").addEventListener("keydown", (e) => { e.stopPropagation(); if (e.key === "Enter") verSave(); });
      $("#verList").addEventListener("click", (e) => { const v = e.target.closest("[data-vid]")?.dataset.vid; if (v) verSelect(v); });
      $("#verCmp").addEventListener("change", verDiff);
      $("#verListen").onclick = verListen;
      $("#verRestore").onclick = verRestore;
      $("#verCopy").onclick = verCopy;
      $("#verAB").addEventListener("click", (e) => {
        const k = e.target.closest("[data-verab]")?.dataset.verab;
        if (k === "stop") { stopAudios(VER.audios); renderVerAB(); } else if (k) playIn(VER.audios, k, (x) => { VER.ab = x; renderVerAB(); });
      });
      $("#cloudBtn").onclick = (e) => { e.currentTarget.blur(); cloudShow(); };
      $("#cloudClose").onclick = () => cloudShow(false);
      $("#cloudPick").onclick = async () => { const r = await api()?.beat_pick_folder?.(); if (r?.path) cloudSet({ dir: r.path }); };
      $("#cloudAuto").onclick = () => cloudSet({ dir: "" });
      $("#cloudCands").addEventListener("change", (e) => cloudSet({ dir: e.target.value }));
      $("#cloudAutoBounce").addEventListener("change", (e) => cloudSet({ auto_bounce: e.target.checked }));
      $("#cloudAutoDaily").addEventListener("change", (e) => cloudSet({ auto_daily: e.target.checked }));
      $("#cloudKeep").addEventListener("change", (e) => cloudSet({ keep: Math.max(1, Math.min(100, Number(e.target.value) || 10)) }));
      $("#cloudKeep").addEventListener("keydown", (e) => e.stopPropagation());
      $("#cloudNow").onclick = cloudNow;
      $("#cloudFromFile").onclick = async () => { const r = await api()?.beat_pick_pack?.(); if (r?.path) cloudRestore(r.path, "new"); };
      $("#cloudList").addEventListener("click", (e) => {
        const b = e.target.closest("[data-restore]");
        if (b) cloudRestore(b.closest("[data-pack]")?.dataset.pack, b.dataset.restore);
      });
    }
    wire();
    tick();
    return {
      vrefShow, verShow, cloudShow, verLoad,
      onProject() { V.res = null; V.ref = ""; stopAudios(V.audios); V.audios = {}; VER.sel = ""; if (!$("#vrefPanel").hidden) { V.ref = projRef(); renderRef(); renderResult(); } if (!$("#verDlg").hidden) verLoad(); },
    };
  }
  root.BeatVref = { create };
})(typeof window !== "undefined" ? window : globalThis);
