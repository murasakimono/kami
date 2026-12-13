// Kami Oda arayuzu: giris, sesli konusma (RNNoise, bas-konus), ekran paylasimi, yayin izleme, sohbet.
"use strict";
const $ = (id) => document.getElementById(id);
const esc = (t) => String(t ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const BASE = location.href.replace(/[?#].*$/, "").replace(/[^/]*$/, "");
const PREF = (() => { try { return JSON.parse(localStorage.kami_room || "{}"); } catch { return {}; } })();
const save = () => { try { localStorage.kami_room = JSON.stringify(PREF); } catch { /* gizli mod */ } };
const S = { core: null, ctx: null, mic: null, micRaw: null, micSid: "", muted: !!PREF.muted, deaf: false, ptt: PREF.mode === "ptt",
  pttDown: false, share: null, shareSid: "", tiles: new Map(), audios: new Map(), meters: new Map(), unread: 0, roster: [], host: "" };
const PAL = [["#6D28D9", "#C026D3"], ["#0FA37A", "#2EE6A6"], ["#B91C3C", "#F0506E"], ["#1D6FD9", "#4FA3F7"], ["#B7791F", "#E8B04A"], ["#4338CA", "#818CF8"]];
const color = (id) => PAL[[...id].reduce((a, c) => a + c.charCodeAt(0), 0) % PAL.length];
const PIP = { on: false, mixed: false, v: null, st: null, cv: null, ct: null, dest: null, nodes: new Map(), t1: 0, t2: 0 };
const outMuted = () => PIP.on && PIP.mixed;   // PiP acikken ses tek yerden (PiP videosu) calar
function toast(t) { const e = $("toast"); e.textContent = t; e.hidden = false; clearTimeout(e._t); e._t = setTimeout(() => (e.hidden = true), 3200); }

// ---------------------------------------------------------------- giris
async function listMics(sel) {
  try {
    const devs = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "audioinput");
    sel.innerHTML = `<option value="">Varsayılan mikrofon</option>` + devs.map((d) => `<option value="${esc(d.deviceId)}" ${d.deviceId === PREF.mic ? "selected" : ""}>${esc(d.label || "Mikrofon")}</option>`).join("");
  } catch { /* izin yok */ }
}
async function init() {
  try { const i = await (await fetch(BASE + "info", { cache: "no-store" })).json(); S.host = i.host; S.locked = !!i.locked; S.addrs = Array.isArray(i.addrs) ? i.addrs : []; $("jnTxt").textContent = `${i.host} seni sesli odaya çağırıyor.`; }
  catch { $("jnTxt").textContent = "Oda kapanmış ya da bağlantı geçersiz."; $("jnGo").disabled = true; return; }
  $("jnName").value = PREF.name || "";
  listMics($("jnMic"));
  const kami = await kamiStatus();
  S.isHost = !!kami?.host;
  $("jnPw").hidden = !S.locked || S.isHost;
  if (PREF.pw) { delete PREF.pw; save(); }   // O0: oda sifresi artik tarayicida saklanmiyor (7 gunluk oturum cerezi yeterli)
  if (kami?.host) { $("jnName").value = kami.name || PREF.name || S.host; if (PREF.autojoin !== false) join(); }
}
$("jnGo").onclick = () => join();
$("jnTest").onclick = () => runNetTest($("jnTestOut"));
$("rmNet").onclick = (e) => { e.stopPropagation(); netPop(); };
$("jnName").addEventListener("keydown", (e) => e.key === "Enter" && join());

async function roomKey() {   // ev sahibi (Kami penceresi) sifreyi bilmeden girer; misafir oturum cerezi veya baslik kullanir
  if (S.isHost) { try { return await window.pywebview.api.room_key(); } catch { return ""; } }
  return "";
}
// O2 (coklu adres): ana adres cevap vermiyorsa calisan yedek adresi (Worker <-> dogrudan tunel) oner
let _altTried = 0;
async function offerAlt() {
  if (Date.now() - _altTried < 60000 || $("altBar")) return;
  _altTried = Date.now();
  const here = BASE.replace(/\/+$/, "/");
  for (const a of S.addrs || []) {
    if (!a || a.replace(/\/+$/, "/") === here) continue;
    try {
      const ctl = new AbortController(); const tm = setTimeout(() => ctl.abort(), 4000);
      const r = await fetch(a.replace(/\/+$/, "") + "/info", { cache: "no-store", signal: ctl.signal });
      clearTimeout(tm);
      if (!r.ok) continue;
      const bar = document.createElement("div");
      bar.id = "altBar"; bar.className = "rm-altbar";
      bar.innerHTML = `Bu adres şu an cevap vermiyor, yedek adres çalışıyor. <a href="${esc(a)}">Yedek adrese geç</a>`;
      document.body.appendChild(bar);
      return;
    } catch { /* bu da yok */ }
  }
}
async function join() {
  if (S.core?.alive) return;
  const name = $("jnName").value.trim() || "Misafir";
  PREF.name = name; PREF.mic = $("jnMic").value || PREF.mic || ""; save();
  $("jnGo").disabled = true; $("jnErr").textContent = "";
  S.key = await roomKey().catch(() => "");
  if (S.locked) {
    let chk = null;
    if (S.isHost) {
      chk = await fetch(BASE + "ice", { cache: "no-store", headers: S.key ? { "X-Kami-Key": S.key } : {} }).catch(() => null);
    } else {
      chk = await fetch(BASE + "unlock", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password: $("jnPw").value.trim() }),
      }).catch(() => null);
    }
    if (!chk || chk.status === 401) {
      $("jnErr").textContent = chk ? "Şifre yanlış (çok deneme yapılırsa 1 dakika beklemen gerekir)." : "Odaya ulaşılamadı.";
      $("jnGo").disabled = false; $("jnPw").hidden = false; $("jnPw").focus(); return;
    }
  }
  S.ctx = new (window.AudioContext || window.webkitAudioContext)({ latencyHint: "interactive", sampleRate: 48000 });
  try { await S.ctx.resume(); } catch { /* sonra */ }
  try { await buildMic(); } catch (e) {
    $("jnErr").textContent = "Mikrofona izin verilmedi; yalnızca dinleyici olarak giriyorsun.";
  }
  S.core = new KamiRoom({ base: BASE, name, key: S.key, kind: "user", quality: PREF.q || "auto", micHiFi: !!PREF.micHi, relayOnly: !!PREF.relayOnly, on: {
    roster: onRoster, events: onEvents, track: onTrack, trackgone: onTrackGone, peergone: onPeerGone,
    peerstate: () => netDot(), msg: onAppMsg, bin: onBin, error: (e) => toast(({
      password: "Oda şifresi değişti. Sayfayı yenileyip yeni şifreyle gir.",
      peer_key: "Oturum geçersiz oldu. Sayfayı yenile.",
      full: "Oda dolu (en çok 6 kişi). Yer açılınca otomatik girersin.",
      relay_noturn: "Yalnız röle açık ama aktarma sunucusu alınamadı: bağlantı kurulamayabilir.",
    })[e] || (offerAlt(), "Bağlantı koptu, yeniden deneniyor…")),
  } });
  if (S.mic) S.micSid = S.core.addLocal("mic", new MediaStream([S.mic]));
  await S.core.join();
  setTimeout(() => S.core?.broadcast({ k: "yt", act: "req", at: Date.now() }), 3500);   // odada acik YouTube varsa yakala
  S.core.setMe({ muted: S.muted });
  $("join").hidden = true; $("room").hidden = false;
  if (PREF.chatOpen === false) $("room").classList.add("nochat");
  applyMicState(); setupSettings(); layout(); setInterval(statsLoop, 3000);
  if (!navigator.mediaDevices?.getDisplayMedia || /iPhone|iPad|Android/i.test(navigator.userAgent)) $("bShare").hidden = true;
  const pv = $("pipV");
  if (!(document.pictureInPictureEnabled || pv.webkitSupportsPresentationMode || window.pywebview?.api?.room_mini_mode)) $("bPip").hidden = true;
  kamiInvite();
}

// ---------------------------------------------------------------- mikrofon hatti
async function buildMic() {
  const ns = PREF.ns || "rnnoise";
  const raw = await navigator.mediaDevices.getUserMedia({ audio: {
    deviceId: PREF.mic ? { exact: PREF.mic } : undefined, echoCancellation: true, noiseSuppression: ns === "browser",
    autoGainControl: true, channelCount: 1, sampleRate: 48000 } });
  S.micRaw?.getTracks().forEach((t) => t.stop());
  S.micRaw = raw;
  try { await S.ctx.resume(); } catch { /* tiklama bekliyor */ }
  if (S.ctx.state !== "running") {   // ses islemcisi askida: ham izle konus, ilk tiklamada guclu hatta gec
    const t = raw.getAudioTracks()[0];
    if (S.mic && S.core && S.micSid) S.core.replaceTrack(S.micSid, S.mic, t);
    S.mic = t; S.micAn = null; S.needCtx = true;
    applyMicState();
    return;
  }
  S.needCtx = false;
  const src = S.ctx.createMediaStreamSource(raw);
  let node = src;
  if (ns === "rnnoise" && S.ctx.audioWorklet) {
    try {
      const m = await import(BASE + "s/ns.js");
      S.rnWasm ||= await m.loadRnnoise({ url: BASE + "s/rnnoise.wasm", simdUrl: BASE + "s/rnnoise_simd.wasm" });
      if (!S.rnLoaded) { await S.ctx.audioWorklet.addModule(BASE + "s/rnnoise-worklet.js"); S.rnLoaded = true; }
      const rn = new m.RnnoiseWorkletNode(S.ctx, { wasmBinary: S.rnWasm, maxChannels: 1 });
      // Bircok Windows mikrofonu channelCount:1 istenmesine ragmen 2 kanal verir; RNNoise yalniz 1. kanali isler,
      // 2. kanal sessiz kalir -> karsi taraf sesi yalniz soldan duyar (Opus stereo=1 bunu oldugu gibi tasir).
      // Girisi tek kanala indir (iki kanalin ortalamasi); sonraki dugumler mono'yu iki kanala esit dagitir.
      rn.channelCount = 1; rn.channelCountMode = "explicit"; rn.channelInterpretation = "speakers";
      node.connect(rn); node = rn;
    } catch (e) { console.warn("RNNoise", e); toast("Güçlü gürültü engelleme açılamadı; tarayıcınınki kullanılıyor."); }
  }
  node = voiceFx(node, PREF.vfx || "none");   // "Doğal" seciliyken hat hic degismez (ses kalitesi korunur)
  if (S.gateTimer) { clearInterval(S.gateTimer); S.gateTimer = 0; }
  const hpMic = S.ctx.createBiquadFilter(); hpMic.type = "highpass"; hpMic.frequency.value = 85;
  const cmpMic = S.ctx.createDynamicsCompressor();
  cmpMic.threshold.value = -24; cmpMic.knee.value = 18; cmpMic.ratio.value = 3.5;
  cmpMic.attack.value = 0.008; cmpMic.release.value = 0.18;
  node.connect(hpMic); hpMic.connect(cmpMic); node = cmpMic;
  const an = S.ctx.createAnalyser(); an.fftSize = 512; node.connect(an);
  const gateMode = PREF.gate || "med";
  const gateGain = S.ctx.createGain();
  node.connect(gateGain); node = gateGain;
  if (gateMode !== "off") {
    const thr = gateMode === "high" ? 0.028 : (gateMode === "low" ? 0.007 : 0.015);
    const gBuf = new Float32Array(256);
    S.gateTimer = setInterval(() => {
      if (!S.ctx || S.ctx.state !== "running") return;
      an.getFloatTimeDomainData(gBuf);
      let ss = 0;
      for (let i = 0; i < gBuf.length; i++) ss += gBuf[i] * gBuf[i];
      const rms = Math.sqrt(ss / gBuf.length);
      const tgt = rms >= thr ? 1.0 : 0.025;
      gateGain.gain.setTargetAtTime(tgt, S.ctx.currentTime, rms >= thr ? 0.01 : 0.06);
    }, 25);
  }
  // mikrofon izi her zaman mono: hangi efekt/cihaz olursa olsun sol-sag dengesizligi karsiya gitmez
  const dest = S.ctx.createMediaStreamDestination();
  dest.channelCount = 1; dest.channelCountMode = "explicit"; dest.channelInterpretation = "speakers";
  node.connect(dest);
  const track = dest.stream.getAudioTracks()[0];
  if (S.mic && S.core && S.micSid) S.core.replaceTrack(S.micSid, S.mic, track);
  S.mic = track; S.micAn = an;
  applyMicState();
}
// ses efektleri: yalniz secilince devreye girer; her biri tek kanalli basit WebAudio dugumleri (gecikme eklemez, gurultu engellemeden sonra)
function voiceFx(input, kind) {
  const C = S.ctx;
  if (!kind || kind === "none") return input;
  const out = C.createGain();
  if (kind === "radyo" || kind === "telefon") {
    const hp = C.createBiquadFilter(); hp.type = "highpass"; hp.frequency.value = kind === "telefon" ? 500 : 300;
    const lp = C.createBiquadFilter(); lp.type = "lowpass"; lp.frequency.value = kind === "telefon" ? 3000 : 4200;
    const sh = C.createWaveShaper(); const k = kind === "telefon" ? 6 : 3, n = 1024, curve = new Float32Array(n);
    for (let i = 0; i < n; i++) { const x = i * 2 / n - 1; curve[i] = (1 + k) * x / (1 + k * Math.abs(x)); }
    sh.curve = curve; out.gain.value = 0.8;
    input.connect(hp); hp.connect(lp); lp.connect(sh); sh.connect(out);
  } else if (kind === "robot") {
    const ring = C.createGain(); ring.gain.value = 0;
    const osc = C.createOscillator(); osc.frequency.value = 55; osc.connect(ring.gain); osc.start();
    input.connect(ring); ring.connect(out); out.gain.value = 1.6;
  } else if (kind === "magara" || kind === "salon") {
    const len = C.sampleRate * (kind === "magara" ? 2.6 : 1.2), ir = C.createBuffer(1, len, C.sampleRate), d = ir.getChannelData(0);
    for (let i = 0; i < len; i++) d[i] = (Math.random() * 2 - 1) * Math.pow(1 - i / len, kind === "magara" ? 2.2 : 3.5);
    const cv = C.createConvolver(); cv.buffer = ir;
    const wet = C.createGain(); wet.gain.value = kind === "magara" ? 0.45 : 0.28;
    input.connect(out); input.connect(cv); cv.connect(wet); wet.connect(out);
  } else return input;
  return out;
}
function micOpen() { return !S.muted && !S.deaf && (!S.ptt || S.pttDown); }
function applyMicState() {
  if (S.mic) S.mic.enabled = micOpen();
  $("bMic")?.classList.toggle("x", S.muted || S.deaf);
  $("bMic")?.classList.toggle("ptt-on", S.ptt && S.pttDown && !S.muted);
  $("bDeaf")?.classList.toggle("x", S.deaf);
  for (const [k, a] of S.audios) peerVol(k, a, a._v ?? 1);
  for (const t of S.tiles.values()) if (t.pid !== "me") t.video.muted = S.deaf || t.userMuted || outMuted();
  if (PIP.v) PIP.v.muted = S.deaf || !PIP.mixed;
  syncFsCtl();
}
function setMuted(v) { S.muted = v; PREF.muted = v; save(); applyMicState(); S.core?.setMe({ muted: v }); }
function setDeaf(v) { S.deaf = v; applyMicState(); S.core?.setMe({ deaf: v }); }
$("bMic").onclick = () => setMuted(!S.muted);
$("bDeaf").onclick = () => setDeaf(!S.deaf);
window.__kamiRoomLeave = async () => {
  try { await S.core?.leave(); } catch { }
  try { stopShare(); stopCam(); S.micRaw?.getTracks().forEach((t) => t.stop()); S.mic?.stop?.(); } catch { }
  try { if (S.isHost) await window.pywebview?.api?.room_stop?.(); } catch { }   // ev sahibi ayrılınca oda sunucusu da kapansın
  try { await window.pywebview?.api?.room_island_push?.({ people: [], left: true }); } catch { }
};
$("bLeave").onclick = async () => {
  await window.__kamiRoomLeave();
  document.body.innerHTML = `<div class="jn"><div class="jn-box"><div class="jn-sigil"><i></i><i></i><i></i><b>KAMI</b></div><p>Odadan ayrıldın.</p><button onclick="location.reload()">Tekrar gir</button></div></div>`;
};

