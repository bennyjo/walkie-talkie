"""The phone's connection: framing, login, and resuming after a dropped connection.

Each frame is a 4-byte big-endian payload length, a 1-byte type, and the payload:

    CONTROL  JSON text
    MIC      4-byte sequence number, then one Opus packet (phone to gateway)
    SPEECH   4-byte sequence number, 2-byte generation, then one Opus packet (gateway to phone)
    SEALED   another frame's type and payload, encrypted and authenticated
    UPDATE   4-byte offset, then bytes of the app's update from there (gateway to phone)

Login, right after connecting:

    gateway  {"t": "challenge", "nonce": S}
    phone    {"t": "auth", "nonce": C, "mac": M, "run": R, "down": D, "approve": A}
    gateway  {"t": "ok", "mac": G, "up": U, "approved": B, "days": N}       sealed

M and G are HMACs of the two nonces under the shared token, so each side proves
it holds the token and neither sends it. From the gateway's answer on, every
frame is SEALED under security.frame_key(token, S, C), with AES-256-GCM and a
nonce that counts each direction's frames: a frame that was changed, replayed,
reordered, or sealed for another connection fails to open, and whichever side
finds one closes the connection. So the login is bound to the connection it ran
on, and only the two holders of the token can read or add to a call, whatever
carries it. The phone sends no audio until G checks out. R names one run of the
phone's service. D is the last SPEECH sequence the phone got, and U is the last
MIC sequence the gateway got, 0 if none yet, or -1 if it doesn't know this run.
Each side then resends what the other missed. N is how many days the pairing
has left.

The token alone gets the list of sessions, whether calls are saved, and challenges
for changing that, and nothing else: no audio goes either way, no session is chosen,
and the setting doesn't change. A run starts only with a fingerprint on the phone:

    phone    {"t": "nonce"}
    gateway  {"t": "nonce", "nonce": K}       good once, for APPROVE_SECONDS

The phone's secure hardware then signs security.start_message(K, R, session,
its nonce) after a fingerprint, and the phone logs in for that run with
A = {"session": ..., "modNonce": ..., "nonce": K, "sig": ...}. B says whether R is
an approved run. A refused approval also carries "refused": late, signature, gone, or
changed, when the session's own challenge moved on since the list the phone signed from. An approved run
ends at Stop, after the phone has been gone PHONE_LOST_SECONDS, after 30 minutes
of nothing said, or when the session goes, and the gateway then sends
{"t": "ended", "why": ...}. A run that has ended can't be resumed: the next Start
takes a new fingerprint.

A pairing older than security.PAIRING_DAYS gets {"t": "ok", ..., "expired": true}
after the proofs, and nothing more.

Other CONTROL messages, gateway to phone: "sessions", "voices", "tone", "pong",
"confirm", "ended", "notice" with a generation, which the phone plays as its notice
tone in line with the speech, so it sounds just before the notice that follows it,
"cut" with the generation to drop below, "resume" with a hold's
id and a "leak" flag, and "leak". That flag and that message say the sound behind
the hold may have been the earbuds. Phone to gateway: "release", "tap", "played",
"voice", "confirmed", "declined", "ping", and "hold" with an id, which says the
phone silenced a reply because it heard a voice over it, and "switch" with the
id of a session tapped in the app's list, which the gateway answers with a
"confirm" for that session's fingerprint, as for a spoken switch.

Saving calls, on any login, in a call or not. As the phone logs in, and whenever the
setting has changed since, by the next ping:

    gateway  {"t": "saving", "on": B}

A fingerprint on the phone turns it on or off:

    phone    {"t": "saving-nonce"}
    gateway  {"t": "saving-nonce", "nonce": K}      good once, for APPROVE_SECONDS
    phone    {"t": "saving", "on": B, "nonce": K, "sig": S}
    gateway  {"t": "saving", "on": B, "nonce": K, "refused": R}

S signs security.saving_message(K, B), after a fingerprint, with the phone's key. The answer
names K, and says what the setting is now. It has R only when nothing changed: late, when K
isn't the one challenge or has run out, signature, or failed, when the Mac couldn't write the
setting. A challenge is used up by the first request, whatever happens to it. In a call, a
change is also spoken: "Saving calls is on from the next call." The call that's on stays as it
started. Nothing else changes the setting here: not the token alone, not a session, and not a
signature made for anything else, because each kind of signed message starts with its own word.

Whether this call is being saved, in an approved run only: as the phone connects, and when either changes:

    gateway  {"t": "call-saved", "on": B, "paused": P}

The setting above is for the next call, and this is about the one that's on. The phone may keep its own copy
of the mic only from the first B that's true until one that's false, or the end of the call, and it keeps
silence while P is true. A phone that hasn't been told keeps nothing, so an older gateway gets no copy, and an
older app ignores this.

To pair instead, after the challenge:

    phone    {"t": "pair-proof", "nonce": C, "key": K, "mac": P}
    gateway  {"t": "paired", "token": T}      sealed, and then it closes

K is the phone's public key. The code on the Mac's screen is never sent. It makes a key,
security.pair_secret, which stands in for the token here: P is its HMAC of S, C and K, and the
answer is SEALED under its frame_key(S, C). Why that holds against a device in between, which can
read, change, drop and replay everything:

- It can't make a P for its own key or change K, because that takes the code. It can choose the S
  that the phone answers, but the app takes only 32 hex characters there, and the gateway only a C of
  32 characters, so a P can't be read as one for another key. Nor does the gateway take a K with
  anything but base64 in it. So the gateway stores only the key of a phone that the code was typed into.
- It can't read T, or make an answer that opens, because that takes the code too. So the phone
  stores only a token from the gateway that showed the code.
- Both nonces are in P and in the seal's key, so nothing recorded counts on another connection.
- It can test guesses at the code on what it recorded, with no limit on tries. The code is random,
  from 26 ** 16, about 75 bits, so trying them all is hopeless. A short code would fall in moments.

There's nothing to compare by eye. If anything was changed on the way, the gateway refuses the
phone, or the phone refuses the answer, and the side that refuses stores nothing. If only the answer
was lost or changed, the gateway holds a pairing that nobody has the token for, and pairing again
replaces it.

An app from before this sends {"t": "pair", "code": C, "key": K} and takes a plain answer. The
gateway refuses it, whatever the code, and says on the Mac to update the app. The app never sends
that message or takes a plain answer, so neither side can be talked down to it.

Updating the app. THIS PART MUST NOT CHANGE, and neither may what it stands on: the frame header,
the type numbers of CONTROL, SEALED and UPDATE, the challenge and its 32 hex characters, the auth and ok messages' fields named
here (t, nonce, mac, run, down, up, approved, expired), the proofs, the seal, and ping and pong with
their ms. Nor may pairing: pair-proof with its nonce, key and mac, the code's letters, its secret, and
the sealed paired with its token. A pairing lasts PAIRING_DAYS, so a phone left for longer pairs again
before it can fetch anything. An app from before any other change must still be able to fetch the
version that has it. Add new messages instead. The one exception was made for security: an app that
pairs with "pair" fetches its update while its pairing lasts, and after that takes a manual install.
After a login that isn't in an approved run:

    gateway  {"t": "update", "code": V, "name": W, "size": Z, "sha256": H}
    phone    {"t": "update-get", "at": O}
    gateway  UPDATE, with O and up to UPDATE_CHUNK bytes from there

V is the staged app's versionCode, W its readable version, Z its size in bytes, and H its SHA-256 in
hex. The gateway sends the first message only if it has an app staged, whatever version the phone
runs, and the phone decides whether it's newer. The phone asks for the first bytes at 0, and for the
next ones when those have come, until it has Z bytes. Nothing is offered or sent in an approved run.
"""
import asyncio
import collections
import json
import logging
import struct
import time

