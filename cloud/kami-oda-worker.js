// Kami Oda sabit adres: https://<ad>.<hesap>.workers.dev/<oda>/
// Kami her acilista Cloudflare quick tunnel adresini buraya bildirir (POST /_kami/set, gizli anahtarla);
// gelen istekler o anki tunele aktarilir. Kami kapaliysa "su an odada degil" sayfasi doner.
// Baglantilar: KV ad alani ROOM, gizli SET_KEY (wrangler secret put SET_KEY).
// O1 (istege bagli): gizliler CF_TURN_KEY_ID + CF_TURN_API_TOKEN verilirse, Kami'nin TURN kimligi alinamadiginda
// ya da ev sahibine ulasilamadiginda /<oda>/ice yaniti Worker'da uretilir (yalniz Kami'nin bildirdigi oda icin).

const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;" })[c]);   // O1b U1
const OFFLINE = (host) => `<!DOCTYPE html><html lang="tr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#07060B"><meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent"><title>Kami Oda</title>
<style>html,body{margin:0;height:100%;background:#07060B;color:#EDE9F6;font:500 16px system-ui,sans-serif}
.b{height:100%;display:grid;place-items:center;text-align:center;padding:24px;background:radial-gradient(ellipse 60% 50% at 50% 35%,#1E1430,#07060B 72%)}
.r{width:130px;height:130px;margin:0 auto 22px;border-radius:50%;border:2px dashed #6D28D9;display:grid;place-items:center;animation:s 14s linear infinite}
.r b{font-size:30px;letter-spacing:3px;color:#C4B5FD;animation:s 14s linear infinite reverse}
@keyframes s{to{transform:rotate(360deg)}} p{color:#8E86A3;line-height:1.6;max-width:340px;margin:8px auto}
i{display:inline-block;width:8px;height:8px;border-radius:50%;background:#F5B94A;margin-right:8px;animation:p 1.4s infinite}@keyframes p{50%{opacity:.3}}</style></head>
<body><div class="b"><div><div class="r"><b>KAMI</b></div><h2 style="margin:0;font-size:20px">Oda şu an kapalı</h2>
<p>${esc(host) || "Ev sahibi"} şu an Kami'de değil. Kami açıldığında bu sayfa kendiliğinden odaya bağlanır.</p>
<p style="font-size:13px"><i></i>bekleniyor…</p></div></div>
<script>setInterval(()=>fetch(location.href,{cache:"no-store"}).then(r=>{if(r.status!==503)location.reload()}).catch(()=>{}),8000)</script></body></html>`;

// 06.12.2026: KV ucretsiz gunluk okuma sinirina takilinca ROOM.get istisna atiyor -> "Error 1101".
// Artik hedef bellekte (60 sn) + Cache API'de (veri merkezi basina, limitsiz) tutulur; KV yalniz yedek.
// 08.12.2026 (O0): Cache API veri merkezine yereldir ve /_kami/set yalniz o merkezdeki kopyayi gunceller; eskiden 7 gun
// tutuldugu icin Kami yeniden baslayinca baska merkezdeki arkadas olu tunele gidebiliyordu. Artik 60 sn + ust akis
// hata verirse KV'den taze oku ve bir kez daha dene.
const MEM = { target: null, host: null, at: 0, hostAt: 0, room: null, ice: null, iceAt: 0 };
const TTL = 60_000;

