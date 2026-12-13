(function () {
  "use strict";
  // The quiz page. The form works without this script (every question is on the page and the
  // button sends the answers). With it, one question is shown at a time. An answer is checked
  // the moment it is picked: the option turns green or red, the right one is shown with its
  // explanation, the question is locked and a Next button appears. 1-4 or A-D pick, Enter goes on. The score ring on the result page also fills here.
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
  if (!form || !window.fetch) return;
  var qs = Array.prototype.slice.call(form.querySelectorAll("[data-q]"));
  var total = qs.length;
  var nav = form.querySelector("[data-quiznav]");
  var next = form.querySelector("[data-next]");
  var submit = form.querySelector("[data-submit]");
  var hint = form.querySelector("[data-hint]");
  var answered = form.querySelector("[data-answered]");
  var bar = form.querySelector("[data-progress]");
  var barBox = form.querySelector("[data-progressbar]");
  var url = form.getAttribute("data-check-url");
  var csrf = form.querySelector("[name=csrf_token]").value;
  var token = form.querySelector("[data-token]").value;
  var pos = 0;
  var busy = false;

  function done(q) { return q.classList.contains("is-checked"); }

  function refresh() {
    var n = qs.filter(done).length;
    if (answered) answered.textContent = String(n);
    if (bar) bar.style.setProperty("--p", String(n / total));
    if (barBox) barBox.setAttribute("aria-valuenow", String(n));
  }

  function show(i, dir) {
    pos = Math.max(0, Math.min(total - 1, i));
    qs.forEach(function (q, n) {
      q.hidden = n !== pos;
      q.classList.remove("is-from-next", "is-from-prev");
      if (n === pos && dir && !reduced()) q.classList.add(dir > 0 ? "is-from-next" : "is-from-prev");
    });
    next.hidden = true;
    submit.hidden = true;
    if (dir) window.scrollTo(0, 0);
    var first = qs[pos].querySelector("[data-opt]");
    if (first && dir) first.focus({ preventScroll: true });
  }

  function lock(q, on) {
    Array.prototype.forEach.call(q.querySelectorAll("[data-opt]"), function (o) {
      if (!o.checked) o.disabled = on;
    });
    q.classList.toggle("is-locked", on);
  }

  function mark(q, chosen, correct) {
    var labels = q.querySelectorAll(".opt");
    Array.prototype.forEach.call(labels, function (label, i) {
      label.classList.remove("is-right", "is-wrong", "is-correct");
      if (i === correct) label.classList.add(i === chosen ? "is-right" : "is-correct");
      else if (i === chosen) label.classList.add("is-wrong");
    });
  }

  function check(q, chosen) {
    if (busy || done(q)) return;
    busy = true;
    lock(q, true);
    var data = new URLSearchParams();
    data.set("token", token);
    data.set("n", String(Number(q.getAttribute("data-index")) + 1));
    data.set("choice", String(chosen));
    var box = q.querySelector("[data-feedback]");
    window
      .fetch(url, {
        method: "POST",
        credentials: "same-origin",
        headers: { "X-CSRF-Token": csrf, "Content-Type": "application/x-www-form-urlencoded" },
        body: data.toString(),
      })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
      .then(function (res) {
        if (!res.ok) throw new Error(res.j && res.j.error ? res.j.error : "Could not check the answer.");
        mark(q, chosen, res.j.correct);
        q.classList.add("is-checked", res.j.ok ? "is-ok" : "is-bad");
        // The server escaped everything in this fragment (it is the same template the result page uses).
        box.innerHTML = res.j.html;
        box.hidden = false;
        lock(q, true);
        refresh();
        var last = pos === total - 1;
        next.hidden = last;
        submit.hidden = !last;
        (last ? submit.querySelector("button") : next).focus({ preventScroll: false });
      })
      .catch(function (err) {
        lock(q, false);
        var opt = q.querySelector("[data-opt]:checked");
        if (opt) opt.checked = false;
        box.textContent = err.message + " Please pick again.";
        box.hidden = false;
      })
      .then(function () { busy = false; });
  }

  form.classList.add("is-live");
  if (nav) nav.hidden = false;
  if (barBox) barBox.hidden = false;
  if (hint) hint.textContent = "";
  show(0, 0);
  refresh();

  form.addEventListener("change", function (e) {
    var t = e.target;
    if (t && t.matches && t.matches("[data-opt]")) {
      var q = t.closest("[data-q]");
      check(q, Number(t.value));
    }
  });
  next.addEventListener("click", function () { show(pos + 1, 1); });
  form.addEventListener("submit", function (e) { if (busy) e.preventDefault(); });

  document.addEventListener("keydown", function (e) {
    if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey) return;
    var t = e.target;
    var tag = t && t.tagName ? t.tagName.toLowerCase() : "";
    if (tag === "textarea" || tag === "select") return;
    var q = qs[pos];
    var k = e.key.toLowerCase();
    if (k === "enter" && done(q) && !next.hidden && tag !== "button") {
      e.preventDefault();
      show(pos + 1, 1);
      return;
    }
    if (done(q) || busy) return;
    var opts = q.querySelectorAll("[data-opt]");
    var idx = "1234".indexOf(k);
    if (idx < 0) idx = "abcd".indexOf(k);
    if (k.length === 1 && idx >= 0 && opts[idx]) {
      e.preventDefault();
      opts[idx].checked = true;
      opts[idx].dispatchEvent(new Event("change", { bubbles: true }));
    }
  });
})();
