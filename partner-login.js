const loginForm = document.querySelector("#partner-login");
if (loginForm && location.hash) {
  const fragment = new URLSearchParams(location.hash.slice(1));
  const code = fragment.get("code") || "";
  history.replaceState(null, "", location.pathname + location.search);
  if (/^[A-Za-z0-9_-]{24}$/.test(code)) {
    loginForm.elements.namedItem("code").value = code;
    document.querySelector("#partner-login-ready").hidden = false;
  }
}
