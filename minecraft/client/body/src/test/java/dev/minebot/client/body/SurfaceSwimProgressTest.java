package dev.minebot.client.body;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.junit.jupiter.api.Assertions.assertEquals;

class SurfaceSwimProgressTest {
    @Test void swimmingFartherFromAirConsumesTheReserveEvenBeforeTheLastFiveSeconds() {
        assertFalse(WaterNavigation.returnDue(145, 11));
        assertTrue(WaterNavigation.returnDue(140, 11));
        assertFalse(WaterNavigation.returnDue(140, 7));
        assertFalse(WaterNavigation.returnDue(10, -1));
        assertFalse(WaterNavigation.returnDue(10, 0));
    }

    @Test
    void budgetFirstBreathAtActualUnderwaterBreakSpeed() {
        assertTrue(SurfaceSwimProgress.pocketDue(208, 300, 188, 20));
        assertFalse(SurfaceSwimProgress.pocketDue(209, 300, 188, 20));
        assertFalse(SurfaceSwimProgress.pocketDue(208, 300, 38, 20));
        assertFalse(SurfaceSwimProgress.pocketDue(208, 300, 376, 20));
    }

    @Test
    void flowPlugDoesNotFollowAChangedWaterCellIntoASource() {
        assertTrue(SurfaceSwimProgress.canPlug(true, false, true, false));
        assertFalse(SurfaceSwimProgress.canPlug(true, true, true, false));
        assertTrue(SurfaceSwimProgress.canPlug(true, true, true, true));
        assertFalse(SurfaceSwimProgress.canPlug(true, true, false, true));
        assertFalse(SurfaceSwimProgress.canPlug(false, false, true, true));
    }

    @Test
    void requiresHeadOutAndRecoveringAir() {
        assertFalse(SurfaceSwimProgress.completed(false, 100, 120, 300));
        assertFalse(SurfaceSwimProgress.completed(true, 100, 100, 300));
        assertTrue(SurfaceSwimProgress.completed(true, 100, 101, 300));
    }

    @Test
    void headOutWithFullAirIsAlreadyAtTheSurface() {
        assertTrue(SurfaceSwimProgress.completed(true, 300, 300, 300));
        assertFalse(SurfaceSwimProgress.completed(false, 300, 300, 300));
    }

    @Test
    void notRisingForTwoSecondsMeansTheWayUpIsClosed() {
        assertFalse(SurfaceSwimProgress.blocked(39));
        assertTrue(SurfaceSwimProgress.blocked(40));
    }

    @Test
    void rejectsLavaUnloadedAndOutOfBoundsTargets() {
        assertFalse(SurfaceSwimProgress.allowed(true, true, 64, 0, 320));
        assertFalse(SurfaceSwimProgress.allowed(false, false, 64, 0, 320));
        assertFalse(SurfaceSwimProgress.allowed(false, true, -1, 0, 320));
        assertFalse(SurfaceSwimProgress.allowed(false, true, 319, 0, 320));
        assertTrue(SurfaceSwimProgress.allowed(false, true, 64, 0, 320));
    }

    @Test
    void routesAroundACeilingToTheNearestOpenWaterColumn() {
        var space = new SurfaceSwimProgress.Space() {
            public boolean water(int x, int y, int z) {
                return Math.abs(x) <= 3 && Math.abs(z) <= 3 && y >= 60 && y <= 65;
            }
            public boolean breathable(int x, int y, int z) {
                // A roof covers the central 3x3 columns; no solid standing point.
                return y == 66 && Math.max(Math.abs(x), Math.abs(z)) > 1;
            }
        };
        var targets = SurfaceSwimProgress.routeTargets(space,
            new SurfaceSwimProgress.Cell(0, 60, 0), 0, 320, 8, 1);
        assertEquals(16, targets.size());
        assertTrue(targets.stream().allMatch(p -> p.y() == 64
            && Math.max(Math.abs(p.x()), Math.abs(p.z())) == 2));
    }

