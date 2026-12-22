package dev.walkietalkie;

/** Plain Java, with no Android and no test library: android/build.sh --test runs it. */
public final class CopiesLockTest {
    private static int checks;

    public static void main(String[] args) {
        onlyAnAcceptedFingerprintOpensIt();
        aCancelledCheckOpensNothing();
        eachOpeningTakesItsOwnFingerprint();
        noSecondPromptAndNoneOverAnother();
        anotherPromptsAnswerOpensNothing();
        theAppLeavingTheScreenClosesIt();
        leavingDuringThePromptDropsItsAnswer();
        turningThePhoneNeitherOpensNorClosesIt();
        theSaveDialogsReturnKeepsItOpen();
        aLongSaveDialogClosesIt();
        aSaveDialogThatNeverAnsweredClosesIt();
        aLateAnswerOpensNothing();
        System.out.println("CopiesLockTest: " + checks + " checks passed");
    }

    private static CopiesLock opened() {
        CopiesLock lock = new CopiesLock();
        lock.accepted(lock.tap(true, 0), 1000);
        check(lock.shown() && lock.open(), "a fingerprint opens it");
        return lock;
    }

    private static void onlyAnAcceptedFingerprintOpensIt() {
        CopiesLock lock = new CopiesLock();
        closed(lock, "it starts closed");
        CopiesLock.Ask ask = lock.tap(true, 0);
        check(ask != null, "a tap asks for the fingerprint");
        closed(lock, "a tap alone opens nothing");
        lock.accepted(ask, 1000);
        check(lock.open(), "the fingerprint does");
    }

    private static void aCancelledCheckOpensNothing() {
        CopiesLock lock = new CopiesLock();
        CopiesLock.Ask ask = lock.tap(true, 0);
        lock.refused(ask);
        closed(lock, "a cancel opens nothing");
        lock.accepted(ask, 10);
        closed(lock, "nor does an answer after it");
        check(lock.tap(true, 20) != null, "the next tap asks again, at once");
    }

    private static void eachOpeningTakesItsOwnFingerprint() {
        CopiesLock lock = new CopiesLock();
        CopiesLock.Ask first = lock.tap(true, 0);
        lock.accepted(first, 10);
        lock.close();
        closed(lock, "Done closes it");
        lock.accepted(first, 20);
        closed(lock, "the used answer doesn't open it again");
        check(lock.tap(true, 30) != null, "the next opening asks again");
        lock.accepted(first, 40);
        closed(lock, "and takes no earlier answer");
    }

    private static void noSecondPromptAndNoneOverAnother() {
        CopiesLock lock = new CopiesLock();
        check(lock.tap(false, 0) == null, "no prompt while another is up, or about to be");
        closed(lock, "and nothing opens later");
        CopiesLock.Ask ask = lock.tap(true, 10);
        check(lock.tap(true, 20) == null, "a second tap opens no second prompt");
        lock.accepted(ask, 30);
        check(lock.open(), "and the first one still counts");
        check(lock.tap(true, 40) == null, "nor is there a prompt while it's open");
        check(lock.open(), "and it stays open");
    }

    private static void anotherPromptsAnswerOpensNothing() {
        CopiesLock lock = new CopiesLock();
        lock.accepted(null, 0);
        closed(lock, "an answer nobody asked for opens nothing");
        CopiesLock.Ask other = new CopiesLock().tap(true, 0);
        CopiesLock.Ask ask = lock.tap(true, 0);
        lock.accepted(other, 10);
        lock.accepted(null, 10);
        closed(lock, "nor does another prompt's");
        lock.refused(other);
        lock.accepted(ask, 20);
        check(lock.open(), "and another prompt's cancel changes nothing");
    }

    private static void theAppLeavingTheScreenClosesIt() {
        CopiesLock lock = opened();
        lock.stopped(false);
        closed(lock, "leaving the app closes it");
        lock.resumed();
        closed(lock, "and coming back doesn't open it");
        check(lock.tap(true, 2000) != null, "it asks again");
    }

    private static void leavingDuringThePromptDropsItsAnswer() {
        CopiesLock lock = new CopiesLock();
        CopiesLock.Ask ask = lock.tap(true, 0);
        lock.stopped(false);
        lock.accepted(ask, 100);
        closed(lock, "an answer from before the app left opens nothing");
    }

    private static void turningThePhoneNeitherOpensNorClosesIt() {
        CopiesLock lock = new CopiesLock();
        lock.stopped(true);
        lock.resumed();
        closed(lock, "a turn opens nothing");
        CopiesLock.Ask ask = lock.tap(true, 0);
        lock.stopped(true);
        lock.resumed();
        closed(lock, "nor does one under an open prompt");
        check(lock.tap(true, 100) == null, "and there's no second prompt over it");
        lock.accepted(ask, 200);
        check(lock.open(), "the prompt's own answer still counts, once");
        lock.stopped(true);
        lock.resumed();
        check(lock.open(), "a turn of the open screen asks for nothing new");
    }

    private static void theSaveDialogsReturnKeepsItOpen() {
        CopiesLock lock = opened();
        lock.saveDialogOpened(2000);
        check(lock.shown() && !lock.open(), "nothing else is saved or deleted under the dialog");
        lock.stopped(false);
        lock.stopped(true); // turned while the dialog was open
        check(lock.saveDialogReturned(2000 + CopiesLock.SAVE_DIALOG_MS), "in time, the recording is saved");
        lock.resumed();
        check(lock.open(), "the return from it takes no fingerprint");
        lock.stopped(false);
        closed(lock, "leaving after that closes it as ever");
        lock.saveDialogOpened(3000);
        check(!lock.saveDialogReturned(3001), "nothing is saved once it's closed");
        closed(lock, "and a dialog's return can't open what's closed");
    }

    private static void aLongSaveDialogClosesIt() {
        CopiesLock lock = opened();
        lock.saveDialogOpened(2000);
        lock.stopped(false);
        check(!lock.saveDialogReturned(2001 + CopiesLock.SAVE_DIALOG_MS), "a late save writes nothing");
        closed(lock, "and a phone left on the save dialog asks again");
        lock = opened();
        lock.saveDialogOpened(2000);
        lock.stopped(false);
        lock.close(); // the launcher's icon
        check(!lock.saveDialogReturned(2001), "nor does one whose screen was closed under the dialog");
        check(!new CopiesLock().saveDialogReturned(1), "nor one from before Android closed the app");
    }

    private static void aSaveDialogThatNeverAnsweredClosesIt() {
        CopiesLock lock = opened();
        lock.saveDialogOpened(2000);
        lock.stopped(false);
        lock.resumed();
        closed(lock, "back with no answer from the dialog, it asks again");
    }

    private static void aLateAnswerOpensNothing() {
        CopiesLock lock = new CopiesLock();
        CopiesLock.Ask ask = lock.tap(true, 0);
        lock.accepted(ask, CopiesLock.PROMPT_MS + 1);
        closed(lock, "an answer long after the tap opens nothing");
        CopiesLock.Ask lost = lock.tap(true, 200_000);
        check(lock.tap(true, 200_001 + CopiesLock.PROMPT_MS) != null, "a prompt that never answered doesn't block the row for good");
        lock.accepted(lost, 200_002 + CopiesLock.PROMPT_MS);
        closed(lock, "and its answer no longer counts");
    }

    private static void closed(CopiesLock lock, String what) {
        check(!lock.shown() && !lock.open(), what);
    }

    private static void check(boolean ok, String what) {
        checks++;
        if (!ok) throw new AssertionError(what);
    }
}
