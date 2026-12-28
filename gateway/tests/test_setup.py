"""The setup command and the Tailscale fallback, with a throwaway home, and stand-ins for the downloads and Tailscale."""
import json
import os
import socket
import stat
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from unittest import mock

from walkie_gateway import __main__ as commands
from walkie_gateway import security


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


class SetupTest(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.home = os.path.realpath(home.name)
        self.addCleanup(self.cleanup, home)
        self.steps = []             # what ran, in order
        self.download = 0           # the download's exit code
        self.state = os.path.join(self.home, "s")
        self.default = self.login(".claude")
        self.other = self.login(".claude-other")
        env = {"HOME": self.home, "PATH": os.environ["PATH"], "WALKIE_TALKIE_STATE": self.state,
               "WALKIE_TALKIE_MODELS": os.path.join(self.home, "m")}
        for patcher in (mock.patch.dict(os.environ, env, clear=True),
                        mock.patch.object(commands.subprocess, "run", self.ran),
                        mock.patch("builtins.input", self.pressed),
                        mock.patch.object(commands, "serve", self.served)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def cleanup(self, home):
        for folder, _, _ in os.walk(self.home):
            os.chmod(folder, stat.S_IRWXU)
        home.cleanup()

    def login(self, name):
        path = os.path.join(self.home, name)
        os.makedirs(os.path.join(path, "projects"))
        return path

    def ran(self, command, **options):
        self.assertEqual([os.path.basename(part) for part in command], ["fetch-models.sh"])
        self.assertTrue(os.access(command[0], os.X_OK))
        self.steps.append(("fetch", options["env"]["WALKIE_TALKIE_MODELS"]))
        return subprocess.CompletedProcess(command, self.download)

    def pressed(self, prompt):
        self.assertIn("press Enter", prompt)
        self.steps.append(("enter", sorted(self.config()["logins"])))
        return ""

    async def served(self, args, options):
        self.steps.append(("serve", args.pair, args.bind, args.port, args.state))
        self.options = options

    def config(self):
        with open(security.connect_config_path()) as f:
            return json.load(f)

    def set_up(self, *argv):
        self.steps.clear()
        return run("setup", "--bind", "127.0.0.1", "--port", "0", *argv)

    def installed(self, login):
        return os.path.isfile(os.path.join(login, "skills", "walk-voice", "hooks", "register.js"))

    def test_it_downloads_then_installs_then_pairs_once_the_phone_is_ready(self):
        code, out = self.set_up()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.steps, [("fetch", os.path.join(self.home, "m")), ("enter", [self.default]),
                                      ("serve", True, "127.0.0.1", 0, self.state)])
        self.assertIn("Claude Code login: %s, the default." % self.default, out)
        self.assertTrue(self.installed(self.default))
        self.assertFalse(self.installed(self.other))
        self.assertEqual(commands.restart_options(self.options)[:3], ["serve", "--port", "0"])    # what a restart runs

    def test_it_installs_into_the_login_that_claude_config_dir_names(self):
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": self.other}):
            code, out = self.set_up()
        self.assertEqual(code, 0, out)
        self.assertIn("Claude Code login: %s, from CLAUDE_CONFIG_DIR." % self.other, out)
        self.assertEqual(list(self.config()["logins"]), [self.other])
        self.assertFalse(self.installed(self.default))

    def test_a_named_login_wins_over_claude_config_dir(self):
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": self.other}):
            self.set_up("--login", self.default)
        self.assertEqual(list(self.config()["logins"]), [self.default])

    def test_a_second_run_changes_no_settings(self):
        run("install", "--login", self.default, "--login", self.other, "--deny", "secret-project",
            "--deny-on", self.other, "made-up-employer", "--name-login", self.other, "Other")
        before = self.config()
        code, out = self.set_up()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.config(), before)
        self.assertIn("already set up: %s, %s." % (self.default, self.other), out)

    def test_a_later_run_never_adds_a_login_by_itself(self):
        run("install", "--login", self.default, "--login", self.other)
        run("install", "--remove-login", self.default)
        code, out = self.set_up()
        self.assertEqual(code, 0, out)
        self.assertEqual(list(self.config()["logins"]), [self.other])
        self.assertFalse(self.installed(self.default))
        self.assertIn("To add it, run this again with --login '%s'." % self.default, out)

    def test_what_would_stop_the_gateway_stops_the_setup_before_the_download(self):
        with socket.socket() as taken:
            taken.bind(("127.0.0.1", 0))
            taken.listen()
            port = taken.getsockname()[1]
            problems = {
                "Refusing to listen on 10.0.0.1": ["--bind", "10.0.0.1"],
                "already listens on 127.0.0.1, port %d" % port: ["--port", str(port)],
                "doesn't look like a Claude Code login folder": ["--login", self.home],
            }
            for problem, argv in problems.items():
                code, out = self.set_up(*argv)
                self.assertEqual((code, self.steps), (1, []), problem)
                self.assertIn(problem, out)
        self.assertFalse(os.path.exists(security.connect_config_path()))

    def test_a_running_gateway_is_left_alone(self):
        os.makedirs(self.state)
        with socket.socket(socket.AF_UNIX) as gateway:
            gateway.bind(os.path.join(self.state, "mod.sock"))
            gateway.listen()
            code, out = self.set_up()
        self.assertEqual((code, self.steps), (1, []))
        self.assertIn("A gateway is already running on this Mac.", out)

    def test_a_failed_download_installs_nothing_and_shows_no_code(self):
        self.download = 1
        code, out = self.set_up()
        self.assertEqual((code, len(self.steps)), (1, 1))
        self.assertIn("Free some space if the disk is full", out)
        self.assertIn("Run this again to carry on", out)
        self.assertFalse(os.path.exists(security.connect_config_path()))

    def test_a_login_emptied_by_hand_is_not_added_back_when_it_was_removed(self):
        run("install", "--login", self.default)
        path = security.connect_config_path()
        config = self.config()
        config["removed"] = config.pop("logins")
        with open(path, "w") as f:
            json.dump(config, f)
        mod = os.path.join(self.default, "skills", "walk-voice")
        for folder, _, _ in os.walk(mod):
            os.chmod(folder, stat.S_IRWXU)
        os.remove(os.path.join(mod, "hooks", "register.js"))
        code, out = self.set_up()
        self.assertEqual((code, self.steps), (1, []))
        self.assertIn("A login you removed isn't added back.", out)
        self.assertNotIn("logins", self.config())
        self.assertEqual(list(self.config()["removed"]), [self.default])
        self.assertFalse(self.installed(self.default))

    def test_with_nobody_at_the_keyboard_it_shows_no_code(self):
        with mock.patch("builtins.input", side_effect=EOFError):
            code, out = self.set_up()
        self.assertEqual(code, 1)
        self.assertNotIn("serve", [step[0] for step in self.steps])
        self.assertIn("uv run --project gateway walkie-gateway serve --pair", out)


