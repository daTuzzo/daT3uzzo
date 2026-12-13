import type { VoiceTranscriber } from "@t3tools/client-runtime/voice-input";
import type { WorkletRuntime } from "react-native-worklets";
import type { VoiceInputTarget } from "./voiceInputSession";
import { measure, summarize } from "./phoneAcoustics";

type Samples = Uint8Array | Promise<Uint8Array>;
type Reading = ReturnType<typeof measure>;
type Summary = ReturnType<typeof summarize>;
const observers = new WeakMap<AbortSignal, (read: () => Samples) => void>();
let runtime: WorkletRuntime | undefined;
let busy = false;

// Only an active chat operation can request samples. Other fields never invoke the decoder here.
export function offerPhoneAudio(signal: AbortSignal, read: () => Samples) {
  if (!signal.aborted) observers.get(signal)?.(read);
}

async function analyze(read: () => Samples, signal: AbortSignal) {
  if (busy) return null;
  busy = true;
  try {
    const bytes = await read();
    if (signal.aborted || !bytes.length || bytes.length % 2 || bytes.length > 900 * 32000) return null;
    const { createWorkletRuntime, runOnRuntimeAsync } = await import("react-native-worklets");
    if (signal.aborted) return null;
    runtime ??= createWorkletRuntime({ name: "voice-cues", enableNetworking: false });
    return await runOnRuntimeAsync(runtime, measure, bytes);
  } catch {
    return null;
  } finally {
    busy = false;
  }
}

// Analysis overlaps transcription. A slow or unavailable worker must not hold up Send.
async function available(job: Promise<Reading>, signal: AbortSignal) {
  let timer: ReturnType<typeof setTimeout> | undefined;
  let cancel: () => void = () => {};
  const fallback = new Promise<null>((resolve) => {
    cancel = () => resolve(null);
    timer = setTimeout(cancel, 250);
    signal.addEventListener("abort", cancel, { once: true });
  });
  try {
    return await Promise.race([job, fallback]);
  } finally {
    clearTimeout(timer);
    signal.removeEventListener("abort", cancel);
  }
}

export function createPhoneCues() {
  const rows: NonNullable<Summary["sample"]>[] = [];
  let pending: { target: VoiceInputTarget; signal: AbortSignal; summary: Summary } | null = null;

  function wrap(target: VoiceInputTarget | null, source: VoiceTranscriber | null): VoiceTranscriber | null {
    pending = null;
    if (!source || !target?.voiceCues || /^\s*[!/]/.test(target.readDraft()?.text ?? "")) return source;
    return {
      async prepare(options) {
        const prepared = await source.prepare(options);
        return {
          ...prepared,
          get locale() { return prepared.locale; },
          async transcribe(uri, opts) {
            const { signal } = opts;
            let job: Promise<Reading> | undefined;
            observers.set(signal, (read) => { job ??= analyze(read, signal); });
            try {
              const text = await prepared.transcribe(uri, opts);
              if (!signal.aborted && job && text.trim() && !/^\s*[!/]/.test(text) && !text.includes("[Voice cues")) {
                try {
                  const result = await available(job, signal);
                  if (result && !signal.aborted) pending = { target, signal, summary: summarize(result, text, rows) };
                } catch { /* Preserve successful dictation if a measurement fails. */ }
              }
              return text;
            } finally {
              observers.delete(signal);
            }
          },
        };
      },
    };
  }

  function commit(target: VoiceInputTarget | null, text: string, selection: { start: number; end: number }) {
    const current = pending;
    pending = null;
    if (!target || current?.target !== target || current.signal.aborted || /^\s*[!/]/.test(text)) {
      return target?.commitDraft(text, selection);
    }
    const { note, sample } = current.summary;
    const annotated = note ? text + "\n\n" + note : text;
    const atEnd = selection.start === text.length && selection.end === text.length;
    target.commitDraft(annotated, atEnd ? { start: annotated.length, end: annotated.length } : selection);
    if (sample) {
      rows.push(sample);
      if (rows.length > 32) rows.shift();
    }
  }
  return { wrap, commit };
}
