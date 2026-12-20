# Walkie Talkie

Talk with your live Claude Code session, such as [Firstmate](https://github.com/kunchenguid/firstmate), from your phone and earbuds while you're away from the desk. No keyboard, no screen. For an Android phone and a Mac on Apple silicon.

<!-- DEMO GIF PLACEHOLDER: a short clip of a walk, talking to a Firstmate session, goes here. -->

## Before you install

Your voice gets the same power as your keyboard in a live Claude Code session.

**What you're trusting:**

- This code. One author wrote it, and nobody has audited it.
- The app, if you download it. The author builds and signs it.
- Your Tailscale network. Pairing relies on it: whoever controls it while you pair can get in without your fingerprint from then on.
- Your Mac. Any program running as you, including a Claude Code session, can listen to a call, speak in it, or let itself in.
- Your phone's fingerprint, or its face unlock where Android rates that as strong.

**Don't use it if:**

- someone else manages your Tailscale network or your Mac
- a stranger's spoken words could do harm in the session
- you can't keep the phone with you during a call

**What it can't stop:**

- The mic has no wake word. Anyone nearby, or a recording of your voice, can become a prompt.
- A phone taken during a call keeps talking to that session until your Bluetooth headphones disconnect, or up to four hours with none.
- Replies can repeat web page text, which can ask you to say something.

The full list: [docs/security.md](docs/security.md).

## Quick start

You need:

- an Android phone on Android 13 or later, with a fingerprint set up. There's no iPhone app
- any other VPN on the phone turned off, because Android runs one at a time, and Tailscale is one
- a Mac on Apple silicon, with Claude Code 2.1.318 or later, which you've started and signed in to at least once
- `git` and [uv](https://docs.astral.sh/uv/getting-started/installation/) on the Mac. After installing uv, open a new terminal
- about 10 minutes, plus a download of about 1 GB

1. **Connect the phone and the Mac.** Install [Tailscale](https://tailscale.com/download) on both, sign in to the same account, and connect. It's the private network your voice travels over.

1. **Install the app.** On the phone, open the [latest release](https://github.com/bennyjo/walkie-talkie/releases/latest), download `walkie-talkie.apk`, and open it. Android asks you to allow your browser to install unknown apps the first time. With `adb`, download it on the Mac instead, and run `adb install walkie-talkie.apk`. If no release is listed, or you'd rather sign the app yourself, [build it](docs/setup.md#build-the-app-yourself).

1. **Set up the Mac.** In a terminal:

   ```sh
   git clone https://github.com/bennyjo/walkie-talkie.git
   cd walkie-talkie
   uv run --project gateway walkie-gateway setup
   ```

   It downloads the speech models, adds a small mod to your Claude Code login, and says which login that is. Then it waits for you.

1. **Pair.** Open **Walkie Talkie** on the phone, and press Enter in the terminal. Type the address and the code it shows into the app, and tap **Pair**. The code lasts two minutes. For a new one, press Ctrl+C and run the last command again. Nothing downloads twice.

1. **Pick a session, and talk.** Leave the terminal running, and start Claude Code in another one. In a session that was already open, type `/reload-plugins`. In the app, tap **Mic** and choose **Phone's mic**, unless you have a [better one](docs/usage.md#choose-a-mic). Then tap the session, and touch the fingerprint sensor.

Before you lock the phone and walk, go to **Settings > Apps > Walkie Talkie > App battery usage**, and choose **Unrestricted**. Leave the Mac on, with its lid open: closing the lid puts it to sleep, and the phone can't reach it.

Next time, go to the `walkie-talkie` folder you cloned, and start the gateway with `uv run --project gateway walkie-gateway serve`. The pairing lasts 30 days.

To update later, see [Update to a new version](docs/setup.md#update-to-a-new-version). To keep some folders off the phone, to set up a front desk, or for everything else, see [Documentation](#documentation).

## What it feels like

You leave the desk with Firstmate halfway through a batch of work. Earbuds in, a small mic clipped to your collar, phone in your pocket.

On the way out, you open Walkie Talkie, tap your Firstmate session, and touch the fingerprint sensor. You hear "You're talking to" and the session's name. You lock the phone and walk.

Then you just talk. "What's everyone working on?" When you stop, your words go through, a quick "Pondering." tells you they arrived, and Firstmate's answer plays in your earbuds. "Tell the README task to lead with the use case." If Firstmate is still busy, you hear "It's in the queue," and your message runs after the current turn. Talk over a reply to cut it short, as in a phone call, or tap an earbud. Either one stops the turn. If you stop to chat with someone, say "pause", and "go" when you're done.

If you've set up a front desk, you can talk to it while Firstmate is deep in a long turn. It answers from Firstmate's status and files everything else for Firstmate to pick up. When Firstmate wants to merge, it reads the exact action back, and you hear it word for word. You say "yes", take out the phone, and confirm with your fingerprint. A voice alone confirms nothing there.

To talk to another session, such as one on your personal login, tap it in the app, or say "switch session". The app groups sessions by login, and names a Firstmate secondmate by the secondmate it is. Either way, you confirm with your fingerprint, as when you started, and you hear the name of the session you're now talking to.

You never type. Apart from starting a call, a switch, and a confirmation, the phone stays in your pocket.

## Who it's for

- You run Firstmate, or another long-lived Claude Code session, on a Mac, and you want to keep steering it when you step away.
- You've tried to drive it from a phone over SSH, and the phone keyboard is the slow part.
- You want your voice to stay on your own machines: speech is recognized and spoken on your Mac, with no cloud speech service.
- You have an Android phone. There's no iPhone app yet.

## How it works

Three pieces, all in this repository:

| Piece | Where it runs | What it does |
| --- | --- | --- |
| Phone app, `android/` | Your Android phone | Streams your voice to the Mac and plays the replies in your earbuds, with the phone locked. Holds the fingerprint-protected key |
| Gateway, `gateway/` | Your Mac | Hears when you've finished talking, turns speech into text and replies into speech, and routes each message to the session you chose |
| Mod, `mod/walk-voice/` | Inside each Claude Code session | Lists the session on the phone, checks your fingerprint, sends your words in as your own prompt, and passes the reply to the gateway to be spoken |

```text
collar mic --> USB receiver --> phone app --(encrypted, over Tailscale)--> Mac gateway --(Unix socket)--> mod in a Claude Code session
earbuds <----------------------- phone app <---------------- Mac gateway <---------------- reply
```

Your words reach the session as a normal prompt, so the session works as it does when you type. The mod stays out of orchestrated workers (sessions with `FM_TASK_ID` set), so the phone lists your Firstmate session and not every crewmate.

## What you need

- A Mac on Apple silicon with [uv](https://docs.astral.sh/uv/). The speech models take about 1 GB, and downloading them needs about 1.5 GB free.
- [Tailscale](https://tailscale.com/) connected on the Mac and the phone. A VPN that blocks Tailscale has to be off.
- Claude Code 2.1.318 or later.
- An Android phone on Android 13 or later, with a fingerprint set up.
- A mic and a way to hear replies. The best is a USB audio input for the phone, such as a wireless collar mic's USB receiver, with Bluetooth earbuds. Bluetooth headphones with their own mic work too, at call quality, and so does the phone's own mic, with headphones or on the phone's speaker. See [Choose a mic](docs/usage.md#choose-a-mic).

## Change how it talks

To change how fast the voice talks, how long it pauses between sentences and sections, or how the session words its replies, write `~/.config/walkie-talkie/talk.md` on the Mac. Its front matter sets the speed and pauses, and its text is the session's style rules, like an `AGENTS.md` for talking. You can also ask the session by voice, for example "talk slower from now on", and it updates the file for you. The setting holds for every reply, in every session. For the settings and the default rules, see [How it talks](docs/usage.md#how-it-talks).

## Security

A live session can do anything you can do at its keyboard, so getting into one should be as hard as getting into your bank account. When in doubt, Walkie Talkie does what a banking app does.

**Getting in.** If you paired on a Tailscale network that you alone control, anyone trying to start a call with a session from outside the Mac needs all of these at once: a device on your tailnet, at the paired phone's address, holding the paired app's secret token, and your fingerprint on that phone's hardware key, for that session, at the start of that call.

- **A fingerprint at every call and every switch.** On a phone whose face unlock Android rates as strong, a face counts as well. It unlocks a key in the phone's secure hardware for one signature. The gateway and the session both check it before the session takes a spoken prompt.
- **Private network only.** The gateway listens only on the Mac's Tailscale address, and accepts only the one paired phone. No port faces the internet. The app dials the Mac only through the VPN that is active on the phone, so with no VPN on, it sends nothing.
- **The call is encrypted by the app and the gateway themselves.** Every frame after the login is encrypted and authenticated with a key made for that one connection from the pairing token and both sides' login nonces. Tailscale is a second layer around it, not the only one.
- **Only the sessions you allow.** The mod connects only on the logins you name, and you can keep folders and repositories off the phone.
- **Speech stays on your devices.** It's recognized and spoken on your Mac. The phone speaks only a few fixed warnings of its own, in Android's offline voice. There's no cloud speech service, crash reporter, or analytics, and nothing you say is logged. Claude Code sends your prompts and replies to Anthropic, as it does when you type.
- **Updates come from your Mac, and each takes your fingerprint.** The app installs only a newer build signed with the same key. An automatic setting, off by default, skips the fingerprint. An app you downloaded takes none this way: you install each release yourself. See [Updates](docs/security.md#updates).
- **Calls end.** At Stop, when you say "hang up", the moment the Bluetooth headphones disconnect, after 30 minutes with nothing said, after 2 minutes without the phone, and after four hours at most. The next call takes a new fingerprint.
- **The gateway's own words start with a tone.** Notices such as "Paused." play after a short tone that only the phone makes, in the voice you chose for that session. A reply never gets that tone. The tone marks where a notice starts, not where it ends: a notice is a sentence or two, and anything after it may be a reply.

**Once you're in.** These are the limits, with more detail than [the summary above](#before-you-install).

- **Your voice has your keyboard's authority.** A spoken prompt does whatever a typed one would in that session, tools included. In a session that runs without permission prompts, that's everything. Connect the sessions you'd hand a keyboard to.
- **The mic can't tell who's speaking.** It's live, with no wake word. Anyone close enough can become a prompt. You can [enroll your voice](docs/usage.md#listen-only-to-your-voice) so the gateway drops messages that don't sound like you, but it only logs scores until you turn on enforcing, and even then it's a filter, not a lock: it doesn't stop a recording of your voice, or a voice close to yours. Say "pause", or stop the app, when you talk to someone else.
- **A phone taken during a call** can talk to that one session only while your Bluetooth headphones stay connected. The call ends at once when they disconnect, including when their battery runs out. A thief who stays within radio range of your headphones can keep talking until you say "hang up", for up to four hours. A call with no Bluetooth headphones connected, whatever the mic, has no headphones to lose, so it carries on in a thief's hands until 30 minutes pass with nothing said. With **Speaker replies** on, they also hear the replies. It can't start another call or switch sessions.
- **A spoken yes is not a lock.** Only the fingerprint confirmation at a front desk is, and the session that receives it still acts by reading a note.
- **A compromised Tailscale account** could put a device between the phone and the Mac. It could see that a call is on, and how much is said, and cut it, but once you've paired, it couldn't read a call, add to it, or start one without the token and your fingerprint. Pairing is the exception: a device in between while you pair can keep the token and give the gateway its own key, and from then on it can start calls with no fingerprint. Pair only on a network you alone control, and use two-factor sign-in for Tailscale.
- **Programs running as you on the Mac,** including any Claude Code session that can run commands, can reach the gateway's private folder. They can relabel a session, speak in Claude's voice, or grant themselves a session. Such a program can already type into your terminals. That includes a session that can run commands and has read a hostile web page.

**If you lose your phone,** remove it in the [Tailscale admin console](https://login.tailscale.com/admin/machines) from any browser. That cuts it off at once, wherever you are. Then run this on the Mac, from the `walkie-talkie` folder you cloned:

```sh
uv run --project gateway walkie-gateway revoke
```

**Compared with Claude's own voice:** Claude Code has [voice conversations](https://claude.com/changelog/voice-conversations-in-claude-code) in beta, on the web and in the desktop app, and they work in sessions on your Mac too. Here, speech is recognized and spoken on your Mac, every call takes a fingerprint, and you talk from a locked phone. Anthropic is an audited vendor. This is an early version by one author, and nobody has audited it.

The full model is in [docs/security.md](docs/security.md).

## Status

Early, and built by one author.

- **Android only.** There's no iPhone app.
- **Mac on Apple silicon only** for the gateway.
- **The mod needs Claude Code 2.1.318 or later.** The mods API can still change between Claude Code releases.
- **One paired phone per Mac.** A pairing lasts 30 days, then you pair again.

## Documentation

| Page | What's in it |
| --- | --- |
| [Set up](docs/setup.md) | Every setup step, building the app yourself, updating to a new version, and keeping folders off the phone |
| [Use it](docs/usage.md) | What happens when you talk, pause, tap, or go quiet, switching sessions, the speaker check, how a message ends, timings, how it talks, and troubleshooting |
| [Front desk](docs/front-desk.md) | A small session that answers while your main session is busy, and the fingerprint confirmation for irreversible actions |
| [Security](docs/security.md) | The full security model and its limits |
| [Develop](docs/develop.md) | Tests, builds, the code map, and testing without a phone |
| [Release](docs/releasing.md) | How a version is built, signed, and published |

## License

Walkie Talkie is licensed under the [Apache License 2.0](LICENSE).
