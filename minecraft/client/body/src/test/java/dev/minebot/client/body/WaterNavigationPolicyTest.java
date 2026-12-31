package dev.minebot.client.body;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import net.minecraft.world.phys.Vec3;
import net.minecraft.core.BlockPos;
import org.junit.jupiter.api.Test;

class WaterNavigationPolicyTest {
    @Test void onlyAnAlreadyWetWalkMayDetourViaABankBehindIt() {
        assertTrue(WaterNavigation.allowBankDetour(true, true, false, true));
        assertFalse(WaterNavigation.allowBankDetour(false, true, false, true));
        assertFalse(WaterNavigation.allowBankDetour(true, false, false, true));
        assertFalse(WaterNavigation.allowBankDetour(true, true, true, true));
        assertFalse(WaterNavigation.allowBankDetour(true, true, true, false));
    }

    @Test void aLongBreakCountersDriftWithoutChangingAim() {
        var drift = new Vec3(0, -.08, .035);
        assertEquals(Vec3.ZERO, WaterNavigation.balanceKeys(Vec3.ZERO, new Vec3(0, -.08, 0), 0));
        assertEquals(new Vec3(0, 0, -1), WaterNavigation.balanceKeys(Vec3.ZERO, drift, 0));
        assertEquals(new Vec3(-1, 0, 0), WaterNavigation.balanceKeys(Vec3.ZERO, drift, 90));
        assertEquals(new Vec3(1, 0, 0), WaterNavigation.balanceKeys(Vec3.ZERO, drift, -90));
        assertEquals(new Vec3(0, 0, 1), WaterNavigation.balanceKeys(Vec3.ZERO, drift, 180));
        assertEquals(new Vec3(-1, 0, -1), WaterNavigation.balanceKeys(Vec3.ZERO, drift, 45));
        assertEquals(Vec3.ZERO, WaterNavigation.balanceKeys(new Vec3(0, 0, .15), drift, 90));
    }

    @Test void waterIsAnOptionAfterTheDryCalculationFailsEvenIfBaritoneThenCancels() {
        assertTrue(WaterNavigation.canLeaveBank(true, false, false));
        assertFalse(WaterNavigation.canLeaveBank(true, false, true));
        assertFalse(WaterNavigation.canLeaveBank(false, false, false));
        assertTrue(WaterNavigation.canLeaveBank(true, true, true));
    }

    @Test void enteringDeepWaterDoesNotHoldSneakAgainstTheBank() {
        assertFalse(WaterNavigation.sinkStroke(true, true, false, .005));
        assertTrue(WaterNavigation.sinkStroke(false, true, false, .005));
        assertFalse(WaterNavigation.sinkStroke(true, false, true, -.6));
        assertTrue(WaterNavigation.sinkStroke(false, false, true, -.6));
        assertFalse(WaterNavigation.sinkStroke(false, false, true, .5));
        assertFalse(WaterNavigation.sinkStroke(false, false, false, -.6));
    }

    @Test void doNotSneakOverTheLipOfAnUnderwaterHole() {
        // The heel still rests on the block north of the water.
        Vec3 feet = new Vec3(568.5, 200, 75.2924);
        BlockPos below = new BlockPos(568, 199, 75);
        assertTrue(WaterNavigation.alignDescent(feet, below, .6, false));
        assertFalse(WaterNavigation.alignDescent(feet, below, .6, true));
        assertFalse(WaterNavigation.alignDescent(new Vec3(568.5, 200, 75.52), below, .6, false));
        assertFalse(WaterNavigation.alignDescent(feet, below.above(), .6, false));
        assertTrue(WaterNavigation.alignDescent(feet, below.east(), .6, false));
    }

    @Test
    void treadingCompensatesForSidewaysMomentumBeforeLeavingAColumn() {
        Vec3 offset = new Vec3(-0.05, 0.5, 0.04);
        assertTrue(WaterNavigation.treadCorrection(offset, Vec3.ZERO).horizontalDistance() < .17);
        Vec3 east = WaterNavigation.treadCorrection(offset, new Vec3(.06, .24, 0));
        assertTrue(east.x < -.17);
        assertEquals(0, east.y);
        assertTrue(WaterNavigation.treadCorrection(new Vec3(.3, 0, 0), new Vec3(.07, -.24, 0))
            .horizontalDistance() < .17);
    }

    @Test
    void lavaAdjacencyIsOnlyARouteCost() {
        assertEquals(0.0, WaterNavigation.lavaEdgePenalty(false), 1e-9);
        assertEquals(200.0, WaterNavigation.lavaEdgePenalty(true), 1e-9);
    }

    @Test
    void everyDiveLegNeedsAnExitAndSpareAirAfterAscent() {
        assertTrue(WaterNavigation.diveFits(80, 39, 120));
        assertFalse(WaterNavigation.diveFits(80, 40, 120));
        assertFalse(WaterNavigation.diveFits(80, 41, 120));
        assertFalse(WaterNavigation.diveFits(0, Double.POSITIVE_INFINITY, 300));
    }

    @Test
    void wayUpSecondsIsMeasuredFromTheRouteCells() {
        assertEquals(0.0, WaterNavigation.wayUpSeconds(0), 1e-9);
        assertEquals(10.0 / (0.09 * 20.0), WaterNavigation.wayUpSeconds(10), 1e-9);
    }
}
