/* GEOPRAM LIMS - small UI helpers: toasts, OTP boxes, loading buttons, file inputs. */
(function () {
  "use strict";
  var ICONS = {
    ok: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" aria-hidden="true"><path d="M5 12l5 5 9-10"/></svg>',
    error: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>',
    warn: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" aria-hidden="true"><path d="M12 8v5M12 17h.01"/><circle cx="12" cy="12" r="9"/></svg>'
  };

  // ---------- toasts
  var box = document.querySelector(".toasts");
  function toast(msg, kind) {
    if (!box) { box = document.createElement("div"); box.className = "toasts"; box.setAttribute("aria-live", "polite"); document.body.appendChild(box); }
    var t = document.createElement("div");
    t.className = "toast " + (kind || "ok"); t.setAttribute("role", "status");
    t.innerHTML = '<span class="ic">' + (ICONS[kind] || ICONS.ok) + '</span><span class="m"></span><button class="x" type="button" aria-label="Close">×</button>';
    t.querySelector(".m").textContent = msg;
    box.appendChild(t); wire(t);
  }
  function wire(t) {
    requestAnimationFrame(function () { t.classList.add("show"); });
    var close = function () { t.classList.remove("show"); setTimeout(function () { t.remove(); }, 350); };
    t.querySelector(".x").addEventListener("click", close);
    if (!t.classList.contains("error")) setTimeout(close, 6500);
  }
  document.querySelectorAll(".toasts .toast").forEach(wire);
  window.GPToast = toast;

  // ---------- loading state on submit
  document.addEventListener("submit", function (e) {
    var f = e.target;
    if (f.dataset.confirm && !confirm(f.dataset.confirm)) { e.preventDefault(); return; }
    var b = f.querySelector("button[type=submit]:not(.link-btn)");
    if (b && !f.hasAttribute("data-noload")) setTimeout(function () { b.classList.add("loading"); }, 0);
  });

  // ---------- OTP: six boxes feeding a hidden input
  document.querySelectorAll("[data-otp]").forEach(function (wrap) {
    var hidden = wrap.querySelector("input[type=hidden]");
    var boxes = Array.prototype.slice.call(wrap.querySelectorAll(".otp input"));
    function sync() {
      hidden.value = boxes.map(function (b) { return b.value; }).join("");
      if (hidden.value.length === boxes.length) {
        var form = wrap.closest("form");
        var pw = form.querySelector("input[type=password]");
        if (!pw || pw.value.length >= 8) setTimeout(function () { form.requestSubmit ? form.requestSubmit() : form.submit(); }, 150);
      }
    }
    boxes.forEach(function (b, i) {
      b.addEventListener("input", function () {
        b.value = b.value.replace(/\D/g, "").slice(-1);
        if (b.value && boxes[i + 1]) boxes[i + 1].focus();
        sync();
      });
      b.addEventListener("keydown", function (e) {
        if (e.key === "Backspace" && !b.value && boxes[i - 1]) boxes[i - 1].focus();
      });
      b.addEventListener("paste", function (e) {
        var d = (e.clipboardData || window.clipboardData).getData("text").replace(/\D/g, "").slice(0, boxes.length);
        if (!d) return;
        e.preventDefault();
        d.split("").forEach(function (ch, k) { boxes[k].value = ch; });
        (boxes[d.length] || boxes[boxes.length - 1]).focus();
        sync();
      });
    });
    if (boxes[0]) boxes[0].focus();
  });

  // ---------- resend code with countdown
  document.querySelectorAll("[data-resend]").forEach(function (btn) {
    var csrf = document.querySelector('meta[name="csrf-token"]').content;
    var left = 60, timer;
    function tick() {
      if (left <= 0) { btn.disabled = false; btn.textContent = "Send a new code"; clearInterval(timer); return; }
      btn.disabled = true; btn.textContent = "Send a new code in " + left + " s"; left--;
    }
    tick(); timer = setInterval(tick, 1000);
    btn.addEventListener("click", function () {
      btn.disabled = true;
      fetch(btn.dataset.resend, { method: "POST", headers: { "X-CSRF-Token": csrf }, credentials: "same-origin" })
        .then(function (r) { return r.json(); })
        .then(function (j) {
          if (j.ok) { toast("A new code is on its way. Check your inbox and spam folder.", "ok"); left = 60; timer = setInterval(tick, 1000); tick(); }
          else { toast(j.error || "Could not send a new code.", "error"); btn.disabled = false; }
        }).catch(function () { btn.disabled = false; });
    });
  });

  // ---------- show / hide password
  document.querySelectorAll("[data-toggle-pw]").forEach(function (b) {
    b.addEventListener("click", function () {
      var i = b.parentNode.querySelector("input");
      i.type = i.type === "password" ? "text" : "password";
      b.textContent = i.type === "password" ? "Show" : "Hide";
    });
  });

  // ---------- file input label
  document.querySelectorAll(".file-drop input[type=file]").forEach(function (inp) {
    inp.addEventListener("change", function () {
      var lab = inp.closest(".file-drop"), f = inp.files[0];
      var max = parseFloat(inp.dataset.maxMb || "4");
      if (f && f.size > max * 1048576) { toast("That file is " + (f.size / 1048576).toFixed(1) + " MB. The limit is " + max + " MB; please compress it.", "error"); inp.value = ""; lab.classList.remove("has"); return; }
      lab.classList.toggle("has", !!f);
      var s = lab.querySelector(".fname"); if (s) s.textContent = f ? f.name + " (" + Math.round(f.size / 1024) + " KB)" : "";
    });
  });

  // ---------- copy buttons
  document.querySelectorAll("[data-copy]").forEach(function (b) {
    b.addEventListener("click", function () {
      var el = document.querySelector(b.dataset.copy);
      navigator.clipboard.writeText(el.value || el.textContent).then(function () { toast("Copied.", "ok"); });
    });
  });

  // ---------- institution: new vs join
  var seg = document.querySelectorAll("input[name=inst_mode]");
  function segSync() {
    var v = document.querySelector("input[name=inst_mode]:checked");
    document.querySelectorAll("[data-when]").forEach(function (el) {
      var on = v && el.dataset.when === v.value;
      el.hidden = !on;
      el.querySelectorAll("input,select").forEach(function (i) { if (i.dataset.req) i.required = on; });
    });
  }
  seg.forEach(function (r) { r.addEventListener("change", segSync); }); if (seg.length) segSync();

  // course duration form: show only the fields for the chosen pace
  document.querySelectorAll("form[data-pace]").forEach(function (f) {
    function sync() {
      var v = (f.querySelector("input[name=pace]:checked") || {}).value || "self";
      f.querySelectorAll("[data-for]").forEach(function (el) { el.hidden = el.getAttribute("data-for") !== v; });
    }
    f.addEventListener("change", sync); sync();
  });
  // compare picker: at most 4 students
  document.querySelectorAll("form[data-compare]").forEach(function (f) {
    var btn = f.querySelector("[data-compare-go]");
    function sync() {
      var n = f.querySelectorAll("input[name=id]:checked").length;
      if (btn) { btn.disabled = n < 2 || n > 4; btn.textContent = "Compare selected (" + n + ")"; }
    }
    f.addEventListener("change", sync); sync();
  });

  // makeup picker shortcuts
  document.querySelectorAll("[data-pick]").forEach(function (b) {
    b.addEventListener("click", function () {
      var k = b.getAttribute("data-pick"), f = b.closest("form");
      f.querySelectorAll("input[name=ident]").forEach(function (c) {
        if (k === "none") c.checked = false; else if (c.getAttribute("data-kind") === k) c.checked = true;
      });
    });
  });
})();
