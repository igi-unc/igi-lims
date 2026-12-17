// The reason picker (_macros.html reason_picker): "Another reason" shows a text box; igiReason(form) gives
// {reason_code} or {reason} (new text, which the LIMS adds to the list), or null when nothing is chosen.
document.addEventListener("change", function (e) {
  if (!e.target.matches(".reason-pick select")) return;
  var text = e.target.parentNode.querySelector("input[name=reason_new]");
  text.hidden = e.target.value !== "__new__";
  text.required = !text.hidden;
  if (!text.hidden) text.focus();
});
function igiReason(form) {
  var sel = form.querySelector(".reason-pick select");
  if (!sel || !sel.value) return null;
  if (sel.value === "__new__") {
    var t = form.querySelector("input[name=reason_new]").value.trim();
    return t ? {reason: t} : null;
  }
  return {reason_code: sel.value};
}
