package org.json;

/** Stands in for Android's, whose android.jar copy can't run. Only android/build.sh --test uses it. */
public class JSONException extends Exception {
    private static final long serialVersionUID = 1L;

    public JSONException(String message) {
        super(message);
    }
}
