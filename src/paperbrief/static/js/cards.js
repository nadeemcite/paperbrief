(function () {
  "use strict";
  // The flash card deck. Cards are in the page already (so without JavaScript they are all
  // shown, front and back). This script shows one at a time, flips it, and moves on a key
  // press, a button or a swipe. It only toggles classes and attributes and sets CSS custom
  // properties through the CSSOM. Nothing is built from text.
  var deck = document.querySelector("[data-deck]");
  if (!deck) return;
  var root = document.documentElement;
  var cards = Array.prototype.slice.call(deck.querySelectorAll("[data-card]"));
  var total = cards.length;
  if (!total) return;

  var stage = deck.querySelector("[data-stage]");
  var bar = deck.querySelector("[data-bar]");
  var prevBtn = deck.querySelector("[data-prev]");
  var nextBtn = deck.querySelector("[data-next]");
  var flipBtn = deck.querySelector("[data-flip]");
  var shuffleBtn = deck.querySelector("[data-shuffle]");
  var count = deck.querySelector("[data-count]");
  var progress = deck.querySelector("[data-progress]");
  var progressBar = deck.querySelector("[data-progressbar]");
  var live = deck.querySelector("[data-live]");
  var keys = deck.querySelector("[data-keys]");

  var order = cards.map(function (_, i) { return i; });
  var pos = 0;
  var shuffled = false;

  function reduced() {
    return (
      root.getAttribute("data-motion") === "reduced" ||
      (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches)
    );
  }

  function faces(card) {
    return {
      front: card.querySelector('[data-face="front"]'),
      back: card.querySelector('[data-face="back"]'),
    };
  }

  function setFlipped(card, flipped) {
    card.classList.toggle("is-flipped", flipped);
    var f = faces(card);
    // The face turned away is hidden from screen readers and cannot take focus.
    f.front.setAttribute("aria-hidden", flipped ? "true" : "false");
    f.back.setAttribute("aria-hidden", flipped ? "false" : "true");
    if ("inert" in f.front) { f.front.inert = flipped; f.back.inert = !flipped; }
  }

  function announce(text) { if (live) live.textContent = text; }

  function show(i, direction) {
    pos = Math.max(0, Math.min(total - 1, i));
    cards.forEach(function (card, n) {
      var on = n === order[pos];
      card.hidden = !on;
      card.classList.remove("is-from-next", "is-from-prev");
      if (on) {
        setFlipped(card, false);
        if (direction && !reduced()) card.classList.add(direction > 0 ? "is-from-next" : "is-from-prev");
        card.setAttribute("aria-current", "true");
      } else {
        card.removeAttribute("aria-current");
      }
    });
    if (count) count.textContent = pos + 1 + " / " + total;
    if (progress) progress.style.setProperty("--p", String((pos + 1) / total));
    if (progressBar) progressBar.setAttribute("aria-valuenow", String(pos + 1));
    if (prevBtn) prevBtn.disabled = pos === 0;
    if (nextBtn) nextBtn.disabled = pos === total - 1;
    var c = cards[order[pos]];
    announce("Card " + (pos + 1) + " of " + total + ": " + c.getAttribute("aria-label").split(": ").slice(1).join(": "));
  }

  function current() { return cards[order[pos]]; }

  function flip() {
    var c = current();
    var now = !c.classList.contains("is-flipped");
    setFlipped(c, now);
    announce(now ? "Answer shown" : "Question shown");
    if (flipBtn) flipBtn.setAttribute("aria-pressed", now ? "true" : "false");
  }

  function move(step) {
    var to = pos + step;
    if (to < 0 || to > total - 1) return;
    show(to, step);
    if (flipBtn) flipBtn.setAttribute("aria-pressed", "false");
  }

  function shuffle() {
    shuffled = !shuffled;
    if (shuffled) {
      for (var i = order.length - 1; i > 0; i--) {
        var j = Math.floor(Math.random() * (i + 1));
        var t = order[i]; order[i] = order[j]; order[j] = t;
      }
    } else {
      order = cards.map(function (_, k) { return k; });
    }
    if (shuffleBtn) shuffleBtn.setAttribute("aria-pressed", shuffled ? "true" : "false");
    show(0, 0);
    announce(shuffled ? "Cards shuffled" : "Cards in the paper's order");
  }

  // ---- go live
  deck.classList.add("is-live");
  if (bar) bar.hidden = false;
  if (keys) keys.hidden = false;
  cards.forEach(function (card) {
    card.setAttribute("role", "group");
    card.setAttribute("aria-roledescription", "flash card");
    var f = faces(card);
    f.front.setAttribute("aria-hidden", "false");
    f.back.setAttribute("aria-hidden", "true");
  });
  show(0, 0);

  if (prevBtn) prevBtn.addEventListener("click", function () { move(-1); });
  if (nextBtn) nextBtn.addEventListener("click", function () { move(1); });
  if (flipBtn) flipBtn.addEventListener("click", flip);
  if (shuffleBtn) shuffleBtn.addEventListener("click", shuffle);

  // ---- keyboard (not while typing, or when a control has the focus and uses the key itself)
  document.addEventListener("keydown", function (e) {
    if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey) return;
    var t = e.target;
    var tag = t && t.tagName ? t.tagName.toLowerCase() : "";
    if (tag === "input" || tag === "textarea" || tag === "select" || (t && t.isContentEditable)) return;
    var onControl = tag === "button" || tag === "a" || tag === "summary";
    if (e.key === "ArrowRight") { e.preventDefault(); move(1); }
    else if (e.key === "ArrowLeft") { e.preventDefault(); move(-1); }
    else if (e.key === "ArrowUp" || e.key === "ArrowDown") { e.preventDefault(); flip(); }
    else if ((e.key === " " || e.key === "Spacebar" || e.key === "Enter") && !onControl) {
      e.preventDefault();
      flip();
    }
  });

  // ---- a tap or click flips; a horizontal drag or swipe moves
  var start = null;
  stage.addEventListener("pointerdown", function (e) {
    if (e.pointerType === "mouse" && e.button !== 0) return;
    start = { x: e.clientX, y: e.clientY, t: Date.now(), id: e.pointerId };
  });
  stage.addEventListener("pointercancel", function () { start = null; });
  stage.addEventListener("pointerup", function (e) {
    if (!start) return;
    var dx = e.clientX - start.x;
    var dy = e.clientY - start.y;
    var s = start;
    start = null;
    if (Math.abs(dx) > 48 && Math.abs(dx) > Math.abs(dy) * 1.4) {
      move(dx < 0 ? 1 : -1);
      s.swiped = true;
      stage.setAttribute("data-swiped", "1");
      window.setTimeout(function () { stage.removeAttribute("data-swiped"); }, 60);
    }
  });
  stage.addEventListener("click", function (e) {
    if (stage.hasAttribute("data-swiped")) return;
    var t = e.target;
    if (t.closest && t.closest("a, button, summary, details")) return;
    // a text selection is not a tap
    var sel = window.getSelection && window.getSelection();
    if (sel && String(sel).length > 0) return;
    flip();
  });
})();
