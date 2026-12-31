package dev.minebot.client.body;

import java.util.HashMap;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;
import static dev.minebot.client.body.Escape.*;

class EscapeTest {
    @Test void diagonalStepChecksBothCornersButCanLeaveDanger() {
        // cast26, southeast from (123,72,180) to (124,72,181). Rotate and mirror it.
        for (int dx : new int[]{-1, 1}) for (int dz : new int[]{-1, 1}) {
            assertTrue(Hazards.entersHarm(123.5, 72, 180.5, dx, dz,
                p -> p.getX() == 123 + dx && p.getZ() == 180));
            assertTrue(Hazards.entersHarm(123.5, 72, 180.5, dx, dz,
                p -> p.getX() == 123 && p.getZ() == 180 + dz));
        }
        assertFalse(Hazards.entersHarm(123.5, 72, 180.5, 0, 1, p -> p.getX() == 124));
        assertFalse(Hazards.entersHarm(123.8, 72, 180.5, -1, 0, p -> p.getX() == 124));
        assertTrue(Hazards.entersHarm(123.57, 72, 180.5, .2, .5, p -> p.getX() == 124));
    }

    @Test void followOnWalkKeepsOrdinaryStepsButDoesNotAddAPrecisionDrop() {
        assertTrue(walkOff(11, 9, 3));
        assertFalse(walkOff(9, -7, 3));
        assertTrue(walkOff(9, 10, 3));
    }
    private static final Cell HERE = new Cell(0, 64, 0);
    private static final Threat WEST = new Threat(-.5, 64, .5, 0, 0, 0);
    private static final Start FREE = (from, to, movement) -> null;
    /** A cobweb at the feet: the Body cannot jump out of it, it can still wade out level or down. */
    private static final Start COBWEB = (from, to, movement) -> to.y() > from.y() ? "cobweb" : null;

    /** A graph of named edges: from, to, ticks, movement. */
    private static Graph graph(Object... edges) {
        Map<Cell, List<Object[]>> out = new HashMap<>();
        for (int i = 0; i < edges.length; i += 4) {
            out.computeIfAbsent((Cell) edges[i], k -> new java.util.ArrayList<>())
                .add(new Object[] {edges[i + 1], edges[i + 2], edges[i + 3]});
        }
        return (at, add) -> {
            for (Object[] e : out.getOrDefault(at, List.of())) add.edge((Cell) e[0], ((Number) e[1]).doubleValue(), (String) e[2]);
        };
    }

    @Test void finishAUsefulStepUnlessTheNextOneImprovesCoverOrTheOldOneFails() {
        // house88 kept switching the last cardinal step for its diagonal and back.
        var enemies = List.of(WEST);
        for (int z : new int[]{-1, 1}) {
            Cell step = new Cell(1, 64, 0), diagonal = new Cell(1, 64, z);
            Graph exits = graph(HERE, step, 4, "walk", HERE, diagonal, 6, "diagonal");
            Drop flat = at -> false;
            assertEquals(diagonal, find(HERE, enemies, 20, exits, FREE).to());
            assertEquals(step, find(HERE, enemies, 20, exits, FREE, DRY, UNPRICED,
                UNHARMED, NO_LINES, flat, step).to());
            assertEquals(diagonal, find(HERE, enemies, 20, exits, FREE, DRY, UNPRICED,
                c -> c.equals(diagonal) ? 0 : 3, NO_LINES, flat, step).to());
            assertEquals(diagonal, find(HERE, enemies, 20, exits, FREE, DRY, UNPRICED,
                UNHARMED, c -> c.equals(diagonal) ? 0 : 1, flat, step).to());
            assertEquals(diagonal, find(HERE, enemies, 20, exits, FREE, DRY, UNPRICED,
                UNHARMED, NO_LINES, c -> c.equals(new Cell(2, 64, 0)), step).to());
            assertEquals(diagonal, find(HERE, enemies, 20, exits,
                (a,b,m) -> b.equals(step) ? "held" : null, DRY, UNPRICED, UNHARMED, NO_LINES, flat, step).to());
            Cell far = new Cell(2, 64, z);
            Graph longer = graph(HERE, step, 4, "walk", HERE, diagonal, 6, "diagonal", diagonal, far, 4, "walk");
            assertEquals(far, find(HERE, enemies, 20, longer, FREE, DRY, UNPRICED,
                UNHARMED, NO_LINES, flat, step).to());
        }
    }

