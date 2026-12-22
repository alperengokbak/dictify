<p align="center">
  <img src="assets/icon.svg" width="128" height="128" alt="Dictify logo">
</p>

<h1 align="center">Dictify</h1>

<p align="center">A macOS menu bar app for push-to-talk dictation in Turkish and English, fully on-device (Whisper for transcription, a local Ollama model for cleanup).</p>

## Quick Start

For a brand-new machine, in order:

1. **Clone this repo:**
   ```bash
   git clone https://github.com/alperengokbak/dictify.git
   cd dictify
   ```
2. **Run the installer** — installs Homebrew packages, the Ollama cleanup model, the Whisper transcription model, a Python virtualenv, builds `Dictify.app`, and installs it to `/Applications`. Also asks if you want it to launch automatically at login.
   ```bash
   chmod +x install.sh
   ./install.sh
   ```
   Requires [Homebrew](https://brew.sh) already installed. Downloads a few hundred MB to ~1.5GB (mostly the Whisper model), so it can take a few minutes on a slow connection.
3. **Grant permissions** the first time macOS prompts you (Microphone, then Accessibility) — see [Required macOS permissions](#required-macos-permissions) if a prompt doesn't appear or paste doesn't work.
4. **Try it:** press `⌃⌥⌘D` (the default hotkey) to start recording, speak, press it again to stop — the cleaned-up transcript pastes into whatever's focused, and you'll hear a short "Tink"/"Pop" cue on start/stop.

Everything below is reference detail for each of these steps.

## Install

```
./install.sh
```

This installs `whisper-cpp`, `ollama`, and `portaudio` via Homebrew, starts the Ollama service, pulls the `qwen2.5:3b` cleanup model, downloads the Whisper large-v3-turbo multilingual model, sets up a Python virtualenv with the required packages, builds `Dictify.app` and installs it to `/Applications`, and offers to set up launch-at-login. You don't need to separately do the manual build/install/launch-agent steps documented below — this one script does all of it.

## Run

**`install.sh` already builds and installs `Dictify.app` for you on a fresh setup.** The commands below are for rebuilding manually after a code change, without re-running the whole installer.

macOS ties permission prompts and grants (Microphone, Accessibility) to an app's identity — a bare Python process either shows up as "python3.11" in System Settings instead of "Dictify", or can fail to trigger the permission prompt at all. Build it with:

```bash
.venv/bin/python -m pip install -r requirements.txt
./scripts/build_app.sh
launchctl bootout gui/$(id -u)/local.dictify   # or quit Dictify from its menu
rm -rf /Applications/Dictify.app
mv dist/Dictify.app /Applications/Dictify.app
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.dictify.plist   # or open the app
```

Then open `Dictify.app` from `/Applications` (findable via Spotlight/Launchpad like a normal app).

The app is a complete copy of the code and its packages, signed with your Apple certificate if you have one, with Hardened Runtime. That matters because macOS gives the Microphone and Accessibility permissions to the app: if it ran editable files from this folder, any program that can change those files could use the permissions. A code change therefore needs a new build. Without an Apple certificate, macOS asks for both permissions again after every build.

It stays a menu-bar-only app (`LSUIElement` in its `Info.plist`) — no Dock icon, no Cmd+Tab entry, opening it just puts the 🎙 in the menu bar. It also refuses to launch a second copy if one (e.g. the LaunchAgent's) is already running.

The app lives in the menu bar. Press the hotkey once to start recording, press it again to stop; the transcript is cleaned up and pasted into the frontmost app automatically. A small floating waveform indicator appears near the bottom of the screen while recording, showing your live voice level, and disappears the moment you stop — it doesn't steal keyboard focus from whatever you're dictating into.

**For development only:** `.venv/bin/python dictate.py` runs the code directly. If you need a real app while working on the code, `.venv/bin/python setup.py py2app -A` builds `Dictify Dev.app`, which runs the files in this folder. It has its own bundle ID (`local.dictify.dev`) and its own permissions. Only allow it while you need it.

## Required macOS permissions

- **Microphone** — needed to record audio.
- **Accessibility** (macOS 27.3 and later: **System & App Protection Override**) — on macOS 27.3 and later you add it yourself: System Settings → Privacy & Security → System & App Protection Override → **+** → Dictify, then allow it for all apps, because Dictify pastes into whichever app is in front. It is needed for simulating the paste keystroke into the frontmost app. Without Accessibility access, the simulated paste silently does nothing even though recording, transcription, and cleanup all still succeed — you'll get a correct transcript on the clipboard with no visible error, so if pasting never happens, check this first. (The global hotkey itself is registered via macOS's native Carbon hotkey API and does not need Accessibility access.)

Grant both under System Settings > Privacy & Security. If you run Dictify via `Dictify.app` (directly or through the LaunchAgent), grant permission to "Dictify" itself — it's a real app bundle with its own identity, not a bare interpreter, so the permission entry is named "Dictify" rather than "python3.11".

## Launch at login

`install.sh` already offers to set this up for you (it asks the first time you run it, and silently keeps it in sync on later re-runs). To do it manually instead, install it as a per-user LaunchAgent:

```bash
sed "s|__LOG_DIR__|$HOME/Library/Logs|" local.dictify.plist.template > ~/Library/LaunchAgents/local.dictify.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.dictify.plist
```

It restarts automatically if the app crashes (`KeepAlive` with `SuccessfulExit: false`), but not after you quit it deliberately via the menu bar's Quit item. Logs go to `~/Library/Logs/dictify.log` and `.err.log`.

Once loaded, it shows up in **System Settings → General → Login Items → Allow in the Background**, where you can toggle it on/off. That toggle is enable/disable only — to change what it actually runs, edit the plist and reload it:

```bash
launchctl bootout gui/$(id -u)/local.dictify
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.dictify.plist
```

To remove it entirely: `launchctl bootout gui/$(id -u)/local.dictify && rm ~/Library/LaunchAgents/local.dictify.plist`.

## Configuration

Settings live in `~/.config/dictify/config.json` and are created with defaults on first run. Most of them can be edited from the menu bar's **Preferences...** window (hotkey, Whisper model size, glossary, silence thresholds, history limit, cleanup/history toggles, sound toggle) instead of hand-editing the file.

### Hotkey

Default is Control+Option+Command+D (`<ctrl>+<alt>+<cmd>+<d>`) — three modifiers plus a key is deliberately unusual to minimize the chance of colliding with an existing app or system shortcut. The hotkey is registered with macOS's native Carbon hotkey API (`RegisterEventHotKey`), the same mechanism Spotlight and apps like Alfred and Rectangle use — it's consumed system-wide before it ever reaches the frontmost app, so unlike a plain key-event listener, nothing leaks into whatever you're typing into. That also means it needs a real, non-modifier key: exactly one of `<a>`–`<z>`, `<0>`–`<9>`, `<f1>`–`<f20>`, `<space>`, `<tab>`, `<return>`, `<escape>`, `<delete>`, or an arrow key (`<left>`/`<right>`/`<up>`/`<down>`), plus any combination of `<ctrl>`, `<alt>`, `<cmd>`, `<shift>` modifiers — modifier-only combos (e.g. just `<ctrl>+<alt>`) are no longer supported, since Carbon's hotkey manager has no way to represent them. Easiest way to set one is **Preferences... → Set Shortcut...**: hold your modifiers, press the key, done.

### Mouse button

A spare mouse button can record too: **Preferences... → Mouse button → Button 4 (back)** or **Button 5 (forward)** (`"mouse_button": 4` or `5` in the config; `0` = off, the default). It follows the same Recording Mode as the hotkey: click to start and click to stop in Toggle, hold to record in Push-to-Talk. With the Accessibility permission (which pasting already needs), the click is swallowed, so a browser doesn't also go back or forward; without it, recording still works but the click also reaches the app under the pointer.

### Cancel a recording

Press **Escape** while recording (🔴) to cancel — the audio is discarded before it ever reaches Whisper, cleanup, the clipboard, or history. Works in both Toggle and Push-to-Talk mode; in Push-to-Talk, hold the record hotkey down and press Escape while still holding it. A distinct system sound ("Basso") plays so a cancel is unmistakable from a normal stop.

Escape isn't claimed globally the way the record hotkey is — it's only registered for the few seconds a recording is actually in progress, so it behaves completely normally everywhere else (closing dialogs, exiting Vim insert mode, etc.) the rest of the time. Not configurable, and there's no menu item for it either — it's meant to be a single fast keypress while your hands are already at the keyboard mid-dictation.

### Recording mode

Toggle (press to start, press again to stop) or push-to-talk (hold to record, release to stop) — switchable live from the menu bar's "Recording Mode" submenu.

### Sound feedback

Dictify plays a short system sound on every recording start ("Tink") and stop ("Pop"), so you can tell it's listening without looking at the menu bar icon. Controlled by the "Play sound on start/stop" checkbox in Preferences' **Feedback** section (config key `sound_feedback_enabled`, on by default).

### Language and style

Language can be forced to Turkish or English (instead of per-utterance auto-detect) from the "Language" submenu. Cleanup tone can be set to Default, Professional, or Casual from the "Style" submenu.

Auto-detect chooses between Turkish and English only, separately for every recording. In a test on 34 recordings with the language changing every time, it made exactly as many word errors as the right fixed language. It takes about 0.8 seconds longer, or 1.5 when the language just changed.

Turkish text never goes to the cleanup model, and Style has no effect on it: the small local model damages correct Turkish. Only hesitation sounds ("ııı", "eee", "hmm") are removed; Whisper already writes the punctuation.

### Glossary

`"glossary"` is a list of proper nouns and jargon you say often (names, project/tool names, etc.) that speech-to-text tends to mangle:

```json
"glossary": ["Kubernetes", "PyQt", "Grafana"]
```

It's used two ways: as a hint to Whisper during transcription, and as a reference list the cleanup step uses to fix a misheard word back to the correct spelling — it won't rewrite words that are already correct or unrelated. Empty by default; edit it from **Preferences...** (one term per line) or directly in `config.json`.

### Per-app profiles

`"app_profiles"` lets the application you're dictating into decide the Style, Language, and cleanup setting automatically, so you stop switching them by hand. Empty by default — with no rules configured, nothing about dictation changes.

```json
"app_profiles": [
  {
    "bundle_ids": ["com.apple.Terminal", "com.googlecode.iterm2"],
    "overrides": {"cleanup_enabled": false}
  },
  {
    "bundle_ids": ["net.whatsapp.WhatsApp"],
    "overrides": {"style": "casual", "language": "tr"}
  },
  {
    "bundle_ids": ["com.apple.mail"],
    "overrides": {"style": "professional"}
  }
]
```

Rules are checked in order and the first match wins. One rule can cover several apps, which is what you want for terminal emulators — they all deserve the same treatment. Only three keys can be overridden: `style` (`default`/`professional`/`casual`), `language` (`auto`/`tr`/`en`), and `cleanup_enabled`. Anything else in an `overrides` block is ignored, so a profile can't repoint the Whisper model or change your hotkey.

The profile is resolved when recording *starts*, using whichever application is frontmost at that moment — cleanup runs before the paste, so the decision has to be made up front. If you switch apps mid-dictation, the text is styled for the app you began in and pastes wherever focus ended up.

Note that a profile applies the rule you wrote; it doesn't detect anything. Setting WhatsApp to `"language": "tr"` forces Turkish there — if you sometimes speak English in that app, leave `language` out of the rule and let auto-detect do its job.

To find an application's bundle identifier:

```bash
osascript -e 'id of app "Slack"'
```

Matching is on bundle identifier only — Dictify never reads window titles, which is what keeps this from needing a Screen Recording permission on top of the ones it already asks for.

Anything Dictify can't determine falls back to your global settings: an app with no rule, a failed lookup, or a malformed entry all dictate exactly as they would without profiles.

### History

Every dictation's raw and cleaned text, with timestamp/language/style, is logged locally to `~/.config/dictify/history.jsonl` (on by default — `"history_enabled": false` in Preferences turns it off). "Show History" in the menu bar opens a readable, most-recent-first view; "Clear History" wipes it, along with that view. The folder can only be opened by your own account.

### Last transcript

The menu bar always shows a "Last: …" item with a truncated preview of your most recent dictation — this works even if `history_enabled` is turned off, since it's tracked independently of history logging. Click it to copy the full text to the clipboard. Before your first dictation it reads "Last: (none yet)" and is unclickable.

### Transcribe File...

Transcribes an existing audio or video file instead of live speech — pick one from the "Transcribe File..." menu item (anything ffmpeg can decode: mp3, mp4, m4a, mov, wav, etc.). Saves a `.txt` next to the input file and opens it (as `name 2.txt` if `name.txt` already exists, so no file is ever overwritten), and logs it to History like a normal dictation.

### Background transcription server

Loading the Whisper model takes a second or two, and paying that on every single dictation adds up. So from your first dictation onwards, Dictify keeps a `whisper-server` process alive in the background with the model already resident — every dictation after that skips the reload. It starts on demand (nothing is running until you actually dictate), and stops itself after 10 minutes with no dictation. It's also stopped when you quit Dictify or change the Whisper model in **Preferences...**.

The trade-off is memory: while that process is alive it holds the whole model, so expect roughly your model's size in extra RAM — about 1GB for the default turbo model. If you'd rather not have that sitting there between dictations, quit Dictify or just wait out the 10-minute idle timeout.

Only Dictify can use the server. It listens on this Mac only, and every start gets a new random port and a new secret address, so a web page can't find it. Before sending a recording, Dictify checks that the program behind the port is the one it started itself, so no other program gets your voice. The server also runs in a macOS sandbox: it can read the chosen model but no other personal files, and it can't go online. The server, `whisper-cli` and `ffmpeg` run without Dictify's Microphone and Accessibility permissions.

If the server can't be started for any reason, transcription quietly falls back to the original one-shot `whisper-cli` run — you lose the speed-up, not the feature. That fallback is noted in `~/Library/Logs/dictify.err.log` if you ever want to check whether it's happening.

## License

MIT — see [LICENSE](LICENSE).

Dictify depends on several external tools that are installed separately (via `install.sh`/Homebrew/pip) rather than bundled in this repo, each under its own license: [whisper.cpp](https://github.com/ggerganov/whisper.cpp) (MIT), [Ollama](https://github.com/ollama/ollama) (MIT), [ffmpeg](https://ffmpeg.org/legal.html) (LGPL/GPL depending on build), [rumps](https://github.com/jaredks/rumps) (BSD), [quickmachotkey](https://github.com/glyph/quickmachotkey) (MIT), [py2app](https://github.com/ronaldoussoren/py2app) (MIT), [sounddevice](https://github.com/spatialaudio/python-sounddevice) (MIT), and [numpy](https://numpy.org/) (BSD).
