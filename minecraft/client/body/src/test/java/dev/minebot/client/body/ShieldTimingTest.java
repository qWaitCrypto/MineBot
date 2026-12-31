package dev.minebot.client.body;

import java.util.List;
import net.minecraft.world.phys.Vec3;
import net.minecraft.core.BlockPos;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

class ShieldTimingTest {
    @Test void idleRaiseSurvivesTransientLossOfSightButNotAnActionOrAnIncomingShot() {
        assertTrue(ShieldTiming.finishRaise(true, false, 2, 5));
        assertTrue(ShieldTiming.finishRaise(true, false, 5, 5));
        assertFalse(ShieldTiming.finishRaise(true, false, 6, 5));
        assertFalse(ShieldTiming.finishRaise(false, false, 2, 5));
        assertFalse(ShieldTiming.finishRaise(true, true, 2, 5));
    }

    @Test void closingCanStrafeOrBackUpWithoutTurningTheShieldOrCrossingUnsafeGround() {
        Vec3 front = new Vec3(0, 0, 1);
        Vec3 east = new Vec3(1, 0, 0);
        var side = ShieldTiming.close(front, east, way -> true);
        assertEquals(0, side.forward());
        assertEquals(1, side.left());
        var back = ShieldTiming.close(front, front.reverse(), way -> true);
        assertEquals(-1, back.forward());
        assertEquals(0, back.left());
        var diagonal = ShieldTiming.close(front, east, way -> way.z < 0);
        assertEquals(-1, diagonal.forward());
        assertEquals(1, diagonal.left());
        assertNull(ShieldTiming.close(front, east, way -> way.x <= 0));
    }

    @Test void topFaceContactsDoNotProveAProtectedSide() {
        assertTrue(ShieldTiming.uncertainBearing(new Vec3(.12, 2.19, .29), .6));
        assertTrue(ShieldTiming.uncertainBearing(new Vec3(0, 2, 0), .6));
        assertFalse(ShieldTiming.uncertainBearing(new Vec3(-.45, 1, .01), .6));
    }

    @Test void aStationaryStrikeNeedsActualReachVisibilityAndCooldown() {
        assertFalse(ShieldTiming.stationaryStrike(true, 3.1, 3, true, 0));
        assertFalse(ShieldTiming.stationaryStrike(false, 2, 3, true, 0));
        assertFalse(ShieldTiming.stationaryStrike(true, 2, 3, false, 0));
        assertFalse(ShieldTiming.stationaryStrike(true, 2, 3, true, 8));
        assertTrue(ShieldTiming.stationaryStrike(true, 3, 3, true, 0));
    }

    private static boolean preBlock(String shot, double range, int delay) {
        return ShieldTiming.needsEarlyBlock(shot, new Vec3(0, 1.6, range), Hazards.body(Vec3.ZERO), delay);
    }

    @Test void preBlockOnlyWhenWaitingForLaunchWouldCostTheBlock() {
        for (String shot : List.of("arrow", "trident")) {
            assertTrue(preBlock(shot, 11.2, 5));
            assertFalse(preBlock(shot, 12, 5));
            assertFalse(preBlock(shot, 8, 2));
            assertFalse(preBlock(shot, 1, 0));
        }
        assertTrue(preBlock("small_fireball", 3, 5));
        assertFalse(preBlock("small_fireball", 6, 5));
        assertTrue(preBlock("fireball", 7, 5));
        assertFalse(preBlock("fireball", 10, 5));
        assertTrue(preBlock("breeze_wind_charge", 4, 5));
        assertFalse(preBlock("breeze_wind_charge", 6, 5));
        for (String shot : List.of("shulker_bullet", "beam", "splash_potion", "dragon_fireball"))
            assertFalse(preBlock(shot, 2, 5));
    }

