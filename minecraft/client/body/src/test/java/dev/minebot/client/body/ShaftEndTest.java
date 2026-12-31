package dev.minebot.client.body;

import net.minecraft.core.BlockPos;
import org.junit.jupiter.api.Test;
import static dev.minebot.client.body.MineBotClientBody.shaftEnd;
import static org.junit.jupiter.api.Assertions.assertEquals;

class ShaftEndTest {
    @Test void aDistantLakeIsOutsideThisLeg() {
        var start = new BlockPos(123, 181, 138);
        assertEquals(new BlockPos(123, 161, 138), shaftEnd(start, 63, 20));
        assertEquals(new BlockPos(123, 169, 138), shaftEnd(start, 169, 20));
        assertEquals(new BlockPos(123, 63, 138), shaftEnd(start.atY(83), 63, 20));
        assertEquals(new BlockPos(123, -18, 138), shaftEnd(start.atY(2), -59, 20));
    }
}
