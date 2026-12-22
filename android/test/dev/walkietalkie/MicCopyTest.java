package dev.walkietalkie;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.IOException;
import java.io.OutputStream;
import java.io.RandomAccessFile;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.function.LongSupplier;

/** Plain Java, with no Android and no test library: android/build.sh --test runs it. */
public final class MicCopyTest {
    private static final int FRAME = 960; // 20 ms at 48 kHz
    private static final long PLENTY = 50_000_000_000L;
    private static final short VOICE = 1234;

    private static final List<File> FOLDERS = new ArrayList<>();
    private static int checks;

    private File folder;
    private MicFiles files;
    private MicCopy copy;
    private long now = 5_000;

    public static void main(String[] args) throws Exception {
        nothingIsKeptUntilTheMacSaysSo();
        nothingIsKeptWithSavingOff();
        theFirstWordDecidesTheWholeCall();
        aLaterNoEndsTheCopy();
        whatTheCallMayNotSendIsSilence();
        whatIsSaidWhilePausedIsSilence();
        aCopyThatStartsPausedKeepsTheCallsTimeline();
        aReconnectMovesNothingAndLosesNothing();
        aCallThatTheMacHasEndedKeepsNothing();
        aMicSwitchLeavesSilenceWhereItWas();
        lostSoundLeavesSilence();
        lateReadsAndDriftingClocksMoveNothing();
        aFullPhoneStopsTheCopyAndKeepsWhatCameBefore();
        aFullPhoneAtTheStartKeepsNoFile();
        aFolderThatCannotBeMadeStopsOnlyTheCopy();
        slowStorageNeverHoldsUpTheMic();
        aRefusedMicSaysSo();
        aFileCutOffAnywhereOpens();
        aFilePlaysWhileItIsStillWritten();
        twoFilesInOneSecondAreTwoFiles();
        twoFirstFilesAtOnceBothGetTheFolder();
        savingAFileElsewhereCopiesAllOfItOrFails();
        onlyARealFullRateMicCounts();
        for (File made : FOLDERS) {
            File[] kept = new File(made, "copies").listFiles();
            if (kept != null) for (File file : kept) Files.delete(file.toPath());
            Files.deleteIfExists(new File(made, "copies").toPath());
            Files.delete(made.toPath());
        }
        System.out.println("MicCopyTest: " + checks + " checks passed");
    }

    private MicCopyTest(LongSupplier free) throws IOException {
        folder = Files.createTempDirectory("walkie-copy").toFile();
        FOLDERS.add(folder);
        files = new MicFiles(new File(folder, "copies"), free);
        copy = new MicCopy(files);
    }

    private static MicCopyTest started() throws IOException {
        MicCopyTest t = new MicCopyTest(() -> PLENTY);
        check(t.copy.heard(true, false, t.now), "a saved call starts a copy");
        t.copy.micOpened();
        return t;
    }

    private static void nothingIsKeptUntilTheMacSaysSo() throws Exception {
        MicCopyTest t = new MicCopyTest(() -> PLENTY);
        t.copy.micOpened();
        t.speak(1000, true);
        check(!t.copy.wanted() && !t.copy.keeping(), "with no word from the Mac, there's no copy");
        t.copy.finish();
        check(t.files.list().isEmpty() && !new File(t.folder, "copies").exists(), "and nothing on the phone");
    }

    private static void nothingIsKeptWithSavingOff() throws Exception {
        MicCopyTest t = new MicCopyTest(() -> PLENTY);
        check(!t.copy.heard(false, false, t.now), "a call that isn't saved starts no copy");
        t.speak(1000, true);
        check(!t.copy.wanted() && !t.copy.keeping() && t.copy.problem() == null, "and nothing is wrong");
        t.copy.finish();
        check(t.files.list().isEmpty(), "and nothing is kept");
    }

