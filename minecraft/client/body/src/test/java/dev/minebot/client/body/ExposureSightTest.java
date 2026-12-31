package dev.minebot.client.body;

import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.Vec3;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;

class ExposureSightTest {
    @Test void highFlierAndDriftNeedDistinctEvidence() {
        Vec3 front = new Vec3(1,0,0), target = new Vec3(30,-20,0);
        assertEquals(true, Mobs.facing(front, target, true));
        assertEquals(false, Mobs.facing(front, target, false));
        assertEquals(false, Mobs.facing(front.scale(-1), target, true));
        var shot = new Mobs.Shots(64,3,true,6,1,"fireball");
        assertEquals(true, Exposure.distantShooter(shot,65.43*65.43,true,false));
        assertEquals(false, Exposure.distantShooter(shot,65.43*65.43,false,true));
        assertEquals(false, Exposure.distantShooter(shot,73*73,true,false));
    }
    @Test void distantShotsNeedARealEnvelopeAndAttackEvidence() {
        for (double range : new double[]{15, 32, 64}) {
            Mobs.Shots shot = new Mobs.Shots(range, 3, true, 4, 1, "test");
            double edge = range * range;
            assertEquals(true, Exposure.distantShooter(shot, edge, true, false));
            assertEquals(true, Exposure.distantShooter(shot, edge, false, true));
            assertEquals(false, Exposure.distantShooter(shot, edge, false, false));
            assertEquals(false, Exposure.distantShooter(shot, edge + 1, true, true));
        }
    }

    private static Exposure.Source risk(String way, String via, String why, double cost) {
        return new Exposure.Source("id", "mob", way, 0, cost, cost, via, null, why);
    }

    @Test void rangeOnlyCannotExtendAFlightOrCertifyAnEscape() {
        for (Exposure.Source estimate : java.util.List.of(risk("shot", "line", null, 15),
                risk("shot", "unwalked", null, 15), risk("shot", "walk", "sight_unchecked", 15))) {
            Exposure.Cell cell = new Exposure.Cell(null, java.util.List.of(estimate), 10);
            assertEquals(15.0, cell.healthInHorizon());
            assertEquals("firing_line_unconfirmed", cell.stopExtension(0));
            assertEquals("away", cell.stopExtension(15));
            for (Exposure.Source danger : java.util.List.of(risk("shot", "flight", null, 3),
                    risk("shot", "here", null, 3), risk("shot", "walk", null, 3),
                    risk("melee", "line", null, 3), risk("blast", "here", null, 3),
                    risk("place", "here", null, 3), risk("drop", "here", null, 3))) {
                Exposure.Cell mixed = new Exposure.Cell(null, java.util.List.of(estimate, danger), 10);
                assertEquals(null, mixed.stopExtension(2));
                assertEquals("firing_line_unconfirmed", mixed.stopExtension(3));
            }
        }
    }

    @Test void anArrowHasToEnterTheTargetEvenAtPointBlankRange() {
        AABB box = new AABB(11.5,220,38.5,13.5,222,40.5);
        for (double x : new double[]{12.5, 13.5}) {
            Vec3 launch = new Vec3(x, 220.52, 40.5);
            assertEquals(true, MineBotClientBody.startsInTarget(box, launch));
            assertEquals(false, Mobs.projectileTarget(box, 1).clip(launch, box.getCenter()).isPresent());
        }
        Vec3 justOutside = new Vec3(12.5, 220.52, 40.6);
        assertEquals(false, MineBotClientBody.startsInTarget(box, justOutside));
        assertEquals(true, Mobs.projectileTarget(box, 1).clip(justOutside, box.getCenter()).isPresent());
        assertEquals(false, Mobs.projectileTarget(box, 8).clip(justOutside, box.getCenter()).isPresent());
    }

    @Test void blastDamageKeepsTheFractionAndActualExposure() {
        // ExplosionDamageCalculator.getEntityDamageAmount, same column.
        double impact = 1.0 - Math.hypot(.07436, 3.07552) / 12.0;
        assertEquals(55.45804, Exposure.rawBlast(impact, 12), .00001);
        assertEquals(1.0, Exposure.rawBlast(0.0, 12));
    }

    @Test void theBudgetIsOptionalAndAppliesToTheCurrentShotOnly() {
        assertEquals(true, Exposure.withinBlastBudget(19.9, 20, Double.NaN));
        assertEquals(false, Exposure.withinBlastBudget(20, 20, Double.NaN));
        assertEquals(false, Exposure.withinBlastBudget(20, 20, 5));
        assertEquals(true, Exposure.withinBlastBudget(20, 20, 20));
        assertEquals(true, Exposure.withinBlastBudget(0, 20, 0));
        assertEquals(false, Exposure.withinBlastBudget(.21, 20, 0));
    }

