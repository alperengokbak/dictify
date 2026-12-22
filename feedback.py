import threading

from AppKit import NSSound

START_SOUND = "Tink"
STOP_SOUND = "Pop"
CANCEL_SOUND = "Basso"


def warm_up() -> None:
    """Loads the sounds and opens the sound output, without a sound. The first
    sound after a launch took 2 seconds, and the app reacted to nothing until
    then: a second click on the record button then stopped the recording."""
    threading.Thread(target=_warm_up, daemon=True).start()


def play_sound(name: str) -> None:
    """Plays a named macOS system sound (e.g. "Tink", "Pop") without making
    the caller wait. Does nothing if there is no sound with that name."""
    threading.Thread(target=_play, args=(name,), daemon=True).start()


def _warm_up() -> None:
    try:
        for name in (STOP_SOUND, CANCEL_SOUND):
            NSSound.soundNamed_(name)
        # A copy: the shared "Tink" must keep its normal volume.
        sound = NSSound.soundNamed_(START_SOUND).copy()
        sound.setVolume_(0)
        sound.play()
    except Exception:
        pass  # only the first sound will be slower


def _play(name: str) -> None:
    try:
        sound = NSSound.soundNamed_(name)
        if sound is not None:
            sound.play()
    except Exception:
        pass  # a missing sound is no reason to disturb the recording
