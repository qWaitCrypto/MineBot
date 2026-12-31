package dev.minebot.client.body.gametest;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import net.fabricmc.fabric.api.client.gametest.v1.context.ClientGameTestContext;
import net.fabricmc.fabric.api.client.gametest.v1.context.TestServerContext;
import net.minecraft.core.BlockPos;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.entity.item.ItemEntity;
import net.minecraft.world.entity.player.Inventory;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.inventory.ContainerInput;
import net.minecraft.world.inventory.InventoryMenu;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.Items;
import net.minecraft.world.level.block.Blocks;

import static dev.minebot.client.body.gametest.BodyClientGameTest.check;

/**
 * Isolated client+server GameTests for real-click inventory cursor residue,
 * bounded recovery, output-slot injection during craft, full-bag refusal,
 * and hotbar weapon fallback.
 */
final class InventoryCursorGameTest {
    private static final int Y = 120;

    private InventoryCursorGameTest() {}

    static void run(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("difficulty easy");
        server.runCommand("time set day");
        server.runCommand("gamerule minecraft:spawn_mobs false");
        server.runCommand("gamerule minecraft:advance_time false");
        scenarioA_realClickCursorRecoveryThenCraftEquipPlace(context, server, body);
        scenarioB_simulatedOutputSlotOccupationDuringCraft(context, server, body);
        scenarioC_fullBagRefusesDropAndUsesHotbarWeaponFallback(context, server, body);
        scenarioD_dropItemExcludesSourceSlotAndRefusesWhenOnlySourceHasRoom(context, server, body);
        scenarioE_stowCursorRespectsMaxStackCap(context, server, body);
        scenarioF_fullBagNoSwordUsesHotbarPickaxeAndDealsDamage(context, server, body);
    }

    private static void resetArena(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        body.primitive("stop", new JsonObject());
        server.runCommand("kill @e[type=!minecraft:player]");
        server.runCommand("clear @p");
        server.runCommand("fill -6 " + (Y - 2) + " -6 8 " + (Y - 1) + " 8 stone");
        server.runCommand("fill -6 " + Y + " -6 8 " + (Y + 4) + " 8 air");
        server.runCommand("tp @p 0.5 " + Y + " 0.5 0 0");
        server.runOnServer(s -> {
            var player = s.getPlayerList().getPlayers().getFirst();
            player.doCloseContainer();
            player.inventoryMenu.setCarried(ItemStack.EMPTY);
            player.setHealth(player.getMaxHealth());
            player.getFoodData().setFoodLevel(20);
        });
        context.waitFor(c -> c.player.onGround()
            && c.player.inventoryMenu.getCarried().isEmpty()
            && countStorage(c.player, "oak_log") == 0
            && countStorage(c.player, "apple") == 0, 200);
        context.waitTicks(5);
    }

    private static int menuSlotFor(InventoryMenu menu, int storageSlot) {
        for (int i = 0; i < menu.slots.size(); i++) {
            var slot = menu.slots.get(i);
            if (slot.container instanceof Inventory && slot.getContainerSlot() == storageSlot) return i;
        }
        throw new AssertionError("No menu slot for storage " + storageSlot);
    }

    private static int countStorage(Player player, String item) {
        int total = 0;
        for (int i = 0; i < 41; i++) {
            ItemStack stack = player.getInventory().getItem(i);
            if (!stack.isEmpty() && BuiltInRegistries.ITEM.getKey(stack.getItem()).getPath().equals(item)) {
                total += stack.getCount();
            }
        }
        return total;
    }

    private static int countGrid(Player player, String item) {
        int total = 0;
        for (var slot : player.inventoryMenu.getInputGridSlots()) {
            ItemStack stack = slot.getItem();
            if (!stack.isEmpty() && BuiltInRegistries.ITEM.getKey(stack.getItem()).getPath().equals(item)) {
                total += stack.getCount();
            }
        }
        return total;
    }

    private static int countCarried(Player player, String item) {
        ItemStack stack = player.inventoryMenu.getCarried();
        if (!stack.isEmpty() && BuiltInRegistries.ITEM.getKey(stack.getItem()).getPath().equals(item)) {
            return stack.getCount();
        }
        return 0;
    }

