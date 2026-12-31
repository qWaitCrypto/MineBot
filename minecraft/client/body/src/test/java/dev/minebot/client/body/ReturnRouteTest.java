package dev.minebot.client.body;

import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

/** A dedicated return is judged by the remaining length of the route it walks, never by d on the way. */
class ReturnRouteTest {
    private static final int[][] DETOUR = {{1, 0, 0}, {1, 0, 1}, {0, 0, 1}, {0, 0, 0}};

    private static int d(int x, int y, int z) {
        return Math.abs(x) + Math.abs(y) + Math.abs(z);
    }

    private static ReturnRoute.Step at(ReturnRoute route, int[] cell, long tick) {
        return route.sample(cell[0], cell[1], cell[2], d(cell[0], cell[1], cell[2]), tick);
    }

    @Test void aDetourOneTwoOneZeroShortensThreeTwoOneZero() {
        ReturnRoute route = new ReturnRoute("r1", 0);
        Object path = new Object();
        ReturnRoute.Step bind = route.offer(path, DETOUR, 0, true, 0);
        assertEquals("bind", bind.op());
        assertEquals(3, bind.lTo());
        assertNull(at(route, DETOUR[0], 1));
        assertEquals(2, at(route, DETOUR[1], 5).lTo());
        assertTrue(route.bound());
        assertEquals(1, at(route, DETOUR[2], 10).lTo());
        ReturnRoute.Step inside = at(route, DETOUR[3], 15);
        assertEquals("inside", inside.op());
        assertEquals(3, inside.segment());
        assertEquals(1, inside.lFrom());
        assertEquals(0, inside.lTo());
        assertFalse(route.bound());
        assertNull(route.offer(new Object(), DETOUR, 0, true, 16));
    }

    @Test void aReplanMayNotBeLongerThanWhatIsLeft() {
        ReturnRoute route = new ReturnRoute("r1", 0);
        route.offer(new Object(), DETOUR, 0, true, 0);
        at(route, DETOUR[1], 5);
        int[][] around = {{1, 0, 1}, {2, 0, 1}, {2, 0, 2}, {1, 0, 2}, {0, 0, 2}, {0, 0, 1}, {0, 0, 0}};
        ReturnRoute.Step longer = route.offer(new Object(), around, 0, true, 6);
        assertEquals("closed", longer.op());
        assertEquals("route_longer", longer.why());
        assertFalse(route.bound());
    }

    @Test void aReplanAsShortKeepsTheLengthItCannotReset() {
        ReturnRoute route = new ReturnRoute("r1", 0);
        route.offer(new Object(), DETOUR, 0, true, 0);
        at(route, DETOUR[1], 5);
        ReturnRoute.Step replan = route.offer(new Object(), DETOUR, 1, true, 6);
        assertEquals("replan", replan.op());
        assertEquals(2, replan.version());
        assertEquals(2, replan.lFrom());
        assertEquals(2, replan.lTo());
    }

    @Test void aPathEndingOutsideRIsNoRoute() {
        ReturnRoute route = new ReturnRoute("r1", 0);
        assertEquals("route_end_outside", route.offer(new Object(), DETOUR, 0, false, 0).why());
    }

    @Test void goingBackAlongTheRouteOrStayingOffItLosesIt() {
        ReturnRoute back = new ReturnRoute("r1", 0);
        back.offer(new Object(), DETOUR, 0, true, 0);
        at(back, DETOUR[1], 5);
        assertEquals("route_deviated", at(back, DETOUR[0], 6).why());

        ReturnRoute off = new ReturnRoute("r2", 0);
        off.offer(new Object(), DETOUR, 0, true, 0);
        ReturnRoute.Step step = null;
        for (int tick = 1; tick <= ReturnRoute.OFF_ROUTE_TICKS + 1 && step == null; tick++) {
            step = off.sample(3, 0, 0, 3, tick);
        }
        assertEquals("route_deviated", step.why());
        // A jump's top above the cell being left is on the route.
        ReturnRoute jump = new ReturnRoute("r3", 0);
        jump.offer(new Object(), DETOUR, 0, true, 0);
        for (int tick = 1; tick < 3 * ReturnRoute.OFF_ROUTE_TICKS; tick++) assertNull(jump.sample(1, 1, 0, 2, tick));
    }

    @Test void noNewCellForTooLongStalls() {
        ReturnRoute route = new ReturnRoute("r1", 0);
        route.offer(new Object(), DETOUR, 0, true, 0);
        assertNull(at(route, DETOUR[0], ReturnRoute.STALL_TICKS));
        assertEquals("route_stalled", at(route, DETOUR[0], ReturnRoute.STALL_TICKS + 1).why());
        ReturnRoute never = new ReturnRoute("r2", 0);
        assertEquals("route_unbound", never.sample(1, 0, 0, 1, ReturnRoute.STALL_TICKS + 1).why());
    }

    @Test void lengthCountsCellEdgesOfEachMovement() {
        int[][] ascend = {{1, 0, 0}, {1, 0, 1}, {0, 1, 1}, {0, 1, 0}};
        assertEquals(4, ReturnRoute.length(ascend, 0));
        assertEquals(3, ReturnRoute.length(ascend, 1));
        assertEquals(1, ReturnRoute.length(ascend, 2));
        assertEquals(0, ReturnRoute.length(ascend, 3));
    }

    @Test void theMonitorLeavesARouteStepAloneButNotAMissedStretch() {
        ScopeMonitor scope = new ScopeMonitor();
        scope.set(3, new ScopeMonitor.Region("minecraft:overworld", new int[] {0, 0, 0}, new int[] {0, 0, 0}), 1000);
        assertNull(scope.sample("r1", 1, 0, true));
        assertNull(scope.sample("r1", 2, 50_000_000L, true));
        assertNull(scope.sample("r1", 1, 100_000_000L, true));
        assertTrue(scope.sample("r1", 1, 1_500_000_000L, true).missed());
        assertNull(scope.sample("o1", 1, 0, false));
        assertNotNull(scope.sample("o1", 2, 50_000_000L, false));
    }
}
