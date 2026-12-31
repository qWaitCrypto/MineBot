package dev.minebot.client.body;

import org.junit.jupiter.api.Test;

import com.google.gson.JsonParser;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * The search's choice of frontier, walked on open, flat, unseen ground: the
 * Body steps a block at a time toward the chosen cell and sees every cell
 * whose centre comes within sight, as the client does.
 */
class FrontierSearchTest {
    @Test void preferencesMatchAnyHintOnceButNeverAnUnrelatedBiome() {
        var forest = new FrontierSearch(JsonParser.parseString("{\"biome\":\"minecraft:forest\"}").getAsJsonObject());
        var many = new FrontierSearch(JsonParser.parseString("""
            {"biome":["forest","minecraft:taiga","FOREST","savanna"]}
            """).getAsJsonObject());
        assertTrue(forest.prefersBiome("birch_forest"));
        assertTrue(!forest.prefersBiome("taiga"));
        assertTrue(many.prefersBiome("taiga") && many.prefersBiome("birch_forest"));
        assertTrue(many.prefersBiome("savanna_plateau") && !many.prefersBiome("desert"));
    }

    private static final double SIGHT = 48.0;

    @Test
    void theRadiusBoundsTheReportedBlockDistanceIncludingVerticalSeparation() {
        // Five surface searches reported this single cell, walking zero blocks.
        var column = FrontierSearch.columnView(36 - 32, -512 + 484, 132, 80, false, 48);
        assertTrue(column != null && !column.contains(78));
        assertTrue(FrontierSearch.columnView(48, 1, 64, 64, false, 48) == null);
        var edge = FrontierSearch.columnView(48, 0, 64, 64, false, 48);
        assertTrue(edge.contains(64) && !edge.contains(65));
    }

    @Test
    void movingCloserExposesMoreOfAnAlreadyVisitedColumn() {
        var first = FrontierSearch.columnView(47, 0, 64, 80, false, 48);
        var next = FrontierSearch.columnView(44, 0, 64, 80, false, 48);
        assertTrue(!first.contains(80) && next.contains(80));
        var above = FrontierSearch.columnView(44, 0, 69, 0, true, 48);
        assertTrue(above.contains(86) && !next.contains(86));
        assertTrue(!FrontierSearch.columnView(0, 0, 64, 120, true, 48).contains(97));
    }

    /** One walk: where it went, how far it walked, which cells it chose. */
    private static final class Walk {
        final Set<Long> seen;
        double x, z, heading, walked;
        final double originX, originZ;
        final List<Long> targets = new ArrayList<>();

        Walk(double x, double z, double heading, Set<Long> seen) {
            this.x = x;
            this.z = z;
            this.originX = x;
            this.originZ = z;
            this.heading = heading;
            this.seen = seen;
        }

        double net() {
            return Math.hypot(x - originX, z - originZ);
        }

        void look() {
            int r = (int) Math.ceil(SIGHT / FrontierSearch.CELL) + 1;
            int pcx = Math.floorDiv((int) Math.floor(x), FrontierSearch.CELL);
            int pcz = Math.floorDiv((int) Math.floor(z), FrontierSearch.CELL);
            for (int dx = -r; dx <= r; dx++)
                for (int dz = -r; dz <= r; dz++)
                    if (Math.hypot((pcx + dx) * 16 + 8.0 - x, (pcz + dz) * 16 + 8.0 - z) <= SIGHT)
                        seen.add(FrontierSearch.key(pcx + dx, pcz + dz));
        }

        /** Walks until the distance gained reaches the budget, as one search call does. */
        Walk run(double budget) {
            Long target = null;
            while (walked < 20 * budget) {
                look();
                if (net() >= budget) break;
                if (target == null || FrontierSearch.reached(x, z, target, SIGHT)) {
                    double h = heading;
                    target = FrontierSearch.nearestFrontier(x, z, originX, originZ, SIGHT + 80.0, 4096.0,
                        cell -> !seen.contains(cell),
                        (cx, cz, distance, angle) -> FrontierSearch.walkScore(distance, angle, h, -1, SIGHT));
                    if (target == null) break;
                    targets.add(target);
                    heading = Math.atan2(centreZ(target) - z, centreX(target) - x);
                }
                double dx = centreX(target) - x, dz = centreZ(target) - z, d = Math.hypot(dx, dz);
                if (d < 1.0) continue;
                x += dx / d;
                z += dz / d;
                walked += 1.0;
            }
            return this;
        }

        double bearing(long cell, double fromX, double fromZ) {
            return Math.atan2(centreZ(cell) - fromZ, centreX(cell) - fromX);
        }
    }

    private static double centreX(long cell) {
        return FrontierSearch.cellX(cell) * 16 + 8.0;
    }

    private static double centreZ(long cell) {
        return FrontierSearch.cellZ(cell) * 16 + 8.0;
    }

    private static double turn(double a, double b) {
        double d = Math.abs(a - b) % (2 * Math.PI);
        return d > Math.PI ? 2 * Math.PI - d : d;
    }

    @Test
    void oneSearchKeepsItsFrontierUntilNearItAndGainsMostOfWhatItWalks() {
        Walk walk = new Walk(0.5, 0.5, Double.NaN, new HashSet<>()).run(90.0);
        assertTrue(walk.net() >= 90.0, "budget reached: net " + walk.net());
        assertTrue(walk.net() / walk.walked >= 0.8,
            "net " + Math.round(walk.net()) + " of " + Math.round(walk.walked) + " walked");
        assertTrue(walk.targets.size() <= 4, "frontiers chosen: " + walk.targets.size());
    }

