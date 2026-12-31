package dev.minebot.client.body;

import baritone.api.pathing.goals.GoalBlock;
import baritone.api.pathing.goals.GoalNear;
import baritone.api.pathing.goals.GoalXZ;
import net.minecraft.core.BlockPos;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.*;

class TravelGoalTest {
    @Test
    void aDistantMountainDoesNotRewardAnIsolatedPillar() {
        var home = new GoalNear(new BlockPos(23, 130, -48), 2);
        var walk = (TravelGoal) TravelGoal.forWalk(home);
        // Inject horizontal costs. GoalXZ reads a live Minecraft settings singleton.
        assertEquals(walk.estimate(464, 92), walk.estimate(464, 130));
        assertTrue(walk.estimate(461, 92) < walk.estimate(464, 92));
        assertFalse(walk.isInGoal(23, 127, -48));
        assertTrue(walk.isInGoal(23, 128, -48));
        assertEquals(0, walk.estimate(0, 130));
    }

    @Test
    void heightStillMattersAtTheDestinationAndXZTravelIsUntouched() {
        var walk = (TravelGoal) TravelGoal.forWalk(new GoalBlock(10, 90, 10));
        assertTrue(walk.estimate(0, 88) > walk.estimate(0, 89));
        assertFalse(walk.isInGoal(10, 89, 10));
        assertTrue(walk.isInGoal(10, 90, 10));
        var xz = new GoalXZ(10, 10);
        assertSame(xz, TravelGoal.forWalk(xz));
    }
}
