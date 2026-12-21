"""The phone's connection, over a real socket on loopback, against a stand-in conversation."""
import asyncio
import base64
import contextlib
import io
import json
import os
import tempfile
import time
import unittest
from unittest import mock

from walkie_gateway import phone as phone_module
from walkie_gateway import recording, security
from walkie_gateway.phone import (
    CONTROL,
    HEADER,
    MIC,
    MIC_HEADER,
    SEALED,
    SPEECH,
    SPEECH_HEADER,
    PhoneServer,
    control,
    frame,
    opened,
    sealed,
)

from .keys import KEY, PhoneKey


class Recorder:
    """A stand-in for the conversation that keeps what it's given."""

    def __init__(self):
        self.packets = []
        self.numbers = []
        self.messages = []
        self.new_runs = 0
        self.connections = 0
        self.grants = []
        self.startable = True
        self.saving_changes = []

    def mic_packet(self, packet, number):
        self.packets.append(packet)
        self.numbers.append(number)

    def mic_gap(self):
        self.packets.append("gap")

    def phone_message(self, message):
        self.messages.append(message)

    def phone_new_run(self):
        self.new_runs += 1

    def phone_connected(self):
        self.connections += 1

    def start_problem(self, instance, mod_nonce):
        if not self.startable:
            return "gone"
        return None if mod_nonce == "mod-nonce" else "changed"

    def phone_approved(self, grant):
        self.grants.append(grant)

    def saving_changed(self, on):
        self.saving_changes.append(on)


async def read_frame(reader):
    length, kind = HEADER.unpack(await reader.readexactly(HEADER.size))
    return kind, await reader.readexactly(length)


class Phone:
    """The phone's side of the protocol, written out here so the test states it."""

    def __init__(self, port, token="", run="run-1", down=0):
        self.port, self.token, self.run, self.down = port, token, run, down
        self.key = self.seal = None

    async def connect(self):
        self.reader, self.writer = await asyncio.open_connection("127.0.0.1", self.port)
        try:
            kind, payload = await read_frame(self.reader)
        except asyncio.IncompleteReadError:
            self.writer.close()
            raise
        self.server_nonce = json.loads(payload)["nonce"]
        return self

    async def login(self, mac=None, approve=None, token=None):
        """Logs in, and from the answer on, every frame each way is sealed under this login's key."""
        client_nonce = security.new_nonce()
        auth = {
            "t": "auth", "nonce": client_nonce, "run": self.run, "down": self.down,
            "mac": mac or security.phone_mac(self.token, self.server_nonce, client_nonce),
        }
        if approve is not None:
            auth["approve"] = approve
        self.writer.write(control(auth))
        await self.writer.drain()
        self.key = security.frame_key(token or self.token, self.server_nonce, client_nonce)
        self.seal = security.Seal(self.key, security.PHONE_TO_GATEWAY)
        self.answer = json.loads((await self.read())[1])
        self.expected_proof = security.gateway_mac(self.token, self.server_nonce, client_nonce)
        return self.answer

    async def read(self, timeout=2):
        """The next frame's type and payload, opened: the gateway sends nothing else after a login."""
        kind, payload = await asyncio.wait_for(read_frame(self.reader), timeout)
        return opened(self.seal, kind, payload)

    def send(self, plain):
        self.writer.write(sealed(self.seal, plain))

    async def ask_nonce(self):
        """What the app does as Start is tapped, before the fingerprint."""
        self.send(control({"t": "nonce"}))
        await self.writer.drain()
        while True:
            kind, payload = await self.read()
            message = json.loads(payload)
            if message["t"] == "nonce":
                return message["nonce"]

    def approval(self, nonce, key=KEY, session="7", mod_nonce="mod-nonce", run=None):
        message = security.start_message(nonce, run or self.run, session, mod_nonce)
        return {"session": session, "modNonce": mod_nonce, "nonce": nonce, "sig": key.sign(message)}

    def send_mic(self, seq, packet):
        self.send(frame(MIC, MIC_HEADER.pack(seq) + packet))

    async def closed_by_server(self):
        return await asyncio.wait_for(self.reader.read(1), 2) == b""

    def close(self):
        self.writer.close()


class PhoneServerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.store = security.PhoneStore(self.folder.name)
        self.token = self.store.pair("127.0.0.1", KEY.public)
        self.conversation = Recorder()
        self.server = PhoneServer(self.store, self.conversation)
        self.port = await self.server.start("127.0.0.1", 0)

    async def asyncTearDown(self):
        await self.server.stop()
        self.folder.cleanup()

    async def start(self, phone):
        """Start with a fingerprint: a challenge on a list-only login, then a login that carries the signature."""
        browse = await Phone(self.port, self.token, run="browse").connect()
        await browse.login()
        nonce = await browse.ask_nonce()
        browse.close()
        await asyncio.sleep(0.02)
        await phone.connect()
        answer = await phone.login(approve=phone.approval(nonce))
        self.assertTrue(answer["approved"], answer)
        return answer

    async def test_login_proves_both_sides(self):
        phone = await Phone(self.port, self.token).connect()
        answer = await phone.login()
        self.assertEqual(answer["t"], "ok")
        self.assertEqual(answer["mac"], phone.expected_proof)
        self.assertEqual(answer["up"], -1)
        phone.close()

    async def test_the_token_never_crosses_the_connection(self):
        phone = await Phone(self.port, self.token).connect()
        answer = await phone.login()
        self.assertNotIn(self.token, json.dumps(answer))
        phone.close()

    async def test_a_wrong_token_is_refused(self):
        phone = await Phone(self.port, "cd" * 32).connect()
        client_writer_closed = None
        try:
            await phone.login()
        except asyncio.IncompleteReadError:
            client_writer_closed = True
        self.assertTrue(client_writer_closed)
        self.assertFalse(self.server.connected)
        phone.close()

    async def test_mic_before_login_is_refused(self):
        phone = await Phone(self.port, self.token).connect()
        phone.writer.write(frame(MIC, MIC_HEADER.pack(1) + b"sound"))
        await phone.writer.drain()
        self.assertTrue(await phone.closed_by_server())
        self.assertEqual(self.conversation.packets, [])
        phone.close()

    async def test_an_oversized_frame_before_login_is_refused(self):
        phone = await Phone(self.port, self.token).connect()
        phone.writer.write(HEADER.pack(1 << 24, CONTROL))
        await phone.writer.drain()
        self.assertTrue(await phone.closed_by_server())
        phone.close()

    async def test_garbage_json_is_refused(self):
        for garbage in (b"not json", b"[1, 2]", b"null", b'{"t": "auth"}'):
            phone = await Phone(self.port, self.token).connect()
            phone.writer.write(frame(CONTROL, garbage))
            await phone.writer.drain()
            self.assertTrue(await phone.closed_by_server(), garbage)
            phone.close()

    async def test_repeated_failures_close_the_door_even_to_the_right_token(self):
        for _ in range(security.FAILURE_LIMIT):
            phone = await Phone(self.port, "cd" * 32).connect()
            with self.assertRaises(asyncio.IncompleteReadError):
                await phone.login()
            phone.close()
        with self.assertRaises((asyncio.IncompleteReadError, ConnectionError)):
            await Phone(self.port, self.token).connect()

    async def test_a_silent_connection_is_closed_at_the_login_deadline(self):
        original = phone_module.LOGIN_SECONDS
        phone_module.LOGIN_SECONDS = 0.05
        try:
            phone = await Phone(self.port, self.token).connect()
            self.assertTrue(await phone.closed_by_server())
            phone.close()
        finally:
            phone_module.LOGIN_SECONDS = original

    async def test_only_the_paired_address_may_try(self):
        self.store.address = "100.64.0.9"
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        self.assertEqual(await asyncio.wait_for(reader.read(1), 2), b"")
        writer.close()

    async def test_mic_packets_arrive_once_and_in_order(self):
        phone = Phone(self.port, self.token)
        await self.start(phone)
        for seq, packet in ((1, b"a"), (2, b"b"), (2, b"again"), (1, b"old"), (3, b"c")):
            phone.send_mic(seq, packet)
        await phone.writer.drain()
        await asyncio.sleep(0.05)
        self.assertEqual(self.conversation.packets, [b"a", b"b", b"c"])
        phone.close()

    async def test_a_jump_in_the_mic_frames_is_reported_before_the_audio_after_it(self):
        phone = Phone(self.port, self.token)
        await self.start(phone)
        # Back online after an outage longer than the 10 s the phone keeps: frame numbers jump by 250.
        for seq, packet in ((1, b"a"), (2, b"b"), (253, b"c"), (254, b"d")):
            phone.send_mic(seq, packet)
        await phone.writer.drain()
        await asyncio.sleep(0.05)
        self.assertEqual(self.conversation.packets, [b"a", b"b", "gap", b"c", b"d"])
        self.assertEqual(self.conversation.numbers, [1, 2, 253, 254])
        phone.close()

    async def test_a_resume_with_every_frame_is_no_gap(self):
        phone = Phone(self.port, self.token)
        await self.start(phone)
        phone.send_mic(1, b"a")
        await phone.writer.drain()
        await asyncio.sleep(0.05)
        phone.close()
        await asyncio.sleep(0.05)
        again = await Phone(self.port, self.token).connect()
        await again.login()
        for seq in range(2, 300):
            again.send_mic(seq, b"x")
        await again.writer.drain()
        await asyncio.sleep(0.05)
        self.assertNotIn("gap", self.conversation.packets)
        again.close()

    async def test_a_short_mic_frame_ends_the_connection_not_the_server(self):
        phone = Phone(self.port, self.token)
        await self.start(phone)
        phone.send(frame(MIC, b"\x01"))
        await phone.writer.drain()
        self.assertTrue(await phone.closed_by_server())
        phone.close()
        again = await Phone(self.port, self.token).connect()
        self.assertEqual((await again.login())["t"], "ok")
        again.close()

    async def test_a_ping_gets_a_pong(self):
        phone = await Phone(self.port, self.token).connect()
        await phone.login()
        phone.send(control({"t": "ping", "ms": 42}))
        kind, payload = await phone.read()
        self.assertEqual(json.loads(payload), {"t": "pong", "ms": 42})
        phone.close()

    async def test_after_a_drop_each_side_resumes_where_the_other_stopped(self):
        phone = Phone(self.port, self.token)
        await self.start(phone)
        phone.send_mic(5, b"e")
        await phone.writer.drain()
        await asyncio.sleep(0.05)
        for packet in (b"one", b"two", b"three"):
            self.server.send_speech(7, packet)
        for _ in range(3):
            kind, payload = await phone.read()
            self.assertEqual(kind, SPEECH)
        phone.close()
        await asyncio.sleep(0.05)

        again = await Phone(self.port, self.token, down=1).connect()  # got only the first frame
        answer = await again.login()
        self.assertEqual(answer["up"], 5)
        got = []
        for _ in range(2):
            kind, payload = await again.read()
            seq, gen = SPEECH_HEADER.unpack_from(payload)
            got.append((seq, gen, payload[SPEECH_HEADER.size:]))
        self.assertEqual(got, [(2, 7, b"two"), (3, 7, b"three")])
        self.assertEqual(self.conversation.new_runs, 2)  # the list-only login, then the started run
        again.close()

    async def test_a_resent_notice_keeps_its_tone(self):
        phone = Phone(self.port, self.token)
        await self.start(phone)
        self.server.send_speech(3, b"reply")
        self.server.send_notice_tone(3)
        self.server.send_speech(3, b"paused")
        for _ in range(3):
            await phone.read()
        phone.close()
        await asyncio.sleep(0.05)

        again = await Phone(self.port, self.token, down=1).connect()  # got the reply, then the line dropped
        await again.login()
        kind, payload = await again.read()
        self.assertEqual((kind, json.loads(payload)), (CONTROL, {"t": "notice", "gen": 3}))
        kind, payload = await again.read()
        self.assertEqual((kind, payload[SPEECH_HEADER.size:]), (SPEECH, b"paused"))
        again.close()

    async def test_speech_that_was_cut_off_is_not_resent(self):
        phone = await Phone(self.port, self.token).connect()
        await phone.login()
        self.server.send_speech(1, b"one")
        await phone.read()
        self.server.forget_speech()
        phone.close()
        await asyncio.sleep(0.05)
        again = await Phone(self.port, self.token, down=0).connect()
        await again.login()
        with self.assertRaises(asyncio.TimeoutError):
            await again.read(0.2)
        again.close()

    async def test_a_new_run_starts_clean(self):
        phone = Phone(self.port, self.token)
        await self.start(phone)
        phone.send_mic(9, b"x")
        await phone.writer.drain()
        await asyncio.sleep(0.05)
        phone.close()
        await asyncio.sleep(0.05)
        fresh = Phone(self.port, self.token, run="run-2")
        self.assertEqual((await self.start(fresh))["up"], -1)
        fresh.send_mic(1, b"new")
        await fresh.writer.drain()
        await asyncio.sleep(0.05)
        self.assertEqual(self.conversation.packets[-1], b"new")
        self.assertEqual(self.conversation.new_runs, 4)
        fresh.close()

    async def test_speech_of_an_earlier_run_is_never_resent(self):
        old = await Phone(self.port, self.token, run="run-1").connect()
        await old.login()
        self.server.send_speech(1, b"old reply")
        await old.read()
        old.close()
        await asyncio.sleep(0.05)
        new = await Phone(self.port, self.token, run="run-2").connect()
        await new.login()
        new.close()
        await asyncio.sleep(0.05)
        again = await Phone(self.port, self.token, run="run-2", down=0).connect()
        await again.login()
        with self.assertRaises(asyncio.TimeoutError):
            await again.read(0.2)
        again.close()

    async def test_a_known_run_with_no_microphone_yet_is_told_apart_from_an_unknown_one(self):
        first = Phone(self.port, self.token)
        self.assertEqual((await self.start(first))["up"], -1)
        first.close()
        await asyncio.sleep(0.05)
        again = await Phone(self.port, self.token).connect()
        self.assertEqual((await again.login())["up"], 0)
        again.send_mic(1, b"first")
        await again.writer.drain()
        await asyncio.sleep(0.05)
        self.assertEqual(self.conversation.packets, [b"first"])
        again.close()

    async def test_the_newest_login_wins(self):
        first = await Phone(self.port, self.token).connect()
        await first.login()
        second = await Phone(self.port, self.token).connect()
        await second.login()
        self.assertTrue(await first.closed_by_server())
        self.assertTrue(self.server.connected)
        first.close()
        second.close()

    # --- every frame sealed ---------------------------------------------------------

    async def test_the_login_answer_and_everything_after_it_are_sealed(self):
        phone = await Phone(self.port, self.token).connect()
        phone.seal = security.Seal(b"\0" * 32, security.PHONE_TO_GATEWAY)  # read the answer raw
        client_nonce = security.new_nonce()
        phone.writer.write(control({"t": "auth", "nonce": client_nonce, "run": "walk", "down": 0,
                                    "mac": security.phone_mac(self.token, phone.server_nonce, client_nonce)}))
        await phone.writer.drain()
        kind, payload = await asyncio.wait_for(read_frame(phone.reader), 2)
        self.assertEqual(kind, SEALED)
        self.assertNotIn(b'"ok"', payload)
        key = security.frame_key(self.token, phone.server_nonce, client_nonce)
        phone.seal = security.Seal(key, security.PHONE_TO_GATEWAY)
        self.assertEqual(json.loads(opened(phone.seal, kind, payload)[1])["t"], "ok")
        self.server.send_speech(1, b"reply")
        kind, payload = await asyncio.wait_for(read_frame(phone.reader), 2)
        self.assertEqual(kind, SEALED)
        self.assertNotIn(b"reply", payload)
        self.assertEqual(opened(phone.seal, kind, payload), (SPEECH, SPEECH_HEADER.pack(1, 1) + b"reply"))
        phone.close()

    async def test_a_plain_frame_after_login_ends_the_connection(self):
        phone = Phone(self.port, self.token)
        await self.start(phone)
        phone.writer.write(frame(MIC, MIC_HEADER.pack(1) + b"sound"))
        await phone.writer.drain()
        self.assertTrue(await phone.closed_by_server())
        self.assertEqual(self.conversation.packets, [])
        phone.close()

    async def test_a_changed_frame_ends_the_connection(self):
        phone = Phone(self.port, self.token)
        await self.start(phone)
        data = bytearray(sealed(phone.seal, frame(MIC, MIC_HEADER.pack(1) + b"sound")))
        data[-1] ^= 1
        phone.writer.write(bytes(data))
        await phone.writer.drain()
        self.assertTrue(await phone.closed_by_server())
        self.assertEqual(self.conversation.packets, [])
        phone.close()

    async def test_a_replayed_frame_ends_the_connection(self):
        phone = Phone(self.port, self.token)
        await self.start(phone)
        data = sealed(phone.seal, frame(MIC, MIC_HEADER.pack(1) + b"sound"))
        phone.writer.write(data)
        await phone.writer.drain()
        await asyncio.sleep(0.05)
        self.assertEqual(self.conversation.packets, [b"sound"])
        phone.writer.write(data)
        await phone.writer.drain()
        self.assertTrue(await phone.closed_by_server())
        self.assertEqual(self.conversation.packets, [b"sound"])
        phone.close()

    async def test_frames_out_of_order_end_the_connection(self):
        phone = Phone(self.port, self.token)
        await self.start(phone)
        first = sealed(phone.seal, frame(MIC, MIC_HEADER.pack(1) + b"a"))
        second = sealed(phone.seal, frame(MIC, MIC_HEADER.pack(2) + b"b"))
        phone.writer.write(second + first)
        await phone.writer.drain()
        self.assertTrue(await phone.closed_by_server())
        self.assertEqual(self.conversation.packets, [])
        phone.close()

    async def test_a_frame_under_another_key_ends_the_connection(self):
        phone = Phone(self.port, self.token)
        await self.start(phone)
        other = security.Seal(security.frame_key("ab" * 32, "0" * 32, "1" * 32), security.PHONE_TO_GATEWAY)
        phone.writer.write(sealed(other, frame(MIC, MIC_HEADER.pack(1) + b"sound")))
        await phone.writer.drain()
        self.assertTrue(await phone.closed_by_server())
        self.assertEqual(self.conversation.packets, [])
        phone.close()

    async def test_a_frame_from_an_earlier_connection_ends_the_next_one(self):
        phone = Phone(self.port, self.token, run="walk")
        await self.start(phone)
        old = sealed(phone.seal, frame(MIC, MIC_HEADER.pack(1) + b"sound"))
        phone.close()
        await asyncio.sleep(0.05)
        again = await Phone(self.port, self.token, run="walk").connect()
        await again.login()
        again.writer.write(old)
        await again.writer.drain()
        self.assertTrue(await again.closed_by_server())
        self.assertEqual(self.conversation.packets, [])
        again.close()

    async def test_a_frame_sealed_the_other_way_is_refused(self):
        phone = Phone(self.port, self.token)
        await self.start(phone)
        backwards = security.Seal(phone.key, security.GATEWAY_TO_PHONE)
        phone.writer.write(sealed(backwards, frame(MIC, MIC_HEADER.pack(1) + b"sound")))
        await phone.writer.drain()
        self.assertTrue(await phone.closed_by_server())
        self.assertEqual(self.conversation.packets, [])
        phone.close()

    async def test_the_wrong_token_cannot_open_the_answer(self):
        phone = await Phone(self.port, self.token).connect()
        with self.assertRaises(security.SecurityError):
            await phone.login(token="cd" * 32)
        phone.close()


    # --- a fingerprint at every Start ------------------------------------------------

    async def test_the_token_alone_gets_the_list_and_nothing_else(self):
        phone = await Phone(self.port, self.token).connect()
        answer = await phone.login()
        self.assertFalse(answer["approved"])
        self.assertEqual(answer["days"], security.PAIRING_DAYS)
        phone.send_mic(1, b"sound")
        phone.send(control({"t": "tap", "gen": 1}))
        phone.send(control({"t": "release"}))
        await phone.writer.drain()
        await asyncio.sleep(0.05)
        self.assertEqual(self.conversation.packets, [])
        self.assertEqual(self.conversation.messages, [])
        self.assertEqual(self.conversation.grants, [])
        phone.close()

    async def test_a_signed_start_approves_the_run_and_names_the_session(self):
        phone = Phone(self.port, self.token, run="walk")
        await self.start(phone)
        self.assertTrue(self.server.approved)
        grant = self.conversation.grants[-1]
        self.assertEqual((grant["session"], grant["modNonce"], grant["run"]), ("7", "mod-nonce", "walk"))
        phone.send(control({"t": "tap", "gen": 1}))
        await phone.writer.drain()
        await asyncio.sleep(0.05)
        self.assertEqual(self.conversation.messages, [{"t": "tap", "gen": 1}])
        phone.close()

    async def refused(self, approve_for):
        browse = await Phone(self.port, self.token, run="browse").connect()
        await browse.login()
        nonce = await browse.ask_nonce()
        browse.close()
        await asyncio.sleep(0.02)
        phone = await Phone(self.port, self.token, run="walk").connect()
        answer = await phone.login(approve=approve_for(phone, nonce))
        phone.close()
        self.assertFalse(answer["approved"])
        self.assertFalse(self.server.approved)
        self.assertEqual(self.conversation.grants, [])
        return answer.get("refused")

    async def test_a_signature_from_another_key_is_refused(self):
        self.assertEqual(await self.refused(lambda phone, nonce: phone.approval(nonce, key=PhoneKey())), "signature")

    async def test_a_signature_for_another_run_is_refused(self):
        self.assertEqual(await self.refused(lambda phone, nonce: phone.approval(nonce, run="other")), "signature")

    async def test_a_signature_over_another_challenge_is_refused(self):
        self.assertEqual(await self.refused(
            lambda phone, nonce: {**phone.approval(security.new_nonce()), "nonce": nonce}), "signature")

    async def test_a_challenge_works_once(self):
        browse = await Phone(self.port, self.token, run="browse").connect()
        await browse.login()
        nonce = await browse.ask_nonce()
        browse.close()
        await asyncio.sleep(0.02)
        first = Phone(self.port, self.token, run="walk")
        await first.connect()
        approval = first.approval(nonce)
        self.assertTrue((await first.login(approve=approval))["approved"])
        first.close()
        await asyncio.sleep(0.02)
        other = await Phone(self.port, self.token, run="replay").connect()
        answer = await other.login(approve=other.approval(nonce))
        self.assertEqual((answer["approved"], answer["refused"]), (False, "late"))
        other.close()

    async def test_a_late_signature_is_refused(self):
        original = phone_module.APPROVE_SECONDS
        phone_module.APPROVE_SECONDS = 0
        try:
            self.assertEqual(await self.refused(lambda phone, nonce: phone.approval(nonce)), "late")
        finally:
            phone_module.APPROVE_SECONDS = original

    async def test_a_session_that_has_gone_is_refused(self):
        self.conversation.startable = False
        self.assertEqual(await self.refused(lambda phone, nonce: phone.approval(nonce)), "gone")

    async def test_a_session_whose_challenge_changed_is_refused(self):
        self.assertEqual(await self.refused(lambda phone, nonce: phone.approval(nonce, mod_nonce="older")), "changed")

    async def test_a_reconnect_in_an_approved_run_needs_no_new_fingerprint(self):
        phone = Phone(self.port, self.token, run="walk")
        await self.start(phone)
        phone.close()
        await asyncio.sleep(0.05)
        again = await Phone(self.port, self.token, run="walk").connect()
        self.assertTrue((await again.login())["approved"])
        self.assertEqual(len(self.conversation.grants), 1)
        again.close()

    async def test_a_run_that_ended_cannot_be_resumed(self):
        phone = Phone(self.port, self.token, run="walk")
        await self.start(phone)
        self.server.end_run()
        phone.close()
        await asyncio.sleep(0.05)
        again = await Phone(self.port, self.token, run="walk").connect()
        self.assertFalse((await again.login())["approved"])
        again.close()

    async def test_a_hold_after_the_run_ended_is_answered_so_the_closing_notice_plays(self):
        phone = Phone(self.port, self.token, run="walk")
        await self.start(phone)
        self.server.end_run()
        phone.send(control({"t": "hold", "id": 4}))
        await phone.writer.drain()
        kind, payload = await phone.read()
        self.assertEqual(json.loads(payload), {"t": "resume", "id": 4, "leak": False})
        self.assertEqual(self.conversation.messages, [])
        phone.close()

    async def test_a_list_only_login_ends_the_run_it_replaces(self):
        phone = Phone(self.port, self.token, run="walk")
        await self.start(phone)
        phone.close()
        await asyncio.sleep(0.05)
        browse = await Phone(self.port, self.token, run="browse-2").connect()
        await browse.login()
        browse.close()
        await asyncio.sleep(0.05)
        again = await Phone(self.port, self.token, run="walk").connect()
        self.assertFalse((await again.login())["approved"])
        again.close()

    async def test_an_old_pairing_must_pair_again(self):
        self.store.paired_at -= security.PAIRING_DAYS * 86400 + 1
        phone = await Phone(self.port, self.token).connect()
        answer = await phone.login()
        self.assertTrue(answer["expired"])
        self.assertEqual(answer["mac"], phone.expected_proof)
        self.assertTrue(await phone.closed_by_server())
        phone.close()

    async def test_revoking_closes_the_connection_and_refuses_the_next_login(self):
        phone = Phone(self.port, self.token, run="walk")
        await self.start(phone)
        self.server.revoke()
        self.assertTrue(await phone.closed_by_server())
        self.assertFalse(self.server.approved)
        self.assertFalse(os.path.exists(self.store.path))
        self.assertFalse(os.path.exists(self.store.key_path))
        phone.close()
        with self.assertRaises((asyncio.IncompleteReadError, ConnectionError)):
            again = await Phone(self.port, self.token, run="walk").connect()
            await again.login()


