package dev.minebot.client.body;

import net.minecraft.world.phys.AABB;
import org.junit.jupiter.api.Test;

import java.util.List;

import static org.junit.jupiter.api.Assertions.*;

class DiscardedDropsTest {
    @Test
    void pickingUpIsPricedOnceAndDoesNotBlockTheOnlyExit() {
        AABB drop = new AABB(.375, 64, .375, .625, 64.25, .625);
        var cost = DiscardedDrops.walkingCost(List.of(drop, drop), null);
        assertEquals(6, cost.extraTicks(1, 64, -1, 10));
        assertEquals(0, cost.extraTicks(2, 64, 0, 10));
        assertEquals(0, cost.extraTicks(0, 65, 0, 10));
        assertEquals(0, cost.extraTicks(0, 61, 0, 10));
        assertNull(DiscardedDrops.walkingCost(List.of(), null));
    }

    @Test
    void shortDetourBeatsPickupButDangerAndLongDetoursStillCostMore() {
        var cost = DiscardedDrops.walkingCost(List.of(new AABB(.3, 64, .3, .6, 64.25, .6)),
            (x, y, z, ticks) -> x == 2 ? ticks : 0);
        double through = cost.extraTicks(0, 64, 0, 20);
        assertTrue(4 < through && through < 12);
        assertEquals(20, cost.extraTicks(2, 64, 0, 20));
        assertEquals(26, DiscardedDrops.walkingCost(List.of(new AABB(2, 64, 0, 2.2, 64.25, .25)),
            cost).extraTicks(2, 64, 0, 20));
    }
}
