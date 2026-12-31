// Export ids only. Run with the same extracted 26.1.2 server jar and libraries as ReplayCombat.
// java -cp "$SERVER_CP" tools/BlockProducts.java minebot/contract/data/block_products_26.1.2.json
import com.google.gson.*;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;
import net.minecraft.SharedConstants;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.server.Bootstrap;

class BlockProducts {
    // Keep all block states and chance branches. The ordinary set leaves out positive tool predicates.
    static boolean requiresTool(JsonObject condition) {
        return switch (condition.get("condition").getAsString()) {
            case "minecraft:match_tool" -> true;
            case "minecraft:any_of" -> condition.getAsJsonArray("terms").asList().stream()
                    .allMatch(term -> requiresTool(term.getAsJsonObject()));
            case "minecraft:all_of" -> condition.getAsJsonArray("terms").asList().stream()
                    .anyMatch(term -> requiresTool(term.getAsJsonObject()));
            default -> false;
        };
    }

    static void collect(JsonObject node, Set<String> ordinary, Set<String> all, boolean special) {
        if (node.has("conditions")) for (var c : node.getAsJsonArray("conditions"))
            special |= requiresTool(c.getAsJsonObject());
        if (node.has("type") && node.get("type").getAsString().equals("minecraft:item")) {
            String name = node.get("name").getAsString().replaceFirst("^minecraft:", "");
            all.add(name);
            if (!special) ordinary.add(name);
        }
        for (String key : List.of("pools", "entries", "children"))
            if (node.has(key)) for (var child : node.getAsJsonArray(key))
                collect(child.getAsJsonObject(), ordinary, all, special);
    }

    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        String version = SharedConstants.getCurrentVersion().name();
        if (!version.equals("26.1.2")) throw new IllegalArgumentException(version);
        var products = new TreeMap<String, Set<String>>();
        var tools = new TreeMap<String, Set<String>>();
        for (var block : BuiltInRegistries.BLOCK) {
            // A wall torch and a standing torch reference the same loot table.
            if (block.getLootTable().isEmpty()) continue;
            String name = BuiltInRegistries.BLOCK.getKey(block).getPath();
            String path = "/data/minecraft/loot_table/" + block.getLootTable().get().identifier().getPath() + ".json";
            var ordinary = new LinkedHashSet<String>();
            var all = new LinkedHashSet<String>();
            try (var stream = Objects.requireNonNull(BlockProducts.class.getResourceAsStream(path), path)) {
                var json = JsonParser.parseReader(new InputStreamReader(stream, StandardCharsets.UTF_8));
                collect(json.getAsJsonObject(), ordinary, all, false);
            }
            if (ordinary.isEmpty()) ordinary.addAll(all);
            if (!ordinary.isEmpty() && !ordinary.equals(Set.of(name))) products.put(name, ordinary);
            all.removeAll(ordinary);
            if (!all.isEmpty()) tools.put(name, all);
        }
        var out = new LinkedHashMap<String, Object>();
        out.put("minecraft_version", version);
        out.put("products", products);
        out.put("additional_with_tools", tools);
        Files.writeString(Path.of(args[0]), new Gson().toJson(out) + "\n");
    }
}
