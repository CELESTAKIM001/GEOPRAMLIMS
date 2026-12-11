/* GEOPRAM LMS - exam attempt: autosave, timer, full screen, violation reporting. */
(function () {
  "use strict";
  var b = document.body.dataset;
  var csrf = document.querySelector('meta[name="csrf-token"]').content;
  var form = document.getElementById("submitForm");
  var gate = document.getElementById("gate");
  var gateTitle = document.getElementById("gateTitle");
  var gateText = document.getElementById("gateText");
  var gateBtn = document.getElementById("gateBtn");
  var total = document.querySelectorAll(".exam-questions .qbox").length;
  var submitting = false;
  var needFs = b.fullscreen === "1" && !matchMedia("(pointer: coarse)").matches && !!document.documentElement.requestFullscreen;
  var gateAction = null;

  function post(url, data) {
    return fetch(url, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
      body: JSON.stringify(data)
    }).then(function (r) { return r.json().catch(function () { return {}; }); });
  }
  function submitNow() {
    submitting = true;
    if (document.fullscreenElement) document.exitFullscreen().catch(function () {});
    form.submit();
  }

  // ---------- gate (used instead of alert/confirm, which would count as leaving the page)
  var backBtn = document.createElement("button");
  backBtn.type = "button"; backBtn.className = "btn btn-outline"; backBtn.textContent = "Back to questions";
  backBtn.style.marginLeft = "8px"; backBtn.hidden = true;
  gateBtn.after(backBtn);
  function showGate(title, text, label, action, withBack) {
    gateTitle.textContent = title; gateText.textContent = text; gateBtn.textContent = label;
    gateAction = action; backBtn.hidden = !withBack; gate.hidden = false;
  }
  function closeGate() { gate.hidden = true; document.body.classList.remove("gp-hidden"); }
  gateBtn.addEventListener("click", function () {
    var act = gateAction; gateAction = null;
    if (act) act(); else closeGate();
  });
  backBtn.addEventListener("click", closeGate);
  function resume() {
    if (needFs && !document.fullscreenElement) {
      document.documentElement.requestFullscreen().then(closeGate).catch(closeGate);
    } else closeGate();
  }

  // ---------- full screen on laptops / desktops
  if (needFs && !document.fullscreenElement) {
    showGate("Full screen required", "This attempt runs in full screen. Leaving full screen is recorded as a violation.", "Enter full screen", resume);
  }
  document.addEventListener("fullscreenchange", function () {
    if (needFs && !document.fullscreenElement && !submitting) {
      report("left full screen");
    }
  });

  // ---------- violations from protect.js
  var last = 0;
  function report(kind) {
    if (submitting) return;
    var t = Date.now();
    if (t - last < 2000) return;   // blur + visibilitychange fire together: count once
    last = t;
    post(b.violationUrl, { kind: kind }).then(function (j) {
      if (j.submitted) { submitting = true; location.href = b.resultUrl; return; }
      if (j.violations != null) document.getElementById("violCount").textContent = j.violations;
      var left = j.limit ? " (" + j.violations + " of " + j.limit + "; at " + j.limit + " your attempt is submitted automatically)" : "";
      showGate("Violation recorded", "Reason: " + kind + left + ". Stay on this page until you finish.", "Continue", resume);
    });
  }
  document.addEventListener("gp:violation", function (e) { report(e.detail.kind); });

  // ---------- autosave answers
  var nav = document.getElementById("qnav");
  var answered = document.getElementById("answered");
  function updateCount(n) { answered.textContent = n + "/" + total + " answered"; }
  document.querySelectorAll('.exam-questions input[type=radio]').forEach(function (r) {
    r.addEventListener("change", function () {
      var q = r.dataset.q;
      post(b.answerUrl, { q: q, c: r.value }).then(function (j) {
        if (j.submitted) { location.href = b.resultUrl; return; }
        if (j.answered != null) updateCount(j.answered);
        var a = nav.querySelector('[data-q="' + q + '"]'); if (a) a.classList.add("answered");
      });
    });
  });
  document.querySelectorAll("[data-clear]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var q = btn.dataset.clear;
      document.querySelectorAll('input[name="q' + q + '"]').forEach(function (r) { r.checked = false; });
      post(b.answerUrl, { q: q, c: null }).then(function (j) {
        if (j.answered != null) updateCount(j.answered);
        var a = nav.querySelector('[data-q="' + q + '"]'); if (a) a.classList.remove("answered");
      });
    });
  });

  // ---------- finish
  document.querySelectorAll("[data-submit]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var done = document.querySelectorAll(".exam-questions input[type=radio]:checked").length;
      var miss = total - done;
      showGate("Finish attempt?", (miss ? miss + " question(s) not answered. " : "All questions answered. ") + "You cannot change your answers after this.", "Submit all and finish", submitNow, true);
    });
  });

  // ---------- timer (the server enforces the deadline too)
  var timer = document.getElementById("timer");
  if (timer && b.remaining !== "") {
    var end = Date.now() + parseInt(b.remaining, 10) * 1000;
    var tick = function () {
      var s = Math.max(0, Math.round((end - Date.now()) / 1000));
      var h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
      timer.textContent = (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(sec).padStart(2, "0");
      timer.classList.toggle("low", s <= 60);
      if (s <= 0) { clearInterval(iv); submitNow(); }
    };
    var iv = setInterval(tick, 1000); tick();
  }
})();
