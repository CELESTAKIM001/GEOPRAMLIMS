/* GEOPRAM LMS - content protection for student pages.
 *
 * What a web page CAN do (done here): block copy / cut / paste / right-click /
 * text selection / drag / print / save / view-source / dev-tools shortcuts,
 * react to the screenshot keys, hide content when the page loses focus,
 * guess when dev-tools are open, and stamp a moving watermark with the
 * student's name so any photo or screenshot can be traced back.
 *
 * What a web page CANNOT do: stop the operating system from taking a
 * screenshot, stop screen-recording apps, or stop a second phone's camera.
 * See README "Screenshots & cameras" for the real lockdown options.
 */
(function () {
  "use strict";
  var body = document.body;
  if (!body.classList.contains("protected")) return;
  var examMode = body.classList.contains("exam-mode");

  function emit(kind) {
    document.dispatchEvent(new CustomEvent("gp:violation", { detail: { kind: kind } }));
  }
  function isField(el) {
    return el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.isContentEditable);
  }
  function hide(ms) {
    body.classList.add("gp-hidden");
    if (ms) setTimeout(function () { if (document.hasFocus()) body.classList.remove("gp-hidden"); }, ms);
  }
  window.GP = { emit: emit, hide: hide };

  // ---- copy, paste, selection, right-click, drag
  ["copy", "cut"].forEach(function (ev) {
    document.addEventListener(ev, function (e) {
      if (isField(e.target) && !examMode) return;
      e.preventDefault();
      if (e.clipboardData) e.clipboardData.setData("text/plain", "");
      if (examMode) emit("tried to " + ev);
    });
  });
  document.addEventListener("paste", function (e) {
    if (examMode) { e.preventDefault(); emit("tried to paste"); }
  });
  document.addEventListener("contextmenu", function (e) { e.preventDefault(); });
  document.addEventListener("selectstart", function (e) { if (!isField(e.target)) e.preventDefault(); });
  document.addEventListener("dragstart", function (e) { e.preventDefault(); });

  // ---- keyboard shortcuts
  document.addEventListener("keydown", function (e) {
    var k = (e.key || "").toLowerCase();
    var mod = e.ctrlKey || e.metaKey;
    var blocked =
      k === "f12" ||
      (mod && e.shiftKey && ["i", "j", "c", "k"].indexOf(k) > -1) ||          // dev tools
      (e.metaKey && e.altKey && ["i", "j", "c", "u"].indexOf(k) > -1) ||      // mac dev tools
      (mod && ["u", "s", "p"].indexOf(k) > -1) ||                             // source, save, print
      (mod && ["c", "x", "a"].indexOf(k) > -1 && !isField(e.target)) ||       // copy, cut, select all
      (examMode && mod && k === "v");
    // screenshot combos we can see: Win+Shift+S, Cmd+Shift+3/4/5
    var shot = (e.shiftKey && e.metaKey && ["s", "3", "4", "5"].indexOf(k) > -1) || k === "printscreen";
    if (shot) { hide(2500); wipeClipboard(); emit("screenshot keys"); }
    if (blocked || shot) { e.preventDefault(); e.stopPropagation(); if (blocked && k !== "a") emit("blocked shortcut " + (mod ? "Ctrl+" : "") + k.toUpperCase()); }
  }, true);
  // PrintScreen on Windows only fires keyup
  document.addEventListener("keyup", function (e) {
    if ((e.key || "").toLowerCase() === "printscreen") { hide(2500); wipeClipboard(); emit("PrintScreen key"); }
  }, true);
  function wipeClipboard() {
    try { navigator.clipboard && navigator.clipboard.writeText(" "); } catch (err) { /* not allowed */ }
  }

  // ---- hide when the page is not in front (app switch, other window, split screen tool)
  window.addEventListener("blur", function () { hide(); emit("left the page (window lost focus)"); });
  window.addEventListener("focus", function () { if (!devtoolsOpen) body.classList.remove("gp-hidden"); });
  document.addEventListener("visibilitychange", function () {
    if (document.hidden) { hide(); emit("switched tab or app"); }
  });

  // ---- dev-tools guess (docked panels change the window/viewport gap)
  var devtoolsOpen = false;
  var isTouch = matchMedia("(pointer: coarse)").matches;
  if (!isTouch) setInterval(function () {
    var gapW = window.outerWidth - window.innerWidth, gapH = window.outerHeight - window.innerHeight;
    var open = gapW > 200 || gapH > 260;
    if (open && !devtoolsOpen) { devtoolsOpen = true; hide(); emit("developer tools opened"); }
    if (!open && devtoolsOpen) { devtoolsOpen = false; if (document.hasFocus()) body.classList.remove("gp-hidden"); }
  }, 1500);

  // ---- watermark with name + reg. no. + time, tiled over the whole page
  var mark = body.getAttribute("data-watermark");
  if (mark) {
    var layer = document.createElement("div");
    layer.id = "gp-watermark";
    layer.setAttribute("aria-hidden", "true");
    body.appendChild(layer);
    var draw = function () {
      var t = new Date().toLocaleString();
      var txt = (mark + " · " + t).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; });
      var svg = '<svg xmlns="http://www.w3.org/2000/svg" width="420" height="200"><text x="10" y="120" transform="rotate(-24 210 100)" font-family="Arial" font-size="16" font-weight="700" fill="#111">' + txt + "</text></svg>";
      layer.style.backgroundImage = 'url("data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg) + '")';
    };
    draw();
    setInterval(draw, 30000);
  }
})();
