package dev.minebot.client.body;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

final class SpatialSenseTest {
    @Test
    void reportsAnUnknownColumnAndBoundsTheScan() {
        int[] reads = {0};
        var result = SpatialSense.scan((x, y, z) -> {
            reads[0]++;
            if (x > 1) return '?';
            if (x == -1 && z == 0) return y == -3 ? 'S' : 'A';
            return y == -1 ? 'S' : 'A';
        });
        var rays = result.getAsJsonArray("rays");
        assertEquals("2:?", rays.get(2).getAsJsonObject().get("blocker").getAsString());
        assertEquals("1:2", rays.get(6).getAsJsonObject().get("drop").getAsString());
        var feetSlice = result.getAsJsonObject("slices").getAsJsonArray("feet");
        assertEquals("AAAAA??", feetSlice.get(3).getAsString());
        assertTrue(reads[0] <= 8 * (8 * 4 + 32) + 4 * 7 * 7, "cell reads: " + reads[0]);
    }

    @Test
    void spansStopAtTheFirstUnobservedColumnAndRetainTheFluidDepth() {
        var scan = SpatialSense.scan((x, y, z) -> {
            if (x == -4) return '?';
            if (x == 1 && y == -5) return 'L';
            if (x == 6 && y == 1) return 'T';
            if (Math.abs(x) > 0 && Math.abs(x) < 6) return y == -21 ? 'S' : 'A';
            return y == -1 ? 'S' : 'A';
        });
        var east = scan.getAsJsonArray("rays").get(2).getAsJsonObject();
        var measured = east.getAsJsonObject("floor_span");
        assertEquals("1:20", east.get("drop").getAsString());
        assertEquals(5, measured.get("width").getAsInt());
        assertEquals(6, measured.get("support_step").getAsInt());
        assertEquals("T", measured.get("head").getAsString());
        assertEquals("lava", measured.get("fluid").getAsString());
        assertEquals(4, measured.get("fluid_below_floor").getAsInt());
        var west = scan.getAsJsonArray("rays").get(6).getAsJsonObject().getAsJsonObject("floor_span");
        assertEquals(3, west.get("observed_width").getAsInt());
        assertTrue(!west.has("support_step") && !west.has("width"));
    }

    @Test
    void aLogIsFootingAndKeepsItsGlyph() {
        var result = SpatialSense.scan((x, y, z) -> {
            if (y == -1) return x == 2 && z == 0 ? 'T' : 'S';
            return x == 0 && z == -1 && y == 0 ? 'T' : 'A';
        });
        var rays = result.getAsJsonArray("rays");
        assertEquals("-", rays.get(2).getAsJsonObject().get("drop").getAsString());
        assertEquals(1, rays.get(0).getAsJsonObject().get("height_change").getAsInt());
        assertEquals("SSSSSTS", result.getAsJsonObject("slices").getAsJsonArray("below").get(3).getAsString());
    }

    @Test
    void measuresWarmedScanCost() {
        SpatialSense.Cells floor = (x, y, z) -> y == -1 ? 'S' : 'A';
        SpatialSense.Cells gaps = (x, y, z) -> y == -1 && Math.max(Math.abs(x), Math.abs(z)) < 8 ? 'S' : 'A';
        for (int i = 0; i < 3_000; i++) SpatialSense.scan(floor);
        printScanCost("flat", floor);
        printScanCost("eight open drops at step 8", gaps);
    }

    private static void printScanCost(String terrain, SpatialSense.Cells cells) {
        long elapsed = 0;
        int scans = 10_000;
        for (int i = 0; i < scans; i++) {
            var result = SpatialSense.scan(cells);
            elapsed += result.get("elapsed_us").getAsLong();
        }
        System.out.printf("SpatialSense (%s): %.4f ms/scan over %,d scans%n", terrain, elapsed / (1000.0 * scans), scans);
    }
}
