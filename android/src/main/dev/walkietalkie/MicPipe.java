package dev.walkietalkie;

import android.content.Context;
import android.media.AudioDeviceInfo;
import android.media.AudioFormat;
import android.media.AudioRecord;
import android.media.AudioRecordingConfiguration;
import android.media.AudioRouting;
import android.media.MediaCodec;
import android.media.MediaFormat;
import android.media.MediaRecorder;
import android.os.Handler;
import android.os.SystemClock;
import android.util.Log;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;

/**
 * The chosen mic to Opus to the Mac. Sound goes out only while the route is the input the mic choice allows.
 * It captures both channels and keeps the louder: a USB receiver with one transmitter can leave the other
 * silent, and Android's mix down to mono would then halve the voice.
 *
 * With a copy to feed, the mic is opened at 48 kHz instead of 16. The copy gets that sound, and the call gets it
 * brought down to 16 kHz here. Without one, nothing about the capture changes.
 */
final class MicPipe {
    interface Listener {
        /** From the capture thread: a voice over the reply. */
        void onTalkOver();

        /** From the capture thread, every frame: whether someone is speaking into the mic. */
        void onSpeaking(boolean speaking);
    }

    private static final String TAG = "walkie";
    private static final int RATE = 16000;
    private static final int FRAME_SAMPLES = RATE / 50; // 20 ms
    private static final int BIT_RATE = 24000;
    private static final long CODEC_WAIT_US = 10000;
    private static final int ZERO_FRAMES = 50;          // a second of exact zeros: Android mutes the mic
    private static final long STALLED_MS = 2000;

    private final Context context;
    private final GatewayLink link;
    private final SpeakerPipe speaker;
    private final Listener listener;
    private final TalkGate gate;
    private final MicCopy copy;                 // or null, for a call with no copy on this phone
    private volatile boolean fullQuality;       // the route really gives what the copy is for
    private volatile long lastHeard;
    private volatile double level = -120;
    private volatile double floor;
    private volatile double leak = -120;
    private volatile double learnedLeak = -120;
    private volatile int channels;
    private volatile boolean running;
    private volatile boolean open;
    private volatile boolean talkOver = true;
    private volatile boolean allZeros;
    private volatile AudioRecord record;
    private Thread thread;

    /**
     * The gate starts from startLeak, the leak the last call on this mic ended with, or less than -100 for none.
     * copy is null unless this call keeps one.
     */
    MicPipe(Context context, GatewayLink link, SpeakerPipe speaker, Listener listener, double startLeak, MicCopy copy) {
        this.copy = copy;
        this.gate = new TalkGate(TalkGate.startingLeak(startLeak));
        this.context = context;
        this.link = link;
        this.speaker = speaker;
        this.listener = listener;
    }

    /**
     * With call true, the mic is a call's: the headphones' own, which call mode routes. Otherwise it's
     * VOICE_RECOGNITION from the preferred input. VOICE_COMMUNICATION belongs with call mode, which drops
     * Bluetooth headphones to call quality, so only the headphones' mic uses it.
     */
    void start(boolean call, AudioDeviceInfo input) {
        running = true;
        boolean opened = false;
        if (copy != null) {
            try {
                open(call, input, MicCopy.RATE);
                opened = record.getRecordingState() == AudioRecord.RECORDSTATE_RECORDING;
                if (!opened) closeRecord();
            } catch (SecurityException | UnsupportedOperationException | IllegalStateException e) {
                Log.i(TAG, "the mic won't open at full quality: " + e.getClass().getSimpleName());
            }
            if (!opened) copy.refused(); // the call opens it as it always has
        }
        if (!opened) {
            try {
                open(call, input, RATE);
            } catch (SecurityException | UnsupportedOperationException | IllegalStateException e) {
                if (!Variant.TEST) throw e;
                Log.i(TAG, "no audio input in this test: " + e);
            }
        }
        boolean full = opened;
        lastHeard = SystemClock.elapsedRealtime();
        thread = new Thread(() -> run(full), "walkie-mic");
        thread.setPriority(Thread.MAX_PRIORITY);
        thread.start();
    }

