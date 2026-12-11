package dev.walkietalkie;

import java.io.ByteArrayOutputStream;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.Arrays;

/** Plain Java, with no Android and no test library: android/build.sh --test runs it. Also covers Wav. */
public final class MicChoiceTest {
    private static int checks;

    // AudioDeviceInfo's types.
    private static final int SPEAKER = 2;
    private static final int SCO = 7;
    private static final int A2DP = 8;
    private static final int USB = 11;
    private static final int PHONE_MIC = 15;
    private static final int BLE = 26;

    private static final int[] NONE = {};
    private static final int[] PHONE_ONLY_IN = {PHONE_MIC};
    private static final int[] PHONE_ONLY_OUT = {SPEAKER};
    private static final int[] WITH_USB_IN = {PHONE_MIC, USB};
    private static final int[] WITH_HEADSET_IN = {PHONE_MIC, SCO};
    private static final int[] WITH_EARBUDS_OUT = {SPEAKER, A2DP};
    private static final int[] HEADSET_CALL = {1, SPEAKER, SCO}; // earpiece, speaker, the headset

    public static void main(String[] args) {
        usbMicIsTheDefault();
        onlyConnectedMicsAreOffered();
        aMicIsListedExactlyWhenItsPlanCanSend();
        usbMicSendsOnlyTheUsbRouteAndPlaysOnlyInHeadphones();
        headsetMicTakesCallModeOnlyWithAHeadset();
        headsetMicPrefersLeAudio();
        phoneMicWithHeadphonesKeepsMediaAndTalkOver();
        phoneMicWithoutHeadphonesPlaysOnTheSpeakerWithoutTalkOver();
        aRouteThatOutlivesItsDeviceDoesNotCount();
        speakerRepliesOffChangesNothing();
        speakerRepliesOnPlaysOnTheSpeakerWithoutHeadphones();
        speakerRepliesOnKeepsHeadphonesAndCalls();
        speakerRepliesOnStaysSilentWithWiredHeadphones();
        speakerRepliesOnUsbHeadsetMicPlaysOnTheSpeaker();
        speakerRepliesOnWithWiredOrUsbHeadsetAndBluetoothPlaysInBluetooth();
        wavIsReadResampledAndScaled();
        wavWithAnUnfinishedHeaderReadsToTheEnd();
        notWavIsRefused();
        System.out.println("MicChoiceTest: " + checks + " checks passed");
    }

    private static void usbMicIsTheDefault() {
        check(MicChoice.DEFAULT == MicChoice.USB, "USB is the default");
        check(MicChoice.valid(-1) == MicChoice.USB && MicChoice.valid(9) == MicChoice.USB, "an unknown choice is USB");
        check(MicChoice.valid(MicChoice.PHONE) == MicChoice.PHONE, "a known choice stays");
    }

    private static void onlyConnectedMicsAreOffered() {
        int[] phone = {MicChoice.PHONE};
        check(Arrays.equals(MicChoice.offered(PHONE_ONLY_IN, new int[] {1, SPEAKER}), phone),
                "with nothing connected, only the phone's mic");
        check(Arrays.equals(MicChoice.offered(WITH_HEADSET_IN, HEADSET_CALL),
                new int[] {MicChoice.HEADSET, MicChoice.PHONE}), "headphones with a mic and no USB mic");
        check(Arrays.equals(MicChoice.offered(PHONE_ONLY_IN, new int[] {1, SPEAKER, BLE}),
                new int[] {MicChoice.HEADSET, MicChoice.PHONE}), "LE Audio headphones count as a headset");
        check(Arrays.equals(MicChoice.offered(WITH_USB_IN, new int[] {1, SPEAKER}),
                new int[] {MicChoice.USB, MicChoice.PHONE}), "a USB mic with headphones that have no mic");
        check(Arrays.equals(MicChoice.offered(new int[] {PHONE_MIC, 22}, HEADSET_CALL),
                new int[] {MicChoice.USB, MicChoice.HEADSET, MicChoice.PHONE}), "a USB headset and headphones: all three");
        check(MicChoice.offered(NONE, NONE).length == 1, "the phone's mic is offered even unlisted");
    }