    private static void giveRecipe(ClientGameTestContext context, TestServerContext server, String recipeId, net.minecraft.world.item.Item result) {
        server.runCommand("recipe give @p " + recipeId);
        context.waitFor(c -> c.player.getRecipeBook().getCollections().stream()
            .flatMap(col -> col.getRecipes().stream())
            .anyMatch(entry -> entry.display().result()
                .resolveForFirstStack(net.minecraft.world.item.crafting.display.SlotDisplayContext.fromLevel(c.level))
                .is(result)), 300);
    }

    private static void pickupStorageToCursor(ClientGameTestContext context, TestServerContext server, int storageSlot, String expectedItem) {
        pickupStorageToCursor(context, server, storageSlot, expectedItem, 1);
    }

    private static void pickupStorageToCursor(
        ClientGameTestContext context, TestServerContext server, int storageSlot, String expectedItem, int expectedCount
    ) {
        context.runOnClient(client -> {
            int menuSlot = menuSlotFor(client.player.inventoryMenu, storageSlot);
            client.gameMode.handleContainerInput(0, menuSlot, 0, ContainerInput.PICKUP, client.player);
        });
        int serverCarried = 0;
        for (int i = 0; i < 40; i++) {
            context.waitTicks(1);
            serverCarried = server.computeOnServer(s -> countCarried(s.getPlayerList().getPlayers().getFirst(), expectedItem));
            if (serverCarried == expectedCount) break;
        }
        int clientCarried = context.computeOnClient(c -> countCarried(c.player, expectedItem));
        check(serverCarried == expectedCount, "Expected server cursor to hold " + expectedCount + " " + expectedItem + " after real click, got " + serverCarried
            + " (clientCarried=" + clientCarried + ")");
        check(clientCarried == expectedCount, "Expected client cursor to hold " + expectedCount + " " + expectedItem + " after sync, got " + clientCarried);
    }

    private static int countGroundItems(TestServerContext server, String item) {
        return server.computeOnServer(s -> {
            int total = 0;
            for (var entity : s.overworld().getEntities(EntityType.ITEM, e -> e instanceof ItemEntity)) {
                ItemStack stack = entity.getItem();
                if (!stack.isEmpty() && BuiltInRegistries.ITEM.getKey(stack.getItem()).getPath().equals(item)) {
                    total += stack.getCount();
                }
            }
            return total;
        });
    }