async function kvGet(env, key, fresh = false) {
  // undefined = KV hatasi. fresh: kenar onbellegini atla (tunel olu gorunurken guncel adresi ogrenmek icin)
  try { return await env.ROOM.get(key, fresh ? {} : { cacheTtl: 300 }); } catch { return undefined; }
}
const CKEY = (k) => new Request("https://kami-oda.internal/" + k);
async function cacheGet(k) {
  try { const r = await caches.default.match(CKEY(k)); return r ? await r.text() : undefined; } catch { return undefined; }
}
async function cachePut(k, v) {
  try { await caches.default.put(CKEY(k), new Response(v, { headers: { "cache-control": "max-age=60" } })); } catch { /* yok */ }
}
async function getTarget(env) {
  const now = Date.now();
  if (MEM.target !== null && now - MEM.at < TTL) return MEM.target;
  const c = await cacheGet("target");
  if (c !== undefined) { MEM.target = c; MEM.at = now; return c; }
  const v = await kvGet(env, "target");
  if (v !== undefined) { MEM.target = v || ""; MEM.at = now; await cachePut("target", MEM.target); }
  else if (MEM.target !== null) MEM.at = now - TTL + 10_000;   // KV yok: eskiyle 10 sn daha devam, sonra yeniden dene
  return MEM.target || "";
}
async function getHost(env) {
  const now = Date.now();
  if (MEM.host !== null && now - MEM.hostAt < 10 * TTL) return MEM.host;
  const c = await cacheGet("host");
  if (c !== undefined) { MEM.host = c; MEM.hostAt = now; return c; }
  const v = await kvGet(env, "host");
  if (v !== undefined) { MEM.host = v || ""; MEM.hostAt = now; }
  return MEM.host || "";
}

function keyEq(a, b) {   // sabit zamanli karsilastirma
  const e = new TextEncoder(), x = e.encode(a), y = e.encode(b);
  if (x.length !== y.length) return false;
  try { if (crypto.subtle.timingSafeEqual) return crypto.subtle.timingSafeEqual(x, y); } catch { /* yok */ }
  let d = 0; for (let i = 0; i < x.length; i++) d |= x[i] ^ y[i]; return d === 0;
}
const DEAD = new Set([502, 503, 521, 522, 523, 530]);   // 530 = Cloudflare tunel kapali (1033)

async function roomId(env) {
  if (MEM.room) return MEM.room;
  const c = await cacheGet("room");
  if (c) return (MEM.room = c);
  const v = await kvGet(env, "room");
  return (MEM.room = v || "");
}
async function workerIce(env) {   // Cloudflare TURN kisa omurlu kimlik (12 sa onbellek, 24 sa gecerli)
  if (!env.CF_TURN_KEY_ID || !env.CF_TURN_API_TOKEN) return null;
  if (MEM.ice && Date.now() - MEM.iceAt < 12 * 3600_000) return MEM.ice;
  try {
    const r = await fetch(`https://rtc.live.cloudflare.com/v1/turn/keys/${env.CF_TURN_KEY_ID}/credentials/generate-ice-servers`, {
      method: "POST", headers: { Authorization: `Bearer ${env.CF_TURN_API_TOKEN}`, "Content-Type": "application/json" }, body: JSON.stringify({ ttl: 86400 }) });
    if (!r.ok) return null;
    const j = await r.json(), list = [].concat(j.iceServers || []);
    const out = list.map((s) => ({ ...s, urls: [].concat(s.urls || []).filter((u) => !/:53(\?|$)/.test(u)) })).filter((s) => s.urls.length);
    if (!out.length) return null;
    MEM.ice = out; MEM.iceAt = Date.now();
    return out;
  } catch { return null; }
}
const hasTurn = (list) => [].concat(list || []).some((s) => [].concat(s.urls || []).some((u) => /^turns?:/i.test(u)));
const iceJson = (servers) => new Response(JSON.stringify({ iceServers: servers }), { headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });

