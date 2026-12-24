# How daT3uzzo works

This page holds the details behind the [README](../README.md): how the add-ons survive T3 Code updates, how client patches are built and swapped, how a T3 server on another machine loads the add-ons, and the design decisions with the options that were rejected.

## The parts

- **The helper**, `python -m dat3uzzo serve`: a Python process on `127.0.0.1:47613`. It serves the add-on bundle at `/dat3uzzo.js`, speaks replies on `/speak`, answers settings on `/settings`, flips switches on `/ui`, and keeps T3 Code patched.
- **The loader block** in T3 Code's page, between `<!-- dat3uzzo:start -->` and `<!-- dat3uzzo:end -->`. It sets `window.__DAT3UZZO__` (the port and the token), fetches `/dat3uzzo.js` and runs it as an inline script. The desktop window's Content-Security-Policy allows inline scripts and `http:` connections, but no script files from other origins. If the helper is down, the fetch fails quietly, retries for about 20 minutes, and T3 Code works as before.
- **The bundle**: the switches script (`dat3uzzo/ui_control.js`) first, then each enabled `web/*.js` add-on as its own `<script>` element in its own error guard.
- **The state folder**, `%LOCALAPPDATA%\dat3uzzo\` (`~/.local/share/dat3uzzo` elsewhere): `token`, `ui.json` (the switches), `update.json` (self-update preference and last check/update records), `origins.json`, `backups\`, `cache\` (saved audio), `custom-frontend\` and `custom-frontend.json` (custom frontend mode), `bin/` (the macOS capture program), `client-patches.json`, `client-patch.json`, `client-patch\` (staged archives) and `dat3uzzo.log`.

## How it survives updates

T3 Code has two copies of its page, and the helper patches both:

- **The desktop window** serves `apps/server/dist/client/index.html` from inside `%LOCALAPPDATA%\Programs\t3code\resources\server.asar`.
  - The helper edits that one file in place, at its exact byte size, so nothing else in the archive moves. It makes room by removing full-line comments from the page's inline startup script, then pads with spaces.
  - It first backs up the original page to `backups\<sha256>.html`. The archive's header keeps the original SHA-256, so `unpatch` can always restore the page exactly.
  - It refuses to patch when the app's Electron fuse `EnableEmbeddedAsarIntegrityValidation` is on, or when the page differs from the archive's own record of it.
- **Browsers** get the page from the T3 server, which reads `<T3 home>/runtime/versions/<version>/client/index.html` from disk on every request. The T3 home is `~/.t3`, or `$T3CODE_HOME` when it is set, the same rule T3 Code uses for Stable and Nightly.

The helper checks both places every second. A desktop update replaces `server.asar`, and a server update adds a version folder. Either way the helper adds the loader block again within about a second. Right after a desktop update, the first window may open before the patch lands, so press Ctrl+R once.

The read-aloud add-on finds replies through markers that T3 Code uses itself: `data-message-id`, `data-timeline-row-kind`, `data-assistant-citation-source`, and the Copy button's label. If a future T3 Code version renames them, the speaker button disappears and T3 Code still works. Check with `status` and the log.

### Custom frontend mode

On macOS the launcher checks the installed package version first and falls back to the bundle version. Stable 0.1.16 and Nightly 0.1.16-nightly.20261208.5927 introduced the native frontend menu. Current releases use Launch Services to open the app, including when a session already exists. The launcher shows setup instructions until the user approves the folder.

For older Mac releases, the launcher from [#14](https://github.com/daTuzzo/daT3uzzo/pull/14) uses a separate keeper process. It passes the loader to the app through a private DevTools pipe and limits execution to T3 Code pages. Closing the pipe exits the app, so the keeper runs independently of helper restarts. The next launch checks the version again.

T3 Code desktop supports loading a custom frontend folder through **View > Use Custom Frontend...** (`apps/desktop/src/app/DesktopCustomFrontend.ts`). That avoids modifying the installed app on macOS (signed `.app` bundles), Linux (read-only AppImages and root-owned deb packages under `/opt`), and Windows when opted in (`dat3uzzo/frontend.py`):

- The helper looks for `server.asar` under `%LOCALAPPDATA%\Programs` on Windows and `app.asar` in T3 Code bundles under `/Applications` and `~/Applications` on macOS. On Linux it reads system installs, the current user's mounted T3 AppImage, or AppImage files in `~/Applications` and `~/.local/bin`. It uses `unsquashfs` to read an unmounted image without executing it. Use `--app <path>` or `DAT3UZZO_T3_APP` to select a specific install. If that path disappears, the helper keeps the last build.
- **Extraction**: the helper extracts `apps/server/dist/client/` in pure Python into `<state folder>/custom-frontend/`, copying any unpacked client files from `app.asar.unpacked` (such as macOS fonts) as real files inside the folder because T3 Code's `ElectronProtocol.ts` requires `realPath` to stay inside the approved folder.
- **Loader and CSP**: the helper inserts the same loader block (`patcher.loader_block`) into `custom-frontend/index.html`. In T3 Code's `ElectronProtocol.ts`, a custom frontend folder is served at `t3code://app` with the same Content-Security-Policy as the bundled client (`script-src` allows `'unsafe-inline'`, `connect-src` allows `http:` and `ws:`), so the loader's fetch to `http://127.0.0.1:<port>/dat3uzzo.js` and its inline script work without change.
- **Trust dialog and updates**: the helper never writes T3 Code's `desktop-settings.json` (it reads it read-only to report status). The user approves the folder once with **Trust and Use**. While `serve` runs, `frontend.watch` watches the installed app and rebuilds `custom-frontend/` whenever the T3 Code version or loader block changes, writing all asset files first and replacing `index.html` last so T3 Code's watcher reloads cleanly.
- **Off switches and recovery**: `ui.json` (`"enabled": false`), `python -m dat3uzzo ui off`, and the Settings switches all disable add-ons in custom frontend mode because the helper checks `ui.json` on every `/dat3uzzo.js` request. If the custom page itself ever fails to load, **View > Restore Bundled Frontend** in T3 Code's native menu switches back to the built-in client.

