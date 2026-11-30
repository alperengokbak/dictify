from pathlib import Path
from typing import Optional

import objc
from AppKit import (
    NSApp,
    NSAtTop,
    NSBackingStoreBuffered,
    NSBox,
    NSButton,
    NSButtonTypeSwitch,
    NSEvent,
    NSEventMaskFlagsChanged,
    NSEventMaskKeyDown,
    NSEventModifierFlagCommand,
    NSEventModifierFlagControl,
    NSEventModifierFlagOption,
    NSEventModifierFlagShift,
    NSEventTypeKeyDown,
    NSFont,
    NSMakeRect,
    NSObject,
    NSPopUpButton,
    NSProgressIndicator,
    NSProgressIndicatorStyleBar,
    NSScrollView,
    NSTextField,
    NSTextView,
    NSWindow,
    NSWindowStyleMaskClosable,
    NSWindowStyleMaskMiniaturizable,
    NSWindowStyleMaskResizable,
    NSWindowStyleMaskTitled,
    NSWorkspace,
)

from PyObjCTools import AppHelper

import threading

import rumps

import hotkey
import whisper_models
from mousebutton import MOUSE_BUTTONS
from config import CONFIG_DIR, save_config

WINDOW_WIDTH = 520
MARGIN = 20
SECTION_GAP = 14

HOTKEY_SECTION_HEIGHT = 108
TRANSCRIPTION_SECTION_HEIGHT = 92
CLEANUP_SECTION_HEIGHT = 190
SILENCE_SECTION_HEIGHT = 100
HISTORY_SECTION_HEIGHT = 96
FEEDBACK_SECTION_HEIGHT = 56
PROFILES_SECTION_HEIGHT = 160
BUTTON_ROW_HEIGHT = 44

_MODIFIER_ORDER = [
    (NSEventModifierFlagControl, "<ctrl>"),
    (NSEventModifierFlagOption, "<alt>"),
    (NSEventModifierFlagShift, "<shift>"),
    (NSEventModifierFlagCommand, "<cmd>"),
]

_SYMBOL_MAP = {
    "<ctrl>": "⌃",
    "<alt>": "⌥",
    "<cmd>": "⌘",
    "<shift>": "⇧",
}


def _parse_glossary_text(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip()]


def _format_glossary_text(glossary: list[str]) -> str:
    return "\n".join(glossary)


# Maps the human-facing key used in the Preferences text area to the config key
# it sets. "cleanup" reads better than "cleanup_enabled" in a rule line, and
# on/off reads better than true/false.
_PROFILE_KEY_ALIASES = {"style": "style", "language": "language", "cleanup": "cleanup_enabled"}
_PROFILE_KEY_REVERSE = {v: k for k, v in _PROFILE_KEY_ALIASES.items()}


def _parse_profiles_text(text: str) -> list[dict]:
    """Parses `bundle.id, other.id -> key=value, key=value` lines into the
    app_profiles config shape. Malformed lines and unknown keys are dropped
    rather than raising - this is a free-text field, and a typo should cost the
    user one rule, not the whole Preferences save."""
    profiles = []
    for line in text.splitlines():
        line = line.strip()
        if not line or "->" not in line:
            continue
        ids_part, _, overrides_part = line.partition("->")
        bundle_ids = [b.strip() for b in ids_part.split(",") if b.strip()]
        if not bundle_ids:
            continue

        overrides = {}
        for pair in overrides_part.split(","):
            key, _, value = pair.partition("=")
            key, value = key.strip().lower(), value.strip()
            config_key = _PROFILE_KEY_ALIASES.get(key)
            if config_key is None or not value:
                continue
            if config_key == "cleanup_enabled":
                if value not in ("on", "off"):
                    continue
                overrides[config_key] = value == "on"
            else:
                overrides[config_key] = value

        if overrides:
            profiles.append({"bundle_ids": bundle_ids, "overrides": overrides})
    return profiles


