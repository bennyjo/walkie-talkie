"""Runs the gateway. See README.md, or run: walkie-gateway serve --help"""
import argparse
import asyncio
import errno
import json
import logging
import os
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import termios
import time

from . import recording, security, update, voiceprint
from .conversation import SPEAKER_THRESHOLDS, Conversation
from .front_desk import MOD_DIR
from .modlink import ModLink, in_use
from .phone import PhoneServer
from .speech import OpusDecoder, OpusEncoder, SpeakerCheck, Speech, VoiceDetector, check_models, default_models_dir, talk_file

log = logging.getLogger("walkie.gateway")

DEFAULT_PORT = 8791
CODE_DIR = os.path.dirname(os.path.realpath(__file__))     # which checkout this process runs from
MOD_NAME = "walk-voice"
MOD_FILES = (".claude-plugin/plugin.json", "hooks/hooks.json")  # and every hooks/*.js
LOGIN_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,39}")
UNREADABLE = "Can't read %s: %s. Nothing was changed. Fix the file, or move it away to start over."


def keep_mac_awake():
    """The Mac stays awake while this process lives. caffeinate exits by itself when it ends."""
    if shutil.which("caffeinate"):
        return subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())], stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return None


def _address(args):
    """Where to listen: the address given, or this Mac's Tailscale address."""
    return security.check_bind(args.bind) if args.bind else security.tailscale_address()


def _probe(host, port=0):
    """Raises SecurityError if this Mac doesn't have the address now, or the port is taken. Listens on nothing."""
    try:
        with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET) as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)     # as serve does: a port just closed is free
            probe.bind((host, port))    # tailscale can name its address while it's stopped
    except OSError as e:
        if e.errno == errno.EADDRINUSE:
            raise security.SecurityError(
                "Another program on this Mac already listens on %s, port %d. If it's a gateway, stop it with Ctrl+C in "
                "its own terminal, and run this again." % (host, port)) from None
        raise security.SecurityError(
            "This Mac has no address %s now. If Tailscale is stopped, open the Tailscale app, connect, and run this "
            "again." % host) from None


def _owner(args, state_dir):
    """The enrolled voice, or None."""
    owner = voiceprint.load(state_dir, args.models)
    if owner is None and args.enforce_speaker:
        raise voiceprint.VoiceprintError("--enforce-speaker needs a voiceprint. Run walkie-gateway enroll first.")
    return owner


