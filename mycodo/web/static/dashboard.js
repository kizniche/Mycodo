// A dashboard: its grid (vendor/gridstack-all.js), and its graphs (vendor/echarts.min.js). The other widgets are
// parts of the page that keep themselves up to date as those of every page do (app.js).
(function () {
  "use strict";
  var root = document.documentElement;
  var box = document.getElementById("dash");
  if (!box) { return; }
  var narrow = window.matchMedia("(max-width: 700px)");

  // Sizes the user chose for the text of a widget: the pages allow no styles in their markup
  function sizes(within) {
    within.querySelectorAll("[data-size]").forEach(function (one) {
      var size = parseFloat(one.getAttribute("data-size"));
      if (size >= 0.1 && size <= 20) { one.style.setProperty("--size", size); }
    });
  }

  // The values of a Measurement widget are as large as there's room for, beside each other or one under the other,
  // whichever is larger. How wide a text is differs from one computer's font to the next, so it's measured.
  var FIT_MOST = 80;
  var measuring = document.createElement("canvas").getContext("2d");
  // The width of a text as a part of its size
  function widthOf(one) {
    var look = window.getComputedStyle(one);
    measuring.font = look.fontWeight + " 100px " + look.fontFamily;
    return measuring.measureText(one.textContent).width / 99;
  }
  function wideOf(one) { return one ? Math.ceil(one.getBoundingClientRect().width) : 0; }
  // It goes by the outside of a widget, which nothing in it changes, or it could go on without end: a larger text can
  // bring a scroll bar, which leaves less room for it. Only on a phone is a widget as high as what's in it.
  var fitted = new ResizeObserver(function (all) {
    all.forEach(function (one) {
      var widget = one.target;
      var now = widget.offsetWidth + (isFree(widget) ? "" : "x" + widget.offsetHeight);
      if (widget.fittedAt === now) { return; }
      widget.fittedAt = now;
      fit(widget.querySelector("[data-fit]"));
    });
  });
  function isFree(widget) { return root.classList.contains("dash-phone") && !widget.closest(".phone-high"); }
  function fit(list) {
    if (!list) { return; }
    var body = list.closest(".w-body");
    list.classList.remove("no-times");
    if (!fitTo(body, list, body.offsetWidth) && list.querySelector(".w-time")) {
      // The values matter more than when they were measured
      list.classList.add("no-times");
      fitTo(body, list, body.offsetWidth);
    }
    // There's more than fits even so, and the scroll bar takes some of the width
    if (body.clientWidth < body.offsetWidth) { fitTo(body, list, body.clientWidth); }
  }
  function unitOf(size) { return Math.max(0.42 * size, Math.min(0.9, 0.9 * size)); }
  // Whether the values are at least about as large as the text around them
  function fitTo(body, list, outside) {
    var values = Array.prototype.map.call(list.querySelectorAll(".w-value"), function (one) {
      // One number with its unit, or several of a length of time
      var numbers = Array.prototype.slice.call(one.querySelectorAll(".w-big b"));
      var units = Array.prototype.slice.call(one.querySelectorAll(".w-big span"));
      var added = function (sum, part) { return sum + widthOf(part); };
      var pairs = units.length && units[0].classList.contains("u");
      return {
        numbers: numbers, units: units, of: one.querySelector(".w-of"), time: one.querySelector(".w-time"),
        long: Math.max(1.8, numbers.reduce(added, 0)) + (pairs ? 0.22 * (numbers.length - 1) : units.length ? 0.3 : 0),
        beside: units.reduce(added, 0) + (pairs ? 0.15 * units.length : 0), spaces: pairs ? 0.35 * (numbers.length - 1) : 0,
        share: units.length ? parseFloat(units[0].getAttribute("data-size")) / 0.9 : 0
      };
    });
    var look = window.getComputedStyle(body);
    var plain = parseFloat(window.getComputedStyle(list).fontSize);
    var wide = outside - parseFloat(look.paddingLeft) - parseFloat(look.paddingRight);
    var high = body.clientHeight - parseFloat(look.paddingTop) - parseFloat(look.paddingBottom);
    Array.prototype.forEach.call(list.parentNode.children, function (one) { if (one !== list) { high -= one.offsetHeight; } });
    if (wide <= 0 || !values.length) { return true; }
    var widget = body.closest(".w");
    var free = isFree(widget);
    var line = !free && widget.offsetHeight < 66;
    var low = !free && widget.offsetHeight < 92;
    var most = free ? 2.2 * plain : line ? 1.7 * plain : FIT_MOST;
    var best = null;
    var fewest = low ? values.length : 1;
    var share = function (across) {
      list.style.setProperty("--share", "calc((100% - " + 10 * (across - 1) + "px) / " + across + " - 0.1px)");
    };
    list.classList.toggle("placed", !low);
    for (var across = values.length; across >= fewest; across--) {
      var rows = Math.ceil(values.length / across);
      var width = (wide - 10 * (across - 1)) / across;
      if (width < 56 && across > fewest) { continue; }
      // How high a name is depends on the room beside it, and not on how it was before
      share(across);
      var size = values.reduce(function (least, one) {
        var time = low ? wideOf(one.time) : 0;
        // A name above the value has no width of its own there, but it has the space beside it
        var room = width - (time ? time + 8 : 0) - (low && !line && one.of ? 8 : 0) - one.spaces * plain;
        // As unitOf has it: the units grow with large numbers, and are never larger than small ones
        var units = one.beside * one.share;
        var both = room / (one.long + 0.42 * units);
        if (0.42 * both < 0.9 * plain) { both = (room - 0.9 * plain * units) / one.long; }
        if (0.9 * both < 0.9 * plain) { both = Math.min(plain, room / (one.long + 0.9 * units)); }
        var said = (one.of ? one.of.offsetHeight : 0) + (one.time && !low ? one.time.offsetHeight : 0);
        var height = free || line ? most : ((high - 6 * (rows - 1)) / rows - said) / 1.3;
        return Math.min(least, both, height);
      }, most);
      // Full rows look better than a value that's left over
      var worth = size * (values.length % across ? 0.85 : 1);
      if (!best || worth > best.worth * 1.05) { best = { across: across, size: size, worth: worth }; }
      if (free && size >= 1.25 * plain) { break; }
    }
    var enough = free || best.size >= 0.9 * plain;
    best.size = Math.max(best.size, 0.57 * plain);
    list.style.setProperty("--wide", "100cqw");
    share(best.across);
    values.forEach(function (one) {
      // Rounded down, as there's nothing to spare
      var size = Math.floor(best.size / plain * 1000) / 1000;
      one.numbers.forEach(function (number) { number.style.setProperty("--size", size); });
      one.units.forEach(function (unit) { unit.style.setProperty("--size", Math.floor(one.share * unitOf(size) * 1000) / 1000); });
    });
    return enough;
  }
  // Those in a part of the page that's new
  function fits(within) {
    within.querySelectorAll("[data-fit]").forEach(function (list) {
      fitted.observe(list.closest(".w"));
      fit(list);
    });
  }
  sizes(document);
  fits(document);

  // A list of steps shows the one that the program is in, below the one before it. Only as another one begins: after
  // that it stays where someone scrolled it to.
  function follows(within) {
    Array.prototype.forEach.call(within.querySelectorAll(".w-steps"), function (list) {
      var body = list.closest(".w-body");
      var now = list.querySelector("li.now");
      var which = now ? now.querySelector(".s-at").textContent : "";
      if (!body || body.stepShown === which) { return; }
      body.stepShown = which;
      if (!now) { return; }
      var first = now.previousElementSibling || now;
      body.scrollTop += first.getBoundingClientRect().top - body.getBoundingClientRect().top;
    });
  }
  follows(document);

  // A duty cycle that's set by dragging: its number is said on the way, and it's sent when it's let go of. One is
  // sent at a time, and the newest after it. The answer draws the widget again, but not under someone who has moved
  // the slider on meanwhile: then it's drawn after the last one. With the keyboard the slider stays the one in use.
  var SLIDE_WAIT = 150;
  var pressed = null;
  function slideOf(form) {
    return form.slide || (form.slide = { sent: null, waiting: false, dropped: false, timer: 0 });
  }
  function slidOn(form, slide) {
    var slider = form.querySelector("[data-slides]");
    return slide.waiting || slider === pressed || (slide.sent !== null && slider.value !== slide.sent);
  }
  function sendSlide(form) {
    var slide = slideOf(form);
    window.clearTimeout(slide.timer);
    slide.timer = 0;
    // It was drawn again meanwhile
    if (!form.isConnected || slide.sent !== null || !slide.waiting) { return; }
    slide.waiting = false;
    slide.dropped = false;
    slide.sent = form.querySelector("[data-slides]").value;
    window.htmx.trigger(form, "slid");
  }
  function drawAgain(form) {
    var slide = slideOf(form);
    if (!form.isConnected || !slide.dropped || slide.sent !== null || slidOn(form, slide)) { return; }
    slide.dropped = false;
    form.removeAttribute("data-typed");
    window.htmx.trigger(form.closest("[hx-get]"), "refresh");
  }
  document.addEventListener("input", function (event) {
    if (event.target.matches("[data-slides]")) { event.target.nextElementSibling.textContent = event.target.value + " %"; }
  });
  document.addEventListener("change", function (event) {
    var form = event.target.matches("[data-slides]") && event.target.closest("form.o-slide");
    if (!form) { return; }
    var slide = slideOf(form);
    slide.waiting = true;
    // Until it's answered, news don't draw the widget again. Also when it's back at where it was.
    form.setAttribute("data-typed", "");
    window.clearTimeout(slide.timer);
    slide.timer = window.setTimeout(sendSlide, SLIDE_WAIT, form);
  });
  // Another button of the widget, such as Off: what came last counts, so nothing of the slider is sent after it
  document.addEventListener("submit", function (event) {
    var part = event.target.closest(".w-part");
    var form = part && part.querySelector("form.o-slide");
    if (!form || form === event.target) { return; }
    var slide = slideOf(form);
    window.clearTimeout(slide.timer);
    slide.timer = 0;
    slide.waiting = false;
    if (slide.sent !== null) { slide.sent = form.querySelector("[data-slides]").value; }
    form.removeAttribute("data-typed");
  });
  document.addEventListener("pointerdown", function (event) {
    pressed = event.target.matches("[data-slides]") ? event.target : null;
  });
  ["pointerup", "pointercancel"].forEach(function (kind) {
    document.addEventListener(kind, function () {
      var form = pressed && pressed.closest("form.o-slide");
      pressed = null;
      // After its "change", if it was moved
      if (form) { window.setTimeout(drawAgain, 0, form); }
    });
  });
  function slideForm(event) {
    var form = event.detail && event.detail.ctx && event.detail.ctx.sourceElement;
    return form && form.matches && form.matches("form.o-slide") ? form : null;
  }
  var keyed = "";
  document.addEventListener("htmx:before:swap", function (event) {
    var form = slideForm(event);
    if (!form) { return; }
    if (slidOn(form, slideOf(form))) {
      event.preventDefault();
      slideOf(form).dropped = true;
      return;
    }
    var item = form.closest(".grid-stack-item");
    keyed = item && form.querySelector("[data-slides]:focus-visible") ? item.id : "";
    form.closest("[hx-get]").removeAttribute("data-behind");
  });
  document.addEventListener("htmx:finally:request", function (event) {
    var form = slideForm(event);
    if (!form || !form.isConnected) { return; }
    // It's still here: its answer wasn't drawn, or there was none
    var slide = slideOf(form);
    slide.sent = null;
    slide.dropped = true;
    if (slide.waiting) { if (!slide.timer) { sendSlide(form); } } else { drawAgain(form); }
  });
  document.addEventListener("htmx:after:swap", function (event) {
    sizes(event.target || document);
    fits(event.target || document);
    follows(event.target || document);
    var slider = keyed && document.querySelector("#" + CSS.escape(keyed) + " [data-slides]");
    if (!slider) { return; }
    keyed = "";
    if (document.activeElement === document.body) { slider.focus({ preventScroll: true }); }
  });

  // The − and + beside a field: they change what's in it, which only counts once it's sent
  var LEFT_ALONE = 60000;
  function digitsOf(text) { return (String(text).split(".")[1] || "").length; }
  document.addEventListener("click", function (event) {
    var button = event.target.closest && event.target.closest("button[data-step]");
    var field = button && button.form && button.form.querySelector("input:not([type=hidden])");
    if (!field) { return; }
    var now = parseFloat(field.value.replace(",", "."));
    var step = button.getAttribute("data-step");
    if (isNaN(now)) { return; }
    var next = now + parseFloat(step);
    var least = parseFloat(field.getAttribute("data-least"));
    var most = parseFloat(field.getAttribute("data-most"));
    if (next < least) { next = least; }
    if (next > most) { next = most; }
    field.value = String(Number(next.toFixed(Math.max(digitsOf(now), digitsOf(step)))));
    field.dispatchEvent(new Event("input", { bubbles: true }));
  });
  // What was typed there and never sent is given up after a minute: while it stands the widget isn't brought up to date
  document.addEventListener("input", function (event) {
    var form = event.target.form;
    if (!form || !form.matches(".p-type")) { return; }
    window.clearTimeout(form.leftAlone);
    form.leftAlone = window.setTimeout(function () {
      if (!form.isConnected || !form.hasAttribute("data-typed")) { return; }
      form.reset();
      if (form.contains(document.activeElement)) { document.activeElement.blur(); }
      form.querySelector("input:not([type=hidden])").dispatchEvent(new Event("input", { bubbles: true }));
    }, LEFT_ALONE);
  });

  // Full screen: without the menu and the bar, and where the browser can, without the browser's own. It's in the
  // address too, so a display on the wall can open it that way.
  var awake = null;
  var lit = null;
  function isFull() { return root.hasAttribute("data-full"); }
  function quiet() {
    if (!isFull()) { return; }
    root.setAttribute("data-full", "");
    window.clearTimeout(awake);
    awake = window.setTimeout(function () { if (isFull()) { root.setAttribute("data-full", "quiet"); } }, 3000);
  }
  // The screen stays on meanwhile, where the browser can do that
  function light() {
    if (!isFull() || document.hidden || !navigator.wakeLock) { return; }
    navigator.wakeLock.request("screen").then(function (lock) {
      if (lit) { lit.release(); }
      lit = lock;
      if (!isFull()) { lock.release(); lit = null; }
    }).catch(function () { /* not now, such as with little battery left */ });
  }
  function address(full) {
    var at = new URL(window.location.href);
    if (full) { at.searchParams.set("full", "1"); } else { at.searchParams.delete("full"); }
    history.replaceState(null, "", at);
  }
  function leave() {
    if (!isFull()) { return; }
    root.removeAttribute("data-full");
    window.clearTimeout(awake);
    address(false);
    if (lit) { lit.release(); lit = null; }
    if (document.fullscreenElement) { document.exitFullscreen(); }
    window.dispatchEvent(new Event("resize"));
  }
  document.addEventListener("click", function (event) {
    if (event.target.closest("[data-full-leave]")) { event.preventDefault(); leave(); return; }
    if (!event.target.closest("[data-full-open]") || event.ctrlKey || event.metaKey || event.shiftKey) { return; }
    event.preventDefault();
    root.setAttribute("data-full", "");
    address(true);
    quiet();
    light();
    if (root.requestFullscreen) { root.requestFullscreen().catch(function () { /* it's without the menu at least */ }); }
    window.dispatchEvent(new Event("resize"));
  });
  document.addEventListener("fullscreenchange", function () { if (!document.fullscreenElement) { leave(); } });
  document.addEventListener("keydown", function (event) { if (event.key === "Escape") { leave(); } else { quiet(); } });
  ["pointermove", "pointerdown"].forEach(function (kind) { document.addEventListener(kind, quiet); });
  document.addEventListener("visibilitychange", light);
  quiet();
  light();

  // The grid of a wide screen, there also while nothing is moved: what's looked at is what was arranged. A phone has
  // none, since the grid puts the widgets in its own order in the page.
  var places = box.getAttribute("data-places");
  var simulated = box.hasAttribute("data-phone-view");
  function isPhone() { return simulated || narrow.matches; }
  var widgets = Array.prototype.slice.call(box.querySelectorAll(".grid-stack-item"));
  var grid = null;
  var moved = false;

  // What's changed is saved as it's done, though never two requests at once: what comes meanwhile is collected and
  // goes with the next. What wasn't taken stays, and goes with the next one too.
  function fold(older, newer) {
    if (!older || !newer || Array.isArray(newer) || typeof newer !== "object" || typeof older !== "object") { return newer; }
    var both = Object.assign({}, older);
    Object.keys(newer).forEach(function (key) { both[key] = key in older ? fold(older[key], newer[key]) : newer[key]; });
    return both;
  }
  var savers = [];
  function Saver(address, taken) {
    this.address = address;
    this.taken = taken;
    this.waiting = null;
    this.sent = null;
    this.timer = 0;
    this.failed = false;
    this.after = [];
    savers.push(this);
  }
  Saver.prototype.post = function (change) {
    return fetch(this.address, {
      method: "POST", credentials: "same-origin", keepalive: true, body: JSON.stringify(change),
      headers: { "Content-Type": "application/json", "X-CSRF-Token": box.getAttribute("data-csrf") }
    });
  };
  // With a time to wait, for what comes in quick succession, such as a key that's held down
  Saver.prototype.tell = function (change, wait) {
    this.waiting = fold(this.waiting, change);
    window.clearTimeout(this.timer);
    this.timer = 0;
    if (wait) { this.timer = window.setTimeout(this.send.bind(this), wait); } else { this.send(); }
  };
  Saver.prototype.send = function () {
    var self = this;
    window.clearTimeout(this.timer);
    this.timer = 0;
    if (this.sent || !this.waiting) { return; }
    this.sent = this.waiting;
    this.waiting = null;
    this.post(this.sent).then(function (answer) {
      if (!answer.ok || answer.redirected) { throw new Error("not saved"); }
      return answer.json();
    }).then(function (got) {
      self.sent = null;
      self.failed = false;
      self.taken(got);
    }).catch(function () {
      if (!self.sent) { return; }
      self.waiting = fold(self.sent, self.waiting || {});
      self.sent = null;
      self.failed = true;
    }).then(function () {
      document.querySelector("[data-dash-problem]").hidden = !savers.some(function (one) { return one.failed; });
      if (self.waiting && !self.failed && !self.timer) { self.send(); }
      if (!self.sent && !self.timer) { self.after.splice(0).forEach(function (go) { go(); }); }
    });
  };
  Saver.prototype.unsaved = function () { return Boolean(this.sent || this.waiting); };
  // Once all is saved, or can't be
  Saver.prototype.done = function () {
    var self = this;
    if (!this.unsaved()) { return Promise.resolve(); }
    return new Promise(function (go) {
      self.after.push(go);
      self.send();
    });
  };
  Saver.prototype.drop = function () {
    window.clearTimeout(this.timer);
    this.timer = 0;
    this.waiting = null;
  };
  // Leaving by a link or a button waits for it, so that the next page has it, though not for long. What the button
  // undoes anyway isn't sent any more, and one that's on its way is waited for: it must not arrive after that.
  var leaving = false;
  function first(event, go, undone) {
    if (undone) { undone.drop(); }
    if (leaving || event.defaultPrevented || !savers.some(function (one) { return one.unsaved(); })) { return; }
    event.preventDefault();
    var ways = [Promise.all(savers.map(function (one) { return one.done(); }))];
    if (!undone || !undone.sent) { ways.push(new Promise(function (late) { window.setTimeout(late, 3000); })); }
    Promise.race(ways).then(function () {
      if (undone) { undone.drop(); }
      leaving = true;
      go();
      // Still here: it was a download, or a form with something missing
      window.setTimeout(function () { leaving = false; }, 1000);
    });
  }
  document.addEventListener("click", function (event) {
    var link = event.target.closest("a[href]");
    if (!link || link.target || event.button || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) { return; }
    first(event, function () { window.location.href = link.href; });
  });
  document.addEventListener("submit", function (event) {
    var form = event.target;
    var by = event.submitter;
    first(event, function () { form.requestSubmit(by); }, form.hasAttribute("data-phone-automatic") ? forPhone : null);
  });
  // Any other way of leaving sends what's left
  window.addEventListener("pagehide", function () {
    savers.forEach(function (one) {
      window.clearTimeout(one.timer);
      one.timer = 0;
      if (one.waiting) { one.post(fold(one.sent, one.waiting)); }
      one.waiting = null;
    });
  });
  // The order on a phone, which follows the grid until it has one of its own
  function known(got) {
    document.querySelector("[data-phone-automatic]").hidden = !got.own;
    if (forPhone.unsaved()) { return; }
    widgets.forEach(function (one) {
      var at = got.order.indexOf(one.getAttribute("data-id"));
      one.setAttribute("data-phone-at", at < 0 ? got.order.length : at);
    });
    if (isPhone()) { layOut(); }
  }
  var forGrid = places && new Saver(places, known);
  var forPhone = places && new Saver(box.getAttribute("data-phone"), known);

  function startGrid() {
    if (grid || !window.GridStack) { return; }
    grid = window.GridStack.init({
      column: Number(box.getAttribute("data-columns")), cellHeight: Number(box.getAttribute("data-row-height")), margin: 4,
      // With a finger by the grip only: on the rest of a widget it scrolls the page
      draggable: { handle: window.matchMedia("(pointer: fine)").matches ? ".w" : ".w-grip", cancel: "a, button, input" }, resizable: { handles: "se, sw" },
      staticGrid: !places, animate: false, float: false, alwaysShowResizeHandle: "mobile"
    }, box);
    if (!places) { return; }
    // Saved after each move, and only then
    grid.on("dragstart resizestart", function () { moved = true; });
    grid.on("change", function () {
      if (!moved) { return; }
      var now = {};
      grid.engine.nodes.forEach(function (one) { now[one.id] = [one.x, one.y, one.w || 1, one.h || 1]; });
      forGrid.tell(now, 200);
    });
  }
  function endGrid() {
    if (!grid) { return; }
    // Where each is, for when the window is wide again: the grid takes that with it
    var were = grid.engine.nodes.map(function (one) { return [one.el, { x: one.x, y: one.y, w: one.w || 1, h: one.h || 1 }]; });
    grid.destroy(false);
    grid = null;
    were.forEach(function (one) {
      Object.keys(one[1]).forEach(function (key) { one[0].setAttribute("gs-" + key, one[1][key]); });
      one[0].setAttribute("gs-id", one[0].getAttribute("data-id"));
    });
  }

  // On a phone the widgets are one below the other: in the order that was chosen for it, and those left out are gone,
  // or while editing at the end. They're moved in the page itself, so that the keyboard goes the same way.
  var leftOut = box.querySelector("[data-phone-out]");
  function isOut(one) { return one.hasAttribute("data-phone-hidden"); }
  function placeOf(one) { return Number(one.getAttribute("data-phone-at")); }
  function heightOf(one) { return Number(one.getAttribute("data-phone-height")) || 0; }
  function showHeight(one, height) {
    one.classList.toggle("phone-high", height > 0);
    if (height) { one.style.setProperty("--phone-height", height + "px"); }
  }
  // By 10 pixels at a time, within what a height can be
  function limited(pull, height) {
    var least = Number(pull.getAttribute("aria-valuemin"));
    return Math.max(least, Math.min(Number(pull.getAttribute("aria-valuemax")), Math.round(height / 10) * 10));
  }
  function layOut() {
    var phone = isPhone();
    if (phone) { endGrid(); }
    root.classList.toggle("dash-phone", phone);
    var next = widgets.slice();
    if (phone) {
      next.sort(function (a, b) { return placeOf(a) - placeOf(b); });
      var out = next.filter(isOut);
      next = next.filter(function (one) { return !isOut(one); });
      if (leftOut) {
        leftOut.hidden = !out.length;
        next.push(leftOut);
      }
      next = next.concat(out);
    }
    var focused = document.activeElement;
    next.forEach(function (one, at) {
      if (box.children[at] !== one) { box.insertBefore(one, box.children[at] || null); }
    });
    if (focused && focused !== document.activeElement && box.contains(focused)) { focused.focus({ preventScroll: true }); }
    var shown = next.filter(function (one) { return one !== leftOut && !isOut(one); });
    widgets.forEach(function (one) {
      showHeight(one, heightOf(one));
      if (!places) { return; }
      // One that's left out has no place to be dragged to
      if (isOut(one)) { one.removeAttribute("data-sort-item"); } else { one.setAttribute("data-sort-item", "widget"); }
      // Not disabled: that would take the focus from the one that's pressed to get it to the end
      one.querySelector('[data-phone-move="-1"]').setAttribute("aria-disabled", one === shown[0]);
      one.querySelector('[data-phone-move="1"]').setAttribute("aria-disabled", one === shown[shown.length - 1]);
      one.querySelector("[data-phone-fit]").hidden = !heightOf(one);
      var pull = one.querySelector("[data-phone-pull]");
      pull.setAttribute("aria-valuenow", heightOf(one) || limited(pull, one.querySelector(".w").offsetHeight));
      pull.setAttribute("aria-valuetext", pull.getAttribute(heightOf(one) ? "data-pixels" : "data-automatic").replace("{height}", heightOf(one)));
    });
    if (!phone) { startGrid(); }
  }
  layOut();
  box.setAttribute("data-ready", "");
  narrow.addEventListener("change", function () { layOut(); drawGraphs(); });

  // What's changed for a phone, and said to who can't see it
  if (places) {
    var saidOf = function (what, one) {
      var status = document.querySelector("[data-phone-said]");
      var among = shownNow();
      status.textContent = status.getAttribute(what).replace("{what}", one.getAttribute("aria-label"))
        .replace("{at}", among.indexOf(one) + 1).replace("{of}", among.length);
    };
    var shownNow = function () {
      return Array.prototype.filter.call(box.children, function (one) { return one !== leftOut && !isOut(one); });
    };
    var ordered = function (next, moved) {
      next.forEach(function (one, at) { one.setAttribute("data-phone-at", at); });
      widgets.filter(isOut).forEach(function (one) { one.setAttribute("data-phone-at", next.length); });
      layOut();
      forPhone.tell({ order: next.map(function (one) { return one.getAttribute("data-id"); }) });
      saidOf("data-moved", moved);
    };
    box.addEventListener("mycodo:sorted", function (event) { ordered(shownNow(), event.detail.item); });
    var resized = function (one, height, wait) {
      if (height) { one.setAttribute("data-phone-height", height); } else { one.removeAttribute("data-phone-height"); }
      layOut();
      var heights = {};
      heights[one.getAttribute("data-id")] = height || null;
      forPhone.tell({ heights: heights }, wait);
    };
    box.addEventListener("click", function (event) {
      var button = event.target.closest("[data-phone-move], [data-phone-hide], [data-phone-show], [data-phone-fit]");
      if (!button) { return; }
      var one = button.closest(".grid-stack-item");
      if (button.getAttribute("aria-disabled") === "true") { return; }
      if (button.hasAttribute("data-phone-move")) {
        var next = shownNow();
        var at = next.indexOf(one);
        next.splice(at, 1);
        next.splice(at + Number(button.getAttribute("data-phone-move")), 0, one);
        ordered(next, one);
        button.focus({ preventScroll: true });
        one.scrollIntoView({ block: "nearest" });
      } else if (button.hasAttribute("data-phone-fit")) {
        resized(one, 0);
        one.querySelector("[data-phone-pull]").focus({ preventScroll: true });
      } else {
        var out = button.hasAttribute("data-phone-hide");
        one.toggleAttribute("data-phone-hidden", out);
        layOut();
        drawGraphs();
        // The button is gone, and the one in its place would take it back: the focus is on the widget itself
        one.tabIndex = -1;
        one.focus({ preventScroll: true });
        var hidden = {};
        hidden[one.getAttribute("data-id")] = out;
        forPhone.tell({ hidden: hidden });
        saidOf(out ? "data-left-out" : "data-moved", one);
      }
    });
    // Its lower edge is pulled, or moved with the keys
    var pulled = null;
    box.addEventListener("pointerdown", function (event) {
      var pull = event.target.closest("[data-phone-pull]");
      if (!pull || event.button > 0) { return; }
      var one = pull.closest(".grid-stack-item");
      pulled = { one: one, pull: pull, from: event.pageY, was: one.querySelector(".w").offsetHeight, height: 0 };
      pull.setPointerCapture(event.pointerId);
    });
    box.addEventListener("pointermove", function (event) {
      if (!pulled) { return; }
      var height = limited(pulled.pull, pulled.was + event.pageY - pulled.from);
      if (!pulled.height && Math.abs(event.pageY - pulled.from) < 4) { return; }
      pulled.height = height;
      showHeight(pulled.one, height);
    });
    box.addEventListener("pointerup", function () {
      var done = pulled;
      pulled = null;
      if (done && done.height) { resized(done.one, done.height); }
    });
    box.addEventListener("pointercancel", function () {
      if (pulled) { showHeight(pulled.one, heightOf(pulled.one)); }
      pulled = null;
    });
    box.addEventListener("keydown", function (event) {
      var pull = event.target.closest("[data-phone-pull]");
      var by = { ArrowDown: 10, ArrowRight: 10, ArrowUp: -10, ArrowLeft: -10, PageDown: 100, PageUp: -100, Home: -1e5, End: 1e5 }[event.key];
      if (!pull || !by) { return; }
      event.preventDefault();
      var one = pull.closest(".grid-stack-item");
      resized(one, limited(pull, (heightOf(one) || one.querySelector(".w").offsetHeight) + by), 400);
    });
  }

  // A number as the pages write it: more digits after the point the smaller it is
  function said(value) {
    var size = Math.abs(value);
    if (size >= 1000) { return value.toLocaleString("en", { maximumFractionDigits: 0 }); }
    if (size >= 100) { return value.toFixed(1); }
    if (size >= 1) { return value.toFixed(2); }
    return value ? String(Number(value.toPrecision(3))) : "0";
  }
  // A length of time or an amount of data as people say it, as mycodo/units/automatic.py writes it: 1 d 12 h, 4.34 GB
  // :param stored: the unit it's stored in, second or megabyte
  function written(value, stored) {
    var time = stored === "second";
    var size = Math.abs(value);
    if (time && Math.round(size * 100) >= 6000) {
      var exact = size < 3600 ? 1 : size < 864000 ? 60 : size < 8640000 ? 3600 : 86400;
      var left = Math.round(size / exact) * exact;
      var parts = [];
      [[86400, "d"], [3600, "h"], [60, "min"], [1, "s"]].forEach(function (one) {
        var many = Math.floor(left / one[0]);
        left -= many * one[0];
        if (many) { parts.push(many.toLocaleString("en") + "\u00a0" + one[1]); }
      });
      return (value < 0 ? "-" : "") + parts.join(" ");
    }
    var units = time ? [[1, "s"], [1e-3, "ms"], [1e-6, "µs"]] : [[1e6, "TB"], [1e3, "GB"], [1, "MB"], [1e-3, "kB"]];
    var unit = !value ? [1, time ? "s" : "MB"] :
      units.find(function (one) { return size >= one[0] * 0.999995; }) || units[units.length - 1];
    var text = said(value / unit[0]);
    return (text.indexOf(".") >= 0 && text.indexOf("e") < 0 ? text.replace(/\.?0+$/, "") : text) + "\u00a0" + unit[1];
  }
  // The steps of an axis of time are those of a clock and a calendar
  var CLOCK = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400, 172800,
    432000, 864000, 1728000, 4320000, 8640000];
  function ofTime(low, high, many) {
    if (high <= low) { high = low + (Math.abs(low) || 1); }
    var step = CLOCK.find(function (one) { return one >= (high - low) / many; });
    // Less than a second apart, or many years: ECharts chooses
    if (!step || high - low < 2) { return {}; }
    return { interval: step, min: Math.floor(low / step) * step, max: Math.ceil(high / step) * step };
  }
  function css(name) { return getComputedStyle(root).getPropertyValue(name).trim(); }
  function colorOf(name) { return name.charAt(0) === "#" ? name : css(name === "gray" ? "--muted" : "--" + name); }
  function make(name, attributes, text) {
    var made = document.createElement(name);
    Object.keys(attributes || {}).forEach(function (key) { made.setAttribute(key, attributes[key]); });
    if (text !== undefined) { made.textContent = text; }
    return made;
  }
  function whenText(time, long) {
    return new Date(time).toLocaleString([], long ?
      { year: "numeric", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" } :
      { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit" });
  }

  // How high a strip for something that's on or off is, with the room between two, and what's under a graph
  var STRIP = 14;
  var SLIDER = 30;
  var graphs = [];

  function Graph(part) {
    var self = this;
    this.part = part;
    this.widget = part.closest(".grid-stack-item");
    this.plot = part.querySelector(".w-plot");
    this.legend = part.querySelector(".w-legend");
    this.message = part.querySelector(".w-said");
    this.address = part.getAttribute("data-graph");
    this.devices = part.getAttribute("data-graph-devices").split(" ");
    // The time it shows (none: up to now), the part of it that was zoomed into, and for how long it shows when that
    // was chosen for all graphs of the page
    this.base = null;
    this.window = null;
    this.span = "";
    this.hidden = {};
    this.got = null;
    this.finer = null;
    // When it last had an answer, whether one is on its way, and whether there was news meanwhile
    this.answered = 0;
    this.asking = false;
    this.again = false;
    this.due = 0;
    this.turn = 0;
    this.pressed = false;
    this.over = false;
    this.chart = window.echarts.init(this.plot);
    this.chart.on("datazoom", function (event) { self.zoomed(event); });
    this.chart.on("updateAxisPointer", function (event) {
      var info = event.axesInfo && event.axesInfo[0];
      if (!self.over || !info) { return; }
      self.tell(info.value);
      graphs.forEach(function (other) { if (other !== self) { other.point(info.value); } });
    });
    this.plot.addEventListener("pointerenter", function () { self.over = true; });
    this.plot.addEventListener("pointerleave", function () {
      self.over = false;
      graphs.forEach(function (one) { one.point(null); });
    });
    this.plot.addEventListener("pointerdown", function () { self.over = true; self.pressed = true; });
    this.plot.addEventListener("dblclick", function () { if (self.window) { self.whole(); } });
    var room = 0;
    new ResizeObserver(function () {
      self.chart.resize();
      if (!self.got) { return; }
      self.draw();
      // Much wider or narrower than what the values were asked for
      window.clearTimeout(room);
      room = window.setTimeout(function () {
        if (Math.abs(self.plot.clientWidth / self.width - 1) > 0.25) { self.load(); }
      }, 400);
    }).observe(this.plot);
    this.widget.addEventListener("click", function (event) {
      var button = event.target.closest("[data-graph-now], [data-graph-go], [data-graph-picture]");
      if (!button) { return; }
      if (button.hasAttribute("data-graph-now")) { self.now(); }
      else if (button.hasAttribute("data-graph-picture")) { self.picture(); }
      else { self.go(Number(button.getAttribute("data-graph-go"))); }
    });
    this.selecting();
    this.load();
  }

  // :param then: what's done once the values are here
  Graph.prototype.load = function (then) {
    var self = this;
    var turn = ++this.turn;
    var zoomed = this.window;
    var range = zoomed || this.base;
    this.width = this.plot.clientWidth;
    var query = new URLSearchParams({ width: String(this.width) });
    if (range) {
      query.set("start", String(range[0] / 1000));
      query.set("end", String(range[1] / 1000));
    } else if (this.span) { query.set("span", this.span); }
    this.asking = true;
    fetch(this.address + "?" + query, { credentials: "same-origin", cache: "no-store" }).then(function (answer) {
      // The login ran out, or the widget was taken off: the page says so
      if (answer.redirected || answer.status === 404 || answer.status === 403) { window.location.reload(); return null; }
      return answer.json();
    }).then(function (got) {
      // Another time was chosen since
      if (!got || turn !== self.turn) { return; }
      self.failed = !!got.problem;
      if (got.problem) { self.say(got.problem); return; }
      if (zoomed) { self.finer = got; } else { self.got = got; self.finer = null; }
      if (then) { then(); } else if (self.got) { self.draw(); }
    }).catch(function () {
      if (turn === self.turn) { self.failed = true; self.say("Mycodo doesn't answer."); }
    }).then(function () {
      if (turn !== self.turn) { return; }
      self.asking = false;
      self.answered = Date.now();
      if (self.again) { self.again = false; self.news(); }
    });
  };

  // What a device has measured is drawn when it would be seen: a pixel of a graph of a week stands for minutes. The
  // time counts from the last answer, and nothing is asked while one is on its way: a busy Raspberry Pi may take
  // longer to answer than the next measurement takes to come.
  // Of a program it's drawn at once when it was put elsewhere: with a button of the widget, for example.
  Graph.prototype.news = function (soon) {
    if (soon && this.due) { window.clearTimeout(this.due); this.due = 0; }
    if (this.base || this.window || this.due || document.hidden) { return; }
    if (this.asking) { this.again = true; return; }
    var self = this;
    var pixel = this.got ? (this.got.to - this.got.from) / Math.max(100, this.width) : 0;
    var wait = this.answered + (soon ? 500 : Math.min(300000, Math.max(this.failed ? 15000 : 2000, pixel))) - Date.now();
    this.due = window.setTimeout(function () {
      self.due = 0;
      if (!self.base && !self.window && !document.hidden) { self.load(); }
    }, Math.max(0, wait));
  };

  Graph.prototype.say = function (text) {
    this.message.textContent = text;
    this.message.hidden = !text;
  };

  Graph.prototype.now = function () { this.base = null; this.window = null; this.load(); };

  // All of the loaded time again, and what came since when that's up to now
  Graph.prototype.whole = function () {
    this.window = null;
    this.draw();
    if (!this.base) { this.load(); }
  };

  // Half of what's seen back, or forward up to now
  Graph.prototype.go = function (way) {
    if (!this.got) { return; }
    var seen = this.window || this.base || [this.got.from, this.got.to];
    var step = (seen[1] - seen[0]) / 2 * way;
    var next = [seen[0] + step, seen[1] + step];
    // Time went on since the values were loaded: nearly now is now
    var now = Date.now() - (seen[1] - seen[0]) * 0.05;
    if (!this.window) {
      if (next[1] >= now) { this.now(); } else { this.base = next; this.load(); }
      return;
    }
    var loaded = [this.got.from, this.got.to];
    if (next[1] >= now) { next = [loaded[1] - (seen[1] - seen[0]), loaded[1]]; }
    if (next[0] >= loaded[0] && next[1] <= loaded[1]) { this.window = next; this.load(); return; }
    // Out of what was loaded: that goes along, and what's zoomed into stays as long as it was
    var self = this;
    var ahead = way > 0 && loaded[1] + step >= Date.now() - (loaded[1] - loaded[0]) * 0.05;
    this.base = ahead ? null : [loaded[0] + step, loaded[1] + step];
    this.window = null;
    this.load(function () { self.window = next; self.draw(); self.load(); });
  };

  Graph.prototype.zoomed = function (event) {
    var self = this;
    var one = (event.batch || [event])[0];
    if (!this.got || (one.startValue === undefined && one.start === undefined)) { return; }
    var from = this.got.from;
    var to = this.got.to;
    var begin = one.startValue !== undefined && one.startValue !== null ? one.startValue : from + (to - from) * one.start / 100;
    var end = one.endValue !== undefined && one.endValue !== null ? one.endValue : from + (to - from) * one.end / 100;
    window.clearTimeout(this.settling);
    this.settling = window.setTimeout(function settle() {
      // Not while the slider is still held: drawing it anew would let go of it
      if (self.pressed) { self.settling = window.setTimeout(settle, 100); return; }
      if (end - begin >= (to - from) * 0.999) {
        if (self.window) { self.whole(); }
        return;
      }
      self.into(begin, end);
    }, 150);
  };

  // Zoom into a part of what's loaded, of five seconds at least
  Graph.prototype.into = function (begin, end) {
    if (end - begin < 5000) { var middle = (begin + end) / 2; begin = middle - 2500; end = middle + 2500; }
    this.window = [Math.max(this.got.from, begin), Math.min(this.got.to, end)];
    this.finer = null;
    this.draw();
    this.load();
  };

  // Dragging across the graph zooms into that part. The one of ECharts leaves something behind each time a graph is
  // drawn anew, and zooms once for each of those.
  Graph.prototype.selecting = function () {
    var self = this;
    var plot = this.plot;
    var box = make("div", { class: "w-selected", hidden: "" });
    var from = null;
    var pointer = 0;
    plot.append(box);
    function x(event) {
      var seen = self.window || [self.got.from, self.got.to];
      var ends = seen.map(function (time) { return self.chart.convertToPixel({ xAxisIndex: 0 }, time); });
      return Math.min(ends[1], Math.max(ends[0], event.clientX - plot.getBoundingClientRect().left));
    }
    function stop() { from = null; box.hidden = true; }
    plot.addEventListener("pointerdown", function (event) {
      // A second finger zooms by itself
      if (!event.isPrimary) { stop(); return; }
      var inside = event.clientY - plot.getBoundingClientRect().top < plot.clientHeight - self.below;
      if (event.button !== 0 || !inside || !self.got) { return; }
      from = x(event);
      pointer = event.pointerId;
    });
    plot.addEventListener("pointermove", function (event) {
      if (from === null || event.pointerId !== pointer) { return; }
      var to = x(event);
      if (box.hidden && Math.abs(to - from) < 6) { return; }
      if (box.hidden) { plot.setPointerCapture(pointer); box.hidden = false; }
      box.style.left = Math.min(from, to) + "px";
      box.style.width = Math.abs(to - from) + "px";
      box.style.bottom = self.below + "px";
    });
    plot.addEventListener("pointerup", function (event) {
      if (from === null || event.pointerId !== pointer) { return; }
      var ends = [from, x(event)].sort(function (a, b) { return a - b; });
      var dragged = !box.hidden && ends[1] - ends[0] >= 6;
      stop();
      if (!dragged) { return; }
      var times = ends.map(function (end) { return self.chart.convertFromPixel({ xAxisIndex: 0 }, end); });
      self.into(times[0], times[1]);
    });
    plot.addEventListener("pointercancel", stop);
    // ECharts holds on to every turn of the wheel, and the page couldn't be scrolled with the pointer on a graph: it
    // doesn't get them. With Ctrl, which is also what two fingers on a touchpad are, it zooms around the pointer.
    plot.addEventListener("wheel", function (event) {
      event.stopPropagation();
      if (!event.ctrlKey || !self.got) { return; }
      event.preventDefault();
      var zoom = self.chart.getOption().dataZoom[0];
      var at = self.chart.convertFromPixel({ xAxisIndex: 0 }, x(event));
      // A touchpad sends many small ones, a wheel a large one
      var times = Math.exp(Math.max(-60, Math.min(60, event.deltaY)) * 0.005);
      self.chart.dispatchAction({
        type: "dataZoom", dataZoomIndex: 0,
        startValue: Math.max(self.got.from, at - (at - zoom.startValue) * times),
        endValue: Math.min(self.got.to, at + (zoom.endValue - at) * times)
      });
    }, { capture: true, passive: false });
  };

  // A line's values: those of the whole time, with the finer ones in the part that's zoomed into
  Graph.prototype.valuesOf = function (line, what) {
    var values = line[what] || [];
    var finer = this.finer && this.finer.lines.find(function (one) { return one.id === line.id; });
    if (!finer) { return values; }
    var from = this.finer.from;
    var to = this.finer.to;
    return values.filter(function (one) { return one[0] < from; })
      .concat(finer[what] || [[from, null, null]], values.filter(function (one) { return one[0] > to; }));
  };

  Graph.prototype.draw = function () {
    var got = this.got;
    var look = got.look;
    this.option = this.optionOf(got, look);
    this.chart.setOption(this.option, { notMerge: true });
    var now = this.widget.querySelector("[data-graph-now]");
    if (now) {
      now.hidden = !this.base && !this.window;
      var later = this.widget.querySelector("[data-graph-go=\"1\"]");
      if (later) { later.disabled = !this.base && !this.window; }
    }
    var pointed = this.pointed;
    this.names();
    // What's under the pointer stays there when new values come
    if (pointed) { this.point(pointed); } else { this.tell(null); }
    var some = got.lines.some(function (line) { return line.points.length; });
    this.say(got.note || (some || !got.lines.length ? "" : "No values in this time."));
  };

  // The ends and the steps of an axis of time, from the values that are seen on it
  Graph.prototype.clock = function (lines, place, many) {
    var self = this;
    var seen = this.window || [this.got.from, this.got.to];
    var low = Infinity;
    var high = -Infinity;
    function has(value) {
      if (value === null || value === undefined) { return; }
      low = Math.min(low, value);
      high = Math.max(high, value);
    }
    lines.forEach(function (line) {
      if (line.axis !== place) { return; }
      ["points", "band"].forEach(function (what) {
        self.valuesOf(line, what).forEach(function (one) {
          if (one[0] >= seen[0] && one[0] <= seen[1]) { one.slice(1).forEach(has); }
        });
      });
      if (line.drawn === "columns") { has(0); }
    });
    this.got.marks.forEach(function (mark) { if (mark.axis === place) { has(mark.from); has(mark.to); } });
    return low > high ? {} : ofTime(low, high, many);
  };

  Graph.prototype.optionOf = function (got, look) {
    var self = this;
    var muted = css("--muted");
    var rule = css("--line");
    var size = Math.round(11 * (look.axis_size || 1));
    var shown = got.lines.filter(function (line) { return !self.hidden[line.id]; });
    var strips = got.lines.filter(function (line) { return line.axis === null; });
    var axes = got.axes;
    var height = this.plot.clientHeight;
    // A low one is only its lines: no times under it, and thinner strips
    var low = height < 75;
    var below = low ? 2 : size + 14 + (look.slider && height >= 120 ? SLIDER : 0);
    // With the names of the steps above the lines
    var top = low ? 2 : got.steps ? size + 10 : 8;
    var strip = Math.min(STRIP, Math.max(4, (height - below) * 0.4 / Math.max(1, strips.length)));
    var stripsHigh = !strips.length ? 0 : axes.length ? strips.length * strip + 6 : Math.max(8, height - below - top);
    // The titles of the axes are along them, and only where there's room to read them
    var along = height - below - stripsHigh - top;
    var title = look.axis_titles && along >= 80 ? Math.round(11 * (look.title_font || 1)) : 0;
    // "1 h 30 min" and "3000 rpm" are wider than a number
    var values = Math.round(size * axes.reduce(function (most, axis) {
      var unit = title ? 0 : (axis.symbol || "").length;
      return Math.max(most, axis.by_size ? 6.2 : unit > 1 ? Math.min(3.9 + 0.55 * unit, 8) : 0);
    }, title ? 3.8 : 4.8));
    var wide = values + (title ? title + 8 : 0);
    var left = axes.length ? wide * Math.ceil(axes.length / 2) : 10;
    var right = Math.max(14, wide * Math.floor(axes.length / 2));
    var range = [got.from, got.to];
    this.below = below;
    var grids = [];
    var xAxes = [];
    var yAxes = [];
    var series = [];
    function xAxis(labels) {
      xAxes.push({
        type: "time", gridIndex: grids.length - 1, min: range[0], max: range[1],
        axisLabel: { show: labels, color: muted, fontSize: size, hideOverlap: true }, axisTick: { show: labels },
        axisLine: { lineStyle: { color: rule } }, splitLine: { show: true, lineStyle: { color: rule } },
        axisPointer: { show: true, label: { show: false }, lineStyle: { color: muted, type: "dashed" } }
      });
    }
    if (axes.length) {
      grids.push({ left: left, right: right, top: top, bottom: below + stripsHigh, outerBoundsMode: "none" });
      xAxis(!strips.length && !low);
      axes.forEach(function (axis, place) {
        var onOff = axis.unit === "bool";
        var many = Math.max(1, Math.min(5, Math.round(along / 24)));
        var clock = axis.by_size === "second" ? self.clock(shown, place, many) : {};
        yAxes.push({
          type: "value", gridIndex: 0, position: place % 2 ? "right" : "left", offset: Math.floor(place / 2) * wide,
          // As many values as there's room for, and in a low one none at its edges, where they'd be cut off
          splitNumber: many,
          scale: true, min: axis.min !== null ? axis.min : onOff ? 0 : clock.min,
          max: axis.max !== null ? axis.max : onOff ? 1 : clock.max, interval: onOff ? 1 : clock.interval,
          axisLine: { show: place > 1, lineStyle: { color: rule } }, axisPointer: { show: false },
          splitLine: { show: place === 0, lineStyle: { color: rule } },
          name: title ? axis.of.join(", ") + (axis.symbol && !axis.by_size ? " (" + axis.symbol + ")" : "") : undefined,
          nameLocation: "middle", nameRotate: place % 2 ? -90 : 90, nameGap: values,
          nameTextStyle: { color: muted, fontSize: title }, nameTruncate: { maxWidth: along, ellipsis: "…" },
          axisLabel: {
            show: height >= 30, color: muted, fontSize: size, hideOverlap: true,
            showMinLabel: low && !onOff ? false : null, showMaxLabel: low && !onOff ? false : null,
            formatter: function (value) {
              if (axis.by_size) { return value ? written(value, axis.by_size) : "0"; }
              return onOff ? (value ? "On" : "Off") : Number(value.toPrecision(6)) + (axis.symbol && !title ? " " + axis.symbol : "");
            }
          }
        });
      });
    }
    if (strips.length) {
      grids.push({ left: left, right: right, height: stripsHigh - 6, bottom: below, outerBoundsMode: "none" });
      xAxis(!low);
      yAxes.push({ type: "value", gridIndex: grids.length - 1, show: false, min: 0, max: strips.length, axisPointer: { show: false } });
    }
    shown.forEach(function (line) {
      var color = colorOf(line.color);
      var points = self.valuesOf(line, "points");
      var one = { type: "line", name: line.id, color: color, showSymbol: false, symbol: "circle", connectNulls: false,
        emphasis: { disabled: true }, z: 3 };
      if (line.axis === null) {
        // A lane of its own, filled as far as it was on
        var lane = strips.length - 1 - strips.indexOf(line);
        one.xAxisIndex = grids.length - 1;
        one.yAxisIndex = axes.length;
        one.step = "end";
        one.lineStyle = { width: 1, color: color, opacity: 0.6 };
        one.areaStyle = { color: color, opacity: 0.9, origin: lane };
        one.data = points.map(function (point) {
          return [point[0], point[1] === null ? null : lane + 0.8 * Math.min(1, Math.max(0, point[1] / line.full))];
        });
        series.push(one);
        return;
      }
      one.xAxisIndex = 0;
      one.yAxisIndex = line.axis;
      one.data = points;
      one.lineStyle = { width: 1.7, color: color, type: line.dashed ? "dashed" : "solid" };
      if (line.drawn === "steps") { one.step = "end"; }
      if (line.drawn === "area") { one.areaStyle = { color: color, opacity: 0.25, origin: "start" }; }
      if (line.drawn === "points") { one.showSymbol = true; one.symbolSize = 4; one.lineStyle = { width: 0 }; }
      if (line.drawn === "columns") {
        one = { type: "bar", name: line.id, color: color, data: points, xAxisIndex: 0, yAxisIndex: line.axis,
          barMaxWidth: 24, emphasis: { disabled: true }, z: 3 };
      }
      var band = line.drawn === "columns" ? [] : self.valuesOf(line, "band");
      if (band.length) {
        // The lowest, not seen, and on it as much as the highest is above it, filled
        ["low", "high"].forEach(function (end) {
          series.push({
            type: "line", name: line.id + " " + end, stack: line.id, stackStrategy: "all", silent: true, color: color,
            xAxisIndex: 0, yAxisIndex: line.axis, showSymbol: false, lineStyle: { opacity: 0 }, z: 2,
            step: line.drawn === "steps" ? "end" : undefined, emphasis: { disabled: true },
            areaStyle: end === "high" ? { color: color, opacity: 0.2 } : undefined,
            data: band.map(function (each) {
              return [each[0], each[1] === null ? null : end === "low" ? each[1] : each[2] - each[1]];
            })
          });
        });
      }
      series.push(one);
    });
    got.marks.forEach(function (mark, place) {
      var color = colorOf(mark.color);
      var label = { show: !!mark.name, formatter: function () { return mark.name; }, color: css("--text"), fontSize: size };
      var at = (self.window || range)[0];
      var one = {
        type: "line", name: "mark " + place, xAxisIndex: 0, yAxisIndex: mark.axis, silent: true, color: color,
        // Its ends are values of the axis too, so that it's in sight
        data: [[at, mark.from], [at, null], [at, mark.to]], showSymbol: false, lineStyle: { width: 0 }, z: 1
      };
      if (mark.from === mark.to) {
        label.position = "insideEndTop";
        one.markLine = { silent: true, symbol: "none", animation: false, label: label, data: [{ yAxis: mark.from }],
          lineStyle: { color: color, type: "dashed", width: 1.5 } };
      } else {
        label.position = "insideTopLeft";
        one.markArea = { silent: true, animation: false, label: label, itemStyle: { color: color, opacity: 0.16 },
          data: [[{ yAxis: mark.from }, { yAxis: mark.to }]] };
      }
      series.push(one);
    });
    if (got.steps && axes.length) { this.stepsOf(got, series, yAxes, size); }
    var every = xAxes.map(function (_, place) { return place; });
    var seen = this.window || range;
    var zoom = [{
      type: "inside", xAxisIndex: every, filterMode: "filter", zoomOnMouseWheel: false, moveOnMouseMove: false,
      moveOnMouseWheel: false, preventDefaultMouseMove: false, startValue: seen[0], endValue: seen[1]
    }];
    if (look.slider && height >= 120) {
      zoom.push({
        type: "slider", xAxisIndex: every, filterMode: "filter", bottom: 4, height: SLIDER - 10, left: left, right: right,
        startValue: seen[0], endValue: seen[1], showDetail: false, brushSelect: false, borderColor: rule,
        fillerColor: css("--muted") + "33", handleStyle: { color: css("--panel"), borderColor: muted },
        moveHandleSize: 0, dataBackground: { lineStyle: { color: muted }, areaStyle: { color: muted, opacity: 0.15 } }
      });
    }
    return {
      animation: false, backgroundColor: "transparent", grid: grids, xAxis: xAxes, yAxis: yAxes, series: series,
      axisPointer: { link: [{ xAxisIndex: "all" }] },
      tooltip: { trigger: "axis", showContent: false },
      dataZoom: zoom
    };
  };

  // What a program's drawing has besides: its steps with their names above them and the one it's in shaded, a line at
  // now, and what's to do as marks along the bottom
  Graph.prototype.stepsOf = function (got, series, yAxes, size) {
    var self = this;
    var seen = this.window || [got.from, got.to];
    var wide = Math.max(1, this.plot.clientWidth - 60) / (seen[1] - seen[0]);
    var rule = css("--line");
    var areas = got.steps.map(function (step) {
      // The name, or the number where it's too narrow for that, or nothing
      var room = (Math.min(step.to, seen[1]) - Math.max(step.from, seen[0])) * wide;
      var name = room >= step.name.length * size * 0.56 + 6 ? step.name : room >= size * 1.4 ? String(step.number) : "";
      return [{
        xAxis: step.from, name: name, itemStyle: { color: step.now ? css("--accent") : "transparent", opacity: step.now ? 0.1 : 0 },
        label: { show: !!name, position: "top", distance: 3, color: css(step.now ? "--text" : "--muted"), fontSize: size, fontWeight: step.now ? "bold" : "normal" }
      }, { xAxis: step.to }];
    });
    var lines = got.steps.map(function (step) {
      return { xAxis: step.from, lineStyle: { color: rule, type: "solid", width: 1 }, label: { show: false } };
    });
    if (got.now) { lines.push({ xAxis: got.now, lineStyle: { color: css("--text"), type: "solid", width: 1.5 }, label: { show: false } }); }
    yAxes.push({ type: "value", gridIndex: 0, show: false, min: 0, max: 1, axisPointer: { show: false } });
    series.push({
      type: "scatter", name: "to do", xAxisIndex: 0, yAxisIndex: yAxes.length - 1, silent: true, z: 5, symbol: "triangle", symbolSize: 9,
      itemStyle: { color: css("--text") }, data: got.tasks.map(function (task) { return [task.at, 0.03]; }),
      markArea: { silent: true, animation: false, data: areas },
      markLine: { silent: true, symbol: "none", animation: false, data: lines }
    });
    self.stepped = wide;
  };
  // The step a moment is in, and what's to do about then
  Graph.prototype.saysOf = function (time) {
    var got = this.got;
    if (!got.steps) { return ""; }
    var step = got.steps.filter(function (one) { return one.from <= time && time < one.to; }).pop();
    var near = 7 / (this.stepped || 1);
    var tasks = got.tasks.filter(function (one) { return Math.abs(one.at - time) <= near; }).map(function (one) { return one.text; });
    return [step ? step.name : ""].concat(tasks).filter(Boolean).map(function (one) { return ", " + one; }).join("");
  };

  // The names under the graph, each a button that hides its line
  Graph.prototype.names = function () {
    var self = this;
    this.legend.hidden = this.got.look.legend === false;
    if (this.legend.hidden) { return; }
    this.legend.style.fontSize = 0.82 * (this.got.look.legend_size || 1) + "rem";
    this.values = {};
    var focused = this.legend.contains(document.activeElement) ? document.activeElement.getAttribute("data-line") : null;
    this.at = make("span", { "class": "at" });
    var buttons = this.got.lines.map(function (line) {
      var button = make("button", { type: "button", "data-line": line.id, "aria-pressed": String(!self.hidden[line.id]) });
      var svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      var mark = document.createElementNS("http://www.w3.org/2000/svg", "path");
      svg.setAttribute("viewBox", "0 0 16 8");
      svg.setAttribute("aria-hidden", "true");
      mark.setAttribute("d", "M0 4H16");
      mark.setAttribute("stroke", colorOf(line.color));
      mark.setAttribute("stroke-width", line.axis === null ? "8" : "3");
      if (line.dashed) { mark.setAttribute("stroke-dasharray", "4 2"); }
      svg.append(mark);
      self.values[line.id] = make("b");
      button.append(svg, make("span", {}, line.name), self.values[line.id]);
      button.addEventListener("click", function () {
        self.hidden[line.id] = !self.hidden[line.id];
        self.draw();
      });
      return button;
    });
    if (buttons.length > 2) {
      // To pick a few of many lines
      var some = this.got.lines.some(function (line) { return !self.hidden[line.id]; });
      var all = make("button", { type: "button", "data-line": "", "class": "all" }, self.legend.getAttribute(some ? "data-hide-all" : "data-show-all"));
      all.addEventListener("click", function () {
        self.got.lines.forEach(function (line) { self.hidden[line.id] = some; });
        self.draw();
      });
      buttons.push(all);
    }
    this.legend.replaceChildren.apply(this.legend, buttons.concat(this.at));
    if (focused !== null) {
      buttons.forEach(function (button) { if (button.getAttribute("data-line") === focused) { button.focus(); } });
    }
  };

  function textOf(line, value) {
    if (value === null || value === undefined) { return "–"; }
    if (line.by_size) { return written(value, line.by_size); }
    if (line.on_off) {
      return value === 0 ? "Off" : value === 1 ? "On" : "On for " + Math.round(value * 100) + " %";
    }
    return said(value) + (line.symbol ? " " + line.symbol : "");
  }

  // The values at a moment, or without one the newest
  Graph.prototype.tell = function (time) {
    var self = this;
    this.pointed = time;
    if (!this.got || !this.values || this.legend.hidden) { return; }
    this.got.lines.forEach(function (line) {
      var points = self.valuesOf(line, "points");
      var point = null;
      if (time === null && self.got.now) {
        // A program's line goes on after now
        var past = points.filter(function (one) { return one[0] < self.got.now; });
        point = near(past.length ? past : points, self.got.now, true);
      } else if (time === null && self.got.begun === false && line.id === "plan") {
        point = null;
      } else if (time === null) {
        point = points.filter(function (one) { return one[1] !== null; }).pop();
      } else {
        point = near(points, time, line.drawn === "steps" || line.drawn === "strip");
      }
      var text = textOf(line, point ? point[1] : null);
      var band = time !== null && point && point[1] !== null && near(self.valuesOf(line, "band"), time, false);
      if (band && band[1] !== null && !line.on_off) { 
        var each = function (one) { return line.by_size ? written(one, line.by_size) : said(one); };
        text += " (" + each(band[1]) + " to " + each(band[2]) + ")";
      }
      self.values[line.id].textContent = text;
    });
    this.at.textContent = time === null ? "" : whenText(time, this.got.to - this.got.from > 5 * 86400000) + this.saysOf(time);
  };

  // The point at a moment: the last one before it for a value that holds, and the nearest for any other
  function near(points, time, holds) {
    var low = 0;
    var high = points.length;
    while (low < high) {
      var middle = (low + high) >> 1;
      if (points[middle][0] <= time) { low = middle + 1; } else { high = middle; }
    }
    var before = points[low - 1];
    var after = points[low];
    if (holds || !before || !after) { return before || (holds ? null : after) || null; }
    return time - before[0] <= after[0] - time ? before : after;
  }

  // Another graph is pointed at: this one shows the same moment
  Graph.prototype.point = function (time) {
    if (!this.got) { return; }
    var seen = this.window || [this.got.from, this.got.to];
    if (time === null || time < seen[0] || time > seen[1]) {
      this.chart.dispatchAction({ type: "updateAxisPointer", currTrigger: "leave" });
      this.tell(null);
      return;
    }
    this.chart.dispatchAction({ type: "showTip", x: this.chart.convertToPixel({ xAxisIndex: 0 }, time), y: 12 });
    this.tell(time);
  };

  // A picture of it with its name and its lines' names, which the page shows beside the drawing
  Graph.prototype.picture = function () {
    if (!this.option) { return; }
    var width = Math.max(480, this.plot.clientWidth);
    var name = this.part.getAttribute("data-name");
    var place = make("div");
    place.style.cssText = "position:absolute;left:-99999px;width:" + width + "px";
    var self = this;
    var lines = this.got.lines.filter(function (line) { return !self.hidden[line.id]; });
    var text = css("--text");
    var names = {
      top: 30, left: 10, right: 10, itemWidth: 16, itemHeight: 4, icon: "roundRect", textStyle: { color: text, fontSize: 12 },
      data: lines.map(function (line) { return { name: line.id }; }),
      formatter: function (id) {
        var line = lines.find(function (one) { return one.id === id; });
        return line ? line.name : "";
      }
    };
    var head = 40 + 18 * Math.ceil(lines.reduce(function (sum, line) { return sum + 40 + 7 * line.name.length; }, 0) / (width - 20));
    place.style.height = this.plot.clientHeight + head + "px";
    document.body.append(place);
    var chart = window.echarts.init(place);
    var option = Object.assign({}, this.option, {
      backgroundColor: css("--panel"), legend: names,
      dataZoom: this.option.dataZoom.slice(0, 1),
      title: { text: name, left: 10, top: 6, textStyle: { color: text, fontSize: 14 } },
      grid: this.option.grid.map(function (one) { return one.top === undefined ? one : Object.assign({}, one, { top: head + 4 }); })
    });
    chart.setOption(option);
    // The end of what it shows, in the time of this place
    var seen = (this.window || [0, this.got.to])[1];
    var link = make("a", { href: chart.getDataURL({ type: "png", pixelRatio: 2 }) });
    link.download = (name.replace(/[^\p{L}\p{N}._ -]+/gu, " ").trim() || "graph") + " " +
      new Date(seen - new Date(seen).getTimezoneOffset() * 60000).toISOString().slice(0, 16).replace(":", "") + ".png";
    link.click();
    chart.dispose();
    place.remove();
  };

  // One that's left out on a phone asks for no values
  function drawGraphs() {
    if (!window.echarts) { return; }
    document.querySelectorAll("[data-graph]").forEach(function (part) {
      if (isPhone() && isOut(part.closest(".grid-stack-item"))) { return; }
      if (!graphs.some(function (one) { return one.part === part; })) { graphs.push(new Graph(part)); }
    });
  }
  drawGraphs();
  document.addEventListener("pointerup", function () { graphs.forEach(function (one) { one.pressed = false; }); });
  document.addEventListener("pointercancel", function () { graphs.forEach(function (one) { one.pressed = false; }); });
  // A device has measured, which app.js hears of
  document.addEventListener("mycodo:news", function (event) {
    var status = event.detail.kind === "status";
    if (!status && event.detail.kind !== "measurements" && event.detail.kind !== "channel") { return; }
    graphs.forEach(function (one) {
      if (one.devices.indexOf(event.detail.device) < 0 || (status && one.got && !one.got.steps)) { return; }
      one.news(status);
    });
  });
  // Time goes on also while nothing is measured, and what happened while the page wasn't looked at wasn't heard
  window.setInterval(function () { graphs.forEach(function (one) { one.news(); }); }, 60000);
  document.addEventListener("visibilitychange", function () {
    if (!document.hidden) { graphs.forEach(function (one) { one.news(); }); }
  });
  var span = document.querySelector("[data-dash-span]");
  if (span) {
    span.addEventListener("change", function () {
      graphs.forEach(function (one) { one.span = span.value; one.now(); });
    });
  }
  // The colors are the theme's
  window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", function () {
    graphs.forEach(function (one) { if (one.got) { one.draw(); } });
  });
})();
