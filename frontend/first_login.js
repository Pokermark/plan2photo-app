/* v8.23.0: first sign-in with the shared temporary login (office app and Calhoun Field app).
   When /v1/auth/me says must_change_credentials, this shows a full-screen form to choose your own password AND your own
   4-digit PIN. The server refuses every other API call until that is done, so this screen can't be skipped.
   The temporary password / PIN are never written in this file - they only live on the server. */
(function () {
  "use strict";
  var IS_FIELD = !!document.getElementById("homeView") && !!document.getElementById("noAccessView");
  function lang() {
    try {
      if (window.i18n && window.i18n.lang) return window.i18n.lang();
      return localStorage.getItem("co.lang") === "es" ? "es" : "en";
    } catch (_) { return "en"; }
  }
  var ES = {
    title: "Cree su propia contrase\u00f1a y PIN",
    intro: "Entr\u00f3 con el acceso temporal. Antes de continuar, elija su propia contrase\u00f1a y su propio PIN.",
    pw: "Nueva contrase\u00f1a", pwHint: "(al menos 8 caracteres, diferente de la temporal)",
    pw2: "Confirme la nueva contrase\u00f1a",
    pin: "Nuevo PIN de 4 d\u00edgitos", pinHint: "(se usa para marcar entrada y salida; diferente del temporal)",
    pin2: "Confirme el nuevo PIN",
    save: "Guardar y continuar", out: "Cerrar sesi\u00f3n",
    pwShort: "Su nueva contrase\u00f1a debe tener al menos 8 caracteres",
    pwMatch: "Las dos contrase\u00f1as nuevas no coinciden",
    pinLen: "Su nuevo PIN debe tener exactamente 4 d\u00edgitos",
    pinMatch: "Los dos PIN nuevos no coinciden",
    offline: "Sin conexi\u00f3n - intente de nuevo cuando tenga se\u00f1al",
    done: "Listo - su nueva contrase\u00f1a y PIN est\u00e1n guardados"
  };
  var EN = {
    title: "Set your own password and PIN",
    intro: "You signed in with the temporary login. Before you continue, choose your own password and your own PIN.",
    pw: "New password", pwHint: "(at least 8 characters, different from the temporary one)",
    pw2: "Confirm new password",
    pin: "New 4-digit PIN", pinHint: "(used to clock in and out; different from the temporary one)",
    pin2: "Confirm new PIN",
    save: "Save and continue", out: "Sign out",
    pwShort: "Your new password must be at least 8 characters",
    pwMatch: "The two new passwords do not match",
    pinLen: "Your new PIN must be exactly 4 digits",
    pinMatch: "The two new PINs do not match",
    offline: "You're offline - try again when you have signal",
    done: "Done - your new password and PIN are saved"
  };
  function t(k) { return (lang() === "es" ? ES : EN)[k] || EN[k]; }
  var box = null, pinNeeded = true;

  function el(html) { var d = document.createElement("div"); d.innerHTML = html; return d.firstElementChild; }

  function build() {
    if (box) return box;
    box = el('<div id="firstLoginView" class="firstlogin" hidden role="dialog" aria-modal="true" aria-labelledby="flTitle" translate="no">' +
      '<form id="firstLoginForm" class="firstloginbox" autocomplete="off">' +
      '<div class="fl-brand">' + (IS_FIELD ? '<img src="/calhoun-logo.svg" width="73" height="44" alt="Calhoun &amp; Co">' : '') + '<strong>' +
      (IS_FIELD ? "Calhoun Field" : "Contractor Ops") + '</strong></div>' +
      '<h2 id="flTitle"></h2><p id="flIntro" class="fl-intro"></p>' +
      '<label><span id="flPwL"></span> <small id="flPwH"></small><input name="new_password" type="password" autocomplete="new-password" minlength="8" required></label>' +
      '<label><span id="flPw2L"></span><input name="confirm_password" type="password" autocomplete="new-password" minlength="8" required></label>' +
      '<div id="flPinWrap"><label><span id="flPinL"></span> <small id="flPinH"></small><input name="new_pin" type="password" inputmode="numeric" pattern="[0-9]*" maxlength="4" autocomplete="off"></label>' +
      '<label><span id="flPin2L"></span><input name="confirm_pin" type="password" inputmode="numeric" pattern="[0-9]*" maxlength="4" autocomplete="off"></label></div>' +
      '<div id="flMsg" class="fl-msg" role="alert"></div>' +
      '<button type="submit" class="primary big fl-save" id="flSave"></button>' +
      '<button type="button" class="ghost fl-out" id="flOut"></button>' +
      '</form></div>');
    document.body.appendChild(box);
    box.querySelectorAll('input[name$="pin"]').forEach(function (i) {
      i.addEventListener("input", function () { i.value = i.value.replace(/\D/g, "").slice(0, 4); });
    });
    box.querySelector("#firstLoginForm").addEventListener("submit", submit);
    box.querySelector("#flOut").addEventListener("click", signOut);
    return box;
  }

  function paint() {
    build();
    box.querySelector("#flTitle").textContent = t("title");
    box.querySelector("#flIntro").textContent = t("intro");
    box.querySelector("#flPwL").textContent = t("pw");
    box.querySelector("#flPwH").textContent = t("pwHint");
    box.querySelector("#flPw2L").textContent = t("pw2");
    box.querySelector("#flPinL").textContent = t("pin");
    box.querySelector("#flPinH").textContent = t("pinHint");
    box.querySelector("#flPin2L").textContent = t("pin2");
    box.querySelector("#flSave").textContent = t("save");
    box.querySelector("#flOut").textContent = t("out");
    box.querySelector("#flPinWrap").hidden = !pinNeeded;
  }

  function show(status) {
    pinNeeded = !status || status.pin_required !== false;
    paint();
    box.hidden = false;
    document.body.classList.add("firstlogin-open");
    setTimeout(function () { var i = box.querySelector('input[name="new_password"]'); if (i) i.focus(); }, 60);
  }
  function hide() { if (box) box.hidden = true; document.body.classList.remove("firstlogin-open"); }

  async function submit(ev) {
    ev.preventDefault();
    var f = ev.target, msg = box.querySelector("#flMsg"), btn = box.querySelector("#flSave");
    var pw = f.new_password.value, pw2 = f.confirm_password.value, pin = f.new_pin.value, pin2 = f.confirm_pin.value;
    msg.textContent = "";
    if (pw.length < 8) { msg.textContent = t("pwShort"); return; }
    if (pw !== pw2) { msg.textContent = t("pwMatch"); return; }
    if (pinNeeded && !/^\d{4}$/.test(pin)) { msg.textContent = t("pinLen"); return; }
    if (pinNeeded && pin !== pin2) { msg.textContent = t("pinMatch"); return; }
    btn.disabled = true;
    try {
      var body = { new_password: pw, confirm_password: pw2 };
      if (pinNeeded) { body.new_pin = pin; body.confirm_pin = pin2; }
      var res = await fetch("/v1/auth/change-credentials", { method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-Channel": "web" }, body: JSON.stringify(body) });
      var j = await res.json().catch(function () { return {}; });
      if (res.status === 401) { hide(); location.reload(); return; }
      if (!res.ok) throw new Error(typeof j.detail === "string" ? j.detail : "Error");
      f.reset(); hide();
      try { sessionStorage.setItem("co.firstLoginDone", t("done")); } catch (_) {}
      location.reload();
    } catch (err) {
      msg.textContent = err.message === "Failed to fetch" ? t("offline") : err.message;
    } finally { btn.disabled = false; }
  }

  async function signOut() {
    try { await fetch("/v1/auth/logout", { method: "POST", credentials: "same-origin" }); } catch (_) {}
    hide(); location.reload();
  }

  /* called by app.js / field.js right after /v1/auth/me. Returns true when the forced screen is showing. */
  window.FirstLogin = {
    check: function (me) {
      if (me && me.kind === "user" && me.must_change_credentials) {
        show({ pin_required: me.role !== "subcontractor" });
        return true;
      }
      hide();
      try {
        var d = sessionStorage.getItem("co.firstLoginDone");
        if (d) { sessionStorage.removeItem("co.firstLoginDone"); var tt = document.getElementById("toast"); if (tt) { tt.textContent = d; tt.className = "show"; setTimeout(function () { tt.className = ""; }, 3500); } }
      } catch (_) {}
      return false;
    },
    /* a 403 with code must_change_credentials from any API call -> show the screen */
    onForbidden: function (payload) {
      if (payload && payload.code === "must_change_credentials") { show({ pin_required: true }); return true; }
      return false;
    }
  };
  document.addEventListener("click", function (e) {
    if (e.target.closest && e.target.closest("[data-lang]")) setTimeout(function () { if (box && !box.hidden) paint(); }, 0);
  });
})();