class SavingCallsTest(unittest.IsolatedAsyncioTestCase):
    """Turning saving calls on or off from the phone: only a fingerprint's signature over a fresh challenge does it."""

    start = PhoneServerTest.start

    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.store = security.PhoneStore(self.folder.name)
        self.token = self.store.pair("127.0.0.1", KEY.public)
        self.conversation = Recorder()
        self.saving = recording.Saving(self.folder.name)
        self.server = PhoneServer(self.store, self.conversation, saving=self.saving)
        self.port = await self.server.start("127.0.0.1", 0)

    async def asyncTearDown(self):
        await self.server.stop()
        self.saving.stop()
        self.folder.cleanup()

    async def next_saving(self, phone, kind="saving"):
        """The next message of this kind, past any other the gateway sends in between."""
        while True:
            message = json.loads((await phone.read())[1])
            if message["t"] == kind:
                return message

    async def browse(self, run="browse"):
        """A list-only login, as the app's home screen has, and what it's told about saving calls."""
        phone = await Phone(self.port, self.token, run=run).connect()
        await phone.login()
        return phone, await self.next_saving(phone)

    async def challenge(self, phone):
        phone.send(control({"t": "saving-nonce"}))
        await phone.writer.drain()
        return (await self.next_saving(phone, "saving-nonce"))["nonce"]

    async def ask(self, phone, on, nonce, sig):
        phone.send(control({"t": "saving", "on": on, "nonce": nonce, "sig": sig}))
        await phone.writer.drain()
        return await self.next_saving(phone)

    def signature(self, nonce, on, key=KEY):
        return key.sign(security.saving_message(nonce, on))

    async def turn(self, phone, on, key=KEY):
        nonce = await self.challenge(phone)
        return await self.ask(phone, on, nonce, self.signature(nonce, on, key))

    def test_the_signed_words_are_the_apps(self):
        # android/test/dev/walkietalkie/SaveCallsTest.java pins the same words for SaveCalls.message.
        nonce = "0123456789abcdef0123456789abcdef"
        self.assertEqual(security.saving_message(nonce, True), "walkie-save-calls|%s|on" % nonce)
        self.assertEqual(security.saving_message(nonce, False), "walkie-save-calls|%s|off" % nonce)

    async def test_the_phone_is_told_the_setting_as_it_logs_in_and_after_a_change_at_the_terminal(self):
        phone, told = await self.browse()
        self.assertEqual(told, {"t": "saving", "on": False})
        recording.turn(self.folder.name, True)
        phone.send(control({"t": "ping", "ms": 1}))
        await phone.writer.drain()
        self.assertEqual(json.loads((await phone.read())[1])["t"], "pong")
        self.assertEqual(json.loads((await phone.read())[1]), {"t": "saving", "on": True})
        phone.send(control({"t": "ping", "ms": 2}))  # no news, so nothing more
        phone.send(control({"t": "ping", "ms": 3}))
        await phone.writer.drain()
        self.assertEqual([json.loads((await phone.read())[1])["t"] for _ in range(2)], ["pong", "pong"])
        phone.close()

    async def test_a_signed_request_turns_it_on_then_off_with_no_call_on(self):
        phone, _ = await self.browse()
        nonce = await self.challenge(phone)
        answer = await self.ask(phone, True, nonce, self.signature(nonce, True))
        self.assertEqual(answer, {"t": "saving", "on": True, "nonce": nonce})
        self.assertTrue(recording.is_on(self.folder.name))
        self.assertEqual(mode(recording.setting_file(self.folder.name)), 0o600)
        self.assertEqual((await self.turn(phone, False))["on"], False)
        self.assertFalse(recording.is_on(self.folder.name))
        self.assertEqual(self.conversation.saving_changes, [True, False])
        self.assertEqual(self.conversation.messages, [])  # it never reaches the conversation as a phone message
        phone.close()

    async def test_a_signed_request_works_in_a_call_and_the_call_goes_on(self):
        phone = Phone(self.port, self.token, run="walk")
        await self.start(phone)
        self.assertTrue((await self.turn(phone, True))["on"])
        self.assertTrue(self.server.approved)
        self.assertEqual(self.conversation.saving_changes, [True])
        phone.close()

    async def refused(self, phone, on, nonce, sig, why):
        changes = len(self.conversation.saving_changes)
        answer = await self.ask(phone, on, nonce, sig)
        self.assertEqual((answer["on"], answer.get("refused")), (not on, why), answer)
        self.assertEqual(recording.is_on(self.folder.name), not on)
        self.assertEqual(len(self.conversation.saving_changes), changes)
        return answer

    async def test_a_signature_from_another_key_is_refused_and_counts_as_a_failure(self):
        phone, _ = await self.browse()
        nonce = await self.challenge(phone)
        await self.refused(phone, True, nonce, self.signature(nonce, True, key=PhoneKey()), "signature")
        self.assertEqual(len(self.server.limiter.failures), 1)
        phone.close()

    async def test_a_signature_for_off_does_not_turn_it_on(self):
        phone, _ = await self.browse()
        nonce = await self.challenge(phone)
        await self.refused(phone, True, nonce, self.signature(nonce, False), "signature")
        phone.close()

    async def test_a_signature_over_another_challenge_is_refused(self):
        phone, _ = await self.browse()
        nonce = await self.challenge(phone)
        await self.refused(phone, True, nonce, self.signature(security.new_nonce(), True), "signature")
        phone.close()

    async def test_a_request_with_no_signature_is_refused(self):
        phone, _ = await self.browse()
        nonce = await self.challenge(phone)
        await self.refused(phone, True, nonce, "", "signature")
        phone.close()

    async def test_with_no_fingerprint_key_on_record_nothing_is_accepted(self):
        phone, _ = await self.browse()
        nonce = await self.challenge(phone)
        self.store.key = None
        await self.refused(phone, True, nonce, self.signature(nonce, True), "signature")
        phone.close()

    async def test_a_replayed_request_is_refused_even_on_a_new_connection(self):
        phone, _ = await self.browse()
        nonce = await self.challenge(phone)
        on = self.signature(nonce, True)
        self.assertTrue((await self.ask(phone, True, nonce, on))["on"])
        recording.turn(self.folder.name, False)  # the owner turns it off at the terminal
        await self.refused(phone, True, nonce, on, "late")  # the same request again, with no challenge since
        phone.close()
        await asyncio.sleep(0.02)
        again, _ = await self.browse(run="browse-2")
        await self.refused(again, True, nonce, on, "late")
        again.close()

    async def test_a_challenge_is_used_up_by_a_request_that_fails(self):
        phone, _ = await self.browse()
        nonce = await self.challenge(phone)
        await self.refused(phone, True, nonce, self.signature(nonce, True, key=PhoneKey()), "signature")
        await self.refused(phone, True, nonce, self.signature(nonce, True), "late")
        phone.close()

    async def test_only_the_latest_challenge_counts(self):
        phone, _ = await self.browse()
        first = await self.challenge(phone)
        await self.challenge(phone)
        await self.refused(phone, True, first, self.signature(first, True), "late")
        phone.close()

    async def test_a_stale_challenge_is_refused(self):
        phone, _ = await self.browse()
        with mock.patch.object(phone_module, "APPROVE_SECONDS", 0):
            nonce = await self.challenge(phone)
        await asyncio.sleep(0.01)
        await self.refused(phone, True, nonce, self.signature(nonce, True), "late")
        phone.close()

    async def test_a_request_with_no_challenge_asked_for_is_refused(self):
        phone, _ = await self.browse()
        nonce = security.new_nonce()
        await self.refused(phone, True, nonce, self.signature(nonce, True), "late")
        await self.refused(phone, True, "", self.signature("", True), "late")
        phone.close()

    async def test_the_start_challenge_does_not_count_for_saving(self):
        phone, _ = await self.browse()
        nonce = await phone.ask_nonce()
        await self.refused(phone, True, nonce, self.signature(nonce, True), "late")
        phone.close()

    async def test_a_signature_a_session_was_given_does_not_turn_it_on(self):
        """The session's mod gets the Start signature in its grant, and a read-back's is over words a session wrote."""
        phone = Phone(self.port, self.token, run="walk")
        await self.start(phone)
        grant = self.conversation.grants[-1]
        nonce = await self.challenge(phone)
        await self.refused(phone, True, nonce, grant["sig"], "signature")
        nonce = await self.challenge(phone)
        made_up = KEY.sign(security.start_message(nonce, "walk", "on", "on"))
        await self.refused(phone, True, nonce, made_up, "signature")
        nonce = await self.challenge(phone)
        await self.refused(phone, True, nonce, KEY.sign(security.confirm_message(nonce, "on")), "signature")
        phone.close()

    async def test_a_request_that_makes_no_sense_ends_the_connection_and_changes_nothing(self):
        phone, _ = await self.browse()
        nonce = await self.challenge(phone)
        phone.send(control({"t": "saving", "on": "yes", "nonce": nonce, "sig": self.signature(nonce, True)}))
        await phone.writer.drain()
        self.assertTrue(await phone.closed_by_server())
        self.assertFalse(recording.is_on(self.folder.name))
        phone.close()
        again, _ = await self.browse(run="browse-2")
        await self.refused(again, True, nonce, self.signature(nonce, True), "late")  # that one was used up
        again.close()

    async def test_a_setting_that_cannot_be_written_is_refused_and_the_connection_stays(self):
        phone, _ = await self.browse()
        nonce = await self.challenge(phone)
        with mock.patch.object(recording, "turn", side_effect=PermissionError(13, "Permission denied")), \
                self.assertLogs("walkie.phone", "WARNING") as logged:
            await self.refused(phone, True, nonce, self.signature(nonce, True), "failed")
        self.assertEqual(logged.output, ["WARNING:walkie.phone:couldn't change saving calls: Permission denied"])
        self.assertTrue((await self.turn(phone, True))["on"])
        phone.close()

    async def test_revoking_drops_the_challenge(self):
        phone, _ = await self.browse()
        nonce = await self.challenge(phone)
        self.server.revoke()
        self.assertIsNone(self.server.saving_challenge)
        phone.close()

    async def test_without_the_setting_the_gateway_says_nothing_about_it(self):
        self.server.saving = None
        phone = await Phone(self.port, self.token).connect()
        await phone.login()
        phone.send(control({"t": "saving-nonce"}))
        phone.send(control({"t": "ping", "ms": 1}))
        await phone.writer.drain()
        self.assertEqual(json.loads((await phone.read())[1]), {"t": "pong", "ms": 1})
        phone.close()


