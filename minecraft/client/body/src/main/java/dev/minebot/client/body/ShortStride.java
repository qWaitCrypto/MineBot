package dev.minebot.client.body;

import net.minecraft.core.BlockPos;

/** A temporary route under the current action. A borrowed route never resumes a suspended goal. */
record ShortStride(WaterWalk route, Kind kind, long deadline) {
    enum Kind { BORROWED, SIDESTEP }

    static ShortStride borrow(WaterWalk route) {
        return route == null ? null : new ShortStride(route, Kind.BORROWED, Long.MAX_VALUE);
    }

    static ShortStride sidestep(WaterWalk route, BlockPos feet, long now, double handWalkPace) {
        // Keep the ordinary timeout and allow for walking at one fifth
        // speed during use. Stalls and the parent deadline still stop us.
        double extra = handWalkPace > 0 ? 4 * WaterWalk.length(feet, route.remaining()) / handWalkPace : 0;
        return new ShortStride(route, Kind.SIDESTEP, now + 3000 + Math.round(extra * 1000));
    }

    /** Measure progress towards the current waypoint, including slow shield and bow movement. */
    static final class Progress {
        private BlockPos waypoint;
        private double distance;
        private int last;
        boolean blocked(BlockPos to, double left, int tick, boolean grounded) {
            if (!to.equals(waypoint) || left <= distance - 0.1) {
                waypoint = to;
                distance = left;
                last = tick;
            }
            return grounded && tick - last >= 10;
        }
    }
}
