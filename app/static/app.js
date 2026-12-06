// Small progressive enhancements. Everything works without JS.
(function () {
  "use strict";

  // Show timestamps in the viewer's local time zone.
  document.querySelectorAll("time[datetime]").forEach(function (el) {
    var d = new Date(el.getAttribute("datetime"));
    if (!isNaN(d)) {
      el.textContent = d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
      el.title = d.toISOString();
    }
  });

  // Confirm destructive actions: <form data-confirm="Are you sure?">
  document.querySelectorAll("form[data-confirm]").forEach(function (form) {
    form.addEventListener("submit", function (e) {
      if (!window.confirm(form.getAttribute("data-confirm"))) e.preventDefault();
    });
  });

  // Confirm one particular submit button: <button data-confirm-button="Sure?">
  document.querySelectorAll("button[data-confirm-button]").forEach(function (btn) {
    btn.addEventListener("click", function (e) {
      if (!window.confirm(btn.getAttribute("data-confirm-button"))) e.preventDefault();
    });
  });

  // Copy buttons next to read-only inputs.
  document.querySelectorAll("[data-copy]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var input = btn.parentElement.querySelector("input");
      input.select();
      (navigator.clipboard ? navigator.clipboard.writeText(input.value) : Promise.reject())
        .catch(function () { document.execCommand("copy"); })
        .finally(function () { btn.textContent = "Copied!"; });
    });
  });
  document.querySelectorAll("[data-select-on-focus]").forEach(function (el) {
    el.addEventListener("focus", function () { el.select(); });
  });

  // Show an element only while a <select> has a value: <label data-show-if="select-id">
  document.querySelectorAll("[data-show-if]").forEach(function (el) {
    var sel = document.getElementById(el.getAttribute("data-show-if"));
    if (!sel) return;
    var sync = function () { el.hidden = !sel.value; };
    sel.addEventListener("change", sync);
    sync();
  });

  // Show an element only while a <select> has one value: <div data-show-when="select-id=value">
  document.querySelectorAll("[data-show-when]").forEach(function (el) {
    var parts = el.getAttribute("data-show-when").split("=");
    var sel = document.getElementById(parts[0]);
    if (!sel) return;
    var sync = function () { el.hidden = sel.value !== parts.slice(1).join("="); };
    sel.addEventListener("change", sync);
    sync();
  });

  // Show an element only while a checkbox is ticked: <div data-show-when-checked="checkbox-id">
  document.querySelectorAll("[data-show-when-checked]").forEach(function (el) {
    var box = document.getElementById(el.getAttribute("data-show-when-checked"));
    if (!box) return;
    var sync = function () { el.hidden = !box.checked; };
    box.addEventListener("change", sync);
    sync();
  });

  // Show an element only while a radio group has one value: <div data-show-when-radio="name=value">
  document.querySelectorAll("[data-show-when-radio]").forEach(function (el) {
    var parts = el.getAttribute("data-show-when-radio").split("=");
    var radios = document.querySelectorAll('input[type=radio][name="' + parts[0] + '"]');
    var sync = function () {
      var on = Array.prototype.some.call(radios, function (r) { return r.checked && r.value === parts[1]; });
      el.hidden = !on;
    };
    radios.forEach(function (r) { r.addEventListener("change", sync); });
    sync();
  });

  // New request: only offer the in-stock colours of the chosen filament type, and say whether
  // the choice is in stock.
  var material = document.getElementById("material");
  var colour = document.getElementById("color");
  var status = document.getElementById("filament-status");
  if (material && colour) {
    var groups = colour.querySelectorAll("optgroup[data-material]");
    var syncColours = function () {
      groups.forEach(function (g) {
        var show = !material.value || g.getAttribute("data-material") === material.value;
        g.hidden = !show;
        g.disabled = !show;
      });
      var opt = colour.selectedOptions[0];
      if (opt && opt.parentElement.disabled) colour.value = "";
      syncStatus();
    };
    var syncStatus = function () {
      if (!status) return;
      var opt = colour.selectedOptions[0];
      var picked = material.selectedOptions[0];
      if (!material.value) status.textContent = "";
      else if (opt && opt.hasAttribute("data-other")) status.textContent = "Not in stock: this would need to be ordered.";
      else if (colour.value) status.textContent = "Available: in stock.";
      else if (picked && picked.hasAttribute("data-in-stock")) status.textContent = "This type is in stock.";
      else status.textContent = "Not in stock: this type would need to be ordered.";
    };
    colour.addEventListener("change", function () {
      var opt = colour.selectedOptions[0];
      var group = opt && opt.parentElement;
      // Picking an in-stock colour with "Any type" selects that colour's type.
      if (!material.value && group && group.hasAttribute("data-material")) {
        material.value = group.getAttribute("data-material");
        syncColours();
      }
      syncStatus();
    });
    material.addEventListener("change", syncColours);
    syncColours();
  }

  // While a model import is running, poll and refresh when it finishes.
  var poll = document.querySelector("[data-scrape-poll]");
  if (poll) {
    var url = poll.getAttribute("data-scrape-poll");
    var tries = 0;
    var timer = setInterval(function () {
      if (++tries > 100) return clearInterval(timer);
      fetch(url, { headers: { Accept: "application/json" }, credentials: "same-origin" })
        .then(function (r) { return r.json(); })
        .then(function (d) {
          if (d.scrape_status !== "queued") { clearInterval(timer); window.location.reload(); }
        })
        .catch(function () {});
    }, 2500);
  }
})();
