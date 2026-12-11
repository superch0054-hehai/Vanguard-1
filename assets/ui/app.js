/* 平台前端 v2 共享交互。无依赖。 */
(function () {
  "use strict";

  var toastEl = null;
  var toastTimer = 0;

  /* kind：ok / bad / info（只改左边那条色条，文字样式不变） */
  function toast(text, kind) {
    toastEl = toastEl || document.getElementById("ui-toast");
    if (!toastEl) return;
    toastEl.textContent = String(text || "");
    toastEl.className = "ui-toast" + (kind ? " " + kind : "");
    toastEl.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { toastEl.hidden = true; }, 2600);
  }

  function searchOpen() {
    var mask = document.getElementById("ui-search");
    var input = document.getElementById("ui-search-q");
    if (!mask) return;
    mask.hidden = false;
    if (input) {
      input.value = "";
      filter("");
      setTimeout(function () { input.focus(); }, 20);
    }
  }

  function searchClose() {
    var mask = document.getElementById("ui-search");
    if (mask) mask.hidden = true;
  }

  function filter(q) {
    var needle = String(q || "").trim().toLowerCase();
    var items = document.querySelectorAll("#ui-search-list .ui-search-item");
    for (var i = 0; i < items.length; i++) {
      var key = (items[i].getAttribute("data-search") || "").toLowerCase();
      items[i].hidden = !!needle && key.indexOf(needle) < 0;
    }
  }

  document.addEventListener("click", function (e) {
    if (e.target.closest("#ui-search-open")) {
      e.preventDefault();
      searchOpen();
      return;
    }
    var mask = e.target.closest("#ui-search");
    if (mask && (e.target === mask || e.target.closest("[data-search-close]"))) {
      searchClose();
    }
  });

  document.addEventListener("input", function (e) {
    if (e.target && e.target.id === "ui-search-q") filter(e.target.value);
  });

  document.addEventListener("keydown", function (e) {
    var tag = (document.activeElement && document.activeElement.tagName) || "";
    var typing = /INPUT|TEXTAREA|SELECT/.test(tag);
    if (e.key === "/" && !typing) {
      e.preventDefault();
      searchOpen();
      return;
    }
    if (e.key === "Escape") searchClose();
  });

  function navSet(btn, sub, open) {
    sub.classList.toggle("open", open);
    btn.setAttribute("aria-expanded", open ? "true" : "false");
    var group = btn.closest(".ui-nav-group");
    if (group) group.classList.toggle("open", open);
  }

  function navScroll(link) {
    if (!link) return;
    if (window.matchMedia && window.matchMedia("(max-width:900px)").matches) {
      link.scrollIntoView({ inline: "center", block: "nearest" });
    }
  }

  function navInit() {
    var buttons = document.querySelectorAll("[data-nav-group]");
    var active = null;
    var i;
    for (i = 0; i < buttons.length; i++) {
      var sub = document.getElementById("nav-" + buttons[i].getAttribute("data-nav-group"));
      if (sub && sub.querySelector(".on")) active = buttons[i];
    }
    var stored = null;
    try { stored = localStorage.getItem("ui-nav-open"); } catch (err) {}
    var target = active;
    if (!target && stored) {
      for (i = 0; i < buttons.length; i++) {
        if (buttons[i].getAttribute("data-nav-group") === stored) target = buttons[i];
      }
    }
    for (i = 0; i < buttons.length; i++) {
      var s = document.getElementById("nav-" + buttons[i].getAttribute("data-nav-group"));
      if (s) navSet(buttons[i], s, buttons[i] === target);
    }
    if (target) {
      try { localStorage.setItem("ui-nav-open", target.getAttribute("data-nav-group")); } catch (err) {}
    }
    if (active) {
      navScroll(document.querySelector(".ui-sub.open .ui-subitem.on")
                || document.querySelector(".ui-sub.open .ui-subitem"));
    }
  }

  document.addEventListener("click", function (e) {
    var btn = e.target.closest("[data-nav-group]");
    if (!btn) return;
    var key = btn.getAttribute("data-nav-group");
    var sub = document.getElementById("nav-" + key);
    if (!sub) return;
    var open = !sub.classList.contains("open");
    var all = document.querySelectorAll("[data-nav-group]");
    for (var i = 0; i < all.length; i++) {
      var other = document.getElementById("nav-" + all[i].getAttribute("data-nav-group"));
      if (other && all[i] !== btn) navSet(all[i], other, false);
    }
    navSet(btn, sub, open);
    if (open) navScroll(sub.querySelector(".ui-subitem"));
    try { localStorage.setItem("ui-nav-open", open ? key : ""); } catch (err) {}
  });

  navInit();

  window.UI = { toast: toast, searchOpen: searchOpen, searchClose: searchClose };
})();
