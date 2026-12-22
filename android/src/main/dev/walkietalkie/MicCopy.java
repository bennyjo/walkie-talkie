package dev.walkietalkie;

import java.io.IOException;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.TimeUnit;

/**
 * One call's full-quality copy of the mic, kept on this phone for a video, because what goes to the Mac is
 * compressed. The Mac decides: a copy is kept only once the paired gateway says that it's saving this call, and
 * only until it says it isn't. Until it has said so, nothing is kept.
 *
 * The copy holds only sound the call could send. Everything else is silence of the same length: while listening
 * is paused, on a route the mic choice forbids, on a mic without full quality, under the phone's own notices, and
 * once the connection has been gone for so long that the gateway has ended the call. So the file keeps the call's
 * timeline, from when the gateway said that the call is saved. There's no file until there's a sound to keep.
 * It counts samples while one mic runs, and goes by the clock where sound went missing, as when the
 * mic is opened again.
 *
 * The capture thread only puts sound in a queue. A thread of its own writes it, and whatever goes wrong there
 * ends the copy, never the call. Plain Java, so android/build.sh --test runs it.
 */
final class MicCopy {
    static final int RATE = MicFiles.RATE;
    static final long CALL_LOST_MS = 120_000;    // the gateway's PHONE_LOST_SECONDS: by then it has ended the call
    static final int MAX_WAITING = 500;          // 10 s of pieces: storage slower than this ends the copy
    private static final int PER_MS = RATE / 1000;
    private static final int CHECK_FRAMES = 50;  // how far behind the clock the file is, is the least over a second
    private static final long MISSING = 100 * PER_MS;  // more than this went missing: less is a late read, or two clocks drifting
    private static final long NEVER = Long.MIN_VALUE;

    private static final class Piece {
        final short[] samples; // or null, for silence
        final long silence;
        Piece(short[] samples, long silence) {
            this.samples = samples;
            this.silence = silence;
        }
    }

    private final MicFiles files;
    private final ArrayBlockingQueue<Piece> waiting = new ArrayBlockingQueue<>(MAX_WAITING);
    private boolean saved;          // the gateway has said that it saves this call
    private volatile boolean over;  // no more sound is taken, for the rest of the call
    private boolean paused = true;
    private long lostSince = NEVER;
    private String problem;
    private long began;             // when the gateway said so, which is where the file's timeline starts
    private long beganAt;           // the same moment as a date and time, for the file's name
    private boolean writing;        // there's been a sound to keep, so there's a file
    private long placed;            // samples handed to the writer
    private boolean reopened;
    private boolean measured;
    private long behind;            // how far the file is behind the clock while nothing is missing
    private long least = Long.MAX_VALUE;
    private int seen;

    MicCopy(MicFiles files) {
        this.files = files;
    }

    /**
     * Whether a mic gives full quality, rather than Android stretching less to 48 kHz: the stream it's read from
     * runs at 48 kHz or more, and so can the device. Bluetooth mics never do, whatever Android says. deviceRates
     * is empty when the device doesn't say.
     */
    static boolean fullQuality(int device, int streamRate, int[] deviceRates) {
        if (!MicChoice.contains(MicChoice.USB_MICS, device) && !MicChoice.contains(MicChoice.PHONE_MICS, device)) return false;
        boolean able = deviceRates.length == 0;
        for (int rate : deviceRates) able |= rate >= RATE;
        return able && streamRate >= RATE;
    }

    /**
     * The gateway's word on this call. True when a copy starts now, so the mic must be opened at full quality. The
     * first word decides whether there's one, and a later no ends it.
     */
    synchronized boolean heard(boolean on, boolean paused, long now) {
        this.paused = paused;
        if (!on) over = true;
        if (over || saved) return false;
        saved = true;
        began = now;
        beganAt = System.currentTimeMillis();
        return true;
    }

    /** Whether the mic should be opened for a copy. */
    synchronized boolean wanted() {
        return saved && !over;
    }

    /** Whether a file is being written now. */
    synchronized boolean keeping() {
        return writing && !over;
    }

    /** Why the copy stopped, or never started, as whole sentences, or null. */
    synchronized String problem() {
        return problem;
    }

    synchronized void link(boolean connected, long now) {
        if (connected) lostSince = NEVER;
        else if (lostSince == NEVER) lostSince = now;
    }

    /** The mic was opened, for the first time or again. */
    synchronized void micOpened() {
        reopened = true;
    }

    /** From the capture thread, each frame just heard. allowed says whether the call may send it. Never waits. */
    synchronized void frame(short[] samples, int count, boolean allowed, long now) {
        if (!saved || over) return;
        boolean keep = allowed && !paused && (lostSince == NEVER || now - lostSince < CALL_LOST_MS);
        if (!writing) {
            if (!keep) return;
            writing = true;
            reopened = true; // so what came before is silence
            Thread writer = new Thread(this::write, "walkie-copy");
            writer.setDaemon(true);
            writer.start();
        }
        fillGap((now - began) * PER_MS - placed - count);
        if (keep) {
            short[] own = new short[count];
            System.arraycopy(samples, 0, own, 0, count);
            add(new Piece(own, 0), count);
        } else {
            add(new Piece(null, count), count);
        }
    }

    /** The mic can't be opened at full quality, or gives nothing that way. */
    synchronized void refused() {
        stop(!writing
                ? "This phone won't open the mic at full quality, so it keeps no copy of this call. The call carries on."
                : "The copy of your mic on this phone stopped, because the mic gave no sound. The call carries on.");
    }

    /** The call is over, or can't send any more. What waits is still written. */
    synchronized void finish() {
        over = true;
    }

    private synchronized void stop(String why) {
        if (over) return;
        over = true;
        problem = why;
    }

    /** Silence for what never came. A late read catches up within the second, and lost sound doesn't. */
    private void fillGap(long now) {
        if (reopened) {
            reopened = false;
            measured = false;
            if (now > 0) {
                add(new Piece(null, now), now);
                now = 0;
            }
            least = Long.MAX_VALUE;
            seen = 0;
        }
        least = Math.min(least, now);
        if (++seen < CHECK_FRAMES) return;
        long missing = least - behind;
        if (measured && missing > MISSING) add(new Piece(null, missing), missing);
        else behind = least;
        measured = true;
        least = Long.MAX_VALUE;
        seen = 0;
    }

    private void add(Piece piece, long samples) {
        if (over) return;
        if (waiting.offer(piece)) placed += samples;
        else stop("The copy of your mic on this phone stopped, because its storage is too slow. The call carries on.");
    }

    private void write() {
        try (MicFiles.Track track = files.create(beganAt)) {
            while (true) {
                boolean last = over; // read first: nothing is added after it's set
                Piece piece = waiting.poll(last ? 0 : 200, TimeUnit.MILLISECONDS);
                if (piece == null && last) return;
                if (piece == null) continue;
                if (piece.samples != null) track.add(piece.samples);
                else track.silence(piece.silence);
            }
        } catch (MicFiles.NoSpace e) {
            stop("The copy of your mic on this phone stopped, because the phone is nearly full. The call carries on.");
        } catch (IOException | RuntimeException e) {
            stop("The copy of your mic on this phone stopped, because it couldn't be written. The call carries on.");
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }
}
