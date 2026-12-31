package dev.minebot.client.body;

import java.util.ArrayList;
import java.util.List;

/** Small, side-effect-free policy used by the ascend-in-water action. */
public final class SurfaceSwimProgress {
    private SurfaceSwimProgress() {}

    /** Ticks of holding jump without rising after which the way up is taken to be closed. */
    public static final int BLOCKED_TICKS = 40;

    // An infeasible estimate (e.g. bare hands) cannot justify early demolition.
    static boolean pocketDue(int air, int full, double ticks, double margin) {
        return ticks > 0 && ticks <= full && air <= ticks + margin;
    }

    /** Surfacing is complete once the head is out and air is recovering or already full. */
    public static boolean completed(boolean headOutOfWater, int previousAir, int currentAir, int maxAir) {
        return headOutOfWater && (currentAir > previousAir || currentAir >= maxAir);
    }

    /** Holding jump for this long without rising means something is overhead. */
    public static boolean blocked(int ticksWithoutRise) {
        return ticksWithoutRise >= BLOCKED_TICKS;
    }

    /** Test at selection and again at click time. Flow may become a source while aiming. */
    static boolean canPlug(boolean water, boolean source, boolean replaceable, boolean allowSources) {
        return water && replaceable && (allowSources || !source);
    }

    /** A swim target must stay in a loaded, vertically valid part of the world. */
    public static boolean allowed(boolean inLava, boolean chunkLoaded, int y, int minY, int maxY) {
        return !inLava && chunkLoaded && y >= minY && y + 1 < maxY;
    }

    public record Cell(int x, int y, int z) {}

    /** How far above the Body's feet a dry exit may stand. */
    public static final int DRY_EXIT_RISE = 3;

    public interface Space {
        default boolean lowPose() { return false; }
        boolean water(int x, int y, int z);
        boolean breathable(int x, int y, int z);
        /** A loaded block the Body can stand on; by default anything loaded that is neither water nor open. */
        default boolean solid(int x, int y, int z) { return false; }
    }

    /** Dry cells to climb out onto within this many rings of the feet, no higher than DRY_EXIT_RISE. */
    public static List<Cell> dryExits(Space space, Cell feet, int maxRing) {
        List<Cell> exits = new ArrayList<>();
        for (int radius = 1; radius <= maxRing; radius++) {
            for (int dx = -radius; dx <= radius; dx++) for (int dz = -radius; dz <= radius; dz++) {
                if (Math.max(Math.abs(dx), Math.abs(dz)) != radius) continue;
                for (int y = feet.y() - 1; y <= feet.y() + DRY_EXIT_RISE; y++) {
                    int x = feet.x() + dx, z = feet.z() + dz;
                    if (space.breathable(x, y, z) && space.breathable(x, y + 1, z)
                            && !space.breathable(x, y - 1, z) && !space.water(x, y - 1, z) && space.solid(x, y - 1, z)) {
                        exits.add(new Cell(x, y, z));
                        break;
                    }
                }
            }
        }
        return exits;
    }

    private static boolean loadedSolid(Space space, int x, int y, int z) {
        return space.solid(x, y, z);
    }

    /**
     * A route through water from the eye's cell to a cell of air,
     * the eye's cell first and the air last; empty when no air is within
     * maxCells cells of water. Prefer rising, checking for a surface alongside falling water.
     */
    public static List<Cell> wayToAir(Space space, Cell eye, int maxCells) {
        return wayToAir(space, eye, maxCells, java.util.Set.of());
    }

    private static boolean waterBelow(Space space, int x, int y, int z, int limit) {
        for (int i = 0; i < limit; i++) {
            if (!space.breathable(x, y - i, z)) return space.water(x, y - i, z);
        }
        return false;
    }