### Stable and Nightly on Windows

T3 Code's packaging (`scripts/build-desktop-artifact.ts` in its repo) names the Nightly app "T3 Code (Nightly)" and the Stable app "T3 Code (Beta)". Both builds have the app id `com.t3tools.t3code`, and the per-user installer names the install folder after the app's package name, `t3code`. So both install to `%LOCALAPPDATA%\Programs\t3code`, one at a time. `status` prints which one it found. Both use the same T3 home.

## Voice cues

The switch requires an explicit `true`. With it on, the helper includes the MIT-licensed `yinInto` function from `@audio/pitch-yin` 1.1.1 and the local analyzer in the add-on. The browser observes T3's existing 16 kHz microphone stream only when the preparing session belongs to a chat draft, a question answer in the chat composer or the comment on an Assistant quote. It counts words before optional cleanup and passes the original text and selection to T3, including queued Send. The session, owner and operation must still match. If T3 changes its React hooks or recording interface, the add-on skips the note.

At send time, the desktop add-on recognizes T3's JSON chat dispatch or thread launch on the application socket. It appends a native `voice-cues` reference and record to the outgoing message. T3 expands the record for provider input on turn starts and steers. The record includes the local send time in HH:MM, the note, numeric estimates, quality warnings and a reminder that words take priority. It excludes audio, calendar dates and the underlying profile. The fallback uses the T3 message timestamp in the host PC's local time. A clock time says nothing about when the person woke up. T3 and the chosen provider can retain this context. The add-on hides the reference in the desktop bubble. Clients without the add-on may show an unresolved Voice chip. Audio analysis and recording storage are separate choices.

A quote comment travels URL-encoded inside the quote link. The add-on matches the dictated words against the decoded comment of that quote (same thread, message and character range) and attaches the record to the message. A question answer has no context field, and T3 sends it as text. The add-on appends the record to that answer in T3's own provider form: the `[Voice cues: Voice; ref=…]` marker followed by its `<t3_context>` envelope. T3 shows it on the answered question as `[Voice cues: Voice]`. The add-on hides that label and puts the waveform button there. The phone relay does the same for an answer dictated on the phone. The stock mobile app shows the label.

The desktop add-on holds up to eight pending drafts in page memory. It tracks up to 128 takes per draft for ten minutes after the latest take. It locates the cleaned insertion at the cursor and checks it against the text at Send. Pasting outside a take preserves it. Edits inside a take, missing boundaries, overlaps and ambiguous copies can prevent a match. Retries reuse the same records. The field error rate is unknown.

Take numbers follow recording order. Ranges follow the final text, so an insertion near the beginning can have a later take number. Offsets count UTF-16 units from zero up to the exclusive end, after trimming and normalizing newlines to LF, before the Voice links. Line numbers start at one. Long sequences can use several chips to fit T3's context limit. The display calculates combined pace for the takes it shows. The model receives each take's measurements without an average.

On desktop, the add-on checks the active audio track. It stores a local hash of the device ID or the default track label and assigns a random alias. Only the alias and client category travel with the measurements. The browser compares recordings from the same known input. The optional trainer uses the input of the latest labelled example, and a trained model applies only to its matching alias. Legacy samples have no assigned input.

The desktop add-on places a waveform button beside Copy on messages with a Voice reference, steers included. Hovering reveals the controls. Activating the button asks the authenticated helper for that message ID. The helper reads the T3 message projection in read-only mode. On an answered question, the button reads the record from the answer the page already holds.

For fallback delivery, desktop also publishes a SHA-256 digest, measurements and the thread ID if available. The fallback matches exact text after normalizing line endings and outer whitespace. Messages with only a temporary fallback note have no waveform button. An unscoped phone upload needs at least 16 characters and a send within two minutes. Ambiguous matches are skipped. Identical messages can still be confused before binding. Run `python tools/voice-context.py` in a local T3 thread to inspect its latest user message.

