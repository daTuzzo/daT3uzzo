const pickerCSS = `
.dt-rec-picker {
  --edge:color-mix(in srgb,var(--border) 70%,transparent);
  --wash:color-mix(in srgb,var(--muted) 40%,transparent);
  --dim:var(--muted-foreground);
  --corner:var(--radius,.5rem);
  position:fixed;inset:auto;margin:0;padding:0;max-width:calc(100vw - 12px);
  border-radius:var(--corner);color:var(--popover-foreground);
  font:13px/1.35 var(--font-sans,system-ui);user-select:none;text-align:left;
  -webkit-app-region:no-drag;overflow:hidden;
}
.dt-rec-picker:popover-open{display:flex}
.dt-rec-picker *{box-sizing:border-box;min-width:0}
.dt-rec-picker [hidden]{display:none!important}
.dt-rec-picker button,.dt-rec-picker input{appearance:none;min-height:0;color:inherit;font:inherit;border:0;background:none;margin:0;padding:0}
.dt-rec-picker button{display:flex;align-items:center;cursor:pointer;text-align:left;border-radius:calc(var(--corner)*.7);gap:8px}
.dt-rec-picker button:enabled:hover,.dt-rec-picker button:focus-visible{background:var(--accent);color:var(--accent-foreground)}
.dt-rec-picker button:disabled{cursor:default;color:var(--dim);opacity:.65}
.dt-rec-picker button:focus-visible{outline:2px solid var(--ring);outline-offset:-1px}
.dt-rec-picker svg,.dt-rec-picker .rp-icon{width:16px;height:16px;flex:none}
.dt-rec-picker .rp-main{width:min(328px,100vw - 16px);flex:none;display:flex;flex-direction:column;gap:10px;padding:12px;overflow:auto;overscroll-behavior:contain}
.dt-rec-picker .rp-note{display:flex;align-items:center;gap:8px;color:var(--dim);font-size:12.5px;padding:2px 4px}
.dt-rec-picker .rp-mode{flex:none;display:flex;gap:2px;padding:3px;background:color-mix(in srgb,currentColor 5%,transparent);border-radius:var(--corner)}
.dt-rec-picker .rp-mode button{flex:1;height:30px;justify-content:center;color:var(--dim);font-weight:500;gap:7px}
.dt-rec-picker .rp-mode button[aria-pressed=true]{color:inherit;background:var(--popover);box-shadow:0 0 0 1px var(--border),0 1px 3px var(--edge)}
.dt-rec-picker .rp-frame{position:relative;display:grid;place-items:center;overflow:hidden;border-radius:inherit;color:var(--dim);background:var(--muted)}
.dt-rec-picker .rp-frame>img:not(.rp-icon){position:absolute;inset:0;width:100%;height:100%;object-fit:contain}
.dt-rec-picker .rp-hero{flex:none;aspect-ratio:16/9;border-radius:var(--corner);font-size:12px}
.dt-rec-picker .rp-hero>.rp-icon,.dt-rec-picker .rp-hero>svg{width:32px;height:32px}
.dt-rec-picker .rp-name,.dt-rec-picker .rp-search,.dt-rec-picker .rp-quick{display:flex;flex:none;align-items:center;gap:7px}
.dt-rec-picker .rp-name{height:20px;margin-top:-3px}
.dt-rec-picker strong,.dt-rec-picker small{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.dt-rec-picker strong{font-weight:550}
.dt-rec-picker small{font-size:11.5px;color:var(--dim)}
.dt-rec-picker .rp-name strong{flex-shrink:0;max-width:62%}
.dt-rec-picker .rp-name small{margin-left:auto}
.dt-rec-picker .rp-name strong:only-child{max-width:100%}
.dt-rec-picker .rp-quick{height:38px;justify-content:center}
.dt-rec-picker .rp-tile{position:relative;flex:1;max-width:68px;height:33px;border-radius:calc(var(--corner)*.65)}
.dt-rec-picker .rp-tile:hover,.dt-rec-picker .rp-tile:focus-visible{outline:1.5px solid var(--ring);outline-offset:2px}
.dt-rec-picker .rp-tile .rp-frame{width:100%;height:100%}
.dt-rec-picker .rp-tile .rp-frame>img:not(.rp-icon){object-fit:cover}
.dt-rec-picker .rp-badge{position:absolute;left:-3px;bottom:-4px;border-radius:5px;border:2px solid var(--popover);background:var(--popover)}
.dt-rec-picker .rp-badge img,.dt-rec-picker .rp-badge svg{width:13px;height:13px}
.dt-rec-picker .rp-more{width:29px;height:33px;flex:none;justify-content:center;background:var(--wash);border:1px solid var(--edge)}
.dt-rec-picker .rp-more[aria-expanded=true] svg{transform:rotate(90deg)}
.dt-rec-picker .rp-audio{border-top:1px solid var(--edge);margin-top:1px;padding-top:5px;margin-bottom:-6px}
.dt-rec-picker .rp-audio button{padding:8px 4px;gap:10px;width:100%;font-weight:500}
.dt-rec-picker .rp-audio svg{color:var(--dim)}
.dt-rec-picker [data-audio=system][aria-checked=false]+button:not(:hover,:focus-visible){color:var(--dim)}
.dt-rec-picker .rp-switch{width:29px;height:17px;border-radius:12px;padding:2px;flex:none;margin-left:auto;background:color-mix(in srgb,currentColor 25%,var(--popover))}
.dt-rec-picker .rp-switch:before{content:'';display:block;width:13px;height:13px;border-radius:50%;background:var(--popover)}
.dt-rec-picker [aria-checked=true] .rp-switch{background:var(--primary)}
.dt-rec-picker [aria-checked=true] .rp-switch:before{background:var(--primary-foreground);transform:translateX(12px)}
.dt-rec-picker .rp-extra{width:247px;flex:none;position:relative;border-left:1px solid var(--edge);background:var(--wash)}
.dt-rec-picker .rp-search{padding:0 12px;color:var(--dim);margin:0 2px;height:42px;border-bottom:1px solid var(--edge)}
.dt-rec-picker .rp-search:focus-within{border-color:var(--ring)}
.dt-rec-picker .rp-search input{flex:1;outline:none;color:var(--popover-foreground)}
.dt-rec-picker .rp-search input::placeholder{color:var(--dim)}
.dt-rec-picker .rp-results{position:absolute;inset:43px 0 0;padding:4px;overflow-x:hidden;overflow-y:auto;overscroll-behavior:contain}
.dt-rec-picker .rp-results button{width:100%;height:44px;padding:4px 8px;gap:10px}
.dt-rec-picker .rp-results button span{flex:1}
.dt-rec-picker .rp-empty{padding:8px 0;color:var(--dim);font-size:12px;text-align:center}
.dt-rec-picker.rp-narrow .rp-extra{position:absolute;inset:0 0 0 auto;z-index:2;width:min(247px,95%);background:var(--popover)}
@media(prefers-reduced-motion:no-preference){.dt-rec-picker .rp-switch:before{transition:transform .14s}}
`;