def mode(path):
    return os.stat(path).st_mode & 0o777


class PairingTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.store = security.PhoneStore(self.folder.name)
        self.pairing = security.PairingWindow()
        self.server = PhoneServer(self.store, Recorder(), self.pairing)
        self.port = await self.server.start("127.0.0.1", 0)

    async def asyncTearDown(self):
        await self.server.stop()
        self.folder.cleanup()

    async def pair(self, code, key=KEY.public, port=None):
        """What the app does with the code typed into it. None means that it refused, or was refused, and saved nothing."""
        phone = await Phone(port or self.port).connect()
        client_nonce, secret = security.new_nonce(), security.pair_secret(code)
        phone.writer.write(control({"t": "pair-proof", "nonce": client_nonce, "key": key, "mac": security.pair_mac(
            secret, phone.server_nonce, client_nonce, key or "")}))
        phone.seal = security.Seal(security.frame_key(secret, phone.server_nonce, client_nonce), security.PHONE_TO_GATEWAY)
        try:
            await phone.writer.drain()
            return json.loads((await phone.read())[1])
        except (asyncio.IncompleteReadError, ConnectionError, ValueError, security.SecurityError):
            return None
        finally:
            phone.close()

    async def test_the_right_code_gets_the_token(self):
        answer = await self.pair(self.pairing.code)
        self.assertEqual(answer, {"t": "paired", "token": self.store.token})
        self.assertTrue(self.store.allows("127.0.0.1"))
        self.assertEqual(self.store.key, KEY.public)
        with open(self.store.key_path) as f:
            self.assertEqual(f.read().strip(), KEY.public)

    async def test_a_pairing_with_no_usable_key_gets_nothing(self):
        for key in (None, "", "not base64!", base64.b64encode(b"junk").decode()):
            with self.subTest(key=key):
                self.assertIsNone(await self.pair(self.pairing.code, key))
                self.assertFalse(self.store.paired)
        self.assertIsNotNone(await self.pair(self.pairing.code))  # the code still works for the real phone

    async def test_wrong_codes_get_nothing_and_close_the_window(self):
        code = self.pairing.code
        for _ in range(security.PAIR_TRIES):
            self.assertIsNone(await self.pair("WRONGWRONGWRONGW"))
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        self.assertEqual(await asyncio.wait_for(reader.read(1), 2), b"")
        writer.close()
        self.assertFalse(self.store.paired)
        self.server.limiter = security.FailureLimiter()
        self.server.store.address = "127.0.0.1"
        self.assertIsNone(await self.pair(code))

    async def test_a_code_works_once(self):
        code = self.pairing.code
        token = (await self.pair(code))["token"]
        self.assertIsNone(await self.pair(code, PhoneKey().public))
        self.assertEqual((self.store.token, self.store.key), (token, KEY.public))

    async def test_an_old_app_never_pairs_even_with_the_right_code_and_the_mac_says_why(self):
        shown = io.StringIO()
        with contextlib.redirect_stdout(shown):
            for _ in range(2):
                phone = await Phone(self.port).connect()
                phone.writer.write(control({"t": "pair", "code": self.pairing.code, "key": KEY.public}))
                self.assertTrue(await phone.closed_by_server())
                phone.close()
        self.assertFalse(self.store.paired)
        self.assertEqual(shown.getvalue().count("too old to pair"), 1)
        self.assertIsNotNone(await self.pair(self.pairing.code))    # the code still works for the current app

    async def test_a_phone_paired_before_codes_had_letters_logs_in_as_ever(self):
        with open(self.store.path, "w") as f:
            json.dump({"token": "ab" * 32, "address": "127.0.0.1", "key": KEY.public, "paired_at": time.time() - 86400}, f)
        await self.server.stop()
        self.server = PhoneServer(security.PhoneStore(self.folder.name), Recorder())
        phone = await Phone(await self.server.start("127.0.0.1", 0), "ab" * 32).connect()
        answer = await phone.login()
        self.assertEqual((answer["mac"], answer["days"]), (phone.expected_proof, 29))
        phone.close()


