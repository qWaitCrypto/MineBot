package dev.minebot.client.body;

import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

class BlastTimingTest {
    @Test void lateContactCannotBuyFullKnockback() {
        // wood199: 7 fuse ticks, 7 cooldown ticks, then 3 and 3.
        assertEquals(0, MineBotClientBody.knockbackTicks(7, 7));
        assertEquals(0, MineBotClientBody.knockbackTicks(3, 2.7));
        assertEquals(0, MineBotClientBody.knockbackTicks(1, 4));
        assertEquals(2, MineBotClientBody.knockbackTicks(3, .7));
        assertEquals(0, Mobs.pushedBlocks(.4, .4, 0));
        assertEquals(.4, Mobs.pushedBlocks(.4, .4, 1));
        assertEquals(.4 + .4 * .91, Mobs.pushedBlocks(.4, .4, 2), 1e-9);
        assertEquals(1.546, Mobs.pushedBlocks(1, 0, 2), 1e-9);
        assertEquals(Mobs.pushedBlocks(.4, .4), Mobs.pushedBlocks(.4, .4, 100));
    }
}
