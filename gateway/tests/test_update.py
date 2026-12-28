"""Updating the phone's app: the version number, the update command, and the exchange the phone fetches it with."""
import asyncio
import hashlib
import hmac
import json
import os
import re
import signal
import stat
import struct
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from unittest import mock

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from walkie_gateway import __main__ as commands
from walkie_gateway import security, speech, update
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

    def test_every_place_that_says_the_version_agrees(self):
        root = os.path.join(ANDROID, "..")
        with open(os.path.join(root, "gateway", "pyproject.toml"), "rb") as f:
            version = tomllib.load(f)["project"]["version"]     # the place to change it
        self.assertRegex(version, r"^\d+\.\d+\.\d+$")
        with open(os.path.join(root, "gateway", "uv.lock"), "rb") as f:
            locked = {package["name"]: package["version"] for package in tomllib.load(f)["package"]}
        with open(os.path.join(root, "mod", "walk-voice", ".claude-plugin", "plugin.json")) as f:
            plugin = json.load(f)["version"]
        self.assertEqual((locked["walkie-gateway"], plugin), (version, version))
        self.assertEqual(self.version()[1].split("-")[0], version)

    def test_the_manifest_leaves_the_version_to_the_build(self):
        with open(os.path.join(ANDROID, "AndroidManifest.xml")) as f:
            self.assertNotIn("android:versionCode", f.read())


TOOL = """#!/bin/sh
echo "$(basename "$0") $*" >> "$TOOL_LOG"
case "$(basename "$0") $1" in
  "aapt2 link") touch "$3" ;;
  "zipalign -f") touch "$6" ;;
esac
"""