    /**
     * Scenario A: Real click places 1 apple onto InventoryMenu.carried while grid 41..44 are empty.
     * Then execute personal craft (oak_log -> 4 oak_planks), repeat stowCursor (idempotent),
     * selectItem("furnace") from main inventory.11, and placeBlock furnace.
     */
    private static void scenarioA_realClickCursorRecoveryThenCraftEquipPlace(
        ClientGameTestContext context, TestServerContext server, BodyIpc body
    ) {
        resetArena(context, server, body);
        giveRecipe(context, server, "minecraft:oak_planks", Items.OAK_PLANKS);
        server.runCommand("item replace entity @p hotbar.0 with minecraft:oak_log 1");
        server.runCommand("item replace entity @p inventory.1 with minecraft:apple 1");
        server.runCommand("item replace entity @p inventory.2 with minecraft:furnace 1");
        context.waitFor(c -> countStorage(c.player, "oak_log") == 1
            && countStorage(c.player, "apple") == 1
            && countStorage(c.player, "furnace") == 1, 200);

        // Real click on storage slot 10 (inventory.1) picks up apple onto cursor.
        pickupStorageToCursor(context, server, 10, "apple");

        JsonObject before = body.state();
        JsonObject invBefore = before.getAsJsonObject("inventory");
        JsonObject usableBefore = before.getAsJsonObject("inventory_usable");
        JsonObject cursorBefore = before.getAsJsonObject("inventory_cursor");
        System.out.println("MINEBOT_INV_CURSOR A_BEFORE inv=" + invBefore + " usable=" + usableBefore + " cursor=" + cursorBefore);
        check(invBefore.has("apple") && invBefore.get("apple").getAsInt() == 1, "Total inventory must include cursor apple");
        check(!usableBefore.has("apple"), "Usable inventory must exclude cursor apple");
        check(!cursorBefore.get("empty").getAsBoolean() && cursorBefore.get("item").getAsString().equals("minecraft:apple"),
            "inventory_cursor must expose minecraft:apple");

        // Personal 2x2 craft should recover cursor apple, make 4 oak_planks once, keep grid empty.
        JsonObject craftParams = new JsonObject();
        JsonArray inputs = new JsonArray();
        JsonObject in0 = new JsonObject();
        in0.addProperty("slot", 0);
        in0.addProperty("item", "minecraft:oak_log");
        in0.addProperty("count", 1);
        inputs.add(in0);
        JsonObject out = new JsonObject();
        out.addProperty("slot", 1);
        out.addProperty("item", "minecraft:oak_planks");
        out.addProperty("count", 4);
        craftParams.add("inputs", inputs);
        craftParams.add("output", out);
        JsonObject craftTerminal = body.command("craftItem", craftParams, 400);
        context.waitTicks(10);

        int cPlanks = context.computeOnClient(c -> countStorage(c.player, "oak_planks"));
        int sPlanks = server.computeOnServer(s -> countStorage(s.getPlayerList().getPlayers().getFirst(), "oak_planks"));
        int cApple = context.computeOnClient(c -> countStorage(c.player, "apple"));
        int sApple = server.computeOnServer(s -> countStorage(s.getPlayerList().getPlayers().getFirst(), "apple"));
        int cCarried = context.computeOnClient(c -> c.player.inventoryMenu.getCarried().getCount());
        int sCarried = server.computeOnServer(s -> s.getPlayerList().getPlayers().getFirst().inventoryMenu.getCarried().getCount());
        int sGrid = server.computeOnServer(s -> countGrid(s.getPlayerList().getPlayers().getFirst(), "oak_log"));
        System.out.println("MINEBOT_INV_CURSOR A_AFTER_CRAFT terminal=" + craftTerminal.get("status") + "/" + craftTerminal.get("reason")
            + " planks=" + cPlanks + "/" + sPlanks + " apple=" + cApple + "/" + sApple
            + " carried=" + cCarried + "/" + sCarried + " grid=" + sGrid);
        check("completed".equals(craftTerminal.get("status").getAsString()), "craftItem failed: " + craftTerminal);
        check(craftTerminal.get("menu_clean").getAsBoolean(), "Expected menu_clean=true: " + craftTerminal);
        check(cPlanks == 4 && sPlanks == 4, "Expected exactly 4 oak_planks (no dupes), got " + cPlanks + "/" + sPlanks);
        check(cApple == 1 && sApple == 1, "Expected apple conserved in bag, got " + cApple + "/" + sApple);
        check(cCarried == 0 && sCarried == 0, "Expected cursor empty after craft, got " + cCarried + "/" + sCarried);
        check(sGrid == 0, "Expected crafting grid empty, got " + sGrid);

        // Repeat stowCursor must be a no-op (state unchanged, apple stays in same slot).
        JsonObject statePreRepeat = body.state();
        JsonObject repeatReply = body.primitive("stowCursor", new JsonObject());
        check(repeatReply.get("success").getAsBoolean(), "Repeat stowCursor failed: " + repeatReply);
        check(statePreRepeat.getAsJsonArray("inventory_slots").equals(repeatReply.getAsJsonArray("inventory_slots")),
            "Repeat stowCursor must not move any items");

        // Equip furnace from main inventory.2 (slot 11) and place it on adjacent ground.
        JsonObject selectParams = new JsonObject();
        selectParams.addProperty("item", "furnace");
        JsonObject selectReply = body.primitive("selectItem", selectParams);
        check(selectReply.get("success").getAsBoolean(), "selectItem furnace failed: " + selectReply);
        check("furnace".equals(selectReply.get("selected_item").getAsString()), "Expected furnace selected: " + selectReply);

        BlockPos support = new BlockPos(0, Y - 1, 2);
        BlockPos placed = support.above();
        JsonObject placeParams = new JsonObject();
        JsonArray target = new JsonArray();
        target.add(placed.getX()); target.add(placed.getY()); target.add(placed.getZ());
        placeParams.add("target", target);
        placeParams.addProperty("block_type", "furnace");
        JsonObject placeTerminal = body.command("placeBlock", placeParams, 200);
        context.waitTicks(10);
        boolean serverHasFurnace = server.computeOnServer(s -> s.overworld().getBlockState(placed).is(Blocks.FURNACE));
        System.out.println("MINEBOT_INV_CURSOR A_PLACE terminal=" + placeTerminal.get("status") + "/" + placeTerminal.get("reason")
            + " server_furnace=" + serverHasFurnace);
        check("completed".equals(placeTerminal.get("status").getAsString()), "placeBlock furnace failed: " + placeTerminal);
        check(serverHasFurnace, "Expected furnace placed on server at " + placed);
    }

