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

  // Enable the submit button only when the consent box is ticked.
  var box = document.querySelector("[data-consent-box]");
  var go = document.querySelector("[data-consent-go]");
  if (box && go) {
    var sync = function () { go.disabled = !box.checked; };
    box.addEventListener("change", sync);
    sync();
  }

  syncButtons();
})();
