package selfheal;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import com.google.gson.JsonPrimitive;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** JSON for the pipe (Gson): what is sent, what is read, and a value given to the page as a plain Java value. */
final class Json {
    private static final Gson GSON = new GsonBuilder().serializeNulls().disableHtmlEscaping()
            .serializeSpecialFloatingPointValues().create();

    private Json() {
    }

    static String write(Object value) {
        return GSON.toJson(value);
    }

    static JsonElement parse(String text) {
        return JsonParser.parseString(text);
    }

    /** {key: value, ...} in the order given. */
    static Map<String, Object> object(Object... pairs) {
        Map<String, Object> found = new LinkedHashMap<>();
        for (int i = 0; i + 1 < pairs.length; i += 2) {
            found.put(String.valueOf(pairs[i]), pairs[i + 1]);
        }
        return found;
    }

    static String string(JsonObject object, String key) {
        JsonElement value = object == null ? null : object.get(key);
        return value == null || value.isJsonNull() ? null : value.getAsString();
    }

    /** A JSON value as Java's own (a Map, List, Double, String, Boolean or null): an argument for a page script. */
    static Object plain(JsonElement value) {
        if (value == null || value.isJsonNull()) {
            return null;
        }
        if (value.isJsonObject()) {
            Map<String, Object> found = new LinkedHashMap<>();
            for (Map.Entry<String, JsonElement> entry : ((JsonObject) value).entrySet()) {
                found.put(entry.getKey(), plain(entry.getValue()));
            }
            return found;
        }
        if (value.isJsonArray()) {
            List<Object> found = new ArrayList<>();
            for (JsonElement item : (JsonArray) value) {
                found.add(plain(item));
            }
            return found;
        }
        JsonPrimitive primitive = value.getAsJsonPrimitive();
        if (primitive.isBoolean()) {
            return primitive.getAsBoolean();
        }
        if (primitive.isNumber()) {
            return primitive.getAsDouble();
        }
        return primitive.getAsString();
    }
}
