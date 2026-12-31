package dev.minebot.client.body;

import net.minecraft.core.BlockPos;
import net.minecraft.world.phys.Vec3;

import org.junit.jupiter.api.Test;

import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

class InstinctPriorityTest {
    @Test void unshieldedEscapeKeepsTheKeysUntilTheGroupNoLongerKills() {
        assertTrue(InstinctPriority.keepGroupDefense("back", 2, true, false));
        assertTrue(InstinctPriority.keepGroupDefense("leave", 2, true, false));
        assertFalse(InstinctPriority.keepGroupDefense("back", 1, true, false));
        assertFalse(InstinctPriority.keepGroupDefense("back", 2, false, false));
        assertFalse(InstinctPriority.keepGroupDefense("back", 2, true, true));
        assertFalse(InstinctPriority.keepGroupDefense("strike", 2, true, false));
    }


    @Test void corneredCounterRequiresAChargedMeleeHitAndNoSafeStep() {
        assertTrue(InstinctPriority.corneredStrike("hold", "melee", 1, 2.24 * 2.24, 3));
        assertFalse(InstinctPriority.corneredStrike("side", "melee", 1, 4, 3));
        assertFalse(InstinctPriority.corneredStrike("hold", "blast", 1, 4, 3));
        assertFalse(InstinctPriority.corneredStrike("hold", "melee", .8f, 4, 3));
        assertFalse(InstinctPriority.corneredStrike("hold", "melee", 1, 10, 3));
    }

    @Test void finishOnlyTheLastBiteTicksWithRoomForDefence() {
        assertTrue(InstinctPriority.finishBite(3, 18, 6));
        assertTrue(InstinctPriority.finishBite(1, 10, 6));
        assertFalse(InstinctPriority.finishBite(3, 9, 6));
        assertFalse(InstinctPriority.finishBite(3, 0, 6));
        assertFalse(InstinctPriority.finishBite(10, 28, 6));
        assertFalse(InstinctPriority.finishBite(-1, 20, 6));
        assertFalse(InstinctPriority.finishBite(2, Double.POSITIVE_INFINITY, 6));
    }

    @Test void aShieldlessLethalThreatKeepsControlAcrossReviewUntilItClears() {
        var avert = InstinctPriority.Kind.AVERT_BLOW;
        assertEquals(120, InstinctPriority.reviewBlow(60, avert));
        assertEquals(180, InstinctPriority.reviewBlow(120, avert));
        assertEquals(180, InstinctPriority.reviewBlow(180, null));
        assertEquals(60, InstinctPriority.reviewBlow(60, InstinctPriority.Kind.LEAVE_LAVA));
    }

    @Test
    void escapeAtTheSameBurningCellYieldsOneDispatchWindow() {
        var start = new BlockPos(129, 73, 180);
        var water = start.south();
        int window = InstinctPriority.CHOOSE_AND_ACT_TICKS;
        assertTrue(InstinctPriority.stalledEscape(window, start, start, true, false, 3));
        assertFalse(InstinctPriority.stalledEscape(window - 1, start, start, true, false, 3));
        assertFalse(InstinctPriority.stalledEscape(window, start, water, true, false, 3));
        assertFalse(InstinctPriority.stalledEscape(window, start, start, false, false, 3));
        assertFalse(InstinctPriority.stalledEscape(window, start, start, true, true, 3));
        assertFalse(InstinctPriority.stalledEscape(window, start, start, true, false, 0));
        assertTrue(InstinctPriority.allowEscapeHandoff(1, start, start, start));
        assertFalse(InstinctPriority.allowEscapeHandoff(1, start, start, water));
        assertFalse(InstinctPriority.allowEscapeHandoff(1, start, water, water));
        assertFalse(InstinctPriority.allowEscapeHandoff(window, start, start, start));
    }

