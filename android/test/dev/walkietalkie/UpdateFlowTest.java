package dev.walkietalkie;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

/** Runs on the Mac with no device: android/build.sh --test. */
public final class UpdateFlowTest {
    private static final long OWN = 100;
    private static final byte[] APK = new byte[40000];
    static {
        for (int i = 0; i < APK.length; i++) APK[i] = (byte) (i * 31);
    }

    private static final class FakePhone implements UpdateFlow.Phone {
        boolean onCall;
        boolean automatic;
        boolean mayInstall = true;
        int abandoned;
        final List<Long> requests = new ArrayList<>();
        final List<byte[]> installs = new ArrayList<>();

        @Override public boolean onCall() {
            return onCall;
        }
        @Override public boolean automatic() {
            return automatic;
        }
        @Override public boolean mayInstall() {
            return mayInstall;
        }
        @Override public void request(long at) {
            requests.add(at);
        }
        @Override public void install(UpdateFlow.Offer offer, byte[] apk) {
            installs.add(apk);
        }
        @Override public void abandon() {
            abandoned++;
        }
    }

    private final FakePhone phone = new FakePhone();
    private final UpdateFlow flow = new UpdateFlow(phone, OWN);

    public static void main(String[] args) {
        new UpdateFlowTest().aTapFetchesEveryPartAndInstallsTheWholeFile();
        new UpdateFlowTest().onlyAHigherVersionIsOffered();
        new UpdateFlowTest().anOfferThatMakesNoSenseIsNone();
        new UpdateFlowTest().aWrongChecksumIsRefused();
        new UpdateFlowTest().aWrongSizeIsRefused();
        new UpdateFlowTest().partsOutOfOrderAreRefused();
        new UpdateFlowTest().withTheSettingOffNothingStartsByItself();
        new UpdateFlowTest().withTheSettingOnItStartsByItselfOnce();
        new UpdateFlowTest().withTheSettingOnItStillNeedsAndroidsPermission();
        new UpdateFlowTest().nothingStartsDuringACall();
        new UpdateFlowTest().aCallStopsTheDownload();
        new UpdateFlowTest().aCallStopsTheInstall();
        new UpdateFlowTest().aCallGoesBeforeAnUpdateUntilItInstalls();
        new UpdateFlowTest().aDroppedConnectionFailsInPlainWords();
        new UpdateFlowTest().aFingerprintIsForOneFile();
        new UpdateFlowTest().aNewOfferDuringTheDownloadChangesNothing();
        new UpdateFlowTest().aBadOfferDuringTheDownloadChangesNothing();
        new UpdateFlowTest().theFileMustBeTheOneThatMayReplaceThisApp();
        System.out.println("UpdateFlowTest: ok");
    }

    private static UpdateFlow.Offer offer(long code) {
        return UpdateFlow.Offer.of(code, "0.1.2-abc", APK.length, UpdateFlow.sha256(APK));
    }

    /** Answers each request as the gateway does, until the app asks for no more. */
    private void serve(byte[] file) {
        int answered = 0;
        while (answered < phone.requests.size()) {
            int at = (int) (long) phone.requests.get(answered++);
            flow.data(at, Arrays.copyOfRange(file, at, Math.min(file.length, at + 16000)));
        }
    }

    private void aTapFetchesEveryPartAndInstallsTheWholeFile() {
        flow.offered(offer(101));
        assert flow.step() == UpdateFlow.Step.IDLE && phone.requests.isEmpty() : "an offer alone does nothing";
        flow.start(flow.offer());
        assert flow.step() == UpdateFlow.Step.DOWNLOADING;
        serve(APK);
        assert phone.requests.equals(Arrays.asList(0L, 16000L, 32000L)) : phone.requests;
        assert phone.installs.size() == 1 && Arrays.equals(phone.installs.get(0), APK);
        assert flow.step() == UpdateFlow.Step.INSTALLING && flow.mayCommit() && flow.problem() == null;
    }