    /** For every mix of these devices, the list and the routing rules agree, so they can't drift apart. */
    private static void aMicIsListedExactlyWhenItsPlanCanSend() {
        int[] inputTypes = {1, 3, SCO, USB, 12, PHONE_MIC, 22, BLE};
        int[] callTypes = {1, SPEAKER, 3, SCO, 22, BLE};
        int[] outputTypes = {1, SPEAKER, 3, 4, A2DP, 22, BLE};
        for (int in = 0; in < 1 << inputTypes.length; in++) {
            for (int call = 0; call < 1 << callTypes.length; call++) {
                int[] inputs = subset(inputTypes, in);
                int[] callDevices = subset(callTypes, call);
                int[] offered = MicChoice.offered(inputs, callDevices);
                check(MicChoice.contains(offered, MicChoice.PHONE), "the phone's mic is always listed");
                for (int choice : new int[] {MicChoice.USB, MicChoice.HEADSET}) {
                    MicChoice.Plan plan = MicChoice.plan(choice, inputs, WITH_EARBUDS_OUT, callDevices, false);
                    boolean canSend = MicChoice.first(plan.mics, plan.call ? callDevices : inputs) >= 0;
                    check(plan.choice == choice, "a missing mic never moves to another");
                    check(MicChoice.contains(offered, choice) == canSend, "listed exactly when its plan can send");
                }
                for (int out = 0; out < 1 << outputTypes.length; out++) {
                    settingChangesOnlyWhereRepliesPlay(inputs, subset(outputTypes, out), callDevices);
                }
            }
        }
    }

    /** The setting never changes what is sent. A speaker plan has no talk-over and no earbuds or wired headphones. */
    private static void settingChangesOnlyWhereRepliesPlay(int[] inputs, int[] outputs, int[] callDevices) {
        for (int choice : new int[] {MicChoice.USB, MicChoice.HEADSET, MicChoice.PHONE}) {
            MicChoice.Plan on = MicChoice.plan(choice, inputs, outputs, callDevices, true);
            MicChoice.Plan off = MicChoice.plan(choice, inputs, outputs, callDevices, false);
            check(Arrays.equals(on.mics, off.mics) && on.call == off.call && on.callDevice == off.callDevice,
                    "the setting changes no mic, call mode or call device");
            if (!on.onSpeaker()) continue;
            check(!on.talkOver, "a speaker plan has talk-over off");
            check(MicChoice.first(EarbudRoutes.TYPES, outputs) < 0, "a speaker plan has no Bluetooth earbuds connected");
            if (choice != MicChoice.PHONE) {
                check(!MicChoice.contains(outputs, 3) && !MicChoice.contains(outputs, 4),
                        "a speaker plan of the USB or headphones' mic has no 3.5 mm headphones connected");
            }
        }
    }

    private static int[] subset(int[] types, int mask) {
        int[] picked = new int[Integer.bitCount(mask)];
        for (int i = 0, n = 0; i < types.length; i++) {
            if ((mask & 1 << i) != 0) picked[n++] = types[i];
        }
        return picked;
    }

    private static void usbMicSendsOnlyTheUsbRouteAndPlaysOnlyInHeadphones() {
        MicChoice.Plan plan = MicChoice.plan(MicChoice.USB, WITH_USB_IN, WITH_EARBUDS_OUT, HEADSET_CALL, false);
        check(!plan.call && plan.talkOver && !plan.onSpeaker(), "USB is media, with talk-over");
        check(MicChoice.allowed(plan.mics, USB, WITH_USB_IN), "the USB route is sent");
        check(!MicChoice.allowed(plan.mics, PHONE_MIC, WITH_USB_IN), "the phone's mic isn't sent");
        check(MicChoice.allowed(plan.outputs, A2DP, WITH_EARBUDS_OUT), "replies play in the earbuds");
        check(!MicChoice.allowed(plan.outputs, SPEAKER, WITH_EARBUDS_OUT), "never on the speaker");

        MicChoice.Plan bare = MicChoice.plan(MicChoice.USB, PHONE_ONLY_IN, PHONE_ONLY_OUT, NONE, false);
        check(!MicChoice.allowed(bare.mics, PHONE_MIC, PHONE_ONLY_IN), "no USB mic: nothing is sent");
        check(!MicChoice.allowed(bare.outputs, SPEAKER, PHONE_ONLY_OUT), "no earbuds: replies are silent");
    }

