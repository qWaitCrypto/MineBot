package dev.minebot.client.body.gametest;

import com.google.gson.JsonObject;
import net.fabricmc.fabric.api.client.gametest.v1.context.ClientGameTestContext;
import net.fabricmc.fabric.api.client.gametest.v1.context.TestServerContext;
import net.minecraft.core.BlockPos;

import static dev.minebot.client.body.gametest.BodyClientGameTest.check;

final class PassageGameTests {
    static void opening(ClientGameTestContext context, TestServerContext server, BodyIpc body) {
        server.runCommand("give @p iron_pickaxe");
        server.runCommand("fill 3 103 4 3 119 4 stone");
        server.runCommand("fill 3 104 4 3 118 4 air");
        server.runCommand("setblock 3 104 4 water");
        context.waitTicks(12);
        for (String command : new String[]{"digDown", "mineBlock"}) {
            var args = new JsonObject();
            args.addProperty("target_y", 117);
            args.add("target", com.google.gson.JsonParser.parseString("[3,119,4]"));
            JsonObject result = body.command(command, args, 260);
            var below = result.getAsJsonObject("below_floor");
            boolean intact = server.computeOnServer(s -> s.overworld().getBlockState(new BlockPos(3,119,4))
                .is(net.minecraft.world.level.block.Blocks.STONE));
            System.out.println("MINEBOT_VERIFY opening " + command + " intact=" + intact + " reason="
                + result.get("reason") + " column=" + below);
            check(intact && below != null && below.get("drop").getAsInt() == 15
                && below.get("liquid_depth").getAsInt() == 15
                && "air".equals(below.getAsJsonObject("first").get("block").getAsString())
                && context.computeOnClient(c -> c.player.getY() == 120), "opening " + result);
        }
    }

    private static void frame(TestServerContext server, String dim, int x, boolean step) {
        String in = "execute in minecraft:" + dim + " run ";
        server.runCommand(in + "fill " + (x-5) + " 69 -6 " + (x+6) + " 77 7 air");
        server.runCommand(in + "fill " + (x-5) + " 68 -6 " + (x+6) + " 69 7 stone");
        server.runCommand(in + "fill " + (x-1) + " 69 0 " + (x+2) + " 73 0 obsidian");
        server.runCommand(in + "fill " + x + " 70 0 " + (x+1) + " 72 0 nether_portal[axis=x]");
        if (step) server.runCommand(in + "fill " + x + " 69 1 " + (x+1) + " 69 1 air");
    }

    static void portals(ClientGameTestContext context, TestServerContext server, BodyIpc body, boolean step) {
        server.runCommand("execute in minecraft:the_nether run forceload add -16 -16 16 16");
        server.runCommand("forceload add 0 -16 24 16");
        context.waitTicks(45);
        frame(server, "the_nether", 1, step);
        frame(server, "overworld", 8, false);
        server.runCommand("tp @p 8.5 70 4.5");
        context.waitFor(c -> c.player.getY() == 70 && c.player.onGround(), 180);
        crossing(context, body, "portal:8:70:0", "minecraft:the_nether", step);
        // Leave the arrival portal long enough for vanilla re-entry cooldown.
        server.runCommand("execute in minecraft:the_nether run tp @a 1.5 70 4.5");
        context.waitTicks(320);
        crossing(context, body, "portal:nearest", "minecraft:overworld", false);
        // Finish the transfer off the portal before Fabric tears down the integrated server.
        server.runCommand("execute in minecraft:overworld run tp @a 8.5 70 4.5");
        context.waitFor(c -> c.player != null && c.player.onGround() && c.player.getBlockZ() == 4, 200);
        context.waitTicks(40);
    }

    private static void crossing(ClientGameTestContext context, BodyIpc body, String goal, String expected, boolean step) {
        JsonObject result = body.awaitCommand(body.startObjective(goal, 1000), 1100);
        JsonObject survey = result.getAsJsonObject("portal_arrival");
        int drop = survey == null ? -1 : survey.getAsJsonObject("south").get("drop").getAsInt();
        System.out.println("MINEBOT_VERIFY crossing " + goal + " reason=" + result.get("reason") + " south=" + drop
            + " arrival=" + (survey == null ? null : survey.get("arrival")) + " dimension="
            + (survey == null ? null : survey.get("dimension")));
        check("entered_portal".equals(result.get("reason").getAsString()) && survey != null
            && expected.equals(survey.get("dimension").getAsString()) && drop == (step ? 1 : 0)
            && context.computeOnClient(c -> expected.equals(c.level.dimension().identifier().toString())),
            "portal objective " + result);
    }
}
