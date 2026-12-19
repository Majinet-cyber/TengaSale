(function () {
  var range = document.getElementById("pctRange"), num = document.getElementById("pctNum");
  if (!range) return;
  var words = {
    manual: "Nothing is assessed automatically. People decide every application.",
    shadow: "Assessed applications are recorded only. A person still decides every one.",
    live: "Applications that pass every check are approved. Everything else goes to a person."
  };
  function show(v) {
    v = Math.max(0, Math.min(100, parseInt(v, 10) || 0));
    range.value = v;
    range.style.setProperty("--p", v + "%");
    if (num && document.activeElement !== num) num.value = v;
    document.getElementById("pctOut").textContent = v + "%";
    document.getElementById("shareA").style.width = v + "%";
    document.getElementById("legA").textContent = v + "%";
    document.getElementById("legB").textContent = (100 - v) + "%";
    document.querySelectorAll(".tq-presets button").forEach(function (b) { b.setAttribute("aria-pressed", +b.dataset.p === v); });
  }
  function mode() {
    var m = document.querySelector('.tq-modes input:checked'), confirm = document.getElementById("liveConfirm");
    document.getElementById("modeWords").textContent = m ? words[m.value] : "";
    if (confirm) confirm.hidden = !(m && m.value === "live");
  }
  range.addEventListener("input", function () { show(range.value); });
  if (num) num.addEventListener("input", function () { show(num.value); });
  document.querySelectorAll(".tq-presets button").forEach(function (b) { b.addEventListener("click", function () { if (num) num.blur(); show(b.dataset.p); }); });
  document.querySelectorAll(".tq-modes input").forEach(function (i) { i.addEventListener("change", mode); });
  show(range.value); mode();
})();
