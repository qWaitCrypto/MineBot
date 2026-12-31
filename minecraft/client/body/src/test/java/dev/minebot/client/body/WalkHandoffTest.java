package dev.minebot.client.body;

import java.util.List;
import net.minecraft.core.BlockPos;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

class WalkHandoffTest {
    final BlockPos start = new BlockPos(2, 64, 0);
    final Object world = new Object();

    @Test void neverWalkBackToALaggingCursorOrJumpAGap() {
        var transfer = WalkHandoff.capture("a", world, start,
            List.of(start.west(), start, start.east(), start.east(2), start.east(4)), 0);
        assertEquals(List.of(start.east(), start.east(2)), transfer.route());
        assertNull(transfer.take("b", world, start));
        assertNull(transfer.take("a", new Object(), start));
        assertNull(transfer.take("a", world, start.south()));
        assertNull(transfer.take("a", world, start.east(2)));
        var walk = transfer.take("a", world, start.east());
        assertEquals(start.east(2), walk.tick(start.east(), true, false, true, (a,b) -> true).toward());
        assertNull(walk.tick(start.east(), true, false, true, (a,b) -> false).toward());
        assertNull(WalkHandoff.capture("a", world, start, List.of(start.above()), 0));
    }

    @Test void recheckTheNamedCellFromCurrentFeetAndEachStrideWhenItIsTaken() {
        int[][] directions = {{1, 0}, {-1, 0}, {0, 1}, {0, -1}};
        var goal = start.west(4);
        WaterWalk.Neighbor floor = (from, x, z) -> from.offset(x, 0, z);
        var step = WalkHandoff.step(start, goal, 4, directions, floor);
        assertNotNull(step);
        assertEquals(goal, step.target());
        assertEquals(start.west(), step.tick(start, true, false, true, (a,b) -> true).toward());
        assertNull(step.tick(start.west(), true, false, true, (a,b) -> false).toward());
        assertNull(WalkHandoff.step(start, goal, 4, directions, (from, x, z) ->
            goal.equals(from.offset(x, 0, z)) ? null : from.offset(x, 0, z)));
        assertNull(WalkHandoff.step(start.east(2), goal, 4, directions, floor));
        assertNull(WalkHandoff.step(goal, goal, 4, directions, floor));
    }
    @Test void slowGuardCanFinishTheDiagonalBeforeItsDeadline() {
        var up = start.east().south().above();
        var route = new WaterWalk(start, List.of(up, up.east().south()));
        long now = 700;
        long walking = ShortStride.sidestep(route, start, now, 0).deadline() - now;
        long guarding = ShortStride.sidestep(route, start, now, 4.3).deadline() - now;
        double crossing = Math.sqrt(8) / (4.3 * .2) * 1000;
        assertTrue(walking < crossing && crossing < guarding);
        assertTrue(guarding < walking + crossing);
    }

    @Test void climbAndSlowDrawStillMakeHeadwayButHittingAWallStops() {
        var up = start.east().above();
        var path = WalkHandoff.step(start, up, 2, new int[][]{{1,0}},
            (from,x,z) -> from.equals(start) ? up : null);
        assertEquals(up, path.tick(start, true, false, true, (a,b) -> b.equals(up)).toward());
        var progress = new ShortStride.Progress();
        for (int i = 0; i <= 20; i++) assertFalse(progress.blocked(up, 1.5 - i*.04, i, true));
        assertFalse(progress.blocked(up, .7, 31, false));
        assertTrue(progress.blocked(up, .7, 32, true));
        assertFalse(progress.blocked(up.east(), 1, 33, true));
    }
}
