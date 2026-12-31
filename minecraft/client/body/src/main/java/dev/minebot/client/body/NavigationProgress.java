package dev.minebot.client.body;

import net.minecraft.core.BlockPos;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/** Tracks movement progress, failed route searches and failed movement steps separately. */
final class NavigationProgress {
    private final Set<Long> visitedCells = new HashSet<>();
    private Set<Long> editedCells;
    private int matchGain, bestGain;
    private final Map<Long, int[]> cellsSinceProgress = new LinkedHashMap<>();
    private String failedStep = "";
    private int repeatedFailures;
    private int failedRoutes;
    private long lastProgressMs;
    private long heldSince = -1, heldMs, heldAtProgress;
    private String lastInstinct;
    private int hurtUntil = -1, replanAfter;

    /** A blow can land the walker outside both ends of a step. Let the
     * landing settle before replacing the path, once per hurt window. */
    boolean displaced(int tick, boolean hurt, boolean grounded, double x, double z, BlockPos src, BlockPos dest) {
        if (tick < replanAfter) return false;
        if (hurt) hurtUntil = tick + 10;
        if (!grounded || tick > hurtUntil
                || Math.hypot(x - src.getX() - .5, z - src.getZ() - .5) < 1.75
                || Math.hypot(x - dest.getX() - .5, z - dest.getZ() - .5) < 1.75) return false;
        hurtUntil = -1;
        replanAfter = tick + 10;
        return true;
    }

    /** An instinct owns the controls, not the route. Pause its usable clock
     * without erasing any previous stall, failed movement or failed search. */
    void hold(String kind, long elapsedMs) {
        if (heldSince < 0) heldSince = elapsedMs;
        lastInstinct = kind;
    }

    void resume(long elapsedMs) {
        heldMs = instinctMs(elapsedMs);
        heldSince = -1;
    }

    String lastInstinct() { return lastInstinct; }
    long instinctMs(long elapsedMs) {
        return heldMs + (heldSince < 0 ? 0 : Math.max(0, elapsedMs - heldSince));
    }
    long heldSinceProgressMs(long elapsedMs) { return instinctMs(elapsedMs) - heldAtProgress; }
    long noProgressMs(long elapsedMs) { return Math.max(0, elapsedMs - lastProgressMs); }
    long idleMs(long elapsedMs) { return Math.max(0, noProgressMs(elapsedMs) - heldSinceProgressMs(elapsedMs)); }

    /**
     * Reaching a block the Body has not stood in during this run is progress;
     * moving inside cells it already knows is not. Bobbing in water between
     * two cells reset the failure count on every rise, so a clear run in a
     * flooded pit broke nothing for minutes and never stopped by itself.
     */
    void observePosition(double nextX, double nextY, double nextZ, long elapsedMs) {
        int x = (int) Math.floor(nextX), y = (int) Math.floor(nextY), z = (int) Math.floor(nextZ);
        long cell = cellKey(x, y, z);
        if (visitedCells.add(cell)) {
            progressed(elapsedMs);
        }
        cellsSinceProgress.putIfAbsent(cell, new int[] {x, y, z});
    }

    private static long cellKey(int x, int y, int z) {
        return ((long) (x & 0x3FFFFFF) << 38) | ((long) (z & 0x3FFFFFF) << 12) | (y & 0xFFF);
    }

    void progressed(long elapsedMs) {
        lastProgressMs = elapsedMs;
        heldAtProgress = instinctMs(elapsedMs);
        failedRoutes = 0;
        failedStep = "";
        repeatedFailures = 0;
        cellsSinceProgress.clear();
    }

    /** Count changes from the initial schematic even if a temporary scaffold
     * was needed. Re-filling and re-clearing the same two cells cannot renew
     * the timer forever. The first edit at a new cell also covers access work. */
    void builderEdit(long cell, boolean matchedBefore, boolean matchedAfter, long elapsedMs) {
        if (editedCells == null) editedCells = new HashSet<>();
        if (matchedBefore != matchedAfter) matchGain += matchedAfter ? 1 : -1;
        if (editedCells.add(cell) || matchGain > bestGain) progressed(elapsedMs);
        bestGain = Math.max(matchGain, bestGain);
    }

    boolean executionFailed(String step) {
        repeatedFailures = step.equals(failedStep) ? repeatedFailures + 1 : 1;
        failedStep = step;
        return repeatedFailures >= 2;
    }

    int repeatedFailures() { return repeatedFailures; }
    void routeCalculated(boolean found) { failedRoutes = found ? 0 : failedRoutes + 1; }
    boolean routesKeepFailing() { return failedRoutes >= 2; }

    /** The cells the Body has moved among since it last reached a new one, in the order first seen. */
    List<int[]> cellsSinceProgress() { return new ArrayList<>(cellsSinceProgress.values()); }
}
