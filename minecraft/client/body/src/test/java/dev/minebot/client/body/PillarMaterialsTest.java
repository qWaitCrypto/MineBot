package dev.minebot.client.body;

import com.google.gson.JsonArray;
import java.util.Map;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

class PillarMaterialsTest {
    private static String choose(int height, Map<String, Integer> stock, String... names) {
        var allowed = new JsonArray();
        for (String name : names) allowed.add(name);
        return MineBotClientBody.pillarMaterial(allowed, height, name -> stock.getOrDefault(name, 0));
    }

    @Test void mixOnlyTheMaterialsAllowedAndOnlyWhenNecessary() {
        var stock = Map.of("dirt", 2, "stone", 1, "sand", 5);
        assertEquals("sand", choose(3, stock, "stone", "dirt", "sand"));
        assertEquals("dirt", choose(3, stock, "stone", "minecraft:dirt"));
        assertEquals("stone", choose(1, Map.of("stone", 1), "dirt", "stone"));
        assertEquals("", choose(3, stock, "dirt", "minecraft:dirt"));
        assertEquals("", choose(4, stock, "dirt", "stone"));
    }
}