For a client without direct delivery, a compatible local provider can call `python tools/voice-context.py --hook` with absolute paths at `UserPromptSubmit` or `BeforeAgent`. Review the command before trusting it. It reads hook JSON on stdin, matches the native session to a unique active T3 thread, checks the submitted text against the latest user message and returns the matching note as additional context. It returns an empty object on failure or when the prompt already carries cues. A provider can skip hooks on steers or use a different session identity. An agent with shell access can still use the lookup. Neither path requires continuous listening.

Read [the evidence and interpretation guide](VOICE-CUES.md) for units, clock and gap comparisons, and what to do when signals conflict.

The analyzer compares voiced peaks with nearby speech. Level alone cannot identify stress because the speaker may have moved. Abrupt or sustained changes of level or bandwidth can suppress emphasis and calibration. The checks cannot recover lost frequencies or determine microphone distance. Pace includes internal pauses. Transcription may already have removed fillers.

Rhythm follows the spacing of voiced intensity peaks. Regular pitch fluctuations in a sustained voiced second can produce an oscillation cue. The analyzer estimates jitter from successive cycle lengths and shimmer from cycle amplitudes. Harmonic balance and periodicity provide rough clues about breathy or pressed delivery. Vowels, background noise and mic processing affect these estimates. None is a medical measurement.

For local English word timing, run `python -m pip install vosk==0.3.45 pocketsphinx==5.0.4` in the helper environment. Extract [the small US English model](https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip) under `%LOCALAPPDATA%\dat3uzzo\vosk-model-small-en-us-0.15`. Vosk and its model use the Apache licence. PocketSphinx uses a BSD licence. Restart the helper, reload the desktop client and select **Enable word timing** in Voice cues. Saving recordings is optional.

On desktop, Vosk estimates word boundaries during recording. PocketSphinx checks a matching phrase against the audio during cleanup. The peak must fall inside the same word in both passes. Desktop installations with only Vosk use the first pass. The phone chat relay needs both decoders. It passes the returned transcript and up to three short audio windows to the local helper over private pipes. Vosk uses the transcript vocabulary for those windows. The separate **Save recordings** switch controls the local archive for both desktop and phone relay dictation.

The phrase must occur once in the original and cleaned transcripts. Straight and curly apostrophes match. A repeated word needs at least two matching neighbours to distinguish its occurrence. The relay uses T3's returned text because the phone supplies no separate pre-cleanup transcript. Word verification can update an unsent take. Send does not wait for this check, and retries keep the original result. A busy decoder, uncertain match or immediate send can leave emphasis out.

The existing helper accepts local, authenticated dictation connections. It buffers audio until the matching chat draft commits. The optional SQLite archive stores mono 16 kHz signed 16-bit PCM, the two dictated strings, timing and acoustic observations, and any label. A transaction binds each recording to its measurements and enforces the size limit. Switching saving off or erasing the archive invalidates unfinished writes. The browser has no endpoint to retrieve archived audio or text.

