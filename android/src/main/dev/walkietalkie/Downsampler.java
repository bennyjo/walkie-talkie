package dev.walkietalkie;

/**
 * 48 kHz to 16 kHz, for a call whose mic is opened at full quality: a low-pass, then every third sample.
 * Without the low-pass, what's above 8 kHz would fold down into the voice. It keeps up to about 6.9 kHz whole,
 * and what would fold is at least 60 dB down. It delays the sound by 2.5 ms.
 *
 * Plain Java, so android/build.sh --test runs it. Used from one thread.
 */
final class Downsampler {
    private static final int TAPS = 241;
    private static final double CUTOFF = 7450.0 / 48000;
    private static final double[] FILTER = filter();

    private double[] line = new double[TAPS - 1]; // the last samples, then the ones just fed
    private int skip;                             // how many of the next samples to pass before one is due

    /** Returns how many samples it wrote to out, which needs room for a third of count, rounded up. */
    int feed(short[] in, int count, short[] out) {
        if (line.length < TAPS - 1 + count) {
            double[] longer = new double[TAPS - 1 + count];
            System.arraycopy(line, 0, longer, 0, TAPS - 1);
            line = longer;
        }
        for (int i = 0; i < count; i++) line[TAPS - 1 + i] = in[i];
        int made = 0;
        int at = skip;
        for (; at < count; at += 3) {
            double sum = 0;
            for (int i = 0; i < TAPS; i++) sum += FILTER[i] * line[at + i];
            out[made++] = (short) Math.max(-32768, Math.min(32767, Math.round(sum)));
        }
        skip = at - count;
        System.arraycopy(line, count, line, 0, TAPS - 1);
        return made;
    }

    /** A sinc under a Blackman window, with a gain of 1. */
    private static double[] filter() {
        double[] taps = new double[TAPS];
        double total = 0;
        for (int i = 0; i < TAPS; i++) {
            double x = 2 * Math.PI * CUTOFF * (i - (TAPS - 1) / 2.0);
            double turn = 2 * Math.PI * i / (TAPS - 1);
            taps[i] = (x == 0 ? 1 : Math.sin(x) / x) * (0.42 - 0.5 * Math.cos(turn) + 0.08 * Math.cos(2 * turn));
            total += taps[i];
        }
        for (int i = 0; i < TAPS; i++) taps[i] /= total;
        return taps;
    }
}
