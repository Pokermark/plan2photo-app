/* v8.51.0: Calhoun staff (owner, pm, superintendent, field, bookkeeper, local dev / API key) see the Calhoun & Co logo in the
   title area of Photo mode and Plan from photos (Rendering). Testers, customers and subcontractors never get it. */
(function () {
  const STAFF = ["owner", "pm", "superintendent", "field", "bookkeeper"];
  function isStaff() {
    const role = document.body.dataset.role || "";
    if (role === "tester" || role === "subcontractor" || role === "customer") return false;
    if (STAFF.indexOf(role) >= 0) return true;
    // local dev / API key sessions have no user role but are company use
    const chip = document.querySelector("#userChip small");
    return !role && !!chip && /no login/.test(chip.textContent || "");
  }
  function place() {
    const staff = isStaff();
    [["#pmCard", "Photo mode"], ["#ppCard", "Plan from photos"], ["#tab-rendering > .card.rnform", "Rendering"]].forEach(function (pair) {
      const card = document.querySelector(pair[0]);
      if (!card) return;
      let logo = card.querySelector("img.calhoun-screen-logo");
      if (!staff) { if (logo) logo.remove(); return; }
      if (logo) return;
      const h = card.querySelector("h2");
      if (!h) return;
      logo = document.createElement("img");
      logo.className = "plaque calhoun-screen-logo";
      logo.src = "/calhoun-logo.svg";
      logo.alt = "Calhoun & Co";
      logo.width = 73; logo.height = 44;
      h.parentNode.insertBefore(logo, h);
    });
  }
  const css = document.createElement("style");
  css.textContent = "img.calhoun-screen-logo{display:block;height:44px;width:auto;margin:0 0 8px}" +
    "@media (max-width:520px){img.calhoun-screen-logo{height:38px}}";
  document.head.appendChild(css);
  window.addEventListener("co:signed-in", function () { setTimeout(place, 0); });
  document.addEventListener("click", function () { setTimeout(place, 50); }, true);
  new MutationObserver(function () { place(); }).observe(document.documentElement, { childList: true, subtree: true, attributes: true, attributeFilter: ["data-role", "hidden"] });
  if (document.readyState !== "loading") place(); else document.addEventListener("DOMContentLoaded", place);
})();
