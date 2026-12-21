"""Saving a call on the Mac, when the owner has turned it on: the mic and the replies, as two WAV files.

Both files start at the same moment and have the same length, so they line up in an editor. Every piece
of sound is written at its own place on the gateway's clock, and what nobody wrote is silence.

A reply's place is when it was due to play. It stays in memory until then, so a cut or a hold can still
take it back.

The mic's place comes from the phone's numbering, which counts every 20 ms, sent or not. How far the
phone's count is behind the gateway's clock is the smallest delay of the packets that came in the next
MIC_WAIT_SECONDS, because a late packet says nothing about when it was heard. So a burst after a dropped
connection goes where it was said, and the two clocks' slow drift is taken out as it builds up.

The event loop only sorts sound in memory. One worker does everything that touches the disk, and any
error there ends the saving, never the call.
"""
import collections
import concurrent.futures
import logging
import os
import struct
import time

import numpy as np

from . import security
from .speech import OPUS_FRAME, VOICE_RATE
from .turns import RATE as MIC_RATE

log = logging.getLogger("walkie.recording")

FRAME_SECONDS = 0.02
MIC_FRAME = MIC_RATE // 50
MIC, REPLIES = 0, 1
TRACKS = (("mic.wav", MIC_RATE, MIC_FRAME), ("replies.wav", VOICE_RATE, OPUS_FRAME))
# How long a mic packet waits for later ones to show how late it was: longer than the 10 s the phone keeps to resend.
# A network that stays slow for longer than this looks like a clock that moved, and costs speech when it recovers.
MIC_WAIT_SECONDS = 12.0
MIC_ERROR_SECONDS = 0.05    # the mic's place moves only when it's off by more than this, because each move can click
MAX_WAITING_BYTES = 5 << 20     # about a minute of both tracks: a disk slower than this ends the saving
MIN_FREE_BYTES = 10 ** 9    # saving stops while the disk still has this much free
STOP_WAIT_SECONDS = 5       # how long a stopping gateway waits here for the last write. Python still waits for the worker at exit
HEADER_BYTES = 44


class SavingError(Exception):
    """Why saving stopped, in words fit for the log."""


def setting_file(state_dir):
    return os.path.join(state_dir, "save-calls")


def calls_dir(state_dir):
    return os.path.join(state_dir, "calls")


def is_on(state_dir):
    return os.path.exists(setting_file(state_dir))


def turn(state_dir, on):
    if on:
        os.close(os.open(setting_file(security.private_dir(state_dir)), os.O_WRONLY | os.O_CREAT, 0o600))
    elif is_on(state_dir):
        os.remove(setting_file(state_dir))


def wav_header(rate, data_bytes):
    return struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + data_bytes, b"WAVE", b"fmt ", 16, 1, 1, rate, rate * 2, 2, 16,
                       b"data", data_bytes)


class CallFiles:
    """One call's folder and its two files. Only the worker uses it."""

    def __init__(self, folder):
        self.folder = folder        # where each call gets its own
        self.fds = []
        self.frames = 0             # how long both files are
        self.error = None           # what ended the saving, for every write after it

    def write(self, pieces, frames, last=False):
        """Each piece is (track, first sample, samples). Then both files are this many frames long."""
        if self.error:
            raise self.error
        try:
            space = os.statvfs(security.private_dir(self.folder))
            if space.f_bavail * space.f_frsize < MIN_FREE_BYTES:
                raise SavingError("the disk is nearly full")
            if not self.fds:
                self._create()
            for track, position, samples in pieces:
                self._write_at(self.fds[track], samples.astype("<i2").tobytes(), HEADER_BYTES + position * 2)
            self._set_length(frames)
        except Exception as e:
            self.error = e
            try:
                self._set_length(self.frames)   # what was saved before stays playable, at one length
            except OSError:
                pass
            self.close()
            raise
        if last:
            self.close()

    def close(self):
        for fd in self.fds:
            os.close(fd)
        self.fds = []

    def _create(self):
        name = path = os.path.join(self.folder, time.strftime("%Y-%m-%d-%H%M%S"))
        for number in range(2, 100):
            try:
                os.mkdir(path, 0o700)
                break
            except FileExistsError:
                path = "%s-%d" % (name, number)
        for track, _, _ in TRACKS:
            self.fds.append(os.open(os.path.join(path, track), os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600))
        self._set_length(0)

    def _set_length(self, frames):
        """The sound is in the file before the header counts it, so a gateway killed at any point leaves a file that plays."""
        sizes = [frames * samples * 2 for _, _, samples in TRACKS]
        if len(self.fds) < len(TRACKS):
            return
        for fd, size in zip(self.fds, sizes):
            os.ftruncate(fd, HEADER_BYTES + size)   # what nobody wrote reads as silence
        for fd, size, (_, rate, _) in zip(self.fds, sizes, TRACKS):
            self._write_at(fd, wav_header(rate, size), 0)
        self.frames = frames

    @staticmethod
    def _write_at(fd, data, position):
        while data:
            written = os.pwrite(fd, data, position)
            data, position = data[written:], position + written