    /**
     * Scenario B: Controlled server-injection simulation of an item landing in
     * the planned output slot during craft (NOT claimed to reproduce the
     * unlogged original live network race).
     */
    private static void scenarioB_simulatedOutputSlotOccupationDuringCraft(
        ClientGameTestContext context, TestServerContext server, BodyIpc body
    ) {
        resetArena(context, server, body);
        giveRecipe(context, server, "minecraft:oak_planks", Items.OAK_PLANKS);
        server.runCommand("item replace entity @p hotbar.0 with minecraft:oak_log 1");
        context.waitFor(c -> countStorage(c.player, "oak_log") == 1, 200);

        JsonObject craftParams = new JsonObject();
        JsonArray inputs = new JsonArray();
        JsonObject in0 = new JsonObject();
        in0.addProperty("slot", 0);
        in0.addProperty("item", "minecraft:oak_log");
        in0.addProperty("count", 1);
        inputs.add(in0);
        JsonObject out = new JsonObject();
        out.addProperty("slot", 1);
        out.addProperty("item", "minecraft:oak_planks");
        out.addProperty("count", 4);
        craftParams.add("inputs", inputs);
        craftParams.add("output", out);

        boolean[] injected = {false};
        String id = body.startCommand("craftItem", craftParams, 400);
        JsonObject terminal = body.terminal(id, 440, () -> {
            if (!injected[0] && context.computeOnClient(c -> countGrid(c.player, "oak_log") > 0)) {
                injected[0] = true;
                // Controlled simulation of an apple arriving into planned output slot 1 before result pickup.
                server.runOnServer(s -> {
                    var player = s.getPlayerList().getPlayers().getFirst();
                    player.getInventory().setItem(1, new ItemStack(Items.APPLE, 1));
                    player.inventoryMenu.broadcastChanges();
                });
            }
        });
        context.waitTicks(10);

        int sPlanks = server.computeOnServer(s -> countStorage(s.getPlayerList().getPlayers().getFirst(), "oak_planks"));
        int cPlanks = context.computeOnClient(c -> countStorage(c.player, "oak_planks"));
        int sApple = server.computeOnServer(s -> countStorage(s.getPlayerList().getPlayers().getFirst(), "apple"));
        int sCarried = server.computeOnServer(s -> s.getPlayerList().getPlayers().getFirst().inventoryMenu.getCarried().getCount());
        System.out.println("MINEBOT_INV_CURSOR B_SIMULATED_INJECTION injected=" + injected[0]
            + " terminal=" + terminal.get("status") + "/" + terminal.get("reason")
            + " planks=" + cPlanks + "/" + sPlanks + " apple=" + sApple + " carried=" + sCarried);
        check(injected[0], "Simulation hook did not fire while oak_log sat in crafting grid");
        check("completed".equals(terminal.get("status").getAsString()), "Scenario B craft failed: " + terminal);
        check(sPlanks == 4 && cPlanks == 4, "Expected 4 oak_planks, got " + cPlanks + "/" + sPlanks);
        check(sApple == 1 && sCarried == 0, "Expected apple in bag and cursor empty, got apple=" + sApple + " carried=" + sCarried);
    }

