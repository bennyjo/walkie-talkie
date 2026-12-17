package dev.walkietalkie;

import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.Set;

/**
 * One update of this app, from the Mac's offer to Android's answer: what may start it, how its bytes
 * arrive, and every check before it's installed. Nothing downloads or installs during a call. A failure
 * leaves the app as it was, with the reason in plain words, and a tap tries again.
 *
 * The gateway's phone.py describes the exchange, which must not change. Used from one thread. Plain
 * Java, so android/build.sh --test runs it.
 */
final class UpdateFlow {
    static final int MAX_BYTES = 32 << 20;

    enum Step { IDLE, DOWNLOADING, INSTALLING, PROMPT }

    /** What the Mac says it has. */
    static final class Offer {
        final long code;
        final String name;
        final int size;
        final String sha256;

        private Offer(long code, String name, int size, String sha256) {
            this.code = code;
            this.name = name;
            this.size = size;
            this.sha256 = sha256;
        }

        /** The offer, or null when it isn't one this app can use. */
        static Offer of(long code, String name, long size, String sha256) {
            if (size <= 0 || size > MAX_BYTES || !name.matches("[0-9A-Za-z.+-]{1,40}") || !sha256.matches("[0-9a-f]{64}")) {
                return null;
            }
            return new Offer(code, name, (int) size, sha256);
        }
    }

    /** What's inside an app, as Android reads it. */
    static final class App {
        final String packageName;
        final long code;
        final Set<String> signers; // the SHA-256 of each signing certificate

        App(String packageName, long code, Set<String> signers) {
            this.packageName = packageName;
            this.code = code;
            this.signers = signers;
        }
    }

    /** The phone's side of it. */
    interface Phone {
        boolean onCall();

        /** The Automatic updates setting. */
        boolean automatic();

        /** Whether Android lets this app install apps. */
        boolean mayInstall();

        /** Asks the Mac for the bytes from here on. */
        void request(long at);

        /** Checks the package with refusal(), and installs it if mayCommit() still says so. */
        void install(Offer offer, byte[] apk);

        /** Drops an install that waits for an answer to Android's prompt. */
        void abandon();
    }

    private final Phone phone;
    private final long installed; // this app's own versionCode
    private Offer offer;
    private Step step = Step.IDLE;
    private String problem;
    private String tried;  // the offer already tried by itself, which a failure leaves to a tap
    private byte[] apk;
    private int got;

    UpdateFlow(Phone phone, long installed) {
        this.phone = phone;
        this.installed = installed;
    }

    /** The Mac's offer. Null, or a version no higher than this one, is no offer. */
    void offered(Offer offer) {
        if (step == Step.DOWNLOADING) return; // the fingerprint was for the offer being fetched
        this.offer = offer != null && offer.code > installed ? offer : null;
    }

    /** The update that's ready, or null. */
    Offer offer() {
        return offer;
    }

    Step step() {
        return step;
    }

    /** Why the last try failed, as whole sentences, or null. */
    String problem() {
        return problem;
    }

    /** Starts the download by itself, only with the setting on, no call, and Android's permission, and once per offer. */
    void automatically() {
        if (offer == null || step != Step.IDLE || offer.sha256.equals(tried)) return;
        if (phone.automatic() && !phone.onCall() && phone.mayInstall()) start(offer);
    }

    /** The owner approved this offer with a fingerprint, or the setting did. */
    void start(Offer approved) {
        if (step != Step.IDLE) return;
        if (offer == null || !offer.sha256.equals(approved.sha256)) {
            failed("The update on your Mac changed. Tap to try again.");
            return;
        }
        if (phone.onCall()) {
            failed("Updates wait until the call is over.");
            return;
        }
        tried = offer.sha256;
        problem = null;
        step = Step.DOWNLOADING;
        apk = new byte[offer.size];
        got = 0;
        phone.request(0);
    }

    /** The next bytes from the Mac. */
    void data(long at, byte[] bytes) {
        if (step != Step.DOWNLOADING) return;
        if (phone.onCall()) {
            failed("Updates wait until the call is over.");
            return;
        }
        if (at != got || bytes.length == 0 || bytes.length > apk.length - got) {
            failed("The update arrived damaged, so it wasn't installed. Tap to try again.");
            return;
        }
        System.arraycopy(bytes, 0, apk, got, bytes.length);
        got += bytes.length;
        if (got < apk.length) {
            phone.request(got);
            return;
        }
        byte[] whole = apk;
        if (!sha256(whole).equals(offer.sha256)) {
            failed("The update arrived damaged, so it wasn't installed. Tap to try again.");
            return;
        }
        apk = null;
        step = Step.INSTALLING;
        phone.install(offer, whole);
    }

    /** The connection to the Mac has gone, and so has its offer. A download by itself tries again on the next one. */
    void lost() {
        offer = null;
        if (step != Step.DOWNLOADING) return;
        failed("The connection dropped during the update. Tap to try again.");
        tried = null;
    }

    /**
     * A call is about to start, and it goes before an update. False when an install is already under way,
     * which closes the app in a moment.
     */
    boolean makeWay() {
        if (step == Step.INSTALLING) return false;
        if (step == Step.PROMPT) phone.abandon();
        if (step == Step.DOWNLOADING) tried = null;
        idle();
        return true;
    }

    /** The last check before Android gets the install. */
    boolean mayCommit() {
        if (step != Step.INSTALLING) return false;
        if (!phone.onCall()) return true;
        failed("Updates wait until the call is over.");
        return false;
    }

    /** Android wants the owner's own yes. */
    void prompted() {
        if (step == Step.INSTALLING) step = Step.PROMPT;
    }

    void failed(String why) {
        idle();
        problem = why;
    }

    private void idle() {
        step = Step.IDLE;
        problem = null;
        apk = null;
    }

    /** Why this file may not replace the app that's running, or null when it may. Android checks the signature again. */
    static String refusal(Offer offer, App found, App own) {
        if (found == null) return "The file from your Mac isn't an app, so it wasn't installed.";
        if (!found.packageName.equals(own.packageName)) return "The file from your Mac is another app, so it wasn't installed.";
        if (own.signers.isEmpty() || !found.signers.equals(own.signers)) {
            return "The update is signed with another key, so it wasn't installed. "
                    + "Build it on the Mac with the key that signed this app.";
        }
        if (found.code <= own.code) return "The update isn't newer than this app, so it wasn't installed.";
        if (found.code != offer.code) return "The update isn't the version your Mac named, so it wasn't installed.";
        return null;
    }

    /** What the fingerprint signs: this one file. */
    static String message(Offer offer) {
        return "walkie-update|" + offer.sha256;
    }

    static String sha256(byte[] data) {
        try {
            StringBuilder hex = new StringBuilder(64);
            for (byte b : MessageDigest.getInstance("SHA-256").digest(data)) {
                hex.append(Character.forDigit((b >> 4) & 15, 16)).append(Character.forDigit(b & 15, 16));
            }
            return hex.toString();
        } catch (NoSuchAlgorithmException e) {
            throw new AssertionError(e); // every Android has it
        }
    }
}