// bas-konus / kisayollar (sayfa odaktayken; Kami penceresinde genel kisayol Python'dan gelir)
function pttKey(down) { if (!S.ptt) return; S.pttDown = down; applyMicState(); }
window.kamiKey = (act, down) => {
  if (act === "ptt") pttKey(!!down);
  else if (act === "mute") setMuted(!S.muted);
  else if (act === "deaf") setDeaf(!S.deaf);
};
document.addEventListener("keydown", (e) => {
  if (S.capture) { e.preventDefault(); PREF.pttKey = e.code; save(); S.capture = false; $("sPtt").textContent = e.code; return; }
  if (e.target.tagName === "INPUT" || e.target.tagName === "SELECT") return;
  if (e.ctrlKey && e.shiftKey && e.code === "KeyM") { e.preventDefault(); setMuted(!S.muted); }
  else if (e.ctrlKey && e.shiftKey && e.code === "KeyD") { e.preventDefault(); setDeaf(!S.deaf); }
  else if (S.ptt && e.code === (PREF.pttKey || "KeyV") && !e.repeat) pttKey(true);
});
document.addEventListener("keyup", (e) => { if (S.ptt && e.code === (PREF.pttKey || "KeyV")) pttKey(false); });
window.addEventListener("blur", () => { if (S.ptt && S.pttDown && !window.pywebview) pttKey(false); });

// ---------------------------------------------------------------- ekran paylasimi
async function beginScreenShare(sq, shareAudio) {
  try {
    const vid = sq === "sharp" ? { frameRate: { ideal: 30, max: 30 }, width: { ideal: 2560 }, height: { ideal: 1440 } }
      : sq === "smooth" ? { frameRate: { ideal: 60, max: 60 }, width: { ideal: 1920 }, height: { ideal: 1080 } }
      : { frameRate: { ideal: 30, max: 30 }, width: { ideal: 1920 }, height: { ideal: 1080 } };
    const st = await navigator.mediaDevices.getDisplayMedia({ video: vid,
      audio: shareAudio ? { echoCancellation: false, noiseSuppression: false, autoGainControl: false, restrictOwnAudio: true } : false,
      systemAudio: shareAudio ? "include" : "exclude", selfBrowserSurface: "exclude", surfaceSwitching: "include" });
    S.share = st;
    const sa = st.getAudioTracks()[0];
    if (sa && !sa.getSettings().restrictOwnAudio) {
      try { await sa.applyConstraints({ restrictOwnAudio: true }); } catch { }
      if (!sa.getSettings().restrictOwnAudio)
        toast("Sistem sesi paylaşılıyor, ama bu sürüm odadaki sesleri ayıklayamıyor: yankı olursa kulaklık tak veya “Sistem sesini paylaş”ı kapat.");
    }
    st.getVideoTracks().forEach((vt) => { if ("contentHint" in vt) vt.contentHint = sq === "sharp" ? "detail" : "motion"; });
    st.getVideoTracks()[0].addEventListener("ended", stopShare);
    S.shareSid = S.core.addLocal("screen", st, sq || "");
    S.core.setMe({ sharing: "screen" });
    $("bShare").classList.add("act");
    addTile("me", st, "screen", true);
  } catch (e) { if (e.name !== "NotAllowedError") toast("Ekran paylaşılamadı: " + e.message); }
}
$("bShare").onclick = async () => {
  if (S.share) { stopShare(); return; }
  const dlg = $("shareDlg");
  if (!dlg) { await beginScreenShare(PREF.shareQ || "", true); return; }
  $("shQual").value = PREF.shareQ || "";
  dlg.hidden = false;
};
$("shCancel")?.addEventListener("click", () => { $("shareDlg").hidden = true; });
$("shStart")?.addEventListener("click", async () => {
  const sq = $("shQual").value;
  const aud = $("shAudio").checked;
  PREF.shareQ = sq; save();
  $("shareDlg").hidden = true;
  await beginScreenShare(sq, aud);
});
function stopShare() {
  if (!S.share) return;
  S.share.getTracks().forEach((t) => t.stop());
  S.core?.removeLocal(S.shareSid); S.core?.setMe({ sharing: "" });
  removeTile("me:" + S.share.id); S.share = null; $("bShare").classList.remove("act");
}

// ---------------------------------------------------------------- kamera
$("bCam").onclick = async () => {
  if (S.cam) { stopCam(); return; }
  try {
    const st = await navigator.mediaDevices.getUserMedia({ video: { width: { ideal: 1280 }, height: { ideal: 720 }, frameRate: { ideal: 30 }, facingMode: "user" } });
    S.cam = st; S.camSid = S.core.addLocal("cam", st);
    $("bCam").classList.add("act");
    addTile("me", st, "cam", true);
  } catch (e) { toast("Kamera açılamadı: " + (e.message || e.name)); }
};
function stopCam() {
  if (!S.cam) return;
  S.cam.getTracks().forEach((t) => t.stop());
  S.core?.removeLocal(S.camSid); removeTile("me:" + S.cam.id); S.cam = null; $("bCam").classList.remove("act");
}

// ---------------------------------------------------------------- uzak izler
// Kisi basina ses: %100'e kadar <audio>.volume (dokunulmaz hat); %100 ustu (en cok %200) yalniz o kisi icin
// WebAudio kazanci, ogesi sessize alinir (Chrome uzak WebRTC akisini WebAudio'ya ancak oge bagliyken verir).
function peerVol(key, a, v) {
  v = Math.max(0, Math.min(2, +v || 0)); a._v = v;
  const off = S.deaf || outMuted();
  let b = S.boost?.get(key);
  if (v > 1.001 && S.ctx && a.srcObject) {
    if (!b) {
      try {
        const src = S.ctx.createMediaStreamSource(a.srcObject), g = S.ctx.createGain();
        src.connect(g).connect(S.ctx.destination); b = { src, g }; (S.boost ||= new Map()).set(key, b);
      } catch { b = null; }
    }
    if (b) { b.g.gain.setTargetAtTime(off ? 0 : v, S.ctx.currentTime, 0.02); a.volume = 1; a.muted = true; return; }
  }
  if (b) { try { b.src.disconnect(); b.g.disconnect(); } catch { /* yok */ } S.boost.delete(key); }
  a.volume = Math.min(1, v); a.muted = off;
}
function onTrack(pid, stream, kind, track) {
  if (kind === "mic" || (track.kind === "audio" && !stream.getVideoTracks().length && kind !== "player" && kind !== "screen")) {
    let a = S.audios.get(pid + ":" + stream.id);
    if (!a) {
      a = new Audio(); a.autoplay = true; a.playsInline = true; a.srcObject = stream;
      S.audios.set(pid + ":" + stream.id, a);
      peerVol(pid + ":" + stream.id, a, PREF.vol?.[nameOf(pid)] ?? 1);
      a.play().catch(() => toast("Sesi duymak için ekrana bir kez dokun."));
      meterFor(pid, stream);
    }
    return;
  }
  if (track.kind === "video" || stream.getVideoTracks().length) addTile(pid, stream, kind, false);
}
function onTrackGone(pid, stream) { removeTile(pid + ":" + stream.id); }
function onPeerGone(pid) {
  for (const k of [...S.tiles.keys()]) if (k.startsWith(pid + ":")) removeTile(k);
  for (const [k, a] of [...S.audios]) if (k.startsWith(pid + ":")) { const b = S.boost?.get(k); if (b) { try { b.src.disconnect(); b.g.disconnect(); } catch { /* yok */ } S.boost.delete(k); } a.srcObject = null; S.audios.delete(k); }
  S.meters.delete(pid);
  dropRx(pid);
}
// iPhone: Safari arka plana gecince iOS mikrofonu keser (PiP'de dinleme surer). Odadakiler bunu gorsun;
// Tarayicidan katilanlar icin emniyet: odadayken sayfa yanlislikla baska yere giderse once sor (Kami penceresinde gerekmez).
window.addEventListener("beforeunload", (e) => { if (!window.pywebview && S.core?.alive) { e.preventDefault(); e.returnValue = ""; } });

// geri gelince mikrofon kendiliginden toparlansin.
const IOS = /iPhone|iPad/i.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
document.addEventListener("visibilitychange", () => {
  if (!S.core) return;
  if (IOS) S.core.setMe({ bg: document.hidden });
  if (!document.hidden) setTimeout(micRecover, 400);
});
async function micRecover() {
  const t = S.micRaw?.getAudioTracks()[0];
  if (!S.micRaw || !t || t.readyState === "live" && !t.muted) return;
  try { await S.ctx?.resume(); } catch { /* dokunus bekliyor */ }
  try { await buildMic(); toast("Mikrofon yeniden açıldı."); } catch { toast("Mikrofon açılamadı; ekrana bir kez dokun."); }
}
document.addEventListener("click", async () => {
  for (const a of S.audios.values()) if (a.paused) a.play().catch(() => {});
  try { await S.ctx?.resume?.(); } catch { /* yok */ }
  if (S.needCtx && S.ctx?.state === "running") { S.needCtx = false; buildMic().catch(() => {}); }
}, { capture: true });