from . import security

log = logging.getLogger("walkie.phone")

HEADER = struct.Struct(">IB")
CONTROL, MIC, SPEECH, SEALED, UPDATE = 1, 2, 3, 4, 5
MIC_HEADER = struct.Struct(">I")
SPEECH_HEADER = struct.Struct(">IH")
UPDATE_HEADER = struct.Struct(">I")
UPDATE_CHUNK = 16000    # so a sealed UPDATE frame fits in the app's MAX_FRAME
MAX_FRAME_BEFORE_LOGIN = 2048
APPROVE_SECONDS = 60    # from asking for a challenge to logging in with its signature
MAX_FRAME = 16384
LOGIN_SECONDS = 5
IDLE_SECONDS = 30       # the phone pings every 5 s, so silence this long means it's gone
MAX_UNAUTHENTICATED = 4
MAX_WRITE_BUFFER = 1 << 20
AFTER_RUN_SECONDS = 8   # a run that just ended is still telling the owner why
RESUME_FRAMES = 1500    # 30 s of speech
MIC_GAP_FRAMES = 5      # 100 ms: microphone frames missing beyond this mean words may be missing too
# A dropped connection, or a frame that isn't what it should be: either way, this connection is over.
BAD_CONNECTION = (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError, OSError,
                  ValueError, KeyError, TypeError, AttributeError, struct.error, security.SecurityError)


