package dev.walkietalkie;

import java.util.Arrays;

/** Plain Java, with no Android and no test library: android/build.sh --test runs it. */
public final class DownsamplerTest {
    private static final int FRAME = 960; // 20 ms at 48 kHz

    private static int checks;

    public static void main(String[] args) {
        speechPassesUnchanged();
        whatWouldFoldIsGone();
        everyFrameGivesATwentyMillisecondFrame();
        oddReadsLoseNothing();
        theDelayIsUnderThreeMilliseconds();
        silenceStaysExactlySilent();
        fullScaleDoesNotWrap();
        System.out.println("DownsamplerTest: " + checks + " checks passed");
    }

    private static void speechPassesUnchanged() {
        for (int hertz : new int[] {100, 1000, 3000, 5000, 6500}) {
            double gain = level(down(tone(hertz, 10000, 48000), FRAME)) / level(tone(hertz, 10000, 48000));
            check(Math.abs(20 * Math.log10(gain)) < 0.1, hertz + " Hz keeps its level: " + gain);
        }
    }

    private static void whatWouldFoldIsGone() {
        for (int hertz : new int[] {8200, 9000, 11000, 15000, 15900, 20000, 23000}) {
            double gain = level(down(tone(hertz, 20000, 48000), FRAME)) / level(tone(hertz, 20000, 48000));
            check(20 * Math.log10(gain + 1e-9) < -60, hertz + " Hz doesn't fold into the voice: " + gain);
        }
    }

    private static void everyFrameGivesATwentyMillisecondFrame() {
        Downsampler down = new Downsampler();
        for (int i = 0; i < 10; i++) check(down.feed(new short[FRAME], FRAME, new short[320]) == 320, "320 samples out");
    }

    private static void oddReadsLoseNothing() {
        short[] in = tone(700, 8000, 9600);
        short[] whole = down(in, FRAME);
        check(whole.length == 3200, "a third as many samples");
        for (int size : new int[] {1, 2, 3, 100, 317, 959}) {
            check(Arrays.equals(whole, down(in, size)), "the same sound from reads of " + size);
        }
    }

    private static void theDelayIsUnderThreeMilliseconds() {
        short[] in = new short[4800];
        in[2400] = 30000;
        short[] out = down(in, FRAME);
        int peak = 0;
        for (int i = 0; i < out.length; i++) if (Math.abs(out[i]) > Math.abs(out[peak])) peak = i;
        double ms = peak / 16.0 - 2400 / 48.0;
        check(ms >= 0 && ms < 3, "delayed by " + ms + " ms");
    }

    /** The app takes a second of exact zeros to mean that Android mutes the mic. */
    private static void silenceStaysExactlySilent() {
        Downsampler down = new Downsampler();
        down.feed(tone(500, 20000, FRAME), FRAME, new short[320]);
        down.feed(new short[FRAME], FRAME, new short[320]);
        short[] out = new short[320];
        down.feed(new short[FRAME], FRAME, out);
        for (short s : out) check(s == 0, "zeros in, zeros out");
    }

    private static void fullScaleDoesNotWrap() {
        short[] in = new short[4800];
        for (int i = 0; i < in.length; i++) in[i] = i / 48 % 2 == 0 ? Short.MAX_VALUE : Short.MIN_VALUE; // overshoots when filtered
        short[] out = down(in, FRAME);
        for (int i = 400; i < out.length; i++) {
            int phase = (i - 40) % 32; // 40 samples of delay, 16 for each half
            if (phase > 4 && phase < 12) check(out[i] > 25000, "still high at " + i + ": " + out[i]);
            if (phase > 20 && phase < 28) check(out[i] < -25000, "still low at " + i + ": " + out[i]);
        }
    }

    private static short[] down(short[] in, int size) {
        Downsampler down = new Downsampler();
        short[] out = new short[in.length / 3 + 1];
        int made = 0;
        for (int at = 0; at < in.length; at += size) {
            int count = Math.min(size, in.length - at);
            short[] some = new short[count / 3 + 1];
            int got = down.feed(Arrays.copyOfRange(in, at, at + count), count, some);
            System.arraycopy(some, 0, out, made, got);
            made += got;
        }
        return Arrays.copyOf(out, made);
    }

    private static short[] tone(double hertz, double amplitude, int samples) {
        short[] tone = new short[samples];
        for (int i = 0; i < samples; i++) tone[i] = (short) Math.round(amplitude * Math.sin(2 * Math.PI * hertz * i / 48000));
        return tone;
    }

    /** Leaves out the start, where the filter fills. */
    private static double level(short[] samples) {
        double total = 0;
        for (int i = samples.length / 4; i < samples.length; i++) total += (double) samples[i] * samples[i];
        return Math.sqrt(total / (samples.length - samples.length / 4));
    }

    private static void check(boolean ok, String what) {
        checks++;
        if (!ok) throw new AssertionError(what);
    }
}