const pickerIcons = {
  down: '<path d="m6 9 6 6 6-6"/>',
  window: '<rect x="7" y="7" width="14" height="13" rx="2"/><path d="M17 7V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h2m0-5h14"/>',
  monitor: '<rect x="2" y="3" width="20" height="14" rx="2"/><path d="M12 17v4M7 21h10"/>',
  microphone: '<rect x="9" y="2" width="6" height="13" rx="3"/><path d="M5 10v2a7 7 0 0 0 14 0v-2m-7 9v3"/>',
  speaker: '<path d="M11 4 5 9H2v6h3l6 5zm5 4a6 6 0 0 1 0 8m3-11a10 10 0 0 1 0 14"/>',
  text: '<rect x="3" y="4" width="18" height="16" rx="3"/><path d="M7 9h10M7 13h7M7 16h4"/>',
  search: '<circle cx="10.5" cy="10.5" r="7.5"/><path d="m16 16 5 5"/>',
  close: '<path d="m6 6 12 12M18 6 6 18"/>'
};

function pickerIcon(name) {
  return '<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" ' +
    'stroke-linecap="round" stroke-linejoin="round">' + pickerIcons[name] + '</svg>';
}

// Remember handles and their order for this page only. Titles and images belong to an open picker.
function recordingSources() {
  let mode = "monitors";
  const lists = { monitors: ["main"], apps: [] };
  function refresh(labels, apps) {
    const ids = [...labels.keys()];
    const windows = ids.filter(k => k.startsWith("window-"));
    const host = k => /^T3 Code\b/i.test(apps[k]?.app || labels.get(k));
    const all = {
      monitors: ["main", ...ids.filter(k => k.startsWith("display-"))],
      apps: windows.sort((a, b) => Number(host(a)) - Number(host(b)))
    };
    for (const kind of Object.keys(all)) {
      const current = lists[kind], available = all[kind];
      // Retain a missing selection explicitly so closing its window cannot change the recording target.
      lists[kind] = [...new Set([...current.filter((k, i) => available.includes(k) || !i && mode === kind),
        ...available])];
    }
  }
  function choose(id, labels) {
    const ids = lists[mode], i = ids.indexOf(id);
    if (i <= 0) return;
    if (i <= 5) [ids[0], ids[i]] = [ids[i], ids[0]];
    else ids.unshift(...ids.splice(i, 1));
    lists[mode] = ids.filter(k => labels.has(k));
  }
  return {
    refresh, choose,
    setMode(next) { if (lists[next]?.length) mode = next; },
    get mode() { return mode; },
    get current() { return lists[mode][0]; },
    get ids() { return lists[mode]; },
    get hasApps() { return !!lists.apps.length; }
  };
}

