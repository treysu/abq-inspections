// Light/dark theme. Loaded synchronously in <head> so the right theme is
// applied before first paint (no flash). The saved preference is "system"
// (follow the OS), "light" or "dark"; <html data-theme> always holds the
// *effective* theme, which is what style.css keys off.
(function () {
  "use strict";
  var KEY = "abq-theme";
  var ORDER = ["system", "light", "dark"];
  var LABEL = { system: "System theme", light: "Light theme", dark: "Dark theme" };
  var mq = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;

  function getPref() {
    try {
      var v = localStorage.getItem(KEY);
      return ORDER.indexOf(v) !== -1 ? v : "system";
    } catch (e) {
      return "system";
    }
  }

  function effective(pref) {
    if (pref === "light" || pref === "dark") return pref;
    return mq && mq.matches ? "dark" : "light";
  }

  function apply() {
    var pref = getPref();
    var theme = effective(pref);
    document.documentElement.setAttribute("data-theme", theme);
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", theme === "dark" ? "#16181d" : "#ffffff");
    var buttons = document.querySelectorAll(".theme-toggle");
    for (var i = 0; i < buttons.length; i++) {
      var next = ORDER[(ORDER.indexOf(pref) + 1) % ORDER.length];
      buttons[i].setAttribute("data-pref", pref);
      buttons[i].setAttribute("aria-label", LABEL[pref] + " (switch to " + LABEL[next].toLowerCase() + ")");
      buttons[i].setAttribute("title", LABEL[pref] + ". Click for " + LABEL[next].toLowerCase() + ".");
    }
  }

  function setPref(pref) {
    try {
      if (pref === "system") localStorage.removeItem(KEY);
      else localStorage.setItem(KEY, pref);
    } catch (e) { /* storage blocked: still switch for this page view */ }
    apply();
  }

  apply();
  if (mq) {
    var onChange = function () { if (getPref() === "system") apply(); };
    if (mq.addEventListener) mq.addEventListener("change", onChange);
    else if (mq.addListener) mq.addListener(onChange);
  }
  // Another tab changed the setting.
  window.addEventListener("storage", function (e) { if (e.key === KEY) apply(); });

  document.addEventListener("DOMContentLoaded", function () {
    apply();
    document.addEventListener("click", function (e) {
      var btn = e.target.closest && e.target.closest(".theme-toggle");
      if (!btn) return;
      var pref = getPref();
      setPref(ORDER[(ORDER.indexOf(pref) + 1) % ORDER.length]);
    });
  });
})();