class KeystoreTest(unittest.TestCase):
    """The real build.sh, with stand-ins for Android's tools."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = os.path.realpath(folder.name)
        self.tools, self.log = os.path.join(self.root, "tools"), os.path.join(self.root, "log")
        for path in ("android/src/main", "android/src/release", "gateway", "bin", "tools/bt/37", "tools/pf",
                     "tools/jdk/21/Contents/Home/bin"):
            os.makedirs(os.path.join(self.root, path))
        for tool in ("bin/zip", "tools/bt/37/aapt2", "tools/bt/37/d8", "tools/bt/37/zipalign", "tools/bt/37/apksigner",
                     "tools/jdk/21/Contents/Home/bin/javac", "tools/jdk/21/Contents/Home/bin/keytool"):
            with open(os.path.join(self.root, tool), "w") as f:
                f.write(TOOL)
            os.chmod(os.path.join(self.root, tool), 0o755)
        for name in ("tools/build-tools.zip", "tools/platform.zip", "tools/jdk.tgz", "tools/pf/android.jar",
                     "release.jks", "release.jks.password"):
            open(os.path.join(self.root, name), "w").close()
        shutil.copy(os.path.join(ANDROID, "build.sh"), os.path.join(self.root, "android"))
        shutil.copy(os.path.join(ANDROID, "..", "gateway", "pyproject.toml"), os.path.join(self.root, "gateway"))

    def test_a_relative_key_path_means_the_folder_the_build_was_run_from(self):
        env = {"PATH": os.path.join(self.root, "bin") + ":/usr/bin:/bin", "HOME": self.root, "TOOL_LOG": self.log,
               "WALKIE_ANDROID_TOOLCHAIN": self.tools, "WALKIE_KEYSTORE": "release.jks"}
        done = subprocess.run(["android/build.sh"], cwd=self.root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        with open(self.log) as f:
            ran = f.read()
        self.assertIn("apksigner sign --ks %s --ks-pass file:%s.password " % ((os.path.join(self.root, "release.jks"),) * 2), ran)
        self.assertNotIn("keytool", ran)    # it made no new key
        self.assertFalse(os.path.exists(os.path.join(self.root, "android", "release.jks.password")))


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

    def __init__(self, problem=None, busy=False, code=commands.CODE_DIR):
        self.problem, self.busy, self.code, self.asked = problem, busy, code, []

    async def restart(self, body):
        self.asked.append(body)
        return {"code": self.code, "problem": self.problem} if body.get("check") else {"busy": self.busy}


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
        self.assertEqual(gateway.asked, [{"check": True}, {}])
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
        self.assertIn("is from before this command", out)
        self.assertIn("stop it with Ctrl+C", out)
        self.assertIsNotNone(update.load(self.state))

    async def test_a_gateway_from_another_checkout_is_restarted_by_hand(self):
        gateway = Gateway(code="/another/checkout", problem="its own trouble")
        code, out = await self.update(gateway)
        self.assertEqual(code, 0, out)
        self.assertIn("runs from another checkout", out)
        self.assertIn("start it from this checkout", out)
        self.assertEqual(gateway.asked, [{"check": True}])
        self.assertIsNotNone(update.load(self.state))

    async def test_a_failure_after_the_mod_was_refreshed_says_so(self):
        gateway = Gateway()
        with mock.patch.object(update, "stage", side_effect=OSError("No space left")):
            code, out = await self.update(gateway)
        self.assertEqual(code, 1)
        self.assertIn("No space left", out)
        self.assertIn("The mod was already refreshed", out)
        self.assertEqual(gateway.asked, [{"check": True}])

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
        self.restart = commands.Restart(["serve", "--port", "1", "--pair"], self.server, self.stop, self.program("exit 0"))

    def program(self, text):
        """What the checkout's code does now."""
        path = os.path.join(self.folder.name, "program")
        with open(path, "w") as f:
            f.write("#!/bin/sh\n" + text)
        os.chmod(path, 0o755)
        return path

    async def check(self):
        answer = await self.restart.asked({"check": True})
        self.assertEqual(answer["code"], commands.CODE_DIR)
        return answer["problem"]

    async def test_it_keeps_the_options_but_never_opens_a_new_pairing_window(self):
        options = ["serve", "--pair", "--pai", "--pa", "--port", "8800", "--state", "/s", "--no-heard"]
        self.assertEqual(commands.restart_options(options), ["serve", "--port", "8800", "--state", "/s", "--no-heard"])

    async def test_the_check_runs_the_new_code_with_the_running_options(self):
        self.program('[ "$*" = "serve --port 1 --check" ] || { echo "got $*" >&2; exit 1; }')
        self.assertIsNone(await self.check())
        self.program("echo no such option >&2; exit 2")
        self.assertEqual(await self.check(), "no such option")
        os.unlink(self.restart.program)
        self.assertIn("No such file", await self.check())
        self.assertFalse(self.restart.due or self.stop.is_set())

    async def test_a_request_cannot_name_the_program(self):
        marker = os.path.join(self.folder.name, "ran")
        other = os.path.join(self.folder.name, "other")
        with open(other, "w") as f:
            f.write("#!/bin/sh\ntouch %s\n" % marker)
        os.chmod(other, 0o755)
        own = self.restart.program
        await self.restart.asked({"check": True, "program": other})
        await self.restart.asked({"program": other})
        await asyncio.wait_for(self.stop.wait(), 5)
        self.assertEqual(self.restart.program, own)
        self.assertFalse(os.path.exists(marker))
        self.assertEqual(commands.Restart([], None, None).program,
                         os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "walkie-gateway"))

    async def test_it_waits_for_the_call_to_end_and_its_last_words(self):
        now = [0.0]
        self.server.clock = lambda: now[0]
        self.server.run_id = self.server.approved_run = "run"
        self.assertEqual(await self.restart.asked({}), {"busy": True})
        await asyncio.sleep(0.7)
        self.assertFalse(self.stop.is_set())
        self.assertFalse(self.restart.due)          # Ctrl+C now stops the gateway, and starts nothing
        self.server.end_run()
        self.assertTrue(self.server.busy())
        now[0] = 9
        await asyncio.wait_for(self.stop.wait(), 5)
        self.assertTrue(self.restart.due)

    async def test_code_that_broke_during_the_call_does_not_replace_the_gateway(self):
        self.server.run_id = self.server.approved_run = "run"
        self.assertIsNone(await self.check())
        self.assertEqual(await self.restart.asked({}), {"busy": True})
        waiting = self.restart.waiting
        self.program("echo SyntaxError >&2; exit 1")
        self.server.approved_run = None
        with self.assertLogs("walkie.gateway", "WARNING") as logged:
            await asyncio.wait_for(waiting, 5)
        self.assertIn("can't start: SyntaxError", logged.output[0])
        self.assertFalse(self.restart.due or self.stop.is_set())
        self.program("exit 0")
        await self.restart.asked({})                # a later update still works
        await asyncio.wait_for(self.stop.wait(), 5)
        self.assertTrue(self.restart.due)

    async def test_a_call_that_starts_during_the_last_check_is_not_cut_off(self):
        self.program("sleep 0.5")
        await self.restart.asked({})
        await asyncio.sleep(0.1)
        self.server.approved_run = "run"
        await asyncio.sleep(1)
        self.assertFalse(self.stop.is_set())
        self.server.approved_run = None
        await asyncio.wait_for(self.stop.wait(), 5)

    async def test_it_waits_for_a_pairing(self):
        self.server.pairing = security.PairingWindow()
        self.assertTrue(self.server.busy())
        self.server.pairing.code = None     # as a pairing that worked leaves it
        self.assertFalse(self.server.busy())


class ServeTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir="/tmp")    # a socket's path has to be short
        self.addCleanup(folder.cleanup)
        self.state = os.path.join(folder.name, "s")
        self.models = os.path.join(folder.name, "m")
        for name in (speech.PARAKEET, speech.KOKORO, "silero_vad.onnx"):
            os.makedirs(os.path.join(self.models, name))
        self.program = os.path.join(folder.name, "walkie-gateway")
        with open(self.program, "w") as f:
            f.write("#!/bin/sh\nexit 0\n")
        os.chmod(self.program, 0o755)
        self.options = ["--state", self.state, "--models", self.models]

    def test_the_check_says_what_would_stop_a_start(self):
        local = ["--bind", "127.0.0.1"]
        self.assertEqual(run("serve", "--check", *self.options, *local)[0], 0)
        code, out = run("serve", "--check", *self.options, "--bind", "10.0.0.1")
        self.assertEqual(code, 1)
        self.assertIn("Refusing to listen on 10.0.0.1", out)
        code, out = run("serve", "--check", *self.options, *local, "--enforce-speaker")
        self.assertEqual(code, 1)
        self.assertIn("needs a voiceprint", out)
        with mock.patch.object(security, "tailscale_address", side_effect=security.SecurityError("Tailscale has no address here.")):
            code, out = run("serve", "--check", *self.options)
        self.assertEqual(code, 1)
        self.assertIn("Tailscale has no address here.", out)
        with mock.patch.object(security, "tailscale_address", return_value="127.0.0.1"):
            self.assertEqual(run("serve", "--check", *self.options)[0], 0)
        # Tailscale can still name its address while it's stopped, when this Mac doesn't have it.
        with mock.patch.object(security, "tailscale_address", return_value="100.64.0.1"):
            for bind in ([], ["--bind", "100.64.0.1"]):
                code, out = run("serve", "--check", *self.options, *bind)
                self.assertEqual(code, 1)
                self.assertIn("This Mac has no address 100.64.0.1 now.", out)
        os.rmdir(os.path.join(self.models, speech.KOKORO))
        code, out = run("serve", "--check", *self.options, *local)
        self.assertEqual(code, 1)
        self.assertIn("Run gateway/fetch-models.sh", out)

    def test_a_running_gateway_offers_the_app_and_starts_the_new_code_in_its_place(self):
        """The whole restart, with stand-ins only for the models and for the call that replaces the process."""
        token = security.PhoneStore(security.private_dir(self.state)).pair("127.0.0.1", KEY.public)
        update.stage(self.state, APP, "dev.walkietalkie", 9, "0.1.9-abc")
        ports, seen = [], {}
        start = PhoneServer.start

        async def started(server, host, port):
            ports.append(await start(server, host, port))
            return ports[0]

        async def phone():
            phone = await Phone(ports[0], token).connect()
            await phone.login()
            while True:
                message = json.loads((await phone.read())[1])
                if message["t"] == "update":
                    phone.close()
                    return message

        def drive():
            try:
                until = time.monotonic() + 10
                while not ports and time.monotonic() < until:
                    time.sleep(0.05)
                seen["offer"] = asyncio.run(phone())
                seen["answer"] = commands._post(os.path.join(self.state, "mod.sock"), "/restart")
            except BaseException as e:
                seen["error"] = e
            if "answer" not in seen or seen["answer"][0] != 200:
                os.kill(os.getpid(), signal.SIGINT)     # ends serve, so the test fails rather than hangs

        options = ["serve", *self.options, "--bind", "127.0.0.1", "--port", "0", "--pair"]
        driver = threading.Thread(target=drive)
        with mock.patch.object(sys, "executable", os.path.join(os.path.dirname(self.program), "python")), \
                mock.patch.object(commands, "Speech"), mock.patch.object(commands, "VoiceDetector"), \
                mock.patch.object(commands, "keep_mac_awake", return_value=None), \
                mock.patch.object(security, "PAIR_SECONDS", 2), \
                mock.patch.object(PhoneServer, "start", started), mock.patch.object(os, "execv") as execv:
            driver.start()
            code, out = run(*options)
            driver.join()
        self.assertNotIn("error", seen)
        self.assertEqual(code, 0, out)
        self.assertEqual((seen["offer"]["code"], seen["offer"]["size"]), (9, len(APP)))
        self.assertEqual(seen["answer"][2], {"busy": True})     # the pairing window was still open
        execv.assert_called_once_with(self.program, [self.program, *options[:-1]])   # no --pair
        self.assertIn("enter the address 127.0.0.1 and the code", out)
        self.assertFalse(os.path.exists(os.path.join(self.state, "mod.sock")))


