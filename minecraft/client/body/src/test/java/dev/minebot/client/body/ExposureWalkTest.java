package dev.minebot.client.body;

import net.minecraft.core.BlockPos;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.*;

class ExposureWalkTest {
    @Test void aKnockOverAnEdgeDuringTheJumpIsDifferentFromACliffOrALaterThreat() {
        var at = new BlockPos(147, 181, 104);
        var edge = new BlockPos(149, 181, 103);
        var push = new Exposure.Source("drop", "fall", "drop", 0, 20, 20, "push", edge, "spider melee");
        var later = new Exposure.Source("drop", "fall", "drop", 1.09, 20, 20, "push", edge, "spider melee");
        var step = new Exposure.Source("drop", "fall", "drop", 0, 20, 20, "step", edge, "one step");
        assertTrue(new Exposure.Cell(at, java.util.List.of(step, push), .6).pushOverDrop());
        assertFalse(new Exposure.Cell(at, java.util.List.of(step, later), .6).pushOverDrop());
        assertFalse(new Exposure.Cell(at, java.util.List.of(), .6).pushOverDrop());
    }

    private static final long HERE = BlockPos.asLong(0, 70, 0);

    private static Exposure.Footprint opening(double width, int left, int right) {
        return new Exposure.Footprint(width, 3,
            p -> BlockPos.getZ(p) != 1 || BlockPos.getX(p) >= left && BlockPos.getX(p) <= right,
            p -> BlockPos.getY(p) == 70);
    }

    @Test void aWideWalkerCannotFollowTheCentreLineThroughANarrowGap() {
        // A 2.08-wide mover was walked through the same columns as a 0.6-wide one.
        long next = BlockPos.offset(HERE, 0, 0, 1);
        assertEquals(next, Exposure.stepTo(opening(.6, 0, 0), HERE, 0, 1, 2));
        assertEquals(Long.MIN_VALUE, Exposure.stepTo(opening(2.08, 0, 0), HERE, 0, 1, 2));
        assertEquals(Long.MIN_VALUE, Exposure.stepTo(opening(2.08, -1, 0), HERE, 0, 1, 2));
        assertEquals(next, Exposure.stepTo(opening(2.08, -1, 1), HERE, 0, 1, 2));
        for (double width : new double[]{1.04, 1.4}) {
            assertEquals(Long.MIN_VALUE, Exposure.stepTo(opening(width, 0, 0), HERE, 0, 1, 2));
            assertEquals(next, Exposure.stepTo(opening(width, -1, 0), HERE, 0, 1, 2));
            assertEquals(next, Exposure.stepTo(opening(width, 0, 1), HERE, 0, 1, 2));
        }
    }

    @Test void aTurnOrAChangeOfHeightStillNeedsRoomForTheSameBody() {
        var staggered = new Exposure.Footprint(1.4, 2,
            p -> BlockPos.getY(p) == 70 ? BlockPos.getX(p) <= 0 : BlockPos.getX(p) >= 0,
            p -> true);
        assertFalse(staggered.open(HERE));
        var corner = new Exposure.Footprint(2.08, 3,
            p -> p != BlockPos.asLong(1, 72, -1), p -> true);
        assertFalse(corner.open(HERE));
        assertFalse(corner.open(BlockPos.offset(HERE, 0, 1, 0)));
        assertTrue(corner.open(BlockPos.offset(HERE, 0, 3, 0)));
    }

    @Test void anEdgeCanCarryTheWalkerOverAHoleAndUpAStep() {
        var floor = new Exposure.Footprint(2.08, 3, p -> true,
            p -> BlockPos.getY(p) == 70 && BlockPos.getZ(p) <= 0 || BlockPos.getY(p) == 68);
        assertEquals(BlockPos.asLong(0, 70, 1), Exposure.stepTo(floor, HERE, 0, 1, 3));
        assertEquals(BlockPos.asLong(0, 68, 2), Exposure.stepTo(floor, BlockPos.asLong(0, 70, 1), 0, 1, 3));
        var ledge = new Exposure.Footprint(2.08, 3,
            p -> BlockPos.getY(p) > 70 || BlockPos.getZ(p) < 2,
            p -> BlockPos.getY(p) == (BlockPos.getZ(p) < 2 ? 70 : 71));
        assertEquals(BlockPos.asLong(0, 71, 1), Exposure.stepTo(ledge, HERE, 0, 1, 3));
    }

    @Test void laterBlastCannotBorrowAnEarlierHitTime() {
        var strikes = new it.unimi.dsi.fastutil.longs.Long2ObjectOpenHashMap<float[]>();
        Exposure.strikeNote(strikes, HERE, 2.61f, 38.18f);
        Exposure.strikeNote(strikes, HERE, .95f, 28.6f);
        Exposure.strikeNote(strikes, HERE, .3f, 3);
        var table = new Exposure.Table(0, java.util.List.of(), 0, 0, strikes);
        var cell = BlockPos.of(HERE);
        assertEquals(0, table.strikeAt(cell, .2)[1]);
        assertEquals(3, table.strikeAt(cell, .5)[1]);
        assertEquals(28.6f, table.strikeAt(cell, 1.5)[1]);
        assertArrayEquals(new float[]{.3f, 38.18f}, table.strikeAt(cell));
    }

    @Test void compactStrikeTableMatchesAllArrivalsRegardlessOfInsertionOrder() {
        var random = new java.util.Random(117);
        for (int trial = 0; trial < 80; trial++) {
            var strikes = new it.unimi.dsi.fastutil.longs.Long2ObjectOpenHashMap<float[]>();
            var cell = BlockPos.of(HERE);
            var hits = new float[41];
            for (int i = 0; i < 100; i++) {
                int when = random.nextInt(hits.length);
                int damage = random.nextInt(43) + 1;
                Exposure.strikeNote(strikes, HERE, when / 4f, damage);
                hits[when] = Math.max(hits[when], damage);
            }
            var table = new Exposure.Table(0, java.util.List.of(), 0, 0, strikes);
            float first = Float.POSITIVE_INFINITY, worst = 0;
            for (int i = 0; i < hits.length; i++) {
                if (hits[i] > 0) first = Math.min(first, i / 4f);
                worst = Math.max(worst, hits[i]);
                assertArrayEquals(new float[]{first, worst}, table.strikeAt(cell, i / 4f));
            }
        }
    }
}