    @Test void shoveTowardsLethalDropChangesOnlyTheChoiceBetweenViableExits() {
        Cell rim = new Cell(3, 64, 0), inside = new Cell(2, 64, 0);
        Graph either = graph(HERE, rim, 12, "walk", HERE, inside, 8, "walk");
        Drop cliff = at -> at.x() == 4;
        assertEquals(inside, find(HERE, List.of(WEST), 20, either, FREE, DRY, UNPRICED, UNHARMED, NO_LINES, cliff).to());
        assertEquals(rim, find(HERE, List.of(WEST), 20, either, FREE, DRY, UNPRICED, UNHARMED, NO_LINES,
            at -> at.z() == 1).to());
        Candidate only = find(HERE, List.of(WEST), 20, graph(HERE, rim, 12, "walk"), FREE,
            DRY, UNPRICED, UNHARMED, NO_LINES, cliff);
        assertEquals(rim, only.to());
        assertTrue(only.exposedBack());
        assertFalse(find(HERE, List.of(WEST), 20, either, FREE, DRY, UNPRICED, UNHARMED, NO_LINES, cliff).exposedBack());
        assertEquals(rim, find(HERE, List.of(WEST), 20, either, FREE, DRY, UNPRICED,
            at -> at.equals(rim) ? 0 : 8, NO_LINES, cliff).to());
    }

    @Test void driftDuringRetreatDoesNotGiveUpThePlannedBackingForDistanceAlone() {
        Cell goal = new Cell(147, 79, 152), corner = new Cell(148, 79, 153);
        Drop edge = at -> at.x() > 148 || at.z() > 153;
        List<Threat> threats = List.of(new Threat(100.9, 95.55, 160.4, 0, 0, 0));
        assertTrue(keepFooting(goal, corner, threats, edge, UNHARMED, NO_LINES));
        assertFalse(keepFooting(corner, goal, threats, edge, UNHARMED, NO_LINES));
        assertFalse(keepFooting(goal, corner, threats, edge, c -> c.equals(goal) ? 4 : 0, NO_LINES));
        assertFalse(keepFooting(goal, corner, threats, edge, UNHARMED, c -> c.equals(goal) ? 1 : 0));
        assertFalse(keepFooting(goal, corner, threats, at -> false, UNHARMED, NO_LINES));
    }

    @Test void shallowDiagonalPushStillExposesTheOtherSideOfACorner() {
        Cell corner = new Cell(4, 64, -1), rim = new Cell(3, 64, -1), inside = new Cell(3, 64, 0);
        Graph exits = graph(HERE, corner, 16, "walk", HERE, rim, 13, "walk", HERE, inside, 12, "walk");
        List<Threat> threats = List.of(new Threat(-9.55, 64, 4.81, 0, 0, 0));
        assertEquals(corner, find(HERE, threats, 40, exits, FREE).to());
        assertEquals(inside, find(HERE, threats, 40, exits, FREE, DRY, UNPRICED, UNHARMED, NO_LINES,
            at -> at.x() > 4 || at.z() < -1).to());
    }

    @Test void threeWallsAndEnemyInOnlyExit() {
        assertNull(find(HERE, List.of(WEST), 40, (at, add) -> {
            add.edge(new Cell(at.x() - 1, 64, 0), 4, "MovementTraverse");
        }, FREE));
    }

    @Test void openGroundStopsAtCostHorizon() {
        Candidate best = find(HERE, List.of(WEST), 20, (at, add) -> {
            for (int d : new int[]{1, -1}) {
                add.edge(new Cell(at.x() + d, 64, at.z()), 4, "MovementTraverse");
                add.edge(new Cell(at.x(), 64, at.z() + d), 4, "MovementTraverse");
            }
        }, FREE);
        assertEquals(new Cell(5, 64, 0), best.to());
        assertEquals(20, best.ticks());
        assertEquals(new Step(HERE, new Cell(1, 64, 0), "MovementTraverse", null), best.first());
    }