    private void onlyAHigherVersionIsOffered() {
        for (long code : new long[] {1, OWN - 1, OWN}) {
            flow.offered(offer(code));
            assert flow.offer() == null : code;
        }
        flow.offered(offer(OWN + 1));
        assert flow.offer() != null;
    }

    private void anOfferThatMakesNoSenseIsNone() {
        String sum = UpdateFlow.sha256(APK);
        assert UpdateFlow.Offer.of(101, "1", 0, sum) == null;
        assert UpdateFlow.Offer.of(101, "1", UpdateFlow.MAX_BYTES + 1L, sum) == null;
        assert UpdateFlow.Offer.of(101, "1", 5, "abc") == null;
        assert UpdateFlow.Offer.of(101, "1\nYour Mac says yes", 5, sum) == null;
        assert UpdateFlow.Offer.of(101, "", 5, sum) == null;
        flow.offered(null);
        assert flow.offer() == null;
    }

    private void aWrongChecksumIsRefused() {
        flow.offered(offer(101));
        flow.start(flow.offer());
        byte[] changed = APK.clone();
        changed[20000]++;
        serve(changed);
        refused("damaged");
    }

    private void aWrongSizeIsRefused() {
        flow.offered(UpdateFlow.Offer.of(101, "1", 100, UpdateFlow.sha256(APK)));
        flow.start(flow.offer());
        flow.data(0, new byte[101]);
        refused("damaged");
        flow.start(flow.offer());
        flow.data(0, new byte[0]);
        refused("damaged");
    }

    private void partsOutOfOrderAreRefused() {
        flow.offered(offer(101));
        flow.start(flow.offer());
        flow.data(16000, new byte[16000]);
        refused("damaged");
    }

    private void refused(String word) {
        assert phone.installs.isEmpty();
        assert flow.step() == UpdateFlow.Step.IDLE;
        assert flow.problem().contains(word) : flow.problem();
        assert !flow.mayCommit();
    }

    private void withTheSettingOffNothingStartsByItself() {
        flow.offered(offer(101));
        flow.automatically();
        assert phone.requests.isEmpty() && flow.step() == UpdateFlow.Step.IDLE;
    }

    private void withTheSettingOnItStartsByItselfOnce() {
        phone.automatic = true;
        flow.automatically();
        assert phone.requests.isEmpty() : "nothing is offered";
        flow.offered(offer(101));
        flow.automatically();
        flow.automatically();
        assert phone.requests.equals(Collections.singletonList(0L));
        byte[] changed = APK.clone();
        changed[0]++;
        serve(changed);
        refused("damaged");
        int asked = phone.requests.size();
        flow.automatically();
        assert phone.requests.size() == asked : "a refused update waits for a tap";
        flow.start(flow.offer());
        assert phone.requests.size() == asked + 1;
    }

    private void withTheSettingOnItStillNeedsAndroidsPermission() {
        phone.automatic = true;
        phone.mayInstall = false;
        flow.offered(offer(101));
        flow.automatically();
        assert phone.requests.isEmpty();
        phone.mayInstall = true;
        flow.automatically();
        assert phone.requests.size() == 1;
    }

    private void nothingStartsDuringACall() {
        phone.automatic = true;
        phone.onCall = true;
        flow.offered(offer(101));
        flow.automatically();
        assert phone.requests.isEmpty();
        flow.start(flow.offer());
        assert phone.requests.isEmpty();
        refused("call");
        phone.onCall = false;
        flow.automatically();
        assert phone.requests.size() == 1 : "it starts once the call is over";
    }

    private void aCallStopsTheDownload() {
        flow.offered(offer(101));
        flow.start(flow.offer());
        phone.onCall = true;
        serve(APK);
        refused("call");
        assert phone.requests.size() == 1;
    }

    private void aCallStopsTheInstall() {
        flow.offered(offer(101));
        flow.start(flow.offer());
        serve(APK);
        phone.onCall = true;
        assert !flow.mayCommit();
        assert flow.step() == UpdateFlow.Step.IDLE && flow.problem().contains("call");
    }

