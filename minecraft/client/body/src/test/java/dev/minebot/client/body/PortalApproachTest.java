package dev.minebot.client.body;

import java.util.Set;
import net.minecraft.core.BlockPos;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.*;

class PortalApproachTest {
    private static final BlockPos CENTRE = new BlockPos(-866,-25,-1319);

    @Test void fromTheTopOfACoveredCellThereIsAnOpenCellBesideIt() {
        BlockPos beside = CENTRE.south();
        BlockPos block = CENTRE.above();
        BlockPos feet = block.above();
        var portal = Set.of(CENTRE, beside);
        var steps = PortalApproach.steps(CENTRE,16,portal::contains,feet::equals,p -> !p.equals(block));
        assertEquals(beside, steps.get(feet));
        // A raised support requires a full body's height above the step.
        assertTrue(PortalApproach.steps(CENTRE,16,portal::contains,feet::equals,
            p -> !p.equals(block) && !p.equals(beside.above(3))).isEmpty());
    }

    @Test void anEarlierWalkCanCoverTheWholeOpeningOrLeaveOnlyAnEdge() {
        BlockPos side = CENTRE.east(), edge = side.east().above();
        var portal = Set.of(CENTRE,side);
        for (BlockPos feet : Set.of(edge,edge.east(),edge.east().below(),edge.above())) {
            var supports = Set.copyOf(java.util.List.of(edge,feet));
            var steps = PortalApproach.steps(CENTRE,16,portal::contains,supports::contains,
                p -> !p.equals(CENTRE.above()));
            assertEquals(side,steps.get(feet));
            assertTrue(PortalApproach.steps(CENTRE,16,portal::contains,supports::contains,
                p -> !portal.contains(p.below())).isEmpty());
        }
    }

    @Test void aSeparateSurfaceIsNotAnAlternativeToTheRequestedOne() {
        BlockPos other = CENTRE.offset(1,0,1);
        var portals = Set.of(CENTRE,other);
        assertTrue(PortalApproach.steps(CENTRE,16,portals::contains,p -> true,
            p -> !p.equals(CENTRE.above())).isEmpty());
        assertTrue(PortalApproach.steps(CENTRE,16,CENTRE.east()::equals,p -> true,p -> true).isEmpty());
    }

    @Test void aRecessBetweenTwoFrameEdgesCanBeTheOnlyReachableTakeoff() {
        // The chest top is 1/8 below this path cell.
        BlockPos corner = CENTRE.west().south();
        var supports = Set.of(CENTRE.west().above(), CENTRE.south().above(), corner);
        var steps = PortalApproach.steps(CENTRE,16,CENTRE::equals,supports::contains,p -> true);
        assertEquals(CENTRE, steps.get(corner));
        assertFalse(PortalApproach.steps(CENTRE,16,CENTRE::equals,supports::contains,
            p -> !p.equals(corner.above(2))).containsKey(corner));
        assertFalse(PortalApproach.steps(CENTRE,16,CENTRE::equals,
            p -> supports.contains(p) && !p.equals(CENTRE.west().above()),p -> true).containsKey(corner));
    }
}
