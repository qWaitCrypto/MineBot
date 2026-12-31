package dev.minebot.client.body;

import java.util.List;
import net.minecraft.core.BlockPos;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.Vec3;

/** Timing at the boundary between a shield block and a melee swing, in game ticks. */
final class ShieldTiming {
    private ShieldTiming() {}

    // Inside the horizontal footprint a near-vertical hit has no reliable
    // side. Never substitute the shooter's bearing for a contact estimate.
    static boolean uncertainBearing(Vec3 offset, double width) {
        return Math.max(Math.abs(offset.x), Math.abs(offset.z)) < width / 2;
    }

    static boolean stationaryStrike(boolean visible, double distance, double range, boolean ready, int hurtTime) {
        return visible && distance <= range && ready && hurtTime <= 1;
    }

    /** A block already in effect also works at contact. A new use still has to
     * run through the delay before the hit, including the tick of the action. */
    static boolean inTime(double arrival, int delay, int used) {
        return used >= delay || arrival > delay - used;
    }

    /** Can a visible striker get into reach before the next tick plus a fresh shield raise? */
    static boolean closing(double distance, double reach, double pace, int delay) {
        return reach > 0 && distance <= reach + (Double.isFinite(pace) ? pace * (delay + 1) / 20 : 0);
    }

    static boolean intercept(double distance, double reach, double pace, int delay,
                             Vec3 stride, Vec3 way, Vec3 velocity, boolean carry) {
        // A retreat key can be down while turning or pinned. Do not start a
        // fresh block in retreat, or slow an actual escape to face a pursuer.
        if (stride.lengthSqr() > 0 && stride.dot(way) <= 0) {
            return carry && reach > 0 && distance <= reach && stride.dot(way) < 0 && velocity.dot(way) >= 0;
        }
        double own = Math.max(0, velocity.dot(way.normalize())) * 20;
        return closing(distance, reach, pace + own, delay);
    }

    /** A one-tick gap in sight during a raise must not restart the server's
     * use timer. Only bridges idle ticks, never a new command or dodge. */
    static boolean finishRaise(boolean free, boolean threatenedByShot, int used, int delay) {
        return free && !threatenedByShot && used >= 0 && used <= delay;
    }

    /** Free space after a step. A contact attack tests the full 3-D distance. */
    static double spacing(double flatSquared, double dy, double contact, double reach, double closing) {
        return contact > 0 ? Math.sqrt(flatSquared + dy * dy) - contact : Math.sqrt(flatSquared) - reach - closing;
    }

    /** Centre of the smallest horizontal arc covering all the incoming hits.
     * Treat a volley from one side as one edge, even if it has more arrows. */
    static Vec3 commonFacing(List<Vec3> ways, double minCos) {
        if (ways.isEmpty()) return null;
        Vec3 first = ways.getFirst();
        double low = 0, high = 0;
        for (Vec3 w : ways) {
            double angle = Math.atan2(first.x * w.z - first.z * w.x, first.x * w.x + first.z * w.z);
            low = Math.min(low, angle);
            high = Math.max(high, angle);
        }
        if (high - low >= Math.PI - 1e-6 || Math.cos((high - low) / 2) < minCos) return null;
        double mid = Math.atan2(first.z, first.x) + (low + high) / 2;
        return new Vec3(Math.cos(mid), 0, Math.sin(mid));
    }

    /** When surrounded, the best face may be between two attackers, with
     * neither attacker inside the other's half-plane. */
    static List<Vec3> faces(List<Vec3> ways) {
        Vec3 common = commonFacing(ways, 0);
        if (common != null) return List.of(common);
        var faces = new java.util.ArrayList<>(ways);
        for (int i = 0; i < ways.size(); i++) for (int j = i + 1; j < ways.size(); j++) {
            Vec3 middle = ways.get(i).add(ways.get(j));
            if (middle.lengthSqr() > 1e-6) faces.add(middle.normalize());
        }
        return faces;
    }

    /** Turning to walk must not uncover a hit we can already block at rest. */
    static boolean stillCovers(List<Vec3> ways, Vec3 atRest, float walkingYaw) {
        Vec3 turned = Vec3.directionFromRotation(0, walkingYaw);
        for (Vec3 way : ways) {
            if (atRest.dot(way) > 0 && turned.dot(way) <= 1e-6) return false;
        }
        return true;
    }

    static boolean keepRaised(double arrival, int delay, int used) {
        // A swing takes this tick. Reusing the shield starts its delay over next tick.
        return arrival >= Math.max(0, delay - used) && arrival <= delay + 1;
    }

    /** A neighbouring walker's last visible swing, not our own attack timer.
     * Allow a tick for observation. A missed beat expires, and staggered
     * attackers must not keep the sword waiting past a whole attack cycle. */
    static boolean guardSwing(double intervalSeconds, int elapsed, int delay, int used) {
        double interval = intervalSeconds * 20;
        double left = interval - elapsed;
        return delay > 0 && used <= interval && left >= -1
            && keepRaised(Math.max(0, left - 1), delay, used);
    }

