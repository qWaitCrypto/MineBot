package dev.minebot.client.body;

import baritone.api.pathing.goals.GoalBlock;
import baritone.api.pathing.goals.GoalComposite;
import baritone.api.pathing.goals.GoalTwoBlocks;
import baritone.api.pathing.goals.GoalXZ;
import net.minecraft.core.BlockPos;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

class MineFootingTest {
    @Test void thePortalApproachOnAChestUsesTheSameSurfaceAsTheWalk() {
        BlockPos raw = new BlockPos(-868, -26, -1317);
        var lip = new GoalComposite(new GoalBlock(raw.above()), new GoalBlock(-866, -24, -1317));
        assertFalse(lip.isInGoal(raw));
        assertTrue(lip.isInGoal(MineFooting.standingCell(raw, raw.above(), -25.125, .875)));
        assertFalse(lip.isInGoal(MineFooting.standingCell(raw, raw.above(), -25.25, .875)));
    }

    @Test void onTheLipEvenWhenFeetCentreIsOverTheNextColumn() {
        var plank = new BlockPos(128, 180, 126);
        var overAir = plank.above().south();
        assertTrue(MineFooting.needsOtherStand(plank, plank, overAir, floor -> true));
        assertTrue(MineFooting.needsOtherStand(plank, plank, plank.above(), floor -> false));
        assertFalse(MineFooting.needsOtherStand(plank, plank, plank.above(), plank::equals));
        assertFalse(MineFooting.needsOtherStand(plank, plank.north(), plank.above(), floor -> false));
    }

    @Test void everyAcceptedHeightAndColumnNeedsKnownMissingSupport() {
        var cell = new BlockPos(-27, 49, 54);
        var goal = new GoalComposite(new GoalBlock(cell.east()), new GoalTwoBlocks(cell));
        assertTrue(MineFooting.allUnsupported(goal, floor -> true));
        assertFalse(MineFooting.allUnsupported(goal, floor -> !floor.equals(cell.below(2))));
        assertFalse(MineFooting.allUnsupported(goal, floor -> !floor.equals(cell.east().below())));
        assertFalse(MineFooting.allUnsupported(new GoalComposite(), floor -> true));
        assertFalse(MineFooting.allUnsupported(new GoalComposite(new GoalXZ(5, 8)), floor -> true));
    }
}
