package dev.minebot.client.body;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import java.util.LinkedHashMap;
import java.util.Map;

/** A single client-thread sample. Bound work even when no cell matches. */
final class BlockBatch {
    private static final int MAX_VISITS = 8192, MAX_RESULTS = 512;

    interface Reader {
        JsonObject at(int x, int y, int z);
    }

    private final Reader reader;
    private final JsonObject condition;
    private final JsonArray blocks = new JsonArray();
    // Only used for a negotiated unfiltered read. Keep a single snapshot
    // within the IPC frame even when most cells have many properties.
    private final Map<JsonObject, Integer> palette;
    private final StringBuilder mask = new StringBuilder();
    private boolean omittedDetails;
    private int visited, unread;

    private BlockBatch(Reader reader, JsonObject query) {
        this.reader = reader;
        this.condition = query.getAsJsonObject("condition");
        palette = condition == null && query.has("palette") && query.get("palette").getAsBoolean()
            ? new LinkedHashMap<>() : null;
    }

    static JsonObject read(JsonObject query, Reader reader) {
        var batch = new BlockBatch(reader, query);
        boolean whole = batch.visit(query) && !batch.omittedDetails;
        JsonObject data = new JsonObject();
        data.add("blocks", batch.blocks);
        if (batch.palette != null) {
            var states = new JsonArray();
            batch.palette.keySet().forEach(states::add);
            data.add("palette", states);
        }
        if (batch.condition != null) data.addProperty("match_mask", batch.mask.toString());
        data.addProperty("visited", batch.visited);
        data.addProperty("unread", batch.unread);
        data.addProperty("truncated", !whole);
        data.addProperty("complete", whole && batch.unread == 0);
        return data;
    }

    private boolean visit(JsonObject query) {
        if (query.has("cells")) {
            for (var cell : query.getAsJsonArray("cells")) {
                JsonArray p = cell.getAsJsonArray();
                if (!take(p.get(0).getAsInt(), p.get(1).getAsInt(), p.get(2).getAsInt())) return false;
            }
            return true;
        }
        int[] lo = new int[3], hi = new int[3];
        for (int i = 0; i < 3; i++) {
            int a = query.getAsJsonArray("start").get(i).getAsInt();
            int b = query.getAsJsonArray("end").get(i).getAsInt();
            lo[i] = Math.min(a, b);
            hi[i] = Math.max(a, b);
        }
        // Long counters avoid wrapping at Integer.MAX_VALUE. Never allocate the box.
        for (long y = lo[1]; y <= hi[1]; y++)
            for (long z = lo[2]; z <= hi[2]; z++)
                for (long x = lo[0]; x <= hi[0]; x++)
                    if (!take((int)x, (int)y, (int)z)) return false;
        return true;
    }

    private boolean take(int x, int y, int z) {
        if (visited == MAX_VISITS) return false;
        visited++;
        JsonObject fact = reader.at(x, y, z);
        if (fact.has("observed") && !fact.get("observed").getAsBoolean()) {
            unread++;
            if (condition != null) {
                mask.append('?');
                return true;
            }
        }
        if (condition != null) {
            boolean matched = matches(fact, condition);
            mask.append(matched ? '#' : '.');
            if (!matched) return true;
        }
        if (palette != null) {
            // The reader returns a fresh fact. State, properties and
            // unknowns are all part of its identity, position is separate.
            fact.remove("x");
            fact.remove("y");
            fact.remove("z");
            Integer id = palette.get(fact);
            if (id == null) {
                if (palette.size() == MAX_RESULTS) return false;
                id = palette.size();
                palette.put(fact, id);
            }
            var cell = new JsonArray(4);
            cell.add(x);
            cell.add(y);
            cell.add(z);
            cell.add(id);
            blocks.add(cell);
            return true;
        }
        if (blocks.size() == MAX_RESULTS) {
            // The detail list can fill before the end of the scan. Preserve one
            // character per visited cell, still bounded by MAX_VISITS.
            omittedDetails = true;
            return condition != null;
        }
        blocks.add(fact);
        return true;
    }

    private static boolean matches(JsonObject fact, JsonObject wanted) {
        for (var field : wanted.entrySet()) {
            var actual = fact.get(field.getKey());
            var expected = field.getValue();
            if (actual == null) return false;
            if (fact.has("x") && field.getKey().equals("type") && !expected.getAsString().contains(":")) {
                if (!actual.getAsString().equals("minecraft:" + expected.getAsString())) return false;
            } else if (expected.isJsonObject()) {
                if (!actual.isJsonObject() || !matches(actual.getAsJsonObject(), expected.getAsJsonObject())) return false;
            } else if (!actual.equals(expected)) return false;
        }
        return true;
    }
}