    private static void theFirstWordDecidesTheWholeCall() throws Exception {
        MicCopyTest t = new MicCopyTest(() -> PLENTY);
        t.copy.heard(false, false, t.now);
        check(!t.copy.heard(true, false, t.now) && !t.copy.wanted(), "a copy can't start later in the call");
        MicCopyTest again = started();
        check(!again.copy.heard(true, false, again.now), "hearing yes again, as after a reconnect, opens nothing again");
        check(again.copy.wanted(), "and the copy goes on");
    }

    private static void aLaterNoEndsTheCopy() throws Exception {
        MicCopyTest t = started();
        t.speak(500, true);
        t.copy.heard(false, false, t.now);
        t.speak(500, true);
        check(!t.copy.heard(true, false, t.now), "nor does it start again");
        t.speak(500, true);
        t.expect(500, new int[][] {{0, 500}});
    }

    private static void whatTheCallMayNotSendIsSilence() throws Exception {
        MicCopyTest t = started();
        t.speak(400, true);
        t.speak(600, false);
        t.speak(200, true);
        t.expect(1200, new int[][] {{0, 400}, {1000, 1200}});
    }

    private static void whatIsSaidWhilePausedIsSilence() throws Exception {
        MicCopyTest t = started();
        t.speak(400, true);
        t.copy.heard(true, true, t.now);
        t.speak(600, true);
        t.copy.heard(true, false, t.now);
        t.speak(200, true);
        t.expect(1200, new int[][] {{0, 400}, {1000, 1200}});
    }

    private static void aCopyThatStartsPausedKeepsTheCallsTimeline() throws Exception {
        MicCopyTest t = new MicCopyTest(() -> PLENTY);
        check(t.copy.heard(true, true, t.now), "a call that starts paused is saved too");
        t.copy.micOpened();
        t.speak(600, true);
        check(!t.copy.keeping(), "there's no file yet");
        t.copy.heard(true, false, t.now);
        t.speak(200, true);
        check(t.copy.keeping(), "now there is");
        t.expect(800, new int[][] {{600, 800}});
    }

    private static void aReconnectMovesNothingAndLosesNothing() throws Exception {
        MicCopyTest t = started();
        t.speak(1000, true);
        t.copy.link(false, t.now);
        t.speak(30_000, true);
        t.copy.link(true, t.now);
        t.copy.heard(true, false, t.now);
        t.speak(1000, true);
        t.expect(32_000, new int[][] {{0, 32_000}});
    }

    private static void aCallThatTheMacHasEndedKeepsNothing() throws Exception {
        MicCopyTest t = started();
        t.speak(1000, true);
        t.copy.link(false, t.now);
        t.copy.link(false, t.now + 60_000); // a try that failed isn't a new loss
        t.speak(MicCopy.CALL_LOST_MS + 5000, true);
        t.copy.link(true, t.now);
        t.speak(1000, true);
        int end = (int) MicCopy.CALL_LOST_MS + 7000;
        t.expect(end, new int[][] {{0, (int) MicCopy.CALL_LOST_MS + 980}, {end - 1000, end}});
    }

    private static void aMicSwitchLeavesSilenceWhereItWas() throws Exception {
        MicCopyTest t = started();
        t.now += 300; // the mic takes this long to open the first time
        t.speak(1500, true);
        t.now += 700;
        t.copy.micOpened();
        t.speak(3000, true);
        t.expect(5500, new int[][] {{300, 1800}, {2500, 5500}});
    }

    private static void lostSoundLeavesSilence() throws Exception {
        MicCopyTest t = started();
        t.speak(3000, true);
        t.now += 800;
        t.speak(3000, true);
        short[] sound = t.finish();
        check(sound.length == 6800 * 48, "the file is as long as the call: " + sound.length / 48);
        int silent = 0;
        for (short s : sound) if (s == 0) silent++;
        check(silent == 800 * 48, "with silence for what was lost: " + silent / 48);
        check(sound[sound.length - 1] == VOICE && sound[4900 * 48] == VOICE, "and the sound after it is in its place");
    }

