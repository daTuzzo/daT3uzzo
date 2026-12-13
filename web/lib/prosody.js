// Input matches T3's pcmWorklet: mono Float32 at 16 kHz. No audio leaves the analyzer.
function voiceAnalysis(yinInto) {
  "use strict";
  const HOP = 320;
  const STEP = HOP / 16000;
  const labels = ["Neutral", "Emphatic", "Frustrated", "Sarcastic", "Excited"];
  const quantile = (xs, q = 0.5) => {
    const sorted = xs.slice().sort((a, b) => a - b);
    return sorted[Math.round((sorted.length - 1) * q)];
  };
  const semitones = (a, b) => 12 * Math.log2(a / b);
  const rounded = x => Math.round(x * 10) / 10;
  const time = i => (i * STEP).toFixed(1) + "s";

  // Measure successive cycles inside periodic windows. Frame-to-frame pitch drift
  // also includes intonation and cannot stand in for period jitter.
  const hann = Float64Array.from({ length: HOP * 2 }, (_, i) =>
    0.5 - 0.5 * Math.cos(2 * Math.PI * i / (HOP * 2 - 1)));
  function cycles(x, hz, smooth) {
    const period = 16000 / hz;
    const width = Math.round(period / 4);
    const c1 = 2 * Math.cos(2 * Math.PI / period), c2 = 2 * Math.cos(4 * Math.PI / period);
    let a = 0, b = 0, u = 0, v = 0, sum = 0;
    for (let i = 0; i < x.length; i++) {
      sum += x[i] - (i >= width ? x[i - width] : 0);
      smooth[i] = sum;
      const sample = x[i] * hann[i];
      const next = sample + c1 * a - b, second = sample + c2 * u - v;
      b = a; a = next; v = u; u = second;
    }
    // H1 minus H2 is sensitive to vowels and the microphone. Keep it as a proxy.
    const balance = 10 * Math.log10((a*a + b*b - c1*a*b + 1e-10) / (u*u + v*v - c2*u*v + 1e-10));
    let previous = 0, interval = 0, amplitude = 0, jitter = 0, shimmer = 0, pairs = 0;
    for (let start = width, end = width + period; end < x.length - 1;) {
      let peak = Math.ceil(start);
      for (let j = peak + 1; j < end; j++) if (smooth[j] > smooth[peak]) peak = j;
      const left = smooth[peak - 1], top = smooth[peak], right = smooth[peak + 1];
      if (top <= left || top <= right) break;
      const pulse = peak + 0.5 * (left - right) / (left + right - 2*top);
      if (previous) {
        const dt = pulse - previous;
        let min = Infinity, max = -Infinity;
        // Center the positive and negative lobes in one cycle. The smoothed
        // peak lags by half the averaging width.
        const offset = (width - 1) / 2 + dt / 4;
        for (let j = Math.max(0, Math.ceil(previous - offset)); j < pulse - offset; j++) {
          min = Math.min(min, x[j]); max = Math.max(max, x[j]);
        }
        const amp = max - min;
        if (interval && Math.abs(dt - interval) < 0.15 * period &&
            Math.max(amp, amplitude) < 1.6 * Math.min(amp, amplitude)) {
          jitter += 200 * Math.abs(dt - interval) / (dt + interval);
          shimmer += 200 * Math.abs(amp - amplitude) / (amp + amplitude);
          pairs++;
        }
        interval = dt;
        amplitude = amp;
      }
      previous = pulse;
      start = pulse + 0.84 * period;
      end = pulse + 1.16 * period;
    }
    return { balance, pairs, jitter, shimmer };
  }

  function modulation(voiced) {
    // Require a continuous second of voicing and multiple regular cycles after detrending.
    let best = null;
    for (let i = 0; i + 50 <= voiced.length; i += 5) {
      if (voiced[i + 49].i - voiced[i].i !== 49) continue;
      const pitch = voiced.slice(i, i + 50).map(f => semitones(f.hz, voiced[i].hz));
      const mean = pitch.reduce((a, b) => a + b) / 50;
      const slope = pitch.reduce((s, p, k) => s + (k - 24.5) * p, 0) / 10412.5;
      const residual = pitch.map((p, k) => p - mean - slope * (k - 24.5));
      const energy = residual.reduce((s, p) => s + p*p, 0);
      if (energy < 2 || energy > 100) continue;
      for (let hz = 4; hz <= 8; hz += 0.5) {
        let re = 0, im = 0;
        for (let k = 0; k < 50; k++) {
          const angle = 2 * Math.PI * hz * k / 50;
          re += residual[k] * Math.cos(angle); im += residual[k] * Math.sin(angle);
        }
        const fraction = (re*re + im*im) / (25 * energy);
        if (fraction > 0.78 && (!best || fraction > best.fraction))
          best = { hz, fraction, i: voiced[i].i };
      }
    }
    return best;
  }

  function rhythm(frames, floor) {
    const peaks = [];
    const power = frames.map((f, i) => (2 * f.db + (frames[i-1] || f).db + (frames[i+1] || f).db) / 4);
    for (let i = 5; i < frames.length - 5; i++) {
      const level = power[i];
      if (!frames[i].hz || level < floor + 4 || level < power[i-1] || level <= power[i+1]) continue;
      if (level - Math.max(Math.min(...power.slice(i-5, i)), Math.min(...power.slice(i+1, i+6))) < 2) continue;
      if (i - peaks.at(-1) < 6) {
        if (level > power[peaks.at(-1)]) peaks[peaks.length - 1] = i;
      } else peaks.push(i);
    }
    let change = null;
    const intervals = peaks.slice(1).map((p, i) => p - peaks[i]);
    for (let i = 4; i + 4 <= intervals.length; i++) {
      const window = intervals.slice(i-4, i+4);
      if (Math.max(...window) > 28) continue;
      const a = quantile(window.slice(0, 4)), b = quantile(window.slice(4));
      const ratio = Math.max(a/b, b/a);
      if (ratio < 1.55 || ratio <= (change?.ratio || 0)) continue;
      if (window.some((x, j) => Math.abs(x / (j < 4 ? a : b) - 1) > 0.4)) continue;
      change = { i: peaks[i], faster: b < a, ratio };
    }
    return { change, peaks: peaks.length };
  }

  function recording() {
    // Limit analysis to a rolling two-frame scratch buffer and bounded numeric observations.
    const frame = new Float32Array(HOP * 2);
    const smooth = new Float64Array(frame.length);
    const diff = new Float64Array(HOP), norm = new Float64Array(HOP);
    const params = Float64Array.of(16000, 0.25, 65, 500, 0, 0);
    const frames = [];
    let used = 0, clipped = 0, samples = 0, closed = false;

    function clear() {
      closed = true;
      frame.fill(0);
      smooth.fill(0);
      frames.length = 0;
    }
    function push(chunk) {
      if (closed) return;
      if (!(chunk instanceof Float32Array) || samples + chunk.length > 16000 * 900) return clear();
      samples += chunk.length;
      for (let i = 0; i < chunk.length; i++) {
        const sample = chunk[i];
        if (!Number.isFinite(sample)) return clear();
        if (Math.abs(sample) >= 0.995) clipped++;
        frame[used++] = sample;
        if (used < frame.length) continue;
        let sum = 0, sum2 = 0, treble = 0, filtered = 0;
        for (let j = 0; j < used; j++) {
          // Suppress high harmonics that create an early local minimum in the pitch search.
          filtered += frame[j] - (j >= 8 ? frame[j - 8] : 0);
          smooth[j] = filtered;
          sum += frame[j];
          sum2 += frame[j] * frame[j];
          // Second difference attenuates low frequencies. Divide by total power to cancel gain.
          if (j >= 2) treble += (frame[j] - 2 * frame[j - 1] + frame[j - 2]) ** 2;
        }
        const power = Math.max(1e-10, sum2 / used - (sum / used) ** 2);
        const db = 10 * Math.log10(power);
        const brightness = 10 * Math.log10(Math.max(1e-9, treble / used / power));
        const hz = db > -70 && yinInto(smooth, params, diff, norm) ? params[4] : 0;
        const quality = hz ? params[5] : 0;
        const pulse = quality >= 0.85 && frames.length % 2 === 0 ? cycles(frame, hz, smooth) : null;
        frames.push({ db, hz, brightness, i: frames.length, quality, pulse });
        frame.copyWithin(0, HOP);
        used = HOP;
      }
    }
    function finish(words, endedAt) {
      try {
        if (closed || clipped > samples * 0.01) return null;
        const result = summarize(frames, words);
        if (result && Number.isSafeInteger(endedAt)) {
          const start = endedAt - Math.round(samples / 16);
          Object.assign(result.detail, { start, end: endedAt, offset: new Date(start).getTimezoneOffset() });
        }
        return result;
      } finally { clear(); }
    }
    return { push, finish, clear };
  }

  function pace(words, duration) {
    const rate = words >= 4 && duration >= 4 ? Math.round(words * 60 / duration) : 0;
    return rate >= 35 && rate <= 400 ? rate : null;
  }

  function summarize(frames, words) {
    const levels = frames.map(f => f.db);
    const high = quantile(levels, 0.9);
    const low = quantile(levels, 0.1);
    if (!(high > -52) || high - low < 2) return null;
    const floor = Math.max(-70, high - 32, Math.min(low + 7, high - 18));
    const voiced = frames.filter(f => f.hz && f.db > floor);
    if (voiced.length < 20) return null;
    const first = voiced[0].i, last = voiced.at(-1).i;
    const duration = (last - first + 2) * STEP;
    if (duration < 0.85 || voiced.length * STEP < duration * 0.08) return null;

    const gaps = [];
    let start = first;
    for (let i = first; i <= last; i++) {
      if (frames[i].db < floor) continue;
      if ((i - start) * STEP >= 0.4) gaps.push({ i: start, seconds: (i - start) * STEP });
      start = i + 1;
    }
    const quiet = gaps.reduce((sum, gap) => sum + gap.seconds, 0);
    const energy = voiced.map(f => f.db);
    const db = quantile(energy);
    // Weak periodic sounds can move the upper pitch decile by an octave.
    // Use the same confident voiced frames as the cycle measurements.
    const reliable = voiced.filter(f => f.quality >= 0.85 && f.db > db - 8);
    const pitches = reliable.map(f => f.hz);
    const hz = pitches.length >= 20 ? quantile(pitches) : null;
    const span = hz ? semitones(quantile(pitches, 0.9), quantile(pitches, 0.1)) : null;
    const range = quantile(energy, 0.95) - db;
    const active = frames.slice(first, last + 1).filter(f => f.db > floor);
    const brightness = quantile(active.map(f => f.brightness), 0.85);
    // A lasting change of level or bandwidth can have a physical cause. Withhold
    // comparisons and stress cues rather than guessing whether the speaker moved.
    const blocks = [];
    for (let i = first; i <= last; i += 75) {
      const block = frames.slice(i, Math.min(i + 75, last + 1)).filter(f => f.db > floor);
      const periodic = block.filter(f => f.hz && f.quality >= 0.75);
      if (block.length >= 20 && periodic.length >= 7) {
        blocks.push({ level: quantile(block.map(f => f.db), 0.75),
          bright: quantile(periodic.map(f => f.brightness)) });
      }
    }
    // Sibilants and a quiet last word can move a single block by more than 10 dB.
    // Require two blocks on each side of a step to agree on the direction.
    const step = (i, key) => {
      const a = blocks[i-2][key], b = blocks[i-1][key], c = blocks[i][key], d = blocks[i+1][key];
      return Math.max(Math.min(a,b) - Math.max(c,d), Math.min(c,d) - Math.max(a,b));
    };
    const changed = blocks.some((_, i) => i >= 2 && i + 1 < blocks.length &&
      (step(i, "level") >= 10 || step(i, "bright") >= 11));
    // Compare sustained changes. A single loud opening or quiet final word
    // should not disqualify an otherwise consistent microphone position.
    const driftBy = key => Math.abs(blocks[0][key] + blocks[1][key] -
      blocks.at(-1)[key] - blocks.at(-2)[key]) / 2;
    const drift = blocks.length >= 4 && (driftBy("level") >= 11 || driftBy("bright") >= 10);
    const limited = brightness < -20 || changed || drift;

    // Compare adjacent parts of the final voiced phrase. Do not bridge a silence.
    const phrase = gaps.length ? gaps.at(-1).i + Math.round(gaps.at(-1).seconds / STEP) : first;
    const tail = voiced.filter(f => f.i > last - 28 && f.i >= phrase);
    const ending = tail.length >= 10
      ? semitones(quantile(tail.slice(-4).map(f => f.hz)), quantile(tail.slice(0, 5).map(f => f.hz)))
      : null;

    // Sustained voiced peaks only. Isolated clicks and pitch jumps are weak stress evidence.
    const peaks = [];
    for (let i = 0; !limited && i + 4 < voiced.length; i += 2) {
      const group = voiced.slice(i, i + 5);
      if (group[4].i - group[0].i > 6) continue;
      const center = group[2].i;
      const level = quantile(group.map(f => f.db));
      if (level < db + 2) continue;
      const local = voiced.slice(Math.max(0, i - 45), i + 50)
        .filter(f => Math.abs(f.i - center) <= 45 && Math.abs(f.i - center) > 5);
      if (local.length < 10) continue;
      const gain = level - quantile(local.map(f => f.db));
      if (gain < 5) continue;
      const rise = semitones(quantile(group.map(f => f.hz)), quantile(local.map(f => f.hz)));
      if (rise >= 2 && rise < 10) {
        peaks.push({ i: group[2].i, gain, rise });
      }
    }
    peaks.sort((a, b) => b.gain - a.gain);
    const accents = [];
    for (const peak of peaks) {
      if (accents.every(p => Math.abs(p.i - peak.i) * STEP >= 1.5)) accents.push(peak);
      if (accents.length === (duration < 12 ? 1 : 3)) break;
    }
    const wpm = pace(words, duration);
    const point = [hz ? rounded(semitones(hz, 100)) : null, hz ? rounded(span) : null, rounded(range),
      Math.round(100 * quiet / duration), wpm, rounded(brightness)];
    const pulses = reliable.filter(f => f.pulse).map(f => f.pulse);
    const pairs = pulses.reduce((s, p) => s + p.pairs, 0);
    const percent = key => pairs >= 30
      ? Math.round(100 * pulses.reduce((s, p) => s + p[key], 0) / pairs) / 100 : null;
    const beat = rhythm(frames, floor);
    const wobble = modulation(voiced);
    const edge = Math.floor((last - first) / 4);
    const early = reliable.filter(f => f.i < first + edge);
    const late = reliable.filter(f => f.i > last - edge);
    const driftPitch = duration >= 12 && early.length >= 40 && late.length >= 40
      ? rounded(semitones(quantile(late.map(f => f.hz)), quantile(early.map(f => f.hz)))) : null;
    const detail = {
      driftPitch,
      qualityFlags: [brightness < -20 && "low bandwidth", changed && "abrupt change",
        drift && "sustained drift"].filter(Boolean),
      jitter: percent("jitter"), shimmer: percent("shimmer"),
      balance: pulses.length >= 12 ? rounded(quantile(pulses.map(p => p.balance))) : null,
      periodicity: Math.round(100 * quantile(voiced.map(f => f.quality))),
      beats: rounded(beat.peaks / (duration - quiet)), change: beat.change,
      wobble, ending: ending === null ? null : rounded(ending),
      accentRate: rounded(60 * accents.length / duration)
    };
    return { point, duration, first, gaps, accents, hz, wpm, ending, span, limited, detail };
  }

  // Distances are in approximate perceptual units. A match describes resemblance to examples.
  // Reserve the two newest examples of each class for checking false matches before using a tag.
  function features({ point, detail }) {
    if (!detail) return null;
    const values = point.slice(0, 5).concat(detail.jitter, detail.shimmer, detail.balance,
      detail.periodicity, detail.beats, detail.ending ?? 0, detail.accentRate);
    return values.every(Number.isFinite) ? values : null;
  }

  function predict(vector, model) {
    if (!vector || !model || model.mean.length !== vector.length) return null;
    const z = vector.map((x, i) => (x - model.mean[i]) / model.scale[i]);
    if (z.some(x => !Number.isFinite(x) || Math.abs(x) > 4)) return null;
    const scores = model.weights.map((row, i) =>
      row.reduce((sum, w, j) => sum + w * z[j], model.bias[i]));
    const max = Math.max(...scores);
    const label = model.labels[scores.indexOf(max)];
    const confidence = 1 / scores.reduce((s, x) => s + Math.exp(x - max), 0);
    return confidence >= 0.8 && label !== labels[0] && labels.includes(label) ? label : null;
  }

  function match(result, rows) {
    const groups = labels.map(label => rows.filter(r => r.label === label));
    const ready = groups.filter(g => g.length >= 6);
    if (groups[0].length < 6 || ready.length < 2) return null;
    const train = ready.flatMap(g => g.slice(0, -2));
    // Exclude the last coordinate. Bandwidth is a recording check, not an intent feature.
    const extended = features(result) && rows.filter(r => r.label).every(r => features(r));
    const units = extended ? [2, 2, 3, 10, 35, 2, 6, 8, 8, 2, 5, 12] : [2, 2, 3, 10, 35];
    const vector = r => extended ? features(r) : r.point;
    function nearest(sample) {
      const p = vector(sample);
      const candidates = train.map(r => ({
        label: r.label,
        dist: Math.sqrt(vector(r).slice(0, units.length).reduce((s, x, i) =>
          s + ((p[i] - x) / units[i]) ** 2, 0) * 5 / units.length)
      })).sort((a, b) => a.dist - b.dist);
      const top = candidates[0];
      if (candidates[2].dist > 2.5 || candidates[2].label !== top.label ||
          candidates[1].label !== top.label) return null;
      const other = candidates.find(c => c.label !== top.label);
      return other.dist > candidates[2].dist * 1.3 ? top.label : null;
    }
    const label = nearest(result);
    if (!label || label === labels[0]) return null;
    const held = groups.flatMap(g => g.length >= 6 ? g.slice(-2) : g);
    return held.every(r => (nearest(r) === label) === (r.label === label)) ? label : null;
  }

  function alignedWord(peak, { timings, raw, cleaned }) {
    if (!timings?.length || !raw || !cleaned) return "";
    const t = (peak.i + 1) * STEP;
    const index = timings.findIndex(w => w.start + 0.03 <= t && w.end - 0.03 >= t);
    const hit = timings[index];
    if (!hit || !(hit.conf >= 0.88) || !/^[a-z]{2,28}$/.test(hit.word)) return "";
    // A word must be unique in both transcripts and share context with the timed speech.
    for (const text of [raw, cleaned]) {
      const tokens = text.toLowerCase().match(/[\p{L}\p{N}]+(?:['’][\p{L}\p{N}]+)*/gu) || [];
      const at = tokens.indexOf(hit.word);
      if (at < 0 || at !== tokens.lastIndexOf(hit.word)) return "";
      if (![-1, 1].some(d => timings[index + d]?.conf >= 0.7 &&
          timings[index + d].word === tokens[at + d])) return "";
    }
    return hit.word;
  }

  function timeComparisons({ point, detail }, history) {
    if (!Number.isSafeInteger(detail.start)) return [];
    const clock = t => {
      const date = new Date(t);
      return date.getHours() * 60 + date.getMinutes();
    };
    const now = clock(detail.start);
    const cues = [], times = new Map(), breaks = new Map();
    const bucket = minutes => minutes < 5 ? 0 : minutes < 30 ? 1 : minutes < 180 ? 2 : 3;
    const prior = history.filter(r => Number.isSafeInteger(r.detail?.start) &&
      Number.isSafeInteger(r.detail.end) && r.detail.start < r.detail.end &&
      r.detail.end <= detail.start && detail.start - r.detail.start <= 28 * 86400000)
      .sort((a, b) => a.detail.start - b.detail.start);
    if (!prior.length) return cues;
    const gap = (detail.start - prior.at(-1).detail.end) / 60000;
    const elapsed = gap < 1 ? "under 1 min" : gap < 60 ? Math.floor(gap) + " min" :
      gap < 1440 ? "~" + rounded(gap / 60) + " h" : "over a day";
    cues.push(elapsed + " since prior usable clip");
    for (const [i, row] of prior.entries()) {
      const { start, offset } = row.detail;
      if (offset !== detail.offset || new Date(start).getTimezoneOffset() !== offset) continue;
      const day = new Date(start).toDateString();
      if (day === new Date(detail.start).toDateString()) continue;
      function add(group) {
        if (!group.has(day)) group.set(day, []);
        group.get(day).push(row.point[0]);
      }
      const distance = Math.abs(clock(start) - now);
      if (Math.min(distance, 1440 - distance) <= 120) add(times);
      const previous = prior[i - 1]?.detail;
      if (previous && start >= previous.end && bucket((start - previous.end) / 60000) === bucket(gap))
        add(breaks);
    }
    // Give each day one vote. A burst of messages must not define a clock-time baseline.
    for (const [group, label] of [[times, "similar time"], [breaks, "similar gaps"]]) {
      const days = [...group.values()];
      if (days.length < 3 || days.flat().length < 6) continue;
      const center = quantile(days.map(values => quantile(values)));
      cues.push(rounded(point[0] - center) + " st vs " + label + " " + days.length + " days");
    }
    return cues;
  }

  function describe(result, rows = [], context = {}) {
    const { point, wpm, duration, first, gaps, accents, ending, span, detail } = result;
    const cues = [];
    rows = rows.filter(r => Array.isArray(r?.point) && r.point.length === 6 && r.point.every(Number.isFinite) &&
      (!Number.isSafeInteger(detail.start) || r.detail?.end == null ||
        (r.detail.end <= detail.start && detail.start - r.detail.end <= 28 * 86400000)));
    const recent = rows.slice(-32);
    const bandwidthDrop = recent.length >= 6 && point[5] < quantile(recent.map(r => r.point[5])) - 7;
    const limited = result.limited || bandwidthDrop;
    const usable = !limited && duration >= 4 && point.every(Number.isFinite) && span < 16;
    const measurements = {
      quality: limited ? "uncertain" : "estimated",
      flags: [...(detail.qualityFlags || []), ...(bandwidthDrop ? ["below recent bandwidth"] : [])],
      durationSeconds: rounded(duration), paceWpm: wpm, pauses: gaps.length, quietPercent: point[3],
      medianHz: result.hz ? rounded(result.hz) : null, pitchSpanSt: span == null ? null : rounded(span),
      pitchDriftSt: detail.driftPitch, finishSt: detail.ending, levelRangeDb: point[2],
      rhythmPeaksPerActiveSecond: detail.beats, periodicityPercent: detail.periodicity,
      jitterPercent: detail.jitter, shimmerPercent: detail.shimmer, harmonicBalanceDb: detail.balance
    };
    if (usable && recent.length >= 6) {
      const baseline = index => quantile(recent.map(r => r.point[index]));
      measurements.recent = { count: recent.length, medianHz: rounded(100 * 2 ** (baseline(0) / 12)),
        paceWpm: baseline(4), pitchSpanSt: baseline(1), quietPercent: baseline(3) };
    }
    if (limited) return { note: "[Voice cues · " + (wpm ? "~" + wpm + " wpm · " : "") +
      "recording quality uncertain]", usable, limited, measurements };
    if (wpm) cues.push("~" + wpm + " wpm");
    cues.push(duration.toFixed(1) + "s spoken span");
    if (result.hz && span < 16) {
      let pitch = "median pitch " + Math.round(result.hz) + " Hz";
      if (usable && recent.length >= 6) {
        const delta = rounded(point[0] - quantile(recent.map(r => r.point[0])));
        pitch += " (" + delta + " st vs recent " + recent.length + ")";
      }
      cues.push(pitch);
    }
    if (usable) cues.push(...timeComparisons(result, rows));
    if (Math.abs(detail.driftPitch) >= 1 && Math.abs(detail.driftPitch) < 10)
      cues.push("last vs first quarter " + detail.driftPitch + " st");
    if (recent.length >= 6) {
      for (const [index, threshold, up, down] of [
        [4, 25, "faster", "slower"], [0, 2, "higher pitch", "lower pitch"],
        [1, 2.5, "more pitch variation", "less pitch variation"]
      ]) {
        if (point[index] === null || (index !== 4 && !usable)) continue;
        const values = recent.map(r => r.point[index]);
        const median = quantile(values);
        const delta = point[index] - median;
        if (Math.abs(delta) >= Math.max(threshold, 2.5 * quantile(values.map(v => Math.abs(v - median))))) {
          cues.push((delta > 0 ? up : down) + " than usual");
        }
      }
    }
    if (span !== null && span < 16) {
      cues.push("pitch span " + rounded(span) + " semitones");
    }
    if (gaps.length) {
      const longest = gaps.reduce((a, b) => a.seconds > b.seconds ? a : b);
      cues.push((gaps.length > 1 ? gaps.length + " pauses, longest " : "pause ") +
        longest.seconds.toFixed(1) + "s at " + time(longest.i - first) + " (" + point[3] + "% quiet)");
    }
    for (const p of accents.sort((a, b) => a.i - b.i)) {
      const word = alignedWord(p, context);
      cues.push("possible emphasis" + (word ? " on “" + word + "”" : "") +
        " at " + time(p.i - first) + " (+" + Math.round(p.gain) + " dB)");
    }
    if (detail.change) cues.push("rhythm " + (detail.change.faster ? "quickens" : "slows") +
      " near " + time(detail.change.i - first));
    if (detail.wobble) cues.push(detail.wobble.hz + " Hz pitch oscillation near " + time(detail.wobble.i - first));
    const valid = recent.filter(r => features(r));
    if (usable && features(result) && valid.length >= 6) {
      const deviation = (key, floor) => {
        const values = valid.map(r => r.detail[key]), center = quantile(values);
        const spread = Math.max(floor, 3 * quantile(values.map(v => Math.abs(v - center))));
        return (detail[key] - center) / spread;
      };
      const balance = deviation("balance", 5), periodicity = deviation("periodicity", 3);
      if (balance > 1 && periodicity < -1) cues.push("possibly breathier than usual");
      else if (balance < -1 && periodicity > 1) cues.push("possibly more pressed than usual");
      if (deviation("jitter", 0.8) > 1 || deviation("shimmer", 2) > 1)
        cues.push("more cycle variation than usual (jitter " + detail.jitter + "%, shimmer " + detail.shimmer + "%)");
    }
    if (Math.abs(ending) >= 2.5 && Math.abs(ending) < 11) cues.push(ending > 0 ? "rising finish" : "falling finish");
    const resemblance = usable && (context.model ? predict(features(result), context.model) : match(result, rows));
    if (resemblance) cues.push("resembles self-tagged " + resemblance.toLowerCase() + " examples, uncertain");
    while (cues.join(" · ").length > 768) cues.pop();
    return { note: "[Voice cues · " + cues.join(" · ") + "]", usable, limited, measurements };
  }

  function countWords(text) {
    if (typeof Intl !== "undefined" && typeof Intl.Segmenter === "function") {
      let n = 0;
      for (const item of new Intl.Segmenter(undefined, { granularity: "word" }).segment(text)) {
        if (item.isWordLike) n++;
      }
      return n;
    }
    return (text.match(/[\p{L}\p{N}]+(?:['’][\p{L}\p{N}]+)*/gu) || []).length;
  }
  return { recording, describe, countWords, pace, labels, features };
}

if (typeof window === "undefined" && typeof module === "object") module.exports = voiceAnalysis;