    @Test void keepAnExistingBlockAtContactUntilRetreatMotionBegins() {
        var enemy = new Vec3(0, 0, 1.24);
        var away = enemy.reverse();
        assertTrue(ShieldTiming.intercept(1.24, 2.09, 3.96, 5, away, enemy, Vec3.ZERO, true));
        assertTrue(ShieldTiming.intercept(1.24, 2.09, 3.96, 5, away, enemy, enemy.scale(.1), true));
        assertFalse(ShieldTiming.intercept(1.24, 2.09, 3.96, 5, away, enemy, away.scale(.2), true));
        assertFalse(ShieldTiming.intercept(1.24, 2.09, 3.96, 5, away, enemy, Vec3.ZERO, false));
        assertFalse(ShieldTiming.intercept(4.8, 2.09, 3.96, 5, away, enemy, Vec3.ZERO, true));
        assertFalse(ShieldTiming.intercept(1.24, 2.09, 3.96, 5, new Vec3(1,0,0), enemy, Vec3.ZERO, true));
    }

    @Test void aGroundStepCanMeetAStrikerBeforeArriving() {
        // fort57: westbound four-cell step, eastbound wither skeleton.
        Vec3 west = new Vec3(-4, 0, 0);
        Vec3 attacker = new Vec3(-4, 0, 1);
        Vec3 velocity = new Vec3(-0.27, 0, 0);
        assertTrue(ShieldTiming.intercept(attacker.length(), 2.09, 3.96, 5, west, attacker, velocity, false));
        assertFalse(ShieldTiming.intercept(9.6, 2.09, 3.96, 5, west, attacker, velocity, false));
        assertFalse(ShieldTiming.intercept(2, 2.09, 3.96, 5, west.reverse(), attacker, velocity.reverse(), false));
    }

    @Test void continuingEscapeEarnsAdditionalTimeByMakingProgress() {
        var progress = new NavigationProgress();
        progress.observePosition(87.30, 63, 278.30, 0);
        progress.observePosition(87.32, 63, 278.30, 1300);
        assertFalse(MineBotClientBody.stalledEscape(progress, 1399, 28));
        assertTrue(MineBotClientBody.stalledEscape(progress, 1400, 28));
        assertFalse(MineBotClientBody.stalledEscape(progress, 4200, 0));
        progress.observePosition(88.30, 63, 278.30, 1400);
        progress.hold("dodge", 1600);
        progress.resume(3000);
        assertFalse(MineBotClientBody.stalledEscape(progress, 4199, 28));
        assertTrue(MineBotClientBody.stalledEscape(progress, 4200, 28));
    }

    @Test void sweepOnlyHitsBystandersStrictlyInsidePlayerRadius() {
        assertTrue(MineBotClientBody.inSweep(8.99, false, false));
        assertFalse(MineBotClientBody.inSweep(9.0, false, false));
        assertFalse(MineBotClientBody.inSweep(2, true, false));
        assertFalse(MineBotClientBody.inSweep(2, false, true));
    }

    @Test void aFailedStandSearchDoesNotSurviveClimbingAStair() {
        BlockPos start = new BlockPos(92, 62, 280);
        Vec3 target = new Vec3(87.3, 63.16, 280.46);
        var miss = new MineBotClientBody.ReachMiss(start, target);
        assertTrue(miss.applies(start, target.add(0, -.16, 0)));
        assertFalse(miss.applies(start.west().above(), target));
        assertFalse(miss.applies(start, target.add(0, 0, 2)));
    }

    @Test void walkIntoContactAccountsForOurVelocityButDoesNotBrakeAnEscape() {
        Vec3 ahead = new Vec3(0, 0, 1);
        assertFalse(ShieldTiming.intercept(4, 2, 3, 5, ahead, ahead, Vec3.ZERO, false));
        assertTrue(ShieldTiming.intercept(4, 2, 3, 5, ahead, ahead, ahead.scale(.25), false));
        assertFalse(ShieldTiming.intercept(2, 2, 3, 5, ahead.reverse(), ahead, Vec3.ZERO, false));
        assertTrue(ShieldTiming.intercept(2, 2, 3, 5, Vec3.ZERO, ahead, Vec3.ZERO, false));
    }