The local baseline uses the most recent 32 usable samples. Optional label matching compares pitch, pitch spread, level variation, time in pauses and pace. The three nearest examples must agree and be closer than competing labels. The newest two samples of each eligible label stay out of training. A candidate label must match both of its reserved samples and none of the other reserved or sparsely labelled samples. This is a guard against confusing examples. Its error rate on a particular voice is unknown. A single pitch threshold would miss [documented differences between speakers](https://pubmed.ncbi.nlm.nih.gov/40413603/).

With complete measurements, label matching also uses cycle variation, harmonic balance, periodicity, rhythm, ending pitch change and emphasis frequency. The optional trainer fits a linear classifier to 12 measurements per tagged recording. It reads no PCM or transcript. For each label, including Neutral, it needs 6 training examples across at least 2 sessions and 2 later examples. A gap of at least 30 minutes between tagged samples separates sessions. Ordinary use can supply those gaps. No continuous calibration session is needed.

For **Train on GPU**, create a Python environment under `%LOCALAPPDATA%\dat3uzzo\voice-training` with a CUDA build of PyTorch. The button appears when enough usable labelled sessions exist. Training runs only when requested. Alternatively, run `python -m dat3uzzo.voice_train --device cpu` from the project with PyTorch installed. The trainer checks later sessions against a majority baseline. Activation requires better accuracy than that baseline, at least 75% recall per label and no incorrect non-neutral predictions on that check. These thresholds do not establish personal accuracy. The classifier abstains on weak or outlying samples. Correcting a previous label clears the classifier.

Run `python -m unittest tests.test_voice_cues tests.test_voice_input tests.test_voice_training -v` with Node.js available. The optional fit test also needs PyTorch.

#### Speakers

**Tell speakers apart** notes who said what when several people share one dictation. It starts off. To turn it on, open **Settings > General > daT3uzzo > Voice cues** and click **Tell speakers apart**. The first time, the helper installs its optional packages and two voice models, about 150 MB, and checks the models against their SHA-256. From a terminal, run `python -m dat3uzzo.voice_speakers install`, then `python -m dat3uzzo.voice_speakers on`.

It works with every microphone that T3 dictation can use on this computer, in chat, question answers and quote comments, and with a phone that dictates through the phone relay. macOS has no package for the English word timing, so turns there start at the nearest sentence.

The helper compares 1.6 second windows on the CPU to find speaker changes. It matches the average for each group against the saved voices. Each voice uses its print for this microphone if available. A voice known only from another microphone needs a wider lead. When two groups sound similar, each person's scores across the groups can still show a change. A close match reads `unclear: Anna or Ben`. Neither person has priority. The recording may also be shared.

A distinct new voice with about 3 seconds of speech in a solo recording can get a letter. Type a name next to the letter or run `python -m dat3uzzo.voice_speakers name B Anna`. Unidentified speakers in a shared recording have temporary numbers. Shared and unclear results leave saved voices unchanged. The most frequently heard voice by speaking time is marked as usual.

To enrol someone on a microphone or correct a mistake, open **Voice cues** after a solo recording. Check the time under **Last recording**, then click the correct name or **New voice**. From the terminal use `python -m dat3uzzo.voice_speakers was B` or `python -m dat3uzzo.voice_speakers was new`. A take with 8 seconds of speech or more replaces the selected person's print for this microphone. A shorter one only moves it halfway. A new print improves by itself up to 45 seconds of speech, as long as no other saved voice comes close. After that, or near a similar voice, only your confirmation changes it. A clear solo take of about 10 seconds is best. A take with multiple detected speakers or too little speech has no correction button.

**Undo last speaker lesson** or `python -m dat3uzzo.voice_speakers undo` restores the previous print. You can select again until another recording arrives. A later recording keeps the undo available, but a new lesson replaces it. Corrections affect future matches. Existing voice files work without conversion.

The helper keeps prints, the latest eligible take's voiceprint for correction and one undo in `dictation/voices.json`, even when audio saving is off. Ask before keeping someone else's voice. **Forget** removes a voice and clears correction and undo data. **Erase archive** removes all of them. The `learn` command scans saved recordings for distinct voices. To inspect the newest saved phone recording against current prints without changing them, run `python -m dat3uzzo.voice_speakers replay`. Add `--offset 1` for the preceding phone recording.

The model receives the speaker names or letters, their shares and the first words of each turn. The same uncertainty appears in measurements and turns. English word timing can locate a change. Otherwise the helper estimates the nearest sentence and marks it `rough`. Overlap and short replies can be assigned to the surrounding speaker. A shared or uncertain result stays out of the usual speaker's pitch and pace baseline.

The phone relay loads the model when a phone connects and starts comparing while T3 transcribes. It reports speakers only after T3 accepts the take. A Send that arrives before the take is measured can wait up to 7 seconds. The helper log gets one line per take with its length, the letters and shares of the voices, and how close they were to saved voices. The desktop never waits, so a very quick Send can miss the speakers.

Recordings from different microphones are easier to separate than two people on one microphone. Relatives can sound closer than strangers. A match is a hint and proves nothing about identity.

The voice model is TitaNet small from NVIDIA NeMo (CC BY 4.0), converted by [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) (Apache-2.0).

## Phone dictation

Use T3's microphone with the paired PC as the transcription destination. Keyboard dictation gives T3 text only. The optional relay supports a private Tailscale Serve HTTPS root on port 443 pointing at `http://127.0.0.1:3773`. The transcription route is `/api/voice/cloud/openai/transcribe`. Other transcription providers and connections that bypass this path do not use it.

Turn on **Voice cues**. From the add-on checkout with its Python environment active and Node.js 22 or later on PATH, run `npm ci --prefix dat3uzzo --ignore-scripts`. Choose a mode.

- `python -m dat3uzzo.phone chat-on` routes transcription and the private T3 chat socket (`/ws`) through the local helper. Close and reopen the phone app once. Existing connections keep their earlier route until they reconnect.
- After enabling chat, `python -m dat3uzzo.phone history-on` routes the private `/api/orchestration/threads/` path through the same helper. Use `python -m dat3uzzo.phone history-off` to restore direct history access. Turning chat off also removes this route.
- `python -m dat3uzzo.phone on` enables transcription without adding a chat route. Use `python -m dat3uzzo.phone chat-off` to remove a previously enabled chat route and keep transcription. This mode needs a prompt hook or local lookup for model delivery.

The chat relay forwards the handshake to T3 for authentication. Private browser connections on the same path also pass through it. Only a mobile connection can receive a new voice record. A matching send uses the same desktop record builder, including numeric estimates, quality flags and the PC's local time. T3 can store this record with the message and send it to the selected provider. The phone draft stays clean.

Tap **Voice** on a sent message to see its measurements. The stock app shows an unsupported-context warning for custom records, so the relay formats only the copy going back to the phone for T3's built-in text panel. The “Lines” caption counts rows in the panel. No terminal command runs. The desktop waveform button and the model still use the original record.

The preview covers live messages and snapshots over the chat socket. History routing also covers older pages and fallback snapshots fetched over HTTP. T3 authenticates the requests. Only successful native mobile JSON responses for snapshots and history pages get previews. The relay passes other responses through. Reopen the thread if it shows a cached warning. Records without estimates, compressed replies and responses larger than 8 MiB can still show the warning.

When you copy a Voice chip and send it again, the relay can restore the full record from the last 200 previews in memory for that connection. A device that proves its identity can reuse this cache across reconnects while the helper runs. The relay keeps up to eight such device caches. An expired or changed copy can arrive as displayed text.

The relay checks the private peer and the public device key when the connection uses a proof of possession. T3's mobile connection metadata supplies the device category. The relay waits up to 1.5 seconds for pending analysis at Send. It keeps up to 128 pending takes for ten minutes. A prefix checksum locates possible starts, then SHA-256 verifies each entire transcript against its section of the message. A lone match expires after two minutes, or 15 seconds for fewer than 16 characters. Multiple matches can span the full ten minutes. Ambiguous matches are skipped. Identical typed or pasted words within that window can still match an unsent dictation. A retry of the same command reuses its record. The field error rate is unknown.

The existing T3 server authenticates and transcribes the request. The relay forwards the original response, including errors. It analyzes eligible native uploads only after successful transcription. T3 does not identify the destination field, so issue comments and scheduled tasks can also contribute measurements. With **Save recordings** off, the relay keeps no audio or transcript in the archive. With it on, eligible uploads save mono 16 kHz audio and the returned transcript on this computer after transcription, even if you discard the draft. The phone supplies only one text version. Both devices share the same 512 MiB and 1,024 recording limits. Oldest recordings expire first. **Stop saving** leaves existing entries intact. **Erase archive** deletes recordings and pending writes cannot restore them. Up to 96 usable measurements per paired session stay in memory while the worker runs. The relay estimates capture time from upload arrival and audio length, so network delay and trimming affect gaps. Changing sessions or restarting the helper can reset the baseline. A busy worker, a translation or an unusable recording can leave a transcript without a note.

Turning off **Voice cues** stops measurements and keeps the proxy running. If the helper stops, remote chat, history and transcription on the selected paths can fail. Run `python -m dat3uzzo.phone off` to restore direct routing. It removes only matching handlers. Uninstall also restores these routes.

Run `python -m dat3uzzo.phone status` after reconnecting and sending a dictation. Check `chatRouted`, `historyRouted` and `lastMobileDevice`. The counters track analyzed uploads (`measured`), messages with cues (`attached`) and individual recordings on those messages (`takes`). The `previews` counter includes repeated records and HTTP history previews (`historyPreviews`). It cannot tell whether you tapped the chip. The counters reset when the helper restarts.

#### Separate custom build with visible notes

The optional source patch writes a visible note into the chat draft. Skip this build when using the desktop relay. For the patch, run `python -m dat3uzzo.mobile <t3-repo> <new-file.patch> --ref <version-tag>`. This reads the chosen revision without changing the checkout. Use a clean feature branch at that revision. Run `git -C <t3-repo> apply --check <absolute-patch-path>`, then `git -C <t3-repo> apply <absolute-patch-path>`. Build and sign the mobile app with the normal T3 toolchain. To remove the change, reverse the patch with `git -C <t3-repo> apply -R <absolute-patch-path>` and rebuild.

The custom build uses T3's existing phone decoder for iOS on-device transcription and the same samples T3 uploads for desktop transcription. Only the chat composer requests analysis. A background worker processes the samples while T3 transcribes. The composer waits up to 250 ms more for measurements, then keeps the original transcript if the worker is late. It retains up to 32 usable measurement sets in memory while the session lives. It saves no additional recordings and uses no manual labels. The desktop switch has no control over a custom phone build.

To check the audio formats without a phone, run `node --test tests/phone-audio.cjs`. On a patched build, dictate in chat, pause and continue. Inspect the note before sending, then check that dictation in an issue comment adds only your words.

## Read-aloud in detail

### How highlighting gets its timings

1. The reply is spoken in small pieces: first one sentence, then about 450 characters each.
2. When a piece finishes, the helper spreads the model's own transcript over the piece's length. This instant estimate is sent first.
3. The helper sends the piece's audio to OpenAI speech-to-text (`whisper-1`) with word timestamps. The heard words replace the estimate a second or two later.
4. `dat3uzzo/timing.py` aligns heard words to the words on screen. Both sides spell numbers the same way, so "92%" and "ninety-two percent" match.

xAI and ElevenLabs send their own character timings with the audio, so they need no speech-to-text. OpenRouter uses speech-to-text when an OpenAI key is saved, else the estimate stays. The highlight costs 0.55 ms per animation frame on average on the stand-in page (5.1 ms at most, when the word changes). `window.__T3RA_API__.perf()` reports the live numbers.

### Saved audio

- Each spoken piece is saved in `cache\`. Its key is a SHA-256 of the service, model, voice, mode, prompt version, cleanup version and the exact text. Speed is not part of it: the player sets speed.
- Playing a reply again streams it from disk: no voice API call, no speech-to-text call, and no key needed. A reply that stopped halfway plays its saved pieces and makes only the missing ones. A saved 30-minute reply starts to play 0.24 s after the request (`eval/cache_replay_timing.py`, fake pieces, no cost).
- A piece is saved only after it is complete, through a temporary file that replaces the target in one step.
- The pieces are PCM, about 2.9 MB per audio minute, because joined MP3 pieces would shift the word highlight. The oldest go first when the total passes the cap (1 GB by default, about 5.8 hours).
- When the read-aloud switch is off, the helper refuses `/speak` and `/settings`, so the cache is not used.

## Client patches

A client patch is a T3 Code commit that changes T3 Code's own page files and that upstream has not merged yet. `client-patches.json` lists them:

- `id` is the daT3uzzo add-on whose switch controls the patch. Each entry is one row in Settings > General > daT3uzzo, of kind "client patch".
- `repo` is the folder of a git clone of `pingdotgg/t3code`.
- `commits` lists the SHAs to cherry-pick, in order. `remote` is where to fetch a commit that the clone does not have.
- Instead of `commits`, an entry can name a branch: `"branch": "feat/x", "remote": "fork", "base": "origin/main"`. The helper then cherry-picks every commit on `fork/feat/x` after `origin/main`.

### What the helper does, every 5 seconds

1. **No staged archive for the installed version** (a new T3 Code version, or a changed config): it builds one in the background, at idle priority, with no window (`dat3uzzo/client_build.py`):
   - It fetches the tag `v<version>` and adds a temporary worktree under the state folder, outside the clone's own working tree.
   - It cherry-picks the patch commits.
   - It installs the dependencies with the release job's filters, then runs `scripts/update-release-package-versions.ts <version>`.
   - It runs a marker build, reads the release's public config values from the original client (in memory only, never in a file or the log), then runs the real build.
   - It copies `apps/web/dist` without `*.map` files and hidden entries, applies the nightly or production brand, keeps the original's `third-party-licenses.json`, then packs and checks the archive. Every server file must be identical and the unpacked set the same.
   - It removes the worktree, also after a failure. The log is `client-patch-build.log`.
2. **A staged archive is ready and T3 Code runs**: Settings shows "Ready for T3 Code <version>. It applies at the next T3 Code restart."
3. **A staged archive is ready and no T3 Code process has run for 8 seconds**: it backs up the original to `backups\server-<version>-<sha12>.asar` (never overwritten), then swaps the staged archive in. The updater's processes count as T3 Code. After a plain exit, it does not open T3 Code.
4. **The patch's switch or the master switch is off**: it puts the original back the same way, at the next exit.
5. **A failed build or swap**: T3 Code keeps its original page files, and Settings shows the reason. A failed build is tried again after 6 hours, or at once for a new version or a changed config.

The helper records each original's and each staged archive's client folder in `client-patch.json`. So it never backs up a patched archive as an original, and it leaves an archive it did not make alone.

### Build ahead (`dat3uzzo/client_prebuild.py`)

An update replaces `server.asar`, so the patch is gone until the helper swaps it in again. To make that quick, the helper builds the patch for a release before it is installed:

1. **Tags.** About every 30 minutes, `git ls-remote --tags --refs origin` in the clone lists the release tags. The helper keeps those of the installed channel: Nightly `v<x.y.z>-nightly.<yyyymmdd>.<run>`, Stable `v<x.y.z>`. Previews are never built ahead.
2. **The release's own archive.** A staged archive is the release's `server.asar` with only the client folder replaced, so the helper needs that file before the install. On Windows it ships only inside the installer `T3-Code-<version>-<arch>.exe`, where electron-builder stores `app-<arch>.7z` uncompressed.
   - The installer is the updater's own download (`%LOCALAPPDATA%\t3code-updater\pending`) when it is that version, else the GitHub release asset.
   - Its SHA-512 must match what the updater checks: `update-info.json`, or the release's `nightly.yml` or `latest.yml`. A release whose files are not published yet is tried again at the next check.
   - The helper cuts `app-<arch>.7z` out of the installer by its 7z signature and its two header CRCs. Then [py7zr](https://github.com/miurahr/py7zr) (LGPL-2.1-or-later) extracts `resources/server.asar` and `resources/server.asar.unpacked`.
3. **The build** is the same as for an installed version, with that original. The work folder is deleted afterwards.
4. **Retention.** The helper keeps the 2 newest staged builds per channel, plus the installed version's. That manifest tells the helper that the patch is in.
5. **A failed build ahead** is recorded in `client-patch-prebuild.json` with its reason, and the Settings row shows it. That version is not built ahead again for the same patches. When it is installed, the normal build runs, with its own retry rule.

### Right after an update

The helper remembers the version it last saw running (`last_running_version` in `client-patch.json`). When T3 Code runs a different version, that is an update. Then:

- If the patch for the new version is staged and not in yet, the helper restarts T3 Code once, the graceful way below. It waits until T3 Code has run for 10 seconds and shows a window.
- If it is not staged yet, the helper builds it, then restarts T3 Code once it is ready, but only within 15 minutes of T3 Code's start (the start time of its oldest process). After that, the row shows the **Restart T3 now** button, and the patch goes in at the next restart.
- The restart happens once per update, and never without a version change. The first version the helper ever sees counts as no change.

### Restart T3 now

While a swap waits, the Settings row shows a **Restart T3 now** button. A script can do the same with `GET http://127.0.0.1:47613/client/restart?token=<install token>`: `202` when the restart starts, `409` when nothing waits, `403` without the token. `GET /client/state?token=...` returns each patch's status.

T3 Code's page has no quit call. So the helper does what the window's X button does: it posts `WM_CLOSE` to each visible top-level window of T3 Code's processes. On Windows, Electron's `window-all-closed` then calls `app.quit()`, and T3 Code's `before-quit` handler runs its full shutdown. The helper waits up to 2 minutes for the exit and never forces it. Then it swaps and opens T3 Code through Explorer.

### The helper lives outside T3 Code

A process that T3 Code starts, for example an agent's shell, runs in T3 Code's job object and dies when T3 Code quits. The helper must outlive T3 Code to swap at the exit. So `install` and `restart` start it through Explorer with the Startup shortcut, as at logon, or through WMI when the shortcut is missing.

### Commands for debugging

- `client status`: each patch's status, the installed version and kind, the staged archive, the backups, the last build, the newest tag and each build ahead, the staged builds, and the last version seen running.
- `client rebuild`: build the staged archive for the installed version now, in the foreground.
- `client apply` and `client restore`: wait until T3 Code closes, then swap. They do not open T3 Code.
- `update` and `update --check`: check for or apply a daT3uzzo self-update from `origin/<default branch>`.
- `restart`: restart the helper itself. T3 Code is not touched.

## Updating daT3uzzo (`dat3uzzo/updater.py`)

Self-updates track `origin/<default branch>` in the clone without release tags. State is stored in `update.json` (`auto_update`, `last_check`, and `last_update`), separate from `ui.json` so the emergency off switch stays independent.

- **Manual and HTTP controls**: Settings > General > daT3uzzo calls token-authenticated endpoints (`/update/state`, `/update/check`, `/update/apply`, `/update/auto`). Checks and applies run on a background thread so the helper's event loop stays responsive.
- **Refusal checks**: before pulling, the updater checks for an in-progress Git merge/rebase/cherry-pick, modified or staged files, untracked files, a detached HEAD or non-default branch, and local commits ahead of `origin/<default branch>`. Any of these refuses the update with every reason listed, without touching the working tree.
- **Dependencies and preflight**: after `git merge --ff-only`, it checks `git diff --name-only` between the old and new commits. It reinstalls Python packages into `.venv` if `requirements.txt` changed, runs `npm ci --ignore-scripts` in `dat3uzzo/` if `dat3uzzo/package-lock.json` changed, and runs a quick import check (`import dat3uzzo, dat3uzzo.server, dat3uzzo.__main__`) before stopping the running helper. If any step fails, the failure is recorded in `update.json` and the helper stays running on its previous code.
- **Helper restart**: from inside the helper, the updater saves a `restarting` record to `update.json` and launches `python -m dat3uzzo restart` as a detached process. That process stops the old helper via `/shutdown` and starts the new helper through the existing Startup shortcut or WMI path (`start_detached`). When the new helper starts, `on_helper_started` marks the record `updated`.
- **Automatic updates**: off by default. When enabled, `updater.watch` checks on a T3 Code update event (from `patcher.watch` and `client_patch.after_update`, debounced) and every 24 hours. Before applying, it checks that no add-on is busy (screen recorder lock, active read-aloud stream, active voice dictation or training, or client patch build/restart). If busy, it defers and retries once idle.

## T3 Code on another machine

A T3 server on another machine (a dev box, a VPS, the hosted app) serves its own page, and the helper never changes a remote server. So a browser add-on loads the add-ons there, and the helper must allow that page's origin first.

1. Allow the page's origin (the scheme, host and port you open in the browser):
   ```
   .venv\Scripts\python -m dat3uzzo allow-origin https://devbox.example:3773
   ```
   For a server you reach through an SSH port forward, allow the local address, for example `http://localhost:4000`.
2. Install one of these in Chrome, Edge or another Chromium browser:
   - **Userscript**: with Tampermonkey or Violentmonkey installed, open `http://127.0.0.1:47613/dat3uzzo.user.js`. After `allow-origin` or `deny-origin`, update the script in the manager.
   - **Extension**: run `python -m dat3uzzo extension`. Open `chrome://extensions`, turn on Developer mode, click Load unpacked and pick `%LOCALAPPDATA%\dat3uzzo\browser-extension`. After `allow-origin` or `deny-origin`, click Reload on it.
3. Open the T3 page. Chrome and Edge ask once whether the site may access apps and services on this device. Click Allow.

How it works:
- The userscript and the extension fetch the bundle from `http://127.0.0.1:47613` with the page's own `Origin` header, which a page cannot fake.
- Only an allowed origin gets the token, inside the bundle. Browsers count loopback addresses as secure, so an https page can reach `http://127.0.0.1` with no mixed-content block.
- An http page from another machine is not confirmed: in the test, headless Chrome blocked it and also refused the permission prompt. Serve the remote T3 server over https, or use an SSH port forward to `localhost`.
- The desktop app needs none of this. Its window runs on this PC and is already patched, also for threads on a remote environment. That case was not tested.

### The Origin check

Every request, WebSockets included, first passes the check in `dat3uzzo/origins.py`:
- No `Origin` header: a program on this PC, or the desktop window, which removes its own `Origin` from its requests. Served with no token.
- The desktop origin `t3code://app` or a loopback origin (`127.0.0.1`, `localhost`, `::1`): served with no token. These pages carry the token from the patch.
- An origin in `origins.json`: served with the token in the bundle, plus CORS headers and `Access-Control-Allow-Private-Network: true`.
- Any other origin, `null` included: 403 with no CORS headers. The log records it at most once per 10 minutes for each path.

Allow only origins you trust. Any script on an allowed origin can make the helper speak with your keys and change your read-aloud settings. It cannot read a key.

## Moving from the first release

The first release of this project was called t3-read-aloud. `install` moves such an install by itself: it stops the old helper with its own token, moves its state folder to `%LOCALAPPDATA%\dat3uzzo` (the token, the switches, the backups and the client patch records), replaces each old loader block with the new one at the same byte size, and removes the old Startup shortcut. A backup of an original `server.asar` stays recognised as the original, because the client folder that identifies it does not include `index.html`. `tests/test_migrate.py` covers it.

## Screen recording on macOS

FFmpeg's AVFoundation input records whole displays only. It hears system audio only through a loopback device such as BlackHole. `dat3uzzo/mac_capture.swift` fills both gaps with ScreenCaptureKit, the system's capture framework.

- The helper compiles it with `swiftc` into `bin/capture-<hash>` in the state folder, during `install` or in the background when the helper starts. The hash comes from the source, so an update that changes it builds again and removes the old copy.
- It first asks `xcode-select -p` whether the command line tools are installed. Without them it does not build, because the `/usr/bin/swiftc` shim would open the system's install dialog.
- `capture windows --icons` lists the app windows on screen. The picker shows them under **Apps** with each app's icon. `capture shot <id>` makes a picker still.
- `capture video <id>` writes the frame size on one line, then raw BGRA frames at 12 per second. FFmpeg reads them on stdin and encodes them like any other source. The newest frame repeats while the window is still, so time keeps moving.
- `capture audio` writes system audio as 16 kHz mono PCM, the same format as the Windows loopback track. The helper places the samples by time and fills gaps with silence.
- A window key is `window-<window id>-<pid>`. As on Windows, a recording starts only when that exact window is still on screen and owned by that process.
- Screen recording permission belongs to the app that started the helper, as with FFmpeg. If it is missing, the recorder says so.

## Decisions and rejected options

- **Add-ons with a local helper**: chosen. It keeps working across every T3 Code update without a rebuild, and each add-on has an off switch.
- **A fork build of T3 Code**: rejected. It leaves the official update channel.
- **`gpt-realtime-2.1-mini`**: rejected. In the test it misread digits in 3 of 5 replies and gave table rows the wrong values ([test-results.md](test-results.md)).
- **The model converts the numbers**: rejected. The full model read one group of an IP address as the wrong number. Code now spells all numbers first.
- **The model's transcript as a drift check**: rejected. In the test, the transcript was correct while the audio said wrong facts.
- **OpenAI's older speech endpoint**: rejected. It needs no helper, but OpenAI shuts it down on 6 Jan 2027, and it has no cleanup step.
- **Remote T3 pages through a userscript or a Manifest V3 extension, with an origin allow-list in the helper**: chosen. The helper decides by the browser's `Origin` header, and it never changes a remote server.
- **The `origins=` list built into `websockets.serve`**: rejected. It checks WebSocket handshakes only and reads its list once at start.
- **A userscript with `GM_xmlhttpRequest`**: rejected. That request comes from the extension, so the helper could not see which page asked.
- **The token pasted into the userscript**: rejected. A copy would sit in the browser's extension storage, and a removed origin would keep it.
- **Every loopback origin gets the token**: rejected. Any local dev server page could then take it.
- **Patching the macOS app, the Linux AppImage or the deb in place**: rejected. macOS seals `app.asar` with the app's code signature, the AppImage is read-only, and the deb is owned by root. Instead, custom frontend mode extracts the installed client into a separate folder that T3 Code loads after the user's one-time **Trust and Use** approval.
- **ScreenCaptureKit through a small compiled Swift program on macOS**: chosen. It records single windows and system audio without a loopback device. Without the Xcode command line tools, FFmpeg alone still records displays.
- **ScreenCaptureKit through PyObjC**: rejected. It adds large dependencies, and copying every frame through Python costs CPU.
- **A prebuilt macOS binary in the repo**: rejected. It cannot be reviewed like source, and Gatekeeper would quarantine a downloaded copy.
- **Client patches on by default**: rejected. A build needs Git, Node.js and a clone of T3 Code's repo, so a new install starts with none.
