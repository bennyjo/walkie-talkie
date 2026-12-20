package dev.walkietalkie;

import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.MessageDigest;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;
import javax.crypto.Cipher;
import javax.crypto.Mac;
import javax.crypto.spec.GCMParameterSpec;
import javax.crypto.spec.SecretKeySpec;
import org.json.JSONObject;

/**
 * The app's own GatewayLink.pair against a gateway made here, over loopback, with no device:
 * android/build.sh --test runs it. This gateway does its own HMACs and sealing, as security.py does, so
 * a mistake in the app's isn't repeated here.
 */
public final class PairExchangeTest {
    private static final int CONTROL = 1, SPEECH = 3, SEALED = 4;
    private static final int PHONE_TO_GATEWAY = 1, GATEWAY_TO_PHONE = 2;
    private static final String CODE = "ABCDEFGHIJKLMNOP", KEY = "the/public+key==", TOKEN = "ab".repeat(32);
    private static final String NONCE = "0123456789abcdef".repeat(2);
    private static int checks;

    /** One frame to answer the phone's proof with. */
    private interface Answer {
        byte[] to(JSONObject proof) throws Exception;
    }

    /** What pair gave, and every byte the phone sent until it closed the connection. */
    private static final class Outcome {
        String token;
        Exception refused;
        byte[] sent;
    }

    public static void main(String[] args) throws Exception {
        theRightAnswerGivesTheToken();
        onlyTheProofGoesOut();
        anUnsealedAnswerIsRefused();
        anAnswerSealedAnyOtherWayIsRefused();
        aNonceThatIsNotOneGetsNoProof();
        System.out.println("PairExchangeTest: " + checks + " checks passed");
    }

    private static void theRightAnswerGivesTheToken() throws Exception {
        Outcome o = pair(NONCE, PairExchangeTest::rightAnswer);
        check(TOKEN.equals(o.token), "no token: " + o.refused);
    }

    /** One message, with these four fields and nothing else, so the typed code can't be in it. */
    private static void onlyTheProofGoesOut() throws Exception {
        String last = "";
        for (Answer answer : new Answer[] {PairExchangeTest::rightAnswer, p -> frame(CONTROL, paired())}) {
            byte[] sent = pair(NONCE, answer).sent;
            ByteBuffer in = ByteBuffer.wrap(sent);
            byte[] body = new byte[in.getInt()];
            check(in.get() == CONTROL, "the proof's type");
            in.get(body);
            check(!in.hasRemaining(), "more than one message went out");
            JSONObject proof = new JSONObject(new String(body, StandardCharsets.UTF_8));
            check(proof.keySet().equals(Set.of("t", "nonce", "key", "mac")), "the proof's fields: " + proof.keySet());
            check("pair-proof".equals(proof.getString("t")) && KEY.equals(proof.getString("key")), "the proof's type and key");
            String mine = proof.getString("nonce");
            check(mine.matches("[0-9a-f]{32}") && !mine.equals(last), "the phone's nonce isn't fresh: " + mine);
            last = mine;
            String mac = hex(hmac(secret(CODE), "pair|" + NONCE + "|" + mine + "|" + KEY));
            check(mac.equals(proof.getString("mac")), "the proof doesn't cover the nonces and the key");
            check(!new String(sent, StandardCharsets.ISO_8859_1).toUpperCase(Locale.ROOT).contains(CODE), "the code went out");
        }
    }

    private static void anUnsealedAnswerIsRefused() throws Exception {
        refused("plain", p -> frame(CONTROL, paired()));
        refused("plain, with its type in front as a sealed one has", p -> frame(CONTROL, typed(CONTROL, paired())));
        refused("plain, marked as sealed", p -> frame(SEALED, typed(CONTROL, paired())));
    }

    private static void anAnswerSealedAnyOtherWayIsRefused() throws Exception {
        refused("under another code", p -> sealed(frameKey("BBBBBBBBBBBBBBBB", p), GATEWAY_TO_PHONE, 1, typed(CONTROL, paired())));
        refused("under the proof", p -> sealed(unhex(p.getString("mac")), GATEWAY_TO_PHONE, 1, typed(CONTROL, paired())));
        refused("as the phone's own", p -> sealed(frameKey(CODE, p), PHONE_TO_GATEWAY, 1, typed(CONTROL, paired())));
        refused("as a second frame", p -> sealed(frameKey(CODE, p), GATEWAY_TO_PHONE, 2, typed(CONTROL, paired())));
        refused("as another type", p -> sealed(frameKey(CODE, p), GATEWAY_TO_PHONE, 1, typed(SPEECH, paired())));
        refused("with nothing in it", p -> sealed(frameKey(CODE, p), GATEWAY_TO_PHONE, 1, new byte[0]));
        refused("then changed", p -> {
            byte[] answer = rightAnswer(p);
            answer[answer.length - 1] ^= 1;
            return answer;
        });
    }

