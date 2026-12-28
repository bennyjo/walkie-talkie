package dev.walkietalkie;

/**
 * A drop from the screen a turn destroyed must not reset the download the new screen is fetching.
 * Source: turning the phone during the update fingerprint prompt must not stall the download.
 * Plain Java, with no Android and no test library: android/build.sh --test runs it.
 */
public final class UpdateLinkTest {
    private static int checks;

    public static void main(String[] args) {
        anOldScreensDropLeavesTheDownload();
        theConnectionInUseDroppingResetsIt();
        aDropOfNothingResetsNothing();
        afterTheConnectionIsClearedItsDropResetsNothing();
        System.out.println("UpdateLinkTest: " + checks + " checks passed");
    }

    /** The new screen has taken over, so the old screen closing must not fail the download. */
    private static void anOldScreensDropLeavesTheDownload() {
        UpdateLink link = new UpdateLink();
        Object old = new Object();
        Object newer = new Object();
        link.use(old);
        link.use(newer);
        int resets = resets(link, old);
        check(resets == 0, "an old screen's drop reset the download " + resets + " times");
    }

    /** The connection that is fetching the file dropping does fail the download, once. */
    private static void theConnectionInUseDroppingResetsIt() {
        UpdateLink link = new UpdateLink();
        Object current = new Object();
        link.use(current);
        int resets = resets(link, current);
        check(resets == 1, "the connection in use dropped and the download reset " + resets + " times");
    }

    private static void aDropOfNothingResetsNothing() {
        UpdateLink link = new UpdateLink();
        link.use(new Object());
        int resets = resets(link, null);
        check(resets == 0, "a drop of nothing reset the download");
    }

    /** stopBrowse clears the connection it closed, so a late report of that drop is not a new failure. */
    private static void afterTheConnectionIsClearedItsDropResetsNothing() {
        UpdateLink link = new UpdateLink();
        Object closed = new Object();
        link.use(closed);
        link.use(null);
        int resets = resets(link, closed);
        check(resets == 0, "a cleared connection's drop reset the download");
    }

    private static int resets(UpdateLink link, Object closed) {
        int[] times = {0};
        link.lost(closed, () -> times[0]++);
        return times[0];
    }

    private static void check(boolean held, String why) {
        if (!held) throw new AssertionError(why);
        checks++;
    }
}