    @Test void movingThreatInterceptsOtherwiseClearExit() {
        Graph east = (at, add) -> add.edge(new Cell(at.x() + 1, 64, 0), 5, "MovementTraverse");
        assertNotNull(find(HERE, List.of(WEST), 20, east, FREE));
        assertNull(find(HERE, List.of(WEST, new Threat(2.5, 64, .5, -.2, 0, 0)), 20, east, FREE));
    }

    @Test void obstructionWinsEvenOnLastTick() {
        assertNull(stopReason(true, false));
        assertEquals("escape_blocked", stopReason(false, false));
        assertEquals("escape_blocked", stopReason(false, true));
        assertEquals("deadline_exceeded", stopReason(true, true));
    }

    /** One way out of the cell, up onto a ledge that runs both ways: each threat puts the best cell at another end. */
    private static final Graph LEDGE = (at, add) -> {
        if (at.equals(HERE)) add.edge(new Cell(0, 65, 1), 4, "MovementAscend");
        else for (int d : new int[]{1, -1}) {
            if (Math.abs(at.x() + d) <= 6) add.edge(new Cell(at.x() + d, 65, 1), 4, "MovementTraverse");
        }
    };

    @Test void sameBlockedFirstEdgeAcrossDestinations() {
        Step up = new Step(HERE, new Cell(0, 65, 1), "MovementAscend", null);
        List<Threat> west = List.of(new Threat(-3.5, 64, .5, 0, 0, 0)), east = List.of(new Threat(3.5, 64, .5, 0, 0, 0));
        Candidate toEast = find(HERE, west, 40, LEDGE, FREE), toWest = find(HERE, east, 40, LEDGE, FREE);
        assertNotEquals(toEast.to(), toWest.to());
        // Two destinations, one first edge: the fact names the edge, not the destination.
        assertEquals(up, toEast.first());
        assertEquals(up, toWest.first());
        // Held by a cobweb, every destination is behind the same held edge: said once, the same, and never free.
        Step held = new Step(HERE, new Cell(0, 65, 1), "MovementAscend", "cobweb");
        assertEquals(held, find(HERE, west, 40, LEDGE, COBWEB).first());
        assertEquals(held, find(HERE, east, 40, LEDGE, COBWEB).first());
    }

    @Test void cobwebAtFeetChangesStartFeasibility() {
        // Up onto a long ledge, or one step east along the floor.
        Graph ways = (at, add) -> {
            if (!at.equals(new Cell(1, 64, 0))) LEDGE.expand(at, add);
            if (at.equals(HERE)) add.edge(new Cell(1, 64, 0), 4, "MovementTraverse");
        };
        Candidate free = find(HERE, List.of(WEST), 40, ways, FREE);
        assertEquals("MovementAscend", free.first().movement());
        assertNull(free.first().held());
        // In a cobweb the jump is held; the level step east is the way out, though it gains less.
        Candidate webbed = find(HERE, List.of(WEST), 40, ways, COBWEB);
        assertEquals(new Step(HERE, new Cell(1, 64, 0), "MovementTraverse", null), webbed.first());
        assertEquals(new Cell(1, 64, 0), webbed.to());
        // With only the jump, there is no free start: the held step is said, not a destination behind it.
        assertEquals("cobweb", find(HERE, List.of(WEST), 40, LEDGE, COBWEB).first().held());
    }

    @Test void newFirstEdgeRemainsEligible() {
        Cell ledge = new Cell(0, 65, 1), side = new Cell(1, 64, 0), far = new Cell(6, 65, 1);
        // The ledge is reached by a held jump from the start in 4 ticks, or by a step aside and a jump in 8.
        Graph ways = graph(HERE, ledge, 4, "MovementAscend", HERE, side, 4, "MovementTraverse",
            side, ledge, 4, "MovementAscend", ledge, far, 8, "MovementTraverse");
        Candidate best = find(HERE, List.of(WEST), 40, ways, COBWEB);
        // The cell first reached behind the held jump is still reached by the new first edge, and kept.
        assertEquals(far, best.to());
        assertEquals(new Step(HERE, side, "MovementTraverse", null), best.first());
        assertEquals(16, best.ticks());
    }

