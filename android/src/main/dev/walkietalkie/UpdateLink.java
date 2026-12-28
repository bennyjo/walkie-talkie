package dev.walkietalkie;

/**
 * Which list connection an update is using. A turned phone can leave the old screen's
 * connection open after the fingerprint; that drop must not reset a download the new screen is fetching.
 * Plain Java, so android/build.sh --test runs it.
 */
final class UpdateLink {
    private Object current;

    void use(Object link) {
        current = link;
    }

    /** Resets the update only when closed is the connection in use. A null drop is not one. */
    void lost(Object closed, Runnable reset) {
        if (closed != null && current == closed) reset.run();
    }
}
