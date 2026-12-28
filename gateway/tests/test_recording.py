"""Saving a call: the setting, the notice, where each piece of sound lands, and what happens when the disk fails."""
import asyncio
import concurrent.futures
import errno
import glob
import os
import random
import stat
import sys
import tempfile
import threading
import unittest
import wave
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from unittest import mock

import numpy as np
from walkie_gateway import __main__ as commands
from walkie_gateway import conversation as module
from walkie_gateway import recording, turns
from walkie_gateway.conversation import (
    CONNECTED,
    SAVING,
    SAVING_OFF_NEXT,
    SAVING_ON_NEXT,
    SAVING_STOPPED,
    Conversation,
)
from walkie_gateway.speech import DEFAULT_VOICE, OPUS_FRAME, VOICE_RATE

from .test_conversation import QUIET, VOICE, FakeDecoder, FakeLink, FakePhone

FRAME = recording.FRAME_SECONDS
MIC_FRAME = recording.MIC_FRAME
MIC_RATE = recording.MIC_RATE


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


class AtOnce(concurrent.futures.Executor):
    """The worker, with no thread."""

    def submit(self, work, *args):
        done = concurrent.futures.Future()
        try:
            done.set_result(work(*args))
        except Exception as e:
            done.set_exception(e)
        return done


def read(path):
    with wave.open(path) as f:
        return f.getframerate(), np.frombuffer(f.readframes(f.getnframes()), dtype=np.int16)


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def sounding(samples):
    """Where each stretch of sound starts and ends."""
    edges = np.flatnonzero(np.diff(np.concatenate(([0], (samples != 0).astype(np.int8), [0]))))
    return [tuple(pair) for pair in edges.reshape(-1, 2).tolist()]


