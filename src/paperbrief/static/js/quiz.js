(function () {
  "use strict";
  // The quiz page. The form works without this script (every question is on the page and the
  // button sends the answers). With it, one question is shown at a time, a number or letter
  // key picks an answer and the arrows move. The score ring on the result page also fills here.
  var root = document.documentElement;
  function reduced() {
    return (
      root.getAttribute("data-motion") === "reduced" ||
      (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches)
    );
  }

  var ring = document.querySelector(".score-ring[data-pct]");
  if (ring) {
    var pct = Number(ring.getAttribute("data-pct")) || 0;
    if (reduced()) {
      ring.style.setProperty("--pct", String(pct));
    } else {
      var t0 = null;
      var step = function (ts) {
        if (t0 === null) t0 = ts;
        var k = Math.min(1, (ts - t0) / 900);
        var eased = 1 - Math.pow(1 - k, 3);
        ring.style.setProperty("--pct", String(pct * eased));
        if (k < 1) window.requestAnimationFrame(step);
      };
      ring.style.setProperty("--pct", "0");
      window.requestAnimationFrame(step);
    }
  }

  var form = document.querySelector("[data-quiz-form]");
  if (!form) return;
  var qs = Array.prototype.slice.call(form.querySelectorAll("[data-q]"));
  var total = qs.length;
  var nav = form.querySelector("[data-quiznav]");
  var prev = form.querySelector("[data-prev]");
  var next = form.querySelector("[data-next]");
  var submit = form.querySelector("[data-submit]");
  var hint = form.querySelector("[data-hint]");
  var answered = form.querySelector("[data-answered]");
  var bar = form.querySelector("[data-progress]");
  var barBox = form.querySelector("[data-progressbar]");
  var pos = 0;

  function count() {
    return qs.filter(function (q) { return q.querySelector("[data-opt]:checked"); }).length;
  }

  function refresh() {
    var n = count();
    if (answered) answered.textContent = String(n);
    if (bar) bar.style.setProperty("--p", String(n / total));
    if (barBox) barBox.setAttribute("aria-valuenow", String(n));
    if (hint) hint.textContent = n < total ? total - n + " question" + (total - n === 1 ? "" : "s") + " not answered yet. You can still see your score." : "";
    qs.forEach(function (q) { q.classList.toggle("is-answered", !!q.querySelector("[data-opt]:checked")); });
  }

  function show(i, dir) {
    pos = Math.max(0, Math.min(total - 1, i));
    qs.forEach(function (q, n) {
      q.hidden = n !== pos;
      q.classList.remove("is-from-next", "is-from-prev");
      if (n === pos && dir && !reduced()) q.classList.add(dir > 0 ? "is-from-next" : "is-from-prev");
    });
    if (prev) prev.disabled = pos === 0;
    if (next) next.hidden = pos === total - 1;
    if (submit) submit.hidden = pos !== total - 1;
    var first = qs[pos].querySelector("[data-opt]:checked") || qs[pos].querySelector("[data-opt]");
    if (first && dir) first.focus({ preventScroll: true });
  }

  form.classList.add("is-live");
  if (nav) nav.hidden = false;
  if (barBox) barBox.hidden = false;
  show(0, 0);
  refresh();

  form.addEventListener("change", function (e) {
    refresh();
    // After the last choice on a question, move on a moment later so the pick is seen.
    if (e.target && e.target.matches && e.target.matches("[data-opt]") && pos < total - 1) {
      window.setTimeout(function () { show(pos + 1, 1); }, reduced() ? 0 : 260);
    }
  });
  if (prev) prev.addEventListener("click", function () { show(pos - 1, -1); });
  if (next) next.addEventListener("click", function () { show(pos + 1, 1); });

  document.addEventListener("keydown", function (e) {
    if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey) return;
    var t = e.target;
    var tag = t && t.tagName ? t.tagName.toLowerCase() : "";
    if (tag === "textarea" || tag === "select") return;
    var opts = qs[pos].querySelectorAll("[data-opt]");
    var k = e.key.toLowerCase();
    var idx = "1234".indexOf(k);
    if (idx < 0) idx = "abcd".indexOf(k);
    if (k.length === 1 && idx >= 0 && opts[idx]) {
      e.preventDefault();
      opts[idx].checked = true;
      opts[idx].dispatchEvent(new Event("change", { bubbles: true }));
    } else if (e.key === "ArrowRight" && tag !== "input") {
      e.preventDefault();
      show(pos + 1, 1);
    } else if (e.key === "ArrowLeft" && tag !== "input") {
      e.preventDefault();
      show(pos - 1, -1);
    }
  });
})();
