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
  // Each row is one read set (R1 + R2 ...). Its "Belongs to" names a library: one proposed or submitted (lib:ID),
  // a new one (tube + type entered in the row), or ignore. Rows naming the same library are sent as one library.
  function chosen(sel) { return sel.options[sel.selectedIndex]; }

  function refreshRow(tr) {
    var sel = tr.querySelector(".qd-choice"), opt = chosen(sel);
    var isNew = sel.value === "new" || opt.getAttribute("data-new") === "1";
    var box = tr.querySelector(".qd-new");
    box.hidden = !isNew;
    if (isNew && opt.getAttribute("data-new") === "1") {      // the worker's guess at a new library: start from it
      var lims = tr.querySelector(".qd-lims"), type = tr.querySelector(".qd-type");
      if (!lims.value) lims.value = opt.getAttribute("data-lims") || "";
      if (!type.value) type.value = opt.getAttribute("data-type") || "";
    }
    var part = opt.getAttribute("data-participant");
    tr.querySelector(".qd-part").textContent =
      sel.value === "ignore" ? "—" : (sel.value === "new" ? "from the tube" : (part || "—"));
  }

  document.querySelectorAll(".qd").forEach(function (card) {
    card.querySelectorAll("tr.qd-set").forEach(refreshRow);
    card.addEventListener("change", function (e) {
      if (e.target.classList.contains("qd-choice")) refreshRow(e.target.closest("tr"));
    });

    var btn = card.querySelector(".qd-confirm");
    if (!btn) return;
    btn.addEventListener("click", function () {
      var box = card.querySelector(".qd-problems");
      var byKey = {}, order = [], ignored = [], local = [];
      card.querySelectorAll("tr.qd-set").forEach(function (tr, i) {
        var files = JSON.parse(tr.getAttribute("data-files"));
        var name = files.map(function (f) { return f.split("/").pop(); }).join(" + ");
        var sel = tr.querySelector(".qd-choice"), opt = chosen(sel), v = sel.value;
        if (!v) { local.push(name + ": choose which library it belongs to, or ignore it."); return; }
        if (v === "ignore") { ignored.push.apply(ignored, files); return; }
        var isNew = v === "new" || opt.getAttribute("data-new") === "1";
        var lib = {};
        if (v.indexOf("lib:") === 0) lib.library_id = Number(v.slice(4));
        if (isNew) {
          var lims = tr.querySelector(".qd-lims").value.trim(), type = tr.querySelector(".qd-type").value;
          if (!/^[0-9]{1,6}$/.test(lims)) local.push(name + ": enter the tube's LIMS number.");
          else lib.lims_number = ("000000" + lims).slice(-6);
          if (!type) local.push(name + ": choose a library type.");
          else lib.library_type = type;
          var why = tr.querySelector(".qd-why").value.trim();
          if (why) lib.reason = why;
        }
        var key = lib.library_id ? "lib:" + lib.library_id : "new:" + lib.lims_number + "|" + lib.library_type;
        if (!byKey[key]) { byKey[key] = lib; lib.files = []; order.push(key); }
        else if (lib.reason && !byKey[key].reason) byKey[key].reason = lib.reason;
        byKey[key].files.push.apply(byKey[key].files, files);
      });
      var libraries = order.map(function (k) { return byKey[k]; });
      if (!libraries.length && !local.length) local.push("Assign at least one read set to a library.");
      if (local.length) { show(box, local); return; }
      box.hidden = true;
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
  // Retry a failed run: the next attempt of the same inputs (the worker launches it); the task is then closed.
  document.querySelectorAll("button.qr").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var rid = btn.getAttribute("data-run"), tid = btn.getAttribute("data-task");
      btn.disabled = true;
      post("/runs/" + rid + "/retry", {}).then(function (res) {
        if (!res.ok) {
          btn.disabled = false;
          var box = document.createElement("div");
          box.className = "flash error";
          btn.parentNode.appendChild(box);
          show(box, problems(res));
          return;
        }
        var next = res.body.run_id;
        post("/tasks/" + tid + "/close", {reason: "retried as " + next}).then(function () {
          done("Run " + rid + " retried as " + next + "; the worker starts it within a few minutes.");
        });
      });
    });
  });

  wire("form.qb", function (f) { return "/libraries/" + f.getAttribute("data-library") + "/bypass"; },
       function () { return "Library admitted; the bypass and your reason are recorded."; });
  wire("form.qw", function (f) { return "/libraries/" + f.getAttribute("data-library") + "/withdraw"; },
       function (f) { return "Library L" + f.getAttribute("data-library") + " withdrawn; your reason is recorded."; });
  wire("form.qt", function (f) { return "/tasks/" + f.getAttribute("data-task") + "/close"; },
       function (f) { return "Task " + f.getAttribute("data-task") + " closed."; });
  wire("form.qv", function (f) { return "/deliveries/" + f.getAttribute("data-delivery") + "/close"; },
       function (f) { return "Delivery " + f.getAttribute("data-delivery") + " closed without full verification."; });
})();
