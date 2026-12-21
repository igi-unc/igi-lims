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
    tr.classList.toggle("qd-changed", sel.value !== (tr.getAttribute("data-guess") || ""));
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
      var byKey = {}, order = [], ignored = [], local = [], changed = [], labels = {};
      card.querySelectorAll("tr.qd-set").forEach(function (tr, i) {
        var files = JSON.parse(tr.getAttribute("data-files"));
        var name = files.map(function (f) { return f.split("/").pop(); }).join(" + ");
        var sel = tr.querySelector(".qd-choice"), opt = chosen(sel), v = sel.value;
        if (!v) { local.push(name + ": choose which library it belongs to, or ignore it."); return; }
        if (v === "ignore") { ignored.push.apply(ignored, files); return; }
        var isNew = v === "new" || opt.getAttribute("data-new") === "1";
        var lib = {};
        if (v.indexOf("lib:") === 0) lib.library_id = Number(v.slice(4));
        if (v.indexOf("topup:") === 0) lib.topup_of = Number(v.slice(6));
        if (isNew) {
          var lims = tr.querySelector(".qd-lims").value.trim(), type = tr.querySelector(".qd-type").value;
          if (!/^[0-9]{1,6}$/.test(lims)) local.push(name + ": enter the tube's LIMS number.");
          else lib.lims_number = ("000000" + lims).slice(-6);
          if (!type) local.push(name + ": choose a library type.");
          else lib.library_type = type;
        }
        var why = tr.querySelector(".qd-why").value.trim();
        if (why) lib.reason = why;
        if (v !== (tr.getAttribute("data-guess") || "")) changed.push(name);
        var key = lib.library_id ? "lib:" + lib.library_id : (lib.topup_of ? "topup:" + lib.topup_of
                                                                            : "new:" + lib.lims_number + "|" + lib.library_type);
        if (!byKey[key]) { byKey[key] = lib; lib.files = []; order.push(key); labels[key] = isNew ? "new " + (lib.library_type || "") + " library, tube " + (lib.lims_number || "?") : opt.text.replace(/ \(.*\)$/, ""); }
        else if (lib.reason && !byKey[key].reason) byKey[key].reason = lib.reason;
        byKey[key].files.push.apply(byKey[key].files, files);
      });
      var libraries = order.map(function (k) { return byKey[k]; });
      if (!libraries.length && !local.length) local.push("Assign at least one read set to a library.");
      if (local.length) { show(box, local); return; }
      box.hidden = true;
      var id = card.getAttribute("data-delivery");
      var summary = ["Confirm delivery " + id + ": " + libraries.length + " librar" + (libraries.length === 1 ? "y" : "ies") +
                     (ignored.length ? ", " + ignored.length + " file(s) ignored" : "") + "?", ""];
      order.forEach(function (k) { summary.push(labels[k] + "  \u2190  " + byKey[k].files.length + " file(s)"); });
      if (changed.length) {
        summary.push("", "You changed " + changed.length + " row(s) from the worker's proposal:");
        changed.slice(0, 10).forEach(function (n) { summary.push("  " + n); });
        if (changed.length > 10) summary.push("  ...");
      }
      if (!window.confirm(summary.join("\n"))) return;
      btn.disabled = true;
      post("/deliveries/" + id + "/confirm", {libraries: libraries, ignored: ignored,
                                               proposals: card.getAttribute("data-proposals")}).then(function (res) {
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
  // Assign, take, snooze, wake, ping, cancel a run, add a note: the form names its route and its success message.
  wire("form.qa", function (f) { return f.getAttribute("data-url"); }, function (f) { return f.getAttribute("data-done"); });
  // Discard reads left out of a confirmed delivery: the ticked files, after a confirm (the worker deletes them).
  document.querySelectorAll("form.qx").forEach(function (form) {
    form.addEventListener("submit", function (e) {
      e.preventDefault();
      var id = form.getAttribute("data-delivery"), paths = [];
      form.querySelectorAll("input[name=paths]:checked").forEach(function (c) { paths.push(c.value); });
      var box = form.querySelector(".flash") || document.createElement("div");
      box.className = "flash error";
      form.appendChild(box);
      box.hidden = true;
      if (!paths.length) { show(box, ["Tick at least one file."]); return; }
      var days = form.getAttribute("data-days");
      if (!window.confirm("Discard " + paths.length + " file(s) of " + id + "? They are deleted from the incoming " +
                          "bucket after " + days + " days. Until then you can keep them from the Queue.")) return;
      var button = form.querySelector("button");
      button.disabled = true;
      post("/deliveries/" + id + "/discard", {paths: paths, reason: form.querySelector("input[name=reason]").value.trim()})
        .then(function (res) {
          button.disabled = false;
          if (res.ok) done(paths.length + " file(s) of " + id + " discarded; they are deleted after " +
                           res.body.delete_after.slice(0, 16).replace("T", " ") + " UTC.");
          else show(box, problems(res));
        });
    });
  });
  wire("form.qk", function (f) { return "/deliveries/" + f.getAttribute("data-delivery") + "/keep"; },
       function (f) { return "File of " + f.getAttribute("data-delivery") + " kept; it is no longer scheduled for deletion."; });
  wire("form.qv", function (f) { return "/deliveries/" + f.getAttribute("data-delivery") + "/close"; },
       function (f) { return "Delivery " + f.getAttribute("data-delivery") + " closed without full verification."; });
})();
