// The little the pages need a script for. Everything else works without one.
(function () {
  "use strict";
  var root = document.documentElement;

  // The side menu: wide or a rail of icons, remembered by this browser.
  var narrow = window.matchMedia("(max-width: 700px)");
  try {
    if (!narrow.matches && localStorage.getItem("mycodo.menu") === "rail") {
      root.setAttribute("data-menu", "rail");
    }
  } catch (error) { /* no storage: the menu just isn't remembered */ }
  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-menu-toggle]");
    if (!button) { return; }
    if (narrow.matches) {
      if (root.getAttribute("data-menu") === "open") { root.removeAttribute("data-menu"); }
      else { root.setAttribute("data-menu", "open"); }
      return;
    }
    var rail = root.getAttribute("data-menu") === "rail";
    if (rail) { root.removeAttribute("data-menu"); } else { root.setAttribute("data-menu", "rail"); }
    try { localStorage.setItem("mycodo.menu", rail ? "wide" : "rail"); } catch (error) { /* as above */ }
  });

  // Parts of a page that keep themselves up to date: data-refresh="/a/part" data-every="5".
  function refresh(part) {
    fetch(part.getAttribute("data-refresh"), { headers: { "HX-Request": "true" }, credentials: "same-origin" })
      .then(function (response) {
        if (response.status === 401) { window.location.assign("/login"); return null; }
        return response.ok ? response.text() : null;
      })
      .then(function (html) { if (html !== null) { part.innerHTML = html; } })
      .catch(function () { /* the server is away for a moment: the next round tries again */ });
  }
  document.querySelectorAll("[data-refresh]").forEach(function (part) {
    var seconds = parseFloat(part.getAttribute("data-every")) || 5;
    refresh(part);
    window.setInterval(function () { if (!document.hidden) { refresh(part); } }, seconds * 1000);
  });
})();