class Between:
    """An attacker on the network while the phone pairs: the phone reaches it, and it reaches the gateway.

    It sees every frame, and to_gateway and to_phone can change, drop, or replace each one.
    """

    def __init__(self, gateway_port):
        self.gateway_port = gateway_port
        self.seen = []      # (kind, payload), both ways
        self.to_gateway = self.to_phone = lambda kind, payload: (kind, payload)

    async def start(self):
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        return self.server.sockets[0].getsockname()[1]

    async def _handle(self, phone_reader, phone_writer):
        reader, writer = await asyncio.open_connection("127.0.0.1", self.gateway_port)
        await asyncio.gather(self._pass(reader, phone_writer, lambda *f: self.to_phone(*f)),
                             self._pass(phone_reader, writer, lambda *f: self.to_gateway(*f)))

    async def _pass(self, reader, writer, change):
        with contextlib.suppress(asyncio.IncompleteReadError, ConnectionError):
            while True:
                kind, payload = await read_frame(reader)
                self.seen.append((kind, payload))
                changed = change(kind, payload)
                if changed:
                    writer.write(frame(*changed))
                    await writer.drain()
        writer.close()

    async def send(self, message):
        """A connection of its own to the gateway. Returns what came back, or None."""
        reader, writer = await asyncio.open_connection("127.0.0.1", self.gateway_port)
        try:
            await read_frame(reader)
            writer.write(control(message))
            return await asyncio.wait_for(read_frame(reader), 2)
        except (asyncio.IncompleteReadError, ConnectionError):
            return None
        finally:
            writer.close()