    @Test void contactThreatIsNeitherAChasingWalkerNorHarmless() {
        assertEquals(-1, ShieldTiming.spacing(1, 0, 2, 0, 4), 1e-6);
        assertEquals(1, ShieldTiming.spacing(9, 0, 2, 0, 4), 1e-6);
        assertEquals(1, ShieldTiming.spacing(0, 3, 2, 0, 4), 1e-6);
        assertEquals(-0.5, ShieldTiming.spacing(4, 3, 0, 1.5, 1), 1e-6);
    }

    @Test void aWedgeCanBeCoveredEvenWhenThereIsAThirdMobBehind() {
        var south = new Vec3(0, 0, 1);
        var east = new Vec3(.8660254, 0, -.5);
        var west = new Vec3(-.8660254, 0, -.5);
        var ways = List.of(south, east, west);
        assertNull(ShieldTiming.commonFacing(ways, 0));
        var guard = ShieldTiming.faces(ways).stream()
            .filter(v -> v.dot(east) > 0 && v.dot(west) > 0).findFirst().orElseThrow();
        assertTrue(ShieldTiming.stillCovers(ways, guard, 180));
        assertFalse(ShieldTiming.stillCovers(ways, guard, 135));
        assertFalse(ShieldTiming.stillCovers(ways, guard, 0));
        assertEquals(1, ShieldTiming.faces(List.of(east, west)).size());
        assertEquals(2, ShieldTiming.faces(List.of(south, south.scale(-1))).size());
    }

    @Test void startBetweenOrdersWhileThereIsTimeToBlock() {
        assertTrue(ShieldTiming.closing(3.5, 2.6, 3, 5));
        assertFalse(ShieldTiming.closing(3.6, 2.6, 3, 5));
        assertTrue(ShieldTiming.closing(1, 2.6, Double.POSITIVE_INFINITY, 5));
        assertFalse(ShieldTiming.closing(6, 2.6, Double.POSITIVE_INFINITY, 5));
        assertFalse(ShieldTiming.closing(1, 0, 10, 5));
    }

    @Test void contactCanStillBeCoveredWithoutASecondUseDelay() {
        assertTrue(ShieldTiming.inTime(0, 5, 5));
        assertTrue(ShieldTiming.inTime(0, 5, 30));
        assertFalse(ShieldTiming.inTime(0, 5, 4));
        assertFalse(ShieldTiming.inTime(2, 5, 3));
        assertTrue(ShieldTiming.inTime(2.1, 5, 3));
    }

    @Test void aSingleBlockCanFaceBothEdgesOfTheCrossfire() {
        for (int bearing = 0; bearing < 360; bearing += 7) {
            for (int span = 1; span < 180; span += 3) {
                Vec3 a = Vec3.directionFromRotation(0, bearing);
                Vec3 b = Vec3.directionFromRotation(0, bearing + span);
                Vec3 guard = ShieldTiming.commonFacing(List.of(a, b, b, b), 0);
                assertNotNull(guard);
                assertEquals(Math.cos(Math.toRadians(span / 2.0)), guard.dot(a), .001);
                assertEquals(guard.dot(a), guard.dot(b), .001);
            }
        }
        Vec3 east = new Vec3(1, 0, 0);
        Vec3 north = new Vec3(0, 0, -1);
        assertNull(ShieldTiming.commonFacing(List.of(east, east.reverse()), 0));
        assertNull(ShieldTiming.commonFacing(List.of(east, north, new Vec3(-1, 0, 1)), 0));
        assertNull(ShieldTiming.commonFacing(List.of(east, north), .8));
        assertNull(ShieldTiming.commonFacing(List.of(), 0));
    }

