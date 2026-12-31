package dev.minebot.client.body;

import com.google.gson.JsonObject;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

class MeleeOrderTest {
    @Test void omittedAndSkillDefaultBothRetainTheOldFightAndStandingSweep() {
        var params = new JsonObject();
        var legacy = MeleeOrder.from(params);
        params.addProperty("melee_order", "creeper_last");
        assertEquals(legacy, MeleeOrder.from(params));
        assertTrue(legacy.prefersShooter());
        assertFalse(legacy.standingSweepIncludes(true));
        assertTrue(legacy.standingSweepIncludes(false));
        assertTrue(legacy.rank(0, true, 10) > legacy.rank(10, false, 10));
        assertTrue(legacy.rank(1, true, 10) < legacy.rank(2, true, 10));
        assertTrue(legacy.strikesSelfDestructorInReach());
        assertEquals(MeleeOrder.CREEPER_LAST, MeleeOrder.from(null));
    }

    @Test void nearestIncludesEveryKindByDistanceWithoutTheShooterPass() {
        var params = new JsonObject();
        params.addProperty("melee_order", "nearest");
        var order = MeleeOrder.from(params);
        assertTrue(order.standingSweepIncludes(true));
        assertFalse(order.prefersShooter());
        assertTrue(order.rank(1, true, 10) < order.rank(2, false, 10));
        assertFalse(order.strikesSelfDestructorInReach());
    }
}
