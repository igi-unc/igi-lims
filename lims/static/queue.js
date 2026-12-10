// Queue page actions. Each posts JSON to a session-only route (views/automation.py) and reloads on success;
// problems the LIMS reports are shown next to the form.
(function () {
  "use strict";

  function post(url, body) {
    return fetch(url, {method: "POST", headers: {"Content-Type": "application/json"}, credentials: "same-origin",
                       body: JSON.stringify(body)})
      .then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (j) { return {ok: r.ok, status: r.status, body: j}; });
      });
  }

  function problems(res) {
    var b = res.body || {};
    if (Array.isArray(b.problems) && b.problems.length) return b.problems;
    if (b.error) return [b.error];
    return ["The LIMS answered " + res.status + "."];
  }

  function show(box, list) {
    box.hidden = false;
    box.textContent = "";
    var ul = document.createElement("ul");
    list.forEach(function (p) { var li = document.createElement("li"); li.textContent = p; ul.appendChild(li); });
    box.appendChild(ul);
  }

  function done(message) {
    sessionStorage.setItem("queue-msg", message);
    location.reload();
  }

  var msg = sessionStorage.getItem("queue-msg");
  if (msg) {
    sessionStorage.removeItem("queue-msg");
    var box = document.getElementById("q-msg");
    box.textContent = msg;
    box.className = "flash ok";
    box.hidden = false;
  }

  // ---- delivery confirmation -------------------------------------------------
  function groupState(fs) {
    var choice = fs.querySelector(".qd-choice").value;
    var proposed = fs.getAttribute("data-proposed");
    var submitted = fs.getAttribute("data-submitted") === "1";
    // Tube and type are needed for a library with no submission: a new one, or the worker's new proposal.
    var needsTube = choice === "new" || (choice === "lib:" + proposed && !submitted);
    return {choice: choice, needsTube: needsTube};
  }

  function refreshGroup(fs) {
    fs.querySelector(".qd-new").hidden = !groupState(fs).needsTube;
  }

  function relabel(card) {
    var groups = card.querySelectorAll(".qd-group");
    groups.forEach(function (fs, i) {
      fs.setAttribute("data-group", String(i));
      fs.querySelector("legend").textContent = "Library " + (i + 1);
    });
    card.querySelectorAll(".qd-assign").forEach(function (sel) {
      var keep = sel.value;
      Array.prototype.slice.call(sel.options).forEach(function (o) { if (o.value !== "ignore") o.remove(); });
      var ignore = sel.querySelector('option[value="ignore"]');
      groups.forEach(function (_fs, i) {
        var o = document.createElement("option");
        o.value = String(i);
        o.textContent = "Library " + (i + 1);
        sel.insertBefore(o, ignore);
      });
      sel.value = Array.prototype.some.call(sel.options, function (o) { return o.value === keep; }) ? keep : "ignore";
    });
  }

  document.querySelectorAll(".qd").forEach(function (card) {
    card.querySelectorAll(".qd-group").forEach(refreshGroup);
    card.addEventListener("change", function (e) {
      if (e.target.classList.contains("qd-choice")) refreshGroup(e.target.closest(".qd-group"));
    });
    card.addEventListener("click", function (e) {
      if (e.target.classList.contains("qd-remove")) {
        e.target.closest(".qd-group").remove();
        relabel(card);
      }
    });
    var add = card.querySelector(".qd-add");
    if (add) add.addEventListener("click", function () {
      var fs = document.getElementById("qd-new-group").content.firstElementChild.cloneNode(true);
      card.querySelector(".qd-groups").appendChild(fs);
      refreshGroup(fs);
      relabel(card);
    });

    var btn = card.querySelector(".qd-confirm");
    if (!btn) return;
    btn.addEventListener("click", function () {
      var box = card.querySelector(".qd-problems");
      var groups = Array.prototype.slice.call(card.querySelectorAll(".qd-group"));
      var files = groups.map(function () { return []; });
      var ignored = [];
      card.querySelectorAll(".qd-files tbody tr").forEach(function (tr) {
        var v = tr.querySelector(".qd-assign").value;
        if (v === "ignore") ignored.push(tr.getAttribute("data-path"));
        else files[Number(v)].push(tr.getAttribute("data-path"));
      });
      var libraries = [], local = [];
      groups.forEach(function (fs, i) {
        if (!files[i].length) return;            // a library with no files is left out (its proposal is released)
        var st = groupState(fs);
        var lib = {files: files[i]};
        if (st.choice.indexOf("lib:") === 0) lib.library_id = Number(st.choice.slice(4));
        if (st.needsTube) {
          lib.lims_number = fs.querySelector(".qd-lims").value.trim();
          lib.library_type = fs.querySelector(".qd-type").value;
          if (!/^[0-9]{1,6}$/.test(lib.lims_number)) local.push("Library " + (i + 1) + ": enter the tube's LIMS number.");
          else lib.lims_number = ("000000" + lib.lims_number).slice(-6);
          if (!lib.library_type) local.push("Library " + (i + 1) + ": choose a library type.");
        }
        var why = fs.querySelector(".qd-why").value.trim();
        if (why) lib.reason = why;
        libraries.push(lib);
      });
      if (!libraries.length) local.push("Assign at least one reads file to a library.");
      if (local.length) { show(box, local); return; }
      var id = card.getAttribute("data-delivery");
      btn.disabled = true;
      post("/deliveries/" + id + "/confirm", {libraries: libraries, ignored: ignored}).then(function (res) {
        btn.disabled = false;
        if (res.ok) done("Delivery " + id + " confirmed: " + libraries.length + " librar" + (libraries.length === 1 ? "y" : "ies") + ".");
        else show(box, problems(res));
      });
    });
  });

  // ---- blocked libraries, tasks, stalled uploads -------------------------------
  function wire(selector, url, label) {
    document.querySelectorAll(selector).forEach(function (form) {
      form.addEventListener("submit", function (e) {
        e.preventDefault();
        var body = {};
        new FormData(form).forEach(function (v, k) { body[k] = String(v).trim(); });
        var button = form.querySelector("button");
        button.disabled = true;
        post(url(form), body).then(function (res) {
          button.disabled = false;
          if (res.ok) { done(label(form)); return; }
          var box = form.querySelector(".flash") || document.createElement("div");
          box.className = "flash error";
          form.appendChild(box);
          show(box, problems(res));
        });
      });
    });
  }
  wire("form.qb", function (f) { return "/libraries/" + f.getAttribute("data-library") + "/bypass"; },
       function () { return "Library admitted; the bypass and your reason are recorded."; });
  wire("form.qt", function (f) { return "/tasks/" + f.getAttribute("data-task") + "/close"; },
       function (f) { return "Task " + f.getAttribute("data-task") + " closed."; });
  wire("form.qv", function (f) { return "/deliveries/" + f.getAttribute("data-delivery") + "/close"; },
       function (f) { return "Delivery " + f.getAttribute("data-delivery") + " closed without full verification."; });
})();
