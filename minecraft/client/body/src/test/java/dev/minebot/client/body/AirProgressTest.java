package dev.minebot.client.body;

import dev.minebot.client.body.SurfaceSwimProgress.Cell;
import dev.minebot.client.body.SurfaceSwimProgress.Space;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.*;

class AirProgressTest {
    private final Cell eye = new Cell(0, 2, 0);
    private final Space tunnel = new Space() {
        public boolean water(int x, int y, int z) { return z == 0 && Math.abs(x) <= 1 && (y == 1 || y == 2); }
        public boolean breathable(int x, int y, int z) { return z == 0 && Math.abs(x) == 1 && y == 3; }
    };

    @Test void stuckDespiteOxygenWrapChoosesAnotherFirstStepThenReportsFailure() {
        var progress = new AirProgress();
        var first = progress.sample(tunnel, eye, 0, 0, 0, 0, true, -17, 300, false);
        assertEquals(new Cell(1, 2, 0), first.next());
        var same = progress.sample(tunnel, eye, 39, .1, 0, 0, true, -3, 300, false);
        assertEquals(first.next(), same.next());
        assertEquals("depleted", same.trend());
        assertNull(same.lastBreath());
        var other = progress.sample(tunnel, eye, 40, .1, 0, 0, true, 0, 300, false);
        assertEquals(new Cell(-1, 2, 0), other.next());
        assertEquals(40, other.replannedAt());
        var stuck = progress.sample(tunnel, eye, 80, .1, 0, 0, true, -2, 300, false);
        assertNull(stuck.next());
        assertEquals("no_way_to_air", stuck.state());
        assertEquals(-1, stuck.remaining());
        assertNull(progress.sample(tunnel, eye, 81, .1, 0, 0, true, -3, 300, false).next());
    }

    @Test void distanceOrMotionOrActualDigResetsTheWindowAndOnlyDryEyesProveRefill() {
        var progress = new AirProgress();
        progress.sample(tunnel, eye, 0, 0, 0, 0, true, -4, 300, false);
        assertNull(progress.sample(tunnel, eye, 40, 0, -.31, 0, true, 0, 300, false).replannedAt());
        assertNull(progress.sample(tunnel, new Cell(1, 2, 0), 80, .1, -.31, 0, true, -2, 300, false).replannedAt());
        assertEquals("opening", progress.sample(tunnel, eye, 120, .1, -.31, 0, true, -5, 300, true).state());
        var out = progress.sample(tunnel, new Cell(1, 3, 0), 121, 1, 1, 0, false, 4, 300, false);
        assertEquals("refilling", out.state());
        assertEquals(121, out.lastBreath());
        assertEquals(121, progress.sample(tunnel, eye, 122, 1, 0, 0, true, 3, 300, false).lastBreath());
    }

    @Test void aLowerPassageIsNotAStall() {
        var space = new Space() {
            public boolean water(int x, int y, int z) {
                return z == 0 && x >= 0 && x <= 2 && y >= 0 && (y < 2 || y == 2 && x != 1);
            }
            public boolean breathable(int x, int y, int z) { return x == 2 && z == 0 && y == 3; }
        };
        var progress = new AirProgress();
        var down = progress.sample(space, eye, 0, 0, 1, 0, true, 12, 300, false);
        assertEquals("descending", down.state());
        assertEquals(new Cell(0, 1, 0), down.next());
        var across = progress.sample(space, down.next(), 40, 0, 0, 0, true, -1, 300, false);
        assertEquals(new Cell(1, 1, 0), across.next());
        assertTrue(across.remaining() < down.remaining());
        assertNull(across.replannedAt());
    }

    @Test void sameWaterDepthDoesNotImplyTheSameTimeToAir() {
        assertEquals(2, AirProgress.distanceAt(tunnel, eye));
        assertEquals(1, AirProgress.distanceAt(tunnel, new Cell(1, 2, 0)));
        assertEquals(0, AirProgress.distanceAt(tunnel, new Cell(1, 3, 0)));
        assertEquals(-1, AirProgress.distanceAt(tunnel, new Cell(2, 2, 0)));
    }
}