    private static void lateReadsAndDriftingClocksMoveNothing() throws Exception {
        MicCopyTest t = started();
        int frames = 50 * 600;
        for (int i = 0; i < frames; i++) {
            t.now += 20;
            if (i % 1000 == 999) t.now++;                         // the mic's clock runs 50 parts in a million slow
            long late = i % 200 >= 100 && i % 200 < 120 ? 400 - 20 * (i % 200 - 100) : 0; // a read that comes 0.4 s late, then catches up
            t.copy.frame(voice(), FRAME, true, t.now + late);
            t.settle();
        }
        t.expect(600_000, new int[][] {{0, 600_000}});
    }

    private static void aFullPhoneStopsTheCopyAndKeepsWhatCameBefore() throws Exception {
        long[] free = {PLENTY};
        MicCopyTest t = new MicCopyTest(() -> free[0]);
        t.copy.heard(true, false, t.now);
        t.copy.micOpened();
        t.speak(3000, true);
        t.waitForLength(MicFiles.HEADER_BYTES + 2 * 48000 * 2);
        free[0] = MicFiles.MIN_FREE_BYTES - 1;
        t.speak(3000, true);
        t.waitForProblem();
        check(t.copy.problem().contains("nearly full"), "it says why: " + t.copy.problem());
        check(!t.copy.keeping() && !t.copy.wanted(), "the copy is over");
        t.speak(1000, true); // the call carries on
        short[] sound = t.finish();
        check(sound.length >= 2 * 48000 && sound.length <= 3 * 48000, "what came before is kept: " + sound.length);
        for (short s : sound) check(s == VOICE, "and it's all sound");
    }

    private static void aFullPhoneAtTheStartKeepsNoFile() throws Exception {
        MicCopyTest t = new MicCopyTest(() -> MicFiles.MIN_FREE_BYTES - 1);
        t.copy.heard(true, false, t.now);
        t.speak(100, true);
        t.waitForProblem();
        check(t.copy.problem().contains("nearly full"), "it says why");
        check(t.files.list().isEmpty(), "and leaves nothing");
    }

    private static void aFolderThatCannotBeMadeStopsOnlyTheCopy() throws Exception {
        MicCopyTest t = started();
        check(new File(t.folder, "copies").createNewFile(), "a file is in the folder's place");
        t.speak(100, true);
        t.waitForProblem();
        check(t.copy.problem().contains("couldn't be written"), "it says why: " + t.copy.problem());
        t.speak(100, true);
    }

