package org.json;

import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Stands in for Android's, whose android.jar copy can't run: just enough for pairing's messages, which
 * are flat and hold only strings. Only android/build.sh --test uses it, and the app never holds it.
 */
public class JSONObject {
    private static final String STRING = "\"((?:[^\"\\\\]|\\\\[\"\\\\/])*)\"";
    private static final Pattern FIELD = Pattern.compile("\\s*" + STRING + "\\s*:\\s*" + STRING + "\\s*(,|$)");

    private final Map<String, Object> fields = new LinkedHashMap<>();

    public JSONObject() { }

    public JSONObject(String text) throws JSONException {
        String all = text.trim();
        if (!all.startsWith("{") || !all.endsWith("}")) throw new JSONException("not an object: " + text);
        String inside = all.substring(1, all.length() - 1);
        Matcher field = FIELD.matcher(inside);
        int at = 0;
        while (at < inside.length()) {
            if (!field.find(at) || field.start() != at) throw new JSONException("can't read: " + text);
            fields.put(unescaped(field.group(1)), unescaped(field.group(2)));
            at = field.end();
        }
    }

    public JSONObject put(String name, Object value) throws JSONException {
        fields.put(name, value);
        return this;
    }

    public JSONObject put(String name, long value) throws JSONException {
        return put(name, (Object) value);
    }

    public String getString(String name) throws JSONException {
        Object value = fields.get(name);
        if (value == null) throw new JSONException("no " + name);
        return value.toString();
    }

    public long getLong(String name) throws JSONException {
        return Long.parseLong(getString(name));
    }

    public String optString(String name) {
        Object value = fields.get(name);
        return value == null ? "" : value.toString();
    }

    public long optLong(String name) {
        Object value = fields.get(name);
        return value instanceof Long ? (Long) value : 0;
    }

    public int optInt(String name) {
        return (int) optLong(name);
    }

    public Set<String> keySet() {
        return fields.keySet();
    }

    @Override public String toString() {
        StringBuilder b = new StringBuilder("{");
        for (Map.Entry<String, Object> field : fields.entrySet()) {
            if (b.length() > 1) b.append(',');
            b.append(escaped(field.getKey())).append(':').append(escaped(field.getValue().toString()));
        }
        return b.append('}').toString();
    }

    /** As Android's does, with the slash escaped too. */
    private static String escaped(String text) {
        return '"' + text.replace("\\", "\\\\").replace("\"", "\\\"").replace("/", "\\/") + '"';
    }

    private static String unescaped(String text) {
        return text.replaceAll("\\\\(.)", "$1");
    }
}