function recordingAudio(systemAvailable = true) {
  let transcribe = false;
  const audio = { mic: true, system: false, get systemText() { return this.system && transcribe; } };
  function toggle(key) {
    if (!systemAvailable && key !== "mic") return;
    if (key === "systemText") {
      // The visible switch is off while playback is muted. Clicking it enables both.
      transcribe = !audio.systemText;
      if (transcribe) audio.system = true;
    } else audio[key] = !audio[key];
  }
  return { audio, toggle };
}

// Browsers pick the source in their own share dialog, so this menu only holds the audio switches.
function browserRecordingPicker(bar, isBusy) {
  const { menu, record } = bar;
  const { audio, toggle } = recordingAudio();
  function hint() {
    bar.hint = "Record a screen, window or tab" + (audio.mic ? " with dictation" : "") +
      (audio.system ? " + shared audio" : "") + (audio.systemText ? " and transcript" : "");
    record.ariaLabel = record.title = bar.hint;
  }
  hint();
  const picker = document.createElement("div");
  picker.className = "dt-rec-picker dropdown-glass shadow-[0_16px_40px_-18px_rgb(0_0_0/55%)] dark:shadow-[0_18px_44px_-18px_rgb(0_0_0/80%)]";
  picker.popover = "auto";
  picker.setAttribute("role", "dialog");
  picker.setAttribute("aria-label", "Recording options");
  menu.setAttribute("aria-haspopup", "dialog");
  menu.popoverTargetElement = picker;
  menu.popoverTargetAction = "toggle";
  function paint() {
    for (const button of picker.querySelectorAll("[data-audio]"))
      button.setAttribute("aria-checked", String(audio[button.dataset.audio]));
  }
  menu.onclick = e => {
    if (!e.isTrusted || isBusy()) return e.preventDefault();
    if (!picker.isConnected) document.body.append(picker);
    if (picker.matches(":popover-open")) return;
    picker.innerHTML =
      '<div class="rp-main">' +
        '<div class="rp-note">' + pickerIcon("monitor") + 'Your browser asks which screen, window or tab to share.</div>' +
        '<div class="rp-audio">' +
          '<button type="button" role="switch" data-audio="mic" title="Uses T3 dictation and adds your words to the draft">' +
            pickerIcon("microphone") + 'Microphone and dictation<span class="rp-switch"></span></button>' +
          '<button type="button" role="switch" data-audio="system" title="Asks the browser to share the audio of the tab or screen, where it offers that">' +
            pickerIcon("speaker") + 'Shared audio<small>Tab or system</small><span class="rp-switch"></span></button>' +
          '<button type="button" role="switch" data-audio="systemText" title="Enable shared audio and send it to your T3 transcription destination for a separate text file">' +
            pickerIcon("text") + 'Transcribe shared audio<small>Via T3 Voice</small><span class="rp-switch"></span></button>' +
        '</div>' +
      '</div>';
    const anchor = bar.getBoundingClientRect();
    picker.style.left = Math.max(6, Math.min(anchor.left, innerWidth - 336)) + "px";
    picker.style.bottom = Math.max(6, innerHeight - anchor.top + 6) + "px";
    paint();
    menu.setAttribute("aria-expanded", "true");
  };
  picker.onclick = event => {
    const key = event.target.closest("button")?.dataset.audio;
    if (!key || !event.isTrusted) return;
    toggle(key);
    paint();
    hint();
  };
  picker.onbeforetoggle = event => {
    if (event.newState === "closed") menu.setAttribute("aria-expanded", "false");
  };
  return () => {
    if (picker.matches(":popover-open")) picker.hidePopover();
    return { source: "browser", ...audio };
  };
}

