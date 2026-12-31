package dev.minebot.client.body;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

class SwimWayOutTest {
    @Test void lavaInANarrowDoorwayRequiresACardinalStrokeBeforeTurning() {
        var feet = new net.minecraft.core.BlockPos(-14, 92, 26);
        var walls = java.util.Set.of(feet.west(), feet.east(), feet.south());
        java.util.function.Predicate<net.minecraft.core.BlockPos> fits = p -> !walls.contains(p);
        assertFalse(MineBotClientBody.swimCornerClear(feet, -1, -1, fits));
        assertFalse(MineBotClientBody.swimCornerClear(feet, 1, -1, fits));
        assertTrue(MineBotClientBody.swimCornerClear(feet, 0, -1, fits));
        assertTrue(MineBotClientBody.swimCornerClear(feet.north(), -1, 0, fits));
        assertTrue(MineBotClientBody.swimCornerClear(feet.north(), -1, -1, fits));
    }


    @Test
    void climbOutOfLavaRequiresSupportAtBothEnds() {
        // One-block step from fluid onto a dry bank (or up a waterfall): valid.
        assertTrue(MineBotClientBody.swimStepSupported(1, true, true));
        // Climbing from lava into unsupported mid-air (first step toward a 3-block cliff): rejected.
        assertFalse(MineBotClientBody.swimStepSupported(1, true, false));
        // Climbing from mid-air onto a higher ledge: rejected.
        assertFalse(MineBotClientBody.swimStepSupported(1, false, true));
        assertFalse(MineBotClientBody.swimStepSupported(1, false, false));
    }

    @Test
    void horizontalSwimRequiresSupportWhileDroppingAllowsAir() {
        assertTrue(MineBotClientBody.swimStepSupported(0, true, true));
        assertFalse(MineBotClientBody.swimStepSupported(0, true, false));
        assertFalse(MineBotClientBody.swimStepSupported(0, false, true));
        // Stepping/dropping down into air or fluid is physically reachable.
        assertTrue(MineBotClientBody.swimStepSupported(-1, true, false));
        assertTrue(MineBotClientBody.swimStepSupported(-1, false, true));
    }
}
