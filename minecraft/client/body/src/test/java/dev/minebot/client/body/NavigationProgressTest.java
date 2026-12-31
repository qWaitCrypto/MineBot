package dev.minebot.client.body;

import net.minecraft.core.BlockPos;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertArrayEquals;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

class NavigationProgressTest {
    @Test void knockbackOffAnAscentNeedsOneNewPathAfterLanding() {
        var progress = new NavigationProgress();
        var src = new BlockPos(-79, 43, -41);
        var dest = new BlockPos(-79, 44, -42);
        assertFalse(progress.displaced(1, true, false, -77.61, -40.21, src, dest));
        assertTrue(progress.displaced(7, false, true, -76.60, -39.84, src, dest));
        assertFalse(progress.displaced(8, true, true, -76.60, -39.84, src, dest));
        assertFalse(progress.displaced(30, false, true, -76.60, -39.84, src, dest));
        assertFalse(progress.displaced(35, true, true, -78.59, -40.49, src, dest));
        assertFalse(progress.displaced(36, false, true, -78.55, -41.4, src, dest));
        assertTrue(progress.displaced(50, true, true, -76.60, -39.84, src, dest));
    }

    private static final String STEP = "MovementAscend(45,55,655)(45,56,654)";

    @Test void aPathCellAndTheSameWorldCellShareProtectionAndFlowFacts() {
        var step = new baritone.api.utils.BetterBlockPos(35, 65, -51);
        var world = new BlockPos(35, 65, -51);
        var cell = MineBotClientBody.worldCell(step);
        var protectedCells = new java.util.HashSet<BlockPos>();
        protectedCells.add(cell);
        assertTrue(protectedCells.contains(world));
        var flow = new java.util.HashMap<BlockPos, Integer>();
        flow.put(world, 4);
        var forecast = new Hazards.Forecast(flow, 8, 4);
        assertTrue(forecast.narrow(cell));
        assertTrue(forecast.damage(cell, 5) > 0);
    }

    @Test void aRememberedTableDoesNotGiveAnOrdinaryWalkTheLimitsOfAnApproach() {
        BlockPos sand = new BlockPos(35, 65, -51);
        assertFalse(MineBotClientBody.digBlocked(null, 2, sand, null));
        assertTrue(MineBotClientBody.digBlocked(null, 2, sand, sand));
        assertTrue(MineBotClientBody.digBlocked(2, 2, sand, null));
        assertFalse(MineBotClientBody.digBlocked(2, 2, null, null));
        assertTrue(MineBotClientBody.digBlocked(2, 3, null, null));
        assertTrue(MineBotClientBody.digBlocked(2, 1, null, sand));
        assertFalse(MineBotClientBody.digBlocked(0, 0, null, null));
    }

    @Test
    void movementAndReceiptUseTheSameSupportedCellOnPartialFloors() {
        var sand = new BlockPos(106, 95, -135);
        for (double top : new double[]{0.875, 0.5, 0.9375}) {
            assertEquals(sand.above(), MineFooting.standingCell(sand, sand.above(), 95 + top, top));
            assertEquals(sand, MineFooting.standingCell(sand, sand.above(), 95 + top + 0.02, top));
        }
        assertEquals(sand, MineFooting.standingCell(sand, sand.above(), 95.875, 0));
        assertEquals(sand, MineFooting.standingCell(sand, sand.above().east(), 95.875, 0.875));
        assertEquals(sand, MineFooting.standingCell(sand, sand, 95.875, 0.875));
    }

    @Test
    void clearingTheSamePairOfScaffoldsDoesNotHideAStalledBuilder() {
        var progress = new NavigationProgress();
        progress.builderEdit(1, false, true, 100);
        progress.builderEdit(2, false, true, 200);
        for (int t = 1000; t < 200000; t += 3000) {
            progress.builderEdit(1, true, false, t);
            progress.builderEdit(2, true, false, t + 500);
            progress.builderEdit(1, false, true, t + 1000);
            progress.builderEdit(2, false, true, t + 1500);
        }
        assertEquals(201800, progress.idleMs(202000));
        progress.builderEdit(3, false, false, 202100); // Reached new work, still removing the support.
        assertEquals(100, progress.idleMs(202200));
        progress.builderEdit(3, false, true, 210000);
        assertEquals(100, progress.idleMs(210100)); // Better match on an already edited cell.
        progress.progressed(219000); // Higher mining fraction even when standing still.
        assertEquals(10, progress.idleMs(219010));
    }

    @Test
    void onlyFailedRoutesSinceProgressCountForABlockedBuilder() {
        var progress = new NavigationProgress();
        progress.observePosition(1, 2, 3, 0);
        progress.routeCalculated(false);
        assertFalse(progress.routesKeepFailing());
        progress.routeCalculated(false);
        assertTrue(progress.routesKeepFailing());
        progress.routeCalculated(true);
        assertFalse(progress.routesKeepFailing());
        progress.routeCalculated(false);
        progress.observePosition(1, 3, 3, 1500);
        progress.routeCalculated(false);
        assertFalse(progress.routesKeepFailing());
        progress.progressed(2000); // A confirmed edit or a higher mining fraction, without moving.
        progress.routeCalculated(false);
        assertFalse(progress.routesKeepFailing());
        assertEquals(300, progress.idleMs(2300));
    }