    /** A flooded shaft below, dry ground beside: the threats overhead put the farthest cell at the shaft's bottom. */
    @Test void neverSinksDeeperToGainDistance() {
        Cell start = new Cell(0, 25, 0);
        List<Threat> overhead = List.of(new Threat(.5, 45, .5, 0, 0, 0));
        Graph shaft = (at, add) -> {
            if (at.y() > 19 && at.x() == 0) add.edge(new Cell(0, at.y() - 1, 0), 2, "swim");
            if (at.equals(start)) add.edge(new Cell(1, 25, 0), 4, "MovementTraverse");
            if (at.y() == 25 && at.x() >= 1 && at.x() < 4) add.edge(new Cell(at.x() + 1, 25, 0), 4, "MovementTraverse");
        };
        // Water stands over the head down the shaft, one block over the start, none on the bank.
        Depth water = at -> at.x() == 0 ? 26 - at.y() : 0;
        // Down the shaft gains only height, which counts for nothing: the way out is across the ground, wet or dry.
        assertEquals(new Cell(4, 25, 0), find(start, overhead, 40, shaft, FREE).to());
        Candidate best = find(start, overhead, 40, shaft, FREE, water);
        assertEquals(25, best.to().y());
        assertTrue(best.to().x() > 0, "the way out stays at the start's depth or above: " + best);
    }

    /** A creeper on a ledge above to the west; a drop under the ledge, or the floor running east. */
    private static final Threat ON_LEDGE = new Threat(-2.5, 67, .5, 0, 0, 0);
    private static final Graph DROP_OR_FLOOR = (at, add) -> {
        if (at.equals(HERE)) add.edge(new Cell(-1, 60, 0), 6, "MovementFall");
        if (at.y() == 64 && at.x() >= 0 && at.x() < 3) add.edge(new Cell(at.x() + 1, 64, 0), 4, "MovementTraverse");
    };

    @Test void dropBelowTheThreatGainsNothing() {
        // Measured in three axes the drop was the farther cell (53 against 45), though it stands under the creeper.
        assertEquals(new Cell(3, 64, 0), find(HERE, List.of(ON_LEDGE), 40, DROP_OR_FLOOR, FREE).to());
    }

    /** Two ways along the floor: east far, but where a skeleton's arrows land; north nearer, struck by nothing. */
    @Test void leastStruckBeforeFarthest() {
        Graph ways = (at, add) -> {
            if (at.z() == 0 && at.x() >= 0 && at.x() < 4) add.edge(new Cell(at.x() + 1, 64, 0), 4, "MovementTraverse");
            if (at.equals(HERE)) add.edge(new Cell(0, 64, -1), 4, "MovementTraverse");
        };
        Harm arrows = cell -> cell.x() > 0 ? 4.0 : 0.0;
        Candidate best = find(HERE, List.of(WEST), 40, ways, FREE, DRY, UNPRICED, arrows);
        assertEquals(new Cell(0, 64, -1), best.to());
        // Struck everywhere alike, the farthest across the ground.
        assertEquals(new Cell(4, 64, 0), find(HERE, List.of(WEST), 40, ways, FREE, DRY, UNPRICED, cell -> 1.0).to());
        // Struck more than the start everywhere: no way out is better.
        assertNull(find(HERE, List.of(WEST), 40, ways, FREE, DRY, UNPRICED, cell -> cell.equals(HERE) ? 0.0 : 2.0));
    }