    @Test void aSecondWalkersAttackCycleCanOverlapTheShieldRearm() {
        assertTrue(ShieldTiming.guardSwing(1, 15, 5, 11));
        assertTrue(ShieldTiming.guardSwing(1, 20, 5, 10));
        assertFalse(ShieldTiming.guardSwing(1, 10, 5, 10));
        assertFalse(ShieldTiming.guardSwing(1, 25, 5, 10));
        assertFalse(ShieldTiming.guardSwing(1, 19, 5, 1));
        assertFalse(ShieldTiming.guardSwing(1, 18, 5, 24));
        assertFalse(ShieldTiming.guardSwing(2, 18, 5, 10));
        assertTrue(ShieldTiming.guardSwing(2, 38, 5, 10));
    }

    @Test void onlyDeferTheBlowWhenKeepingTheShieldCanSaveTheBlock() {
        assertTrue(ShieldTiming.keepRaised(0.2, 5, 7));
        assertTrue(ShieldTiming.keepRaised(2, 5, 3));
        assertFalse(ShieldTiming.keepRaised(1.5, 5, 3));
        assertFalse(ShieldTiming.keepRaised(7, 5, 5));
    }

    @Test void idleGuardPreservesTheFootholdAndDoesNotRestartDuringAnIncomingVolley() {
        assertTrue(ShieldTiming.guardAtRest(false, false, true, 12, 5));
        assertFalse(ShieldTiming.guardAtRest(false, false, true, 3, 5));
        assertFalse(ShieldTiming.guardAtRest(false, true, true, 12, 5));
        assertTrue(ShieldTiming.guardAtRest(true, true, true, 3, 5));
        assertTrue(ShieldTiming.guardAtRest(false, false, false, 3, 5));
    }

    @Test void aFatalShotThatLeavesNoTimeToRaiseABlockNeedsTheDrawWindow() {
        assertTrue(ShieldTiming.beforeRelease(1.19, 1.9, 3.73 / 1.6, 5));
        assertTrue(ShieldTiming.beforeRelease(1.9, 1.9, 5, 5));
        assertFalse(ShieldTiming.beforeRelease(1.19 + 1, 1.9, 2, 5));
        assertFalse(ShieldTiming.beforeRelease(20, 1.9, 2, 5));
        assertFalse(ShieldTiming.beforeRelease(1.19, 1.9, 6, 5));
        assertFalse(ShieldTiming.beforeRelease(1.19, 1.9, 0.4, 0));
    }

    @Test void keepTheActiveBlockAcrossAStepAndFaceTheShotWhenBraking() {
        var face = ShieldTiming.WalkGuard.FACE;
        var hold = ShieldTiming.WalkGuard.HOLD;
        var release = ShieldTiming.WalkGuard.RELEASE;
        assertEquals(face, ShieldTiming.walkGuard(true, true, true, true, false));
        assertEquals(hold, ShieldTiming.walkGuard(true, false, true, true, true));
        assertEquals(hold, ShieldTiming.walkGuard(true, true, true, false, true));
        assertEquals(face, ShieldTiming.walkGuard(true, true, false, false, true));
        assertEquals(release, ShieldTiming.walkGuard(true, false, true, true, false));
        assertEquals(release, ShieldTiming.walkGuard(true, true, true, false, false));
        assertEquals(release, ShieldTiming.walkGuard(false, true, false, true, true));
    }

    @Test void guardingChangesFacingAndKeysTogetherEvenOnDiagonals() {
        for (int walk = -370; walk <= 370; walk += 37) {
            for (int face = -180; face <= 180; face += 15) {
                for (int forward = -1; forward <= 1; ++forward) for (int left = -1; left <= 1; ++left) {
                    var step = ShieldTiming.facing(walk, face, forward, left);
                    double yaw = Math.toRadians(walk);
                    double turned = yaw + Math.toRadians(step.turn() * 90);
                    assertTrue(Math.cos(turned - Math.toRadians(face)) >= Math.sqrt(0.5) - 1e-6);
                    assertEquals(left * Math.cos(yaw) - forward * Math.sin(yaw),
                        step.left() * Math.cos(turned) - step.forward() * Math.sin(turned), 1e-6);
                    assertEquals(forward * Math.cos(yaw) + left * Math.sin(yaw),
                        step.forward() * Math.cos(turned) + step.left() * Math.sin(turned), 1e-6);
                }
            }
        }
    }

