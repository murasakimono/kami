// Ayarlar > Claude masaustune bagla (B1): Kami Beat / Studio / Picture MCP sunuculari Claude Desktop yapilandirmasinda
// kayitli mi; "Bagla" (yedek + yalniz mcpServers altina kami-* girdileri) ve "Kaldir". Yalniz dugmeyle calisir.
"use strict";
(function () {
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  async function render() {
    const box = document.getElementById("claudeMcpList");
    if (!box || typeof api === "undefined" || !api?.claude_mcp_status) return;
    let st = null;
    try { st = await api.claude_mcp_status(); } catch (e) { st = null; }
    if (!st?.ok) { box.textContent = "Durum okunamadı."; return; }
    box.innerHTML = Object.entries(st.servers || {}).map(([id, s]) => `
      <div class="row claude-mcp-row"><span><b>${esc(s.label)}</b> <span class="hint">${esc(s.desc)}</span></span>
        <span class="hint">${s.registered ? (s.current ? "✓ bağlı" : "✓ kayıtlı (yol eski — “Bağla” ile güncelle)") : "— bağlı değil"}</span></div>`).join("");
    const cfg = document.getElementById("claudeMcpCfg");
    if (cfg) cfg.textContent = (st.exists ? "Yapılandırma: " : "Oluşturulacak: ") + st.config + (st.error ? ` · ${st.error}` : "");
    const any = Object.values(st.servers || {}).some((s) => s.registered);
    const rm = document.getElementById("claudeMcpRemove");
    if (rm) rm.disabled = !any;
  }
  function note(text, bad) {
    const n = document.getElementById("claudeMcpNote");
    if (!n) return;
    n.hidden = !text;
    n.textContent = text || "";
    n.style.color = bad ? "var(--danger, #f87171)" : "";
  }
  function bind() {
    const c = document.getElementById("claudeMcpConnect");
    if (!c) return;
    c.onclick = async () => {
      c.disabled = true;
      try {
        const r = await api.claude_mcp_connect();
        if (r?.ok) { note(`Eklendi: ${(r.added || []).join(", ")}. ${r.note || ""}${r.backup ? " Yedek: " + r.backup : ""}`); if (typeof toast === "function") toast("Kami, Claude'a bağlandı — Claude'u yeniden başlat"); }
        else note(r?.error || "Bağlanamadı", true);
      } finally { c.disabled = false; render(); }
    };
    const rm = document.getElementById("claudeMcpRemove");
    rm.onclick = async () => {
      rm.disabled = true;
      const r = await api.claude_mcp_disconnect().catch(() => null);
      note(r?.ok ? `Kaldırıldı: ${(r.removed || []).join(", ") || "—"}. ${r.note || ""}` : (r?.error || "Kaldırılamadı"), !r?.ok);
      render();
    };
    document.getElementById("settingsBtn")?.addEventListener("click", () => setTimeout(render, 120));
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", bind); else bind();
})();
