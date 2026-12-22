package dev.walkietalkie;

import java.io.Closeable;
import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.io.RandomAccessFile;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Date;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.function.LongSupplier;

/**
 * The full-quality copies of the mic, in one private folder: mono 16-bit WAV files at 48 kHz, each named by the
 * date and time it began. Nothing here deletes one unless the owner asks.
 *
 * A file's header counts only sound that's already in it, and is brought up to date every second, so a file
 * that a crash cut off still opens. Whatever the crash left after that is counted the next time the app lists
 * the files.
 *
 * Plain Java, so android/build.sh --test runs it.
 */
final class MicFiles {
    static final int RATE = 48000;
    static final int HEADER_BYTES = 44;
    static final long MIN_FREE_BYTES = 1_000_000_000L; // as on the Mac: a copy stops while the phone still has this much
    private static final String SUFFIX = "-mic.wav";
    private static final Set<File> OPEN = new HashSet<>(); // being written, so not to be listed or repaired
    private static volatile int changes;

    static final class NoSpace extends IOException {
        private static final long serialVersionUID = 1L;
        NoSpace() {
            super("the phone is nearly full");
        }
    }

    private final File folder;
    private final LongSupplier free;

    /** free says how many bytes the phone has left for this folder. */
    MicFiles(File folder, LongSupplier free) {
        this.folder = folder;
        this.free = free;
    }

    /** Goes up whenever the list may have changed. */
    static int changes() {
        return changes;
    }

    /** A new file, named by when its call began. It never replaces another, even one from the same second. */
    Track create(long began) throws IOException {
        if (free.getAsLong() < MIN_FREE_BYTES) throw new NoSpace();
        // Asked again after a failure: another call's copy may have made it in between.
        if (!folder.isDirectory() && !folder.mkdirs() && !folder.isDirectory()) throw new IOException("no folder");
        String name = new SimpleDateFormat("yyyy-MM-dd-HHmmss", Locale.ROOT).format(new Date(began));
        File file = new File(folder, name + SUFFIX);
        synchronized (OPEN) {
            for (int number = 2; !file.createNewFile(); number++) file = new File(folder, name + "-" + number + SUFFIX);
            OPEN.add(file);
        }
        try {
            return new Track(file);
        } catch (IOException e) {
            closed(file);
            throw e;
        }
    }

    /** The finished files, the newest first. One that a crash cut off is made whole first. */
    List<File> list() {
        List<File> files = new ArrayList<>();
        File[] found = folder.listFiles((dir, name) -> name.endsWith(SUFFIX));
        if (found == null) return files;
        Arrays.sort(found, (a, b) -> b.getName().compareTo(a.getName()));
        synchronized (OPEN) {
            for (File file : found) {
                if (OPEN.contains(file)) continue;
                try {
                    repair(file);
                } catch (IOException e) {
                    // It's still listed: it may open as it is, and the owner can delete it.
                }
                files.add(file);
            }
        }
        return files;
    }

    static boolean delete(File file) {
        boolean gone = file.delete();
        changes++;
        return gone;
    }

    /** How long the recording is. */
    static long seconds(File file) {
        return Math.max(0, file.length() - HEADER_BYTES) / (2 * RATE);
    }

    /** All of the file, or an exception. The file stays. */
    static void copy(File file, OutputStream to) throws IOException {
        byte[] some = new byte[1 << 16];
        long copied = 0;
        try (InputStream from = new FileInputStream(file)) {
            for (int got; (got = from.read(some)) > 0; copied += got) to.write(some, 0, got);
        }
        to.flush();
        if (copied != file.length()) throw new IOException("only part of it was copied");
    }

    private static void repair(File file) throws IOException {
        long sound = Math.max(0, file.length() - HEADER_BYTES) / 2 * 2;
        try (RandomAccessFile f = new RandomAccessFile(file, "rw")) {
            byte[] now = new byte[HEADER_BYTES];
            if (f.length() >= HEADER_BYTES) f.readFully(now);
            byte[] right = header(sound);
            if (Arrays.equals(now, right) && f.length() == HEADER_BYTES + sound) return;
            f.setLength(HEADER_BYTES + sound);
            f.seek(0);
            f.write(right);
        }
    }

    private static void closed(File file) {
        synchronized (OPEN) {
            OPEN.remove(file);
        }
        changes++;
    }

    private static byte[] header(long soundBytes) {
        return ByteBuffer.allocate(HEADER_BYTES).order(ByteOrder.LITTLE_ENDIAN)
                .putInt(0x46464952).putInt((int) (36 + soundBytes)).putInt(0x45564157)              // RIFF, WAVE
                .putInt(0x20746d66).putInt(16).putShort((short) 1).putShort((short) 1)              // "fmt ", PCM, mono
                .putInt(RATE).putInt(2 * RATE).putShort((short) 2).putShort((short) 16)
                .putInt(0x61746164).putInt((int) soundBytes).array();                               // "data"
    }

    /** One file being written, from one thread. It writes a second at a time. */
    final class Track implements Closeable {
        private final File file;
        private final RandomAccessFile out;
        private final ByteBuffer waiting = ByteBuffer.allocate(2 * RATE).order(ByteOrder.LITTLE_ENDIAN);
        private long sound;     // bytes of it in the file, and counted by its header
        private boolean failed;

        private Track(File file) throws IOException {
            this.file = file;
            out = new RandomAccessFile(file, "rw");
            out.write(header(0));
        }

        void add(short[] samples) throws IOException {
            for (short sample : samples) {
                if (!waiting.hasRemaining()) flush();
                waiting.putShort(sample);
            }
        }

        void silence(long samples) throws IOException {
            for (long i = 0; i < samples; i++) {
                if (!waiting.hasRemaining()) flush();
                waiting.putShort((short) 0);
            }
        }

        private void flush() throws IOException {
            if (waiting.position() == 0) return;
            failed = true; // until it's all in
            if (free.getAsLong() < MIN_FREE_BYTES) throw new NoSpace();
            out.seek(HEADER_BYTES + sound);
            out.write(waiting.array(), 0, waiting.position());
            out.seek(0);
            out.write(header(sound + waiting.position()));
            sound += waiting.position();
            waiting.clear();
            failed = false;
        }

        /** After a failed write, the file keeps what came before it. */
        @Override public void close() throws IOException {
            try {
                if (!failed) flush();
            } finally {
                try {
                    if (failed) {
                        out.setLength(HEADER_BYTES + sound);
                        out.seek(0);
                        out.write(header(sound));
                    }
                } finally {
                    try {
                        out.close();
                    } finally {
                        closed(file);
                    }
                }
            }
        }
    }
}