    /**
     * Scenario C: Full 36-slot bag with 1 apple on cursor via real click,
     * stone_pickaxe on hotbar.0, dirt on hotbar.1, stone_sword in inventory.11.
     * stowCursor must refuse with inventory_cursor_no_space (0 dropped items),
     * usable_melee_weapon must be stone_pickaxe, and engageEntity must switch
     * from dirt to stone_pickaxe rather than swinging dirt.
     */
    private static void scenarioC_fullBagRefusesDropAndUsesHotbarWeaponFallback(
        ClientGameTestContext context, TestServerContext server, BodyIpc body
    ) {
        resetArena(context, server, body);
        server.runCommand("item replace entity @p hotbar.0 with minecraft:stone_pickaxe 1");
        server.runCommand("item replace entity @p hotbar.1 with minecraft:dirt 16");
        server.runCommand("item replace entity @p inventory.1 with minecraft:apple 1");
        context.waitFor(c -> countStorage(c.player, "apple") == 1 && countStorage(c.player, "stone_pickaxe") == 1, 200);
        pickupStorageToCursor(context, server, 10, "apple");

        // Fill all 36 storage slots without touching the cursor apple.
        for (int slot = 2; slot < 36; slot++) {
            String cmd = "item replace entity @p " + (slot < 9 ? "hotbar." + slot : "inventory." + (slot - 9))
                + " with " + (slot == 11 ? "minecraft:stone_sword 1" : "minecraft:stone 64");
            server.runCommand(cmd);
        }
        server.runCommand("item replace entity @p hotbar.1 with minecraft:dirt 16");
        server.runCommand("item replace entity @p inventory.2 with minecraft:stone_sword 1");
        context.waitFor(c -> countStorage(c.player, "stone_sword") == 1 && countStorage(c.player, "stone") >= 30 * 64, 200);

        JsonObject stowReply = body.primitiveReply("stowCursor", new JsonObject());
        int dropped = server.computeOnServer(s -> s.overworld().getEntities(EntityType.ITEM, e -> e instanceof ItemEntity).size());
        int sCarried = server.computeOnServer(s -> countCarried(s.getPlayerList().getPlayers().getFirst(), "apple"));
        System.out.println("MINEBOT_INV_CURSOR C_FULL_BAG stow=" + stowReply + " dropped=" + dropped + " carried=" + sCarried);
        check(!stowReply.has("success") || !stowReply.get("success").getAsBoolean(), "Full-bag stowCursor must fail: " + stowReply);
        check(stowReply.toString().contains("inventory_cursor_no_space"), "Expected inventory_cursor_no_space: " + stowReply);
        check(dropped == 0, "Full-bag stowCursor must drop 0 items, dropped=" + dropped);
        check(sCarried == 1, "Cursor apple must remain preserved, got " + sCarried);

        // Select dirt (hotbar.1), summon a zombie in reach, inspect state & engageEntity weapon fallback.
        JsonObject slotParams = new JsonObject();
        slotParams.addProperty("slot", 1);
        body.primitive("selectSlot", slotParams);
        server.runCommand("summon minecraft:zombie 0.5 " + Y + " 2.2 {NoAI:1b,Silent:1b,PersistenceRequired:1b}");
        context.waitFor(c -> !c.level.getEntities(c.player, c.player.getBoundingBox().inflate(6),
            e -> e.getType() == EntityType.ZOMBIE).isEmpty(), 200);

        JsonObject state = body.state();
        String usableWeapon = state.has("usable_melee_weapon") && !state.get("usable_melee_weapon").isJsonNull()
            ? state.get("usable_melee_weapon").getAsString() : "";
        JsonObject zombieRow = null;
        for (var el : state.getAsJsonArray("entities")) {
            JsonObject row = el.getAsJsonObject();
            if ("zombie".equals(row.get("type").getAsString())) { zombieRow = row; break; }
        }
        check(zombieRow != null, "Zombie missing from state");
        JsonObject blowByItem = zombieRow.getAsJsonObject("blow_by_item");
        System.out.println("MINEBOT_INV_CURSOR C_WEAPON usable_melee_weapon=" + usableWeapon + " blow_by_item=" + blowByItem);
        check("stone_pickaxe".equals(usableWeapon), "Expected usable_melee_weapon=stone_pickaxe, got " + usableWeapon);
        check(blowByItem.has("stone_pickaxe") && !blowByItem.has("stone_sword"),
            "blow_by_item must expose hotbar stone_pickaxe and omit unreachable stone_sword: " + blowByItem);

        JsonObject engageParams = new JsonObject();
        engageParams.addProperty("target_type", "zombie");
        engageParams.addProperty("style", "fight");
        String engageId = body.startCommand("engageEntity", engageParams, 100);
        boolean[] pickedPickaxe = {false};
        body.terminal(engageId, 140, () -> {
            if ("stone_pickaxe".equals(context.computeOnClient(c -> {
                var stack = c.player.getMainHandItem();
                return stack.isEmpty() ? "" : BuiltInRegistries.ITEM.getKey(stack.getItem()).getPath();
            }))) {
                pickedPickaxe[0] = true;
            }
        });
        System.out.println("MINEBOT_INV_CURSOR C_ENGAGE_FALLBACK picked_pickaxe=" + pickedPickaxe[0]);
        check(pickedPickaxe[0], "engageEntity must fall back to hotbar stone_pickaxe instead of swinging dirt");
    }