    @Test void sameIncomingShotRemainsVisibleAsThePlayerMovesAcrossTheOldWidthCutoff() {
        Vec3 launch = new Vec3(-654.18089513104,68.01212196391967,470.31575046314754);
        Vec3 step = new Vec3(-648.9935620804391,65.95757733179651,485.3756641522771).subtract(launch);
        // The server tests a point with a margin of .3 at impact.
        for (double[] pos : new double[][]{{-646.89575,489.3269}, {-646.99585,489.5188},
                {-646.95093,489.5532}, {-646.93481,489.5657}, {-646.83838,489.49658}, {-646.64,489.49658}}) {
            AABB box = new AABB(-.3,0,-.3,.3,1.8,.3).move(pos[0],64,pos[1]);
            boolean hit = pos[0] != -646.64;
            assertEquals(hit, Mobs.projectileTarget(box, 23).clip(launch, launch.add(step.scale(2))).isPresent());
            assertEquals(hit, Exposure.fireballContact(box, launch, step, 23) != null);
        }
    }

    @Test
    void aFireballFromInFrontCanMeetTheRearEdgeAboveTheShield() {
        // Translate the player's feet to the origin.
        AABB player = new AABB(-.3, 0, -.3, .3, 1.8, .3);
        Vec3 launch = new Vec3(3.0885008, 5.4, 7.4558766);
        Vec3 velocity = new Vec3(-1.52209456, -1.9163574, -4.67487075);
        Vec3 hit = Exposure.fireballContact(player, launch, velocity, 15);
        assertEquals(2.1, hit.y, .001);
        assertEquals(-141.82, Math.toDegrees(Math.atan2(-hit.x, hit.z)), .1);
        assertEquals(null, Exposure.fireballContact(player, launch, velocity, 2));
        assertEquals(null, Exposure.fireballContact(player, launch, velocity.reverse(), 15));
        Vec3 centre = Exposure.fireballContact(player, launch, new Vec3(0, 1, 0).subtract(launch), 15);
        assertEquals(-22.5, Math.toDegrees(Math.atan2(-centre.x, centre.z)), .1);
    }

    @Test
    void contactAttackUsesSquaredPositionDistanceAndAStrictBoundary() {
        assertEquals(true, Exposure.contactBlow(1.7125260519351813, 2.0));
        assertEquals(false, Exposure.contactBlow(4.0, 2.0));
        assertEquals(false, Exposure.contactBlow(0.0, 0.0));
        assertEquals(false, Exposure.contactBlow(1.0 + 1.9 * 1.9, 2.0));
    }

    @Test
    void everyStandIsLookedFromWithinTheTries() {
        assertEquals(new Exposure.Sighting(7, -1), Exposure.sight(10, index -> index >= 7));
        assertEquals(new Exposure.Sighting(-1, -1), Exposure.sight(Exposure.SIGHT_TRIES, index -> false));
        assertEquals(new Exposure.Sighting(-1, -1), Exposure.sight(0, index -> true));
    }

    @Test
    void standsPastTheEarliestTriesAreStillLookedFrom() {
        // Seen only from the 500th stand of 1000: the earliest 64 stands do not see, the evenly spread ones reach it.
        Exposure.Sighting late = Exposure.sight(1000, index -> index >= 500);
        assertEquals(500, late.seen());
        assertEquals(-1, late.unchecked());
    }

    @Test
    void theFirstOfTheStandsThatSeeIsFoundNotTheNextSample() {
        // The first sample that sees is the 515th stand; the tries left go back over the gap before it.
        assertEquals(505, Exposure.sight(1000, index -> index >= 505).seen());
    }

    @Test
    void triesSpentWithNoneSeeingLeaveTheEarliestStandNotLookedFromUnchecked() {
        // Seen only from the last stand: no sample reaches it, so the shooter is kept, not dropped.
        Exposure.Sighting sighting = Exposure.sight(1000, index -> index == 999);
        assertEquals(-1, sighting.seen());
        assertEquals(1, sighting.unchecked());
    }

    @Test
    void noMoreLooksThanTheTries() {
        int[] looks = {0};
        Exposure.sight(100_000, index -> {
            looks[0]++;
            return index >= 70_000;
        });
        assertEquals(true, looks[0] <= Exposure.SIGHT_TRIES);
    }
}
