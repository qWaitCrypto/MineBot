package dev.minebot.client.body.gametest;

import com.google.gson.JsonObject;
import net.fabricmc.fabric.api.client.gametest.v1.context.ClientGameTestContext;
import net.fabricmc.fabric.api.client.gametest.v1.context.TestServerContext;
import net.minecraft.core.BlockPos;

import static dev.minebot.client.body.gametest.BodyClientGameTest.check;

final class CellGameTests {
    static JsonObject tool(ClientGameTestContext context, String name, String args) {
        return ConfinedWorkClientGameTest.runProcess(context, name, args, 1600, null);
    }

    static void pour(ClientGameTestContext context, TestServerContext server) {
        for (String liquid : new String[]{"water", "lava"}) {
            server.runCommand("fill 4 119 2 7 121 6 air");
            server.runCommand("fill 4 119 2 7 119 6 stone");
            server.runCommand("setblock 6 120 4 stone");
            server.runCommand("setblock 5 120 3 stone");
            server.runCommand("clear @p");
            server.runCommand("give @p " + liquid + "_bucket");
            server.runCommand("tp @p 3.5 120 4.5 -90 0");
            if (liquid.equals("lava")) server.runCommand("setblock 5 120 5 water");
            context.waitTicks(12);
            String args = "{\"pos\":[5,120,4],\"observe_pos\":[5,120,4],\"item\":\"" + liquid
                + "_bucket\",\"required_watched_item_deltas\":{\"" + liquid + "_bucket\":-1,\"bucket\":1}}";
            JsonObject result = tool(context, "use_on_block", args);
            var metrics = result.getAsJsonObject("metrics");
            var contact = metrics == null ? null : metrics.getAsJsonObject("block_contact");
            String expected = liquid.equals("water") ? "water" : "obsidian";
            var cell = new BlockPos(5, 120, 4);
            boolean landed = server.computeOnServer(s -> liquid.equals("water")
                ? s.overworld().getFluidState(cell).is(net.minecraft.tags.FluidTags.WATER)
                    && s.overworld().getFluidState(cell).isSource()
                : s.overworld().getBlockState(cell).is(net.minecraft.world.level.block.Blocks.OBSIDIAN));
            System.out.println("MINEBOT_VERIFY pour " + liquid + " landed=" + landed + " reason=" + result.get("reason")
                + " contact=" + contact);
            check(landed && result.get("success").getAsBoolean() && contact != null
                && expected.equals(contact.getAsJsonObject("after").get("block").getAsString())
                && (liquid.equals("lava") || contact.getAsJsonArray("sources_appeared").toString().equals("[[5,120,4]]")),
                "pour " + result);
        }
    }

    static void spanWalk(ClientGameTestContext context, TestServerContext server) {
        server.runCommand("fill 4 99 -6 8 119 12 air");
        server.runCommand("fill 4 99 -6 8 99 12 stone");
        server.runCommand("clear @p");
        server.runCommand("give @p cobblestone 5");
        server.runCommand("tp @p 3.5 120 4.5 -90 0");
        context.waitTicks(12);
        JsonObject result = tool(context, "session:spanWalk", "{}");
        int placed = server.computeOnServer(s -> (int) java.util.stream.IntStream.rangeClosed(4, 8)
            .filter(x -> s.overworld().getBlockState(new BlockPos(x, 119, 4))
                .is(net.minecraft.world.level.block.Blocks.COBBLESTONE)).count());
        var end = context.computeOnClient(c -> c.player.blockPosition());
        var view = result.getAsJsonArray("reports").get(0).getAsJsonObject().getAsJsonObject("said");
        var spans = view.getAsJsonObject("floor_spans");
        var east = spans == null ? null : spans.getAsJsonObject("E");
        System.out.println("MINEBOT_VERIFY span east=" + east + " placed=" + placed + " end=" + end
            + " status=" + result.get("status"));
        check(placed == 5 && end.equals(new BlockPos(9, 120, 4)), "crossing " + result);
        check(east != null && east.get("drop").getAsInt() == 20 && east.get("width").getAsInt() == 5
            && east.get("support_step").getAsInt() == 6, "floor measurement " + view);
    }