    private static void headsetMicTakesCallModeOnlyWithAHeadset() {
        MicChoice.Plan plan = MicChoice.plan(MicChoice.HEADSET, WITH_HEADSET_IN, WITH_EARBUDS_OUT, HEADSET_CALL, false);
        check(plan.call && plan.callDevice == SCO && plan.talkOver, "a headset takes call mode");
        check(MicChoice.allowed(plan.mics, SCO, WITH_HEADSET_IN), "the headset's mic is sent");
        check(!MicChoice.allowed(plan.mics, PHONE_MIC, WITH_HEADSET_IN), "a call on the phone's mic isn't sent");
        check(MicChoice.allowed(plan.outputs, SCO, new int[] {SPEAKER, A2DP, SCO}), "replies play on the call");
        check(!MicChoice.allowed(plan.outputs, SPEAKER, new int[] {SPEAKER, SCO}), "a call on the speaker is silent");

        MicChoice.Plan none = MicChoice.plan(MicChoice.HEADSET, PHONE_ONLY_IN, WITH_EARBUDS_OUT, new int[] {1, SPEAKER}, false);
        check(!none.call, "no headset to call through: no call mode");
        check(!MicChoice.allowed(none.mics, PHONE_MIC, PHONE_ONLY_IN), "and nothing is sent");
        check(MicChoice.allowed(none.outputs, A2DP, WITH_EARBUDS_OUT), "replies still reach headphones with no mic");
    }

    private static void headsetMicPrefersLeAudio() {
        MicChoice.Plan plan = MicChoice.plan(MicChoice.HEADSET, new int[] {PHONE_MIC, BLE, SCO},
                new int[] {SPEAKER, BLE}, new int[] {SPEAKER, SCO, BLE}, false);
        check(plan.call && plan.callDevice == BLE, "LE Audio is the call's device when there is one");
        check(!MicChoice.allowed(plan.mics, SCO, new int[] {BLE, SCO}), "only the chosen call route counts");
    }

    private static void phoneMicWithHeadphonesKeepsMediaAndTalkOver() {
        MicChoice.Plan plan = MicChoice.plan(MicChoice.PHONE, WITH_HEADSET_IN, WITH_EARBUDS_OUT, HEADSET_CALL, false);
        check(!plan.call && plan.talkOver && !plan.onSpeaker(), "the phone's mic with headphones is media, with talk-over");
        check(MicChoice.allowed(plan.mics, PHONE_MIC, WITH_HEADSET_IN), "the phone's mic is sent");
        check(!MicChoice.allowed(plan.mics, SCO, WITH_HEADSET_IN), "the headset's mic isn't");
        check(MicChoice.allowed(plan.outputs, A2DP, WITH_EARBUDS_OUT), "replies play in the headphones");
        check(!MicChoice.allowed(plan.outputs, SPEAKER, WITH_EARBUDS_OUT), "not on the speaker while they're there");
    }

    private static void phoneMicWithoutHeadphonesPlaysOnTheSpeakerWithoutTalkOver() {
        MicChoice.Plan plan = MicChoice.plan(MicChoice.PHONE, PHONE_ONLY_IN, PHONE_ONLY_OUT, new int[] {1, SPEAKER}, false);
        check(!plan.call && plan.onSpeaker() && !plan.talkOver, "phone only: speaker, and no talk-over");
        check(MicChoice.allowed(plan.mics, PHONE_MIC, PHONE_ONLY_IN), "the phone's mic is sent");
        check(MicChoice.allowed(plan.outputs, SPEAKER, PHONE_ONLY_OUT), "replies play on the speaker");
        check(!MicChoice.allowed(plan.outputs, 1, new int[] {1, SPEAKER}), "not on the earpiece");
    }

    private static void aRouteThatOutlivesItsDeviceDoesNotCount() {
        MicChoice.Plan plan = MicChoice.plan(MicChoice.USB, WITH_USB_IN, WITH_EARBUDS_OUT, NONE, false);
        check(!MicChoice.allowed(plan.mics, USB, PHONE_ONLY_IN), "a USB route with the USB mic gone isn't sent");
        check(!MicChoice.allowed(plan.outputs, A2DP, PHONE_ONLY_OUT), "an earbud route with the earbuds gone is silent");
    }

    /** Off, every choice plays as before: silent on the speaker unless it's the phone's mic. */
    private static void speakerRepliesOffChangesNothing() {
        for (int choice : new int[] {MicChoice.USB, MicChoice.HEADSET}) {
            MicChoice.Plan plan = MicChoice.plan(choice, WITH_USB_IN, PHONE_ONLY_OUT, new int[] {1, SPEAKER}, false);
            check(!plan.onSpeaker() && plan.talkOver, "off: no speaker plan for a mic that isn't the phone's");
            check(!MicChoice.allowed(plan.outputs, SPEAKER, PHONE_ONLY_OUT), "off: replies are silent with no headphones");
        }
        MicChoice.Plan phone = MicChoice.plan(MicChoice.PHONE, PHONE_ONLY_IN, PHONE_ONLY_OUT, NONE, false);
        check(phone.onSpeaker() && !phone.talkOver, "off: the phone's mic still plays on the speaker");
    }

