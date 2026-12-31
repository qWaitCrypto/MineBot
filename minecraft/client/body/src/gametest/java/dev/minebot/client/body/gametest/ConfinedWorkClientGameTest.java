package dev.minebot.client.body.gametest;

import baritone.api.BaritoneAPI;
import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import net.fabricmc.fabric.api.client.gametest.v1.FabricClientGameTest;
import net.fabricmc.fabric.api.client.gametest.v1.context.ClientGameTestContext;
import net.fabricmc.fabric.api.client.gametest.v1.context.TestServerContext;
import net.fabricmc.fabric.api.client.gametest.v1.context.TestSingleplayerContext;
import net.minecraft.core.BlockPos;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.world.item.ItemStack;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicReference;

/**
 * Work tools in tight places, run through the production Python tool on the
 * real client: a tunnel one wide and two high, a shaft one by one, solid
 * stone round the Body. The place is built with commands; the tool is the
 * same callable the live session calls, with no Agent and no Decision.
 *
 * Run: MINEBOT_GAMETEST_CASE=confinedWork, confinedWorkScope or notch (each family), one case by name, or cases joined by commas.
 */
public class ConfinedWorkClientGameTest implements FabricClientGameTest {
    private static final int Y = 100;

    @Override
    public void runTest(ClientGameTestContext context) {
        String only = System.getenv().getOrDefault("MINEBOT_GAMETEST_CASE", "");
        if (!only.startsWith("confinedWork") && !only.startsWith("notch") && !only.startsWith("cast")) return;
        try (TestSingleplayerContext world = context.worldBuilder().create()) {
            TestServerContext server = world.getServer();
            server.runCommand("difficulty peaceful");
            server.runCommand("time set day");
            server.runCommand("gamemode survival @p");
            server.runOnServer(s -> {
                var rules = s.overworld().getGameRules();
                rules.set(net.minecraft.world.level.gamerules.GameRules.SPAWN_MOBS, false, s);
                rules.set(net.minecraft.world.level.gamerules.GameRules.ADVANCE_TIME, false, s);
            });
            server.runCommand("forceload add -32 -32 32 32");
            world.getClientLevel().waitForChunksDownload();
            context.runOnClient(client -> BaritoneAPI.getSettings().allowInventory.value = true);
            System.setProperty("minebot.client.disposable_world", "true");
            Map<String, Runnable> cases = new LinkedHashMap<>();
            cases.put("confinedWorkCraftInTunnel", () -> craftInTunnel(context, server, false));
            cases.put("craftInReleasedSlot", () -> craftInReleasedSlot(context, server));
            cases.put("confinedWorkCraftInTunnelFromLogs", () -> craftInTunnel(context, server, true));
            cases.put("confinedWorkCraftInTunnelOffCentre", () -> craftInTunnelOffCentre(context, server));
            cases.put("confinedWorkCraftInDeadEnd", () -> craftInDeadEnd(context, server));
            cases.put("confinedWorkCraftTableBehindWall", () -> craftTableBehindWall(context, server));
            cases.put("confinedWorkBookLockedWoodenPickaxe", () -> bookLockedWoodenPickaxe(context, server));
            cases.put("confinedWorkBookLockedStonePickaxe", () -> bookLockedStonePickaxe(context, server));
            cases.put("confinedWorkSmeltInShaft", () -> smeltIn(context, server, true));
            cases.put("confinedWorkSmeltInTunnel", () -> smeltIn(context, server, false));
            cases.put("confinedWorkShelterNoBlocks", () -> shelterNoBlocks(context, server));
            cases.put("confinedWorkShelterOnlyObsidian", () -> shelterReservedOnly(context, server, "obsidian"));
            cases.put("confinedWorkShelterReservedOnly", () -> shelterReservedOnly(context, server, "crafting_table", "tnt"));
            cases.put("confinedWorkShelterTableInBag", () -> shelterTableInBag(context, server));
            cases.put("confinedWorkShelterSaysOwnedInWalls", () -> shelterSaysOwnedInWalls(context, server));
            cases.put("confinedWorkShelterReportsOwnedBreak", () -> shelterReportsOwnedBreak(context, server));
            cases.put("confinedWorkDigReportsOwnedBreak", () -> digReportsOwnedBreak(context, server));
            cases.put("confinedWorkShelterInWater", () -> shelterInWater(context, server));
            cases.put("confinedWorkShelterWhileFalling", () -> shelterWhileFalling(context, server));
            cases.put("confinedWorkShelterAfloat", () -> shelterAfloat(context, server));
            cases.put("confinedWorkShelterSinkingInWater", () -> shelterSinkingInWater(context, server));
            cases.put("confinedWorkPillarUnderStone", () -> pillarUnderStone(context, server));
            cases.put("confinedWorkPillarPastTorches", () -> pillarPastTorches(context, server));
            cases.put("confinedWorkCollectOreInTunnelWall", () -> collectOreInTunnelWall(context, server));
            cases.put("confinedWorkMineUnderFeet", () -> mineUnderFeet(context, server));
            cases.put("confinedWorkMineVeinInOneCall", () -> mineVein(context, server, false));
            cases.put("confinedWorkMineVeinWithinBox", () -> mineVein(context, server, true));
            cases.put("confinedWorkMineStoneStaysOneBlock", () -> mineStoneStaysOneBlock(context, server));
            cases.put("confinedWorkLogsWithAxeFromBag", () -> logsWithAxeFromBag(context, server));
            cases.put("confinedWorkTorchInOwnCell", () -> torchInOwnCell(context, server));
            cases.put("confinedWorkTableKeepsOwnTorch", () -> tableKeepsOwnTorch(context, server));
            cases.put("confinedWorkPickupInGap", () -> pickupIn(context, server, true));
            cases.put("confinedWorkPickupBehindBlock", () -> pickupIn(context, server, false));
            cases.put("confinedWorkPickupOverLava", () -> pickupOverLava(context, server));
            cases.put("confinedWorkDiscardLeavesStackBehind", () -> discardLeavesStackBehind(context, server));
            cases.put("confinedWorkDiscardIntoSideNiche", () -> discardInTunnel(context, server, true));
            cases.put("confinedWorkDiscardTunnelSaysWhy", () -> discardInTunnel(context, server, false));
            cases.put("notchCraftInShaft", () -> notchCraftInShaft(context, server));
            cases.put("notchCraftInShaftBesidePocket", () -> notchCraftInShaftBesidePocket(context, server));
            cases.put("notchCraftOnPillar", () -> notchCraftOnPillar(context, server));
            cases.put("notchCraftHeadLevel", () -> notchCraftHeadLevel(context, server));
            cases.put("notchCraftInWater", () -> notchCraftInWater(context, server));
            cases.put("notchSmeltInShaft", () -> notchSmeltInShaft(context, server));
            cases.put("castPortalFrame", () -> castPortalFrame(context, server));
            cases.put("castObsidianDeepLake", () -> castObsidianDeepLake(context, server));
            cases.put("castObsidianShallowPool", () -> castObsidianShallowPool(context, server));
            cases.put("confinedWorkBucketPondEdge", () -> bucketPondEdge(context, server));
            cases.put("confinedWorkBucketProbe", () -> bucketProbe(context, server));
            cases.put("confinedWorkBucketRayBlocker", () -> bucketRayBlocker(context, server));
            cases.put("confinedWorkBucketCaveFloorHole", () -> bucketCaveFloorHole(context, server));
            cases.put("confinedWorkBucketBesideRunningWater", () -> bucketBesideRunningWater(context, server));
            cases.put("confinedWorkBucketLavaPoolEdge", () -> bucketLavaPoolEdge(context, server));
            cases.put("confinedWorkBucketCraftFullBag", () -> bucketCraftFullBag(context, server));
            cases.put("confinedWorkKillFullBag", () -> killFullBag(context, server));
            cases.put("confinedWorkStoreAtHomeChest", () -> storeAtHomeChest(context, server));
            cases.put("confinedWorkScopeNarrowBox", () -> scopeNarrowBox(context, server));
            cases.put("confinedWorkScopeEdge", () -> scopeEdge(context, server));
            cases.put("confinedWorkScopeDetour", () -> scopeDetour(context, server));
            cases.put("confinedWorkScopeLegs", () -> scopeLegs(context, server));
            cases.put("confinedWorkScopeMissedSample", () -> scopeMissedSample(context, server));
            cases.put("confinedWorkScopeReturnDetour", () -> scopeReturnDetour(context, server));
            cases.put("confinedWorkScopeReturnInward", () -> scopeReturnInward(context, server));
            cases.put("confinedWorkScopeReturnDeviated", () -> scopeReturnDeviated(context, server));
            cases.put("confinedWorkScopeReturnSealed", () -> scopeReturnSealed(context, server));
            cases.put("confinedWorkScopeReturnPreempted", () -> scopeReturnPreempted(context, server));
            // One case, several joined by commas, or every case.
            List<String> wanted = List.of(only.split(","));
            // A family name alone (confinedWork, confinedWorkScope, notch, cast) runs that family's cases.
            boolean all = only.equals("confinedWork") || only.equals("confinedWorkScope") || only.equals("notch") || only.equals("cast");
            check(all || cases.keySet().containsAll(wanted), "unknown GameTest case: " + only);
            List<String> failed = new ArrayList<>();
            for (var entry : cases.entrySet()) {
                if (all ? !entry.getKey().startsWith(only) : !wanted.contains(entry.getKey())) continue;
                try {
                    entry.getValue().run();
                    System.out.println("CONFINED_WORK PASS " + entry.getKey());
                } catch (AssertionError failure) {
                    failed.add(entry.getKey());
                    System.out.println("CONFINED_WORK FAIL " + entry.getKey() + " " + failure.getMessage());
                } finally {
                    stopBody(context);
                }
            }
            check(failed.isEmpty(), "confined work cases failed: " + failed);
        }
    }

    /** A stone block round the origin, as deep underground; cases carve their place into it. */
    private static void solidStone(ClientGameTestContext context, TestServerContext server) {
        server.runCommand("kill @e[type=!player]");
        server.runCommand("clear @p");
        server.runCommand(fill(-12, Y - 6, -8, 12, Y + 18, 8, "stone"));
        server.runCommand(fill(-12, Y + 19, -8, 12, Y + 22, 8, "air"));
        server.runCommand("kill @e[type=item]");
    }

    /** Open air over a stone floor whose top face is at Y. */
    private static void openFloor(ClientGameTestContext context, TestServerContext server) {
        solidStone(context, server);
        server.runCommand(fill(-12, Y, -8, 12, Y + 18, 8, "air"));
        server.runCommand("kill @e[type=item]");
    }

    private static void standAt(ClientGameTestContext context, TestServerContext server, int x, int y, int z) {
        server.runCommand("tp @p " + x + ".5 " + y + " " + z + ".5");
        BlockPos at = new BlockPos(x, y, z);
        context.waitFor(client -> client.player.onGround() && client.player.blockPosition().equals(at)
            && client.level.getBlockState(at).isAir(), 400);
        context.waitTicks(5);
    }

    private static void give(TestServerContext server, String item, int count) {
        server.runCommand("give @p minecraft:" + item + " " + count);
    }

    private static void waitItems(ClientGameTestContext context, String item, int count) {
        context.waitFor(client -> countItem(client, item) >= count, 200);
    }

    private static void craftInReleasedSlot(ClientGameTestContext context, TestServerContext server) {
        solidStone(context, server);
        server.runCommand(fill(-5, Y, 0, 5, Y + 1, 0, "air"));
        give(server, "oak_log", 1);
        give(server, "stone", 35 * 64);
        waitItems(context, "stone", 35 * 64);
        standAt(context, server, 0, Y, 0);
        JsonObject result = runTool(context, "craft_item", object("item", "oak_planks"), 1200);
        check(succeeded(result) && serverCount(server, "oak_planks") == 4
            && serverCount(server, "stone") == 35 * 64, "craft into consumed input: " + summary(result));
    }

    private static void craftInTunnel(ClientGameTestContext context, TestServerContext server, boolean fromLogs) {
        solidStone(context, server);
        server.runCommand(fill(-5, Y, 0, 5, Y + 1, 0, "air"));
        if (fromLogs) give(server, "oak_log", 2); else give(server, "crafting_table", 1);
        give(server, "cobblestone", 3);
        give(server, "stick", 2);
        waitItems(context, "stick", 2);
        standAt(context, server, 0, Y, 0);
        JsonObject result = runTool(context, "craft_item", object("item", "stone_pickaxe"), 2400);
        check(succeeded(result), "craft_item in a 1x2 tunnel: " + summary(result));
        check(serverCount(server, "stone_pickaxe") == 1, "no stone_pickaxe on the server: " + summary(result));
    }

    /** Off the middle of its cell, as a walk leaves the Body: the table goes in beside it all the same. */
    private static void craftInTunnelOffCentre(ClientGameTestContext context, TestServerContext server) {
        solidStone(context, server);
        server.runCommand(fill(-5, Y, 0, 5, Y + 1, 0, "air"));
        give(server, "crafting_table", 1);
        give(server, "cobblestone", 3);
        give(server, "stick", 2);
        waitItems(context, "stick", 2);
        standAt(context, server, 0, Y, 0);
        server.runCommand("tp @p 0.30 " + Y + " 0.63");
        context.waitFor(client -> client.player.onGround() && Math.abs(client.player.getX() - 0.30) < 0.01, 200);
        context.waitTicks(5);
        JsonObject result = runTool(context, "craft_item", object("item", "stone_pickaxe"), 2400);
        check(succeeded(result), "craft_item off centre in a 1x2 tunnel: " + summary(result));
        check(serverCount(server, "stone_pickaxe") == 1, "no stone_pickaxe on the server: " + summary(result));
    }

    /**
     * The end of a tunnel two long, the Body pressed against the end wall as a
     * walk leaves it: its own cell is the only one to stand in beside the
     * table's cell.
     */
    private static void craftInDeadEnd(ClientGameTestContext context, TestServerContext server) {
        solidStone(context, server);
        server.runCommand(fill(-1, Y, 0, 0, Y + 1, 0, "air"));
        give(server, "crafting_table", 1);
        give(server, "cobblestone", 3);
        give(server, "stick", 2);
        waitItems(context, "stick", 2);
        standAt(context, server, 0, Y, 0);
        server.runCommand("tp @p 0.70 " + Y + " 0.63");
        context.waitFor(client -> client.player.onGround() && Math.abs(client.player.getX() - 0.70) < 0.01, 200);
        context.waitTicks(5);
        JsonObject result = runTool(context, "craft_item", object("item", "stone_pickaxe"), 2400);
        check(succeeded(result), "craft_item at a tunnel's dead end: " + summary(result));
        check(serverCount(server, "stone_pickaxe") == 1, "no stone_pickaxe on the server: " + summary(result));
    }

    private static void craftTableBehindWall(ClientGameTestContext context, TestServerContext server) {
        solidStone(context, server);
        server.runCommand(fill(0, Y, 0, 0, Y + 1, 0, "air"));
        server.runCommand("setblock 2 " + Y + " 0 minecraft:crafting_table");
        give(server, "cobblestone", 3);
        give(server, "stick", 2);
        waitItems(context, "stick", 2);
        standAt(context, server, 0, Y, 0);
        JsonObject result = runTool(context, "craft_item", object("item", "stone_pickaxe"), 2400);
        check(succeeded(result), "craft_item beside a table behind one block: " + summary(result));
        check(serverCount(server, "stone_pickaxe") == 1, "no stone_pickaxe on the server: " + summary(result));
    }

