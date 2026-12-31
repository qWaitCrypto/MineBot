package dev.minebot.client.body;

import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

/** The soft scope stops a motion on an outward transition or a missed stretch, once; never for being outside. */
class ScopeMonitorTest {
    private static final long TICK = 50_000_000L;

    private static ScopeMonitor box(int[] lo, int[] hi) {
        ScopeMonitor scope = new ScopeMonitor();
        scope.set(3, new ScopeMonitor.Region("minecraft:overworld", lo, hi), 1000);
        return scope;
    }

    @Test void distanceIsTheSumOfPerAxisGapsWithInclusiveEnds() {
        ScopeMonitor.Region region = new ScopeMonitor.Region("minecraft:overworld", new int[] {-2, 60, -2}, new int[] {0, 60, 0});
        assertEquals(0, region.distance(-2, 60, 0));
        assertEquals(0, region.distance(0, 60, -2));
        assertEquals(1, region.distance(-3, 60, 0));
        assertEquals(3, region.distance(1, 61, 1));
        assertEquals(2, region.distance(-4, 60, -1));
    }

    @Test void zeroToOneStopsOnceThenNeverAgain() {
        ScopeMonitor scope = box(new int[] {0, 0, 0}, new int[] {0, 0, 0});
        assertNull(scope.sample("a1", 0, 0));
        assertNull(scope.sample("a1", 0, TICK));
        ScopeMonitor.Stop stop = scope.sample("a1", 1, 2 * TICK);
        assertNotNull(stop);
        assertFalse(stop.missed());
        assertEquals(0, stop.dFrom());
        assertEquals(1, stop.dTo());
        assertNull(scope.sample("a1", 2, 3 * TICK));
        assertNull(scope.sample("a1", 3, 4 * TICK));
    }

    @Test void oneToTwoStopsAndTwoOneZeroNeverDoes() {
        ScopeMonitor scope = box(new int[] {0, 0, 0}, new int[] {4, 0, 0});
        assertNull(scope.sample("out", 1, 0));
        ScopeMonitor.Stop stop = scope.sample("out", 2, TICK);
        assertEquals(1, stop.dFrom());
        assertEquals(2, stop.dTo());
        assertNull(scope.sample("in", 2, 2 * TICK));
        assertNull(scope.sample("in", 2, 3 * TICK));
        assertNull(scope.sample("in", 1, 4 * TICK));
        assertNull(scope.sample("in", 1, 5 * TICK));
        assertNull(scope.sample("in", 0, 6 * TICK));
    }

    @Test void standingOutsideOrAtTheEdgeIsNoTransition() {
        ScopeMonitor scope = box(new int[] {0, 0, 0}, new int[] {4, 0, 0});
        for (int i = 0; i < 40; i++) assertNull(scope.sample("legs:s", 2, i * TICK));
        for (int i = 40; i < 80; i++) assertNull(scope.sample("edge", 0, i * TICK));
    }

    @Test void aGapOverWatchMsStopsAsMissed() {
        ScopeMonitor scope = box(new int[] {0, 0, 0}, new int[] {4, 0, 0});
        assertNull(scope.sample("a1", 0, 0));
        ScopeMonitor.Stop stop = scope.sample("a1", 0, 1_500_000_000L);
        assertTrue(stop.missed());
        assertEquals(1500, stop.gapMs());
        assertNull(scope.sample("a1", 1, 1_550_000_000L));
    }

    @Test void aNewScopeOrAForgottenWatchStartsAFreshBaseline() {
        ScopeMonitor scope = box(new int[] {0, 0, 0}, new int[] {4, 0, 0});
        assertNull(scope.sample("a1", 0, 0));
        scope.set(4, new ScopeMonitor.Region("minecraft:overworld", new int[] {0, 0, 0}, new int[] {0, 0, 0}), 1000);
        assertNull(scope.sample("a1", 3, TICK));
        assertNull(scope.sample("a1", 3, 2 * TICK));
        assertNotNull(scope.sample("a1", 4, 3 * TICK));
        scope.forget();
        assertNull(scope.sample("a1", 5, 60 * TICK));
    }

    @Test void landingSettlesWhenStillOrAfterTwentyTicksAndKeepsTheLargestD() {
        ScopeMonitor.Landing landing = new ScopeMonitor.Landing("a1", "a1", 3, null, 1, 0.0, 0.0);
        assertFalse(landing.settle(0.3, 0.0, 1));
        assertFalse(landing.settle(0.5, 0.0, 2));
        assertTrue(landing.settle(0.505, 0.0, 2));
        assertEquals(2, landing.maxD);
        ScopeMonitor.Landing sliding = new ScopeMonitor.Landing("a1", "a1", 3, null, 1, 0.0, 0.0);
        for (int i = 1; i < 20; i++) assertFalse(sliding.settle(i * 0.1, 0.0, 1));
        assertTrue(sliding.settle(2.0, 0.0, 1));
    }
}
