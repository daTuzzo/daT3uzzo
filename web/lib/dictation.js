// Optional loopback path. Dictation never waits for the recognizer or the archive.
function voiceHelper() {
  "use strict";
  const config = window.__DAT3UZZO__;
  if (!config?.token || !window.WebSocket || !window.crypto?.getRandomValues ||
      !Number.isInteger(config.port) || !/^(?:t3code(?:-dev)?:\/\/app|https?:\/\/(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?)$/.test(location.href.split("/").slice(0, 3).join("/")))
    return null;

  function open(request, receive, failed) {
    const socket = new WebSocket("ws://127.0.0.1:" + config.port + "/dictation");
    let ready = false;
    const timeout = setTimeout(() => socket.close(), request.action === "train" ? 125000 :
      request.action === "voices" && request.on ? 1500000 : 5000);
    socket.onopen = () => {
      socket.send(config.token);
      socket.send(JSON.stringify(request));
    };
    socket.onmessage = event => {
      clearTimeout(timeout);
      ready = true;
      try { receive(JSON.parse(event.data)); } catch { socket.close(); failed(); }
    };
    socket.onclose = () => {
      clearTimeout(timeout);
      if (!ready || request.action === "capture") failed();
    };
    return socket;
  }

  function control(request) {
    return new Promise((resolve, reject) => open(request, resolve, reject));
  }

  function capture(report) {
    const id = Array.from(crypto.getRandomValues(new Uint8Array(16)),
      n => n.toString(16).padStart(2, "0")).join("");
    const context = { timings: [] };
    const pending = [];
    let state, bytes = 0, stopped = false, committed = false, complete = false, submitted;
    let resolve, aligned, heard;
    const saved = new Promise(done => { resolve = done; });
    function finish(ok) {
      if (complete) return;
      complete = true;
      pending.length = 0;
      aligned?.([]);
      heard?.(null);
      resolve(ok);
      if (!ok && committed && state?.saving) report("Recording was not saved");
      socket.close();
    }
    function send(data) {
      if (complete) return;
      if (!state) {
        if (bytes > 160000) return finish(false);
        pending.push(data);
      } else if (socket.readyState === 1 && socket.bufferedAmount < 1024 * 1024) {
        socket.send(data);
      } else finish(false);
    }
    const socket = open({ action: "capture" }, msg => {
      if ("saving" in msg) {
        state = msg;
        context.model = msg.model;
        if (!msg.saving && !(msg.timing && msg.available) && !msg.voices) return finish(false);
        for (const data of pending.splice(0)) send(data);
        if (submitted) submit();
      } else if (msg.words) context.timings.push(...msg.words);
      else if (msg.aligned) {
        context.aligned = msg.aligned;
        aligned?.(msg.aligned);
        aligned = null;
      }
      else if ("speakers" in msg) {
        context.speakers = msg.speakers;
        heard?.(msg.speakers);
        heard = null;
      }
      else if (msg.timingError) report("Word timing unavailable");
      else if ("saved" in msg) finish(msg.saved);
    }, () => finish(false));

    function submit() {
      if (!state.saving) {
        if (!aligned && !heard) finish(false);
        return;
      }
      send(JSON.stringify({ action: "commit", id, bytes, ...submitted }));
    }
    return {
      id, context, saved,
      push(data) {
        if (complete || stopped) return;
        const pcm = new Int16Array(data.length);
        for (let i = 0; i < data.length; i++) {
          if (!Number.isFinite(data[i])) return finish(false);
          pcm[i] = Math.max(-32768, Math.min(32767, Math.round(data[i] * 32768)));
        }
        bytes += pcm.byteLength;
        if (bytes > 900 * 32000) return finish(false);
        send(pcm);
      },
      stop() { stopped = true; send("stop"); },
      align(raw, peaks) {
        if (!complete && stopped && state?.align && peaks.length && raw.length <= 60000) {
          context.aligned = [];
          const result = new Promise(done => { aligned = done; });
          send(JSON.stringify({ action: "align", raw, peaks }));
          return result;
        }
      },
      voices(raw, mic) {
        if (!complete && stopped && state?.voices && !heard && raw.length <= 60000) {
          const result = new Promise(done => { heard = done; });
          send(JSON.stringify({ action: "voices", raw, mic }));
          return result;
        }
      },
      commit(data) {
        if (complete || !stopped) return;
        committed = true;
        submitted = data;
        if (state) submit();
      },
      release() { if (!committed) finish(false); }
    };
  }
  return { control, capture };
}