    @Test
    void closedUnloadedOrOutOfRangeWaterDoesNotBecomeATarget() {
        var closed = new SurfaceSwimProgress.Space() {
            public boolean water(int x, int y, int z) { return y < 320; }
            public boolean breathable(int x, int y, int z) { return y >= 320; }
        };
        assertTrue(SurfaceSwimProgress.routeTargets(closed,
            new SurfaceSwimProgress.Cell(0, 315, 0), 0, 320, 4, 1).isEmpty());
        var unloaded = new SurfaceSwimProgress.Space() {
            public boolean water(int x, int y, int z) { return false; }
            public boolean breathable(int x, int y, int z) { return true; }
        };
        assertTrue(SurfaceSwimProgress.routeTargets(unloaded,
            new SurfaceSwimProgress.Cell(0, 60, 0), 0, 320, 4, 1).isEmpty());
    }

    @Test
    void unsuccessfulNearGoalsCanBeReplacedByAFurtherRing() {
        var space = new SurfaceSwimProgress.Space() {
            public boolean water(int x, int y, int z) { return y == 60 || y == 61; }
            public boolean breathable(int x, int y, int z) { return y == 62; }
        };
        var targets = SurfaceSwimProgress.routeTargets(space,
            new SurfaceSwimProgress.Cell(0, 60, 0), 0, 320, 4, 2);
        assertEquals(16, targets.size());
        assertTrue(targets.stream().allMatch(p -> Math.max(Math.abs(p.x()), Math.abs(p.z())) == 2));
    }

    @Test
    void shallowWaterBesideACanopyIsAnExitEvenWithoutADeepColumn() {
        var space = new SurfaceSwimProgress.Space() {
            public boolean water(int x, int y, int z) {
                return y == 60 && x == 2 && z == 0;
            }
            public boolean breathable(int x, int y, int z) {
                return y == 61 && x == 2 && z == 0;
            }
        };
        assertEquals(java.util.List.of(new SurfaceSwimProgress.Cell(2, 60, 0)),
            SurfaceSwimProgress.routeTargets(space,
                new SurfaceSwimProgress.Cell(0, 60, 0), 0, 320, 8, 1));
    }

    @Test
    void aDryLedgeBesideAFloodedPocketIsAnExit() {
        // Water y 55-57 under a ceiling; at x 3 a stone step at 57 with air 58-59.
        var space = new SurfaceSwimProgress.Space() {
            public boolean water(int x, int y, int z) { return Math.abs(x) <= 2 && Math.abs(z) <= 2 && y >= 55 && y <= 57; }
            public boolean breathable(int x, int y, int z) { return x == 3 && z == 0 && (y == 58 || y == 59); }
            public boolean solid(int x, int y, int z) { return !water(x, y, z) && !breathable(x, y, z); }
        };
        assertEquals(java.util.List.of(new SurfaceSwimProgress.Cell(3, 58, 0)),
            SurfaceSwimProgress.routeTargets(space, new SurfaceSwimProgress.Cell(1, 55, 0), 0, 320, 8, 1));
        // The same ledge far above the Body is no exit from here.
        assertTrue(SurfaceSwimProgress.routeTargets(space, new SurfaceSwimProgress.Cell(1, 50, 0), 0, 320, 8, 1)
            .stream().noneMatch(p -> p.y() == 58));
    }

    @Test
    void theWayToAirUnderAnOpenColumnIsStraightUp() {
        var space = new SurfaceSwimProgress.Space() {
            public boolean water(int x, int y, int z) { return Math.abs(x) <= 3 && Math.abs(z) <= 3 && y >= 60 && y <= 64; }
            public boolean breathable(int x, int y, int z) { return Math.abs(x) <= 3 && Math.abs(z) <= 3 && y == 65; }
        };
        var way = SurfaceSwimProgress.wayToAir(space, new SurfaceSwimProgress.Cell(0, 61, 0), 512);
        assertEquals(java.util.List.of(new SurfaceSwimProgress.Cell(0, 61, 0), new SurfaceSwimProgress.Cell(0, 62, 0),
            new SurfaceSwimProgress.Cell(0, 63, 0), new SurfaceSwimProgress.Cell(0, 64, 0),
            new SurfaceSwimProgress.Cell(0, 65, 0)), way);
    }

