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
        new SaveCallsTest().aSignedChangeWaitsForAConnectionAndOutlastsALostOne();
        new SaveCallsTest().aSignedChangeThatNeverGoesOutIsGivenUpOn();
        new SaveCallsTest().anythingElseFirstDropsTheChangeBeforeItsPrompt();
        new SaveCallsTest().aBusyMomentDropsThePromptRatherThanDelayingIt();
        new SaveCallsTest().nothingDropsAPromptThatIsOpenOrAChangeThatIsSigned();
        System.out.println("SaveCallsTest: ok");
    }

    private SaveCalls.Change signOn() {
        saving.heard(false, null, "");
        assert saving.tap(0);
        saving.challenge(NONCE, 1);
        SaveCalls.Change change = saving.takePrompt(true);
        assert change != null;
        saving.signed(change, "sig", 2);
        assert saving.takeRequest(2) != null;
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
        SaveCalls.Change change = saving.takePrompt(true);
        assert change.on && change.nonce.equals(NONCE) && change.words.equals(SaveCalls.message(NONCE, true));
        saving.signed(change, "sig", 2);
        assert saving.step() == SaveCalls.Step.SIGNED && saving.shown().equals("Changing\u2026");
        SaveCalls.Request request = saving.takeRequest(3);
        assert request.on && request.nonce.equals(NONCE) && request.signature.equals("sig");
        assert saving.step() == SaveCalls.Step.SENT && saving.takeRequest(4) == null : "it goes once";
        saving.heard(true, NONCE, "");
        assert saving.step() == SaveCalls.Step.IDLE && saving.on() && saving.shown().equals("On");
        assert saving.problem() == null;
    }

    private void theFingerprintSignsWhatTheTapAskedForNotWhatTheMacSays() {
        saving.heard(true, null, "");
        assert saving.tap(0);
        saving.heard(false, null, ""); // the Mac's setting changes under the tap
        saving.challenge(NONCE, 1);
        SaveCalls.Change change = saving.takePrompt(true);
        assert !change.on && change.words.endsWith("|off") : change.words;
    }

    private void nothingIsAskedUntilTheMacHasSaidTheSetting() {
        assert saving.on() == null && saving.shown().isEmpty();
        assert !saving.tap(0);
        saving.challenge(NONCE, 1);
        assert saving.takePrompt(true) == null;
    }

    private void aSecondTapWaitsForTheFirstChange() {
        saving.heard(false, null, "");
        assert saving.tap(0);
        assert !saving.tap(1);
        saving.challenge(NONCE, 1);
        saving.signed(saving.takePrompt(true), "sig", 2);
        assert !saving.tap(3);
        saving.takeRequest(3);
        assert !saving.tap(4);
    }

    private void onlyAChallengeForAWaitingTapOpensAPrompt() {
        saving.heard(false, null, "");
        saving.challenge(NONCE, 0); // the Mac, or something in between, sends one nobody asked for
        assert saving.takePrompt(true) == null && saving.step() == SaveCalls.Step.IDLE;
        assert saving.tap(1);
        saving.challenge(NONCE, 2);
        saving.challenge(OTHER, 3); // a second one changes nothing about the first
        assert saving.takePrompt(true).nonce.equals(NONCE);
    }

    private void aChallengeThatIsntOneIsIgnored() {
        saving.heard(false, null, "");
        assert saving.tap(0);
        for (String bad : new String[] {null, "", "x", NONCE + "|on", NONCE.toUpperCase(), NONCE.substring(1)}) {
            saving.challenge(bad, 1);
            assert saving.takePrompt(true) == null : bad;
        }
        assert saving.step() == SaveCalls.Step.ASKING;
    }

    private void thePromptOpensOnce() {
        saving.heard(false, null, "");
        assert saving.tap(0);
        saving.challenge(NONCE, 1);
        assert saving.takePrompt(true) != null;
        assert saving.takePrompt(true) == null;
    }

    private void aCancelledPromptSendsNothing() {
        saving.heard(false, null, "");
        assert saving.tap(0);
        saving.challenge(NONCE, 1);
        SaveCalls.Change change = saving.takePrompt(true);
        saving.cancelled(change);
        assert saving.step() == SaveCalls.Step.IDLE && !saving.on() && saving.problem() == null;
        saving.signed(change, "sig", 2); // a late callback for the prompt that was closed
        assert saving.step() == SaveCalls.Step.IDLE && saving.takeRequest(2) == null;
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
        assert saving.step() == SaveCalls.Step.IDLE && saving.takePrompt(true) == null;

        assert saving.tap(200);
        saving.challenge(NONCE, 201);
        assert saving.takePrompt(true) != null;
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

    private void aSignedChangeWaitsForAConnectionAndOutlastsALostOne() {
        saving.heard(false, null, "");
        assert saving.tap(0);
        saving.challenge(NONCE, 1);
        SaveCalls.Change change = saving.takePrompt(true);
        saving.signed(change, "sig", 2);
        saving.lost(); // the screen was turned, and its connection with it
        assert saving.step() == SaveCalls.Step.SIGNED;
        SaveCalls.Request request = saving.takeRequest(3); // the new screen, once its connection is up
        assert request != null && request.on && request.signature.equals("sig") && request.nonce.equals(NONCE);
    }

    private void aSignedChangeThatNeverGoesOutIsGivenUpOn() {
        saving.heard(false, null, "");
        assert saving.tap(0);
        saving.challenge(NONCE, 1);
        saving.signed(saving.takePrompt(true), "sig", 2);
        saving.tick(2 + SaveCalls.WAIT_MS);
        assert saving.step() == SaveCalls.Step.SIGNED;
        saving.tick(2 + SaveCalls.WAIT_MS + 1);
        assert saving.step() == SaveCalls.Step.IDLE && saving.takeRequest(3) == null;
        assert saving.problem().contains("didn't answer");
    }

    private void anythingElseFirstDropsTheChangeBeforeItsPrompt() {
        saving.heard(false, null, "");
        assert saving.tap(0);
        saving.drop(); // a session tapped while the Mac's challenge is on its way
        assert saving.step() == SaveCalls.Step.IDLE && saving.problem().equals(SaveCalls.DROPPED);
        saving.challenge(NONCE, 1); // the challenge comes after all
        assert saving.takePrompt(true) == null;

        assert saving.tap(2) && saving.problem() == null;
        saving.challenge(NONCE, 3);
        saving.drop(); // the app left the screen before the prompt opened
        assert saving.takePrompt(true) == null && saving.step() == SaveCalls.Step.IDLE;
    }

    private void aBusyMomentDropsThePromptRatherThanDelayingIt() {
        saving.heard(false, null, "");
        assert saving.tap(0);
        saving.challenge(NONCE, 1);
        assert saving.takePrompt(false) == null; // another prompt is up as the challenge comes
        assert saving.step() == SaveCalls.Step.IDLE && saving.problem().equals(SaveCalls.DROPPED);
        assert saving.takePrompt(true) == null : "it must not open once the other prompt has closed";
    }

    private void nothingDropsAPromptThatIsOpenOrAChangeThatIsSigned() {
        saving.heard(false, null, "");
        assert saving.tap(0);
        saving.challenge(NONCE, 1);
        SaveCalls.Change change = saving.takePrompt(true);
        saving.drop(); // its own prompt opening, or the screen pausing under it
        assert saving.step() == SaveCalls.Step.SIGNING;
        saving.signed(change, "sig", 2);
        saving.drop();
        assert saving.step() == SaveCalls.Step.SIGNED && saving.problem() == null;
        saving.takeRequest(3);
        saving.drop();
        assert saving.step() == SaveCalls.Step.SENT;
    }
}
