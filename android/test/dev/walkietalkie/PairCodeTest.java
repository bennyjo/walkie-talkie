package dev.walkietalkie;

/** Plain Java, with no Android and no test library: android/build.sh --test runs it. */
public final class PairCodeTest {
    private static final String CODE = "ABCDEFGHIJKLMNOP";
    private static final String SERVER = "1".repeat(32), CLIENT = "2".repeat(32);
    private static int checks;

    public static void main(String[] args) throws Exception {
        theTypedCodeIsReadInAnyCaseWithOrWithoutDashes();
        anythingElseIsNoCode();
        theProofAndTheKeyAreTheOnesTheGatewayMakes();
        theProofCoversTheCodeTheNoncesAndTheKey();
        System.out.println("PairCodeTest: " + checks + " checks passed");
    }

    private static void theTypedCodeIsReadInAnyCaseWithOrWithoutDashes() {
        for (String typed : new String[] {CODE, "ABCD-EFGH-IJKL-MNOP", "abcd-efgh-ijkl-mnop", " abcd efgh IJKL mnop "}) {
            check(CODE.equals(PairCode.clean(typed)), typed);
        }
        java.util.Locale before = java.util.Locale.getDefault();
        java.util.Locale.setDefault(java.util.Locale.forLanguageTag("tr")); // where a small i has a dotted capital
        check(CODE.equals(PairCode.clean("abcdefghijklmnop")), "the phone's language changes nothing");
        java.util.Locale.setDefault(before);
    }

    /** An older gateway's 8 digits are never sent anywhere. */
    private static void anythingElseIsNoCode() {
        for (String typed : new String[] {"", "12345678", CODE + "Q", CODE.substring(1), "ABCDEFGHIJKLMNO1", "ÅBCDEFGHIJKLMNOP"}) {
            check(PairCode.clean(typed) == null, "taken as a code: " + typed);
        }
    }

    /** The same values as test_security.py's: if they differ, no phone can pair. */
    private static void theProofAndTheKeyAreTheOnesTheGatewayMakes() throws Exception {
        PairCode code = new PairCode(CODE, SERVER, CLIENT);
        check("d6663cb8f9a8c8b52040c748d699e65a23be80978b3ab18729d49cfc3b3d5e67".equals(hex(code.proof("the-public-key"))), "proof " + hex(code.proof("the-public-key")));
        check("451be864803ca3f2761dacab78bba3421dd6462f20b310501b42b3e3584402b5".equals(hex(code.frameKey())), "frame key " + hex(code.frameKey()));
    }

    private static void theProofCoversTheCodeTheNoncesAndTheKey() throws Exception {
        String proof = hex(new PairCode(CODE, SERVER, CLIENT).proof("key"));
        check(!proof.equals(hex(new PairCode(CODE, SERVER, CLIENT).proof("another"))), "another key");
        check(!proof.equals(hex(new PairCode("B" + CODE.substring(1), SERVER, CLIENT).proof("key"))), "another code");
        check(!proof.equals(hex(new PairCode(CODE, CLIENT, CLIENT).proof("key"))), "another gateway nonce");
        check(!proof.equals(hex(new PairCode(CODE, SERVER, SERVER).proof("key"))), "another phone nonce");
    }

    private static String hex(byte[] bytes) {
        StringBuilder b = new StringBuilder();
        for (byte x : bytes) b.append(String.format("%02x", x));
        return b.toString();
    }

    private static void check(boolean ok, String what) {
        checks++;
        if (!ok) throw new AssertionError(what);
    }
}
