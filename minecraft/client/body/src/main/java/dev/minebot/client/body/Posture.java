package dev.minebot.client.body;

import com.google.gson.JsonElement;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import java.util.Map;

/**
 * The Agent's posture as Python last pushed it: how safe
 * is safe enough, what a point of health is worth on a path. These are the
 * Agent's choices, not physics; the Body holds no value of its own for any
 * of them, and a field never pushed is null: whoever reads it says only the
 * facts then.
 */
final class Posture {
    private Posture() {}

    static final String SAFE_WITHIN_S = "safe_within_s";
    static final String SAFE_MAX_DAMAGE = "safe_max_damage";
    static final String BETTER_BY_S = "better_by_s";
    static final String HEALTH_TIME_PRICE_S = "health_time_price_s";
    static final String STEP_DAMAGE_CAP = "step_damage_cap";

    private static final java.util.List<String> KEYS =
        java.util.List.of(SAFE_WITHIN_S, SAFE_MAX_DAMAGE, BETTER_BY_S, HEALTH_TIME_PRICE_S, STEP_DAMAGE_CAP);
    private static final Map<String, Double> VALUES = new java.util.concurrent.ConcurrentHashMap<>();

    /** The value pushed for this key, or null. */
    static Double get(String key) {
        return VALUES.get(key);
    }

    /** Sets the keys given (null clears one); a key not known is refused before any is set. */
    static String set(JsonObject params) {
        for (String key : params.keySet()) {
            if (!KEYS.contains(key)) throw new IllegalArgumentException("unknown_posture_key:" + key);
            JsonElement value = params.get(key);
            if (!value.isJsonNull() && !(value.isJsonPrimitive() && value.getAsJsonPrimitive().isNumber())) {
                throw new IllegalArgumentException("posture_value_not_a_number:" + key);
            }
        }
        for (String key : params.keySet()) {
            JsonElement value = params.get(key);
            if (value.isJsonNull()) VALUES.remove(key);
            else VALUES.put(key, value.getAsDouble());
        }
        return "posture_set";
    }

    /** The posture as the frames say it: every key, null where none was pushed. */
    static JsonObject fact() {
        JsonObject fact = new JsonObject();
        for (String key : KEYS) {
            Double value = VALUES.get(key);
            if (value == null) fact.add(key, JsonNull.INSTANCE);
            else fact.addProperty(key, value);
        }
        return fact;
    }

    static void clear() {
        VALUES.clear();
    }
}