    @Test void givingUpCoverToGainDistanceIsNotFree() {
        Cell north = new Cell(0, 64, -2), east = new Cell(5, 64, 0);
        Graph ways = graph(HERE, north, 10, "north", HERE, east, 20, "east");
        // North still faces one of two shooters, east reopens the second line.
        Lines fork = at -> at.equals(east) ? 2 : 1;
        assertEquals(north, find(HERE, List.of(WEST), 40, ways, FREE, DRY, UNPRICED, UNHARMED, fork).to());
        assertEquals(east, find(HERE, List.of(WEST), 40, ways, FREE, DRY, UNPRICED, UNHARMED, at -> 1).to());
        // Avoiding the swing matters even when the extra distance opens a line.
        Harm blow = at -> at.equals(east) ? 0 : 3;
        assertEquals(east, find(HERE, List.of(WEST), 40, ways, FREE, DRY, UNPRICED, blow, fork).to());
    }

    @Test void turnAsideForCoverWithoutClosingOnTheEnemy() {
        Cell side = new Cell(0, 64, 1);
        Graph step = graph(HERE, side, 5, "side");
        var shooter = List.of(new Threat(10, 64, 1, 0, 0, 0));
        assertNull(find(HERE, shooter, 40, step, FREE));
        assertEquals(side, find(HERE, shooter, 40, step, FREE, DRY, UNPRICED, UNHARMED,
            at -> at.equals(side) ? 0 : 1).to());
        assertNull(find(HERE, List.of(new Threat(1, 64, 10, 0, 0, 0)), 40, step, FREE, DRY, UNPRICED,
            UNHARMED, at -> at.equals(side) ? 0 : 1));
    }

    @Test void overheadShooterDoesNotDriveTheBodyBackTowardTheChaser() {
        Cell south = new Cell(0, 64, 5), north = new Cell(0, 64, -4);
        Graph step = graph(HERE, south, 20, "south", HERE, north, 16, "north");
        var threats = List.of(new Threat(.5, 76, -4, 0, 0, 0), new Threat(.5, 64, 10, 0, 0, 0));
        assertEquals(north, find(HERE, threats, 40, step, FREE, DRY, UNPRICED, UNHARMED,
            at -> at.equals(south) ? 0 : 1).to());
    }

    @Test void cellsThePathFinderRefusesAreNotGoneThrough() {
        Graph east = (at, add) -> add.edge(new Cell(at.x() + 1, 64, 0), 4, "MovementTraverse");
        // The path finder will not go through x=2: the way east ends before it.
        Price wall = (to, leaveTicks) -> to.x() == 2 ? Double.POSITIVE_INFINITY : 0.0;
        assertEquals(new Cell(1, 64, 0), find(HERE, List.of(WEST), 40, east, FREE, DRY, wall, UNHARMED).to());
        // The price changes the route preference, not the clock at the next cell.
        double[] asked = new double[1];
        Price toll = (to, leaveTicks) -> {
            if (to.x() == 1) asked[0] = leaveTicks;
            return to.x() == 1 ? 10.0 : 0.0;
        };
        Candidate tolled = find(HERE, List.of(WEST), 20, east, FREE, DRY, toll, UNHARMED);
        assertEquals(8.0, asked[0]);
        assertEquals(new Cell(5, 64, 0), tolled.to());
        assertEquals(20.0, tolled.ticks());
    }

    @Test void aFiniteCostOfAnUnavoidableBlowCannotEraseTheOnlyExit() {
        Cell crossing = new Cell(1, 64, 0), exit = new Cell(2, 64, 0);
        Graph east = graph(HERE, crossing, 4, "first", crossing, exit, 4, "second");
        Price exposed = (to, leave) -> {
            if (to.equals(crossing)) return 3 * 4 * 20;
            assertEquals(12, leave);
            return 0;
        };
        Candidate way = find(HERE, List.of(WEST), 8, east, FREE, DRY, exposed,
            cell -> cell.equals(exit) ? 0 : 3);
        assertNotNull(way);
        assertEquals(exit, way.to());
        assertEquals(8, way.ticks());
        Price refused = (to, leave) -> baritone.api.pathing.movement.ActionCosts.COST_INF;
        assertNull(find(HERE, List.of(WEST), 8, east, FREE, DRY, refused, UNHARMED));
    }

