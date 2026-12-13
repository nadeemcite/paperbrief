// Runs in <head> before first paint so the saved theme and motion choice never flash.
(function () {
  try {
    var root = document.documentElement;
    root.classList.add("js");
    var theme = localStorage.getItem("pb-theme");
    var motion = localStorage.getItem("pb-motion");
    if (theme === "light" || theme === "dark") root.setAttribute("data-theme", theme);
    if (motion === "reduced") root.setAttribute("data-motion", "reduced");
  } catch (e) {}
})();
