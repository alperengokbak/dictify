"""Builds Dictify.app. Use scripts/build_app.sh, which also signs it.

    python setup.py py2app       the app to install: a complete copy of the code and its packages
    python setup.py py2app -A    "Dictify Dev": runs this folder's files directly, for development

The development app has its own name and bundle ID on purpose. macOS gives the
microphone and Accessibility permissions to an app, and an app that runs
editable files would lend them to every program that can change those files.
"""
import sys
import sysconfig
from pathlib import Path

from setuptools import setup

DEV = "-A" in sys.argv or "--alias" in sys.argv
NAME = "Dictify Dev" if DEV else "Dictify"

# charset_normalizer's compiled part is a module with a generated name that py2app can't see.
COMPILED = [p.name.split(".")[0] for p in Path(sysconfig.get_path("platlib")).glob("*__mypyc*.so")]

OPTIONS = {
    "py2app": {
        "includes": COMPILED,
        "iconfile": "assets/AppIcon.icns",
        "packages": ["_sounddevice_data", "certifi", "charset_normalizer", "numpy"],
        "excludes": ["pytest", "_pytest", "setuptools", "pip", "pkg_resources", "tkinter", "py2app"],
        "plist": {
            "CFBundleName": NAME,
            "CFBundleDisplayName": NAME,
            "CFBundleIdentifier": "local.dictify.dev" if DEV else "local.dictify",
            "CFBundleShortVersionString": "1.1",
            "CFBundleVersion": "2",
            "LSUIElement": True,
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "11.0",
            "NSMicrophoneUsageDescription": "Dictify records your voice to transcribe it into text.",
        },
    }
}

setup(name=NAME, app=["dictate.py"], options=OPTIONS, setup_requires=["py2app"])