    private void open(boolean call, AudioDeviceInfo input, int rate) {
        AudioRecord r = new AudioRecord.Builder()
                .setAudioSource(call ? MediaRecorder.AudioSource.VOICE_COMMUNICATION
                        : MediaRecorder.AudioSource.VOICE_RECOGNITION)
                .setAudioFormat(new AudioFormat.Builder().setSampleRate(rate)
                        .setChannelMask(AudioFormat.CHANNEL_IN_STEREO)
                        .setEncoding(AudioFormat.ENCODING_PCM_16BIT).build())
                .setBufferSizeInBytes(2 * rate)
                .setPrivacySensitive(true)
                .build();
        try {
            r.setPreferredDevice(input);
            r.startRecording();
        } catch (SecurityException | IllegalStateException e) {
            r.release();
            throw e;
        }
        record = r;
    }

    private void closeRecord() {
        AudioRecord r = record;
        record = null;
        if (r != null) r.release();
    }

    void stop() {
        running = false;
        if (thread != null) {
            try {
                thread.join(2000);
            } catch (InterruptedException ignored) {
                Thread.currentThread().interrupt();
            }
        }
        AudioRecord r = record;
        record = null;
        if (r != null) {
            r.stop();
            r.release();
        }
    }

    void watchRoute(AudioRouting.OnRoutingChangedListener watcher, Handler handler) {
        AudioRecord r = record;
        if (r != null) r.addOnRoutingChangedListener(watcher, handler);
    }

    void prefer(AudioDeviceInfo input) {
        AudioRecord r = record;
        if (r != null) r.setPreferredDevice(input);
    }

    /** Off while the route isn't the chosen mic, so a phone in a pocket can't send a mic you didn't choose. */
    void setOpen(boolean open) {
        this.open = open;
    }

    /** Off while replies play on the phone's speaker, next to the mic, where a reply would be heard as a voice. */
    void setTalkOver(boolean talkOver) {
        this.talkOver = talkOver;
    }

    int routedType() {
        AudioRecord r = record;
        AudioDeviceInfo d = r == null ? null : r.getRoutedDevice();
        return d == null ? -1 : d.getType();
    }

    boolean silenced() {
        AudioRecord r = record;
        AudioRecordingConfiguration c = r == null ? null : r.getActiveRecordingConfiguration();
        return c != null && c.isClientSilenced();
    }

    boolean allZeros() {
        return allZeros;
    }

    /** Nothing has come from the mic for a while. */
    boolean stalled() {
        return SystemClock.elapsedRealtime() - lastHeard > STALLED_MS;
    }

    /** Whether the route gives full quality now. The copy gets silence while it doesn't. */
    boolean checkQuality() {
        AudioRecord r = record;
        AudioRecordingConfiguration c = r == null ? null : r.getActiveRecordingConfiguration();
        AudioDeviceInfo d = r == null ? null : r.getRoutedDevice();
        return fullQuality = c != null && d != null
                && MicCopy.fullQuality(d.getType(), c.getFormat().getSampleRate(), d.getSampleRates());
    }

    /** The gateway heard speech during a hold that may have been the earbuds. */
    void wasLeak() {
        gate.wasLeak();
    }

    /** For the screen: the loudest in the speech band since the last call, in dB under full scale. */
    double takeLevel() {
        double loudest = level;
        level = -120;
        return loudest;
    }

    double floor() {
        return floor;
    }

    double leak() {
        return leak;
    }

    double learnedLeak() {
        return learnedLeak;
    }

    /** Which channels carry sound: 1 left, 2 right, 3 both. */
    int channels() {
        return channels;
    }

