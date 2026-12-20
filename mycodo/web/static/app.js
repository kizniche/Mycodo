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

  // A choice that is the whole of its form (which group a device is in) sends the form when it's made.
  document.addEventListener("change", function (event) {
    var chosen = event.target;
    if (chosen.matches && chosen.matches("[data-submit-on-change]") && chosen.form) { chosen.form.requestSubmit(); }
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

  // Parts of a page keep themselves up to date by asking for themselves again (htmx fetches them on
  // "refresh"). A part asks at most once a second, however often it has reason to: a device that
  // measures many times a second doesn't make every open page ask as often.
  var ASK_AT_MOST_EVERY = 1000;
  var loaded = Date.now();
  var asked = {};
  function ask(address) {
    document.querySelectorAll("[hx-get]").forEach(function (part) {
      if (part.getAttribute("hx-get") === address) { window.htmx.trigger(part, "refresh"); }
    });
  }
  function refresh(part) {
    if (!window.htmx) { return; }
    // By its address, not the element: a part that was swapped in is a new element for the same thing
    var address = part.getAttribute("hx-get");
    var state = asked[address] || (asked[address] = { at: 0, waiting: 0 });
    var wait = state.at + ASK_AT_MOST_EVERY - Date.now();
    if (wait <= 0) {
      state.at = Date.now();
      ask(address);
    } else if (!state.waiting) {
      state.waiting = window.setTimeout(function () {
        state.waiting = 0;
        state.at = Date.now();
        if (!document.hidden) { ask(address); }
      }, wait);
    }
  }

  // A part with data-every (seconds) also asks on a timer, while the page is looked at: a tab that
  // was forgotten doesn't keep asking, or keep its login alive.
  window.setInterval(function () {
    if (document.hidden) { return; }
    document.querySelectorAll("[data-every][hx-get]").forEach(function (part) {
      var every = (parseFloat(part.getAttribute("data-every")) || 60) * 1000;
      var last = (asked[part.getAttribute("hx-get")] || {}).at || loaded;
      if (Date.now() - last >= every) { refresh(part); }
    });
  }, 1000);

  // What happens to a device is told by the daemon as it happens: the parts of the page that show
  // the device then ask for themselves again (data-device, and data-on for the kinds of news they
  // show). The stream is only open while the page is looked at: a browser allows a site few
  // connections at a time, and a stream in every forgotten tab would use them up.
  var news = null;
  function listen() {
    if (news || document.hidden || !window.EventSource || !window.htmx) { return; }
    if (!document.querySelector("[data-live]")) { return; }
    news = new EventSource("/live/events");
    ["status", "measurements", "log"].forEach(function (kind) {
      news.addEventListener(kind, function (event) {
        var device;
        try { device = JSON.parse(event.data).device; } catch (error) { return; }
        document.querySelectorAll("[data-device][data-on~=\"" + kind + "\"]").forEach(function (part) {
          if (part.getAttribute("data-device") === device) { refresh(part); }
        });
      });
    });
  }
  function hush() {
    if (news) { news.close(); news = null; }
  }
  document.addEventListener("DOMContentLoaded", listen);
  window.addEventListener("pageshow", listen);
  window.addEventListener("pagehide", hush);
  document.addEventListener("visibilitychange", function () {
    if (document.hidden) { hush(); return; }
    // Looked at again: what happened meanwhile wasn't heard, so everything asks now
    listen();
    document.querySelectorAll("[data-every][hx-get], [data-device][hx-get]").forEach(refresh);
  });
})();