    @Test
    void searchesInARowGoOnTheWayTheLastOneWentWithoutSwingingBack() {
        Set<Long> seen = new HashSet<>();
        Walk first = new Walk(0.5, 0.5, Double.NaN, seen).run(90.0);
        double way = Math.atan2(first.z - first.originZ, first.x - first.originX);
        double x = first.x, z = first.z, h = way;
        double fromX = first.originX, fromZ = first.originZ;
        double path = first.walked;
        for (int call = 0; call < 5; call++) {
            Walk next = new Walk(x, z, h, seen).run(90.0);
            double turned = turn(next.bearing(next.targets.get(0), x, z), h);
            assertTrue(turned <= Math.PI / 4.0, "call " + call + " first frontier turned " + Math.round(Math.toDegrees(turned)));
            h = Math.atan2(next.z - z, next.x - x);
            x = next.x;
            z = next.z;
            path += next.walked;
        }
        double total = Math.hypot(x - fromX, z - fromZ);
        assertTrue(total / path >= 0.8, "six calls: net " + Math.round(total) + " of " + Math.round(path) + " walked");
    }

    @Test
    void aSearchGivenTheLastHeadingWalksAheadRatherThanToNearerGroundAtItsSide() {
        // Unseen ground ahead (east) 64 blocks off, and to the north 48 blocks off;
        // the rest is seen. The last search ended heading east.
        var search = new FrontierSearch(JsonParser.parseString("{\"heading_deg\": 0, \"sight\": 48}").getAsJsonObject());
        Long first = FrontierSearch.nearestFrontier(8.0, 8.0, 8.0, 8.0, 128.0, 4096.0,
            cell -> FrontierSearch.cellX(cell) >= 4 || FrontierSearch.cellZ(cell) <= -3,
            (cx, cz, distance, angle) -> search.walkScore(distance, angle));
        assertTrue(first != null && FrontierSearch.cellX(first) >= 4,
            "first frontier " + (first == null ? "none" : FrontierSearch.cellX(first) + "," + FrontierSearch.cellZ(first)));
    }

    @Test
    void aSearchFarFromItsStartWalksOnOutRatherThanBackToNearerUnseenGround() {
        // 112 blocks east of where it began, with no heading: unseen ground lies all round beyond sight, nearer
        // on the side back toward the start. It goes on east.
        double x = 120.0, z = 8.0;
        Long next = FrontierSearch.nearestFrontier(x, z, 8.0, 8.0, 128.0, 4096.0,
            cell -> Math.hypot(centreX(cell) - x, centreZ(cell) - z) > SIGHT
                && Math.hypot(centreX(cell) - 8.0, centreZ(cell) - 8.0) > 40.0,
            (cx, cz, distance, angle) -> FrontierSearch.walkScore(distance, angle, Double.NaN, -1, SIGHT));
        assertTrue(next != null && centreX(next) > x,
            "next frontier " + (next == null ? "none" : centreX(next) + "," + centreZ(next)));
    }

    @Test
    void aSearchWithItsStartInSightWalksOutToTheGroundPastItsMaxDistance() {
        // max_distance 48 and sight 48: every cell within 48 of the start is seen before a step. The cells a sight
        // past that edge are still there to walk to.
        Long next = FrontierSearch.nearestFrontier(8.0, 8.0, 8.0, 8.0, 128.0, 48.0 + SIGHT,
            cell -> Math.hypot(centreX(cell) - 8.0, centreZ(cell) - 8.0) > SIGHT,
            (cx, cz, distance, angle) -> FrontierSearch.walkScore(distance, angle, 0.0, -1, SIGHT));
        assertTrue(next != null && Math.hypot(centreX(next) - 8.0, centreZ(next) - 8.0) <= 48.0 + SIGHT,
            "next frontier " + (next == null ? "none" : centreX(next) + "," + centreZ(next)));
    }

    @Test
    void blockedClusterPushesNextFrontierToFlankAroundObstacle() {
        Set<Long> blocked = Set.of(FrontierSearch.key(0, 4), FrontierSearch.key(0, 5));
        assertTrue(FrontierSearch.blockedPenalty(8.0, 8.0, 0, 8, 128.0, Math.PI / 2.0, blocked) >= 48.0);
        assertTrue(FrontierSearch.blockedPenalty(8.0, 8.0, 1, 4, 66.0, Math.atan2(64.0, 16.0), blocked) >= 48.0);
        assertTrue(FrontierSearch.blockedPenalty(8.0, 8.0, 3, 4, 80.0, Math.atan2(64.0, 48.0), blocked) == 0.0);
        Long next = FrontierSearch.nearestFrontier(8.0, 8.0, 8.0, 8.0, 128.0, 256.0,
            cell -> !blocked.contains(cell) && Math.hypot(centreX(cell) - 8.0, centreZ(cell) - 8.0) > SIGHT,
            (cx, cz, distance, angle) -> FrontierSearch.walkScore(distance, angle, Double.NaN, 2, SIGHT)
                + FrontierSearch.blockedPenalty(8.0, 8.0, cx, cz, distance, angle, blocked));
        assertTrue(next != null && Math.abs(FrontierSearch.cellX(next)) >= 2,
            "expected flanking frontier away from blocked south column, got "
                + (next == null ? "none" : FrontierSearch.cellX(next) + "," + FrontierSearch.cellZ(next)));
    }

    @Test
    void goalXZNearAcceptsAnyColumnInsideChunkDisk() {
        var goal = new MineBotClientBody.GoalXZNear(24, -40, 6);
        assertTrue(goal.isInGoal(24, 70, -40));
        assertTrue(goal.isInGoal(28, 35, -36));
        assertTrue(!goal.isInGoal(35, 70, -40));
        assertTrue(goal.heuristic(24, 70, -40) == 0.0);
        assertTrue(goal.heuristic(34, 70, -40) > 0.0);
    }
}