def frame(kind, payload):
    return HEADER.pack(len(payload), kind) + payload


def control(obj):
    return frame(CONTROL, json.dumps(obj, separators=(",", ":")).encode())


def sealed(seal, plain):
    """A plain frame, sealed for the wire: its type and payload are the secret, its length isn't."""
    body = seal.seal(plain[HEADER.size - 1:])
    return HEADER.pack(len(body), SEALED) + body


def opened(seal, kind, payload):
    """The type and payload inside a SEALED frame. Anything but a sealed frame that opens is an error."""
    if kind != SEALED:
        raise ValueError("expected a sealed frame")
    plain = seal.open(payload)
    if not plain:
        raise ValueError("an empty frame")
    return plain[0], plain[1:]


async def read_frame(reader, limit):
    length, kind = HEADER.unpack(await reader.readexactly(HEADER.size))
    if length > limit:
        raise ValueError("frame too long")
    return kind, await reader.readexactly(length)


async def read_sealed(reader, seal, limit):
    return opened(seal, *await read_frame(reader, limit))


class PhoneServer:
    """Listens for the phone. One connection at a time: the newest login wins."""

    def __init__(self, store, conversation, pairing=None, clock=time.monotonic, update=None, saving=None):
        self.store = store
        self.update = update        # the app this gateway offers the phone, an update.StagedApp, or None
        self.saving = saving        # the setting that saves calls, a recording.Saving, or None: nothing to show or change
        self.clock = clock
        self.conversation = conversation
        self.pairing = pairing
        self.told_old_app = False   # the Mac's screen has said that the app is too old to pair
        self.limiter = security.FailureLimiter()
        self.server = None
        self.writer = None
        self.seal = None            # the connection's encryption, made at its login
        self.waiting_logins = 0
        self.run_id = None
        self.approved_run = None    # the run a fingerprint started, until it ends
        self.run_ended_at = None    # when the last approved run ended
        self.challenge = None       # (nonce, expires): the one challenge a fingerprint may sign
        self.saving_challenge = None  # (nonce, expires): the one challenge that may change saving calls
        self.saving_told = None     # what this connection was last told about saving calls
        self.up = -1
        self.sent = collections.deque(maxlen=RESUME_FRAMES)
        self.seq = 0

    async def start(self, host, port):
        security.check_bind(host)
        try:
            self.server = await asyncio.start_server(self._handle, host, port, backlog=4)
        except OSError:
            raise security.SecurityError(
                "Can't listen on %s, port %d. If Tailscale is stopped, connect it first." % (host, port)) from None
        return self.server.sockets[0].getsockname()[1]

    async def stop(self):
        if self.writer:
            self.writer.close()
        if self.server:
            self.server.close()

    # --- what the conversation calls ---------------------------------------------

    @property
    def connected(self):
        return self.writer is not None and not self.writer.is_closing()

    @property
    def approved(self):
        """A fingerprint started this run, and it hasn't ended."""
        return self.approved_run is not None and self.approved_run == self.run_id

    def end_run(self):
        """The run is over: nothing more is taken from the phone until a new fingerprint."""
        if self.approved_run is not None:
            self.run_ended_at = self.clock()
        self.approved_run = None

    def busy(self):
        """Whether a restart now would cut something off: a call, the words that end one, or a pairing."""
        return (self.approved_run is not None or bool(self.pairing and self.pairing.open())
                or self.run_ended_at is not None and self.clock() - self.run_ended_at < AFTER_RUN_SECONDS)

    def send_ended(self, run, why):
        """Tells the phone its run is over, if it's still the run that ended."""
        if run == self.run_id and not self.approved:
            self.send_control({"t": "ended", "why": why})

    def revoke(self):
        """The phone is no longer trusted, starting now: its pairing goes, and so does its connection."""
        self.store.forget()
        self.pairing = None
        self.challenge = self.saving_challenge = None
        self.end_run()
        log.info("phone revoked")
        if self.writer:
            self.writer.close()

    def signed(self, message, signature):
        return self.store.signed(message, signature)

    def send_control(self, obj):
        self._write(control(obj))

    def send_notice_tone(self, gen):
        """Kept with the speech that follows it, so a resend plays the notice after its tone."""
        data = control({"t": "notice", "gen": gen})
        self.sent.append((self.seq + 1, gen, data))
        self._write(data)

    def send_speech(self, gen, packet):
        self.seq += 1
        data = frame(SPEECH, SPEECH_HEADER.pack(self.seq, gen & 0xffff) + packet)
        self.sent.append((self.seq, gen, data))    # plain: a resend is sealed for the connection it goes on
        self._write(data)

    def forget_speech(self):
        """Nothing sent so far may be resent: the person cut it off."""
        self.sent.clear()

    def _write(self, data):
        if not self.connected:
            return
        transport = self.writer.transport
        if transport.get_write_buffer_size() > MAX_WRITE_BUFFER:
            log.info("the phone stopped reading, dropping the connection")
            self.writer.close()
            return
        self.writer.write(sealed(self.seal, data))

    # --- the connection ----------------------------------------------------------

    async def _handle(self, reader, writer):
        peer = writer.get_extra_info("peername")[0]
        if not self._peer_may_try(peer) or self.limiter.closed() or self.waiting_logins >= MAX_UNAUTHENTICATED:
            writer.close()
            return
        self.waiting_logins += 1
        try:
            result = await asyncio.wait_for(self._login(reader, writer, peer), LOGIN_SECONDS)
        except BAD_CONNECTION:
            result = None
        finally:
            self.waiting_logins -= 1
        if result is None:
            writer.close()
            return
        run, down, grant, seal = result
        if self.writer:
            self.writer.close()  # the newest login wins
        fresh = run != self.run_id
        if fresh:
            self.run_id, self.up = run, 0
            self.approved_run = None  # a run that another run replaced has ended
            self.sent.clear()
            self.conversation.phone_new_run()
        if grant:
            self.approved_run = run
            self.conversation.phone_approved(grant)
        self.writer, self.seal = writer, seal
        log.info("phone connected")
        resend = [] if fresh else [data for seq, _, data in self.sent if seq > down]
        for data in resend:
            self._write(data)
        self.conversation.phone_connected()
        self.saving_told = None
        self._tell_saving()
        if self.update and not self.approved:
            self.send_control(self.update.offer())
        try:
            await self._read_loop(reader, seal)
        except security.SecurityError as e:
            log.info("%s: closing the connection", e)
        except BAD_CONNECTION:
            pass
        finally:
            if self.writer is writer:
                self.writer = None
                log.info("phone disconnected")
            writer.close()

    def _peer_may_try(self, peer):
        if self.pairing and self.pairing.open():
            return security.is_tailnet(peer) or security.is_loopback(peer)
        return self.store.allows(peer)

    async def _login(self, reader, writer, peer):
        nonce = security.new_nonce()
        writer.write(control({"t": "challenge", "nonce": nonce}))
        await writer.drain()
        kind, payload = await read_frame(reader, MAX_FRAME_BEFORE_LOGIN)
        if kind != CONTROL:
            raise ValueError("expected a control frame")
        hello = json.loads(payload)
        if hello.get("t") == "pair-proof":
            await self._pair(hello, nonce, writer, peer)
            return None
        if hello.get("t") == "pair":
            self._refuse_old_app()
            return None
        if hello.get("t") != "auth" or not self.store.paired or not self.store.allows(peer):
            self.limiter.failed()
            return None
        token = self.store.token
        client_nonce, mac = hello["nonce"], hello["mac"]
        if not isinstance(client_nonce, str) or not isinstance(mac, str) or len(client_nonce) != 32:
            raise ValueError("bad login")
        expected = security.phone_mac(token, nonce, client_nonce)
        if not security.hmac.compare_digest(mac.encode(), expected.encode()):
            self.limiter.failed()
            log.info("a login failed")
            return None
        run, down = hello["run"], int(hello["down"])
        if not isinstance(run, str) or not run:
            raise ValueError("bad run")
        seal = security.Seal(security.frame_key(token, nonce, client_nonce), security.GATEWAY_TO_PHONE)
        answer = {"t": "ok", "mac": security.gateway_mac(token, nonce, client_nonce)}
        if self.store.expired():
            log.info("the pairing has expired")
            writer.write(sealed(seal, control({**answer, "up": -1, "approved": False, "expired": True})))
            await writer.drain()
            return None
        grant, refused = None, None
        approved = run == self.approved_run
        if not approved and hello.get("approve") is not None:
            grant, refused = self._approval(hello["approve"], run)
            approved = grant is not None
        answer.update({"up": self.up if run == self.run_id else -1, "approved": approved,
                       "days": self.store.days_left()})
        if refused:
            answer["refused"] = refused
        writer.write(sealed(seal, control(answer)))
        await writer.drain()
        return run, down, grant, seal

    def _approval(self, approve, run):
        """A fingerprint's signature over the one challenge, for a session that's still there. Used once."""
        challenge, self.challenge = self.challenge, None
        if not isinstance(approve, dict):
            raise ValueError("bad approval")
        nonce, session, mod_nonce, sig = (approve.get(k) for k in ("nonce", "session", "modNonce", "sig"))
        if not all(isinstance(v, str) and v for v in (nonce, session, mod_nonce, sig)):
            raise ValueError("bad approval")
        if challenge is None or challenge[0] != nonce or self.clock() > challenge[1]:
            log.info("an approval came too late")
            return None, "late"
        if not self.store.signed(security.start_message(nonce, run, session, mod_nonce), sig):
            self.limiter.failed()
            log.info("an approval's signature failed")
            return None, "signature"
        problem = self.conversation.start_problem(session, mod_nonce)
        if problem:
            return None, problem
        log.info("a fingerprint started a run")
        return {"session": session, "modNonce": mod_nonce, "nonce": nonce, "run": run, "sig": sig}, None

    # --- saving calls ----------------------------------------------------------

    def _tell_saving(self, **answer):
        """Whether calls are saved, when it's news to this connection, or as the answer to a request."""
        if self.saving is None:
            return
        on = self.saving.is_on()
        if answer or on != self.saving_told:
            self.saving_told = on
            self.send_control({"t": "saving", "on": on, **answer})

    def _saving_nonce(self):
        if self.saving is not None:
            self.saving_challenge = (security.new_nonce(), self.clock() + APPROVE_SECONDS)
            self.send_control({"t": "saving-nonce", "nonce": self.saving_challenge[0]})

    def _change_saving(self, message):
        """A fingerprint's signature over the one challenge and the setting it asks for. The challenge works once."""
        challenge, self.saving_challenge = self.saving_challenge, None
        if self.saving is None:
            return
        nonce, on, sig = message.get("nonce"), message.get("on"), message.get("sig")
        if not isinstance(nonce, str) or type(on) is not bool or not isinstance(sig, str):
            raise ValueError("bad change to saving calls")
        if challenge is None or not nonce or challenge[0] != nonce or self.clock() > challenge[1]:
            log.info("a change to saving calls came too late")
            self._tell_saving(nonce=nonce, refused="late")
            return
        if not self.store.signed(security.saving_message(nonce, on), sig):
            self.limiter.failed()
            log.info("a change to saving calls had a signature that failed")
            self._tell_saving(nonce=nonce, refused="signature")
            return
        try:
            self.saving.turn(on)
        except (OSError, security.SecurityError) as e:
            log.warning("couldn't change saving calls: %s", getattr(e, "strerror", None) or type(e).__name__)
            self._tell_saving(nonce=nonce, refused="failed")
            return
        log.info("a fingerprint turned saving calls %s", "on" if on else "off")
        self._tell_saving(nonce=nonce)
        self.conversation.saving_changed(on)

    def _refuse_old_app(self):
        """An app from before pair-proof sends its code in the clear and takes any answer, so it never pairs."""
        self.limiter.failed()
        log.info("an app too old to pair was refused")
        if self.pairing and self.pairing.open() and not self.told_old_app:
            self.told_old_app = True
            print("The app on the phone is too old to pair with this gateway. Install the current version, then pair.",
                  flush=True)

    async def _pair(self, hello, nonce, writer, peer):
        key, client_nonce = hello.get("key"), hello.get("nonce")
        try:
            security.phone_key(key)
        except ValueError:
            self.limiter.failed()
            log.info("a pairing came without a usable key")  # the code stays good for the real phone
            return
        secret = self.pairing.attempt(nonce, client_nonce, key, hello.get("mac")) if self.pairing else None
        if not secret:
            self.limiter.failed()
            log.info("a pairing attempt failed")
            return
        token = self.store.pair(peer, key)
        self.limiter = security.FailureLimiter()
        seal = security.Seal(security.frame_key(secret, nonce, client_nonce), security.GATEWAY_TO_PHONE)
        writer.write(sealed(seal, control({"t": "paired", "token": token})))
        await writer.drain()
        self.pairing = None
        print("Paired with the phone at %s." % peer, flush=True)

    def _send_update(self, at):
        """The next bytes of the app's update, and never during a call."""
        if self.update and not self.approved and type(at) is int and 0 <= at < len(self.update.data):
            self._write(frame(UPDATE, UPDATE_HEADER.pack(at) + self.update.data[at:at + UPDATE_CHUNK]))

    async def _read_loop(self, reader, seal):
        while True:
            kind, payload = await asyncio.wait_for(read_sealed(reader, seal, MAX_FRAME), IDLE_SECONDS)
            if kind == MIC:
                seq = MIC_HEADER.unpack_from(payload)[0]
                if self.approved and seq > self.up:
                    if seq - self.up > MIC_GAP_FRAMES:  # the phone only keeps its last 10 s to resend
                        self.conversation.mic_gap()
                    self.up = seq
                    self.conversation.mic_packet(payload[MIC_HEADER.size:], seq)
            elif kind == CONTROL:
                message = json.loads(payload)
                if message.get("t") == "ping":
                    self.send_control({"t": "pong", "ms": message.get("ms")})
                    self._tell_saving()  # a change at the Mac's terminal shows in the app within a ping
                elif message.get("t") == "saving-nonce":
                    self._saving_nonce()
                elif message.get("t") == "saving":
                    self._change_saving(message)
                elif message.get("t") == "nonce":
                    self.challenge = (security.new_nonce(), self.clock() + APPROVE_SECONDS)
                    self.send_control({"t": "nonce", "nonce": self.challenge[0]})
                elif message.get("t") == "update-get":
                    self._send_update(message.get("at"))
                elif self.approved:
                    self.conversation.phone_message(message)
                elif message.get("t") == "hold":  # an ended run's closing notice must not stay silenced
                    self.send_control({"t": "resume", "id": message.get("id"), "leak": False})
