// Keeps a draft page up to date, and makes the secret page's forms work without reloading.
// Runs before local-times.js, so `shown` is exactly what the server sent.
const REFRESH_MS = 2500;
const errorBox = document.getElementById("error");
let shown = document.getElementById("draft").outerHTML;
let busy = false; // An action is being sent: ignore refreshes until its answer is in.

function show(html) {
  const next = new DOMParser().parseFromString(html, "text/html").getElementById("draft");
  if (!next) throw new Error("Not a draft page");
  if (next.outerHTML === shown) return; // Unchanged: keep what's ticked.
  shown = next.outerHTML;
  const search = document.getElementById("search")?.value ?? "";
  document.getElementById("draft").replaceWith(next);
  window.showLocalTimes(next);
  const box = document.getElementById("search");
  if (box && !busy) box.value = search;
  updatePicker();
}

async function refresh() {
  if (!busy) {
    try {
      const response = await fetch(location.href, { cache: "no-store" });
      if (!response.ok) throw new Error(response.status);
      const html = await response.text();
      if (!busy) show(html);
      document.getElementById("connection").hidden = true;
    } catch {
      document.getElementById("connection").hidden = false;
    }
  }
  setTimeout(refresh, REFRESH_MS);
}
setTimeout(refresh, REFRESH_MS);

// --- The secret page: choosing players ---

function updatePicker() {
  const pick = document.getElementById("pick");
  if (!pick) return;
  const picks = Number(document.getElementById("draft").dataset.picks);
  const boxes = [...document.querySelectorAll(".choices input")];
  const cost = (box) => Number(box.dataset.picks); // 2 for partners: they're one choice.
  const used = boxes.filter((box) => box.checked).reduce((sum, box) => sum + cost(box), 0);
  const text = document.getElementById("search").value.trim().toLowerCase().replace(/[_-]/g, " ");
  let matches = 0;
  for (const box of boxes) {
    // With nothing ticked a pair always fits: with 1 pick they're only listed if just pairs
    // are left.
    box.disabled = !box.checked && used > 0 && used + cost(box) > picks;
    const name = box.closest("label").querySelector("span").textContent.toLowerCase();
    const match = name.replace(/[_-]/g, " ").includes(text);
    box.closest("li").hidden = !match && !box.checked;
    if (match) matches += 1;
  }
  document.getElementById("no-match").hidden = matches > 0;
  pick.disabled = used === 0;
}

document.addEventListener("input", updatePicker);

// Enter in the search box would otherwise pick right away.
document.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && event.target.id === "search") event.preventDefault();
});

document.addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  if (busy || (form.dataset.confirm && !confirm(form.dataset.confirm))) return;
  busy = true;
  try {
    const body = new URLSearchParams(new FormData(form, event.submitter));
    const response = await fetch(location.href, { method: "POST", body });
    if (!response.ok && response.status !== 409) throw new Error(response.status);
    const html = await response.text();
    show(html);
    const error = new DOMParser().parseFromString(html, "text/html").getElementById("error");
    errorBox.textContent = error.textContent;
  } catch {
    errorBox.textContent = "That may not have worked. Check the teams before trying again.";
  }
  busy = false;
});

updatePicker();
