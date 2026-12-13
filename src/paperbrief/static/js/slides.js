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
  var viz = window.PaperbriefViz || null;

  function reducedMotion() {
    return (
      root.getAttribute("data-motion") === "reduced" ||
      (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches)
    );
  }

  // Fit each slide to the stage without scrolling. In order: show the "From the paper" box
  // open; fold it shut; then tighten the type and spacing, once and twice; last, fold the Unsure
  // box to its title line. A person who opens or closes a box afterwards is left alone until
  // the window changes size.
  function overflows(s) { return s.scrollHeight > s.clientHeight + 1; }
  function fit(s) {
    var proofs = Array.prototype.slice.call(s.querySelectorAll("[data-proof]"));
    var unsure = Array.prototype.slice.call(s.querySelectorAll("[data-unsure]"));
    s.classList.remove("is-tight", "is-tighter");
    proofs.concat(unsure).forEach(function (d) { d.setAttribute("open", ""); });
    if (!overflows(s)) return;
    proofs.forEach(function (d) { d.removeAttribute("open"); });
    if (!overflows(s)) return;
    s.classList.add("is-tight");
    if (!overflows(s)) return;
    s.classList.add("is-tighter");
    if (!overflows(s)) return;
    unsure.forEach(function (d) { d.removeAttribute("open"); });
  }
  function fitAll() { slides.forEach(fit); }
  var fitTimer = 0;
  function refit() {
    if (fitTimer) return;
    fitTimer = window.requestAnimationFrame(function () {
      fitTimer = 0;
      fitAll();
      if (viz) viz.refresh();
    });
  }
  window.addEventListener("resize", refit);
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(refit);

  // Every slide change starts at the top: the slide itself, and the page if the player's top
  // edge has been scrolled away.
  function toTop(s) {
    s.scrollTop = 0;
    if (stage) stage.scrollTop = 0;
    // If the player is not wholly in view, bring its top edge to the top of the window.
    var r = player.getBoundingClientRect();
    if (r.top < 0 || r.bottom > window.innerHeight + 1) {
      var top = window.pageYOffset + r.top - 8;
      window.scrollTo({ top: top < 120 ? 0 : top, left: 0, behavior: "auto" });
    }
  }

  // ---- moving between slides
  function go(i, announce) {
    i = Math.max(0, Math.min(total - 1, i));
    if (i === current) return;
    var moved = current !== -1;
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
    // Illustrations play only while their slide is showing.
    if (viz) {
      slides.forEach(function (el, k) { if (k !== i) viz.hide(el); });
      viz.show(s);
    }
    if (moved) toTop(s);
  }

  function next() { go(current + 1); }
  function prev() { go(current - 1); }

  // Without JavaScript the ids let #sN links jump down the page. With it they must go: the
  // browser scrolls to any element whose id matches the fragment, and history.replaceState
  // (see go) would drag the page away from the top of the player on every slide change.
  slides.forEach(function (el) { el.removeAttribute("id"); });
  player.setAttribute("data-instant", "");
  player.setAttribute("data-ready", "");
  // A player page is one screen: the site header scrolls away instead of covering the slide.
  document.documentElement.classList.add("has-player");
  fitAll();
  // Illustrations are drawn by viz.js from the figures' data. They need the final layout
  // (one slide at a time) to know how big to draw.
  if (viz) viz.mountAll(player);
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

  // Swipe on touch screens. A drag on a slider or an illustration is not a swipe.
  var x0 = null, y0 = null;
  stage.addEventListener("touchstart", function (e) {
    if (e.target.closest("input, .viz-box") || e.touches.length !== 1) { x0 = null; return; }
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
