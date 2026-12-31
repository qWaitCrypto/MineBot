package dev.minebot.client.body;

import java.util.Comparator;
import java.util.Map;

/** Automatic shelter and collection footing supplies. Explicit builds choose their own materials. */
final class ShelterBlocks {
    private ShelterBlocks() {}

    static boolean reserved(String id) {
        return switch (id) {
            case "crafting_table", "tnt", "smithing_table", "loom", "bookshelf",
                 "obsidian", "crying_obsidian", "ancient_debris", "netherite_block",
                 "diamond_block", "emerald_block", "iron_block", "gold_block", "copper_block",
                 "raw_iron_block", "raw_gold_block", "raw_copper_block", "redstone_block",
                 "lapis_block", "coal_block", "amethyst_block", "quartz_block" -> true;
            default -> id.endsWith("_ore");
        };
    }

    private static int priority(String id) {
        return switch (id) {
            case "dirt", "coarse_dirt", "stone", "cobblestone", "netherrack",
                 "cobbled_deepslate", "deepslate", "blackstone", "tuff", "andesite",
                 "granite", "diorite", "basalt" -> 2;
            default -> id.endsWith("_planks") ? 1 : 0;
        };
    }

    static String choose(Map<String, Integer> counts) {
        return counts.keySet().stream().filter(id -> !reserved(id))
            .max(Comparator.comparingInt(ShelterBlocks::priority).thenComparingInt(counts::get))
            .orElse("");
    }
}
