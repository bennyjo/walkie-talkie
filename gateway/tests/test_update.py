"""Updating the phone's app: the version number, the update command, and the exchange the phone fetches it with."""
import asyncio
import hashlib
import hmac
import json
import os
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from unittest import mock

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from walkie_gateway import __main__ as commands
from walkie_gateway import security, update
from walkie_gateway.modlink import ModLink
from walkie_gateway.phone import PhoneServer

from .keys import KEY
from .test_phone import Phone, Recorder

ANDROID = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "..", "android"))
APP = bytes(range(256)) * 160    # 40,960 bytes: two whole parts and a short one


def run(*argv):
    """The exit code, and everything printed."""
    out = StringIO()
    with redirect_stdout(out), redirect_stderr(out):
        try:
            code = commands.main(list(argv))
        except SystemExit as e:
            print(e)
            code = 1
    return code, out.getvalue()


class VersionTest(unittest.TestCase):
    def version(self):
        out = subprocess.run([os.path.join(ANDROID, "build.sh"), "--version"], capture_output=True, text=True, check=True).stdout
        code, name = out.split()
        return int(code), name

    def test_each_build_gets_a_higher_number_than_the_last(self):
        first, name = self.version()
        self.assertGreater(first, 1)                # every build before this had 1
        self.assertLess(first, 2 ** 31)
        self.assertRegex(name, update.VERSION_NAME)
        with tempfile.TemporaryDirectory() as folder:   # a clock one second later
            with open(os.path.join(folder, "date"), "w") as f:
                f.write("#!/bin/sh\necho %d\n" % (first + 1735689600 + 1))
            os.chmod(os.path.join(folder, "date"), 0o755)
            with mock.patch.dict(os.environ, {"PATH": folder + ":" + os.environ["PATH"]}):
                self.assertEqual(self.version()[0], first + 1)

    def test_the_manifest_leaves_the_version_to_the_build(self):
        with open(os.path.join(ANDROID, "AndroidManifest.xml")) as f:
            self.assertNotIn("android:versionCode", f.read())


BUILD = """#!/bin/bash
cd "$(dirname "$0")"
echo "$WALKIE_KEYSTORE $*" > args
%s
mkdir -p out
name=walkie-talkie; [ "$1" = --debug ] && name=walkie-talkie-debug
printf 'the signed app' > out/$name.apk
echo "package: name='%s' versionCode='%s' versionName='%s' other='1'" > out/$name.apk.version
"""


class Gateway:
    """What a running gateway says to the update command."""

    def __init__(self, problem=None, busy=False):
        self.problem, self.busy, self.asked = problem, busy, []

    async def restart(self, body):
        self.asked.append(body)
        return {"problem": self.problem} if body.get("check") else {"busy": self.busy}


class UpdateCommandTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory(dir="/tmp")   # a socket's path has to be short
        self.addCleanup(self.cleanup, folder)
        self.home = os.path.realpath(folder.name)
        self.state = os.path.join(self.home, "s")
        self.android = os.path.join(self.home, "android")
        self.key = os.path.join(self.home, "key.jks")
        for path in (self.state, self.android, os.path.join(self.home, ".claude", "projects")):
            os.makedirs(path)
        for path in (self.key, self.key + ".password"):
            with open(path, "w") as f:
                f.write("secret")
        for patch in (mock.patch.dict(os.environ, {"HOME": self.home, "WALKIE_KEYSTORE": self.key}),
                      mock.patch.object(update, "ANDROID_DIR", self.android)):
            patch.start()
            self.addCleanup(patch.stop)
        self.script()
        self.assertEqual(run("install", "--login", os.path.join(self.home, ".claude"))[0], 0)
        self.mod = os.path.join(self.home, ".claude", "skills", "walk-voice", "hooks", "register.js")
        os.chmod(self.mod, 0o644)
        with open(self.mod, "w") as f:
            f.write("an old mod")

    def cleanup(self, folder):
        for path, _, _ in os.walk(folder.name):
            os.chmod(path, stat.S_IRWXU)
        folder.cleanup()

    def script(self, package="dev.walkietalkie", code=7, name="0.1.7-abc", first=""):
        path = os.path.join(self.android, "build.sh")
        with open(path, "w") as f:
            f.write(BUILD % (first, package, code, name))
        os.chmod(path, 0o755)

    def built(self):
        return os.path.exists(os.path.join(self.android, "args"))

    async def update(self, gateway=None, *argv):
        """Runs the command, with this gateway running if one is given."""
        link = ModLink(os.path.join(self.state, "mod.sock"), None)
        if gateway:
            link.restart = getattr(gateway, "restart", None)
            await link.start()
        try:
            return await asyncio.to_thread(run, "update", "--state", self.state, *argv)
        finally:
            if gateway:
                await link.stop()

    def assert_nothing_changed(self, gateway=None):
        self.assertIsNone(update.load(self.state))
        with open(self.mod) as f:
            self.assertEqual(f.read(), "an old mod")
        if gateway:
            self.assertTrue(all(body.get("check") for body in gateway.asked))

    async def test_it_stages_the_app_refreshes_the_mod_and_restarts_the_gateway(self):
        gateway = Gateway()
        code, out = await self.update(gateway)
        self.assertEqual(code, 0, out)
        staged = update.load(self.state)
        self.assertEqual(staged.data, b"the signed app")
        self.assertEqual(staged.offer(), {"t": "update", "code": 7, "name": "0.1.7-abc", "size": 14,
                                          "sha256": hashlib.sha256(b"the signed app").hexdigest()})
        for name in (update.APP_FILE, update.NOTE_FILE):
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.state, name)).st_mode), 0o600)
        with open(self.mod) as f:
            self.assertNotEqual(f.read(), "an old mod")
        program = os.path.join(os.path.dirname(sys.executable), "walkie-gateway")
        self.assertEqual(gateway.asked, [{"program": program, "check": True}, {"program": program}])
        self.assertIn("The gateway is restarting.", out)
        with open(os.path.join(self.android, "args")) as f:
            self.assertEqual(f.read().strip(), self.key)

    async def test_it_says_when_the_restart_waits(self):
        code, out = await self.update(Gateway(busy=True))
        self.assertEqual(code, 0)
        self.assertIn("restarts by itself when that's over", out)

    async def test_with_no_gateway_running_the_app_is_staged_for_the_next_start(self):
        code, out = await self.update()
        self.assertEqual(code, 0)
        self.assertIsNotNone(update.load(self.state))
        self.assertIn("No gateway is running", out)

    async def test_a_gateway_from_before_this_command_is_restarted_by_hand(self):
        code, out = await self.update(object())
        self.assertEqual(code, 0)
        self.assertIn("can't restart itself", out)
        self.assertIsNotNone(update.load(self.state))

    async def test_the_test_app_is_built_only_when_asked(self):
        self.script(package="dev.walkietalkie.test")
        code, out = await self.update(None, "--test-app")
        self.assertEqual(code, 0, out)
        with open(os.path.join(self.android, "args")) as f:
            self.assertEqual(f.read().split(), [self.key, "--debug"])

    async def test_it_never_makes_a_new_key(self):
        for change in ("unset", "no key", "no password"):
            with self.subTest(change), mock.patch.dict(os.environ):
                if change == "unset":
                    del os.environ["WALKIE_KEYSTORE"]
                elif change == "no key":
                    os.environ["WALKIE_KEYSTORE"] = os.path.join(self.home, "other.jks")
                else:
                    os.unlink(self.key + ".password")
                gateway = Gateway()
                code, out = await self.update(gateway)
                self.assertEqual(code, 1)
                self.assertIn("signed the app on your phone", out)
                self.assertIn("The gateway was left as it was.", out)
                self.assertFalse(self.built())
                self.assertEqual(gateway.asked, [])
                self.assert_nothing_changed()

    async def test_the_build_gets_the_keys_whole_path(self):
        # build.sh runs in its own folder, where a relative path would name no file, and so make a new key.
        with mock.patch.dict(os.environ, {"WALKIE_KEYSTORE": os.path.relpath(self.key)}):
            code, out = await self.update()
        self.assertEqual(code, 0, out)
        with open(os.path.join(self.android, "args")) as f:
            self.assertEqual(os.path.realpath(f.read().strip()), self.key)

    async def test_a_failed_build_changes_nothing(self):
        self.script(first="exit 3")
        gateway = Gateway()
        code, out = await self.update(gateway)
        self.assertEqual(code, 1)
        self.assertIn("The app didn't build.", out)
        self.assert_nothing_changed(gateway)

    async def test_an_app_that_is_not_this_one_changes_nothing(self):
        for script in ({"package": "com.example"}, {"name": "a name"}, {"code": ""}):
            with self.subTest(script):
                self.script(**script)
                gateway = Gateway()
                code, out = await self.update(gateway)
                self.assertEqual(code, 1)
                self.assertIn("isn't dev.walkietalkie with a version number", out)
                self.assert_nothing_changed(gateway)

    async def test_options_the_new_version_refuses_change_nothing(self):
        gateway = Gateway(problem="unrecognized arguments: --old")
        code, out = await self.update(gateway)
        self.assertEqual(code, 1)
        self.assertIn("unrecognized arguments: --old", out)
        self.assert_nothing_changed(gateway)

    async def test_a_mod_that_cannot_be_refreshed_leaves_the_gateway_alone(self):
        os.rename(os.path.join(self.home, ".claude"), os.path.join(self.home, "moved"))
        gateway = Gateway()
        code, out = await self.update(gateway)
        self.assertEqual(code, 1)
        self.assertIn("doesn't look like a Claude Code login folder", out)
        self.assertIsNone(update.load(self.state))
        self.assertTrue(all(body.get("check") for body in gateway.asked))

    async def test_a_version_no_higher_than_the_last_is_refused(self):
        self.assertEqual((await self.update())[0], 0)
        for number in (7, 6):
            self.script(code=number)
            code, out = await self.update()
            self.assertEqual(code, 1)
            self.assertIn("isn't higher", out)
        self.assertEqual(update.load(self.state).code, 7)

    async def test_staged_files_that_do_not_match_are_not_offered(self):
        self.assertEqual((await self.update())[0], 0)
        with open(os.path.join(self.state, update.APP_FILE), "ab") as f:
            f.write(b"!")
        self.assertIsNone(update.load(self.state))


class RestartTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.server = PhoneServer(security.PhoneStore(self.folder.name), Recorder())
        self.stop = asyncio.Event()
        self.restart = commands.Restart(["serve", "--port", "1", "--pair"], self.server, self.stop)

    def program(self, text):
        path = os.path.join(self.folder.name, "program")
        with open(path, "w") as f:
            f.write("#!/bin/sh\n" + text)
        os.chmod(path, 0o755)
        return path

    async def test_it_keeps_the_options_but_never_opens_a_new_pairing_window(self):
        options = ["serve", "--pair", "--pai", "--pa", "--port", "8800", "--state", "/s", "--no-heard"]
        self.assertEqual(commands.restart_options(options), ["serve", "--port", "8800", "--state", "/s", "--no-heard"])

    async def test_the_check_runs_the_new_code_with_the_running_options(self):
        program = self.program('[ "$*" = "serve --port 1 --check" ] || { echo "got $*" >&2; exit 1; }')
        self.assertEqual(await self.restart.asked({"program": program, "check": True}), {"problem": None})
        program = self.program("echo no such option >&2; exit 2")
        self.assertEqual(await self.restart.asked({"program": program, "check": True}), {"problem": "no such option"})
        self.assertTrue((await self.restart.asked({"program": "/nowhere", "check": True}))["problem"])
        self.assertTrue((await self.restart.asked({"program": "relative"}))["problem"])
        self.assertIsNone(self.restart.program)
        self.assertFalse(self.stop.is_set())

    async def test_it_waits_for_the_call_to_end_and_its_last_words(self):
        now = [0.0]
        self.server.clock = lambda: now[0]
        self.server.run_id = self.server.approved_run = "run"
        self.assertEqual(await self.restart.asked({"program": "/new"}), {"busy": True})
        await asyncio.sleep(0.7)
        self.assertFalse(self.stop.is_set())
        self.assertIsNone(self.restart.program)     # Ctrl+C now stops the gateway, and starts nothing
        self.server.end_run()
        self.assertTrue(self.server.busy())
        now[0] = 9
        await asyncio.wait_for(self.stop.wait(), 2)
        self.assertEqual(self.restart.program, "/new")

    async def test_it_waits_for_a_pairing(self):
        self.server.pairing = security.PairingWindow()
        self.assertTrue(self.server.busy())
        self.assertTrue(self.server.pairing.attempt(self.server.pairing.code))
        self.assertFalse(self.server.busy())


class OfferTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.store = security.PhoneStore(self.folder.name)
        self.token = self.store.pair("127.0.0.1", KEY.public)
        self.app = update.stage(self.folder.name, APP, "dev.walkietalkie", 9, "0.1.9-abc")
        self.server = PhoneServer(self.store, Recorder(), update=update.load(self.folder.name))
        self.port = await self.server.start("127.0.0.1", 0)

    async def asyncTearDown(self):
        await self.server.stop()
        self.folder.cleanup()

    async def test_the_exchange_an_old_app_relies_on_never_changes(self):
        """An app already on a phone speaks exactly this, byte for byte. If this test fails, that app can't fetch
        its update any more: change the code back, not the test. It uses nothing from the gateway on purpose."""
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)

        async def read():
            length, kind = struct.unpack(">IB", await asyncio.wait_for(reader.readexactly(5), 2))
            return kind, await reader.readexactly(length)

        def keyed(label, *nonces):
            return hmac.new(bytes.fromhex(self.token), "|".join((label,) + nonces).encode(), hashlib.sha256)

        kind, challenge = await read()
        self.assertEqual(kind, 1)
        theirs, mine = json.loads(challenge)["nonce"], "0123456789abcdef" * 2
        auth = json.dumps({"t": "auth", "nonce": mine, "mac": keyed("phone", theirs, mine).hexdigest(),
                           "run": "ab" * 16, "down": 0}).encode()
        writer.write(struct.pack(">IB", len(auth), 1) + auth)
        box = AESGCM(keyed("frames", theirs, mine).digest())
        counts = {"in": 0, "out": 0}

        async def opened():
            kind, body = await read()
            self.assertEqual(kind, 4)
            self.assertLessEqual(len(body), 16384)      # the app closes the connection over a longer frame
            counts["in"] += 1
            plain = box.decrypt(struct.pack(">IQ", 2, counts["in"]), body, None)
            return plain[0], plain[1:]

        def ask(text):
            counts["out"] += 1
            body = box.encrypt(struct.pack(">IQ", 1, counts["out"]), b"\x01" + text, None)
            writer.write(struct.pack(">IB", len(body), 4) + body)

        kind, answer = await opened()
        answer = json.loads(answer)
        self.assertEqual((kind, answer["t"], answer["mac"]), (1, "ok", keyed("gateway", theirs, mine).hexdigest()))
        self.assertEqual((answer["up"], answer["approved"]), (-1, False))
        kind, offer = await opened()
        self.assertEqual((kind, json.loads(offer)), (1, {
            "t": "update", "code": 9, "name": "0.1.9-abc", "size": 40960, "sha256": hashlib.sha256(APP).hexdigest()}))
        got = b""
        while len(got) < 40960:
            ask(b'{"t":"update-get","at":%d}' % len(got))
            kind, part = await opened()
            self.assertEqual((kind, part[:4]), (5, struct.pack(">I", len(got))))
            self.assertEqual(len(part) - 4, min(16000, 40960 - len(got)))
            got += part[4:]
        self.assertEqual(got, APP)
        writer.close()

    async def messages(self, phone):
        """Everything the gateway has sent, up to its answer to a ping."""
        phone.send(ping())
        got = []
        while True:
            kind, payload = await phone.read()
            if kind == 1 and json.loads(payload)["t"] == "pong":
                return got
            got.append((kind, payload))

    async def test_nothing_is_offered_or_sent_during_a_call(self):
        browse = await Phone(self.port, self.token, run="browse").connect()
        await browse.login()
        self.assertEqual(len(await self.messages(browse)), 1)
        nonce = await browse.ask_nonce()
        phone = await Phone(self.port, self.token).connect()
        self.assertTrue((await phone.login(approve=phone.approval(nonce)))["approved"])
        phone.send(get(0))
        self.assertEqual(await self.messages(phone), [])
        self.server.end_run()
        phone.send(get(0))
        self.assertEqual([kind for kind, _ in await self.messages(phone)], [5])
        self.assertEqual(self.server.conversation.messages, [])
        browse.close()
        phone.close()

    async def test_a_request_outside_the_app_gets_nothing(self):
        phone = await Phone(self.port, self.token).connect()
        await phone.login()
        await self.messages(phone)
        for at in (-1, len(APP), 1 << 40, "0", None, True, 1.5):
            phone.send(get(at))
        self.assertEqual(await self.messages(phone), [])
        phone.close()

    async def test_with_nothing_staged_nothing_is_offered(self):
        self.server.update = None
        phone = await Phone(self.port, self.token).connect()
        await phone.login()
        phone.send(get(0))
        self.assertEqual(await self.messages(phone), [])
        phone.close()


def get(at):
    body = json.dumps({"t": "update-get", "at": at}).encode()
    return struct.pack(">IB", len(body), 1) + body


def ping():
    return struct.pack(">IB", 12, 1) + b'{"t":"ping"}'


if __name__ == "__main__":
    unittest.main()