    /**
     * Scenario D: dropItem must exclude its source slot from cursor stowing.
     * 1) With slot 3 holding 4 apples, cursor holding 1 apple, and other slots empty:
     *    server ground gets exactly 4 and player retains 1 outside slot 3.
     * 2) When ONLY reserved slot 3 has room, dropItem must refuse with
     *    inventory_cursor_no_space and preserve both stacks untouched.
     */
    private static void scenarioD_dropItemExcludesSourceSlotAndRefusesWhenOnlySourceHasRoom(
        ClientGameTestContext context, TestServerContext server, BodyIpc body
    ) {
        resetArena(context, server, body);
        server.runCommand("item replace entity @p hotbar.3 with minecraft:apple 4");
        server.runCommand("item replace entity @p inventory.1 with minecraft:apple 1");
        context.waitFor(c -> countStorage(c.player, "apple") == 5, 200);
        pickupStorageToCursor(context, server, 10, "apple", 1);

        JsonObject dropParams = new JsonObject();
        dropParams.addProperty("slot", 3);
        dropParams.addProperty("mode", "all");
        dropParams.addProperty("expected_item", "apple");
        dropParams.addProperty("expected_count", 4);
        JsonObject dropReply = body.primitive("dropItem", dropParams);
        context.waitTicks(15);

        int ground = countGroundItems(server, "apple");
        int owned = server.computeOnServer(s -> countStorage(s.getPlayerList().getPlayers().getFirst(), "apple"));
        int sSlot3 = server.computeOnServer(s -> s.getPlayerList().getPlayers().getFirst().getInventory().getItem(3).getCount());
        int sCarried = server.computeOnServer(s -> countCarried(s.getPlayerList().getPlayers().getFirst(), "apple"));
        System.out.println("MINEBOT_INV_CURSOR D_DROP_EXCLUDED reply=" + dropReply.get("drop_count_before")
            + "->" + dropReply.get("drop_count_after") + " ground=" + ground + " owned=" + owned
            + " slot3=" + sSlot3 + " carried=" + sCarried);
        check(dropReply.get("success").getAsBoolean(), "dropItem failed: " + dropReply);
        check(dropReply.get("drop_count_before").getAsInt() == 4 && dropReply.get("drop_count_after").getAsInt() == 0
            && dropReply.get("dropped_count").getAsInt() == 4, "Unexpected drop receipt: " + dropReply);
        check(ground == 4, "Expected exactly 4 apples dropped on server ground, got " + ground);
        check(owned == 1, "Expected 1 cursor apple retained in player bag, got " + owned);
        check(sSlot3 == 0 && sCarried == 0, "Expected slot 3 and cursor empty, got slot3=" + sSlot3 + " carried=" + sCarried);

        // Part 2: only reserved slot 3 has space -> must refuse cleanly with 0 dropped.
        resetArena(context, server, body);
        server.runCommand("item replace entity @p hotbar.3 with minecraft:apple 4");
        server.runCommand("item replace entity @p inventory.1 with minecraft:apple 1");
        context.waitFor(c -> countStorage(c.player, "apple") == 5, 200);
        pickupStorageToCursor(context, server, 10, "apple", 1);
        for (int slot = 0; slot < 36; slot++) {
            if (slot == 3) continue;
            String cmd = "item replace entity @p " + (slot < 9 ? "hotbar." + slot : "inventory." + (slot - 9))
                + " with minecraft:stone 64";
            server.runCommand(cmd);
        }
        context.waitFor(c -> countStorage(c.player, "stone") >= 35 * 64, 200);

        JsonObject refused = body.primitiveReply("dropItem", dropParams);
        context.waitTicks(10);
        int groundAfter = countGroundItems(server, "apple");
        int slot3After = server.computeOnServer(s -> s.getPlayerList().getPlayers().getFirst().getInventory().getItem(3).getCount());
        int carriedAfter = server.computeOnServer(s -> countCarried(s.getPlayerList().getPlayers().getFirst(), "apple"));
        System.out.println("MINEBOT_INV_CURSOR D_DROP_REFUSED reply=" + refused + " ground=" + groundAfter
            + " slot3=" + slot3After + " carried=" + carriedAfter);
        check(!refused.has("success") || !refused.get("success").getAsBoolean(), "Expected dropItem refusal: " + refused);
        check(refused.toString().contains("inventory_cursor_no_space"), "Expected inventory_cursor_no_space: " + refused);
        check(groundAfter == 0, "Refused dropItem must drop 0 items, got " + groundAfter);
        check(slot3After == 4 && carriedAfter == 1, "Refused dropItem must preserve slot3=4 and cursor=1, got " + slot3After + "/" + carriedAfter);
    }