    @Test void thePricedDetourStillWinsForTheSameExitWhenItFits() {
        Cell quick = new Cell(1,64,0), side = new Cell(1,64,1), exit = new Cell(2,64,0);
        Graph ways = graph(HERE, quick, 4, "quick", quick, exit, 4, "to",
                           HERE, side, 6, "side", side, exit, 6, "to");
        Price risk = (to, leave) -> to.equals(quick) ? 200 : 0;
        Candidate way = find(HERE, List.of(WEST), 12, ways, FREE, DRY, risk, UNHARMED);
        assertEquals(exit, way.to());
        assertEquals(side, way.first().to());
        assertEquals(12, way.ticks());
        Candidate urgent = find(HERE, List.of(WEST), 8, ways, FREE, DRY, risk,
            c -> c.equals(exit) ? 0 : 3);
        assertEquals(exit, urgent.to());
        assertEquals(quick, urgent.first().to());
    }

    @Test void aSlowDetourToAJunctionCannotHideTheOnlyTimelyRouteToCover() {
        Cell quick = new Cell(1,64,0), side = new Cell(1,64,1);
        Cell junction = new Cell(2,64,0), cover = new Cell(3,64,0);
        Graph ways = graph(HERE, quick, 4, "quick", quick, junction, 4, "to",
                           HERE, side, 6, "side", side, junction, 6, "to",
                           junction, cover, 4, "out", junction, HERE, 8, "back");
        Price risk = (to, leave) -> to.equals(quick) ? 200 : 0;
        Harm danger = cell -> cell.equals(cover) ? 0 : 3;
        Candidate shortWay = find(HERE, List.of(WEST), 12, ways, FREE, DRY, risk, danger);
        assertEquals(cover, shortWay.to());
        assertEquals(quick, shortWay.first().to());
        Candidate longWay = find(HERE, List.of(WEST), 16, ways, FREE, DRY, risk, danger);
        assertEquals(cover, longWay.to());
        assertEquals(side, longWay.first().to());
    }

    @Test void equallySafeExitsPriceTheCrossingBeforeBuyingAnExtraBlockOfSeparation() {
        Cell side = new Cell(1, 64, 1), crossing = new Cell(1, 64, 0), far = new Cell(2, 64, 0);
        Graph ways = graph(HERE, side, 6, "side", HERE, crossing, 4, "quick", crossing, far, 4, "out");
        Price blow = (to, leave) -> to.equals(crossing) ? 40 : 0;
        assertEquals(side, find(HERE, List.of(WEST), 10, ways, FREE, DRY, blow, UNHARMED).to());
        assertEquals(far, find(HERE, List.of(WEST), 10, ways, FREE, DRY, UNPRICED, UNHARMED).to());
        assertEquals(far, find(HERE, List.of(WEST), 10, ways, FREE, DRY, blow,
            cell -> cell.equals(far) ? 0 : 3).to());
    }

    @Test void waterFarBelowDoesNotProvideBackingButAStepOrShallowsDo() {
        assertFalse(unsupported(3, d -> d < 1));
        assertFalse(unsupported(3, d -> d < 4));
        assertTrue(unsupported(3, d -> d < 5));
        assertFalse(unsupported(4, d -> d < 5));
        assertTrue(unsupported(3, d -> d < 119));
    }

    @Test void aPoolUnderThePlatformIsStillAnEdgeForRetreat() {
        Cell start = new Cell(126,181,109), rim = new Cell(127,181,108), inside = new Cell(127,181,109);
        Graph exits = graph(start, rim, 6, "diagonal", start, inside, 4, "east");
        List<Threat> threats = List.of(new Threat(124.9,181,110.14,0,0,0));
        Drop waterBelow = cell -> unsupported(3, d -> cell.z() < 108 && d < 119);
        assertEquals(rim, find(start, threats, 40, exits, FREE).to());
        assertEquals(inside, find(start, threats, 40, exits, FREE, DRY, UNPRICED, UNHARMED, NO_LINES, waterBelow).to());
        Candidate only = find(start, threats, 40, graph(start, rim, 6, "diagonal"), FREE,
            DRY, UNPRICED, UNHARMED, NO_LINES, waterBelow);
        assertTrue(only.exposedBack());
        assertEquals(rim, only.to());
    }
}