    /** On, with no headphones, any mic's replies play on the speaker with talk-over off, and the mic rules hold. */
    private static void speakerRepliesOnPlaysOnTheSpeakerWithoutHeadphones() {
        MicChoice.Plan usb = MicChoice.plan(MicChoice.USB, WITH_USB_IN, PHONE_ONLY_OUT, new int[] {1, SPEAKER}, true);
        check(!usb.call && usb.onSpeaker() && !usb.talkOver, "on: USB mic replies play on the speaker, talk-over off");
        check(MicChoice.allowed(usb.outputs, SPEAKER, PHONE_ONLY_OUT), "on: the speaker route is allowed");
        check(!MicChoice.allowed(usb.outputs, 1, new int[] {1, SPEAKER}), "on: not the earpiece");
        check(MicChoice.allowed(usb.mics, USB, WITH_USB_IN), "on: the USB mic is still what is sent");
        check(!MicChoice.allowed(usb.mics, PHONE_MIC, WITH_USB_IN), "on: the phone's mic is still not sent");

        MicChoice.Plan noMic = MicChoice.plan(MicChoice.USB, PHONE_ONLY_IN, PHONE_ONLY_OUT, NONE, true);
        check(!MicChoice.allowed(noMic.mics, PHONE_MIC, PHONE_ONLY_IN), "on: no USB mic still sends nothing");

        MicChoice.Plan headset = MicChoice.plan(MicChoice.HEADSET, PHONE_ONLY_IN, PHONE_ONLY_OUT, new int[] {1, SPEAKER}, true);
        check(!headset.call && headset.onSpeaker() && !headset.talkOver, "on: no headset to call through plays on the speaker");
        check(!MicChoice.allowed(headset.mics, PHONE_MIC, PHONE_ONLY_IN), "on: and still sends nothing");

        MicChoice.Plan phone = MicChoice.plan(MicChoice.PHONE, PHONE_ONLY_IN, PHONE_ONLY_OUT, NONE, true);
        check(phone.onSpeaker() && !phone.talkOver, "on: the phone's mic is as before");
    }

    /** On, headphones still win, and a headset's call still plays in the call, never on the speaker. */
    private static void speakerRepliesOnKeepsHeadphonesAndCalls() {
        for (int choice : new int[] {MicChoice.USB, MicChoice.HEADSET, MicChoice.PHONE}) {
            MicChoice.Plan plan = MicChoice.plan(choice, WITH_HEADSET_IN, WITH_EARBUDS_OUT, HEADSET_CALL, true);
            boolean call = choice == MicChoice.HEADSET;
            check(plan.call == call && !plan.onSpeaker() && plan.talkOver, "on: headphones keep media or the call, with talk-over");
            check(!MicChoice.allowed(plan.outputs, SPEAKER, WITH_EARBUDS_OUT), "on: not the speaker while they're there");
        }
        MicChoice.Plan usb = MicChoice.plan(MicChoice.USB, WITH_USB_IN, WITH_EARBUDS_OUT, NONE, true);
        check(MicChoice.allowed(usb.outputs, A2DP, WITH_EARBUDS_OUT), "on: earbuds still play replies");
    }

    /** On, wired headphones count as headphones: plans are as with the setting off, and nothing plays in them. */
    private static void speakerRepliesOnStaysSilentWithWiredHeadphones() {
        for (int wired : new int[] {3, 4, 22}) {
            int[] out = {SPEAKER, wired};
            for (int choice : new int[] {MicChoice.USB, MicChoice.HEADSET, MicChoice.PHONE}) {
                if (wired == 22 && choice == MicChoice.USB) continue;
                MicChoice.Plan on = MicChoice.plan(choice, new int[] {PHONE_MIC, wired}, out, new int[] {1, SPEAKER}, true);
                MicChoice.Plan off = MicChoice.plan(choice, new int[] {PHONE_MIC, wired}, out, new int[] {1, SPEAKER}, false);
                check(on.onSpeaker() == off.onSpeaker() && on.talkOver == off.talkOver
                        && Arrays.equals(on.outputs, off.outputs), "on: wired headphones plan as with the setting off");
                check(!MicChoice.allowed(on.outputs, wired, out), "on: no reply in the wired headphones");
                check(MicChoice.wiredHeadphones(choice, out), "wired headphones are reported as such");
                if (choice != MicChoice.PHONE) {
                    check(!MicChoice.allowed(on.outputs, SPEAKER, out), "on: no reply on the speaker");
                }
            }
        }
    }

