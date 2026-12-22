import fcntl
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import rumps
from AppKit import (
    NSApp,
    NSApplication,
    NSApplicationActivationPolicyAccessory,
    NSModalResponseOK,
    NSOpenPanel,
)

from audio import is_silent, record, save_wav
from cleanup import CleanupError, clean_transcript
from config import DEFAULT_CONFIG, load_config, save_config, secure_config_dir
from feedback import CANCEL_SOUND, START_SOUND, STOP_SOUND, play_sound, warm_up
from filetranscribe import FileTranscribeError, save_transcript, transcribe_file
from history import append_entry, clear_history, load_history, write_view
from hotkey import HotkeyListener
from mousebutton import MouseButtonListener
from paste import copy_to_clipboard, paste_into_frontmost_app
from preferences import PreferencesWindowController
from transcribe import TranscribeError, transcribe
from waveform import WaveformWindowController
import appcontext
import hotkey
import permissions
import whisper_server

IDLE_TITLE = "🎙"
RECORDING_TITLE = "🔴"
PROCESSING_TITLE = "⏳"
SAMPLE_RATE = 16000
LOCK_PATH = Path.home() / ".config" / "dictify" / "dictify.lock"

LANGUAGE_LABELS = {
    "auto": "Auto (detect)",
    "tr": "Turkish",
    "en": "English",
}

STYLE_LABELS = {
    "default": "Default",
    "professional": "Professional",
    "casual": "Casual",
}

RECORDING_MODE_LABELS = {
    "toggle": "Toggle (press to start/stop)",
    "push_to_talk": "Push to Talk (hold to record)",
}


def _format_last_transcript_label(text, limit=50):
    single_line = " ".join(text.split())
    truncated = single_line if len(single_line) <= limit else single_line[:limit] + "…"
    return f"Last: {truncated}"


def _cancel_combos(record_combo):
    """Derives the Escape-based cancel combos to register while recording:
    bare Escape (fires in Toggle mode) and Escape + the record hotkey's
    modifier mask (fires in Push-to-Talk mode, where those modifiers are
    physically held down). Both mean cancel - from the user's perspective
    it's just "press Escape" in either mode.

    Skips any candidate that collides with the record hotkey's own combo
    (registering the same combo twice fails), which also naturally
    de-duplicates when the record hotkey carries no modifiers, since both
    candidates would then already be identical bare Escape."""
    record_virtual_key, record_modifier_mask = hotkey.parse_combo(record_combo)
    escape_key = hotkey.KEY_TOKENS["<escape>"]
    candidates = {(escape_key, 0), (escape_key, record_modifier_mask)}
    candidates.discard((record_virtual_key, record_modifier_mask))
    return [hotkey.format_combo(key, mask) for key, mask in sorted(candidates)]


_lock_file_descriptor = None  # kept open for the process lifetime - closing it (or process exit/crash) releases the OS-level lock


def _acquire_singleton_lock(lock_path: Path) -> bool:
    """Returns True and holds an exclusive OS-level lock on lock_path for
    this process's lifetime if no other live instance holds it. Returns
    False (leaving lock_path's existing content untouched) if another
    instance already holds the lock.

    Uses fcntl.flock rather than reading/comparing a stored PID: the kernel
    releases the lock automatically on process exit for any reason (clean
    quit, crash, kill -9), so there's no stale-lock-file class of bug to
    handle, and acquisition is atomic (no check-then-write race)."""
    global _lock_file_descriptor
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_WRONLY, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return False
    os.ftruncate(fd, 0)
    os.write(fd, str(os.getpid()).encode())
    _lock_file_descriptor = fd
    return True


