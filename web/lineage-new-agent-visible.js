// @mod-label Lineage: show new agents at the top
// @mod-desc Keep new rows visible near the top without moving you back from older threads.
(() => {
  const style = document.createElement("style");
  // Chromium otherwise anchors the old first visible row when a new one is prepended.
  style.textContent = `
    ul[tabindex="-1"][aria-label="Related threads"],
    ul[tabindex="-1"][class*="has-data-workflow-expanded"] { overflow-anchor: none; }
  `;
  document.head.append(style);
})();
