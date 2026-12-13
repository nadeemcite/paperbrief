(function () {
  "use strict";
  var root = document.documentElement;
  var store = {
    get: function (k) { try { return localStorage.getItem(k); } catch (e) { return null; } },
    set: function (k, v) { try { localStorage.setItem(k, v); } catch (e) {} },
  };

  function systemDark() {
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
  }
  function currentTheme() {
    return root.getAttribute("data-theme") || (systemDark() ? "dark" : "light");
  }
  function reducedMotion() {
    return (
      root.getAttribute("data-motion") === "reduced" ||
      (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches)
    );
  }
  function syncButtons() {
    var t = document.querySelector("[data-toggle-theme]");
    if (t) t.setAttribute("aria-pressed", currentTheme() === "dark" ? "true" : "false");
    var m = document.querySelector("[data-toggle-motion]");
    if (m) m.setAttribute("aria-pressed", reducedMotion() ? "true" : "false");
  }

  document.addEventListener("click", function (e) {
    var t = e.target.closest("[data-toggle-theme]");
    if (t) {
      var next = currentTheme() === "dark" ? "light" : "dark";
      root.setAttribute("data-theme", next);
      store.set("pb-theme", next);
      syncButtons();
      return;
    }
    var m = e.target.closest("[data-toggle-motion]");
    if (m) {
      if (root.getAttribute("data-motion") === "reduced") {
        root.removeAttribute("data-motion");
        store.set("pb-motion", "full");
      } else {
        root.setAttribute("data-motion", "reduced");
        store.set("pb-motion", "reduced");
      }
      syncButtons();
      return;
    }
    var d = e.target.closest("[data-dismiss]");
    if (d) {
      var target = d.closest(".flash");
      if (target) target.remove();
    }
  });

  // Ask before destructive actions. Without JS the server-side confirmation still applies.
  document.addEventListener("submit", function (e) {
    var msg = e.target.getAttribute && e.target.getAttribute("data-confirm");
    if (msg && !window.confirm(msg)) e.preventDefault();
  });

  // Reveal-on-scroll. With reduced motion everything is simply visible.
  var items = document.querySelectorAll("[data-reveal]");
  if (!("IntersectionObserver" in window) || reducedMotion()) {
    items.forEach(function (el) { el.classList.add("in"); });
  } else {
    var io = new IntersectionObserver(
      function (entries) {
        entries.forEach(function (en) {
          if (en.isIntersecting) {
            en.target.classList.add("in");
            io.unobserve(en.target);
          }
        });
      },
      { threshold: 0.12 }
    );
    items.forEach(function (el) { io.observe(el); });
  }

  // Enable each form's submit button only when its own consent box is ticked.
  document.querySelectorAll("[data-consent-form]").forEach(function (form) {
    var box = form.querySelector("[data-consent-box]");
    var go = form.querySelector("[data-consent-go]");
    if (!box || !go) return;
    var sync = function () { go.disabled = !box.checked; };
    box.addEventListener("change", sync);
    sync();
  });

  // Live progress on the status page. Updates in place, reloads once when a job finishes.
  var jobs = document.getElementById("jobs");
  if (jobs && window.fetch) {
    var url = jobs.getAttribute("data-jobs-url");
    var every = parseInt(jobs.getAttribute("data-poll-ms"), 10) || 2500;
    var LABELS = { queued: "Waiting its turn", running: "Working", done: "Ready", failed: "Needs attention" };
    var active = function () { return jobs.querySelector('[data-status="queued"], [data-status="running"]'); };
    var tick = function () {
      if (!active() || document.hidden) { if (active()) setTimeout(tick, every); return; }
      fetch(url, { credentials: "same-origin", headers: { Accept: "application/json" } })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (data) {
          if (!data) return;
          var finished = false;
          data.jobs.forEach(function (j) {
            var card = jobs.querySelector('[data-job="' + j.id + '"]');
            if (!card) return;
            var was = card.getAttribute("data-status");
            if (was !== j.status && !j.active) finished = true;
            card.setAttribute("data-status", j.status);
            var bar = card.querySelector('[data-role="bar"]');
            if (bar) bar.value = j.percent;
            var chip = card.querySelector('[data-role="status"]');
            if (chip) chip.textContent = LABELS[j.status] || j.status;
            j.steps.forEach(function (st) {
              var li = card.querySelector('[data-step="' + st.key + '"]');
              if (li) li.className = "step step-" + st.state;
            });
          });
          if (finished) { window.location.reload(); return; }
        })
        .catch(function () {})
        .then(function () { if (active()) setTimeout(tick, every); });
    };
    if (active()) setTimeout(tick, every);
  }

  syncButtons();
})();