    /**
     * Every recipe advancement done and every recipe taken back: the book stays
     * empty for the rest of this world, as a fresh player's is before anything
     * is picked up.
     */
    private static void lockRecipeBook(ClientGameTestContext context, TestServerContext server) {
        server.runCommand("advancement grant @p from minecraft:recipes/root");
        server.runCommand("recipe take @p *");
        context.waitFor(client -> knownRecipes(client) == 0, 200);
        System.out.println("BOOK_LOCKED book_before=" + context.computeOnClient(ConfinedWorkClientGameTest::knownOutputs));
    }

    private static int knownRecipes(net.minecraft.client.Minecraft client) {
        return client.player.getRecipeBook().getCollections().stream().mapToInt(collection -> collection.getRecipes().size()).sum();
    }

    /** What the book's recipes make; a recipe crafted by hand is added to the book, as in vanilla. */
    private static java.util.Set<String> knownOutputs(net.minecraft.client.Minecraft client) {
        var context = net.minecraft.world.item.crafting.display.SlotDisplayContext.fromLevel(client.level);
        java.util.Set<String> outputs = new java.util.TreeSet<>();
        for (var collection : client.player.getRecipeBook().getCollections()) {
            for (var entry : collection.getRecipes()) {
                ItemStack output = entry.display().result().resolveForFirstStack(context);
                if (!output.isEmpty()) outputs.add(BuiltInRegistries.ITEM.getKey(output.getItem()).getPath());
            }
        }
        return outputs;
    }

    /** The book holds only the recipes this case crafted: nothing was unlocked for it beforehand. */
    private static void checkBookOnlyHoldsCrafted(ClientGameTestContext context, String tool, java.util.Set<String> crafted) {
        java.util.Set<String> known = context.computeOnClient(ConfinedWorkClientGameTest::knownOutputs);
        System.out.println("BOOK_LOCKED " + tool + " book_after=" + known);
        check(crafted.containsAll(known), "the recipe book gained recipes this case did not craft: " + known);
    }

    /** Logs only and an empty recipe book: craft_item makes the planks, sticks and table, then the pickaxe. */
    private static void bookLockedWoodenPickaxe(ClientGameTestContext context, TestServerContext server) {
        openFloor(context, server);
        lockRecipeBook(context, server);
        give(server, "oak_log", 3);
        waitItems(context, "oak_log", 3);
        standAt(context, server, 0, Y, 0);
        JsonObject result = runTool(context, "craft_item", object("item", "wooden_pickaxe"), 2400);
        System.out.println("BOOK_LOCKED wooden_pickaxe server_count=" + serverCount(server, "wooden_pickaxe"));
        check(succeeded(result), "craft_item wooden_pickaxe from logs with the book locked: " + summary(result));
        check(serverCount(server, "wooden_pickaxe") == 1, "no wooden_pickaxe on the server: " + summary(result));
        checkBookOnlyHoldsCrafted(context, "wooden_pickaxe", java.util.Set.of("oak_planks", "stick", "crafting_table", "wooden_pickaxe"));
    }

    /** Logs and cobblestone and an empty recipe book: ensure_tool_for expands the whole chain to a stone pickaxe. */
    private static void bookLockedStonePickaxe(ClientGameTestContext context, TestServerContext server) {
        openFloor(context, server);
        lockRecipeBook(context, server);
        give(server, "oak_log", 2);
        give(server, "cobblestone", 3);
        waitItems(context, "cobblestone", 3);
        standAt(context, server, 0, Y, 0);
        JsonObject result = runTool(context, "ensure_tool_for", object("resource", "stone_pickaxe"), 2400);
        System.out.println("BOOK_LOCKED stone_pickaxe server_count=" + serverCount(server, "stone_pickaxe"));
        check(succeeded(result), "ensure_tool_for stone_pickaxe from logs and cobblestone with the book locked: " + summary(result));
        check(serverCount(server, "stone_pickaxe") == 1, "no stone_pickaxe on the server: " + summary(result));
        checkBookOnlyHoldsCrafted(context, "stone_pickaxe", java.util.Set.of("oak_planks", "stick", "crafting_table", "stone_pickaxe"));
    }

    private static void smeltIn(ClientGameTestContext context, TestServerContext server, boolean shaft) {
        solidStone(context, server);
        if (shaft) server.runCommand(fill(0, Y, 0, 0, Y + 22, 0, "air"));
        else server.runCommand(fill(-5, Y, 0, 5, Y + 1, 0, "air"));
        give(server, "stone_pickaxe", 1);
        give(server, "furnace", 1);
        give(server, "coal", 2);
        give(server, "raw_iron", 8);
        waitItems(context, "raw_iron", 8);
        standAt(context, server, 0, Y, 0);
        JsonObject params = object("input_item", "raw_iron");
        params.addProperty("count", 8);
        JsonObject loaded = runTool(context, "smelt_item", params, 4800);
        check(succeeded(loaded) && "loaded".equals(loaded.get("reason").getAsString()),
            "smelt_item loaded the furnace in a " + (shaft ? "1x1 shaft" : "1x2 tunnel") + ": " + summary(loaded));
        context.waitTicks(8 * 200 + 40);
        JsonObject collected = runTool(context, "clear_furnace", object("take", "output"), 1200);
        check(succeeded(collected), "clear_furnace output in a " + (shaft ? "1x1 shaft" : "1x2 tunnel") + ": " + summary(collected));
        check(serverCount(server, "iron_ingot") == 8, "iron ingots on the server " + serverCount(server, "iron_ingot")
            + ": load=" + summary(loaded) + " collect=" + summary(collected));
    }

    /** A one-by-one shaft twenty deep in stone, the Body at its bottom. */
    private static void shaft(ClientGameTestContext context, TestServerContext server) {
        solidStone(context, server);
        server.runCommand(fill(-3, Y + 19, -3, 3, Y + 20, 3, "stone"));
        server.runCommand(fill(0, Y, 0, 0, Y + 22, 0, "air"));
    }

    private static void giveCraftKit(ClientGameTestContext context, TestServerContext server) {
        give(server, "crafting_table", 1);
        give(server, "cobblestone", 3);
        give(server, "stick", 2);
        waitItems(context, "stick", 2);
    }

    private static void craftPickaxe(ClientGameTestContext context, TestServerContext server, String where) {
        JsonObject result = runTool(context, "craft_item", object("item", "stone_pickaxe"), 2400);
        check(succeeded(result), "craft_item " + where + ": " + summary(result));
        check(serverCount(server, "stone_pickaxe") == 1, "no stone_pickaxe on the server: " + summary(result));
    }

    /** Every cell beside the shaft's bottom is stone: the table goes into a notch dug in the wall. */
    private static void notchCraftInShaft(ClientGameTestContext context, TestServerContext server) {
        shaft(context, server);
        giveCraftKit(context, server);
        standAt(context, server, 0, Y, 0);
        craftPickaxe(context, server, "at the bottom of a 1x1 shaft");
    }

    /**
     * The same shaft with a cave pocket sealed behind the rock two blocks
     * away: its floor is a clear supported cell, its stand one lower, and no
     * way leads there from the shaft.
     */
    private static void notchCraftInShaftBesidePocket(ClientGameTestContext context, TestServerContext server) {
        shaft(context, server);
        server.runCommand("setblock -2 " + Y + " 0 minecraft:air");
        server.runCommand("setblock -2 " + Y + " -1 minecraft:air");
        server.runCommand("setblock -2 " + (Y - 1) + " -1 minecraft:air");
        giveCraftKit(context, server);
        standAt(context, server, 0, Y, 0);
        craftPickaxe(context, server, "in a 1x1 shaft beside a sealed pocket");
    }

    /** On top of a pillar one by one and ten high, air all round below: the table goes against the pillar's side. */
    private static void notchCraftOnPillar(ClientGameTestContext context, TestServerContext server) {
        openFloor(context, server);
        server.runCommand(fill(0, Y, 0, 0, Y + 9, 0, "stone"));
        giveCraftKit(context, server);
        standAt(context, server, 0, Y + 10, 0);
        craftPickaxe(context, server, "on top of a 1x1 pillar");
        for (int y = Y; y <= Y + 9; y++) {
            check("stone".equals(block(server, new BlockPos(0, y, 0))), "the pillar at y " + y + " is " + block(server, new BlockPos(0, y, 0)));
        }
        check(context.computeOnClient(client -> client.player.blockPosition().getY()) == Y + 10, "the Body left the pillar's top");
    }

    /** Stone at the feet all round, open at head height: the table goes on the wall's top, nothing is dug. */
    private static void notchCraftHeadLevel(ClientGameTestContext context, TestServerContext server) {
        solidStone(context, server);
        server.runCommand(fill(-2, Y + 1, -2, 2, Y + 3, 2, "air"));
        server.runCommand("setblock 0 " + Y + " 0 minecraft:air");
        giveCraftKit(context, server);
        standAt(context, server, 0, Y, 0);
        craftPickaxe(context, server, "in a hole one deep");
        for (int[] side : new int[][] {{1, 0}, {-1, 0}, {0, 1}, {0, -1}}) {
            BlockPos wall = new BlockPos(side[0], Y, side[1]);
            check("stone".equals(block(server, wall)), "the wall at " + wall.toShortString() + " is " + block(server, wall));
        }
    }

    /** The shaft's bottom holds water to the knees: the notch is dug beside the water and the table put in it. */
    private static void notchCraftInWater(ClientGameTestContext context, TestServerContext server) {
        shaft(context, server);
        server.runCommand("setblock 0 " + Y + " 0 minecraft:water");
        giveCraftKit(context, server);
        server.runCommand("tp @p 0.5 " + Y + " 0.5");
        context.waitFor(client -> client.player.onGround() && client.player.isInWater()
            && client.player.blockPosition().equals(new BlockPos(0, Y, 0)), 400);
        context.waitTicks(5);
        craftPickaxe(context, server, "standing in water at the bottom of a 1x1 shaft");
    }

    /** Smelting at the bottom of the shaft through the same placement as the crafting table. */
    private static void notchSmeltInShaft(ClientGameTestContext context, TestServerContext server) {
        shaft(context, server);
        give(server, "stone_pickaxe", 1);
        give(server, "furnace", 1);
        give(server, "coal", 1);
        give(server, "raw_iron", 4);
        waitItems(context, "raw_iron", 4);
        standAt(context, server, 0, Y, 0);
        JsonObject params = object("input_item", "raw_iron");
        params.addProperty("count", 4);
        JsonObject loaded = runTool(context, "smelt_item", params, 4800);
        check(succeeded(loaded) && "loaded".equals(loaded.get("reason").getAsString()),
            "smelt_item loaded the furnace in a 1x1 shaft: " + summary(loaded));
        context.waitTicks(4 * 200 + 40);
        JsonObject collected = runTool(context, "clear_furnace", object("take", "output"), 1200);
        check(succeeded(collected), "clear_furnace output in a 1x1 shaft: " + summary(collected));
        check(serverCount(server, "iron_ingot") == 4, "iron ingots on the server " + serverCount(server, "iron_ingot")
            + ": load=" + summary(loaded) + " collect=" + summary(collected));
    }

    private static void shelterNoBlocks(ClientGameTestContext context, TestServerContext server) {
        solidStone(context, server);
        server.runCommand(fill(-4, Y, 0, 4, Y + 1, 0, "air"));
        give(server, "stone_pickaxe", 1);
        waitItems(context, "stone_pickaxe", 1);
        standAt(context, server, 0, Y, 0);
        JsonObject result = runTool(context, "shelter_in_place", object("action", "seal"), 2400);
        check(succeeded(result), "shelter_in_place with no blocks in solid stone: " + summary(result));
        checkSealed(context, server, result);
    }

    private static void shelterReservedOnly(ClientGameTestContext context, TestServerContext server, String... items) {
        openFloor(context, server);
        server.runCommand(fill(-4, Y - 4, -4, 4, Y - 1, 4, "bedrock"));
        for (String item : items) {
            give(server, item, 32);
            waitItems(context, item, 32);
        }
        standAt(context, server, 0, Y, 0);
        JsonObject result = runTool(context, "shelter_in_place", object("action", "seal"), 2400);
        check(!succeeded(result) && "not_enough_blocks".equals(result.get("reason").getAsString()), summary(result));
        for (String item : items) {
            check(context.computeOnClient(client -> countItem(client, item)) == 32, "seal spent " + item);
        }
    }

    private static void shelterTableInBag(ClientGameTestContext context, TestServerContext server) {
        openFloor(context, server);
        // The table first, so it is the first block the inventory holds.
        give(server, "crafting_table", 1);
        give(server, "obsidian", 32);
        give(server, "cobblestone", 24);
        // The server /give is authoritative; a client inventory predicate can
        // lag the first inventory packet in a fresh singleplayer world.
        context.waitTicks(10);
        standAt(context, server, 0, Y, 0);
        JsonObject result = runTool(context, "shelter_in_place", object("action", "seal"), 2400);
        check(succeeded(result), "shelter_in_place with a table in the bag: " + summary(result));
        checkSealed(context, server, result);
        check(context.computeOnClient(client -> countItem(client, "obsidian")) == 32, "seal spent obsidian before cobble");
    }

    private static JsonObject ownedBlock(BlockPos pos, String name) {
        JsonObject params = new JsonObject();
        JsonArray xyz = new JsonArray();
        xyz.add(pos.getX());
        xyz.add(pos.getY());
        xyz.add(pos.getZ());
        JsonObject block = new JsonObject();
        block.add("pos", xyz);
        block.addProperty("block_type", name);
        JsonArray owned = new JsonArray();
        owned.add(block);
        params.add("owned_blocks", owned);
        return params;
    }

    private static void shelterSaysOwnedInWalls(ClientGameTestContext context, TestServerContext server) {
        openFloor(context, server);
        server.runCommand("setblock 1 " + Y + " 0 minecraft:stone");
        server.runCommand("setblock 1 " + (Y + 1) + " 0 minecraft:torch");
        give(server, "cobblestone", 32);
        waitItems(context, "cobblestone", 32);
        standAt(context, server, 0, Y, 0);
        BlockPos torch = new BlockPos(1, Y + 1, 0);
        try (BodyIpc body = BodyIpc.connect(context)) {
            // The cell is the caller's choice: the shell goes round the cell the
            // Body stands in, though a step aside would keep the torch, and says
            // the torch is in its walls and that it broke it.
            JsonObject result = body.command("shelterInPlace", ownedBlock(torch, "torch"), 1200);
            check("completed".equals(result.get("status").getAsString()), "shelter result: " + result);
            JsonArray center = result.getAsJsonArray("center");
            check(center.get(0).getAsInt() == 0 && center.get(2).getAsInt() == 0, "the shelter moved off the named cell: " + result);
            check(result.has("owned_in_walls") && result.getAsJsonArray("owned_in_walls").get(0).getAsJsonArray().get(1).getAsInt() == Y + 1,
                "the torch in the walls was not said: " + result);
            checkOwnedBreak(result, "torch", 1, Y + 1, 0);
            checkSealed(context, server, result);
        }
    }