class DictateApp(rumps.App):
    def __init__(self):
        super().__init__("Dictify", title=IDLE_TITLE)
        rumps.events.before_quit.register(self._on_quit)
        self.config = load_config()
        self.state = "idle"
        self._stop_event = None
        self._record_thread = None
        self._samples = None
        self._option_items = {}
        self.hotkey = None
        self.mouse = None
        self._cancel_listeners = []
        self._preferences_controller = None
        self.waveform = WaveformWindowController()

        language_menu = self._build_option_submenu("Language", "language", LANGUAGE_LABELS)
        style_menu = self._build_option_submenu("Style", "style", STYLE_LABELS)
        recording_mode_menu = self._build_option_submenu(
            "Recording Mode",
            "recording_mode",
            RECORDING_MODE_LABELS,
            on_change=self._restart_hotkey_listener,
        )
        self._last_transcript_last_text = None
        self._last_transcript_item = rumps.MenuItem("Last: (none yet)", callback=None)
        self._seed_last_transcript_item()

        history_menu = rumps.MenuItem("History")
        history_menu.add(rumps.MenuItem("Show History", callback=self._show_history))
        history_menu.add(rumps.MenuItem("Clear History", callback=self._clear_history))

        transcribe_file_item = rumps.MenuItem(
            "Transcribe File...", callback=self._transcribe_file_menu
        )
        preferences_item = rumps.MenuItem("Preferences...", callback=self._show_preferences)

        self.menu = [
            language_menu,
            style_menu,
            recording_mode_menu,
            self._last_transcript_item,
            history_menu,
            transcribe_file_item,
            preferences_item,
        ]
        self._refresh_all_checkmarks()

        if self.config.get("sound_feedback_enabled", True):
            warm_up()
        self._start_hotkey_listener()
        self._watch_accessibility()

    def _seed_last_transcript_item(self):
        try:
            entries = load_history()
        except Exception:
            # Startup must not die because history.jsonl is unreadable (bad
            # permissions, replaced by a directory, etc.) - just leave the
            # menu item showing its empty-history placeholder.
            return
        if entries:
            self._update_last_transcript_item(entries[-1].get("final_text", ""))

    def _update_last_transcript_item(self, text):
        self._last_transcript_last_text = text
        self._last_transcript_item.title = _format_last_transcript_label(text)
        self._last_transcript_item.set_callback(self._copy_last_transcript)

    def _copy_last_transcript(self, sender):
        copy_to_clipboard(self._last_transcript_last_text)

    def _show_preferences(self, sender):
        self._preferences_controller = PreferencesWindowController.alloc().init()
        self._whisper_model_path_before_edit = self.config.get("whisper_model_path")
        self._preferences_controller.configure(self.config, self._on_preferences_saved)
        self._preferences_controller.show()

    def _on_preferences_saved(self):
        self._refresh_all_checkmarks()
        self._restart_hotkey_listener()
        self._stop_whisper_server_if_model_changed()

    def _stop_whisper_server_if_model_changed(self):
        if self.config.get("whisper_model_path") != getattr(
            self, "_whisper_model_path_before_edit", None
        ):
            whisper_server.stop()

    def _on_quit(self):
        self._stop_cancel_listeners()
        whisper_server.stop()

    def _resolve_effective_config(self):
        """Samples the frontmost app and returns the config this dictation
        should run under. Returns self.config itself when no rule matches, so
        the no-profiles path is unchanged rather than merely equivalent."""
        bundle_id = appcontext.frontmost_bundle_id()
        overrides = appcontext.resolve_profile(bundle_id, self.config)
        return appcontext.effective_config(self.config, overrides)

    def _clean_with_fallback(self, raw_text, config, language=None):
        final_text = raw_text
        if config.get("cleanup_enabled", True):
            try:
                final_text = clean_transcript(raw_text, config, language=language)
            except CleanupError as exc:
                rumps.notification(
                    "Dictify", "Cleanup failed, using raw transcript", str(exc)
                )
                final_text = raw_text
        return final_text

    def _record_history(self, raw_text, final_text, language, config):
        # Logs the style that actually processed the text, not the global one -
        # an entry claiming "professional" for text a Terminal rule passed
        # through verbatim would misreport what happened.
        if config.get("history_enabled", True):
            append_entry(
                raw_text,
                final_text,
                language,
                config.get("style", "default"),
                limit=config.get("history_limit", 200),
            )

    def _transcribe_file_menu(self, sender):
        panel = NSOpenPanel.openPanel()
        panel.setCanChooseFiles_(True)
        panel.setCanChooseDirectories_(False)
        panel.setAllowsMultipleSelection_(False)
        panel.setTitle_("Choose an audio or video file to transcribe")
        if panel.runModal() != NSModalResponseOK:
            return
        urls = panel.URLs()
        if not urls:
            return
        input_path = str(urls[0].path())
        threading.Thread(target=self._run_file_transcription, args=(input_path,)).start()

    def _run_file_transcription(self, input_path):
        try:
            # File transcription gets no profile: the frontmost app here is
            # Dictify's own open panel, which carries no useful intent.
            raw_text, language = transcribe_file(input_path, self.config)
            final_text = self._clean_with_fallback(raw_text, self.config, language=language)
            self._update_last_transcript_item(final_text)

            output_path = save_transcript(input_path, final_text)
            subprocess.run(["/usr/bin/open", str(output_path)])
            rumps.notification("Dictify", "File transcribed", f"Saved to {output_path.name}")

            self._record_history(raw_text, final_text, language, self.config)
        except FileTranscribeError as exc:
            rumps.notification("Dictify", "File transcription failed", str(exc))
        except Exception as exc:
            rumps.notification("Dictify", "File transcription failed", str(exc))

    def _show_history(self, sender):
        entries = load_history()
        if not entries:
            rumps.notification("Dictify", "History", "No dictations recorded yet.")
            return

        lines = []
        for entry in reversed(entries):
            timestamp = entry.get("timestamp", "?")
            language = entry.get("language", "?")
            style = entry.get("style", "?")
            lines.append(f"[{timestamp}] ({language}, {style})")
            lines.append(entry.get("final_text", ""))
            lines.append("")

        subprocess.run(["/usr/bin/open", str(write_view("\n".join(lines)))])

    def _clear_history(self, sender):
        clear_history()
        self._last_transcript_last_text = None
        self._last_transcript_item.title = "Last: (none yet)"
        self._last_transcript_item.set_callback(None)
        rumps.notification("Dictify", "History", "Dictation history cleared.")

    def _build_option_submenu(self, title, config_key, labels, on_change=None):
        items = {
            value: rumps.MenuItem(
                label, callback=self._make_option_callback(config_key, value, on_change)
            )
            for value, label in labels.items()
        }
        self._option_items[config_key] = items
        submenu = rumps.MenuItem(title)
        for item in items.values():
            submenu.add(item)
        return submenu

    def _make_option_callback(self, config_key, value, on_change=None):
        def callback(sender):
            self.config[config_key] = value
            save_config(self.config)
            self._refresh_all_checkmarks()
            if on_change:
                on_change()

        return callback

    def _refresh_all_checkmarks(self):
        for config_key, items in self._option_items.items():
            current = self.config.get(config_key)
            for value, item in items.items():
                item.state = value == current

    def _build_hotkey_listener(self, combo):
        if self.config.get("recording_mode", "toggle") == "push_to_talk":
            return HotkeyListener(
                combo,
                on_activate=self._on_hotkey_press,
                on_deactivate=self._on_hotkey_release,
                mode="push_to_talk",
            )
        return HotkeyListener(combo, on_activate=self.on_hotkey)

    def _build_mouse_listener(self, button):
        if self.config.get("recording_mode", "toggle") == "push_to_talk":
            return MouseButtonListener(button, on_down=self._on_hotkey_press, on_up=self._on_hotkey_release)
        return MouseButtonListener(button, on_down=self.on_hotkey)

    def _start_mouse_listener(self):
        button = self.config.get("mouse_button", 0)
        if button not in (4, 5):
            self.mouse = None
            return
        self.mouse = self._build_mouse_listener(button)
        try:
            self.mouse.start()
        except Exception as exc:
            # The keyboard hotkey keeps working even if the mouse button can't be watched.
            print(f"Dictify: mouse button {button} unavailable: {exc}", file=sys.stderr)
            self.mouse = None

    def _watch_accessibility(self):
        """Asks for the permission when it is missing (after an install, or when
        macOS forgot it) and starts using it as soon as the user switches it on."""
        self._accessibility_timer = None
        if permissions.accessibility_granted(ask=True):
            return
        print("Dictify: waiting for the Accessibility permission (System Settings > Privacy & Security > System & App Protection Override on macOS 27.3 and later)", file=sys.stderr)
        self._accessibility_timer = rumps.Timer(self._check_accessibility, 2)
        self._accessibility_timer.start()

    def _check_accessibility(self, timer):
        if self.state != "idle" or not permissions.accessibility_granted():
            return
        timer.stop()
        print("Dictify: Accessibility permission granted", file=sys.stderr)
        # Until now the mouse button also reached the app under the pointer
        # (a terminal then changes its tab). Start it again, now blocking.
        self._restart_hotkey_listener()

    def _start_hotkey_listener(self):
        self._start_mouse_listener()
        combo = self.config.get("hotkey", DEFAULT_CONFIG["hotkey"])
        try:
            self.hotkey = self._build_hotkey_listener(combo)
        except ValueError:
            # Old-format modifier-only combos (e.g. "<ctrl>+<alt>") saved by
            # a previous version are no longer valid: RegisterEventHotKey
            # requires a real, non-modifier key. Fall back to the current
            # default instead of crashing on startup.
            combo = DEFAULT_CONFIG["hotkey"]
            self.config["hotkey"] = combo
            save_config(self.config)
            try:
                rumps.notification(
                    "Dictify",
                    "Hotkey reset",
                    f"Your saved hotkey was in an old format; reset to {combo}.",
                )
            except Exception:
                # Startup must not die because the notification center isn't
                # available yet - the config fix above already happened.
                pass
            self.hotkey = self._build_hotkey_listener(combo)
        self.hotkey.start()

    def _restart_hotkey_listener(self):
        if self.hotkey is not None:
            self.hotkey.stop()
        if self.mouse is not None:
            self.mouse.stop()
            self.mouse = None
        self._start_hotkey_listener()

    def _start_cancel_listeners(self):
        record_combo = self.config.get("hotkey", DEFAULT_CONFIG["hotkey"])
        for combo in _cancel_combos(record_combo):
            listener = HotkeyListener(combo, on_activate=self._cancel_recording)
            try:
                listener.start()
            except Exception as exc:
                # Escape may already be claimed by another app. Recording
                # is the core feature and must not be taken down by the
                # cancel accessory failing to register.
                print(
                    f"Dictify: failed to register cancel hotkey {combo!r}: {exc}",
                    file=sys.stderr,
                )
                continue
            self._cancel_listeners.append(listener)

    def _stop_cancel_listeners(self):
        for listener in self._cancel_listeners:
            listener.stop()
        self._cancel_listeners = []

    def on_hotkey(self):
        if self.state == "idle":
            self._start_recording()
        elif self.state == "recording":
            self._stop_recording()
        # "processing": ignored, recording/processing never queues

    def _on_hotkey_press(self):
        if self.state == "idle":
            self._start_recording()
        # "recording"/"processing": ignore a repeat press while held down

    def _on_hotkey_release(self):
        if self.state == "recording":
            self._stop_recording()
        # ignore releases that don't correspond to an active recording

    def _play_start_sound(self):
        if self.config.get("sound_feedback_enabled", True):
            play_sound(START_SOUND)

    def _play_stop_sound(self):
        if self.config.get("sound_feedback_enabled", True):
            play_sound(STOP_SOUND)

    def _play_cancel_sound(self):
        if self.config.get("sound_feedback_enabled", True):
            play_sound(CANCEL_SOUND)

    def _cancel_recording(self):
        if self.state != "recording":
            return
        self.state = "cancelling"
        self._stop_cancel_listeners()
        self._play_cancel_sound()
        self.waveform.hide()
        self._stop_event.set()
        self._record_thread.join()
        self._samples = None
        self.state = "idle"
        self.title = IDLE_TITLE

    def _start_recording(self):
        # Sampled here rather than at paste time: the profile decides how
        # cleanup.py processes the text, and cleanup runs before the paste.
        # Press time is also where the intent lives - you press the hotkey
        # while looking at the window you mean to type into.
        self._pending_config = self._resolve_effective_config()
        self.state = "recording"
        self._play_start_sound()
        self.title = RECORDING_TITLE
        self._stop_event = threading.Event()
        self._samples = None
        self.waveform.show()

        def run():
            try:
                self._samples = record(
                    self._stop_event, SAMPLE_RATE, on_chunk=self.waveform.push_level
                )
            except Exception as exc:
                self._samples = None
                self._stop_cancel_listeners()
                rumps.notification("Dictify", "Recording failed", str(exc))
                self.waveform.hide()
                self.state = "idle"
                self.title = IDLE_TITLE

        self._record_thread = threading.Thread(target=run)
        self._record_thread.start()
        self._start_cancel_listeners()

    def _stop_recording(self):
        self.state = "processing"
        self._stop_cancel_listeners()
        self._play_stop_sound()
        self.title = PROCESSING_TITLE
        self.waveform.hide()
        self._stop_event.set()
        self._record_thread.join()
        # Passed as an argument rather than read off self inside the thread:
        # a second dictation started mid-transcription would otherwise
        # reprocess this one under the new dictation's profile.
        threading.Thread(
            target=self._process_recording, args=(self._samples, self._pending_config)
        ).start()

    def _process_recording(self, samples, config):
        try:
            if samples is None or samples.size == 0 or is_silent(
                samples,
                SAMPLE_RATE,
                peak_floor_dbfs=config["silence_peak_floor_dbfs"],
                rise_db=config["silence_rise_db"],
            ):
                return

            with tempfile.TemporaryDirectory() as tmpdir:
                wav_path = str(Path(tmpdir) / "recording.wav")
                save_wav(samples, SAMPLE_RATE, wav_path)

                try:
                    raw_text, language = transcribe(wav_path, config)
                except TranscribeError as exc:
                    rumps.notification("Dictify", "Transcription failed", str(exc))
                    return

            if not raw_text:
                return

            final_text = self._clean_with_fallback(raw_text, config, language=language)

            self._update_last_transcript_item(final_text)

            copy_to_clipboard(final_text)
            paste_into_frontmost_app()

            self._record_history(raw_text, final_text, language, config)
        except Exception as exc:
            rumps.notification("Dictify", "Dictation failed", str(exc))
        finally:
            self.state = "idle"
            self.title = IDLE_TITLE


def main():
    if not _acquire_singleton_lock(LOCK_PATH):
        print(f"Another Dictify instance holds {LOCK_PATH}; exiting.", file=sys.stderr)
        return
    secure_config_dir()
    whisper_server.stop_leftover()
    # rumps never sets this itself. Harmless no-op when launched from
    # Dictify.app (which has a real Info.plist with LSUIElement), but still
    # required when run directly as `.venv/bin/python dictate.py` - without
    # it the app defaults to NSApplicationActivationPolicyProhibited, which
    # structurally blocks it from ever gaining real keyboard focus no
    # matter how hard `activate()` is called elsewhere.
    NSApplication.sharedApplication()  # guarantee it exists before we configure it
    NSApp.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    DictateApp().run()


if __name__ == "__main__":
    main()