    /**
     * Scenario E: stowCursor must respect max_stack using right-click splits
     * rather than dumping the entire cursor stack with a single left-click.
     */
    private static void scenarioE_stowCursorRespectsMaxStackCap(
        ClientGameTestContext context, TestServerContext server, BodyIpc body
    ) {
        resetArena(context, server, body);
        server.runCommand("item replace entity @p inventory.1 with minecraft:apple 4");
        context.waitFor(c -> countStorage(c.player, "apple") == 4, 200);
        pickupStorageToCursor(context, server, 10, "apple", 4);

        JsonObject params = new JsonObject();
        JsonArray dest = new JsonArray();
        dest.add(3);
        dest.add(4);
        params.add("destination_slots", dest);
        params.addProperty("max_stack", 2);
        JsonObject reply = body.primitive("stowCursor", params);
        context.waitTicks(10);

        int s3 = server.computeOnServer(s -> s.getPlayerList().getPlayers().getFirst().getInventory().getItem(3).getCount());
        int s4 = server.computeOnServer(s -> s.getPlayerList().getPlayers().getFirst().getInventory().getItem(4).getCount());
        int sCarried = server.computeOnServer(s -> countCarried(s.getPlayerList().getPlayers().getFirst(), "apple"));
        int c3 = context.computeOnClient(c -> c.player.getInventory().getItem(3).getCount());
        int c4 = context.computeOnClient(c -> c.player.getInventory().getItem(4).getCount());
        System.out.println("MINEBOT_INV_CURSOR E_MAX_STACK server=" + s3 + "," + s4 + " client=" + c3 + "," + c4
            + " carried=" + sCarried + " reply=" + reply.get("success"));
        check(reply.get("success").getAsBoolean(), "stowCursor max_stack failed: " + reply);
        check(s3 == 2 && s4 == 2 && c3 == 2 && c4 == 2 && sCarried == 0,
            "Expected server/client slots 3,4 == 2,2 and cursor == 0, got server=" + s3 + "," + s4 + " client=" + c3 + "," + c4 + " carried=" + sCarried);
    }

