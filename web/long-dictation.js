// @mod-label Long dictation
// @mod-desc Split long batch dictation into five-minute requests to your T3 Voice destination. Completed batches may be sent before you stop.

(() => {
  "use strict";
  if (!window.AudioWorkletNode || window.__T3_LONG_DICTATION__) return;
  window.__T3_LONG_DICTATION__ = true;

  // T3 shares one session across its editors. Observe only its own active capture,
  // before the native streaming handler can transfer a worklet buffer.
  function preparing() {
    for (const element of document.querySelectorAll(
      'form[data-chat-composer-form="true"], [contenteditable="true"], textarea, input:focus')) {
      const key = Object.keys(element).find(k => k.startsWith("__reactFiber$"));
      let fiber = element[key];
      for (let depth = 0; fiber && depth < 40; depth++, fiber = fiber.return) {
        for (let hook = fiber.memoizedState; hook; hook = hook.next) {
          const ref = hook.memoizedState?.current;
          const session = ref?.session;
          if (ref?.input && session?.state?.phase === "preparing" && !session.disposed &&
              session.ownerKey && session.controller?.transcriptionAbortController) return session;
        }
      }
    }
  }

  // Stable T3 starts a duration timer in record({ forDuration }) and its
  // processor independently stops at 4,800,000 samples. Newer clients call
  // record() and need neither workaround. Only touch this take's context.
  function extendStable(session, signal, node, args) {
    const recorder = session.controller.dependencies?.recorder;
    const record = recorder?.record, context = args[0], create = context?.createMediaStreamSource;
    if (record?.length !== 1 || typeof create !== "function" || !session.key?.grantId ||
        typeof signal?.throwIfAborted !== "function") return;
    let source, receiveMessage;
    // Install before T3 assigns port.onmessage so a handled limit never stops
    // the controller. An unsupported take still sees its normal limit event.
    const observe = event => receiveMessage?.(event);
    node.port.addEventListener("message", observe, { signal });
    function restore() {
      if (recorder.record === start) recorder.record = record;
      if (context.createMediaStreamSource === captureSource) context.createMediaStreamSource = create;
    }
    function captureSource(media) {
      context.createMediaStreamSource = create;
      source = create.call(context, media);
      return source;
    }
    function start(options) {
      restore();
      const take = session.controller.transcription;
      if (options?.forDuration !== 300 || !source || signal.aborted ||
          session.controller.transcriptionAbortController?.signal !== signal ||
          typeof take?.transcribe !== "function") return record.call(recorder, options);
      const port = node.port, send = port.postMessage;
      let active = node, next, tail, stopping = false, samples = 0;
      function release(worklet) {
        if (!worklet) return;
        try { source.disconnect(worklet); } catch { /* the context may already be closed */ }
        worklet.disconnect();
        if (worklet !== node) worklet.port.close();
      }
      function close() {
        if (port.postMessage === route) port.postMessage = send;
        port.removeEventListener("message", observe);
        signal.removeEventListener("abort", close);
        release(next);
        if (active !== node) release(active);
      }
      function route(data, ...rest) {
        if (data === "stop") {
          stopping = true;
          if (active !== node) return active.port.postMessage("stop");
        }
        return send.call(port, data, ...rest);
      }
      function receive(event) {
        const { data } = event;
        if (data === "stopped") return close();
        if (data === "limit") {
          if (stopping || !next || signal.aborted) return;
          if (!tail && take.streaming) {
            tail = prepareRecordingMic(session, take, signal, take.streaming);
            if (!tail) return;
          }
          next.port.postMessage("start");
          event.stopImmediatePropagation();
          release(active);
          active = next;
          next = null;
          samples = 0;
          return;
        }
        if (!(data instanceof Float32Array)) return;
        tail?.(data);
        samples += data.length;
        if (stopping || next || samples < 295 * 16000) return;
        // Keep T3's input, resampling code, recorder port and all listeners.
        // Construct directly so the replacement cannot install a second tap.
        let successor;
        try {
          successor = new node.constructor(...args);
          successor.onprocessorerror = node.onprocessorerror;
          successor.port.onmessage = ({ data }) => {
            if (active === successor && !signal.aborted)
              port.dispatchEvent(new MessageEvent("message", { data }));
          };
          source.connect(successor);
          successor.connect(context.destination);
          next = successor;
        } catch {
          stopping = true; // Let T3 finish at its native limit if setup fails.
          release(successor);
        }
      }
      port.postMessage = route;
      receiveMessage = receive;
      signal.addEventListener("abort", close, { once: true });
      // This is the start message from the old recorder, without its timer.
      port.postMessage("start");
    }
    signal.addEventListener("abort", restore, { once: true });
    context.createMediaStreamSource = captureSource;
    recorder.record = start;
  }

  window.AudioWorkletNode = new Proxy(window.AudioWorkletNode, {
    construct(target, args, newTarget) {
      const node = Reflect.construct(target, args, newTarget);
      if (args[1] !== "t3-pcm-capture" || args[2]?.processorOptions?.meterOnly) return node;
      try {
        const session = preparing();
        if (!session) return node;
        const { signal } = session.controller.transcriptionAbortController;
        const receive = ({ data }) => {
          if (data === "stopped") node.port.removeEventListener("message", receive);
          else if (data instanceof Float32Array && !signal.aborted &&
              session.controller.transcriptionAbortController?.signal === signal) splitRecordingMic(session, data);
        };
        node.port.addEventListener("message", receive, { signal });
        extendStable(session, signal, node, args);
      } catch { /* Leave T3 in charge if its voice internals change. */ }
      return node;
    }
  });
})();