    /** RangedBowAttackGoal releases at 20 ticks of use. Account for a tick
     * between the visible draw and the next action reaching the server. */
    static boolean guardDraw(int drawTicks, double flight, int delay, int used) {
        return keepRaised(Math.max(0, Mobs.BOW_DRAW_TICKS - drawTicks - 1) + flight, delay, used);
    }

    /** Time since a witnessed release. A shooter resuming after an interruption
     * can draw earlier. Leave a tick for the sample and one for a swing. */
    static boolean betweenArrows(double intervalSeconds, long elapsed, int drawing, int delay) {
        double left = intervalSeconds * 20 - elapsed;
        if (drawing >= 0) left = Math.min(left, Mobs.BOW_DRAW_TICKS - drawing);
        return left > delay + 2;
    }

    static boolean stepUp(BlockPos from, BlockPos to) {
        return to.getY() == from.getY() + 1
            && Math.abs(to.getX() - from.getX()) + Math.abs(to.getZ() - from.getZ()) == 1;
    }

    /** Between orders prefer a clear sidestep. With only a retreat available,
     * preserve the foothold if the shield can come up in time. */
    static boolean guardAtRest(boolean raised, boolean clearSide, boolean canDodge, double arrival, int delay) {
        return raised || !canDodge || (!clearSide && arrival >= delay);
    }

    /** Before launch, keep moving if we can observe the shot and still block.
     * Allow two ticks to see the release and apply the input. */
    static boolean needsEarlyBlock(String projectile, Vec3 origin, AABB body, int delay) {
        if (delay <= 0) return false;
        double distance = Math.sqrt(body.distanceToSqr(origin));
        int ticks = delay + 2;
        return switch (projectile) {
            case "arrow", "trident" -> distance <= ticks * Mobs.ARROW_SPEED;
            case "breeze_wind_charge" -> distance <= ticks * 0.7;
            case "small_fireball", "fireball" -> {
                // Ghast shots spawn four blocks forward. Fireballs accelerate before moving.
                double reach = projectile.equals("fireball") ? 4 : 0;
                double speed = 0.1;
                for (int i = 0; i < ticks; i++) {
                    speed = (speed + 0.1) * 0.95;
                    reach += speed;
                }
                yield distance <= reach;
            }
            default -> false; // No straight, blockable launch to anticipate.
        };
    }

    /** A shield that starts rising only on release cannot catch a close shot
     * if the flight is shorter than the block delay plus the observation tick. */
    static boolean beforeRelease(double healthLeft, double damage, double flightTicks, int delay) {
        return healthLeft > 0.0 && damage >= healthLeft && delay > 0 && flightTicks < delay + 1;
    }

    enum WalkGuard { RELEASE, HOLD, FACE }

    /** Braking can set sneak with no movement. A half step can also briefly
     * lose ground. Keep an existing block without steering a constrained stride. */
    static WalkGuard walkGuard(boolean handFree, boolean grounded, boolean moving, boolean canTurn, boolean raised) {
        if (!handFree) return WalkGuard.RELEASE;
        if (grounded && (!moving || canTurn)) return WalkGuard.FACE;
        return raised ? WalkGuard.HOLD : WalkGuard.RELEASE;
    }

    record Stride(float turn, int forward, int left) {
        // A digital diagonal is normalized by the client. Half a quarter
        // turn exchanges axial and diagonal keys without changing travel.
        Stride diagonal(int sign) {
            return new Stride(turn + sign * .5f, Integer.signum(forward - sign * left),
                Integer.signum(left + sign * forward));
        }
    }

    /** The closest feasible direction to the target, without turning the shield. */
    static Stride close(Vec3 front, Vec3 toward, java.util.function.Predicate<Vec3> clear) {
        Vec3 left = new Vec3(front.z, 0, -front.x);
        Stride best = null;
        double gain = 1e-6;
        for (int f = -1; f <= 1; f++) for (int l = -1; l <= 1; l++) {
            Vec3 way = front.scale(f).add(left.scale(l)).normalize();
            double progress = toward.dot(way);
            if (progress > gain && clear.test(way)) {
                gain = progress;
                best = new Stride(0, f, l);
            }
        }
        return best;
    }

    /** Face the nearest quarter turn to the threat. Remap real movement keys
     * by the same angle so that their direction in the world doesn't change. */
    static Stride facing(float walkYaw, float guardYaw, int forward, int left) {
        int turn = Math.floorMod(Math.round((guardYaw - walkYaw) / 90f), 4);
        return switch (turn) {
            case 1 -> new Stride(1, -left, forward);
            case 2 -> new Stride(2, -forward, -left);
            case 3 -> new Stride(-1, left, -forward);
            default -> new Stride(0, forward, left);
        };
    }

    static int stepInTicks(double intervalSeconds, int delay) {
        return Math.max(0, Math.min(30, (int) Math.floor(intervalSeconds * 20) - delay - 1));
    }
}