    @Test
    void theWayToAirUnderACeilingGoesAsideToTheOpening() {
        // A row of water y 60-61 under a ceiling, open above at x 2 up to air at y 64.
        var space = new SurfaceSwimProgress.Space() {
            public boolean water(int x, int y, int z) {
                return z == 0 && ((x >= 0 && x <= 2 && (y == 60 || y == 61)) || (x == 2 && y >= 62 && y <= 63));
            }
            public boolean breathable(int x, int y, int z) { return z == 0 && x == 2 && y == 64; }
        };
        var way = SurfaceSwimProgress.wayToAir(space, new SurfaceSwimProgress.Cell(0, 61, 0), 512);
        assertEquals(new SurfaceSwimProgress.Cell(2, 64, 0), way.getLast());
        assertEquals(new SurfaceSwimProgress.Cell(1, 61, 0), way.get(1));
        assertEquals(6, way.size());
    }

    @Test
    void airRouteGoesAroundAHeadOnlyGapInsteadOfPushingAgainstTheLedge() {
        var space = new SurfaceSwimProgress.Space() {
            public boolean water(int x, int y, int z) {
                return x >= 0 && x <= 2 && z >= 0 && z <= 1 && (y == 61 || y == 60 && !(x == 1 && z == 0));
            }
            public boolean breathable(int x, int y, int z) { return x == 2 && z == 0 && y == 62; }
        };
        var way = SurfaceSwimProgress.wayToAir(space, new SurfaceSwimProgress.Cell(0, 61, 0), 512);
        assertEquals(new SurfaceSwimProgress.Cell(2, 62, 0), way.getLast());
        assertEquals(new SurfaceSwimProgress.Cell(0, 61, 1), way.get(1));
    }

    @Test
    void noAirWithinReachOfTheWaterIsNoWay() {
        var sealed = new SurfaceSwimProgress.Space() {
            public boolean water(int x, int y, int z) { return Math.abs(x) <= 1 && Math.abs(z) <= 1 && y >= 60 && y <= 62; }
            public boolean breathable(int x, int y, int z) { return false; }
        };
        assertTrue(SurfaceSwimProgress.wayToAir(sealed, new SurfaceSwimProgress.Cell(0, 61, 0), 512).isEmpty());
        var far = new SurfaceSwimProgress.Space() {
            public boolean water(int x, int y, int z) { return y < 400; }
            public boolean breathable(int x, int y, int z) { return y >= 400; }
        };
        assertTrue(SurfaceSwimProgress.wayToAir(far, new SurfaceSwimProgress.Cell(0, 61, 0), 64).isEmpty());
    }

    @Test
    void releasesJumpUntilUpstreamsFeetCellHasHeadClearance() {
        var space = new SurfaceSwimProgress.Space() {
            public boolean water(int x, int y, int z) { return y == 60 || y == 61; }
            public boolean breathable(int x, int y, int z) { return false; }
        };
        // Jumping against the roof pushes feet to 61; sinking below that
        // boundary makes the same horizontal exit path calculable again.
        assertFalse(SurfaceSwimProgress.routeStartClear(space, new SurfaceSwimProgress.Cell(0, 61, 0)));
        assertTrue(SurfaceSwimProgress.routeStartClear(space, new SurfaceSwimProgress.Cell(0, 60, 0)));
    }

    @Test
    void deepOpenWaterIsStraightUpEvenPastTheSearchBudget() {
        // A wide ocean, the eye 30 blocks under its top: an even search runs out of cells first.
        var ocean = new SurfaceSwimProgress.Space() {
            public boolean water(int x, int y, int z) { return y >= 30 && y <= 62; }
            public boolean breathable(int x, int y, int z) { return y >= 63; }
        };
        var way = SurfaceSwimProgress.wayToAir(ocean, new SurfaceSwimProgress.Cell(5, 33, -7), 2048);
        assertEquals(new SurfaceSwimProgress.Cell(5, 63, -7), way.getLast());
        assertTrue(way.stream().allMatch(cell -> cell.x() == 5 && cell.z() == -7));
    }