class CallRecorder:
    """One call's sound, on the event loop. Times are the gateway's clock."""

    def __init__(self, files, pool, clock):
        self.files, self.pool, self.clock = files, pool, clock
        self.start = clock()
        self.mic_packets = []       # (number, when it came, samples, when listening last started)
        self.mic_offset = None      # the sample where the phone's count of 0 falls
        self.listening_from = self.start
        self.replies = collections.deque()  # (when it's due, samples): sent, and not yet known to have played
        self.held = None            # (when the hold began, what it keeps back)
        self.ready = []             # what the worker gets next
        self.ready_bytes = 0
        self.writing = None         # the worker's last write

    def mic(self, number, samples):
        """Never called while paused."""
        self.mic_packets.append((number, self.clock(), samples, self.listening_from))

    def resumed(self):
        """Listening starts again. What's still on its way from before this moment was said while paused."""
        self.listening_from = self.clock()

    def reply(self, due, samples):
        self.replies.append((due, samples))

    def hold(self, at):
        """The phone went quiet. What was due from then on waits for release or cut."""
        self.held = (at, self._take_from(at))

    def release(self, at):
        if self.held:
            began, waiting = self.held
            self.held = None
            self.replies.extend((due + at - began, samples) for due, samples in waiting)

    def cut(self, at):
        """Nothing due from then on was heard, and neither was what a hold kept back."""
        self.held = None
        self._take_from(at)

    def save(self):
        """Hands the worker what's certain by now. Raises what stopped the saving."""
        if self.writing and self.writing.done() and self.writing.exception():
            raise self.writing.exception()
        frames = self._frames()
        self._place_mic(self.clock() - MIC_WAIT_SECONDS)
        self._place_replies(frames)
        if self.writing is None or self.writing.done():
            self._write(frames)
        elif self.ready_bytes > MAX_WAITING_BYTES:
            raise SavingError("the disk is too slow")

    def finish(self):
        """The call is over. Returns the last write."""
        frames = self._frames()
        self.cut(self.start + frames * FRAME_SECONDS)
        self._place_mic(self.clock())
        self._place_replies(frames + 1)
        self._write(frames, last=True)
        return self.writing

    def abandon(self):
        """Saving stopped early. The worker closes the files once it's free."""
        self.pool.submit(self.files.close)

    def _frames(self):
        return int((self.clock() - self.start) / FRAME_SECONDS + 1e-6)

    def _write(self, frames, last=False):
        self.writing = self.pool.submit(self.files.write, self.ready, frames, last)
        self.ready, self.ready_bytes = [], 0

    def _add(self, track, position, samples):
        if samples.any():   # silence needs no writing
            self.ready.append((track, position, samples))
            self.ready_bytes += samples.nbytes

    def _take_from(self, at):
        """Removes what was due from that moment on, and returns it."""
        before, after = collections.deque(), []
        for due, samples in self.replies:
            split = min(max(round((at - due) * VOICE_RATE), 0), len(samples))
            if split:
                before.append((due, samples[:split]))
            if split < len(samples):
                after.append((due + split / VOICE_RATE, samples[split:]))
        self.replies = before
        return after

    def _place_replies(self, frames):
        end = frames * OPUS_FRAME
        while self.replies:
            due, samples = self.replies[0]
            position = round((due - self.start) * VOICE_RATE)
            if position + len(samples) > end:
                return
            self.replies.popleft()
            self._add(REPLIES, position, samples)

    def _place_mic(self, until):
        """Places the packets that came by then. The ones after them show how late each was."""
        if not self.mic_packets:
            return
        offsets = [came - number * FRAME_SECONDS for number, came, _, _ in self.mic_packets]
        smallest = np.minimum.accumulate(offsets[::-1])[::-1]
        placed = 0
        for (number, came, samples, listening_from), offset in zip(self.mic_packets, smallest):
            if came > until:
                break
            placed += 1
            offset = round((offset - self.start) * MIC_RATE)
            if self.mic_offset is None or abs(offset - self.mic_offset) > MIC_ERROR_SECONDS * MIC_RATE:
                self.mic_offset = offset
            position = self.mic_offset + (number - 1) * MIC_FRAME
            early = max(0, round((listening_from - self.start) * MIC_RATE) - position)  # from before listening started
            self._add(MIC, position + early, samples[early:])
        del self.mic_packets[:placed]


class Saving:
    """The owner's setting, read as each call starts, and the one worker that writes."""

    def __init__(self, state_dir, clock=time.monotonic):
        self.state_dir, self.clock = state_dir, clock
        self.pool = concurrent.futures.ThreadPoolExecutor(1, thread_name_prefix="saving")
        self.last = None

    def is_on(self):
        return is_on(self.state_dir)

    def turn(self, on):
        turn(self.state_dir, on)

    def start_call(self):
        """A recorder for this call, or None while the setting is off."""
        if not is_on(self.state_dir):
            return None
        return CallRecorder(CallFiles(calls_dir(self.state_dir)), self.pool, self.clock)

    def finish_call(self, recorder):
        self.last = recorder.finish()
        self.last.add_done_callback(_log_finish)

    def stop(self):
        """The gateway is stopping, so the last write gets a moment."""
        if self.last:
            concurrent.futures.wait([self.last], timeout=STOP_WAIT_SECONDS)
        self.pool.shutdown(wait=False)


def why(error):
    """What stopped the saving, for the log: never a path."""
    if isinstance(error, security.SecurityError):
        return "the calls folder isn't a folder of your own"
    return str(error) if isinstance(error, SavingError) else getattr(error, "strerror", None) or type(error).__name__


def _log_finish(write):
    if write.exception():
        log.warning("couldn't save the end of the call: %s", why(write.exception()))
    else:
        log.info("the call is over, and so is its saving")
