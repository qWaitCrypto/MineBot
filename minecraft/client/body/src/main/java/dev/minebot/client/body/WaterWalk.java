package dev.minebot.client.body;

import java.util.ArrayDeque;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedList;
import java.util.List;
import java.util.PriorityQueue;
import java.util.function.BiPredicate;
import java.util.function.Predicate;
import java.util.function.ToIntFunction;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;

/** A cursor over the sampled walk. Only a new feet observation consumes a step. */
final class WaterWalk {
    interface Neighbor { BlockPos at(BlockPos from, int dx, int dz); }

    // Water amounts are 1..8. Sources and falling columns can both read 8.
    static final int SOURCE = 9;

    /** Trace a stream back along increasing levels. An overhead feed, a
     * source, or an unloaded neighbour rules out a confident negative. */
    static boolean unfed(BlockPos start, ToIntFunction<BlockPos> level) {
        var fringe = new ArrayDeque<BlockPos>();
        var seen = new HashSet<BlockPos>();
        fringe.add(start);
        while (!fringe.isEmpty()) {
            BlockPos at = fringe.remove();
            if (!seen.add(at)) continue;
            int here = level.applyAsInt(at);
            if (here <= 0 || here == SOURCE || level.applyAsInt(at.above()) != 0) return false;
            for (Direction side : Direction.Plane.HORIZONTAL) {
                BlockPos next = at.relative(side);
                int amount = level.applyAsInt(next);
                if (amount < 0) return false;
                if (amount > here) fringe.add(next);
            }
        }
        return true;
    }

    static double length(BlockPos origin, List<BlockPos> cells) {
        double distance = 0;
        for (BlockPos cell : cells) {
            distance += Math.hypot(cell.getX() - origin.getX(), cell.getZ() - origin.getZ());
            origin = cell;
        }
        return distance;
    }

    /** Reuse the bounded ground search for a short step displaced behind a corner.
     * Check the final foothold too. Never cut diagonally through a solid corner. */
    static List<BlockPos> toStand(BlockPos origin, BlockPos goal, int[][] directions, Neighbor ground) {
        Neighbor clear = (from, dx, dz) -> {
            if (dx != 0 && dz != 0 && (ground.at(from, dx, 0) == null || ground.at(from, 0, dz) == null))
                return null;
            return ground.at(from, dx, dz);
        };
        return find(origin, directions, (from, dx, dz) ->
            from.getX() + dx == goal.getX() && from.getZ() + dz == goal.getZ()
                && goal.equals(clear.at(from, dx, dz)) ? goal : null, clear);
    }

    static List<BlockPos> find(BlockPos origin, int[][] directions, Neighbor entry, Neighbor ground) {
        return find(origin, directions, entry, ground, ignored -> false);
    }

    static List<BlockPos> find(BlockPos origin, int[][] directions, Neighbor entry, Neighbor ground,
                               Predicate<BlockPos> unfed) {
        record Hop(BlockPos at, Hop previous, int depth, double cost, boolean water) {}
        var best = new HashMap<BlockPos, Double>();
        var queue = new PriorityQueue<>(Comparator.comparingDouble(Hop::cost));
        best.put(origin, 0.0);
        queue.add(new Hop(origin, null, 0, 0, false));
        Hop target = null;
        while (!queue.isEmpty()) {
            Hop from = queue.remove();
            if (from.cost > best.get(from.at)) continue;
            if (from.water) {
                if (!unfed.test(from.at)) {
                    target = from;
                    break;
                }
                if (target == null) target = from;
                continue;
            }
            if (from.depth == 12) continue;
            for (int[] dir : directions) {
                int dx = dir[0], dz = dir[1];
                BlockPos water = entry.at(from.at, dx, dz);
                BlockPos at = water != null ? water : ground.at(from.at, dx, dz);
                if (at == null || Math.abs(at.getX() - origin.getX()) > 8 || Math.abs(at.getZ() - origin.getZ()) > 8) continue;
                double cost = from.cost + Math.hypot(dx, dz);
                if (cost >= best.getOrDefault(at, Double.POSITIVE_INFINITY)) continue;
                best.put(at, cost);
                queue.add(new Hop(at, from, from.depth + 1, cost, water != null));
            }
        }
        var way = new LinkedList<BlockPos>();
        for (Hop node = target; node != null && node.previous != null; node = node.previous) way.addFirst(node.at);
        return way;
    }

    record Step(BlockPos toward, String reason) {}

    private BlockPos from;
    private final List<BlockPos> cells;
    private int next;

    WaterWalk(BlockPos origin, List<BlockPos> cells) {
        if (cells.isEmpty()) throw new IllegalArgumentException("empty_water_route");
        this.from = origin;
        this.cells = List.copyOf(cells);
    }

    BlockPos target() { return cells.getLast(); }
    List<BlockPos> remaining() { return cells.subList(next, cells.size()); }
    BlockPos entryFrom() { return cells.size() == 1 ? from : cells.get(cells.size() - 2); }

    Step tick(BlockPos feet, boolean standing, boolean wet, boolean targetValid, BiPredicate<BlockPos, BlockPos> passable) {
        if (!targetValid) return new Step(null, "water_target_invalid");
        BlockPos to = cells.get(next);
        if (feet.equals(to)) {
            if (to.equals(target()) && wet) return new Step(null, "entered_water");
            if (standing && !to.equals(target())) {
                from = to;
                to = cells.get(++next);
            }
        }
        // Either side cell can be crossed on a diagonal. A jump can lift the feet above both ends.
        if (!between(feet.getX(), from.getX(), to.getX()) || !between(feet.getZ(), from.getZ(), to.getZ())
            || feet.getY() < Math.min(from.getY(), to.getY()) || feet.getY() > Math.max(from.getY(), to.getY()) + 1)
            return new Step(null, "water_path_displaced");
        if (!passable.test(from, to)) return new Step(null, "water_path_blocked");
        return new Step(to, null);
    }

    private static boolean between(int value, int a, int b) {
        return value == a || value == b;
    }
}
