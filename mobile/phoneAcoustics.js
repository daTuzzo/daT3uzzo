// The worker and the composer use the same analyzer as desktop.
function analyzer() {
  "worklet";
  /* @include yin.js */
  /* @include prosody.js */
  return voiceAnalysis(yinInto);
}

/** @param {Uint8Array} bytes */
export function measure(bytes) {
  "worklet";
  const stream = analyzer().recording();
  const data = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const chunk = new Float32Array(4096);
  for (let start = 0; start < bytes.length; start += 2 * chunk.length) {
    const count = Math.min(chunk.length, (bytes.length - start) / 2);
    for (let i = 0; i < count; i++) chunk[i] = data.getInt16(start + 2 * i, true) / 32768;
    stream.push(chunk.subarray(0, count));
  }
  return stream.finish(0);
}

const analysis = analyzer();

/** @param {Array<{point: number[], detail: object}>} rows */
export function summarize(result, transcript, rows) {
  result.words = analysis.countWords(transcript);
  const rate = analysis.pace(result.words, result.duration);
  result.wpm = result.point[4] = rate;
  const { note, usable } = analysis.describe(result, rows);
  return { note, sample: usable ? { point: result.point, detail: result.detail } : null };
}