def _format_profiles_text(profiles: list[dict]) -> str:
    """Inverse of _parse_profiles_text, for populating the field on open."""
    lines = []
    for rule in profiles:
        ids = ", ".join(rule.get("bundle_ids", []))
        parts = []
        for config_key, value in rule.get("overrides", {}).items():
            display_key = _PROFILE_KEY_REVERSE.get(config_key)
            if display_key is None:
                continue
            if config_key == "cleanup_enabled":
                parts.append(f"{display_key}={'on' if value else 'off'}")
            else:
                parts.append(f"{display_key}={value}")
        if ids and parts:
            lines.append(f"{ids} -> {', '.join(parts)}")
    return "\n".join(lines)


def _parse_float_or_default(text: str, default: float) -> float:
    try:
        return float(text.strip())
    except (ValueError, AttributeError):
        return default


def _parse_int_or_default(text: str, default: int) -> int:
    try:
        return int(text.strip())
    except (ValueError, AttributeError):
        return default


def _modifier_flags_to_combo(flags: int) -> str:
    parts = [token for bit, token in _MODIFIER_ORDER if flags & bit]
    return "+".join(parts)


def _combo_to_display_string(combo: str) -> str:
    if not combo:
        return ""
    parts = []
    for part in combo.split("+"):
        if part in _SYMBOL_MAP:
            parts.append(_SYMBOL_MAP[part])
        elif part.startswith("<") and part.endswith(">"):
            parts.append(part[1:-1].upper())
        else:
            parts.append(part)
    return "".join(parts)


def _keydown_to_combo(keycode: int, modifier_flags: int) -> Optional[str]:
    """Turn a captured keydown's virtual keycode + modifier flags into a
    combo string, or None if the key isn't one of our supported tokens."""
    key_token = hotkey.KEY_TOKEN_BY_VIRTUAL_KEY.get(keycode)
    if key_token is None:
        return None
    modifier_tokens = [token for bit, token in _MODIFIER_ORDER if modifier_flags & bit]
    return "+".join(modifier_tokens + [key_token])


