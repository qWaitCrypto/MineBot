package dev.minebot.client.body;

import org.junit.jupiter.api.Test;
import static dev.minebot.client.body.MineBotClientBody.reversedShaft;
import static org.junit.jupiter.api.Assertions.*;

class ShaftDirectionTest {
    @Test void rejectReverseBeforePlanningEvenWhenTheTargetIsWithinWorldBounds() {
        assertTrue(reversedShaft("digUp", 189, 113));
        assertTrue(reversedShaft("digDown", -30, -29));
        assertFalse(reversedShaft("digUp", -30, -29));
        assertFalse(reversedShaft("digDown", 64, -30));
        assertFalse(reversedShaft("digUp", 189, 189));
        assertFalse(reversedShaft("digDown", 189, 189));
        assertFalse(reversedShaft("ascend", 189, 64));
    }
}
