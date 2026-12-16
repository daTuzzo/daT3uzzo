// One prepared transcriber per native take, retained by T3 for a retry. Leave the
// controller in charge of streaming, transcript cleanup, Voice cues and the draft.
const recordingMicTakes = new WeakMap();
const recordingMicTimelineKey = Symbol.for("daT3uzzo.recordingTimeline");
function splitRecordingMic(session, pcm) {
  try {
    if (!session?.key?.grantId || session.disposed || !session.ownerKey) return;
    const take = session.controller?.transcription;
    // T3 marks the take transcribing before asking the worklet to flush its final packet.
    const phase = session.state?.phase;
    if (phase !== "recording" && !(phase === "transcribing" && take?.[recordingMicTimelineKey])) return;
    const signal = session.controller?.transcriptionAbortController?.signal;
    if (typeof signal?.throwIfAborted !== "function" || signal.aborted || !take || take.streaming || take.start ||
        typeof take.transcribe !== "function") return;
    if (!recordingMicTakes.has(take)) {
      recordingMicTakes.set(take, prepareRecordingMic(session, take, signal));
    }
    if (pcm instanceof Float32Array) recordingMicTakes.get(take)?.(pcm);
  } catch { /* Leave unfamiliar voice controllers alone. */ }
}

function prepareRecordingMic(session, take, captureSignal, cappedStream) {
  const { controller, ownerKey, key } = session;
  const grant = key.grantId;
  const transcribe = take.transcribe.bind(take);
  const limit = 300 * 16000 * Float32Array.BYTES_PER_ELEMENT;
  const type = "application/octet-stream";
  const completed = [];
  let pending = Promise.resolve(), failed = false, recordingUri;
  let chunks = [], bytes = 0, submitted = 0;

  function check(signal) {
    signal.throwIfAborted();
    if (session.disposed || session.ownerKey !== ownerKey || session.key !== key ||
        key.grantId !== grant || controller.transcription !== take ||
        controller.transcriptionAbortController?.signal !== signal)
      throw new DOMException("Voice destination changed", "AbortError");
  }
  async function submit(blob, options) {
    check(options.signal);
    const url = URL.createObjectURL(blob);
    try {
      const text = (await transcribe(url, options)).trim();
      check(options.signal);
      completed.push(text);
      submitted += blob.size;
      return text;
    } finally { URL.revokeObjectURL(url); }
  }

  const timeline = !cappedStream && take[recordingMicTimelineKey];
  if (typeof timeline?.split === "function" && typeof timeline.record === "function") {
    // A local stream can become ready after the first packet. Submit early only
    // when the destination or the recorder guarantees batch transcription.
    const early = key.cloudProvider || key.prepared === null || timeline.batch === true;
    const remaining = [];
    let flushed = false;
    async function sendNext(options) {
      const segment = remaining[0];
      // T3's local recognizer accepts one request at a time across both tracks.
      const send = () => submit(new Blob([segment.pcm], { type }), options);
      const text = await (timeline.run ? timeline.run(send) : send());
      remaining.shift();
      if (text) {
        try { timeline.record(segment, text); } catch { /* Keep the native transcript. */ }
      }
    }
    function collect(pcm, final = false) {
      if (flushed) return;
      for (const segment of timeline.split(pcm, final)) {
        remaining.push(segment);
        if (early && !final && !failed) {
          pending = pending.then(() => sendNext({ signal: captureSignal }));
          pending.catch(() => { failed = true; });
        }
      }
      flushed = final;
    }
    async function finishVideo(uri, options) {
      check(options.signal);
      if (take.streaming || (recordingUri && recordingUri !== uri)) return transcribe(uri, options);
      recordingUri = uri;
      collect(new Float32Array(), true);
      const live = pending;
      pending = null;
      await live;
      check(options.signal);
      // Silence was omitted by split, so retry by segment, never by audio length.
      while (remaining.length) await sendNext(options);
      return completed.filter(Boolean).join(" ");
    }
    if (Reflect.set(take, "transcribe", finishVideo) && take.transcribe === finishVideo) return collect;
    return;
  }

  async function finish(uri, options) {
    const { signal } = options;
    check(signal);
    if (recordingUri && recordingUri !== uri) return transcribe(uri, options);
    recordingUri = uri;
    chunks = [];
    // Surface a failed live request to T3 once. Its explicit retry resumes at
    // the first unfinished batch, with a new signal and the original audio.
    const live = pending;
    pending = null;
    await live;
    check(signal);
    if (typeof uri !== "string" || !uri.startsWith("blob:")) return transcribe(uri, options);
    const response = await fetch(uri, { signal });
    let whole;
    if (response.headers.has("content-length")) await response.body?.cancel();
    else whole = await response.blob();
    const size = whole?.size ?? Number(response.headers.get("content-length"));
    check(signal);
    if (!response.ok || !Number.isSafeInteger(size) || size < submitted)
      throw new Error("Incomplete microphone audio");
    if (!completed.length && (size <= limit || response.headers.get("content-type") !== type)) {
      return transcribe(uri, options);
    }
    // Stop can flush one last worklet packet. Read only the outstanding ranges
    // from T3's Blob to avoid copying the full recording back into memory.
    for (let at = submitted; at < size; at += limit) {
      const end = Math.min(at + limit, size);
      let batch;
      if (!whole) {
        const part = await fetch(uri, { signal, headers: { Range: "bytes=" + at + "-" + (end - 1) } });
        if (!part.ok) throw new Error("Incomplete microphone audio");
        if (part.status === 206) {
          batch = await part.blob();
          // Some Blob handlers drop the inclusive end byte. Recover locally
          // from the original once, without resending completed batches.
          if (batch.size !== end - at) {
            const original = await fetch(uri, { signal });
            if (!original.ok) throw new Error("Incomplete microphone audio");
            whole = await original.blob();
          }
        } else whole = await part.blob(); // Older browsers ignore ranges on local URLs.
        if (whole && whole.size !== size) throw new Error("Incomplete microphone audio");
      }
      if (whole) batch = whole.slice(at, end, type);
      if (batch.size !== end - at) throw new Error("Incomplete microphone audio");
      await submit(batch, options);
    }
    return completed.filter(Boolean).join(" ");
  }

  if (cappedStream) {
    // The older server rejects a stream above five minutes. Its feed ignores
    // later packets once finish starts. Batch only those later packets.
    const close = cappedStream.finish.bind(cappedStream);
    async function finishStream(options) {
      await pending;
      check(options.signal);
      if (bytes) await submit(new Blob(chunks, { type }), options);
      chunks = [];
      bytes = 0;
      return completed.filter(Boolean).join(" ");
    }
    if (!Reflect.set(cappedStream, "finish", finishStream)) return;
    pending = close({ signal: captureSignal }).then(text => completed.push(text.trim()));
    pending.catch(() => { failed = true; });
  } else {
    if (!Reflect.set(take, "transcribe", finish) || take.transcribe !== finish) return;
    // Only these destinations are always batch. Local streaming can become
    // available asynchronously, so never send its audio speculatively.
    if (!key.cloudProvider && key.prepared !== null) return;
  }
  return pcm => {
    if (!pending || failed || captureSignal.aborted) return;
    const data = new Uint8Array(pcm.buffer, pcm.byteOffset, pcm.byteLength);
    for (let at = 0; at < data.length;) {
      const n = Math.min(data.length - at, limit - bytes);
      chunks.push(data.subarray(at, at + n));
      bytes += n;
      at += n;
      if (bytes < limit) continue;
      const batch = new Blob(chunks, { type });
      chunks = [];
      bytes = 0;
      pending = pending.then(() => submit(batch, { signal: captureSignal }));
      pending.catch(() => { failed = true; });
    }
  };
}

if (typeof window === "undefined" && typeof module === "object") module.exports = splitRecordingMic;