    @Test
    void aPearlNeedsAReachableFloorAndMustBeatTheFallingPlayer() {
        assertFalse(InstinctPriority.pearlCanLandFirst(95, 1.62, .32, .08));
        assertTrue(InstinctPriority.pearlCanLandFirst(70, 1.62, 1.6, .08));
        assertTrue(InstinctPriority.pearlCanLandFirst(24, 1.62, 2.48, .08));
        assertFalse(InstinctPriority.pearlCanLandFirst(3, 1.62, 2.6, .08));
        assertFalse(InstinctPriority.pearlCanLandFirst(0, 1.62, 1, .08));
        assertTrue(InstinctPriority.pearlCanLandFirst(20, 1.62, .55, .08));
    }

    @Test
    void pearlAimMovesAwayFromTheWallAndAccountsForDrift() {
        Vec3 offset = new Vec3(-1.2, -32, -1.2);
        Vec3 still = InstinctPriority.pearlAim(offset, new Vec3(0, -.4, 0), 1.62, .08);
        Vec3 drift = InstinctPriority.pearlAim(offset, new Vec3(0, -.4, .09), 1.62, .08);
        assertTrue(still.x < 0 && still.z < 0 && still.y < -1.4);
        assertEquals(still.x, drift.x, 1e-8);
        assertEquals(still.z - .09, drift.z, 1e-8);
        assertEquals(1.5, drift.length(), 1e-8);
        assertEquals(new Vec3(0, -1, 0), InstinctPriority.pearlAim(
            new Vec3(1, -3, 1), new Vec3(0, -2.6, 0), 1.62, .08));
    }

    @Test
    void cancellingPausedWorkMustLeaveAnActiveBlockToItsOwner() {
        var avert = InstinctPriority.Kind.AVERT_BLOW;
        assertTrue(InstinctPriority.ownsShield(avert, "shield", true));
        assertFalse(InstinctPriority.ownsShield(avert, "shield", false));
        assertFalse(InstinctPriority.ownsShield(avert, "step", true));
        assertFalse(InstinctPriority.ownsShield(null, "shield", true));
    }

    @Test
    void onlyALethalMeasuredFallWithABetterLandingCallsForAirControl() {
        Vec3 motion = new Vec3(-0.092, 0.1, 0.15);
        assertEquals(null, InstinctPriority.airStep(motion, 16, input -> Double.NaN));
        assertEquals(null, InstinctPriority.airStep(motion, 16, input -> 12));
        assertEquals(null, InstinctPriority.airStep(motion, 16, input -> 60));
        assertEquals(null, InstinctPriority.airStep(motion, 16, input -> input == Vec3.ZERO ? 60 : Double.NaN));
        Vec3 better = InstinctPriority.airStep(motion, 16, input ->
            input == Vec3.ZERO ? 60 : input.z > 0.01 ? 0 : 11);
        assertTrue(better.z > 0.01);
        assertEquals(0.0, better.y);
    }

    @Test
    void correctsTowardSupportOnEitherSideAndStopsOnceMotionWouldLand() {
        for (int sign : new int[]{-1, 1}) {
            Vec3 motion = new Vec3(0.1 * sign, 0.13, 0.0);
            var floor = (java.util.function.ToDoubleFunction<Vec3>) press -> {
                double x = 0.2 * sign, speed = motion.x;
                for (int i = 0; i < 9; ++i) {
                    x += speed + press.x;
                    speed = (speed + press.x) * 0.91;
                }
                return Math.abs(x) < 0.8 ? 0 : 60;
            };
            Vec3 step = InstinctPriority.airStep(motion, 16, floor);
            assertTrue(step.x * sign < 0);
            assertEquals(0, floor.applyAsDouble(step));
            assertEquals(null, InstinctPriority.airStep(motion, 16, input -> 0));
        }
    }

    @Test
    void horizontalDriftUsesThePlayerCutoffEvenOnADiagonal() {
        assertTrue(Hazards.sliding(new Vec3(.00539169, -.0784, 0)));
        assertTrue(Hazards.sliding(new Vec3(.0025, 0, -.0025)));
        assertTrue(Hazards.sliding(new Vec3(0, 0, -.003)));
        assertFalse(Hazards.sliding(new Vec3(.002, -.0784, -.002)));
    }

