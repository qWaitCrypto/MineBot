package dev.minebot.client.body;

import baritone.api.pathing.goals.Goal;
import baritone.api.pathing.goals.GoalBlock;
import baritone.api.pathing.goals.GoalComposite;
import baritone.api.pathing.goals.GoalTwoBlocks;
import baritone.api.utils.interfaces.IGoalRenderPos;
import java.util.function.Predicate;
import net.minecraft.core.BlockPos;

/** MineProcess merges a vertical run into possible feet cells, including cells below the ore. */
final class MineFooting {
    /** Baritone puts the feet above e.g. a slab. Require evidence of that surface under this column. */
    static BlockPos standingCell(BlockPos raw, BlockPos path, double y, double top) {
        if (path.equals(raw.above()) && top > 0.0 && top < 1.0 && Math.abs(y - (raw.getY() + top)) < 1e-5) {
            return raw.above();
        }
        return raw;
    }

    // A sneaking player's centre can already be beyond the lip of the supporting cell.
    // Allow cutting a step down, but never rely on the block being removed to stay up.
    static boolean needsOtherStand(BlockPos target, BlockPos support, BlockPos feet,
                                   Predicate<BlockPos> safeLanding) {
        return target.equals(support) && (!feet.equals(target.above()) || !safeLanding.test(target));
    }

    static boolean allUnsupported(Goal failed, Predicate<BlockPos> knownUnsupported) {
        if (!(failed instanceof GoalComposite group) || group.goals().length == 0) return false;
        for (Goal goal : group.goals()) {
            // GoalThreeBlocks extends GoalTwoBlocks. Test every accepted height, not just the render pos.
            if (!(goal instanceof GoalBlock || goal instanceof GoalTwoBlocks)) return false;
            BlockPos feet = ((IGoalRenderPos) goal).getGoalPos();
            if (!goal.isInGoal(feet)) return false;
            do {
                if (!knownUnsupported.test(feet.below())) return false;
                feet = feet.below();
            } while (goal.isInGoal(feet));
        }
        return true;
    }
}
