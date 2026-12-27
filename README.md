# daT3uzzo

daT3uzzo is daTuzzo's playground of add-ons for [T3 Code](https://github.com/pingdotgg/t3code). Each add-on is a feature that T3 Code does not have yet, or not in this form. Anyone may use them, change them or copy them (MIT). Some of them may go upstream as pull requests later.

Every add-on has its own switch in T3 Code under **Settings > General > daT3uzzo**, and one master switch turns them all off. T3 Code updates itself often, so the add-ons do not change T3 Code's code. A small helper on your PC adds one loader block to T3 Code's page, and adds it again after each update.

![A reply in T3 Code with the speaker button after Copy and Reply](docs/images/speaker-button.png)

![The daT3uzzo section in Settings > General, with the master switch and one switch per add-on](docs/images/settings-switches.png)

Both screenshots come from the stand-in test page in `eval/`, with made-up text.

## The add-ons

| Add-on | Kind | What it does |
|---|---|---|
| **Read aloud** (`t3-read-aloud`) | browser + helper | A speaker button on each finished reply. It reads the reply aloud, with a player (play, pause, seek, speed), word highlighting, follow-along scrolling and saved audio. |
| **Sidebar peek** (`sidebar-peek`) | browser | While the main sidebar is closed, pointing at its button slides it in over the page. It slides away when the pointer leaves it, or after you open a thread from it. |
| **Screen recorder** (`screen-recorder`) | desktop or browser, opt-in | Record a display or window and dictate a prompt. Send sends the message with the clip. Stop adds the clip to the draft for review. |
| **Long dictation** (`long-dictation`) | desktop or browser | Split long microphone recordings into five-minute transcription requests, with or without video. |
| **Voice cues** (`voice-cues`) | browser + helper, opt-in | Click the waveform beside Copy on a dictated message to see its measurements. Learns your usual pace and pitch locally. Can tell the people in one recording apart. Optional English word timing, recording archive and personal training. |
| **Usage periods** (`usage-periods`) | browser | Under Usage > Cost or Tokens, choose 180 days, 365 days or Custom. On narrow screens open the current period. Limits always shows current values. |
| **Lineage** (`lineage-new-agent-visible`) | browser | Keeps new agents visible near the top of the list without jumping back from older threads. |

Both use the normal page loader. Reload T3 Code after installing them. They keep the switches from the old desktop patches and work independently. Usage sends the selected dates through T3 Code's own Usage page. If a future version changes that page beyond recognition, the add-on leaves the built-in controls alone.

### Read aloud

- A speaker button sits next to Copy and Reply on each finished reply. A player strip opens at the top of the chat.
- **Exact** reading (the default) reads the reply word for word. **Adapt** cleans it up for listening. In both modes, code spells out numbers, dates, money, versions and IDs, and code blocks are skipped with their length said instead.
- **Word highlighting**: a soft pill moves behind the word being spoken. A second colour marks places where the speech differs from the text, for example a number read out in words.
- **Saved audio**: each spoken piece is kept on your PC. Playing a reply again costs nothing and needs no key.
- **Settings > Voice > Read aloud** holds the voice service, key, model, voice, mode, speed and saved-audio size.

Voice services:

| Service | Uses T3 Code's key | Reading modes | Word timing | Cost per audio minute |
|---|---|---|---|---|
| OpenAI Realtime (default) | yes | Exact, Adapt | OpenAI `whisper-1` | $0.089, measured ([docs/test-results.md](docs/test-results.md)) |
| xAI | yes | Exact | from xAI | about $0.015 (list price: $15 per 1M characters) |
| OpenRouter | yes | Exact | `whisper-1` when an OpenAI key exists, else estimated | depends on the model |
| ElevenLabs | no, a separate key | Exact | from ElevenLabs | list price: $0.04 to $0.08 per 1,000 characters |