    private static void shelterReportsOwnedBreak(ClientGameTestContext context, TestServerContext server) {
        solidStone(context, server);
        server.runCommand(fill(0, Y, 0, 0, Y + 1, 0, "air"));
        server.runCommand("setblock 1 " + (Y + 1) + " 0 minecraft:torch");
        give(server, "cobblestone", 16);
        waitItems(context, "cobblestone", 16);
        standAt(context, server, 0, Y, 0);
        try (BodyIpc body = BodyIpc.connect(context)) {
            JsonObject result = body.command("shelterInPlace", ownedBlock(new BlockPos(1, Y + 1, 0), "torch"), 1200);
            check("completed".equals(result.get("status").getAsString()), "shelter result: " + result);
            checkOwnedBreak(result, "torch", 1, Y + 1, 0);
            checkSealed(context, server, result);
        }
    }

    private static void digReportsOwnedBreak(ClientGameTestContext context, TestServerContext server) {
        solidStone(context, server);
        server.runCommand(fill(0, Y, 0, 0, Y + 1, 0, "air"));
        server.runCommand("setblock 0 " + (Y - 1) + " 0 minecraft:white_wool");
        give(server, "shears", 1);
        waitItems(context, "shears", 1);
        standAt(context, server, 0, Y, 0);
        try (BodyIpc body = BodyIpc.connect(context)) {
            JsonObject params = ownedBlock(new BlockPos(0, Y - 1, 0), "white_wool");
            params.addProperty("target_y", Y - 1);
            params.addProperty("max_steps", 1);
            JsonObject result = body.command("digDown", params, 1200);
            check("completed".equals(result.get("status").getAsString()), "dig result: " + result);
            checkOwnedBreak(result, "white wool", 0, Y - 1, 0);
        }
    }

    private static void checkOwnedBreak(JsonObject result, String block, int x, int y, int z) {
        check(result.has("broke_owned"), "owned block break missing: " + result);
        JsonObject broken = result.getAsJsonArray("broke_owned").get(0).getAsJsonObject();
        check(broken.get("said").getAsString().equals("Broke your " + block + " at " + x + "," + y + "," + z + "."),
            "wrong break consequence: " + broken);
    }

    private static void shelterInWater(ClientGameTestContext context, TestServerContext server) {
        openFloor(context, server);
        server.runCommand(fill(2, Y - 3, -2, 6, Y - 1, 2, "water"));
        give(server, "cobblestone", 32);
        waitItems(context, "cobblestone", 32);
        server.runCommand("tp @p 4.5 " + (Y - 1) + " 0.5");
        context.waitFor(client -> client.player.isInWater(), 200);
        context.waitTicks(10);
        JsonObject result = runTool(context, "shelter_in_place", object("action", "seal"), 2400);
        check(succeeded(result), "shelter_in_place from water: " + summary(result));
        checkSealed(context, server, result);
    }

    /** Asked while still falling: the shell goes up where the Body lands. */
    private static void shelterWhileFalling(ClientGameTestContext context, TestServerContext server) {
        openFloor(context, server);
        give(server, "cobblestone", 16);
        waitItems(context, "cobblestone", 16);
        standAt(context, server, 0, Y, 0);
        try (BodyIpc body = BodyIpc.connect(context)) {
            server.runCommand("effect give @p minecraft:slow_falling 10 0 true");
            server.runCommand("tp @p 0.5 " + (Y + 4) + " 0.5");
            context.waitFor(client -> client.player.getY() > Y + 3 && !client.player.onGround(), 100);
            context.waitTicks(3);
            BlockPos cell = context.computeOnClient(client -> client.player.blockPosition());
            check(cell.getY() > Y, "the Body was not in the air when the seal was asked: " + cell);
            JsonObject params = new JsonObject();
            JsonArray center = new JsonArray();
            center.add(cell.getX()); center.add(cell.getY()); center.add(cell.getZ());
            params.add("center", center);
            JsonObject terminal = body.command("shelterInPlace", params, 1200);
            server.runCommand("effect clear @p");
            check("completed".equals(terminal.get("status").getAsString()), "seal asked in mid-fall ended " + terminal.get("reason")
                + " center=" + terminal.get("center") + " position=" + terminal.get("position"));
            checkSealed(context, server, terminal);
        }
    }

    /** Asked afloat with the head above the water: the client names a dry cell rather than sealing a cell the Body bobs out of. */
    private static void shelterAfloat(ClientGameTestContext context, TestServerContext server) {
        openFloor(context, server);
        server.runCommand(fill(2, Y - 3, -2, 6, Y - 1, 2, "water"));
        give(server, "cobblestone", 32);
        waitItems(context, "cobblestone", 32);
        standAt(context, server, 0, Y, 0);
        try (BodyIpc body = BodyIpc.connect(context)) {
            server.runCommand("tp @p 4.5 " + (Y - 0.6) + " 0.5");
            context.waitFor(client -> client.player.isInWater() && !client.player.isUnderWater() && client.player.getY() < Y, 100);
            BlockPos cell = context.computeOnClient(client -> client.player.blockPosition());
            JsonObject params = new JsonObject();
            JsonArray center = new JsonArray();
            center.add(cell.getX()); center.add(cell.getY()); center.add(cell.getZ());
            params.add("center", center);
            JsonObject terminal = body.command("shelterInPlace", params, 1200);
            String reason = terminal.get("reason").getAsString();
            check(("in_water".equals(reason) || "under_water".equals(reason)) && terminal.has("dry_cell"),
                "seal asked afloat ended " + reason + " center=" + terminal.get("center") + " position=" + terminal.get("position"));
        }
    }

    /**
     * Sinking through deep water: the cell the caller read a moment ago is
     * the one above. The water is said, with a dry cell, not displaced.
     */
    private static void shelterSinkingInWater(ClientGameTestContext context, TestServerContext server) {
        openFloor(context, server);
        server.runCommand(fill(2, Y - 6, -2, 6, Y - 1, 2, "water"));
        give(server, "cobblestone", 32);
        waitItems(context, "cobblestone", 32);
        standAt(context, server, 0, Y, 0);
        try (BodyIpc body = BodyIpc.connect(context)) {
            server.runCommand("tp @p 4.5 " + (Y - 1) + " 0.5");
            context.waitFor(client -> client.player.isInWater() && client.player.getY() < Y - 1.1, 200);
            BlockPos read = context.computeOnClient(client -> client.player.blockPosition().above());
            JsonObject params = new JsonObject();
            JsonArray center = new JsonArray();
            center.add(read.getX()); center.add(read.getY()); center.add(read.getZ());
            params.add("center", center);
            JsonObject terminal = body.command("shelterInPlace", params, 1200);
            String reason = terminal.get("reason").getAsString();
            check(("in_water".equals(reason) || "under_water".equals(reason)) && terminal.has("dry_cell"),
                "seal asked sinking in water ended " + reason + " center=" + terminal.get("center") + " position=" + terminal.get("position"));
        }
    }

    private static void pillarUnderStone(ClientGameTestContext context, TestServerContext server) {
        solidStone(context, server);
        // A room three high: the stone starts two blocks above the head.
        server.runCommand(fill(-1, Y, -1, 1, Y + 2, 1, "air"));
        give(server, "stone_pickaxe", 1);
        give(server, "cobblestone", 16);
        waitItems(context, "cobblestone", 16);
        standAt(context, server, 0, Y, 0);
        JsonObject params = new JsonObject();
        params.addProperty("blocks", 5);
        JsonObject result = runTool(context, "pillar_up", params, 2400);
        check(succeeded(result), "pillar_up 5 under stone: " + summary(result));
        int y = context.computeOnClient(client -> client.player.blockPosition().getY());
        check(y == Y + 5, "pillar_up ended at y " + y + ": " + summary(result));
    }

    private static void pillarPastTorches(ClientGameTestContext context, TestServerContext server) {
        solidStone(context, server);
        server.runCommand(fill(0, Y, 0, 0, Y + 12, 0, "air"));
        // The torches a dig down leaves on the shaft walls, inside the column.
        server.runCommand("setblock 0 " + (Y + 2) + " 0 minecraft:wall_torch[facing=east]");
        server.runCommand("setblock 0 " + (Y + 6) + " 0 minecraft:wall_torch[facing=north]");
        give(server, "cobblestone", 16);
        waitItems(context, "cobblestone", 16);
        standAt(context, server, 0, Y, 0);
        JsonObject params = new JsonObject();
        params.addProperty("blocks", 8);
        JsonObject result = runTool(context, "pillar_up", params, 2400);
        check(succeeded(result), "pillar_up 8 past wall torches: " + summary(result));
        int y = context.computeOnClient(client -> client.player.blockPosition().getY());
        check(y == Y + 8, "pillar_up ended at y " + y + ": " + summary(result));
    }

    private static void collectOreInTunnelWall(ClientGameTestContext context, TestServerContext server) {
        solidStone(context, server);
        server.runCommand(fill(-6, Y, 0, 6, Y + 1, 0, "air"));
        server.runCommand("setblock 2 " + Y + " 1 minecraft:iron_ore");
        server.runCommand("setblock -3 " + (Y + 1) + " -1 minecraft:iron_ore");
        server.runCommand("setblock 5 " + Y + " -1 minecraft:iron_ore");
        give(server, "stone_pickaxe", 1);
        waitItems(context, "stone_pickaxe", 1);
        standAt(context, server, 0, Y, 0);
        JsonObject params = new JsonObject();
        params.add("block_types", array("iron_ore"));
        params.add("expected_drops", array("raw_iron"));
        params.addProperty("remaining_count", 3);
        params.addProperty("search_radius", 16);
        JsonObject result = runTool(context, "collect_block_domain", params, 3600);
        int raw = serverCount(server, "raw_iron");
        check(raw >= 3, "collect_block_domain in a tunnel got " + raw + " raw_iron: " + summary(result));
    }


    /** A coal vein of six in the wall beside a tunnel, its first block in reach. */
    private static final List<BlockPos> VEIN = List.of(new BlockPos(1, Y, 1), new BlockPos(1, Y, 2), new BlockPos(2, Y, 2),
        new BlockPos(1, Y + 1, 2), new BlockPos(2, Y + 1, 2), new BlockPos(2, Y + 1, 1));

    /**
     * One mine_block_collect on a vein mines it all in one go; within a scope's box only the cells inside it. The
     * box is sent here as the scope check sends it (body_constraints.judge).
     */
    private static void mineVein(ClientGameTestContext context, TestServerContext server, boolean boxed) {
        solidStone(context, server);
        server.runCommand(fill(-3, Y, 0, 3, Y + 1, 0, "air"));
        for (BlockPos pos : VEIN) server.runCommand("setblock " + pos.getX() + " " + pos.getY() + " " + pos.getZ() + " minecraft:coal_ore");
        give(server, "stone_pickaxe", 1);
        waitItems(context, "stone_pickaxe", 1);
        standAt(context, server, 0, Y, 0);
        JsonObject params = new JsonObject();
        params.add("pos", cellArray(1, Y, 1));
        params.add("target_block_types", array("coal_ore"));
        if (boxed) {
            JsonObject box = new JsonObject();
            box.addProperty("dimension", "minecraft:overworld");
            box.add("lo", cellArray(-3, Y, 0));
            box.add("hi", cellArray(3, Y + 1, 1));
            params.add("within", box);
        }
        JsonObject result = runTool(context, "mine_block_collect", params, 2400);
        check(succeeded(result), "mine_block_collect on a vein: " + summary(result));
        List<BlockPos> wanted = boxed ? List.of(VEIN.get(0), VEIN.get(5)) : VEIN;
        for (BlockPos pos : VEIN) {
            String now = block(server, pos);
            check(wanted.contains(pos) ? now.equals("air") : now.equals("coal_ore"), "vein cell " + pos + " is " + now + ": " + summary(result));
        }
        int coal = serverCount(server, "coal");
        check(coal == wanted.size(), "coal on the server " + coal + " of " + wanted.size() + ": " + summary(result));
        check(block(server, new BlockPos(3, Y, 1)).equals("stone"), "stone beside the vein was mined: " + summary(result));
    }

    /** Stone is mined one block at a time: the call takes nothing along. */
    private static void mineStoneStaysOneBlock(ClientGameTestContext context, TestServerContext server) {
        solidStone(context, server);
        server.runCommand(fill(-3, Y, 0, 3, Y + 1, 0, "air"));
        give(server, "stone_pickaxe", 1);
        waitItems(context, "stone_pickaxe", 1);
        standAt(context, server, 0, Y, 0);
        JsonObject params = new JsonObject();
        params.add("pos", cellArray(1, Y, 1));
        params.add("target_block_types", array("stone"));
        JsonObject result = runTool(context, "mine_block_collect", params, 1200);
        check(succeeded(result), "mine_block_collect on stone: " + summary(result));
        check(block(server, new BlockPos(1, Y, 1)).equals("air"), "the stone target stands: " + summary(result));
        for (BlockPos pos : List.of(new BlockPos(1, Y, 2), new BlockPos(2, Y, 1), new BlockPos(1, Y + 1, 1), new BlockPos(0, Y, 1))) {
            check(block(server, pos).equals("stone"), "stone beside the target was mined at " + pos + ": " + summary(result));
        }
        check(serverCount(server, "cobblestone") == 1, "cobblestone on the server " + serverCount(server, "cobblestone"));
    }

    /**
     * A trunk of four, a pickaxe on the hotbar and a stone axe in the bag: the axe comes up to the hotbar and the
     * trunk is cut in one call at axe speed (four logs by hand or pickaxe take twelve seconds of breaking alone).
     */
    private static void logsWithAxeFromBag(ClientGameTestContext context, TestServerContext server) {
        openFloor(context, server);
        server.runCommand(fill(2, Y, 0, 2, Y + 3, 0, "spruce_log"));
        server.runCommand("item replace entity @p hotbar.0 with minecraft:stone_pickaxe");
        server.runCommand("item replace entity @p inventory.2 with minecraft:stone_axe");
        waitItems(context, "stone_axe", 1);
        standAt(context, server, 0, Y, 0);
        JsonObject params = new JsonObject();
        params.add("pos", cellArray(2, Y, 0));
        params.add("target_block_types", array("spruce_log"));
        JsonObject result = runTool(context, "mine_block_collect", params, 2400);
        check(succeeded(result), "mine_block_collect on a trunk: " + summary(result));
        int logs = serverCount(server, "spruce_log");
        check(logs == 4, "spruce logs on the server " + logs + ": " + summary(result));
        boolean axeOnHotbar = context.computeOnClient(client -> {
            for (int slot = 0; slot < 9; slot++) {
                if (BuiltInRegistries.ITEM.getKey(client.player.getInventory().getItem(slot).getItem()).getPath().equals("stone_axe")) return true;
            }
            return false;
        });
        check(axeOnHotbar, "the stone axe stayed in the bag: " + summary(result));
        double elapsed = result.get("tool_elapsed_s").getAsDouble();
        System.out.println("CONFINED_WORK LOGS_WITH_AXE elapsed_s=" + elapsed);
        check(elapsed < 10.0, "four logs took " + elapsed + " s: " + summary(result));
    }

