(function () {
  "use strict";
  // The illustration library. Every illustration on a slide is drawn here, by this fixed code,
  // from plain data (data-spec on the figure). The data is only ever used as text (textContent)
  // and as numbers; no HTML is built from it, and nothing here sets an inline style attribute.
  // SVG pieces are updated through presentation attributes, charts and meters draw on a canvas.
  var NS = "http://www.w3.org/2000/svg";
  var root = document.documentElement;

  // ---------------------------------------------------------------- small helpers
  function reduced() {
    return (
      root.getAttribute("data-motion") === "reduced" ||
      (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches)
    );
  }
  function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)); }
  function seg(t, a, b) { return b <= a ? (t >= b ? 1 : 0) : clamp((t - a) / (b - a), 0, 1); }
  function easeOut(x) { return 1 - Math.pow(1 - x, 3); }
  function easeInOut(x) { return x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2; }
  function lerp(a, b, x) { return a + (b - a) * x; }
  function num(v, d) { v = Number(v); return isFinite(v) ? v : d; }
  function str(v) { return typeof v === "string" || typeof v === "number" ? String(v) : ""; }
  function arr(v) { return Array.isArray(v) ? v : []; }

  var cssRoot = null;
  function cssVar(name, fallback) {
    var v = window.getComputedStyle(root).getPropertyValue(name);
    return (v && v.trim()) || fallback;
  }
  function colors() {
    return {
      ink: cssVar("--ink", "#1e2233"),
      soft: cssVar("--ink-soft", "#565b73"),
      line: cssVar("--line", "#e6dfcf"),
      surface: cssVar("--surface", "#fff"),
      surface2: cssVar("--surface-2", "#f4eee1"),
      primary: cssVar("--primary", "#4338ca"),
      primarySoft: cssVar("--primary-soft", "#e9e7fb"),
      accent: cssVar("--accent", "#f59e0b"),
      accentSoft: cssVar("--accent-soft", "#fdf0d2"),
      success: cssVar("--success", "#0f766e"),
      successSoft: cssVar("--success-soft", "#dff3f0"),
      error: cssVar("--error", "#b42318"),
      errorSoft: cssVar("--error-soft", "#fbe4e1"),
      font: cssVar("--font-body", "system-ui, sans-serif"),
    };
  }

  function S(tag, attrs, parent) {
    var e = document.createElementNS(NS, tag);
    if (attrs) for (var k in attrs) if (Object.prototype.hasOwnProperty.call(attrs, k)) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  }
  function A(e, attrs) { for (var k in attrs) e.setAttribute(k, attrs[k]); return e; }

  // measuring and wrapping text, so labels fit their space
  var mctx = document.createElement("canvas").getContext("2d");
  function measure(text, size, weight, font) {
    mctx.font = (weight || 400) + " " + size + "px " + font;
    return mctx.measureText(text).width;
  }
  function wrap(text, size, weight, maxW, maxLines, font) {
    var words = text.split(" ");
    var lines = [];
    var cur = "";
    for (var i = 0; i < words.length; i++) {
      var tryLine = cur ? cur + " " + words[i] : words[i];
      if (measure(tryLine, size, weight, font) <= maxW || !cur) cur = tryLine;
      else { lines.push(cur); cur = words[i]; }
    }
    if (cur) lines.push(cur);
    if (lines.length > maxLines) {
      lines = lines.slice(0, maxLines);
      lines[maxLines - 1] = lines[maxLines - 1].replace(/[\s.,;:]*$/, "") + "…";
    }
    return lines.map(function (l) {
      // one very long word: cut it so it never spills out
      while (l.length > 3 && measure(l, size, weight, font) > maxW + 1) l = l.slice(0, -2) + "…";
      return l;
    });
  }
  // an SVG <text> with one tspan per line; (x, y) is the first baseline
  function textBlock(parent, lines, x, y, lh, attrs) {
    var t = S("text", attrs, parent);
    lines.forEach(function (ln, i) {
      var s = S("tspan", { x: x, dy: i === 0 ? 0 : lh }, t);
      s.textContent = ln;
    });
    A(t, { y: y });
    return t;
  }
  function lineSpan(len, p) { return { "stroke-dasharray": len, "stroke-dashoffset": len * (1 - p) }; }

  // the icon set: 24 x 24, drawn with strokes. Names match ICONS in pipeline/visuals.py.
  var ICONS = {
    person: "M12 3a4 4 0 1 1 0 8 4 4 0 0 1 0-8z M4 21c0-4.4 3.6-8 8-8s8 3.6 8 8",
    people: "M9 4a3 3 0 1 1 0 6 3 3 0 0 1 0-6z M3 20c0-3.3 2.7-6 6-6s6 2.7 6 6 M17 5a3 3 0 0 1 0 6 M21 20c0-2.6-1.6-4.8-4-5.6",
    idea: "M9 18h6 M10 21h4 M12 3a6 6 0 0 0-3.5 10.9c.6.5 1 1.2 1 2.1h5c0-.9.4-1.6 1-2.1A6 6 0 0 0 12 3z",
    book: "M4 5a2 2 0 0 1 2-2h13v16H6a2 2 0 0 0-2 2V5z M4 19a2 2 0 0 1 2-2h13",
    document: "M6 3h8l5 5v13H6z M14 3v5h5 M9 13h7 M9 17h7",
    gear: "M12 9a3 3 0 1 1 0 6 3 3 0 0 1 0-6z M12 2v3 M12 19v3 M2 12h3 M19 12h3 M5 5l2 2 M17 17l2 2 M19 5l-2 2 M7 17l-2 2",
    chat: "M4 5h16v11H9l-5 4z",
    chart: "M4 20V4 M4 20h16 M8 16v-5 M12 16V8 M16 16v-3",
    database: "M5 6c0-1.7 3.1-3 7-3s7 1.3 7 3-3.1 3-7 3-7-1.3-7-3z M5 6v12c0 1.7 3.1 3 7 3s7-1.3 7-3V6 M5 12c0 1.7 3.1 3 7 3s7-1.3 7-3",
    lock: "M6 11h12v10H6z M8 11V7a4 4 0 0 1 8 0v4",
    search: "M10.5 3a7.5 7.5 0 1 1 0 15 7.5 7.5 0 0 1 0-15z M16 16l5 5",
    check: "M4 12l5 5L20 6",
    cross: "M5 5l14 14 M19 5L5 19",
    star: "M12 3l2.7 5.6 6.1.9-4.4 4.3 1 6.1L12 17l-5.4 2.9 1-6.1L3.2 9.5l6.1-.9z",
    clock: "M12 3a9 9 0 1 1 0 18 9 9 0 0 1 0-18z M12 7v5l3 2",
    cloud: "M7 18a4 4 0 0 1-.6-8A6 6 0 0 1 18 9a4.5 4.5 0 0 1-.5 9z",
    pill: "M4.5 15.5l11-11a4 4 0 0 1 5.7 5.7l-11 11a4 4 0 0 1-5.7-5.7z M9.5 8.5l6 6",
    heart: "M12 20s-8-5-8-11a4.5 4.5 0 0 1 8-2.8A4.5 4.5 0 0 1 20 9c0 6-8 11-8 11z",
    network: "M12 3a2.5 2.5 0 1 1 0 5 2.5 2.5 0 0 1 0-5z M5 16a2.5 2.5 0 1 1 0 5 2.5 2.5 0 0 1 0-5z M19 16a2.5 2.5 0 1 1 0 5 2.5 2.5 0 0 1 0-5z M11 8l-5 8 M13 8l5 8 M7.5 18.5h9",
    megaphone: "M3 10v4h4l8 5V5L7 10z M18 9a4 4 0 0 1 0 6",
    scale: "M12 3v18 M6 21h12 M5 7h14 M5 7l-3 7a3 3 0 0 0 6 0z M19 7l-3 7a3 3 0 0 0 6 0z",
    coin: "M12 3a9 9 0 1 1 0 18 9 9 0 0 1 0-18z M14.5 9a3 3 0 0 0-5 1.5c0 3 5 1.5 5 4.5a3 3 0 0 1-5 1.5 M12 6.5v1.5 M12 16v1.5",
    layers: "M12 3l9 4.5-9 4.5-9-4.5z M3 12l9 4.5 9-4.5 M3 16.5L12 21l9-4.5",
    chip: "M7 7h10v10H7z M10 10h4v4h-4z M9 3v4 M15 3v4 M9 17v4 M15 17v4 M3 9h4 M3 15h4 M17 9h4 M17 15h4",
    question: "M12 3a9 9 0 1 1 0 18 9 9 0 0 1 0-18z M9.5 9.5a2.5 2.5 0 1 1 3.5 2.3c-.7.4-1 1-1 1.7 M12 17v.5",
    pencil: "M4 20l1-4L16 5l3 3L8 19z M14 7l3 3",
    flask: "M9 3h6 M10 3v6L4.5 19a1.5 1.5 0 0 0 1.3 2.2h12.4a1.5 1.5 0 0 0 1.3-2.2L14 9V3 M7.5 15h9",
    target: "M12 3a9 9 0 1 1 0 18 9 9 0 0 1 0-18z M12 7a5 5 0 1 1 0 10 5 5 0 0 1 0-10z M12 11a1 1 0 1 1 0 2 1 1 0 0 1 0-2z",
    eye: "M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z M12 9a3 3 0 1 1 0 6 3 3 0 0 1 0-6z",
  };
  // an icon centred on (0, 0), `size` pixels wide, inside the group g
  function icon(g, name, size, cls) {
    var d = ICONS[name];
    if (!d) return null;
    var k = size / 24;
    return S("path", { d: d, class: cls || "v-icon", transform: "scale(" + k + ") translate(-12 -12)", "stroke-width": 1.9 / 1 }, g);
  }
  function arrowHead(parent, cls) { return S("path", { d: "M-7 -4.5 L1 0 L-7 4.5 z", class: cls || "v-arrow" }, parent); }
  function place(el, x, y, scale, rot) {
    el.setAttribute("transform", "translate(" + x.toFixed(1) + " " + y.toFixed(1) + ")" + (rot ? " rotate(" + rot.toFixed(1) + ")" : "") + (scale && scale !== 1 ? " scale(" + scale.toFixed(3) + ")" : ""));
  }
  function mkSvg(box, W, H) {
    return S("svg", { width: W, height: H, viewBox: "0 0 " + W + " " + H, "aria-hidden": "true", focusable: "false", class: "v-svg" }, box);
  }
  function mkCanvas(box, W, H) {
    var cv = document.createElement("canvas");
    var dpr = Math.min(window.devicePixelRatio || 1, 2);
    cv.width = Math.round(W * dpr);
    cv.height = Math.round(H * dpr);
    cv.className = "v-canvas";
    cv.setAttribute("aria-hidden", "true");
    box.appendChild(cv);
    var ctx = cv.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { cv: cv, ctx: ctx };
  }
  function roundRect(ctx, x, y, w, h, r) {
    r = Math.min(r, w / 2, h / 2);
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + w, y, x + w, y + h, r);
    ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r);
    ctx.arcTo(x, y, x + w, y, r);
    ctx.closePath();
  }
  function fmt(v) {
    var a = Math.abs(v);
    var s = a >= 100 ? v.toFixed(0) : a >= 10 ? v.toFixed(1) : v.toFixed(2);
    return s.indexOf(".") >= 0 ? s.replace(/0+$/, "").replace(/\.$/, "") : s;
  }

  // ---------------------------------------------------------------- flow
  // In a roomy box the drawing grows with it: bigger shapes and type, never smaller than base.
  function grow(W, H) { return W >= 520 ? clamp(Math.min(W / 560, H / 300), 1, 1.5) : 1; }

  function buildFlow(box, spec, W, H, c) {
    var nodes = arr(spec.nodes), n = nodes.length;
    var svg = mkSvg(box, W, H);
    var loop = !!spec.loop;
    var horizontal = W >= 520 || (W >= 440 && n <= 4);
    var gr = grow(W, H), fs = (W < 420 ? 12 : 13.5) * Math.min(gr, 1.25), pad = 14;
    var pos = [], r;
    if (horizontal) {
      var slot = (W - 2 * pad) / n;
      r = clamp(Math.min(slot * 0.3, (H - 80) / 2.4), 20, 34 * gr);
      var cy = loop ? H * 0.5 + 8 : H * 0.44;
      for (var i = 0; i < n; i++) pos.push({ x: pad + slot * (i + 0.5), y: cy });
    } else {
      var rowH = (H - 2 * pad) / n;
      r = clamp(rowH * 0.36, 14, 26);
      for (var j = 0; j < n; j++) pos.push({ x: pad + r + 4, y: pad + rowH * (j + 0.5) });
    }
    var edges = [], gEdges = S("g", null, svg), gNodes = S("g", null, svg), gLoop = S("g", null, svg);
    function edgeGeom(a, b) {
      var dx = b.x - a.x, dy = b.y - a.y, d = Math.sqrt(dx * dx + dy * dy) || 1;
      var ux = dx / d, uy = dy / d, gap = r + 4;
      return { x1: a.x + ux * gap, y1: a.y + uy * gap, x2: b.x - ux * (gap + 6), y2: b.y - uy * (gap + 6), ang: (Math.atan2(dy, dx) * 180) / Math.PI };
    }
    for (var e = 0; e < n - 1; e++) {
      var g = edgeGeom(pos[e], pos[e + 1]);
      var len = Math.sqrt(Math.pow(g.x2 - g.x1, 2) + Math.pow(g.y2 - g.y1, 2));
      var ln = S("line", { x1: g.x1, y1: g.y1, x2: g.x2, y2: g.y2, class: "v-edge" }, gEdges);
      var head = S("g", null, gEdges);
      arrowHead(head);
      edges.push({ g: g, len: len, line: ln, head: head, path: null });
    }
    // the loop-back arrow: an arc from the last step over the top to the first
    var back = null;
    if (loop && n > 2) {
      var a = pos[n - 1], b = pos[0], lift = horizontal ? 38 : 0, side = horizontal ? 0 : W - pad - 6 - a.x;
      var d = horizontal
        ? "M " + a.x + " " + (a.y - r - 4) + " C " + a.x + " " + (a.y - r - lift - 14) + " " + b.x + " " + (b.y - r - lift - 14) + " " + b.x + " " + (b.y - r - 8)
        : "M " + (a.x + r + 4) + " " + a.y + " C " + (a.x + r + side + 30) + " " + a.y + " " + (b.x + r + side + 30) + " " + b.y + " " + (b.x + r + 8) + " " + b.y;
      var p = S("path", { d: d, class: "v-edge v-edge-loop" }, gLoop);
      var plen = p.getTotalLength ? p.getTotalLength() : 200;
      var h2 = S("g", null, gLoop);
      arrowHead(h2);
      back = { path: p, len: plen, head: h2 };
    }
    var nodeEls = nodes.map(function (nd, i) {
      var gn = S("g", { class: "v-node-g" }, gNodes);
      var ring = S("circle", { r: r + 6, class: "v-ring", cx: 0, cy: 0 }, gn);
      S("circle", { r: r, class: "v-node", cx: 0, cy: 0 }, gn);
      var glyph = S("g", null, gn);
      if (nd.icon && ICONS[nd.icon]) icon(glyph, nd.icon, r * 1.0, "v-icon");
      else { var tn = S("text", { class: "v-num", "text-anchor": "middle", y: 5, "font-size": Math.max(13, r * 0.7) }, glyph); tn.textContent = String(i + 1); }
      var lw = horizontal ? (W - 2 * pad) / n - 8 : W - (pad + 2 * r + 4) - 16 - pad;
      var lines = wrap(str(nd.label), fs, 600, lw, horizontal || rowRoom() ? 2 : 1, c.font);
      var tx = horizontal ? 0 : r + 12, ty = horizontal ? r + 20 : -(lines.length - 1) * 8 + 4;
      var label = textBlock(gn, lines, tx, ty, fs + 2, { class: "v-label", "font-size": fs, "text-anchor": horizontal ? "middle" : "start" });
      return { g: gn, ring: ring, label: label };
    });
    function rowRoom() { return (H - 2 * pad) / n >= 44; }
    var packet = S("circle", { r: 6.5, class: "v-packet", cx: -50, cy: -50 }, svg);
    var m = n + (back ? 1 : 0), slotT = 1 / m;
    function render(t) {
      var active = -1;
      for (var i = 0; i < n; i++) if (t >= i * slotT - 1e-9) active = i;
      if (back && t >= n * slotT) active = n - 1; // the loop-back belongs to the last step
      nodeEls.forEach(function (ne, i) {
        var started = i <= active;
        var s = started ? 1 + 0.13 * Math.sin(Math.PI * seg(t, i * slotT, i * slotT + slotT * 0.5)) : 0.92;
        place(ne.g, pos[i].x, pos[i].y, s);
        A(ne.g, { opacity: started ? 1 : 0.4, class: "v-node-g" + (i === active ? " is-on" : started ? " is-done" : "") });
        ne.ring.setAttribute("opacity", i === active ? 1 : 0);
      });
      var dot = null;
      edges.forEach(function (ed, i) {
        var p = easeInOut(seg(t, i * slotT + slotT * 0.4, (i + 1) * slotT + 0.0001));
        if (i + 1 > active) p = i < active ? 1 : p;
        A(ed.line, lineSpan(ed.len, p));
        var hx = lerp(ed.g.x1, ed.g.x2, p) + 0, hy = lerp(ed.g.y1, ed.g.y2, p);
        place(ed.head, ed.g.x2 + 6 * Math.cos((ed.g.ang * Math.PI) / 180), ed.g.y2 + 6 * Math.sin((ed.g.ang * Math.PI) / 180), 1, ed.g.ang);
        ed.head.setAttribute("opacity", p > 0.97 ? 1 : 0);
        if (p > 0 && p < 1) dot = { x: hx, y: hy };
      });
      if (back) {
        var bp = easeInOut(seg(t, n * slotT + 0.02, 1));
        A(back.path, lineSpan(back.len, bp));
        var pt = back.path.getPointAtLength ? back.path.getPointAtLength(back.len * bp) : { x: 0, y: 0 };
        place(back.head, pt.x, pt.y, 1, 0);
        back.head.setAttribute("opacity", bp > 0.98 ? 1 : 0);
        if (bp > 0 && bp < 1) dot = { x: pt.x, y: pt.y };
      }
      if (dot) A(packet, { cx: dot.x, cy: dot.y, opacity: 1 }); else packet.setAttribute("opacity", 0);
      // the live caption: what the lit step does
      var nd = nodes[Math.max(0, active)] || {};
      return str(nd.detail) || str(nd.label);
    }
    return { duration: m * 1500, hold: 2200, loop: true, render: render };
  }

  // ---------------------------------------------------------------- scenario (old way / new way)
  function buildScenario(box, spec, W, H, c) {
    var svg = mkSvg(box, W, H);
    var sides = [
      { d: spec.before || {}, cls: "bad", fallback: "Before" },
      { d: spec.after || {}, cls: "good", fallback: "After" },
    ];
    var pad = 12, gap = 8, laneH = (H - gap - 4) / 2, tight = laneH < 126, roomy = laneH > 170;
    var fs = (W < 420 ? 11.5 : 12.5) * (roomy ? 1.2 : 1), lh = fs + 2;
    var lanes = sides.map(function (sd, li) {
      var d = sd.d, steps = arr(d.steps), k = steps.length, top = 2 + li * (laneH + gap);
      var g = S("g", null, svg);
      S("rect", { x: 1, y: top, width: W - 2, height: laneH, rx: 12, class: "v-lane v-lane-" + sd.cls }, g);
      var tl = S("text", { x: pad + 4, y: top + 20, class: "v-lane-label v-" + sd.cls, "font-size": fs + 1.5 }, g);
      tl.textContent = str(d.label) || sd.fallback;
      var slot = (W - 2 * pad) / k, ty = top + (roomy ? 66 : 44), xs = [];
      for (var i = 0; i < k; i++) xs.push(pad + slot * (i + 0.5));
      var track = S("line", { x1: xs[0], y1: ty, x2: xs[k - 1], y2: ty, class: "v-track" }, g);
      var prog = S("line", { x1: xs[0], y1: ty, x2: xs[0], y2: ty, class: "v-track-on v-" + sd.cls }, g);
      var marks = steps.map(function (s, i) {
        var mg = S("g", null, g);
        var cir = S("circle", { r: roomy ? 12 : 9, cx: 0, cy: 0, class: "v-mark" }, mg);
        var nt = S("text", { class: "v-mark-n", "text-anchor": "middle", y: roomy ? 5 : 4, "font-size": roomy ? 13 : 11 }, mg);
        nt.textContent = String(i + 1);
        place(mg, xs[i], ty, 1);
        var lines = wrap(str(s), fs, 500, slot - 8, tight ? 2 : 3, c.font);
        var lab = textBlock(g, lines, xs[i], ty + (roomy ? 32 : 25), lh, { class: "v-step", "font-size": fs, "text-anchor": "middle" });
        return { g: mg, cir: cir, lab: lab };
      });
      var runner = S("circle", { r: 7, cx: xs[0], cy: ty, class: "v-runner v-" + sd.cls }, g);
      var by = top + laneH - (tight ? 20 : roomy ? 34 : 24), bw = Math.min(roomy ? 190 : 150, W * 0.36);
      var metric = str(spec.metric);
      if (metric && !tight) { var mt = S("text", { x: pad + 4, y: by - 6, class: "v-metric", "font-size": 11 }, g); mt.textContent = metric; }
      S("rect", { x: pad + 4, y: by, width: bw, height: 10, rx: 5, class: "v-bar-bg" }, g);
      var fill = S("rect", { x: pad + 4, y: by, width: 0, height: 10, rx: 5, class: "v-bar v-" + sd.cls }, g);
      var ow = W - (pad + 4 + bw + 14) - pad;
      var olines = wrap(str(d.outcome), fs, 600, ow, 2, c.font);
      var out = textBlock(g, olines, pad + 4 + bw + 14, by + (olines.length > 1 ? 2 : 9), lh, { class: "v-outcome v-" + sd.cls, "font-size": fs });
      return { steps: steps, xs: xs, ty: ty, prog: prog, marks: marks, runner: runner, fill: fill, bw: bw, out: out, problem: d.problem_at, level: clamp(num(d.level, 50), 0, 100), label: str(d.label) || sd.fallback, outcome: str(d.outcome), cls: sd.cls };
    });
    function render(t) {
      var travel = seg(t, 0.04, 0.72);
      lanes.forEach(function (ln) {
        var k = ln.steps.length, u = easeInOut(travel) * (k - 1);
        var stuck = ln.problem !== null && ln.problem !== undefined && ln.problem !== "" ? num(ln.problem, -1) : -1;
        var wobble = 0;
        if (stuck >= 0 && u >= stuck) { u = stuck; wobble = travel >= 1 ? 0 : Math.sin(t * 90) * 1.6; }
        var x = k > 1 ? lerp(ln.xs[0], ln.xs[k - 1], u / (k - 1)) : ln.xs[0];
        A(ln.runner, { cx: x + wobble, cy: ln.ty, opacity: t < 0.03 ? 0 : 1 });
        A(ln.prog, { x2: x });
        ln.marks.forEach(function (mk, i) {
          var reached = u >= i - 0.02;
          var bad = stuck === i && u >= i;
          A(mk.cir, { class: "v-mark" + (reached ? " is-on v-" + ln.cls : "") + (bad ? " is-stuck" : "") });
          mk.lab.setAttribute("opacity", reached ? 1 : 0.45);
        });
        var fp = easeOut(seg(t, 0.74, 0.94));
        A(ln.fill, { width: Math.max(0, (ln.bw * ln.level * fp) / 100) });
        ln.out.setAttribute("opacity", seg(t, 0.8, 0.92));
      });
      if (t >= 0.8) return lanes[0].label + ": " + lanes[0].outcome + "  ·  " + lanes[1].label + ": " + lanes[1].outcome;
      var s0 = Math.min(lanes[0].steps.length - 1, Math.round(easeInOut(travel) * (lanes[0].steps.length - 1)));
      return lanes[0].label + ": " + lanes[0].steps[s0];
    }
    return { duration: 7200, hold: 2600, loop: true, render: render };
  }

  // ---------------------------------------------------------------- chart (canvas)
  function buildChart(box, spec, W, H, c) {
    var cvs = mkCanvas(box, W, H), ctx = cvs.ctx;
    var items = arr(spec.items).map(function (it) { return { label: str(it.label), value: num(it.value, 0) }; });
    var n = items.length, unit = str(spec.unit), shape = spec.shape === "line" ? "line" : "bars";
    var hl = spec.highlight === null || spec.highlight === undefined ? -1 : num(spec.highlight, -1);
    var title = str(spec.title), fs = (W < 420 ? 11.5 : 12.5) * Math.min(grow(W, H), 1.2);
    var maxV = Math.max.apply(null, items.map(function (i) { return i.value; })), minV = Math.min.apply(null, items.map(function (i) { return i.value; }));
    var top = title ? 30 : 14;
    function money(v) { return fmt(v) + (unit ? (unit.length <= 2 ? unit : " " + unit) : ""); }
    function text(s, x, y, size, weight, color, align) {
      ctx.font = (weight || 400) + " " + size + "px " + c.font;
      ctx.fillStyle = color;
      ctx.textAlign = align || "left";
      ctx.textBaseline = "alphabetic";
      ctx.fillText(s, x, y);
    }
    function render(t) {
      ctx.clearRect(0, 0, W, H);
      if (title) text(title, 6, 16, fs + 0.5, 700, c.ink);
      if (shape === "bars") {
        var vertical = W >= 480 && n <= 5;
        if (vertical) drawVerticalBars(t); else drawHorizontalBars(t);
      } else drawLine(t);
      return null;
    }
    function drawVerticalBars(t) {
      var left = 8, bottom = H - 44, plotH = bottom - top - 18, slot = (W - left - 8) / n, bw = Math.min(slot * 0.56, 90);
      var hi = maxV > 0 ? maxV : 1;
      ctx.strokeStyle = c.line; ctx.lineWidth = 1;
      [0, 0.5, 1].forEach(function (f) { var y = bottom - plotH * f; ctx.beginPath(); ctx.moveTo(left, y); ctx.lineTo(W - 8, y); ctx.stroke(); });
      items.forEach(function (it, i) {
        var p = easeOut(seg(t, 0.04 + (0.5 * i) / n, 0.5 + (0.5 * i) / n));
        var h = (plotH * it.value) / hi * p, x = left + slot * i + (slot - bw) / 2;
        ctx.fillStyle = i === hl ? c.accent : c.primary;
        roundRect(ctx, x, bottom - h, bw, Math.max(h, 0.5), 7); ctx.fill();
        if (p > 0.9) text(money(it.value), x + bw / 2, bottom - h - 6, fs + 1, 700, c.ink, "center");
        wrap(it.label, fs, 500, slot - 6, 2, c.font).forEach(function (ln, k) { text(ln, left + slot * (i + 0.5), bottom + 16 + k * (fs + 2), fs, i === hl ? 700 : 500, c.soft, "center"); });
      });
    }
    function drawHorizontalBars(t) {
      var labelW = Math.min(W * 0.4, 150), valW = 54, rowH = Math.min(46, (H - top - 8) / n), x0 = 8 + labelW + 8, hi = maxV > 0 ? maxV : 1;
      var barMax = W - x0 - valW - 4;
      items.forEach(function (it, i) {
        var y = top + rowH * i, p = easeOut(seg(t, 0.04 + (0.5 * i) / n, 0.5 + (0.5 * i) / n));
        var lines = wrap(it.label, fs, 500, labelW, 2, c.font);
        lines.forEach(function (ln, k) { text(ln, 8 + labelW, y + rowH / 2 + 4 + (k - (lines.length - 1) / 2) * (fs + 1), fs, i === hl ? 700 : 500, c.soft, "right"); });
        var bh = Math.min(22, rowH * 0.56), w = Math.max(1, (barMax * it.value) / hi * p);
        ctx.fillStyle = c.surface2; roundRect(ctx, x0, y + (rowH - bh) / 2, barMax, bh, bh / 2); ctx.fill();
        ctx.fillStyle = i === hl ? c.accent : c.primary; roundRect(ctx, x0, y + (rowH - bh) / 2, w, bh, bh / 2); ctx.fill();
        if (p > 0.9) text(money(it.value), x0 + w + 6, y + rowH / 2 + 4.5, fs + 1, 700, c.ink);
      });
    }
    function drawLine(t) {
      var left = 12, right = W - 14, bottom = H - 46, plotTop = top + 14;
      var span = maxV - minV || Math.abs(maxV) || 1;
      var lo = minV >= 0 && minV / (maxV || 1) < 0.5 ? 0 : minV - span * 0.2, hi = maxV + span * 0.15;
      function X(i) { return n === 1 ? (left + right) / 2 : lerp(left + 10, right - 10, i / (n - 1)); }
      function Y(v) { return lerp(bottom, plotTop, (v - lo) / (hi - lo || 1)); }
      ctx.strokeStyle = c.line; ctx.lineWidth = 1;
      [0, 0.5, 1].forEach(function (f) { var y = lerp(bottom, plotTop, f); ctx.beginPath(); ctx.moveTo(left, y); ctx.lineTo(right, y); ctx.stroke(); });
      var prog = easeInOut(seg(t, 0.05, 0.85)) * (n - 1), i;
      ctx.lineWidth = 3.5; ctx.lineJoin = "round"; ctx.lineCap = "round"; ctx.strokeStyle = c.primary;
      ctx.beginPath(); ctx.moveTo(X(0), Y(items[0].value));
      for (i = 1; i < n; i++) {
        var f = clamp(prog - (i - 1), 0, 1);
        if (f <= 0) break;
        ctx.lineTo(lerp(X(i - 1), X(i), f), lerp(Y(items[i - 1].value), Y(items[i].value), f));
      }
      ctx.stroke();
      var every = n > 6 && W < 480 ? 2 : 1;
      items.forEach(function (it, k) {
        if (prog < k - 0.02) return;
        var pop = easeOut(seg(prog - k, -0.05, 0.4)), r = (k === hl ? 7.5 : 5.5) * pop;
        ctx.fillStyle = k === hl ? c.accent : c.primary; ctx.strokeStyle = c.surface; ctx.lineWidth = 2;
        ctx.beginPath(); ctx.arc(X(k), Y(it.value), r, 0, 6.2832); ctx.fill(); ctx.stroke();
        if (pop > 0.8 && (k % every === 0 || k === hl)) text(money(it.value), X(k), Y(it.value) - 12, fs, 700, c.ink, "center");
        if (k % every === 0 || k === n - 1) wrap(it.label, fs - 0.5, 500, (right - left) / n - 4, 2, c.font).forEach(function (ln, q) { text(ln, X(k), bottom + 18 + q * (fs + 1), fs - 0.5, 500, c.soft, "center"); });
      });
    }
    return { duration: 2200, hold: 0, loop: false, render: render };
  }

  // ---------------------------------------------------------------- map
  function buildMap(box, spec, W, H, c) {
    var svg = mkSvg(box, W, H);
    var nodes = arr(spec.nodes).map(function (n) { return str(n.label); }), n = nodes.length;
    var links = arr(spec.links).map(function (l) { return { a: num(l.from, 0), b: num(l.to, 0), label: str(l.label) }; }).filter(function (l) { return l.a < n && l.b < n && l.a !== l.b; });
    var fs = (W < 460 ? 11.5 : 13) * Math.min(grow(W, H), 1.15), pad = 10;
    var deg = nodes.map(function () { return 0; });
    links.forEach(function (l) { deg[l.a]++; deg[l.b]++; });
    var hub = 0;
    deg.forEach(function (d, i) { if (d > deg[hub]) hub = i; });
    var bw = clamp(W / 3.1, 90, 170), others = [];
    for (var i = 0; i < n; i++) if (i !== hub) others.push(i);
    var sizes = nodes.map(function (label) {
      var lines = wrap(label, fs, 600, bw - 16, 3, c.font);
      return { lines: lines, w: bw, h: lines.length * (fs + 2) + 16 };
    });
    var cx = W / 2, cy = H / 2;
    var rx = Math.max(40, W / 2 - bw / 2 - pad), ry = Math.max(30, H / 2 - 24 - pad);
    var pos = [];
    pos[hub] = { x: cx, y: cy };
    others.forEach(function (idx, k) {
      var ang = -Math.PI / 2 + (2 * Math.PI * k) / others.length + (others.length % 2 === 0 ? Math.PI / others.length : 0);
      pos[idx] = { x: cx + rx * Math.cos(ang), y: cy + ry * Math.sin(ang) };
    });
    var order = [hub].concat(others);
    var rank = {};
    order.forEach(function (idx, k) { rank[idx] = k; });
    function clip(a, b, sa) {
      var dx = b.x - a.x, dy = b.y - a.y;
      var kx = dx ? sa.w / 2 / Math.abs(dx) : 1e9, ky = dy ? sa.h / 2 / Math.abs(dy) : 1e9;
      var k = Math.min(kx, ky);
      return { x: a.x + dx * k, y: a.y + dy * k };
    }
    var gE = S("g", null, svg), gN = S("g", null, svg), gL = S("g", null, svg);
    var eEls = links.map(function (l) {
      var p1 = clip(pos[l.a], pos[l.b], sizes[l.a]), p2 = clip(pos[l.b], pos[l.a], sizes[l.b]);
      var dx = p2.x - p1.x, dy = p2.y - p1.y, d = Math.sqrt(dx * dx + dy * dy) || 1, ux = dx / d, uy = dy / d;
      var x1 = p1.x + ux * 3, y1 = p1.y + uy * 3, x2 = p2.x - ux * 9, y2 = p2.y - uy * 9;
      var line = S("line", { x1: x1, y1: y1, x2: x2, y2: y2, class: "v-edge" }, gE);
      var head = S("g", null, gE);
      arrowHead(head);
      place(head, p2.x - ux * 3, p2.y - uy * 3, 1, (Math.atan2(dy, dx) * 180) / Math.PI);
      var lab = null;
      if (l.label) {
        lab = S("text", { x: (x1 + x2) / 2, y: (y1 + y2) / 2 + 4, class: "v-edge-label", "text-anchor": "middle", "font-size": fs - 1.5 }, gL);
        lab.textContent = l.label;
      }
      return { l: l, line: line, head: head, lab: lab, len: d, x1: x1, y1: y1, x2: x2, y2: y2 };
    });
    var nEls = nodes.map(function (label, i) {
      var g = S("g", { class: "v-map-node" + (i === hub ? " is-hub" : "") }, gN);
      S("rect", { x: -sizes[i].w / 2, y: -sizes[i].h / 2, width: sizes[i].w, height: sizes[i].h, rx: 11, class: "v-node-rect" }, g);
      var tb = sizes[i].lines.length;
      textBlock(g, sizes[i].lines, 0, -((tb - 1) * (fs + 2)) / 2 + fs * 0.35, fs + 2, { class: "v-label", "font-size": fs, "text-anchor": "middle" });
      place(g, pos[i].x, pos[i].y, 1);
      return g;
    });
    var packet = S("circle", { r: 5.5, class: "v-packet", cx: -50, cy: -50 }, svg);
    var m = Math.max(1, eEls.length);
    function render(t) {
      var appear = 0.62;
      nEls.forEach(function (g, i) {
        var s0 = 0.03 + (0.5 * rank[i]) / n, p = easeOut(seg(t, s0, s0 + 0.1));
        A(g, { opacity: p });
        place(g, pos[i].x, pos[i].y, 0.7 + 0.3 * p);
      });
      var dot = null;
      eEls.forEach(function (e, k) {
        var s0 = 0.03 + (0.5 * Math.max(rank[e.l.a], rank[e.l.b])) / n + 0.05, p = easeInOut(seg(t, s0, s0 + 0.1));
        A(e.line, lineSpan(e.len, p));
        e.head.setAttribute("opacity", p > 0.97 ? 1 : 0);
        if (e.lab) e.lab.setAttribute("opacity", seg(p, 0.5, 1));
        var q = seg(t, appear + (0.38 * k) / m, appear + (0.38 * (k + 1)) / m);
        if (q > 0 && q < 1) dot = { x: lerp(e.x1, e.x2, q), y: lerp(e.y1, e.y2, q) };
      });
      if (dot) A(packet, { cx: dot.x, cy: dot.y, opacity: 1 }); else packet.setAttribute("opacity", 0);
      return null;
    }
    return { duration: 3600 + n * 350, hold: 2600, loop: true, render: render };
  }

  // ---------------------------------------------------------------- anatomy
  function buildAnatomy(box, spec, W, H, c) {
    var svg = mkSvg(box, W, H);
    var parts = arr(spec.parts), n = parts.length, center = str(spec.center);
    var gr = grow(W, H), fs = (W < 420 ? 11.5 : 13) * Math.min(gr, 1.25), pad = 10;
    var bw = clamp(W * 0.32, 96, 200), bh = clamp(H * 0.46, 64, 130 * gr), bx = W / 2, by = H / 2;
    var block = S("g", null, svg);
    var rect = S("rect", { x: -bw / 2, y: -bh / 2, width: bw, height: bh, rx: 18, class: "v-block" }, block);
    var clines = wrap(center, fs + 2, 700, bw - 20, 3, c.font);
    textBlock(block, clines, 0, -((clines.length - 1) * (fs + 4)) / 2 + fs * 0.4, fs + 4, { class: "v-block-label", "font-size": fs + 2, "text-anchor": "middle" });
    place(block, bx, by, 1);
    var sideW = (W - bw) / 2 - 22;
    var left = [], right = [];
    parts.forEach(function (p, i) { (i % 2 === 0 ? left : right).push(i); });
    var els = [];
    [left, right].forEach(function (list, sideIdx) {
      list.forEach(function (pi, k) {
        var y = pad + ((H - 2 * pad) * (k + 0.5)) / list.length;
        var onLeft = sideIdx === 0;
        var dotX = onLeft ? pad + sideW + 8 : W - pad - sideW - 8;
        var tx = onLeft ? dotX - 22 : dotX + 22;
        var ty = clamp(y, by - bh / 2 + 12, by + bh / 2 - 12);
        var ex = onLeft ? bx - bw / 2 : bx + bw / 2;
        var line = S("line", { x1: dotX, y1: y, x2: ex, y2: ty, class: "v-edge" }, svg);
        var len = Math.sqrt(Math.pow(ex - dotX, 2) + Math.pow(ty - y, 2));
        var end = S("circle", { cx: ex, cy: ty, r: 4.5, class: "v-end" }, svg);
        var g = S("g", null, svg);
        S("circle", { cx: dotX, cy: y, r: 11, class: "v-badge" }, g);
        var bn = S("text", { x: dotX, y: y + 4, class: "v-badge-n", "text-anchor": "middle", "font-size": 11.5 }, g);
        bn.textContent = String(pi + 1);
        var lines = wrap(str(parts[pi].label), fs, 600, sideW - 12, 3, c.font);
        textBlock(g, lines, tx, y - ((lines.length - 1) * (fs + 2)) / 2 + fs * 0.35, fs + 2, { class: "v-label", "font-size": fs, "text-anchor": onLeft ? "end" : "start" });
        els.push({ i: pi, line: line, len: len, end: end, g: g });
      });
    });
    els.sort(function (a, b) { return a.i - b.i; });
    function render(t) {
      var slot = 0.84 / n, shown = -1;
      A(rect, { class: "v-block" + (t < 0.05 ? "" : " is-on") });
      place(block, bx, by, 1 + 0.015 * Math.sin(t * 40));
      els.forEach(function (e, k) {
        var s0 = 0.06 + slot * k, p = easeOut(seg(t, s0, s0 + slot * 0.7));
        A(e.line, lineSpan(e.len, p));
        e.end.setAttribute("opacity", p > 0.95 ? 1 : 0);
        e.g.setAttribute("opacity", seg(t, s0, s0 + slot * 0.5));
        if (t >= s0) shown = k;
      });
      return shown >= 0 ? str(parts[shown].note) || str(parts[shown].label) : null;
    }
    return { duration: n * 1400 + 800, hold: 3200, loop: true, render: render };
  }

  // ---------------------------------------------------------------- timeline
  function buildTimeline(box, spec, W, H, c) {
    var svg = mkSvg(box, W, H);
    var ev = arr(spec.events), n = ev.length, pad = 14, fs = (W < 420 ? 11.5 : 13) * Math.min(grow(W, H), 1.25);
    var horizontal = W >= 560, pts = [], els = [], line;
    if (horizontal) {
      var slot = (W - 2 * pad) / n, y = H / 2;
      line = S("line", { x1: pad + slot * 0.5 - 10, y1: y, x2: pad + slot * (n - 0.5) + 10, y2: y, class: "v-track" }, svg);
      var prog = S("line", { x1: pad + slot * 0.5 - 10, y1: y, x2: pad + slot * 0.5 - 10, y2: y, class: "v-track-on v-good" }, svg);
      ev.forEach(function (e, i) {
        var x = pad + slot * (i + 0.5), up = i % 2 === 0, w = Math.min(slot * 1.7, 170);
        var g = S("g", null, svg);
        var dot = S("circle", { cx: x, cy: y, r: 8, class: "v-dot" }, svg);
        var when = S("text", { x: x, y: up ? y - 22 - 2 * (fs + 2) - 6 : y + 30, class: "v-when", "text-anchor": "middle", "font-size": fs }, g);
        when.textContent = str(e.when);
        var lines = wrap(str(e.label), fs, 500, w, 2, c.font);
        textBlock(g, lines, x, up ? y - 22 - (lines.length - 1) * (fs + 2) : y + 30 + fs + 4, fs + 2, { class: "v-label", "font-size": fs, "text-anchor": "middle" });
        if (up) when.setAttribute("y", y - 22 - lines.length * (fs + 2) - 4);
        els.push({ x: x, dot: dot, g: g, y: y, up: up });
      });
      pts = els.map(function (e) { return e.x; });
      var x0 = pad + slot * 0.5 - 10;
      return {
        duration: n * 1100 + 600, hold: 3000, loop: true,
        render: function (t) {
          var p = easeInOut(seg(t, 0.03, 0.9)), shown = -1;
          A(prog, { x2: lerp(x0, pts[n - 1], p) });
          els.forEach(function (e, i) {
            var reached = p >= (i / Math.max(1, n - 1)) - 0.001 && t > 0.03, pop = easeOut(seg(p * (n - 1) - i, -0.05, 0.5));
            A(e.dot, { r: reached ? 8 * (0.5 + 0.5 * pop) : 5, class: "v-dot" + (reached ? " is-on" : "") });
            e.g.setAttribute("opacity", reached ? pop : 0);
            if (reached) shown = i;
          });
          return shown >= 0 ? str(ev[shown].detail) || str(ev[shown].label) : null;
        },
      };
    }
    var rowH = (H - 2 * pad) / n, x = pad + 14;
    line = S("line", { x1: x, y1: pad + rowH * 0.5, x2: x, y2: pad + rowH * (n - 0.5), class: "v-track" }, svg);
    var prog2 = S("line", { x1: x, y1: pad + rowH * 0.5, x2: x, y2: pad + rowH * 0.5, class: "v-track-on v-good" }, svg);
    ev.forEach(function (e, i) {
      var yy = pad + rowH * (i + 0.5), g = S("g", null, svg);
      var dot = S("circle", { cx: x, cy: yy, r: 8, class: "v-dot" }, svg);
      var when = S("text", { x: x + 22, y: yy - (rowH > 40 ? 3 : 0) + 1, class: "v-when", "font-size": fs }, g);
      when.textContent = str(e.when);
      if (rowH > 38) textBlock(g, wrap(str(e.label), fs - 0.5, 500, W - x - 34, 1, c.font), x + 22, yy + fs + 2, fs + 2, { class: "v-label", "font-size": fs - 0.5 });
      else when.textContent = (str(e.when) + " " + str(e.label)).slice(0, 44);
      els.push({ dot: dot, g: g, y: yy });
    });
    var y0 = pad + rowH * 0.5, y1 = pad + rowH * (n - 0.5);
    return {
      duration: n * 1100 + 600, hold: 3000, loop: true,
      render: function (t) {
        var p = easeInOut(seg(t, 0.03, 0.9)), shown = -1;
        A(prog2, { y2: lerp(y0, y1, p) });
        els.forEach(function (e, i) {
          var reached = p >= i / Math.max(1, n - 1) - 0.001 && t > 0.03, pop = easeOut(seg(p * (n - 1) - i, -0.05, 0.5));
          A(e.dot, { r: reached ? 8 * (0.5 + 0.5 * pop) : 5, class: "v-dot" + (reached ? " is-on" : "") });
          e.g.setAttribute("opacity", reached ? pop : 0);
          if (reached) shown = i;
        });
        return shown >= 0 ? str(ev[shown].detail) || str(ev[shown].label) : null;
      },
    };
  }

  // ---------------------------------------------------------------- scene
  function buildScene(box, spec, W, H, c) {
    var svg = mkSvg(box, W, H);
    var actors = arr(spec.actors), beats = arr(spec.beats), n = actors.length, m = beats.length;
    var gr = grow(W, H), fs = (W < 420 ? 11.5 : 13) * Math.min(gr, 1.25), pad = 12, slot = (W - 2 * pad) / n;
    var r = clamp(Math.min(slot * 0.28, (H - 70) / 3), 22, 40 * gr), cy = H * 0.42 + 4;
    var gA = S("g", null, svg), gArrows = S("g", null, svg);
    var pos = actors.map(function (a, i) { return { x: pad + slot * (i + 0.5), y: cy }; });
    var aEls = actors.map(function (a, i) {
      var g = S("g", null, gA);
      var ring = S("circle", { r: r + 7, class: "v-ring" }, g);
      S("circle", { r: r, class: "v-node" }, g);
      icon(g, a.icon, r * 1.0, "v-icon");
      var lines = wrap(str(a.label), fs, 600, slot - 8, 2, c.font);
      textBlock(g, lines, 0, r + 20, fs + 2, { class: "v-label", "font-size": fs, "text-anchor": "middle" });
      place(g, pos[i].x, pos[i].y, 1);
      return { g: g, ring: ring };
    });
    var arrows = beats.map(function (b) {
      var pr = arr(b.arrow);
      if (pr.length !== 2) return null;
      var a = pos[pr[0]], z = pos[pr[1]];
      if (!a || !z) return null;
      var dir = z.x > a.x ? 1 : -1, x1 = a.x + dir * (r + 6), x2 = z.x - dir * (r + 14), lift = Math.min(46, Math.abs(x2 - x1) * 0.28 + 14);
      var d = "M " + x1 + " " + (cy - 6) + " Q " + (x1 + x2) / 2 + " " + (cy - 6 - lift) + " " + x2 + " " + (cy - 6);
      var p = S("path", { d: d, class: "v-edge" }, gArrows), len = p.getTotalLength ? p.getTotalLength() : 100;
      var head = S("g", null, gArrows);
      arrowHead(head);
      return { path: p, len: len, head: head, dir: dir };
    });
    var packet = S("circle", { r: 6.5, class: "v-packet", cx: -50, cy: -50 }, svg);
    var dots = beats.map(function (b, i) {
      return S("circle", { cx: W / 2 + (i - (m - 1) / 2) * 16, cy: H - 14, r: 4, class: "v-pager" }, svg);
    });
    function render(t) {
      var cur = clamp(Math.floor(t * m - 1e-9), 0, m - 1);
      if (t >= 1) cur = m - 1;
      var local = t >= 1 ? 1 : t * m - cur, focus = arr(beats[cur].focus);
      aEls.forEach(function (a, i) {
        var on = focus.indexOf(i) !== -1;
        place(a.g, pos[i].x, pos[i].y, on ? 1 + 0.1 * Math.sin(Math.PI * clamp(local * 1.6, 0, 1)) : 1);
        a.ring.setAttribute("opacity", on ? 1 : 0);
        A(a.g, { opacity: focus.length && !on ? 0.62 : 1 });
      });
      var dot = null;
      arrows.forEach(function (ar, i) {
        if (!ar) return;
        var p = i < cur ? 1 : i === cur ? easeInOut(seg(local, 0.1, 0.85)) : 0;
        A(ar.path, lineSpan(ar.len, p));
        var pt = ar.path.getPointAtLength ? ar.path.getPointAtLength(ar.len * p) : { x: 0, y: 0 };
        var pt2 = ar.path.getPointAtLength ? ar.path.getPointAtLength(Math.min(ar.len, ar.len * p + 1)) : pt;
        place(ar.head, pt.x, pt.y, 1, (Math.atan2(pt2.y - pt.y, pt2.x - pt.x) * 180) / Math.PI + (ar.dir < 0 && p >= 1 ? 0 : 0));
        ar.head.setAttribute("opacity", p > 0.97 ? (i === cur ? 1 : 0.4) : 0);
        ar.path.setAttribute("opacity", i === cur ? 1 : 0.35);
        if (i === cur && p > 0 && p < 1) dot = pt;
      });
      if (dot) A(packet, { cx: dot.x, cy: dot.y, opacity: 1 }); else packet.setAttribute("opacity", 0);
      dots.forEach(function (d, i) { A(d, { class: "v-pager" + (i === cur ? " is-on" : "") }); });
      return str(beats[cur].text);
    }
    return { duration: m * 2300, hold: 1800, loop: true, render: render };
  }

  // ---------------------------------------------------------------- simulator (canvas + slider)
  function buildSimulator(box, spec, W, H, c, inst) {
    var rowH = 52, ch = Math.max(80, H - rowH);
    var cvs = mkCanvas(box, W, ch), ctx = cvs.ctx;
    var knob = spec.knob || {}, meters = arr(spec.meters), readout = arr(spec.readout).map(str).filter(Boolean);
    var fs = W < 420 ? 12 : 13.5;
    var row = document.createElement("div");
    row.className = "sim-row";
    var lo = document.createElement("span"), hi = document.createElement("span"), input = document.createElement("input");
    lo.textContent = str(knob.low); hi.textContent = str(knob.high);
    input.type = "range"; input.min = "0"; input.max = "100"; input.step = "1"; input.value = String(inst.simValue === undefined ? 50 : inst.simValue);
    input.setAttribute("aria-label", str(knob.label) + ": slide to change it");
    row.appendChild(lo); row.appendChild(input); row.appendChild(hi);
    var hint = document.createElement("div");
    hint.className = "sim-knob";
    hint.textContent = str(knob.label);
    box.appendChild(hint); box.appendChild(row);
    var shown = meters.map(function () { return 0; });
    var target = function () { return clamp(num(input.value, 50), 0, 100) / 100; };
    var raf = 0;
    function goal(i, k) { return lerp(num(meters[i].at_low, 0), num(meters[i].at_high, 100), k); }
    function draw(k) {
      ctx.clearRect(0, 0, W, ch);
      var unit = Math.min(118, (ch - 8) / meters.length), bh = clamp(unit * 0.3, 14, 34), used = unit * meters.length, top = Math.max(4, (ch - used) / 2);
      var fsz = fs * Math.min(grow(W, H), 1.2);
      meters.forEach(function (m, i) {
        var y = top + unit * i, v = clamp(shown[i], 0, 100);
        ctx.font = "600 " + fsz + "px " + c.font; ctx.textAlign = "left"; ctx.textBaseline = "alphabetic"; ctx.fillStyle = c.ink;
        ctx.fillText(str(m.label), 6, y + fsz + 2);
        var by = y + fsz + 14, bw = W - 12 - 56;
        ctx.fillStyle = c.surface2; roundRect(ctx, 6, by, bw, bh, bh / 2); ctx.fill();
        var grad = ctx.createLinearGradient(6, 0, 6 + bw, 0);
        grad.addColorStop(0, c.primary); grad.addColorStop(1, c.accent);
        ctx.fillStyle = grad; roundRect(ctx, 6, by, Math.max(bh, (bw * v) / 100), bh, bh / 2); ctx.fill();
        ctx.fillStyle = c.ink; ctx.textAlign = "right"; ctx.font = "700 " + (fsz + 5) + "px " + c.font;
        ctx.fillText(Math.round(v) + "", W - 8, by + bh / 2 + (fsz + 5) * 0.35);
      });
    }
    function caption() {
      if (!readout.length) return null;
      var k = target(), idx = readout.length === 1 ? 0 : Math.min(readout.length - 1, Math.floor(k * readout.length * 0.999));
      return readout[idx];
    }
    function step() {
      raf = 0;
      var k = target(), moving = false;
      shown = shown.map(function (v, i) {
        var g = goal(i, k), nv = reduced() ? g : v + (g - v) * 0.2;
        if (Math.abs(g - nv) > 0.25) moving = true; else nv = g;
        return nv;
      });
      draw(k);
      inst.setCaption(caption());
      if (moving) raf = window.requestAnimationFrame(step);
    }
    function kick() { if (!raf) raf = window.requestAnimationFrame(step); }
    input.addEventListener("input", function () { inst.touched = true; inst.simValue = num(input.value, 50); kick(); });
    var startK = target();
    shown = meters.map(function (m, i) { return goal(i, startK) * 0; });
    var sweep = [50, 12, 88, 50];
    return {
      duration: 4200, hold: 0, loop: false, interactive: true,
      render: function (t) {
        if (!inst.touched && !reduced() && t < 1) {
          var seg3 = clamp(t * 3, 0, 2.999), i = Math.floor(seg3), f = easeInOut(seg3 - i);
          input.value = String(Math.round(lerp(sweep[i], sweep[i + 1], f)));
        } else if (!inst.touched && t >= 1) input.value = "50";
        var k = target();
        shown = shown.map(function (v, i) { return reduced() || t >= 1 || inst.touched ? goal(i, k) : lerp(v, goal(i, k), 0.35); });
        draw(k);
        return caption();
      },
      destroy: function () { if (raf) window.cancelAnimationFrame(raf); raf = 0; },
    };
  }

  var BUILD = { flow: buildFlow, scenario: buildScenario, chart: buildChart, map: buildMap, anatomy: buildAnatomy, timeline: buildTimeline, scene: buildScene, simulator: buildSimulator };

  // ---------------------------------------------------------------- the engine: one per figure
  var all = [];
  function Viz(fig) {
    this.fig = fig;
    this.type = fig.getAttribute("data-viz");
    try { this.spec = JSON.parse(fig.getAttribute("data-spec") || "{}"); } catch (e) { this.spec = null; }
    this.box = fig.querySelector("[data-viz-box]");
    this.cap = fig.querySelector("[data-viz-cap]");
    this.defaultCap = this.cap ? this.cap.textContent : "";
    this.toggleBtn = fig.querySelector("[data-viz-toggle]");
    this.active = false;
    this.paused = false;
    this.pos = 0;
    this.raf = 0;
    this.last = 0;
    this.comp = null;
    this.W = 0;
    this.H = 0;
    this.touched = false;
    var self = this;
    this.tick = function (now) { self.frame(now); };
    if (this.toggleBtn) this.toggleBtn.addEventListener("click", function () { self.paused = !self.paused; self.paint(); if (!self.paused) self.schedule(); });
    var replay = fig.querySelector("[data-viz-replay]");
    if (replay) replay.addEventListener("click", function () { self.touched = false; self.pos = 0; self.paused = false; self.paint(); self.schedule(); });
  }
  Viz.prototype.paint = function () {
    var b = this.toggleBtn;
    if (!b) return;
    b.setAttribute("aria-pressed", this.paused ? "false" : "true");
    b.textContent = this.paused ? "Play" : "Pause";
    b.setAttribute("aria-label", this.paused ? "Play the animation" : "Pause the animation");
  };
  Viz.prototype.setCaption = function (text) {
    if (!this.cap) return;
    var s = text || this.defaultCap || "";
    if (this.cap.textContent !== s) this.cap.textContent = s;
    this.cap.hidden = !s;
  };
  Viz.prototype.build = function () {
    if (!this.spec || !this.box || !BUILD[this.type]) return false;
    var W = Math.round(this.box.clientWidth), H = Math.round(this.box.clientHeight);
    if (W < 80 || H < 80) return false;
    if (this.comp && this.comp.destroy) this.comp.destroy();
    while (this.box.firstChild) this.box.removeChild(this.box.firstChild);
    this.W = W; this.H = H;
    try {
      this.comp = BUILD[this.type](this.box, this.spec, W, H, colors(), this);
    } catch (err) {
      this.comp = null;
      if (window.console) console.error("illustration failed", this.type, err);
      return false;
    }
    this.fig.setAttribute("data-ready", "");
    if (reduced()) this.fig.setAttribute("data-static", ""); else this.fig.removeAttribute("data-static");
    return true;
  };
  Viz.prototype.draw = function () {
    if (!this.comp) return;
    var dur = this.comp.duration || 1;
    var t = clamp(this.pos / dur, 0, 1);
    var cap = this.comp.render(t);
    if (!this.comp.interactive || cap !== undefined) this.setCaption(cap);
  };
  Viz.prototype.schedule = function () {
    if (!this.raf && this.active && !this.paused && this.comp && !reduced()) {
      this.last = 0;
      this.raf = window.requestAnimationFrame(this.tick);
    }
  };
  Viz.prototype.frame = function (now) {
    this.raf = 0;
    if (!this.active || this.paused || !this.comp) return;
    var dt = this.last ? Math.min(now - this.last, 60) : 16;
    this.last = now;
    var total = (this.comp.duration || 1) + (this.comp.hold || 0);
    this.pos += dt;
    if (this.pos >= total) {
      if (this.comp.loop) this.pos = 0;
      else { this.pos = this.comp.duration; this.draw(); return; }
    }
    this.draw();
    this.raf = window.requestAnimationFrame(this.tick);
  };
  Viz.prototype.activate = function () {
    this.active = true;
    this.paused = false;
    this.touched = false;
    this.paint();
    if (!this.comp) this.build();
    if (!this.comp) return;
    this.pos = reduced() ? this.comp.duration : 0;
    this.draw();
    this.schedule();
  };
  Viz.prototype.deactivate = function () {
    this.active = false;
    if (this.raf) window.cancelAnimationFrame(this.raf);
    this.raf = 0;
  };
  Viz.prototype.rebuild = function () {
    var was = this.pos;
    if (!this.build()) return;
    this.pos = this.active ? was : 0;
    if (!this.active && this.comp) this.pos = reduced() ? this.comp.duration : 0;
    this.draw();
    this.schedule();
  };

  var pending = 0;
  function onResize() {
    if (pending) return;
    pending = window.requestAnimationFrame(function () {
      pending = 0;
      all.forEach(function (v) {
        var W = Math.round(v.box.clientWidth), H = Math.round(v.box.clientHeight);
        if (!v.comp || Math.abs(W - v.W) > 2 || Math.abs(H - v.H) > 2) { if (W >= 80 && H >= 80) v.rebuild(); }
      });
    });
  }

  var api = {
    // find every figure under `scope`, make it ready, and return how many were found
    mountAll: function (scope) {
      var figs = Array.prototype.slice.call(scope.querySelectorAll("[data-viz]"));
      figs.forEach(function (f) {
        var v = new Viz(f);
        f.vizInstance = v;
        all.push(v);
        v.build();
        if (v.comp) { v.pos = reduced() ? v.comp.duration : 0; v.draw(); }
      });
      return figs.length;
    },
    show: function (slide) {
      Array.prototype.forEach.call(slide.querySelectorAll("[data-viz]"), function (f) { if (f.vizInstance) f.vizInstance.activate(); });
    },
    hide: function (slide) {
      Array.prototype.forEach.call(slide.querySelectorAll("[data-viz]"), function (f) { if (f.vizInstance) f.vizInstance.deactivate(); });
    },
    refresh: onResize,
    icons: Object.keys(ICONS),
  };
  window.PaperbriefViz = api;

  window.addEventListener("resize", onResize);
  if (window.ResizeObserver) {
    var ro = new window.ResizeObserver(onResize);
    document.addEventListener("DOMContentLoaded", function () {
      Array.prototype.forEach.call(document.querySelectorAll("[data-viz-box]"), function (b) { ro.observe(b); });
    });
  }
  // a change of theme or of the motion setting redraws everything
  if (window.MutationObserver) {
    new window.MutationObserver(function () { all.forEach(function (v) { v.rebuild(); }); }).observe(root, { attributes: true, attributeFilter: ["data-theme", "data-motion"] });
  }
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(function () { all.forEach(function (v) { v.rebuild(); }); });
  cssRoot = null;
})();