Word highlighting with OpenAI or OpenRouter adds speech-to-text at about $0.006 per audio minute (OpenAI's list price for `whisper-1`). Turn highlighting off in Settings to skip it. A reply played again from saved audio costs $0.

The measured numbers for OpenAI Realtime with `gpt-realtime-2.1`: the first sound comes after about 1 to 2.6 seconds, and the helper makes about 3.8 seconds of audio per second, so you can seek ahead soon after the start. One hour of listening costs about $5.33.

### Voice cues

Turn on **Settings > General > daT3uzzo > Voice cues**. Reload with **Ctrl+R**. Dictate a chat prompt with the usual button or shortcut. Your draft stays clean. At send time the desktop add-on attaches a voice context record for the model. The last desktop measurement also appears in **Voice cues**.

On the host PC, hover over a sent message to reveal its controls. Click the waveform beside Copy to open **Voice details**. You can also tab to the button and press **Enter** or **Space**. Click the waveform again, click outside the panel or press **Esc** to close it.

You can paste text before, between or after recordings in one draft. Each matched take has its own recording time, source, word count, pace and acoustic estimates. The model receives the takes separately. When all the displayed takes have usable rates, the summary divides their total words by their summed speaking time. Pasted words and time between recordings contribute nothing.

The add-on measures the audio already going to T3 dictation. Desktop pace uses each transcript before optional cleanup. Phone pace uses each transcript returned by T3. Clips under 4 seconds of spoken span omit pace. Times within a take start at the first detected speech.

With [local English word timing](docs/HOW-IT-WORKS.md#voice-cues) enabled, the Voice panel and the model can see a word and its surrounding phrase under **Possible emphasis**. The word must match the audio and survive cleanup. An ambiguous match or a reply that arrives after Send leaves that cue out. Other measurements still go through.

**Privacy.** T3 stores the attached estimates with the message and sends them to your model provider. A copied reference, export or another client may expose a Voice marker or the associated data. Erasing the local archive does not remove chat history. Turn off Voice cues and reload to stop attaching new records. The add-on sends no additional audio to the model.

The [phone relay](docs/HOW-IT-WORKS.md#phone-dictation) can attach the same context to messages from the stock mobile app. The phone draft stays clean. With chat routing on, tap **Voice** on a sent message to see its measurements and any recording warnings. For connections without direct delivery the helper keeps up to 128 fallback notes in memory for up to 24 hours. Edits, ambiguous matches and delayed sends can leave a message without a note. See [how delivery works](docs/HOW-IT-WORKS.md#voice-cues).

Try the [standalone library and synthetic demo](https://github.com/daTuzzo/voice-cues) without installing T3. The [measurement guide](docs/VOICE-CUES.md) explains what changes in pitch, pace and pauses can tell you, with sources and limitations.

No labels are required. After 6 usable samples, the note can compare your delivery with recent dictations. After 12, it shows where pitch and pace rank on that input. Large changes can get an experimental stronger or softer delivery cue. Scoring runs locally during dictation without a GPU. See [the public speech experiment](docs/VOICE-CUES.md#what-the-public-speech-experiment-tested) for results and limits.

Optional desktop labels let you check whether your delivery resembles a previous example. Use **Voice cues** after dictating to label the latest sample. Matching needs 6 ordinary samples marked **Neutral** and 6 with another label. The add-on checks newer examples before reporting a possible match. A match cannot establish mood or intent.

The browser keeps up to 96 sets of measurements and optional labels. It groups known inputs by a local microphone alias. The stock phone app reports the recording device but does not identify a headset or built-in microphone. **Reset profile** clears browser samples and aliases. Other people using the same input and profile share its baseline. T3 still sends audio to your chosen transcription destination.

**Save recordings** covers desktop dictation and the phone relay on this computer. Desktop saves the audio and both transcript versions when T3 adds dictation to a draft. It also keeps measurements, available word timings and labels. The phone relay saves eligible audio and the returned text after successful transcription, even if you never tap Send. Both skip cancelled recordings. The archive is an unencrypted SQLite file under your operating system account at `%LOCALAPPDATA%\dat3uzzo\dictation\archive.sqlite`. It drops the oldest entries to stay within 512 MiB and 1,024 recordings. **Stop saving** leaves existing recordings intact. **Erase archive** deletes the recordings, texts, archived labels, voiceprints, the last speaker lesson and the trained classifier. Use both erase controls for a full reset. Notes in chat history remain there.

The archive and word timing switches start off on a new installation. When either is on, the add-on streams audio to the helper on this PC. **Disable word timing** reduces CPU use. No extra transcription service receives audio. For setup and training requirements see [Voice cues](docs/HOW-IT-WORKS.md#voice-cues).

The browser add-on runs in the T3 web and desktop chat composer. It skips unrelated inputs, slash commands and microphone tests. For the phone app, see [Phone dictation](docs/HOW-IT-WORKS.md#phone-dictation). For an existing local recording, run `node tools/voice-cues.cjs recording.wav` with FFmpeg on PATH. An optional second argument names a transcript file for pace. This command runs without the browser profile.

To check it, dictate a sentence, paste a paragraph and dictate again. Send the message. Click the waveform on desktop or tap **Voice** on the paired phone to inspect both takes.

### Long dictation

Use the T3 microphone as usual. **Long dictation** applies to regular dictation and screen recordings. It keeps one microphone session, one cleanup step and one draft insertion. For cloud transcription and Apple Speech, completed five-minute batches go to the selected destination while you speak. Local batch transcription splits the audio when you stop. If a batch fails, T3's retry can reuse completed batches.

On T3 v0.1.15, the microphone processor stops every five minutes. The add-on switches to the next processor on the same input. A busy client can miss a moment of audio during that switch. Local streaming on that version switches to batches after five minutes. Newer clients keep native streaming throughout.

Cloud destinations may charge per request. Discarding a take cannot recall batches already sent. To use T3's original microphone behavior, switch off **Long dictation** in **Settings > General > daT3uzzo** and reload.

### Screen recorder

On Windows, run `ffmpeg -h filter=gfxcapture`. Use a build with `hwnd`, `hmonitor` and the libx264 encoder on the helper's PATH. Restart the helper after updating it. Enable **Settings > General > daT3uzzo > Screen recorder** and reload T3. The controls work on the local desktop and localhost, in a chat that accepts file attachments.

On macOS, install FFmpeg with AVFoundation and libx264 on the helper's PATH. Grant permission in **System Settings > Privacy & Security > Screen & System Audio Recording**. With the Xcode command line tools (`xcode-select --install`) on macOS 13 or later, the helper also records single app windows and system audio through ScreenCaptureKit, with no loopback device. It compiles a small native program for this once, during `install` or at its first start. `status` shows `capture: app windows and system audio` when it is ready. Without the tools, the helper records displays only, and system audio needs a loopback input such as BlackHole. Without either, the picker disables both system audio switches. Microphone dictation works independently.

On Linux X11, install FFmpeg with `x11grab` and libx264, `xrandr` for displays, and `wmctrl` or `xwininfo` for windows. System audio uses the PulseAudio or PipeWire monitor of the default output (`pactl`).

On Wayland, open T3 Code in a browser with screen sharing support. The browser asks which screen, window or tab to share when you start recording. This also applies to remote pages and browsers on a Mac or Linux machine without the local capture tools. Shared audio depends on the browser and the source. The desktop app has no browser sharing fallback.

Click the camera next to Attach to record the main display. Open the arrow for **Monitors** or **Apps**. Pick a thumbnail to swap it with the large preview. The chevron beside the thumbnails opens a searchable list of the remaining sources. Selection order lasts while the composer stays mounted. If a window closes, choose a new source.

The picker uses T3's theme, glass and scrollbar. Install the Windows dependencies in `requirements.txt` for Pillow previews. Opening the picker or changing sources requests local stills for up to six visible choices. Closing it clears the images. A window that blocks previews may show its icon instead.

**Microphone and dictation** uses T3 Voice to put your words in the draft. Only this input contributes to Voice cues and words per minute. Turn it off to record without dictation.

**System audio** starts off. The helper records the output from all apps routed to that device, even during single-window capture. The MP4 keeps microphone and system sound on separate audio tracks. Players may play only the first track. Sound from speakers can still reach a physical microphone.

**Transcribe system audio** starts off. Click it to enable both system audio and transcription. Turning off System audio pauses transcription. Turning it back on restores your last transcription choice while the composer stays mounted.

When enabled, transcription sends playback to your T3 Voice destination. Recording splits each channel at pauses and transcribes the resulting audio segments. Requests can start during capture. A cloud destination may charge per request. Your usual microphone dictation stays at the top of the draft.

After Stop, **Recording timeline** shows the original microphone and system replies in time order. Each quoted line has a source and approximate start and end times measured from the beginning of the recording. With multiple clips it also shows the clip number and the position within that clip. Overlapping ranges show when both channels were active. The times come from sound levels and sample counts. Noise can trigger detection, quiet words can be missed and several people can share the system channel.

**Send** during a recording stops it, waits for the clips and the dictation, and sends them in one message. If dictation fails or footage is missing, the message stays in the draft. Discarding the recording also cancels that send.

Press Stop instead of Send to review the timeline first. It can contain wording that dictation cleanup changed. Removing the video leaves the quoted text in the draft. If the editor cannot fit the timeline, the recorder attaches a text file instead. A failed playback transcription leaves the video available and shows a warning.

Recording continues across five-minute boundaries. The helper keeps one capture open and splits the video into 4½-minute clips. The browser can split earlier to stay under the file size limit. Stop adds the clips in order. Recording ends when the draft reaches T3's attachment limit. Switching drafts or clicking the cross discards the video. The helper removes temporary files when the session ends. T3 can store or upload staged attachments to the selected environment.

The recorder uses Windows Graphics Capture through [FFmpeg](https://ffmpeg.org/ffmpeg-filters.html#gfxcapture) and the existing audio library. It leaves SnapShot and its shortcut alone. T3 includes local frame inspection guidance with the attached clip. On every platform it asks the agent to burn each sampled frame's clip time into the image, with FFmpeg's `drawtext` or, where FFmpeg lacks it (for example Homebrew's build on macOS), another local tool such as Python Pillow. A provider needs file and image access to follow it.

To test the recorder, choose a display with no private content or a test window where supported. Start with both audio inputs off. Stop and check the clip in the draft, then discard it. Test dictation and playback separately if you want to send audio to the configured transcription service.

### Sidebar peek

- Close the main sidebar, then point at its button in the top left corner. The sidebar slides in over the page, and the page under it does not move.
- It slides away when the pointer leaves the sidebar and the button, after you open a thread or another page from it, or on Esc.
- It stays while you type in one of its fields (the search, a thread's new name) and while a menu opened from it is open.
- A click on the button, or its shortcut, still opens the sidebar for good. A peek never changes the sidebar state that T3 Code saves.
- It works with a mouse, in the wide layout (768 px and wider), where T3 Code keeps the closed sidebar on the page.
- The slide takes 150 ms, or T3 Code's panel animation time when that setting is on. With reduced motion there is no slide.

## Install on Windows (2 minutes)

You need T3 Code (Stable or Nightly), [Python](https://www.python.org/downloads/) 3.11 or later, and [Git](https://git-scm.com/download/win).

```
git clone https://github.com/daTuzzo/daT3uzzo
cd daT3uzzo
py -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m dat3uzzo install
```

Then press **Ctrl+R** in T3 Code once.

`install` does 4 things:
1. It adds the loader block to T3 Code's page: in the desktop app's `server.asar`, and in each server version under `~/.t3/runtime/versions/`.
2. It adds `daT3uzzo.lnk` to your Startup folder, so the helper starts when you log in.
3. It adds two desktop shortcuts, "daT3uzzo off" and "daT3uzzo on" (see [the off switch](#turn-add-ons-on-and-off)).
4. It starts the helper.

Check it with `.venv\Scripts\python -m dat3uzzo status`.

### The key for read-aloud

Read-aloud uses the OpenAI key that you save in T3 Code for dictation. In T3 Code, open **Settings > Voice**, choose OpenAI and save your key. T3 Code keeps it in `~/.t3/userdata/secrets/`, and the helper reads it from there for each request. A key saved as a 1Password reference also works when the 1Password CLI (`op`) is installed.

To use another service, or a key only for read-aloud, open **Settings > Voice > Read aloud** and save a separate key there. The helper keeps it in Windows Credential Manager. The page never shows a saved key again.

### Let an agent install it

[docs/INSTALL-FOR-AGENTS.md](docs/INSTALL-FOR-AGENTS.md) is a step-by-step procedure for a coding agent. Paste this line into your agent:

```
Install daT3uzzo for T3 Code on this computer: follow https://github.com/daTuzzo/daT3uzzo/blob/main/docs/INSTALL-FOR-AGENTS.md step by step, and never read or print my API keys or the daT3uzzo token.
```

## Where it works

T3 Code has two copies of its page. The desktop app serves one from inside its app archive (`server.asar` on Windows, `app.asar` on macOS and Linux). The T3 server serves the other to browsers, from `~/.t3/runtime/versions/<version>/client/index.html` (or `$T3CODE_HOME` instead of `~/.t3`). On Windows, the helper patches `server.asar` in place by default; on macOS, Linux, or Windows if you opt in, it can instead build a [custom frontend folder](#custom-frontend-mode) that T3 Code loads natively.

| Place | Works | How it was tested |
|---|---|---|
| Desktop app, Windows, Nightly | Yes | On the author's PC: `status` shows the desktop app as patched, and read-aloud runs in it. Custom frontend mode also works as an opt-in alternative. |
| Desktop app, Windows, Stable | Yes, not run | T3 Code's packaging config and a unit test for the Stable file names. Stable is `T3 Code (Beta).exe` and Nightly is `T3 Code (Nightly).exe`. Both have the same app id, so both install to `%LOCALAPPDATA%\Programs\t3code`, and installing one replaces the other. |
| Browser, T3 server on the same PC | Yes | Headless Chrome on `http://127.0.0.1:3773`: the page came with the loader block, the add-ons loaded, and `/settings` answered. |
| Browser, T3 server on another machine | Yes, with setup | Stand-in pages and headless Chrome: an allowed origin loads the add-ons, a refused origin gets nothing. Needs `allow-origin` and the userscript or the browser extension, see [docs/HOW-IT-WORKS.md](docs/HOW-IT-WORKS.md#t3-code-on-another-machine). |
| Hosted app `https://app.t3.codes` | Should work, not tested | It sends no Content-Security-Policy, so the userscript can run there. Same setup as another machine. |
| Desktop app, macOS | Yes, custom frontend | On a MacBook Pro (Apple silicon) with macOS 27.3 and Stable 0.1.16: the folder was approved in **View > Use Custom Frontend...** and the add-ons loaded. The recorder made real clips of a display and of a single app window, each with a System audio track and no loopback device. Built and verified the client and unpacked assets from the official 0.1.16 arm64 app on Windows too. The signed app stays intact. |
| Desktop app, Linux | Custom frontend, pending native test | Built and verified the client from the official 0.1.16 amd64 deb on Windows. AppImage extraction has fixture tests. Linux desktop recording still needs a native test. |
| Browser, T3 server on Linux or macOS | Pending native test | Start the helper at login with `python -m dat3uzzo serve`. |
| T3 Code mobile app | Optional [desktop relay](docs/HOW-IT-WORKS.md#phone-dictation) | Use the T3 microphone with the paired PC. With chat routing on, tap **Voice** on a sent message. |
| Phone browser | No desktop helper | A phone's `127.0.0.1` is the phone. |

### Custom frontend mode

Use [T3 Code Stable 0.1.16](https://github.com/pingdotgg/t3code/releases/tag/v0.1.16) or later, or Nightly 0.1.16-nightly.20261208.5927 or later. Older versions lack **View > Use Custom Frontend...**. On older Linux releases, use the browser or update T3 Code. On older Macs, use the launcher below.

daT3uzzo copies your installed T3 Code web client into a separate folder and adds the same loader that `patcher.py` writes. Once you approve that folder, open T3 Code from its usual icon.

For a new macOS or Linux installation, run these commands from the daT3uzzo checkout with Python 3.11 or later.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m dat3uzzo install
```

If the installer printed a frontend folder, go to step 2 below. Use `.venv/bin/python` for the remaining commands unless you have activated the virtual environment. The helper starts during installation. For later logins, start it with `.venv/bin/python -m dat3uzzo serve`.

- On **Windows**, in-place `server.asar` patching stays the default. Run the command below only if you want custom frontend mode instead.
- On **macOS** and **Linux**, `install` builds the custom frontend folder when it finds a compatible T3 Code app.
- On **macOS**, open **T3 Code with daT3uzzo** in `~/Applications` to start the helper and open the app. You can also run `.venv/bin/python -m dat3uzzo launch`. On current versions, follow the setup below once. The normal Dock icon works while the helper runs.
- For a Linux AppImage, open T3 Code first so the helper can read the mounted app. To read a closed AppImage, install `squashfs-tools` for `unsquashfs`. The helper does not execute the AppImage.

One-time setup:

1. Build the folder from your installed T3 Code app:
   ```
   python -m dat3uzzo frontend
   ```
   If T3 Code lives in a custom path or is an AppImage file elsewhere, pass `--app <path>` once (for example `python -m dat3uzzo frontend --app ~/Applications/T3-Code-Nightly-x64.AppImage`). The command prints the built folder path (`%LOCALAPPDATA%\dat3uzzo\custom-frontend` on Windows, `~/.local/share/dat3uzzo/custom-frontend` on macOS and Linux).
2. In T3 Code, open **View > Use Custom Frontend...** (on Windows and Linux, press **Alt** to show the menu bar).
3. Paste or browse to that folder, then click **Trust and Use**. daT3uzzo never edits T3 Code's `desktop-settings.json` for you.
4. Keep the helper running (`python -m dat3uzzo serve`). When T3 Code updates to a new version, the helper rebuilds the folder from the new installed app and replaces `index.html` last so T3 Code reloads on its own.

Check status with `python -m dat3uzzo frontend status`, stop automatic rebuilds with `python -m dat3uzzo frontend disable`, or remove the folder with `python -m dat3uzzo frontend clean`. To return to T3 Code's built-in page at any time, even if the window is blank or broken, choose **View > Restore Bundled Frontend** in T3 Code's native menu.

To verify a Mac install, check **Settings > General > daT3uzzo** for **Custom frontend** and **Check for updates**. Open T3 Code from the Dock again and confirm that `.venv/bin/python -m dat3uzzo frontend status` still reports `active in T3 Code`.

#### Older Mac releases

On Stable 0.1.15 or an older Nightly without the menu, skip the folder setup. Open **T3 Code with daT3uzzo** each time. If T3 Code is already running, the launcher asks before reopening it. The launcher keeps a private pipe open for that session. Closing the pipe quits the app. Restarting the helper leaves the pipe alone.

After upgrading T3 Code, open the same launcher. It detects the new version and shows the folder setup if needed. It leaves an open T3 Code session running. Use `.venv/bin/python -m dat3uzzo status` to check the launcher and frontend.

## Turn add-ons on and off

- **In T3 Code**: Settings > General > daT3uzzo. Each switch reloads the page.
- **From a terminal**, in the daT3uzzo folder:
  ```
  .venv\Scripts\python -m dat3uzzo ui status
  .venv\Scripts\python -m dat3uzzo ui off
  .venv\Scripts\python -m dat3uzzo ui on
  .venv\Scripts\python -m dat3uzzo ui mod t3-read-aloud off
  ```
- **When T3 Code's page is broken**: double-click the **daT3uzzo off** shortcut on the desktop (Windows), run `python -m dat3uzzo ui off`, or edit `%LOCALAPPDATA%\dat3uzzo\ui.json` (`~/.local/share/dat3uzzo/ui.json` on macOS and Linux) and set `"enabled": false`, then reload T3 Code (Ctrl+R or Cmd+R). In custom frontend mode, **View > Restore Bundled Frontend** in T3 Code's native menu is the T3-side fallback that switches back to the built-in UI even if the page cannot load.

When the master switch is off, the helper still sends the switches page but no add-on. A client patch goes back to T3 Code's original files at the next T3 Code restart.

## Updating daT3uzzo

daT3uzzo tracks `origin/main` (or the default branch of `origin`) in your Git clone.

- **In T3 Code**: open **Settings > General > daT3uzzo**. The **Updates** row shows the current commit (short SHA and date), the available commit when one is ready, a short list of new commit subjects, and the result of the last update.
  - Click **Check for updates** to fetch `origin` and see what is new without changing any files.
  - Click **Update now** to pull the update, reinstall changed dependencies, and restart the helper. Press **Cmd+R** on macOS or **Ctrl+R** on Windows and Linux to reload the add-ons.
- **From a terminal**, in the daT3uzzo folder:
  ```
  .venv\Scripts\python -m dat3uzzo update --check
  .venv\Scripts\python -m dat3uzzo update
  ```
- **Automatic updates**: turn on **Update daT3uzzo automatically** in **Settings > General > daT3uzzo** (off by default). When on, the helper checks when T3 Code itself updates and about once a day. It applies an update only when no add-on is busy (for example, no screen recording, read-aloud speech, voice dictation, voice training, or client patch build in progress).
- **How to know an automatic update happened**: open **Settings > General > daT3uzzo** to see the updated commit, the timestamped **Last update** line marked `automatic`, and the list of commits that changed. You can also run `.venv\Scripts\python -m dat3uzzo status` or read `%LOCALAPPDATA%\dat3uzzo\dat3uzzo.log`.

How an update runs safely:
- It runs `git fetch origin` and fast-forwards only to `origin/<default branch>`.
- If `requirements.txt` changed, it reinstalls Python dependencies into the clone's `.venv`. If `dat3uzzo/package-lock.json` changed, it runs `npm ci` in `dat3uzzo/`.
- It verifies that the updated Python code imports cleanly, then restarts only the helper (T3 Code is not restarted). If any step fails after the pull, it reports why and keeps the helper running on the code it already has.
- It refuses and explains why whenever the clone has uncommitted changes, untracked files, sits on a branch other than the default, has a detached HEAD, or has local commits not on `origin`. It never stashes, resets, merges, or discards anything.

## Write a new add-on

### A browser add-on

Add one file to `web/`. Its name is its id. Two header lines give its label and description in Settings:

```js
// @mod-label Copy as plain text
// @mod-desc  Adds a button that copies a reply without markdown.
(() => {
  "use strict";
  // Your code runs in T3 Code's page. window.__DAT3UZZO__ holds the helper's port and token.
  console.log("hello from my add-on");
})();
```

Press Ctrl+R in T3 Code. The add-on shows up in Settings with its own switch, with no change to the helper. Each add-on runs in its own error guard, so a broken add-on stops only itself. Use T3 Code's own markup and class names, and let every hook fail quietly when T3 Code changes.

### A helper add-on

A helper add-on is a feature of the Python helper: an endpoint, or a background job. Declare it once in `HELPER_MODS` in `dat3uzzo/ui.py`, then check its switch before it acts:

```python
# dat3uzzo/ui.py
HELPER_MODS = {
    "t3-read-aloud": ("Read aloud (text to speech)", "The /speak endpoint ..."),
    "word-count": ("Word count", "GET /word-count returns the number of words in a text."),
}

# dat3uzzo/server.py, in _route()
if url.path == "/word-count":
    if not _token_ok(url.query):
        return _response(HTTPStatus.FORBIDDEN, b"forbidden\n", "text/plain")
    off = _switched_off("word-count")  # 503 while its switch or the master switch is off
    if off:
        return off
    text = (parse_qs(url.query).get("text") or [""])[0]
    return _response(HTTPStatus.OK, str(len(text.split())).encode(), "text/plain")
```

An id that is both a `web/<id>.js` file and a `HELPER_MODS` entry is one add-on with one switch. Restart the helper after a Python change: `.venv\Scripts\python -m dat3uzzo restart`. It does not touch T3 Code.

## Client patches (advanced, optional)

A client patch is a T3 Code commit that changes T3 Code's own page files. The helper builds T3 Code's web client with the commit for your installed version, then swaps the rebuilt `server.asar` in while T3 Code is closed. It does this again by itself for each new T3 Code version. Windows desktop app only.

You need Git, Node.js and a clone of T3 Code's repo. A new install has no client patches. For a separate client patch, start with a clone.

```
git clone https://github.com/pingdotgg/t3code C:\src\t3code
git -C C:\src\t3code remote add fork https://github.com/daTuzzo/t3code
```

In `%LOCALAPPDATA%\dat3uzzo\client-patches.json`, set `repo` to your clone. Each entry in `patches` needs a distinct `id` and a `commits` array of commit hashes available in the clone. The helper skips the former Usage and Lineage commits when their matching browser scripts are present. It keeps other registrations.

```json
{
  "repo": "C:\\src\\t3code",
  "patches": []
}
```

The patch gets a row in Settings > General > daT3uzzo with its status. A build takes about 5 minutes, at idle priority. The swap waits until T3 Code is closed, or the row's **Restart T3 now** button closes T3 Code gracefully and opens it again. The helper backs up the original `server.asar` first and never overwrites a backup. [docs/HOW-IT-WORKS.md](docs/HOW-IT-WORKS.md#client-patches) has the details.

So that the patched page stays after an update:
- **Build ahead.** About every 30 minutes, the helper runs `git ls-remote --tags --refs origin` in the clone and finds the newest release tag of your channel (Nightly `v<x.y.z>-nightly.<date>.<run>`, Stable `v<x.y.z>`). If it is newer than your installed version, the helper builds the patch for it before you install it. The release's own `server.asar` comes from its installer: the updater's download when it is there, else the GitHub release asset. Both are checked against the release's SHA-512. The helper keeps the 2 newest staged builds per channel, plus the installed version's. A version whose build failed is skipped, and its row shows why.
- **Right after an update.** When T3 Code starts on a version that the helper has not seen running before, and the patch for that version is staged, the helper restarts T3 Code once, the graceful way: you see one quick blink. If the patch is not staged yet, the helper builds it and restarts T3 Code once it is ready, but only within 15 minutes of the start. After that, it waits for your next restart and shows the **Restart T3 now** button. The helper never restarts T3 Code at any other time.

## Uninstall

```
.venv\Scripts\python -m dat3uzzo uninstall
```

It stops the helper, puts back T3 Code's original files, removes the Startup and desktop shortcuts, and asks before it deletes the saved audio (`--keep-cache` keeps it). When a client patch is swapped in, close T3 Code first. Then press Ctrl+R in T3 Code and delete the folder.

## Privacy and safety

- The helper listens on `127.0.0.1` only. Nothing on your network can reach it.
- Each speech, settings or switch request needs a random token. `install` writes the token into T3 Code's page, so other local web pages cannot use your keys or change a setting.
- Every request, WebSockets included, first passes an `Origin` check. Pages from other origins get a 403 unless you allow them with `allow-origin`.
- The helper reads a key only for the request that needs it. It never logs a key and never sends one to the page. A separate key lives in Windows Credential Manager (macOS Keychain, Secret Service on Linux), never in a plain file.
- The reply text goes only to the voice service you chose. The log records sizes, timings and the service name, not reply text.
- Saved audio holds your spoken replies on your PC in `%LOCALAPPDATA%\dat3uzzo\cache`, readable by your Windows account. Settings sets its size or clears it.
- The desktop patch edits one file inside `server.asar` at its exact byte size, after a backup. It refuses to patch when the app enforces archive integrity, or when the page is not the one the archive records.

## Contributing

Issues and pull requests are welcome. Before a pull request:

```
.venv\Scripts\python -m unittest discover -s tests
```

The tests use local fakes for every voice service, key and T3 Code install, so they cost nothing. Keep one add-on per file, with no build step. Never commit a key, a token or text from a real chat: `eval/samples/` holds made-up replies for testing.

## Upstream

T3 Code is made by [pingdotgg](https://github.com/pingdotgg/t3code). daT3uzzo is not part of it. When an add-on is good enough, the plan is to offer it upstream. The first merged change from this work: [pull request #41730](https://github.com/pingdotgg/t3code/pull/41730), "automatic port selection checks the address the server binds", which fixes [issue #41729](https://github.com/pingdotgg/t3code/issues/41729).

## Licence

[MIT](LICENSE), copyright 2026 daTuzzo. The Python libraries are used unmodified: `websockets` (BSD-3-Clause), `num2words` (LGPL-2.1), `lameenc` (LGPL-3.0-or-later), `keyring` (MIT), `miniaudio` (MIT) and `py7zr` (LGPL-2.1-or-later). Icons: Lucide (ISC).
