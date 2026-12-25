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

  // Dragging something to its place in a list (the order of devices, and their groups). Markup says
  // what can go where: an item (data-sort-item, with data-move: where to send its new place) is
  // dragged by its handle (data-sort-handle) within and between the lists of its kind
  // (data-sort-list). While it's dragged nothing moves: a line shows where it will land, so what's
  // under the pointer stays what it was. The arrows beside each do the same without a mouse.
  var dragged = null;
  var landing = null;
  function itemsOf(list, kind) {
    return Array.prototype.filter.call(list.children, function (child) {
      return child.getAttribute("data-sort-item") === kind;
    });
  }
  function land(next) {
    if (landing) { landing.shown.classList.remove("drop-above", "drop-below", "drop-into"); }
    landing = next;
    if (landing) { landing.shown.classList.add(landing.how); }
  }
  document.addEventListener("pointerdown", function (event) {
    var handle = event.target.closest && event.target.closest("[data-sort-handle]");
    if (!handle || event.button > 0) { return; }
    var item = handle.closest("[data-sort-item]");
    if (!item) { return; }
    var kind = item.getAttribute("data-sort-item");
    dragged = { item: item, kind: kind, list: item.parentNode, at: itemsOf(item.parentNode, kind).indexOf(item) };
    item.classList.add("dragging");
    handle.setPointerCapture(event.pointerId);
    event.preventDefault();
  });
  document.addEventListener("pointermove", function (event) {
    if (!dragged) { return; }
    var under = document.elementFromPoint(event.clientX, event.clientY);
    if (!under || dragged.item.contains(under)) { land(null); return; }
    var over = under.closest("[data-sort-item=\"" + dragged.kind + "\"]");
    if (over) {
      var box = over.getBoundingClientRect();
      var below = event.clientY > box.top + box.height / 2;
      land({ shown: over, how: below ? "drop-below" : "drop-above", beside: over });
      return;
    }
    // Nothing of its kind under the pointer: the list itself, or what holds one (a group's head)
    var list = under.closest("[data-sort-list=\"" + dragged.kind + "\"]");
    var holder = under.closest("[data-sort-item], [data-sort-fixed]");
    if (!list && holder) { list = holder.querySelector("[data-sort-list=\"" + dragged.kind + "\"]"); }
    if (!list || list.contains(dragged.item) && itemsOf(list, dragged.kind).length === 1) { land(null); return; }
    var first = itemsOf(list, dragged.kind)[0];
    if (first && first !== dragged.item) {
      land({ shown: first, how: "drop-above", beside: first });
    } else {
      land({ shown: holder || list, how: "drop-into", into: list });
    }
  });
  function dropped() {
    if (!dragged) { return; }
    var moved = dragged;
    var where = landing;
    dragged = null;
    land(null);
    moved.item.classList.remove("dragging");
    if (!where) { return; }
    if (where.into) {
      where.into.insertBefore(moved.item, where.into.firstChild);
    } else {
      where.beside.parentNode.insertBefore(moved.item, where.how === "drop-below" ? where.beside.nextSibling : where.beside);
    }
    var list = moved.item.parentNode;
    var to = itemsOf(list, moved.kind).indexOf(moved.item);
    if (list === moved.list && to === moved.at) { return; }
    var token = document.querySelector("input[name=csrf]");
    var sent = new URLSearchParams();
    sent.set("csrf", token ? token.value : "");
    if (list.hasAttribute("data-group")) {
      // A device: the group it was dropped in, and its place there
      sent.set("group", list.getAttribute("data-group"));
      sent.set("to", String(to));
    } else {
      sent.set("by", String(to - moved.at));
    }
    fetch(moved.item.getAttribute("data-move"), {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: sent.toString(),
      credentials: "same-origin"
    }).then(function (answer) {
      if (!answer.ok) { throw new Error("refused"); }
      return answer.text();
    }).then(function (page) {
      // The page as the server has it now: the arrows and the group choices fit the new order
      var fresh = new DOMParser().parseFromString(page, "text/html").querySelector("main");
      var shown = document.querySelector("main");
      if (fresh && shown) { shown.innerHTML = fresh.innerHTML; }
    }).catch(function () { window.location.reload(); });
  }
  document.addEventListener("pointerup", dropped);
  document.addEventListener("pointercancel", function () {
    if (dragged) { dragged.item.classList.remove("dragging"); }
    dragged = null;
    land(null);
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
  // A part someone is using isn't drawn again under them: not while the focus is in it, or a field
  // of it was typed in and not sent yet. It's drawn once they've left it, or sent or cleared what
  // they typed; meanwhile it says that it's behind (data-behind shows its note).
  var held = {};
  function inUse(part) {
    var active = document.activeElement;
    if (active && active !== document.body && part.contains(active)) { return true; }
    return !!part.querySelector("form[data-typed]");
  }
  function ask(address) {
    document.querySelectorAll("[hx-get]").forEach(function (part) {
      if (part.getAttribute("hx-get") !== address) { return; }
      if (inUse(part)) { held[address] = true; part.setAttribute("data-behind", ""); return; }
      part.removeAttribute("data-behind");
      window.htmx.trigger(part, "refresh");
    });
  }
  // An answer that was on its way when someone began to use the part isn't drawn either
  document.addEventListener("htmx:before:swap", function (event) {
    var part = event.detail && event.detail.ctx && event.detail.ctx.sourceElement;
    if (!part || !part.matches || !part.matches("[data-every][hx-get], [data-device][hx-get]") || !inUse(part)) { return; }
    event.preventDefault();
    held[part.getAttribute("hx-get")] = true;
    part.setAttribute("data-behind", "");
  });
  function askHeld() {
    Object.keys(held).forEach(function (address) {
      var waiting = false;
      document.querySelectorAll("[hx-get]").forEach(function (part) {
        if (part.getAttribute("hx-get") === address && inUse(part)) { waiting = true; }
      });
      if (!waiting) { delete held[address]; ask(address); }
    });
  }
  document.addEventListener("input", function (event) {
    var form = event.target.form;
    if (!form || !form.closest("[hx-get]")) { return; }
    // Typed in: until it's sent, or put back as it was
    var changed = Array.prototype.some.call(form.elements, function (field) {
      return field.value !== undefined && field.defaultValue !== undefined && field.value !== field.defaultValue;
    });
    if (changed) { form.setAttribute("data-typed", ""); } else { form.removeAttribute("data-typed"); askHeld(); }
  });
  document.addEventListener("submit", function (event) { event.target.removeAttribute("data-typed"); });
  // After the focus has moved on, not while it's on its way: a click on a button of the part keeps it
  document.addEventListener("focusout", function () { window.setTimeout(askHeld, 0); });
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
    ["status", "measurements", "log", "channel"].forEach(function (kind) {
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
