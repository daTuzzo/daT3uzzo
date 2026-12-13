/* @audio/pitch-yin 1.1.1, yinInto from yin.js (classic script).
MIT License

Copyright (c) Dmitry Iv

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
*/
function yinInto(data, k, d, cmndf) {
  let fs = k[0], threshold = k[1], minFreq = k[2], maxFreq = k[3]
  let len = data.length
  let half = len >> 1

  // With a known lower bound we only need lags through fs/minFreq. Use the
  // remaining samples as a longer fixed comparison window, which materially
  // improves low-pitch detection near an onset without adding latency.
  let bounded = minFreq > 0
  let limit = bounded ? Math.min(half, Math.ceil(fs / minFreq) + 2) : half
  let window = bounded ? len - (limit - 1) : half
  if (limit < 4 || window < 1) return 0

  // step 1-2: difference function
  for (let tau = 1; tau < limit; tau++) {
    let sum = 0
    for (let i = 0; i < window; i++) {
      let diff = data[i] - data[i + tau]
      sum += diff * diff
    }
    d[tau] = sum
  }

  // step 3: cumulative mean normalized difference
  cmndf[0] = 1
  let running = 0
  for (let tau = 1; tau < limit; tau++) {
    running += d[tau]
    cmndf[tau] = running > 0 ? d[tau] * tau / running : 1
  }

  // step 4: absolute threshold - find first dip below threshold
  let tau = 2
  while (tau < limit - 1) {
    if (cmndf[tau] < threshold) {
      // find local minimum
      while (tau + 1 < limit - 1 && cmndf[tau + 1] < cmndf[tau]) tau++
      break
    }
    tau++
  }
  if (tau >= limit - 1) return 0

  // step 5: parabolic interpolation
  let s0 = cmndf[tau - 1], s1 = cmndf[tau], s2 = cmndf[tau + 1]
  let denom = s0 - 2 * s1 + s2
  let shift = denom !== 0 ? (s0 - s2) / (2 * denom) : 0
  let period = tau + shift
  let freq = fs / period

  if (bounded && freq < minFreq) return 0
  if (maxFreq > 0 && freq > maxFreq) return 0
  k[4] = freq
  k[5] = 1 - s1
  return 1
}

if (typeof window === "undefined" && typeof module === "object") module.exports = yinInto;