class PairingUnderAttackTest(PairingTest):
    """Pairing through an attacker who controls the network. Every PairingTest passes through it untouched too."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.between = Between(self.port)
        self.middle = await self.between.start()
        self.evil = PhoneKey()

    async def asyncTearDown(self):
        self.between.server.close()
        await super().asyncTearDown()

    async def pair(self, code, key=KEY.public, port=None):
        return await super().pair(code, key, port or self.middle)

    def sent_by_phone(self):
        return next(json.loads(payload) for kind, payload in self.between.seen if kind == CONTROL and b"pair-proof" in payload)

    async def test_listening_gets_neither_the_code_nor_the_token(self):
        code = self.pairing.code
        token = (await self.pair(code))["token"]
        wire = b"".join(payload for _, payload in self.between.seen)
        for secret in (code, security.pair_secret(code), token):
            self.assertNotIn(secret.encode(), wire)
            self.assertNotIn(secret.encode().hex().encode(), wire)
        self.assertEqual([kind for kind, _ in self.between.seen], [CONTROL, CONTROL, SEALED])

    async def test_a_swapped_key_pairs_nobody(self):
        self.between.to_gateway = lambda kind, payload: (kind, json.dumps({**json.loads(payload), "key": self.evil.public}).encode())
        self.assertIsNone(await self.pair(self.pairing.code))
        self.assertFalse(self.store.paired)
        self.assertFalse(os.path.exists(self.store.key_path))

    async def test_changed_nonces_pair_nobody(self):
        self.between.to_phone = lambda kind, payload: (kind, json.dumps({"t": "challenge", "nonce": "5" * 32}).encode())
        self.assertIsNone(await self.pair(self.pairing.code))
        self.assertFalse(self.store.paired)

    async def test_a_proof_with_more_hidden_in_the_nonce_pairs_nobody(self):
        """The app refuses such a nonce. This phone answers it, and the gateway must still not take the key."""
        real = {}

        def to_phone(kind, payload):
            real["nonce"] = json.loads(payload)["nonce"]
            return kind, control({"t": "challenge", "nonce": "|".join((real["nonce"], "3" * 32, self.evil.public))})[HEADER.size:]

        def to_gateway(kind, payload):
            proof = json.loads(payload)
            real["sent"] = {**proof, "nonce": "3" * 32, "key": "|".join((self.evil.public, proof["nonce"], proof["key"]))}
            return control(real["sent"])[4], control(real["sent"])[HEADER.size:]

        self.between.to_phone, self.between.to_gateway = to_phone, to_gateway
        code = self.pairing.code
        self.assertIsNone(await self.pair(code))
        sent = real["sent"]
        self.assertEqual(sent["mac"], security.pair_mac(security.pair_secret(code), real["nonce"], sent["nonce"], sent["key"]))
        self.assertFalse(self.store.paired)     # the proof was good, so it was the key that was refused
        self.assertFalse(os.path.exists(self.store.key_path))

    async def test_a_recorded_proof_is_worthless_on_the_attackers_own_connection(self):
        self.between.to_gateway = lambda kind, payload: None    # the phone's proof never arrives, so the code is still good
        phone = asyncio.ensure_future(self.pair(self.pairing.code))
        while not any(b"pair-proof" in payload for _, payload in self.between.seen):
            await asyncio.sleep(0.01)
        proof = self.sent_by_phone()
        self.assertIsNone(await self.between.send(proof))
        self.assertIsNone(await self.between.send({**proof, "key": self.evil.public}))
        self.assertFalse(self.store.paired)
        phone.cancel()

    async def test_the_attackers_own_answer_is_refused_by_the_phone(self):
        theirs = {"t": "paired", "token": "ee" * 32}
        guess = security.Seal(security.frame_key(security.pair_secret("GUESSGUESSGUESSG"), "1" * 32, "2" * 32), security.GATEWAY_TO_PHONE)
        for answer in (control(theirs), sealed(guess, control(theirs))):
            with self.subTest(kind=answer[4]):
                self.between.to_phone = lambda kind, payload, answer=answer: (
                    (kind, payload) if kind == CONTROL else (answer[4], answer[HEADER.size:]))
                self.pairing = self.server.pairing = security.PairingWindow()
                self.assertIsNone(await self.pair(self.pairing.code))

    async def test_a_changed_answer_leaves_a_pairing_nobody_can_use(self):
        self.between.to_phone = lambda kind, payload: (kind, payload if kind == CONTROL else payload[:-1] + bytes([payload[-1] ^ 1]))
        self.assertIsNone(await self.pair(self.pairing.code))   # the phone saved nothing
        self.assertEqual(self.store.key, KEY.public)            # and the gateway trusts only the phone's own key
        self.assertNotIn(self.store.token.encode(), b"".join(payload for _, payload in self.between.seen))
        self.server.pairing = self.pairing = security.PairingWindow()
        self.between.to_phone = lambda kind, payload: (kind, payload)
        self.assertEqual((await self.pair(self.pairing.code))["token"], self.store.token)   # pairing again replaces it

    async def test_talking_the_phone_down_to_the_old_exchange_gets_nothing(self):
        def old(kind, payload):
            proof = json.loads(payload)
            return kind, json.dumps({"t": "pair", "code": proof["mac"], "key": self.evil.public}).encode()
        self.between.to_gateway = old
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(await self.pair(self.pairing.code))
        self.assertFalse(self.store.paired)


class WriteBufferTest(unittest.IsolatedAsyncioTestCase):
    async def test_a_phone_that_stops_reading_is_dropped_not_buffered_forever(self):
        with tempfile.TemporaryDirectory() as folder:
            store = security.PhoneStore(folder)
            token = store.pair("127.0.0.1", KEY.public)
            server = PhoneServer(store, Recorder())
            port = await server.start("127.0.0.1", 0)
            phone = await Phone(port, token).connect()
            await phone.login()
            await asyncio.sleep(0.01)
            big = b"x" * 16000
            for _ in range(4000):
                server.send_speech(1, big)
                if not server.connected:
                    break
                await asyncio.sleep(0)
            self.assertFalse(server.connected)
            phone.close()
            await server.stop()


if __name__ == "__main__":
    unittest.main()