    /**
     * Scenario F: Full 36-slot bag with cursor apple, hotbar.0=stone_pickaxe,
     * hotbar.1=dirt (selected), NO sword or axe anywhere in inventory.
     * State and execution must agree on stone_pickaxe and deal real pickaxe damage.
     */
    private static void scenarioF_fullBagNoSwordUsesHotbarPickaxeAndDealsDamage(
        ClientGameTestContext context, TestServerContext server, BodyIpc body
    ) {
        resetArena(context, server, body);
        server.runCommand("item replace entity @p hotbar.0 with minecraft:stone_pickaxe 1");
        server.runCommand("item replace entity @p hotbar.1 with minecraft:dirt 16");
        server.runCommand("item replace entity @p inventory.1 with minecraft:apple 1");
        context.waitFor(c -> countStorage(c.player, "apple") == 1 && countStorage(c.player, "stone_pickaxe") == 1, 200);
        pickupStorageToCursor(context, server, 10, "apple", 1);

        for (int slot = 2; slot < 36; slot++) {
            String cmd = "item replace entity @p " + (slot < 9 ? "hotbar." + slot : "inventory." + (slot - 9))
                + " with minecraft:stone 64";
            server.runCommand(cmd);
        }
        context.waitFor(c -> countStorage(c.player, "stone") >= 34 * 64, 200);

        JsonObject slotParams = new JsonObject();
        slotParams.addProperty("slot", 1);
        body.primitive("selectSlot", slotParams);
        server.runCommand("summon minecraft:zombie 0.5 " + Y + " 2.2 {NoAI:1b,Silent:1b,PersistenceRequired:1b}");
        context.waitFor(c -> !c.level.getEntities(c.player, c.player.getBoundingBox().inflate(6),
            e -> e.getType() == EntityType.ZOMBIE).isEmpty(), 200);

        JsonObject state = body.state();
        String usableWeapon = state.has("usable_melee_weapon") && !state.get("usable_melee_weapon").isJsonNull()
            ? state.get("usable_melee_weapon").getAsString() : "";
        check("stone_pickaxe".equals(usableWeapon), "Expected usable_melee_weapon=stone_pickaxe without sword, got " + usableWeapon);

        JsonObject engageParams = new JsonObject();
        engageParams.addProperty("target_type", "zombie");
        engageParams.addProperty("style", "fight");
        String engageId = body.startCommand("engageEntity", engageParams, 100);
        int[] pickaxeTicks = {0};
        int[] dirtTicks = {0};
        JsonObject terminal = body.terminal(engageId, 140, () -> {
            String held = context.computeOnClient(c -> {
                var stack = c.player.getMainHandItem();
                return stack.isEmpty() ? "" : BuiltInRegistries.ITEM.getKey(stack.getItem()).getPath();
            });
            if ("stone_pickaxe".equals(held)) pickaxeTicks[0]++;
            else if ("dirt".equals(held)) dirtTicks[0]++;
        });
        float zombieDamage = server.computeOnServer(s -> {
            var zombies = s.overworld().getEntities(EntityType.ZOMBIE, e -> true);
            if (zombies.isEmpty()) return 20.0f;
            var z = zombies.getFirst();
            return Math.max(0.0f, z.getMaxHealth() - z.getHealth());
        });
        int attacks = terminal.has("attacks") ? terminal.get("attacks").getAsInt() : 0;
        System.out.println("MINEBOT_INV_CURSOR F_NO_SWORD usable=" + usableWeapon
            + " pickaxeTicks=" + pickaxeTicks[0] + " dirtTicks=" + dirtTicks[0]
            + " attacks=" + attacks + " zombieDamage=" + zombieDamage
            + " terminal=" + terminal.get("status") + "/" + terminal.get("reason"));
        check(pickaxeTicks[0] > 0, "Expected pickaxeTicks > 0 with no sword/axe, got 0 (dirtTicks=" + dirtTicks[0] + ")");
        check(dirtTicks[0] < pickaxeTicks[0], "Expected pickaxe to dominate over dirt, got pickaxe=" + pickaxeTicks[0] + " dirt=" + dirtTicks[0]);
        check(attacks > 0, "Expected at least 1 attack against stationary zombie, got 0");
        check(zombieDamage >= 3.0f, "Expected real pickaxe damage >= 3.0 on zombie, got " + zombieDamage);
    }
}
