/* GEOPRAM LIMS - M-Pesa payment pop-up with live progress. */
(function () {
  "use strict";
  var modal = document.getElementById("payModal");
  if (!modal) return;
  var csrf = document.querySelector('meta[name="csrf-token"]').content;
  var startUrl = modal.dataset.startUrl, statusBase = modal.dataset.statusUrl;
  var $ = function (s) { return modal.querySelector(s); };
  var ic = $(".pay-ic"), title = $("#payTitle"), text = $("#payText"), fill = $(".ptrack .fill");
  var pts = modal.querySelectorAll(".pt"), timebar = $(".timebar"), tbSpan = $(".timebar span");
  var form = $("#payForm"), actions = $("#payActions"), rbox = $("#payReceipt");
  var poll = null, pid = null;

  var SVG = {
    pending: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="7" y="2" width="10" height="20" rx="2"/><path d="M11 18h2"/></svg>',
    success: '<svg class="check" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12.5l4.5 4.5L19 7"/></svg>',
    failed: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round"><path d="M7 7l10 10M17 7L7 17"/></svg>',
    cancelled: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M8 12h8"/></svg>',
    timeout: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>',
    phone: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="7" y="2" width="10" height="20" rx="2"/><path d="M11 18h2"/></svg>'
  };

  function open() { modal.hidden = false; requestAnimationFrame(function () { modal.classList.add("open"); }); document.body.style.overflow = "hidden"; reset(); }
  function close() {
    if (poll) { clearInterval(poll); poll = null; }
    modal.classList.remove("open"); document.body.style.overflow = "";
    setTimeout(function () { modal.hidden = true; }, 300);
  }
  function stage(n) {
    pts.forEach(function (p, i) { p.classList.toggle("done", i < n); p.classList.toggle("on", i === n); });
    fill.style.width = "calc((100% - 28px) * " + Math.min(n, pts.length - 1) / (pts.length - 1) + ")";
  }
  function setIcon(kind) { ic.className = "pay-ic " + kind; ic.innerHTML = SVG[kind === "pending" ? "phone" : kind] || SVG.phone; }
  function reset() {
    setIcon("idle"); ic.className = "pay-ic pending"; ic.innerHTML = SVG.phone; ic.classList.remove("pending");
    ic.style.background = "var(--red-tint)"; ic.style.color = "var(--red)";
    title.textContent = "Pay with M-Pesa"; text.textContent = "Enter the M-Pesa number that will pay. You will get a prompt on that phone.";
    form.hidden = false; actions.innerHTML = ""; rbox.hidden = true; timebar.hidden = true; stage(0);
    form.querySelector("button").classList.remove("loading");
  }
  function btn(label, cls, fn, href) {
    var b = document.createElement(href ? "a" : "button");
    b.className = "btn btn-block " + (cls || ""); b.textContent = label;
    if (href) b.href = href; else { b.type = "button"; b.addEventListener("click", fn); }
    actions.appendChild(b);
  }

  function show(j) {
    ic.style.background = ""; ic.style.color = "";
    if (j.status === "pending") {
      setIcon("pending"); form.hidden = true; stage(1);
      title.textContent = "Check your phone";
      text.textContent = (j.message || "Enter your M-Pesa PIN to complete the payment.") + " Sent to " + j.phone + ".";
      timebar.hidden = false;
      var left = Math.max(0, (j.timeout || 120) - (j.elapsed || 0));
      tbSpan.style.width = (100 * left / (j.timeout || 120)) + "%";
      actions.innerHTML = ""; btn("Close (payment continues)", "btn-outline", close);
      return;
    }
    if (poll) { clearInterval(poll); poll = null; }
    timebar.hidden = true; form.hidden = true; actions.innerHTML = "";
    if (j.status === "success") {
      setIcon("success"); stage(3);
      title.textContent = "Payment successful";
      text.textContent = j.receipt_emailed === false ? "Paid. The receipt email could not be sent; you can download it below." : "Your receipt has been sent to " + (j.email || "your email") + ".";
      rbox.hidden = false;
      rbox.innerHTML = "";
      [["Receipt", j.receipt_number], ["M-Pesa code", j.mpesa_receipt || "confirming…"], ["Amount", modal.dataset.currency + " " + Number(j.amount).toLocaleString()]].forEach(function (r) {
        var d = document.createElement("div"); var a = document.createElement("span"); var b = document.createElement("b");
        a.textContent = r[0]; b.textContent = r[1]; d.appendChild(a); d.appendChild(b); rbox.appendChild(d);
      });
      btn("Publish & share the assessment", "", null, j.next_url);
      btn("View receipt", "btn-outline", null, j.receipt_url);
      return;
    }
    stage(1);
    var map = {
      failed: ["failed", "Payment failed"],
      cancelled: ["cancelled", "Payment cancelled"],
      timeout: ["timeout", "No response yet"]
    }[j.status] || ["failed", "Payment failed"];
    setIcon(map[0]); title.textContent = map[1];
    text.textContent = j.message || "";
    btn("Try again", "", function () { reset(); });
    btn("Close", "btn-outline", close);
  }

  function check() {
    fetch(statusBase.replace("PID", pid), { credentials: "same-origin" })
      .then(function (r) { return r.json(); }).then(show).catch(function () {});
  }

  form.addEventListener("submit", function (e) {
    e.preventDefault();
    var b = form.querySelector("button"); b.classList.add("loading");
    title.textContent = "Sending request…"; text.textContent = "Connecting to M-Pesa.";
    ic.style.background = ""; ic.style.color = ""; setIcon("pending"); stage(0);
    fetch(startUrl, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
      body: JSON.stringify({ phone: form.phone.value })
    }).then(function (r) { return r.json(); }).then(function (j) {
      b.classList.remove("loading");
      if (j.id) { pid = j.id; }
      show(j);
      if (j.status === "pending" && pid) poll = setInterval(check, 3000);
      if (j.status === "success" && !j.id) location.href = j.receipt_url;
    }).catch(function () {
      b.classList.remove("loading");
      show({ status: "failed", message: "Network problem. Check your internet and try again." });
    });
  });

  document.querySelectorAll("[data-pay-open]").forEach(function (b) { b.addEventListener("click", open); });
  modal.addEventListener("click", function (e) { if (e.target === modal && !poll) close(); });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape" && !modal.hidden && !poll) close(); });
  if (location.hash === "#pay") open();
})();