    @Test
    void touchWithResidualMotionIsNotRestAndTheCorrectionCanBeAcrossTheBridgeOnly() {
        assertTrue(Hazards.sliding(new Vec3(-.034, -.0784, -.065)));
        assertFalse(Hazards.sliding(new Vec3(0, -.0784, 0)));
        Vec3 motion = new Vec3(-.15, .1, -.15);
        for (boolean alongZ : new boolean[]{true, false}) {
            Vec3 step = InstinctPriority.airStep(motion, 16,
                press -> (alongZ ? press.x : press.z) > .018 ? 0 : 60);
            assertEquals(0.0, Math.abs(alongZ ? step.z : step.x));
            assertTrue((alongZ ? step.x : step.z) > .018);
        }
    }

    @Test
    void aNarrowExitNeedsEveryStepUnderTheFeetIncludingTheFirst() {
        BlockPos from = new BlockPos(10, 98, -2), turn = from.east(), out = turn.south();
        assertTrue(InstinctPriority.levelFooting(java.util.Map.of(out, turn, turn, from), from, out));
        assertFalse(InstinctPriority.levelFooting(java.util.Map.of(out, from), from, out));
        assertFalse(InstinctPriority.levelFooting(java.util.Map.of(turn.east(), from), from, turn.east()));
        assertFalse(InstinctPriority.levelFooting(java.util.Map.of(out, turn, turn, from.below()), from, out));
        assertFalse(InstinctPriority.levelFooting(java.util.Map.of(turn.above(), turn, turn, from), from, turn.above()));
    }

    @Test
    void aHeldShaftCannotVetoOrExtendTheActiveMoversEdits() {
        BlockPos feet = new BlockPos(10, 98, -2);
        BlockPos head = feet.above();
        for (var kind : InstinctPriority.Kind.values()) {
            boolean rises = kind == InstinctPriority.Kind.LEAVE_HURT || kind == InstinctPriority.Kind.LEAVE_LAVA;
            boolean digs = kind == InstinctPriority.Kind.DIG_OUT || kind == InstinctPriority.Kind.SURFACE;
            assertEquals(rises, InstinctPriority.ownsEdit(kind, feet, false, head, feet));
            assertEquals(digs, InstinctPriority.ownsEdit(kind, head, true, head, feet));
            assertFalse(InstinctPriority.ownsEdit(kind, feet.below(), true, head, feet));
            assertFalse(InstinctPriority.ownsEdit(kind, head, false, head, feet));
            assertFalse(InstinctPriority.ownsEdit(kind, feet, true, head, feet));
            assertFalse(InstinctPriority.ownsEdit(kind, feet, false, null, null));
        }
    }

    @Test
    void aDeflectionInsideReachCanShareAnEscapeButNeverWaitsOrDropsCoverForAnotherShot() {
        for (var kind : InstinctPriority.Kind.values()) {
            boolean available = kind == InstinctPriority.Kind.AVERT_BLOW || kind == InstinctPriority.Kind.LEAVE_HURT;
            assertEquals(available, InstinctPriority.canDeflect(kind, 9.0, 3.0, false));
            assertFalse(InstinctPriority.canDeflect(kind, 9.01, 3.0, false));
            assertFalse(InstinctPriority.canDeflect(kind, 4.0, 3.0, true));
        }
    }

    @Test
    void surfaceOutranksAvertBlowAndLeaveHurt() {
        var order = InstinctPriority.ORDER;
        assertTrue(order.indexOf(InstinctPriority.Kind.CUSHION) < order.indexOf(InstinctPriority.Kind.SURFACE));
        assertTrue(order.indexOf(InstinctPriority.Kind.DIG_OUT) < order.indexOf(InstinctPriority.Kind.SURFACE));
        assertTrue(order.indexOf(InstinctPriority.Kind.LEAVE_LAVA) < order.indexOf(InstinctPriority.Kind.SURFACE));
        assertTrue(order.indexOf(InstinctPriority.Kind.SURFACE) < order.indexOf(InstinctPriority.Kind.AVERT_BLOW));
        assertTrue(order.indexOf(InstinctPriority.Kind.AVERT_BLOW) < order.indexOf(InstinctPriority.Kind.LEAVE_HURT));
    }