    static List<Cell> wayToAir(Space space, Cell eye, int maxCells, java.util.Set<Cell> failedSteps) {
        if (space.breathable(eye.x(), eye.y(), eye.z())) return List.of(eye);
        // An open column is straight up however deep: a search that spreads
        // evenly through wide water spends its cells sideways and below
        // before it reaches air more than a dozen blocks up.
        List<Cell> column = new ArrayList<>(List.of(eye));
        for (int y = eye.y() + 1; y <= eye.y() + maxCells && space.water(eye.x(), y - 1, eye.z()); y++) {
            if (y == eye.y() + 1 && failedSteps.contains(new Cell(eye.x(), y, eye.z()))) break;
            Cell up = new Cell(eye.x(), y, eye.z());
            if (space.breathable(eye.x(), y, eye.z())) {
                column.add(up);
                return column;
            }
            // A waterfall may continue far above the lake. Step out at its
            // surface, where the feet still have water, never into a drop.
            for (int[] side : SIDES_UP_FIRST) {
                if (side[1] != 0) continue;
                int x = eye.x() + side[0], z = eye.z() + side[2];
                if (!space.breathable(x, y - 1, z)) continue;
                if (!space.water(x, y - 2, z)) {
                    // Momentum or a late handoff can carry us past the lake.
                    // Only leave a suspended stream over verified water, with
                    // room for another cell of outward drift.
                    if (column.size() != 1 || !waterBelow(space, x, y - 2, z, maxCells)
                            || !waterBelow(space, x + side[0], y - 2, z + side[2], maxCells)) continue;
                }
                Cell exit = new Cell(x, y - 1, z);
                if (column.size() == 1 && failedSteps.contains(exit)) continue;
                column.add(exit);
                return column;
            }
            column.add(up);
        }
        java.util.Map<Cell, Cell> cameFrom = new java.util.HashMap<>();
        java.util.ArrayDeque<Cell> open = new java.util.ArrayDeque<>();
        cameFrom.put(eye, eye);
        open.add(eye);
        while (!open.isEmpty() && cameFrom.size() <= maxCells) {
            Cell at = open.poll();
            for (int[] side : SIDES_UP_FIRST) {
                Cell next = new Cell(at.x() + side[0], at.y() + side[1], at.z() + side[2]);
                if (cameFrom.containsKey(next) || (at.equals(eye) && failedSteps.contains(next))) continue;
                boolean air = space.breathable(next.x(), next.y(), next.z());
                if (!air && !space.water(next.x(), next.y(), next.z())) continue;
                // The air mover swims upright. An opening for just the eyes leaves the
                // feet pressed against a ledge, even when a longer way round is open.
                // A swimmer already pinned under a lip fits in one water cell.
                // Allow a level exit until the first rise, never assume a dive.
                boolean lowExit = space.lowPose() && !air && next.y() == eye.y() && at.y() == eye.y();
                if (!lowExit && !space.water(next.x(), next.y() - 1, next.z())
                        && !space.breathable(next.x(), next.y() - 1, next.z())) continue;
                cameFrom.put(next, at);
                if (air) {
                    List<Cell> way = new ArrayList<>();
                    for (Cell cell = next; !cell.equals(eye); cell = cameFrom.get(cell)) way.add(0, cell);
                    way.add(0, eye);
                    return way;
                }
                open.add(next);
            }
        }
        return List.of();
    }

    /**
     * With no way to air read, the best move up: null when the cell above the
     * eye is water (rise in place), else the nearest cell in the eye's layer,
     * through water, under which water or air goes on upward (an opening in
     * the ceiling), else the nearest dry exit for the feet; null when none.
     */
    public static Cell riseAside(Space space, Cell eye, int maxRing) {
        if (space.water(eye.x(), eye.y() + 1, eye.z())) return null;
        for (int radius = 1; radius <= maxRing; radius++) {
            Cell best = null;
            for (int dx = -radius; dx <= radius; dx++) for (int dz = -radius; dz <= radius; dz++) {
                if (Math.max(Math.abs(dx), Math.abs(dz)) != radius) continue;
                int x = eye.x() + dx, z = eye.z() + dz;
                if (space.water(x, eye.y(), z)
                        && (space.water(x, eye.y() + 1, z) || space.breathable(x, eye.y() + 1, z))) {
                    Cell cell = new Cell(x, eye.y(), z);
                    if (best == null || Math.abs(dx) + Math.abs(dz)
                            < Math.abs(best.x() - eye.x()) + Math.abs(best.z() - eye.z())) best = cell;
                }
            }
            if (best != null) return best;
        }
        List<Cell> dry = dryExits(space, new Cell(eye.x(), eye.y() - 1, eye.z()), maxRing);
        return dry.isEmpty() ? null : dry.get(0);
    }

    private static final int[][] SIDES_UP_FIRST = {{0, 1, 0}, {1, 0, 0}, {-1, 0, 0}, {0, 0, 1}, {0, 0, -1}, {0, -1, 0}};