    @Test
    void withNoWayReadTheBestMoveIsUpThenTowardAnOpeningThenTowardDryGround() {
        var openAbove = new SurfaceSwimProgress.Space() {
            public boolean water(int x, int y, int z) { return y >= 40 && y <= 60; }
            public boolean breathable(int x, int y, int z) { return false; }
        };
        assertEquals(null, SurfaceSwimProgress.riseAside(openAbove, new SurfaceSwimProgress.Cell(0, 50, 0), 4));
        // A ceiling over the eye, water going on up two blocks east.
        var ceiling = new SurfaceSwimProgress.Space() {
            public boolean water(int x, int y, int z) { return y == 50 || (x == 2 && z == 0 && y > 50 && y < 70); }
            public boolean breathable(int x, int y, int z) { return false; }
        };
        assertEquals(new SurfaceSwimProgress.Cell(2, 50, 0),
            SurfaceSwimProgress.riseAside(ceiling, new SurfaceSwimProgress.Cell(0, 50, 0), 4));
        // Sealed water, a dry step one block west with air over it.
        var ledge = new SurfaceSwimProgress.Space() {
            public boolean water(int x, int y, int z) { return x >= 0 && x <= 2 && z == 0 && (y == 49 || y == 50); }
            public boolean breathable(int x, int y, int z) { return x == -1 && z == 0 && (y == 50 || y == 51); }
            public boolean solid(int x, int y, int z) { return !water(x, y, z) && !breathable(x, y, z); }
        };
        assertEquals(new SurfaceSwimProgress.Cell(-1, 50, 0),
            SurfaceSwimProgress.riseAside(ledge, new SurfaceSwimProgress.Cell(0, 50, 0), 4));
        var sealed = new SurfaceSwimProgress.Space() {
            public boolean water(int x, int y, int z) { return x == 0 && z == 0 && y == 50; }
            public boolean breathable(int x, int y, int z) { return false; }
        };
        assertEquals(null, SurfaceSwimProgress.riseAside(sealed, new SurfaceSwimProgress.Cell(0, 50, 0), 4));
    }

    @Test
    void ceilingPocketFindsDrySingleBlockUnderThickRock() {
        var rock = new SurfaceSwimProgress.CeilingSpace() {
            @Override public boolean loaded(int x, int y, int z) { return true; }
            @Override public boolean solid(int x, int y, int z) { return y >= 44; }
            @Override public boolean breakable(int x, int y, int z) { return y >= 44; }
            @Override public boolean fluid(int x, int y, int z) { return y <= 43; }
            @Override public boolean hurtingFluid(int x, int y, int z) { return false; }
        };
        assertEquals(1, SurfaceSwimProgress.ceilingPocketDepth(rock, 0, 43, 0, 3));
    }

    @Test
    void ceilingPocketClimbsPastWetSideToDryPocketAbove() {
        var wetLedge = new SurfaceSwimProgress.CeilingSpace() {
            @Override public boolean loaded(int x, int y, int z) { return true; }
            @Override public boolean solid(int x, int y, int z) { return y >= 44 && !(y == 44 && x == 1); }
            @Override public boolean breakable(int x, int y, int z) { return solid(x, y, z); }
            @Override public boolean fluid(int x, int y, int z) { return y <= 43 || (y == 44 && x == 1); }
            @Override public boolean hurtingFluid(int x, int y, int z) { return false; }
        };
        assertEquals(2, SurfaceSwimProgress.ceilingPocketDepth(wetLedge, 0, 43, 0, 3));
    }