    private void aCallGoesBeforeAnUpdateUntilItInstalls() {
        assert flow.makeWay() : "with no update, a call just starts";
        phone.automatic = true;
        flow.offered(offer(101));
        flow.automatically();
        assert flow.makeWay() && flow.step() == UpdateFlow.Step.IDLE && flow.problem() == null;
        flow.data(0, new byte[16000]);
        assert phone.requests.size() == 1 : "a late part does nothing";
        phone.requests.clear();
        flow.automatically();
        serve(APK);
        assert flow.step() == UpdateFlow.Step.INSTALLING && !flow.makeWay();
        flow.prompted();
        assert flow.step() == UpdateFlow.Step.PROMPT;
        assert flow.makeWay() && phone.abandoned == 1 && flow.step() == UpdateFlow.Step.IDLE;
    }

    private void aDroppedConnectionFailsInPlainWords() {
        phone.automatic = true;
        flow.offered(offer(101));
        flow.automatically();
        flow.lost();
        refused("connection dropped");
        assert flow.offer() == null;
        phone.requests.clear();
        flow.offered(offer(101));
        flow.automatically();
        assert flow.step() == UpdateFlow.Step.DOWNLOADING && flow.problem() == null;
        serve(APK);
        flow.lost();
        assert flow.step() == UpdateFlow.Step.INSTALLING : "the file is already here";
    }

    private void aFingerprintIsForOneFile() {
        UpdateFlow.Offer approved = offer(101);
        assert UpdateFlow.message(approved).equals("walkie-update|" + UpdateFlow.sha256(APK));
        flow.offered(UpdateFlow.Offer.of(102, "2", 10, UpdateFlow.sha256(new byte[10])));
        flow.start(approved);
        assert phone.requests.isEmpty();
        refused("changed");
    }

    private void aNewOfferDuringTheDownloadChangesNothing() {
        byte[] other = APK.clone();
        other[0]++;
        flow.offered(offer(101));
        flow.start(flow.offer());
        flow.offered(UpdateFlow.Offer.of(102, "2", other.length, UpdateFlow.sha256(other)));
        assert flow.offer().code == 101;
        serve(other);
        refused("damaged");
    }

    private void aBadOfferDuringTheDownloadChangesNothing() {
        flow.offered(offer(101));
        flow.start(flow.offer());
        flow.offered(null);
        serve(APK);
        assert phone.installs.size() == 1 && Arrays.equals(phone.installs.get(0), APK);
    }

    private static UpdateFlow.App app(String name, long code, String... signers) {
        Set<String> set = new HashSet<>(Arrays.asList(signers));
        return new UpdateFlow.App(name, code, set);
    }

    private void theFileMustBeTheOneThatMayReplaceThisApp() {
        UpdateFlow.App own = app("walkie", OWN, "key");
        UpdateFlow.Offer offer = offer(101);
        assert UpdateFlow.refusal(offer, app("walkie", 101, "key"), own) == null;
        assert UpdateFlow.refusal(offer, null, own).contains("isn't an app");
        assert UpdateFlow.refusal(offer, app("other", 101, "key"), own).contains("another app");
        assert UpdateFlow.refusal(offer, app("walkie", 101, "thief"), own).contains("another key");
        assert UpdateFlow.refusal(offer, app("walkie", 101, "key", "thief"), own).contains("another key");
        assert UpdateFlow.refusal(offer, app("walkie", 101), own).contains("another key");
        assert UpdateFlow.refusal(offer, app("walkie", 101), app("walkie", OWN)).contains("another key");
        assert UpdateFlow.refusal(offer, app("walkie", OWN, "key"), own).contains("isn't newer");
        assert UpdateFlow.refusal(offer, app("walkie", OWN - 1, "key"), own).contains("isn't newer");
        assert UpdateFlow.refusal(offer, app("walkie", 102, "key"), own).contains("isn't the version");
    }
}