    /** A longer one could hold another key, and the phone's proof would cover that one too. */
    private static void aNonceThatIsNotOneGetsNoProof() throws Exception {
        for (String nonce : new String[] {"", NONCE.substring(1), NONCE + "0", NONCE.replace('f', 'g'), NONCE.replace('0', '|'),
                NONCE + "|" + NONCE + "|another-key", " " + NONCE.substring(1), "\u0660".repeat(32)}) {
            Outcome o = pair(nonce, PairExchangeTest::rightAnswer);
            check(o.refused instanceof GeneralSecurityException, "taken as a nonce: " + nonce + ", " + o.refused);
            check(o.sent.length == 0, "answered the nonce " + nonce);
        }
    }

    private static void refused(String how, Answer answer) throws Exception {
        Outcome o = pair(NONCE, answer);
        check(o.token == null && o.refused instanceof GeneralSecurityException, "took an answer " + how + ": " + o.refused);
    }

    /** One pairing with CODE, through a gateway that sends this nonce and this answer. */
    private static Outcome pair(String nonce, Answer answer) throws Exception {
        Outcome o = new Outcome();
        try (ServerSocket server = new ServerSocket(0, 1, InetAddress.getByName("127.0.0.1"))) {
            server.setSoTimeout(5000);
            CompletableFuture<byte[]> gateway = new CompletableFuture<>();
            Thread thread = new Thread(() -> {
                try {
                    gateway.complete(serve(server, nonce, answer));
                } catch (Throwable e) {
                    gateway.completeExceptionally(e);
                }
            }, "gateway");
            thread.start();
            try {
                o.token = GatewayLink.pair(null, "127.0.0.1", server.getLocalPort(), CODE, KEY);
            } catch (Exception e) {
                o.refused = e;
            }
            o.sent = gateway.get(10, TimeUnit.SECONDS);
        }
        return o;
    }

    private static byte[] serve(ServerSocket server, String nonce, Answer answer) throws Exception {
        ByteArrayOutputStream sent = new ByteArrayOutputStream();
        try (Socket s = server.accept()) {
            s.setSoTimeout(5000);
            s.getOutputStream().write(frame(CONTROL, utf8(new JSONObject().put("t", "challenge").put("nonce", nonce).toString())));
            DataInputStream in = new DataInputStream(s.getInputStream());
            int first = in.read();
            if (first < 0) return new byte[0]; // it closed without a word
            byte[] header = new byte[5];
            header[0] = (byte) first;
            in.readFully(header, 1, 4);
            byte[] body = new byte[ByteBuffer.wrap(header).getInt()];
            in.readFully(body);
            sent.write(header);
            sent.write(body);
            s.getOutputStream().write(answer.to(new JSONObject(new String(body, StandardCharsets.UTF_8))));
            sent.write(in.readAllBytes()); // until the phone closes
        }
        return sent.toByteArray();
    }

    private static byte[] rightAnswer(JSONObject proof) throws Exception {
        return sealed(frameKey(CODE, proof), GATEWAY_TO_PHONE, 1, typed(CONTROL, paired()));
    }

    private static byte[] paired() throws Exception {
        return utf8(new JSONObject().put("t", "paired").put("token", TOKEN).toString());
    }

    private static byte[] frame(int type, byte[] payload) {
        return ByteBuffer.allocate(5 + payload.length).putInt(payload.length).put((byte) type).put(payload).array();
    }

    private static byte[] typed(int type, byte[] payload) {
        return ByteBuffer.allocate(1 + payload.length).put((byte) type).put(payload).array();
    }

    private static byte[] sealed(byte[] key, int direction, long count, byte[] plain) throws Exception {
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        byte[] iv = ByteBuffer.allocate(12).putInt(direction).putLong(count).array();
        cipher.init(Cipher.ENCRYPT_MODE, new SecretKeySpec(key, "AES"), new GCMParameterSpec(128, iv));
        return frame(SEALED, cipher.doFinal(plain));
    }

    private static byte[] frameKey(String code, JSONObject proof) throws Exception {
        return hmac(secret(code), "frames|" + NONCE + "|" + proof.getString("nonce"));
    }

    private static byte[] secret(String code) throws Exception {
        return MessageDigest.getInstance("SHA-256").digest(utf8("walkie-pair|" + code));
    }

    private static byte[] hmac(byte[] key, String message) throws Exception {
        Mac mac = Mac.getInstance("HmacSHA256");
        mac.init(new SecretKeySpec(key, "HmacSHA256"));
        return mac.doFinal(utf8(message));
    }

    private static byte[] utf8(String text) {
        return text.getBytes(StandardCharsets.UTF_8);
    }

    private static String hex(byte[] bytes) {
        StringBuilder b = new StringBuilder();
        for (byte x : bytes) b.append(String.format("%02x", x));
        return b.toString();
    }

    private static byte[] unhex(String text) {
        byte[] bytes = new byte[text.length() / 2];
        for (int i = 0; i < bytes.length; i++) bytes[i] = (byte) Integer.parseInt(text.substring(2 * i, 2 * i + 2), 16);
        return bytes;
    }

    private static void check(boolean ok, String what) {
        checks++;
        if (!ok) throw new AssertionError(what);
    }
}