    @Test
    void ceilingPocketRefusesWaterAboveOrLavaBeside() {
        var thinUnderOcean = new SurfaceSwimProgress.CeilingSpace() {
            @Override public boolean loaded(int x, int y, int z) { return true; }
            @Override public boolean solid(int x, int y, int z) { return y == 44; }
            @Override public boolean breakable(int x, int y, int z) { return y == 44; }
            @Override public boolean fluid(int x, int y, int z) { return y != 44; }
            @Override public boolean hurtingFluid(int x, int y, int z) { return false; }
        };
        assertEquals(-1, SurfaceSwimProgress.ceilingPocketDepth(thinUnderOcean, 0, 43, 0, 3));

        var lavaBeside = new SurfaceSwimProgress.CeilingSpace() {
            @Override public boolean loaded(int x, int y, int z) { return true; }
            @Override public boolean solid(int x, int y, int z) { return y >= 44 && !(y == 44 && x == 1); }
            @Override public boolean breakable(int x, int y, int z) { return solid(x, y, z); }
            @Override public boolean fluid(int x, int y, int z) { return y <= 43 || (y == 44 && x == 1); }
            @Override public boolean hurtingFluid(int x, int y, int z) { return y == 44 && x == 1; }
        };
        assertEquals(-1, SurfaceSwimProgress.ceilingPocketDepth(lavaBeside, 0, 43, 0, 3));
    }

    @Test
    void lowSwimmerCanBackOutFromUnderAnOverhangAboveTheFloor() {
        class Pool implements SurfaceSwimProgress.Space {
            boolean prone;
            public boolean lowPose() { return prone; }
            public boolean water(int x, int y, int z) {
                return z == 0 && (y == 0 && x >= 0 && x <= 2 || x == 2 && y == 1);
            }
            public boolean breathable(int x, int y, int z) { return x == 2 && y == 2 && z == 0; }
        }
        Pool pool = new Pool();
        var eye = new SurfaceSwimProgress.Cell(0, 0, 0);
        assertTrue(SurfaceSwimProgress.wayToAir(pool, eye, 32).isEmpty());
        pool.prone = true;
        var route = SurfaceSwimProgress.wayToAir(pool, eye, 32);
        assertEquals(new SurfaceSwimProgress.Cell(1, 0, 0), route.get(1));
        assertEquals(new SurfaceSwimProgress.Cell(2, 2, 0), route.getLast());
    }

    @Test
    void fallsIntoLakeSurfaceBesideStreamInsteadOfClimbingIt() {
        var lake = new SurfaceSwimProgress.Space() {
            public boolean water(int x, int y, int z) {
                return y <= 62 || (x == 0 && z == 0 && y <= 167);
            }
            public boolean breathable(int x, int y, int z) { return !water(x, y, z); }
        };
        var way = SurfaceSwimProgress.wayToAir(lake, new SurfaceSwimProgress.Cell(0, 52, 0), 2048);
        assertEquals(13, way.size());
        var lip = new SurfaceSwimProgress.Cell(0, 63, 0);
        assertEquals(lip, way.get(11));
        assertEquals(63, way.getLast().y());
        var retry = SurfaceSwimProgress.wayToAir(lake, lip, 2048, java.util.Set.of(way.getLast()));
        assertEquals(2, retry.size());
        assertFalse(way.getLast().equals(retry.getLast()));
        var above = SurfaceSwimProgress.wayToAir(lake, new SurfaceSwimProgress.Cell(0, 90, 0), 2048);
        assertEquals(90, above.getLast().y());
        assertEquals(2, above.size());
        for (int width : new int[]{0, 1}) {
            var cliff = new SurfaceSwimProgress.Space() {
                public boolean water(int x, int y, int z) {
                    return (x == 0 && z == 0 && y <= 167)
                        || (y == 62 && Math.abs(x) + Math.abs(z) <= width);
                }
                public boolean breathable(int x, int y, int z) { return y > 62 && !water(x, y, z); }
            };
            var safe = SurfaceSwimProgress.wayToAir(cliff, new SurfaceSwimProgress.Cell(0, 90, 0), 2048);
            assertEquals(168, safe.getLast().y());
        }
    }
}
