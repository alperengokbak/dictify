"""A spare mouse button (4 "back" or 5 "forward") as the record button, anywhere on the Mac.

Uses a Quartz event tap, which needs the Accessibility permission Dictify already has for pasting.
The tap swallows the click, so a browser doesn't also go back or forward. If the tap can't be
created (no permission yet), it falls back to a plain NSEvent monitor: recording still works, but
the click also reaches the app under the pointer.
"""

import sys
from typing import Callable, Optional

import Quartz
from AppKit import NSEvent, NSEventMaskOtherMouseDown, NSEventMaskOtherMouseUp, NSEventTypeOtherMouseDown

# What the Preferences popup offers. Mice call them 4 and 5; macOS counts from 0 (left = 0).
MOUSE_BUTTONS = {0: "Off", 4: "Button 4 (back)", 5: "Button 5 (forward)"}


def event_button_number(choice: int) -> Optional[int]:
    """Preferences value (4 or 5) -> the number macOS puts in the event (3 or 4); None when off."""
    return choice - 1 if choice in (4, 5) else None


class MouseButtonListener:
    def __init__(self, button: int, on_down: Callable[[], None], on_up: Optional[Callable[[], None]] = None):
        self.button = button
        self.number = event_button_number(button)
        self.on_down = on_down
        self.on_up = on_up
        self._tap = None
        self._source = None
        self._monitor = None
        self.blocking = False

    def start(self):
        if self.number is None:
            return
        if self._start_tap():
            self.blocking = True
            return
        print("Dictify: mouse button works without blocking its normal action "
              "(no Accessibility permission for the event tap yet)", file=sys.stderr)
        self._monitor = NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(
            NSEventMaskOtherMouseDown | NSEventMaskOtherMouseUp, self._on_nsevent)

    def stop(self):
        if self._tap is not None:
            Quartz.CGEventTapEnable(self._tap, False)
            if self._source is not None:
                Quartz.CFRunLoopRemoveSource(Quartz.CFRunLoopGetMain(), self._source, Quartz.kCFRunLoopCommonModes)
        if self._monitor is not None:
            NSEvent.removeMonitor_(self._monitor)
        self._tap = self._source = self._monitor = None
        self.blocking = False

    def _fire(self, is_down: bool):
        if is_down:
            self.on_down()
        elif self.on_up is not None:
            self.on_up()

    def _on_nsevent(self, event):
        if event.buttonNumber() == self.number:
            self._fire(event.type() == NSEventTypeOtherMouseDown)

    def _tap_callback(self, proxy, event_type, event, refcon):
        if event_type in (Quartz.kCGEventTapDisabledByTimeout, Quartz.kCGEventTapDisabledByUserInput):
            if self._tap is not None:
                Quartz.CGEventTapEnable(self._tap, True)
            return event
        if Quartz.CGEventGetIntegerValueField(event, Quartz.kCGMouseEventButtonNumber) != self.number:
            return event
        self._fire(event_type == Quartz.kCGEventOtherMouseDown)
        return None  # swallowed

    def _start_tap(self) -> bool:
        mask = (Quartz.CGEventMaskBit(Quartz.kCGEventOtherMouseDown)
                | Quartz.CGEventMaskBit(Quartz.kCGEventOtherMouseUp))
        tap = Quartz.CGEventTapCreate(Quartz.kCGSessionEventTap, Quartz.kCGHeadInsertEventTap,
                                      Quartz.kCGEventTapOptionDefault, mask, self._tap_callback, None)
        if tap is None:
            return False
        self._tap = tap
        self._source = Quartz.CFMachPortCreateRunLoopSource(None, tap, 0)
        Quartz.CFRunLoopAddSource(Quartz.CFRunLoopGetMain(), self._source, Quartz.kCFRunLoopCommonModes)
        Quartz.CGEventTapEnable(tap, True)
        return True
