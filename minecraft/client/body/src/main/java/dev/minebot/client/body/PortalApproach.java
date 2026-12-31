package dev.minebot.client.body;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.function.Predicate;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;

/** Final steps from real supports into open cells of one continuous floor portal. */
final class PortalApproach {
    private PortalApproach() {}

    static Map<BlockPos, BlockPos> steps(BlockPos target, int radius, Predicate<BlockPos> portal,
                                          Predicate<BlockPos> stand, Predicate<BlockPos> clear) {
        Map<BlockPos, BlockPos> landing = new LinkedHashMap<>();
        if (!portal.test(target)) return landing;
        var connected = new ArrayList<BlockPos>();
        var seen = new HashSet<BlockPos>();
        connected.add(target);
        seen.add(target);
        for (int i = 0; i < connected.size(); i++) {
            BlockPos cell = connected.get(i);
            boolean open = clear.test(cell.above()) && clear.test(cell.above(2));
            for (Direction side : Direction.Plane.HORIZONTAL) {
                BlockPos edge = cell.relative(side);
                if (seen.add(edge) && edge.distSqr(target) <= radius * radius && portal.test(edge)) {
                    connected.add(edge);
                }
                if (!open) continue;
                // In a recessed corner a jump can clear the two adjoining
                // lips together. Both sides must actually support that step.
                Direction turn = side.getClockWise();
                BlockPos corner = edge.relative(turn);
                if (stand.test(corner) && clear.test(corner.above(2))
                        && stand.test(edge.above()) && stand.test(cell.relative(turn).above())) {
                    landing.putIfAbsent(corner, cell);
                }
                for (int rise = 0; rise <= 2; rise++) {
                    BlockPos feet = edge.above(rise);
                    if (!stand.test(feet) || rise == 2 && !clear.test(cell.above(3))) continue;
                    landing.putIfAbsent(feet, cell);
                    // A frame is not always a valid pathfinder goal. The
                    // last step can cross its top from the approach floor.
                    if (rise == 1) {
                        BlockPos outside = feet.relative(side);
                        if (stand.test(outside)) landing.putIfAbsent(outside, cell);
                        else if (stand.test(outside.below()) && clear.test(outside.above())) {
                            landing.putIfAbsent(outside.below(), cell);
                        }
                    }
                }
            }
        }
        return landing;
    }
}
