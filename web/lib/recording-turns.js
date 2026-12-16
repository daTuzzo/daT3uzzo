// One splitter per 16 kHz mono source. Keep time in samples, including discarded silence.
function recordingTurns() {
  "use strict";
  const rate = 16000, frame = 320, pad = 6 * frame;
  const buffer = new Float32Array(25 * rate);
  const cut = buffer.length - rate;
  let total = 0, used = 0, loud = 0, first = 0, last = 0, count = 0, energy = 0;
  let beforeCut = 0, afterCut = 0;

  return function split(pcm, final = false) {
    const turns = [];
    function emit(length, keep) {
      // Reject isolated clicks, but retain short spoken replies.
      if (loud >= 3 * frame) {
        const start = total - used;
        const speechEnd = keep === rate ? beforeCut : last;
        turns.push({ start: start / rate, end: (start + length) / rate,
          speechStart: (start + first) / rate, speechEnd: (start + Math.min(length, speechEnd)) / rate,
          pcm: buffer.slice(0, length) });
      }
      if (keep) buffer.copyWithin(0, used - keep, used);
      first = keep === rate ? afterCut - cut : 0;
      last = Math.max(0, last - (used - keep));
      loud = Math.min(loud, last);
      used = keep;
    }

    function measure() {
      // 20 ms RMS windows with a -48 dBFS gate. Keep 120 ms of actual audio
      // on either side so quiet consonants survive the pause detector.
      if (energy >= count * .004 ** 2) {
        if (!last) first = used - count;
        // A brief silence can straddle the cut. Timestamp activity on each side separately.
        if (used > cut && last <= cut) {
          beforeCut = last;
          afterCut = used - count;
        }
        loud += count;
        last = used;
      }
      energy = count = 0;
      if (!last) {
        if (used > pad) {
          buffer.copyWithin(0, used - pad, used);
          used = pad;
        }
      } else if (used - last >= (used >= 20 * rate ? 16 : 30) * frame) {
        // Prefer a 600 ms pause. After 20 s take a shorter breath before a forced cut.
        emit(last + pad, pad);
      } else if (used === buffer.length) {
        // Carry one second into the next request instead of a tiny final fragment.
        emit(cut, rate);
      }
    }

    for (let i = 0; i < pcm.length; i++) {
      const sample = pcm[i];
      buffer[used++] = sample;
      total++;
      energy += sample * sample;
      if (++count === frame) measure();
    }
    if (final) {
      if (count) measure();
      emit(Math.min(used, last + pad), 0);
    }
    return turns;
  };
}

if (typeof window === "undefined" && typeof module === "object") module.exports = recordingTurns;
