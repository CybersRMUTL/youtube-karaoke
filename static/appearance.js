// Accent colour and light/dark, set before the page draws (no flash) and kept in step
// with the device. Load it in <head> without defer. Each device remembers its own choice.
(function () {
  "use strict";
  var ACCENTS = ["blue", "purple", "pink", "orange", "green", "graphite"];
  var root = document.documentElement;
  var darkQuery = window.matchMedia("(prefers-color-scheme: dark)");

  function read(key) {
    try { return localStorage.getItem(key); } catch (e) { return null; }
  }

  function applyDark() {
    var mode = read("karaoke_color_mode") || "auto";
    var dark = mode === "dark" || (mode !== "light" && darkQuery.matches);
    root.dataset.dark = String(dark);
  }

  function setAccent(name) {
    var chosen = ACCENTS.indexOf(name) >= 0 ? name : "blue";
    root.dataset.accent = chosen;
    try { localStorage.setItem("karaoke_accent", chosen); } catch (e) { /* private mode */ }
    var dots = document.querySelectorAll("[data-accent-pick]");
    for (var i = 0; i < dots.length; i++) {
      var on = dots[i].getAttribute("data-accent-pick") === chosen;
      dots[i].classList.toggle("active", on);
      dots[i].setAttribute("aria-pressed", String(on));
    }
  }

  applyDark();
  root.dataset.accent = ACCENTS.indexOf(read("karaoke_accent")) >= 0 ? read("karaoke_accent") : "blue";
  darkQuery.addEventListener("change", applyDark);

  document.addEventListener("DOMContentLoaded", function () {
    setAccent(root.dataset.accent);
    document.addEventListener("click", function (event) {
      var dot = event.target.closest && event.target.closest("[data-accent-pick]");
      if (dot) setAccent(dot.getAttribute("data-accent-pick"));
    });
  });

  window.karaokeAppearance = { applyDark: applyDark, setAccent: setAccent };
})();