    private void run(boolean full) {
        MediaCodec encoder = null;
        try {
            MediaFormat format = MediaFormat.createAudioFormat(MediaFormat.MIMETYPE_AUDIO_OPUS, RATE, 1);
            format.setInteger(MediaFormat.KEY_BIT_RATE, BIT_RATE);
            encoder = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_AUDIO_OPUS);
            encoder.configure(format, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE);
            encoder.start();
            capture(encoder, full);
        } catch (IOException | IllegalStateException e) {
            Log.e(TAG, "the microphone stopped: " + e.getClass().getSimpleName());
        } finally {
            listener.onSpeaking(false);
            if (encoder != null) {
                encoder.stop();
                encoder.release();
            }
        }
    }

    private int louderChannel(short[] both, int count, short[] out) {
        long left = 0;
        long right = 0;
        for (int i = 0; i + 1 < count; i += 2) {
            left += both[i] * both[i];
            right += both[i + 1] * both[i + 1];
        }
        channels = (left > 0 ? 1 : 0) | (right > 0 ? 2 : 0);
        int from = right > left ? 1 : 0;
        int frames = count / 2;
        for (int i = 0; i < frames; i++) out[i] = both[2 * i + from];
        return frames;
    }

    private void capture(MediaCodec encoder, boolean full) {
        int frame = full ? MicCopy.RATE / 50 : FRAME_SAMPLES;
        short[] both = new short[2 * frame];
        short[] heard = new short[frame];
        Downsampler down = full ? new Downsampler() : null;
        short[] samples = full ? new short[FRAME_SAMPLES] : heard;
        if (full) copy.micOpened();
        byte[] packet = new byte[4096];
        MediaCodec.BufferInfo info = new MediaCodec.BufferInfo();
        long written = 0;
        int zeroFrames = 0;
        while (running) {
            int gotBoth = Variant.readMic(context, record, both);
            if (gotBoth <= 0) {
                listener.onSpeaking(false);
                link.skipMic();
                SystemClock.sleep(20);
                continue;
            }
            lastHeard = SystemClock.elapsedRealtime();
            int gotHeard = louderChannel(both, gotBoth, heard);
            int got = full ? down.feed(heard, gotHeard, samples) : gotHeard;
            boolean any = false;
            for (int i = 0; i < got && !any; i++) any = samples[i] != 0;
            zeroFrames = any ? 0 : zeroFrames + 1;
            allZeros = zeroFrames >= ZERO_FRAMES;

            // With talk-over off, on the phone's speaker, the mic hears the reply far louder than any lesson
            // could teach the gate, so while a reply sounds nothing here counts, as at the gateway.
            // The phone's own tones and notices go out as silence, and count for nothing here.
            boolean own = speaker.own().silence(samples, got, SystemClock.elapsedRealtime());
            if (full) copy.frame(heard, gotHeard, open && fullQuality && !own, SystemClock.elapsedRealtime());
            boolean sounding = speaker.sounding();
            boolean deaf = own || (!talkOver && sounding);
            if (!deaf && gate.feed(samples, got, sounding) && open) listener.onTalkOver();
            listener.onSpeaking(open && !deaf && gate.speaking());
            level = Math.max(level, gate.level());
            floor = gate.floor();
            leak = gate.leak();
            learnedLeak = gate.learnedLeak();

            int input = encoder.dequeueInputBuffer(CODEC_WAIT_US);
            if (input >= 0) {
                ByteBuffer buffer = encoder.getInputBuffer(input);
                buffer.clear();
                buffer.order(ByteOrder.LITTLE_ENDIAN).asShortBuffer().put(samples, 0, got);
                encoder.queueInputBuffer(input, 0, got * 2, written * 1000000 / RATE, 0);
                written += got;
            } else {
                link.skipMic();
            }
            int output;
            while ((output = encoder.dequeueOutputBuffer(info, 0)) != MediaCodec.INFO_TRY_AGAIN_LATER) {
                if (output < 0) continue; // format or buffers changed
                boolean config = (info.flags & MediaCodec.BUFFER_FLAG_CODEC_CONFIG) != 0;
                if (!config && info.size > 0) {
                    if (open && info.size <= packet.length) {
                        ByteBuffer buffer = encoder.getOutputBuffer(output);
                        buffer.position(info.offset);
                        buffer.get(packet, 0, info.size);
                        link.sendMic(packet, info.size);
                    } else {
                        link.skipMic();
                    }
                }
                encoder.releaseOutputBuffer(output, false);
            }
        }
    }
}
