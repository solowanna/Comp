// Show times in the visitor's own time zone; without JavaScript they stay in UTC.
for (const el of document.querySelectorAll("time")) {
  el.title = el.textContent;
  el.textContent = new Date(el.dateTime).toLocaleString(undefined, {
    day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit",
    timeZoneName: "short",
  });
}
