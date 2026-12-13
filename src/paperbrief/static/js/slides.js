(function () {
  "use strict";
  // The slide player. It only toggles classes and data- attributes, and sets CSS custom
  // properties through the CSSOM (no inline styles in the markup, no HTML built from text).
  var player = document.querySelector("[data-player]");
  if (!player) return;
  var root = document.documentElement;
  var slides = Array.prototype.slice.call(player.querySelectorAll("[data-slide]"));
  var total = slides.length;
  if (!total) return;

  var live = player.querySelector("[data-live]");
  var count = player.querySelector("[data-count]");
  var bar = player.querySelector("[data-progress]");
  var prevBtn = player.querySelector("[data-prev]");
  var nextBtn = player.querySelector(".player-bar [data-next]");
  var stage = player.querySelector("[data-stage]");
  var sections = Array.prototype.slice.call(player.querySelectorAll("[data-sec]"));
  var current = -1;
  var timers = [];

  function reducedMotion() {
    return (
      root.getAttribute("data-motion") === "reduced" ||
      (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches)
    );
  }
  function clearTimers() {
    timers.forEach(function (t) { clearInterval(t); });
    timers = [];
  }

  // ---- demos: looping, playable, and paused when the person prefers less motion
  function setupSteps(demo) {
    var steps = Array.prototype.slice.call(demo.querySelectorAll("[data-step]"));
    var toks = Array.prototype.slice.call(demo.querySelectorAll("[data-tok]"));
    var at = -1;
    function show(i) {
      at = i;
      steps.forEach(function (s, k) {
        s.classList.toggle("is-on", k === i);
        s.classList.toggle("is-done", k < i);
      });
      var lit = (i >= 0 && steps[i] ? steps[i].getAttribute("data-hl") || "" : "").split(" ");
      toks.forEach(function (t) {
        t.classList.toggle("is-hl", lit.indexOf(t.getAttribute("data-tok")) !== -1);
      });
    }
    function tick() { show(at + 1 >= steps.length ? -1 : at + 1); } // loops back to the start
    return { show: show, tick: tick, every: 1900, reset: function () { show(-1); }, steps: steps };
  }

  function setupCompare(demo) {
    var cmp = demo.querySelector("[data-cmp]");
    var range = demo.querySelector("[data-cmp-range]");
    function set(v) {
      cmp.style.setProperty("--split", v + "%");
      range.value = v;
    }
    var v = 50, dir = 1;
    range.addEventListener("input", function () {
      demo.setAttribute("data-touched", "");
      cmp.style.setProperty("--split", range.value + "%");
    });
    set(50);
    return {
      every: 60,
      tick: function () {
        if (demo.hasAttribute("data-touched")) return;
        v += dir * 1;
        if (v >= 80) dir = -1;
        if (v <= 20) dir = 1;
        set(v);
      },
      reset: function () { v = 50; dir = 1; demo.removeAttribute("data-touched"); set(50); },
    };
  }

  var demos = [];
  slides.forEach(function (slide, index) {
    var demo = slide.querySelector("[data-demo]");
    if (!demo) return;
    var kind = demo.getAttribute("data-demo-kind");
    var api = kind === "compare" ? setupCompare(demo) : setupSteps(demo);
    var toggle = demo.querySelector("[data-demo-toggle]");
    var replay = demo.querySelector("[data-demo-restart]");
    var entry = { index: index, api: api, demo: demo, playing: !reducedMotion(), toggle: toggle };
    function paint() {
      if (!toggle) return;
      toggle.setAttribute("aria-pressed", entry.playing ? "true" : "false");
      toggle.textContent = entry.playing ? "⏸ Pause" : "▶ Play";
      toggle.setAttribute("aria-label", entry.playing ? "Pause the animation" : "Play the animation");
    }
    entry.paint = paint;
    if (toggle) toggle.addEventListener("click", function () {
      entry.playing = !entry.playing;
      paint();
      run(entry);
    });
    if (replay) replay.addEventListener("click", function () {
      api.reset();
      entry.playing = true;
      paint();
      run(entry);
    });
    paint();
    demos.push(entry);
    // Without motion the steps are all shown at once, as a plain list.
    if (reducedMotion() && api.steps) api.show(api.steps.length - 1);
  });

  function run(entry) {
    clearTimers();
    if (!entry || !entry.playing) return;
    timers.push(setInterval(function () { if (!document.hidden) entry.api.tick(); }, entry.api.every));
  }

  // ---- moving between slides
  function go(i, announce) {
    i = Math.max(0, Math.min(total - 1, i));
    if (i === current) return;
    player.setAttribute("data-dir", i > current ? "fwd" : "back");
    var s = slides[i];
    slides.forEach(function (el, k) {
      var on = k === i;
      el.classList.toggle("is-active", on);
      el.setAttribute("aria-hidden", on ? "false" : "true");
      // A slide that is not showing has nothing to tab to.
      el.querySelectorAll("a, button, input").forEach(function (c) {
        if (on) c.removeAttribute("tabindex"); else c.setAttribute("tabindex", "-1");
      });
    });
    current = i;
    var label = "Slide " + (i + 1) + " of " + total;
    if (count) count.textContent = (i + 1) + " / " + total;
    if (bar) { bar.value = i + 1; bar.textContent = label; }
    if (prevBtn) prevBtn.disabled = i === 0;
    if (nextBtn) nextBtn.disabled = i === total - 1;
    var part = s.getAttribute("data-part");
    var seen = true;
    sections.forEach(function (sec) {
      var key = sec.getAttribute("data-sec");
      sec.classList.toggle("is-current", key === part);
      sec.classList.toggle("is-seen", seen && key !== part);
      if (key === part) seen = false;
    });
    if (part === "" && i === total - 1) sections.forEach(function (sec) { sec.classList.add("is-seen"); });
    if (announce !== false && live) {
      var h = s.querySelector(".slide-h");
      live.textContent = label + ": " + (h ? h.textContent : "");
    }
    if (window.history && history.replaceState) history.replaceState(null, "", "#s" + (i + 1));
    // Demos start when their slide shows and stop when it does not.
    clearTimers();
    demos.forEach(function (d) { if (d.index !== i && d.api.reset) d.api.reset(); });
    var here = demos.filter(function (d) { return d.index === i; })[0];
    if (here) {
      if (here.api.reset) here.api.reset();
      run(here);
    }
  }

  function next() { go(current + 1); }
  function prev() { go(current - 1); }

  // Without JavaScript the ids let #sN links jump down the page. With it they must go: the
  // browser scrolls to any element whose id matches the fragment, and history.replaceState
  // (see go) would drag the page away from the top of the player on every slide change.
  slides.forEach(function (el) { el.removeAttribute("id"); });
  player.setAttribute("data-instant", "");
  player.setAttribute("data-ready", "");
  var start = /^#s(\d+)$/.exec(window.location.hash);
  go(start ? parseInt(start[1], 10) - 1 : 0, false);
  if (start) window.scrollTo(0, 0); // a shared #sN link scrolled the stacked page before we ran
  // Two frames later the layout has settled; from here on slides cross-fade.
  window.requestAnimationFrame(function () {
    window.requestAnimationFrame(function () { player.removeAttribute("data-instant"); });
  });

  player.addEventListener("click", function (e) {
    if (e.target.closest("[data-next]")) { next(); return; }
    if (e.target.closest("[data-prev]")) { prev(); return; }
    if (e.target.closest("[data-restart]")) { go(0); return; }
    var link = e.target.closest("[data-goto]");
    if (link) {
      e.preventDefault();
      var m = /^#s(\d+)$/.exec(link.getAttribute("href") || "");
      if (m) go(parseInt(m[1], 10) - 1);
    }
  });

  document.addEventListener("keydown", function (e) {
    if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey) return;
    var t = e.target;
    var tag = t && t.tagName ? t.tagName.toLowerCase() : "";
    if (tag === "textarea" || tag === "select" || (tag === "input" && t.type !== "range")) return;
    if (tag === "input" && (e.key === "ArrowLeft" || e.key === "ArrowRight")) return; // the slider owns these
    var key = e.key;
    if ((key === " " || key === "Enter") && (tag === "button" || tag === "a" || tag === "input")) return;
    if (key === "ArrowRight" || key === "PageDown" || key === " " || key === "ArrowDown") next();
    else if (key === "ArrowLeft" || key === "PageUp" || key === "ArrowUp") prev();
    else if (key === "Home") go(0);
    else if (key === "End") go(total - 1);
    else return;
    e.preventDefault();
  });

  // Swipe on touch screens. A drag on the compare slider is not a swipe.
  var x0 = null, y0 = null;
  stage.addEventListener("touchstart", function (e) {
    if (e.target.closest("[data-cmp-range], .cmp") || e.touches.length !== 1) { x0 = null; return; }
    x0 = e.touches[0].clientX;
    y0 = e.touches[0].clientY;
  }, { passive: true });
  stage.addEventListener("touchend", function (e) {
    if (x0 === null) return;
    var dx = e.changedTouches[0].clientX - x0;
    var dy = e.changedTouches[0].clientY - y0;
    x0 = null;
    if (Math.abs(dx) > 50 && Math.abs(dx) > Math.abs(dy) * 1.5) { if (dx < 0) next(); else prev(); }
  }, { passive: true });

  window.addEventListener("hashchange", function () {
    var m = /^#s(\d+)$/.exec(window.location.hash);
    if (m) go(parseInt(m[1], 10) - 1);
  });
})();
