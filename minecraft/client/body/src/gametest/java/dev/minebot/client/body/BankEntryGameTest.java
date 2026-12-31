package dev.minebot.client.body;

import baritone.api.pathing.goals.GoalBlock;
import net.fabricmc.fabric.api.client.gametest.v1.context.ClientGameTestContext;
import net.fabricmc.fabric.api.client.gametest.v1.context.TestServerContext;
import net.minecraft.core.BlockPos;

/** A one-block lip above the first water cell. Ask the actual planner from either side of entry. */
public final class BankEntryGameTest {
    private BankEntryGameTest() {}

    public static void run(ClientGameTestContext context, TestServerContext server) {
        server.runCommand("fill -1 139 3 6 143 5 minecraft:stone");
        server.runCommand("fill 0 140 4 5 142 4 minecraft:air");
        server.runCommand("setblock 0 140 4 minecraft:oak_sign");
        server.runCommand("setblock 1 141 4 minecraft:stone");
        server.runCommand("fill 1 140 4 5 140 4 minecraft:water");
        server.runCommand("tp @p 0.5 140 4.5");
        BlockPos start = new BlockPos(0, 140, 4);
        BlockPos lip = start.east().above();
        context.waitFor(c -> c.player.blockPosition().equals(start) && c.player.onGround()
            && !c.player.isInWater() && WaterNavigation.water(c, start.east()), 200);
        expect(context, WaterNavigation.Plan.NONE, "a walker cannot enter through the low gap");

        server.runCommand("setblock 1 141 4 minecraft:air");
        context.waitFor(c -> c.level.getBlockState(lip).isAir(), 100);
        expect(context, WaterNavigation.Plan.ROUTE, "opening the entrance permits the same walk");

        server.runCommand("setblock 1 141 4 minecraft:stone");
        server.runCommand("fill 0 140 4 0 141 4 minecraft:water");
        context.waitFor(c -> c.player.isInWater() && !c.level.getBlockState(lip).isAir(), 100);
        expect(context, WaterNavigation.Plan.ROUTE, "an immersed swimmer can plan through the gap");
        System.out.println("MINEBOT_SWIM PASS bankEntry");
    }

    private static void expect(ClientGameTestContext context, WaterNavigation.Plan expected, String why) {
        var mover = new WaterNavigation(new GoalBlock(4, 140, 4), 1, true, WaterNavigation.AIR_MARGIN);
        context.waitFor(c -> {
            var result = mover.plan(c);
            if (result == WaterNavigation.Plan.PENDING) return false;
            if (result != expected) throw new AssertionError(why + ", got " + result);
            return true;
        }, 100);
    }
}