    /** A torch in a sealed one-by-two cell goes on a face of the cell itself: one click, no wall dug, confirmed as wall_torch. */
    private static void torchInOwnCell(ClientGameTestContext context, TestServerContext server) {
        solidStone(context, server);
        server.runCommand(fill(0, Y, 0, 0, Y + 1, 0, "air"));
        give(server, "torch", 4);
        waitItems(context, "torch", 4);
        standAt(context, server, 0, Y, 0);
        JsonObject result = runTool(context, "place_here", object("block_type", "torch"), 1200);
        check(succeeded(result) && "placed_server_confirmed".equals(result.get("reason").getAsString()),
            "place_here torch in a sealed cell: " + summary(result));
        String placed = block(server, new BlockPos(0, Y, 0));
        check(placed.equals("wall_torch"), "the torch in the cell is " + placed + ": " + summary(result));
        for (BlockPos pos : List.of(new BlockPos(1, Y, 0), new BlockPos(-1, Y, 0), new BlockPos(0, Y, 1), new BlockPos(0, Y, -1),
            new BlockPos(1, Y + 1, 0), new BlockPos(-1, Y + 1, 0), new BlockPos(0, Y + 1, 1), new BlockPos(0, Y + 1, -1))) {
            check(block(server, pos).equals("stone"), "a wall of the cell was dug at " + pos + ": " + summary(result));
        }
        double elapsed = result.get("tool_elapsed_s").getAsDouble();
        check(elapsed < 2.0, "the torch took " + elapsed + " s: " + summary(result));
    }

    /** A torch hung in a shaft, then a crafting table: the table goes elsewhere and the torch stays where it hangs. */
    private static void tableKeepsOwnTorch(ClientGameTestContext context, TestServerContext server) {
        shaft(context, server);
        give(server, "torch", 4);
        give(server, "crafting_table", 1);
        waitItems(context, "crafting_table", 1);
        standAt(context, server, 0, Y, 0);
        JsonArray plan = new JsonArray();
        for (String item : List.of("torch", "crafting_table")) {
            JsonObject step = new JsonObject();
            step.addProperty("label", item);
            step.addProperty("group", "place");
            step.addProperty("tool", "place_here");
            JsonObject params = object("block_type", item);
            params.addProperty("purpose", item.equals("torch") ? "light" : "workstation");
            step.add("params", params);
            plan.add(step);
        }
        List<String> steps = new ArrayList<>();
        JsonObject result = runProcess(context, "--plan", plan.toString(), 2400, steps);
        check(succeeded(result), "torch then table in a shaft: " + result + " steps=" + steps);
        String torch = block(server, new BlockPos(0, Y, 0));
        check(torch.equals("wall_torch") || torch.equals("torch"), "the torch in the shaft is now " + torch + " steps=" + steps);
        int tables = server.computeOnServer(s -> {
            int found = 0;
            for (BlockPos pos : BlockPos.betweenClosed(-2, Y - 1, -2, 2, Y + 2, 2)) {
                if (s.overworld().getBlockState(pos).is(net.minecraft.world.level.block.Blocks.CRAFTING_TABLE)) found++;
            }
            return found;
        });
        check(tables == 1, "crafting tables beside the shaft: " + tables + " steps=" + steps);
    }

    private static void mineUnderFeet(ClientGameTestContext context, TestServerContext server) {
        solidStone(context, server);
        server.runCommand(fill(0, Y, 0, 0, Y + 1, 0, "air"));
        give(server, "stone_pickaxe", 1);
        waitItems(context, "stone_pickaxe", 1);
        standAt(context, server, 0, Y, 0);
        JsonObject params = new JsonObject();
        JsonArray pos = new JsonArray();
        pos.add(0); pos.add(Y - 1); pos.add(0);
        params.add("pos", pos);
        params.add("target_block_types", array("stone"));
        JsonObject result = runTool(context, "mine_block_collect", params, 1200);
        check(succeeded(result), "mine_block_collect under the feet in a closed cell: " + summary(result));
        check(serverCount(server, "cobblestone") == 1, "no cobblestone on the server: " + summary(result));
    }

    private static void pickupIn(ClientGameTestContext context, TestServerContext server, boolean gap) {
        openFloor(context, server);
        if (gap) {
            // A hole one wide and two deep, three blocks off: the drop lies at its bottom.
            server.runCommand(fill(3, Y - 2, 0, 3, Y - 1, 0, "air"));
            server.runCommand("summon minecraft:item 3.5 " + (Y - 2) + " 0.5 {Item:{id:\"minecraft:diamond\",count:1},PickupDelay:0}");
        } else {
            // A pocket in a stone block four blocks off: every side of the drop is stone.
            server.runCommand(fill(3, Y, -1, 5, Y + 2, 1, "stone"));
            server.runCommand("setblock 4 " + Y + " 0 minecraft:air");
            server.runCommand("summon minecraft:item 4.5 " + Y + " 0.5 {Item:{id:\"minecraft:diamond\",count:1},PickupDelay:0}");
        }
        give(server, "stone_pickaxe", 1);
        waitItems(context, "stone_pickaxe", 1);
        standAt(context, server, 0, Y, 0);
        context.waitTicks(20);
        JsonObject params = new JsonObject();
        params.add("expected_items", array("diamond"));
        params.addProperty("radius", 8);
        JsonObject result = runTool(context, "pickup_items", params, 1600);
        check(succeeded(result), "pickup_items " + (gap ? "in a gap" : "behind a block") + ": " + summary(result));
        check(serverCount(server, "diamond") == 1, "no diamond on the server: " + summary(result));
    }

    /**
     * A drop on a layer of obsidian cast over a lava lake, as the top of a lake
     * turned by poured water: the cell its feet would take has lava under the
     * floor. pickup_items leaves it, says why, plans no walk, and the Body stays
     * on the stone off the lake with its health.
     */
    private static void pickupOverLava(ClientGameTestContext context, TestServerContext server) {
        openFloor(context, server);
        server.runCommand(fill(3, Y - 3, -2, 7, Y - 2, 2, "lava"));
        server.runCommand(fill(3, Y - 1, -2, 7, Y - 1, 2, "obsidian"));
        server.runCommand("kill @e[type=item]");
        standAt(context, server, 0, Y, 0);
        server.runCommand("summon minecraft:item 5.5 " + Y + " 0.5 {Item:{id:\"minecraft:diamond\",count:1},PickupDelay:0}");
        context.waitTicks(20);
        JsonObject params = new JsonObject();
        params.add("expected_items", array("diamond"));
        params.addProperty("radius", 8);
        JsonObject result = runTool(context, "pickup_items", params, 1600);
        check(!succeeded(result) && "pickup_drop_on_hazard".equals(result.get("reason").getAsString()),
            "pickup over lava: " + summary(result));
        JsonObject process = result.getAsJsonObject("metrics").getAsJsonObject("pickup_process");
        check(process.getAsJsonArray("plans").isEmpty(), "a walk was planned over the lake: " + process.get("plans"));
        check(process.has("hazard_refused"), "no refused cell said: " + process);
        check(serverCount(server, "diamond") == 0 && onGround(server, "diamond") == 1,
            "diamond carried " + serverCount(server, "diamond") + ", on the ground " + onGround(server, "diamond"));
        boolean[] offLake = new boolean[1];
        context.runOnClient(client -> offLake[0] = client.player.getX() < 3.0
            && client.player.getHealth() >= client.player.getMaxHealth());
        check(offLake[0], "the Body went onto the lake or was hurt");
    }

    private static void discardLeavesStackBehind(ClientGameTestContext context, TestServerContext server) {
        solidStone(context, server);
        // One block to throw into on the east side, with room to walk west.
        server.runCommand(fill(-7, Y, 0, 1, Y + 1, 0, "air"));
        give(server, "cobblestone", 64);
        waitItems(context, "cobblestone", 64);
        standAt(context, server, 0, Y, 0);
        JsonObject discard = object("item", "cobblestone");
        discard.addProperty("count", 64);
        JsonObject result = runTool(context, "discard_item", discard, 1200);
        check(succeeded(result), "discarding in a dead end: " + summary(result));
        check(context.computeOnClient(client -> client.player.getX() < -1.0), "Body did not step away from the throw");
        context.waitTicks(45);
        check(serverCount(server, "cobblestone") == 0, "Body picked up the discarded stack");

        JsonObject pickup = new JsonObject();
        pickup.add("expected_items", array("cobblestone"));
        pickup.addProperty("radius", 8);
        result = runTool(context, "pickup_items", pickup, 1200);
        check(!succeeded(result) && serverCount(server, "cobblestone") == 0,
            "pickup_items went back for the discarded stack: " + summary(result));
        check(server.computeOnServer(s -> s.overworld().getEntitiesOfClass(
            net.minecraft.world.entity.item.ItemEntity.class,
            new net.minecraft.world.phys.AABB(-7, Y, 0, 2, Y + 2, 1)).stream()
                .anyMatch(drop -> drop.getItem().is(net.minecraft.world.item.Items.COBBLESTONE)
                    && drop.getItem().getCount() == 64)), "the thrown stack was not left in the world");

        server.runCommand("summon minecraft:item -5.5 " + Y + " 0.5 {Item:{id:\"minecraft:cobblestone\",count:1},PickupDelay:0}");
        result = runTool(context, "pickup_items", pickup, 1200);
        check(succeeded(result) && serverCount(server, "cobblestone") == 1,
            "pickup_items did not collect the fresh cobblestone alone: " + summary(result));
    }

    /**
     * A two-high mine tunnel running west from the Body at its face, the way on (away_from) west down the tunnel. With
     * a niche one block deep in the north wall beside the Body, the stack goes level into the niche and the Body steps
     * back along the tunnel out of pickup reach: the stack stays in the niche. Without it, the only opening is the way
     * on, and nothing is thrown: the result says why and what makes room.
     */
    private static void discardInTunnel(ClientGameTestContext context, TestServerContext server, boolean niche) {
        solidStone(context, server);
        server.runCommand(fill(-8, Y, 0, 0, Y + 1, 0, "air"));
        if (niche) server.runCommand(fill(0, Y, -1, 0, Y + 1, -1, "air"));
        give(server, "cobblestone", 64);
        waitItems(context, "cobblestone", 64);
        standAt(context, server, 0, Y, 0);
        JsonObject discard = object("item", "cobblestone");
        discard.addProperty("count", 64);
        JsonArray away = new JsonArray();
        JsonArray west = new JsonArray();
        west.add(-8); west.add(Y); west.add(0);
        away.add(west);
        discard.add("away_from", away);
        JsonObject result = runTool(context, "discard_item", discard, 1200);
        if (!niche) {
            check(!succeeded(result) && "enclosed_tunnel".equals(result.get("reason").getAsString()),
                "a straight tunnel did not say it is enclosed: " + summary(result));
            check(result.get("nextSuggestion").getAsString().contains("clear_area"),
                "the refusal does not say what makes room: " + result.get("nextSuggestion"));
            check(serverCount(server, "cobblestone") == 64, "a refused discard moved the stack: " + summary(result));
            return;
        }
        check(succeeded(result), "discarding into a side niche: " + summary(result));
        check(context.computeOnClient(client -> client.player.getX() < -1.5), "Body did not step back along the tunnel");
        context.waitTicks(45);
        check(serverCount(server, "cobblestone") == 0, "Body picked up the discarded stack");
        check(server.computeOnServer(s -> s.overworld().getEntitiesOfClass(
            net.minecraft.world.entity.item.ItemEntity.class,
            new net.minecraft.world.phys.AABB(0, Y, -1, 1, Y + 2, 0)).stream()
                .anyMatch(drop -> drop.getItem().is(net.minecraft.world.item.Items.COBBLESTONE)
                    && drop.getItem().getCount() == 64)), "the stack is not in the niche");
    }

    /** Every wall, the roof and the floor round the cell the Body stands in, as the server has them. */
    private static void checkSealed(ClientGameTestContext context, TestServerContext server, JsonObject result) {
        BlockPos at = context.computeOnClient(client -> client.player.blockPosition());
        List<BlockPos> shell = new ArrayList<>(List.of(at.below(), at.above(2)));
        for (var side : new net.minecraft.core.Direction[]{net.minecraft.core.Direction.NORTH, net.minecraft.core.Direction.EAST,
            net.minecraft.core.Direction.SOUTH, net.minecraft.core.Direction.WEST}) {
            shell.add(at.relative(side));
            shell.add(at.above().relative(side));
        }
        List<BlockPos> open = server.computeOnServer(s -> shell.stream().filter(pos -> !s.overworld().getBlockState(pos)
            .isCollisionShapeFullBlock(s.overworld(), pos)).toList());
        check(open.isEmpty(), "the shell round " + at + " has open cells " + open + ": " + summary(result));
    }

    /** One tool call of a cast: its group (mould, fetch, a water group, a cell), with the seconds the tool itself took. */
    private record Step(String label, String group, String tool, JsonObject result, double seconds) {}

    /**
     * An obsidian portal frame cast in place from a lava pool with two empty
     * buckets and a water bucket, by the generic tools alone: place_block for
     * the mould, use_on_block to fill a bucket at the pool, to pour lava or
     * water into a chosen cell and to scoop the water back, read_area to find
     * the pool's sources and to count the frame, flint and steel to light it.
     * A lava source poured where water stands beside or above it turns to
     * obsidian at once, so no lava ever flows. The frame stands in the plane
     * z=0, x 0..3, y Y..Y+4; the mould is a pillar behind each side column and
     * one block behind the top row's first cell; the corners stay open. Each trip's
     * pours are made from one block in front of the frame, above the water's run. The calls run one after
     * another in one process, as a work sequence runs them. Prints each call's
     * seconds and each cell's: its pour, a tenth of all the fetching, and its
     * share of its group's water pour and scoop.
     */
    private static void castPortalFrame(ClientGameTestContext context, TestServerContext server) {
        openFloor(context, server);
        server.runCommand(fill(-12, Y - 3, -8, 24, Y - 1, 8, "stone"));
        server.runCommand(fill(13, Y, -8, 24, Y + 18, 8, "air"));
        // A pool of twelve lava sources sunk in the floor, thirteen blocks from the frame.
        server.runCommand(fill(15, Y - 1, -1, 18, Y - 1, 1, "lava"));
        server.runCommand("kill @e[type=item]");
        give(server, "bucket", 2);
        give(server, "water_bucket", 1);
        give(server, "cobblestone", 16);
        give(server, "flint_and_steel", 1);
        waitItems(context, "flint_and_steel", 1);
        standAt(context, server, 1, Y, 3);

        JsonArray plan = new JsonArray();
        int[][] mould = {{0, 0}, {0, 1}, {0, 2}, {0, 3}, {0, 4}, {3, 0}, {3, 1}, {3, 2}, {3, 3}, {3, 4}, {1, 4}};
        for (int[] at : mould) {
            JsonObject params = cell(at[0], Y + at[1], -1);
            params.addProperty("block_type", "cobblestone");
            plan.add(step("mould " + at[0] + "," + at[1], "mould", "place_block", params));
        }
        // The mould's scaffold, if any, comes away from the front: the pours are made from there.
        JsonObject front = new JsonObject();
        front.add("start", cellArray(0, Y, 1));
        front.add("end", cellArray(3, Y + 3, 2));
        plan.add(step("clear front", "mould", "clear_area", front));
        // Two blocks in front to pour from: on top, the Body stands above the poured water's
        // run, which would carry it off the ground.
        for (int standX = 1; standX <= 2; standX++) {
            JsonObject params = cell(standX, Y, 2);
            params.addProperty("block_type", "cobblestone");
            plan.add(step("stand " + standX, "mould", "place_block", params));
        }
        // Five trips with two lava each, the pours of a trip from one stand: water into a cell, the
        // two cells it stands above or beside filled with lava, the water scooped back. Where the
        // water ran there is no ground a route crosses until it has dried, by the next trip.
        int[][][] trips = {
            {{0, 0}, {1, 0}, {2, 0}},
            {{0, 3}, {0, 1}, {0, 2}},
            {{0, 4}, {0, 3}, {1, 4}},
            {{3, 3}, {3, 1}, {3, 2}},
            {{3, 4}, {3, 3}, {2, 4}},
        };
        for (int t = 0; t < trips.length; t++) {
            String group = "trip" + (t + 1);
            fetchLava(plan, 2);
            // One stand on a block two in front of the frame, on the trip's side: every cell of
            // the trip in view from there, none of them past the arm's reach.
            int standX = t < 3 ? 1 : 2;
            pour(plan, "water", group, trips[t][0][0], trips[t][0][1], standX);
            pour(plan, "lava", group, trips[t][1][0], trips[t][1][1], standX);
            pour(plan, "lava", group, trips[t][2][0], trips[t][2][1], standX);
            pour(plan, "scoop", group, trips[t][0][0], trips[t][0][1], standX);
        }
        // The poured water runs off in a few seconds; then the frame is counted and lit.
        JsonObject pause = new JsonObject();
        pause.addProperty("sleep_s", 4);
        plan.add(pause);
        JsonObject read = new JsonObject();
        read.add("start", cellArray(0, Y, 0));
        read.add("end", cellArray(3, Y + 4, 0));
        read.addProperty("expect", "obsidian");
        plan.add(step("read frame", "read", "read_area", read));
        JsonObject light = cell(1, Y, 0);
        light.addProperty("item", "flint_and_steel");
        plan.add(step("light", "light", "use_on_block", light));

        long started = System.nanoTime();
        List<Step> steps = runPlan(context, plan, 20 * 60 * 20);
        double wall = (System.nanoTime() - started) / 1e9;
        report(steps, wall);
        for (Step step : steps) check(succeeded(step.result()), step.label() + ": " + summary(step.result()));
        for (int[] at : new int[][]{{1, 0}, {2, 0}, {0, 1}, {0, 2}, {0, 3}, {3, 1}, {3, 2}, {3, 3}, {1, 4}, {2, 4}}) {
            String made = block(server, new BlockPos(at[0], Y + at[1], 0));
            check(made.equals("obsidian"), "frame cell " + at[0] + "," + at[1] + " is " + made);
        }
        JsonObject counted = steps.stream().filter(step -> step.label().equals("read frame")).findFirst().orElseThrow()
            .result().getAsJsonObject("metrics").getAsJsonObject("expect");
        check(counted.get("matched").getAsInt() == 10, "read_area counts " + counted);
        context.waitTicks(10);
        check(block(server, new BlockPos(1, Y + 1, 0)).equals("nether_portal")
                && block(server, new BlockPos(2, Y + 3, 0)).equals("nether_portal"),
            "the frame did not light: " + block(server, new BlockPos(1, Y + 1, 0)));
    }

