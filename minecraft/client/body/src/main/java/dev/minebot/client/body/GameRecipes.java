package dev.minebot.client.body;

import com.google.gson.JsonParser;
import com.mojang.serialization.JsonOps;
import net.minecraft.core.RegistryAccess;
import net.minecraft.server.packs.PackResources;
import net.minecraft.server.packs.PackType;
import net.minecraft.server.packs.repository.ServerPacksSource;
import net.minecraft.world.item.crafting.Recipe;
import net.minecraft.world.item.crafting.RecipeType;
import net.minecraft.world.item.crafting.display.RecipeDisplay;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.IOException;
import java.io.InputStreamReader;
import java.io.Reader;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * Every recipe of the game, read from its own data pack. A player crafts any
 * recipe whose ingredients are laid out in the grid; the recipe book lists
 * only the ones unlocked so far, so it is not where crafting comes from.
 */
final class GameRecipes {
    private static final Logger LOG = LoggerFactory.getLogger("minebot-client-body");
    private static RegistryAccess readFor;
    private static Map<RecipeType<?>, List<RecipeDisplay>> displays = Map.of();

    private GameRecipes() {}

    /** The displays of every recipe of one type; tags resolve against the world's registries. */
    static synchronized List<RecipeDisplay> displays(RegistryAccess registries, RecipeType<?> type) {
        if (registries != readFor) {
            displays = read(registries);
            readFor = registries;
        }
        return displays.getOrDefault(type, List.of());
    }

    private static Map<RecipeType<?>, List<RecipeDisplay>> read(RegistryAccess registries) {
        var ops = registries.createSerializationContext(JsonOps.INSTANCE);
        Map<RecipeType<?>, List<RecipeDisplay>> byType = new HashMap<>();
        List<String> unreadable = new ArrayList<>();
        try (PackResources pack = ServerPacksSource.createVanillaPackSource()) {
            pack.listResources(PackType.SERVER_DATA, "minecraft", "recipe", (id, resource) -> {
                try (Reader reader = new InputStreamReader(resource.get(), StandardCharsets.UTF_8)) {
                    var parsed = Recipe.CODEC.parse(ops, JsonParser.parseReader(reader)).result();
                    if (parsed.isEmpty()) {
                        unreadable.add(id.toString());
                        return;
                    }
                    byType.computeIfAbsent(parsed.get().getType(), key -> new ArrayList<>()).addAll(parsed.get().display());
                } catch (IOException | RuntimeException error) {
                    unreadable.add(id.toString());
                }
            });
        }
        if (!unreadable.isEmpty()) LOG.warn("{} game recipes could not be read: {}", unreadable.size(), unreadable);
        byType.replaceAll((type, list) -> List.copyOf(list));
        return Map.copyOf(byType);
    }
}
