# Set up Walkie Talkie

The [README](../README.md#quick-start) has the short version. This page has every step and option.

## What you need

- A Mac on Apple silicon with [uv](https://docs.astral.sh/uv/). The speech models take about 1 GB, and downloading them needs about 1.5 GB free. uv provides Python if the Mac has no suitable version.
- [Tailscale](https://tailscale.com/) connected on the Mac and the phone. A VPN that blocks Tailscale has to be off.
- Claude Code 2.1.318 or later. The mods API can still change between Claude Code releases.
- An Android phone on Android 13 or later, with a fingerprint set up. For the best sound, a USB audio input such as a wireless collar mic's USB receiver, and Bluetooth earbuds. Without them, the app can use Bluetooth headphones' own mic, or the phone's mic and speaker: see [Choose a mic](usage.md#choose-a-mic).

## Set up with one command

Run the commands on this page from the root of your clone of this repository.

```sh
uv run --project gateway walkie-gateway setup
```

It checks that Tailscale is connected and that no gateway is running, and then runs three steps, which you can also run one by one:

1. `gateway/fetch-models.sh` downloads the speech models and checks their checksums.
1. `walkie-gateway install` puts the mod into a Claude Code login: see [Install the mod](#install-the-mod).
1. `walkie-gateway serve --pair` starts the gateway in pairing mode, once you press Enter.

**Which login.** The first time, it's the folder that `CLAUDE_CONFIG_DIR` points at, or `~/.claude` when it isn't set. The command prints it before it downloads or changes anything. To choose another, add `--login ~/.claude-personal`. If Firstmate runs on another login, name that one. Once a login is set up, later runs keep the logins you have and add another only when you name it.

**Running it again is safe.** A complete download isn't repeated, and an interrupted one carries on where it stopped. Deny lists, login names, and the current pairing stay. A paired phone keeps working until another one pairs.

**The pairing code** works once and lasts two minutes, so the command waits until you press Enter. For a new code, press Ctrl+C and run the command again, or run `uv run --project gateway walkie-gateway serve --pair`.

The gateway listens on the Mac's Tailscale address. It keeps the Mac awake while it runs, and it stops with Ctrl+C. Leave the Mac's lid open: closing it puts a MacBook to sleep, unless it's on power with an external display, and then the phone can't reach it. After pairing, start it with:

```sh
uv run --project gateway walkie-gateway serve
```

To have the gateway check that messages sound like you, [enroll your voice](usage.md#listen-only-to-your-voice).

## On the phone

1. Install the app: [download it](#download-the-app), or [build it yourself](#build-the-app-yourself).
1. In **Settings > Apps > Walkie Talkie > App battery usage**, choose **Unrestricted**.
1. Open **Walkie Talkie**, enter the Mac's Tailscale address and the pairing code, and tap **Pair**. The phone makes a key in its secure hardware and gives the Mac the public half. The key signs only after a fingerprint, or a face on a phone whose face unlock Android rates as strong.

A pairing lasts 30 days. Then the app asks you to pair again, with a new code from `walkie-gateway serve --pair`. Adding a fingerprint to the phone also ends the pairing, because it destroys the key.

To pair a paired phone again, tap **Pair again**. The current pairing keeps working until the new one succeeds. To leave the form without pairing, tap **Cancel** or go back. Once you tap **Pair**, you can't cancel until that attempt ends.

### Download the app

On the phone, open the [latest release](https://github.com/bennyjo/walkie-talkie/releases/latest), download `walkie-talkie.apk`, and open it. Android asks you to allow your browser to install unknown apps. You can turn that off again afterwards, under **Settings > Apps > Special app access > Install unknown apps**.

To check the file first, download it and `walkie-talkie.apk.sha256` to the same folder on the Mac, and install it with `adb`:

```sh
shasum -a 256 -c walkie-talkie.apk.sha256
adb install walkie-talkie.apk
```

**What you're trusting.** A released app is built and signed by this project's author, on the author's own Mac. The checksum shows that your copy is the one on the release page. It doesn't show that the app matches this source code. If you don't want to take the author's word for that, build the app yourself.

A downloaded app updates when you download the next release. It can't use [**Update ready**](usage.md#update-the-app), because that needs the key that signed the app, and the author's key isn't published.

### Build the app yourself

```sh
android/build.sh
adb install android/out/walkie-talkie.apk
```

The second command needs `adb`, from Google's [platform tools](https://developer.android.com/tools/releases/platform-tools), and the phone connected by USB with [USB debugging](https://developer.android.com/studio/debug/dev-options) on.

The build needs no Gradle. The first one downloads a JDK and Android's build tools into `android/.toolchain/`, about 570 MB, and checks their checksums. The app is signed with your own key, which the build makes the first time. Keep that key: see [If you build the app yourself](#if-you-build-the-app-yourself).

An app signed with your key can't install over a downloaded one, or the other way round. To change from one to the other, uninstall the app first, and then pair again.

## Update to a new version

### If you downloaded the app

When no call is on, stop the gateway with Ctrl+C. Then run this from the root of your clone:

```sh
git pull
uv run --project gateway walkie-gateway install
uv run --project gateway walkie-gateway serve
```

`install` with no `--login` refreshes the mod in the logins you already have. Type `/reload-plugins` once in sessions that were running. On the phone, download the new `walkie-talkie.apk` from the [latest release](https://github.com/bennyjo/walkie-talkie/releases/latest), and install it over the old one. The pairing and your settings stay.

### If you build the app yourself

After the first install, one command on the Mac updates everything, and the phone takes the new app with one tap. Pull the new version into your checkout, then run this from its root:

```sh
WALKIE_KEYSTORE=/path/to/your/key.jks uv run --project gateway walkie-gateway update
```

`WALKIE_KEYSTORE` names the key that signed the app on your phone, with its password in a file beside it, at the same path plus `.password`. Android refuses an update signed with another key, so the command stops if either file is missing, and never makes a new key. If you built the app without setting `WALKIE_KEYSTORE`, the key is `android/.toolchain/walkie-talkie.jks`. Move it and its password file outside the checkout, and keep a copy: without it, the only way to a new version is to uninstall the app and pair again.

The command:

1. Builds and signs the app, with a version number that has to be higher than the last one you staged. The number comes from the Mac's clock.
1. If a gateway is running from this checkout, checks that the new version can take its place: that it runs, accepts the same options, and finds its models and any voiceprint, and that this Mac has the address it listens on. It doesn't load the models. If the build or a check fails, it says why, and the running gateway stays as it was.
1. Refreshes the mod in each login that may connect, as `install` with no `--login` does. Running sessions need `/reload-plugins` once.
1. Puts the app in the gateway's private folder.
1. Restarts the gateway in its own terminal, on the new code, with the same options. This works only if the gateway runs from this same checkout. If it runs from another one, the command says so, and you restart it by hand. If a call or a pairing is on, the restart waits until it's over. The checks run again just before the restart. If one fails then, such as because the checkout changed during the call or Tailscale stopped, the gateway keeps running on the old version and logs why. Fix the cause, and run the command again. A gateway started with `--pair` restarts without it.

It doesn't change git. If you started the gateway with `--state` or `WALKIE_TALKIE_STATE`, give `update` the same folder. If no gateway is running, the app is offered when you start one.

Then open the app on the phone and tap **Update ready**: see [Update the app](usage.md#update-the-app).

**The first version with this feature needs one last manual install.** Older apps can't fetch an update, and an older gateway can't restart itself. Install the new APK by hand, signed with the same key as the app on the phone, so it keeps the pairing. The command tells you when you have to restart the gateway by hand.

## Install the mod

Name each Claude Code login whose sessions may connect. A login is the folder that `CLAUDE_CONFIG_DIR` points at, or `~/.claude` when it isn't set. Nothing is installed into a login you don't name.

```sh
uv run --project gateway walkie-gateway install --login ~/.claude --login ~/.claude-personal
```

It prints each folder it installed into. Each gets a read-only copy of the mod, not a link to this checkout, so editing or switching branches here doesn't change what your sessions run. Sessions started after that load the mod by themselves. A session that was already running needs `/reload-plugins` typed once.

An install only adds. Logins and deny lists from earlier installs stay, and every install refreshes the copy in each login that may connect. So after you update the checkout, run the command again with no `--login`, or run [`update`](#update-to-a-new-version), which does it too. To stop a login's sessions from connecting, and remove the mod from it:

```sh
uv run --project gateway walkie-gateway install --remove-login ~/.claude
```

The removed login's own deny list and name stay in `connect.json`. If you name that login again, the install restores both and says how many deny-list names it restored.

### Name each account

The app groups sessions by login, and you hear the login's name with each session's name. A login goes by its folder's name: `personal` for `~/.claude-personal`, and `default` for `~/.claude`. To give a login the name you know it by, such as the account it signs in to:

```sh
uv run --project gateway walkie-gateway install --name-login ~/.claude work
```

A name is up to 40 letters, digits, spaces, dots, dashes, or underscores. It stays across installs until you give the login another one. Sessions pick up a new name when they start, or after `/reload-plugins`.

Each install prints the logins that may connect, how many names each one denies of its own, and how many are denied on every login.

The command also writes `~/.config/walkie-talkie/connect.json`, which the mod reads at every session start. A session on a login that file doesn't name never connects and never shows on the phone, and neither does a session with no file at all. If you edit the file by hand and leave it unreadable, such as with a trailing comma, no session connects, and the next install stops and says what's wrong rather than write over your deny lists.

### Keep folders off the phone

The deny list lives only in your own `connect.json`, never in this repository, and it starts empty. A session whose folder is denied is never listed, and its name never reaches the gateway or the phone. A name matches any folder in the session's path, and the owner or repository name of any of the folder's git remotes. So one name can cover every repository of an owner, and a copy under another folder name is still known.

```sh
# Denied on every login:
uv run --project gateway walkie-gateway install --login ~/.claude --login ~/.claude-personal --deny some-private-repo
# Denied on one login only:
uv run --project gateway walkie-gateway install --login ~/.claude --login ~/.claude-personal --deny-on ~/.claude-personal another-org
```

A name stays denied until you take it off the list it's on:

```sh
# Off the list for every login:
uv run --project gateway walkie-gateway install --allow some-private-repo
# Off one login's own list:
uv run --project gateway walkie-gateway install --allow-on ~/.claude-personal another-org
```

The mod reads the file when a session starts, so start new sessions, or type `/reload-plugins` in running ones.

## What a session does

The mod does nothing visible until a fingerprint chooses its session, which can already have taken turns. Then the session shows a short notice, the status line shows **Walkie-talkie on**, and from the next prompt on, the session follows the voice rules and reads replies aloud. That includes replies to prompts typed at the keyboard or sent through Remote Control. The rules go beside each of those prompts, hidden from the screen, so they stop when the call ends, and the system prompt and its cache stay as they were. It stays out of orchestrated workers, which have `FM_TASK_ID` set, and out of headless runs such as `claude -p`, where nobody is there. To change the rules or the voice's pace, see [How it talks](usage.md#how-it-talks).
