package dev.walkietalkie;

/** Runs on the Mac with no device: android/build.sh --test. */
public final class SaveCallsTest {
    private static final String NONCE = "0123456789abcdef0123456789abcdef";
    private static final String OTHER = "fedcba9876543210fedcba9876543210";

    private final SaveCalls saving = new SaveCalls();

    public static void main(String[] args) {
        new SaveCallsTest().theWordsAreTheGatewaysWords();
        new SaveCallsTest().aTapTurnsItOnThroughTheMacsChallengeAndTheFingerprint();
        new SaveCallsTest().theFingerprintSignsWhatTheTapAskedForNotWhatTheMacSays();
        new SaveCallsTest().nothingIsAskedUntilTheMacHasSaidTheSetting();
        new SaveCallsTest().aSecondTapWaitsForTheFirstChange();
        new SaveCallsTest().onlyAChallengeForAWaitingTapOpensAPrompt();
        new SaveCallsTest().aChallengeThatIsntOneIsIgnored();
        new SaveCallsTest().thePromptOpensOnce();
        new SaveCallsTest().aCancelledPromptSendsNothing();
        new SaveCallsTest().aRefusalSaysWhyAndKeepsTheSetting();
        new SaveCallsTest().onlyTheAnswerToThisChangeEndsIt();
        new SaveCallsTest().aMacThatDoesntAnswerIsGivenUpOn();
        new SaveCallsTest().aLostConnectionForgetsTheSetting();
        System.out.println("SaveCallsTest: ok");
    }

    private SaveCalls.Change signOn() {
        saving.heard(false, null, "");
        assert saving.tap(0);
        saving.challenge(NONCE, 1);
        SaveCalls.Change change = saving.takePrompt();
        assert change != null;
        saving.signed(change, 2);
        return change;
    }

    private void theWordsAreTheGatewaysWords() {
        // gateway/tests/test_phone.py pins the same words for security.saving_message.
        assert SaveCalls.message(NONCE, true).equals("walkie-save-calls|0123456789abcdef0123456789abcdef|on");
        assert SaveCalls.message(NONCE, false).equals("walkie-save-calls|0123456789abcdef0123456789abcdef|off");
    }

    private void aTapTurnsItOnThroughTheMacsChallengeAndTheFingerprint() {
        saving.heard(false, null, "");
        assert saving.shown().equals("Off");
        assert saving.tap(0);
        assert saving.step() == SaveCalls.Step.ASKING && saving.shown().equals("Changing\u2026");
        saving.challenge(NONCE, 1);
        SaveCalls.Change change = saving.takePrompt();
        assert change.on && change.nonce.equals(NONCE) && change.words.equals(SaveCalls.message(NONCE, true));
        saving.signed(change, 2);
        assert saving.step() == SaveCalls.Step.SENT;
        saving.heard(true, NONCE, "");
        assert saving.step() == SaveCalls.Step.IDLE && saving.on() && saving.shown().equals("On");
        assert saving.problem() == null;
    }

    private void theFingerprintSignsWhatTheTapAskedForNotWhatTheMacSays() {
        saving.heard(true, null, "");
        assert saving.tap(0);
        saving.heard(false, null, ""); // the Mac's setting changes under the tap
        saving.challenge(NONCE, 1);
        SaveCalls.Change change = saving.takePrompt();
        assert !change.on && change.words.endsWith("|off") : change.words;
    }

    private void nothingIsAskedUntilTheMacHasSaidTheSetting() {
        assert saving.on() == null && saving.shown().isEmpty();
        assert !saving.tap(0);
        saving.challenge(NONCE, 1);
        assert saving.takePrompt() == null;
    }

    private void aSecondTapWaitsForTheFirstChange() {
        saving.heard(false, null, "");
        assert saving.tap(0);
        assert !saving.tap(1);
        saving.challenge(NONCE, 1);
        saving.signed(saving.takePrompt(), 2);
        assert !saving.tap(3);
    }

