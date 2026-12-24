// @mod-label Voice cues
// @mod-desc Include acoustic measurements with dictated chat messages for the model. Click the waveform beside Copy to inspect them. Recording storage and labels are optional.
(() => {
  "use strict";
  if (typeof voiceAnalysis !== "function" || typeof yinInto !== "function" ||
      !window.AudioWorkletNode || window.__T3_VOICE_CUES__) return;
  const analysis = voiceAnalysis(yinInto);
  const helper = typeof voiceHelper === "function" ? voiceHelper() : null;
  const deliver = typeof voiceDelivery === "function" ? voiceDelivery() : null;
  const marker = '.user-message-markdown [data-markdown-copy*="](t3-context://v1/voice-cues/"]';
  if (deliver && document.head) {
    const style = document.createElement("style");
    style.textContent = marker + "{display:none!important}" +
      '.tabular-nums:has([data-voice-button][aria-expanded="true"]){opacity:1}' +
      '[data-voice-button][aria-expanded="true"]{background:var(--accent);color:var(--foreground)}' +
      "[data-voice-answer]{opacity:0;transition:opacity .2s}" +
      '[data-work-entry-id]:hover [data-voice-answer],[data-voice-answer]:focus-visible,[data-voice-answer][aria-expanded="true"]{opacity:1}' +
      "@media (pointer:coarse){[data-voice-answer]{opacity:1}}";
    document.head.append(style);
  }
  const KEY = "dat3uzzo:voice-cues:v1";
  const device = window.desktopBridge || /^t3code(?:-dev)?:/.test(window.location?.protocol || "") ?
    "Desktop" : "Browser";
  const inputs = new WeakMap();
  // Only inspect the stream connected to the active chat worklet. A selected
  // device can disappear and T3 can open the OS default in its place.
  const inputNode = window.MediaStreamAudioSourceNode?.prototype;
  if (inputNode?.connect) {
    const connect = inputNode.connect;
    try {
      inputNode.connect = function(target, ...args) {
        const connected = connect.call(this, target, ...args);
        const observe = inputs.get(target);
        if (observe) {
          inputs.delete(target);
          try { observe(this.mediaStream); } catch { /* input identity is optional */ }
        }
        return connected;
      };
    } catch { /* unsupported browser */ }
  }
  async function inputKey(media) {
    const tracks = media.getAudioTracks();
    if (tracks.length !== 1) return;
    const track = tracks[0], id = track.getSettings?.().deviceId;
    if (!id) return;
    const identity = ["default", "communications"].includes(id) ? track.label : id;
    if (!identity || /^(default|communications)$/i.test(identity)) return;
    const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(identity));
    return Array.from(new Uint8Array(bytes), n => n.toString(16).padStart(2, "0")).join("");
  }
  // Keep the alias across unscorable takes without admitting them to calibration.
  const aliasesKey = KEY + ":inputs";
  function aliases() {
    try {
      const saved = JSON.parse(localStorage.getItem(aliasesKey));
      if (Array.isArray(saved)) return saved.slice(-96).filter(r =>
        /^[0-9a-f]{64}$/.test(r?.inputKey) && r.source?.device === device &&
        /^Mic [A-F0-9]{6}$/.test(r.source.microphone));
    } catch { /* use the existing measurements */ }
    return [];
  }
  function sourceFor(key, rows) {
    if (!key) return { device, microphone: "unknown" };
    const known = aliases();
    const saved = known.find(r => r.inputKey === key);
    if (saved) return { device, microphone: saved.source.microphone };
    const prior = rows.find(r => r.inputKey === key && r.source?.device === device &&
      /^Mic [A-F0-9]{6}$/.test(r.source.microphone));
    const microphone = prior?.source.microphone || "Mic " + Array.from(crypto.getRandomValues(new Uint8Array(3)),
      n => n.toString(16).padStart(2, "0")).join("").toUpperCase();
    const source = { device, microphone };
    known.push({ inputKey: key, source });
    try { localStorage.setItem(aliasesKey, JSON.stringify(known.slice(-96))); }
    catch { /* a successful sample can also remember this input */ }
    return source;
  }
  let latest = null, latestSaved, lastNote = "";
  let status = "Ready for chat dictation";

  async function publish(owner, text, note, source, estimates, segments, who) {
    const bytes = new TextEncoder().encode(text.trim().replace(/\r\n?/g, "\n"));
    const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
    const digest = Array.from(hash, n => n.toString(16).padStart(2, "0")).join("");
    const thread = owner.includes(":") ? owner.slice(owner.indexOf(":") + 1) : null;
    const mixed = segments?.length && (segments.length > 1 || segments[0].range.end - segments[0].range.start !==
      text.trim().replace(/\r\n?/g, "\n").length);
    if (who?.ready) await who.ready;
    const measured = voiceMeasured({ note, estimates, who });
    const latest = segments?.find(s => s.take === segments.length);
    if (latest) Object.assign(latest, measured);
    await helper.control({ action: "context.put", digest, thread, note: measured.measurements,
      ...(mixed ? { segments } : { source, estimates, speakers: measured.speakers }) });
  }

  function voiceButtons() {
    const user = '[data-message-role="user"][data-message-id]';
    const item = "[data-work-entry-id]";
    const label = " [Voice cues: Voice]";
    let open;
    function close(restore = false) {
      if (!open) return;
      const { button, panel } = open;
      open = null;
      panel.remove();
      button?.setAttribute("aria-expanded", "false");
      if (restore && button?.isConnected) button.focus({ preventScroll: true });
    }

    function sourceKey(button) {
      if (button.hasAttribute("data-voice-answer")) return "answer:" + button.closest(item)?.dataset.workEntryId;
      return "message:" + button.closest(user)?.dataset.messageId;
    }

    function position() {
      if (!open) return;
      const { panel, key } = open;
      const matches = b => b?.isConnected && sourceKey(b) === key && b.offsetWidth;
      if (!matches(open.button)) {
        open.button?.setAttribute("aria-expanded", "false");
        open.button = Array.from(document.querySelectorAll("[data-voice-button]")).find(matches);
        if (!open.button) return;
        open.button.setAttribute("aria-expanded", "true");
      }
      const box = open.button.getBoundingClientRect();
      const above = box.top > innerHeight - box.bottom;
      const room = above ? box.top : innerHeight - box.bottom;
      panel.style.maxHeight = Math.max(100, Math.min(540, room - 14)) + "px";
      panel.style.left = Math.max(6, Math.min(innerWidth - panel.offsetWidth - 6, box.right - panel.offsetWidth)) + "px";
      panel.style.bottom = above ? Math.max(6, innerHeight - box.top + 8) + "px" : "";
      panel.style.top = above ? "" : Math.max(6, box.bottom + 8) + "px";
    }

    async function toggle(button, load) {
      const key = sourceKey(button);
      if (open?.key === key) return close();
      close();
      const panel = document.createElement("div");
      open = { button, panel, key };
      button.setAttribute("aria-expanded", "true");
      panel.setAttribute("role", "dialog");
      panel.setAttribute("aria-label", "Voice details");
      panel.style.cssText = "position:fixed;z-index:2147483646;box-sizing:border-box;width:min(310px,95vw);" +
        "display:flex;flex-direction:column;border-radius:12px;color:var(--popover-foreground,#fafafa);" +
        "background:var(--popover,#242426);border:1px solid var(--border,#46464a);" +
        "box-shadow:0 6px 24px #0003;font:13px/1.5 system-ui;overflow-wrap:anywhere";
      const header = document.createElement("div");
      header.style.cssText = "display:flex;align-items:center;justify-content:space-between;padding:8px 8px 4px 14px";
      const title = document.createElement("strong");
      title.textContent = "Voice cues";
      const dismiss = document.createElement("button");
      dismiss.type = "button";
      dismiss.className = button.className;
      dismiss.style.cssText = button.style.cssText;
      dismiss.setAttribute("aria-label", "Close voice details");
      dismiss.innerHTML = '<svg class="size-3" aria-hidden="true" viewBox="0 0 24 24" fill="none" ' +
        'stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M5 5l14 14M19 5L5 19"/></svg>';
      dismiss.addEventListener("click", () => close(true));
      header.append(title, dismiss);
      const details = document.createElement("div");
      details.tabIndex = 0;
      details.setAttribute("aria-live", "polite");
      details.style.cssText = "white-space:pre-wrap;font:12px/1.5 ui-monospace,Consolas,monospace;" +
        "padding:4px 14px 12px;overflow:auto;overscroll-behavior:contain;user-select:text";
      details.textContent = "Loading…";
      panel.append(header, details);
      document.body.append(panel);
      position();
      dismiss.focus({ preventScroll: true });
      const result = await load().catch(() => null);
      if (open?.panel !== panel) return;
      if (!result?.note) {
        details.textContent = "Voice details unavailable. Close and try again.";
        return;
      }
      if (result.sentLocal) title.textContent += " · sent " + result.sentLocal;
      const lines = voiceDisplay(result) || result.note.slice(1, -1).split(" · ").slice(1)
        .filter(cue => !cue.startsWith("possible emphasis at "))
        .map(cue => cue.charAt(0).toUpperCase() + cue.slice(1));
      details.textContent = lines.join("\n");
    }

    function waveform(className) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = className;
      button.setAttribute("data-voice-button", "");
      button.setAttribute("aria-label", "Voice details");
      button.setAttribute("aria-haspopup", "dialog");
      button.setAttribute("aria-expanded", "false");
      button.innerHTML = '<svg class="size-3" aria-hidden="true" viewBox="0 0 24 24" fill="none" ' +
        'stroke="currentColor" stroke-width="2" stroke-linecap="round">' +
        '<path d="M2 10v4m4-8v12m4-15v18m4-13v8m4-11v14m4-9v4"/></svg>';
      return button;
    }

    function sync(row) {
      const voice = row.querySelector(marker);
      // Grouped rows have separate floating and narrow action bars.
      for (const bar of row.querySelectorAll("p.tabular-nums + div")) {
        const existing = bar.querySelector("[data-voice-button]");
        if (!voice) { existing?.remove(); continue; }
        if (existing) continue;
        const native = bar.querySelector("button");
        if (!native) continue;
        const button = waveform(native.className);
        button.addEventListener("click", event => {
          event.stopPropagation();
          const message = row.dataset.messageId, payloads = messagePayloads(row);
          // A linked environment's messages are not in this PC's database. The page already holds them.
          return toggle(button, async () => payloads.length ? voiceResult(payloads) :
            helper.control({ action: "context.lookup", message }));
        });
        bar.append(button);
      }
    }

    // The timeline row's props hold the message as sent, with its context records.
    function messagePayloads(row) {
      const key = Object.keys(row).find(k => k.startsWith("__reactFiber$"));
      let fiber = row[key];
      for (let depth = 0; fiber && depth < 12; depth++, fiber = fiber.return) {
        const message = fiber.memoizedProps?.row?.message;
        if (!message || message.id !== row.dataset.messageId) continue;
        const text = typeof message.text === "string" ? message.text : "";
        const records = Array.isArray(message.context?.records) ? message.context.records : [];
        return records.filter(r => r?.kind === "voice-cues" && r.payload && typeof r.payload === "object" &&
          text.includes("t3-context://v1/voice-cues/" + r.contextId + ")")).map(r => r.payload);
      }
      return [];
    }
    // An answered question keeps its answers in provider form on the row's work entry.
    function answerPayloads(entry) {
      const key = Object.keys(entry).find(k => k.startsWith("__reactFiber$"));
      let fiber = entry[key];
      for (let depth = 0; fiber && depth < 30; depth++, fiber = fiber.return) {
        const answers = fiber.memoizedProps?.workEntry?.questionAnswer?.answers;
        if (answers && typeof answers === "object") return Object.values(answers).flatMap(voiceAnswerPayloads);
      }
      return [];
    }
    function voiceResult(payloads) {
      // Older records can have a timed peak with no matched word. The helper drops it too.
      const parts = payloads.flatMap(p => Array.isArray(p.segments) ? p.segments : [p]).map(part =>
        typeof part?.measurements === "string" ? { ...part, measurements:
          part.measurements.replace(/ · possible emphasis at [^·\]]+(?= · |\])/g, "") } : part);
      if (!parts.length || parts.length > 128) return null;
      const result = parts.length === 1 ? { ...parts[0] } :
        { segments: parts, measurements: "[Voice cues · " + parts.length + " dictated sections]" };
      result.scope = parts.length > 1 || payloads.some(p => p.scope !== "dictation") ?
        "dictated portion only" : "dictation";
      result.note = result.measurements;
      if (typeof payloads[0].sentLocal === "string") result.sentLocal = payloads[0].sentLocal;
      return result;
    }
    function syncAnswer(entry) {
      const header = entry.querySelector(':scope > [role="button"]');
      let button = entry.querySelector("[data-voice-answer]");
      if (!header || !answerPayloads(entry).length) return button?.remove();
      // T3 shows the attached record as a label. The waveform replaces it.
      const walker = document.createTreeWalker(entry, NodeFilter.SHOW_TEXT);
      for (let node; (node = walker.nextNode());)
        if (node.nodeValue.includes(label)) node.nodeValue = node.nodeValue.split(label).join("");
      const name = header.getAttribute("aria-label");
      if (name?.includes(label)) header.setAttribute("aria-label", name.split(label).join(""));
      if (button) return;
      const native = document.querySelector(user + " p.tabular-nums + div button:not([data-voice-button])");
      button = waveform(native?.className || "");
      if (!native) button.style.cssText = "display:inline-flex;align-items:center;justify-content:center;" +
        "width:24px;height:24px;flex:none;border-radius:6px;color:var(--muted-foreground)";
      button.setAttribute("data-voice-answer", "");
      // The header toggles the row. Keep its click and keys for the row.
      for (const type of ["keydown", "keyup", "pointerdown", "mousedown"])
        button.addEventListener(type, event => event.stopPropagation());
      button.addEventListener("click", event => {
        event.stopPropagation();
        event.preventDefault();
        return toggle(button, async () => voiceResult(answerPayloads(entry)));
      });
      header.insertBefore(button, header.querySelector(':scope > [data-slot="tooltip-trigger"]'));
    }

    // Only reconcile changed rows. Streaming assistant text needs no scans or lookups.
    new MutationObserver(changes => {
      const rows = new Set(), entries = new Set();
      for (const { target, addedNodes } of changes) {
        const owner = target.closest?.(user);
        if (owner) { rows.add(owner); continue; }
        const entry = target.closest?.(item);
        if (entry) entries.add(entry);
        if (target.closest?.("[data-message-role]")) continue;
        for (const node of addedNodes) {
          if (node.matches?.(user)) rows.add(node);
          else if (node.matches?.(item)) entries.add(node);
          else if (node.querySelectorAll) {
            node.querySelectorAll(user).forEach(row => rows.add(row));
            node.querySelectorAll(item).forEach(entry => entries.add(entry));
          }
        }
      }
      rows.forEach(sync);
      for (const entry of entries)
        if (entry.querySelector?.("[data-voice-answer]") || entry.textContent?.includes(label)) syncAnswer(entry);
      if (open && (rows.size || entries.size || open.button?.isConnected === false)) position();
    }).observe(document.documentElement, { childList: true, subtree: true,
      attributeFilter: ["data-message-id", "data-work-entry-id", "data-markdown-copy"] });
    document.querySelectorAll(user).forEach(sync);
    document.querySelectorAll(item).forEach(entry => {
      if (entry.textContent?.includes(label)) syncAnswer(entry);
    });
    document.addEventListener("scroll", () => { if (open?.button) position(); }, true);
    window.addEventListener("resize", position);
    document.addEventListener("pointerdown", event => {
      if (!open || open.panel.contains(event.target)) return;
      const button = event.target.closest?.("[data-voice-button]");
      if (!button || sourceKey(button) !== open.key) close();
    }, true);
    document.addEventListener("keydown", event => {
      if (!open || event.key !== "Escape") return;
      event.stopPropagation();
      event.preventDefault();
      close(true);
    }, true);
  }

  function history() {
    try {
      const rows = JSON.parse(localStorage.getItem(KEY));
      if (Array.isArray(rows)) return rows.slice(-96).filter(r =>
        Array.isArray(r?.point) && r.point.length === 6 && r.point.every(Number.isFinite) &&
        (r.label === null || analysis.labels.includes(r.label)));
    } catch { /* storage unavailable */ }
    return [];
  }
  function save(rows) {
    try {
      localStorage.setItem(KEY, JSON.stringify(rows));
      return true;
    } catch {
      status = "Profile unavailable. Cues still work for this prompt";
      return false;
    }
  }

  // A question answer draft: <env>:question-<encoded thread>-<encoded [request, question]>.
  function answerTarget(owner) {
    const at = owner.indexOf(":question-");
    if (at < 0) return;
    const rest = owner.slice(at + 10), split = rest.indexOf("%22-%5B");
    try {
      const thread = JSON.parse(decodeURIComponent(rest.slice(0, split + 3)));
      const [request, question, extra] = JSON.parse(decodeURIComponent(rest.slice(split + 4)));
      if (split > 0 && extra === undefined && [thread, request, question].every(v => typeof v === "string" && v))
        return { kind: "answer", thread, request, question };
    } catch { /* not an answer draft */ }
  }
  // A quote comment: ["citation", environment, thread, message, start, end].
  function citationTarget(owner) {
    try {
      const [tag, , thread, message, start, end, extra] = JSON.parse(owner);
      if (tag === "citation" && extra === undefined && typeof thread === "string" && thread &&
          typeof message === "string" && message && Number.isSafeInteger(start) && Number.isSafeInteger(end))
        return { kind: "citation", thread, message, start, end };
    } catch { /* not a quote comment */ }
  }

  // T3 shares one voice session across editors, so the chat form's committed
  // useEnvironmentSpeechInput ref also reaches a quote comment's recording.
  // The chat draft, an answer draft and a quote comment may claim it. Unknown owners skip cues.
  function preparingSession() {
    for (const form of document.querySelectorAll('form[data-chat-composer-form="true"]')) {
      const key = Object.keys(form).find(k => k.startsWith("__reactFiber$"));
      let fiber = form[key];
      for (let depth = 0; fiber && depth < 40; depth++, fiber = fiber.return) {
        for (let hook = fiber.memoizedState; hook; hook = hook.next) {
          const ref = hook.memoizedState?.current;
          const session = ref?.session, input = ref?.input, owner = session?.ownerKey;
          if (!input || !session || typeof owner !== "string" ||
              session.state?.phase !== "preparing" || session.disposed) continue;
          let target;
          if (input.ownerKey === owner && input.persistentDraft && !owner.includes(":question-")) target = null;
          else if (input.ownerKey === owner && !input.persistentDraft) target = answerTarget(owner);
          else if (input.ownerKey !== owner) target = citationTarget(owner);
          if (target === undefined) continue;
          const controller = session.controller;
          if (controller?.currentState?.phase === "preparing" && controller.transcriptionAbortController &&
              typeof controller.dependencies?.commitDraft === "function" &&
              typeof controller.dependencies.postProcess === "function") return { session, target };
        }
      }
    }
    return null;
  }

  function attach(node, session, target) {
    const port = node.port;
    const { controller, ownerKey } = session;
    const { dependencies, operationToken } = controller;
    const { postProcess, commitDraft } = dependencies;
    const { signal } = controller.transcriptionAbortController;
    if (signal.aborted) return;
    const stream = analysis.recording();
    let key;
    inputs.set(node, media => inputKey(media).then(value => { key = value; }, () => {}));
    let local, raw = "", cleaned = "";
    try { local = helper?.capture(message => { status = message; }); } catch { /* browser only */ }
    let result, alignment, who, stopped = false, consumed = false, endedAt;
    latest = null;
    lastNote = "";
    status = "Listening during chat dictation";
    const current = () => !signal.aborted && !session.disposed && session.ownerKey === ownerKey &&
      controller.operationToken === operationToken && controller.capturedDraft?.ownerKey === ownerKey;

    function receive({ data }) {
      try {
        if (stopped || !current()) return;
        if (data === "stopped") {
          stopped = true;
          endedAt = Date.now();
          local?.stop();
        } else if (data instanceof Float32Array) {
          stream.push(data);
          local?.push(data);
        }
      } catch { local?.release(); }
    }
    function beforeCleanup(text, options) {
      try {
        if (current() && options.draft.ownerKey === ownerKey) {
          raw = cleaned = text.trim();
          if (stopped && raw && !/^[!/]/.test(raw)) {
            // Use the time T3 spends cleaning up. Never hold a draft for alignment.
            result = stream.finish(analysis.countWords(raw), endedAt, true);
            if (result?.accents?.length && result.span < 16)
              alignment = local?.align(raw, result.accents.map(p => p.i));
            const heard = local?.voices(raw, sourceFor(key, history()).microphone);
            if (heard) {
              who = {};
              who.ready = heard.then(value => { who.value = value; }, () => {});
            }
          }
        }
      } catch { /* acoustic observations still work */ }
      const cleanup = postProcess.call(this, text, options);
      function remember(value) {
        if (current() && !options.signal?.aborted && typeof value === "string" && value.trim())
          cleaned = value.trim();
      }
      if (cleanup?.then) cleanup.then(remember, () => {});
      else remember(cleanup);
      return cleanup;
    }
    function commit(text, selection) {
      let note = "", point = null, rows, estimates, source, refinement, limited = false, accepted = false;
      try {
        if (!consumed && stopped && current() && text.trim() && !/^\s*[!/]/.test(text) &&
            !/^[!/]/.test(raw) && !/^[!/]/.test(cleaned)) {
          consumed = true;
          // Only the dictated portion may enter the archive.
          accepted = Boolean(raw && cleaned && text.slice(0, selection.start).trimEnd().endsWith(cleaned));
          if (result === undefined) result = stream.finish(analysis.countWords(raw), endedAt, true);
          if (result) {
            rows = history();
            source = sourceFor(key, rows);
            const same = key ? rows.filter(r => r.inputKey === key && r.source?.device === device) : [];
            const context = accepted ? { ...local?.context, raw, cleaned } : {};
            if (!key || context.model?.microphone !== source.microphone) delete context.model;
            const summary = analysis.describe(result, same, context);
            if (accepted && alignment && !context.aligned?.length && !summary.limited) {
              refinement = alignment.then(aligned => aligned.length &&
                analysis.describe(result, same, { ...context, aligned }).note).catch(() => null);
            }
            note = summary.note;
            estimates = summary.measurements;
            limited = summary.limited;
            if (summary.usable) point = result.point;
          }
        }
      } catch { /* leave T3's commit intact */ }
      let parts;
      try {
        if (accepted && note) parts = deliver?.(ownerKey, text, note, estimates, source, cleaned, selection.start,
          refinement, target || undefined, who);
      } catch { /* delivery must never prevent T3 from committing the text */ }
      const value = commitDraft.call(this, text, selection);
      lastNote = note ? note.slice(0, -1) + " · " + source.device + " · " + source.microphone + "]" : "";
      // The helper's fallback matches a sent message by its whole text. Only a chat draft is one.
      if (accepted && note && helper && !target) publish(ownerKey, text, note, source, estimates, parts, who).catch(() => {});
      try {
        if (accepted && local) local.commit({
          raw, cleaned, measurements: result ? { ...result, source, limited } : null,
          vector: point ? analysis.features(result) : null
        });
      } catch { /* keep the committed draft */ }
      status = limited ? "Recording quality uncertain. Profile unchanged" :
        !note ? "No reliable cues for the last dictation" :
        point ? "Last dictation measured" : "More speech needed for calibration";
      // Another person's take, or a shared one, must not move the usual speaker's baseline.
      const shared = () => who?.value && (who.value.voices.length > 1 || !who.value.voices[0].usual);
      if (point && shared()) {
        point = null;
        status = "More than the usual voice in the last dictation. Profile unchanged";
      } else if (point && accepted && local) who?.ready.then(() => {
        if (shared()) save(history().filter(r => r.id !== local.id));
      });
      if (point) {
        rows.push({ point, detail: result.detail, label: null, inputKey: key, source, id: accepted ? local?.id : undefined });
        if (rows.length > 96) {
          const index = rows.findIndex(r => !r.label);
          rows.splice(index < 0 || index === rows.length - 1 ? 0 : index, 1);
        }
        rows = rows.slice(-96);
        if (save(rows)) {
          latest = JSON.stringify(rows);
          latestSaved = local?.saved;
        }
      }
      return value;
    }
    function release() {
      if (dependencies.postProcess === beforeCleanup) dependencies.postProcess = postProcess;
      if (dependencies.commitDraft === commit) dependencies.commitDraft = commitDraft;
      port.removeEventListener("message", receive);
      inputs.delete(node);
      stream.clear();
      local?.release();
      raw = cleaned = "";
      if (!consumed) status = "No profile update for this recording";
    }
    signal.addEventListener("abort", release, { once: true });
    port.addEventListener("message", receive);
    dependencies.postProcess = beforeCleanup;
    dependencies.commitDraft = commit;
  }

  // T3 sets port.onmessage just after construction. Observe its PCM before streaming
  // can transfer the buffer. Do not request a mic or change T3's message handler.
  window.AudioWorkletNode = new Proxy(window.AudioWorkletNode, {
    construct(target, args, newTarget) {
      const node = Reflect.construct(target, args, newTarget);
      if (args[1] !== "t3-pcm-capture" || args[2]?.processorOptions?.meterOnly) return node;
      try {
        const found = preparingSession();
        if (found) attach(node, found.session, found.target);
        else status = "No matching chat draft. Dictation is unchanged";
      } catch { status = "Could not connect to this T3 version. Dictation is unchanged"; }
      return node;
    }
  });

  function voiceList(section, classes, voices, pending, update) {
    if (!voices) return;
    const info = document.createElement("p");
    info.className = classes.rowDesc;
    info.textContent = "Tell speakers apart " + (voices.on ? "on" : "off") + ". Compares voiceprints on this computer " +
      "and tells the model who said what. Voiceprints and audio are not sent." +
      (voices.available ? "" : " Turning it on downloads about 150 MB once.") +
      (voices.problem ? " " + voices.problem : "");
    const list = document.createElement("div");
    list.className = "flex flex-wrap items-center gap-2";
    section.append(info, list);
    function button(title, click, parent = list) {
      const b = document.createElement("button");
      b.type = "button";
      b.className = classes.button;
      b.textContent = title;
      b.disabled = pending;
      b.addEventListener("click", click);
      parent.append(b);
    }
    button(voices.on ? "Stop telling speakers apart" : "Tell speakers apart",
      () => update({ action: "voices", on: !voices.on }));
    for (const voice of voices.voices) {
      const item = document.createElement("div");
      item.className = list.className;
      const name = document.createElement("input");
      name.type = "text";
      name.maxLength = 32;
      name.value = voice.name || "";
      name.placeholder = "Voice " + voice.id;
      name.disabled = pending;
      name.setAttribute("aria-label", "Name for voice " + voice.id);
      name.style.cssText = "width:9rem;padding:2px 8px;border:1px solid var(--border);border-radius:6px;" +
        "background:transparent;color:inherit;font:inherit;font-size:13px";
      name.addEventListener("change", () => update({ action: "voice.name", voice: voice.id, name: name.value }));
      const about = document.createElement("span");
      about.className = classes.rowDesc;
      about.textContent = "Voice " + voice.id + (voice.usual ? ", the usual voice" : "") + ". " + voice.takes +
        (voice.takes === 1 ? " take, " : " takes, ") + voice.minutes + " min";
      item.append(name, about);
      button("Forget", () => update({ action: "voice.forget", voice: voice.id }), item);
      section.append(item);
    }
    if (voices.undo) button("Undo last speaker lesson", () => update({ action: "voice.undo" }));
    if (voices.last) {
      const said = voices.voices.find(v => v.id === voices.last.voice);
      const ask = document.createElement("div");
      ask.className = list.className;
      const text = document.createElement("span");
      text.className = classes.rowDesc;
      text.textContent = "Last recording at " + voices.last.at + ", " + voices.last.seconds + " s of speech. " +
        (said ? "Heard as " + (said.name || "voice " + said.id) + ". " : "Speaker unclear. ") +
        "If only one person spoke, select them to replace their voiceprint for this microphone.";
      ask.append(text);
      const teach = voice => update({ action: "voice.was", voice, stamp: voices.last.stamp });
      for (const voice of voices.voices)
        button(voice.name || "Voice " + voice.id, () => teach(voice.id), ask);
      button("New voice", () => teach("new"), ask);
      section.append(ask);
    }
  }

  function settings(row, classes) {
    const section = document.createElement("div");
    section.className = "mt-2 space-y-2";
    row.append(section);
    let archive, pending = false, confirming = false;
    async function update(request, saved) {
      if (pending) return;
      pending = true;
      if (request.action === "train") status = "Training locally on the GPU";
      if (request.action === "voices" && request.on) status = "Setting up speakers. The first time can take a few minutes";
      draw(confirming);
      try {
        if (!saved || await saved) archive = await helper.control(request);
        if (request.action === "label") status = request.label ? "Last dictation labelled" : "Label removed";
        if (request.action === "voices") status = archive.voices.on ? "Speakers on" : "Speakers off";
        if (request.action === "voice.was") status = "Voice corrected";
        if (request.action === "voice.undo") status = "Speaker lesson undone";
        if (request.action === "erase") { lastNote = ""; status = "Archive erased"; }
        if (request.action === "train") {
          const check = archive.report;
          status = (check.activated ? "Classifier active" : "Classifier withheld") + ". " +
            check.correct + "/" + check.held + " correct on later recordings, " +
            check.abstained + " uncertain, " + check.false_cues + " incorrect delivery cues";
        }
      } catch { status = request.action === "train" ? "GPU training unavailable" : "Could not update the local archive"; }
      pending = false;
      draw(confirming);
    }
    function draw(confirm = false) {
      confirming = confirm;
      const rows = history();
      const last = rows.length && JSON.stringify(rows) === latest ? rows.at(-1) : null;
      const info = document.createElement("p");
      info.className = classes.rowDesc;
      info.setAttribute("role", "status");
      const key = rows.at(-1)?.inputKey;
      const same = key ? rows.filter(r => r.inputKey === key && r.source?.device === device) : [];
      const counts = analysis.labels.map(l => same.filter(r => r.label === l).length);
      info.textContent = status + ". " + (same.length >= 6 ? "Microphone baseline active" :
        same.length + "/6 samples for this input") + ".";
      const actions = document.createElement("div");
      actions.className = "flex flex-wrap items-center gap-2";
      section.replaceChildren(info, actions);
      if (lastNote) {
        const detail = document.createElement("p");
        detail.className = classes.rowDesc;
        detail.textContent = lastNote.slice(1, -1);
        section.append(detail);
      }
      function button(title, click, pressed, group = actions) {
        const b = document.createElement("button");
        b.type = "button";
        b.className = classes.button;
        b.textContent = title;
        if (pressed !== undefined) b.setAttribute("aria-pressed", String(pressed));
        b.addEventListener("click", click);
        b.disabled = pending;
        group.append(b);
      }
      if (last && !confirm) {
        info.textContent += " Label the last dictation here. Select again to undo. Matching needs 6 neutral examples and 6 examples of another label.";
        analysis.labels.forEach((label, i) => {
          const chosen = last.label === label;
          button((chosen ? "✓ " : "") + label + " · " + counts[i], () => {
            if (JSON.stringify(history()) !== latest) return draw();
            last.label = chosen ? null : label;
            if (save(rows)) {
              latest = JSON.stringify(rows);
              if (last.id && helper) update({ action: "label", id: last.id, label: last.label }, latestSaved);
            }
            draw();
          }, chosen);
        });
      }
      if (confirm === "profile") {
        button("Erase measurements and labels", () => {
          try {
            localStorage.removeItem(aliasesKey);
            localStorage.removeItem(KEY);
            latest = null;
            lastNote = "";
            status = "Profile erased";
          } catch { status = "Could not erase this browser profile"; }
          draw();
        });
        button("Cancel", () => draw());
      } else if (!confirm && (rows.length || aliases().length)) button("Reset profile", () => draw("profile"));
      if (!archive || confirm === "profile") return;
      const storage = document.createElement("p");
      storage.className = classes.rowDesc;
      storage.textContent = "Local archive " + (archive.saving ? "on" : "off") + ". " +
        archive.count + (archive.count === 1 ? " recording, " : " recordings, ") + archive.tagged + " labelled, " +
        (archive.size / 1048576).toFixed(1) + " of 512 MiB. " +
        (archive.model && !archive.report ? "Trained classifier active. " : "") +
        "Save recordings covers desktop and phone relay audio and dictated text on this computer. " +
        (archive.saving ? "Desktop keeps both text versions. The relay saves accepted uploads, even before Send. Oldest recordings expire first." :
          "New recordings are not saved. Existing recordings stay here until erased.");
      const controls = document.createElement("div");
      controls.className = actions.className;
      section.append(storage, controls);
      if (confirm === "archive") {
        button("Erase recordings, texts, voiceprints and trained model", () => {
          confirming = false;
          update({ action: "erase" });
        }, undefined, controls);
        button("Cancel", () => draw(), undefined, controls);
      } else {
        button(archive.saving ? "Stop saving" : "Save recordings", () =>
          update({ action: "saving", on: !archive.saving }), archive.saving, controls);
        if (archive.available) button(archive.timing ? "Disable word timing" : "Enable word timing", () =>
          update({ action: "timing", on: !archive.timing }), archive.timing, controls);
        if (archive.canTrain) button("Train on GPU", () => update({ action: "train" }), undefined, controls);
        if (archive.count || archive.voices?.voices.length || archive.voices?.last)
          button("Erase archive", () => draw("archive"), undefined, controls);
        voiceList(section, classes, archive.voices, pending, update);
      }
    }
    draw();
    if (helper) update({ action: "status" });
  }
  window.__T3_VOICE_CUES__ = { settings, status: () => status };
  if (helper) voiceButtons();
})();