class Restart:
    """Starts the gateway again on its own checkout's code, in this same process, once nothing would be cut off.

    It never takes a program from the request, so whoever reaches the socket can't have it run another one.
    """

    def __init__(self, options, phone, stop, program=None):
        self.options = restart_options(options)
        self.phone, self.stop = phone, stop
        self.program = program or os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "walkie-gateway")
        self.due = False        # start again now. Ctrl+C before then only stops the gateway
        self.waiting = None

    async def asked(self, body):
        """The answer to POST /restart. With "check", it only says which code it runs, and whether that code,
        as it is on disk now, could start with this gateway's options."""
        if body.get("check"):
            return {"code": CODE_DIR, "problem": await self._problem()}
        if not self.waiting:
            self.waiting = asyncio.ensure_future(self._when_idle())
        return {"busy": self.phone.busy()}

    async def _problem(self):
        """What the code on disk says is wrong, or None. It runs with this gateway's own folder and settings."""
        try:
            check = await asyncio.create_subprocess_exec(
                self.program, *self.options, "--check", stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        except OSError as e:
            return str(e)
        try:
            _, err = await asyncio.wait_for(check.communicate(), CHECK_SECONDS)
        except asyncio.TimeoutError:
            check.kill()
            await check.wait()
            return "its check took too long"
        return (err.decode(errors="replace").strip()[-2000:] or "its check failed") if check.returncode else None

    async def _when_idle(self):
        while True:
            while self.phone.busy():
                await asyncio.sleep(0.5)
            problem = await self._problem()  # the checkout may have changed since the command ran
            if problem:
                log.warning("not restarting, because the new version can't start: %s", problem)
                self.waiting = None
                return
            if not self.phone.busy():
                break
        self.due = True
        self.stop.set()


def restart_options(options):
    """The options this gateway was started with, without --pair: a restart must not open a new pairing window.
    The parser also takes --pair cut short, as --pa."""
    return [option for option in options if not (len(option) > 2 and "--pair".startswith(option))]


async def serve(args, options):
    """Runs until it's told to stop. Returns the program to start in its place, or None."""
    state_dir = security.private_dir(args.state)
    host = _address(args)
    owner = _owner(args, state_dir)

    print("Loading the speech models. This takes a few seconds.", flush=True)
    loop = asyncio.get_running_loop()
    speech = await loop.run_in_executor(None, Speech, args.models, args.threads)
    speaker = None
    if owner is None:
        log.info("speaker check off: no voiceprint, so every voice counts. Run walkie-gateway enroll to add one")
    else:
        speaker = await loop.run_in_executor(None, SpeakerCheck, args.models, owner)
        log.info("speaker check on, %s, thresholds %s", "enforcing" if args.enforce_speaker else
                 "in shadow mode: scores are logged and nothing is refused", ",".join(map(str, args.speaker_thresholds)))

    conversation = Conversation(speech, VoiceDetector(args.models), OpusDecoder, OpusEncoder(),
                                voice_file=os.path.join(state_dir, "voice"), pause_file=os.path.join(state_dir, "paused"),
                                heard=not args.no_heard, talk_file=talk_file(), speaker=speaker,
                                enforce_speaker=args.enforce_speaker, speaker_thresholds=args.speaker_thresholds,
                                saving=recording.Saving(state_dir))
    store = security.PhoneStore(state_dir)
    pairing = security.PairingWindow() if args.pair else None
    app = update.load(state_dir)
    phone = PhoneServer(store, conversation, pairing, update=app, saving=conversation.saving)
    modlink = ModLink(os.path.join(state_dir, "mod.sock"), conversation)
    conversation.phone, conversation.modlink = phone, modlink
    stop = asyncio.Event()
    restart = Restart(options, phone, stop)
    modlink.restart = restart.asked

    await modlink.start()
    port = await phone.start(host, args.port)
    conversation.start()
    awake = keep_mac_awake()

    print("Listening for the phone on %s, port %d." % (host, port), flush=True)
    if pairing:
        print("Pairing code: %s. In the app, enter the address %s and the code within %d seconds."
              % (pairing.shown(), host, security.PAIR_SECONDS), flush=True)
        print("If the app asks for 8 digits, it's too old to pair. Install the current version first.", flush=True)
        print("If the code runs out, press Ctrl+C and run the same command again for a new one.", flush=True)
    elif not store.paired:
        print("No phone is paired yet. Restart with --pair to pair one.", flush=True)

    if app:
        print("The phone is offered version %s of the app." % app.name, flush=True)

    for name in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(name, stop.set)
    await stop.wait()

    print("Restarting on the new version." if restart.due else "Stopping.", flush=True)
    conversation.stop()
    await phone.stop()
    await modlink.stop()
    if awake:
        awake.terminate()
    return restart.program if restart.due else None


def update_app(args):
    """Builds the app, refreshes the mod, stages the app for the phone, and restarts the gateway on the new code.

    Everything that can fail runs before anything changes, as far as it can: the build, its checks, and
    whether the new code could start in the running gateway's place.
    """
    keystore = update.signing_key()
    data, package, code, name = update.build(keystore, args.test_app)
    update.check_newer(args.state, code)
    sock = os.path.join(args.state, "mod.sock")
    status, pid, answer = _post(sock, "/restart", {"check": True}, CHECK_SECONDS + ANSWER_SECONDS)
    if status not in (None, 200, 404):
        raise update.UpdateError("The gateway%s didn't answer." % (" running as process %d" % pid if pid else ""))
    ours = status == 200 and answer.get("code") == CODE_DIR
    if ours and answer.get("problem"):
        raise update.UpdateError("The new version can't start with the running gateway's options: %s" % answer["problem"])
    install([], [], [])
    try:
        update.stage(args.state, data, package, code, name)
        print("Version %s of the app is ready for the phone." % name, flush=True)
        if ours:
            status, _, answer = _post(sock, "/restart")
            if status != 200:
                raise update.UpdateError("The gateway didn't take the restart. Stop it with Ctrl+C when no call is on, "
                                         "and start it again.")
    except (update.UpdateError, security.SecurityError, OSError) as e:
        raise update.UpdateError("%s\nThe mod was already refreshed, so new sessions use the new one." % e) from e
    if ours:
        print("A call or a pairing is on, or just ended. The gateway restarts by itself when that's over."
              if answer.get("busy") else "The gateway is restarting.", flush=True)
        print("After that, open the app on the phone and tap Update ready.", flush=True)
    elif status is None:
        print("No gateway is running with the state folder %s. The app is offered when you start one." % args.state, flush=True)
    else:
        why = "runs from another checkout" if status == 200 else "is from before this command"
        print("The gateway running now%s %s, so it can't restart on this code. When no call is on, stop it with Ctrl+C "
              "and start it from this checkout with the same options."
              % (", process %d," % pid if pid else "", why), flush=True)


def set_up(args):
    """From a fresh checkout to a pairing code: downloads the models, installs the mod, and starts the gateway.

    Each step is a command of its own, and running them all again is safe: a complete download and an installed
    login stay as they are, and a paired phone works until another one pairs. What would stop the last step is
    checked before the first one, because the download is long.
    """
    if in_use(os.path.join(args.state, "mod.sock")):
        raise SystemExit("A gateway is already running on this Mac. To pair a phone with it, stop it with Ctrl+C in its own "
                         "terminal, and run this again.")
    logins = _setup_logins(args.login)
    _probe(_address(args), args.port)

    print("\n1. Speech models", flush=True)
    script = os.path.join(CODE_DIR, "..", "fetch-models.sh")
    if not os.path.isfile(script):
        raise SystemExit("There's no %s. Run this command from a checkout of the repository." % os.path.normpath(script))
    if subprocess.run([script], env={**os.environ, "WALKIE_TALKIE_MODELS": args.models}, stdin=subprocess.DEVNULL).returncode:
        raise SystemExit("The speech models didn't all download. Free some space if the disk is full. Run this again to carry on from there.")

    print("\n2. The mod, in Claude Code", flush=True)
    install(logins, [], [])

    print("\n3. Pair your phone", flush=True)
    print("On the phone, connect Tailscale and open the Walkie Talkie app. The pairing code lasts %d seconds."
          % security.PAIR_SECONDS, flush=True)
    if sys.stdin.isatty():
        termios.tcflush(sys.stdin, termios.TCIFLUSH)    # a key pressed during the download doesn't count
    try:
        input("When you see the app's pairing screen, press Enter here to get the code. ")
    except EOFError:
        raise SystemExit("\nEverything is set up, but nobody was there to press Enter. To pair, run this in a terminal, "
                         "from the folder of your clone:\n  uv run --project gateway walkie-gateway serve --pair") from None
    return main(["serve", "--pair", "--port", str(args.port), "--state", args.state, "--models", args.models,
                 *(["--bind", args.bind] if args.bind else [])])


def _setup_logins(given):
    """The logins to install into, after saying which. Only a first setup picks one by itself: after that, the
    logins that may connect are the owner's choice, so a login they left out or removed isn't added unasked."""
    config = _read_config(security.connect_config_path())
    installed = list(_deny_lists(config.get("logins")))
    removed = list(_deny_lists(config.get("removed")))
    current = _path(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude")
    named = [_login_dir(login) for login in given]
    if not named and not installed and removed:
        raise SystemExit("No Claude Code login is set up. A login you removed isn't added back. "
                         "To add one, run this again with --login FOLDER.")
    if not named and installed:
        print("Claude Code logins already set up: %s." % ", ".join(installed), flush=True)
        if current not in installed:
            print("The login at %s isn't one of them. To add it, run this again with --login '%s'." % (current, current), flush=True)
    elif not named:
        named = [_login_dir(current, "Start Claude Code once with this login, or name another one with --login.")]
        print("Claude Code login: %s, %s. For another one, press Ctrl+C and run this again with --login FOLDER."
              % (current, "from CLAUDE_CONFIG_DIR" if os.environ.get("CLAUDE_CONFIG_DIR") else "the default"), flush=True)
    else:
        print("Claude Code login: %s." % ", ".join(named), flush=True)
    return named


def install(logins, deny, deny_on, remove_logins=(), allow=(), allow_on=(), name_login=()):
    """A read-only copy of the mod in each login that may connect, and the list of what may connect.

    A copy, not a link: an edit or a branch switch in this checkout must not change what
    every session runs. Read-only, so a stray save doesn't either. The logins and deny lists
    stay in the owner's own file, never in this repository. An install only adds to them:
    --remove-login takes a login away but keeps its deny list and name for when it comes back, and
    only --allow and --allow-on take a denied name away. A login's name, which heads its sessions in
    the phone's list, stays until --name-login gives it another.
    """
    config_path = security.connect_config_path()
    old = _read_config(config_path)
    lists = _deny_lists(old.get("logins"))
    kept = _deny_lists(old.get("removed"))
    named = [_login_dir(login) for login in logins]
    removed = [_path(login) for login in remove_logins]
    for login in removed:
        if login in named:
            raise SystemExit("%s is named by both --login and --remove-login." % login)
        if login not in lists:
            raise SystemExit("--remove-login names %s, which isn't an installed login." % login)
        kept[login] = _names(lists.pop(login), kept.get(login, []))
    restored = {}
    for login in named:
        if login not in lists:
            lists[login] = restored[login] = _names(kept.pop(login, []))
    if not lists:
        raise SystemExit("No login may connect. Name one with --login.")
    for login in lists:
        if login not in named:
            _login_dir(login, "Name it with --remove-login to stop installing into it.")
    added, taken = _per_login(deny_on, lists, "--deny-on"), _per_login(allow_on, lists, "--allow-on")
    titles = _login_names({**(old.get("removed") or {}), **(old.get("logins") or {})},
                          _per_login(name_login, lists, "--name-login"))
    config = {
        "logins": {login: {"deny": _without(_names(names, added[login]), taken[login], "--allow-on"),
                           **({"name": titles[login]} if titles.get(login) else {})}
                   for login, names in lists.items()},
        "deny": _without(_names(old.get("deny", []), deny), allow, "--allow"),
    }
    kept = {login: {"deny": names, **({"name": titles[login]} if titles.get(login) else {})}
            for login, names in kept.items() if names or titles.get(login)}
    if kept:
        config["removed"] = kept
    for login in removed:
        _remove(os.path.join(login, "skills", MOD_NAME))
        print("Removed the mod from the login at %s." % login, flush=True)
    for login, names in restored.items():
        if names:
            print("The login at %s gets back its own deny list, kept from when it was removed: %s." % (login, _count(names)), flush=True)
    for login in config["logins"]:
        target = _copy_mod(os.path.join(login, "skills"))
        print("Installed the mod into %s, for the login at %s." % (target, login), flush=True)
    security.private_dir(os.path.dirname(config_path))
    security.write_private(config_path, json.dumps(config, indent=2) + "\n")
    print("Sessions on these logins may connect, after a fingerprint on the phone:", flush=True)
    for login, entry in config["logins"].items():
        named = ', named "%s"' % entry["name"] if "name" in entry else ""
        print("  %s%s, with %s of its own denied." % (login, named, _count(entry["deny"])), flush=True)
    print("Denied on every login: %s." % _count(config["deny"]), flush=True)
    print("Settings saved in %s. Start new sessions, or run /reload-plugins in running ones." % config_path, flush=True)


def _read_config(path):
    """The owner's settings, or none yet. A file that's there but can't be read stops the install, so no denied name is lost."""
    try:
        with open(path) as f:
            config = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        raise SystemExit(UNREADABLE % (path, e))
    problem = _config_problem(config)
    if problem:
        raise SystemExit(UNREADABLE % (path, problem))
    return config


def _config_problem(config):
    if not isinstance(config, dict):
        return "it isn't a JSON object"
    if not _name_list(config.get("deny", [])):
        return '"deny" isn\'t a list of names'
    for key in ("logins", "removed"):
        logins = config.get(key, {})
        if not isinstance(logins, dict):
            return '"%s" isn\'t an object' % key
        for login, entry in logins.items():
            if not isinstance(entry, dict) or not _name_list(entry.get("deny", [])):
                return "the deny list for %s isn't a list of names" % login
            if not isinstance(entry.get("name", ""), str):
                return "the name for %s isn't text" % login
    return None


def _login_names(old, given):
    """Each login's name: the one given now, or else the one an earlier install gave it."""
    names = {login: entry["name"] for login, entry in (old or {}).items() if isinstance(entry, dict) and entry.get("name")}
    for login, new in given.items():
        if new:
            name = " ".join(new[-1].split())
            if not LOGIN_NAME.fullmatch(name):
                raise SystemExit("A login's name is up to 40 letters, digits, spaces, dots, dashes or underscores, "
                                 "such as work.")
            names[login] = name
    return names


def _name_list(names):
    return isinstance(names, list) and all(isinstance(name, str) for name in names)


def _deny_lists(logins):
    logins = logins if isinstance(logins, dict) else {}
    return {login: entry.get("deny", []) if isinstance(entry, dict) else [] for login, entry in logins.items()}


def _path(login):
    return os.path.realpath(os.path.expanduser(login))


def _login_dir(login, hint="Name the folder that CLAUDE_CONFIG_DIR points at, or ~/.claude."):
    login = _path(login)
    if not os.path.isfile(os.path.join(login, ".claude.json")) and not os.path.isdir(os.path.join(login, "projects")):
        raise SystemExit("%s doesn't look like a Claude Code login folder. %s" % (login, hint))
    return login


def _per_login(pairs, lists, flag):
    names = {login: [] for login in lists}
    for login, name in pairs:
        login = _path(login)
        if login not in names:
            raise SystemExit("%s names %s, which isn't an installed login or one of the --login folders." % (flag, login))
        names[login].append(name)
    return names


def _without(names, allowed, flag):
    names = list(names)
    for name in allowed:
        name = name.strip().lower()
        if name not in names:
            raise SystemExit("%s names %s, which isn't denied there." % (flag, name))
        names.remove(name)
    return names


def _count(names):
    return "1 name" if len(names) == 1 else "%d names" % len(names)


def _names(*lists):
    names = sorted({name.strip().lower() for names in lists if isinstance(names, list)
                    for name in names if isinstance(name, str) and name.strip()})
    if any("/" in name for name in names):
        raise SystemExit("A denied name is one folder's, an owner's, or a repository's name, with no slash.")
    return names


def _copy_mod(skills):
    os.makedirs(skills, exist_ok=True)
    target = os.path.join(skills, MOD_NAME)
    staging = os.path.join(skills, "." + MOD_NAME + ".new")
    _remove(staging)
    files = list(MOD_FILES) + sorted("hooks/" + name for name in os.listdir(os.path.join(MOD_DIR, "hooks")) if name.endswith(".js"))
    for name in files:
        os.makedirs(os.path.dirname(os.path.join(staging, name)), exist_ok=True)
        shutil.copyfile(os.path.join(MOD_DIR, name), os.path.join(staging, name))
    for folder, _, names in os.walk(staging, topdown=False):
        for name in names:
            os.chmod(os.path.join(folder, name), 0o444)
        if folder != staging:
            os.chmod(folder, 0o555)
    _remove(target)
    os.rename(staging, target)  # macOS moves a folder only while it can write to it
    os.chmod(target, 0o555)
    return target


def _remove(path):
    """Removes an earlier copy, which is read-only, or a link to a checkout."""
    if os.path.islink(path) or os.path.isfile(path):
        os.unlink(path)
    elif os.path.isdir(path):
        for folder, _, _ in os.walk(path):
            os.chmod(folder, stat.S_IRWXU)
        shutil.rmtree(path)


def revoke(state):
    """The phone stops being trusted at once, whether or not the gateway is running.

    A gateway that takes the connection and doesn't answer is there but stuck, so it's stopped by its process number.
    """
    status, pid, _ = _post(os.path.join(state, "mod.sock"), "/revoke")
    answered = None if status is None else status == 200
    for name in (security.PHONE_FILE, security.PHONE_KEY_FILE):
        try:
            os.unlink(os.path.join(state, name))
        except FileNotFoundError:
            pass
    if answered:
        print("Revoked the phone. The running gateway closed its connection and forgot it.", flush=True)
    elif answered is None:
        print("Revoked the phone in %s. No gateway answered there, so a gateway using that folder refuses the phone"
              " when it next starts. If a gateway is running with another --state, run revoke with that --state too."
              % state, flush=True)
    elif pid and _stop(pid):
        print("Revoked the phone in %s. A gateway is running there, as process %d, and it didn't answer, so revoke"
              " stopped it. That ended any call. When you start it again, it refuses the phone." % (state, pid), flush=True)
    else:
        print("Revoked the phone in %s. A gateway is running there%s, and it didn't answer. It still has the phone's"
              " connection. Stop it now%s." % (state, " as process %d" % pid if pid else "",
                                               ": kill -9 %d" % pid if pid else ", with Ctrl-C where it runs"), flush=True)
    print("To use a phone again, pair it: walkie-gateway serve --pair", flush=True)


def enroll(args):
    if args.remove:
        if voiceprint.remove(args.state):
            print("Deleted the voiceprint. Restart the gateway, and it checks no one's voice.", flush=True)
        else:
            print("There's no voiceprint in %s." % args.state, flush=True)
        return
    device = args.input or voiceprint.choose_input()
    voiceprint.enroll(args.state, args.models, voiceprint.recorder(device))


def save_calls(state, setting):
    """Turns saving on or off, if asked, and says which it is. Only this command, and a fingerprint in the app, change it."""
    if setting == "on" and not sys.stdin.isatty():
        raise security.SecurityError("Saving calls can be turned on only in a terminal, by you, or with your fingerprint in "
                                     "the app, so a session doesn't do it unasked.")
    if setting:
        recording.turn(state, setting == "on")
    folder = recording.calls_dir(state)
    if recording.is_on(state):
        print("Saving calls is on. Each call that starts from now on is saved in %s, as unencrypted audio, until you delete "
              "it. A notice says so as the call starts. To turn it off: walkie-gateway save-calls off, or Save calls in "
              "the app" % folder, flush=True)
    else:
        print("Saving calls is off. Calls that start from now on aren't saved.%s To turn it on: walkie-gateway save-calls on,"
              " or Save calls in the app" % (" The ones saved before are still in %s." % folder if os.path.isdir(folder) else ""),
              flush=True)
    if setting:
        print("A call that's on now stays as it started.", flush=True)


def _thresholds(text):
    try:
        values = tuple(float(part) for part in text.split(","))
    except ValueError:
        values = ()
    if len(values) != 3 or not all(0 < value < 1 for value in values):
        raise argparse.ArgumentTypeError("give three scores between 0 and 1, such as 0.35,0.42,0.50")
    return values


ANSWER_SECONDS = 5      # a running gateway answers at once
CHECK_SECONDS = 60      # the new version's check loads the speech libraries, which takes a moment
STOP_SECONDS = 3        # how long a stuck gateway gets to stop before it's killed
LOCAL_PEERPID = 2       # macOS: getsockopt(SOL_LOCAL, LOCAL_PEERPID) on a Unix socket


def _post(path, route, body=None, seconds=None):
    """The gateway's HTTP status, 0 if one took the connection and gave no answer, or None if none is there.

    Also the process number of whoever took the connection, or None, and the answer itself.
    """
    probe = socket.socket(socket.AF_UNIX)
    probe.settimeout(seconds or ANSWER_SECONDS)
    try:
        probe.connect(path)
    except OSError:
        probe.close()
        return None, None, {}
    pid = _peer_pid(probe)
    try:
        content = json.dumps(body or {}).encode()
        probe.sendall(b"POST %s HTTP/1.1\r\nHost: walkie\r\nContent-Length: %d\r\n\r\n" % (route.encode(), len(content)) + content)
        answer = b""
        while part := probe.recv(4096):
            answer += part
        head, _, text = answer.partition(b"\r\n\r\n")
        return int(head.split()[1]), pid, json.loads(text)
    except (OSError, ValueError, IndexError):
        return 0, pid, {}
    finally:
        probe.close()


def _peer_pid(sock):
    try:
        if sys.platform == "darwin":
            return sock.getsockopt(0, LOCAL_PEERPID) or None
    except OSError:
        pass
    return None


def _stop(pid):
    """Asks the process to stop, then kills it: a stuck gateway can't act on the ask. True once it has gone."""
    if pid == os.getpid():
        return False
    try:
        os.kill(pid, signal.SIGTERM)
        deadline = time.monotonic() + STOP_SECONDS
        while time.monotonic() < deadline:
            time.sleep(0.1)
            os.kill(pid, 0)
        os.kill(pid, signal.SIGKILL)
        for _ in range(20):
            time.sleep(0.1)
            os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def main(argv=None):
    parser = argparse.ArgumentParser(prog="walkie-gateway", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("serve", help="listen for the phone and for live sessions")
    run.add_argument("--pair", action="store_true", help="print a pairing code and accept a new phone")
    run.add_argument("--bind", help="listen here instead of on this Mac's Tailscale address; "
                                    "only a Tailscale or loopback address is allowed")
    run.add_argument("--port", type=int, default=DEFAULT_PORT)
    run.add_argument("--state", default=security.default_state_dir(), help="private folder for the phone's token and the mod's socket")
    run.add_argument("--models", default=default_models_dir(), help="folder that holds the speech models")
    run.add_argument("--threads", type=int, default=4, help="threads for each speech model")
    run.add_argument("--no-heard", action="store_true", help="don't say a thinking word when a message reaches the "
                                                          "session, or play the warning tone when it can't")
    run.add_argument("--enforce-speaker", action="store_true",
                     help="drop messages that don't sound like the enrolled voice; without it, the speaker check "
                          "only logs each message's score")
    run.add_argument("--speaker-thresholds", type=_thresholds, default=SPEAKER_THRESHOLDS, metavar="SHORT,MEDIUM,LONG",
                     help="the score a message needs with under 1.5 s of speech, under 3 s, and 3 s or more "
                          "(default: %s)" % ",".join("%.2f" % t for t in SPEAKER_THRESHOLDS))
    run.add_argument("--check", action="store_true",
                     help="say what would stop the gateway from starting with these options, and exit")
    first = commands.add_parser("setup", help="set everything up and pair: download the speech models, install the mod, "
                                              "and start the gateway with a pairing code")
    first.add_argument("--login", action="append", default=[],
                       help="a Claude Code login folder to install into; repeatable. Without it, a first setup uses "
                            "CLAUDE_CONFIG_DIR or ~/.claude, and a later one keeps the logins already set up")
    first.add_argument("--bind", help="as for serve")
    first.add_argument("--port", type=int, default=DEFAULT_PORT, help="as for serve")
    first.add_argument("--state", default=security.default_state_dir(), help="as for serve")
    first.add_argument("--models", default=default_models_dir(), help="as for serve")
    fresh = commands.add_parser("update", help="build and sign the app, offer it to the phone, refresh the mod, and "
                                               "restart the gateway on this checkout's code once no call is on")
    fresh.add_argument("--state", default=security.default_state_dir(), help="the gateway's private folder")
    fresh.add_argument("--test-app", action="store_true", help="build the emulator's test app instead of the phone's")
    voice = commands.add_parser("enroll", help="record your voice at the Mac for the speaker check, or delete it")
    voice.add_argument("--remove", action="store_true", help="delete the voiceprint")
    voice.add_argument("--input", help="the Mac's audio input to record from, by number or name; "
                                       "without it, the inputs are listed to choose from")
    voice.add_argument("--state", default=security.default_state_dir(), help="the gateway's private folder")
    voice.add_argument("--models", default=default_models_dir(), help="folder that holds the speech models")
    saving = commands.add_parser("save-calls", help="save both sides of every call on this Mac, or stop; without on or "
                                                    "off, say which it is")
    saving.add_argument("setting", nargs="?", choices=("on", "off"))
    saving.add_argument("--state", default=security.default_state_dir(), help="the gateway's private folder")
    lost = commands.add_parser("revoke", help="stop trusting the paired phone, at once: for a lost or stolen phone")
    lost.add_argument("--state", default=security.default_state_dir(), help="the gateway's private folder")
    setup = commands.add_parser("install", help="install the mod into the logins you name, and say which may connect")
    setup.add_argument("--login", action="append", default=[],
                       help="a Claude Code login folder, such as ~/.claude-personal; repeatable, and kept from "
                            "earlier installs, which this one refreshes too")
    setup.add_argument("--remove-login", action="append", default=[], metavar="LOGIN",
                       help="stop that login's sessions from connecting, and remove the mod from it; repeatable")
    setup.add_argument("--name-login", action="append", default=[], nargs=2, metavar=("LOGIN", "NAME"),
                       help="what the phone calls that login, such as work, to head its sessions; the default is "
                            "the folder's name, such as personal for ~/.claude-personal; kept from earlier installs")
    setup.add_argument("--deny", action="append", default=[], metavar="NAME",
                       help="never list or connect a session whose folder path, or whose git remote's owner or "
                            "repository, has this name, on any login; repeatable, and kept from earlier installs")
    setup.add_argument("--deny-on", action="append", default=[], nargs=2, metavar=("LOGIN", "NAME"),
                       help="the same, on that login only; repeatable, and kept from earlier installs")
    setup.add_argument("--allow", action="append", default=[], metavar="NAME",
                       help="take a name off the list denied on every login; repeatable")
    setup.add_argument("--allow-on", action="append", default=[], nargs=2, metavar=("LOGIN", "NAME"),
                       help="take a name off that login's own deny list; repeatable")
    args = parser.parse_args(argv)
    if args.command == "revoke":
        revoke(args.state)
        return 0
    if args.command == "save-calls":
        try:
            save_calls(args.state, args.setting)
        except (security.SecurityError, OSError) as e:
            print("%s\nThe setting is unchanged." % e, file=sys.stderr)
            return 1
        return 0
    if args.command == "setup":
        try:
            return set_up(args)
        except security.SecurityError as e:
            print(e, file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            print("\nStopped. Run this again to carry on from there.", file=sys.stderr)
            return 1
    if args.command == "install":
        install(args.login, args.deny, args.deny_on, args.remove_login, args.allow, args.allow_on, args.name_login)
        return 0
    if args.command == "update":
        try:
            update_app(args)
        except (update.UpdateError, security.SecurityError, OSError) as e:
            print("%s\nThe update stopped. The gateway was left as it was." % e, file=sys.stderr)
            return 1
        return 0
    if args.command == "enroll":
        try:
            enroll(args)
        except (voiceprint.VoiceprintError, security.SecurityError, FileNotFoundError) as e:
            print(e, file=sys.stderr)
            return 1
        except (KeyboardInterrupt, EOFError):
            print("\nStopped. Nothing was saved.", file=sys.stderr)
            return 1
        return 0

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s", stream=sys.stderr)
    try:
        if args.check:
            _probe(_address(args))
            owner = _owner(args, args.state)
            check_models(args.models, speaker=owner is not None)
            return 0
        options = list(sys.argv[1:] if argv is None else argv)
        program = asyncio.run(serve(args, options))
        if program:
            os.execv(program, [program, *restart_options(options)])  # the same process, so it keeps its terminal
    except (security.SecurityError, FileNotFoundError, RuntimeError) as e:
        print(e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