class OldApp:
    """The app's side of what must not change, written out. It uses nothing from the gateway, on purpose."""

    async def connect(self, port):
        self.reader, self.writer = await asyncio.open_connection("127.0.0.1", port)
        kind, challenge = await self.read()
        challenge = json.loads(challenge)
        assert kind == 1 and challenge["t"] == "challenge"
        self.theirs, self.mine = challenge["nonce"], "0123456789abcdef" * 2
        self.came = self.went = 0

    async def read(self):
        length, kind = struct.unpack(">IB", await asyncio.wait_for(self.reader.readexactly(5), 2))
        assert length <= 16384      # the app closes the connection over a longer frame
        return kind, await self.reader.readexactly(length)

    def send(self, message):
        text = json.dumps(message).encode()
        self.writer.write(struct.pack(">IB", len(text), 1) + text)

    async def login(self, token):
        def keyed(label):
            return hmac.new(bytes.fromhex(token), "|".join((label, self.theirs, self.mine)).encode(), hashlib.sha256)

        self.send({"t": "auth", "nonce": self.mine, "mac": keyed("phone").hexdigest(), "run": "ab" * 16, "down": 0})
        self.box, self.proof = AESGCM(keyed("frames").digest()), keyed("gateway").hexdigest()
        kind, answer = await self.opened()
        return kind, json.loads(answer)

    async def pair(self, code, key):
        def keyed(*parts):
            secret = hashlib.sha256(b"walkie-pair|" + code.encode()).digest()
            return hmac.new(secret, "|".join(parts).encode(), hashlib.sha256)

        assert re.fullmatch("[0-9a-f]{32}", self.theirs)    # the app proves nothing to any other nonce
        self.send({"t": "pair-proof", "nonce": self.mine, "key": key,
                   "mac": keyed("pair", self.theirs, self.mine, key).hexdigest()})
        self.box = AESGCM(keyed("frames", self.theirs, self.mine).digest())
        return await self.opened()

    async def opened(self):
        kind, body = await self.read()
        assert kind == 4
        self.came += 1
        plain = self.box.decrypt(struct.pack(">IQ", 2, self.came), body, None)
        return plain[0], plain[1:]

    def ask(self, text):
        self.went += 1
        body = self.box.encrypt(struct.pack(">IQ", 1, self.went), b"\x01" + text, None)
        self.writer.write(struct.pack(">IB", len(body), 4) + body)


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

    # An app already on a phone speaks exactly what the next three tests say, byte for byte. If one fails, that
    # app can't fetch its update any more: change the code back, not the test.

    async def old_app(self):
        app = OldApp()
        await app.connect(self.port)
        self.addCleanup(app.writer.close)
        return app

    async def test_the_exchange_an_old_app_relies_on_never_changes(self):
        app = await self.old_app()
        kind, answer = await app.login(self.token)
        self.assertEqual((kind, answer["t"], answer["mac"]), (1, "ok", app.proof))
        self.assertEqual((answer["up"], answer["approved"]), (-1, False))
        self.assertNotIn("expired", answer)
        kind, offer = await app.opened()
        self.assertEqual((kind, json.loads(offer)), (1, {
            "t": "update", "code": 9, "name": "0.1.9-abc", "size": 40960, "sha256": hashlib.sha256(APP).hexdigest()}))
        got = b""
        while len(got) < 40960:
            app.ask(b'{"t":"update-get","at":%d}' % len(got))
            kind, part = await app.opened()
            self.assertEqual((kind, part[:4]), (5, struct.pack(">I", len(got))))
            self.assertEqual(len(part) - 4, min(16000, 40960 - len(got)))
            got += part[4:]
        self.assertEqual(got, APP)
        app.ask(b'{"t":"ping","ms":1234}')
        kind, pong = await app.opened()
        self.assertEqual((kind, json.loads(pong)), (1, {"t": "pong", "ms": 1234}))

    async def test_how_an_old_app_hears_that_its_pairing_has_run_out_never_changes(self):
        self.store.paired_at -= 31 * 86400
        app = await self.old_app()
        kind, answer = await app.login(self.token)
        self.assertEqual((kind, answer), (1, {"t": "ok", "mac": app.proof, "up": -1, "approved": False, "expired": True}))
        self.assertEqual(await app.reader.read(), b"")

    async def test_how_an_old_app_pairs_again_never_changes(self):
        # From before this, an app that pairs with "pair" can't: its pairing trusted whatever was in between. It
        # still fetches its update, as above, for as long as it's paired.
        self.server.pairing = security.PairingWindow()
        app = await self.old_app()
        kind, answer = await app.pair(self.server.pairing.shown().replace("-", ""), KEY.public)
        answer = json.loads(answer)
        self.assertEqual((kind, sorted(answer), answer["t"]), (1, ["t", "token"], "paired"))
        self.assertRegex(answer["token"], "^[0-9a-f]{64}$")
        self.assertEqual(await app.reader.read(), b"")
        app = await self.old_app()      # and the new token works
        self.assertEqual((await app.login(answer["token"]))[1]["mac"], app.proof)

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