    static void cast(ClientGameTestContext context, TestServerContext server) {
        // The original program addresses absolute cells. Put a two-cell
        // dry channel beside a lava pool, with a lip the player stands on.
        server.runCommand("forceload add -20 78 0 100");
        server.runCommand("tp @p -9.1 70 88.5");
        context.waitTicks(10);
        server.runCommand("fill -17 58 82 -4 68 96 air");
        server.runCommand("fill -17 58 82 -4 60 96 stone");
        server.runCommand("fill -10 60 89 -10 60 90 air");
        server.runCommand("fill -15 60 88 -13 60 94 lava");
        server.runCommand("clear @p");
        server.runCommand("give @p water_bucket");
        server.runCommand("give @p lava_bucket");
        server.runCommand("tp @p -9.1 61 88.5");
        server.runCommand("effect give @p instant_health 1 3 true");
        context.waitFor(c -> c.player.onGround() && c.player.getY() == 61 && c.player.getHealth() >= 18, 180);
        JsonObject result = tool(context, "session:castCell", "{}");
        boolean obsidian = server.computeOnServer(s -> s.overworld().getBlockState(new BlockPos(-10, 60, 89))
            .is(net.minecraft.world.level.block.Blocks.OBSIDIAN));
        int buckets = server.computeOnServer(s -> s.getPlayerList().getPlayers().getFirst().getInventory()
            .countItem(net.minecraft.world.item.Items.WATER_BUCKET));
        System.out.println("MINEBOT_VERIFY cast obsidian=" + obsidian + " water_bucket=" + buckets
            + " program=" + result.get("status") + " reason=" + result.get("reason"));
        check(obsidian && buckets == 1, "cast " + result);
    }

    static void wall(ClientGameTestContext context, TestServerContext server, boolean sealed) {
        server.runCommand("clear @p");
        server.runCommand("give @p iron_pickaxe");
        server.runCommand("give @p cobblestone 3");
        server.runCommand("tp @p 3.5 120 4.5 -90 0");
        if (sealed) {
            server.runCommand("fill 0 119 3 10 123 5 bedrock hollow");
        }
        context.waitTicks(12);
        var plan = new com.google.gson.JsonArray();
        for (int y = 120; y <= 122; y++) {
            plan.add(step("place_block", "[5," + y + ",4]", "cobblestone"));
        }
        plan.add(step("move_to", "[8,120,4]", null));
        var lines = new java.util.ArrayList<String>();
        JsonObject result = ConfinedWorkClientGameTest.runProcess(context, "--plan", plan.toString(), 1800, lines);
        int remaining = server.computeOnServer(s -> (int) java.util.stream.IntStream.rangeClosed(120, 122)
            .filter(y -> s.overworld().getBlockState(new BlockPos(5, y, 4))
                .is(net.minecraft.world.level.block.Blocks.COBBLESTONE)).count());
        JsonObject last = com.google.gson.JsonParser.parseString(lines.getLast()).getAsJsonObject()
            .getAsJsonObject("result");
        var metrics = last.getAsJsonObject("metrics");
        var broken = metrics == null ? null : metrics.getAsJsonArray("broke_owned");
        boolean arrived = context.computeOnClient(c -> c.player.blockPosition().getX() == 8);
        System.out.println("MINEBOT_VERIFY wall sealed=" + sealed + " remaining=" + remaining + " arrived=" + arrived
            + " reason=" + last.get("reason") + " broke_owned=" + broken);
        check(lines.size() == 4 && result.get("success").getAsBoolean() && arrived, "wall walk " + last);
        if (sealed) {
            check(remaining < 3 && broken != null && broken.size() == 3 - remaining, "missing wall receipt");
            for (var raw : broken) {
                var row = raw.getAsJsonObject();
                check(row.get("placed_by_me").getAsBoolean() && row.getAsJsonArray("pos").get(0).getAsInt() == 5
                    && row.getAsJsonArray("pos").get(2).getAsInt() == 4, "wrong wall receipt " + row);
            }
        } else check(remaining == 3 && (broken == null || broken.isEmpty()), "wall was dismantled");
    }

    private static JsonObject step(String tool, String pos, String block) {
        var step = new JsonObject();
        step.addProperty("label", tool);
        step.addProperty("tool", tool);
        step.addProperty("group", "wall");
        var args = new JsonObject();
        args.add("pos", com.google.gson.JsonParser.parseString(pos));
        if (block != null) args.addProperty("block_type", block);
        step.add("params", args);
        return step;
    }
}
