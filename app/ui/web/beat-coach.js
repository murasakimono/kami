/* Kami Beat B7: Koc karti + tam rapor paneli. Is mantigi Python'da (beat_coach); bu dosya yalniz gosterir.
   - Kayit bitince (ayar acikse) api.beat_coach_report arka plan isi -> sag altta kucuk "Koc" karti (ozet + 1-3 oneri)
   - Karta / "Tam rapor"a tikla -> panel: oneriler, gelisim, ritim (satir/olcu), seviye, nefes, oda; her olcutte
     guven + "neden" (olcum degerleri). Satira / zamana tikla = calma cizgisi oraya gider.
   - Ayar: "Kayittan sonra Koc kartini goster" (localStorage kb.coach.auto, varsayilan acik).
   host: { api(), getProj(), TL(), runJob(name, args), setStatus(t), esc(s), selClip() -> {tid, cid} | null } */
(function (root) {
  "use strict";

  const LS_KEY = "kb.coach.auto";
  function fmtT(t) { t = Math.max(0, Number(t) || 0); return `${Math.floor(t / 60)}:${(t % 60).toFixed(1).padStart(4, "0")}`; }
  const pct = (c) => `${Math.round((Number(c) || 0) * 100)}%`;
  const num = (v, d = 0, u = "") => (v === null || v === undefined || Number.isNaN(Number(v)) ? "—" : Number(v).toFixed(d) + u);
  const sgn = (v, u = " ms") => (v === null || v === undefined ? "—" : (v > 0 ? "+" : v < 0 ? "−" : "±") + Math.abs(v).toFixed(0) + u);

  function autoOn() { try { return localStorage.getItem(LS_KEY) !== "0"; } catch { return true; } }
  function setAuto(on) { try { localStorage.setItem(LS_KEY, on ? "1" : "0"); } catch {} }

  function create(host) {
    const esc = host.esc || ((s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])));
    const S = { rep: null, busy: false, seq: 0, card: null, panel: null };

    function seek(t) {
      const tl = host.TL();
      if (!tl || t === null || t === undefined || Number.isNaN(Number(t))) return;
      tl.setPlayhead(Number(t));
      tl.ensureVisible?.(Number(t));
      host.setStatus(`Koç: ${fmtT(t)} konumuna gidildi`);
    }
    function wireSeek(el) {
      el.querySelectorAll("[data-t]").forEach((x) => {
        x.onclick = (e) => { e.stopPropagation(); seek(Number(x.dataset.t)); };
      });
    }
    const tAttr = (t) => (t === null || t === undefined ? "" : ` data-t="${Number(t)}" title="Oraya git (${fmtT(t)})"`);

    // ---------------------------------------------------------------- kucuk kart
    function card() {
      if (S.card) return S.card;
      const c = document.createElement("div");
      c.className = "kb-coach-card";
      c.setAttribute("role", "status");
      c.hidden = true;
      document.body.appendChild(c);
      S.card = c;
      return c;
    }
    function cardBusy(label) {
      const c = card();
      c.innerHTML = `<div class="kb-coach-head"><b>Koç</b><span class="kb-mut">${esc(label || "")}</span><button type="button" class="btn ic" data-x="close" title="Kapat">✕</button></div>
        <div class="kb-mut">Rapor hazırlanıyor (ritim · seviye · nefes · oda)…</div>`;
      c.querySelector('[data-x="close"]').onclick = () => { c.hidden = true; };
      c.hidden = false;
    }
    function renderCard(rep) {
      const c = card();
      const tips = rep.tips || [];
      const prog = (rep.progress?.text || [])[0];
      c.innerHTML = `
        <div class="kb-coach-head"><b>Koç</b><span class="kb-mut">${esc(rep.take_label || rep.track_name || "")}</span>
          <button type="button" class="btn ic" data-x="close" title="Kapat">✕</button></div>
        <div class="kb-coach-sum">${esc(rep.summary || "")}</div>
        ${prog ? `<div class="kb-coach-prog">↗ ${esc(prog)}</div>` : ""}
        ${tips.length ? `<ol class="kb-coach-tips">${tips.map((t) => `<li${tAttr(t.t)}>${esc(t.text)}</li>`).join("")}</ol>`
          : `<div class="kb-coach-ok">Belirgin bir sorun yok — bu ayarla devam edebilirsin.</div>`}
        <div class="kb-pop-btns"><button type="button" class="btn" data-x="full">Tam rapor</button></div>`;
      c.querySelector('[data-x="close"]').onclick = () => { c.hidden = true; };
      c.querySelector('[data-x="full"]').onclick = () => openPanel(rep);
      wireSeek(c);
      c.hidden = false;
    }

    // ---------------------------------------------------------------- tam rapor paneli
    function panel() {
      if (S.panel) return S.panel;
      const b = document.createElement("div");
      b.className = "kb-refbox kb-coach-panel";
      b.setAttribute("role", "dialog");
      b.innerHTML = `<div class="kb-refbox-head"><b>Koç raporu</b><span class="kb-mut" data-n="take"></span>
        <button type="button" class="btn ic" data-x="close" title="Kapat">✕</button></div><div class="kb-coach-body"></div>`;
      b.querySelector('[data-x="close"]').onclick = () => { b.hidden = true; };
      b.hidden = true;
      document.body.appendChild(b);
      S.panel = b;
      return b;
    }
    const why = (o) => {
      const w = o?.why || {};
      const rows = Object.entries(w).filter(([, v]) => v !== null && v !== undefined && v !== "")
        .map(([k, v]) => `<span><i>${esc(k)}</i> ${esc(typeof v === "number" ? +v.toFixed(2) : v)}</span>`).join("");
      return rows ? `<details class="kb-coach-why"><summary>Neden böyle dedim</summary><div>${rows}</div></details>` : "";
    };
    const conf = (c) => `<span class="kb-chip ${c >= 0.7 ? "ok" : c >= 0.4 ? "mid" : ""}" title="Güven">${pct(c)}</span>`;
    const DIR_CLS = { "geç": "bad", "erken": "mid", "yerinde": "ok" };

    function secRhythm(rh) {
      if (!rh?.ok) return `<section><h4>Ritim</h4><div class="kb-mut">Ölçülemedi (${esc(rh?.error || "?")}: en az 4 hece gerekir).</div></section>`;
      const worst = new Set(rh.worst || []);
      const rows = (rh.units || []).map((u) => `<tr${tAttr(u.t0)} class="${worst.has(u.key) ? "w" : ""}">
          <td>${esc(u.label)}</td><td class="kb-num">${u.n}</td><td class="kb-num">${sgn(u.mean_ms)}</td>
          <td class="kb-num">${num(u.score_ms, 0, " ms")}</td><td><span class="kb-chip ${DIR_CLS[u.dir] || ""}">${esc(u.dir)}</span></td></tr>`).join("");
      return `<section><h4>Ritim ${conf(rh.confidence)}</h4>
        <div>Izgara ${esc(rh.grid)} · ${rh.basis === "line" ? "satır bazında" : "ölçü bazında"} · ${rh.count} hece ·
          ortalama sapma <b class="kb-num">${num(rh.mean_abs_ms, 0, " ms")}</b> · sabit kayma <b class="kb-num">${sgn(rh.offset_ms)}</b>
          · dağılım <b class="kb-num">±${num(rh.spread_ms, 0, " ms")}</b></div>
        ${rh.note ? `<div class="kb-coach-note">${esc(rh.note)}</div>` : ""}
        <table class="kb-coach-tab"><thead><tr><th>${rh.basis === "line" ? "Satır" : "Ölçü"}</th><th>hece</th><th>ort.</th><th>puan</th><th>yön</th></tr></thead>
          <tbody>${rows}</tbody></table>
        <div class="kb-mut">Puan: ${rh.style_offset ? "sabit kaymadan arındırılmış" : "vuruştan"} ortalama mutlak sapma. Satıra tıkla = oraya git.</div>
        ${why(rh)}</section>`;
    }
    function secLevel(lv) {
      if (!lv?.ok) return `<section><h4>Seviye</h4><div class="kb-mut">Ölçülemedi.</div></section>`;
      const units = new Map((lv.units || []).map((u) => [u.key, u]));
      const quiet = (lv.quiet || []).map((k) => units.get(k)).filter(Boolean);
      return `<section><h4>Seviye ${conf(lv.confidence)}</h4>
        <div>Tepe <b class="kb-num">${num(lv.peak_db, 1, " dBFS")}</b> · aktif ortalama <b class="kb-num">${num(lv.avg_db, 1, " dBFS")}</b>
          · durum <span class="kb-chip ${lv.status === "iyi" ? "ok" : lv.status === "patlıyor" ? "bad" : "mid"}">${esc(lv.status)}</span>
          ${lv.gain_db !== null && Math.abs(lv.gain_db) >= 3 ? ` · önerilen giriş kazancı <b class="kb-num">${sgn(lv.gain_db, " dB")}</b>` : ""}</div>
        ${lv.clip_count ? `<div>Patlama (${lv.clip_count}): ${(lv.clips || []).slice(0, 12).map((t) => `<a class="kb-coach-t"${tAttr(t)}>${fmtT(t)}</a>`).join(" ")}</div>` : ""}
        ${quiet.length ? `<div>Kısık kalan: ${quiet.map((u) => `<a class="kb-coach-t"${tAttr(u.t0)}>${esc(u.label)} (${sgn(u.rel_db, " dB")})</a>`).join(" · ")}</div>` : ""}
        ${why(lv)}</section>`;
    }
    function secBreath(br) {
      if (!br?.ok) return "";
      const ev = (br.events || []).map((e) => `<a class="kb-coach-t ${e.pos === "satır ortası" ? "bad" : ""}"${tAttr(e.t0)}>${fmtT(e.t0)} · ${esc(e.pos)}${e.label ? " · " + esc(e.label) : ""}</a>`).join(" ");
      const ends = (br.line_ends || []).filter((e) => e.flag).map((e) => `<a class="kb-coach-t"${tAttr(e.t)}>${esc(e.label)} (son kelime ${num(e.drop_db, 0, " dB")}${(e.pitch_drop_st || 0) >= 2 ? `, perde −${num(e.pitch_drop_st, 0)} yt` : ""})</a>`).join(" · ");
      return `<section><h4>Nefes ${conf(br.confidence)}</h4>
        <div>${br.count} nefes${br.has_words ? ` · <b>${br.mid_line}</b> satır ortasında` : " (kelime zamanı yok: konum ölçülmedi)"}</div>
        ${ev ? `<div class="kb-coach-list">${ev}</div>` : ""}
        ${br.has_words ? `<div>Satır sonları: ${ends || "düşüş yok"}${br.avg_end_drop_db !== null && br.avg_end_drop_db !== undefined ? ` · ortalama son kelime farkı ${num(br.avg_end_drop_db, 1, " dB")}` : ""}</div>` : ""}
        ${why(br)}</section>`;
    }
    function secRoom(rm) {
      if (!rm?.ok) return "";
      const c = rm.confidence || {};
      return `<section><h4>Oda</h4>
        <div>Gürültü tabanı <b class="kb-num">${num(rm.noise_db, 1, " dBFS")}</b> <span class="kb-chip ${rm.noise_rating === "iyi" ? "ok" : rm.noise_rating === "orta" ? "mid" : "bad"}">${esc(rm.noise_rating)}</span> ${conf(c.noise)}</div>
        <div>Yankı <span class="kb-chip ${rm.reverb === "kuru" ? "ok" : rm.reverb === "orta" ? "mid" : rm.reverb === "yankılı" ? "bad" : ""}">${esc(rm.reverb)}</span>
          ${rm.rev_tail_db !== null && rm.rev_tail_db !== undefined ? ` kuyruk ${num(rm.rev_tail_db, 0, " dB")}` : ""}${rm.rt_s ? ` · RT ≈ ${num(rm.rt_s, 2, " sn")}` : ""} ${conf(c.reverb)}</div>
        <div>P/B patlaması: ${rm.plosive_count ? (rm.plosives || []).slice(0, 12).map((t) => `<a class="kb-coach-t"${tAttr(t)}>${fmtT(t)}</a>`).join(" ") : "yok"}</div>
        ${why(rm)}</section>`;
    }
    function openPanel(rep) {
      rep = rep || S.rep;
      if (!rep) return;
      const b = panel();
      b.querySelector('[data-n="take"]').textContent = `${rep.track_name || ""} · ${rep.take_label || rep.clip_id || ""}`;
      const tips = rep.tips || [];
      const prog = rep.progress || {};
      b.querySelector(".kb-coach-body").innerHTML = `
        <section><h4>Bir sonraki kayıt için</h4>
          ${tips.length ? `<ol class="kb-coach-tips">${tips.map((t) => `<li${tAttr(t.t)}><div>${esc(t.text)}</div><div class="kb-mut">${esc(t.why || "")}</div></li>`).join("")}</ol>`
            : `<div class="kb-coach-ok">Belirgin bir sorun yok.</div>`}
          ${(rep.notes || []).map((n) => `<div class="kb-coach-note">${esc(n)}</div>`).join("")}</section>
        ${(prog.text || []).length ? `<section><h4>Gelişim</h4><ul class="kb-coach-prog-list">${prog.text.map((t) => `<li>${esc(t)}</li>`).join("")}</ul></section>` : ""}
        ${secRhythm(rep.rhythm)}${secLevel(rep.level)}${secBreath(rep.breath)}${secRoom(rep.room)}`;
      wireSeek(b);
      b.hidden = false;
      const w = b.offsetWidth || 560;
      b.style.left = Math.max(8, window.innerWidth - w - 16) + "px";
      b.style.top = "56px";
    }

    // ---------------------------------------------------------------- calistir
    async function run(pid, clipId, trackId, opts = {}) {
      if (!pid) return null;
      const seq = ++S.seq;
      S.busy = true;
      if (opts.card !== false) cardBusy(opts.label || "");
      const r = await host.runJob("beat_coach_report", [pid, clipId || "", trackId || "", ""]).catch(() => null);
      if (seq !== S.seq) return null;
      S.busy = false;
      if (!r?.ok) {
        const msg = { no_take: "kanalda take yok", audio_missing: "ses dosyası yok", too_short: "take çok kısa" }[r?.error] || r?.error || "?";
        if (S.card) S.card.hidden = true;
        host.setStatus("Koç raporu çıkarılamadı: " + msg);
        return r;
      }
      S.rep = r.report;
      if (opts.card !== false) renderCard(r.report);
      if (opts.panel) openPanel(r.report);
      return r;
    }
    /** Kayit bitti (beat.js recStop): ayar aciksa son take icin kart. */
    function afterRecording(pid, clipId, trackId) {
      if (!autoOn() || !clipId) return Promise.resolve(null);
      return run(pid, clipId, trackId, { label: "son take" });
    }
    /** Elle: secili klip (vokal kanalinda) yoksa kanalin son take'i. */
    function openFor(pid) {
      const sel = host.selClip?.() || null;
      return run(pid, sel?.cid || "", sel?.tid || "", { label: sel ? "seçili klip" : "son take", panel: true });
    }

    return {
      afterRecording, openFor, openPanel, autoOn, setAuto,
      onProject: () => { S.rep = null; S.seq++; if (S.card) S.card.hidden = true; if (S.panel) S.panel.hidden = true; },
    };
  }

  root.BeatCoach = { create, autoOn, setAuto, fmtT };
})(window);
