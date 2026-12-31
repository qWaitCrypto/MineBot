package dev.minebot.client.body;

import net.minecraft.client.Minecraft;
import net.minecraft.core.BlockPos;
import net.minecraft.world.entity.Pose;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.shapes.VoxelShape;

/** Physical support for the standing player's footprint at the centre of a cell.
 * Whether a route exists or the ground is desirable is a separate question. */
final class StandingHeight {
    private StandingHeight() {}

    static Double sample(Minecraft client, BlockPos feet) {
        var level = client.level;
        if (!Hazards.loaded(level, feet) || feet.getY() < level.getMinY()) return null;
        var dimensions = client.player.getDimensions(Pose.STANDING);
        double half = dimensions.width() / 2.0;
        BlockPos below = feet.below();
        double offset = Math.max(top(level.getBlockState(below).getCollisionShape(level, below), half) - 1,
                                 top(level.getBlockState(feet).getCollisionShape(level, feet), half));
        if (offset < 0 || offset >= 1) return null;
        double x = feet.getX() + .5, y = feet.getY() + offset, z = feet.getZ() + .5;
        AABB box = new AABB(x - half, y, z - half, x + half, y + dimensions.height(), z + half);
        if (box.maxY >= level.getMaxY() || level.getBlockCollisions(client.player, box).iterator().hasNext()) return null;
        return y;
    }

    static double top(VoxelShape shape, double half) {
        double high = Double.NEGATIVE_INFINITY;
        for (AABB part : shape.toAabbs()) {
            if (part.minX < .5 + half && part.maxX > .5 - half && part.minZ < .5 + half && part.maxZ > .5 - half)
                high = Math.max(high, part.maxY);
        }
        return high;
    }
}