function recordingPicker(bar, connect, isBusy, capture) {
  const { menu, record } = bar;
  const state = recordingSources();
  // Older helpers have no capability flags and support the full Windows picker.
  const windowsAvailable = !capture?.sources || capture.sources.includes("window");
  const systemAvailable = capture?.systemAudio !== false;
  const { audio, toggle } = recordingAudio(systemAvailable);
  let selectedName = "Main display";
  function hint() {
    bar.hint = "Record " + selectedName + (audio.mic ? " with dictation" : "") +
      (audio.system ? " + system audio" : "") + (audio.systemText ? " and transcript" : "");
    record.ariaLabel = record.title = bar.hint;
  }
  hint();
  const picker = document.createElement("div");
  picker.className = "dt-rec-picker dropdown-glass shadow-[0_16px_40px_-18px_rgb(0_0_0/55%)] dark:shadow-[0_18px_44px_-18px_rgb(0_0_0/80%)]";
  picker.popover = "auto";
  picker.setAttribute("role", "dialog");
  picker.setAttribute("aria-label", "Recording options");
  menu.setAttribute("aria-haspopup", "dialog");
  menu.popoverTargetElement = picker;
  menu.popoverTargetAction = "toggle";
  menu.onclick = e => {
    if (!e.isTrusted || isBusy()) return e.preventDefault();
    if (!picker.isConnected) document.body.append(picker);
    if (!picker.matches(":popover-open")) show();
  };

  function show() {
    picker.innerHTML =
      '<div class="rp-main">' +
        '<div class="rp-mode">' +
          '<button type="button" data-mode="monitors">' + pickerIcon("monitor") + 'Monitors</button>' +
          '<button type="button" data-mode="apps">' + pickerIcon("window") + 'Apps</button>' +
        '</div>' +
        '<div class="rp-frame rp-hero">Loading preview…</div>' +
        '<div class="rp-name" aria-live="polite"></div><div class="rp-quick"></div>' +
        '<div class="rp-audio">' +
          '<button type="button" role="switch" data-audio="mic" title="Uses T3 dictation and adds your words to the draft">' +
            pickerIcon("microphone") + 'Microphone and dictation<span class="rp-switch"></span></button>' +
          '<button type="button" role="switch" data-audio="system" title="Records all apps on the default output as a separate track">' +
            pickerIcon("speaker") + 'System audio<small>All apps</small><span class="rp-switch"></span></button>' +
          '<button type="button" role="switch" data-audio="systemText" title="Enable system audio and send playback to your T3 transcription destination for a separate text file">' +
            pickerIcon("text") + 'Transcribe system audio<small>Via T3 Voice</small><span class="rp-switch"></span></button>' +
        '</div>' +
      '</div>' +
      '<div class="rp-extra" hidden>' +
        '<div class="rp-search">' + pickerIcon("search") +
          '<input aria-label="Search other windows" placeholder="Search other windows…" spellcheck="false" autocomplete="off">' +
          '<button type="button" aria-label="Close list">' + pickerIcon("close") + '</button>' +
        '</div><div class="rp-results scrollbar-gutter-stable [&::-webkit-scrollbar-track]:my-2"></div>' +
      '</div>';
    const get = selector => picker.querySelector(selector);
    const main = get(".rp-main"), hero = get(".rp-hero"), title = get(".rp-name"), quick = get(".rp-quick");
    const extra = get(".rp-extra"), search = get("input"), results = get(".rp-results");
    const tabs = picker.querySelectorAll("[data-mode]");
    if (!windowsAvailable) get('[data-mode="apps"]').title = "This device supports display capture only.";
    if (!systemAvailable) {
      for (const control of picker.querySelectorAll('[data-audio="system"],[data-audio="systemText"]')) {
        control.disabled = true;
        control.title = "No system audio input detected. Set up audio loopback and reload T3 Code.";
        control.querySelector("small").textContent = "Unavailable";
      }
    }
    const labels = new Map(), frames = new Map();
    let apps = {}, mainId, preview, loaded = false;
    const narrow = () => picker.classList.contains("rp-narrow");
    function position() {
      const anchor = bar.getBoundingClientRect();
      const available = innerWidth - 12, fits = available >= 577;
      // Reserve space before opening. The left column stays anchored even when the list is hidden.
      picker.classList.toggle("rp-narrow", !fits);
      main.inert = !fits && !extra.hidden;
      picker.style.left = Math.max(6, Math.min(anchor.left, innerWidth - (fits ? 577 : 330) - 6)) + "px";
      const topSpace = Math.max(0, anchor.top - 12);
      picker.style.bottom = Math.max(6, Math.min(innerHeight - anchor.top + 6, innerHeight - 306)) + "px";
      picker.style.maxHeight = Math.min(innerHeight - 12, Math.max(300, topSpace)) + "px";
    }
    function button(cls, name) {
      const el = document.createElement("button");
      el.type = "button";
      el.className = cls;
      el.title = el.ariaLabel = name;
      return el;
    }
    function image(format, data) {
      const img = document.createElement("img");
      img.alt = "";
      img.src = "data:image/" + format + ";base64," + data;
      if (format === "png") img.className = "rp-icon";
      return img;
    }
    function icon(node, key) {
      if (apps[key]?.icon) node.append(image("png", apps[key].icon));
      else node.innerHTML = pickerIcon(key.startsWith("window-") ? "window" : "monitor");
    }
    function parts(id) {
      if (!labels.has(id)) return ["Unavailable", "Select another source"];
      const label = labels.get(id);
      if (!id.startsWith("window-")) return label.split(" · ");
      const app = apps[id]?.app;
      if (!app) return [label, ""];
      const name = ({ explorer: "File Explorer", "microsoft.media.player": "Media Player",
        wmplayer: "Media Player", obs64: "OBS Studio", taskmgr: "Task Manager",
        msedge: "Edge" })[app.toLowerCase()] || app[0].toUpperCase() + app.slice(1);
      const suffix = " - " + name;
      return [name, label === name ? "" : label.endsWith(suffix) ? label.slice(0, -suffix.length) : label];
    }
    function describe(node, id) {
      const [name, sub] = parts(id);
      const heading = document.createElement("strong"), detail = document.createElement("small");
      heading.textContent = name;
      detail.textContent = sub;
      node.append(heading, detail);
      node.title = [name, sub].filter(Boolean).join(" · ");
    }
    function frame(node, id) {
      node.dataset.frame = id;
      node.replaceChildren();
      if (frames.get(id)) node.append(frames.get(id));
      else if (!labels.has(id)) node.textContent = "Unavailable";
      else icon(node, id);
    }
    function loadPreviews() {
      for (const id of frames.keys()) if (!state.ids.slice(0, 6).includes(id)) frames.delete(id);
      const ids = state.ids.slice(0, 6).filter(id => labels.has(id) && !frames.has(id));
      if (!ids.length) return;
      preview?.close();
      const keys = new Map(ids.map(id => [id === "main" ? mainId : id, id]));
      const request = preview = connect({ action: "previews", ids: [...keys.keys()] });
      request.onmessage = ({ data }) => {
        if (preview !== request || !picker.matches(":popover-open")) return;
        const row = JSON.parse(data), id = keys.get(row.id);
        if (!id) return;
        const img = row.image ? image("jpeg", row.image) : null;
        frames.set(id, img);
        const target = get('[data-frame="' + CSS.escape(id) + '"]');
        if (target && img) target.replaceChildren(img);
        else if (target === hero) hero.title = "Preview unavailable";
      };
    }
    function list() {
      results.replaceChildren();
      const filter = search.value.toLowerCase().trim();
      for (const key of state.ids.slice(6)) {
        if (!labels.has(key) || ![labels.get(key), ...parts(key)].join(" ").toLowerCase().includes(filter)) continue;
        const row = button("rp-row", labels.get(key));
        row.dataset.pick = key;
        icon(row, key);
        const text = document.createElement("span");
        describe(text, key);
        row.append(text);
        results.append(row);
      }
      if (!results.childElementCount) results.innerHTML = '<div class="rp-empty">No matches</div>';
      results.scrollTop = 0;
    }
    function expand(open, focus = false) {
      extra.hidden = !open;
      main.inert = open && narrow();
      get(".rp-more")?.setAttribute("aria-expanded", String(open));
      if (open) list();
      else {
        search.value = "";
        results.replaceChildren();
      }
      if (focus) (open ? search : get(".rp-more"))?.focus({ preventScroll: true });
    }
    function showAudio() {
      for (const button of picker.querySelectorAll("[data-audio]"))
        button.setAttribute("aria-checked", String(audio[button.dataset.audio]));
    }
    function paint() {
      const current = state.current;
      for (const tab of tabs) {
        tab.setAttribute("aria-pressed", String(tab.dataset.mode === state.mode));
        tab.disabled = !loaded || tab.dataset.mode === "apps" && (!windowsAvailable || !state.hasApps);
      }
      showAudio();
      if (!loaded) return;
      selectedName = labels.get(current) || "Unavailable";
      hint();
      frame(hero, current);
      hero.title = frames.get(current) === null ? "Preview unavailable" : selectedName;
      title.replaceChildren();
      icon(title, current);
      describe(title, current);
      quick.replaceChildren();
      for (const id of state.ids.slice(1, 6)) {
        if (!labels.has(id)) continue;
        const tile = button("rp-tile", labels.get(id));
        tile.dataset.pick = id;
        const thumb = document.createElement("span"), badge = document.createElement("span");
        thumb.className = "rp-frame";
        badge.className = "rp-badge";
        frame(thumb, id);
        icon(badge, id);
        tile.append(thumb, badge);
        quick.append(tile);
      }
      if (state.ids.length > 6) {
        const more = button("rp-more", "Other " + (state.mode === "apps" ? "windows" : "monitors"));
        more.innerHTML = pickerIcon("down");
        more.setAttribute("aria-expanded", String(!extra.hidden));
        quick.append(more);
      } else expand(false);
      if (!extra.hidden) list();
    }

    position();
    paint();
    window.addEventListener("resize", position);
    menu.setAttribute("aria-expanded", "true");
    const listing = connect({ action: "sources", details: true });
    listing.onclose = () => {
      if (!loaded && hero.isConnected) hero.textContent = "Could not load recording sources.";
    };
    listing.onmessage = ({ data }) => {
      if (!main.isConnected || !picker.matches(":popover-open")) return;
      const result = JSON.parse(data);
      if (!result.sources) return;
      apps = result.apps || {};
      for (const [key, name] of Object.entries(result.sources)) {
        if (key.startsWith("display-") && name.startsWith("Main display")) mainId = key;
        labels.set(key === mainId ? "main" : key, name);
      }
      loaded = true;
      state.refresh(labels, apps);
      paint();
      loadPreviews();
    };
    function select(pick, keyboard) {
      const index = state.ids.indexOf(pick);
      state.choose(pick, labels);
      if (narrow()) expand(false);
      search.value = "";
      paint();
      loadPreviews();
      if (!matchMedia("(prefers-reduced-motion: reduce)").matches)
        hero.animate([{opacity:.55},{opacity:1}], {duration:140});
      if (keyboard) (index <= 5 ? quick.children[index-1] : extra.hidden ? get(".rp-more") : search)?.focus();
    }
    search.oninput = list;
    picker.onclick = event => {
      const el = event.target.closest("button");
      if (!el || el.disabled || !event.isTrusted) return;
      const { audio: key, mode, pick } = el.dataset;
      if (key) {
        toggle(key);
        showAudio();
        hint();
      } else if (mode && state.mode !== mode) {
        expand(false);
        state.setMode(mode);
        paint();
        loadPreviews();
      } else if (el.matches(".rp-more,.rp-search button")) {
        expand(extra.hidden, true);
      } else if (pick) select(pick, !event.detail);
    };
    picker.onkeydown = event => {
      event.stopPropagation();
      if (event.key === "Escape" && !extra.hidden) {
        event.preventDefault();
        expand(false, true);
      } else if (extra.contains(event.target) && !event.isComposing) {
        const rows = [...results.querySelectorAll("button")], pos = rows.indexOf(event.target);
        if (event.key === "ArrowDown" || event.key === "ArrowUp") {
          event.preventDefault();
          const next = event.key === "ArrowDown" ? pos + 1 : pos === -1 ? rows.length - 1 : pos - 1;
          (rows[next] || search).focus();
        } else if (event.key === "Enter" && event.target === search) {
          event.preventDefault();
          if (rows.length && event.isTrusted) select(rows[0].dataset.pick, true);
        }
      }
    };
    picker.onbeforetoggle = event => {
      if (event.newState !== "closed") return;
      menu.setAttribute("aria-expanded", "false");
      listing.close();
      preview?.close();
      window.removeEventListener("resize", position);
      picker.onclick = picker.onkeydown = picker.onbeforetoggle = null;
      picker.replaceChildren();
      picker.remove();
    };
  }
  return () => {
    if (picker.matches(":popover-open")) picker.hidePopover();
    return { source: state.current, ...audio };
  };
}

if (typeof window === "undefined" && typeof module === "object") {
  module.exports = recordingSources;
  module.exports.recordingAudio = recordingAudio;
}
