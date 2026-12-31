package dev.minebot.client.body;

import java.util.function.Predicate;
import net.minecraft.client.Minecraft;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.world.level.ClipContext;
import net.minecraft.world.level.levelgen.Heightmap;
import net.minecraft.world.phys.HitResult;
import net.minecraft.world.phys.Vec3;

/** A throw back to visible ground when the projected fall goes below the world. */
final class PearlReturn {
    private static final double SPEED = 1.5;
    private static final double DRAG = 0.99;
    private static final double GRAVITY = 0.03;

    record Shot(BlockPos feet, Vec3 aim) {}

    static Shot find(Minecraft client, Predicate<BlockPos> stand) {
        var player = client.player;
        var level = client.level;
        Vec3 from = player.getEyePosition().add(0, -0.1, 0);
        // The projectile inherits the movement just sent to the server. The
        // player's delta already includes gravity and drag for the NEXT tick.
        Vec3 inherited = player.position().subtract(player.oldPosition());
        int ticks = timeLeft(player.getY() - (level.getMinY() - 64), player.getDeltaMovement().y, player.getGravity());
        if (ticks <= 0) return null;
        double back = Math.atan2(-inherited.z, -inherited.x);
        for (int radius = 3; radius <= 69; radius += 3) {
            for (int i = 0; i < 24; i++) {
                double angle = back + i * Math.PI / 12;
                int x = (int) Math.floor(from.x + radius * Math.cos(angle));
                int z = (int) Math.floor(from.z + radius * Math.sin(angle));
                if (!Hazards.loaded(level, x >> 4, z >> 4)) continue;
                int y = level.getHeight(Heightmap.Types.MOTION_BLOCKING, x, z);
                if (y <= level.getMinY()) continue;
                BlockPos feet = new BlockPos(x, y, z);
                Vec3 aim = aim(Vec3.atBottomCenterOf(feet).subtract(from), inherited, ticks);
                if (aim != null && supported(feet, stand)
                        && landsOn(client, from, aim.add(inherited), ticks, feet, stand)) return new Shot(feet, aim);
            }
        }
        return null;
    }

    static int timeLeft(double height, double vy, double gravity) {
        int ticks = 0;
        while (height > 0 && ticks < 64) {
            height += vy;
            vy = (vy - gravity) * 0.98;
            ticks++;
        }
        return ticks - 2; // leave time for the use packet and teleport
    }

    /** First arc at the item's launch speed. At tick t, displacement is the
     * initial velocity times the sum of drag powers, less the gravity drop. */
    static Vec3 aim(Vec3 delta, Vec3 inherited, int ticks) {
        double drag = 1, travel = 0, drop = 0;
        for (int t = 1; t <= ticks; t++) {
            drag *= DRAG;
            travel += drag;
            drop += GRAVITY * travel;
            Vec3 needed = delta.add(0, drop, 0).scale(1 / travel).subtract(inherited);
            if (needed.lengthSqr() > SPEED * SPEED) continue;
            // Interpolate within the first reachable tick, including its drop.
            double lo = 0, hi = 1;
            for (int j = 0; j < 12; j++) {
                double fraction = (lo + hi) / 2;
                needed = delta.add(0, drop - fraction * GRAVITY * travel, 0)
                    .scale(1 / (travel - fraction * drag)).subtract(inherited);
                if (needed.lengthSqr() > SPEED * SPEED) hi = fraction;
                else lo = fraction;
            }
            return needed.normalize().scale(SPEED);
        }
        return null;
    }

    static boolean supported(BlockPos feet, Predicate<BlockPos> stand) {
        for (BlockPos at : BlockPos.betweenClosed(feet.offset(-1, 0, -1), feet.offset(1, 0, 1))) {
            if (!stand.test(at)) return false;
        }
        return true;
    }

    private static boolean landsOn(Minecraft client, Vec3 at, Vec3 velocity, int ticks,
                                   BlockPos feet, Predicate<BlockPos> stand) {
        for (int i = 0; i < ticks; i++) {
            velocity = velocity.add(0, -GRAVITY, 0).scale(DRAG);
            Vec3 next = at.add(velocity);
            if (!Hazards.loaded(client.level, BlockPos.containing(next))) return false;
            var hit = client.level.clip(new ClipContext(at, next, ClipContext.Block.COLLIDER,
                ClipContext.Fluid.ANY, client.player));
            if (hit.getType() != HitResult.Type.MISS) {
                // The server teleports to the pearl's position BEFORE impact.
                return hit.getDirection() == Direction.UP && hit.getBlockPos().equals(feet.below())
                    && supported(BlockPos.containing(at.x, feet.getY(), at.z), stand);
            }
            at = next;
        }
        return false;
    }
}
