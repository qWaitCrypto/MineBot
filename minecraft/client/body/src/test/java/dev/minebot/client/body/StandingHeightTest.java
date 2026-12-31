package dev.minebot.client.body;

import static org.junit.jupiter.api.Assertions.assertEquals;

import net.minecraft.world.phys.shapes.Shapes;
import org.junit.jupiter.api.Test;

class StandingHeightTest {
    @Test
    void onlyTheSurfaceUnderThePlayersFeetCounts() {
        var slab = Shapes.box(0, 0, 0, 1, .5, 1);
        var rail = Shapes.box(0, 0, 0, .125, 1, 1);
        var fence = Shapes.box(.375, 0, .375, .625, 1.5, .625);
        assertEquals(Double.NEGATIVE_INFINITY, StandingHeight.top(Shapes.empty(), .3));
        assertEquals(Double.NEGATIVE_INFINITY, StandingHeight.top(rail, .3));
        assertEquals(.5, StandingHeight.top(Shapes.or(slab, rail), .3));
        assertEquals(1.5, StandingHeight.top(fence, .3));
        assertEquals(1.0, StandingHeight.top(Shapes.block(), .3));
    }
}