    /** Use upstream's actual feet cell, after releasing jump under a ceiling. */
    public static boolean routeStartClear(Space space, Cell feet) {
        return (space.water(feet.x(), feet.y(), feet.z()) || space.breathable(feet.x(), feet.y(), feet.z()))
            && (space.water(feet.x(), feet.y() + 1, feet.z()) || space.breathable(feet.x(), feet.y() + 1, feet.z()));
    }

    /** Find the nearest ring of open water columns, without breaking or placing.
     * The goal is one block below the top water cell: upstream can path through
     * submerged cells, then the ordinary jump key takes the head into the air.
     */
    public static List<Cell> routeTargets(Space space, Cell anchor, int minY,
                                         int maxY, int maxDistance, int firstRing) {
        for (int radius = firstRing; radius <= maxDistance; radius++) {
            List<Cell> targets = new ArrayList<>();
            for (int dx = -radius; dx <= radius; dx++) {
                for (int dz = -radius; dz <= radius; dz++) {
                    if (Math.max(Math.abs(dx), Math.abs(dz)) != radius) continue;
                    int x = anchor.x() + dx, z = anchor.z() + dz;
                    for (int y = Math.max(minY, anchor.y() - 1);
                         y <= Math.min(maxY - 3, anchor.y() + maxDistance); y++) {
                        // A shallow edge is already breathable at this feet
                        // cell; do not require a deep column to escape into.
                        if (space.water(x, y, z) && space.breathable(x, y + 1, z)) {
                            targets.add(new Cell(x, y, z));
                            break;
                        }
                        if (space.water(x, y, z) && space.water(x, y + 1, z)
                                && space.breathable(x, y + 2, z)) {
                            targets.add(new Cell(x, y, z));
                            break;
                        }
                        // Dry ground a step or two above the water: the Body
                        // climbs out and breathes. Only water surfaces counted,
                        // so in a flooded cave under a ceiling the Body swam far
                        // toward water high above and drowned beside a
                        // ledge.
                        if (y - anchor.y() <= DRY_EXIT_RISE && space.breathable(x, y, z)
                                && space.breathable(x, y + 1, z)
                                && !space.breathable(x, y - 1, z) && !space.water(x, y - 1, z)
                                && loadedSolid(space, x, y - 1, z)) {
                            targets.add(new Cell(x, y, z));
                            break;
                        }
                    }
                }
            }
            if (!targets.isEmpty()) return targets;
        }
        return List.of();
    }

    /** Block view for carving a dry air pocket directly into an overhead solid ceiling. */
    public interface CeilingSpace {
        boolean loaded(int x, int y, int z);
        boolean solid(int x, int y, int z);
        boolean breakable(int x, int y, int z);
        boolean fluid(int x, int y, int z);
        boolean hurtingFluid(int x, int y, int z);
    }

    /**
     * Water in Minecraft never flows upward. When submerged against a solid roof with no
     * existing air cavern within vertical search range, breaking upward 1..maxDepth blocks
     * into dry rock (no fluid above or on the 4 horizontal sides of the pocket cell, and no
     * hurting fluid adjacent to any broken block) creates an immediate breathable air pocket.
     * Returns the pocket depth (1..maxDepth), or -1 when no safe dry pocket exists.
     */
    public static int ceilingPocketDepth(CeilingSpace space, int x, int eyeY, int z, int maxDepth) {
        if (maxDepth < 1) return -1;
        final int[][] sides = {{1, 0}, {-1, 0}, {0, 1}, {0, -1}};
        for (int depth = 1; depth <= maxDepth; depth++) {
            int y = eyeY + depth;
            if (!space.loaded(x, y, z) || !space.solid(x, y, z) || !space.breakable(x, y, z)
                    || space.hurtingFluid(x, y, z)) {
                return -1;
            }
            if (!space.loaded(x, y + 1, z) || space.hurtingFluid(x, y + 1, z)) return -1;
            boolean topDry = !space.fluid(x, y + 1, z);
            boolean sidesDry = true;
            for (int[] side : sides) {
                int nx = x + side[0], nz = z + side[1];
                if (!space.loaded(nx, y, nz) || space.hurtingFluid(nx, y, nz)) return -1;
                if (space.fluid(nx, y, nz)) sidesDry = false;
            }
            if (topDry && sidesDry) return depth;
        }
        return -1;
    }
}
