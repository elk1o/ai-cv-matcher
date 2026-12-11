"use strict";

const form = document.getElementById("login-form");
const input = document.getElementById("access-key");
const button = document.getElementById("login-btn");
const errorBox = document.getElementById("login-error");

// Phase 1: welcome (instructions). Phase 2: the access form.
document.getElementById("start-btn").addEventListener("click", () => {
  document.getElementById("welcome-main").hidden = true;
  document.getElementById("login-main").hidden = false;
  window.scrollTo({ top: 0 });
  input.focus();
});

function showError(text) {
  errorBox.textContent = text; // textContent, never innerHTML
  errorBox.hidden = false;
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (button.disabled) return;
  errorBox.hidden = true;
  button.disabled = true; // blocked as soon as it is pressed

  try {
    const res = await fetch("/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key: input.value }),
    });
    if (res.status === 204) {
      window.location.href = "/";
      return; // the button stays disabled while the page changes
    }
    let detail = null;
    try {
      detail = (await res.json()).detail;
    } catch {
      // no JSON in the response
    }
    if (res.status === 401) showError("Clave incorrecta.");
    else if (res.status === 422) showError("Introduce la clave.");
    else showError(typeof detail === "string" ? detail : `Error ${res.status}.`);
  } catch {
    showError("No se ha podido conectar con el servidor.");
  }
  input.value = "";
  button.disabled = false;
  input.focus();
});

