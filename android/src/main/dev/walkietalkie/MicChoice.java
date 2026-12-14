package dev.walkietalkie;

/**
 * Plain Java, so android/build.sh --test can run it. The mic chosen in the app, and the routes that choice
 * allows: which input the app may send from, where a reply may play, whether the call needs Android's call
 * mode, and whether talking over a reply counts.
 *
 * <ul>
 *   <li>USB: the mic's USB receiver, with replies in Bluetooth headphones. Media quality.
 *   <li>HEADSET: the Bluetooth headphones' own mic, with replies in them too. That takes Android's call mode,
 *       which drops the headphones to call quality, so only this choice uses it.
 *   <li>PHONE: the phone's own mic, with replies in Bluetooth headphones, or on the phone's speaker when none
 *       are connected. On the speaker, talking over a reply is off: the speaker is next to the mic, so the
 *       reply would be heard as a voice.
 * </ul>
 *
 * The app offers only the choices whose device is connected now: USB while a USB input is there, HEADSET while
 * Android offers a Bluetooth headset as a call's device, and PHONE always. A saved choice whose device isn't
 * connected is kept, and sends nothing until its device is back.
 *
 * One setting widens where replies play: with "speak replies on the phone's speaker without headphones" on,
 * the USB choice, and the headphones' mic choice with no headset to call through, also play on the phone's
 * speaker when no headphones are connected, Bluetooth or wired. Wired headphones only stop the setting: replies
 * never play in them. A USB headset counts as headphones only when the USB mic isn't the choice, since with it
 * chosen that output is the mic's own device. That's the phone's mic path's speaker output, with talk-over off.
 * The setting changes no mic rule: what is sent is the same with it on or off.
 *
 * Any other route sends nothing and plays no reply, as before: the phone's mic is never sent unless it's the
 * choice, and its speaker plays a reply only when no headphones are there and either the phone's mic is the
 * choice or that setting is on.
 */
final class MicChoice {
    static final int USB = 0;
    static final int HEADSET = 1;
    static final int PHONE = 2;
    static final int DEFAULT = USB;

    // AudioDeviceInfo's types, which this class can't name without Android.
    static final int BUILTIN_SPEAKER = 2;
    static final int WIRED_HEADSET = 3;
    static final int WIRED_HEADPHONES = 4;
    static final int BLUETOOTH_SCO = 7;
    static final int USB_DEVICE = 11;
    static final int BUILTIN_MIC = 15;
    static final int USB_HEADSET = 22;
    static final int BLE_HEADSET = 26;

    static final int[] USB_MICS = {USB_DEVICE, USB_HEADSET};
    /** A headset as the call's device, LE Audio first, since it sounds better than the classic call link. */
    static final int[] HEADSET_ROUTES = {BLE_HEADSET, BLUETOOTH_SCO};
    static final int[] PHONE_MICS = {BUILTIN_MIC};
    static final int[] PHONE_SPEAKER = {BUILTIN_SPEAKER};
    /** Wired outputs that count as headphones, so Speaker replies stays off while one is connected. */
    static final int[] WIRED = {WIRED_HEADSET, WIRED_HEADPHONES};

    /** What a call does with one choice and the devices connected now. */
    static final class Plan {
        final int choice;
        /** Android's call mode, with callDevice as the call's device. */
        final boolean call;
        final int callDevice;
        /** The inputs this choice may send from, the first present one preferred. */
        final int[] mics;
        /** The outputs a reply may play on, the first present one preferred. */
        final int[] outputs;
        final boolean talkOver;

        private Plan(int choice, boolean call, int callDevice, int[] mics, int[] outputs, boolean talkOver) {
            this.choice = choice;
            this.call = call;
            this.callDevice = callDevice;
            this.mics = mics;
            this.outputs = outputs;
            this.talkOver = talkOver;
        }

        /** The phone's speaker plays replies: no headphones, and the phone's mic or the speaker setting. */
        boolean onSpeaker() {
            return outputs == PHONE_SPEAKER;
        }
    }

    private MicChoice() {}

    static int valid(int choice) {
        return choice == HEADSET || choice == PHONE ? choice : USB;
    }

    /**
     * The choices whose device is connected now, in the order the app lists them, given the types of the
     * inputs connected now and of the devices Android offers as a call's device. The phone's mic is always there.
     */
    static int[] offered(int[] inputs, int[] callDevices) {
        boolean usb = first(USB_MICS, inputs) >= 0;
        boolean headset = first(HEADSET_ROUTES, callDevices) >= 0;
        int[] choices = new int[1 + (usb ? 1 : 0) + (headset ? 1 : 0)];
        int i = 0;
        if (usb) choices[i++] = USB;
        if (headset) choices[i++] = HEADSET;
        choices[i] = PHONE;
        return choices;
    }

    /**
     * The plan for a choice, given the types of the inputs and outputs connected now, and of the devices
     * Android offers as a call's device. With speakerReplies, replies also play on the phone's speaker for any
     * choice that isn't in a call, when no headphones, Bluetooth or wired, are connected.
     */
    static Plan plan(int choice, int[] inputs, int[] outputs, int[] callDevices, boolean speakerReplies) {
        boolean speaker = speakerReplies && first(EarbudRoutes.TYPES, outputs) < 0 && !wiredHeadphones(choice, outputs);
        switch (valid(choice)) {
            case HEADSET: {
                int device = first(HEADSET_ROUTES, callDevices);
                // No headset to call through: nothing may be sent, and replies still go to any headphones.
                if (device < 0) {
                    return speaker ? new Plan(HEADSET, false, -1, new int[0], PHONE_SPEAKER, false)
                            : new Plan(HEADSET, false, -1, new int[0], EarbudRoutes.TYPES, true);
                }
                int[] only = {device};
                return new Plan(HEADSET, true, device, only, only, true);
            }
            case PHONE:
                if (first(EarbudRoutes.TYPES, outputs) >= 0) {
                    return new Plan(PHONE, false, -1, PHONE_MICS, EarbudRoutes.TYPES, true);
                }
                return new Plan(PHONE, false, -1, PHONE_MICS, PHONE_SPEAKER, false);
            default:
                return speaker ? new Plan(USB, false, -1, USB_MICS, PHONE_SPEAKER, false)
                        : new Plan(USB, false, -1, USB_MICS, EarbudRoutes.TYPES, true);
        }
    }

    /** Whether wired headphones are connected, which keep Speaker replies off. A USB headset is the USB mic's own. */
    static boolean wiredHeadphones(int choice, int[] outputs) {
        return first(WIRED, outputs) >= 0 || (valid(choice) != USB && contains(outputs, USB_HEADSET));
    }

    /**
     * Whether a stream's route is one the plan allows. A route can lag behind a device's removal, so a device
     * of an allowed type must also still be there.
     */
    static boolean allowed(int[] allowedTypes, int routed, int[] present) {
        return contains(allowedTypes, routed) && first(allowedTypes, present) >= 0;
    }

    /** The first of the wanted types that's present, or -1. */
    static int first(int[] wanted, int[] present) {
        for (int type : wanted) {
            if (contains(present, type)) return type;
        }
        return -1;
    }

    static boolean contains(int[] types, int type) {
        for (int t : types) {
            if (t == type) return true;
        }
        return false;
    }
}
