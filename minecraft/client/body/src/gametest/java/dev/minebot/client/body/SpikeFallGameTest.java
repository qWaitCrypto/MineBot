package dev.minebot.client.body;

import net.fabricmc.fabric.api.client.gametest.v1.context.ClientGameTestContext;
import net.fabricmc.fabric.api.client.gametest.v1.context.TestServerContext;
import net.minecraft.core.BlockPos;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.PointedDripstoneBlock;
import net.minecraft.core.Direction;

public final class SpikeFallGameTest {
    public static void run(ClientGameTestContext context, TestServerContext server) {
        server.runCommand("fill 1 139 1 5 139 5 minecraft:stone");
        server.runCommand("setblock 3 140 3 minecraft:pointed_dripstone[vertical_direction=up,thickness=tip]");
        server.runCommand("give @p minecraft:water_bucket");
        context.waitFor(c -> c.level.getBlockState(new BlockPos(3, 140, 3)).is(Blocks.POINTED_DRIPSTONE)
            && c.player.getInventory().contains(net.minecraft.world.item.Items.WATER_BUCKET.getDefaultInstance()), 200);
        context.runOnClient(c -> {
            if (Hazards.fallDamage(Blocks.HAY_BLOCK.defaultBlockState(), 53, 3, 1) != 10
                || Hazards.fallDamage(Blocks.HONEY_BLOCK.defaultBlockState(), 53, 3, 1) != 10
                || Hazards.fallDamage(Blocks.RED_BED.defaultBlockState(), 20, 3, 1) != 7)
                throw new AssertionError("soft landings can still hurt");
            var tip = c.level.getBlockState(new BlockPos(3, 140, 3));
            if (Hazards.fallDamage(tip, 14.3, 3, 1) != 27
                || Hazards.fallDamage(tip.setValue(PointedDripstoneBlock.TIP_DIRECTION, Direction.DOWN), 14.3, 3, 1) != 11)
                throw new AssertionError("wrong tip geometry");
        });
        server.runCommand("tp @p 3.5 155 3.5");
        context.waitFor(c -> c.player.getY() > 150 && !c.player.onGround(), 100);
        context.waitFor(c -> c.player.getY() < 142 && (c.player.onGround() || c.player.isInWater()), 120);
        context.waitTicks(12);
        context.runOnClient(c -> {
            if (!c.player.isAlive() || c.player.getHealth() < 19 || c.player.getY() < 139)
                throw new AssertionError("automatic cushion failed: " + c.player.getHealth());
            System.out.println("MINEBOT_FALL PASS spikeFall health " + c.player.getHealth());
        });
    }
}
