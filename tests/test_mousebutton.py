import Quartz

import dictate
import mousebutton
from config import DEFAULT_CONFIG
from mousebutton import MouseButtonListener, event_button_number


def test_preference_numbers_map_to_macos_event_numbers():
    assert event_button_number(5) == 4     # "forward": macOS counts buttons from 0
    assert event_button_number(4) == 3     # "back"
    assert event_button_number(0) is None
    assert event_button_number(2) is None  # left/right/middle are never taken over


def test_off_by_default():
    assert DEFAULT_CONFIG["mouse_button"] == 0


def test_tap_swallows_only_the_chosen_button(monkeypatch):
    fired = []
    listener = MouseButtonListener(5, on_down=lambda: fired.append("down"), on_up=lambda: fired.append("up"))
    numbers = {"forward": 4, "back": 3}
    monkeypatch.setattr(mousebutton.Quartz, "CGEventGetIntegerValueField", lambda event, field: numbers[event])
    assert listener._tap_callback(None, Quartz.kCGEventOtherMouseDown, "forward", None) is None
    assert listener._tap_callback(None, Quartz.kCGEventOtherMouseUp, "forward", None) is None
    assert listener._tap_callback(None, Quartz.kCGEventOtherMouseDown, "back", None) == "back"   # passed on
    assert fired == ["down", "up"]


def test_toggle_mode_ignores_release(monkeypatch):
    fired = []
    listener = MouseButtonListener(5, on_down=lambda: fired.append("down"))
    monkeypatch.setattr(mousebutton.Quartz, "CGEventGetIntegerValueField", lambda event, field: 4)
    listener._tap_callback(None, Quartz.kCGEventOtherMouseUp, "forward", None)
    assert fired == []


class _FakeMouse:
    made = []

    def __init__(self, button, on_down, on_up=None):
        self.button, self.on_down, self.on_up = button, on_down, on_up
        self.started = self.stopped = 0
        _FakeMouse.made.append(self)

    def start(self):
        self.started += 1

    def stop(self):
        self.stopped += 1


def _bare_app(config):
    app = dictate.DictateApp.__new__(dictate.DictateApp)
    app.config = config
    app.mouse = None
    app.hotkey = None
    return app


def test_mouse_follows_the_recording_mode(monkeypatch):
    monkeypatch.setattr(dictate, "MouseButtonListener", _FakeMouse)
    _FakeMouse.made = []
    toggle = _bare_app({"mouse_button": 5, "recording_mode": "toggle"})
    toggle._start_mouse_listener()
    assert toggle.mouse.button == 5 and toggle.mouse.on_down == toggle.on_hotkey and toggle.mouse.on_up is None
    ptt = _bare_app({"mouse_button": 4, "recording_mode": "push_to_talk"})
    ptt._start_mouse_listener()
    assert ptt.mouse.on_down == ptt._on_hotkey_press and ptt.mouse.on_up == ptt._on_hotkey_release
    off = _bare_app({"mouse_button": 0})
    off._start_mouse_listener()
    assert off.mouse is None


def test_mouse_failure_never_breaks_the_hotkey(monkeypatch):
    class Broken(_FakeMouse):
        def start(self):
            raise RuntimeError("no tap")
    monkeypatch.setattr(dictate, "MouseButtonListener", Broken)
    app = _bare_app({"mouse_button": 5})
    app._start_mouse_listener()
    assert app.mouse is None
