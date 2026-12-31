package dev.minebot.client.body;

import baritone.api.pathing.movement.ActionCosts;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.function.Predicate;
import net.minecraft.core.BlockPos;

/** Confirmed bucket sources in the loaded work area. Only path placement pays
 * for losing one. The search thread reads positions, never the live level. */
public final class PouredSources {
    private final Set<BlockPos> cells = ConcurrentHashMap.newKeySet();
    private Object dimension;

    void clear() {
        cells.clear();
        dimension = null;
    }

    void refresh(Object world, Predicate<BlockPos> stillSource) {
        if (dimension != world) {
            cells.clear();
            dimension = world;
        } else {
            cells.removeIf(pos -> !stillSource.test(pos));
        }
    }

    void poured(BlockPos pos) {
        cells.add(pos.immutable());
    }

    public double placementCost(int x, int y, int z, double ordinary) {
        if (cells.isEmpty() || ordinary >= ActionCosts.COST_INF || !cells.contains(new BlockPos(x, y, z))) {
            return ordinary;
        }
        // Prefer one extra scaffold over destroying the source. Still allow a forced crossing.
        return Math.min(Math.nextDown(ActionCosts.COST_INF), ordinary * 3);
    }
}
