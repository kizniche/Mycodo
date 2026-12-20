// The little the pages need a script of Mycodo's own for. Parts of a page that keep themselves up to
// date are htmx's (vendor/htmx.min.js), asked for in the templates.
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
})();