async function handle(req, env) {
  const url = new URL(req.url);
  if (url.pathname === "/_kami/set" && req.method === "POST") {
    if (!env.SET_KEY || !keyEq(req.headers.get("x-kami-key") || "", env.SET_KEY)) return new Response("no", { status: 403 });
    const b = await req.json().catch(() => ({}));
    if (!/^https:\/\/[a-z0-9-]+\.trycloudflare\.com$/.test(b.target || "") && b.target !== "") return new Response("bad", { status: 400 });
    MEM.target = b.target || ""; MEM.at = Date.now();
    await cachePut("target", MEM.target);
    if (b.host) { MEM.host = String(b.host).slice(0, 40); MEM.hostAt = Date.now(); await cachePut("host", MEM.host); }
    // O1b O1: oda kapaninca (target "") ya da sifreli odada (Kami room'u bos yollar) Worker TURN yedegi verilmez
    if ("room" in b || !b.target) {
      const rid = b.target && /^[A-Za-z0-9_-]{6,40}$/.test(b.room || "") ? b.room : "-";
      MEM.room = rid; await cachePut("room", rid); try { await env.ROOM.put("room", rid); } catch { /* yok */ }
    }
    try {
      await env.ROOM.put("target", b.target || "");
      if (b.host) await env.ROOM.put("host", String(b.host).slice(0, 40));
    } catch { return new Response("ok", { headers: { "x-kami-kv": "fail" } }); }   // bellek + Cache API'de duruyor
    return new Response("ok");
  }
  if (url.pathname === "/" || url.pathname === "/favicon.ico") return new Response("", { status: 404 });
  const wantsHtml = req.method === "GET" && (req.headers.get("accept") || "").includes("text/html");
  const offline = async () => wantsHtml
    ? new Response(OFFLINE(await getHost(env)), { status: 503, headers: { "content-type": "text/html; charset=utf-8", "cache-control": "no-store" } })
    : new Response(JSON.stringify({ ok: false, offline: true }), {   // O0: yoklama/JSON istekleri ham 530 yerine anlasilir yanit
        status: 503, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store", "retry-after": "5" } });
  const iceM = req.method === "GET" && url.pathname.match(/^\/([A-Za-z0-9_-]{6,40})\/ice$/);
  const iceFallback = async () => {   // O1: yalniz Kami'nin bildirdigi oda icin
    if (!iceM || iceM[1] !== (await roomId(env))) return null;
    const w = await workerIce(env);
    return w ? iceJson(w) : null;
  };
  let target = await getTarget(env);
  if (!target) return (await iceFallback()) || offline();
  const body = ["GET", "HEAD"].includes(req.method) ? undefined : await req.arrayBuffer();
  const go = (t) => {
    const init = { method: req.method, headers: new Headers(req.headers), redirect: "manual", body };
    init.headers.delete("host");
    return fetch(new URL(url.pathname + url.search, t), init);
  };
  let r = null;
  try { r = await go(target); } catch { r = null; }
  if (!r || DEAD.has(r.status)) {   // tunel olu gorunuyor: belki Kami yeni tunel acti -> KV'den taze adres, bir kez daha
    const fresh = await kvGet(env, "target", true);
    if (fresh && fresh !== target) {
      target = fresh; MEM.target = fresh; MEM.at = Date.now(); await cachePut("target", fresh);
      try { r = await go(target); } catch { r = null; }
    }
  }
  if (!r || DEAD.has(r.status)) return (await iceFallback()) || offline();
  if (r.webSocket) return r;   // ileride WebSocket gecisi icin (101 yanitini bozma)
  if (iceM && r.ok) {   // Kami yalniz STUN verdiyse (TURN kimligi alinamadi) Worker'in TURN'unu ekle
    const txt = await r.text();
    let j = null; try { j = JSON.parse(txt); } catch { /* duz gecir */ }
    if (j && !hasTurn(j.iceServers)) { const w = await iceFallback(); if (w) return w; }
    return new Response(txt, { status: r.status, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });
  }
  const h = new Headers(r.headers);
  h.set("cache-control", h.get("cache-control") || "no-store");
  return new Response(r.body, { status: r.status, headers: h });
}

export default {
  async fetch(req, env) {
    try { return await handle(req, env); }
    catch { return new Response("Kami Oda gecici bir hata verdi, birkac saniye sonra yenile.", { status: 503, headers: { "content-type": "text/plain; charset=utf-8", "retry-after": "3" } }); }
  },
};
