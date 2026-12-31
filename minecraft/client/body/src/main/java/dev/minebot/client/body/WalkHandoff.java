package dev.minebot.client.body;

import java.util.ArrayList;
import java.util.List;
import net.minecraft.core.BlockPos;

/** Transfer a walk's next ordinary strides, never its authority to dig, place or jump a gap. */
record WalkHandoff(String action, Object dimension, BlockPos start, List<BlockPos> route) {
    static WalkHandoff capture(String action, Object dimension, BlockPos start,
                               List<? extends BlockPos> path, int index) {
        if (index < 0 || index >= path.size()) return null;
        // The client can cross a cell before the path executor advances.
        for (int i = index; i < path.size() && i <= index + 2; i++) {
            if (path.get(i).equals(start)) { index = i + 1; break; }
        }
        List<BlockPos> steps = new ArrayList<>();
        BlockPos previous = start;
        // A hand action never needs a copy of a long expedition.
        for (int i = index; i < path.size() && steps.size() < 12; i++) {
            BlockPos next = path.get(i);
            if (next.equals(previous)) continue;
            int distance = Math.max(Math.abs(next.getX()-previous.getX()), Math.abs(next.getZ()-previous.getZ()));
            if (distance != 1 || Math.abs(next.getY()-previous.getY()) > 1 || steps.contains(next)
                    || start.equals(next)) break;
            steps.add(next.immutable());
            previous = next;
        }
        return steps.isEmpty() ? null : new WalkHandoff(action, dimension, start, List.copyOf(steps));
    }

    /** A sampled local step, rechecked from the feet now. Never turn it into a trip
     * around a new obstruction or revisit the destination of a stale step. */
    static WaterWalk step(BlockPos feet, BlockPos target, int reach, int[][] directions, WaterWalk.Neighbor ground) {
        int distance = Math.max(Math.abs(feet.getX() - target.getX()), Math.abs(feet.getZ() - target.getZ()));
        if (distance == 0 || distance > reach + 1) return null;
        var path = WaterWalk.toStand(feet, target, directions, ground);
        return path.isEmpty() || path.size() > reach + 1 ? null : new WaterWalk(feet, path);
    }

    WaterWalk take(String owner, Object world, BlockPos feet) {
        if (world != dimension || !action.equals(owner)) return null;
        int i = feet.equals(start) ? 0 : route.indexOf(feet) + 1;
        if ((!feet.equals(start) && i == 0) || i == route.size()) return null;
        return new WaterWalk(feet, route.subList(i, route.size()));
    }
}
