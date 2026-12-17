"""Updating the phone's app from the Mac: `walkie-gateway update` builds, signs and stages it, and the
gateway offers it.

A staged update is two files in the gateway's private folder: the signed app, and a note with its
package, version, size and SHA-256. The gateway reads both once, as it starts, so the app it offers
always comes with the code it runs. phone.py describes how the phone fetches it.

The app makes its own checks before it installs anything. The ones here only save a wasted trip.
"""
import hashlib
import json
import os
import re
import subprocess

from . import security

ANDROID_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "android"))
APP_FILE = "update.apk"
NOTE_FILE = "update.json"
MAX_APP_BYTES = 32 << 20    # the app refuses a larger one
VERSION_NAME = re.compile(r"[0-9A-Za-z.+-]{1,40}")
BADGING = re.compile(r"package: name='([^']*)' versionCode='(\d+)' versionName='([^']*)'")


class UpdateError(Exception):
    """Why an update stopped, as a sentence for the person who ran it."""


class StagedApp:
    """The app the gateway offers."""

    def __init__(self, data, code, name, sha256):
        self.data, self.code, self.name, self.sha256 = data, code, name, sha256

    def offer(self):
        return {"t": "update", "code": self.code, "name": self.name, "size": len(self.data), "sha256": self.sha256}


def load(state_dir):
    """The staged app, or None if there's none, or if its files don't match each other."""
    try:
        with open(os.path.join(state_dir, NOTE_FILE)) as f:
            note = json.load(f)
        with open(os.path.join(state_dir, APP_FILE), "rb") as f:
            data = f.read()
        if len(data) != note["size"] or hashlib.sha256(data).hexdigest() != note["sha256"]:
            return None
        return StagedApp(data, int(note["code"]), str(note["name"]), note["sha256"])
    except (OSError, KeyError, TypeError, ValueError):
        return None


def stage(state_dir, data, package, code, name):
    """Puts the app where the next start of the gateway finds it. The note goes last, so a half-written pair offers nothing."""
    security.private_dir(state_dir)
    app = StagedApp(data, code, name, hashlib.sha256(data).hexdigest())
    security.write_private(os.path.join(state_dir, APP_FILE), data)
    security.write_private(os.path.join(state_dir, NOTE_FILE), json.dumps(
        {"package": package, "code": code, "name": name, "size": len(data), "sha256": app.sha256}) + "\n")
    return app


def signing_key():
    """The key that signed the app on the phone. Never a new one: Android refuses an update signed with another key."""
    given = os.environ.get("WALKIE_KEYSTORE")
    if not given:
        raise UpdateError("Set WALKIE_KEYSTORE to the key that signed the app on your phone. An app signed with "
                          "another key can't update it.")
    path = os.path.abspath(os.path.expanduser(given))  # build.sh runs in its own folder
    for needed in (path, path + ".password"):
        if not os.path.isfile(needed):
            raise UpdateError("There's no file at %s. An update needs the key that signed the app on your phone, and "
                              "its password file. This command never makes a new key." % needed)
    return path


def build(keystore, test_app=False, android_dir=None):
    """Builds and signs the app. Returns its bytes, package, version code and version name, read back from the built app."""
    android_dir = android_dir or ANDROID_DIR
    script = os.path.join(android_dir, "build.sh")
    if not os.path.isfile(script):
        raise UpdateError("There's no %s. Run this command from a checkout of the repository." % script)
    done = subprocess.run([script] + (["--debug"] if test_app else []), env={**os.environ, "WALKIE_KEYSTORE": keystore},
                          stdin=subprocess.DEVNULL)
    if done.returncode:
        raise UpdateError("The app didn't build.")
    app = os.path.join(android_dir, "out", "walkie-talkie-debug.apk" if test_app else "walkie-talkie.apk")
    try:
        with open(app, "rb") as f:
            data = f.read()
        with open(app + ".version") as f:
            badging = BADGING.match(f.read())
    except OSError as e:
        raise UpdateError("Can't read the app that was built: %s." % e) from e
    package = "dev.walkietalkie.test" if test_app else "dev.walkietalkie"
    if not badging or badging[1] != package or not VERSION_NAME.fullmatch(badging[3]):
        raise UpdateError("The app that was built isn't %s with a version number." % package)
    if not 0 < len(data) <= MAX_APP_BYTES:
        raise UpdateError("The app that was built is %d bytes, and an update can be up to %d." % (len(data), MAX_APP_BYTES))
    return data, package, int(badging[2]), badging[3]


def check_newer(state_dir, code):
    """The phone refuses a version that isn't higher, so a lower number than last time is a mistake here."""
    staged = load(state_dir)
    if staged and code <= staged.code:
        raise UpdateError("The new app's version number, %d, isn't higher than the last one's, %d. Check this Mac's "
                          "clock." % (code, staged.code))
