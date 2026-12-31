package dev.minebot.client.body;

import net.minecraft.world.phys.AABB;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

class MobsTest {
    @Test
    void aPerchedWingStillContactsTheBodyOnTheApproachButNotAtTheFrontOfTheHead() {
        // Wing centred 4.5 blocks out, two blocks above the dragon at y 63.
        AABB wing = Mobs.wingContact(new AABB(2.5, 65, -2, 6.5, 67, 2), .6, 1.8);
        assertTrue(wing.contains(0, 60, 0));
        assertTrue(wing.contains(10.7, 62, 3));
        assertFalse(wing.contains(0, 59, 0));
        assertFalse(wing.contains(0, 62, -7));
        assertFalse(wing.contains(11, 62, 0));
    }

    @Test
    void riderTravelsAtTheCarriersPaceIncludingItsChargeAndObservedMotion() {
        // The mount and both riders cover the same ground.
        assertEquals(5.60, Mobs.groundPace(.09, 4.0, 0), .02);
        assertEquals(7.28, Mobs.groundPace(.09, 4.0, 7.28), .01);
        assertEquals(2.28, Mobs.groundPace(.23, 1.0, 0), .01);
    }
}