    /**
     * collect_resource obsidian from a lava lake three deep at the bottom of a
     * pit whose walls rise above it, so no stand is level with it: the Body
     * starts on a ledge four blocks over the lake, as at a shaft's mouth, with a
     * water bucket and a diamond pickaxe. The water is poured from the ledge
     * into the open air over the lake and stays while the lake is mined layer
     * by layer: each opened cell takes the water in, which turns the source
     * under it. Ten obsidian, no death, nothing left on the ground; prints each
     * break's seconds, stand and gain.
     */
    private static void castObsidianDeepLake(ClientGameTestContext context, TestServerContext server) {
        solidStone(context, server);
        // The lake: x 4..7, z 0..1, y Y-3..Y-1, eight sources a layer, fewer than the ten asked:
        // the second layer is cast and mined too. The pit over it is open to Y+5.
        server.runCommand(fill(4, Y - 3, 0, 7, Y - 1, 1, "lava"));
        server.runCommand(fill(4, Y, 0, 7, Y + 5, 1, "air"));
        // The ledge west of the pit, its floor at Y+2, open into the pit above that.
        server.runCommand(fill(1, Y + 3, -1, 3, Y + 5, 2, "air"));
        server.runCommand("kill @e[type=item]");
        give(server, "water_bucket", 1);
        give(server, "diamond_pickaxe", 1);
        waitItems(context, "diamond_pickaxe", 1);
        standAt(context, server, 2, Y + 3, 0);
        castAndReport(context, server, 10, 24);
    }

    /**
     * The old case: a still 3x3 lava pool one deep in a stone floor, an open
     * pond four blocks east, the Body west of the pool with an empty bucket and
     * a diamond pickaxe. Nine obsidian, the water back in the bucket and none
     * left round the pool.
     */
    private static void castObsidianShallowPool(ClientGameTestContext context, TestServerContext server) {
        openFloor(context, server);
        server.runCommand(fill(4, Y - 1, -1, 6, Y - 1, 1, "lava"));
        server.runCommand(fill(10, Y - 1, -1, 12, Y - 1, 1, "water"));
        server.runCommand("kill @e[type=item]");
        give(server, "bucket", 1);
        give(server, "diamond_pickaxe", 1);
        waitItems(context, "diamond_pickaxe", 1);
        standAt(context, server, 0, Y, 0);
        castAndReport(context, server, 9, 9);
        int water = 0;
        for (int x = 1; x <= 9; x++) for (int z = -4; z <= 4; z++) for (int y = Y - 1; y <= Y + 1; y++) {
            if (block(server, new BlockPos(x, y, z)).equals("water")) water++;
        }
        check(water == 0, water + " water cells left round the pool");
        check(serverCount(server, "water_bucket") == 1, "the water was not scooped back");
    }

    /** collect_resource obsidian, its cast facts printed and checked. */
    private static void castAndReport(ClientGameTestContext context, TestServerContext server, int count, int sources) {
        JsonObject params = new JsonObject();
        params.addProperty("item", "obsidian");
        params.addProperty("count", count);
        long started = System.nanoTime();
        JsonObject result = runTool(context, "collect_resource", params, 20 * 60 * 12);
        double wall = (System.nanoTime() - started) / 1e9;
        JsonObject metrics = result.has("metrics") && result.get("metrics").isJsonObject() ? result.getAsJsonObject("metrics") : new JsonObject();
        JsonObject cast = metrics.has("cast") && metrics.get("cast").isJsonObject() ? metrics.getAsJsonObject("cast") : new JsonObject();
        JsonArray mines = cast.has("mines") ? cast.getAsJsonArray("mines") : new JsonArray();
        int gained = 0;
        int leftOverLava = 0;
        double seconds = 0;
        for (var mine : mines) {
            JsonObject m = mine.getAsJsonObject();
            gained += m.get("gained").getAsInt() > 0 ? 1 : 0;
            // A drop lying where its stand has lava under or beside it is left on purpose, and said.
            if (m.get("gained").getAsInt() <= 0 && m.has("reason")
                && "collect_drop_on_hazard".equals(m.get("reason").getAsString())) leftOverLava++;
            seconds += m.get("seconds").getAsDouble();
            System.out.println("CAST_MINE " + m);
        }
        int got = serverCount(server, "obsidian");
        int dropped = onGround(server, "obsidian");
        boolean alive = server.computeOnServer(s -> s.getPlayerList().getPlayers().getFirst().isAlive());
        float health = server.computeOnServer(s -> s.getPlayerList().getPlayers().getFirst().getHealth());
        for (var step : cast.has("steps") ? cast.getAsJsonArray("steps") : new JsonArray()) System.out.println("CAST_STEP " + step);
        System.out.println("CAST_SUMMARY count=" + count + " got=" + got + " sources=" + sources + " pours=" + cast.get("pours")
            + " turned=" + cast.get("turned") + " breaks=" + mines.size() + " collected_breaks=" + gained
            + " catch_rate=" + (mines.isEmpty() ? "n/a" : String.format("%.2f", gained / (double) mines.size()))
            + " mean_break_s=" + (mines.isEmpty() ? "n/a" : String.format("%.1f", seconds / mines.size()))
            + " on_ground=" + dropped + " alive=" + alive + " health=" + health + " wall_s=" + String.format("%.1f", wall)
            + " stopped_because=" + cast.get("stopped_because") + " left=" + cast.get("left") + " " + summary(result));
        check(alive, "the Body died");
        check(succeeded(result), "collect_resource obsidian: " + summary(result) + " stopped_because=" + cast.get("stopped_because"));
        check(got >= count, "obsidian in the bag: " + got);
        check(dropped <= leftOverLava, dropped + " obsidian left on the ground, " + leftOverLava + " of them said to lie over lava");
    }

    /**
     * A water source at the edge of a pond sunk in the floor, scooped with a bag
     * full of stone and three empty buckets in one stack, as a long dig leaves the
     * bag: the filled bucket needs a slot of its own, or the game drops it.
     */
    private static void bucketPondEdge(ClientGameTestContext context, TestServerContext server) {
        openFloor(context, server);
        server.runCommand(fill(4, Y - 1, -1, 6, Y - 1, 1, "water"));
        fullBag(context, server, "bucket 3");
        standAt(context, server, 0, Y, 0);
        JsonObject result = runTool(context, "use_on_block", scoop(4, Y - 1, 0, "water_bucket"), 2400);
        check(succeeded(result), "scoop at a pond's edge with a full bag: " + summary(result));
        check(serverCount(server, "water_bucket") == 1 && onGround(server, "water_bucket") == 0,
            "water_bucket carried " + serverCount(server, "water_bucket") + ", on the ground " + onGround(server, "water_bucket"));
        check(serverCount(server, "gravel") == 19, "gravel thrown: " + serverCount(server, "gravel"));
    }

    private static void bucketProbe(ClientGameTestContext context, TestServerContext server) {
        openFloor(context, server);
        server.runCommand(fill(2, Y - 1, -1, 2, Y - 1, 1, "water"));
        server.runCommand(fill(1, Y, 0, 1, Y + 1, 0, "stone"));
        give(server, "bucket", 2);
        waitItems(context, "bucket", 2);
        standAt(context, server, 0, Y, 0);
        JsonObject water = scoop(2, Y - 1, 0, "water_bucket");
        JsonObject wrong = runTool(context, "use_on_block", scoop(2, Y - 1, 0, "lava_bucket"), 1200);
        check(!succeeded(wrong) && !wrong.getAsJsonObject("metrics").has("use"), "wrong fluid: " + summary(wrong));
        // Blocked from where it stands, near enough by distance: it walks to a stand the ray reaches the water from.
        JsonObject blocked = runTool(context, "use_on_block", water, 1200);
        JsonObject walked = blocked.getAsJsonObject("metrics").getAsJsonObject("approach");
        check(succeeded(blocked) && walked.get("navigated").getAsBoolean() && serverCount(server, "bucket") == 1
            && serverCount(server, "water_bucket") == 1, "obstruction: " + summary(blocked));
        standAt(context, server, 3, Y, 0);
        JsonObject filled = runTool(context, "use_on_block", water, 1200);
        context.waitTicks(20);
        JsonObject receipt = filled.getAsJsonObject("metrics").getAsJsonObject("bucket_probe");
        check(succeeded(filled) && receipt.get("clicked").getAsBoolean()
            && receipt.get("first_hit").equals(receipt.get("target")) && receipt.has("snapshot_seq")
            && serverCount(server, "bucket") == 0 && serverCount(server, "water_bucket") == 2
            && block(server, new BlockPos(2, Y - 1, 0)).equals("water"), "regenerated source: " + summary(filled));
    }

    /**
     * Lava in the floor two cells off, the cell between it and the Body stone at feet and at head height, the Body
     * off its cell's centre: the ray to the top of the lava grazes the head-height stone, and every ray into the lava
     * crosses the feet-height one. The probe names the stone in the way of the ray to the lava's centre, the one
     * whose removal clears it; with both gone, the bucket fills from where the Body stands.
     */
    private static void bucketRayBlocker(ClientGameTestContext context, TestServerContext server) {
        openFloor(context, server);
        server.runCommand("setblock -2 " + (Y - 1) + " 0 minecraft:lava");
        server.runCommand(fill(-1, Y, 0, -1, Y + 1, 0, "stone"));
        give(server, "bucket", 1);
        waitItems(context, "bucket", 1);
        standAt(context, server, 0, Y, 0);
        server.runCommand("tp @p 0.746 " + Y + " 0.487");
        context.waitFor(client -> client.player.onGround() && Math.abs(client.player.getX() - 0.746) < 0.01, 200);
        try (BodyIpc body = BodyIpc.connect(context)) {
            JsonObject params = new JsonObject();
            params.addProperty("x", -2);
            params.addProperty("y", Y - 1);
            params.addProperty("z", 0);
            params.addProperty("bucket_fluid", "lava");
            JsonArray aim = new JsonArray();
            aim.add(-1.5); aim.add(Y - 0.2); aim.add(0.5);
            params.add("look_at", aim);
            JsonObject probe = body.worldRead("blockAt", params).getAsJsonObject("data").getAsJsonObject("bucket_probe");
            check(probe.get("first_hit").equals(cellArray(-1, Y, 0)) && !probe.has("aim")
                && probe.get("hit_block").getAsString().equals("stone"), "the stone in every ray's way: " + probe);
        }
        server.runCommand(fill(-1, Y, 0, -1, Y + 1, 0, "air"));
        context.waitTicks(5);
        JsonObject filled = runTool(context, "use_on_block", scoop(-2, Y - 1, 0, "lava_bucket"), 1200);
        check(succeeded(filled) && serverCount(server, "lava_bucket") == 1, "fill with the way clear: " + summary(filled));
    }

    /** A water source in a hole one block deep in a cave's floor, the Body across the cave. */
    private static void bucketCaveFloorHole(ClientGameTestContext context, TestServerContext server) {
        solidStone(context, server);
        server.runCommand(fill(0, Y, -2, 8, Y + 2, 2, "air"));
        server.runCommand("setblock 7 " + (Y - 1) + " 0 minecraft:water");
        give(server, "bucket", 2);
        waitItems(context, "bucket", 2);
        standAt(context, server, 1, Y, 0);
        JsonObject result = runTool(context, "use_on_block", scoop(7, Y - 1, 0, "water_bucket"), 2400);
        check(succeeded(result), "scoop from a hole in a cave floor: " + summary(result));
        check(serverCount(server, "water_bucket") == 1, "water_bucket carried " + serverCount(server, "water_bucket"));
    }

    /**
     * A source in a channel on a step one block high, its water running out along
     * the channel: the cell beside the source holds running water, the step's top
     * beside it is dry ground.
     */
    private static void bucketBesideRunningWater(ClientGameTestContext context, TestServerContext server) {
        openFloor(context, server);
        server.runCommand(fill(3, Y, -2, 9, Y, 2, "stone"));
        server.runCommand(fill(5, Y, 0, 9, Y, 0, "air"));
        server.runCommand("setblock 5 " + Y + " 0 minecraft:water");
        context.waitTicks(60);
        give(server, "bucket", 2);
        waitItems(context, "bucket", 2);
        standAt(context, server, 0, Y, 0);
        JsonObject result = runTool(context, "use_on_block", scoop(5, Y, 0, "water_bucket"), 2400);
        check(succeeded(result), "scoop a source with running water beside it: " + summary(result));
        check(serverCount(server, "water_bucket") == 1, "water_bucket carried " + serverCount(server, "water_bucket"));
    }

    /** A lava source at the edge of a pool sunk in the floor, filled with a full bag. */
    private static void bucketLavaPoolEdge(ClientGameTestContext context, TestServerContext server) {
        openFloor(context, server);
        server.runCommand(fill(4, Y - 1, -1, 6, Y - 1, 1, "lava"));
        fullBag(context, server, "bucket 2");
        standAt(context, server, 0, Y, 0);
        JsonObject result = runTool(context, "use_on_block", scoop(4, Y - 1, 0, "lava_bucket"), 2400);
        check(succeeded(result), "fill lava at a pool's edge with a full bag: " + summary(result));
        check(serverCount(server, "lava_bucket") == 1 && onGround(server, "lava_bucket") == 0,
            "lava_bucket carried " + serverCount(server, "lava_bucket") + ", on the ground " + onGround(server, "lava_bucket"));
    }

