function utterance({ muffled = false, shift = false, accent = true, gain = 1, ending = 1, pitch = 125 } = {}) {
  const pcm = new Float32Array(16000 * 7);
  let phase = 0;
  for (let i = 0; i < pcm.length; i++) {
    const t = i / 16000 - 0.5;
    if (t < 0 || t >= 6 || (t > 2.4 && t < 3.2)) continue;
    const emphasis = accent && t > 1.1 && t < 1.4;
    const hz = pitch * (emphasis ? 1.35 : 1) * (1 + ending * Math.max(0, t - 5.5) * 0.65);
    phase += 2 * Math.PI * hz / 16000;
    const volume = (shift && t < 3 ? 0.15 : 1) * gain * (emphasis ? 0.26 : 0.09);
    const signal = Math.sin(phase) + 0.28 * Math.sin(2 * phase) + (muffled ? 0 : 0.23 * Math.sin(22 * phase));
    pcm[i] = volume * (0.85 + 0.15 * Math.cos(t * 19)) * signal;
  }
  return pcm;
}

module.exports = utterance;
