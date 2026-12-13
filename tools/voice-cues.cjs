// Analyze a local recording without accessing the T3 browser profile.
const fs = require("node:fs");
const { spawnSync } = require("node:child_process");
const analysis = require("../web/lib/prosody.js")(require("../web/lib/yin.js"));

function analyze(audio, text) {
  const fd = fs.openSync(audio, "r");
  let decoded;
  try {
    decoded = spawnSync("ffmpeg", [
      "-v", "error", "-nostdin", "-protocol_whitelist", "pipe", "-i", "pipe:0",
      "-vn", "-t", "901", "-ac", "1", "-ar", "16000", "-f", "f32le", "pipe:1"
    ], { stdio: [fd, "pipe", "pipe"], windowsHide: true, maxBuffer: 902 * 64000 });
  } finally { fs.closeSync(fd); }
  if (decoded.error) throw decoded.error;
  if (decoded.status !== 0) throw Error("Could not decode the recording.");
  const b = decoded.stdout;
  if (b.length > 900 * 64000) throw Error("Use a recording of 15 minutes or less.");
  const pcm = new Float32Array(b.buffer, b.byteOffset, b.length / 4);
  const clip = analysis.recording();
  clip.push(pcm);
  const result = clip.finish(text ? analysis.countWords(fs.readFileSync(text, "utf8")) : 0);
  return result && analysis.describe(result).note;
}

try {
  if (process.argv.length < 3 || process.argv.length > 4)
    throw Error("Usage: node tools/voice-cues.cjs recording.wav [transcript.txt]");
  const note = analyze(process.argv[2], process.argv[3]);
  if (note) console.log(note);
  else console.error("No reliable voice cues.");
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
