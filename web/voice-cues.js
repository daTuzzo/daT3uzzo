// @mod-label Voice cues
// @mod-desc Include acoustic measurements with dictated chat messages for the model. Hover to inspect them. Recording storage and labels are optional.
(() => {
  "use strict";
  if (typeof voiceAnalysis !== "function" || typeof yinInto !== "function" ||
      !window.AudioWorkletNode || window.__T3_VOICE_CUES__) return;
  const analysis = voiceAnalysis(yinInto);
  const helper = typeof voiceHelper === "function" ? voiceHelper() : null;
  const deliver = typeof voiceDelivery === "function" ? voiceDelivery() : null;
  if (deliver && document.head) {
    const style = document.createElement("style");
    style.textContent = '.user-message-markdown [data-markdown-copy*="](t3-context://v1/voice-cues/"]{display:none!important}';
    document.head.append(style);
  }
  const KEY = "dat3uzzo:voice-cues:v1";
  let latest = null, latestSaved, lastNote = "";
  let status = "Ready for chat dictation";

  async function publish(owner, text, note) {
    const bytes = new TextEncoder().encode(text.trim().replace(/\r\n?/g, "\n"));
    const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
    const digest = Array.from(hash, n => n.toString(16).padStart(2, "0")).join("");
    const thread = owner.includes(":") ? owner.slice(owner.indexOf(":") + 1) : null;
    await helper.control({ action: "context.put", digest, thread, note });
  }

  if (helper) {
    let active, timer, tip, revision = 0;
    const hide = () => {
      revision++;
      clearTimeout(timer);
      tip?.remove();
      active = tip = null;
    };
    function inspect(event) {
      const body = event.target.closest?.(".user-message-markdown");
      const row = body?.closest('[data-message-role="user"][data-message-id]');
      if (!row || body === active || event.target.closest("a,button,input,textarea")) return;
      hide();
      active = body;
      const current = revision;
      const message = row.dataset.messageId;
      timer = setTimeout(async () => {
        try {
          const { note } = await helper.control({ action: "context.lookup", message });
          if (!note || current !== revision || !body.isConnected || row.dataset.messageId !== message) return;
          tip = document.createElement("div");
          tip.setAttribute("role", "tooltip");
          tip.style.cssText = "position:fixed;z-index:2147483646;pointer-events:none;box-sizing:border-box;max-width:min(380px,95vw);" +
            "padding:10px 12px;border-radius:10px;color:var(--popover-foreground,#fafafa);" +
            "background:var(--popover,#242426);border:1px solid var(--border,#46464a);" +
            "box-shadow:0 4px 18px #0002;font:13px/1.5 system-ui;overflow-wrap:anywhere";
          const [name, ...cues] = note.slice(1, -1).split(" · ");
          const heading = document.createElement("strong");
          heading.textContent = name;
          tip.append(heading);
          for (const cue of cues) {
            const line = document.createElement("div");
            line.textContent = cue.charAt(0).toUpperCase() + cue.slice(1);
            tip.append(line);
          }
          document.body.append(tip);
          const box = body.getBoundingClientRect();
          const x = event.clientX || box.right;
          const y = event.clientY || box.top;
          tip.style.left = Math.max(6, Math.min(innerWidth - tip.offsetWidth - 6, x - tip.offsetWidth / 2)) + "px";
          tip.style.top = Math.max(6, y > tip.offsetHeight + 20 ? y - tip.offsetHeight - 14 :
            Math.min(innerHeight - tip.offsetHeight - 6, y + 18)) + "px";
        } catch { /* the helper is optional */ }
      }, 350);
    }
    for (const name of ["pointerover", "focusin"]) document.addEventListener(name, inspect);
    for (const name of ["pointerout", "focusout"]) document.addEventListener(name, event => {
      if (active && !active.contains(event.relatedTarget)) hide();
    });
    for (const name of ["scroll", "pointerdown", "keydown"]) document.addEventListener(name, hide, true);
    window.addEventListener("blur", hide);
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

  // T3 shares one voice session across editors. Only the chat form's own committed
  // useEnvironmentSpeechInput ref may claim its preparing session. Unknown layouts skip cues.
  function preparingChat() {
    for (const form of document.querySelectorAll('form[data-chat-composer-form="true"]')) {
      const key = Object.keys(form).find(k => k.startsWith("__reactFiber$"));
      let fiber = form[key];
      for (let depth = 0; fiber && depth < 40; depth++, fiber = fiber.return) {
        for (let hook = fiber.memoizedState; hook; hook = hook.next) {
          const ref = hook.memoizedState?.current;
          const session = ref?.session, input = ref?.input;
          if (!input?.persistentDraft || !session || input.ownerKey !== session.ownerKey ||
              typeof input.ownerKey !== "string" || input.ownerKey.includes(":question-") ||
              session.state?.phase !== "preparing" || session.disposed) continue;
          const controller = session.controller;
          if (controller?.currentState?.phase === "preparing" && controller.transcriptionAbortController &&
              typeof controller.dependencies?.commitDraft === "function" &&
              typeof controller.dependencies.postProcess === "function") return session;
        }
      }
    }
    return null;
  }

  function attach(port, session) {
    const { controller, ownerKey } = session;
    const { dependencies, operationToken } = controller;
    const { postProcess, commitDraft } = dependencies;
    const { signal } = controller.transcriptionAbortController;
    if (signal.aborted) return;
    const stream = analysis.recording();
    let local, raw = "", cleaned = "";
    try { local = helper?.capture(message => { status = message; }); } catch { /* browser only */ }
    let words = 0, stopped = false, consumed = false, endedAt;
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
          words = analysis.countWords(raw);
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
      let note = "", point = null, rows, result, estimates, limited = false, accepted = false;
      try {
        if (!consumed && stopped && current() && text.trim() && !/^\s*[!/]/.test(text) &&
            !/^[!/]/.test(raw) && !/^[!/]/.test(cleaned)) {
          consumed = true;
          // Only the dictated portion may enter the archive. Match the whole draft by digest.
          accepted = Boolean(raw && cleaned && text.slice(0, selection.start).trimEnd().endsWith(cleaned));
          result = stream.finish(words, endedAt);
          if (result) {
            rows = history();
            const summary = analysis.describe(result, rows, accepted ? { ...local?.context, raw, cleaned } : {});
            note = summary.note;
            estimates = summary.measurements;
            limited = summary.limited;
            if (summary.usable) point = result.point;
          }
        }
      } catch { /* leave T3's commit intact */ }
      if (accepted && note) deliver?.(ownerKey, text, note, estimates);
      const value = commitDraft.call(this, text, selection);
      lastNote = note;
      if (note && helper) publish(ownerKey, text, note).catch(() => {});
      try {
        if (accepted && local) local.commit({
          raw, cleaned, measurements: result ? { ...result, limited } : null,
          vector: point ? analysis.features(result) : null
        });
      } catch { /* keep the committed draft */ }
      status = limited ? "Recording quality uncertain. Profile unchanged" :
        !note ? "No reliable cues for the last dictation" :
        point ? "Last dictation measured" : "More speech needed for calibration";
      if (point) {
        rows.push({ point, detail: result.detail, label: null, id: accepted ? local?.id : undefined });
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
        const session = preparingChat();
        if (session) attach(node.port, session);
        else status = "No matching chat draft. Dictation is unchanged";
      } catch { status = "Could not connect to this T3 version. Dictation is unchanged"; }
      return node;
    }
  });

  function settings(row, classes) {
    const section = document.createElement("div");
    section.className = "mt-2 space-y-2";
    row.append(section);
    let archive, pending = false, confirming = false;
    async function update(request, saved) {
      if (pending) return;
      pending = true;
      if (request.action === "train") status = "Training locally on the GPU";
      draw(confirming);
      try {
        if (!saved || await saved) archive = await helper.control(request);
        if (request.action === "label") status = request.label ? "Last dictation labelled" : "Label removed";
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
      const counts = analysis.labels.map(l => rows.filter(r => r.label === l).length);
      info.textContent = status + ". " + (rows.length >= 6 ? "Personal baseline active" :
        rows.length + "/6 samples for your baseline") + ".";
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
            localStorage.removeItem(KEY);
            latest = null;
            lastNote = "";
            status = "Profile erased";
          } catch { status = "Could not erase this browser profile"; }
          draw();
        });
        button("Cancel", () => draw());
      } else if (rows.length && !confirm) button("Reset profile", () => draw("profile"));
      if (!archive || confirm === "profile") return;
      const storage = document.createElement("p");
      storage.className = classes.rowDesc;
      storage.textContent = "Local archive " + (archive.saving ? "on" : "off") + ". " +
        archive.count + (archive.count === 1 ? " recording, " : " recordings, ") + archive.tagged + " labelled, " +
        (archive.size / 1048576).toFixed(1) + " of 512 MiB. " +
        (archive.model && !archive.report ? "Trained classifier active. " : "") +
        (archive.saving ? "Saves audio and dictated text before and after cleanup. Oldest recordings expire first." :
          "New recordings are not saved. Existing recordings stay here until erased.");
      const controls = document.createElement("div");
      controls.className = actions.className;
      section.append(storage, controls);
      if (confirm === "archive") {
        button("Erase recordings, texts and trained model", () => {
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
        if (archive.count) button("Erase archive", () => draw("archive"), undefined, controls);
      }
    }
    draw();
    if (helper) update({ action: "status" });
  }
  window.__T3_VOICE_CUES__ = { settings, status: () => status };
})();
