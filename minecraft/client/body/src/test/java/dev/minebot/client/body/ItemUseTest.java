package dev.minebot.client.body;

import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

class ItemUseTest {
    @Test void aBiteStillHeldAfterItsTimerCanOutliveTheServerUse() {
        assertFalse(MineBotClientBody.biteOverdue(0, 0));
        assertFalse(MineBotClientBody.biteOverdue(3, 0));
        assertTrue(MineBotClientBody.biteOverdue(4, 0));
        assertTrue(MineBotClientBody.biteOverdue(37, 0));
    }

    @Test void allowTheInventoryReplyToArriveBeforeReleasingFood() {
        assertFalse(MineBotClientBody.biteOverdue(4, 250));
        assertFalse(MineBotClientBody.biteOverdue(7, 251));
        assertTrue(MineBotClientBody.biteOverdue(8, 251));
    }
}
