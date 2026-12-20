package dev.walkietalkie;

import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.MessageDigest;
import java.util.Locale;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

/**
 * The code from the Mac's screen, as a key for one pairing. The code itself is never sent: the phone
 * proves it knows it, and the token comes back sealed under a key made from it. The gateway's phone.py
 * says why that holds against a device in between. Plain Java, so android/build.sh --test runs it.
 */
final class PairCode {
    static final int LETTERS = 16;

    private final byte[] secret;
    private final String nonces;

    /** code is what clean gave. The nonces are the gateway's and this phone's, fresh for this connection. */
    PairCode(String code, String serverNonce, String clientNonce) throws GeneralSecurityException {
        secret = MessageDigest.getInstance("SHA-256").digest(("walkie-pair|" + code).getBytes(StandardCharsets.US_ASCII));
        nonces = serverNonce + "|" + clientNonce;
    }

    /** The code in what was typed, in either case and with any dashes or spaces, or null if it can't be one. */
    static String clean(String typed) {
        String code = typed.replaceAll("[-\\s]", "").toUpperCase(Locale.ROOT);
        return code.matches("[A-Z]{" + LETTERS + "}") ? code : null;
    }

    /** Proves that this phone knows the code, and that this public key is the one it sent. */
    byte[] proof(String publicKey) throws GeneralSecurityException {
        return mac("pair|" + nonces + "|" + publicKey);
    }

    /** Seals the gateway's answer, so only whoever knows the code can make it or read it. */
    byte[] frameKey() throws GeneralSecurityException {
        return mac("frames|" + nonces);
    }

    private byte[] mac(String message) throws GeneralSecurityException {
        Mac hmac = Mac.getInstance("HmacSHA256");
        hmac.init(new SecretKeySpec(secret, "HmacSHA256"));
        return hmac.doFinal(message.getBytes(StandardCharsets.UTF_8));
    }
}
