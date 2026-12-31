package dev.minebot.client.body;

import dev.minebot.client.body.SurfaceSwimProgress.Cell;
import dev.minebot.client.body.SurfaceSwimProgress.Space;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

/** A single physical progress window across changes of run and instinct. */
final class AirProgress {
    record Sample(String state, String trend, Long lastBreath, Cell next, int remaining, Long replannedAt) {}

    private final Set<Cell> failedSteps = new HashSet<>();
    private long since, sampledAt = Long.MIN_VALUE;
    private double x, y, z;
    private int previousAir, distance;
    private Long lastDryTick, replannedAt;
    private Cell origin;
    private Sample sample;

    // Quote one proposed endpoint without changing the live swimmer's progress window.
    static int distanceAt(Space space, Cell eye) {
        if (!space.breathable(eye.x(), eye.y(), eye.z()) && !space.water(eye.x(), eye.y(), eye.z())) return -1;
        return SurfaceSwimProgress.wayToAir(space, eye, 2048).size() - 1;
    }

    void observingOnly() {
        since = sampledAt;
        failedSteps.clear();
        replannedAt = null;
    }

    Sample sample(Space space, Cell eye, long tick, double px, double py, double pz,
                  boolean submerged, int air, int full, boolean opening) {
        if (tick == sampledAt) return sample;
        sampledAt = tick;
        String trend = submerged && air <= 0 ? "depleted" : sample == null ? "unknown"
            : air < previousAir ? "falling" : air > previousAir ? "rising" : "steady";
        previousAir = air;
        double dx = px - x, dy = py - y, dz = pz - z;
        boolean moved = dx * dx + dy * dy + dz * dz >= .09;
        if (!submerged || moved || !eye.equals(origin) || opening) {
            failedSteps.clear();
            replannedAt = null;
        }
        if (!submerged) lastDryTick = tick;
        var way = submerged ? SurfaceSwimProgress.wayToAir(space, eye, 2048, failedSteps) : List.of(eye);
        int remaining = way.size() - 1;
        boolean reset = !submerged || moved || opening || sample == null || sample.remaining() <= 0
            || remaining <= 0 || remaining < distance;
        if (!reset && tick - since >= SurfaceSwimProgress.BLOCKED_TICKS) {
            // Exclude only the attempted edge here. The same cell may be reachable from another side.
            if (eye.equals(origin) && sample.next() != null) failedSteps.add(sample.next());
            way = SurfaceSwimProgress.wayToAir(space, eye, 2048, failedSteps);
            remaining = way.size() - 1;
            replannedAt = tick;
            reset = true;
        }
        if (reset) {
            since = tick;
            x = px;
            y = py;
            z = pz;
            distance = remaining;
        }
        origin = eye;
        Cell next = remaining > 0 ? way.get(1) : null;
        String state = !submerged ? (air >= full ? "full" : "refilling") : opening ? "opening"
            : remaining < 0 ? "no_way_to_air" : next != null && next.y() < eye.y() ? "descending" : "swimming";
        return sample = new Sample(state, trend, lastDryTick, next, remaining, replannedAt);
    }
}