class TailscaleTest(unittest.TestCase):
    """With a stand-in for Tailscale's command line. The real one never runs here."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "bin")
        self.app = os.path.join(folder.name, "Tailscale.app", "Contents", "MacOS", "Tailscale")
        os.makedirs(self.path)
        os.makedirs(os.path.dirname(self.app))
        for patcher in (mock.patch.dict(os.environ, {"PATH": self.path}), mock.patch.object(security, "TAILSCALE_APP", self.app)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def put(self, path, body):
        with open(path, "w") as f:
            f.write('#!/bin/sh\n[ "$*" = "ip -4" ] && [ "$TAILSCALE_BE_CLI" = 1 ] || exit 9\n%s\n' % body)
        os.chmod(path, 0o755)

    def test_the_one_on_path_comes_first(self):
        self.put(os.path.join(self.path, "tailscale"), "echo 100.64.0.1")
        self.put(self.app, "echo 100.64.0.2")
        self.assertEqual(security.tailscale_address(), "100.64.0.1")

    def test_without_one_on_path_the_mac_apps_own_is_used(self):
        self.put(self.app, "echo 100.64.0.2")
        self.assertEqual(security.tailscale_address(), "100.64.0.2")

    def test_without_tailscale_it_says_where_to_get_it(self):
        with self.assertRaisesRegex(security.SecurityError, "isn't installed on this Mac.*https://tailscale.com/download.*run this again"):
            security.tailscale_address()

    def test_when_its_not_connected_it_says_to_connect(self):
        for body in ("echo 'Tailscale is stopped.' >&2; exit 1", "exit 0", "echo 192.168.1.5"):
            self.put(self.app, body)
            with self.assertRaisesRegex(security.SecurityError, "isn't connected on this Mac.*Open the Tailscale app.*connect"):
                security.tailscale_address()


if __name__ == "__main__":
    unittest.main()
