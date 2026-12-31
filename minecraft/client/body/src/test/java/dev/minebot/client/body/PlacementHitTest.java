package dev.minebot.client.body;

import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.world.phys.BlockHitResult;
import net.minecraft.world.phys.Vec3;
import org.junit.jupiter.api.Test;

import static dev.minebot.client.body.MineBotClientBody.sameFace;
import static org.junit.jupiter.api.Assertions.*;

class PlacementHitTest {
    private final BlockPos support = new BlockPos(123, 180, 128);
    private final Vec3 point = new Vec3(124, 180.96, 128.53);
    private final BlockHitResult expected = new BlockHitResult(
        new Vec3(124, 180.5, 128.5), Direction.EAST, support, false);

    @Test void onlyAnOverlappingEdgeCanBeClearedByAHalfStep() {
        var target = new BlockPos(-1, 64, 0);
        var edge = new net.minecraft.world.phys.AABB(-.2, 64, .2, .4, 65.8, .8);
        assertEquals(new Vec3(.5, 64, .5), MineBotClientBody.placementBackstep(edge, target));
        assertNull(MineBotClientBody.placementBackstep(edge.move(.4, 0, 0), target));
        assertNull(MineBotClientBody.placementBackstep(edge.move(-.6, 0, 0), target));
        assertNull(MineBotClientBody.placementBackstep(edge.move(0, 2, 0), target));
    }

    @Test void bridgeClickMayHitTheRimOfTheIntendedFace() {
        assertTrue(sameFace(new BlockHitResult(point, Direction.EAST, support, false), expected));
    }

    @Test void theTopOfTheBridgeAndAnInterveningBlockAreNotItsFarSide() {
        assertFalse(sameFace(new BlockHitResult(point, Direction.UP, support, false), expected));
        assertFalse(sameFace(new BlockHitResult(point, Direction.EAST, support.east(), false), expected));
    }

    @Test void aMissOrACameraInsideTheSupportCannotSupplyTheFace() {
        assertFalse(sameFace(BlockHitResult.miss(point, Direction.EAST, support), expected));
        assertFalse(sameFace(new BlockHitResult(point, Direction.EAST, support, true), expected));
    }

    @Test void miningAndPlacementCanReachAboveAStandingPlayer() {
        BlockPos target = new BlockPos(129, 75, 180);
        var stands = MineBotClientBody.interactionStands(target, 4.5, 1.62);
        assertTrue(stands.contains(new BlockPos(129, 72, 182)));
        assertTrue(stands.contains(new BlockPos(129, 70, 180)));
        assertFalse(stands.contains(new BlockPos(129, 68, 180)));
        assertFalse(stands.contains(new BlockPos(129, 79, 180)));
        assertFalse(stands.contains(new BlockPos(133, 72, 184)));
        assertEquals(stands.size(), new java.util.HashSet<>(stands).size());
    }

    @Test void standBoundsFollowPoseAndInteractionRange() {
        var base = new BlockPos(-13, -50, -21);
        assertTrue(MineBotClientBody.interactionStands(base, 3.5, 1.62).contains(base.below(5)));
        assertFalse(MineBotClientBody.interactionStands(base, 3.5, 1.27).contains(base.below(5)));
        assertTrue(MineBotClientBody.interactionStands(base, 4.5, 1.27).contains(base.below(5)));
    }

    @Test void exposedWallDoesNotWaitForAnUnrelatedOverhangingFoundation() {
        BlockPos feet = new BlockPos(138, 189, 114);
        var sides = java.util.List.of(Direction.WEST, Direction.NORTH, Direction.SOUTH, Direction.EAST);
        var plan = MineBotClientBody.shelterPlan(feet, sides,
            p -> p.getY() == 188 && p.getX() <= feet.getX());
        assertEquals(java.util.List.of(feet.west(), feet.west().above()), plan.subList(0, 2));
        assertEquals(feet.east().below(), plan.get(plan.indexOf(feet.east()) - 1));
        assertEquals(feet.above(2), plan.getLast());
        assertEquals(11, plan.size());
        assertEquals(plan.size(), new java.util.HashSet<>(plan).size());
    }
}