function nameOf(pid) { return pid === "me" ? (PREF.name || "Ben") : (S.roster.find((p) => p.id === pid)?.name || "?"); }
function addTile(pid, stream, kind, mine) {
  const key = pid + ":" + stream.id;
  if (S.tiles.has(key)) return;
  const el = document.createElement("div");
  el.className = "vt"; el.dataset.key = key;
  const who = nameOf(pid), lbl = kind === "player" ? "Oynatıcı" : kind === "cam" ? "Kamera" : "Ekran";
  el.innerHTML = `<video autoplay playsinline ${mine ? "muted" : ""}></video>
    <div class="vt-bar">${kind === "cam" ? "" : `<span class="live">CANLI</span>`}<b>${esc(who.includes(lbl) ? who : who + " · " + lbl)}</b><span class="info"></span><span class="sp"></span>
      ${mine ? "" : `<select class="q" title="Kalite"><option value="auto">Otomatik</option><option value="src">Kaynak</option><option value="1080">1080p60</option><option value="1080_30">1080p30</option><option value="720">720p30</option><option value="480">480p30</option></select>
      <input type="range" class="vol" min="0" max="1" step="0.05" value="${(PREF.streamVol?.[who] ?? 1)}" title="Yayın Sesi (mikrofondan bağımsız)">`}
      ${kind === "screen" ? `<button class="pen" title="Ekranın üstüne çiz / göster"><svg viewBox="0 0 24 24"><path d="M4 20l4-1 11-11-3-3L5 16zM14 6l3 3"/></svg></button>` : ""}
      <button class="fs" title="Tam ekran"><svg viewBox="0 0 24 24"><path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/></svg></button></div>`;
  const v = el.querySelector("video");
  v.srcObject = stream;
  const T = { el, video: v, pid, kind, userMuted: false, q: PREF.q || "auto", pst: null,
    owner: mine ? S.core.id : pid, sid: stream.id, strokes: new Map(), lasers: new Map(), tool: "" };
  if (kind === "screen") setupDraw(T);
  v.muted = mine || S.deaf;
  v.play().catch(() => { const b = document.createElement("div"); b.className = "tapplay"; b.textContent = "▶ Yayını aç"; b.onclick = () => { v.play(); b.remove(); }; el.appendChild(b); });
  if (!mine) {
    const q = el.querySelector(".q"); q.value = T.q;
    q.onchange = () => { T.q = q.value; PREF.q = q.value; save(); if (q.value !== "auto") S.core.requestQuality(q.value, pid); else { T.autoQ = "src"; S.core.requestQuality("src", pid); } };
    if (T.q !== "auto") S.core.requestQuality(T.q, pid);
    const savedSv = PREF.streamVol?.[who];
    if (typeof savedSv === "number") {
      v.volume = Math.max(0, Math.min(1, savedSv)); v.dataset.uv = String(v.volume);
      T.userMuted = savedSv === 0;
      v.muted = S.deaf || T.userMuted || outMuted();
    }
    el.querySelector(".vol").oninput = (e) => {
      const sv = +e.target.value;
      v.volume = sv; v.dataset.uv = String(sv); T.userMuted = sv === 0; v.muted = S.deaf || T.userMuted || outMuted();
      (PREF.streamVol ||= {})[who] = sv; save();
    };
  }
  el.insertAdjacentHTML("beforeend", `<div class="vt-ctl"><button data-c="mic" title="Mikrofon">${$("bMic").innerHTML}</button><button data-c="deaf" title="Kulaklık">${$("bDeaf").innerHTML}</button><button data-c="exit" title="Tam ekrandan çık"><svg viewBox="0 0 24 24"><path d="M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5"/></svg></button></div>`);
  el.querySelector(".vt-ctl").onclick = (e) => {
    e.stopPropagation(); const c = e.target.closest("[data-c]")?.dataset.c;
    if (c === "mic") setMuted(!S.muted); else if (c === "deaf") setDeaf(!S.deaf); else if (c === "exit") exitFs(el);
    syncFsCtl();
  };
  el.querySelector(".fs").onclick = (e) => { e.stopPropagation(); isFs(el) ? exitFs(el) : enterFs(el); };
  if (kind === "player" && !mine) {   // izleyen de oynat/durdur, sar, altyazi secebilsin
    el.insertAdjacentHTML("beforeend", `<div class="vt-sub"></div><div class="vt-pl">
      <button data-p="back" title="10 sn geri">−10</button><button data-p="toggle" class="pp" title="Oynat / durdur">❚❚</button><button data-p="fwd" title="10 sn ileri">+10</button>
      <span class="t">0:00</span><div class="bar"><i></i><b></b></div><span class="d">0:00</span>
      <select class="sub" title="Altyazı"><option value="-1">Altyazı yok</option></select></div>`);
    const pl = el.querySelector(".vt-pl");
    pl.onclick = (e) => {
      e.stopPropagation();
      const b = e.target.closest("[data-p]"), bar = e.target.closest(".bar");
      if (b) S.core.send(pid, { k: "plc", act: b.dataset.p === "toggle" ? "toggle" : "skip", v: b.dataset.p === "back" ? -10 : 10 });
      else if (bar && T.pst?.dur) { const r = bar.getBoundingClientRect(); S.core.send(pid, { k: "plc", act: "seek", v: (e.clientX - r.left) / r.width * T.pst.dur }); }
    };
    pl.querySelector(".sub").onchange = (e) => S.core.send(pid, { k: "plc", act: "sub", v: +e.target.value });
  }
  const pubName = nameOf(pid);
  if (!mine && kind === "player" && PREF.name && pubName.startsWith(PREF.name + " ·") && window.pywebview) {
    T.userMuted = true; v.muted = true;   // kendi oynatici yayinin: Player'dan zaten duyuyorsun (cift ses olmasin)
    const vol = el.querySelector(".vol"); if (vol) vol.value = 0;
  }
  if (mine && kind === "cam") v.style.transform = "scaleX(-1)";
  let idleT; const wake = () => { el.classList.remove("idle"); clearTimeout(idleT); idleT = setTimeout(() => isFs(el) && el.classList.add("idle"), 3000); };
  el.addEventListener("pointermove", wake); el.addEventListener("pointerdown", wake);
  el.addEventListener("click", () => { el.classList.add("tap"); setTimeout(() => el.classList.remove("tap"), 2500); if (S.tiles.size > 1) { const f = el.classList.toggle("focus"); $("videos").classList.toggle("focused", f); document.querySelectorAll(".vt").forEach((x) => x !== el && x.classList.remove("focus")); } });
  $("videos").appendChild(el);
  S.tiles.set(key, T);
  if (kind === "player" && !mine) toast(`${who} oynatıcıdan yayın başlattı`);
  layout();
}
function isFs(el) { return document.fullscreenElement === el || document.webkitFullscreenElement === el || el.classList.contains("pfs"); }
function enterFs(el) {
  const req = el.requestFullscreen || el.webkitRequestFullscreen;
  if (req) { Promise.resolve(req.call(el)).catch(() => el.classList.add("pfs")); }
  else el.classList.add("pfs");   // iPhone: ogeyi tam ekran yap (PWA'da tarayici cubugu yok)
  try { screen.orientation?.lock?.("landscape").catch(() => {}); } catch { /* yok */ }
  syncFsCtl();
}
function exitFs(el) {
  if (el.classList.contains("pfs")) el.classList.remove("pfs");
  else (document.exitFullscreen || document.webkitExitFullscreen)?.call(document);
  try { screen.orientation?.unlock?.(); } catch { /* yok */ }
}
function syncFsCtl() {
  document.querySelectorAll(".vt-ctl").forEach((c) => {
    c.querySelector('[data-c="mic"]').classList.toggle("x", S.muted || S.deaf);
    c.querySelector('[data-c="deaf"]').classList.toggle("x", S.deaf);
  });
}
const fmtT = (t) => { t = Math.max(0, Math.floor(t || 0)); const h = Math.floor(t / 3600), m = Math.floor(t % 3600 / 60), x = t % 60; return (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(x).padStart(2, "0"); };
function onAppMsg(from, m) {
  if (m?.k === "pl_stop") { onPeerGone(from); return; }
  if (m?.k === "yt") return ytIn(from, m);
  if (m?.k === "sp") return spIn(from, m);
  if (m?.k === "sb") return sbIn(from, m);
  if (m?.k === "qsync") return rmRefreshQueue();
  if (m?.k === "srx") return spawnStageRx(m.em, nameOf(from));
  if (m?.k === "draw") return drawIn(from, m);
  if (m?.k === "file") return fileIn(from, m);
  if (m?.k !== "pl") return;
  for (const T of S.tiles.values()) {
    if (T.pid !== from || T.kind !== "player") continue;
    const st = m.st; T.pst = { ...st, at: Date.now() };
    const el = T.el;
    el.querySelector(".vt-pl .pp").textContent = st.paused ? "▶" : "❚❚";
    el.querySelector(".vt-pl .d").textContent = fmtT(st.dur);
    el.querySelector(".vt-sub").innerHTML = st.line ? `<span>${esc(st.line).replace(/\n/g, "<br>")}</span>` : "";
    const sel = el.querySelector(".vt-pl .sub");
    const opts = `<option value="-1">Altyazı yok</option>` + st.subs.map((l, i) => `<option value="${i}">${esc(l)}</option>`).join("");
    if (sel.dataset.o !== opts) { sel.innerHTML = opts; sel.dataset.o = opts; }
    sel.value = String(st.sub);
  }
}
setInterval(() => {   // oynatici zamanini aradaki surede tahmin et
  for (const T of S.tiles.values()) {
    if (!T.pst) continue;
    const t = T.pst.t + (T.pst.paused ? 0 : (Date.now() - T.pst.at) / 1000);
    T.el.querySelector(".vt-pl .t").textContent = fmtT(t);
    T.el.querySelector(".vt-pl .bar b").style.width = (T.pst.dur ? Math.min(100, t / T.pst.dur * 100) : 0) + "%";
  }
}, 500);
function removeTile(key) {
  const T = S.tiles.get(key); if (!T) return;
  T.video.srcObject = null; T.el.remove(); S.tiles.delete(key); T.dead = true;
  if (!document.querySelector(".vt.focus")) $("videos").classList.remove("focused");
  layout();
}

// ---------------------------------------------------------------- katilimcilar
function onRoster(list) {
  S.roster = list;
  const users = list.filter((p) => p.kind === "user");
  $("rmCount").textContent = `${users.length} kişi` + (list.some((p) => p.kind === "stream") ? " · yayın açık" : "");
  const box = $("circle");
  const seen = new Set();
  for (const p of users) {
    seen.add(p.id);
    let el = box.querySelector(`[data-id="${CSS.escape(String(p.id))}"]`);
    const me = p.id === S.core.id;
    if (!el) {
      const [c1, c2] = color(p.id);
      el = document.createElement("div"); el.className = "tk"; el.dataset.id = p.id;
      el.style.setProperty("--c1", c1); el.style.setProperty("--c2", c2);
      el.innerHTML = `<div class="tk-face"></div><b></b><small></small>` + (me ? "" : `<input type="range" min="0" max="2" step="0.05" title="Ses seviyesi (%200'e kadar)">`);
      box.appendChild(el);
      const r = el.querySelector("input");
      if (r) {
        r.value = PREF.vol?.[p.name] ?? 1;
        const cur = () => (S.core?.roster || []).find((x) => x.id === p.id) || p;   // O1b U4: ad degisince eski ad kullanilmasin
        r.oninput = () => setPersonVol(cur(), +r.value);
        // O0: yayin/ekran paylasimi acikken cipler kuculuyor ve kaydirici gizleniyordu -> cipe tiklayinca ses paneli
        el.addEventListener("click", (ev) => { if ($("stage").classList.contains("hasvid")) { ev.stopPropagation(); volPop(el, cur()); } });
      }
    }
    el.querySelector(".tk-face").textContent = (p.name || "?").trim().charAt(0).toUpperCase();
    el.querySelector("b").textContent = p.name + (me ? " (sen)" : "");
    el.querySelector("small").innerHTML = (p.muted ? `<svg viewBox="0 0 24 24"><path d="M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6M3 3l18 18"/></svg>` : "") +
      (p.deaf ? `<svg viewBox="0 0 24 24"><path d="M4 14v-2a8 8 0 0 1 16 0v2M3 3l18 18"/></svg>` : "") + (p.sharing ? "ekran paylaşıyor" : "") +
      (p.bg ? `<span class="bg">arka planda · mikrofonu kapalı</span>` : "");
  }
  box.querySelectorAll(".tk").forEach((el) => { if (!seen.has(el.dataset.id)) el.remove(); });
  layout();
}
function setPersonVol(p, v) {
  PREF.vol ||= {}; PREF.vol[p.name] = v; save();
  for (const [k, a] of S.audios) if (k.startsWith(p.id + ":")) peerVol(k, a, v);
  const r = document.querySelector(`.tk[data-id="${CSS.escape(String(p.id))}"] input`);
  if (r) { r.value = v; r.title = `Ses %${Math.round(v * 100)}`; }
}
function volPop(chip, p) {
  $("netPop")?.remove();
  let pop = $("volPop");
  if (pop && pop.dataset.id === String(p.id)) { pop.remove(); return; }
  pop?.remove();
  pop = document.createElement("div"); pop.id = "volPop"; pop.className = "rm-volpop"; pop.dataset.id = String(p.id);
  const v = PREF.vol?.[p.name] ?? 1;
  pop.innerHTML = `<b></b><div class="rm-volrow"><input type="range" min="0" max="2" step="0.05"><span></span></div><button type="button" class="rm-volmute"></button>`;
  pop.querySelector("b").textContent = p.name;
  const r = pop.querySelector("input"), pct = pop.querySelector("span"), mb = pop.querySelector("button");
  const paint = () => { pct.textContent = `%${Math.round(+r.value * 100)}`; mb.textContent = +r.value === 0 ? "Sesi aç" : "Sustur"; };
  r.value = v; paint();
  r.oninput = () => { setPersonVol(p, +r.value); paint(); };
  mb.onclick = () => { const cur = +r.value; if (cur > 0) { pop.dataset.prev = String(cur); r.value = 0; } else r.value = pop.dataset.prev || 1; setPersonVol(p, +r.value); paint(); };
  pop.addEventListener("click", (e) => e.stopPropagation());
  const st = $("stage"); st.appendChild(pop);
  const a = chip.getBoundingClientRect(), b = st.getBoundingClientRect();
  pop.style.left = Math.max(8, Math.min(a.left - b.left, b.width - 200)) + "px";
  pop.style.top = (a.bottom - b.top + 6) + "px";
  setTimeout(() => document.addEventListener("click", function off() { pop.remove(); document.removeEventListener("click", off); }), 0);
}
function layout() {
  const st = $("stage"), vids = S.tiles.size + ($("ytTile") ? 1 : 0);
  st.classList.toggle("hasvid", vids > 0);
  $("videos").style.setProperty("--cols", vids <= 1 ? 1 : vids <= 4 ? 2 : 3);
  if (vids) return;
  const tks = [...$("circle").querySelectorAll(".tk")], n = tks.length;
  const W = st.clientWidth, H = st.clientHeight, R = Math.min(W, H) * (n <= 1 ? 0 : 0.3);
  tks.forEach((el, i) => {
    const a = -Math.PI / 2 + (i / Math.max(1, n)) * Math.PI * 2;
    el.style.left = W / 2 + Math.cos(a) * R + "px"; el.style.top = H / 2 + Math.sin(a) * R + "px";
  });
}
window.addEventListener("resize", layout);

// konusma halkasi: ses seviyesi olcer
function meterFor(pid, stream) {
  try { const src = S.ctx.createMediaStreamSource(stream), an = S.ctx.createAnalyser(); an.fftSize = 512; src.connect(an); S.meters.set(pid, an); } catch { /* yok */ }
}
const buf = new Uint8Array(512);
function level(an) { an.getByteTimeDomainData(buf); let m = 0; for (const v of buf) m = Math.max(m, Math.abs(v - 128)); return m / 128; }
let _duckUntil = 0, _ducked = false;
function applyVoiceDuck(speaking) {
  if (speaking) _duckUntil = Date.now() + 650;
  const want = Date.now() < _duckUntil;
  if (want === _ducked && !want) return;
  _ducked = want;
  const target = want ? 0.38 : 1.0;
  document.querySelectorAll(".vt video").forEach((v) => {
    try {
      const base = v.dataset.uv != null ? +v.dataset.uv : 1;   // O1b U5: kullanicinin kistigi ses ezilmesin
      if (!v.muted && v.readyState > 0) v.volume = Math.max(0, Math.min(1, base * target));
    } catch {}
  });
  try {
    if (YT?.native) YT.native.volume = want ? 0.38 : 1.0;
    else if (YT?.p?.setVolume) YT.p.setVolume(want ? 38 : 100);
  } catch {}
}
function talkLoop() {
  if (S.core) {
    const lv = S.micAn ? level(S.micAn) : 0;
    if ($("set")?.hidden === false && $("sMeter")) $("sMeter").style.width = Math.min(100, lv * 220) + "%";
    const meEl = document.querySelector(`.tk[data-id="${S.core.id}"]`);
    const iTalk = micOpen() && lv > 0.06;
    meEl?.classList.toggle("talk", iTalk);
    let anyTalk = iTalk;
    for (const [pid, an] of S.meters) {
      const pTalk = level(an) > 0.05;
      if (pTalk) anyTalk = true;
      document.querySelector(`.tk[data-id="${pid}"]`)?.classList.toggle("talk", pTalk);
    }
    applyVoiceDuck(anyTalk);
  }
  requestAnimationFrame(talkLoop);
}
requestAnimationFrame(talkLoop);

// baglanti kalitesi + otomatik yayin kalitesi
async function statsLoop() {
  let worst = "ok";
  for (const [key, T] of S.tiles) {
    if (T.pid === "me") continue;
    const s = await S.core.stats(T.pid); if (!s) continue;
    const info = T.el.querySelector(".info");
    if (info) info.textContent = `${s.h ? s.h + "p" : ""}${s.fps ? " " + s.fps + "fps" : ""} · ${s.rtt}ms${s.relay ? " · röle" : ""}`;
    if (T.q === "auto") {   // duragan masaustunde 1-10 fps normaldir: sadece gercek paket kaybinda kademe dus
      const lost = s.loss - (T.lastLoss ?? s.loss); T.lastLoss = s.loss;
      const order = ["src", "1080", "1080_30", "720", "480"], i = order.indexOf(T.autoQ || "src");
      if ((lost > 35 || (s.h && s.h < 360 && s.fps && s.fps < 8 && lost > 8)) && i < order.length - 1) { T.autoQ = order[i + 1]; T.clean = 0; S.core.requestQuality(T.autoQ, T.pid); toast(`Bağlantı zayıf: yayın ${T.autoQ.replace("_", "p ").replace(/^(\d+)$/, "$1p")} kaliteye indi`); }
      else if (lost < 3) { T.clean = (T.clean || 0) + 1; if (T.clean > 10 && i > 0) { T.autoQ = order[i - 1]; T.clean = 0; S.core.requestQuality(T.autoQ, T.pid); } }
    }
    if (s.rtt > 250) worst = "bad"; else if (s.rtt > 120 && worst === "ok") worst = "mid";
  }
  // O1: sesli odada da (video yokken) her es icin ses kaybi / jitter / kesinti / yol tipi
  S.diag ||= new Map();
  for (const id of [...(S.core?.peers.keys() || [])]) {
    const d = await S.core.diag(id); if (!d) continue;
    S.diag.set(id, d);
    const g = KamiRoom.grade(d);
    if (g === "bad") worst = "bad"; else if (g === "mid" && worst === "ok") worst = "mid";
  }
  for (const k of [...S.diag.keys()]) if (!S.core?.peers.has(k)) S.diag.delete(k);
  netDot(worst);
  if ($("netPop")) netPopRender();
}
const PATH_TR = { lan: "Doğrudan (aynı ağ)", direct: "Doğrudan (internet)", relay: "Aktarma sunucusu (röle)", "": "kuruluyor…" };
function netHint(d) {
  if (["failed", "disconnected"].includes(d.state)) return S.core?.hasTurn() ? "Bağlantı koptu, yeniden kuruluyor…" : "Bağlantı kurulamadı: TURN aktarma sunucusu yok (Kami ayarlarından ekle).";
  if (d.concealPct > 5 || d.lossPct > 8) return "Ses kesiliyor: paket kaybı yüksek (Wi-Fi zayıf olabilir).";
  if (d.rtt > 250) return "Gecikme yüksek.";
  if (d.limit === "bandwidth") return "Yükleme hızın yayına yetmiyor; kalite düşürülüyor.";
  if (d.limit === "cpu") return "İşlemci yetmiyor; kalite düşürülüyor.";
  return "";
}
function netPopRender() {
  const pop = $("netPop"); if (!pop) return;
  const rows = [...(S.diag || new Map())].map(([id, d]) => {
    const name = S.roster.find((p) => p.id === id)?.name || "?", g = KamiRoom.grade(d), h = netHint(d);
    const proto = d.path === "relay" ? ` · ${(d.relayProto || d.proto || "").toUpperCase()}` : "";
    return `<div class="np-row ${g}"><i></i><b>${esc(name)}</b><span>${esc(PATH_TR[d.path] || d.path)}${esc(proto)}</span>` +
      `<small>${d.rtt} ms · kayıp %${d.lossPct} · jitter ${d.jitter} ms${d.outKbps ? ` · yükleme ${Math.round(d.outKbps / 100) / 10} Mbps` : ""}</small>${h ? `<em>${esc(h)}</em>` : ""}</div>`;
  });
  pop.querySelector(".np-list").innerHTML = rows.join("") || `<p class="np-empty">Odada başka kimse yok.</p>`;
  pop.querySelector(".np-turn").textContent = S.core?.hasTurn() ? "TURN aktarma sunucusu: hazır" : "TURN aktarma sunucusu: yok (doğrudan bağlanamayanlar giremez)"
  pop.querySelector(".np-turn").textContent += S.core?.sigPath?.() === "ws" ? " · Sinyal: anlık kanal" : " · Sinyal: yoklama (yedek yol)";   // O2
}
function netReport() {
  const o = { t: new Date().toISOString(), ua: navigator.userAgent, turn: !!S.core?.hasTurn(), relayOnly: !!PREF.relayOnly,
    peers: [...(S.diag || new Map())].map(([id, d]) => ({ name: S.roster.find((p) => p.id === id)?.name || "?", ...d })), test: S.lastNetTest || null };
  return JSON.stringify(o, null, 1);
}
async function runNetTest(box) {
  box.hidden = false; box.innerHTML = `<p>Test ediliyor… (10-20 sn)</p>`;
  let ice = S.core?.ice?.length ? S.core.ice : [];
  let locked = false;
  if (!ice.length) {
    try {
      const k = S.key || (await roomKey().catch(() => ""));   // O1b O7: ev sahibi sifresiz odasina anahtarla erisir
      const res = await fetch(BASE + "ice", { cache: "no-store", credentials: "same-origin", headers: k ? { "X-Kami-Key": k } : {} });
      locked = res.status === 401;
      ice = locked ? [] : (await res.json()).iceServers || [];
    } catch { ice = []; }
  }
  if (locked) { box.innerHTML = `<p>Oda şifreli: TURN testi için önce şifreyle odaya gir, sonra üstteki bağlantı göstergesinden testi çalıştır.</p>`; return; }
  const r = await KamiRoom.netTest(ice);
  S.lastNetTest = r;
  const ok = (b) => (b ? `<b class="ok">✓</b>` : `<b class="bad">✕</b>`);
  const natTr = { symmetric: "Simetrik NAT (doğrudan bağlantı zor, TURN gerekir)", cone: "Normal NAT (doğrudan bağlanabilir)", "cone?": "Muhtemelen normal NAT", "?": "Belirlenemedi" };
  const turnRows = r.turn.length ? r.turn.map((t) => `<li>${ok(t.ok)} TURN ${t.kind} · port ${esc((t.url.match(/:(\d+)(?:\?|$)/) || [])[1] || "?")}</li>`).join("") : `<li>${ok(false)} TURN adresi yok</li>`;
  const anyTurn = r.turn.some((t) => t.ok);
  const verdict = !r.udp && !anyTurn ? "UDP kapalı ve TURN'e ulaşılamıyor: bu ağdan sesli bağlantı kurulamaz (mobil veriyle dene)."
    : !r.udp ? "UDP kapalı: ses TURN üzerinden (TCP/TLS) gidecek." : r.nat === "symmetric" && !anyTurn ? "Simetrik NAT ve TURN yok: bazı kişilere bağlanamayabilirsin." : "Bağlantın odaya uygun görünüyor.";
  box.innerHTML = `<ul><li>${ok(r.udp)} UDP (doğrudan ses)</li><li>${ok(r.nat !== "symmetric")} ${esc(natTr[r.nat] || r.nat)}</li>${turnRows}</ul><p>${esc(verdict)}</p>`;
}
function netPop() {
  $("volPop")?.remove();   // iki panel ust uste binmesin
  let pop = $("netPop");
  if (pop) { pop.remove(); return; }
  pop = document.createElement("div"); pop.id = "netPop"; pop.className = "rm-netpop";
  pop.innerHTML = `<div class="np-head"><b>Bağlantı</b><small class="np-turn"></small></div><div class="np-list"></div>` +
    `<div class="np-act"><button type="button" class="np-test">Bağlantıyı test et</button><button type="button" class="np-copy">Rapor kopyala</button></div><div class="rm-nettest" hidden></div>`;
  pop.addEventListener("click", (e) => e.stopPropagation());
  pop.querySelector(".np-test").onclick = () => runNetTest(pop.querySelector(".rm-nettest"));
  pop.querySelector(".np-copy").onclick = () => { const t = netReport(); navigator.clipboard?.writeText(t).catch(() => window.pywebview?.api?.copy_text?.(t)); toast("Bağlantı raporu kopyalandı"); };
  document.body.appendChild(pop);
  const a = $("rmNet").getBoundingClientRect();
  pop.style.top = (a.bottom + 8) + "px"; pop.style.left = Math.max(8, Math.min(a.left - 140, innerWidth - 336)) + "px";
  netPopRender();
  setTimeout(() => document.addEventListener("click", function off() { pop.remove(); document.removeEventListener("click", off); }), 0);
}
function netDot(w) {
  const el = $("rmNet");
  if (!el) return;
  const pcs = [...(S.core?.peers.values() || [])], bad = pcs.some((P) => ["failed", "disconnected"].includes(P.pc.connectionState));
  el.className = "rm-net " + (bad ? "bad" : w || "ok");
}

// ---------------------------------------------------------------- sohbet
const REACTS = ["👍", "😂", "❤️", "😮", "😢", "🔥"];
let replyTo = 0;
function rxHtml(e) {
  const rx = e.rx || {};
  return Object.entries(rx).map(([em, names]) => `<button class="rx${names.includes(PREF.name) ? " mine" : ""}" data-rx="${esc(em)}" title="${esc(names.join(", "))}">${esc(em)} ${names.length}</button>`).join("");
}
function msgHtml(e) {
  const t = new Date(e.t * 1000);
  const who = esc((e.who || "").trim());
  const txt = esc((e.text || "").trim());
  return `${e.re ? `<div class="quote"><b>${esc((e.re.who || "").trim())}</b> ${esc((e.re.text || "").trim())}</div>` : ""}<b>${who}</b> ${txt}<time>${String(t.getHours()).padStart(2, "0")}:${String(t.getMinutes()).padStart(2, "0")}</time>` +
    (e.kind === "chat" ? `<span class="mact"><button data-ma="reply" title="Yanıtla">↩</button><button data-ma="react" title="Tepki">☺</button><button data-ma="pin" title="${e.pin ? "Sabitlemeyi kaldır" : "Sabitle"}">📌</button></span><div class="rxs">${rxHtml(e)}</div>` : "");
}
const EV = new Map();   // n -> olay (tepki/sabitleme guncellemeleri icin)
function renderPins() {
  const pins = [...EV.values()].filter((e) => e.pin);
  const box = $("pins"); box.hidden = !pins.length;
  box.innerHTML = pins.slice(-3).map((e) => `<div data-goto="${e.n}">📌 <b>${esc(e.who)}</b> ${esc(e.text.slice(0, 80))}</div>`).join("");
}
function onEvents(evs) {
  const box = $("msgs");
  for (const e of evs) {
    if (e.kind === "upd") {   // tepki / sabitleme
      const tgt = EV.get(e.target); if (!tgt) continue;
      tgt.rx = e.rx; tgt.pin = e.pin;
      const el = box.querySelector(`.msg[data-n="${e.target}"]`); if (el) el.innerHTML = msgHtml(tgt);
      renderPins();
      continue;
    }
    if (e.kind === "stage_rx") {
      if (!box.querySelector(`.msg[data-n="${e.n}"]`)) { EV.set(e.n, e); spawnStageRx(e.text, e.who); }
      continue;
    }
    if (box.querySelector(`.msg[data-n="${e.n}"]`)) continue;
    EV.set(e.n, e);
    const el = document.createElement("div");
    const me = e.who === PREF.name && e.kind !== "sys";
    el.className = "msg" + (e.kind === "sys" ? " sys" : "") + (me ? " me" : "");
    el.dataset.n = e.n;
    el.innerHTML = msgHtml(e);
    box.appendChild(el);
    if ($("room").classList.contains("nochat") && e.kind !== "sys" && !me) { $("rmUnread").hidden = false; toast(`${e.who}: ${e.text}`); }
  }
  renderPins(); filterChat();
  box.scrollTop = box.scrollHeight;
}
function filterChat() {
  const q = ($("chatQ")?.value || "").toLocaleLowerCase("tr").trim();
  for (const el of $("msgs").children) el.hidden = !!q && !el.textContent.toLocaleLowerCase("tr").includes(q);
}
$("chatQ").oninput = filterChat;
$("msgs").addEventListener("click", (ev) => {
  const el = ev.target.closest(".msg[data-n]"); if (!el || !S.core) return;
  const n = +el.dataset.n, e = EV.get(n);
  const rx = ev.target.closest("[data-rx]"); if (rx) { S.core.react(n, rx.dataset.rx); return; }
  const a = ev.target.closest("[data-ma]")?.dataset.ma;
  if (!a) { for (const o of $("msgs").querySelectorAll(".msg.act")) if (o !== el) o.classList.remove("act"); el.classList.toggle("act"); return; }   // dokunmatik: eylemleri goster
  if (!e) return;
  if (a === "reply") { replyTo = n; $("replyTxt").textContent = `↩ ${e.who}: ${e.text.slice(0, 70)}`; $("replyBar").hidden = false; $("msg").focus(); }
  if (a === "pin") S.core.pin(n, !e.pin);
  if (a === "react") {
    document.querySelector(".rx-pick")?.remove();
    const p = document.createElement("div"); p.className = "rx-pick";
    p.innerHTML = REACTS.map((x) => `<button data-pick="${x}">${x}</button>`).join("");
    p.onclick = (k) => { const b = k.target.closest("[data-pick]"); if (b) S.core.react(n, b.dataset.pick); p.remove(); };
    el.appendChild(p); setTimeout(() => document.addEventListener("click", () => p.remove(), { once: true }), 0);
  }
});
$("pins").onclick = (ev) => { const g = ev.target.closest("[data-goto]"); if (g) $("msgs").querySelector(`.msg[data-n="${g.dataset.goto}"]`)?.scrollIntoView({ block: "center" }); };
$("replyX").onclick = () => { replyTo = 0; $("replyBar").hidden = true; };
$("fileIn").onchange = (e) => { [...e.target.files].forEach(sendFile); e.target.value = ""; };
$("msg").addEventListener("paste", (e) => { const fs = [...(e.clipboardData?.files || [])]; if (fs.length) { e.preventDefault(); fs.forEach(sendFile); } });
document.addEventListener("paste", (e) => { if (e.target.closest?.("input,textarea") || !S.core) return; const fs = [...(e.clipboardData?.files || [])]; if (fs.length) { e.preventDefault(); fs.forEach(sendFile); } });
$("chat").addEventListener("dragover", (e) => { if (e.dataTransfer?.types?.includes("Files")) { e.preventDefault(); $("chat").classList.add("drop"); } });
$("chat").addEventListener("dragleave", () => $("chat").classList.remove("drop"));
$("chat").addEventListener("drop", (e) => { e.preventDefault(); $("chat").classList.remove("drop"); [...(e.dataTransfer?.files || [])].forEach(sendFile); });
$("send").onsubmit = (e) => { e.preventDefault(); const t = $("msg").value.trim(); if (t) { S.core.chat(t, replyTo); $("msg").value = ""; replyTo = 0; $("replyBar").hidden = true; } };
$("rmChatBtn").onclick = () => { const c = $("room").classList.toggle("nochat"); PREF.chatOpen = !c; save(); $("rmUnread").hidden = true; setTimeout(layout, 50); };

// ---------------------------------------------------------------- ayarlar
function setupSettings() {
  $("bSet").onclick = (e) => { e.stopPropagation(); $("set").hidden = !$("set").hidden; if (!$("set").hidden) listMics($("sMic")); };
  document.addEventListener("click", (e) => { if (!e.target.closest("#set") && !e.target.closest("#bSet")) $("set").hidden = true; });
  $("sNs").value = PREF.ns || "rnnoise";
  $("sRelay").checked = !!PREF.relayOnly;
  $("sRelay").onchange = (e) => { PREF.relayOnly = e.target.checked; save(); toast("Odaya yeniden girince geçerli olur"); };
  $("sMicHi").checked = !!PREF.micHi;
  $("sMicHi").onchange = (e) => { PREF.micHi = e.target.checked; save(); S.core?.setMicHiFi(PREF.micHi); };
  if ($("sGate")) {
    $("sGate").value = PREF.gate || "med";
    $("sGate").onchange = async (e) => { PREF.gate = e.target.value; save(); try { await buildMic(); } catch { toast("Mikrofon açılamadı"); } };
  }
  $("sMode").value = S.ptt ? "ptt" : "vad";
  $("sPtt").textContent = PREF.pttKey || "KeyV";
  $("sPttRow").hidden = !S.ptt;
  $("sQ").value = PREF.q || "auto";
  $("sShareQ").value = PREF.shareQ || "";
  $("sShareQ").onchange = (e) => { PREF.shareQ = e.target.value; save(); if (S.share) toast("Yeni kalite bir sonraki paylaşımda geçerli."); };
  $("sSbVol").value = PREF.sbVol ?? 0.6;
  $("sSbVol").oninput = (e) => { PREF.sbVol = +e.target.value; save(); };
  $("sTest").onclick = audioTest;
  $("sMic").onchange = async (e) => { PREF.mic = e.target.value; save(); try { await buildMic(); } catch { toast("Mikrofon açılamadı"); } };
  $("sNs").onchange = async (e) => { PREF.ns = e.target.value; save(); try { await buildMic(); } catch { toast("Mikrofon açılamadı"); } };
  if (!$("sVfx")) {   // ses efekti secimi (gurultu engelleme ayarinin hemen altina)
    const row = $("sNs").closest("label") || $("sNs").parentElement;
    const l = document.createElement("label"); l.className = row?.className || "";
    l.innerHTML = `<span>Ses efekti</span><select id="sVfx"><option value="none">Doğal (efekt yok)</option><option value="radyo">Radyo</option><option value="telefon">Telefon</option><option value="robot">Robot</option><option value="salon">Salon yankısı</option><option value="magara">Mağara yankısı</option></select>`;
    row?.after(l);
    $("sVfx").value = PREF.vfx || "none";
    $("sVfx").onchange = async (e) => { PREF.vfx = e.target.value; save(); try { await buildMic(); toast(e.target.value === "none" ? "Ses efekti kapalı" : "Ses efekti açık (herkes böyle duyar)"); } catch { toast("Mikrofon açılamadı"); } };
  }
  $("sMode").onchange = (e) => { S.ptt = e.target.value === "ptt"; PREF.mode = e.target.value; save(); $("sPttRow").hidden = !S.ptt; applyMicState(); };
  $("sPtt").onclick = () => { S.capture = true; $("sPtt").textContent = "Bir tuşa bas…"; };
  $("sQ").onchange = (e) => { PREF.q = e.target.value; save(); for (const T of S.tiles.values()) if (T.pid !== "me") { const q = T.el.querySelector(".q"); if (q) { q.value = e.target.value; q.onchange(); } } };
}

// ---------------------------------------------------------------- Kami penceresi (ev sahibi)
async function kamiStatus() {
  const api = window.pywebview?.api;
  if (!api?.room_status) return null;
  try { const s = await api.room_status(); return { ...s, host: s.on && s.local && BASE.startsWith(s.local) }; } catch { return null; }
}
async function kamiInvite() {
  const s = await kamiStatus(); if (!s?.host) return;
  $("rmInvite").hidden = false;
  const tick = async () => {
    const st = await kamiStatus(); if (!st) return;
    $("rmUrl").value = st.url || (st.tunnel === "installing" ? "Cloudflare aracı indiriliyor…" : st.tunnel === "error" ? "Tünel açılamadı: " + st.error : "Davet bağlantısı hazırlanıyor…");
    $("sTurn").textContent = st.turn ? "Cloudflare TURN açık: her ağda bağlanır." : "TURN anahtarı yok: bazı mobil hatlarda bağlantı kurulamayabilir (Kami Ayarlar > Kami Oda).";
    // sabit adres birkac saniye sonra (bazen yeniden denemeyle) gelir: gecici trycloudflare linkinde takili kalma
    if (!st.url || !st.stable) setTimeout(tick, st.url ? 4000 : 1500);
  };
  tick();
  $("rmCopy").onclick = () => { const u = $("rmUrl").value; if (!u.startsWith("http")) return; navigator.clipboard?.writeText(u).catch(() => window.pywebview.api.copy_text(u)); $("rmCopy").textContent = "Kopyalandı"; setTimeout(() => ($("rmCopy").textContent = "Kopyala"), 1500); };
}

// ---------------------------------------------------------------- yardimcilar (dogrudan kanal)
const userPeers = () => [...(S.core?.peers.keys() || [])].filter((id) => S.roster.find((p) => p.id === id)?.kind === "user");
const myColor = () => color(S.core?.id || "x")[1];

// ---------------------------------------------------------------- ekran ustune cizim / lazer
// Koordinatlar videonun goruntu alanina gore 0..1; herkes (paylasan dahil) ayni ekran karosunda gorur.
const DRAW_HOLD = 3500, DRAW_FADE = 900, LASER_HOLD = 1400;
function vRect(T) {
  const W = T.el.clientWidth, H = T.el.clientHeight, vw = T.video.videoWidth || 16, vh = T.video.videoHeight || 9;
  const k = Math.min(W / vw, H / vh), w = vw * k, h = vh * k;
  return { x: (W - w) / 2, y: (H - h) / 2, w, h };
}
function setupDraw(T) {
  const el = T.el;
  el.insertAdjacentHTML("beforeend", `<canvas class="draw"></canvas><div class="vt-draw" hidden>
    <button data-t="p" title="Kalem">✎</button><button data-t="a" title="Ok">➚</button><button data-t="l" title="Lazer">●</button>
    <button data-t="x" title="Çizimlerimi sil">⌫</button><button data-t="" title="Kapat">✕</button></div>`);
  T.cv = el.querySelector("canvas.draw");
  const bar = el.querySelector(".vt-draw");
  const setTool = (t) => {
    T.tool = t; el.classList.toggle("drawing", !!t); bar.hidden = !t;
    bar.querySelectorAll("[data-t]").forEach((b) => b.classList.toggle("act", b.dataset.t === t && !!t));
    el.querySelector(".pen").classList.toggle("act", !!t);
  };
  el.querySelector(".pen").onclick = (e) => { e.stopPropagation(); setTool(T.tool ? "" : "p"); };
  bar.onclick = (e) => {
    e.stopPropagation(); const t = e.target.closest("[data-t]")?.dataset.t; if (t === undefined) return;
    if (t === "x") { drawSend(T, { t: "x" }); return; }
    setTool(t);
  };
  const cv = T.cv; let cur = null, lastSend = 0, buf = [];
  const pt = (e) => { const r = cv.getBoundingClientRect(), R = vRect(T); return [Math.round(((e.clientX - r.left - R.x) / R.w) * 1e4) / 1e4, Math.round(((e.clientY - r.top - R.y) / R.h) * 1e4) / 1e4]; };
  const flush = (end) => {
    if (!cur) return;
    if (cur.t === "p" && (buf.length || end)) { drawSend(T, { t: "p", id: cur.id, p: buf, e: end ? 1 : 0 }); buf = []; }
    if (cur.t === "a") drawSend(T, { t: "a", id: cur.id, p: cur.p, e: end ? 1 : 0 });
    lastSend = Date.now();
  };
  cv.addEventListener("click", (e) => e.stopPropagation());
  cv.addEventListener("pointerdown", (e) => {
    if (!T.tool) return;
    e.preventDefault(); e.stopPropagation(); cv.setPointerCapture?.(e.pointerId);
    const [x, y] = pt(e);
    if (T.tool === "l") { drawSend(T, { t: "l", x, y }); cur = { t: "l" }; return; }
    cur = { t: T.tool, id: Math.random().toString(36).slice(2, 8), p: T.tool === "a" ? [x, y, x, y] : [] };
    if (cur.t === "p") buf.push(x, y);
    flush(false);
  });
  cv.addEventListener("pointermove", (e) => {
    if (!T.tool) return;
    const [x, y] = pt(e);
    if (T.tool === "l") { if ((cur || e.pointerType === "mouse") && Date.now() - lastSend > 33) { drawSend(T, { t: "l", x, y }); lastSend = Date.now(); } return; }
    if (!cur) return;
    if (cur.t === "p") buf.push(x, y); else { cur.p[2] = x; cur.p[3] = y; }
    if (Date.now() - lastSend > 40) flush(false);
  });
  const up = () => { if (cur && cur.t !== "l") flush(true); cur = null; };
  cv.addEventListener("pointerup", up); cv.addEventListener("pointercancel", up);
}
function drawSend(T, m) {
  const msg = { k: "draw", o: T.owner, v: T.sid, c: myColor(), ...m };
  drawApply(T, S.core.id, msg);
  for (const id of userPeers()) S.core.sendDirect(id, msg);
}
function drawIn(from, m) {
  const T = S.tiles.get((m.o === S.core?.id ? "me" : m.o) + ":" + m.v);
  if (T?.cv) drawApply(T, from, m);
}
function drawApply(T, from, m) {
  const now = Date.now();
  if (m.t === "x") { for (const k of [...T.strokes.keys()]) if (k.startsWith(from + ":")) T.strokes.delete(k); }
  else if (m.t === "l") T.lasers.set(from, { x: m.x, y: m.y, c: m.c, at: now });
  else {
    const k = from + ":" + m.id; let s = T.strokes.get(k);
    if (!s) { s = { t: m.t, c: m.c, p: [] }; T.strokes.set(k, s); }
    if (m.t === "p") s.p.push(...(m.p || [])); else s.p = m.p || s.p;
    s.at = now; s.done = !!m.e;
  }
  if (!T.raf) T.raf = requestAnimationFrame(() => drawFrame(T));
}
function drawFrame(T) {
  T.raf = 0;
  if (T.dead) return;
  const cv = T.cv, dpr = window.devicePixelRatio || 1, W = T.el.clientWidth, H = T.el.clientHeight;
  if (cv.width !== Math.round(W * dpr) || cv.height !== Math.round(H * dpr)) { cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); }
  const g = cv.getContext("2d"); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H);
  const R = vRect(T), X = (x) => R.x + x * R.w, Y = (y) => R.y + y * R.h, now = Date.now();
  g.lineCap = "round"; g.lineJoin = "round";
  for (const [k, s] of T.strokes) {
    const age = s.done ? now - s.at : 0;
    if (age > DRAW_HOLD + DRAW_FADE) { T.strokes.delete(k); continue; }
    g.globalAlpha = age > DRAW_HOLD ? 1 - (age - DRAW_HOLD) / DRAW_FADE : 1;
    g.strokeStyle = s.c; g.fillStyle = s.c; g.lineWidth = Math.max(3, R.w / 320);
    g.shadowColor = "rgba(0,0,0,.6)"; g.shadowBlur = 4;
    if (s.t === "p" && s.p.length >= 2) {
      g.beginPath(); g.moveTo(X(s.p[0]), Y(s.p[1]));
      for (let i = 2; i < s.p.length; i += 2) g.lineTo(X(s.p[i]), Y(s.p[i + 1]));
      if (s.p.length === 2) g.lineTo(X(s.p[0]) + 0.1, Y(s.p[1]));
      g.stroke();
    } else if (s.t === "a" && s.p.length === 4) {
      const x0 = X(s.p[0]), y0 = Y(s.p[1]), x1 = X(s.p[2]), y1 = Y(s.p[3]), a = Math.atan2(y1 - y0, x1 - x0), L = g.lineWidth * 5;
      g.beginPath(); g.moveTo(x0, y0); g.lineTo(x1, y1); g.stroke();
      g.beginPath(); g.moveTo(x1, y1); g.lineTo(x1 - L * Math.cos(a - 0.45), y1 - L * Math.sin(a - 0.45));
      g.lineTo(x1 - L * Math.cos(a + 0.45), y1 - L * Math.sin(a + 0.45)); g.closePath(); g.fill();
    }
  }
  g.shadowBlur = 0;
  for (const [who, l] of T.lasers) {
    const age = now - l.at; if (age > LASER_HOLD) { T.lasers.delete(who); continue; }
    g.globalAlpha = age > LASER_HOLD - 400 ? (LASER_HOLD - age) / 400 : 1;
    const x = X(l.x), y = Y(l.y);
    const rg = g.createRadialGradient(x, y, 0, x, y, 18); rg.addColorStop(0, l.c); rg.addColorStop(1, "transparent");
    g.fillStyle = rg; g.beginPath(); g.arc(x, y, 18, 0, 7); g.fill();
    g.fillStyle = "#fff"; g.beginPath(); g.arc(x, y, 4, 0, 7); g.fill();
    g.font = "600 12px system-ui"; g.fillStyle = l.c; g.fillText(nameOf(who === S.core.id ? "me" : who), x + 12, y - 10);
  }
  g.globalAlpha = 1;
  if (T.strokes.size || T.lasers.size) T.raf = requestAnimationFrame(() => drawFrame(T));
}

