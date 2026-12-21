package dev.walkietalkie;

/**
 * The Save calls switch: whether the Mac saves calls, as it last said, and a change on its way. A tap asks
 * the Mac for a fresh challenge, and the fingerprint signs that challenge and the setting the tap asked for,
 * which the Mac checks before it changes anything. The words signed come from the tap, never from the Mac,
 * so the Mac can't have a tap for off sign on. The gateway's phone.py describes the exchange.
 *
 * A prompt opens only as the direct result of its tap: anything else the owner does first, such as tapping a
 * session or leaving the app, drops the change before its prompt opens. The signature waits here until the
 * screen in front has a connection to send it on, because a screen that Android rebuilt while the prompt was
 * open is no longer the one in front.
 *
 * Fed from the connection threads and read by the screen, so every method is synchronized. Plain Java, so
 * android/build.sh --test runs it.
 */
final class SaveCalls {
    static final long WAIT_MS = 10_000; // for the Mac's challenge, for the prompt to open, and for the Mac's answer
    static final long PROMPT_MS = 120_000; // an open prompt, which the Mac's challenge outlives by no more than 60 s

    enum Step { IDLE, ASKING, SIGNING, SIGNED, SENT }

    /** One change for the fingerprint to sign. */
    static final class Change {
        final String nonce;
        final boolean on;
        final String words;

        Change(String nonce, boolean on) {
            this.nonce = nonce;
            this.on = on;
            this.words = message(nonce, on);
        }
    }

    /** A signed change, ready to go to the Mac. */
    static final class Request {
        final String nonce;
        final boolean on;
        final String signature;

        Request(Change change, String signature) {
            this.nonce = change.nonce;
            this.on = change.on;
            this.signature = signature;
        }
    }

    static final String DROPPED = "Saving calls didn't change, because you did something else first. Tap it again.";

    private Boolean on;        // as the Mac last said, or null: not known, or the Mac doesn't offer it
    private Step step = Step.IDLE;
    private Change change;     // the one being signed, then sent
    private String signature;  // the fingerprint's, until it's sent
    private boolean wanted;    // what the tap asked for
    private boolean prompted;  // the prompt for the change has been opened
    private long since;
    private String problem;    // why the last change didn't happen, until the next tap

    /** What the fingerprint signs: the gateway checks the same words in security.saving_message. */
    static String message(String nonce, boolean on) {
        return "walkie-save-calls|" + nonce + "|" + (on ? "on" : "off");
    }

    synchronized Boolean on() {
        return on;
    }

    synchronized Step step() {
        return step;
    }

    synchronized String problem() {
        return problem;
    }

    /** The row's value: the setting, or what's happening to it. */
    synchronized String shown() {
        if (step != Step.IDLE) return "Changing\u2026";
        return on == null ? "" : on ? "On" : "Off";
    }

    /**
     * The row was tapped. True when the app should ask the Mac for a challenge now: the setting is known, and
     * no other change is on its way.
     */
    synchronized boolean tap(long now) {
        if (on == null || step != Step.IDLE) return false;
        wanted = !on;
        step = Step.ASKING;
        since = now;
        problem = null;
        return true;
    }

    /** The Mac's challenge, for the tap waiting for one. Anything that isn't 32 hex digits is no challenge. */
    synchronized void challenge(String nonce, long now) {
        if (step != Step.ASKING || nonce == null || !nonce.matches("[0-9a-f]{32}")) return;
        change = new Change(nonce, wanted);
        step = Step.SIGNING;
        prompted = false;
        since = now;
    }

    /**
     * The change for the fingerprint prompt, once: null when there's none, or it was already taken. free says
     * nothing else is asking for a fingerprint, or about to: otherwise the change is dropped, so its prompt can't
     * open later, straight after another one.
     */
    synchronized Change takePrompt(boolean free) {
        if (step != Step.SIGNING || prompted) return null;
        if (!free) {
            drop();
            return null;
        }
        prompted = true;
        return change;
    }

    /** The owner did something else before the prompt opened: the change is dropped, and the row says to tap again. */
    synchronized void drop() {
        if (step == Step.ASKING || step == Step.SIGNING && !prompted) {
            problem = DROPPED;
            reset();
        }
    }

    /** The fingerprint signed this change. It waits for takeRequest, from the screen in front. */
    synchronized void signed(Change signed, String signature, long now) {
        if (step != Step.SIGNING || signed != change) return;
        this.signature = signature;
        step = Step.SIGNED;
        since = now;
    }

    /** The signed change, once, for a screen that has a connection up to send it on now. */
    synchronized Request takeRequest(long now) {
        if (step != Step.SIGNED) return null;
        step = Step.SENT;
        since = now;
        return new Request(change, signature);
    }

    /** The prompt was cancelled or failed: nothing goes to the Mac. */
    synchronized void cancelled(Change cancelled) {
        if (step == Step.SIGNING && cancelled == change) reset();
    }

    /**
     * What the Mac says about the setting: as the phone logs in, after a change at the Mac, or as the answer to
     * the change sent, which names its challenge. refused is empty unless that change didn't happen.
     */
    synchronized void heard(boolean nowOn, String nonce, String refused) {
        on = nowOn;
        if (step != Step.SENT || nonce == null || !nonce.equals(change.nonce)) return;
        if (refused != null && !refused.isEmpty()) problem = refusedText(refused);
        reset();
    }

    /** Time passes: a step that waited too long for the Mac gives up, and says so. */
    synchronized void tick(long now) {
        if (step == Step.SIGNING && prompted) {
            if (now - since > PROMPT_MS) reset(); // a prompt that never answered: its signature would come too late
            return;
        }
        if (now - since <= WAIT_MS) return;
        if (step == Step.ASKING || step == Step.SIGNED || step == Step.SENT) {
            problem = step == Step.SENT ? "Your Mac didn't say whether saving calls changed. The switch shows it once it does."
                    : "Your Mac didn't answer, so saving calls didn't change. Try again.";
            reset();
        } else if (step == Step.SIGNING) {
            reset(); // the app wasn't open to ask for the fingerprint
        }
    }

    /**
     * The connection went, so what the Mac said may be out of date. An open prompt stays, and a signed change waits
     * for the next connection: either may still reach the Mac in time.
     */
    synchronized void lost() {
        on = null;
        if (step == Step.ASKING) reset();
    }

    private void reset() {
        step = Step.IDLE;
        change = null;
        signature = null;
        prompted = false;
    }

    private static String refusedText(String why) {
        switch (why) {
            case "late":
                return "That took too long, so saving calls didn't change. Tap it again.";
            case "signature":
                return "Your Mac didn't accept this phone's fingerprint, so saving calls didn't change. Pair again.";
            default:
                return "Your Mac couldn't change saving calls. Its log says why.";
        }
    }
}