class PreferencesWindowController(NSObject):
    @objc.python_method
    def configure(self, config, on_save):
        self.config = config
        self.on_save = on_save
        self._capture_monitor = None
        self._is_closed = False
        self._pending_model_size = None
        self._last_confirmed_model_index = -1
        self._build_window()
        return self

    @objc.python_method
    def _add_label(self, parent, text, frame, font_size=13):
        label = NSTextField.alloc().initWithFrame_(frame)
        label.setStringValue_(text)
        label.setBezeled_(False)
        label.setDrawsBackground_(False)
        label.setEditable_(False)
        label.setSelectable_(False)
        label.setFont_(NSFont.systemFontOfSize_(font_size))
        parent.addSubview_(label)
        return label

    @objc.python_method
    def _make_box(self, title, y_top, height, width):
        box = NSBox.alloc().initWithFrame_(
            NSMakeRect(MARGIN, y_top - height, width - 2 * MARGIN, height)
        )
        box.setTitle_(title)
        box.setTitlePosition_(NSAtTop)
        box.setTitleFont_(NSFont.boldSystemFontOfSize_(14))
        return box

    @objc.python_method
    def _build_hotkey_section(self, y_top, width):
        box = self._make_box("Hotkey", y_top, HOTKEY_SECTION_HEIGHT, width)
        content = box.contentView()
        cw = content.bounds().size.width

        self._add_label(content, "Mouse button:", NSMakeRect(0, 8, 100, 18))
        self.mouse_popup = NSPopUpButton.alloc().initWithFrame_pullsDown_(NSMakeRect(100, 4, 200, 26), False)
        for label in MOUSE_BUTTONS.values():
            self.mouse_popup.addItemWithTitle_(label)
        current = self.config.get("mouse_button", 0)
        self.mouse_popup.selectItemAtIndex_(list(MOUSE_BUTTONS).index(current) if current in MOUSE_BUTTONS else 0)
        content.addSubview_(self.mouse_popup)

        self.hotkey_display_label = self._add_label(
            content, _combo_to_display_string(self.config.get("hotkey", "")),
            NSMakeRect(0, 36, 70, 30), font_size=20,
        )

        self.hotkey_field = NSTextField.alloc().initWithFrame_(NSMakeRect(75, 40, cw - 210, 24))
        self.hotkey_field.setStringValue_(self.config.get("hotkey", ""))
        content.addSubview_(self.hotkey_field)

        self.capture_button = NSButton.alloc().initWithFrame_(NSMakeRect(cw - 125, 38, 125, 28))
        self.capture_button.setTitle_("Set Shortcut...")
        self.capture_button.setTarget_(self)
        self.capture_button.setAction_("startHotkeyCapture:")
        content.addSubview_(self.capture_button)

        self._add_label(
            content, "Any modifier + key combo works (e.g. ⌃⌥⌘D). It's captured"
            " system-wide and never reaches other apps.",
            NSMakeRect(0, 66, cw, 16), font_size=10,
        )
        return box

    @objc.python_method
    def _build_transcription_section(self, y_top, width):
        box = self._make_box("Transcription", y_top, TRANSCRIPTION_SECTION_HEIGHT, width)
        content = box.contentView()
        cw = content.bounds().size.width
        ch = content.bounds().size.height

        self._add_label(content, "Whisper model:", NSMakeRect(0, ch - 26, 110, 20))

        self.model_popup = NSPopUpButton.alloc().initWithFrame_pullsDown_(
            NSMakeRect(110, ch - 30, cw - 110, 26), False
        )
        for size in whisper_models.MODEL_SIZE_ORDER:
            self.model_popup.addItemWithTitle_(whisper_models.MODEL_LABELS[size])

        models_dir = CONFIG_DIR / "models"
        current_path = Path(self.config.get("whisper_model_path", ""))
        current_size = whisper_models.size_from_path(current_path)
        self._pending_model_size = None
        if current_size is not None and whisper_models.is_downloaded(current_size, models_dir):
            index = whisper_models.MODEL_SIZE_ORDER.index(current_size)
            self.model_popup.selectItemAtIndex_(index)
            self._last_confirmed_model_index = index
            status_text = "Ready"
        elif current_size is not None:
            index = whisper_models.MODEL_SIZE_ORDER.index(current_size)
            self.model_popup.selectItemAtIndex_(index)
            self._last_confirmed_model_index = index
            status_text = "Not downloaded yet"
        else:
            self.model_popup.selectItem_(None)
            self._last_confirmed_model_index = -1
            status_text = "Currently using a custom model path"
        self.model_popup.setTarget_(self)
        self.model_popup.setAction_("modelSizeChanged:")
        content.addSubview_(self.model_popup)

        self.model_status_label = self._add_label(
            content, status_text, NSMakeRect(110, ch - 52, cw - 110, 18), font_size=10,
        )

        self.model_progress = NSProgressIndicator.alloc().initWithFrame_(
            NSMakeRect(110, ch - 50, cw - 110, 16)
        )
        self.model_progress.setStyle_(NSProgressIndicatorStyleBar)
        self.model_progress.setIndeterminate_(False)
        self.model_progress.setMinValue_(0)
        self.model_progress.setMaxValue_(100)
        self.model_progress.setHidden_(True)
        content.addSubview_(self.model_progress)

        self._add_label(
            content, "Picking a size that isn't downloaded yet fetches it automatically.",
            NSMakeRect(0, 4, cw, 16), font_size=10,
        )
        return box

    @objc.python_method
    def _build_cleanup_section(self, y_top, width):
        box = self._make_box("Cleanup", y_top, CLEANUP_SECTION_HEIGHT, width)
        content = box.contentView()
        cw = content.bounds().size.width
        ch = content.bounds().size.height

        self.cleanup_checkbox = NSButton.alloc().initWithFrame_(
            NSMakeRect(0, ch - 24, 200, 24)
        )
        self.cleanup_checkbox.setButtonType_(NSButtonTypeSwitch)
        self.cleanup_checkbox.setTitle_("Enable cleanup")
        self.cleanup_checkbox.setState_(1 if self.config.get("cleanup_enabled", True) else 0)
        content.addSubview_(self.cleanup_checkbox)

        self._add_label(
            content, "Glossary (one term per line):", NSMakeRect(0, ch - 46, cw, 18)
        )

        scroll = NSScrollView.alloc().initWithFrame_(NSMakeRect(0, 0, cw, ch - 52))
        scroll.setHasVerticalScroller_(True)
        self.glossary_view = NSTextView.alloc().initWithFrame_(NSMakeRect(0, 0, cw, ch - 52))
        self.glossary_view.setString_(_format_glossary_text(self.config.get("glossary", [])))
        scroll.setDocumentView_(self.glossary_view)
        content.addSubview_(scroll)
        return box

    @objc.python_method
    def _build_silence_section(self, y_top, width):
        box = self._make_box("Silence Detection", y_top, SILENCE_SECTION_HEIGHT, width)
        content = box.contentView()
        cw = content.bounds().size.width
        ch = content.bounds().size.height
        half = cw / 2

        self._add_label(content, "Peak floor (dBFS):", NSMakeRect(0, ch - 20, half - 10, 18))
        self.peak_field = NSTextField.alloc().initWithFrame_(NSMakeRect(0, ch - 44, half - 10, 24))
        self.peak_field.setStringValue_(str(self.config.get("silence_peak_floor_dbfs", -55.0)))
        content.addSubview_(self.peak_field)

        self._add_label(
            content, "Rise threshold (dB):", NSMakeRect(half, ch - 20, half - 10, 18)
        )
        self.rise_field = NSTextField.alloc().initWithFrame_(
            NSMakeRect(half, ch - 44, half - 10, 24)
        )
        self.rise_field.setStringValue_(str(self.config.get("silence_rise_db", 10.0)))
        content.addSubview_(self.rise_field)

        self._add_label(
            content,
            "A recording is dropped if it never rises this many dB above its own"
            " noise floor, or if its peak stays below the floor.",
            NSMakeRect(0, 0, cw, 30), font_size=10,
        )
        return box

    @objc.python_method
    def _build_history_section(self, y_top, width):
        box = self._make_box("History", y_top, HISTORY_SECTION_HEIGHT, width)
        content = box.contentView()
        cw = content.bounds().size.width
        ch = content.bounds().size.height

        self.history_checkbox = NSButton.alloc().initWithFrame_(
            NSMakeRect(0, ch - 24, 200, 24)
        )
        self.history_checkbox.setButtonType_(NSButtonTypeSwitch)
        self.history_checkbox.setTitle_("Enable history")
        self.history_checkbox.setState_(1 if self.config.get("history_enabled", True) else 0)
        content.addSubview_(self.history_checkbox)

        self._add_label(content, "Keep at most this many entries:", NSMakeRect(0, ch - 52, cw - 90, 18))
        self.history_limit_field = NSTextField.alloc().initWithFrame_(
            NSMakeRect(cw - 80, ch - 56, 80, 24)
        )
        self.history_limit_field.setStringValue_(str(self.config.get("history_limit", 200)))
        content.addSubview_(self.history_limit_field)
        return box

    @objc.python_method
    def _build_feedback_section(self, y_top, width):
        box = self._make_box("Feedback", y_top, FEEDBACK_SECTION_HEIGHT, width)
        content = box.contentView()
        ch = content.bounds().size.height

        self.sound_feedback_checkbox = NSButton.alloc().initWithFrame_(
            NSMakeRect(0, ch - 24, 260, 24)
        )
        self.sound_feedback_checkbox.setButtonType_(NSButtonTypeSwitch)
        self.sound_feedback_checkbox.setTitle_("Play sound on start/stop")
        self.sound_feedback_checkbox.setState_(
            1 if self.config.get("sound_feedback_enabled", True) else 0
        )
        content.addSubview_(self.sound_feedback_checkbox)
        return box

    @objc.python_method
    @objc.python_method
    def _running_apps(self):
        """User-facing running applications, as (name, bundle_id). Filtering on
        activationPolicy() == 0 (NSApplicationActivationPolicyRegular) excludes
        background agents and menu-bar-only processes - Dictify itself included,
        since it's LSUIElement. This is what solves discoverability: the
        frontmost app can't be sampled from here, because while Preferences is
        open, Preferences is the frontmost app."""
        try:
            apps = NSWorkspace.sharedWorkspace().runningApplications()
        except Exception:
            return []
        return sorted(
            {
                (str(a.localizedName()), str(a.bundleIdentifier()))
                for a in apps
                if a.activationPolicy() == 0 and a.bundleIdentifier() and a.localizedName()
            }
        )

    @objc.python_method
    def _build_profiles_section(self, y_top, width):
        box = self._make_box("App Profiles", y_top, PROFILES_SECTION_HEIGHT, width)
        content = box.contentView()
        cw = content.bounds().size.width
        ch = content.bounds().size.height

        self._add_label(
            content,
            "One rule per line:   bundle.id, other.id -> style=casual, cleanup=off",
            NSMakeRect(0, ch - 20, cw, 18),
            font_size=11,
        )

        self.running_apps_popup = NSPopUpButton.alloc().initWithFrame_pullsDown_(
            NSMakeRect(0, ch - 50, cw, 26), False
        )
        self.running_apps_popup.addItemWithTitle_("Insert a running app's bundle id…")
        for name, bundle_id in self._running_apps():
            self.running_apps_popup.addItemWithTitle_(f"{name}  —  {bundle_id}")
        self.running_apps_popup.setTarget_(self)
        self.running_apps_popup.setAction_("insertRunningApp:")
        content.addSubview_(self.running_apps_popup)

        scroll = NSScrollView.alloc().initWithFrame_(NSMakeRect(0, 0, cw, ch - 56))
        scroll.setHasVerticalScroller_(True)
        self.profiles_view = NSTextView.alloc().initWithFrame_(NSMakeRect(0, 0, cw, ch - 56))
        self.profiles_view.setString_(
            _format_profiles_text(self.config.get("app_profiles", []))
        )
        scroll.setDocumentView_(self.profiles_view)
        content.addSubview_(scroll)
        return box

    def insertRunningApp_(self, sender):
        index = sender.indexOfSelectedItem()
        if index <= 0:  # row 0 is the placeholder title
            return
        apps = self._running_apps()
        if index - 1 >= len(apps):
            return
        _, bundle_id = apps[index - 1]
        existing = str(self.profiles_view.string()).rstrip()
        line = f"{bundle_id} -> style=casual"
        self.profiles_view.setString_(f"{existing}\n{line}".strip())
        sender.selectItemAtIndex_(0)

    def _build_window(self):
        total_height = (
            2 * MARGIN
            + HOTKEY_SECTION_HEIGHT
            + TRANSCRIPTION_SECTION_HEIGHT
            + CLEANUP_SECTION_HEIGHT
            + SILENCE_SECTION_HEIGHT
            + HISTORY_SECTION_HEIGHT
            + FEEDBACK_SECTION_HEIGHT
            + PROFILES_SECTION_HEIGHT
            + 7 * SECTION_GAP
            + BUTTON_ROW_HEIGHT
        )
        rect = NSMakeRect(200, 100, WINDOW_WIDTH, total_height)
        style = (
            NSWindowStyleMaskTitled
            | NSWindowStyleMaskClosable
            | NSWindowStyleMaskMiniaturizable
            | NSWindowStyleMaskResizable
        )
        self.window = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            rect, style, NSBackingStoreBuffered, False
        )
        self.window.setTitle_("Dictify Preferences")
        self.window.setDelegate_(self)
        content = self.window.contentView()

        y = total_height - MARGIN

        hotkey_box = self._build_hotkey_section(y, WINDOW_WIDTH)
        content.addSubview_(hotkey_box)
        y -= HOTKEY_SECTION_HEIGHT + SECTION_GAP

        transcription_box = self._build_transcription_section(y, WINDOW_WIDTH)
        content.addSubview_(transcription_box)
        y -= TRANSCRIPTION_SECTION_HEIGHT + SECTION_GAP

        cleanup_box = self._build_cleanup_section(y, WINDOW_WIDTH)
        content.addSubview_(cleanup_box)
        y -= CLEANUP_SECTION_HEIGHT + SECTION_GAP

        silence_box = self._build_silence_section(y, WINDOW_WIDTH)
        content.addSubview_(silence_box)
        y -= SILENCE_SECTION_HEIGHT + SECTION_GAP

        history_box = self._build_history_section(y, WINDOW_WIDTH)
        content.addSubview_(history_box)
        y -= HISTORY_SECTION_HEIGHT + SECTION_GAP

        feedback_box = self._build_feedback_section(y, WINDOW_WIDTH)
        content.addSubview_(feedback_box)
        y -= FEEDBACK_SECTION_HEIGHT + SECTION_GAP

        profiles_box = self._build_profiles_section(y, WINDOW_WIDTH)
        content.addSubview_(profiles_box)
        y -= PROFILES_SECTION_HEIGHT + SECTION_GAP

        button_y = y - BUTTON_ROW_HEIGHT + 8
        save_button = NSButton.alloc().initWithFrame_(
            NSMakeRect(WINDOW_WIDTH - MARGIN - 120, button_y, 120, 32)
        )
        save_button.setTitle_("Save")
        save_button.setTarget_(self)
        save_button.setAction_("save:")
        save_button.setKeyEquivalent_("\r")
        content.addSubview_(save_button)

        cancel_button = NSButton.alloc().initWithFrame_(
            NSMakeRect(WINDOW_WIDTH - MARGIN - 230, button_y, 100, 32)
        )
        cancel_button.setTitle_("Cancel")
        cancel_button.setTarget_(self)
        cancel_button.setAction_("cancel:")
        content.addSubview_(cancel_button)

    @objc.python_method
    def show(self):
        NSApp.activateIgnoringOtherApps_(True)
        self.window.center()

        def _raise():
            self.window.makeKeyAndOrderFront_(None)
            self.window.orderFrontRegardless()

        # Deferred by one run-loop tick: activation is not always synchronous,
        # so ordering the window front in the same call can still lose to
        # whatever app was frontmost a moment ago.
        AppHelper.callAfter(_raise)

    @objc.python_method
    def _stop_hotkey_capture(self):
        if self._capture_monitor is not None:
            NSEvent.removeMonitor_(self._capture_monitor)
            self._capture_monitor = None
        self.capture_button.setTitle_("Set Shortcut...")
        self.capture_button.setEnabled_(True)

    @objc.python_method
    def _set_model_downloading_ui(self, downloading):
        self.model_popup.setEnabled_(not downloading)
        self.model_progress.setHidden_(not downloading)
        self.model_status_label.setHidden_(downloading)

    def modelSizeChanged_(self, sender):
        index = self.model_popup.indexOfSelectedItem()
        size = whisper_models.MODEL_SIZE_ORDER[index]
        models_dir = CONFIG_DIR / "models"

        if whisper_models.is_downloaded(size, models_dir):
            self._pending_model_size = size
            self._last_confirmed_model_index = index
            self.model_status_label.setStringValue_("Ready")
            return

        self._set_model_downloading_ui(True)
        self.model_progress.setDoubleValue_(0)

        def on_progress(downloaded, total):
            percent = (downloaded * 100 / total) if total else 0
            AppHelper.callAfter(self._on_model_download_progress, percent)

        def worker():
            try:
                whisper_models.download_model(size, models_dir, on_progress)
            except whisper_models.ModelDownloadError as exc:
                AppHelper.callAfter(self._on_model_download_failed, str(exc))
            else:
                AppHelper.callAfter(self._on_model_download_succeeded, size, index)

        threading.Thread(target=worker, daemon=True).start()

    @objc.python_method
    def _on_model_download_progress(self, percent):
        if self._is_closed:
            return
        self.model_progress.setDoubleValue_(percent)

    @objc.python_method
    def _on_model_download_succeeded(self, size, index):
        if self._is_closed:
            return
        self._pending_model_size = size
        self._last_confirmed_model_index = index
        self.model_status_label.setStringValue_("Ready")
        self._set_model_downloading_ui(False)

    @objc.python_method
    def _on_model_download_failed(self, message):
        if self._is_closed:
            return
        if self._last_confirmed_model_index >= 0:
            self.model_popup.selectItemAtIndex_(self._last_confirmed_model_index)
        else:
            self.model_popup.selectItem_(None)
        self.model_status_label.setStringValue_("Download failed")
        self._set_model_downloading_ui(False)
        try:
            rumps.notification("Dictify", "Model download failed", message)
        except Exception:
            pass

    def startHotkeyCapture_(self, sender):
        if self._capture_monitor is not None:
            # Already capturing - ignore a repeat click instead of installing
            # a second local event monitor on top of the first. Overwriting
            # self._capture_monitor would leak the original one: its
            # reference is lost, so it can never be removed, and it keeps
            # silently swallowing every keystroke (in every field, even
            # after this window closes) for the rest of the process's life.
            return
        self.capture_button.setTitle_("Press a key combo...")
        self.capture_button.setEnabled_(False)

        relevant_mask = (
            NSEventModifierFlagControl
            | NSEventModifierFlagOption
            | NSEventModifierFlagCommand
            | NSEventModifierFlagShift
        )

        def handler(event):
            # A combo finalizes the moment a supported non-modifier key is
            # pressed (with whatever modifiers are held at that instant) -
            # FlagsChanged readings alone never finalize anything anymore.
            # Every event handled here is consumed (returns None) so nothing
            # - modifier or key - ever leaks into whatever app is focused.
            if event.type() != NSEventTypeKeyDown:
                return None

            combo = _keydown_to_combo(event.keyCode(), event.modifierFlags() & relevant_mask)
            if combo is None:
                self.capture_button.setTitle_("Unsupported key - try again")
                return None

            self.hotkey_field.setStringValue_(combo)
            self.hotkey_display_label.setStringValue_(_combo_to_display_string(combo))
            self._stop_hotkey_capture()
            return None

        self._capture_monitor = NSEvent.addLocalMonitorForEventsMatchingMask_handler_(
            NSEventMaskFlagsChanged | NSEventMaskKeyDown, handler
        )

    def save_(self, sender):
        self._is_closed = True
        self._stop_hotkey_capture()
        hotkey_value = str(self.hotkey_field.stringValue()).strip()
        if hotkey_value:
            self.config["hotkey"] = hotkey_value
        self.config["mouse_button"] = list(MOUSE_BUTTONS)[max(0, self.mouse_popup.indexOfSelectedItem())]
        self.config["glossary"] = _parse_glossary_text(str(self.glossary_view.string()))
        self.config["app_profiles"] = _parse_profiles_text(str(self.profiles_view.string()))
        self.config["silence_peak_floor_dbfs"] = _parse_float_or_default(
            str(self.peak_field.stringValue()), self.config.get("silence_peak_floor_dbfs", -55.0)
        )
        self.config["silence_rise_db"] = _parse_float_or_default(
            str(self.rise_field.stringValue()), self.config.get("silence_rise_db", 10.0)
        )
        self.config["history_limit"] = _parse_int_or_default(
            str(self.history_limit_field.stringValue()), self.config.get("history_limit", 200)
        )
        self.config["cleanup_enabled"] = bool(self.cleanup_checkbox.state())
        self.config["history_enabled"] = bool(self.history_checkbox.state())
        self.config["sound_feedback_enabled"] = bool(self.sound_feedback_checkbox.state())

        if self._pending_model_size is not None:
            self.config["whisper_model_path"] = str(
                whisper_models.model_path_for_size(self._pending_model_size, CONFIG_DIR / "models")
            )
        save_config(self.config)
        self.window.close()
        if self.on_save:
            self.on_save()

    def cancel_(self, sender):
        self._is_closed = True
        self._stop_hotkey_capture()
        self.window.close()

    def windowWillClose_(self, notification):
        self._is_closed = True
