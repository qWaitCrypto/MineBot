package dev.minebot.client.body;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;

class GroundAroundTest {
    private static int[] grass(int height) {
        int[] heights = new int[25];
        java.util.Arrays.fill(heights, height);
        return heights;
    }

    @Test
    void theBodysOwnShaftDoesNotMoveTheGround() {
        int[] heights = grass(72);
        heights[12] = 57; // the column under the Body, emptied by its shaft
        assertEquals(72, MineBotClientBody.median(heights));
    }

    @Test
    void oneTreeOrOnePitDoesNotMoveTheGround() {
        int[] heights = grass(64);
        heights[3] = 70; // a trunk
        heights[20] = 58; // a pit
        assertEquals(64, MineBotClientBody.median(heights));
    }

    @Test
    void aWideHoleIsWhereTheGroundIs() {
        int[] heights = grass(64);
        for (int i : new int[] {6, 7, 8, 11, 12, 13, 16, 17, 18}) heights[i] = 50; // a 3x3 dug pit
        assertEquals(64, MineBotClientBody.median(heights));
    }
}
