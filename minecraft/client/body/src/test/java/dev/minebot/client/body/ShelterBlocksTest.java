package dev.minebot.client.body;

import java.util.Map;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

class ShelterBlocksTest {
    @Test void protectProgressEvenWhenItIsTheLargestOrOnlyStack() {
        assertEquals("dirt", ShelterBlocks.choose(Map.of("obsidian", 7, "dirt", 1)));
        assertEquals("", ShelterBlocks.choose(Map.of("obsidian", 7, "gold_block", 2, "diamond_block", 1)));
    }

    @Test void neverSpendStationsBookshelvesOrExplosivesAsFallback() {
        assertEquals("", ShelterBlocks.choose(Map.of(
            "crafting_table", 1, "tnt", 32, "smithing_table", 1, "loom", 1, "bookshelf", 12)));
    }

    @Test void spendCommonBlocksBeforeTimberAndPreferLargerEquivalentStacks() {
        assertEquals("cobblestone", ShelterBlocks.choose(Map.of("dirt", 2, "cobblestone", 3, "oak_planks", 64)));
        assertEquals("oak_planks", ShelterBlocks.choose(Map.of("oak_planks", 1, "glass", 2)));
    }
}