    /**
     * A bucket crafted with every bag slot taken: the hotbar full of stone, the
     * crafting table and three iron ingots in the main inventory.
     */
    private static void bucketCraftFullBag(ClientGameTestContext context, TestServerContext server) {
        openFloor(context, server);
        fullBag(context, server, "cobblestone 64", "cobblestone 64", "cobblestone 64", "diorite 64", "andesite 64",
            "granite 64", "cobblestone 64", "cobblestone 64", "cobblestone 64", "crafting_table 1", "iron_ingot 3");
        standAt(context, server, 0, Y, 0);
        JsonObject result = runTool(context, "craft_item", object("item", "bucket"), 2400);
        check(succeeded(result), "craft a bucket with a full bag: " + summary(result));
        check(serverCount(server, "bucket") == 1, "bucket carried " + serverCount(server, "bucket"));
        check(serverCount(server, "crafting_table") == 1, "table carried " + serverCount(server, "crafting_table"));
        // Only the kind carried most goes out (26 stacks of cobblestone): the other ground blocks stay.
        check(serverCount(server, "diorite") == 64 * 6, "diorite thrown: " + serverCount(server, "diorite"));
        check(serverCount(server, "andesite") == 64, "andesite thrown: " + serverCount(server, "andesite"));
        check(serverCount(server, "granite") == 64, "granite thrown: " + serverCount(server, "granite"));
        check(serverCount(server, "cobblestone") < 64 * 26, "cobblestone carried " + serverCount(server, "cobblestone"));
    }

    /** A pig killed with every bag slot taken: its pork is in the bag after the call, ground blocks out for it. */
    private static void killFullBag(ClientGameTestContext context, TestServerContext server) {
        openFloor(context, server);
        fullBag(context, server, "iron_sword 1");
        standAt(context, server, 0, Y, 0);
        context.runOnClient(client -> client.player.getInventory().setSelectedSlot(0));
        server.runCommand("summon minecraft:pig 3.5 " + Y + " 0.5 {NoAI:1b}");
        context.waitTicks(20);
        JsonObject params = new JsonObject();
        params.addProperty("target", "pig");
        params.addProperty("pick_up_drops", true);
        JsonObject result = runTool(context, "engage_entity", params, 1600);
        JsonObject metrics = result.has("metrics") ? result.getAsJsonObject("metrics") : new JsonObject();
        String drops = metrics.has("drops") ? metrics.get("drops").toString() : "none";
        System.out.println("CONFINED_WORK_DROPS " + drops);
        check(succeeded(result), "kill a pig with a full bag: " + summary(result) + " drops=" + drops);
        check(serverCount(server, "porkchop") > 0, "no porkchop in the bag: drops=" + drops);
        check(metrics.getAsJsonObject("drops").get("left").isJsonNull(), "drops left on the ground: " + drops);
        check(serverCount(server, "iron_sword") == 1, "the sword is gone: drops=" + drops);
    }

    /** A full bag stored into the home chest eight blocks off: the bag has room after, the chest holds it, the kept sword stays. */
    private static void storeAtHomeChest(ClientGameTestContext context, TestServerContext server) {
        openFloor(context, server);
        server.runCommand("setblock 8 " + Y + " 0 minecraft:chest");
        fullBag(context, server, "iron_sword 1");
        standAt(context, server, 0, Y, 0);
        JsonObject params = new JsonObject();
        params.add("keep", array("iron_sword", "cobblestone"));
        String life = "{\"home\": {\"name\": \"test home\", \"pos\": [7, " + Y + ", 0], \"dimension\": \"minecraft:overworld\", "
            + "\"storage\": [{\"pos\": [8, " + Y + ", 0], \"holds\": [\"*\"]}]}}";
        JsonObject result = runProcess(context, "store_items", params.toString(), 2400, null, life);
        System.out.println("CONFINED_WORK_TOOL store_items " + summary(result));
        int free = context.computeOnClient(client -> {
            int empty = 0;
            for (int slot = 0; slot < 36; slot++) if (client.player.getInventory().getItem(slot).isEmpty()) empty++;
            return empty;
        });
        int inChest = server.computeOnServer(s -> {
            var chest = (net.minecraft.world.level.block.entity.ChestBlockEntity) s.overworld().getBlockEntity(new BlockPos(8, Y, 0));
            int total = 0;
            for (int slot = 0; slot < chest.getContainerSize(); slot++) if (!chest.getItem(slot).isEmpty()) total++;
            return total;
        });
        check(succeeded(result), "store_items at the home chest: " + summary(result));
        check(free >= 15, "the bag has " + free + " free slots after storing");
        check(inChest >= 15, "the chest holds " + inChest + " stacks");
        check(serverCount(server, "iron_sword") == 1, "the kept sword is gone");
    }

    private static JsonObject scoop(int x, int y, int z, String filled) {
        JsonObject params = cell(x, y, z);
        params.addProperty("item", "bucket");
        params.add("required_watched_item_deltas", deltas(filled));
        return params;
    }

    /**
     * Every one of the 36 bag slots taken: the given stacks first, then stone of
     * the kinds a long dig brings back, and one stack of gravel.
     */
    private static void fullBag(ClientGameTestContext context, TestServerContext server, String... first) {
        server.runCommand("clear @p");
        List<String> stacks = new ArrayList<>(List.of(first));
        String[][] rest = {{"cobblestone 64", "20"}, {"diorite 64", "5"}, {"andesite 64", "4"}, {"granite 64", "3"},
            {"tuff 64", "1"}, {"dirt 64", "1"}, {"gravel 19", "1"}};
        for (String[] kind : rest) for (int i = 0; i < Integer.parseInt(kind[1]); i++) stacks.add(kind[0]);
        for (int slot = 0; slot < 36; slot++) {
            server.runCommand("item replace entity @p container." + slot + " with minecraft:" + stacks.get(slot));
        }
        context.waitFor(client -> {
            int taken = 0;
            for (int slot = 0; slot < 36; slot++) if (!client.player.getInventory().getItem(slot).isEmpty()) taken++;
            return taken == 36;
        }, 200);
    }

    /** How many of an item lie on the ground as dropped stacks. */
    private static int onGround(TestServerContext server, String item) {
        return server.computeOnServer(s -> {
            int total = 0;
            for (var entity : s.overworld().getAllEntities()) {
                if (entity instanceof net.minecraft.world.entity.item.ItemEntity drop
                    && BuiltInRegistries.ITEM.getKey(drop.getItem().getItem()).getPath().equals(item)) {
                    total += drop.getItem().getCount();
                }
            }
            return total;
        });
    }

    private static JsonObject step(String label, String group, String tool, JsonObject params) {
        JsonObject step = new JsonObject();
        step.addProperty("label", label);
        step.addProperty("group", group);
        step.addProperty("tool", tool);
        step.add("params", params);
        return step;
    }

    /** Fill this many empty buckets at the pool, each from a lava source read_area finds there. */
    private static void fetchLava(JsonArray plan, int count) {
        for (int i = 0; i < count; i++) {
            JsonObject params = new JsonObject();
            params.addProperty("item", "bucket");
            params.add("required_watched_item_deltas", deltas("lava_bucket"));
            JsonObject fill = step("lava fill", "fetch", "use_on_block", params);
            JsonArray box = new JsonArray();
            box.add(cellArray(15, Y - 1, -1));
            box.add(cellArray(18, Y - 1, 1));
            fill.add("lava_from", box);
            plan.add(fill);
        }
    }

    /** Water or lava poured into a frame cell (x, Y + dy, 0), or the poured water scooped back. */
    private static void pour(JsonArray plan, String what, String group, int x, int dy, int standX) {
        JsonObject params = cell(x, Y + dy, 0);
        JsonArray stands = new JsonArray();
        stands.add(cellArray(standX, Y + 1, 2));
        params.add("stand_points", stands);
        params.addProperty("item", what.equals("scoop") ? "bucket" : what + "_bucket");
        if (what.equals("scoop")) params.add("required_watched_item_deltas", deltas("water_bucket"));
        plan.add(step(what + " " + x + "," + dy, group, "use_on_block", params));
    }

    private static void report(List<Step> steps, double wall) {
        Map<String, Double> byGroup = new LinkedHashMap<>();
        Map<String, Integer> cellsInGroup = new LinkedHashMap<>();
        for (Step step : steps) {
            System.out.println(String.format(java.util.Locale.ROOT, "CAST_STEP %-12s %-7s %-13s %6.2fs %s",
                step.label(), step.group(), step.tool(), step.seconds(), summary(step.result())));
            byGroup.merge(step.group(), step.seconds(), Double::sum);
            if (step.label().startsWith("lava ")) cellsInGroup.merge(step.group(), 1, Integer::sum);
        }
        long fills = steps.stream().filter(step -> step.label().equals("lava fill")).count();
        double fetch = fills == 0 ? 0 : byGroup.getOrDefault("fetch", 0.0) / fills;
        double cells = 0;
        for (Step step : steps) {
            if (!step.label().startsWith("lava ") || step.label().equals("lava fill")) continue;
            double pours = steps.stream().filter(other -> other.group().equals(step.group())
                && other.label().startsWith("lava ")).mapToDouble(Step::seconds).sum();
            double water = (byGroup.get(step.group()) - pours) / cellsInGroup.get(step.group());
            double cell = step.seconds() + fetch + water;
            cells += cell;
            System.out.println(String.format(java.util.Locale.ROOT,
                "CAST_CELL %-5s pour=%.2fs fetch=%.2fs water_share=%.2fs cell=%.2fs", step.label().substring(5),
                step.seconds(), fetch, water, cell));
        }
        double tools = steps.stream().mapToDouble(Step::seconds).sum();
        System.out.println(String.format(java.util.Locale.ROOT,
            "CAST_TOTAL mould=%.2fs cells=%.2fs read=%.2fs light=%.2fs tools=%.2fs wall=%.2fs calls=%d",
            byGroup.getOrDefault("mould", 0.0), cells, byGroup.getOrDefault("read", 0.0),
            byGroup.getOrDefault("light", 0.0), tools, wall, steps.size()));
    }

    private static JsonObject deltas(String filled) {
        JsonObject change = new JsonObject();
        change.addProperty("bucket", -1);
        change.addProperty(filled, 1);
        return change;
    }

    /** A plan of production tool calls in one Python process (confined_work_tool.py --plan), each step as it ended. */
    private static List<Step> runPlan(ClientGameTestContext context, JsonArray plan, int maxTicks) {
        List<String> lines = java.util.Collections.synchronizedList(new ArrayList<>());
        JsonObject done = runProcess(context, "--plan", plan.toString(), maxTicks, lines);
        List<Step> steps = new ArrayList<>();
        for (String line : lines) {
            JsonObject step = JsonParser.parseString(line).getAsJsonObject();
            JsonObject result = step.getAsJsonObject("result");
            double seconds = result.has("tool_elapsed_s") ? result.get("tool_elapsed_s").getAsDouble() : -1;
            steps.add(new Step(step.get("label").getAsString(), step.get("group").getAsString(),
                step.get("tool").getAsString(), result, seconds));
            if (!succeeded(result)) {
                JsonObject metrics = result.has("metrics") && result.get("metrics").isJsonObject()
                    ? result.getAsJsonObject("metrics") : new JsonObject();
                JsonObject shown = new JsonObject();
                for (String key : List.of("effect_cell", "attempts", "target", "observe_pos", "initial_distance",
                    "final_distance", "stand_target", "observed_after", "use")) {
                    if (metrics.has(key)) shown.add(key, metrics.get(key));
                }
                String text = shown.toString();
                System.out.println("CAST_FAILED " + step.get("label").getAsString() + " "
                    + text.substring(0, Math.min(8000, text.length())));
            }
        }
        System.out.println("CAST_PLAN " + done);
        return steps;
    }

    private static JsonObject cell(int x, int y, int z) {
        JsonObject out = new JsonObject();
        out.add("pos", cellArray(x, y, z));
        return out;
    }

    private static JsonArray cellArray(int x, int y, int z) {
        JsonArray out = new JsonArray();
        out.add(x); out.add(y); out.add(z);
        return out;
    }

    /** The production tool in a Python process, with the client ticking until it ends. */
    private static JsonObject runTool(ClientGameTestContext context, String tool, JsonObject params, int maxTicks) {
        JsonObject result = runProcess(context, tool, params.toString(), maxTicks, null);
        System.out.println("CONFINED_WORK_TOOL " + tool + " " + summary(result));
        return result;
    }

    /** confined_work_tool.py on this client's IPC; its step lines, when asked for, are added to steps as they come. */
    static JsonObject runProcess(ClientGameTestContext context, String tool, String params, int maxTicks,
                                         List<String> steps) {
        return runProcess(context, tool, params, maxTicks, steps, null);
    }

    /** With life: the Agent's profile changes (a home and its storage) the tool reads, as JSON. */
    static JsonObject runProcess(ClientGameTestContext context, String tool, String params, int maxTicks,
                                         List<String> steps, String life) {
        Path root = Path.of("").toAbsolutePath();
        while (root != null && !Files.isDirectory(root.resolve("minebot"))) root = root.getParent();
        check(root != null, "cannot locate the worktree for the Python tool");
        String configuredPython = System.getenv("MINEBOT_GAMETEST_PYTHON");
        String python = configuredPython != null && !configuredPython.isBlank()
            ? configuredPython
            : root.resolve(".venv/bin/python").toString();
        if (configuredPython == null || configuredPython.isBlank()) {
            Path worktreePython = Path.of(python);
            if (!Files.isExecutable(worktreePython)) {
                python = Path.of(System.getProperty("user.home"), "MineBot", ".venv", "bin", "python").toString();
            }
        }
        Path script = root.resolve("minecraft/client/body/src/gametest/resources").resolve(
            tool.startsWith("session:") ? "body_session.py" : "confined_work_tool.py");
        List<String> command = new ArrayList<>(List.of(python, "-B", "-u", script.toString(),
            String.valueOf(Integer.getInteger("minebot.client.ipc_port", 8768)), tool, params));
        if (life != null) command.add(life);
        ProcessBuilder builder = new ProcessBuilder(command).directory(root.toFile());
        builder.environment().put("PYTHONPATH", root.toString());
        builder.environment().put("PYTHONDONTWRITEBYTECODE", "1");
        builder.redirectError(ProcessBuilder.Redirect.INHERIT);
        AtomicReference<String> line = new AtomicReference<>();
        Process process;
        try {
            process = builder.start();
        } catch (IOException error) {
            throw new AssertionError("the Python tool did not start", error);
        }
        Thread reader = Thread.ofPlatform().daemon().start(() -> {
            try (BufferedReader in = new BufferedReader(new InputStreamReader(process.getInputStream(), StandardCharsets.UTF_8))) {
                for (String next; (next = in.readLine()) != null; ) {
                    if (next.startsWith("CONFINED_WORK_RESULT ")) line.set(next.substring("CONFINED_WORK_RESULT ".length()));
                    if (steps != null && next.startsWith("CONFINED_WORK_STEP ")) steps.add(next.substring("CONFINED_WORK_STEP ".length()));
                    if (next.equals("CAST_ARMED")) StandingOrderGameTest.armed = true;
                    if (next.equals("CAST_FIRE")) BodyClientGameTest.ignite = true;
                    if (next.startsWith("CAST_")) System.out.println(next);
                }
            } catch (IOException ignored) {
                // the process ended
            }
        });
        int ticks = 0;
        while (process.isAlive() && ticks++ < maxTicks) {
            context.waitTick();
            if (tool.equals("session:splitFight")) SplitFightGameTest.tick(context);
            if (tool.equals("session:burningFight") && BodyClientGameTest.ignite) {
                BodyClientGameTest.ignite = false;
                var server = context.computeOnClient(client -> client.getSingleplayerServer());
                server.execute(() -> server.getPlayerList().getPlayers().getFirst().setRemainingFireTicks(300));
            }
            if (tool.equals("session:standingOrder")) StandingOrderGameTest.tick();
            if (tool.equals("session:miningReturn")) MiningReturnGameTest.tick(context);
        }
        if (process.isAlive()) {
            process.destroyForcibly();
            throw new AssertionError(tool + " did not end within " + maxTicks + " ticks");
        }
        try {
            reader.join(5000);
        } catch (InterruptedException error) {
            Thread.currentThread().interrupt();
        }
        check(line.get() != null, tool + " printed no result (exit " + process.exitValue() + ")");
        return JsonParser.parseString(line.get()).getAsJsonObject();
    }