    private static void slowStorageNeverHoldsUpTheMic() throws Exception {
        CountDownLatch stuck = new CountDownLatch(1);
        MicCopyTest t = new MicCopyTest(() -> {
            try {
                stuck.await();
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
            return PLENTY;
        });
        t.copy.heard(true, false, t.now);
        long began = System.nanoTime();
        for (int i = 0; i < MicCopy.MAX_WAITING + 10; i++) {
            t.now += 20;
            t.copy.frame(voice(), FRAME, true, t.now);
        }
        check(System.nanoTime() - began < 1_000_000_000L, "the mic never waited");
        check(t.copy.problem() != null && t.copy.problem().contains("too slow"), "it says why: " + t.copy.problem());
        stuck.countDown();
        check(t.finish().length == MicCopy.MAX_WAITING * FRAME, "what was waiting is still written");
    }

    private static void aRefusedMicSaysSo() throws Exception {
        MicCopyTest t = started();
        t.copy.refused();
        check(!t.copy.wanted(), "the mic is opened as it was before");
        check(t.copy.problem().contains("won't open the mic at full quality"), "it says why");
        t.speak(500, true);
        check(t.files.list().isEmpty(), "and nothing is kept");
    }

    private static void aFileCutOffAnywhereOpens() throws Exception {
        for (long length : new long[] {0, 10, 44, 45, 47, 5001, 100_043}) {
            MicCopyTest t = started();
            t.speak(2000, true);
            t.finish();
            File file = t.only();
            try (RandomAccessFile f = new RandomAccessFile(file, "rw")) {
                f.setLength(length);
            }
            long samples = Math.max(0, length - 44) / 2;
            check(t.files.list().size() == 1, "it's still listed, cut at " + length);
            check(sound(file).length == samples, "with all " + samples + " whole samples");
        }
        // Sound that reached the file after its header was last written counts too.
        MicCopyTest t = started();
        t.speak(1000, true);
        t.finish();
        try (RandomAccessFile f = new RandomAccessFile(t.only(), "rw")) {
            f.seek(f.length());
            f.write(new byte[500]);
        }
        t.files.list();
        check(sound(t.only()).length == 48000 + 250, "the sound past the header's count is in");
    }

    private static void aFilePlaysWhileItIsStillWritten() throws Exception {
        MicCopyTest t = started();
        t.speak(3500, true);
        t.waitForLength(MicFiles.HEADER_BYTES + 3 * 48000 * 2);
        Thread.sleep(50);
        File file = t.only();
        check(sound(file).length == 3 * 48000, "a crash now would leave a file that opens, with all but the last second");
        check(t.files.list().isEmpty(), "but it isn't listed until it's done");
        t.finish();
        check(t.files.list().size() == 1, "and then it is");
    }

    private static void twoFilesInOneSecondAreTwoFiles() throws Exception {
        MicCopyTest t = started();
        for (int i = 0; i < 3; i++) {
            t.copy = new MicCopy(t.files);
            t.copy.heard(true, false, t.now);
            t.speak(100 * (i + 1), true);
            t.copy.finish();
        }
        t.waitForFiles(3);
        long total = 0;
        for (File file : t.files.list()) {
            check(file.getName().matches("\\d{4}-\\d\\d-\\d\\d-\\d{6}(-\\d+)?-mic\\.wav"), "named by its time: " + file.getName());
            total += sound(file).length;
        }
        check(total == 600 * 48, "and none replaced another: " + total);
    }

    private static void twoFirstFilesAtOnceBothGetTheFolder() throws Exception {
        for (int i = 0; i < 300; i++) {
            MicCopyTest t = new MicCopyTest(() -> PLENTY);
            java.util.concurrent.CyclicBarrier together = new java.util.concurrent.CyclicBarrier(2);
            java.util.concurrent.atomic.AtomicReference<Exception> failed = new java.util.concurrent.atomic.AtomicReference<>();
            Runnable make = () -> {
                try {
                    together.await();
                    t.files.create(0).close();
                } catch (Exception e) {
                    failed.set(e);
                }
            };
            Thread other = new Thread(make);
            other.start();
            make.run();
            other.join();
            check(failed.get() == null && t.files.list().size() == 2, "both files are made: " + failed.get());
        }
    }

    private static void savingAFileElsewhereCopiesAllOfItOrFails() throws Exception {
        MicCopyTest t = started();
        t.speak(2000, true);
        t.finish();
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        MicFiles.copy(t.only(), out);
        check(Arrays.equals(out.toByteArray(), Files.readAllBytes(t.only().toPath())), "every byte is there");
        check(MicFiles.seconds(t.only()) == 2, "and it's two seconds long");
        boolean failed = false;
        try {
            MicFiles.copy(t.only(), new OutputStream() {
                @Override public void write(int b) throws IOException {
                    throw new IOException("full");
                }
            });
        } catch (IOException e) {
            failed = true;
        }
        check(failed && t.only().exists(), "a place that fails says so, and the phone's file stays");
        int before = MicFiles.changes();
        check(MicFiles.delete(t.only()) && t.files.list().isEmpty(), "a delete removes it");
        check(MicFiles.changes() != before, "and the list is read again");
    }

    private static void onlyARealFullRateMicCounts() {
        int[] any = {};
        check(MicCopy.fullQuality(MicChoice.USB_DEVICE, 48000, new int[] {44100, 48000}), "a USB mic at 48 kHz");
        check(MicCopy.fullQuality(MicChoice.BUILTIN_MIC, 48000, any), "the phone's mic at 48 kHz");
        check(MicCopy.fullQuality(MicChoice.USB_HEADSET, 96000, new int[] {96000}), "and above");
        check(!MicCopy.fullQuality(MicChoice.USB_DEVICE, 16000, any), "a stream at 16 kHz is only stretched");
        check(!MicCopy.fullQuality(MicChoice.USB_DEVICE, 44100, any), "and so is one at 44.1");
        check(!MicCopy.fullQuality(MicChoice.USB_DEVICE, 48000, new int[] {8000, 16000}), "or a device that stops at 16 kHz");
        check(!MicCopy.fullQuality(MicChoice.BLUETOOTH_SCO, 48000, any), "a Bluetooth mic never counts");
        check(!MicCopy.fullQuality(MicChoice.BLE_HEADSET, 48000, any), "of either kind");
        check(!MicCopy.fullQuality(-1, 48000, any), "nor does no mic");
    }

    /** The mic hears this much, with the clock. */
    private void speak(long ms, boolean allowed) throws Exception {
        for (long at = 0; at < ms; at += 20) {
            now += 20;
            copy.frame(voice(), FRAME, allowed, now);
            settle();
        }
    }

    /** Tests run far faster than sound, so they wait for the writer when it's behind, as they'd never have to on a phone. */
    private void settle() throws InterruptedException {
        for (int i = 0; i < 2000 && copy.waiting.size() > MicCopy.MAX_WAITING / 2; i++) Thread.sleep(1);
    }

    private static short[] voice() {
        short[] frame = new short[FRAME];
        Arrays.fill(frame, VOICE);
        return frame;
    }

    private short[] finish() throws Exception {
        copy.finish();
        waitForFiles(1);
        return sound(only());
    }

    /** The file is this long, with sound from and to these times, and exact silence between. */
    private void expect(int ms, int[][] sounds) throws Exception {
        check(copy.problem() == null, "nothing went wrong: " + copy.problem());
        short[] sound = finish();
        check(sound.length == ms * 48, "the file is " + ms + " ms long: " + sound.length / 48);
        for (int i = 0; i < sound.length; i++) {
            boolean voice = false;
            for (int[] s : sounds) voice |= i >= s[0] * 48 && i < s[1] * 48;
            if (sound[i] != (voice ? VOICE : 0)) throw new AssertionError("wrong at " + i / 48 + " ms: " + sound[i]);
        }
        checks++;
    }

    private File only() {
        File[] found = new File(folder, "copies").listFiles();
        check(found != null && found.length == 1, "there's one file");
        return found[0];
    }

    private void waitForFiles(int count) throws Exception {
        for (int i = 0; i < 1000 && files.list().size() < count; i++) Thread.sleep(5);
        List<File> found = files.list();
        check(found.size() == count, count + " finished files: " + found.size());
    }

    private void waitForLength(long length) throws Exception {
        for (int i = 0; i < 1000; i++) {
            File[] found = new File(folder, "copies").listFiles();
            if (found != null && found.length == 1 && found[0].length() >= length) return;
            Thread.sleep(5);
        }
        check(false, "the file never got that long");
    }

    private void waitForProblem() throws Exception {
        for (int i = 0; i < 1000 && copy.problem() == null; i++) Thread.sleep(5);
        check(copy.problem() != null, "the copy stops");
    }

    /** Reads it as any player would, by its header. */
    private static short[] sound(File file) throws IOException {
        ByteBuffer b = ByteBuffer.wrap(Files.readAllBytes(file.toPath())).order(ByteOrder.LITTLE_ENDIAN);
        check(b.getInt(0) == 0x46464952 && b.getInt(8) == 0x45564157 && b.getInt(36) == 0x61746164, "it's a WAV file");
        check(b.getShort(20) == 1 && b.getShort(22) == 1 && b.getInt(24) == 48000 && b.getInt(28) == 96000
                && b.getShort(32) == 2 && b.getShort(34) == 16, "mono, 48 kHz, 16-bit");
        int bytes = b.getInt(40);
        check(bytes <= b.capacity() - 44 && b.getInt(4) == bytes + 36, "its header counts only what's there");
        short[] samples = new short[bytes / 2];
        b.position(44);
        b.asShortBuffer().get(samples);
        return samples;
    }

    private static void check(boolean ok, String what) {
        checks++;
        if (!ok) throw new AssertionError(what);
    }
}
