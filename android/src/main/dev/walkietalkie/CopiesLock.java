package dev.walkietalkie;

/**
 * Whether the Mic copies screen is open. Only a fingerprint opens it, asked for by a tap on its row, and once for
 * each opening. It closes when the owner closes it, or the app leaves the screen, and then takes a new one.
 *
 * Android's own save dialog, opened from this screen, also takes the app off the screen. The return from it needs
 * no new fingerprint, unless it took so long that someone else may have the phone. Then the screen is closed, and
 * nothing is saved.
 *
 * One for the whole app, because turning the phone rebuilds the screen, also under an open prompt. That neither
 * opens this nor closes it: the prompt's answer counts for the tap that asked for it, whichever screen is in front.
 *
 * Plain Java, so android/build.sh --test runs it. Used from the main thread.
 */
final class CopiesLock {
    static final long PROMPT_MS = 120_000;      // an open prompt's answer counts for this long
    static final long SAVE_DIALOG_MS = 120_000;

    private enum State { CLOSED, ASKING, OPEN, SAVE_DIALOG }

    /** One prompt, so that no other prompt's answer opens the screen. */
    static final class Ask {
        private Ask() { }
    }

    private State state = State.CLOSED;
    private Ask ask;
    private long since;

    /** The row was tapped: the prompt to open now, or null. free says nothing else asks for a fingerprint, or is about to. */
    Ask tap(boolean free, long now) {
        boolean waiting = state == State.ASKING && now - since <= PROMPT_MS;
        if (!free || waiting || shown()) return null;
        state = State.ASKING;
        since = now;
        ask = new Ask();
        return ask;
    }

    void accepted(Ask answered, long now) {
        if (state != State.ASKING || answered != ask) return;
        ask = null;
        state = now - since <= PROMPT_MS ? State.OPEN : State.CLOSED;
    }

    /** Cancelled, failed, or never opened. */
    void refused(Ask answered) {
        if (state == State.ASKING && answered == ask) close();
    }

    /** Whether to draw the screen. */
    boolean shown() {
        return state == State.OPEN || state == State.SAVE_DIALOG;
    }

    /** Whether a recording may be saved out or deleted now. */
    boolean open() {
        return state == State.OPEN;
    }

    /** Android's save dialog opens from the screen. */
    void saveDialogOpened(long now) {
        if (state != State.OPEN) return;
        state = State.SAVE_DIALOG;
        since = now;
    }

    /** Whether the recording may be written to the place chosen in it: only if the screen is still open. */
    boolean saveDialogReturned(long now) {
        if (state != State.SAVE_DIALOG) return false;
        if (now - since <= SAVE_DIALOG_MS) state = State.OPEN;
        else close();
        return open();
    }

    /** The app is in front. If the save dialog is gone without a word, the screen closes. */
    void resumed() {
        if (state == State.SAVE_DIALOG) close();
    }

    /** The screen was stopped. rebuilding says that it's only being rebuilt, as when the phone is turned. */
    void stopped(boolean rebuilding) {
        if (!rebuilding && state != State.SAVE_DIALOG) close();
    }

    void close() {
        state = State.CLOSED;
        ask = null;
    }
}