    @Test void walkingUnderTwoBlowsCanRequireADiagonal() {
        var ways = List.of(Vec3.directionFromRotation(0, -30), Vec3.directionFromRotation(0, 110));
        var guard = Vec3.directionFromRotation(0, 40);
        assertFalse(ShieldTiming.stillCovers(ways, guard, 0));
        assertTrue(ShieldTiming.stillCovers(ways, guard, 45));
        assertFalse(ShieldTiming.stillCovers(ways, guard, 90));
        for (int f = -1; f <= 1; f++) for (int l = -1; l <= 1; l++) {
            for (int sign : new int[]{1, -1}) {
                var step = ShieldTiming.facing(0, 40 * sign, f, l).diagonal(sign);
                Vec3 direction = Vec3.directionFromRotation(0, 90f * step.turn());
                Vec3 stride = direction.scale(step.forward()).add(direction.z * step.left(), 0, -direction.x * step.left());
                assertTrue(stride.normalize().distanceTo(new Vec3(l, 0, f).normalize()) < 1e-6);
            }
        }
    }

    @Test void closeBetweenArrowsButRespondToAnEarlyDraw() {
        // The bot was raising its shield at tick 30 even though the
        // next draw started at tick 40 and releases were 60 ticks apart.
        assertEquals(60, Mobs.bowIntervalTicks(false, false));
        assertEquals(40, Mobs.bowIntervalTicks(false, true));
        assertEquals(90, Mobs.bowIntervalTicks(true, false));
        assertEquals(70, Mobs.bowIntervalTicks(true, true));
        assertTrue(ShieldTiming.betweenArrows(3, 30, -1, 5));
        assertTrue(ShieldTiming.betweenArrows(3, 52, 12, 5));
        assertFalse(ShieldTiming.betweenArrows(3, 53, -1, 5));
        assertFalse(ShieldTiming.betweenArrows(3, 30, 17, 5));
        assertFalse(ShieldTiming.betweenArrows(2, 33, 0, 5));
    }

    @Test void otherVolleyIntervalsKeepTheirOwnApproachWindow() {
        assertEquals(14, ShieldTiming.stepInTicks(1, 5));
        assertEquals(30, ShieldTiming.stepInTicks(2, 5));
        assertEquals(0, ShieldTiming.stepInTicks(0.25, 5));
    }

    @Test void aSwordSwingCanSpendTheLastChanceToBlockADrawnArrow() {
        // First strike 1-3 ticks before release, arrow in flight for two.
        assertTrue(ShieldTiming.guardDraw(18, 2, 5, 13));
        assertTrue(ShieldTiming.guardDraw(16, 2, 5, 11));
        assertFalse(ShieldTiming.guardDraw(4, 2, 5, 11));  // time to rearm
        assertFalse(ShieldTiming.guardDraw(20, 10, 5, 11)); // distant shot
        assertFalse(ShieldTiming.guardDraw(20, 1, 5, 2));   // already too late
    }

    @Test void aSingleStepUpCanKeepTheGuardButNotAPlacementOrAParkourJump() {
        var feet = new net.minecraft.core.BlockPos(-8, 60, 3);
        assertTrue(ShieldTiming.stepUp(feet, feet.above().west()));
        assertTrue(ShieldTiming.stepUp(feet, feet.above().south()));
        assertFalse(ShieldTiming.stepUp(feet, feet.above().east(2)));
        assertFalse(ShieldTiming.stepUp(feet, feet.above()));
        assertFalse(ShieldTiming.stepUp(feet, feet.below().west()));
    }
}
