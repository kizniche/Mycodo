// The little the pages need a script of Mycodo's own for. Parts of a page that keep themselves up to
// date are htmx's (vendor/htmx.min.js), asked for in the templates.
(function () {
  "use strict";
  var root = document.documentElement;

  // The side menu: wide or a rail of icons, remembered by this browser. On a narrow screen it's away
  // until it's opened, and then lies over the page: a tap beside it, a choice or Escape closes it.
  var narrow = window.matchMedia("(max-width: 700px)");
  try {
    if (!narrow.matches && localStorage.getItem("mycodo.menu") === "rail") {
      root.setAttribute("data-menu", "rail");
    }
  } catch (error) { /* no storage: the menu just isn't remembered */ }
  function opened() { return narrow.matches && root.getAttribute("data-menu") === "open"; }
  function say() {
    var button = document.querySelector("[data-menu-toggle]");
    var state = root.getAttribute("data-menu");
    if (button) { button.setAttribute("aria-expanded", String(narrow.matches ? state === "open" : state !== "rail")); }
  }
  function open(wanted) {
    if (wanted) { root.setAttribute("data-menu", "open"); } else { root.removeAttribute("data-menu"); }
    say();
  }
  say();
  narrow.addEventListener("change", say);
  document.addEventListener("keydown", function (event) {
    if (event.key !== "Escape" || !opened()) { return; }
    open(false);
    document.querySelector("[data-menu-toggle]").focus({ preventScroll: true });
  });
  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-menu-toggle]");
    if (!button) {
      if (opened() && (!event.target.closest("#menu") || event.target.closest("a"))) { open(false); }
      return;
    }
    if (narrow.matches) {
      open(!opened());
      var first = opened() && document.querySelector("#menu .menu-item.current, #menu .menu-item");
      if (first) { first.focus({ preventScroll: true }); }
      return;
    }
    var rail = root.getAttribute("data-menu") === "rail";
    if (rail) { root.removeAttribute("data-menu"); } else { root.setAttribute("data-menu", "rail"); }
    try { localStorage.setItem("mycodo.menu", rail ? "wide" : "rail"); } catch (error) { /* as above */ }
    say();
  });

  // A list that drops down is closed by a click beside it, by Escape, and by another one that's opened
  function closeDrops(but) {
    document.querySelectorAll("details.drop[open]").forEach(function (one) { if (one !== but) { one.open = false; } });
  }
  document.addEventListener("click", function (event) { closeDrops(event.target.closest("details.drop")); });
  document.addEventListener("keydown", function (event) {
    var open = event.key === "Escape" && document.querySelector("details.drop[open]");
    if (!open) { return; }
    closeDrops(null);
    open.querySelector("summary").focus({ preventScroll: true });
  });

  // The fields of a form are drawn again when a choice changes what's on it, and when a box is added to a list: what
  // was folded out stays so, and the one who's typing stays where they were, or goes to the new box.
  var foldedOut = {};
  var typingIn = "";
  var addedTo = "";
  document.addEventListener("toggle", function (event) {
    var part = event.target;
    if (part.matches && part.matches("#options details[data-keep]")) { foldedOut[part.getAttribute("data-keep")] = part.open; }
  }, true);
  function typing(event) { typingIn = event.target.closest("#options") ? event.target.getAttribute("name") || "" : ""; }
  document.addEventListener("focusin", typing);
  document.addEventListener("change", typing, true);
  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-add-item]");
    if (button) { addedTo = button.getAttribute("data-add-item"); }
    // The boxes after one that's removed go up a place, and what's folded out in them goes with them
    var removed = event.target.closest(".item-remove");
    if (!removed) { return; }
    var gone = removed.closest(".item");
    var boxes = Array.prototype.slice.call(gone.parentElement.children);
    var folded = gone.parentElement.getAttribute("data-items") + ".";
    boxes.slice(boxes.indexOf(gone)).forEach(function (box, place, rest) {
      var part = rest[place + 1] && rest[place + 1].querySelector("details[data-keep]");
      foldedOut[folded + (boxes.indexOf(gone) + place)] = Boolean(part && part.open);
    });
  });
  document.addEventListener("htmx:after:swap", function (event) {
    var options = event.target;
    if (!options || options.id !== "options") { return; }
    options.querySelectorAll("details[data-keep]").forEach(function (part) {
      if (foldedOut[part.getAttribute("data-keep")]) { part.open = true; }
    });
    var list = addedTo && options.querySelector('[data-items="' + addedTo + '"]');
    var next = list && list.lastElementChild && list.lastElementChild.querySelector(".field select, .field input:not([type=hidden])");
    if (!next && typingIn && document.activeElement === document.body) { next = options.querySelector('[name="' + CSS.escape(typingIn) + '"]'); }
    addedTo = "";
    if (next) { next.focus(); }
  });

  // A choice that is the whole of its form (which group a device is in) sends the form when it's made.
  document.addEventListener("change", function (event) {
    var chosen = event.target;
    if (chosen.matches && chosen.matches("[data-submit-on-change]") && chosen.form) { chosen.form.requestSubmit(); }
  });

  // What changes the arrangement (a move by an arrow, the choice of a group, a new name, an undo) is
  // sent from here, and the page is drawn again as the server has it: the focus and the place on the
  // page stay where they were, which a page that's loaded anew would lose. Without this script each
  // is an ordinary form, and the server sends the browser back to what was changed.
  var me = Math.random().toString(36).slice(2);
  function arrange(address, sent, focus) {
    sent.set("from", me);
    fetch(address, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: sent.toString(),
      credentials: "same-origin"
    }).then(function (answer) {
      return answer.text().then(function (page) {
        return { page: page, at: answer.redirected ? answer.url : "" };
      });
    }).then(function (got) {
      var fresh = new DOMParser().parseFromString(got.page, "text/html").querySelector("main");
      var shown = document.querySelector("main");
      // Anything else (the login page, once the login has run out) is for the browser to show
      if (!fresh || !shown || !fresh.querySelector("[data-arrangement]")) { throw new Error("another page"); }
      shown.innerHTML = fresh.innerHTML;
      if (got.at) { history.replaceState(null, "", got.at.split("#")[0]); }
      if (window.htmx && window.htmx.process) { window.htmx.process(shown); }
      if (!focus) { return; }
      var next = shown.querySelector("[data-focus=\"" + focus + "\"]");
      if (next && next.disabled) {
        // At the top or the bottom now: the arrow for the other way is the one that still does something
        var other = focus.indexOf("up-") === 0 ? "down-" + focus.slice(3) : "up-" + focus.slice(5);
        next = shown.querySelector("[data-focus=\"" + other + "\"]");
      }
      next = next && !next.disabled ? next : shown.querySelector("[data-focus=\"undo\"]");
      if (next) { next.focus({ preventScroll: next.getAttribute("data-focus") === "undo" }); }
    }).catch(function () { window.location.reload(); });
  }
  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!form.matches || !form.matches("form[data-arranges]") || !window.fetch || !window.URLSearchParams) { return; }
    event.preventDefault();
    var sent = new URLSearchParams();
    Array.prototype.forEach.call(form.elements, function (field) {
      if (field.name && !field.disabled && field.type !== "submit" && field.type !== "button") {
        sent.append(field.name, field.value);
      }
    });
    var by = event.submitter;
    if (by && by.name) { sent.append(by.name, by.value); }
    var marked = by && by.hasAttribute("data-focus") ? by : form.querySelector("[data-focus]");
    arrange(form.getAttribute("action"), sent, marked ? marked.getAttribute("data-focus") : "");
  });

  // Dragging something to its place (a device among those of its kind, into another group, or a
  // group among the groups). Markup says what can go where: an item (data-sort-item, with data-id
  // and data-move: where to send its new place) is dragged by its handle (data-sort-handle) within
  // and between the lists of its kind (data-sort-list). A group (data-sort-holder) takes what's
  // dropped anywhere on it. A list that saves itself (data-sort-own) is told with mycodo:sorted. While it's dragged nothing moves: a line shows where it will land, so
  // what's under the pointer stays what it was. The arrows beside each do the same without a mouse.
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
    dragged.x = event.clientX;
    dragged.y = event.clientY;
    if (!dragged.scrolls) { dragged.scrolls = true; window.requestAnimationFrame(scrollAlong); }
    aim();
  });
  // Near the top or the bottom of the window the page goes on under what's dragged, the faster the nearer. By the
  // time that went by, since not every screen draws as often.
  function scrollAlong(now) {
    if (!dragged) { return; }
    var went = Math.min(50, now - (dragged.drawn || now)) / 1000;
    dragged.drawn = now;
    var over = Math.min(0, dragged.y - 90) || Math.max(0, dragged.y - window.innerHeight + 60);
    if (over && went) {
      window.scrollBy(0, over * 12 * went);
      aim();
    }
    window.requestAnimationFrame(scrollAlong);
  }
  function aim() {
    var under = document.elementFromPoint(dragged.x, dragged.y);
    if (!under || dragged.item.contains(under)) { land(null); return; }
    var over = under.closest("[data-sort-item=\"" + dragged.kind + "\"]");
    if (over) {
      var box = over.getBoundingClientRect();
      var below = dragged.y > box.top + box.height / 2;
      land({ shown: over, how: below ? "drop-below" : "drop-above", beside: over });
      return;
    }
    // Nothing of its kind under the pointer: the list itself, or the group that holds one
    var list = under.closest("[data-sort-list=\"" + dragged.kind + "\"]");
    // The room between two of a list that's always there: where it would land stays as it was
    if (list && list.hasAttribute("data-sort-own")) { return; }
    var holder = under.closest("[data-sort-holder]");
    if (!list && holder) { list = holder.querySelector("[data-sort-list=\"" + dragged.kind + "\"]"); }
    if (!list || list.contains(dragged.item) && itemsOf(list, dragged.kind).length === 1) { land(null); return; }
    var first = itemsOf(list, dragged.kind)[0];
    if (first && first !== dragged.item) {
      land({ shown: first, how: "drop-above", beside: first });
    } else {
      land({ shown: holder || list, how: "drop-into", into: list });
    }
  }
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
    var items = itemsOf(list, moved.kind);
    var to = items.indexOf(moved.item);
    if (list === moved.list && to === moved.at) { return; }
    // A page with a script of its own saves it itself
    if (list.hasAttribute("data-sort-own")) {
      list.dispatchEvent(new CustomEvent("mycodo:sorted", { detail: { item: moved.item } }));
      return;
    }
    var token = document.querySelector("input[name=csrf]");
    var page = document.querySelector("[data-arrangement]");
    var sent = new URLSearchParams();
    sent.set("csrf", token ? token.value : "");
    sent.set("back", page ? page.getAttribute("data-arrangement") : "");
    // Said as what it comes after, not as a place counted from the top: someone else may be
    // arranging too, and what they moved isn't where this page shows it
    sent.set("after", to > 0 ? items[to - 1].getAttribute("data-id") : "");
    // A device: the group it was dropped in
    if (list.hasAttribute("data-group")) { sent.set("group", list.getAttribute("data-group")); }
    arrange(moved.item.getAttribute("data-move"), sent, "");
  }
  document.addEventListener("pointerup", dropped);
  document.addEventListener("pointercancel", function () {
    if (dragged) { dragged.item.classList.remove("dragging"); }
    dragged = null;
    land(null);
  });

  // Which groups are folded is remembered by this browser, for each page. Not while a search shows
  // what it found.
  function foldsOf(page) {
    try { return JSON.parse(localStorage.getItem("mycodo.folds." + page.getAttribute("data-arrangement"))) || {}; }
    catch (error) { return {}; }
  }
  function fold() {
    var page = document.querySelector("[data-arrangement]");
    if (!page || page.hasAttribute("data-searched")) { return; }
    var kept = foldsOf(page);
    page.querySelectorAll("details[data-fold]").forEach(function (group) {
      var id = group.getAttribute("data-fold");
      if (typeof kept[id] === "boolean") { group.open = kept[id]; }
    });
  }
  document.addEventListener("toggle", function (event) {
    var group = event.target;
    if (!group.matches || !group.matches("details[data-fold]")) { return; }
    var page = group.closest("[data-arrangement]");
    if (!page || page.hasAttribute("data-searched")) { return; }
    var kept = foldsOf(page);
    kept[group.getAttribute("data-fold")] = group.open;
    try { localStorage.setItem("mycodo.folds." + page.getAttribute("data-arrangement"), JSON.stringify(kept)); }
    catch (error) { /* no storage: it just isn't remembered */ }
  }, true);
  document.addEventListener("DOMContentLoaded", fold);
  document.addEventListener("htmx:after:swap", fold);
  // What's in a folded group doesn't keep itself up to date, so it does when the group is opened
  document.addEventListener("click", function (event) {
    var head = event.target.closest && event.target.closest("details[data-fold] > summary");
    if (!head) { return; }
    window.setTimeout(function () {
      if (head.parentNode.open) { head.parentNode.querySelectorAll("[data-device][hx-get]").forEach(refresh); }
    }, 0);
  });

  // Times are sent in UTC, and shown in the time of whoever is looking.
  function localTimes(within) {
    within.querySelectorAll("time[datetime]").forEach(function (time) {
      var when = new Date(time.getAttribute("datetime"));
      if (isNaN(when)) { return; }
      var today = when.toDateString() === new Date().toDateString();
      // To the minute, for a time that's only about right
      var how = time.hasAttribute("data-short") ? { hour: "numeric", minute: "2-digit" } : undefined;
      var day = how ? { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" } : undefined;
      time.textContent = today && !time.hasAttribute("data-with-day") ? when.toLocaleTimeString([], how) : when.toLocaleString([], day);
      time.title = when.toLocaleString();
    });
  }
  document.addEventListener("DOMContentLoaded", function () { localTimes(document); });
  document.addEventListener("htmx:after:swap", function (event) { localTimes(event.target || document); });

  // While Mycodo is updated its page asks how it goes. The web server is started again in the middle, so no answer,
  // or one that says it isn't there, is waited out. The login stays: when it has run out, the page is loaded anew.
  // Afterwards it goes on asking until each device that ran before runs again: one may only be starting, or work at
  // its second try.
  document.addEventListener("DOMContentLoaded", function () {
    var part = document.querySelector("[data-updating]");
    if (!part || !window.fetch) { return; }
    var away = document.querySelector("[data-updating-away]");
    var last = "";
    var over = !part.querySelector('[data-state="running"]');
    var began = Date.now();
    // Afterwards: not while nobody looks at the page, and less often once it has taken a few minutes
    function askLater() {
      window.setTimeout(function () {
        if (!document.hidden) { askHow(); return; }
        document.addEventListener("visibilitychange", askHow, { once: true });
      }, Date.now() - began < 180000 ? 3000 : 30000);
    }
    function askAgain(there) {
      away.hidden = there;
      window.setTimeout(askHow, there ? 1000 : 2000);
    }
    function askHow() {
      fetch(part.getAttribute("data-updating"), { credentials: "same-origin", cache: "no-store" }).then(function (answer) {
        if (answer.redirected || answer.status === 401) { window.location.reload(); return null; }
        // It went back to a version that doesn't have this page
        if (answer.status === 404) { window.location.assign("/system"); return null; }
        if (!answer.ok) { throw new Error("not there"); }
        return answer.text().then(function (page) {
          var fresh = new DOMParser().parseFromString(page, "text/html").querySelector("[data-state]");
          if (!fresh) { throw new Error("something else"); }
          // Drawn again only when something changed, so that a link in it isn't taken from under the pointer
          if (over && page === last) { askLater(); return; }
          last = page;
          var shown = part.querySelector("details");
          var open = shown && shown.open;
          part.replaceChildren(fresh);
          if (open && part.querySelector("details")) { part.querySelector("details").open = true; }
          localTimes(part);
          if (fresh.getAttribute("data-state") === "running") { askAgain(true); return; }
          // Over: the whole page again, from the version that runs now
          if (!over) { window.location.reload(); return; }
          away.hidden = true;
          if (fresh.hasAttribute("data-waiting")) { askLater(); }
        });
      }).catch(function () { askAgain(false); });
    }
    window.setTimeout(askHow, 1000);
  });

  // A method's table and its settings are each saved by a button of their own. Leaving the page with one of
  // them changed, also by saving the other, asks first.
  var KEPT = "form.rows, #settings.method-settings";
  var unsaved = {};
  document.addEventListener("DOMContentLoaded", function () {
    // It was typed and refused
    if (document.querySelector("form.rows [data-drop]")) { unsaved["rows-form"] = true; }
    if (document.querySelector("#settings[data-unsaved]")) { unsaved.settings = true; }
  });
  document.addEventListener("input", function (event) {
    var form = event.target.closest(KEPT);
    if (form && ["copy_from", "copy_to"].indexOf(event.target.name) < 0) { unsaved[form.id] = true; }
  });
  document.addEventListener("click", function (event) {
    if (event.target.closest("form.rows button[name=do]")) { unsaved["rows-form"] = true; }
    if (event.target.closest("#settings button[name=do]")) { unsaved.settings = true; }
    if (event.target.closest("[data-drop]")) { delete unsaved["rows-form"]; }
  });
  document.addEventListener("submit", function (event) {
    if (event.target.matches(KEPT)) { delete unsaved[event.target.id]; }
  });
  window.addEventListener("beforeunload", function (event) {
    if (Object.keys(unsaved).length) { event.preventDefault(); }
  });

  // Which steps are open goes with the form, so they're open again after a button or after saving
  document.addEventListener("toggle", function (event) {
    if (!event.target.matches || !event.target.matches(".step-rest")) { return; }
    event.target.querySelector("input[name$='.open']").value = event.target.open ? "1" : "";
  }, true);

  // What a method gives under the pointer: its line is read at that place, and said under the drawing with
  // the time there. The numbers in the drawing's data say which times and values its edges stand for.
  function heightAt(line, x) {
    // The line only goes to the right, so where it is at x is found by halving its length. At a jump
    // that's the lower or the upper end, whichever is nearer.
    var low = 0;
    var high = line.getTotalLength();
    for (var turn = 0; turn < 30; turn += 1) {
      var middle = (low + high) / 2;
      if (line.getPointAtLength(middle).x < x) { low = middle; } else { high = middle; }
    }
    var at = line.getPointAtLength(high);
    return Math.abs(at.x - x) > 1.5 ? null : at.y;
  }
  function timeText(data, seconds) {
    if (data.elapsed === "days") {
      var day = Math.floor(seconds / 86400);
      return "Day " + (day + 1) + ", " + clockText(seconds - day * 86400).slice(0, 5);
    }
    if (data.elapsed) { return clockText(seconds) + " after it begins"; }
    var long = data.to - data.from > 90000;
    try {
      return new Date((Number(data.from) + seconds) * 1000).toLocaleString([], {
        timeZone: data.zone, weekday: long ? "short" : undefined, day: long ? "numeric" : undefined,
        month: long ? "short" : undefined, hour: "2-digit", minute: "2-digit"
      });
    } catch (error) { return ""; }
  }
  function clockText(seconds) {
    var whole = Math.round(seconds);
    var parts = [Math.floor(whole / 3600), Math.floor(whole % 3600 / 60), whole % 60];
    return parts.map(function (part) { return (part < 10 ? "0" : "") + part; }).join(":");
  }
  // How many digits after the point are worth saying: a hundredth of what's between two lines of the scale
  function digits(step) {
    return Math.min(12, Math.max(0, -Math.floor(Math.log10(Number(step) / 100) + 1e-9)));
  }
  function readDrawing(event) {
    var picture = event.target.closest && event.target.closest("svg[data-drawing]");
    if (!picture) { return; }
    var data = picture.dataset;
    var line = picture.querySelector("path.line");
    var said = picture.parentNode.parentNode.querySelector(".readout");
    var place = picture.getScreenCTM();
    if (!line || !said || !place) { return; }
    var x = (event.clientX - place.e) / place.a;
    var left = Number(data.left);
    var right = Number(data.right);
    if (x < left || x > right) { return; }
    var seconds = (x - left) / (right - left) * (data.to - data.from);
    var y = heightAt(line, x);
    var value = "nothing";
    if (y !== null) {
      var part = (data.bottom - y) / (data.bottom - data.top);
      var number = Number(data.low) + part * (data.high - data.low);
      value = data.values === "on-off" ? (number > 0.5 ? "on" : "off") :
        String(Number(number.toFixed(digits(data.step)))) + (data.symbol ? " " + data.symbol : "");
    }
    said.textContent = timeText(data, seconds) + ": " + value;
    var cross = picture.querySelector(".cross");
    cross.setAttribute("x1", x);
    cross.setAttribute("x2", x);
  }
  document.addEventListener("pointermove", readDrawing);
  document.addEventListener("pointerdown", readDrawing);

  // Parts of a page keep themselves up to date by asking for themselves again (htmx fetches them on
  // "refresh"). A part asks at most once a second, however often it has reason to: a device that
  // measures many times a second doesn't make every open page ask as often.
  var ASK_AT_MOST_EVERY = 1000;
  var loaded = Date.now();
  var asked = {};
  // A part someone is using isn't drawn again under them: not while the focus is in it, or a field
  // of it was typed in and not sent yet, or it asks them something. It's drawn once they've left it, or sent or cleared what
  // they typed; meanwhile it says that it's behind (data-behind shows its note).
  var held = {};
  function inUse(part) {
    var active = document.activeElement;
    if (active && active !== document.body && part.contains(active)) { return true; }
    return !!part.querySelector("form[data-typed], details.drop[open]");
  }
  // Why something that was asked for wasn't done stays for a while too: news would take it away unread
  var READING = 8000;
  function saysWhy(part) {
    var why = part.querySelector("[data-refused]");
    if (!why) { return false; }
    if (!why.until) {
      why.until = Date.now() + READING;
      window.setTimeout(askHeld, READING + 50);
    }
    return Date.now() < why.until;
  }
  document.addEventListener("htmx:after:swap", function (event) {
    var part = event.target && event.target.closest && event.target.closest("[hx-get]");
    if (part) { saysWhy(part); }
  });
  function folded(part) {
    return !!part.closest("details:not([open])");
  }
  function ask(address) {
    document.querySelectorAll("[hx-get]").forEach(function (part) {
      // What's in a folded group isn't seen: it asks when the group is opened
      if (part.getAttribute("hx-get") !== address || folded(part)) { return; }
      if (inUse(part)) { held[address] = true; part.setAttribute("data-behind", ""); return; }
      if (saysWhy(part)) { held[address] = true; return; }
      part.removeAttribute("data-behind");
      // The arrangement has its rows in it, and a row's "refresh" comes up to it: it has a name of its own
      window.htmx.trigger(part, part.hasAttribute("data-arrangement") ? "relist" : "refresh");
    });
  }
  // An answer that was on its way when someone began to use the part isn't drawn either
  document.addEventListener("htmx:before:swap", function (event) {
    var part = event.detail && event.detail.ctx && event.detail.ctx.sourceElement;
    var asks = "[data-every][hx-get], [data-device][hx-get], [data-arrangement][hx-get]";
    if (!part || !part.matches || !part.matches(asks)) { return; }
    var used = inUse(part);
    if (!used && !saysWhy(part)) { return; }
    event.preventDefault();
    held[part.getAttribute("hx-get")] = true;
    if (used) { part.setAttribute("data-behind", ""); }
  });
  function askHeld() {
    Object.keys(held).forEach(function (address) {
      var waiting = false;
      document.querySelectorAll("[hx-get]").forEach(function (part) {
        if (part.getAttribute("hx-get") === address && (inUse(part) || saysWhy(part))) { waiting = true; }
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
    // A stream that was cut and is back: whether the arrangement was changed meanwhile wasn't heard,
    // so a list asks for itself again. (While the daemon isn't running the stream ends each time it's
    // opened, and the list asks as often as the browser tries again: that's how it still follows.)
    var heard = false;
    news.addEventListener("open", function () {
      var page = heard && document.querySelector("[data-arrangement][hx-get]");
      if (page) { refresh(page); }
      heard = true;
    });
    ["status", "measurements", "log", "channel"].forEach(function (kind) {
      news.addEventListener(kind, function (event) {
        var device;
        try { device = JSON.parse(event.data).device; } catch (error) { return; }
        // For a page's own script, such as a dashboard's
        document.dispatchEvent(new CustomEvent("mycodo:news", { detail: { kind: kind, device: device } }));
        document.querySelectorAll("[data-device][data-on~=\"" + kind + "\"]").forEach(function (part) {
          if (part.getAttribute("data-device") === device) { refresh(part); }
        });
        // A part that shows several devices (a Function's Actions) names them all
        document.querySelectorAll("[data-devices~=\"" + device + "\"][data-on~=\"" + kind + "\"]").forEach(refresh);
        // How a device is doing is counted on its group, which shows it while the group is folded
        var page = kind === "status" && document.querySelector("[data-arrangement][hx-get]");
        if (page && page.querySelector("[data-device=\"" + device + "\"]")) { refresh(page); }
      });
    });
    // The arrangement was changed: on another page, by someone else, or through the API. A list that's
    // looked at is drawn again. One that's being arranged says so and stays as it is, so nothing moves
    // under the pointer.
    news.addEventListener("arranged", function (event) {
      var from;
      try { from = JSON.parse(event.data).from; } catch (error) { return; }
      var page = document.querySelector("[data-arrangement]");
      if (!page || from === me) { return; }
      // Marked as changed elsewhere, which only this does: a list that asks again because a device's
      // state changed, and can't be drawn while it's used, is behind too, and nothing was arranged
      page.setAttribute("data-elsewhere", "");
      if (!page.hasAttribute("data-arranging")) { refresh(page); }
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
    document.querySelectorAll("[data-every][hx-get], [data-device][hx-get], [data-arrangement][hx-get]").forEach(refresh);
  });
})();