    private void onlyAChallengeForAWaitingTapOpensAPrompt() {
        saving.heard(false, null, "");
        saving.challenge(NONCE, 0); // the Mac, or something in between, sends one nobody asked for
        assert saving.takePrompt() == null && saving.step() == SaveCalls.Step.IDLE;
        assert saving.tap(1);
        saving.challenge(NONCE, 2);
        saving.challenge(OTHER, 3); // a second one changes nothing about the first
        assert saving.takePrompt().nonce.equals(NONCE);
    }

    private void aChallengeThatIsntOneIsIgnored() {
        saving.heard(false, null, "");
        assert saving.tap(0);
        for (String bad : new String[] {null, "", "x", NONCE + "|on", NONCE.toUpperCase(), NONCE.substring(1)}) {
            saving.challenge(bad, 1);
            assert saving.takePrompt() == null : bad;
        }
        assert saving.step() == SaveCalls.Step.ASKING;
    }

    private void thePromptOpensOnce() {
        saving.heard(false, null, "");
        assert saving.tap(0);
        saving.challenge(NONCE, 1);
        assert saving.takePrompt() != null;
        assert saving.takePrompt() == null;
    }

    private void aCancelledPromptSendsNothing() {
        saving.heard(false, null, "");
        assert saving.tap(0);
        saving.challenge(NONCE, 1);
        SaveCalls.Change change = saving.takePrompt();
        saving.cancelled(change);
        assert saving.step() == SaveCalls.Step.IDLE && !saving.on() && saving.problem() == null;
        saving.signed(change, 2); // a late callback for the prompt that was closed
        assert saving.step() == SaveCalls.Step.IDLE;
        assert saving.tap(3);
    }

    private void aRefusalSaysWhyAndKeepsTheSetting() {
        String[][] refusals = {{"late", "took too long"}, {"signature", "didn't accept"}, {"failed", "couldn't change"}};
        for (String[] refusal : refusals) {
            signOn();
            saving.heard(false, NONCE, refusal[0]);
            assert saving.step() == SaveCalls.Step.IDLE && !saving.on();
            assert saving.problem().contains(refusal[1]) : saving.problem();
        }
        assert saving.tap(10) && saving.problem() == null;
    }

    private void onlyTheAnswerToThisChangeEndsIt() {
        signOn();
        saving.heard(false, null, "");    // the setting, as a ping brings it
        saving.heard(false, OTHER, "late"); // the answer to some other change
        assert saving.step() == SaveCalls.Step.SENT && saving.problem() == null;
        saving.heard(true, NONCE, "");
        assert saving.step() == SaveCalls.Step.IDLE && saving.on();
    }

    private void aMacThatDoesntAnswerIsGivenUpOn() {
        saving.heard(false, null, "");
        assert saving.tap(0);
        saving.tick(SaveCalls.WAIT_MS);
        assert saving.step() == SaveCalls.Step.ASKING;
        saving.tick(SaveCalls.WAIT_MS + 1);
        assert saving.step() == SaveCalls.Step.IDLE && saving.problem().contains("didn't answer");

        SaveCalls.Change sent = signOn();
        saving.tick(2 + SaveCalls.WAIT_MS + 1);
        assert saving.step() == SaveCalls.Step.IDLE && saving.problem().contains("didn't say");
        saving.heard(true, sent.nonce, ""); // a late answer still shows the setting
        assert saving.on();

        assert saving.tap(100);
        saving.challenge(NONCE, 101);
        saving.tick(101 + SaveCalls.WAIT_MS + 1); // the app was closed, so no prompt opened
        assert saving.step() == SaveCalls.Step.IDLE && saving.takePrompt() == null;

        assert saving.tap(200);
        saving.challenge(NONCE, 201);
        assert saving.takePrompt() != null;
        saving.tick(201 + SaveCalls.PROMPT_MS); // an open prompt waits for the finger
        assert saving.step() == SaveCalls.Step.SIGNING;
        saving.tick(201 + SaveCalls.PROMPT_MS + 1); // but not for ever: one whose answer never came can't block the switch
        assert saving.step() == SaveCalls.Step.IDLE && saving.tap(400);
    }

    private void aLostConnectionForgetsTheSetting() {
        saving.heard(true, null, "");
        assert saving.tap(0);
        saving.lost();
        assert saving.on() == null && saving.step() == SaveCalls.Step.IDLE && saving.shown().isEmpty();
        assert !saving.tap(1);
    }
}