// ---------------------------------------------------------------- sohbette dosya / gorsel (dogrudan, sunucusuz)
const FILE_CHUNK = 16 * 1024, FILE_MAX = 300 * 1024 * 1024;
const RX = new Map();   // from:fid -> {name,size,mime,got,parts,el}
const fmtB = (n) => n < 1024 ? n + " B" : n < 1048576 ? (n / 1024).toFixed(0) + " KB" : (n / 1048576).toFixed(1) + " MB";
function chatEl(who, me) {
  const el = document.createElement("div"); el.className = "msg file" + (me ? " me" : "");
  const t = new Date();
  el.innerHTML = `<b>${esc(who)}</b><span class="fbody"></span><time>${String(t.getHours()).padStart(2, "0")}:${String(t.getMinutes()).padStart(2, "0")}</time>`;
  $("msgs").appendChild(el); $("msgs").scrollTop = $("msgs").scrollHeight;
  return el;
}
// Sohbet dosyalari ASLA sayfadan uzaklastirmaz: eskiden <a target=_blank download> vardi; iPhone/WebView'da tiklayinca
// oda sayfasi blob adresine gidiyor, baglanti kopuyor ve kisi odadan dusuyordu (23.11 canli bulgu: Ilayda foto tikladi -> atildi).
async function saveBlob(blob, name) {
  try {
    const f = new File([blob], name, { type: blob.type || "application/octet-stream" });
    if (IOS && navigator.canShare?.({ files: [f] })) { await navigator.share({ files: [f] }); return; }
  } catch (e) { if (e?.name === "AbortError") return; }
  const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = name; a.rel = "noopener";
  document.body.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 60000);
}
function imgViewer(url, name, blob) {
  document.querySelector(".rm-lb")?.remove();
  const lb = document.createElement("div"); lb.className = "rm-lb";
  lb.style.cssText = "position:fixed;inset:0;z-index:9999;background:rgba(5,3,10,.92);display:flex;flex-direction:column;align-items:center;justify-content:center;gap:12px;padding:16px;animation:rmLb .18s ease-out";
  lb.innerHTML = `<img src="${url}" alt="${esc(name)}" style="max-width:100%;max-height:calc(100% - 70px);object-fit:contain;border-radius:10px;box-shadow:0 20px 60px rgba(0,0,0,.6)"><div style="display:flex;gap:8px"><button type="button" data-a="save" style="padding:9px 16px;border:0;border-radius:9px;background:#7C3AED;color:#fff;font-weight:700;cursor:pointer">Kaydet</button><button type="button" data-a="x" style="padding:9px 16px;border:1px solid rgba(255,255,255,.18);border-radius:9px;background:transparent;color:#ddd;cursor:pointer">Kapat</button></div>`;
  lb.onclick = (e) => {
    const a = e.target.closest?.("[data-a]")?.dataset.a;
    if (a === "save") { e.stopPropagation(); saveBlob(blob, name); return; }
    if (a === "x" || e.target === lb) lb.remove();
  };
  document.addEventListener("keydown", function k(e) { if (e.key === "Escape") { lb.remove(); document.removeEventListener("keydown", k); } });
  document.body.appendChild(lb);
}
if (!document.getElementById("rmLbCss")) { const st = document.createElement("style"); st.id = "rmLbCss"; st.textContent = "@keyframes rmLb{from{opacity:0;transform:scale(.97)}to{opacity:1;transform:none}}"; document.head.appendChild(st); }
function fileShow(el, name, mime, blob, size) {
  const url = URL.createObjectURL(blob), body = el.querySelector(".fbody");
  const dl = `<button type="button" class="fdl" data-save>⬇ ${esc(name)} <small>${fmtB(size)}</small></button>`;
  if (/^image\//.test(mime)) {
    body.innerHTML = `<img src="${url}" alt="${esc(name)}" style="cursor:zoom-in">`;
    const im = body.querySelector("img");
    im.onload = () => ($("msgs").scrollTop = $("msgs").scrollHeight);
    im.onclick = (e) => { e.preventDefault(); imgViewer(url, name, blob); };
  } else if (/^video\//.test(mime)) body.innerHTML = `<video src="${url}" controls playsinline></video>${dl}`;
  else if (/^audio\//.test(mime)) body.innerHTML = `<audio src="${url}" controls></audio>${dl}`;
  else body.innerHTML = dl;
  body.querySelector("[data-save]")?.addEventListener("click", (e) => { e.preventDefault(); saveBlob(blob, name); });
}
function fileProg(el, name, got, size) {
  el.querySelector(".fbody").innerHTML = `<span class="fprog">${esc(name)} <small>${fmtB(got)} / ${fmtB(size)}</small><i style="width:${size ? Math.round(got / size * 100) : 0}%"></i></span>`;
}
async function sendFile(f) {
  if (!S.core || !f) return;
  if (f.size > FILE_MAX) { toast(`Dosya çok büyük (en fazla ${fmtB(FILE_MAX)}).`); return; }
  const name = f.name && f.name !== "image.png" ? f.name : `gorsel-${Date.now().toString(36)}.${(f.type.split("/")[1] || "bin").replace("jpeg", "jpg")}`;
  const to = userPeers().filter((id) => S.core.direct(id));
  const miss = userPeers().filter((id) => !S.core.direct(id));
  if (miss.length) toast(`${miss.map(nameOf).join(", ")} ile doğrudan bağlantı yok; dosya ona gitmiyor.`);
  const el = chatEl(PREF.name || "Ben", true);
  if (!to.length) { fileShow(el, name, f.type, f, f.size); if (!miss.length) toast("Odada dosya gönderilecek kimse yok."); return; }
  const fid = (Math.random() * 0xffffffff) >>> 0;
  const head = { k: "file", f: fid, n: name, s: f.size, m: f.type || "application/octet-stream" };
  for (const id of to) S.core.sendDirect(id, head);
  try {
    let lastUi = 0;
    for (let o = 0; o < f.size; o += FILE_CHUNK) {
      const data = new Uint8Array(await f.slice(o, o + FILE_CHUNK).arrayBuffer());
      const pkt = new Uint8Array(4 + data.length); new DataView(pkt.buffer).setUint32(0, fid); pkt.set(data, 4);
      for (const id of to) { try { await S.core.sendBin(id, pkt.buffer); } catch { /* o kisi ayrildi */ } }
      if (Date.now() - lastUi > 200) { fileProg(el, name, o + data.length, f.size); lastUi = Date.now(); }
    }
    fileShow(el, name, head.m, f, f.size);
  } catch (e) { el.querySelector(".fbody").textContent = "Gönderilemedi: " + e.message; }
}
function fileIn(from, m) {
  if (!(m.s >= 0) || m.s > FILE_MAX) return;
  const el = chatEl(nameOf(from), false);
  const R = { name: String(m.n || "dosya").slice(0, 200), size: m.s, mime: String(m.m || ""), got: 0, parts: [], el, ui: 0 };
  RX.set(from + ":" + m.f, R);
  if (!m.s) fileDone(from + ":" + m.f, R); else fileProg(el, R.name, 0, R.size);
  if ($("room").classList.contains("nochat")) { $("rmUnread").hidden = false; toast(`${nameOf(from)} bir dosya gönderiyor: ${R.name}`); }
}
function onBin(from, buf) {
  if (buf.byteLength < 4) return;
  const fid = new DataView(buf).getUint32(0), key = from + ":" + fid, R = RX.get(key); if (!R) return;
  R.parts.push(buf.slice(4)); R.got += buf.byteLength - 4;
  if (R.got >= R.size) fileDone(key, R);
  else if (Date.now() - R.ui > 200) { fileProg(R.el, R.name, R.got, R.size); R.ui = Date.now(); }
}
function fileDone(key, R) {
  RX.delete(key);
  fileShow(R.el, R.name, R.mime, new Blob(R.parts, { type: R.mime }), R.size);
  $("msgs").scrollTop = $("msgs").scrollHeight;
}
function dropRx(pid) {
  for (const [k, R] of [...RX]) if (k.startsWith(pid + ":")) { RX.delete(k); R.el.querySelector(".fbody").textContent = `${R.name}: aktarım yarıda kaldı`; }
}

// ---------------------------------------------------------------- PiP / arka plan modu (iPhone Safari icin)
// Oda tek bir videoya toplanir: varsa ekran/kamera goruntusu, yoksa konusanlari gosteren bir kart; tum uzak sesler
// bu videoya karisir. Safari'den cikinca PiP oynamaya devam ettigi icin ses kesilmez.
function pipCanvasTrack() {
  if (PIP.ct && PIP.ct.readyState === "live") return PIP.ct;
  PIP.cv = document.createElement("canvas"); PIP.cv.width = 640; PIP.cv.height = 360;
  pipDraw();
  PIP.ct = PIP.cv.captureStream(4).getVideoTracks()[0];
  return PIP.ct;
}
function pipDraw() {
  const c = PIP.cv; if (!c) return;
  const g = c.getContext("2d");
  g.fillStyle = "#07060B"; g.fillRect(0, 0, 640, 360);
  g.textAlign = "center"; g.fillStyle = "#C4B5FD"; g.font = "700 28px system-ui, sans-serif"; g.fillText("KAMI ODA", 320, 62);
  const users = S.roster.filter((p) => p.kind === "user").slice(0, 6), n = users.length;
  users.forEach((p, i) => {
    const x = 640 * (i + 1) / (n + 1), y = 185, talk = document.querySelector(`.tk[data-id="${p.id}"]`)?.classList.contains("talk"), [c1, c2] = color(p.id);
    if (talk) { g.beginPath(); g.arc(x, y, 54, 0, 7); g.fillStyle = "#2EE6A6"; g.fill(); }
    g.beginPath(); g.arc(x, y, 46, 0, 7); g.fillStyle = talk ? c2 : c1; g.fill();
    g.fillStyle = "#fff"; g.font = "700 36px system-ui, sans-serif"; g.fillText((p.name || "?").trim().charAt(0).toUpperCase(), x, y + 13);
    g.fillStyle = "#E9E4F5"; g.font = "500 17px system-ui, sans-serif"; g.fillText((p.name || "").slice(0, 12), x, y + 84);
  });
  if (S.muted || S.deaf) { g.fillStyle = "#FF8095"; g.font = "600 16px system-ui, sans-serif"; g.fillText(S.deaf ? "Sağırlaştırıldın" : "Mikrofonun kapalı", 320, 340); }
}
function pipVideoTrack() {
  const tiles = [...S.tiles.values()];
  const pick = tiles.find((t) => t.el.classList.contains("focus")) || tiles.find((t) => t.pid !== "me" && t.kind !== "cam") || tiles.find((t) => t.pid !== "me") || tiles[0];
  const tr = pick?.video.srcObject?.getVideoTracks()[0];
  return tr && tr.readyState === "live" ? tr : pipCanvasTrack();
}
function pipMix() {
  if (!S.ctx || S.ctx.state !== "running") return null;
  PIP.dest ||= S.ctx.createMediaStreamDestination();
  const want = new Map();
  for (const [k, a] of S.audios) if (a.srcObject) want.set("a" + k, { st: a.srcObject, vol: a.volume });
  for (const [k, T] of S.tiles) { const st = T.video.srcObject; if (T.pid !== "me" && st?.getAudioTracks().length) want.set("t" + k, { st, vol: T.userMuted ? 0 : T.video.volume }); }
  for (const [k, n] of PIP.nodes) if (!want.has(k)) { try { n.src.disconnect(); n.g.disconnect(); } catch { /* yok */ } PIP.nodes.delete(k); }
  for (const [k, w] of want) {
    let n = PIP.nodes.get(k);
    if (!n) { try { const src = S.ctx.createMediaStreamSource(w.st), g = S.ctx.createGain(); src.connect(g); g.connect(PIP.dest); n = { src, g }; PIP.nodes.set(k, n); } catch { continue; } }
    n.g.gain.value = w.vol;
  }
  return PIP.dest.stream.getAudioTracks()[0];
}
function pipTick() {
  if (!PIP.on) return;
  if (PIP.mixed) pipMix();
  const want = pipVideoTrack(), cur = PIP.st.getVideoTracks()[0];
  if (cur !== want) { if (cur) PIP.st.removeTrack(cur); PIP.st.addTrack(want); }
}
const pipActive = () => document.pictureInPictureElement === PIP.v || PIP.v?.webkitPresentationMode === "picture-in-picture";
async function pipEnter() {
  const v = PIP.v;
  try {
    if (v.requestPictureInPicture && document.pictureInPictureEnabled) await v.requestPictureInPicture();
    else if (v.webkitSupportsPresentationMode?.("picture-in-picture")) v.webkitSetPresentationMode("picture-in-picture");
    return true;
  } catch { return false; }
}
async function pipStart() {
  if (PIP.on) { if (!pipActive()) pipEnter(); return; }
  PIP.v = $("pipV");
  try { await S.ctx?.resume(); } catch { /* yok */ }
  const at = pipMix();
  PIP.mixed = !!at;
  PIP.st = new MediaStream([pipVideoTrack(), ...(at ? [at] : [])]);
  PIP.v.srcObject = PIP.st;
  PIP.on = true; applyMicState();
  $("pipBox").hidden = false; $("bPip").classList.add("act");
  try { await PIP.v.play(); } catch { /* dokunus bekliyor */ }
  PIP.t1 = setInterval(pipTick, 1000); PIP.t2 = setInterval(pipDraw, 300);
  if (!(await pipEnter())) toast("Küçük pencereye almak için kutudaki ⧉ düğmesine dokun; sonra Safari'den çıkabilirsin.");
  if (!PIP.mixed) toast("Ses karıştırıcı açılamadı; arka planda ses kesilebilir. Ekrana bir kez dokunup tekrar dene.");
}
function pipStop() {
  if (!PIP.on) return;
  if (document.pictureInPictureElement === PIP.v) document.exitPictureInPicture?.().catch(() => {});
  else if (PIP.v?.webkitPresentationMode === "picture-in-picture") PIP.v.webkitSetPresentationMode("inline");
  clearInterval(PIP.t1); clearInterval(PIP.t2);
  for (const n of PIP.nodes.values()) { try { n.src.disconnect(); n.g.disconnect(); } catch { /* yok */ } }
  PIP.nodes.clear();
  PIP.v.srcObject = null; PIP.on = false; PIP.mixed = false;
  $("pipBox").hidden = true; $("bPip").classList.remove("act");
  applyMicState();
}
function ensureMiniBar() {
  let bar = $("rmMiniBar");
  if (bar) return bar;
  bar = document.createElement("div");
  bar.id = "rmMiniBar";
  bar.className = "rm-minibar";
  bar.innerHTML = `<div class="rm-mdrag" title="Sürükleyerek taşı"><span class="rm-mdot"></span><b id="rmMiniTxt">Kami Oda · Mini-Ada</b></div>
    <button type="button" id="rmMiniMic" title="Mikrofon">🎙</button>
    <button type="button" id="rmMiniDeaf" title="Sağırlaştır">🎧</button>
    <button type="button" id="rmMiniExp" title="Odaya dön">⤢</button>
    <button type="button" id="rmMiniLeave" class="lv" title="Ayrıl">✕</button>`;
  document.body.appendChild(bar);
  let drag = null;
  bar.addEventListener("pointerdown", (e) => {
    if (e.target.closest("button")) return;
    drag = { x: e.screenX, y: e.screenY };
    bar.setPointerCapture?.(e.pointerId);
  });
  bar.addEventListener("pointermove", (e) => {
    if (!drag) return;
    const dx = Math.round(e.screenX - drag.x), dy = Math.round(e.screenY - drag.y);
    if (!dx && !dy) return;
    drag = { x: e.screenX, y: e.screenY };
    window.pywebview?.api?.room_mini_move?.(dx, dy);
  });
  bar.addEventListener("pointerup", () => { if (drag) window.pywebview?.api?.room_mini_snap?.(); drag = null; });
  bar.addEventListener("pointercancel", () => { drag = null; });
  $("rmMiniMic").onclick = () => $("bMic")?.click();
  $("rmMiniDeaf").onclick = () => $("bDeaf")?.click();
  $("rmMiniExp").onclick = () => roomToggleMini(false);
  $("rmMiniLeave").onclick = async () => { await roomToggleMini(false); $("bLeave")?.click(); };
  return bar;
}
function syncMiniBar() {
  const bar = $("rmMiniBar");
  if (!bar) return;
  const users = S.roster.filter((p) => p.kind === "user");
  $("rmMiniTxt").textContent = `Kami Oda · ${users.length || 1} kişi`;
  $("rmMiniMic")?.classList.toggle("x", !!S.muted);
  $("rmMiniDeaf")?.classList.toggle("x", !!S.deaf);
}
async function roomToggleMini(force) {
  const next = typeof force === "boolean" ? force : !S._roomMini;
  const api = window.pywebview?.api;
  if (!api?.room_mini_mode) return false;
  const hasVid = S.tiles.size > 0 || !!$("ytTile");
  ensureMiniBar();
  try {
    await api.room_mini_mode(next, hasVid);
    S._miniVid = hasVid;
    S._roomMini = next;
    document.body.classList.toggle("rm-mini", next);
    $("bPip")?.classList.toggle("act", next);
    syncMiniBar();
    setTimeout(() => layout?.(), 60);
    return true;
  } catch {
    toast("Mini-Ada değiştirilemedi");
    return false;
  }
}
setInterval(() => {
  if (!S._roomMini) return;
  syncMiniBar();
  // 23.11 cift kip: kamera/ekran paylasimi acilinca video kartina, kapaninca kompakt serite kendiliginden gec
  const hv = S.tiles.size > 0 || !!$("ytTile");
  if (hv !== S._miniVid) { S._miniVid = hv; window.pywebview?.api?.room_mini_resize?.(hv); setTimeout(() => layout?.(), 120); }
}, 600);
$("bPip").onclick = async () => {
  const api = window.pywebview?.api;
  if (api?.room_mini_mode) {
    await roomToggleMini(!S._roomMini);
    return;
  }
  if (api?.set_setting) {
    S._deskIsland = !S._deskIsland;
    try {
      await api.set_setting("room_island", true);
      await api.set_setting("mini_island", S._deskIsland);
      $("bPip").classList.toggle("act", S._deskIsland);
      toast(S._deskIsland ? "Masaüstü Mini-Ada açıldı" : "Masaüstü Mini-Ada kapatıldı");
    } catch { toast("Mini-Ada değiştirilemedi"); }
    return;
  }
  return PIP.on && pipActive() ? pipStop() : pipStart();
};
$("pipGo").onclick = (e) => { e.stopPropagation(); pipEnter(); };
$("pipX").onclick = (e) => { e.stopPropagation(); pipStop(); };

// ---------------------------------------------------------------- ses testi (islenmis mikrofonu 3 sn kaydet, geri cal)
async function audioTest() {
  const b = $("sTest");
  if (!S.mic) { toast("Mikrofon yok ya da izin verilmedi."); return; }
  if (!window.MediaRecorder) { toast("Bu tarayıcı kayıt desteklemiyor."); return; }
  b.disabled = true; b.textContent = "Konuş… (3)";
  const rec = new MediaRecorder(new MediaStream([S.mic])), parts = [];
  rec.ondataavailable = (e) => e.data.size && parts.push(e.data);
  rec.onstop = () => {
    const a = new Audio(URL.createObjectURL(new Blob(parts, { type: rec.mimeType || "audio/webm" })));
    b.textContent = "Dinleniyor…";
    a.onended = a.onerror = () => { b.disabled = false; b.textContent = "3 sn kaydet ve dinle"; URL.revokeObjectURL(a.src); };
    a.play().catch(() => a.onended());
  };
  rec.start();
  let n = 3; const t = setInterval(() => { n--; if (n > 0) b.textContent = `Konuş… (${n})`; else { clearInterval(t); rec.stop(); } }, 1000);
}

// ---------------------------------------------------------------- ses panosu (Kami'nin yerlesik meme/oyun efektleri)
const SB = { list: null, buf: new Map(), lastSend: 0, recv: new Map() };
async function sbLoad() {
  if (Array.isArray(SB.list) && SB.list.length) return SB.list;
  if (!S.core) return null;
  try {
    const res = await fetch(S.core.url("sb"), { cache: "no-store", credentials: "same-origin", headers: S.core._headers() });
    if (!res.ok) return null;
    const sounds = (await res.json()).sounds || [];
    if (sounds.length) SB.list = sounds;
    return sounds;
  } catch {
    return null;
  }
}
async function sbBuffer(id) {
  if (SB.buf.has(id)) return SB.buf.get(id);
  if (!S.core || !S.ctx) return null;
  const p = fetch(S.core.url("sb/" + encodeURIComponent(id)), { credentials: "same-origin", headers: S.core._headers() }).then((r) => (r.ok ? r.arrayBuffer() : Promise.reject(r.status)))
    .then((ab) => S.ctx.decodeAudioData(ab)).catch(() => { SB.buf.delete(id); return null; });
  SB.buf.set(id, p);
  return p;
}
async function sbPlay(id) {
  if (S.deaf || !S.core) return;
  if (!S.ctx) {
    fetch(S.core.url("sb/" + encodeURIComponent(id)), { credentials: "same-origin", headers: S.core._headers() })
      .then((r) => (r.ok ? r.blob() : Promise.reject(r.status)))
      .then((b) => { const a = new Audio(URL.createObjectURL(b)); a.volume = PREF.sbVol ?? 0.6; a.onended = () => URL.revokeObjectURL(a.src); return a.play(); })
      .catch(() => {});
    return;
  }
  try { await S.ctx.resume(); } catch { /* yok */ }
  const buf = await sbBuffer(id); if (!buf) return;
  const src = S.ctx.createBufferSource(), g = S.ctx.createGain();
  g.gain.value = PREF.sbVol ?? 0.6; src.buffer = buf; src.connect(g); g.connect(S.ctx.destination);
  (SB.playing ||= new Set()).add(src);
  src.onended = () => SB.playing.delete(src);
  src.start(0);
}
function sbToast(t) {
  let e = document.querySelector(".sb-toast");
  if (!e) { e = document.createElement("div"); e.className = "sb-toast"; document.body.appendChild(e); }
  e.textContent = t; e.hidden = false; clearTimeout(e._t); e._t = setTimeout(() => (e.hidden = true), 1800);
}
function sbSend(id) {
  const now = Date.now();
  if (now - SB.lastSend < 1200) return;          // kendi spamini da kes
  SB.lastSend = now;
  sbPlay(id);
  const m = { k: "sb", id };
  for (const pid of userPeers()) if (!S.core.sendDirect(pid, m)) S.core.send(pid, m);
}
function sbIn(from, m) {
  if ($("sbOff")?.checked || typeof m.id !== "string") return;
  const now = Date.now(), arr = (SB.recv.get(from) || []).filter((t) => now - t < 5000);
  if (arr.length >= 3) return;                  // kisi basi 5 sn'de en cok 3 ses
  arr.push(now); SB.recv.set(from, arr);
  const it = (SB.list || []).find((x) => x.id === m.id);
  sbToast(`${nameOf(from)}: ${it?.label || m.id}`);
  sbPlay(m.id);
}
async function sbRender() {
  const list = await sbLoad();
  if (!list) { $("sbList").innerHTML = `<p class="hint">Önce odaya bağlan.</p>`; return; }
  const q = ($("sbFind").value || "").toLowerCase();
  const groups = {};
  for (const x of list) if (!q || x.label.toLowerCase().includes(q)) (groups[x.cat] ||= []).push(x);
  $("sbList").innerHTML = Object.entries(groups).map(([c, xs]) => `<h4>${esc(c)}</h4><div class="g">${xs.map((x) => `<button data-sb="${esc(x.id)}">${esc(x.label)}</button>`).join("")}</div>`).join("")
    || `<p class="hint">Ses bulunamadı.</p>`;
}
$("bSb").onclick = async (e) => {
  e.stopPropagation();
  const p = $("sbPanel"); p.hidden = !p.hidden;
  if (!p.hidden) { await sbRender(); $("sbFind").focus(); }
};
$("sbFind").oninput = () => sbRender();
$("sbList").onclick = (e) => { const b = e.target.closest("[data-sb]"); if (b) { sbSend(b.dataset.sb); b.classList.add("cool"); setTimeout(() => b.classList.remove("cool"), 1200); } };
document.addEventListener("click", (e) => { if (!e.target.closest("#sbPanel") && !e.target.closest("#bSb")) $("sbPanel").hidden = true; });

// ---------------------------------------------------------------- Mini-Ada oda seridi (yalnizca ev sahibinin Kami penceresi)
let islandLast = "", islandAt = 0;
setInterval(async () => {
  const api = window.pywebview?.api;
  if (!S.isHost || !S.core?.alive || !api?.room_island_push) return;
  const people = S.roster.filter((p) => p.kind === "user").map((p) => ({
    name: p.id === S.core.id ? (PREF.name || "Ben") : p.name, me: p.id === S.core.id, muted: !!p.muted,
    talk: !!document.querySelector(`.tk[data-id="${p.id}"]`)?.classList.contains("talk") }));
  const st = { people, muted: S.muted, deaf: S.deaf }, js = JSON.stringify(st);
  if (js !== islandLast || Date.now() - islandAt > 3000) { islandLast = js; islandAt = Date.now(); try { await api.room_island_push(st); } catch { /* yok */ } }
  try {
    for (const c of (await api.room_island_poll()) || []) {
      if (c === "mute") setMuted(!S.muted);
      if (c === "deaf") setDeaf(!S.deaf);
      if (c === "leave") $("bLeave")?.click();
    }
  } catch { /* yok */ }
}, 600);

if (window.pywebview?.api) init(); else { let done = false; window.addEventListener("pywebviewready", () => { if (!done) { done = true; init(); } }); setTimeout(() => { if (!done) { done = true; init(); } }, 400); }


// ---------------------------------------------------------------- birlikte YouTube (herkes ayni anda; ekran paylasimi gerekmez)
const YT = { p: null, native: null, id: "", apply: 0, ready: null, lead: false, beat: null };
function ytId(u) {
  const m = String(u || "").match(/(?:youtu\.be\/|v=|\/shorts\/|\/embed\/|\/live\/)([\w-]{11})/) || String(u || "").match(/^([\w-]{11})$/);
  return m ? m[1] : "";
}
function ytApi() {
  if (window.YT?.Player) return Promise.resolve(true);
  if (YT.ready) return YT.ready;
  YT.ready = new Promise((ok) => {
    let done = false;
    const finish = (v) => { if (!done) { done = true; ok(v); } };
    window.onYouTubeIframeAPIReady = () => finish(true);
    const sc = document.createElement("script");
    sc.src = "https://www.youtube.com/iframe_api";
    sc.onerror = () => { YT.ready = null; finish(false); };
    document.head.appendChild(sc);
    setTimeout(() => { if (!window.YT?.Player) finish(false); }, 4500);
  });
  return YT.ready;
}
function ytCurTime() {
  try {
    if (YT.native) return Number(YT.native.currentTime) || 0;
    if (YT.p?.getCurrentTime) return Number(YT.p.getCurrentTime()) || 0;
  } catch {}
  return 0;
}
function ytIsPlaying() {
  try {
    if (YT.native) return !YT.native.paused && !YT.native.ended;
    if (YT.p?.getPlayerState) return YT.p.getPlayerState() === 1;
  } catch {}
  return false;
}
function ytStartBeat() {
  clearInterval(YT.beat);
  YT.beat = setInterval(() => {
    if (YT.lead && ytIsPlaying()) ytSend({ act: "beat", id: YT.id, t: ytCurTime(), playing: true });
  }, 2000);
}
async function ytFallbackDirect(id, t = 0, playing = true) {
  const fr = $("ytFrame");
  if (!fr || !id) return;
  try { YT.p?.destroy(); } catch {}
  YT.p = null; YT.native = null;
  const openApi = window.pywebview?.api?.player_open_url;
  if (!openApi) {
    fr.innerHTML = `<div style="height:100%;display:grid;place-items:center;padding:18px;text-align:center;color:#C9C0DC;font-size:13px"><div>Bu video embed kısıtlamalı görünüyor.<br><br><a href="https://www.youtube.com/watch?v=${esc(id)}" target="_blank" style="color:#2EE6A6">YouTube'da Aç ↗</a></div></div>`;
    return;
  }
  fr.innerHTML = `<div style="height:100%;display:grid;place-items:center;color:#C4B5FD;font-size:13px">⚡ Doğrudan akış hazırlanıyor…</div>`;
  const r = await openApi("https://www.youtube.com/watch?v=" + id).catch(() => null);
  const src = r?.stream_url || r?.url || r?.direct_url;
  if (!r?.ok || !src || !$("ytTile")) {
    fr.innerHTML = `<div style="height:100%;display:grid;place-items:center;padding:18px;text-align:center;color:#FF8095;font-size:13px">Akış başlatılamadı (${esc(r?.error || "embed/yt-dlp")}).</div>`;
    return;
  }
  fr.innerHTML = `<video id="ytNativeVid" controls playsinline preload="metadata" src="${esc(src)}"></video>`;
  const v = $("ytNativeVid");
  YT.native = v;
  const seekAndPlay = () => {
    YT.apply = Date.now();
    if (t > 0.3) try { v.currentTime = t; } catch {}
    if (playing) v.play().catch(() => {});
  };
  if (v.readyState >= 1) seekAndPlay();
  else v.addEventListener("loadedmetadata", seekAndPlay, { once: true });
  const pushState = (pl) => {
    if (Date.now() - YT.apply < 900) return;
    YT.lead = true;
    ytSend({ act: "state", id: YT.id, t: ytCurTime(), playing: pl });
    ytStartBeat();
  };
  v.addEventListener("play", () => pushState(true));
  v.addEventListener("pause", () => pushState(false));
  v.addEventListener("seeked", () => pushState(ytIsPlaying()));
}
async function ytOpen(id, t = 0, playing = true) {
  let tile = $("ytTile");
  if (!tile) {
    tile = document.createElement("div"); tile.id = "ytTile"; tile.className = "tile yt";
    tile.innerHTML = `<div id="ytFrame"></div><div class="yt-bar"><span>▶ Birlikte YouTube</span><div class="yt-acts"><button id="ytDirect" title="Embed açılmazsa yerel yt-dlp akışına geç">⚡ Doğrudan Akış</button><button id="ytClose" title="Herkes için kapat">✕</button></div></div>`;
    $("videos").prepend(tile);
    $("ytClose").onclick = () => { ytSend({ act: "close" }); ytClose(); };
    $("ytDirect").onclick = () => ytFallbackDirect(YT.id || id, ytCurTime(), true);
    layout?.();
    if (S._roomMini) window.pywebview?.api?.room_mini_mode?.(true, true);
  }
  if ((YT.p || YT.native) && YT.id === id) { ytSet(t, playing); return; }
  YT.id = id;
  if (YT.native) { return ytFallbackDirect(id, t, playing); }
  const okApi = await ytApi();
  if (!okApi || !window.YT?.Player) { return ytFallbackDirect(id, t, playing); }
  if (YT.p) { YT.apply = Date.now(); YT.p.loadVideoById({ videoId: id, startSeconds: t }); if (!playing) setTimeout(() => YT.p?.pauseVideo?.(), 600); return; }
  YT.p = new window.YT.Player("ytFrame", {
    videoId: id,
    playerVars: { autoplay: playing ? 1 : 0, start: Math.floor(t), playsinline: 1, rel: 0, enablejsapi: 1, origin: location.origin },
    events: {
      onStateChange: ytState,
      onError: () => ytFallbackDirect(YT.id || id, t, playing),
      onReady: () => { YT.apply = Date.now(); if (t) YT.p.seekTo(t, true); if (playing) YT.p.playVideo(); },
    },
  });
}
function ytClose() {
  try { YT.p?.destroy(); } catch { /* yok */ }
  try { YT.native?.pause(); if (YT.native) YT.native.src = ""; } catch { /* yok */ }
  YT.p = null; YT.native = null; YT.id = ""; clearInterval(YT.beat);
  $("ytTile")?.remove(); layout?.();
  if (S._roomMini) window.pywebview?.api?.room_mini_mode?.(true, S.tiles.size > 0);
}
function ytSend(m) { S.core?.broadcast({ k: "yt", ...m, at: Date.now() }); }
function ytState(ev) {
  if (Date.now() - YT.apply < 900) return;   // uzaktan gelen komutun yankisi
  const st = ev.data;   // 1 oynuyor, 2 durdu, 3 tamponda
  if (st !== 1 && st !== 2) return;
  YT.lead = true;
  ytSend({ act: "state", id: YT.id, t: ytCurTime(), playing: st === 1 });
  ytStartBeat();
}
function ytSet(t, playing) {
  if (YT.native) {
    YT.apply = Date.now();
    if (Math.abs((YT.native.currentTime || 0) - t) > 0.7) YT.native.currentTime = t;
    if (playing && YT.native.paused) YT.native.play().catch(() => {});
    if (!playing && !YT.native.paused) YT.native.pause();
    return;
  }
  if (!YT.p?.getCurrentTime) return;
  YT.apply = Date.now();
  if (Math.abs(YT.p.getCurrentTime() - t) > 0.6) YT.p.seekTo(t, true);
  if (playing && YT.p.getPlayerState() !== 1) YT.p.playVideo();
  if (!playing && YT.p.getPlayerState() === 1) YT.p.pauseVideo();
}
function ytIn(from, m) {
  if (m.act === "close") return ytClose();
  // O0: uzak esin gonderdigi id dogrulanmadan ev sahibinin yt-dlp'sine gidiyordu -> yalniz gecerli 11 karakterlik video kimligi
  if (m.id != null && !/^[\w-]{11}$/.test(String(m.id))) return;
  if (m.act === "req") { if ((YT.p || YT.native) && YT.id) S.core.send(from, { k: "yt", act: "state", id: YT.id, t: ytCurTime(), playing: ytIsPlaying(), at: Date.now() }); return; }
  const lag = Math.max(0, (Date.now() - (m.at || Date.now())) / 1000);
  const t = (m.t || 0) + (m.playing ? lag : 0);
  if (m.act === "beat" && YT.id === m.id) { YT.lead = false; if ((YT.p || YT.native) && Math.abs(ytCurTime() - t) > 1.5) ytSet(t, true); return; }
  YT.lead = false;
  ytOpen(m.id, t, !!m.playing);
}
function rmPromptModal(title, placeholder, okLabel = "Tamam") {
  return new Promise((resolve) => {
    const ov = document.createElement("div");
    ov.style.cssText = "position:fixed;inset:0;z-index:9990;background:rgba(5,4,10,.72);backdrop-filter:blur(8px);display:grid;place-items:center";
    ov.innerHTML = `<div style="width:min(440px,90vw);background:#130E1E;border:1px solid rgba(157,107,255,.4);border-radius:14px;padding:18px;box-shadow:0 20px 50px rgba(0,0,0,.6);display:grid;gap:12px;color:#EDE9F6;font-family:inherit">
      <b style="font-size:14.5px;color:#C4B5FD">${esc(title)}</b>
      <input id="rmPmIn" placeholder="${esc(placeholder)}" style="background:#0A0812;border:1px solid rgba(157,107,255,.35);border-radius:9px;padding:9px 12px;color:#fff;font:inherit;outline:none">
      <div style="display:flex;justify-content:flex-end;gap:8px">
        <button type="button" class="rm-txtbtn" id="rmPmNo">İptal</button>
        <button type="button" class="rm-txtbtn" id="rmPmOk" style="background:#6D28D9;border-color:#9D6BFF;color:#fff">${esc(okLabel)}</button>
      </div>
    </div>`;
    document.body.appendChild(ov);
    const inp = ov.querySelector("#rmPmIn");
    const done = (v) => { ov.remove(); resolve(v); };
    ov.querySelector("#rmPmNo").onclick = () => done("");
    ov.querySelector("#rmPmOk").onclick = () => done(inp.value.trim());
    ov.onclick = (e) => { if (e.target === ov) done(""); };
    inp.onkeydown = (e) => { if (e.key === "Enter") done(inp.value.trim()); else if (e.key === "Escape") done(""); };
    setTimeout(() => inp.focus(), 20);
  });
}

async function ytStart() {
  const raw = await rmPromptModal("Birlikte YouTube İzle", "YouTube video linkini veya ID'sini yapıştır…", "Başlat");
  const id = ytId(raw || "");
  if (!id) return;
  YT.lead = true;
  ytOpen(id, 0, true);
  ytSend({ act: "state", id, t: 0, playing: true });
}
(function ytButton() {
  const dock = document.querySelector(".rm-dock"); if (!dock || $("bYt")) return;
  const b = document.createElement("button"); b.id = "bYt"; b.title = "Birlikte YouTube izle";
  b.innerHTML = '<svg viewBox="0 0 24 24"><path d="M3 6h18v12H3zM10 9l5 3-5 3z"/></svg>';
  b.onclick = ytStart;
  dock.insertBefore(b, $("bSet"));
})();

// ---------- Birlikte Spotify Dinleme (Kami Oda) ----------
const SP_SYNC = { lead: false, follow: false, timer: 0, lastUri: "", lastPos: 0, lastPlay: false, lastSyncAt: 0 };

function spFmtMs(ms) {
  const s = Math.max(0, Math.floor((ms || 0) / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

function spShowBar(title, artist, isLead, extra = {}) {
  let bar = $("spSyncBar");
  if (!bar) {
    bar = document.createElement("div"); bar.id = "spSyncBar";
    bar.style.cssText = "display:flex;align-items:center;gap:14px;padding:12px 16px;background:linear-gradient(135deg,rgba(22,16,36,.96),rgba(13,10,20,.96));border:1px solid rgba(46,230,166,.42);border-radius:14px;margin:10px 14px 0;font-size:13px;color:#EDE9F6;box-shadow:0 10px 30px rgba(0,0,0,.45)";
    $("stage")?.prepend(bar);
  }
  // O1b O9: uzaktan gelen kapak adresi yalniz Spotify gorsel sunucusundan (aksi halde IP sizar / yerel istek tetiklenir)
  const coverOk = typeof extra.cover === "string" && /^https:\/\/(?:i|mosaic|image-cdn-[a-z0-9-]+)\.(?:scdn\.co|spotifycdn\.com)\//i.test(extra.cover);
  const cov = coverOk ? `<img src="${esc(extra.cover)}" alt="" style="width:54px;height:54px;border-radius:10px;object-fit:cover;flex:none;border:1px solid rgba(255,255,255,.12)">` : `<div style="width:54px;height:54px;border-radius:10px;background:#1E1530;display:grid;place-items:center;flex:none;color:#2EE6A6;font-size:20px">♪</div>`;
  const dur = extra.duration_ms || 0, pos = extra.progress_ms || 0;
  const pct = dur > 0 ? Math.min(100, Math.round((pos / dur) * 100)) : 0;
  const playing = extra.playing !== false;
  bar.innerHTML = cov +
    `<div style="flex:1;min-width:0;display:grid;gap:4px">
      <div style="display:flex;align-items:center;gap:8px">
        <span style="font-size:11px;font-weight:700;letter-spacing:.6px;text-transform:uppercase;color:#2EE6A6">${isLead ? "● Yayınlıyorsun" : "● Birlikte Dinleme"}</span>
        ${dur ? `<span style="font-size:11px;color:#9E96B8;margin-left:auto">${spFmtMs(pos)} / ${spFmtMs(dur)}</span>` : ""}
      </div>
      <b style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:14.5px">${esc(title || "Bilinmeyen Parça")}</b>
      <small style="color:#A79BBF;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(artist || "Spotify")}</small>
      <div style="height:4px;background:rgba(255,255,255,.08);border-radius:99px;overflow:hidden;margin-top:2px"><i style="display:block;height:100%;width:${pct}%;background:linear-gradient(90deg,#9D6BFF,#2EE6A6);transition:width .4s linear"></i></div>
    </div>` +
    `<div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">` +
    (isLead ? `<button class="rm-txtbtn" id="spPrev" title="Önceki">⏮</button><button class="rm-txtbtn" id="spPlayTog" title="Oynat / Duraklat">${playing ? "⏸" : "▶"}</button><button class="rm-txtbtn" id="spNext" title="Sonraki">⏭</button>` : "") +
    `<button class="rm-txtbtn" id="spJamQ">+ Sıraya Ekle</button>` +
    (isLead ? `<button class="rm-txtbtn" id="spStopLead" style="border-color:rgba(255,77,106,.5);color:#FFA6B5">Yayını Durdur</button>`
      : `<button class="rm-txtbtn" id="spToggleFollow">${SP_SYNC.follow ? "✓ Senkrondasın" : "Katıl"}</button>`) +
    `</div>`;
  $("spJamQ").onclick = async () => {
    const q = await rmPromptModal("Oda Jam Sırasına Ekle", "Şarkı adı veya sanatçı yaz…", "Sıraya Ekle");
    if (q) S.core?.broadcast({ k: "sp", act: "q", query: q });
  };
  if (isLead) {
    $("spPrev").onclick = () => window.pywebview?.api?.music_spotify_control?.("prev").then(() => setTimeout(spLeadTick, 350));
    $("spPlayTog").onclick = () => window.pywebview?.api?.music_spotify_control?.(playing ? "pause" : "play").then(() => setTimeout(spLeadTick, 350));
    $("spNext").onclick = () => window.pywebview?.api?.music_spotify_control?.("next").then(() => setTimeout(spLeadTick, 350));
    $("spStopLead").onclick = spStopLead;
  } else $("spToggleFollow").onclick = () => {
    SP_SYNC.follow = !SP_SYNC.follow;
    SP_SYNC.lastUri = "";
    spShowBar(title, artist, false, extra);
  };
}

function spStopLead() {
  SP_SYNC.lead = false; clearInterval(SP_SYNC.timer);
  S.core?.broadcast({ k: "sp", act: "stop" });
  $("spSyncBar")?.remove();
}

async function spLeadTick() {
  if (!SP_SYNC.lead) return;
  const r = await window.pywebview?.api?.music_spotify_now?.().catch(() => null);
  if (!r?.ok || !r.uri) return;
  const meta = { uri: r.uri, title: r.title || "", artist: r.artist || "", cover: r.cover || "", pos: r.progress_ms || 0, dur: r.duration_ms || 0, playing: !!r.playing, at: Date.now() };
  S.core?.broadcast({ k: "sp", act: "state", ...meta });
  spShowBar(meta.title, meta.artist, true, { cover: meta.cover, progress_ms: meta.pos, duration_ms: meta.dur, playing: meta.playing });
}

async function spIn(from, m) {
  if (m.act === "stop") { SP_SYNC.follow = false; SP_SYNC.lastUri = ""; $("spSyncBar")?.remove(); return; }
  if (m.act === "q" && SP_SYNC.lead && m.query && window.pywebview?.api?.music_spotify_search) {
    const sr = await window.pywebview.api.music_spotify_search(m.query, "track", 1).catch(() => null);
    const tr = sr?.tracks?.[0];
    if (tr?.uri) {
      await window.pywebview.api.music_spotify_queue?.(tr.uri).catch(() => {});
      toast(`Jam sırasına eklendi: ${tr.artist} — ${tr.title}`);
    }
    return;
  }
  if (SP_SYNC.lead) return;
  spShowBar(m.title || "", m.artist || "", false, { cover: m.cover || "", progress_ms: m.pos || 0, duration_ms: m.dur || 0, playing: m.playing });
  if (!SP_SYNC.follow || !m.uri || !window.pywebview?.api?.music_spotify_play) return;
  const estPos = Math.max(0, (m.pos || 0) + (m.playing ? (Date.now() - (m.at || Date.now())) : 0));
  const changedTrack = m.uri !== SP_SYNC.lastUri;
  const drift = Math.abs(estPos - SP_SYNC.lastPos) > 1200 && (Date.now() - SP_SYNC.lastSyncAt > 4000);
  if (changedTrack || drift || (m.playing !== SP_SYNC.lastPlay)) {
    SP_SYNC.lastUri = m.uri; SP_SYNC.lastPos = estPos; SP_SYNC.lastPlay = !!m.playing; SP_SYNC.lastSyncAt = Date.now();
    if (m.playing) await window.pywebview.api.music_spotify_play(m.uri, "", estPos).catch(() => {});
    else await window.pywebview.api.music_spotify_control?.("pause").catch(() => {});
  }
}

(function spButton() {
  const dock = document.querySelector(".rm-dock"); if (!dock || $("bSpSync")) return;
  const b = document.createElement("button"); b.id = "bSpSync"; b.title = "Odada Spotify birlikte dinle";
  b.innerHTML = '<svg viewBox="0 0 24 24"><path d="M9 18V5l12-2v13M9 18a3 3 0 1 1-6 0 3 3 0 0 1 6 0zm12-2a3 3 0 1 1-6 0 3 3 0 0 1 6 0z"/></svg>';
  b.onclick = async () => {
    if (SP_SYNC.lead) return spStopLead();
    if (!window.pywebview?.api?.music_spotify_now) { toast("Spotify yayını için masaüstü Kami penceresi gerekir."); return; }
    const now = await window.pywebview.api.music_spotify_now().catch(() => null);
    if (!now?.title) { toast("Önce Kamify veya Spotify'da bir şarkı başlat."); return; }
    SP_SYNC.lead = true; SP_SYNC.follow = false;
    spLeadTick();
    clearInterval(SP_SYNC.timer);
    SP_SYNC.timer = setInterval(spLeadTick, 3000);
  };
  dock.insertBefore(b, $("bSet"));
})();

// ---------- Dalga 2: Ortak Medya Sirasi & Sahne Emoji Tepkileri ----------
let RM_QUEUE = [];
function rmRoomUrl(ep) {
  return (typeof BASE !== "undefined" ? BASE : "./").replace(/\/+$/, "") + "/" + ep;   // O1b O5: BASE zaten / ile bitiyor -> // 404
}
async function rmPostRoom(ep, body) {
  if (!S.core) return null;
  try {
    const hdr = { "Content-Type": "application/json", ...(S.key ? { "X-Kami-Key": S.key } : {}) };
    const r = await fetch(rmRoomUrl(ep), {
      method: "POST",
      credentials: "same-origin",
      headers: hdr,
      body: JSON.stringify({ id: S.core.id, ps: S.core.ps || "", ...(body || {}) }),
    });
    return await r.json();
  } catch { return null; }
}
async function rmRefreshQueue() {
  try {
    const hdr = S.key ? { "X-Kami-Key": S.key } : {};
    const r = await fetch(rmRoomUrl("queue"), { credentials: "same-origin", headers: hdr }).then((x) => x.json());
    if (r?.ok) { RM_QUEUE = r.queue || []; renderRmQueue(); }
  } catch {}
}
function renderRmQueue() {
  const qb = $("rmQueueBox"); if (!qb || qb.hidden) return;
  const lst = qb.querySelector("#rmQList"); if (!lst) return;
  lst.innerHTML = RM_QUEUE.length ? RM_QUEUE.map((it) => `<div class="rm-qrow"><b title="${esc(it.url)}">${esc(it.title)}</b><small style="color:var(--mute)">${esc(it.by)}</small><button data-qgo="${esc(it.id)}" title="Oynat">▶</button><button data-qdel="${esc(it.id)}" title="Sil">✕</button></div>`).join("")
    : `<div style="color:var(--mute);font-size:12px;padding:8px 0">Ortak medya sırası boş.</div>`;
}
(function initQueueAndRx() {
  const stEl = $("stage"); if (!stEl) return;
  const rxBar = document.createElement("div");
  rxBar.className = "rm-rxbar";
  rxBar.innerHTML = ["🔥", "👏", "😂", "❤️", "🎉"].map((em) => `<button type="button" data-srx="${em}" title="Sahne tepkisi">${em}</button>`).join("");
  stEl.appendChild(rxBar);
  rxBar.onclick = (e) => {
    const b = e.target.closest("[data-srx]"); if (!b) return;
    const em = b.dataset.srx;
    spawnStageRx(em, PREF?.name || "Ben");
    S.core?.broadcast?.({ k: "srx", em });
    rmPostRoom("stage_react", { emoji: em });
  };

  const dock = document.querySelector(".rm-dock");
  if (dock && !$("bQueue")) {
    const bq = document.createElement("button"); bq.id = "bQueue"; bq.title = "Ortak Medya Sırası";
    bq.innerHTML = '<svg viewBox="0 0 24 24"><path d="M4 6h14M4 12h10M4 18h8M17 13l4 3-4 3z"/></svg>';
    dock.insertBefore(bq, $("bSet"));
    const qb = document.createElement("div"); qb.id = "rmQueueBox"; qb.className = "rm-qbox"; qb.hidden = true;
    qb.innerHTML = `<div style="display:flex;align-items:center;gap:6px"><b style="flex:1">Ortak Medya Sırası</b><button class="rm-txtbtn" id="rmQNext">Sonraki ⏭</button><button class="rm-txtbtn" id="rmQCls">✕</button></div>
      <div style="display:flex;gap:6px"><input id="rmQIn" placeholder="YouTube linki ekle…" style="flex:1;background:#0A0810;border:1px solid var(--line);padding:6px 8px;border-radius:7px;font-size:12px"><button class="rm-txtbtn" id="rmQAdd">Ekle</button></div>
      <div class="rm-qlist" id="rmQList"></div>`;
    stEl.appendChild(qb);
    bq.onclick = () => { qb.hidden = !qb.hidden; if (!qb.hidden) rmRefreshQueue(); };
    qb.querySelector("#rmQCls").onclick = () => { qb.hidden = true; };
    qb.querySelector("#rmQAdd").onclick = async () => {
      const u = qb.querySelector("#rmQIn").value.trim(); if (!u) return;
      const vid = typeof ytId === "function" ? ytId(u) : u;
      await rmPostRoom("queue_add", { title: vid ? `YouTube (${vid})` : u, url: u, kind: "yt" });
      qb.querySelector("#rmQIn").value = "";
      S.core?.broadcast?.({ k: "qsync" });
      rmRefreshQueue();
    };
    qb.querySelector("#rmQNext").onclick = async () => {
      const r = await rmPostRoom("queue_next", {});
      S.core?.broadcast?.({ k: "qsync" });
      rmRefreshQueue();
      if (r?.next?.url) {
        const id = typeof ytId === "function" ? ytId(r.next.url) : "";
        if (id) { YT.lead = true; ytOpen(id, 0, true); ytSend({ act: "state", id, t: 0, playing: true }); }
      }
    };
    qb.querySelector("#rmQList").onclick = async (e) => {
      const del = e.target.closest("[data-qdel]");
      if (del) { await rmPostRoom("queue_remove", { item_id: del.dataset.qdel }); S.core?.broadcast?.({ k: "qsync" }); rmRefreshQueue(); return; }
      const goBtn = e.target.closest("[data-qgo]");
      if (goBtn) {
        const it = RM_QUEUE.find((x) => x.id === goBtn.dataset.qgo);
        if (it?.url) {
          const id = typeof ytId === "function" ? ytId(it.url) : "";
          if (id) { YT.lead = true; ytOpen(id, 0, true); ytSend({ act: "state", id, t: 0, playing: true }); }
          await rmPostRoom("queue_remove", { item_id: it.id });
          S.core?.broadcast?.({ k: "qsync" }); rmRefreshQueue();
        }
      }
    };
  }
})();
function spawnStageRx(emoji, who) {
  const st = $("stage"); if (!st) return;
  const el = document.createElement("div");
  el.className = "rm-float-rx";
  el.style.left = (16 + Math.random() * 58) + "%";
  el.innerHTML = `<span>${esc(emoji || "🔥")}</span>${who ? `<small>${esc(who)}</small>` : ""}`;
  st.appendChild(el);
  setTimeout(() => el.remove(), 1950);
}
