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

  // Times are sent in UTC, and shown in the time of whoever is looking.
  function localTimes(within) {
    within.querySelectorAll("time[datetime]").forEach(function (time) {
      var when = new Date(time.getAttribute("datetime"));
      if (isNaN(when)) { return; }
      var today = when.toDateString() === new Date().toDateString();
      time.textContent = today ? when.toLocaleTimeString() : when.toLocaleString();
      time.title = when.toLocaleString();
    });
  }
  document.addEventListener("DOMContentLoaded", function () { localTimes(document); });
  document.addEventListener("htmx:after:swap", function (event) { localTimes(event.target || document); });

  // A part that asks for itself again every so often (data-every, in seconds) does so only while
  // the page is looked at: a tab that was forgotten doesn't keep asking, or keep its login alive.
  function refresh(part) {
    if (window.htmx && document.contains(part)) { window.htmx.trigger(part, "refresh"); }
  }
  window.setInterval(function () {
    if (document.hidden) { return; }
    var now = Date.now();
    document.querySelectorAll("[data-every]").forEach(function (part) {
      var every = (parseFloat(part.getAttribute("data-every")) || 60) * 1000;
      var last = parseFloat(part.getAttribute("data-asked")) || 0;
      if (!last) { part.setAttribute("data-asked", String(now)); return; }
      if (now - last >= every) { part.setAttribute("data-asked", String(now)); refresh(part); }
    });
  }, 1000);
  document.addEventListener("visibilitychange", function () {
    // Looked at again: everything that keeps itself up to date asks now
    if (!document.hidden) { document.querySelectorAll("[data-every]").forEach(refresh); }
  });

  // What happens to a device is told by the daemon as it happens: the parts of the page that show
  // the device then ask for themselves again (data-device, and data-on for the kinds of news they show).
  document.addEventListener("DOMContentLoaded", function () {
    if (!document.querySelector("[data-live]") || !window.EventSource || !window.htmx) { return; }
    var news = new EventSource("/live/events");
    ["status", "measurements", "log"].forEach(function (kind) {
      news.addEventListener(kind, function (event) {
        var device;
        try { device = JSON.parse(event.data).device; } catch (error) { return; }
        document.querySelectorAll("[data-device][data-on~=\"" + kind + "\"]").forEach(function (part) {
          if (part.getAttribute("data-device") === device) { refresh(part); }
        });
      });
    });
    window.addEventListener("pagehide", function () { news.close(); });
  });
})();
