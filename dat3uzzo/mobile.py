"""Build a reversible phone voice patch from a T3 Code revision without changing that checkout."""
from __future__ import annotations

import argparse
import difflib
import subprocess
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FEATURES = "apps/mobile/src/features/"
VOICE = FEATURES + "voice-input/"
IOS = "apps/mobile/src/native/voiceTranscription.ios.ts"
SESSION = VOICE + "voiceInputSession.ts"
HOOK = VOICE + "useVoiceInputController.ts"
THREAD = FEATURES + "threads/ThreadComposer.tsx"
ENVIRONMENT = VOICE + "environmentTranscriber.ts"
INPUTS = (THREAD, HOOK, SESSION, ENVIRONMENT, IOS)


def acoustics() -> str:
    source = (ROOT / "mobile/phoneAcoustics.js").read_text(encoding="utf-8")
    for name in ("yin.js", "prosody.js"):
        library = (ROOT / "web/lib" / name).read_text(encoding="utf-8")
        code, sep, _ = library.rpartition('\nif (typeof window === "undefined" && typeof module === "object")')
        marker = f"  /* @include {name} */"
        if not sep or source.count(marker) != 1:
            raise ValueError(f"Unexpected analyzer layout in {name}")
        source = source.replace(marker, textwrap.indent(code.rstrip(), "  "))
    return source


def integrate(original: dict[str, str]) -> dict[str, str]:
    result = dict(original)

    def replace(name: str, old: str, new: str) -> None:
        if result[name].count(old) != 1:
            raise ValueError(f"Unsupported T3 Code layout in {name} near {old.splitlines()[0]!r}")
        result[name] = result[name].replace(old, new)

    replace(THREAD, "  const voiceInput = useVoiceInputController({\n    ownerKey: composerDraftKey,",
            "  const voiceInput = useVoiceInputController({\n    voiceCues: true,\n    ownerKey: composerDraftKey,")
    replace(HOOK, "  readonly label: string;", "  readonly label: string;\n  readonly voiceCues?: boolean;")
    replace(HOOK, "      label: captured.label,", "      label: captured.label,\n      voiceCues: captured.voiceCues === true,")
    result[SESSION] = 'import { createPhoneCues } from "./phoneCues";\n' + result[SESSION]
    replace(SESSION, "  readonly label?: string;", "  readonly label?: string;\n  readonly voiceCues?: boolean;")
    replace(SESSION, "    this.controller = new VoiceInputController({",
            "    const cues = createPhoneCues();\n    this.controller = new VoiceInputController({")
    replace(SESSION, "      ...dependencies,",
            "      ...dependencies,\n      getTranscriber: () => cues.wrap(this.target, dependencies.getTranscriber()),")
    replace(SESSION, "this.target?.commitDraft(text, selection)", "cues.commit(this.target, text, selection)")
    result[ENVIRONMENT] = 'import { offerPhoneAudio } from "./phoneCues";\n' + result[ENVIRONMENT]
    upload = "          const text = await input.upload("
    if "input.upload({ s16le: decoded }, signal)" in original[ENVIRONMENT]:
        pcm = "decoded"
    elif "const bytes = decoded.subarray(0, maxPcmBytes)" in original[ENVIRONMENT]:
        pcm = "bytes"
    else:
        raise ValueError("Unsupported T3 Code recording format")
    replace(ENVIRONMENT, upload, f"          offerPhoneAudio(signal, () => {pcm});\n" + upload)
    result[IOS] = 'import { offerPhoneAudio } from "../features/voice-input/phoneCues";\n' + result[IOS]
    replace(IOS, "interface AppleSpeechModule {",
            "interface AppleSpeechModule {\n  decodeRecording?: (uri: string) => Promise<Uint8Array>;")
    replace(IOS, """    transcribe: async (uri, options) =>
      transcribeVoiceRecording(native, uri, await ready(options.signal), options),""",
            """    transcribe: async (uri, options) => {
      const language = await ready(options.signal);
      if (native.decodeRecording) offerPhoneAudio(options.signal, () => native.decodeRecording!(uri));
      return transcribeVoiceRecording(native, uri, language, options);
    },""")
    result[VOICE + "phoneCues.ts"] = (ROOT / "mobile/phoneCues.ts").read_text(encoding="utf-8")
    result[VOICE + "phoneAcoustics.js"] = acoustics()
    return result


def make_patch(original: dict[str, str]) -> str:
    lines = []
    for path, code in integrate(original).items():
        lines.append(f"diff --git a/{path} b/{path}\n")
        if path not in original:
            lines.append("new file mode 100644\n")
        lines.extend(difflib.unified_diff(
            original.get(path, "").splitlines(keepends=True), code.splitlines(keepends=True),
            "a/" + path if path in original else "/dev/null", "b/" + path))
    return "".join(lines)


def read_sources(repo: Path, ref: str) -> dict[str, str]:
    def git(*args: str) -> str:
        return subprocess.check_output(["git", "-C", str(repo.resolve()), *args]).decode("utf-8")

    commit = git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").strip()
    return {path: git("show", f"{commit}:{path}") for path in INPUTS}


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("repo", type=Path, help="Local T3 Code repository")
    cli.add_argument("output", type=Path, help="New .patch file")
    cli.add_argument("--ref", default="HEAD", help="T3 Code revision to target")
    args = cli.parse_args()
    try:
        patch = make_patch(read_sources(args.repo, args.ref))
        with args.output.open("x", encoding="utf-8", newline="\n") as f:
            f.write(patch)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        cli.error(str(error))
    print(f"Created {args.output.resolve()}")


if __name__ == "__main__":
    main()
