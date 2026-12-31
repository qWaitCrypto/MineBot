package dev.minebot.client.body;

import baritone.api.pathing.goals.Goal;
import baritone.api.pathing.goals.GoalBlock;
import baritone.api.pathing.goals.GoalNear;
import baritone.api.pathing.goals.GoalYLevel;
import baritone.api.utils.interfaces.IGoalRenderPos;
import net.minecraft.core.BlockPos;

/** A step up a hillside advances horizontally and vertically at once.
 * For a partial path, adding both estimates rewards building straight up to
 * a distant mountain's Y even when no subsequent crossing has been found.
 * Keep Baritone's actual movement costs and the exact destination test. */
record TravelGoal(Goal target, BlockPos end) implements Goal, IGoalRenderPos {
    static Goal forWalk(Goal goal) {
        if (!(goal instanceof GoalNear || goal instanceof GoalBlock)) return goal;
        return new TravelGoal(goal, ((IGoalRenderPos) goal).getGoalPos());
    }

    @Override public BlockPos getGoalPos() { return end; }
    @Override public boolean isInGoal(int x, int y, int z) { return target.isInGoal(x, y, z); }

    @Override public double heuristic(int x, int y, int z) {
        return estimate(target.heuristic(x, end.getY(), z), y);
    }

    double estimate(double horizontalTicks, int y) {
        return Math.max(horizontalTicks, GoalYLevel.calculate(end.getY(), y));
    }
}