    /** On, with the USB mic chosen, a USB headset is that mic's own device, so replies play on the speaker. */
    /** On, Bluetooth headphones still take the replies when wired headphones or a USB headset are there too. */
    private static void speakerRepliesOnWithWiredOrUsbHeadsetAndBluetoothPlaysInBluetooth() {
        int[] wiredAndBluetooth = {SPEAKER, 3, A2DP};
        MicChoice.Plan wired = MicChoice.plan(MicChoice.USB, WITH_USB_IN, wiredAndBluetooth, NONE, true);
        check(!wired.onSpeaker() && wired.talkOver && MicChoice.allowed(wired.outputs, A2DP, wiredAndBluetooth),
                "on: wired and Bluetooth headphones: replies play in Bluetooth");
        int[] headsetAndBluetooth = {SPEAKER, 22, A2DP};
        MicChoice.Plan usb = MicChoice.plan(MicChoice.USB, new int[] {PHONE_MIC, 22}, headsetAndBluetooth, NONE, true);
        check(!usb.onSpeaker() && usb.talkOver && MicChoice.allowed(usb.outputs, A2DP, headsetAndBluetooth),
                "on: USB headset and Bluetooth headphones: replies play in Bluetooth");
    }

    private static void speakerRepliesOnUsbHeadsetMicPlaysOnTheSpeaker() {
        int[] in = {PHONE_MIC, 22};
        int[] out = {SPEAKER, 22};
        MicChoice.Plan plan = MicChoice.plan(MicChoice.USB, in, out, new int[] {1, SPEAKER}, true);
        check(plan.onSpeaker() && !plan.talkOver, "on: a USB headset mic's replies play on the speaker");
        check(MicChoice.allowed(plan.outputs, SPEAKER, out), "on: the speaker route is allowed");
        check(!MicChoice.allowed(plan.outputs, 22, out), "on: not in the USB headset");
        check(MicChoice.allowed(plan.mics, 22, in), "on: the USB headset is the mic sent");
        check(!MicChoice.wiredHeadphones(MicChoice.USB, out), "the USB mic's own headset isn't wired headphones");
        check(!MicChoice.wiredHeadphones(MicChoice.USB, PHONE_ONLY_OUT), "no wired headphones with only the speaker");
    }

    private static void wavIsReadResampledAndScaled() {
        short[] in = new short[2400]; // 0.1 s at 24 kHz
        for (int i = 0; i < in.length; i++) in[i] = (short) (i % 2 == 0 ? 20000 : -20000);
        short[] out = Wav.toSpeaker(wav(24000, 2, in, false));
        check(out != null && out.length == 4800, "24 kHz becomes 48 kHz");
        int peak = 0;
        for (short s : out) peak = Math.max(peak, Math.abs((int) s));
        check(Math.abs(peak - 0.4 * 32767) < 2, "the loudest sample sits at the notice's level");
    }

    private static void wavWithAnUnfinishedHeaderReadsToTheEnd() {
        short[] in = new short[1600];
        in[10] = 1000;
        short[] out = Wav.toSpeaker(wav(16000, 1, in, true));
        check(out != null && out.length == 4800, "a data size of 0 reads to the end");
    }

    private static void notWavIsRefused() {
        check(Wav.toSpeaker(new byte[40]) == null, "zeros aren't WAV");
        check(Wav.toSpeaker("RIFF....WAVEdata".getBytes(java.nio.charset.StandardCharsets.US_ASCII)) == null,
                "data before fmt is refused");
    }

    /** A WAV file of one channel's samples, written as {@code channels} identical channels. */
    private static byte[] wav(int rate, int channels, short[] samples, boolean unfinished) {
        ByteBuffer data = ByteBuffer.allocate(samples.length * 2 * channels).order(ByteOrder.LITTLE_ENDIAN);
        for (short s : samples) {
            for (int c = 0; c < channels; c++) data.putShort(s);
        }
        ByteBuffer head = ByteBuffer.allocate(44).order(ByteOrder.LITTLE_ENDIAN);
        head.put("RIFF".getBytes(java.nio.charset.StandardCharsets.US_ASCII)).putInt(36 + data.capacity())
                .put("WAVE".getBytes(java.nio.charset.StandardCharsets.US_ASCII))
                .put("fmt ".getBytes(java.nio.charset.StandardCharsets.US_ASCII)).putInt(16)
                .putShort((short) 1).putShort((short) channels).putInt(rate).putInt(rate * 2 * channels)
                .putShort((short) (2 * channels)).putShort((short) 16)
                .put("data".getBytes(java.nio.charset.StandardCharsets.US_ASCII)).putInt(unfinished ? 0 : data.capacity());
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        out.write(head.array(), 0, 44);
        out.write(data.array(), 0, data.capacity());
        return out.toByteArray();
    }

    private static void check(boolean ok, String what) {
        checks++;
        if (!ok) throw new AssertionError(what);
    }
}
