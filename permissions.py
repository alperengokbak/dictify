"""The Accessibility permission: needed to paste and to keep the record mouse button from other apps."""

from ApplicationServices import AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt


def accessibility_granted(ask: bool = False) -> bool:
    """With ask=True, macOS shows its own dialog if the permission is missing and
    puts Dictify in the Accessibility list. Without that, Dictify isn't even
    there to be switched on."""
    return bool(AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: ask}))
