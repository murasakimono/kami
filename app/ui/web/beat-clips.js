"use strict";
/* Kami Beat Asama 1a/1b: saf klip islemleri + take destesi (window.BeatClips).
   app/core/beat_clips.py ile BIREBIR ayni semantik; aritmetik ayni sirada, sonuclar r6 ile
   mikro-saniyeye yuvarlanir. tests/test_beat_1a.py node ile iki uygulamayi karsilastirir.
   Sureler SANIYE. Fonksiyonlar girdiyi degistirmez, yeni nesne/dizi dondurur. */
(function (root) {
  const MIN_LEN = 0.01;
  const DIVISIONS = [1, 2, 4, 8, 16, 32];
  const TAIL_MAX = 10;

  const r6 = (x) => Math.floor(Number(x) * 1e6 + 0.5) / 1e6;
  const num = (v, d = 0) => {
    if (v === null || v === undefined || v === "" || typeof v === "boolean") return d;
    const f = Number(v);
    return Number.isFinite(f) ? f : d;
  };
  const newId = () => "c_" + Math.random().toString(16).slice(2, 10).padEnd(8, "0");
  const copy = (c) => Object.assign({}, c);
  // R4: klip fx zincirinin derin kopyasi
  const fxCopy = (fx) => (Array.isArray(fx) ? fx : []).filter((f) => f && typeof f === "object" && !Array.isArray(f))
    .map((f) => {
      const d = Object.assign({}, f);
      if (d.params && typeof d.params === "object") d.params = Object.assign({}, d.params);
      if (d.values && typeof d.values === "object") d.values = Object.assign({}, d.values);      // B2: VST fiziksel degerleri
      return d;
    });
  const withFx = (c) => { if (Array.isArray(c.fx)) c.fx = fxCopy(c.fx); return c; };

  const clipLen = (c) => r6(num(c.src_out) - num(c.src_in));
  function clipBounds(c) {
    const s = num(c.start);
    return [r6(s), r6(s + clipLen(c))];
  }
  function overlaps(a, b) {
    const [a0, a1] = clipBounds(a);
    const [b0, b1] = clipBounds(b);
    return a0 < b1 && b0 < a1;
  }
  function clampFades(c) {
    const ln = clipLen(c);
    const fi = Math.max(0, Math.min(num(c.fade_in), ln));
    const fo = Math.max(0, Math.min(num(c.fade_out), r6(ln - fi)));
    c.fade_in = r6(fi);
    c.fade_out = r6(fo);
    return c;
  }
  const hasLen = (c) => c.src_len !== null && c.src_len !== undefined && num(c.src_len) > 0;

  function normalize(clip) {
    const c = copy(clip);
    c.id = String(c.id || newId());
    c.take_id = String(c.take_id || "");
    c.path = String(c.path || "");
    let srcIn = Math.max(0, num(c.src_in));
    let srcOut = num(c.src_out, srcIn + MIN_LEN);
    if (hasLen(c)) {
      const sl = r6(num(c.src_len));
      c.src_len = sl;
      srcOut = Math.min(srcOut, sl);
      srcIn = Math.min(srcIn, r6(sl - MIN_LEN));
    } else {
      delete c.src_len;
    }
    if (srcOut - srcIn < MIN_LEN) srcOut = srcIn + MIN_LEN;
    c.src_in = r6(srcIn);
    c.src_out = r6(srcOut);
    c.start = r6(Math.max(0, num(c.start)));
    c.gain_db = r6(num(c.gain_db));
    c.muted = !!c.muted;
    c.fade_in = num(c.fade_in);
    c.fade_out = num(c.fade_out);
    if (c.stack_id) {                 // 1b: take destesi (alan yoksa tek klip = deste yok)
      c.stack_id = String(c.stack_id);
      c.stack_active = !!c.stack_active;
    } else {
      delete c.stack_id;
      delete c.stack_active;
    }
    // 2a: klip pan'i (-1..1) ve klip fx kuyrugu / on-kabarmasi (sn); alan yoksa eklenmez (Python ile ayni)
    if ("pan" in c) c.pan = r6(Math.max(-1, Math.min(1, num(c.pan))));
    for (const k of ["tail_sec", "head_sec"]) if (k in c) c[k] = r6(Math.max(0, Math.min(TAIL_MAX, num(c[k]))));
    if ("reverse" in c) { if (c.reverse) c.reverse = true; else delete c.reverse; }   // B8a: ters klip (Python ile ayni)
    if ("comp" in c) {                // B3: akilli comping parcalari (Python normalize ile ayni)
      const cp = normComp(c.comp);
      if (cp.length) c.comp = cp; else delete c.comp;
    }
    return clampFades(c);
  }

  const find = (clips, id) => clips.findIndex((c) => c.id === id);

  function snapTime(t, bpm, division = 4) {
    t = num(t);
    bpm = num(bpm);
    division = parseInt(division, 10);
    if (bpm <= 0 || !DIVISIONS.includes(division)) return r6(Math.max(0, t));
    const grid = (60 / bpm) * 4 / division;
    return r6(Math.max(0, Math.floor(t / grid + 0.5) * grid));
  }

  function split(clips, clipId, t, newIdArg) {
    const out = clips.map(copy);
    const i = find(out, clipId);
    if (i < 0) return out;
    const c = out[i];
    const [s, e] = clipBounds(c);
    t = num(t);
    if (t < s + MIN_LEN || t > e - MIN_LEN) return out;
    const left = copy(c);
    const right = copy(c);
    if (c.reverse) {                  // B8a: ters klipte zaman cizelgesinin solu kaynagin SONU (Python ile ayni)
      const cut = r6(num(c.src_out) - (t - s));
      left.src_in = cut;
      right.src_out = cut;
    } else {
      const cut = r6(num(c.src_in) + (t - s));
      left.src_out = cut;
      right.src_in = cut;
    }
    left.fade_out = 0;
    right.id = newIdArg || newId();
    right.start = r6(t);
    right.fade_in = 0;
    withFx(left);
    withFx(right);   // R4: klip fx zinciri parcalar arasinda paylasilmaz (derin kopya)
    out[i] = clampFades(left);
    out.splice(i + 1, 0, clampFades(right));
    return out;
  }

  function trimStart(clip, newStart) {
    const c = copy(clip);
    const [s, e] = clipBounds(c);
    const srcIn = num(c.src_in);
    const lo = Math.max(0, s - srcIn);
    const hi = e - MIN_LEN;
    const ns = Math.max(lo, Math.min(num(newStart), hi));
    c.src_in = r6(srcIn + (ns - s));
    c.start = r6(ns);
    return clampFades(c);
  }

  function trimEnd(clip, newEnd) {
    const c = copy(clip);
    const s = num(c.start);
    const srcIn = num(c.src_in);
    const lo = s + MIN_LEN;
    let ne = Math.max(lo, num(newEnd));
    if (hasLen(c)) {
      ne = Math.min(ne, s + (num(c.src_len) - srcIn));
      ne = Math.max(lo, ne);
    }
    c.src_out = r6(srcIn + (ne - s));
    return clampFades(c);
  }

  function move(clips, clipId, newStart, snap) {
    const out = clips.map(copy);
    const i = find(out, clipId);
    if (i < 0) return out;
    let ns = num(newStart);
    if (snap) ns = snapTime(ns, num(snap.bpm), snap.division ?? 4);
    out[i].start = r6(Math.max(0, ns));
    return out;
  }

  function duplicate(clips, clipId, newIdArg) {
    const out = clips.map(copy);
    const i = find(out, clipId);
    if (i < 0) return out;
    const c = withFx(copy(out[i]));
    c.id = newIdArg || newId();
    c.start = clipBounds(out[i])[1];
    out.splice(i + 1, 0, c);
    return out;
  }

  const del = (clips, clipId) => clips.filter((c) => c.id !== clipId).map(copy);

  function setFade(clip, fadeIn, fadeOut) {
    const c = copy(clip);
    c.fade_in = Math.max(0, num(fadeIn));
    c.fade_out = Math.max(0, num(fadeOut));
    return clampFades(c);
  }

  const trackEnd = (clips) => clips.reduce((m, c) => Math.max(m, clipBounds(c)[1]), 0);

  // ---------------- 1b: take destesi (beat_clips.py ile birebir) ----------------
  const XFADE = 0.01;
  const newStackId = () => "s_" + Math.random().toString(16).slice(2, 10).padEnd(8, "0");
  function stackMembers(clips, stackId) {
    if (!stackId) return [];
    return clips.filter((c) => c.stack_id === stackId).map(copy);
  }
  function stackActiveId(clips, stackId) {
    const mem = clips.filter((c) => stackId && c.stack_id === stackId);
    if (!mem.length) return "";
    const a = mem.find((c) => c.stack_active);
    return String((a || mem[mem.length - 1]).id);
  }
  function stackSetActive(clips, stackId, clipId) {
    const out = clips.map(copy);
    if (!stackId || !out.some((c) => c.stack_id === stackId && c.id === clipId)) return out;
    for (const c of out) if (c.stack_id === stackId) c.stack_active = c.id === clipId;
    return out;
  }
  function isAudibleMember(clips, clip) {
    return !clip.stack_id || stackActiveId(clips, clip.stack_id) === clip.id;
  }
  /** B3: noExpand=false (varsayilan) iken comp'lu destenin aktif uyesi yerine comp'un sanal klipleri (calma);
      noExpand=true: ham aktif uye (cizim, kimlikle islemler). Python stack_view(clips, expand) ile ayni. */
  function stackView(clips, noExpand) {
    const act = new Map();
    const out = [];
    for (const c of clips) {
      const sid = c.stack_id;
      if (sid) {
        if (!act.has(sid)) act.set(sid, stackActiveId(clips, sid));
        if (act.get(sid) !== c.id) continue;
        if (!noExpand && Array.isArray(c.comp) && c.comp.length) {
          out.push(...compExpand(clips.filter((x) => x.stack_id === sid), c));
          continue;
        }
      }
      out.push(copy(c));
    }
    return out;
  }

  // ---------------- B3: akilli comping (app/core/beat_clips.py ile birebir) ----------------
  const COMP_MAX = 4000;
  function normComp(comp) {
    const out = [];
    for (const g of Array.isArray(comp) ? comp : []) {
      if (!g || typeof g !== "object" || Array.isArray(g)) continue;
      const s0 = num(g.s0, -1), s1 = num(g.s1, -1);
      const cid = String(g.clip || "");
      if (s0 < 0 || s1 - s0 < MIN_LEN || !cid) continue;
      out.push({ s0: r6(s0), s1: r6(s1), clip: cid, take: String(g.take || "") });
    }
    out.sort((a, b) => (a.s0 - b.s0) || (a.s1 - b.s1));
    return out.slice(0, COMP_MAX);
  }
  function compMember(members, holder, g) {
    for (const m of members) if (m.id === g.clip) return m;
    if (g.take) for (const m of members) if (m.take_id === g.take && m.id !== holder.id) return m;
    return holder;
  }
  function compPieces(members, holder) {
    const [hs, he] = clipBounds(holder);
    const off = num(holder.start) - num(holder.src_in);
    const raw = [];
    for (const g of normComp(holder.comp)) {
      const a = r6(Math.max(hs, off + g.s0));
      const b = r6(Math.min(he, off + g.s1));
      if (b - a >= MIN_LEN) raw.push([a, b, compMember(members, holder, g)]);
    }
    const pieces = [];
    const push = (a, b, m) => {
      if (b - a < 1e-9) return;
      const last = pieces[pieces.length - 1];
      if (last && last[2] === m && Math.abs(last[1] - a) < 1e-9) last[1] = b;
      else pieces.push([a, b, m]);
    };
    let cur = hs;
    for (let [a, b, m] of raw) {
      a = Math.max(a, cur);
      if (b - a < MIN_LEN) continue;
      if (a - cur < MIN_LEN) a = cur;
      push(cur, a, holder);
      const [ms, me] = clipBounds(m);
      let ca = Math.max(a, ms), cb = Math.min(b, me);
      if (m === holder || cb - ca < MIN_LEN) push(a, b, holder);
      else {
        if (ca - a < MIN_LEN) ca = a;
        if (b - cb < MIN_LEN) cb = b;
        push(a, ca, holder);
        push(ca, cb, m);
        push(cb, b, holder);
      }
      cur = b;
    }
    if (he - cur >= MIN_LEN || !pieces.length) push(cur, he, holder);
    else pieces[pieces.length - 1][1] = he;
    return pieces.map(([a, b, m]) => [r6(a), r6(b), m]);
  }
  function compExpand(members, holder, xfade = XFADE) {
    const pieces = compPieces(members, holder);
    if (pieces.length === 1 && pieces[0][2] === holder) return [copy(holder)];
    const xf = Math.max(0, num(xfade));
    const h = xf / 2;
    const hid = String(holder.id);
    return pieces.map(([a, b, m], k) => {
      const lb = k > 0, rb = k < pieces.length - 1;
      const [ms, me] = clipBounds(m);
      const lo = lb ? Math.max(ms, a - h) : a;
      const hi = rb ? Math.min(me, b + h) : b;
      let c = trimStart(trimEnd(copy(m), hi), lo);
      c = withFx(setFade(c, lb ? xf : num(holder.fade_in), rb ? xf : num(holder.fade_out)));
      delete c.comp;
      c.id = `${hid}~${k}`;
      c.comp_of = hid;
      c.comp_src = String(m.id);
      if (holder.stack_id) { c.stack_id = holder.stack_id; c.stack_active = true; }
      return c;
    });
  }
  function compHolder(clips, sid) {
    const aid = stackActiveId(clips, sid);
    return aid ? clips.find((c) => c.id === aid) || null : null;
  }
  function compTimeline(clips, sid) {
    const holder = compHolder(clips, sid);
    if (!holder) return [];
    const mem = clips.filter((c) => c.stack_id === sid);
    return compPieces(mem, holder).map(([a, b, m]) => ({ t0: a, t1: b, clip_id: String(m.id), take_id: String(m.take_id || "") }));
  }
  function compSet(clips, sid, t0, t1, clipId) {
    const out = clips.map(copy);
    const holder = compHolder(out, sid);
    const m = out.find((c) => c.stack_id === sid && c.id === clipId);
    if (!holder || !m) return out;
    const off = num(holder.start) - num(holder.src_in);
    const a = r6(num(t0) - off), b = r6(num(t1) - off);
    if (b - a < MIN_LEN) return out;
    const segs = [];
    for (const g of normComp(holder.comp)) {
      if (g.s1 <= a || g.s0 >= b) { segs.push(g); continue; }
      if (g.s0 < a && a - g.s0 >= MIN_LEN) segs.push(Object.assign({}, g, { s1: a }));
      if (g.s1 > b && g.s1 - b >= MIN_LEN) segs.push(Object.assign({}, g, { s0: b }));
    }
    if (m.id !== holder.id) segs.push({ s0: a, s1: b, clip: String(m.id), take: String(m.take_id || "") });
    segs.sort((x, y) => (x.s0 - y.s0) || (x.s1 - y.s1));
    const merged = [];
    for (const g of segs) {
      const last = merged[merged.length - 1];
      if (last && last.clip === g.clip && Math.abs(last.s1 - g.s0) < 1e-6) merged[merged.length - 1] = Object.assign({}, last, { s1: g.s1 });
      else merged.push(Object.assign({}, g));
    }
    const i = find(out, holder.id);
    if (merged.length) out[i].comp = normComp(merged); else delete out[i].comp;
    return out;
  }
  function compClear(clips, sid) {
    const out = clips.map(copy);
    for (const c of out) if (c.stack_id === sid) delete c.comp;
    return out;
  }
  function compSetMany(clips, sid, parts) {
    let out = compClear(clips, sid);
    for (const p of parts || []) out = compSet(out, sid, num(p.t0), num(p.t1), String(p.clip_id || ""));
    return out;
  }
  function hasComp(clips, sid) {
    const h = sid ? compHolder(clips, sid) : null;
    return !!(h && normComp(h.comp).length);
  }
  function compFlatten(clips, sid, ids) {
    const gen = typeof ids === "function" ? ids : (Array.isArray(ids) ? (() => ids.shift() || newId()) : () => newId());
    const holder = compHolder(clips, sid);
    if (!holder) return clips.map(copy);
    const mem = clips.filter((c) => c.stack_id === sid);
    const flat = compExpand(mem, holder).map((v) => {
      const c = copy(v);
      for (const k of ["comp_of", "comp_src", "stack_id", "stack_active", "comp"]) delete c[k];
      c.id = gen("c");
      return c;
    });
    const first = Math.min(...mem.map((c) => find(clips, c.id)));
    const rest = clips.filter((c) => c.stack_id !== sid).map(copy);
    return rest.slice(0, first).concat(flat, rest.slice(first));
  }
  function dissolveSingletons(out) {
    const counts = new Map();
    for (const c of out) if (c.stack_id) counts.set(c.stack_id, (counts.get(c.stack_id) || 0) + 1);
    for (const c of out) if (c.stack_id && counts.get(c.stack_id) < 2) { delete c.stack_id; delete c.stack_active; }
    return out;
  }
  function stackPush(clips, stackId, clip) {
    const out = clips.map(copy);
    const nc = copy(clip);
    nc.stack_id = stackId;
    nc.stack_active = true;
    let last = -1;
    out.forEach((c, i) => { if (c.stack_id === stackId) { c.stack_active = false; last = i; } });
    if (last < 0) out.push(nc); else out.splice(last + 1, 0, nc);
    return out;
  }
  function stackRemove(clips, clipId) {
    const i = find(clips, clipId);
    if (i < 0) return clips.map(copy);
    const sid = clips[i].stack_id;
    let out = clips.filter((c) => c.id !== clipId).map(copy);
    if (sid) {
      const mem = out.filter((c) => c.stack_id === sid);
      if (mem.length && !mem.some((c) => c.stack_active)) mem[mem.length - 1].stack_active = true;
      out = dissolveSingletons(out);
    }
    return out;
  }

  // ---------------- Revize 4: klip / bolge efekti (beat_clips.py ile birebir) ----------------
  const hasClipFx = (c) => (c.fx || []).some((f) => f && typeof f === "object" && !f.bypass) || !!c.skip_track_fx;

  function regionSplit(clips, clipId, t0, t1, xfade = XFADE, ids = null, fx = null) {
    let gen;
    if (Array.isArray(ids)) { const pool = ids.slice(); gen = (k) => (pool.length ? pool.shift() : (k === "s" ? newStackId() : newId())); }
    else gen = ids || ((k) => (k === "s" ? newStackId() : newId()));
    const i = find(clips, clipId);
    if (i < 0) return { clips: clips.map(copy), mid_id: "" };
    const target = clips[i];
    const sid = target.stack_id;
    const members = sid ? clips.filter((c) => c.stack_id === sid) : [target];
    const actId = sid ? stackActiveId(clips, sid) : target.id;
    const act = members.find((c) => c.id === actId) || target;
    const [s, e] = clipBounds(act);
    t0 = Math.max(num(t0), s);
    t1 = Math.min(num(t1), e);
    if (t1 - t0 < MIN_LEN) return { clips: clips.map(copy), mid_id: "" };
    const xf = Math.max(0, num(xfade));
    const h = xf / 2;
    const hasB = t0 - s >= MIN_LEN;
    const hasA = e - t1 >= MIN_LEN;
    let sb = "", sm = "", sa = "";
    if (sid) {
      sb = sid;
      sm = hasB ? gen("s") : sid;
      sa = hasA ? gen("s") : sid;
    }
    const befores = [], mids = [], afters = [];
    let midId = "";
    for (const m of members) {
      const [ms, me] = clipBounds(m);
      const isAct = m.id === actId;
      const first = [m.id];
      const nid = () => (first.length ? first.pop() : gen("c"));
      if (hasB) {
        const b = withFx(setFade(trimEnd(m, Math.min(me, t0 + h)), m.fade_in, xf));
        b.id = nid();
        if (sid) { b.stack_id = sb; b.stack_active = !!m.stack_active; }
        befores.push(b);
      }
      let md = m;
      if (hasA) md = trimEnd(md, Math.min(me, t1 + h));
      if (hasB) md = trimStart(md, Math.max(ms, t0 - h));
      md = withFx(setFade(md, hasB ? xf : m.fade_in, hasA ? xf : m.fade_out));
      md.id = nid();
      if (sid) { md.stack_id = sm; md.stack_active = !!m.stack_active; }
      if (isAct) {
        midId = md.id;
        if (fx !== null && fx !== undefined) md.fx = fxCopy(fx);
      }
      mids.push(md);
      if (hasA) {
        const a = withFx(setFade(trimStart(m, Math.max(ms, t1 - h)), xf, m.fade_out));
        a.id = nid();
        if (sid) { a.stack_id = sa; a.stack_active = !!m.stack_active; }
        afters.push(a);
      }
    }
    const old = new Set(members.map((c) => c.id));
    const firstI = Math.min(...members.map((c) => find(clips, c.id)));
    const rest = clips.filter((c) => !old.has(c.id)).map(copy);
    const out = rest.slice(0, firstI).concat(befores, mids, afters, rest.slice(firstI));
    return { clips: dissolveSingletons(out), mid_id: midId };
  }

  function applyFxToStack(clips, clipId) {
    const out = clips.map(copy);
    const i = find(out, clipId);
    if (i < 0 || !out[i].stack_id) return out;
    const src = out[i];
    for (const c of out) {
      if (c.stack_id === src.stack_id && c.id !== src.id) { c.fx = fxCopy(src.fx); c.skip_track_fx = !!src.skip_track_fx; }
    }
    return out;
  }

  // ---------------- B6a: klibi kanallar arasi tasima (beat_clips.move_to_track ile birebir) ----------------
  /** Klibi fromTid'den (bossa klibi iceren kanal) toTid'e tasir; girdi degismez, yeni proje doner.
      Deste uyesi: varsayilan tum deste (kimlik/aktif/comp korunur); single=true: yalniz bu take (desteden cikar).
      Take kaydi + elle kelime zamanlari (words_manual, dosya yoluna bagli) hedefe gider. Cakisma: move ile ayni (serbest). */
  function moveToTrack(proj, clipId, fromTid, toTid, newStart, snap, single) {
    const deep = (x) => JSON.parse(JSON.stringify(x));
    const tracks = (proj.tracks || []).slice();
    const tid = (t) => String((t || {}).id || "");
    const si = fromTid ? tracks.findIndex((t) => tid(t) === String(fromTid)) : tracks.findIndex((t) => find(t.clips || [], clipId) >= 0);
    if (si < 0) return { ok: false, error: fromTid ? "track_not_found" : "clip_not_found" };
    const di = tracks.findIndex((t) => tid(t) === String(toTid || ""));
    if (di < 0) return { ok: false, error: "target_not_found" };
    const src = deep(tracks[si]);
    const dst = di === si ? src : deep(tracks[di]);
    const clips = (src.clips || []).slice();
    const i = find(clips, clipId);
    if (i < 0) return { ok: false, error: "clip_not_found" };
    const c = clips[i];
    const sid = c.stack_id;
    const whole = !!sid && !single;
    const ids = whole ? clips.filter((x) => x.stack_id === sid).map((x) => String(x.id)) : [String(clipId)];
    const s0 = num(c.start);
    let ns = newStart === null || newStart === undefined ? s0 : num(newStart);
    if (snap) ns = snapTime(ns, num(snap.bpm), snap.division ?? 4);
    let d = ns - s0;
    const moving = clips.filter((x) => ids.includes(String(x.id))).map(copy);
    const lo = Math.min(...moving.map((m) => num(m.start)));
    if (lo + d < 0) d = -lo;
    for (const m of moving) m.start = r6(Math.max(0, num(m.start) + d));
    if (di === si) {
      const mv = new Map(moving.map((m) => [String(m.id), m]));
      src.clips = clips.map((x) => mv.get(String(x.id)) || x);
    } else {
      let rest;
      if (whole || !sid) rest = clips.filter((x) => !ids.includes(String(x.id)));
      else {
        const mates = new Set(clips.filter((x) => x.stack_id === sid).map((x) => String(x.id)));
        rest = stackRemove(clips, clipId);            // tek uye kalirsa deste cozulur (stack_id silinir)
        for (const x of rest) {
          if (mates.has(String(x.id)) && x.comp) {
            const cp = normComp(x.comp).filter((g) => g.clip !== String(clipId));
            if (cp.length) x.comp = cp; else delete x.comp;
          }
        }
        for (const m of moving) { delete m.stack_id; delete m.stack_active; delete m.comp; }
      }
      src.clips = rest;
      dst.clips = (dst.clips || []).concat(moving);
      const have = new Set((dst.takes || []).filter((t) => t && typeof t === "object").map((t) => t.id));
      const need = new Set(moving.map((m) => m.take_id));
      for (const tk of src.takes || []) {
        if (tk && typeof tk === "object" && need.has(tk.id) && !have.has(tk.id)) {
          (dst.takes || (dst.takes = [])).push(copy(tk));
          have.add(tk.id);
        }
      }
      const paths = new Set(moving.map((m) => String(m.path || "")));
      const isMk = (mk) => mk && typeof mk === "object" && !Array.isArray(mk);
      const marks = (src.words_manual || []).filter((mk) => isMk(mk) && paths.has(String(mk.path || "")));
      if (marks.length) {
        const seen = new Set((dst.words_manual || []).filter(isMk).map((mk) => mk.id));
        dst.words_manual = (dst.words_manual || []).concat(marks.filter((mk) => !seen.has(mk.id)).map(copy));
        const used = new Set(rest.map((x) => String(x.path || "")));
        src.words_manual = (src.words_manual || []).filter((mk) => !(isMk(mk) && paths.has(String(mk.path || "")) && !used.has(String(mk.path || ""))));
      }
    }
    tracks[si] = src;
    tracks[di] = dst;
    return { ok: true, project: Object.assign({}, proj, { tracks }), moved: ids, from: tid(src), track: tid(dst), start: r6(s0 + d) };
  }

  root.BeatClips = {
    XFADE, newStackId, stackMembers, stackActiveId, stackSetActive, isAudibleMember, stackView, stackPush, stackRemove,
    stack_members: stackMembers, stack_active_id: stackActiveId, stack_set_active: stackSetActive,
    is_audible_member: isAudibleMember, stack_view: stackView, stack_push: stackPush, stack_remove: stackRemove,
    MIN_LEN, DIVISIONS, r6, newId, clipLen, clipBounds, overlaps, normalize, snapTime,
    split, trimStart, trimEnd, move, duplicate, delete: del, setFade, trackEnd,
    // Python adlariyla esdeger takma adlar (esdeger testi icin)
    clip_len: clipLen, clip_bounds: clipBounds, snap_time: snapTime, trim_start: trimStart,
    trim_end: trimEnd, set_fade: setFade, track_end: trackEnd,
    // R4
    hasClipFx, regionSplit, applyFxToStack, has_clip_fx: hasClipFx, region_split: regionSplit, apply_fx_to_stack: applyFxToStack,
    // B3: comping
    normComp, compPieces, compExpand, compHolder, compTimeline, compSet, compSetMany, compClear, hasComp, compFlatten,
    norm_comp: normComp, comp_expand: compExpand, comp_timeline: compTimeline, comp_set: compSet, comp_set_many: compSetMany,
    comp_clear: compClear, has_comp: hasComp, comp_flatten: compFlatten,
    // B6a
    moveToTrack, move_to_track: moveToTrack,
  };
})(typeof window !== "undefined" ? window : globalThis);