    // The fixed soft scope, driven over the Body's raw IPC (no Python runtime).
    private static int scopeLegCommits;

    private static int[] at(int x, int y, int z) {
        return new int[] {x, y, z};
    }

    private static JsonArray ints(int[] cell) {
        JsonArray out = new JsonArray();
        for (int value : cell) out.add(value);
        return out;
    }

    private static int scopeD(int[] lo, int[] hi, BlockPos cell) {
        int[] p = {cell.getX(), cell.getY(), cell.getZ()};
        int d = 0;
        for (int i = 0; i < 3; i++) d += Math.max(Math.max(lo[i] - p[i], 0), p[i] - hi[i]);
        return d;
    }

    private static void setScope(BodyIpc body, int rev, int[] lo, int[] hi) {
        JsonObject params = new JsonObject();
        params.addProperty("policy_rev", rev);
        params.addProperty("digest", "gametest-" + rev);
        params.add("constraint_ids", array("gametest-box"));
        if (lo == null) {
            params.add("region", com.google.gson.JsonNull.INSTANCE);
        } else {
            JsonObject region = new JsonObject();
            region.addProperty("dimension", "minecraft:overworld");
            region.add("lo", ints(lo));
            region.add("hi", ints(hi));
            params.add("region", region);
        }
        params.addProperty("watch_ms", 1000);
        JsonObject reply = body.command("setScope", params, 40);
        JsonObject set = reply.has("scope_set") ? reply.getAsJsonObject("scope_set") : new JsonObject();
        check("scope_set".equals(reply.get("reason").getAsString()) && set.has("policy_rev") && set.get("policy_rev").getAsInt() == rev
            && set.get("monitor").getAsBoolean() == (lo != null), "setScope reply: " + reply.get("reason") + " " + set);
    }

    /** Every event of this name that has come, waiting a few ticks for stragglers. */
    private static List<JsonObject> drain(BodyIpc body, String name) {
        List<JsonObject> out = new ArrayList<>();
        while (true) {
            try {
                out.add(body.bodyEvent(name, 2, () -> {}).getAsJsonObject("data"));
            } catch (AssertionError none) {
                return out;
            }
        }
    }

    private static BlockPos feet(ClientGameTestContext context) {
        return context.computeOnClient(client -> client.player.blockPosition());
    }

    private static String walkTo(BodyIpc body, int x, int z) {
        return body.startObjective("goto:" + x + ":" + Y + ":" + z, 300);
    }

    private static JsonObject scopeFacts(JsonObject end) {
        return end.has("scope") && end.get("scope").isJsonObject() ? end.getAsJsonObject("scope") : new JsonObject();
    }

    /** One stopped walk: failed scope_changed, one scopeStop from dFrom to dTo, one landing near the edge. */
    private static void checkStoppedOnce(BodyIpc body, ClientGameTestContext context, String walk, JsonObject end,
                                         int dFrom, int dTo, int maxLandD) {
        context.waitTicks(30);
        List<JsonObject> stops = drain(body, "scopeStop");
        List<JsonObject> landed = drain(body, "scopeLanded");
        List<JsonObject> missed = drain(body, "scopeMissed");
        JsonObject facts = scopeFacts(end);
        String summary = "end=" + end.get("status") + "/" + end.get("reason") + " scope=" + facts + " stops=" + stops
            + " landed=" + landed + " missed=" + missed + " feet=" + feet(context);
        System.out.println("CONFINED_WORK_SCOPE " + summary);
        check("failed".equals(end.get("status").getAsString()) && "scope_changed".equals(end.get("reason").getAsString()),
            "the walk was not stopped by the scope: " + summary);
        check(facts.has("d_from") && facts.get("d_from").getAsInt() == dFrom && facts.get("d_to").getAsInt() == dTo
            && facts.get("dispatched").getAsBoolean(), "terminal scope facts: " + summary);
        check(stops.size() == 1 && walk.equals(stops.get(0).get("action_id").getAsString())
            && stops.get(0).get("d_from").getAsInt() == dFrom && stops.get(0).get("d_to").getAsInt() == dTo,
            "not exactly one scopeStop " + dFrom + "->" + dTo + ": " + summary);
        check(landed.size() == 1 && landed.get(0).get("d").getAsInt() <= maxLandD
            && landed.get(0).get("max_d").getAsInt() >= dTo, "landing: " + summary);
        check(missed.isEmpty(), "a sample was missed: " + summary);
    }

    private static void checkNoStop(BodyIpc body, ClientGameTestContext context, String what, JsonObject end) {
        List<JsonObject> stops = drain(body, "scopeStop");
        List<JsonObject> missed = drain(body, "scopeMissed");
        String summary = what + " end=" + end.get("status") + "/" + end.get("reason") + " stops=" + stops + " missed=" + missed
            + " feet=" + feet(context);
        System.out.println("CONFINED_WORK_SCOPE " + summary);
        check("completed".equals(end.get("status").getAsString()), "the walk did not complete: " + summary);
        check(stops.isEmpty() && missed.isEmpty(), "the scope stopped it: " + summary);
    }

    /** A one-cell box: a walk out is stopped once, on 0 to 1, and lands a cell or two out. */
    private static void scopeNarrowBox(ClientGameTestContext context, TestServerContext server) {
        openFloor(context, server);
        standAt(context, server, 0, Y, 0);
        try (BodyIpc body = BodyIpc.connect(context)) {
            try {
                setScope(body, 1, at(0, Y, 0), at(0, Y, 0));
                String walk = walkTo(body, 6, 0);
                JsonObject end = body.terminal(walk, 340, () -> {});
                checkStoppedOnce(body, context, walk, end, 0, 1, 2);
                check(feet(context).getX() <= 3, "the Body went on after the stop: " + feet(context));
            } finally {
                setScope(body, 2, null, null);
            }
        }
    }

    /** Standing on the edge, walking along it and inward: never stopped. */
    private static void scopeEdge(ClientGameTestContext context, TestServerContext server) {
        openFloor(context, server);
        standAt(context, server, 3, Y, 0);
        try (BodyIpc body = BodyIpc.connect(context)) {
            try {
                setScope(body, 1, at(-3, Y, -3), at(3, Y, 3));
                context.waitTicks(40);
                checkNoStop(body, context, "along", body.terminal(walkTo(body, 3, 3), 340, () -> {}));
                checkNoStop(body, context, "inward", body.terminal(walkTo(body, -2, 0), 340, () -> {}));
                checkNoStop(body, context, "along-west", body.terminal(walkTo(body, -3, 0), 340, () -> {}));
                checkNoStop(body, context, "along-north", body.terminal(walkTo(body, -3, -3), 340, () -> {}));
            } finally {
                setScope(body, 2, null, null);
            }
        }
    }

    /**
     * Java's direct path: an inner target behind a bedrock wall across the box is reached only by a
     * detour out of it, stopped once on 0 to 1. Starting outside at d=1 and going farther stops once on
     * 1 to 2; from d=2 inward (2, 1, 0) is never stopped.
     */
    private static void scopeDetour(ClientGameTestContext context, TestServerContext server) {
        openFloor(context, server);
        server.runCommand(fill(2, Y, -1, 2, Y + 2, 1, "bedrock"));
        standAt(context, server, 0, Y, 0);
        try (BodyIpc body = BodyIpc.connect(context)) {
            try {
                setScope(body, 1, at(0, Y, -1), at(4, Y, 1));
                String detour = walkTo(body, 4, 0);
                checkStoppedOnce(body, context, detour, body.terminal(detour, 340, () -> {}), 0, 1, 2);
                server.runCommand(fill(2, Y, -1, 2, Y + 2, 1, "air"));
                standAt(context, server, 5, Y, 0);
                drain(body, "scopeLanded");
                String farther = walkTo(body, 9, 0);
                checkStoppedOnce(body, context, farther, body.terminal(farther, 340, () -> {}), 1, 2, 3);
                standAt(context, server, 6, Y, 0);
                drain(body, "scopeLanded");
                checkNoStop(body, context, "inward 2-1-0", body.terminal(walkTo(body, 3, 0), 340, () -> {}));
            } finally {
                setScope(body, 2, null, null);
            }
        }
    }

    private static JsonObject legCommit(String commitId, String op, String setting, int pause, int policyRev) {
        JsonObject commit = new JsonObject();
        commit.addProperty("commit_id", commitId);
        commit.addProperty("op", op);
        commit.addProperty("setting", setting);
        if (pause >= 0) commit.addProperty("pause", pause);
        commit.add("scope", com.google.gson.JsonNull.INSTANCE);
        commit.addProperty("policy_rev", policyRev);
        return commit;
    }

    /**
     * keep_moving with a scope walks only through foot cells inside it for seconds. Paused by a walk,
     * the legs are not resumed after the scope changes: a grant at the old revision is refused.
     */
    private static void scopeLegs(ClientGameTestContext context, TestServerContext server) {
        openFloor(context, server);
        standAt(context, server, 0, Y, 0);
        int[] lo = at(-4, Y, -4), hi = at(4, Y, 4);
        try (BodyIpc body = BodyIpc.connect(context)) {
            try {
                setScope(body, 1, lo, hi);
                String setting = "gametest-scope-legs-" + (++scopeLegCommits);
                JsonObject movement = new JsonObject();
                movement.addProperty("mode", "keep_moving");
                movement.addProperty("radius", 10);
                movement.addProperty("sprint", true);
                movement.add("commit", legCommit(setting, "install", setting, -1, 1));
                JsonObject installed = body.command("setMovement", movement, 40);
                check("movement_set".equals(installed.get("reason").getAsString()), "legs refused: " + installed.get("reason"));
                int maxD = 0;
                double travelled = 0.0;
                net.minecraft.world.phys.Vec3 last = context.computeOnClient(client -> client.player.position());
                for (int i = 0; i < 200; i++) {
                    context.waitTick();
                    maxD = Math.max(maxD, scopeD(lo, hi, feet(context)));
                    net.minecraft.world.phys.Vec3 now = context.computeOnClient(client -> client.player.position());
                    travelled += now.distanceTo(last);
                    last = now;
                }
                List<JsonObject> early = drain(body, "scopeStop");
                String walking = "max_d=" + maxD + " travelled=" + travelled + " stops=" + early + " movement="
                    + body.state().getAsJsonObject("movement");
                System.out.println("CONFINED_WORK_SCOPE legs " + walking);
                check(maxD == 0 && early.isEmpty(), "the legs left the scope: " + walking);
                check(travelled >= 3.0, "the legs did not walk: " + walking);
                JsonObject walked = body.terminal(walkTo(body, 2, 2), 340, () -> {});
                check("completed".equals(walked.get("status").getAsString()), "the leg action failed: " + walked.get("reason"));
                int pause = body.bodyEvent("legs_resume_wanted", 40, () -> {}).getAsJsonObject("data").get("pause").getAsInt();
                setScope(body, 2, at(-2, Y, -2), at(2, Y, 2));
                JsonObject old = body.command("resumeLegs", legCommit("gametest-scope-resume-1", "resume", setting, pause, 1), 40);
                JsonObject newer = body.command("resumeLegs", legCommit("gametest-scope-resume-2", "resume", setting, pause, 2), 40);
                net.minecraft.world.phys.Vec3 from = context.computeOnClient(client -> client.player.position());
                context.waitTicks(60);
                double moved = context.computeOnClient(client -> client.player.position()).distanceTo(from);
                String summary = walking + " old=" + old.get("reason") + " newer=" + newer.get("reason") + " moved_after=" + moved;
                System.out.println("CONFINED_WORK_SCOPE legs " + summary);
                check("legs_resume_refused:scope_changed".equals(old.get("reason").getAsString()),
                    "a grant at the old scope was taken: " + summary);
                check(!"legs_resume_granted".equals(newer.get("reason").getAsString()), "the old legs resumed: " + summary);
                check(moved < 0.5, "the paused legs walked: " + summary);
            } finally {
                JsonObject stand = new JsonObject();
                stand.addProperty("mode", "stand");
                body.command("setMovement", stand, 40);
                setScope(body, 3, null, null);
            }
        }
    }

    /** The client stalls longer than watch_ms while a walk runs: stopped once as missed, not counted as kept. */
    private static void scopeMissedSample(ClientGameTestContext context, TestServerContext server) {
        openFloor(context, server);
        standAt(context, server, 0, Y, 0);
        try (BodyIpc body = BodyIpc.connect(context)) {
            try {
                setScope(body, 1, at(-8, Y, -4), at(10, Y, 4));
                String walk = walkTo(body, 9, 0);
                context.waitTicks(10);
                try {
                    Thread.sleep(1500);
                } catch (InterruptedException error) {
                    Thread.currentThread().interrupt();
                }
                JsonObject end = body.terminal(walk, 340, () -> {});
                context.waitTicks(30);
                List<JsonObject> missed = drain(body, "scopeMissed");
                List<JsonObject> stops = drain(body, "scopeStop");
                JsonObject facts = scopeFacts(end);
                String summary = "end=" + end.get("status") + "/" + end.get("reason") + " scope=" + facts + " missed=" + missed
                    + " stops=" + stops;
                System.out.println("CONFINED_WORK_SCOPE missed " + summary);
                check("scope_changed".equals(end.get("reason").getAsString()) && facts.has("missed"), "not stopped as missed: " + summary);
                check(missed.size() == 1 && missed.get(0).get("gap_ms").getAsLong() > 1000
                    && walk.equals(missed.get(0).get("action_id").getAsString()), "not one scopeMissed: " + summary);
                check(stops.isEmpty(), "a stop as well: " + summary);
            } finally {
                setScope(body, 2, null, null);
            }
        }
    }

    // A dedicated return judged by its route. In blocks a step between two
    // standable cells side by side cannot be shut, so the direct way is shut by height: R is the column
    // x 0, z 0, y Y..Y+1 over a bedrock cell at its foot, entered from above it. The Body starts at
    // S (1,Y,0), d 1, under a bedrock ceiling at Y+2 that stops the jump straight in; the only way is
    // S, A (1,Y,1) d 2, up to B (0,Y+1,1) d 1, into E (0,Y+1,0) d 0. Three segments; the climb A to B
    // is two cell edges, so L in cell edges is 4, 3, 1, 0.
    private static final int[] RETURN_LO = {0, Y, 0};
    private static final int[] RETURN_HI = {0, Y + 1, 0};

