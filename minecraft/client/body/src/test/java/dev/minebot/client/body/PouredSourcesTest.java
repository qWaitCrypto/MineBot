package dev.minebot.client.body;

import baritone.api.pathing.movement.ActionCosts;
import net.minecraft.core.BlockPos;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

class PouredSourcesTest {
    @Test void preferAnExtraSupportButPermitTheOnlyRoute() {
        var cells = new PouredSources();
        var world = new Object();
        cells.refresh(world, p -> true);
        cells.poured(new BlockPos(128, 185, 129));
        double cost = cells.placementCost(128, 185, 129, 20);
        assertTrue(cost > 2 * 20 && cost < ActionCosts.COST_INF);
        assertEquals(ActionCosts.COST_INF, cells.placementCost(128, 185, 129, ActionCosts.COST_INF));
        assertEquals(20, cells.placementCost(128, 184, 129, 20));
        cells.refresh(world, p -> true);
        assertEquals(cost, cells.placementCost(128, 185, 129, 20));
        cells.refresh(world, p -> false);
        assertEquals(20, cells.placementCost(128, 185, 129, 20));
        cells.poured(new BlockPos(128, 185, 129));
        cells.refresh(new Object(), p -> true);
        assertEquals(20, cells.placementCost(128, 185, 129, 20));
        cells.poured(new BlockPos(128, 185, 129));
        cells.clear();
        assertEquals(20, cells.placementCost(128, 185, 129, 20));
    }
}