    @Test
    void suppressedAvertBlowDoesNotMaskSurfaceOrLeaveHurt() {
        var selected = InstinctPriority.select(
            List.of(InstinctPriority.Kind.AVERT_BLOW, InstinctPriority.Kind.SURFACE),
            "engageEntity",
            false,
            true
        );
        assertEquals(InstinctPriority.Kind.SURFACE, selected);

        var nonLethal = InstinctPriority.select(
            List.of(InstinctPriority.Kind.AVERT_BLOW, InstinctPriority.Kind.LEAVE_HURT),
            "engageEntity",
            false,
            true
        );
        assertEquals(InstinctPriority.Kind.LEAVE_HURT, nonLethal);
    }

    @Test
    void aFightCanTakeOverAnEarlierBlockButCannotCutShortALanding() {
        var block = InstinctPriority.Kind.AVERT_BLOW;
        assertTrue(InstinctPriority.handToFight(block, "engageEntity", "fight", true, false));
        assertFalse(InstinctPriority.handToFight(block, "engageEntity", "fight", false, false));
        assertFalse(InstinctPriority.handToFight(block, "engageEntity", "fight", true, true));
        assertFalse(InstinctPriority.handToFight(block, "engageEntity", "stand", true, false));
        assertFalse(InstinctPriority.handToFight(block, "rangedAttack", "fight", true, false));
        assertFalse(InstinctPriority.handToFight(block, null, "fight", true, false));
        assertFalse(InstinctPriority.handToFight(InstinctPriority.Kind.SURFACE, "engageEntity", "fight", true, false));
    }

    @Test
    void activeAvertBlowYieldsToHigherPriorityLethalInstincts() {
        assertTrue(InstinctPriority.shouldPreempt(InstinctPriority.Kind.AVERT_BLOW, InstinctPriority.Kind.SURFACE));
        assertTrue(InstinctPriority.shouldPreempt(InstinctPriority.Kind.AVERT_BLOW, InstinctPriority.Kind.LEAVE_LAVA));
        assertTrue(InstinctPriority.shouldPreempt(InstinctPriority.Kind.AVERT_BLOW, InstinctPriority.Kind.DIG_OUT));
        assertTrue(InstinctPriority.shouldPreempt(InstinctPriority.Kind.AVERT_BLOW, InstinctPriority.Kind.CUSHION));
        assertFalse(InstinctPriority.shouldPreempt(InstinctPriority.Kind.SURFACE, InstinctPriority.Kind.AVERT_BLOW));
        assertFalse(InstinctPriority.shouldPreempt(InstinctPriority.Kind.AVERT_BLOW, InstinctPriority.Kind.LEAVE_HURT));
    }

    @Test
    void avertBlowBudgetUsesSharedChooseAndActLatencyAndSelectIsLazy() {
        assertEquals(30, InstinctPriority.CHOOSE_AND_ACT_TICKS);
        assertEquals(2 * InstinctPriority.CHOOSE_AND_ACT_TICKS, InstinctPriority.Kind.AVERT_BLOW.budgetTicks);

        var visited = new java.util.ArrayList<InstinctPriority.Kind>();
        var selected = InstinctPriority.select(kind -> {
            visited.add(kind);
            return kind == InstinctPriority.Kind.SURFACE;
        }, "engageEntity", false, true);

        assertEquals(InstinctPriority.Kind.SURFACE, selected);
        assertEquals(List.of(
            InstinctPriority.Kind.CUSHION,
            InstinctPriority.Kind.DIG_OUT,
            InstinctPriority.Kind.LEAVE_LAVA,
            InstinctPriority.Kind.SURFACE
        ), visited);
        assertFalse(visited.contains(InstinctPriority.Kind.AVERT_BLOW));
        assertFalse(visited.contains(InstinctPriority.Kind.LEAVE_HURT));
    }
}