    private static void returnCorridor(ClientGameTestContext context, TestServerContext server, boolean sealed) {
        openFloor(context, server);
        server.runCommand(fill(-2, Y - 1, -2, 3, Y + 3, 3, "bedrock"));
        int[][] open = {{1, Y, 0}, {1, Y + 1, 0}, {1, Y, 1}, {1, Y + 1, 1}, {1, Y + 2, 1},
            {0, Y + 1, 1}, {0, Y + 2, 1}, {0, Y + 1, 0}, {0, Y + 2, 0}};
        for (int[] cell : open) server.runCommand("setblock " + cell[0] + " " + cell[1] + " " + cell[2] + " air");
        if (sealed) server.runCommand("setblock 0 " + (Y + 2) + " 1 bedrock");
        server.runCommand("kill @e[type=item]");
    }

    private static String returnInto(BodyIpc body, int rev) {
        JsonObject params = new JsonObject();
        params.addProperty("policy_rev", rev);
        return body.startCommand("returnInto", params, 400);
    }

    /** The return's terminal, with d of every tick's foot cell kept as it changes. */
    private static JsonObject walkReturn(BodyIpc body, ClientGameTestContext context, String id, List<Integer> ds,
                                         Runnable alsoEachTick) {
        return body.terminal(id, 440, () -> {
            int d = scopeD(RETURN_LO, RETURN_HI, feet(context));
            if (ds.isEmpty() || ds.get(ds.size() - 1) != d) ds.add(d);
            alsoEachTick.run();
        });
    }

    private static List<Integer> ints(List<JsonObject> rows, String op, String key) {
        List<Integer> out = new ArrayList<>();
        for (JsonObject row : rows) if (op.equals(row.get("op").getAsString()) && row.has(key)) out.add(row.get(key).getAsInt());
        return out;
    }

    /** key of every completed segment: segment rows, and the entry into R when it was a path cell. */
    private static List<Integer> walked(List<JsonObject> rows, String key) {
        List<Integer> out = new ArrayList<>();
        for (JsonObject row : rows) {
            String op = row.get("op").getAsString();
            if (op.equals("segment") || (op.equals("inside") && row.get("L_to").getAsInt() < row.get("L_from").getAsInt())) {
                out.add(row.get(key).getAsInt());
            }
        }
        return out;
    }

    private static String summary(String what, JsonObject end, List<Integer> ds, List<JsonObject> routes,
                                  List<JsonObject> stops, ClientGameTestContext context) {
        return what + " end=" + end.get("status") + "/" + end.get("reason") + " scope=" + scopeFacts(end)
            + " d=" + ds + " routes=" + routes + " stops=" + stops + " feet=" + feet(context);
    }

    /** A granted return: completed into R on a fresh d = 0, never stopped as outward. */
    private static void checkReturned(String summary, JsonObject end, List<JsonObject> routes, List<JsonObject> stops) {
        System.out.println("CONFINED_WORK_SCOPE " + summary);
        check("completed".equals(end.get("status").getAsString()) && "entered_scope".equals(end.get("reason").getAsString()),
            "the return did not enter R: " + summary);
        check(scopeFacts(end).has("d") && scopeFacts(end).get("d").getAsInt() == 0, "no fresh d=0 at the end: " + summary);
        check(stops.isEmpty(), "the return was stopped as outward: " + summary);
        check(ints(routes, "inside", "d").equals(List.of(0)), "no one inside row: " + summary);
        check(ints(routes, "closed", "segment").isEmpty(), "the route closed: " + summary);
    }

    /** S to E by the detour: an ordinary walk is refused at its first segment; the return is granted. */
    private static void scopeReturnDetour(ClientGameTestContext context, TestServerContext server) {
        returnCorridor(context, server, false);
        standAt(context, server, 1, Y, 0);
        try (BodyIpc body = BodyIpc.connect(context)) {
            try {
                setScope(body, 1, RETURN_LO, RETURN_HI);
                String walk = body.startObjective("goto:0:" + (Y + 1) + ":0", 300);
                checkStoppedOnce(body, context, walk, body.terminal(walk, 340, () -> {}), 1, 2, 2);
                standAt(context, server, 1, Y, 0);
                context.waitTicks(10);
                drain(body, "scopeLanded");
                List<Integer> ds = new ArrayList<>();
                String id = returnInto(body, 1);
                JsonObject end = walkReturn(body, context, id, ds, () -> {});
                context.waitTicks(5);
                List<JsonObject> routes = drain(body, "scopeRoute");
                List<JsonObject> stops = drain(body, "scopeStop");
                String said = summary("detour", end, ds, routes, stops, context);
                checkReturned(said, end, routes, stops);
                check(ds.equals(List.of(1, 2, 1, 0)), "d was not 1,2,1,0: " + said);
                check(ints(routes, "bind", "L_to").equals(List.of(4)), "the bound route is not 4 cell edges: " + said);
                check(walked(routes, "L_to").equals(List.of(3, 1, 0)), "L did not go 4,3,1,0: " + said);
                check(walked(routes, "segment").equals(List.of(1, 2, 3)), "segments not entered 1,2,3: " + said);
                check(routes.get(0).get("route").getAsString().equals(id) && routes.get(0).get("unit").getAsString().equals("cell_edges"),
                    "route id or unit: " + said);
            } finally {
                setScope(body, 2, null, null);
            }
        }
    }

    /** From A, d 2, the return goes 2, 1, 0 and is never stopped. */
    private static void scopeReturnInward(ClientGameTestContext context, TestServerContext server) {
        returnCorridor(context, server, false);
        standAt(context, server, 1, Y, 1);
        try (BodyIpc body = BodyIpc.connect(context)) {
            try {
                setScope(body, 1, RETURN_LO, RETURN_HI);
                List<Integer> ds = new ArrayList<>();
                JsonObject end = walkReturn(body, context, returnInto(body, 1), ds, () -> {});
                context.waitTicks(5);
                List<JsonObject> routes = drain(body, "scopeRoute");
                List<JsonObject> stops = drain(body, "scopeStop");
                String said = summary("inward", end, ds, routes, stops, context);
                checkReturned(said, end, routes, stops);
                check(ds.equals(List.of(2, 1, 0)), "d was not 2,1,0: " + said);
                check(ints(routes, "bind", "L_to").equals(List.of(3)) && walked(routes, "L_to").equals(List.of(1, 0)),
                    "L did not go 3,1,0: " + said);
            } finally {
                setScope(body, 2, null, null);
            }
        }
    }

    /** Put back to S once the return entered A: it went back along its route, so the route is lost, once. */
    private static void scopeReturnDeviated(ClientGameTestContext context, TestServerContext server) {
        returnCorridor(context, server, false);
        standAt(context, server, 1, Y, 0);
        try (BodyIpc body = BodyIpc.connect(context)) {
            try {
                setScope(body, 1, RETURN_LO, RETURN_HI);
                List<Integer> ds = new ArrayList<>();
                boolean[] pushed = {false};
                JsonObject end = walkReturn(body, context, returnInto(body, 1), ds, () -> {
                    if (!pushed[0] && ds.contains(2)) {
                        pushed[0] = true;
                        server.runCommand("tp @p 1.5 " + Y + " 0.5");
                    }
                });
                context.waitTicks(30);
                List<JsonObject> routes = drain(body, "scopeRoute");
                List<JsonObject> stops = drain(body, "scopeStop");
                List<JsonObject> landed = drain(body, "scopeLanded");
                String said = summary("deviated", end, ds, routes, stops, context) + " landed=" + landed;
                System.out.println("CONFINED_WORK_SCOPE " + said);
                check(pushed[0], "the Body never reached A: " + said);
                check("failed".equals(end.get("status").getAsString()) && "scope_unverified".equals(end.get("reason").getAsString()),
                    "the lost route did not stop the return as a block: " + said);
                List<String> why = new ArrayList<>();
                for (JsonObject row : routes) if ("closed".equals(row.get("op").getAsString())) why.add(row.get("why").getAsString());
                check(why.size() == 1 && (why.get(0).equals("route_deviated") || why.get(0).equals("route_longer")),
                    "not one closed row for a lost route: " + said);
                check(stops.isEmpty(), "stopped as outward as well: " + said);
                check(landed.size() == 1, "no landing after the close: " + said);
            } finally {
                setScope(body, 2, null, null);
            }
        }
    }

    /** Sealed off, the return finds no route and says it once; unblocked, the next return is granted. */
    private static void scopeReturnSealed(ClientGameTestContext context, TestServerContext server) {
        returnCorridor(context, server, true);
        standAt(context, server, 1, Y, 0);
        try (BodyIpc body = BodyIpc.connect(context)) {
            try {
                setScope(body, 1, RETURN_LO, RETURN_HI);
                List<Integer> ds = new ArrayList<>();
                JsonObject end = walkReturn(body, context, returnInto(body, 1), ds, () -> {});
                context.waitTicks(5);
                List<JsonObject> routes = drain(body, "scopeRoute");
                String said = summary("sealed", end, ds, routes, drain(body, "scopeStop"), context);
                System.out.println("CONFINED_WORK_SCOPE " + said);
                check("failed".equals(end.get("status").getAsString()) && "no_route_found".equals(end.get("reason").getAsString()),
                    "a sealed return did not say no route: " + said);
                check(routes.size() == 1 && "no_route".equals(routes.get(0).get("why").getAsString()), "not one no_route row: " + said);
                check(ds.equals(List.of(1)), "the Body moved: " + said);
                server.runCommand("setblock 0 " + (Y + 2) + " 1 air");
                List<Integer> again = new ArrayList<>();
                JsonObject open = walkReturn(body, context, returnInto(body, 1), again, () -> {});
                context.waitTicks(5);
                List<JsonObject> reroutes = drain(body, "scopeRoute");
                List<JsonObject> stops = drain(body, "scopeStop");
                checkReturned(summary("unblocked", open, again, reroutes, stops, context), open, reroutes, stops);
            } finally {
                setScope(body, 2, null, null);
            }
        }
    }

    /**
     * E takes the Body from a return: the return ends as cancelled, not as a block; protection walks
     * outward (scope_exempt) unwatched; a new return afterwards binds a route of its own and is granted.
     */
    private static void scopeReturnPreempted(ClientGameTestContext context, TestServerContext server) {
        returnCorridor(context, server, false);
        standAt(context, server, 1, Y, 0);
        try (BodyIpc body = BodyIpc.connect(context)) {
            try {
                setScope(body, 1, RETURN_LO, RETURN_HI);
                String first = returnInto(body, 1);
                body.bodyEvent("scopeRoute", 100, () -> {});
                body.cancel(first);
                JsonObject cancelled = body.terminal(first, 100, () -> {});
                JsonObject exempt = new JsonObject();
                exempt.addProperty("scope_exempt", true);
                String protect = body.startObjective("goto:1:" + Y + ":1", 300, exempt);
                JsonObject protectEnd = body.terminal(protect, 340, () -> {});
                context.waitTicks(5);
                drain(body, "scopeRoute");
                List<JsonObject> protectStops = drain(body, "scopeStop");
                List<Integer> ds = new ArrayList<>();
                String second = returnInto(body, 1);
                JsonObject end = walkReturn(body, context, second, ds, () -> {});
                context.waitTicks(5);
                List<JsonObject> routes = drain(body, "scopeRoute");
                List<JsonObject> stops = drain(body, "scopeStop");
                String said = summary("preempted", end, ds, routes, stops, context) + " cancelled=" + cancelled.get("status")
                    + "/" + cancelled.get("reason") + " protect=" + protectEnd.get("status") + " protectStops=" + protectStops;
                check(!"scope_unverified".equals(cancelled.get("reason").getAsString())
                    && !"completed".equals(cancelled.get("status").getAsString()), "the preempted return: " + said);
                check("completed".equals(protectEnd.get("status").getAsString()) && protectStops.isEmpty(),
                    "protection was watched by C: " + said);
                checkReturned(said, end, routes, stops);
                check(routes.get(0).get("route").getAsString().equals(second) && routes.get(0).get("version").getAsInt() == 1,
                    "the new return did not bind its own route: " + said);
                check(ds.equals(List.of(2, 1, 0)), "d was not 2,1,0 after protection: " + said);
            } finally {
                setScope(body, 2, null, null);
            }
        }
    }

    /** No action left running and no menu open for the next case. */
    private static void stopBody(ClientGameTestContext context) {
        context.runOnClient(client -> { if (client.player != null) client.player.closeContainer(); });
        try (BodyIpc body = BodyIpc.connect(context)) {
            body.primitive("stop", new JsonObject());
        }
        context.waitTicks(10);
    }

    private static boolean succeeded(JsonObject result) {
        return result.has("success") && result.get("success").getAsBoolean();
    }

    /** Success, reason and the facts a failure is read from; never the whole state. */
    private static String summary(JsonObject result) {
        StringBuilder out = new StringBuilder();
        out.append("success=").append(result.has("success") ? result.get("success") : "?");
        out.append(" reason=").append(result.has("reason") ? result.get("reason").getAsString() : "?");
        JsonObject metrics = result.has("metrics") && result.get("metrics").isJsonObject() ? result.getAsJsonObject("metrics") : new JsonObject();
        for (String key : List.of("position", "center", "open_cells", "blocked_cells", "blocks_needed", "blocks_held",
            "blocks_raised", "message", "origin", "temporary_furnace_site", "collected_total", "collected", "inventory_change",
            "crafting_table", "dug_down", "gathered", "watched_item_deltas", "made_room", "approach", "attempts",
            "variant_failures")) {
            if (metrics.has(key)) {
                String value = metrics.get(key).toString();
                out.append(' ').append(key).append('=').append(value, 0, Math.min(200, value.length()));
            }
        }
        return out.toString();
    }

    private static int serverCount(TestServerContext server, String item) {
        return server.computeOnServer(s -> {
            var player = s.getPlayerList().getPlayers().getFirst();
            int total = 0;
            for (int slot = 0; slot < player.getInventory().getContainerSize(); slot++) {
                ItemStack stack = player.getInventory().getItem(slot);
                if (!stack.isEmpty() && BuiltInRegistries.ITEM.getKey(stack.getItem()).getPath().equals(item)) total += stack.getCount();
            }
            return total;
        });
    }

    private static String block(TestServerContext server, BlockPos pos) {
        return server.computeOnServer(s -> BuiltInRegistries.BLOCK.getKey(s.overworld().getBlockState(pos).getBlock()).getPath());
    }

    private static int countItem(net.minecraft.client.Minecraft client, String item) {
        int total = 0;
        for (int slot = 0; slot < 36; slot++) {
            ItemStack stack = client.player.getInventory().getItem(slot);
            if (!stack.isEmpty() && BuiltInRegistries.ITEM.getKey(stack.getItem()).getPath().equals(item)) total += stack.getCount();
        }
        return total;
    }

    private static JsonObject object(String key, String value) {
        JsonObject out = new JsonObject();
        out.addProperty(key, value);
        return out;
    }

    private static JsonArray array(String... values) {
        JsonArray out = new JsonArray();
        for (String value : values) out.add(value);
        return out;
    }

    private static String fill(int x1, int y1, int z1, int x2, int y2, int z2, String block) {
        return "fill " + x1 + " " + y1 + " " + z1 + " " + x2 + " " + y2 + " " + z2 + " minecraft:" + block;
    }

    private static void check(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
    }
}
