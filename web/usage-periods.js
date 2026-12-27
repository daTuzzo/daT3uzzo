// @mod-label Usage: 180 days, 365 days and custom dates
// @mod-desc Choose a longer period in Usage under Cost or Tokens. Keeps native filters and breakdowns.
(() => {
  "use strict";

  const storageKey = "dat3uzzo:usage-periods:v1";
  const nativeKey = "t3code:usage-page-preferences:v1";
  const presets = [180, 365];

  function today(now = new Date(), timeZone) {
    return new Intl.DateTimeFormat("en-CA", { timeZone, year: "numeric", month: "2-digit", day: "2-digit" }).format(now);
  }

  function validDay(value) {
    return typeof value === "string" && /^\d{4}-\d\d-\d\d$/.test(value) &&
      Number.isFinite(Date.parse(value)) && new Date(value).toISOString().slice(0, 10) === value;
  }

  function validRange(range, end = today()) {
    return validDay(range?.sinceDay) && validDay(range?.untilDay) &&
      range.sinceDay <= range.untilDay && range.untilDay <= end;
  }

  function period(choice, range, now = new Date(), timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC") {
    const end = today(now, timeZone);
    if (choice === "custom" && validRange(range, end)) {
      // T3 treats days === 1 as the last 24 hours. A fixed date is always a calendar day.
      return { days: 0, window: { sinceDay: range.sinceDay, untilDay: range.untilDay, timeZone, resolution: "day" } };
    }
    if (!presets.includes(choice)) return null;
    const start = new Date(end);
    start.setUTCDate(start.getUTCDate() - choice + 1);
    return { days: choice, window: { sinceDay: start.toISOString().slice(0, 10), untilDay: end, timeZone, resolution: "day" } };
  }

  function preferences(saved, legacy) {
    const dates = saved ? saved.range : legacy?.customRange;
    const range = validRange(dates) ? dates : null;
    const choice = saved ? saved.choice : legacy?.customRangeActive && range ? "custom" : legacy?.windowDays;
    return { choice: presets.includes(choice) || (choice === "custom" && range) ? choice : null, range };
  }

  function read(key) {
    try { return JSON.parse(localStorage.getItem(key)); } catch { return null; }
  }

  // This is the only bridge into T3. Use the same state setter as its own period controls.
  // Never identify a component by its minified name or assume a hook's position in the list.
  function usageState(header) {
    const key = Object.keys(header).find(k => k.startsWith("__reactFiber$"));
    for (let fiber = header[key]; fiber; fiber = fiber.return) {
      let prefs, selection, dispatch, environments;
      for (let hook = fiber.memoizedState; hook; hook = hook.next) {
        if (typeof hook.queue?.dispatch !== "function") continue;
        const state = hook.queue.lastRenderedState ?? hook.memoizedState;
        if (!state || typeof state !== "object") continue;
        if (Number.isInteger(state.windowDays) && ["cost", "tokens", "limits"].includes(state.metric)) prefs = state;
        if (Array.isArray(state.selectedEnvironments) && state.merged) environments = state.selectedEnvironments;
        if (Number.isInteger(state.days) && ["hour", "day"].includes(state.window?.resolution) &&
            validDay(state.window.sinceDay) && validDay(state.window.untilDay)) {
          selection = state;
          dispatch = hook.queue.dispatch;
        }
      }
      if (!prefs || !selection) continue;
      // The compiled useUsage hook retains the view, including its scoped refresh callback.
      // Only accept the view for the current environment selection, even on an alternate fiber.
      for (const owner of [fiber, fiber.alternate]) {
        for (const values of owner?.updateQueue?.memoCache?.data ?? []) {
          const view = values.find(v => v?.selectedEnvironments === environments &&
            environments && typeof v?.refresh === "function" && v.merged);
          if (view) return { prefs, selection, dispatch, environments, refresh: view.refresh };
        }
      }
      return { prefs, selection, dispatch, environments };
    }
    return null;
  }

  if (typeof document === "undefined") {
    if (typeof module !== "undefined") module.exports = { period, validRange, preferences, usageState };
    return;
  }

  const saved = preferences(read(storageKey), read(nativeKey));
  function save(choice, range = saved.range) {
    saved.choice = choice;
    saved.range = range;
    try { localStorage.setItem(storageKey, JSON.stringify(saved)); } catch { /* Session only. */ }
  }
  if (saved.choice || saved.range) save(saved.choice);

  function label(range) {
    const short = day => new Date(day).toLocaleDateString(undefined, {
      month: "short", day: "numeric", timeZone: "UTC", ...(range.sinceDay.slice(0, 4) === range.untilDay.slice(0, 4) ? {} : { year: "numeric" }),
    });
    return range.sinceDay === range.untilDay ? short(range.sinceDay) : short(range.sinceDay) + " – " + short(range.untilDay);
  }

  const style = document.createElement("style");
  style.textContent = `
    [data-du-native] { display: none !important }
    .du-periods { display: contents }
    .du-panel {
      position: fixed; inset: auto; margin: 0; width: min(20rem, 96vw); max-height: 85dvh;
      overflow-y: auto; padding: 6px; border: 1px solid var(--border); border-radius: var(--radius-lg,12px);
      box-shadow: 0 8px 26px #0002; color: var(--foreground); font-size: .875rem;
      background: color-mix(in srgb, var(--popover, var(--background)) 92%, transparent);
      backdrop-filter: blur(20px);
    }
    .du-panel button,.du-panel input { border-radius: var(--radius-md,6px); padding: 5px 9px }
    .du-panel button { cursor: pointer; font-weight: 500 }
    .du-panel button:hover,.du-panel [aria-pressed=true] { background: var(--accent); color: var(--accent-foreground) }
    .du-panel :focus-visible { outline: 2px solid var(--ring); outline-offset: -2px }
    .du-panel nav { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 2px; padding-bottom: 6px; border-bottom: 1px solid var(--border) }
    .du-panel nav button { text-align: start }
    .du-panel form { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; padding: 7px }
    .du-panel strong { grid-column: 1 / -1; font-weight: 500 }
    .du-panel label { min-width: 0; color: var(--muted-foreground); font-size: .75rem }
    .du-panel input { display: block; width: 100%; min-width: 0; margin-top: 4px; background: var(--background); color: var(--foreground); border: 1px solid var(--border) }
    .du-panel form button { background: var(--primary); color: var(--primary-foreground); grid-column: 1 / -1 }
    .du-panel form button:hover { opacity: .9 }
    .du-ring { display: inline-block; flex: none; width: 13px; height: 13px; border-radius: 50%;
      background: conic-gradient(currentColor var(--progress,30%),var(--border) 0);
      mask: radial-gradient(transparent 46%, black 50%); color: var(--muted-foreground) }
    .du-ring[hidden] { display: inline-block !important; visibility: hidden }
    @media (prefers-reduced-motion:no-preference) {
      .du-ring[role]:not([aria-valuenow]) { animation: du-spin 1.2s linear infinite }
    }
    @keyframes du-spin { to { transform:rotate(360deg) } }
    .du-trigger span { max-width: min(32vw,12rem); white-space: nowrap; overflow: hidden; text-overflow: ellipsis }
    [data-du-wide] { display: none !important }
    @container usage-header (min-width: 74rem) {
      [data-du-wide] { display: flex !important }
      [data-du-wide] + .du-trigger { display: none }
    }
    @container usage-header (max-width: 34rem) {
      header > div:has([data-du-wide]) { grid-template-columns: minmax(0,1fr); gap: 5px }
      .du-trigger span { max-width: 26vw }
    }
    header:has([data-du-wide]) span[class*="/usage-header:block"] { display: none }
  `;
  document.head.append(style);

  function button(text, click, className = "") {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = text;
    b.className = className;
    b.onclick = click;
    return b;
  }

  function controls(header, wide, narrow) {
    const native = [...wide.querySelectorAll("button")];
    const menu = document.createElement("div");
    menu.className = "du-panel dropdown-glass";
    menu.popover = "auto";
    menu.setAttribute("role", "dialog");
    menu.setAttribute("aria-label", "Usage period");
    menu.innerHTML = `<nav aria-label="Periods"></nav><form>
      <strong>Custom range</strong>
      <label>From<input type="date" required></label><label>Through<input type="date" required></label>
      <button type="submit">Apply range</button></form>`;
    const nav = menu.querySelector("nav");
    const [from, to] = menu.querySelectorAll("input");
    const ring = document.createElement("span");
    ring.className = "du-ring";
    ring.setAttribute("aria-label", "Loading usage");
    ring.hidden = true;
    const smallRing = ring.cloneNode();
    const extra = document.createElement("span");
    extra.className = "du-periods";
    let opener, refreshing = false, previous, lastProgress;
    const className = native[0].className;
    const popup = (event, compact) => {
      if (menu.matches(":popover-open")) return menu.hidePopover();
      const current = usageState(header);
      if (!current) return;
      const dates = saved.range || current.selection.window;
      from.max = to.max = today();
      from.value = dates.sinceDay;
      to.value = dates.untilDay;
      to.setCustomValidity("");
      nav.style.display = compact ? "grid" : "none";
      menu.querySelector("strong").hidden = !compact;
      opener = event.currentTarget;
      const rect = opener.getBoundingClientRect();
      menu.showPopover();
      menu.style.left = Math.max(4, Math.min(rect.right - menu.offsetWidth, innerWidth - menu.offsetWidth - 4)) + "px";
      menu.style.top = Math.max(4, Math.min(rect.bottom + 5, innerHeight - menu.offsetHeight - 4)) + "px";
      opener.setAttribute("aria-expanded", "true");
      (compact ? nav.querySelector('[aria-pressed=true]') || nav.firstChild : from).focus();
    };
    menu.ontoggle = () => {
      if (!menu.matches(":popover-open")) opener?.setAttribute("aria-expanded", "false");
    };
    menu.onkeydown = event => {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        menu.hidePopover();
        opener?.focus();
      }
    };
    function choose(choice, range = saved.range) {
      const current = usageState(header);
      const selection = period(choice, range);
      if (!current || !selection) return;
      menu.hidePopover();
      save(choice, range);
      current.dispatch(selection);
    }
    menu.oninput = () => to.setCustomValidity(to.value < from.value ? "Choose an end date on or after the start." : "");
    menu.querySelector("form").onsubmit = event => {
      event.preventDefault();
      choose("custom", { sinceDay: from.value, untilDay: to.value });
      opener?.focus();
    };
    for (const b of native) nav.append(button(b.textContent, () => { menu.hidePopover(); b.click(); }));
    const buttons = presets.map(days => {
      const text = days + " days";
      const pick = () => choose(days);
      nav.append(button(text, pick));
      return button(text, pick, className);
    });
    const custom = button("Custom", e => popup(e, false), className);
    const triggers = [wide, narrow].map((target, i) => {
      const trigger = button("", e => popup(e, true), narrow.className + " du-trigger");
      trigger.setAttribute("aria-haspopup", "dialog");
      trigger.setAttribute("aria-expanded", "false");
      trigger.innerHTML = '<span></span><svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><path d="m4 6 4 4 4-4" fill="none" stroke="currentColor" stroke-width="1.5"/></svg>';
      target.after(trigger);
      target.before(i ? smallRing : ring);
      return trigger;
    });
    custom.setAttribute("aria-haspopup", "dialog");
    custom.setAttribute("aria-expanded", "false");
    extra.append(...buttons, custom);
    wide.append(extra);
    wide.dataset.duWide = "";
    narrow.dataset.duNative = "";
    header.append(menu);

    // Native Refresh rebuilds a rolling window ending today. For fixed dates, refresh the
    // selected input directly so it can't briefly display or fetch a different interval.
    async function refresh(event) {
      const target = event.target.closest("button[aria-busy]");
      if (!target || target.disabled) return;
      const state = usageState(header);
      if (state?.selection.days !== 0 || state.prefs.metric === "limits") return;
      event.stopPropagation();
      if (refreshing) return;
      if (!state.refresh) {
        console.warn("daT3uzzo: could not locate the Usage refresh action");
        return;
      }
      refreshing = true;
      try { await state.refresh(state.selection.window); }
      catch (error) { console.warn("daT3uzzo: Usage refresh failed", error); }
      finally { refreshing = false; }
    }
    header.addEventListener("click", refresh, true);
    function update(state) {
      const { selection, environments = [] } = state;
      if (previous !== selection) {
        previous = selection;
        const fixed = selection.days === 0;
        const choice = fixed ? "custom" : selection.days;
        if (!fixed && !presets.includes(choice) && saved.choice) save(null);
        const title = selection.window.sinceDay + " – " + selection.window.untilDay;
        for (const [i, b] of [...buttons, custom].entries()) {
          const selected = choice === (presets[i] ?? "custom");
          b.setAttribute("aria-pressed", String(selected));
          b.toggleAttribute("data-pressed", selected);
        }
        custom.textContent = fixed ? label(selection.window) : "Custom";
        custom.title = fixed ? title : "Choose start and end dates";
        const selected = native.findIndex(b => b.getAttribute("aria-pressed") === "true");
        const index = fixed ? -1 : presets.includes(choice) ? native.length + presets.indexOf(choice) : selected;
        [...nav.children].forEach((b, i) => b.setAttribute("aria-pressed", String(i === index)));
        for (const trigger of triggers) {
          trigger.firstChild.textContent = nav.children[index]?.textContent || (fixed ? label(selection.window) : narrow.textContent);
          trigger.title = title;
          trigger.setAttribute("aria-label", "Usage period, " + trigger.firstChild.textContent);
        }
      }
      const active = environments.filter(e => e.isConnected && !e.error && e.canReadDiagnostics !== false);
      const done = active.filter(e => e.summary && !e.isPending).length;
      const busy = refreshing || header.querySelector('button[aria-busy="true"]');
      const progress = busy || (!done && active.length) ? null : active.length ? Math.round(100 * done / active.length) : 100;
      if (lastProgress === progress) return;
      lastProgress = progress;
      for (const r of [ring, smallRing]) {
        r.hidden = progress === 100;
        if (r.hidden) r.removeAttribute("role");
        else r.setAttribute("role", "progressbar");
        if (progress === null) r.removeAttribute("aria-valuenow");
        else r.setAttribute("aria-valuenow", progress);
        r.style.setProperty("--progress", (progress ?? 30) + "%");
      }
    }
    return {
      header, wide, narrow, update,
      remove() {
        header.removeEventListener("click", refresh, true);
        delete wide.dataset.duWide;
        delete narrow.dataset.duNative;
        for (const el of [menu, ring, smallRing, extra, ...triggers]) el.remove();
      }
    };
  }

  const headerSelector = 'header[class*="usage-header"], header:has([aria-label="Usage period"])';
  let mounted, owner, timer, scheduled;
  function sync() {
    scheduled = false;
    const header = mounted?.header.isConnected ? mounted.header : document.querySelector(headerSelector);
    const state = header && usageState(header);
    if (!state || state.prefs.metric === "limits" || !mounted?.wide.isConnected || !mounted.narrow.isConnected) {
      mounted?.remove();
      mounted = null;
      clearInterval(timer);
    }
    if (!state) { owner = null; return; }
    if (state.prefs.metric === "limits") return;
    if (!mounted) {
      const groups = header.querySelectorAll('[data-slot="toggle-group"]');
      const selects = header.querySelectorAll('[data-slot="select-trigger"]');
      if (groups.length !== 2 || selects.length !== 2 || groups[0].querySelectorAll("button").length !== 4 ||
          groups[1].querySelectorAll("button").length !== 3 || !HTMLElement.prototype.showPopover) return;
      mounted = controls(header, groups[0], selects[0]);
      // Some state changes (e.g. partial results) leave the header DOM untouched.
      timer = setInterval(sync, 250);
    }
    if (owner !== state.dispatch) {
      owner = state.dispatch;
      const selection = period(saved.choice, saved.range);
      if (selection) {
        state.dispatch(selection);
        return;
      }
    }
    mounted.update(state);
  }
  function schedule(records) {
    if (scheduled) return;
    // Ignore streaming chat text, chart animations and unrelated UI updates.
    if (records && (!mounted || mounted.header.isConnected) && !records.some(record =>
      record.target.closest?.(headerSelector) || [...record.addedNodes].some(node =>
        node.nodeType === 1 && (node.matches(headerSelector) || node.querySelector(headerSelector))
      ))) return;
    scheduled = true;
    requestAnimationFrame(sync);
  }
  new MutationObserver(schedule).observe(document.documentElement, { childList: true, subtree: true });
  schedule();
})();
