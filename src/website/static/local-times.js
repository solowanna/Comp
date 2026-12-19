// Show times in the visitor's own time zone; without JavaScript they stay in UTC.
window.showLocalTimes = (root) => {
  for (const el of root.querySelectorAll("time")) {
    el.title = el.textContent;
    el.textContent = new Date(el.dateTime).toLocaleString(undefined, {
      day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit",
      timeZoneName: "short",
    });
  }
};
window.showLocalTimes(document);