class RecorderTest(unittest.TestCase):
    """The recorder by itself, on a clock the test moves."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = os.path.join(folder.name, "calls")
        self.clock = Clock()
        self.recorder = recording.CallRecorder(recording.CallFiles(self.folder), AtOnce(), self.clock)
        self.number = 5000  # a phone's count doesn't start with the call

    def pass_time(self, seconds):
        """With a save each second, as the gateway does."""
        until = self.clock.now + seconds
        while self.clock.now + 1 <= until:
            self.clock.now += 1
            self.recorder.save()
        self.clock.now = until

    def speak(self, seconds, value=1000, send=True):
        """The phone captures this much, and each packet comes at once."""
        for _ in range(round(seconds / FRAME)):
            self.clock.now += FRAME
            self.number += 1
            if send:
                self.arrive(self.number, value)

    def arrive(self, number, value):
        self.recorder.mic(number, np.full(MIC_FRAME, value, dtype=np.int16))

    def reply(self, after, seconds, value=1000):
        for i in range(round(seconds / FRAME)):
            self.recorder.reply(self.clock.now + after + i * FRAME, np.full(OPUS_FRAME, value, dtype=np.int16))

    def files(self):
        (mic,), (replies,) = (glob.glob(os.path.join(self.folder, "*", name)) for name in ("mic.wav", "replies.wav"))
        mic_rate, mic = read(mic)
        reply_rate, replies = read(replies)
        self.assertEqual((mic_rate, reply_rate), (16000, 24000))
        self.assertEqual(len(mic) / mic_rate, len(replies) / reply_rate)
        return mic, replies

    def finish(self):
        self.recorder.finish().result()
        return self.files()

    def assertSounds(self, samples, rate, expected, within=0.001):
        found = [(start / rate, end / rate) for start, end in sounding(samples)]
        self.assertEqual(len(found), len(expected), found)
        for got, wanted in zip(found, expected):
            self.assertAlmostEqual(got[0], wanted[0], delta=within)
            self.assertAlmostEqual(got[1], wanted[1], delta=within)

    def test_both_files_start_together_and_have_one_length_through_silence(self):
        self.pass_time(2)
        self.reply(0, 0.5)
        self.speak(1)
        self.pass_time(7)
        mic, replies = self.finish()
        self.assertEqual(len(mic), 10 * MIC_RATE)
        self.assertSounds(mic, MIC_RATE, [(2, 3)])
        self.assertSounds(replies, VOICE_RATE, [(2, 2.5)])

    def test_lost_packets_leave_silence_where_they_were(self):
        self.speak(1)
        self.speak(0.02, send=False)
        self.speak(1)
        self.speak(0.5, send=False)
        self.speak(1)
        mic, _ = self.finish()
        self.assertSounds(mic, MIC_RATE, [(0, 1), (1.02, 2.02), (2.52, 3.52)])

    def test_sound_kept_through_a_dropped_connection_goes_where_it_was_said(self):
        self.speak(2)
        kept = []
        for _ in range(400):  # 8 s with no connection, and then all of it at once
            self.clock.now += FRAME
            self.number += 1
            kept.append(self.number)
            if len(kept) % 50 == 0:
                self.recorder.save()
        for number in kept:
            self.arrive(number, 2000)
        self.speak(5)
        mic, _ = self.finish()
        self.assertSounds(mic, MIC_RATE, [(0, 15)])
        self.assertEqual(sounding(mic == 2000), [(2 * MIC_RATE, 10 * MIC_RATE)])

    def test_a_phone_whose_count_stood_still_is_placed_by_the_clock(self):
        self.speak(4)
        self.recorder.save()
        self.pass_time(6)
        self.speak(4)
        mic, _ = self.finish()
        self.assertSounds(mic, MIC_RATE, [(0, 4), (10, 14)])

    def test_packets_that_come_in_bunches_move_nothing(self):
        for _ in range(50):
            self.speak(0.2, send=False)
            for number in range(self.number - 9, self.number + 1):
                self.arrive(number, 1000)
        mic, _ = self.finish()
        self.assertSounds(mic, MIC_RATE, [(0, 10)])

    def test_a_cut_takes_back_what_was_not_played_yet(self):
        self.pass_time(1)
        self.reply(0, 0.4)
        self.clock.now += 0.15
        self.recorder.cut(self.clock.now)
        self.reply(1, 0.1)
        self.pass_time(3)
        _, replies = self.finish()
        self.assertSounds(replies, VOICE_RATE, [(1, 1.15), (2.15, 2.25)])

    def test_a_held_reply_carries_on_when_it_is_released(self):
        self.pass_time(1)
        self.reply(0, 0.4)
        self.clock.now += 0.15
        self.recorder.hold(self.clock.now)
        self.pass_time(2)
        self.recorder.release(self.clock.now)
        self.pass_time(2)
        _, replies = self.finish()
        self.assertSounds(replies, VOICE_RATE, [(1, 1.15), (3.15, 3.4)])

    def test_a_held_reply_that_is_then_cut_stops_where_the_hold_began(self):
        self.pass_time(1)
        self.reply(0, 0.4)
        self.clock.now += 0.15
        self.recorder.hold(self.clock.now)
        self.clock.now += 0.1
        self.recorder.cut(self.clock.now - 0.1)
        self.pass_time(2)
        _, replies = self.finish()
        self.assertSounds(replies, VOICE_RATE, [(1, 1.15)])

    def test_the_end_of_the_call_takes_back_what_was_not_played_yet(self):
        self.pass_time(1)
        self.reply(0, 0.4)
        self.clock.now += 0.2
        _, replies = self.finish()
        self.assertSounds(replies, VOICE_RATE, [(1, 1.2)])
        self.assertEqual(len(replies), 1.2 * VOICE_RATE)

    def test_what_was_said_while_paused_is_left_out_even_if_it_comes_after(self):
        self.speak(1)
        paused = []
        for _ in range(100):
            self.clock.now += FRAME
            self.number += 1
            paused.append(self.number)
        self.recorder.resumed()
        for number in paused[-20:]:
            self.arrive(number, 2000)
        self.speak(4)
        mic, _ = self.finish()
        self.assertFalse((mic == 2000).any())
        self.assertSounds(mic, MIC_RATE, [(0, 1), (3, 7)])

    def test_a_quick_pause_keeps_what_was_said_before_it(self):
        self.speak(1)
        self.clock.now += 0.5
        self.number += 25
        self.recorder.resumed()
        self.speak(1)
        mic, _ = self.finish()
        self.assertSounds(mic, MIC_RATE, [(0, 1), (1.5, 2.5)])

    def test_the_folder_and_files_are_private_and_each_call_gets_its_own(self):
        self.speak(1)
        self.finish()
        again = recording.CallRecorder(recording.CallFiles(self.folder), AtOnce(), self.clock)
        again.finish().result()
        calls = glob.glob(os.path.join(self.folder, "*"))
        self.assertEqual(len(calls), 2)
        for folder in (self.folder, *calls):
            self.assertEqual(mode(folder), 0o700)
        for path in glob.glob(os.path.join(self.folder, "*", "*")):
            self.assertEqual(mode(path), 0o600)

    def test_the_files_play_after_every_write_without_an_end(self):
        for second in range(1, 17):
            self.speak(1)
            self.recorder.save()
            mic, _ = self.files()
            self.assertEqual(len(mic), second * MIC_RATE)
        self.assertGreater(np.count_nonzero(mic), 3 * MIC_RATE)

    def test_a_write_cut_short_leaves_files_that_still_play(self):
        self.speak(5)
        self.recorder.save()
        before = len(self.files()[0])
        self.speak(5)
        with mock.patch.object(recording.CallFiles, "_set_length", side_effect=KeyboardInterrupt):  # killed before the header
            with self.assertRaises(KeyboardInterrupt):
                self.recorder.save()
        self.assertEqual(len(self.files()[0]), before)

    def test_a_failed_write_ends_the_saving_and_keeps_what_came_before(self):
        self.speak(15)
        self.recorder.save()
        before = len(self.files()[0])
        self.speak(5)
        real = os.pwrite

        def full(fd, data, position):
            if position > recording.HEADER_BYTES:
                raise OSError(errno.ENOSPC, "No space left on device")
            return real(fd, data, position)

        with mock.patch.object(os, "pwrite", full):
            self.recorder.save()
        with self.assertRaises(OSError) as failed:
            self.recorder.save()
        self.assertEqual(recording.why(failed.exception), "No space left on device")
        self.assertEqual(len(self.files()[0]), before)
        self.assertEqual(self.recorder.files.fds, [])

    def test_a_write_that_failed_is_not_hidden_by_the_end_of_the_call(self):
        self.speak(15)
        with mock.patch.object(os, "pwrite", side_effect=OSError(errno.EIO, "Input/output error")):
            self.recorder.save()
        last = self.recorder.finish()
        with self.assertLogs("walkie.recording", "INFO") as logs:
            recording._log_finish(last)
        self.assertIn("couldn't save the end of the call: Input/output error", "".join(logs.output))

    def slow_network(self, lateness):
        """A minute in which every packet is its own value, and comes this late, in order. The packets that went missing,
        and how far the others are from where they were said."""
        saved = start = self.clock.now
        for number in range(1, 3000):
            said = number * FRAME
            came = max(start + said + lateness(said), self.clock.now)
            while saved + 1 <= came:
                saved += 1
                self.clock.now = saved
                self.recorder.save()
            self.clock.now = came
            self.recorder.mic(number, np.full(MIC_FRAME, number, dtype=np.int16))
        self.clock.now = start + 70
        mic, _ = self.finish()
        numbers, places = np.unique(mic, return_index=True)
        numbers, places = numbers[1:], places[1:]  # without the silence
        return 2999 - len(numbers), abs(places / MIC_RATE - (numbers - 1) * FRAME).max()

    def test_a_network_that_is_slow_for_seconds_costs_no_speech(self):
        for name, lateness in (
                ("half a second more for 8 s", lambda said: 0.54 if 20 <= said < 28 else 0.04),
                ("two seconds more for 10 s", lambda said: 2.04 if 20 <= said < 30 else 0.04),
                ("8 s of nothing, then twice real time", lambda said: max(0.04, 8 - (said - 20) / 2) if said >= 20 else 0.04)):
            with self.subTest(name):
                self.setUp()
                missing, error = self.slow_network(lateness)
                self.assertEqual(missing, 0)
                self.assertLess(error, 0.1)

    def test_saving_stops_before_the_disk_is_full(self):
        self.speak(5)
        self.recorder.save()
        self.speak(1)
        nearly_full = mock.Mock(f_bavail=recording.MIN_FREE_BYTES // 4096 - 1, f_frsize=4096)
        with mock.patch.object(os, "statvfs", return_value=nearly_full):
            self.recorder.save()
        with self.assertRaises(recording.SavingError):
            self.recorder.save()
        self.assertEqual(len(self.files()[0]), 5 * MIC_RATE)

    def test_a_disk_that_hangs_cannot_fill_the_memory(self):
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            hang = threading.Event()
            pool.submit(hang.wait)
            self.recorder.pool = pool
            try:
                with self.assertRaises(recording.SavingError):
                    for _ in range(600):
                        self.speak(1)
                        self.recorder.save()
                self.assertLess(self.recorder.ready_bytes, recording.MAX_WAITING_BYTES + 200000)
            finally:
                hang.set()

    def test_an_hour_stays_aligned_whatever_the_phones_clock_and_the_network_do(self):
        """The phone's clock runs 100 parts in a million fast, as a cheap one can. Packets come up to 80 ms late,
        some never come, and the connection drops for 6 s every ten minutes. A click every 10 s, on each side."""
        chance = random.Random(1)
        start = self.clock.now
        said, played = [], []
        phone_frame = FRAME / 1.0001
        silence = np.zeros(MIC_FRAME, dtype=np.int16)
        click, reply_click = silence.copy(), np.zeros(OPUS_FRAME, dtype=np.int16)
        click[MIC_FRAME // 2] = reply_click[0] = 1000  # 10 ms into its packet
        due, free, saves = start, start, start
        for i in range(int(3600 / phone_frame)):
            captured = start + i * phone_frame
            came = captured + phone_frame + chance.uniform(0, 0.08)
            if captured % 600 > 594:
                came = captured - captured % 600 + 600.05
            free = max(free, came)  # they come in order
            while saves + 1 <= free:
                saves += 1
                self.clock.now = saves
                self.recorder.save()
            self.clock.now = free
            if i % 500 == 0:
                said.append(captured - start + FRAME / 2)
                played.append(free - start)
                self.recorder.reply(free, reply_click)
            elif chance.random() < 0.01:
                continue  # lost
            self.recorder.mic(i + 1, click if i % 500 == 0 else silence)
        self.clock.now = max(self.clock.now, start + 3600)
        mic, replies = self.finish()
        self.assertAlmostEqual(len(mic) / MIC_RATE, 3600, delta=0.1)
        heard = np.flatnonzero(mic) / MIC_RATE
        self.assertEqual(len(heard), len(said))
        mic_errors = heard - said
        reply_errors = np.flatnonzero(replies) / VOICE_RATE - played
        if os.environ.get("WALKIE_SHOW_NUMBERS"):
            print("mic error ms: %.1f to %.1f, first minute %.1f, last %.1f; replies: %.3f" % (
                mic_errors.min() * 1000, mic_errors.max() * 1000, mic_errors[:6].mean() * 1000,
                mic_errors[-6:].mean() * 1000, abs(reply_errors).max() * 1000), file=sys.stderr)
        self.assertLess(abs(mic_errors).max(), 0.06)
        self.assertLess(abs(reply_errors).max(), 0.001)


class ToneSpeech:
    """Every word is WORD_SECONDS of sound, so a track shows what played."""

    WORD_SECONDS = 0.06

    def transcribe(self, audio):
        return "what you said"

    def synthesize(self, text, voice, speed=1.0, gap=0.0):
        return np.full(round(len(text.split()) * self.WORD_SECONDS * VOICE_RATE), 1000, dtype=np.int16)


class TextEncoder:
    def encode(self, samples):
        return [b"reply:%d" % i for i in range(len(samples) // OPUS_FRAME)]


class SavedCallTest(unittest.IsolatedAsyncioTestCase):
    """The conversation with saving, in real time, as the phone and the owner drive it."""

    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = folder.name
        self.number = 0
        self.said = []
        self.start_gateway()

    def start_gateway(self):
        self.conversation = Conversation(ToneSpeech(), lambda w: bool(w.any()), FakeDecoder, TextEncoder(),
                                         pause_file=os.path.join(self.state, "paused"),
                                         saving=recording.Saving(self.state))
        self.phone = self.conversation.phone = FakePhone()
        self.conversation.modlink = FakeLink()
        real = self.conversation.say
        self.conversation.say = lambda text, *args, **kwargs: (self.said.append(text), real(text, *args, **kwargs))
        self.conversation.start()

    async def asyncTearDown(self):
        self.conversation.stop()
        await asyncio.sleep(0)

    def call(self, session="7"):
        self.phone.run_id = self.phone.approved_run = "run-1"
        self.conversation.phone_approved({"session": session, "modNonce": "n", "nonce": "n", "run": "run-1", "sig": "s"})

    def hang_up(self):
        self.conversation.phone_message({"t": "release"})
        self.conversation.saving.last.result(5)

    def calls(self):
        return sorted(glob.glob(os.path.join(self.state, "calls", "*")))

    def tracks(self):
        (folder,) = self.calls()
        mic, replies = (read(os.path.join(folder, name))[1] for name in ("mic.wav", "replies.wav"))
        self.assertEqual(len(mic) * 3, len(replies) * 2)
        return mic, replies

    async def hear(self, packet, seconds):
        for _ in range(int(seconds / FRAME)):
            self.number += 1
            self.conversation.mic_packet(packet[:MIC_FRAME * 2], self.number)
            await asyncio.sleep(FRAME)

    def hold(self):
        self.conversation.last_mic = self.conversation.clock()  # a hold with no mic ends by itself
        self.conversation.phone_message({"t": "hold", "id": 1})

    async def by_then(self, done, seconds=8):
        for _ in range(int(seconds / 0.02)):
            if done():
                return
            await asyncio.sleep(0.02)
        self.fail("it never happened")

    async def notices_played(self):
        await self.by_then(lambda: not self.conversation._reply_pending())

    async def test_nothing_is_saved_or_said_until_it_is_turned_on(self):
        self.call()
        await self.hear(VOICE, 0.3)
        self.conversation.phone_message({"t": "release"})
        self.assertIsNone(self.conversation.saving.last)
        self.assertEqual(os.listdir(self.state), [])
        self.assertNotIn(SAVING, self.said)

    async def test_the_setting_is_read_as_each_call_starts_and_outlasts_the_gateway(self):
        self.call()
        recording.turn(self.state, True)
        self.conversation._take_grant({"session": "8"})  # a switch is the same call
        self.assertIsNone(self.conversation.recorder)
        self.hang_up_unsaved()
        self.call()
        self.assertIsNotNone(self.conversation.recorder)
        recording.turn(self.state, False)
        self.assertIsNotNone(self.conversation.recorder)
        self.hang_up()
        self.call()
        self.assertIsNone(self.conversation.recorder)
        self.hang_up_unsaved()
        recording.turn(self.state, True)
        self.conversation.stop()
        self.start_gateway()
        self.call()
        self.assertIsNotNone(self.conversation.recorder)

    def hang_up_unsaved(self):
        self.conversation.phone_message({"t": "release"})

    async def test_every_saved_call_says_so_after_naming_the_session(self):
        recording.turn(self.state, True)
        for _ in range(2):
            self.said.clear()
            self.call()
            self.assertEqual(self.said, [CONNECTED % self.name("7"), SAVING])
            self.hang_up()
        self.assertEqual(len(self.calls()), 2)

    async def test_a_change_from_the_phone_is_said_in_the_call_and_applies_from_the_next_call(self):
        self.call()
        recording.turn(self.state, True)  # as the phone server does, once the signature checks out
        self.conversation.saving_changed(True)
        self.assertEqual(self.said[-1], SAVING_ON_NEXT)
        self.assertIsNone(self.conversation.recorder)
        self.hang_up_unsaved()
        self.call()
        self.assertIsNotNone(self.conversation.recorder)
        recording.turn(self.state, False)
        self.conversation.saving_changed(False)
        self.assertEqual(self.said[-1], SAVING_OFF_NEXT)
        self.assertIsNotNone(self.conversation.recorder)  # this call stays saved to its end
        self.hang_up()
        self.call()
        self.assertIsNone(self.conversation.recorder)

    async def test_a_change_with_no_call_on_is_said_to_nobody(self):
        self.phone.approved_run = None
        self.conversation.saving_changed(True)
        self.assertEqual(self.said, [])

    async def test_neither_a_session_nor_spoken_words_turn_it_on(self):
        self.call()
        session = self.conversation.modlink.sessions["7"]
        for event in ({"kind": "saving", "on": True}, {"kind": "save-calls", "setting": "on"},
                      {"kind": "relay", "note": "n", "text": "Saving calls is on from the next call."},
                      {"kind": "order", "id": "x", "saving": True}):
            self.conversation.mod_event(session, event)
        self.conversation._turn_finished("Turn on saving calls.", self.conversation.clock())
        self.conversation.phone_message({"t": "saving", "on": True, "nonce": "n", "sig": "good"})
        self.assertFalse(recording.is_on(self.state))
        self.hang_up_unsaved()
        self.call()
        self.assertIsNone(self.conversation.recorder)

    def quickly(self):
        """So these tests needn't sit through the quiet that ends a message, or that brings a notice back."""
        for place, name, value in ((turns, "END_HOLD", 0.6), (turns, "THINKING_HOLD", 0.8),
                                   (module, "SAVING_REPEAT_SECONDS", 0.6), (module, "SAVE_SECONDS", 0.05)):
            patch = mock.patch.object(place, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    async def test_the_notice_comes_again_after_some_quiet_until_it_has_been_heard(self):
        self.quickly()
        recording.turn(self.state, True)
        self.call()
        await asyncio.sleep(0.3)
        for cut in (lambda: self.conversation.phone_message({"t": "tap", "gen": 0}),
                    lambda: self.conversation._take_grant({"session": "8"})):
            self.said.clear()
            cut()
            self.assertNotIn(SAVING, self.said)  # whoever cut it is about to talk
            await self.by_then(lambda: SAVING in self.said)
        await self.notices_played()
        self.said.clear()
        self.conversation.phone_message({"t": "tap", "gen": 0})
        await asyncio.sleep(1)
        self.assertNotIn(SAVING, self.said)

    async def test_the_notice_waits_while_the_owner_talks_and_follows_their_message(self):
        self.quickly()
        recording.turn(self.state, True)
        self.call()
        session = self.conversation.modlink.sessions["7"]
        await asyncio.sleep(0.4)
        self.conversation.phone_message({"t": "tap", "gen": 0})
        self.said.clear()
        await self.hear(QUIET, 0.2)
        await self.hear(VOICE, 1.2)
        self.assertEqual(self.said, [])
        await self.hear(QUIET, 1.2)
        (order,) = [order for order in session.orders if "submit" in order]
        self.assertNotIn("unheard", order)
        self.assertEqual(self.said, [SAVING])
        await self.notices_played()
        self.assertGreater(len(self.phone.speech), 0)

    async def test_a_message_over_the_notice_is_not_marked_unheard(self):
        self.quickly()
        recording.turn(self.state, True)
        self.conversation.owner_level = -100.0
        self.call()
        session = self.conversation.modlink.sessions["7"]
        await self.by_then(self.conversation._sounding)
        await self.hear(VOICE, 0.1)
        self.hold()
        await self.hear(VOICE, 1.2)
        await self.hear(QUIET, 1.2)
        (order,) = [order for order in session.orders if "submit" in order]
        self.assertNotIn("unheard", order)
        self.assertEqual(self.said[-1], SAVING)

    async def test_a_second_cut_after_the_notice_would_have_ended_still_brings_it_back(self):
        self.quickly()
        recording.turn(self.state, True)
        self.call()
        await self.by_then(lambda: self.conversation.saving_notice_ends < float("inf"))
        self.said.clear()
        self.conversation.phone_message({"t": "tap", "gen": 0})
        await asyncio.sleep(0.5)
        self.conversation.phone_message({"t": "tap", "gen": 0})
        await self.by_then(lambda: self.said)
        self.assertEqual(self.said, [SAVING])

    async def test_the_notice_follows_the_next_message_even_when_the_quiet_wait_is_long(self):
        for place, name, value in ((turns, "END_HOLD", 0.6), (turns, "THINKING_HOLD", 0.8),
                                   (module, "SAVING_REPEAT_SECONDS", 30), (module, "SAVE_SECONDS", 0.05)):
            patch = mock.patch.object(place, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        recording.turn(self.state, True)
        self.call()
        await asyncio.sleep(0.3)
        self.conversation.phone_message({"t": "tap", "gen": 0})
        self.said.clear()
        await self.hear(VOICE, 1.2)
        await self.hear(QUIET, 1.2)
        self.assertEqual(self.said, [SAVING])

    async def test_a_call_that_ends_with_a_repeat_planned_says_nothing_more_about_saving(self):
        self.quickly()
        recording.turn(self.state, True)
        self.call()
        await asyncio.sleep(0.2)
        self.conversation.phone_message({"t": "tap", "gen": 0})
        self.assertIsNotNone(self.conversation.saving_repeat_at)
        self.said.clear()
        self.hang_up()
        await asyncio.sleep(1)
        self.assertEqual(self.said, [])

    async def test_the_stopped_notice_is_made_before_a_sentence_still_waiting(self):
        recording.turn(self.state, True)
        self.call()
        gate, started = threading.Event(), threading.Event()
        speech = self.conversation.speech

        def blocked(text, voice, speed=1.0, gap=0.0):
            if text == "waiting reply":
                started.set()
                gate.wait(5)
            return ToneSpeech.synthesize(speech, text, voice, speed, gap)

        self.conversation.speech.synthesize = blocked
        self.conversation.say("waiting reply")
        await self.by_then(started.is_set)
        self.conversation.say("second sentence")
        self.conversation._stop_saving(recording.SavingError("the disk is nearly full"))
        try:
            self.assertEqual([unit[0] for unit in self.conversation.say_queue], [SAVING_STOPPED, "second sentence"])
        finally:
            gate.set()

    async def test_the_notice_comes_again_if_the_owner_talked_over_it(self):
        recording.turn(self.state, True)
        self.call()
        await self.by_then(lambda: self.conversation.saving_notice_ends < float("inf"))
        self.hold()
        await asyncio.sleep(0.6)  # by now it would have ended
        self.said.clear()
        self.quickly()
        self.conversation._talked_over("what you said", self.conversation.hold)
        await self.by_then(lambda: SAVING in self.said)

    async def test_a_switch_stays_one_saved_call(self):
        recording.turn(self.state, True)
        self.call()
        recorder = self.conversation.recorder
        self.conversation.phone_message({"t": "switch", "id": "8"})
        nonce = [c for c in self.phone.controls if c["t"] == "confirm"][-1]["nonce"]
        self.conversation.phone_message({"t": "confirmed", "nonce": nonce, "sig": "good"})
        self.assertEqual(self.conversation.chosen, "8")
        self.assertIs(self.conversation.recorder, recorder)

    async def test_the_replies_track_holds_what_played_and_nothing_a_hold_and_a_tap_took_back(self):
        recording.turn(self.state, True)
        self.call()
        start = self.conversation.recorder.start
        await self.notices_played()
        self.conversation.say("word " * 20, None, DEFAULT_VOICE)
        await self.by_then(lambda: self.conversation.reply_heard)
        began = self.conversation.clock()
        await asyncio.sleep(0.4)
        self.hold()
        held = self.conversation.hold.at
        await asyncio.sleep(0.3)
        self.conversation.phone_message({"t": "tap", "gen": 0})
        await asyncio.sleep(0.2)
        self.hang_up()
        _, replies = self.tracks()
        *notices, reply = [(a / VOICE_RATE, b / VOICE_RATE) for a, b in sounding(replies)]
        self.assertAlmostEqual(sum(b - a for a, b in notices), ToneSpeech.WORD_SECONDS * sum(
            len(words.split()) for words in (CONNECTED % self.name("7"), SAVING)), delta=0.001)
        self.assertAlmostEqual(reply[0], began - start, delta=0.1)
        self.assertAlmostEqual(reply[1], held - start, delta=0.001)

    def name(self, instance):
        return self.conversation.modlink.sessions[instance].name or "the session"

    async def test_a_reply_released_from_a_hold_plays_whole_in_the_track(self):
        recording.turn(self.state, True)
        self.call()
        await self.notices_played()
        self.conversation.say("word " * 10, None, DEFAULT_VOICE)
        await self.by_then(lambda: self.conversation.reply_heard)
        await asyncio.sleep(0.2)
        self.hold()
        held = self.conversation.hold.at
        await asyncio.sleep(0.3)
        self.conversation._release_hold()
        released = self.conversation.clock()
        await self.notices_played()
        start = self.conversation.recorder.start
        self.hang_up()
        before, after = [(a / VOICE_RATE + start, b / VOICE_RATE + start) for a, b in sounding(self.tracks()[1])][-2:]
        self.assertAlmostEqual(before[1], held, delta=0.001)
        self.assertAlmostEqual(after[0], released, delta=0.01)
        self.assertAlmostEqual(before[1] - before[0] + after[1] - after[0], 10 * ToneSpeech.WORD_SECONDS, delta=0.001)

    async def test_the_mic_track_is_silent_while_paused(self):
        recording.turn(self.state, True)
        self.call()
        await self.hear(VOICE, 0.3)
        self.conversation._set_paused(True)
        paused = self.conversation.clock() - self.conversation.recorder.start
        await self.hear(VOICE, 0.6)
        resumed = self.conversation.clock() - self.conversation.recorder.start
        self.conversation._set_paused(False)
        await self.hear(VOICE, 0.3)
        self.hang_up()
        mic, _ = self.tracks()
        self.assertTrue(mic[:int(paused * MIC_RATE)].any())
        self.assertFalse(mic[int((paused + 0.06) * MIC_RATE):int(resumed * MIC_RATE)].any())
        self.assertTrue(mic[int(resumed * MIC_RATE):].any())

    def told(self):
        """What the phone last heard about this call's saving, which decides whether it keeps a copy: (on, paused)."""
        said = [m for m in self.phone.controls if m["t"] == "call-saved"]
        return (said[-1]["on"], said[-1]["paused"]) if said else None

    async def test_the_phone_is_told_whether_this_call_is_saved_as_it_connects(self):
        self.conversation.phone_connected()
        self.assertEqual(self.told(), (False, False))
        self.hang_up_unsaved()
        self.phone.controls.clear()
        recording.turn(self.state, True)
        self.call()
        self.conversation.phone_connected()
        self.assertEqual(self.told(), (True, False))

    async def test_a_change_of_the_setting_tells_the_phone_nothing_new_about_the_call_that_is_on(self):
        self.call()
        recording.turn(self.state, True)
        self.conversation.saving_changed(True)
        self.conversation.phone_connected()
        self.assertEqual(self.told(), (False, False))

    async def test_a_phone_with_no_call_or_a_gateway_that_cannot_save_says_nothing_of_a_saved_call(self):
        recording.turn(self.state, True)
        self.phone.approved_run = None
        self.conversation.phone_connected()
        self.assertIsNone(self.told())
        self.conversation.saving = None
        self.call()
        self.conversation.phone_connected()
        self.assertIsNone(self.told())

    async def test_the_phone_is_told_of_a_pause_and_told_again_when_it_comes_back(self):
        recording.turn(self.state, True)
        self.call()
        self.conversation.phone_connected()
        self.conversation._set_paused(True)
        self.assertEqual(self.told(), (True, True))
        self.phone.controls.clear()  # as if it was lost with the connection
        self.conversation.phone_connected()
        self.assertEqual(self.told(), (True, True))
        self.conversation._set_paused(False)
        self.assertEqual(self.told(), (True, False))

    async def test_the_phone_is_told_when_the_saving_ends_before_the_run_does(self):
        recording.turn(self.state, True)
        self.call()
        self.conversation.phone_connected()
        self.conversation._turn_finished("Hang up.", self.conversation.clock())
        self.assertEqual(self.told(), (False, False))
        self.call()
        self.conversation.phone_connected()
        self.assertEqual(self.told(), (True, False))
        with self.assertLogs("walkie.conversation", "WARNING"):
            self.conversation._stop_saving(recording.SavingError("the disk is nearly full"))
        self.assertEqual(self.told(), (False, False))
        self.conversation.phone_connected()
        self.assertEqual(self.told(), (False, False))

    async def test_a_call_that_starts_paused_saves_nothing_from_the_mic(self):
        recording.turn(self.state, True)
        self.conversation.paused = True
        self.call()
        await self.hear(VOICE, 0.3)
        self.hang_up()
        self.assertFalse(self.tracks()[0].any())

    async def test_every_way_a_call_ends_finishes_its_files(self):
        recording.turn(self.state, True)
        conversation = self.conversation

        def idle():
            conversation.active_at = conversation.clock() - module.IDLE_SECONDS - 1
            conversation._check_run()

        def lost():
            conversation.lost_at = conversation.clock() - module.PHONE_LOST_SECONDS - 1
            self.phone.connected = False
            conversation._check_run()
            self.phone.connected = True

        ends = {
            "hang up": lambda: conversation._turn_finished("Hang up.", conversation.clock()),
            "idle": idle,
            "lost": lost,
            "gone": lambda: conversation.mod_event(conversation.modlink.sessions["7"], {"kind": "bye"}),
        }
        for number, (name, end) in enumerate(ends.items(), 1):
            with self.subTest(name):
                self.call()
                await self.hear(VOICE, 0.2)
                conversation.detector.reset()
                conversation._cut_speech()  # what's waiting to play counts as something said
                conversation.saving.last = None
                end()
                self.assertFalse(self.phone.approved)
                self.assertIsNone(conversation.recorder)
                conversation.saving.last.result(5)
                self.assertEqual(len(self.calls()), number)
                self.assertTrue(read(os.path.join(self.calls()[-1], "mic.wav"))[1].any())

    async def test_a_nearly_full_disk_stops_the_saving_and_the_next_call_can_be_saved(self):
        self.quickly()
        recording.turn(self.state, True)
        nearly_full = mock.Mock(f_bavail=0, f_frsize=4096)
        with mock.patch.object(os, "statvfs", return_value=nearly_full), \
                self.assertLogs("walkie.conversation", "WARNING") as logs:
            self.call()
            await self.by_then(lambda: SAVING_STOPPED in self.said)
        self.assertIn("the disk is nearly full", logs.output[0])
        self.assertTrue(self.phone.approved)
        self.assertFalse(any(task.done() for task in self.conversation.tasks))
        self.hang_up_unsaved()
        self.call()
        await self.by_then(self.calls)
        self.assertIsNotNone(self.conversation.recorder)

    async def test_saving_that_stopped_is_said_ahead_of_a_reply_and_after_the_notice_playing(self):
        recording.turn(self.state, True)
        self.call()
        await self.notices_played()
        for _ in range(3):
            self.conversation.say("word " * 40, None, DEFAULT_VOICE)
        await self.by_then(lambda: len(self.conversation.frames) > 200)
        self.conversation.last_mic = self.conversation.clock()
        self.conversation.detector.talking = True  # nothing plays while the owner talks, so the order stands still
        # A notice that names a session has no name in the frames, and mustn't be cut in two either.
        named = [(b"named", None, False, [], None, None, None)] * 5
        self.conversation.frames.extendleft(named)
        self.conversation._stop_saving(recording.SavingError("a test"))
        await self.by_then(lambda: any(frame[5] is SAVING_STOPPED for frame in self.conversation.frames))
        waiting = list(dict.fromkeys((frame[2], frame[5]) for frame in self.conversation.frames))
        self.assertEqual(waiting, [(False, None), (False, SAVING_STOPPED), (True, None)])
        self.conversation.detector.reset()

    async def test_saving_that_stops_at_once_never_says_it_is_on(self):
        recording.turn(self.state, True)
        self.call()
        self.conversation._stop_saving(recording.SavingError("a test"))
        await self.notices_played()
        self.assertEqual(self.conversation.saving_notice, SAVING_STOPPED)
        starts = sum(1 for control in self.phone.controls if control["t"] == "notice")
        self.assertEqual(starts, 2)  # the session's name, and that saving stopped

    async def test_a_write_error_stops_the_saving_says_so_and_the_call_carries_on(self):
        recording.turn(self.state, True)
        with mock.patch.object(module, "SAVE_SECONDS", 0.05):
            self.call()
            await self.by_then(lambda: self.conversation.recorder.files.frames)  # the files are there, and hold something
            with mock.patch.object(os, "pwrite", side_effect=OSError(
                    errno.EIO, "Input/output error", os.path.join(self.state, "calls", "mic.wav"))), \
                    self.assertLogs("walkie.conversation", "WARNING") as logs:
                await self.by_then(lambda: self.conversation.recorder is None)
            self.assertIn(SAVING_STOPPED, self.said)
            self.assertIn("Input/output error", logs.output[0])
            self.assertNotIn(self.state, "".join(logs.output))
        await self.hear(VOICE, 0.2)
        self.assertTrue(self.phone.approved)
        sent = len(self.phone.speech)
        await self.hear(QUIET, 0.5)
        self.conversation.detector.reset()
        await self.by_then(lambda: len(self.phone.speech) > sent)
        self.tracks()

    async def test_a_folder_that_cannot_be_used_stops_the_saving_and_not_the_call(self):
        recording.turn(self.state, True)
        os.symlink(self.state, os.path.join(self.state, "calls"))
        with mock.patch.object(module, "SAVE_SECONDS", 0.05), self.assertLogs("walkie.conversation", "WARNING") as logs:
            self.call()
            await self.by_then(lambda: SAVING_STOPPED in self.said)
        self.assertIn("isn't a folder of your own", logs.output[0])
        self.assertNotIn(self.state, logs.output[0])
        self.assertTrue(self.phone.approved)
        self.assertIsNone(self.conversation.recorder)

    async def test_too_much_speech_waiting_stops_the_saving(self):
        recording.turn(self.state, True)
        with mock.patch.object(module, "SAVED_AHEAD_FRAMES", 40):
            self.call()
            for _ in range(5):
                self.conversation.say("one two three four five", None, DEFAULT_VOICE)
            await self.by_then(lambda: SAVING_STOPPED in self.said)
        self.assertTrue(self.phone.approved)

    async def test_stopping_the_gateway_or_a_new_run_finishes_the_files(self):
        recording.turn(self.state, True)
        self.call()
        await self.hear(VOICE, 0.3)
        self.conversation.phone_new_run()
        self.assertIsNone(self.conversation.recorder)
        self.call()
        await self.hear(VOICE, 0.3)
        self.conversation.stop()
        self.assertEqual(len(self.calls()), 2)
        for folder in self.calls():
            self.assertTrue(read(os.path.join(folder, "mic.wav"))[1].any())

    async def test_the_log_never_names_the_folder_or_the_words(self):
        recording.turn(self.state, True)
        with self.assertLogs("walkie", "INFO") as logs:
            self.call()
            await self.hear(VOICE, 0.2)
            self.hang_up()
            await asyncio.sleep(0.05)
        written = "\n".join(logs.output)
        self.assertIn("notice saving", written)
        for private in (self.state, SAVING, "the session"):
            self.assertNotIn(private, written)


class CommandTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = os.path.join(folder.name, "state")

    def run_command(self, *argv, terminal=True):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err), mock.patch.object(sys, "stdin", mock.Mock(isatty=lambda: terminal)):
            code = commands.main(["save-calls", *argv, "--state", self.state])
        return code, out.getvalue() + err.getvalue()

    def test_it_is_off_until_turned_on_and_shows_which(self):
        self.assertIn("is off", self.run_command()[1])
        self.assertFalse(os.path.exists(self.state))
        self.assertIn("is on", self.run_command("on")[1])
        self.assertIn(os.path.join(self.state, "calls"), self.run_command()[1])
        self.assertTrue(recording.is_on(self.state))
        self.assertEqual(mode(self.state), 0o700)
        self.assertEqual(mode(recording.setting_file(self.state)), 0o600)
        self.assertIn("is off", self.run_command("off")[1])
        self.assertIn("is off", self.run_command("off")[1])
        self.assertFalse(recording.is_on(self.state))

    def test_turning_it_on_takes_a_terminal_and_turning_it_off_does_not(self):
        code, out = self.run_command("on", terminal=False)
        self.assertEqual(code, 1)
        self.assertIn("only in a terminal", out)
        self.assertFalse(recording.is_on(self.state))
        self.run_command("on")
        self.assertEqual(self.run_command("off", terminal=False)[0], 0)
        self.assertFalse(recording.is_on(self.state))

    def test_turning_it_off_keeps_the_calls_already_saved(self):
        self.run_command("on")
        saved = os.path.join(self.state, "calls", "one")
        os.makedirs(saved)
        self.assertIn("still in", self.run_command("off")[1])
        self.assertTrue(os.path.isdir(saved))


if __name__ == "__main__":
    unittest.main()
