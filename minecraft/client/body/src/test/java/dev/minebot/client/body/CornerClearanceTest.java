package dev.minebot.client.body;

import net.minecraft.core.BlockPos;
import net.minecraft.world.phys.Vec3;
import org.junit.jupiter.api.Test;
import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.*;

class CornerClearanceTest {
    @Test void slowBeforeJumpingBesideLavaAndReleaseOnClearGround() {
        var landing = new BlockPos(-71, 54, 266);
        var path = List.of(landing.west(2).below(), landing.west().below(), landing, landing.east(), landing.east(2));
        var lava = landing.south();
        assertTrue(Hazards.lavaEdge(path.getFirst(), path, 0, lava::equals));
        assertTrue(Hazards.lavaEdge(path.get(1), path, 1, lava.above()::equals));
        assertTrue(Hazards.lavaEdge(landing, path, 2, lava::equals));
        assertFalse(Hazards.lavaEdge(path.get(3), path, 3, lava::equals));
        assertFalse(Hazards.lavaEdge(landing, path, 2, landing.below(2)::equals));
    }

    @Test void theLandingCanBeSupportedForOnlyOneTick() {
        var foot = Hazards.body(new Vec3(37.746295, 73, 52.810222));
        var floor = new net.minecraft.world.phys.AABB(38, 72, 53, 39, 73, 54);
        var drift = new Vec3(-0.048, -0.0784, -0.039);
        assertTrue(floor.intersects(Hazards.nextFooting(foot, Vec3.ZERO, 0.6)));
        assertFalse(floor.intersects(Hazards.nextFooting(foot, drift, 0.6)));
        assertTrue(floor.intersects(Hazards.nextFooting(foot, drift.reverse(), 0.6)));
        assertTrue(floor.move(-1, 0, -1).intersects(Hazards.nextFooting(foot, drift, 0.6)));
        assertFalse(floor.move(-1, -1, -1).intersects(Hazards.nextFooting(foot, drift, 0.6)));
    }

    @Test void theMovementOverTheEdgeOfABridgeMayBeAStrafeWithoutAWalkLook() {
        BlockPos next = new BlockPos(88, 91, 109);
        var corner = next.east();
        var box = Hazards.body(new Vec3(88.81, 91, 110.55));
        assertEquals(new Vec3(-1, 0, 0), Hazards.approachCorner(box, next, corner::equals));
        assertNull(Hazards.approachCorner(Hazards.body(new Vec3(88.57, 91, 110.5)), next, corner::equals));
        assertNull(Hazards.approachCorner(box, next.above(), corner::equals));
        assertNull(Hazards.approachCorner(box, next.east(), corner::equals));
        assertNull(Hazards.approachCorner(box, next, p -> false));
        assertNull(Hazards.approachCorner(box, next, next::equals));
    }

    @Test void aDryCellBesideLavaCanNeedPreciseFootingWithoutTakingDamage() {
        BlockPos feet = new BlockPos(89, 90, 110);
        var cascade = new Hazards.Forecast(Map.of(feet.north(), 0, feet.west().above(), 0), 8, 30);
        assertTrue(cascade.narrow(feet));
        assertTrue(cascade.narrow(feet.west().south()));
        assertEquals(0, cascade.damage(feet, 12));
        assertFalse(cascade.narrow(feet.south()));
        assertFalse(cascade.narrow(feet.north().above(2)));
    }

    @Test void aPossibleChannelAndAnImminentSpillHaveDifferentEffectsAtTheBoundary() {
        BlockPos head = new BlockPos(0, 101, 0);
        var overlap = Hazards.body(new Vec3(0.5, 100, 1.275));
        var clear = Hazards.body(new Vec3(0.5, 100, 1.31));
        var channel = new Hazards.Forecast(Map.of(head, 210), 8, 30);
        assertEquals(210, channel.arrivalTicks(overlap));
        assertFalse(channel.imminent(channel.arrivalTicks(overlap)));
        for (int delay : new int[]{30, 10}) {
            var spill = new Hazards.Forecast(Map.of(head, delay), 8, delay);
            assertTrue(spill.imminent(spill.arrivalTicks(overlap)));
            assertFalse(spill.imminent(spill.arrivalTicks(clear)));
        }
    }

    @Test void anApproachingFlowCanChangeTheCostBeforeItReachesAStand() {
        BlockPos feet = new BlockPos(86, 89, 108);
        var old = new Hazards.Forecast(Map.of(), 0, 30);
        var flow = new Hazards.Forecast(Map.of(feet.above(), 30), 8, 30);
        assertFalse(old.narrow(feet));
        assertTrue(flow.narrow(feet));
        assertEquals(0, flow.damage(feet, 15));
        assertTrue(flow.damage(feet, 30) > 0);
    }

    @Test void theBodyHasToClearBothSidesBeforeTurningPastAHotCorner() {
        var lip = new BlockPos(-1, 60, -5);
        var north = new Vec3(0.10, 0, -0.4);
        var turning = Hazards.body(new Vec3(0.25, 60, -3.49));
        assertEquals(new Vec3(1, 0, 0), Hazards.clearCorner(turning, north, lip::equals));
        assertEquals(new Vec3(0, 0, 1), Hazards.clearCorner(
            Hazards.body(new Vec3(0.5, 60, -3.78)), new Vec3(-0.4, 0, 0), lip::equals));
        assertNull(Hazards.clearCorner(turning, north, p -> false));
        assertNull(Hazards.clearCorner(turning, north.reverse(), lip::equals));
        assertNull(Hazards.clearCorner(Hazards.body(new Vec3(0.38, 60, -3.49)), north, lip::equals));
        assertNull(Hazards.clearCorner(Hazards.body(new Vec3(-0.5, 60, -3.49)), north, lip::equals));
        assertNull(Hazards.clearCorner(Hazards.body(new Vec3(0.25, 60, -3.86)), north, lip::equals));
    }
}
