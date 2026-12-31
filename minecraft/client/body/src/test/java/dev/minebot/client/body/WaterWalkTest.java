package dev.minebot.client.body;

import java.util.List;
import net.minecraft.core.BlockPos;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

class WaterWalkTest {
    final int[][] compass = {{0, -1}, {1, -1}, {1, 0}, {1, 1}, {0, 1}, {-1, 1}, {-1, 0}, {-1, -1}};
    final BlockPos start = new BlockPos(0, 64, 0);
    @Test void aStraightRunToWaterDoesNotTakeSixDiagonalStrides() {
        var path = WaterWalk.find(start, compass, (from, dx, dz) -> from.offset(dx, 0, dz).equals(start.west(7))
            ? start.west(7).below() : null, (from, dx, dz) -> from.offset(dx, 0, dz));
        assertEquals(7, path.size());
        for (BlockPos at : path) assertEquals(start.getZ(), at.getZ());
        assertEquals(7, WaterWalk.length(start, path));
        assertEquals(Math.sqrt(2), WaterWalk.length(start, List.of(start.north().east())));
    }

    @Test void risingWaterLevelsAloneAreNotASupplyAndAWaterfallIsNotADryingPuddle() {
        var flow = new java.util.HashMap<BlockPos, Integer>();
        flow.put(start, 1);
        flow.put(start.north(), 2);
        flow.put(start.east(), 2);
        flow.put(start.east(2), 3);
        java.util.function.ToIntFunction<BlockPos> level = p -> flow.getOrDefault(p, 0);
        assertTrue(WaterWalk.unfed(start, level));
        flow.put(start.east(2).above(), 1);
        assertFalse(WaterWalk.unfed(start, level));
        flow.clear();
        flow.put(start, WaterWalk.SOURCE);
        assertFalse(WaterWalk.unfed(start, level));
        flow.put(start, 8);
        assertTrue(WaterWalk.unfed(start, level));
        flow.put(start.above(), -1);
        assertFalse(WaterWalk.unfed(start, level));
    }

    @Test void anUnfedStreamIsStillAnOptionIfThereIsNoSuppliedWaterInReach() {
        var targets = new java.util.HashSet<>(List.of(start.east(5), start.west(7)));
        WaterWalk.Neighbor entry = (from, dx, dz) -> targets.contains(from.offset(dx, 0, dz)) ? from.offset(dx, 0, dz) : null;
        WaterWalk.Neighbor land = (from, dx, dz) -> from.offset(dx, 0, dz);
        var best = WaterWalk.find(start, compass, entry, land, start.east(5)::equals);
        assertEquals(start.west(7), best.getLast());
        targets.remove(start.west(7));
        assertEquals(start.east(5), WaterWalk.find(start, compass, entry, land, start.east(5)::equals).getLast());
    }
    final List<BlockPos> path = List.of(start.east(), start.east(2), start.east(2).south(),
        new BlockPos(2, 63, 2), new BlockPos(3, 62, 2), new BlockPos(4, 61, 2),
        new BlockPos(5, 60, 2), new BlockPos(6, 59, 2));

    @Test void eightStepsAroundAWallAndDownToWater() {
        WaterWalk walk = new WaterWalk(start, path);
        BlockPos at = start;
        for (BlockPos step : path) {
            assertEquals(step, walk.tick(at, true, false, true, (a, b) -> true).toward());
            assertEquals(step, walk.tick(at, true, false, true, (a, b) -> true).toward());
            at = step;
        }
        assertNull(walk.tick(at.above(), false, true, true, (a, b) -> true).reason());
        assertNull(walk.tick(at, true, false, true, (a, b) -> true).reason());
        assertEquals("entered_water", walk.tick(at, false, true, true, (a, b) -> true).reason());
    }

    @Test void targetGoneOrBlockedBeforeNextStep() {
        WaterWalk walk = new WaterWalk(start, path);
        walk.tick(start, true, false, true, (a, b) -> true);
        walk.tick(path.getFirst(), true, false, true, (a, b) -> true);
        var gone = walk.tick(path.get(1), true, false, false, (a, b) -> fail("stale route"));
        assertEquals("water_target_invalid", gone.reason());
        assertNull(gone.toward());
        var blocked = new WaterWalk(start, path).tick(start, true, false, true, (a, b) -> false);
        assertEquals("water_path_blocked", blocked.reason());
        assertNull(blocked.toward());
    }

    @Test void newObservationReplansFromTheCurrentFeetOrReportsNoWater() {
        int[][] dirs = {{1, 0}, {-1, 0}};
        var water = new java.util.HashSet<>(List.of(start.east(7), start.east(8)));
        WaterWalk.Neighbor entry = (from, dx, dz) -> water.contains(from.offset(dx, 0, dz)) ? from.offset(dx, 0, dz) : null;
        WaterWalk.Neighbor ground = (from, dx, dz) -> from.offset(dx, 0, dz);
        var offered = WaterWalk.find(start, dirs, entry, ground);
        WaterWalk walk = new WaterWalk(start, offered);
        assertEquals(start.east(7), walk.target());
        for (int i = 0; i < 3; i++)
            assertEquals(start.east(i + 1), walk.tick(start.east(i), true, false, true, (a, b) -> true).toward());
        water.remove(walk.target());
        BlockPos here = start.east(3);
        assertEquals("water_target_invalid", walk.tick(here, true, false, water.contains(walk.target()), (a, b) -> true).reason());
        var replacement = WaterWalk.find(here, dirs, entry, ground);
        assertEquals(start.east(4), replacement.getFirst());
        assertEquals(start.east(8), replacement.getLast());
        water.clear();
        assertTrue(WaterWalk.find(here, dirs, entry, ground).isEmpty());
    }

    @Test void driftBehindAnInsideCornerStillLeadsToTheChosenStand() {
        BlockPos stuck = new BlockPos(122, 80, 125), goal = new BlockPos(117, 79, 123);
        WaterWalk.Neighbor ground = (from, dx, dz) -> {
            int x = from.getX() + dx, z = from.getZ() + dz;
            if (x == 121 && z >= 124 && z <= 126 || x >= 121 && z == 124) return null;
            return new BlockPos(x, x >= 122 && z >= 125 ? 80 : 79, z);
        };
        var path = WaterWalk.toStand(stuck, goal, compass, ground);
        assertEquals(goal, path.getLast());
        assertTrue(path.stream().anyMatch(cell -> cell.getZ() >= 127));
        assertFalse(path.contains(new BlockPos(121, 79, 126)));
        assertTrue(WaterWalk.toStand(stuck, goal, compass, (at, x, z) -> null).isEmpty());
        assertTrue(WaterWalk.toStand(stuck, goal.above(), compass, ground).isEmpty());
    }
}