    @Test
    void bobbingInPlaceDoesNotClearTheFailureCount() {
        var progress = new NavigationProgress();
        progress.observePosition(45.7, 55.0, 655.3, 0);
        progress.observePosition(45.7, 56.5, 655.3, 500);
        assertFalse(progress.executionFailed(STEP));
        progress.observePosition(45.7, 55.0, 655.3, 1000);
        progress.observePosition(45.7, 56.2, 655.3, 1500);
        assertTrue(progress.executionFailed(STEP));
        assertEquals(1000, progress.idleMs(1500));
    }

    @Test
    void reachingANewCellIsProgress() {
        var progress = new NavigationProgress();
        progress.observePosition(45.7, 55.0, 655.3, 0);
        assertFalse(progress.executionFailed(STEP));
        progress.observePosition(46.2, 55.0, 655.3, 800);
        assertEquals(0, progress.repeatedFailures());
        assertFalse(progress.executionFailed(STEP));
    }

    @Test
    void cyclingBetweenKnownCellsNamesThemAndStaysIdle() {
        var progress = new NavigationProgress();
        progress.observePosition(-226.5, 57.0, -35.5, 0);
        progress.observePosition(-226.2, 56.0, -34.5, 1200);
        for (long t = 2500; t <= 20000; t += 1250) {
            progress.observePosition(t % 2500 == 0 ? -226.5 : -226.2, t % 2500 == 0 ? 57.0 : 56.0,
                t % 2500 == 0 ? -35.5 : -34.5, t);
        }
        assertEquals(18800, progress.idleMs(20000));
        var cells = progress.cellsSinceProgress();
        assertEquals(2, cells.size());
        assertArrayEquals(new int[] {-227, 56, -35}, cells.get(0));
        assertArrayEquals(new int[] {-227, 57, -36}, cells.get(1));
    }

    @Test
    void aNewCellStartsTheCycleListAfresh() {
        var progress = new NavigationProgress();
        progress.observePosition(0.5, 64.0, 0.5, 0);
        progress.observePosition(1.5, 64.0, 0.5, 500);
        progress.observePosition(0.5, 64.0, 0.5, 1000);
        progress.observePosition(2.5, 64.0, 0.5, 1500);
        var cells = progress.cellsSinceProgress();
        assertEquals(1, cells.size());
        assertArrayEquals(new int[] {2, 64, 0}, cells.get(0));
        assertEquals(0, progress.idleMs(1500));
    }

    @Test
    void shortInterruptionPausesWithoutClearingFailures() {
        var progress = new NavigationProgress();
        progress.observePosition(1, 2, 3, 100);
        progress.routeCalculated(false);
        progress.executionFailed(STEP);
        progress.hold("surface", 800);
        progress.hold("surface", 1800);
        assertEquals(700, progress.idleMs(2000));
        progress.resume(2100);
        progress.routeCalculated(false);
        assertTrue(progress.routesKeepFailing());
        assertTrue(progress.executionFailed(STEP));
        assertEquals(1300, progress.instinctMs(2300));
        assertEquals(900, progress.idleMs(2300));
        assertEquals(2200, progress.noProgressMs(2300));
    }

    @Test
    void briefResumesBetweenTakeoversDoNotRenewAWalk() {
        var progress = new NavigationProgress();
        progress.observePosition(1, 2, 3, 0);
        for (long start = 0; start < 15000; start += 3050) {
            for (int tick = 0; tick < 60; tick++) progress.hold("avert_blow", start + tick * 50);
            progress.resume(start + 3000);
            progress.routeCalculated(true);
            progress.observePosition(1, 2, 3, start + 3000);
        }
        assertEquals(15000, progress.heldSinceProgressMs(15250));
        assertEquals(250, progress.idleMs(15250));
        assertEquals("avert_blow", progress.lastInstinct());
        progress.observePosition(1, 2, 4, 15300);
        assertEquals(0, progress.heldSinceProgressMs(15350));
        assertEquals(15000, progress.instinctMs(15350));
        assertEquals(50, progress.idleMs(15350));
        progress.hold("surface", 15400);
        progress.progressed(15500);
        assertEquals(50, progress.heldSinceProgressMs(15550));
        assertEquals(0, progress.idleMs(15550));
    }

    @Test
    void negativeCoordinatesAreDistinctCells() {
        var progress = new NavigationProgress();
        progress.observePosition(-0.5, 64.0, -0.5, 0);
        assertFalse(progress.executionFailed(STEP));
        progress.observePosition(0.5, 64.0, 0.5, 100);
        assertEquals(0, progress.repeatedFailures());
    }
}
